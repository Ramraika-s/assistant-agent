"""Visible multi-tab Playwright driver for Gemini & ChatGPT Web-LLM inference."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import os
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .chrome_manager import ChromeManager
from .registry import WebLlmRegistry, WebLlmSiteId

logger = logging.getLogger(__name__)

_PROMPT_PLACEHOLDER_RE = re.compile(r"ask|message|prompt|enter a prompt|anything", re.I)
_PROMPT_ROLE_NAME_RE = re.compile(r"prompt|message|ask|gemini|chatgpt|chat|anything", re.I)
_SEND_BUTTON_RE = re.compile(
    r"^(?:send|submit)(?:\s+(?:message|prompt))?$|send\s+message|submit\s+prompt",
    re.I,
)
_STOP_BUTTON_RE = re.compile(r"^stop(?:\s+(?:generating|response|streaming))?$", re.I)
_TRAILING_CHROME_LINE_RE = re.compile(
    r"^(?:copy(?:\s+code)?|good\s+response|bad\s+response|regenerate|"
    r"listen|share|thumbs\s+up|thumbs\s+down|retry|read\s+aloud)$",
    re.I,
)

_CAPTCHA_BODY_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"verify\s+you\s+are\s+human", re.I), "Human verification challenge detected."),
    (
        re.compile(r"checking\s+if\s+the\s+site\s+connection\s+is\s+secure", re.I),
        "Cloudflare security check detected.",
    ),
    (re.compile(r"i['’]?m\s+not\s+a\s+robot", re.I), "reCAPTCHA challenge detected."),
    (re.compile(r"unusual\s+traffic\s+from\s+your\s+computer", re.I), "Google anti-bot check."),
    (re.compile(r"just\s+a\s+moment\.{0,3}", re.I), "Cloudflare Turnstile challenge detected."),
)

_LOGIN_URL_FRAGMENTS: tuple[str, ...] = (
    "accounts.google.com",
    "/auth/login",
    "/login",
    "challenges.cloudflare.com",
)

_LOGIN_WALL_TEXT_RE = re.compile(
    r"\b(?:sign\s+in\s+to\s+continue|log\s+in\s+to\s+continue|log\s+in|sign\s+in|"
    r"create\s+an?\s+account|welcome\s+back)\b",
    re.I,
)

_RESPONSE_SELECTORS_BY_SITE: dict[WebLlmSiteId, str] = {
    "chatgpt": '[data-message-author-role="assistant"], article[data-testid^="conversation-turn-"]',
    "gemini": "model-response, .model-response-text, [data-response-id], message-content",
}


class WebLlmDriverError(RuntimeError):
    """Base error raised by the Playwright Web-LLM driver."""


class WebLlmChromeMissingError(WebLlmDriverError):
    """Raised when branded Google Chrome is not installed."""


class WebLlmNotInitializedError(WebLlmDriverError):
    """Raised when Chrome first-run initialization handshake has not completed."""


class WebLlmNeedsHumanError(WebLlmDriverError):
    """Raised when a site presents a CAPTCHA or mandatory login wall."""

    def __init__(self, site: WebLlmSiteId, reason: str) -> None:
        self.site: WebLlmSiteId = site
        self.reason = reason
        super().__init__(f"{site}: {reason}")


class WebLlmUnavailableError(WebLlmDriverError):
    """Raised when no enabled Web-LLM site can complete a query."""


@dataclass(frozen=True, slots=True)
class WebLlmQueryResult:
    """Completed Web-LLM response payload from a single isolated tab."""

    site: WebLlmSiteId
    content: str
    latency_ms: int
    url: str


def clean_extracted_response(raw_text: str) -> str:
    """Strip trailing UI chrome labels while preserving genuine Markdown prose."""
    if not raw_text:
        return ""
    lines = raw_text.replace("\r\n", "\n").split("\n")
    while lines and not lines[-1].strip():
        lines.pop()
    while lines and _TRAILING_CHROME_LINE_RE.fullmatch(lines[-1].strip()):
        lines.pop()
        while lines and not lines[-1].strip():
            lines.pop()
    return "\n".join(lines).strip()


def _find_editable_in_ax_tree(node: Any) -> tuple[str, str] | None:
    """DFS an accessibility snapshot dict for a textbox/combobox node."""
    if not isinstance(node, dict):
        return None
    role = str(node.get("role") or "").strip().lower()
    name = str(node.get("name") or "").strip()
    if role in {"textbox", "combobox"}:
        return role, name
    for child in node.get("children") or ():
        hit = _find_editable_in_ax_tree(child)
        if hit is not None:
            return hit
    return None


async def _default_playwright_factory() -> Any:
    from playwright.async_api import async_playwright

    return await async_playwright().start()


async def _locator_is_visible(locator: Any) -> bool:
    try:
        count = await locator.count()
        if count <= 0:
            return False
        first = locator.first
        return bool(await first.is_visible())
    except Exception:
        return False


async def _safe_page_url(page: Any) -> str:
    try:
        url = page.url
        return str(url or "")
    except Exception:
        return ""


async def _safe_page_title(page: Any) -> str:
    try:
        title = await page.title()
        return str(title or "")
    except Exception:
        return ""


async def _safe_body_text(page: Any) -> str:
    try:
        loc = page.locator("body")
        if await loc.count() > 0:
            txt = await loc.first.inner_text()
            return str(txt or "")
    except Exception:
        pass
    try:
        txt = await page.evaluate("() => document.body ? document.body.innerText : ''")
        return str(txt or "")
    except Exception:
        return ""


class WebLlmDriver:
    """Manages a persistent visible Google Chrome context with bounded parallel query tabs."""

    def __init__(
        self,
        *,
        runtime_dir: Path,
        registry: WebLlmRegistry,
        chrome_manager: ChromeManager,
        playwright_factory: Callable[[], Any] | None = None,
        clock: Callable[[], float] | None = None,
        idle_check_interval_seconds: float = 15.0,
        poll_interval_seconds: float = 0.25,
        stability_seconds: float = 1.5,
        max_wait_seconds: float = 120.0,
    ) -> None:
        self.runtime_dir = runtime_dir.resolve(strict=False)
        self.registry = registry
        self.chrome_manager = chrome_manager
        self._playwright_factory = playwright_factory or _default_playwright_factory
        self._clock = clock or time.monotonic
        self._idle_check_interval_seconds = max(0.05, float(idle_check_interval_seconds))
        self._poll_interval_seconds = max(0.01, float(poll_interval_seconds))
        self._stability_seconds = max(0.05, float(stability_seconds))
        self._max_wait_seconds = max(1.0, float(max_wait_seconds))

        self._context_lock = asyncio.Lock()
        self._playwright: Any = None
        self._context: Any = None
        self._anchor_page: Any = None
        self._handoff_pages: dict[WebLlmSiteId, Any] = {}
        self._init_pages: dict[WebLlmSiteId, Any] = {}
        self._active_queries = 0
        self._last_activity = self._clock()
        self._watchdog_task: asyncio.Task[None] | None = None
        self._semaphore_limit = max(1, self.registry.get_config().max_concurrent_tabs)
        self._tab_semaphore = asyncio.Semaphore(self._semaphore_limit)

    @property
    def profile_dir(self) -> Path:
        """Return resolved persistent Chrome user-data directory for Web-LLM."""
        return (self.runtime_dir / "browser-profiles" / "web_llm").resolve(strict=False)

    @property
    def is_browser_open(self) -> bool:
        """Return True if the persistent Chrome browser context is currently open."""
        return self._context is not None

    @property
    def active_tabs(self) -> int:
        """Return number of currently running query tabs plus open handoff/setup tabs."""
        open_extra: set[int] = set()
        for p in (*self._handoff_pages.values(), *self._init_pages.values()):
            if p is not None and not self._is_page_closed(p):
                open_extra.add(id(p))
        return self._active_queries + len(open_extra)

    @staticmethod
    def _is_page_closed(page: Any) -> bool:
        try:
            fn = getattr(page, "is_closed", None)
            return bool(fn()) if callable(fn) else False
        except Exception:
            return True

    def _touch_activity(self) -> None:
        self._last_activity = self._clock()

    def _ensure_watchdog_started(self) -> None:
        if self._watchdog_task is not None and not self._watchdog_task.done():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._watchdog_task = loop.create_task(
            self._idle_watchdog_loop(),
            name="web-llm-idle-watchdog",
        )

    async def _idle_watchdog_loop(self) -> None:
        try:
            while self._context is not None:
                await asyncio.sleep(self._idle_check_interval_seconds)
                if self._context is None:
                    return
                cfg = self.registry.get_config()
                if not cfg.needs_chrome_init and self._init_pages:
                    await self._close_init_pages()
                idle_elapsed = self._clock() - self._last_activity
                if (
                    idle_elapsed >= float(cfg.idle_close_seconds)
                    and self._active_queries == 0
                    and not cfg.needs_chrome_init
                    and not self.registry.any_site_needs_human_login()
                ):
                    await self.close_browser()
                    return
        except asyncio.CancelledError:
            raise

    async def _ensure_context(self) -> Any:
        async with self._context_lock:
            if self._context is not None:
                self._touch_activity()
                self._ensure_watchdog_started()
                return self._context

            chrome_exe = self.chrome_manager.resolve_chrome_executable()
            if chrome_exe is None:
                raise WebLlmChromeMissingError(
                    "Google Chrome is not installed. Install Chrome or click "
                    "'Install Chrome' in APIs -> Web-LLM."
                )

            pdir = self.profile_dir
            pdir.mkdir(parents=True, exist_ok=True)
            os.chmod(pdir, 0o700)

            pw = await self._playwright_factory()
            try:
                ctx = await pw.chromium.launch_persistent_context(
                    user_data_dir=str(pdir),
                    executable_path=str(chrome_exe),
                    headless=False,
                    no_viewport=True,
                    chromium_sandbox=True,
                    ignore_default_args=["--enable-automation"],
                )
            except Exception:
                with contextlib.suppress(Exception):
                    await pw.stop()
                raise

            add_init_fn = getattr(ctx, "add_init_script", None)
            if callable(add_init_fn):
                await add_init_fn(
                    "if (navigator.webdriver === true) {"
                    " Object.defineProperty(navigator, 'webdriver', { get: () => undefined });"
                    " }"
                )

            self._playwright = pw
            self._context = ctx

            pages = list(getattr(ctx, "pages", []) or [])
            if pages:
                self._anchor_page = pages[0]
            else:
                self._anchor_page = await ctx.new_page()

            anchor_url = await _safe_page_url(self._anchor_page)
            if anchor_url != "about:blank":
                with contextlib.suppress(Exception):
                    await self._anchor_page.goto("about:blank")

            self._touch_activity()
            self._ensure_watchdog_started()
            return self._context

    async def _find_existing_setup_page(
        self,
        ctx: Any,
        site: WebLlmSiteId,
        target_url: str,
    ) -> Any | None:
        existing = self._init_pages.get(site)
        if existing is not None and not self._is_page_closed(existing):
            return existing
        handoff = self._handoff_pages.get(site)
        if handoff is not None and not self._is_page_closed(handoff):
            return handoff
        target_low = target_url.rstrip("/").lower()
        site_host = "gemini.google.com" if site == "gemini" else "chatgpt.com"
        for page in list(getattr(ctx, "pages", []) or []):
            if page is self._anchor_page or self._is_page_closed(page):
                continue
            url = (await _safe_page_url(page)).rstrip("/").lower()
            if url == target_low or url.startswith(f"{target_low}/") or site_host in url:
                return page
        return None

    async def _close_init_pages(self) -> None:
        init_map = dict(self._init_pages)
        self._init_pages.clear()
        if not init_map:
            return

        cfg = self.registry.get_config()
        handoff_ids = {id(p) for p in self._handoff_pages.values()}

        survivor: Any = None
        if (
            self._anchor_page is not None
            and not self._is_page_closed(self._anchor_page)
            and id(self._anchor_page) not in handoff_ids
        ):
            survivor = self._anchor_page
        else:
            other_site: WebLlmSiteId = "chatgpt" if cfg.default_provider == "gemini" else "gemini"
            for site in (cfg.default_provider, other_site):
                candidate = init_map.get(site)
                if (
                    candidate is not None
                    and not self._is_page_closed(candidate)
                    and id(candidate) not in handoff_ids
                ):
                    survivor = candidate
                    break

        if survivor is not None and not self._is_page_closed(survivor):
            if (await _safe_page_url(survivor)) != "about:blank":
                with contextlib.suppress(Exception):
                    await survivor.goto("about:blank")
            self._anchor_page = survivor

        for page in init_map.values():
            if page is None or page is survivor or id(page) in handoff_ids:
                continue
            if not self._is_page_closed(page):
                with contextlib.suppress(Exception):
                    await page.close()

    async def open_init_window(self) -> Path:
        """Launch visible Chrome on the web_llm profile and open Gemini & ChatGPT setup tabs."""
        chrome_exe = self.chrome_manager.resolve_chrome_executable()
        if chrome_exe is None:
            raise WebLlmChromeMissingError(
                "Google Chrome is not installed. Install Chrome before running first-run setup."
            )
        self.registry.mark_open_init()
        ctx = await self._ensure_context()
        cfg = self.registry.get_config()
        default_site: WebLlmSiteId = cfg.default_provider
        other_site: WebLlmSiteId = "chatgpt" if default_site == "gemini" else "gemini"
        url_by_site: dict[WebLlmSiteId, str] = {
            "gemini": (
                cfg.providers["gemini"].url
                if "gemini" in cfg.providers
                else "https://gemini.google.com/app"
            ),
            "chatgpt": (
                cfg.providers["chatgpt"].url
                if "chatgpt" in cfg.providers
                else "https://chatgpt.com"
            ),
        }

        for site in (default_site, other_site):
            target_url = url_by_site[site]
            existing = await self._find_existing_setup_page(ctx, site, target_url)
            if existing is not None:
                self._init_pages[site] = existing
                continue

            if (
                site == default_site
                and self._anchor_page is not None
                and not self._is_page_closed(self._anchor_page)
                and (await _safe_page_url(self._anchor_page)) == "about:blank"
            ):
                page = self._anchor_page
            else:
                page = await ctx.new_page()

            self._init_pages[site] = page
            with contextlib.suppress(Exception):
                await page.goto(target_url, wait_until="domcontentloaded")

        default_page = self._init_pages.get(default_site)
        if default_page is not None and not self._is_page_closed(default_page):
            with contextlib.suppress(Exception):
                await default_page.bring_to_front()
        elif self._anchor_page is not None and not self._is_page_closed(self._anchor_page):
            with contextlib.suppress(Exception):
                await self._anchor_page.bring_to_front()

        self._touch_activity()
        return self.profile_dir

    async def complete_init(self) -> None:
        """Mark first-run setup complete and close leftover setup tabs."""
        self.registry.mark_complete_init()
        await self._close_init_pages()
        self._touch_activity()

    async def focus_window(self) -> bool:
        """Bring the visible Chrome window (preferring any human-handoff tab) to front."""
        if self._context is None:
            return False
        for site in ("gemini", "chatgpt"):
            page = self._handoff_pages.get(site)  # type: ignore[arg-type]
            if page is not None and not self._is_page_closed(page):
                with contextlib.suppress(Exception):
                    await page.bring_to_front()
                self._touch_activity()
                return True
        cfg = self.registry.get_config()
        other_site: WebLlmSiteId = "chatgpt" if cfg.default_provider == "gemini" else "gemini"
        for site in (cfg.default_provider, other_site):
            page = self._init_pages.get(site)
            if page is not None and not self._is_page_closed(page):
                with contextlib.suppress(Exception):
                    await page.bring_to_front()
                self._touch_activity()
                return True
        if self._anchor_page is not None and not self._is_page_closed(self._anchor_page):
            with contextlib.suppress(Exception):
                await self._anchor_page.bring_to_front()
            self._touch_activity()
            return True
        return False

    async def close_browser(self) -> None:
        """Close the visible Chrome context and Playwright instance cleanly."""
        async with self._context_lock:
            self._handoff_pages.clear()
            self._init_pages.clear()
            self._anchor_page = None
            ctx = self._context
            pw = self._playwright
            self._context = None
            self._playwright = None
            if ctx is not None:
                with contextlib.suppress(Exception):
                    await ctx.close()
            if pw is not None:
                with contextlib.suppress(Exception):
                    await pw.stop()

    async def aclose(self) -> None:
        """Cancel idle watchdog and shut down any open Chrome context cleanly."""
        task = self._watchdog_task
        self._watchdog_task = None
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        await self.close_browser()

    def resume_site(self, site: str) -> dict[str, Any]:
        """Clear human-handoff state for a provider after user intervention."""
        clean = site.strip().lower()
        if clean in {"gemini", "chatgpt"}:
            site_id: WebLlmSiteId = "chatgpt" if clean == "chatgpt" else "gemini"
            self._handoff_pages.pop(site_id, None)
        return self.registry.resume_site(site)

    async def _detect_captcha_or_login_wall(
        self,
        page: Any,
        *,
        textbox_present: bool,
    ) -> str | None:
        """Return a human-action reason string if CAPTCHA or login wall blocks the tab."""
        url = (await _safe_page_url(page)).lower()
        for frag in _LOGIN_URL_FRAGMENTS:
            if frag in url:
                return f"Authentication or challenge redirect detected ({frag})."

        for selector, msg in (
            ('iframe[src*="turnstile"]', "Cloudflare Turnstile challenge detected."),
            ('iframe[src*="recaptcha"]', "Google reCAPTCHA challenge detected."),
            (".cf-turnstile", "Cloudflare Turnstile challenge detected."),
            (".g-recaptcha", "Google reCAPTCHA challenge detected."),
        ):
            try:
                if await page.locator(selector).count() > 0:
                    return msg
            except Exception:
                pass

        title = await _safe_page_title(page)
        body = await _safe_body_text(page)
        combined = f"{title}\n{body}"
        for pat, reason in _CAPTCHA_BODY_PATTERNS:
            if pat.search(combined):
                return reason

        if not textbox_present and _LOGIN_WALL_TEXT_RE.search(combined):
            return "Sign-in / login wall detected; please sign in inside the visible Chrome tab."

        return None

    async def _locate_prompt_textbox(self, page: Any) -> Any | None:
        """Locate the prompt textbox using semantic ARIA locators + AX-tree fallback."""
        candidates = (
            page.get_by_role("textbox", name=_PROMPT_ROLE_NAME_RE),
            page.get_by_role("textbox"),
            page.get_by_placeholder(_PROMPT_PLACEHOLDER_RE),
            page.locator('[contenteditable="true"][role="textbox"], [contenteditable="true"]'),
        )
        for loc in candidates:
            if await _locator_is_visible(loc):
                return loc.first

        # Accessibility-tree snapshot fallback when primary role locators miss
        ax_obj = getattr(page, "accessibility", None)
        snapshot_fn = getattr(ax_obj, "snapshot", None)
        if callable(snapshot_fn):
            try:
                snapshot = await snapshot_fn()
            except Exception:
                snapshot = None
            hit = _find_editable_in_ax_tree(snapshot)
            if hit is not None:
                role, name = hit
                if name:
                    by_role = page.get_by_role(role, name=name)
                    if await _locator_is_visible(by_role):
                        return by_role.first
                    by_label = page.get_by_label(name)
                    if await _locator_is_visible(by_label):
                        return by_label.first
                by_role_plain = page.get_by_role(role)
                if await _locator_is_visible(by_role_plain):
                    return by_role_plain.first

        return None

    async def _submit_prompt(self, page: Any, textbox: Any, prompt: str) -> None:
        """Fill prompt into semantic textbox and submit via Send button or Enter."""
        with contextlib.suppress(Exception):
            await textbox.click()
        try:
            await textbox.fill(prompt)
        except Exception:
            await page.keyboard.insert_text(prompt)

        send_btn = page.get_by_role("button", name=_SEND_BUTTON_RE)
        try:
            if await _locator_is_visible(send_btn):
                btn = send_btn.first
                is_disabled = False
                is_disabled_fn = getattr(btn, "is_disabled", None)
                if callable(is_disabled_fn):
                    is_disabled = bool(await is_disabled_fn())
                if not is_disabled:
                    await btn.click()
                    return
        except Exception:
            pass
        await textbox.press("Enter")

    async def _scroll_newest_response(self, page: Any, newest: Any) -> None:
        with contextlib.suppress(Exception):
            fn = getattr(newest, "scroll_into_view_if_needed", None)
            if callable(fn):
                await fn()
        with contextlib.suppress(Exception):
            eval_fn = getattr(page, "evaluate", None)
            if callable(eval_fn):
                await eval_fn(
                    "() => { window.scrollTo(0, document.body ? document.body.scrollHeight : 0); }"
                )

    async def _wait_for_response(
        self,
        *,
        site: WebLlmSiteId,
        page: Any,
        resp_locator: Any,
        before_count: int,
    ) -> str:
        """Wait for a new assistant response to stream to completion without stale reads."""
        start = self._clock()
        last_sig: tuple[int, str] | None = None
        stable_since: float | None = None

        while True:
            now = self._clock()
            if now - start > self._max_wait_seconds:
                raise WebLlmDriverError(
                    f"{site}: timed out waiting {self._max_wait_seconds:.0f}s for completion."
                )

            current_count = int(await resp_locator.count())
            if current_count <= before_count:
                challenge = await self._detect_captcha_or_login_wall(page, textbox_present=True)
                if challenge is not None:
                    raise WebLlmNeedsHumanError(site, challenge)
                await asyncio.sleep(self._poll_interval_seconds)
                continue

            newest = resp_locator.nth(current_count - 1)
            await self._scroll_newest_response(page, newest)

            raw_text = ""
            try:
                raw_text = str(await newest.inner_text() or "")
            except Exception:
                with contextlib.suppress(Exception):
                    raw_text = str(await newest.text_content() or "")

            stop_btn = page.get_by_role("button", name=_STOP_BUTTON_RE)
            is_generating = await _locator_is_visible(stop_btn)

            digest = hashlib.sha256(raw_text.encode("utf-8")).hexdigest()
            sig = (len(raw_text), digest)

            if not is_generating and raw_text.strip():
                if sig == last_sig and stable_since is not None:
                    if (now - stable_since) >= self._stability_seconds:
                        cleaned = clean_extracted_response(raw_text)
                        if cleaned:
                            return cleaned
                else:
                    last_sig = sig
                    stable_since = now
            else:
                last_sig = sig
                stable_since = now

            await asyncio.sleep(self._poll_interval_seconds)

    async def _run_single_tab_query(
        self,
        *,
        site: WebLlmSiteId,
        target_url: str,
        prompt: str,
    ) -> WebLlmQueryResult:
        """Execute a single isolated-tab query on one Web-LLM provider."""
        ctx = await self._ensure_context()
        page = await ctx.new_page()
        keep_tab_open = False
        self._active_queries += 1
        t0 = self._clock()

        try:
            await page.goto(target_url, wait_until="domcontentloaded")

            textbox = await self._locate_prompt_textbox(page)
            challenge = await self._detect_captcha_or_login_wall(
                page, textbox_present=textbox is not None
            )
            if challenge is not None:
                keep_tab_open = True
                self.registry.mark_site_needs_human_login(site, error=challenge)
                self._handoff_pages[site] = page
                with contextlib.suppress(Exception):
                    await page.bring_to_front()
                raise WebLlmNeedsHumanError(site, challenge)

            if textbox is None:
                # Brief wait for hydrated SPA textbox before concluding unavailable
                for _ in range(10):
                    await asyncio.sleep(self._poll_interval_seconds)
                    textbox = await self._locate_prompt_textbox(page)
                    if textbox is not None:
                        break
                    challenge = await self._detect_captcha_or_login_wall(
                        page, textbox_present=False
                    )
                    if challenge is not None:
                        keep_tab_open = True
                        self.registry.mark_site_needs_human_login(site, error=challenge)
                        self._handoff_pages[site] = page
                        with contextlib.suppress(Exception):
                            await page.bring_to_front()
                        raise WebLlmNeedsHumanError(site, challenge)

            if textbox is None:
                raise WebLlmDriverError(f"{site}: prompt textbox not found on {target_url}")

            resp_selector = _RESPONSE_SELECTORS_BY_SITE[site]
            resp_locator = page.locator(resp_selector)
            before_count = int(await resp_locator.count())

            await self._submit_prompt(page, textbox, prompt)
            try:
                content = await self._wait_for_response(
                    site=site,
                    page=page,
                    resp_locator=resp_locator,
                    before_count=before_count,
                )
            except WebLlmNeedsHumanError as exc:
                keep_tab_open = True
                self.registry.mark_site_needs_human_login(site, error=exc.reason)
                self._handoff_pages[site] = page
                with contextlib.suppress(Exception):
                    await page.bring_to_front()
                raise

            elapsed_ms = max(0, int((self._clock() - t0) * 1000))
            self.registry.mark_site_healthy(site)
            return WebLlmQueryResult(
                site=site,
                content=content,
                latency_ms=elapsed_ms,
                url=target_url,
            )
        finally:
            self._active_queries = max(0, self._active_queries - 1)
            self._touch_activity()
            if not keep_tab_open:
                with contextlib.suppress(Exception):
                    await page.close()

    def _candidate_sites(
        self, preferred_site: WebLlmSiteId | None = None
    ) -> list[tuple[WebLlmSiteId, str]]:
        cfg = self.registry.get_config()
        first: WebLlmSiteId = preferred_site or cfg.default_provider
        second: WebLlmSiteId = "chatgpt" if first == "gemini" else "gemini"
        ordered: list[tuple[WebLlmSiteId, str]] = []
        for site in (first, second):
            if site not in cfg.providers:
                continue
            p_cfg = cfg.providers[site]
            if not p_cfg.enabled:
                continue
            if not self.registry.is_site_healthy(site):
                continue
            ordered.append((site, p_cfg.url))
        return ordered

    def is_ready(self) -> tuple[bool, str | None]:
        """Return (ready, reason_if_not_ready) for automatic or @web_llm routing."""
        cfg = self.registry.get_config()
        if not cfg.enabled:
            return False, "Web-LLM is disabled in APIs settings."
        if not self.chrome_manager.is_chrome_installed():
            return False, "Google Chrome is not installed."
        if not cfg.chrome_initialized or cfg.needs_chrome_init:
            return False, "Chrome first-run initialization has not been completed."
        if not self._candidate_sites():
            return False, "No Web-LLM providers are enabled and healthy."
        return True, None

    async def query(
        self,
        prompt: str,
        *,
        preferred_site: WebLlmSiteId | None = None,
    ) -> WebLlmQueryResult:
        """Query an enabled, healthy Web-LLM site in an isolated tab with automatic failover."""
        clean_prompt = (prompt or "").strip()
        if not clean_prompt:
            raise ValueError("Web-LLM query requires a non-empty prompt.")

        cfg = self.registry.get_config()
        if not cfg.enabled:
            raise WebLlmUnavailableError("Web-LLM is disabled in APIs settings.")
        if not self.chrome_manager.is_chrome_installed():
            raise WebLlmChromeMissingError("Google Chrome is not installed.")
        if not cfg.chrome_initialized or cfg.needs_chrome_init:
            raise WebLlmNotInitializedError(
                "Google Chrome first-run initialization has not been completed."
            )
        if self._init_pages:
            await self._close_init_pages()

        candidates = self._candidate_sites(preferred_site=preferred_site)
        if not candidates:
            raise WebLlmUnavailableError("No Web-LLM providers are currently enabled and healthy.")

        if cfg.max_concurrent_tabs != self._semaphore_limit and self._active_queries == 0:
            self._semaphore_limit = max(1, cfg.max_concurrent_tabs)
            self._tab_semaphore = asyncio.Semaphore(self._semaphore_limit)

        errors: list[str] = []
        last_human_err: WebLlmNeedsHumanError | None = None
        for site, url in candidates:
            try:
                async with self._tab_semaphore:
                    return await self._run_single_tab_query(
                        site=site,
                        target_url=url,
                        prompt=clean_prompt,
                    )
            except asyncio.CancelledError:
                raise
            except WebLlmNeedsHumanError as exc:
                last_human_err = exc
                errors.append(str(exc))
                continue
            except WebLlmDriverError as exc:
                self.registry.mark_site_cooling_down(site, error=str(exc))
                errors.append(str(exc))
                continue
            except Exception as exc:
                msg = f"{site}: {exc}"
                self.registry.mark_site_cooling_down(site, error=msg)
                errors.append(msg)
                continue

        if last_human_err is not None and len(errors) == 1:
            raise last_human_err
        raise WebLlmUnavailableError("All enabled Web-LLM providers failed: " + "; ".join(errors))
