"""Hermetic unit tests for ChromeManager, WebLlmRegistry, and Playwright WebLlmDriver."""

from __future__ import annotations

import asyncio
import json
import os
import stat
from pathlib import Path
from typing import Any

import httpx
import pytest

from assistant_agent.web_llm import (
    ChromeManager,
    WebLlmDriver,
    WebLlmNeedsHumanError,
    WebLlmRegistry,
    WebLlmUnavailableError,
    clean_extracted_response,
)


class _MutableClock:
    def __init__(self, start: float = 1000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class _FakeElementHandle:
    def __init__(
        self,
        *,
        visible: bool = True,
        text: str = "",
        disabled: bool = False,
        on_fill: Any = None,
        on_press: Any = None,
        on_click: Any = None,
        on_scroll: Any = None,
    ) -> None:
        self._visible = visible
        self._text = text
        self._disabled = disabled
        self._on_fill = on_fill
        self._on_press = on_press
        self._on_click = on_click
        self._on_scroll = on_scroll

    async def is_visible(self) -> bool:
        return self._visible

    async def is_disabled(self) -> bool:
        return self._disabled

    async def click(self) -> None:
        if self._on_click is not None:
            self._on_click()

    async def fill(self, value: str) -> None:
        if self._on_fill is not None:
            self._on_fill(value)

    async def press(self, key: str) -> None:
        if self._on_press is not None:
            self._on_press(key)

    async def inner_text(self) -> str:
        return self._text

    async def text_content(self) -> str:
        return self._text

    async def scroll_into_view_if_needed(self) -> None:
        if self._on_scroll is not None:
            self._on_scroll()


class _FakeLocator:
    def __init__(self, items_fn: Any) -> None:
        self._items_fn = items_fn

    async def count(self) -> int:
        return len(self._items_fn())

    @property
    def first(self) -> _FakeElementHandle:
        items = self._items_fn()
        return items[0] if items else _FakeElementHandle(visible=False)

    def nth(self, idx: int) -> _FakeElementHandle:
        items = self._items_fn()
        return items[idx]


class _FakeAccessibility:
    def __init__(self, snapshot_data: dict[str, Any] | None = None) -> None:
        self._snapshot = snapshot_data

    async def snapshot(self) -> dict[str, Any] | None:
        return self._snapshot


class _FakeKeyboard:
    def __init__(self, on_insert: Any = None) -> None:
        self._on_insert = on_insert

    async def insert_text(self, text: str) -> None:
        if self._on_insert is not None:
            self._on_insert(text)


class _FakePage:
    def __init__(self, context: _FakeBrowserContext, site_behaviors: dict[str, Any]) -> None:
        self._ctx = context
        self._behaviors = site_behaviors
        self.url = "about:blank"
        self._title = ""
        self._body_text = ""
        self._closed = False
        self.brought_to_front = 0
        self.visited_urls: list[str] = []
        self.scroll_calls = 0
        self.submitted_prompts: list[str] = []
        self._preexisting_responses: list[str] = []
        self._stream_chunks: list[str] = []
        self._poll_step = 0
        self._stop_visible_polls = 0
        self._use_ax_fallback = False
        self._captcha_text: str | None = None
        self._has_turnstile_iframe = False
        self._login_wall = False
        self._site_key = ""
        self.accessibility = _FakeAccessibility(None)
        self.keyboard = _FakeKeyboard(on_insert=self._handle_fill)

    def is_closed(self) -> bool:
        return self._closed

    async def close(self) -> None:
        self._closed = True
        if self in self._ctx.pages:
            self._ctx.pages.remove(self)

    async def bring_to_front(self) -> None:
        self.brought_to_front += 1

    async def title(self) -> str:
        return self._title

    async def evaluate(self, _script: str) -> Any:
        self.scroll_calls += 1
        return None

    async def goto(self, url: str, **_kwargs: Any) -> None:
        self.visited_urls.append(url)
        self.url = url
        if url == "about:blank":
            return
        behavior = self._behaviors.get(url, {})
        self._site_key = url
        if behavior.get("redirect_url"):
            self.url = behavior["redirect_url"]
        self._title = behavior.get("title", "")
        self._body_text = behavior.get("body_text", "")
        self._preexisting_responses = list(behavior.get("preexisting_responses", []))
        self._stream_chunks = list(behavior.get("stream_chunks", ["Mock reply"]))
        self._stop_visible_polls = int(behavior.get("stop_visible_polls", 0))
        self._use_ax_fallback = bool(behavior.get("use_ax_fallback", False))
        self._captcha_text = behavior.get("captcha_text")
        self._has_turnstile_iframe = bool(behavior.get("has_turnstile_iframe", False))
        self._login_wall = bool(behavior.get("login_wall", False))
        if self._use_ax_fallback:
            self.accessibility = _FakeAccessibility(
                {
                    "role": "WebArea",
                    "children": [{"role": "textbox", "name": "AX Prompt Input"}],
                }
            )

    def _handle_fill(self, text: str) -> None:
        self.submitted_prompts.append(text)

    def _handle_submit(self) -> None:
        self._poll_step = 0

    def _response_items(self) -> list[_FakeElementHandle]:
        items = [_FakeElementHandle(visible=True, text=t) for t in self._preexisting_responses]
        if self.submitted_prompts:
            self._poll_step += 1
            idx = min(len(self._stream_chunks) - 1, max(0, self._poll_step - 1))
            text = self._stream_chunks[idx] if self._stream_chunks else ""
            if callable(self._behaviors.get(self.url, {}).get("format_reply")):
                text = self._behaviors[self.url]["format_reply"](self.submitted_prompts[-1], idx)

            def _on_scroll() -> None:
                self.scroll_calls += 1

            items.append(_FakeElementHandle(visible=True, text=text, on_scroll=_on_scroll))
        return items

    def get_by_role(self, role: str, name: Any = None) -> _FakeLocator:
        def _items() -> list[_FakeElementHandle]:
            if role == "textbox":
                if self._captcha_text or self._login_wall:
                    return []
                if self._use_ax_fallback:
                    if name == "AX Prompt Input":
                        return [
                            _FakeElementHandle(
                                visible=True,
                                on_fill=self._handle_fill,
                                on_press=lambda _k: self._handle_submit(),
                            )
                        ]
                    return []
                return [
                    _FakeElementHandle(
                        visible=True,
                        on_fill=self._handle_fill,
                        on_press=lambda _k: self._handle_submit(),
                    )
                ]
            if role == "button":
                name_str = name.pattern if hasattr(name, "pattern") else str(name or "")
                if "send" in name_str.lower():
                    if self._captcha_text or self._login_wall:
                        return []
                    return [_FakeElementHandle(visible=True, on_click=self._handle_submit)]
                if "stop" in name_str.lower():
                    if self.submitted_prompts and self._poll_step <= self._stop_visible_polls:
                        return [_FakeElementHandle(visible=True)]
                    return []
            return []

        return _FakeLocator(_items)

    def get_by_placeholder(self, _pattern: Any) -> _FakeLocator:
        return _FakeLocator(lambda: [])

    def get_by_label(self, _name: str) -> _FakeLocator:
        return _FakeLocator(lambda: [])

    def locator(self, selector: str) -> _FakeLocator:
        if selector == "body":
            text = self._captcha_text or (
                "Sign in to continue" if self._login_wall else self._body_text
            )
            return _FakeLocator(lambda: [_FakeElementHandle(visible=True, text=text)])
        if "turnstile" in selector and self._has_turnstile_iframe:
            return _FakeLocator(lambda: [_FakeElementHandle(visible=True)])
        if "assistant" in selector or "model-response" in selector:
            return _FakeLocator(self._response_items)
        return _FakeLocator(lambda: [])


class _FakeBrowserContext:
    def __init__(self, site_behaviors: dict[str, Any], launch_kwargs: dict[str, Any]) -> None:
        self.site_behaviors = site_behaviors
        self.launch_kwargs = launch_kwargs
        self.init_scripts: list[str] = []
        self.pages: list[_FakePage] = []
        self.all_created_pages: list[_FakePage] = []
        self.closed = False
        initial = _FakePage(self, site_behaviors)
        self.pages.append(initial)
        self.all_created_pages.append(initial)

    async def add_init_script(self, script: str) -> None:
        self.init_scripts.append(script)

    async def new_page(self) -> _FakePage:
        page = _FakePage(self, self.site_behaviors)
        self.pages.append(page)
        self.all_created_pages.append(page)
        return page

    async def close(self) -> None:
        self.closed = True
        for p in list(self.pages):
            await p.close()


class _FakePlaywrightRuntime:
    def __init__(self, site_behaviors: dict[str, Any]) -> None:
        self.site_behaviors = site_behaviors
        self.launch_calls: list[dict[str, Any]] = []
        self.contexts: list[_FakeBrowserContext] = []
        self.stopped = False

        class _Chromium:
            def __init__(self, outer: _FakePlaywrightRuntime) -> None:
                self._outer = outer

            async def launch_persistent_context(self, **kwargs: Any) -> _FakeBrowserContext:
                self._outer.launch_calls.append(dict(kwargs))
                ctx = _FakeBrowserContext(self._outer.site_behaviors, kwargs)
                self._outer.contexts.append(ctx)
                return ctx

        self.chromium = _Chromium(self)

    async def stop(self) -> None:
        self.stopped = True


@pytest.mark.anyio
async def test_chrome_resolution_order_mocked_rpm_install_and_init_handshake(
    tmp_path: Path,
) -> None:
    vault_path = tmp_path / "runtime" / "credentials" / "web_llm.json"
    reg = WebLlmRegistry(vault_path)

    # Strict 0600 vault permissions on creation
    mode = stat.S_IMODE(os.stat(vault_path).st_mode)
    assert mode == 0o600
    assert reg.get_config().enabled is False

    # 1. Neither system nor userspace Chrome exists -> chrome_installed=False (NO Chromium)
    cm_none = ChromeManager(
        repo_root=tmp_path,
        runtime_dir=tmp_path / "runtime",
        registry=reg,
        system_chrome_paths=(tmp_path / "missing-sys-chrome",),
        which_fn=lambda _name: None,
    )
    assert cm_none.resolve_chrome_executable() is None
    assert cm_none.is_chrome_installed() is False

    # Even if a fake playwright chromium dir exists, ChromeManager must NEVER use it
    (tmp_path / "runtime" / "playwright-browsers" / "chromium-123").mkdir(parents=True)
    assert cm_none.resolve_chrome_executable() is None

    # 2. Mocked RPM download + rpm2cpio userspace extraction
    downloaded_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        downloaded_urls.append(str(request.url))
        return httpx.Response(200, content=b"FAKE_RPM_BYTES")

    extracted_rpms: list[Path] = []

    async def fake_extractor(rpm_path: Path, extract_dir: Path) -> None:
        extracted_rpms.append(rpm_path)
        assert rpm_path.is_file()
        assert rpm_path.read_bytes() == b"FAKE_RPM_BYTES"
        target_bin = extract_dir / "opt" / "google" / "chrome" / "google-chrome"
        target_bin.parent.mkdir(parents=True, exist_ok=True)
        target_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        os.chmod(target_bin, 0o755)

    cm_install = ChromeManager(
        repo_root=tmp_path,
        runtime_dir=tmp_path / "runtime",
        registry=reg,
        transport=httpx.MockTransport(handler),
        system_chrome_paths=(tmp_path / "missing-sys-chrome",),
        which_fn=lambda _name: None,
        rpm_extractor=fake_extractor,
    )
    exe = await cm_install.install_chrome()
    assert downloaded_urls == [
        "https://dl.google.com/linux/direct/google-chrome-stable_current_x86_64.rpm"
    ]
    assert exe == cm_install.userspace_chrome_executable
    assert not extracted_rpms[0].exists()  # temp .rpm cleaned up
    assert cm_install.resolve_chrome_executable() == exe
    cfg_after_install = reg.get_config()
    assert cfg_after_install.downloaded_by_daemon is True
    assert cfg_after_install.needs_chrome_init is True
    assert cfg_after_install.chrome_initialized is False

    # 3. System Chrome takes precedence over userspace Chrome
    sys_chrome = tmp_path / "usr" / "bin" / "google-chrome-stable"
    sys_chrome.parent.mkdir(parents=True)
    sys_chrome.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    os.chmod(sys_chrome, 0o755)
    cm_sys = ChromeManager(
        repo_root=tmp_path,
        runtime_dir=tmp_path / "runtime",
        registry=reg,
        system_chrome_paths=(sys_chrome,),
        which_fn=lambda _name: None,
    )
    assert cm_sys.resolve_chrome_executable() == sys_chrome

    # 4. Init handshake: open_init sets needs_chrome_init=True; complete_init clears it
    reg.mark_open_init()
    assert reg.get_config().needs_chrome_init is True
    reg.mark_complete_init()
    final_cfg = reg.get_config()
    assert final_cfg.chrome_initialized is True
    assert final_cfg.needs_chrome_init is False


@pytest.mark.anyio
async def test_driver_direct_nav_anti_stale_streaming_scroll_anchor_and_idle_close(
    tmp_path: Path,
) -> None:
    runtime_dir = tmp_path / "runtime"
    reg = WebLlmRegistry(runtime_dir / "credentials" / "web_llm.json")
    reg.update_settings(enabled=True, default_provider="gemini", idle_close_seconds=300)
    reg.mark_complete_init()

    fake_chrome = tmp_path / "google-chrome-stable"
    fake_chrome.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    os.chmod(fake_chrome, 0o755)
    cm = ChromeManager(
        repo_root=tmp_path,
        runtime_dir=runtime_dir,
        registry=reg,
        system_chrome_paths=(fake_chrome,),
        which_fn=lambda _name: None,
    )

    behaviors = {
        "https://gemini.google.com/app": {
            "preexisting_responses": ["Stale old reply #1", "Stale old reply #2"],
            "stop_visible_polls": 2,
            "stream_chunks": [
                "Partial stream...",
                "Partial stream... complete answer.",
                "Partial stream... complete answer.\n\nCopy\nGood response",
                "Partial stream... complete answer.\n\nCopy\nGood response",
            ],
        },
        "https://chatgpt.com": {
            "use_ax_fallback": True,
            "preexisting_responses": ["Old ChatGPT turn"],
            "stop_visible_polls": 1,
            "stream_chunks": [
                "ChatGPT via AX tree!\nShare\nRegenerate",
                "ChatGPT via AX tree!\nShare\nRegenerate",
            ],
        },
    }
    runtimes: list[_FakePlaywrightRuntime] = []

    async def pw_factory() -> _FakePlaywrightRuntime:
        rt = _FakePlaywrightRuntime(behaviors)
        runtimes.append(rt)
        return rt

    clock = _MutableClock(1000.0)
    driver = WebLlmDriver(
        runtime_dir=runtime_dir,
        registry=reg,
        chrome_manager=cm,
        playwright_factory=pw_factory,
        clock=clock,
        idle_check_interval_seconds=0.02,
        poll_interval_seconds=0.01,
        stability_seconds=0.02,
    )

    # Mock asyncio clock advancement isn't needed if stability uses clock(); advance clock in bg
    async def _advance_clock() -> None:
        for _ in range(30):
            await asyncio.sleep(0.01)
            clock.advance(0.05)

    adv_task = asyncio.create_task(_advance_clock())
    res_gem = await driver.query("Explain Wayland portals", preferred_site="gemini")
    await adv_task

    assert res_gem.site == "gemini"
    assert res_gem.content == "Partial stream... complete answer."
    assert len(runtimes) == 1
    launch = runtimes[0].launch_calls[0]
    assert launch["headless"] is False
    assert launch["no_viewport"] is True
    assert launch["chromium_sandbox"] is True
    assert "viewport" not in launch
    assert launch["executable_path"] == str(fake_chrome)
    assert launch["user_data_dir"] == str((runtime_dir / "browser-profiles" / "web_llm").resolve())
    launch_args = launch.get("args") or []
    assert "--no-sandbox" not in launch_args
    assert "--disable-blink-features=AutomationControlled" not in launch_args
    assert "--enable-automation" in launch["ignore_default_args"]

    ctx = runtimes[0].contexts[0]
    assert len(ctx.init_scripts) == 1
    assert "navigator.webdriver === true" in ctx.init_scripts[0]
    assert "undefined" in ctx.init_scripts[0]
    # Anchor page + 1 closed query page
    anchor_page, query_page = ctx.all_created_pages[0], ctx.all_created_pages[1]
    assert anchor_page.url == "about:blank"
    assert not anchor_page.is_closed()
    assert query_page.is_closed()
    assert query_page.visited_urls == ["https://gemini.google.com/app"]
    assert "?q=" not in query_page.visited_urls[0]
    assert "?prompt=" not in query_page.visited_urls[0]
    assert query_page.scroll_calls >= 1
    assert driver.is_browser_open is True

    # Test ChatGPT with AX-tree fallback & anti-stale-reply tracking
    adv_task2 = asyncio.create_task(_advance_clock())
    res_gpt = await driver.query("Hello ChatGPT", preferred_site="chatgpt")
    await adv_task2
    assert res_gpt.site == "chatgpt"
    assert res_gpt.content == "ChatGPT via AX tree!"
    gpt_page = ctx.all_created_pages[2]
    assert gpt_page.visited_urls == ["https://chatgpt.com"]
    assert gpt_page.is_closed()

    # Browser stays open with anchor tab until 5-min (300s) idle timeout
    assert driver.is_browser_open is True
    clock.advance(305.0)
    await asyncio.sleep(0.08)
    assert driver.is_browser_open is False
    assert ctx.closed is True
    await driver.aclose()


@pytest.mark.anyio
async def test_driver_parallel_multi_tab_cap_and_isolation(tmp_path: Path) -> None:
    runtime_dir = tmp_path / "runtime"
    reg = WebLlmRegistry(runtime_dir / "credentials" / "web_llm.json")
    reg.update_settings(enabled=True, default_provider="gemini", max_concurrent_tabs=4)
    reg.mark_complete_init()

    fake_chrome = tmp_path / "google-chrome"
    fake_chrome.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    os.chmod(fake_chrome, 0o755)
    cm = ChromeManager(
        repo_root=tmp_path,
        runtime_dir=runtime_dir,
        registry=reg,
        system_chrome_paths=(fake_chrome,),
        which_fn=lambda _name: None,
    )

    behaviors = {
        "https://gemini.google.com/app": {
            "stop_visible_polls": 1,
            "format_reply": lambda prompt, _step: f"reply-for:{prompt}",
        }
    }

    async def pw_factory() -> _FakePlaywrightRuntime:
        return _FakePlaywrightRuntime(behaviors)

    clock = _MutableClock(2000.0)
    driver = WebLlmDriver(
        runtime_dir=runtime_dir,
        registry=reg,
        chrome_manager=cm,
        playwright_factory=pw_factory,
        clock=clock,
        idle_check_interval_seconds=60.0,
        poll_interval_seconds=0.01,
        stability_seconds=0.02,
    )

    peak_active = 0
    in_flight = 0
    orig_run_single = driver._run_single_tab_query

    async def tracked_run(**kwargs: Any) -> Any:
        nonlocal peak_active, in_flight
        in_flight += 1
        peak_active = max(peak_active, in_flight)
        try:
            await asyncio.sleep(0.03)
            return await orig_run_single(**kwargs)
        finally:
            in_flight -= 1

    driver._run_single_tab_query = tracked_run  # type: ignore[method-assign]

    async def _advance() -> None:
        for _ in range(40):
            await asyncio.sleep(0.01)
            clock.advance(0.05)

    adv = asyncio.create_task(_advance())
    prompts = [f"task-{i}" for i in range(6)]
    results = await asyncio.gather(*(driver.query(p) for p in prompts))
    await adv

    assert peak_active == 4
    assert [r.content for r in results] == [f"reply-for:{p}" for p in prompts]
    assert driver.active_tabs == 0
    await driver.aclose()


@pytest.mark.anyio
async def test_driver_captcha_handoff_failover_and_resume(tmp_path: Path) -> None:
    runtime_dir = tmp_path / "runtime"
    reg = WebLlmRegistry(runtime_dir / "credentials" / "web_llm.json")
    reg.update_settings(enabled=True, default_provider="gemini")
    reg.mark_complete_init()

    fake_chrome = tmp_path / "google-chrome"
    fake_chrome.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    os.chmod(fake_chrome, 0o755)
    cm = ChromeManager(
        repo_root=tmp_path,
        runtime_dir=runtime_dir,
        registry=reg,
        system_chrome_paths=(fake_chrome,),
        which_fn=lambda _name: None,
    )

    behaviors = {
        "https://gemini.google.com/app": {
            "captcha_text": "Verify you are human before continuing",
            "has_turnstile_iframe": True,
        },
        "https://chatgpt.com": {
            "stream_chunks": ["ChatGPT backup worked!", "ChatGPT backup worked!"],
        },
    }
    runtimes: list[_FakePlaywrightRuntime] = []

    async def pw_factory() -> _FakePlaywrightRuntime:
        rt = _FakePlaywrightRuntime(behaviors)
        runtimes.append(rt)
        return rt

    clock = _MutableClock(3000.0)
    driver = WebLlmDriver(
        runtime_dir=runtime_dir,
        registry=reg,
        chrome_manager=cm,
        playwright_factory=pw_factory,
        clock=clock,
        idle_check_interval_seconds=60.0,
        poll_interval_seconds=0.01,
        stability_seconds=0.02,
    )

    async def _advance() -> None:
        for _ in range(30):
            await asyncio.sleep(0.01)
            clock.advance(0.05)

    adv = asyncio.create_task(_advance())
    res = await driver.query("Summarize kernel update")
    await adv

    # Automatically failed over to ChatGPT
    assert res.site == "chatgpt"
    assert res.content == "ChatGPT backup worked!"

    # Gemini is marked needs_human_login, its tab remained open & brought to front
    gem_status = reg.get_effective_site_status("gemini")
    assert gem_status["status"] == "needs_human_login"
    ctx = runtimes[0].contexts[0]
    gem_page = ctx.all_created_pages[1]
    assert gem_page.visited_urls == ["https://gemini.google.com/app"]
    assert not gem_page.is_closed()
    assert gem_page.brought_to_front >= 1
    assert driver.active_tabs == 1

    # Focus brings the handoff tab to front again
    assert await driver.focus_window() is True
    assert gem_page.brought_to_front >= 2

    # If ChatGPT also hits a login wall, query raises WebLlmUnavailableError / WebLlmNeedsHumanError
    behaviors["https://chatgpt.com"] = {"login_wall": True}
    with pytest.raises((WebLlmNeedsHumanError, WebLlmUnavailableError)):
        await driver.query("Will fail on login wall")
    assert reg.get_effective_site_status("chatgpt")["status"] == "needs_human_login"

    # Resume restores healthy state
    resumed = driver.resume_site("gemini")
    assert resumed["status"] == "healthy"
    assert resumed["last_error"] is None
    await driver.aclose()


def test_clean_extracted_response_strips_only_trailing_ui_chrome() -> None:
    raw = "Here is a guide:\n\nShare your config carefully.\n\nCopy\nGood response\nBad response\n"
    assert clean_extracted_response(raw) == "Here is a guide:\n\nShare your config carefully."
    assert json.loads(json.dumps({"ok": True}))["ok"] is True


@pytest.mark.anyio
async def test_open_init_window_opens_and_reuses_setup_tabs_and_complete_init_cleans_up(
    tmp_path: Path,
) -> None:
    runtime_dir = tmp_path / "runtime"
    reg = WebLlmRegistry(runtime_dir / "credentials" / "web_llm.json")
    reg.update_settings(enabled=True, default_provider="chatgpt")

    fake_chrome = tmp_path / "google-chrome-stable"
    fake_chrome.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    os.chmod(fake_chrome, 0o755)
    cm = ChromeManager(
        repo_root=tmp_path,
        runtime_dir=runtime_dir,
        registry=reg,
        system_chrome_paths=(fake_chrome,),
        which_fn=lambda _name: None,
    )

    behaviors = {
        "https://gemini.google.com/app": {"title": "Gemini"},
        "https://chatgpt.com": {"title": "ChatGPT"},
    }
    runtimes: list[_FakePlaywrightRuntime] = []

    async def pw_factory() -> _FakePlaywrightRuntime:
        rt = _FakePlaywrightRuntime(behaviors)
        runtimes.append(rt)
        return rt

    clock = _MutableClock(4000.0)
    driver = WebLlmDriver(
        runtime_dir=runtime_dir,
        registry=reg,
        chrome_manager=cm,
        playwright_factory=pw_factory,
        clock=clock,
        idle_check_interval_seconds=60.0,
    )

    # First open_init_window() reuses the anchor tab for default (ChatGPT) and opens Gemini
    profile_dir = await driver.open_init_window()
    assert profile_dir == driver.profile_dir
    assert reg.get_config().needs_chrome_init is True
    assert len(runtimes) == 1
    launch = runtimes[0].launch_calls[0]
    assert launch["no_viewport"] is True
    assert launch["chromium_sandbox"] is True
    assert "viewport" not in launch
    launch_args = launch.get("args") or []
    assert "--no-sandbox" not in launch_args
    assert "--disable-blink-features=AutomationControlled" not in launch_args
    assert "--enable-automation" in launch["ignore_default_args"]

    ctx = runtimes[0].contexts[0]
    assert len(ctx.init_scripts) == 1
    # Zero about:blank tab remains open during setup: only ChatGPT + Gemini tabs exist
    assert len(ctx.pages) == 2
    assert all(p.url != "about:blank" for p in ctx.pages)
    gpt_tab, gem_tab = ctx.pages[0], ctx.pages[1]
    assert gpt_tab.visited_urls == ["https://chatgpt.com"]
    assert gem_tab.visited_urls == ["https://gemini.google.com/app"]
    assert gpt_tab.brought_to_front == 1
    assert gem_tab.brought_to_front == 0
    assert driver.active_tabs == 2

    # focus_window() focuses the default setup tab (never a phantom about:blank)
    assert await driver.focus_window() is True
    assert gpt_tab.brought_to_front == 2

    # Repeat open_init_window() reuses both setup tabs without duplicating them
    await driver.open_init_window()
    assert len(ctx.pages) == 2
    assert len(ctx.all_created_pages) == 2
    assert gpt_tab.brought_to_front == 3

    # complete_init() closes extra setup tab and navigates surviving tab back to about:blank
    await driver.complete_init()
    cfg = reg.get_config()
    assert cfg.chrome_initialized is True
    assert cfg.needs_chrome_init is False
    assert gem_tab.is_closed()
    assert not gpt_tab.is_closed()
    assert gpt_tab.url == "about:blank"
    assert ctx.pages == [gpt_tab]
    assert driver.active_tabs == 0
    assert driver.is_browser_open is True

    await driver.aclose()
