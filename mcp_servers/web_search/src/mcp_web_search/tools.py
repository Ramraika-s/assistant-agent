"""Local SearXNG search and SSRF/DLP-guarded page-fetch tools."""

from __future__ import annotations

import os
import re
from collections.abc import Callable
from typing import Any

import httpx
from bs4 import BeautifulSoup

from .dlp import validate_outbound_text, validate_public_url, validate_searxng_base_url

DEFAULT_SEARXNG_BASE_URL = "http://127.0.0.1:8888"
ALLOWED_CATEGORIES = frozenset({"general", "it", "science", "news", "files"})
DEFAULT_TIMEOUT_SECONDS = 15.0
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
ALLOWED_CONTENT_TYPES = frozenset(
    {
        "text/html",
        "text/plain",
        "application/json",
        "text/markdown",
    }
)
USER_AGENT = "assistant-agent-web-search/0.1 (+local-only)"


def _truncate_clean(text: str, max_chars: int) -> tuple[str, bool]:
    if len(text) <= max_chars:
        return text, False
    return text[:max_chars].rstrip(), True


def _validate_int_range(value: int, *, name: str, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} must be an integer.")
    return max(minimum, min(maximum, value))


def web_search(
    query: str,
    categories: str = "general",
    max_results: int = 5,
    *,
    transport: httpx.BaseTransport | None = None,
) -> dict[str, Any]:
    """Query the local loopback SearXNG instance after DLP validation."""
    clean_query = validate_outbound_text(query)

    if not isinstance(categories, str):
        raise ValueError("categories must be a string.")
    clean_category = categories.strip().lower()
    if clean_category not in ALLOWED_CATEGORIES:
        allowed = ", ".join(sorted(ALLOWED_CATEGORIES))
        raise ValueError(f"Unsupported category {categories!r}; allowed: {allowed}.")

    clamped_max_results = _validate_int_range(
        max_results, name="max_results", minimum=1, maximum=10
    )

    raw_base_url = os.environ.get("SEARXNG_BASE_URL", DEFAULT_SEARXNG_BASE_URL)
    base_url = validate_searxng_base_url(raw_base_url)

    try:
        with httpx.Client(timeout=DEFAULT_TIMEOUT_SECONDS, transport=transport) as client:
            response = client.get(
                f"{base_url}/search",
                params={
                    "q": clean_query,
                    "format": "json",
                    "categories": clean_category,
                },
            )
    except httpx.HTTPError as exc:
        raise RuntimeError(f"Local SearXNG at {base_url} is unreachable or failed: {exc}") from exc

    if response.status_code != 200:
        raise RuntimeError(f"Local SearXNG at {base_url} returned HTTP {response.status_code}.")

    try:
        payload = response.json()
    except ValueError as exc:
        raise RuntimeError(f"Local SearXNG at {base_url} returned invalid JSON: {exc}") from exc

    raw_results = payload.get("results")
    if not isinstance(raw_results, list):
        raise RuntimeError("Local SearXNG response did not include a 'results' list.")

    results: list[dict[str, str]] = []
    for item in raw_results[:clamped_max_results]:
        if not isinstance(item, dict):
            continue
        title, _ = _truncate_clean(str(item.get("title") or "").strip(), 200)
        url = str(item.get("url") or "").strip()
        snippet_raw = re.sub(r"\s+", " ", str(item.get("content") or "")).strip()
        snippet, _ = _truncate_clean(snippet_raw, 400)
        engine = str(item.get("engine") or "").strip()
        results.append(
            {
                "title": title,
                "url": url,
                "snippet": snippet,
                "engine": engine,
            }
        )

    return {
        "ok": True,
        "query": clean_query,
        "categories": clean_category,
        "count": len(results),
        "results": results,
    }


def _extract_html_text(html: str) -> tuple[str | None, str]:
    soup = BeautifulSoup(html, "html.parser")
    title = soup.title.string.strip() if soup.title and soup.title.string else None
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    raw_text = soup.get_text(separator="\n")
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in raw_text.splitlines()]
    normalized = "\n".join(line for line in lines if line)
    return title, normalized


def fetch_page(
    url: str,
    max_chars: int = 6000,
    *,
    transport: httpx.BaseTransport | None = None,
    resolver: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Fetch a public web page with SSRF/redirect guards and readable text extraction."""
    clean_url = validate_public_url(url, resolver=resolver)
    clamped_max_chars = _validate_int_range(max_chars, name="max_chars", minimum=500, maximum=8000)

    def _validate_request_hook(request: httpx.Request) -> None:
        validate_public_url(str(request.url), resolver=resolver)

    try:
        with httpx.Client(
            follow_redirects=True,
            max_redirects=5,
            timeout=DEFAULT_TIMEOUT_SECONDS,
            headers={"User-Agent": USER_AGENT},
            event_hooks={"request": [_validate_request_hook]},
            transport=transport,
        ) as client:
            response = client.get(clean_url)
    except httpx.HTTPError as exc:
        raise RuntimeError(f"Failed to fetch {clean_url}: {exc}") from exc

    if response.status_code < 200 or response.status_code >= 300:
        raise RuntimeError(f"Fetching {response.url} returned HTTP {response.status_code}.")

    if len(response.content) > MAX_RESPONSE_BYTES:
        raise ValueError(
            f"Response size ({len(response.content)} bytes) exceeds "
            f"{MAX_RESPONSE_BYTES} byte limit."
        )

    raw_ct = response.headers.get("content-type", "")
    media_type = raw_ct.split(";", 1)[0].strip().lower()
    if media_type not in ALLOWED_CONTENT_TYPES:
        raise ValueError(f"Unsupported Content-Type {media_type or raw_ct!r}.")

    body = response.text
    title: str | None = None
    if media_type == "text/html":
        title, extracted = _extract_html_text(body)
    else:
        extracted = body.strip()

    text, truncated = _truncate_clean(extracted, clamped_max_chars)
    return {
        "ok": True,
        "url": str(response.url),
        "status_code": response.status_code,
        "content_type": media_type,
        "title": title,
        "text": text,
        "truncated": truncated,
        "char_count": len(text),
    }
