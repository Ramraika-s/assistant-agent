"""Hot-reloadable root prompts/ registry with mtime caching and tier parsing."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import yaml

from assistant_agent.config import PromptTier

logger = logging.getLogger(__name__)

PromptGroup = Literal["core", "modes", "workers", "namespaces"]

PROMPT_GROUPS: tuple[PromptGroup, ...] = ("core", "modes", "workers", "namespaces")
VALID_PROMPT_GROUPS: frozenset[str] = frozenset(PROMPT_GROUPS)
REQUIRED_FRONTMATTER_KEYS: frozenset[str] = frozenset(
    {"key", "group", "title", "description", "warn_on_edit", "max_length"}
)
CORE_ORDER: tuple[str, ...] = (
    "persona",
    "tool_guidance",
    "security_guardrails",
    "custom_instructions",
)
MODE_ORDER: tuple[str, ...] = ("mode_plan", "mode_ask", "mode_code")

_FRONTMATTER_RE = re.compile(r"^---\n(.*?)\n---\n(.*)$", re.DOTALL)
_TIER_MARKER_RE = re.compile(r"^<!--\s*tier:(full|compact)\s*-->$", re.MULTILINE)


class PromptValidationError(ValueError):
    """Raised when a prompt markdown file has invalid frontmatter, tiers, or limits."""


@dataclass(frozen=True, slots=True)
class PromptSpec:
    """Parsed immutable specification for a single prompt file."""

    key: str
    group: PromptGroup
    title: str
    description: str
    warn_on_edit: bool
    max_length: int
    full: str
    compact: str
    source_path: str = ""

    def body_for_tier(self, tier: PromptTier) -> str:
        """Return the prompt body for the requested tier."""
        return self.compact if tier == "compact" else self.full


def parse_prompt_markdown(
    raw_text: str,
    *,
    expected_group: str,
    file_stem: str,
    source_path: str = "",
) -> PromptSpec:
    """Parse and strictly validate a prompts/<group>/<name>.md document."""
    normalized = raw_text.lstrip("\ufeff").replace("\r\n", "\n")
    match = _FRONTMATTER_RE.match(normalized)
    if match is None:
        raise PromptValidationError(
            f"{source_path or file_stem}: missing or malformed YAML frontmatter"
        )

    fm_raw, body = match.group(1), match.group(2)
    try:
        fm = yaml.safe_load(fm_raw)
    except yaml.YAMLError as exc:
        raise PromptValidationError(f"{source_path or file_stem}: invalid YAML: {exc}") from exc

    if not isinstance(fm, dict):
        raise PromptValidationError(
            f"{source_path or file_stem}: frontmatter must be a YAML mapping"
        )

    actual_keys = set(fm.keys())
    if actual_keys != REQUIRED_FRONTMATTER_KEYS:
        raise PromptValidationError(
            f"{source_path or file_stem}: frontmatter keys {sorted(actual_keys)} "
            f"!= {sorted(REQUIRED_FRONTMATTER_KEYS)}"
        )

    group = fm.get("group")
    if not isinstance(group, str) or group not in VALID_PROMPT_GROUPS:
        raise PromptValidationError(f"{source_path or file_stem}: invalid group {group!r}")
    if group != expected_group:
        raise PromptValidationError(
            f"{source_path or file_stem}: group {group!r} != directory {expected_group!r}"
        )

    expected_key = f"namespace_{file_stem}" if group == "namespaces" else file_stem
    key = fm.get("key")
    if key != expected_key:
        raise PromptValidationError(
            f"{source_path or file_stem}: key {key!r} != expected {expected_key!r}"
        )

    title = fm.get("title")
    if not isinstance(title, str) or not title.strip():
        raise PromptValidationError(f"{source_path or file_stem}: 'title' must be non-empty")

    description = fm.get("description")
    if not isinstance(description, str) or not description.strip():
        raise PromptValidationError(f"{source_path or file_stem}: 'description' must be non-empty")

    warn_on_edit = fm.get("warn_on_edit")
    if not isinstance(warn_on_edit, bool):
        raise PromptValidationError(f"{source_path or file_stem}: 'warn_on_edit' must be boolean")

    max_length = fm.get("max_length")
    if not isinstance(max_length, int) or isinstance(max_length, bool) or max_length <= 0:
        raise PromptValidationError(
            f"{source_path or file_stem}: 'max_length' must be a positive integer"
        )

    markers = list(_TIER_MARKER_RE.finditer(body))
    if not markers:
        raise PromptValidationError(
            f"{source_path or file_stem}: missing <!-- tier:full --> marker"
        )

    tiers: dict[str, str] = {}
    for idx, marker in enumerate(markers):
        tname = marker.group(1)
        if tname in tiers:
            raise PromptValidationError(f"{source_path or file_stem}: duplicate tier:{tname}")
        start = marker.end()
        end = markers[idx + 1].start() if idx + 1 < len(markers) else len(body)
        tiers[tname] = body[start:end].strip()

    if "full" not in tiers:
        raise PromptValidationError(
            f"{source_path or file_stem}: missing <!-- tier:full --> section"
        )

    full_body = tiers["full"]
    compact_body = tiers.get("compact", full_body)

    if len(full_body) > max_length:
        raise PromptValidationError(
            f"{source_path or file_stem}: full body length {len(full_body)} > {max_length}"
        )
    if len(compact_body) > max_length:
        raise PromptValidationError(
            f"{source_path or file_stem}: compact body length {len(compact_body)} > {max_length}"
        )

    return PromptSpec(
        key=expected_key,
        group=group,  # type: ignore[arg-type]
        title=title.strip(),
        description=description.strip(),
        warn_on_edit=warn_on_edit,
        max_length=max_length,
        full=full_body,
        compact=compact_body,
        source_path=source_path,
    )


def resolve_default_prompts_dir(
    prompts_dir: Path | str = Path("prompts"),
    *,
    repo_root: Path | None = None,
) -> Path:
    """Resolve the default prompts directory, falling back to repo root if tmp_path lacks one."""
    raw = Path(prompts_dir)
    if raw.is_absolute():
        return raw.resolve(strict=False)
    if repo_root is not None:
        candidate = (Path(repo_root) / raw).resolve(strict=False)
        if candidate.is_dir():
            return candidate
    from assistant_agent.mcp.hub import find_repo_root

    return (find_repo_root() / raw).resolve(strict=False)


def _sort_specs(specs: list[PromptSpec]) -> list[PromptSpec]:
    group_rank = {grp: idx for idx, grp in enumerate(PROMPT_GROUPS)}
    core_rank = {key: idx for idx, key in enumerate(CORE_ORDER)}
    mode_rank = {key: idx for idx, key in enumerate(MODE_ORDER)}

    def _sort_key(spec: PromptSpec) -> tuple[int, int, str]:
        g_idx = group_rank.get(spec.group, len(PROMPT_GROUPS))
        if spec.group == "core":
            return (g_idx, core_rank.get(spec.key, len(CORE_ORDER)), spec.key)
        if spec.group == "modes":
            return (g_idx, mode_rank.get(spec.key, len(MODE_ORDER)), spec.key)
        return (g_idx, 0, spec.key)

    return sorted(specs, key=_sort_key)


class PromptRegistry:
    """Hot-reloadable manager for prompts/{core,modes,workers,namespaces}/*.md files."""

    def __init__(self, prompts_dir: Path | str, *, repo_root: Path | None = None) -> None:
        raw_dir = Path(prompts_dir)
        if not raw_dir.is_absolute() and repo_root is not None:
            raw_dir = Path(repo_root) / raw_dir
        self.prompts_dir = raw_dir.resolve(strict=False)
        self.repo_root = Path(repo_root).resolve(strict=False) if repo_root is not None else None
        self._file_cache: dict[Path, tuple[int, int, PromptSpec | None]] = {}
        self._last_fingerprint: tuple[tuple[str, int, int], ...] | None = None
        self._specs: dict[str, PromptSpec] = {}
        self._warned_errors: set[str] = set()
        self._revision: int = 0

    @property
    def revision(self) -> int:
        return self._revision

    def _display_path(self, path: Path) -> str:
        if self.repo_root is not None:
            try:
                return path.relative_to(self.repo_root).as_posix()
            except ValueError:
                pass
        try:
            rel = path.relative_to(self.prompts_dir).as_posix()
            return f"prompts/{rel}"
        except ValueError:
            return str(path)

    def _iter_prompt_files(self) -> list[tuple[str, Path, int, int]]:
        if not self.prompts_dir.is_dir():
            return []
        found: list[tuple[str, Path, int, int]] = []
        for group in PROMPT_GROUPS:
            group_dir = self.prompts_dir / group
            if not group_dir.is_dir():
                continue
            try:
                children = sorted(group_dir.iterdir(), key=lambda p: p.name)
            except OSError:
                continue
            for child in children:
                if (
                    child.name.startswith(".")
                    or child.name == "README.md"
                    or child.suffix.lower() != ".md"
                    or not child.is_file()
                ):
                    continue
                try:
                    st = child.stat()
                except OSError:
                    continue
                found.append((group, child, st.st_mtime_ns, st.st_size))
        return found

    def _warn_once(self, token: str, message: str, *args: object) -> None:
        if token in self._warned_errors:
            return
        self._warned_errors.add(token)
        logger.warning(message, *args)

    def _scan(self, *, force: bool = False) -> bool:
        files = self._iter_prompt_files()
        fingerprint = tuple(
            (f"{group}/{path.name}", mtime_ns, size) for group, path, mtime_ns, size in files
        )
        if not force and self._last_fingerprint == fingerprint:
            return False

        seen_paths: set[Path] = set()
        next_specs: dict[str, PromptSpec] = {}
        for group, path, mtime_ns, size in files:
            seen_paths.add(path)
            cached = self._file_cache.get(path)
            if not force and cached is not None and cached[0] == mtime_ns and cached[1] == size:
                spec = cached[2]
                if spec is not None:
                    next_specs[spec.key] = spec
                continue

            disp = self._display_path(path)
            err_prefix = f"parse:{path}"
            try:
                raw = path.read_text(encoding="utf-8")
                spec = parse_prompt_markdown(
                    raw,
                    expected_group=group,
                    file_stem=path.stem,
                    source_path=disp,
                )
            except (OSError, UnicodeDecodeError, PromptValidationError) as exc:
                self._file_cache[path] = (mtime_ns, size, None)
                self._warned_errors.discard(f"missing:{path.stem}")
                self._warn_once(f"{err_prefix}:{exc}", "Failed to load prompt %s: %s", disp, exc)
                continue

            self._file_cache[path] = (mtime_ns, size, spec)
            # Clear stale warnings for this file once valid again.
            self._warned_errors = {
                w
                for w in self._warned_errors
                if not w.startswith(f"{err_prefix}:") and w != f"missing:{spec.key}"
            }
            next_specs[spec.key] = spec

        for stale in list(self._file_cache.keys()):
            if stale not in seen_paths:
                self._file_cache.pop(stale, None)

        self._specs = next_specs
        self._last_fingerprint = fingerprint
        self._revision += 1
        return True

    def reload(self) -> list[PromptSpec]:
        """Force a full rescan of prompts_dir and return sorted prompt specs."""
        self._scan(force=True)
        return self.list_specs()

    def get(self, key: str, *, allow_fallback: bool = True) -> PromptSpec | None:
        """Look up a prompt spec by key, with silent None for missing namespace prompts."""
        self._scan(force=False)
        spec = self._specs.get(key)
        if spec is not None:
            return spec
        if key.startswith("namespace_"):
            return None
        if not allow_fallback:
            return None
        from assistant_agent.agent.prompts import EMERGENCY_PROMPT_SPECS

        fallback = EMERGENCY_PROMPT_SPECS.get(key)
        if fallback is not None:
            self._warn_once(
                f"missing:{key}",
                "Prompt %r missing or invalid in %s; using minimal emergency fallback",
                key,
                self.prompts_dir,
            )
            return fallback
        return None

    def get_namespace(self, namespace: str) -> PromptSpec | None:
        """Return JIT micro-rule spec for an MCP namespace, or None silently if absent."""
        clean = namespace.strip()
        if not clean:
            return None
        return self.get(f"namespace_{clean}", allow_fallback=False)

    def list_specs(self, group: str | None = None) -> list[PromptSpec]:
        """Return sorted prompt specs, merging emergency fallbacks for missing core/mode/worker."""
        self._scan(force=False)
        from assistant_agent.agent.prompts import EMERGENCY_PROMPT_SPECS

        merged: dict[str, PromptSpec] = dict(self._specs)
        for key, fallback in EMERGENCY_PROMPT_SPECS.items():
            if key not in merged:
                merged[key] = fallback
        items = list(merged.values())
        if group is not None:
            items = [s for s in items if s.group == group]
        return _sort_specs(items)
