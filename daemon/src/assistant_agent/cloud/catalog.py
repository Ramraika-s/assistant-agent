"""3-layer cloud model spec enrichment: ETag-cached models.dev + optional NVIDIA NGC catalog."""

from __future__ import annotations

import json
import os
import re
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

MODELS_DEV_API_URL = "https://models.dev/api.json"
NGC_NIM_CATALOG_URL = (
    "https://api.ngc.nvidia.com/v2/search/catalog/resources/MODEL?q=nim&pageSize=200"
)
DEFAULT_MODELS_DEV_TIMEOUT_SECONDS = 12.0
DEFAULT_NGC_TIMEOUT_SECONDS = 4.0

_PRESET_TO_MODELS_DEV_PROVIDERS: dict[str, tuple[str, ...]] = {
    "nvidia_nim": ("nvidia", "nvidia-nim", "nim"),
    "openrouter": ("openrouter",),
    "gemini": ("google", "google-vertex", "gemini"),
    "openai": ("openai",),
    "groq": ("groq",),
    "deepseek": ("deepseek",),
    "anthropic": ("anthropic",),
}

_ORG_ALIASES: dict[str, str] = {
    "meta-llama": "meta",
    "mistralai": "mistral",
    "qwen": "qwen",
    "deepseek-ai": "deepseek",
    "z-ai": "zai",
    "zhipuai": "zai",
    "stepfun-ai": "stepfun",
    "minimaxai": "minimax",
    "moonshotai": "moonshot",
    "google": "google",
    "nvidia": "nvidia",
}

_TAG_SUFFIX_RE = re.compile(r":(?:free|thinking|extended|exacto|nitro|beta)$")


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


def canonical_model_id(raw_id: str) -> str:
    """Normalize a cloud model ID for cross-catalog matching without collapsing model sizes."""
    cleaned = (raw_id or "").strip().lower()
    if cleaned.startswith("models/"):
        cleaned = cleaned[len("models/") :]
    cleaned = _TAG_SUFFIX_RE.sub("", cleaned)
    return cleaned.strip()


def _stripped_slug(raw_id: str) -> str:
    canon = canonical_model_id(raw_id)
    if "/" in canon:
        return canon.split("/")[-1].strip()
    return canon


def _org_aliased_id(raw_id: str) -> str:
    canon = canonical_model_id(raw_id)
    if "/" not in canon:
        return canon
    org, rest = canon.split("/", 1)
    aliased_org = _ORG_ALIASES.get(org, org)
    return f"{aliased_org}/{rest}"


def _normalize_modality_token(raw: Any) -> str | None:
    if not isinstance(raw, str):
        return None
    tok = raw.strip().lower()
    if not tok:
        return None
    if tok == "image" or tok.startswith("image/") or tok == "vision":
        return "image"
    return tok


@dataclass(frozen=True, slots=True)
class CatalogModelSpec:
    """Normalized model specification resolved from an upstream catalog."""

    model_id: str
    source: str  # "models_dev" | "ngc_catalog"
    input_modalities: tuple[str, ...] = ()
    output_modalities: tuple[str, ...] = ()
    context_window: int | None = None
    max_output_tokens: int | None = None
    supports_tools: bool | None = None
    supports_reasoning: bool | None = None
    supports_vision: bool | None = None
    status: str | None = None
    display_name: str | None = None


@dataclass(frozen=True, slots=True)
class ModelsDevCacheSummary:
    """Summary of the local ETag-cached models.dev catalog."""

    available: bool = False
    fetched_at: str | None = None
    provider_count: int = 0
    model_count: int = 0

    def to_dict(self) -> dict[str, Any]:
        """Serialize cache summary for GET /cloud/overview."""
        return {
            "available": self.available,
            "fetched_at": self.fetched_at,
            "provider_count": self.provider_count,
            "model_count": self.model_count,
        }


def _parse_models_dev_entry(entry: Mapping[str, Any], raw_id: str) -> CatalogModelSpec | None:
    mid = str(entry.get("id") or raw_id or "").strip()
    if not mid:
        return None

    modalities = entry.get("modalities") if isinstance(entry.get("modalities"), Mapping) else {}
    raw_in = modalities.get("input") if isinstance(modalities.get("input"), list) else []
    raw_out = modalities.get("output") if isinstance(modalities.get("output"), list) else []
    in_mods = tuple(m for item in raw_in if (m := _normalize_modality_token(item)) is not None)
    out_mods = tuple(m for item in raw_out if (m := _normalize_modality_token(item)) is not None)
    supports_vision: bool | None = None
    if in_mods:
        supports_vision = "image" in in_mods

    limit = entry.get("limit") if isinstance(entry.get("limit"), Mapping) else {}
    raw_ctx = limit.get("context") or entry.get("context_length")
    context_window: int | None = None
    if isinstance(raw_ctx, (int, float)) and not isinstance(raw_ctx, bool) and int(raw_ctx) >= 1024:
        context_window = int(raw_ctx)

    raw_out_lim = limit.get("output") or entry.get("max_output_tokens")
    max_output_tokens: int | None = None
    if (
        isinstance(raw_out_lim, (int, float))
        and not isinstance(raw_out_lim, bool)
        and int(raw_out_lim) >= 1
    ):
        max_output_tokens = int(raw_out_lim)

    raw_tools = entry.get("tool_call")
    supports_tools = bool(raw_tools) if isinstance(raw_tools, bool) else None

    raw_reasoning = entry.get("reasoning")
    supports_reasoning = bool(raw_reasoning) if isinstance(raw_reasoning, bool) else None

    raw_status = entry.get("status")
    status = (
        str(raw_status).strip().lower()
        if isinstance(raw_status, str) and raw_status.strip()
        else None
    )

    raw_name = entry.get("name")
    display_name = str(raw_name).strip() if isinstance(raw_name, str) and raw_name.strip() else None

    return CatalogModelSpec(
        model_id=mid,
        source="models_dev",
        input_modalities=in_mods,
        output_modalities=out_mods,
        context_window=context_window,
        max_output_tokens=max_output_tokens,
        supports_tools=supports_tools,
        supports_reasoning=supports_reasoning,
        supports_vision=supports_vision,
        status=status,
        display_name=display_name,
    )


class CatalogIndex:
    """Indexed lookup across provider-specific and normalized/stripped model IDs."""

    def __init__(
        self,
        *,
        provider_count: int = 0,
        model_count: int = 0,
        by_provider_exact: dict[tuple[str, str], CatalogModelSpec] | None = None,
        by_provider_slug: dict[tuple[str, str], CatalogModelSpec] | None = None,
        by_exact: dict[str, CatalogModelSpec] | None = None,
        by_aliased: dict[str, CatalogModelSpec] | None = None,
        by_slug: dict[str, CatalogModelSpec] | None = None,
    ) -> None:
        self.provider_count = provider_count
        self.model_count = model_count
        self._by_provider_exact = by_provider_exact or {}
        self._by_provider_slug = by_provider_slug or {}
        self._by_exact = by_exact or {}
        self._by_aliased = by_aliased or {}
        self._by_slug = by_slug or {}

    @property
    def is_empty(self) -> bool:
        return self.model_count == 0

    def lookup(self, model_id: str, *, preset: str | None = None) -> CatalogModelSpec | None:
        """Resolve a model spec by provider-specific match, canonical ID, or stripped slug."""
        canon = canonical_model_id(model_id)
        if not canon:
            return None
        aliased = _org_aliased_id(canon)
        slug = _stripped_slug(canon)
        slug_no_inst = re.sub(r"-(?:instruct|preview)$", "", slug)

        provider_keys = _PRESET_TO_MODELS_DEV_PROVIDERS.get(preset or "", ())
        for pkey in provider_keys:
            if (pkey, canon) in self._by_provider_exact:
                return self._by_provider_exact[(pkey, canon)]
            if (pkey, aliased) in self._by_provider_exact:
                return self._by_provider_exact[(pkey, aliased)]
            if (pkey, slug) in self._by_provider_slug:
                return self._by_provider_slug[(pkey, slug)]
            if slug_no_inst and (pkey, slug_no_inst) in self._by_provider_slug:
                return self._by_provider_slug[(pkey, slug_no_inst)]

        if canon in self._by_exact:
            return self._by_exact[canon]
        if aliased in self._by_aliased:
            return self._by_aliased[aliased]
        if slug in self._by_slug:
            return self._by_slug[slug]
        if slug_no_inst and slug_no_inst in self._by_slug:
            return self._by_slug[slug_no_inst]
        return None


def build_models_dev_index(payload: Mapping[str, Any]) -> CatalogIndex:
    """Build a normalized lookup index from a models.dev/api.json payload."""
    if not isinstance(payload, Mapping):
        return CatalogIndex()

    by_provider_exact: dict[tuple[str, str], CatalogModelSpec] = {}
    by_provider_slug: dict[tuple[str, str], CatalogModelSpec] = {}
    by_exact: dict[str, CatalogModelSpec] = {}
    by_aliased: dict[str, CatalogModelSpec] = {}
    by_slug: dict[str, CatalogModelSpec] = {}

    provider_count = 0
    model_count = 0

    for prov_key, prov_val in payload.items():
        if not isinstance(prov_key, str) or not isinstance(prov_val, Mapping):
            continue
        raw_models = prov_val.get("models")
        if not isinstance(raw_models, (Mapping, list)):
            continue
        pkey = prov_key.strip().lower()
        provider_count += 1

        entries: list[tuple[str, Mapping[str, Any]]] = []
        if isinstance(raw_models, Mapping):
            for mk, mv in raw_models.items():
                if isinstance(mk, str) and isinstance(mv, Mapping):
                    entries.append((mk, mv))
        else:
            for mv in raw_models:
                if isinstance(mv, Mapping):
                    mk = str(mv.get("id") or "")
                    if mk:
                        entries.append((mk, mv))

        for mk, mv in entries:
            spec = _parse_models_dev_entry(mv, mk)
            if spec is None:
                continue
            model_count += 1
            canon = canonical_model_id(spec.model_id)
            aliased = _org_aliased_id(canon)
            slug = _stripped_slug(canon)
            slug_no_inst = re.sub(r"-(?:instruct|preview)$", "", slug)

            by_provider_exact.setdefault((pkey, canon), spec)
            by_provider_exact.setdefault((pkey, aliased), spec)
            by_provider_slug.setdefault((pkey, slug), spec)
            if slug_no_inst:
                by_provider_slug.setdefault((pkey, slug_no_inst), spec)

            by_exact.setdefault(canon, spec)
            by_aliased.setdefault(aliased, spec)
            by_slug.setdefault(slug, spec)
            if slug_no_inst:
                by_slug.setdefault(slug_no_inst, spec)

    return CatalogIndex(
        provider_count=provider_count,
        model_count=model_count,
        by_provider_exact=by_provider_exact,
        by_provider_slug=by_provider_slug,
        by_exact=by_exact,
        by_aliased=by_aliased,
        by_slug=by_slug,
    )


def _extract_cache_envelope(
    raw: Mapping[str, Any],
) -> tuple[str | None, str | None, dict[str, Any]]:
    """Support both wrapped envelope ({etag, fetched_at, data}) and raw models.dev JSON."""
    if isinstance(raw.get("data"), Mapping) and ("etag" in raw or "fetched_at" in raw):
        etag = str(raw["etag"]) if isinstance(raw.get("etag"), str) and raw["etag"] else None
        fetched_at = (
            str(raw["fetched_at"])
            if isinstance(raw.get("fetched_at"), str) and raw["fetched_at"]
            else None
        )
        return etag, fetched_at, dict(raw["data"])
    return None, None, dict(raw)


class ModelsDevCatalogClient:
    """ETag-cached client for models.dev/api.json with atomic local cache."""

    def __init__(
        self,
        *,
        cache_path: Path | str = Path("runtime/cache/models_dev.json"),
        url: str = MODELS_DEV_API_URL,
        timeout: float = DEFAULT_MODELS_DEV_TIMEOUT_SECONDS,
    ) -> None:
        self.cache_path = Path(cache_path)
        self.url = url
        self.timeout = timeout

    def _read_cache(self) -> tuple[str | None, str | None, dict[str, Any]]:
        if not self.cache_path.is_file():
            return None, None, {}
        try:
            parsed = json.loads(self.cache_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None, None, {}
        if not isinstance(parsed, Mapping):
            return None, None, {}
        return _extract_cache_envelope(parsed)

    def _write_cache_atomic(
        self,
        *,
        etag: str | None,
        fetched_at: str,
        data: Mapping[str, Any],
    ) -> None:
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        envelope = {
            "etag": etag,
            "fetched_at": fetched_at,
            "data": dict(data),
        }
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=self.cache_path.parent,
            prefix=".models_dev_",
            suffix=".tmp",
            delete=False,
        ) as tmp:
            tmp_path = Path(tmp.name)
            json.dump(envelope, tmp, separators=(",", ":"))
            tmp.write("\n")
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(tmp_path, self.cache_path)

    def get_cache_summary(self) -> ModelsDevCacheSummary:
        """Return metadata summary of the current local models.dev cache."""
        _, fetched_at, data = self._read_cache()
        if not data:
            return ModelsDevCacheSummary(available=False, fetched_at=fetched_at)
        index = build_models_dev_index(data)
        return ModelsDevCacheSummary(
            available=index.model_count > 0,
            fetched_at=fetched_at,
            provider_count=index.provider_count,
            model_count=index.model_count,
        )

    async def load_index(
        self,
        *,
        client: httpx.AsyncClient | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> tuple[CatalogIndex, ModelsDevCacheSummary]:
        """Fetch models.dev/api.json with If-None-Match ETag caching, non-fatal on failure."""
        cached_etag, cached_fetched_at, cached_data = self._read_cache()
        headers: dict[str, str] = {"Accept": "application/json"}
        if cached_etag:
            headers["If-None-Match"] = cached_etag

        owns_client = client is None
        active_client = (
            client
            if client is not None
            else httpx.AsyncClient(
                timeout=httpx.Timeout(self.timeout),
                transport=transport,
            )
        )
        try:
            resp = await active_client.get(self.url, headers=headers)
            if resp.status_code == 304 and cached_data:
                index = build_models_dev_index(cached_data)
                return index, ModelsDevCacheSummary(
                    available=index.model_count > 0,
                    fetched_at=cached_fetched_at,
                    provider_count=index.provider_count,
                    model_count=index.model_count,
                )
            if resp.status_code == 200:
                payload = resp.json()
                if isinstance(payload, Mapping):
                    _, _, inner_data = _extract_cache_envelope(payload)
                    index = build_models_dev_index(inner_data)
                    if index.model_count > 0:
                        new_etag = resp.headers.get("etag") or resp.headers.get("ETag")
                        now_iso = _utc_now_iso()
                        self._write_cache_atomic(
                            etag=new_etag or cached_etag,
                            fetched_at=now_iso,
                            data=inner_data,
                        )
                        return index, ModelsDevCacheSummary(
                            available=True,
                            fetched_at=now_iso,
                            provider_count=index.provider_count,
                            model_count=index.model_count,
                        )
        except Exception:
            pass
        finally:
            if owns_client:
                await active_client.aclose()

        if cached_data:
            index = build_models_dev_index(cached_data)
            return index, ModelsDevCacheSummary(
                available=index.model_count > 0,
                fetched_at=cached_fetched_at,
                provider_count=index.provider_count,
                model_count=index.model_count,
            )
        return CatalogIndex(), ModelsDevCacheSummary(available=False)


def _parse_ngc_item(item: Mapping[str, Any]) -> CatalogModelSpec | None:
    raw_id = item.get("id") or item.get("modelName") or item.get("name") or item.get("slug") or ""
    mid = str(raw_id).strip()
    if not mid:
        return None

    in_raw = item.get("inputModalities") or item.get("input_modalities") or item.get("modalities")
    in_mods: tuple[str, ...] = ()
    if isinstance(in_raw, list):
        in_mods = tuple(m for x in in_raw if (m := _normalize_modality_token(x)) is not None)

    out_raw = item.get("outputModalities") or item.get("output_modalities")
    out_mods: tuple[str, ...] = ()
    if isinstance(out_raw, list):
        out_mods = tuple(m for x in out_raw if (m := _normalize_modality_token(x)) is not None)

    tags_raw = item.get("tags") or item.get("labels") or item.get("categories") or []
    tags_low = (
        {str(t).strip().lower() for t in tags_raw if isinstance(t, str)}
        if isinstance(tags_raw, list)
        else set()
    )

    supports_vision: bool | None = None
    if in_mods:
        supports_vision = "image" in in_mods
    elif any(tok in tags_low for tok in ("vision", "vlm", "multimodal", "image")):
        supports_vision = True

    supports_tools: bool | None = None
    if isinstance(item.get("supports_tools"), bool):
        supports_tools = bool(item["supports_tools"])
    elif isinstance(item.get("toolCalling"), bool):
        supports_tools = bool(item["toolCalling"])
    elif any(tok in tags_low for tok in ("tool-calling", "tools", "function-calling")):
        supports_tools = True

    supports_reasoning: bool | None = None
    if isinstance(item.get("supports_reasoning"), bool):
        supports_reasoning = bool(item["supports_reasoning"])
    elif isinstance(item.get("reasoning"), bool):
        supports_reasoning = bool(item["reasoning"])
    elif any(tok in tags_low for tok in ("reasoning", "thinking")):
        supports_reasoning = True

    raw_ctx = (
        item.get("contextLength")
        or item.get("maxContextLength")
        or item.get("context_window")
        or item.get("context_length")
    )
    context_window = (
        int(raw_ctx)
        if isinstance(raw_ctx, (int, float))
        and not isinstance(raw_ctx, bool)
        and int(raw_ctx) >= 1024
        else None
    )

    raw_max_out = item.get("maxOutputTokens") or item.get("max_output_tokens")
    max_output_tokens = (
        int(raw_max_out)
        if isinstance(raw_max_out, (int, float))
        and not isinstance(raw_max_out, bool)
        and int(raw_max_out) >= 1
        else None
    )

    display_raw = item.get("displayName") or item.get("display_name")
    display_name = (
        str(display_raw).strip() if isinstance(display_raw, str) and display_raw.strip() else None
    )

    return CatalogModelSpec(
        model_id=mid,
        source="ngc_catalog",
        input_modalities=in_mods,
        output_modalities=out_mods,
        context_window=context_window,
        max_output_tokens=max_output_tokens,
        supports_tools=supports_tools,
        supports_reasoning=supports_reasoning,
        supports_vision=supports_vision,
        display_name=display_name,
    )


def build_ngc_catalog_index(payload: Mapping[str, Any]) -> CatalogIndex:
    """Build a normalized CatalogIndex from a public NVIDIA NGC catalog response."""
    if not isinstance(payload, Mapping):
        return CatalogIndex()

    raw_items: Any = None
    for key in ("results", "models", "resources", "data"):
        candidate = payload.get(key)
        if isinstance(candidate, list):
            raw_items = candidate
            break
    if not isinstance(raw_items, list):
        return CatalogIndex()

    by_provider_exact: dict[tuple[str, str], CatalogModelSpec] = {}
    by_provider_slug: dict[tuple[str, str], CatalogModelSpec] = {}
    by_exact: dict[str, CatalogModelSpec] = {}
    by_aliased: dict[str, CatalogModelSpec] = {}
    by_slug: dict[str, CatalogModelSpec] = {}
    model_count = 0

    for item in raw_items:
        if not isinstance(item, Mapping):
            continue
        spec = _parse_ngc_item(item)
        if spec is None:
            continue
        # Require at least one enrichment field so bare /models stubs don't count as NGC
        if (
            spec.context_window is None
            and spec.max_output_tokens is None
            and spec.supports_vision is None
            and spec.supports_tools is None
            and spec.supports_reasoning is None
            and not spec.input_modalities
            and not spec.output_modalities
        ):
            continue
        model_count += 1
        canon = canonical_model_id(spec.model_id)
        aliased = _org_aliased_id(canon)
        slug = _stripped_slug(canon)
        by_provider_exact.setdefault(("nvidia", canon), spec)
        by_provider_exact.setdefault(("nvidia", aliased), spec)
        by_provider_slug.setdefault(("nvidia", slug), spec)
        by_exact.setdefault(canon, spec)
        by_aliased.setdefault(aliased, spec)
        by_slug.setdefault(slug, spec)

    return CatalogIndex(
        provider_count=1 if model_count > 0 else 0,
        model_count=model_count,
        by_provider_exact=by_provider_exact,
        by_provider_slug=by_provider_slug,
        by_exact=by_exact,
        by_aliased=by_aliased,
        by_slug=by_slug,
    )


async def fetch_ngc_nim_catalog(
    *,
    client: httpx.AsyncClient | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    url: str = NGC_NIM_CATALOG_URL,
    timeout: float = DEFAULT_NGC_TIMEOUT_SECONDS,
) -> CatalogIndex:
    """Lightweight public NGC catalog lookup; strictly non-fatal on timeout/401/403/404."""
    owns_client = client is None
    active_client = (
        client
        if client is not None
        else httpx.AsyncClient(
            timeout=httpx.Timeout(timeout),
            transport=transport,
        )
    )
    try:
        resp = await active_client.get(
            url,
            headers={"Accept": "application/json"},
            timeout=timeout,
        )
        if resp.status_code != 200:
            return CatalogIndex()
        payload = resp.json()
        if not isinstance(payload, Mapping):
            return CatalogIndex()
        return build_ngc_catalog_index(payload)
    except Exception:
        return CatalogIndex()
    finally:
        if owns_client:
            await active_client.aclose()
