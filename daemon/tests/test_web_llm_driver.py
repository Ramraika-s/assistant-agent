"""Hermetic unit tests for ChromeManager, WebLlmRegistry, and Playwright WebLlmDriver."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import stat
from pathlib import Path
from typing import Any

import httpx
import pytest

from assistant_agent.config import DaemonConfig
from assistant_agent.llm.client import LLMResponse
from assistant_agent.web_llm import (
    ChromeManager,
    WebLlmDriver,
    WebLlmNeedsHumanError,
    WebLlmRegistry,
    WebLlmUnavailableError,
    clean_extracted_response,
)
from assistant_agent.web_llm.driver import (
    _CHROME_ANCESTOR_JS,
    _EXTRACT_MAIN_BLOCKS_JS,
    _EXTRACT_RESPONSE_MARKDOWN_JS,
    _RESPONSE_SELECTORS_BY_SITE,
    _detect_transient_site_error,
    _diff_main_blocks,
    _extract_element_response_text,
    _is_placeholder_response,
    _is_ui_disclaimer_or_chrome,
    _parse_aria_snapshot_candidates,
    _parse_aria_snapshot_editables,
    create_fast_llm_aria_resolver,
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
        in_chrome: bool = False,
        in_main: bool = False,
        box: dict[str, float] | None = None,
        role: str = "",
        name: str = "",
        on_fill: Any = None,
        on_press: Any = None,
        on_click: Any = None,
        on_scroll: Any = None,
    ) -> None:
        self._visible = visible
        self._text = text
        self._disabled = disabled
        self._in_chrome = in_chrome
        self._in_main = in_main
        self._box = box
        self._role = role
        self._name = name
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

    async def evaluate(self, script: str) -> Any:
        if "closest" in script:
            return self._in_chrome
        return None

    async def bounding_box(self) -> dict[str, float] | None:
        return self._box


class _FakeLocator:
    def __init__(
        self,
        items_fn: Any,
        *,
        aria_snapshot_fn: Any = None,
    ) -> None:
        self._items_fn = items_fn
        self._aria_snapshot_fn = aria_snapshot_fn

    async def count(self) -> int:
        return len(self._items_fn())

    @property
    def first(self) -> _FakeElementHandle:
        items = self._items_fn()
        return items[0] if items else _FakeElementHandle(visible=False)

    def nth(self, idx: int) -> _FakeElementHandle:
        items = self._items_fn()
        return items[idx]

    async def aria_snapshot(self, **kwargs: Any) -> str:
        if self._aria_snapshot_fn is not None:
            return str(await self._aria_snapshot_fn(**kwargs) or "")
        return ""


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
        self._aria_snapshot_yaml: str = ""
        self._body_aria_snapshot_yaml: str = ""
        self._aria_snapshot_ai_yaml: str = ""
        self._disable_page_aria_snapshot = False
        self._disable_site_selectors = False
        self._hide_textboxes = False
        self._textboxes: list[_FakeElementHandle] = []
        self._structural_editables: list[_FakeElementHandle] = []
        self._dialogs: list[_FakeElementHandle] = []
        self._main_pre_blocks: list[str] = []
        self._main_stream_blocks: list[list[str]] = []
        self._selector_counts: dict[str, list[str]] = {}
        self._captcha_text: str | None = None
        self._has_turnstile_iframe = False
        self._login_wall = False
        self._site_key = ""
        self.aria_snapshot_calls: list[dict[str, Any]] = []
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

    async def evaluate(self, script: str) -> Any:
        if "document.querySelector('main" in script:
            if not self.submitted_prompts:
                return list(self._main_pre_blocks)
            if self._main_stream_blocks:
                self._poll_step += 1
                idx = min(len(self._main_stream_blocks) - 1, max(0, self._poll_step - 1))
                return list(self._main_stream_blocks[idx])
            return list(self._main_pre_blocks)
        self.scroll_calls += 1
        return None

    async def aria_snapshot(self, **kwargs: Any) -> str:
        self.aria_snapshot_calls.append(dict(kwargs))
        if self._disable_page_aria_snapshot:
            raise AttributeError("simulated page without page.aria_snapshot")
        if kwargs.get("mode") == "ai" and self._aria_snapshot_ai_yaml:
            return self._aria_snapshot_ai_yaml
        return self._aria_snapshot_yaml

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
        self._aria_snapshot_yaml = str(behavior.get("aria_snapshot_yaml", ""))
        self._body_aria_snapshot_yaml = str(behavior.get("body_aria_snapshot_yaml", ""))
        self._aria_snapshot_ai_yaml = str(behavior.get("aria_snapshot_ai_yaml", ""))
        self._disable_page_aria_snapshot = bool(behavior.get("disable_page_aria_snapshot", False))
        self._disable_site_selectors = bool(behavior.get("disable_site_selectors", False))
        self._hide_textboxes = bool(behavior.get("hide_textboxes", False))
        self._dialogs = [
            _FakeElementHandle(visible=True, text=t) for t in behavior.get("dialogs", [])
        ]
        self._main_pre_blocks = list(behavior.get("main_pre_blocks", []))
        self._main_stream_blocks = [list(b) for b in behavior.get("main_stream_blocks", [])]
        self._selector_counts = {
            k: list(v) for k, v in dict(behavior.get("selector_responses", {})).items()
        }
        self._textboxes = self._build_handles(behavior.get("textboxes", []))
        self._structural_editables = self._build_handles(behavior.get("structural_editables", []))
        self._captcha_text = behavior.get("captcha_text")
        self._has_turnstile_iframe = bool(behavior.get("has_turnstile_iframe", False))
        self._login_wall = bool(behavior.get("login_wall", False))
        if self._use_ax_fallback and not self._aria_snapshot_yaml:
            self._aria_snapshot_yaml = '- main:\n  - textbox "AX Prompt Input"\n'

    def _build_handles(self, specs: list[dict[str, Any]]) -> list[_FakeElementHandle]:
        handles: list[_FakeElementHandle] = []
        for spec in specs:
            handles.append(
                _FakeElementHandle(
                    visible=bool(spec.get("visible", True)),
                    disabled=bool(spec.get("disabled", False)),
                    in_chrome=bool(spec.get("in_chrome", False)),
                    in_main=bool(spec.get("in_main", False)),
                    box=spec.get("box"),
                    role=str(spec.get("role", "textbox")),
                    name=str(spec.get("name", "")),
                    on_fill=self._handle_fill,
                    on_press=lambda _k: self._handle_submit(),
                )
            )
        return handles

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
            if role in {"textbox", "combobox"}:
                if self._captcha_text or self._login_wall or self._hide_textboxes:
                    return []
                if self._textboxes:
                    out: list[_FakeElementHandle] = []
                    for tb in self._textboxes:
                        if tb._role and tb._role != role:
                            continue
                        if name is not None:
                            if hasattr(name, "search"):
                                if not name.search(tb._name):
                                    continue
                            elif tb._name != str(name):
                                continue
                        out.append(tb)
                    return out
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
                if role == "textbox":
                    return [
                        _FakeElementHandle(
                            visible=True,
                            on_fill=self._handle_fill,
                            on_press=lambda _k: self._handle_submit(),
                        )
                    ]
                return []
            if role == "button":
                name_str = name.pattern if hasattr(name, "pattern") else str(name or "")
                if "send" in name_str.lower():
                    if self._captcha_text or self._login_wall:
                        return []
                    return [_FakeElementHandle(visible=True, on_click=self._handle_submit)]
                if "stop" in name_str.lower():
                    if (
                        self.submitted_prompts
                        and self._stop_visible_polls > 0
                        and self._poll_step <= self._stop_visible_polls
                    ):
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

            async def _body_aria(**kwargs: Any) -> str:
                if kwargs.get("mode") == "ai" and self._aria_snapshot_ai_yaml:
                    return self._aria_snapshot_ai_yaml
                return self._body_aria_snapshot_yaml or self._aria_snapshot_yaml

            return _FakeLocator(
                lambda: [_FakeElementHandle(visible=True, text=text)],
                aria_snapshot_fn=_body_aria,
            )
        if selector == '[role="dialog"], [aria-modal="true"]':
            return _FakeLocator(lambda: list(self._dialogs))
        if "textarea" in selector and "combobox" in selector:
            return _FakeLocator(lambda: list(self._structural_editables))
        if "turnstile" in selector and self._has_turnstile_iframe:
            return _FakeLocator(lambda: [_FakeElementHandle(visible=True)])
        if selector in self._selector_counts:
            return _FakeLocator(
                lambda sel=selector: [
                    _FakeElementHandle(visible=True, text=t) for t in self._selector_counts[sel]
                ]
            )
        if not self._disable_site_selectors and (
            "assistant" in selector or "model-response" in selector
        ):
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
        self._listeners: dict[str, list[Any]] = {}
        initial = _FakePage(self, site_behaviors)
        self.pages.append(initial)
        self.all_created_pages.append(initial)

    def on(self, event: str, handler: Any) -> None:
        self._listeners.setdefault(event, []).append(handler)

    def _emit_close(self) -> None:
        for cb in list(self._listeners.get("close", ())):
            cb(self)

    def simulate_manual_close(self) -> None:
        self.closed = True
        for p in list(self.pages):
            p._closed = True
        self.pages.clear()
        self._emit_close()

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
        self._emit_close()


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


def _make_driver_env(
    tmp_path: Path,
    behaviors: dict[str, Any],
    *,
    default_provider: str = "gemini",
    clock_start: float = 5000.0,
    max_wait_seconds: float = 120.0,
    block_diff_grace_seconds: float = 0.05,
    llm_aria_resolver: Any = None,
) -> tuple[WebLlmRegistry, WebLlmDriver, _MutableClock, list[_FakePlaywrightRuntime]]:
    runtime_dir = tmp_path / "runtime"
    reg = WebLlmRegistry(runtime_dir / "credentials" / "web_llm.json")
    reg.update_settings(enabled=True, default_provider=default_provider)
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
    runtimes: list[_FakePlaywrightRuntime] = []

    async def pw_factory() -> _FakePlaywrightRuntime:
        rt = _FakePlaywrightRuntime(behaviors)
        runtimes.append(rt)
        return rt

    clock = _MutableClock(clock_start)
    driver = WebLlmDriver(
        runtime_dir=runtime_dir,
        registry=reg,
        chrome_manager=cm,
        playwright_factory=pw_factory,
        clock=clock,
        idle_check_interval_seconds=60.0,
        poll_interval_seconds=0.01,
        stability_seconds=0.02,
        max_wait_seconds=max_wait_seconds,
        block_diff_grace_seconds=block_diff_grace_seconds,
        llm_aria_resolver=llm_aria_resolver,
    )
    return reg, driver, clock, runtimes


async def _run_with_clock(coro: Any, clock: _MutableClock, *, steps: int = 40) -> Any:
    async def _advance() -> None:
        for _ in range(steps):
            await asyncio.sleep(0.01)
            clock.advance(0.05)

    adv = asyncio.create_task(_advance())
    try:
        return await coro
    finally:
        await adv


@pytest.mark.anyio
async def test_logged_out_header_signin_does_not_false_positive_while_real_walls_fail(
    tmp_path: Path,
) -> None:
    behaviors: dict[str, Any] = {
        "https://gemini.google.com/app": {
            "title": "Google Gemini",
            "body_text": "Gemini\nSign in\nNew chat\nAsk Gemini\nGemini can make mistakes",
            "textboxes": [{"role": "textbox", "name": "Ask Gemini", "in_main": True}],
            "stream_chunks": ["Logged-out Gemini works!", "Logged-out Gemini works!"],
        },
        "https://chatgpt.com": {
            "title": "ChatGPT",
            "body_text": "ChatGPT\nLog in\nSign up\nAsk anything",
            "textboxes": [{"role": "textbox", "name": "Ask ChatGPT", "in_main": True}],
            "stream_chunks": ["Logged-out ChatGPT works!", "Logged-out ChatGPT works!"],
        },
    }
    reg, driver, clock, _ = _make_driver_env(tmp_path, behaviors)

    res_gem = await _run_with_clock(driver.query("Hello Gemini", preferred_site="gemini"), clock)
    assert res_gem.site == "gemini"
    assert res_gem.content == "Logged-out Gemini works!"
    assert reg.get_effective_site_status("gemini")["status"] == "healthy"

    res_gpt = await _run_with_clock(driver.query("Hello ChatGPT", preferred_site="chatgpt"), clock)
    assert res_gpt.site == "chatgpt"
    assert res_gpt.content == "Logged-out ChatGPT works!"
    assert reg.get_effective_site_status("chatgpt")["status"] == "healthy"

    # Real login walls still trigger WebLlmNeedsHumanError:
    # 1) No prompt box + "Sign in" / "Welcome back"
    behaviors["https://gemini.google.com/app"] = {
        "body_text": "Welcome back\nSign in",
        "hide_textboxes": True,
    }
    # 2) Strong blocking wall text even if background textbox exists in DOM
    behaviors["https://chatgpt.com"] = {
        "body_text": "Sign in to continue\nCreate an account",
        "textboxes": [{"role": "textbox", "name": "Ask anything"}],
    }
    with pytest.raises((WebLlmNeedsHumanError, WebLlmUnavailableError)):
        await driver.query("Should hit login walls")
    assert reg.get_effective_site_status("gemini")["status"] == "needs_human_login"
    assert reg.get_effective_site_status("chatgpt")["status"] == "needs_human_login"

    # 3) Login redirect URL triggers WebLlmNeedsHumanError even with textbox text
    driver.resume_site("gemini")
    behaviors["https://gemini.google.com/app"] = {
        "redirect_url": "https://accounts.google.com/v3/signin/identifier",
        "body_text": "Sign in",
    }
    with pytest.raises((WebLlmNeedsHumanError, WebLlmUnavailableError)):
        await driver.query("Redirect test", preferred_site="gemini")
    assert reg.get_effective_site_status("gemini")["status"] == "needs_human_login"

    # 4) Login modal dialog blocks composer
    driver.resume_site("chatgpt")
    behaviors["https://chatgpt.com"] = {
        "body_text": "ChatGPT",
        "dialogs": ["Welcome back. Log in or sign up"],
        "textboxes": [{"role": "textbox", "name": "Ask anything"}],
    }
    with pytest.raises((WebLlmNeedsHumanError, WebLlmUnavailableError)):
        await driver.query("Modal test", preferred_site="chatgpt")
    assert reg.get_effective_site_status("chatgpt")["status"] == "needs_human_login"

    await driver.aclose()


def test_parse_aria_snapshot_editables_prefers_main_and_ignores_chrome_landmarks() -> None:
    snap = """
- banner:
  - textbox "Header Quick Search"
- navigation:
  - textbox "Search chats"
- complementary:
  - textbox "Sidebar Filter"
- main:
  - textbox "Disabled Box" [disabled]
  - combobox "Ask Gemini"
  - textbox "Secondary"
"""
    assert _parse_aria_snapshot_editables(snap) == [
        ("combobox", "Ask Gemini"),
        ("textbox", "Secondary"),
    ]


@pytest.mark.anyio
async def test_aria_snapshot_yaml_and_structural_bottom_most_prompt_fallbacks(
    tmp_path: Path,
) -> None:
    # 1) page.accessibility does NOT exist; body.aria_snapshot() resolves main combobox
    behaviors: dict[str, Any] = {
        "https://gemini.google.com/app": {
            "hide_textboxes": False,
            "disable_page_aria_snapshot": True,
            "body_aria_snapshot_yaml": (
                '- navigation:\n  - textbox "Sidebar Search"\n'
                '- main:\n  - combobox "AX Prompt Input"\n'
            ),
            "textboxes": [
                {
                    "role": "textbox",
                    "name": "Sidebar Search",
                    "in_chrome": True,
                    "box": {"x": 10.0, "y": 20.0, "width": 200.0, "height": 32.0},
                },
                {
                    "role": "combobox",
                    "name": "AX Prompt Input",
                    "in_main": True,
                    "box": {"x": 100.0, "y": 600.0, "width": 500.0, "height": 48.0},
                },
            ],
            "stream_chunks": [
                "Resolved via body aria_snapshot!",
                "Resolved via body aria_snapshot!",
            ],
        },
        # 2) Localized/unlabeled page: Tier 1 + Tier 2A miss, Tier 2B picks bottom-most box
        "https://chatgpt.com": {
            "hide_textboxes": True,
            "aria_snapshot_yaml": '- main:\n  - heading "Localized Chat"\n',
            "structural_editables": [
                {
                    "role": "textbox",
                    "name": "Nav Search",
                    "in_chrome": True,
                    "box": {"x": 10.0, "y": 15.0, "width": 250.0, "height": 36.0},
                },
                {
                    "role": "textbox",
                    "name": "Tiny Chip",
                    "in_chrome": False,
                    "box": {"x": 100.0, "y": 800.0, "width": 40.0, "height": 18.0},
                },
                {
                    "role": "textbox",
                    "name": "Top Filter",
                    "in_chrome": False,
                    "box": {"x": 100.0, "y": 120.0, "width": 300.0, "height": 36.0},
                },
                {
                    "role": "textbox",
                    "name": "Bottom Composer",
                    "in_chrome": False,
                    "box": {"x": 100.0, "y": 680.0, "width": 600.0, "height": 52.0},
                },
            ],
            "stream_chunks": ["Picked bottom-most composer!", "Picked bottom-most composer!"],
        },
    }
    _, driver, clock, runtimes = _make_driver_env(tmp_path, behaviors)

    res_gem = await _run_with_clock(driver.query("Test aria YAML", preferred_site="gemini"), clock)
    assert res_gem.content == "Resolved via body aria_snapshot!"
    gem_page = runtimes[0].contexts[0].all_created_pages[1]
    assert not hasattr(gem_page, "accessibility")

    res_gpt = await _run_with_clock(
        driver.query("Test structural fallback", preferred_site="chatgpt"), clock
    )
    assert res_gpt.content == "Picked bottom-most composer!"
    await driver.aclose()


@pytest.mark.anyio
async def test_ordered_single_level_selectors_and_main_block_diff_fallback(
    tmp_path: Path,
) -> None:
    # Verify site selectors are tuples of single-level selectors (no comma-joined parent+child)
    for site_id, selectors in _RESPONSE_SELECTORS_BY_SITE.items():
        assert isinstance(selectors, tuple)
        assert all("," not in sel for sel in selectors), f"{site_id} has comma selector"
        assert all("conversation-turn" not in sel for sel in selectors)

    # Verify _diff_main_blocks filters echoed prompt, "You said", and chrome blocks
    diff_res = _diff_main_blocks(
        ["Old question", "Old answer"],
        [
            "Old question",
            "Old answer",
            "You said\nExplain Linux namespaces",
            "Copy\nGood response",
            "Namespaces isolate kernel resources.\n\nCopy\nRegenerate",
        ],
        "Explain Linux namespaces",
    )
    assert diff_res == "Namespaces isolate kernel resources.\n\nCopy\nRegenerate"

    # 1) Verify parent+child selectors do not double-count or pick child/user-turn nodes
    # Simulate Gemini where BOTH `model-response` and `message-content` exist, with
    # `model-response` holding the complete turn and `message-content` holding a partial child.
    collision_behaviors: dict[str, Any] = {
        "https://gemini.google.com/app": {
            "selector_responses": {
                "model-response": ["Old turn"],
                "message-content": ["Old child"],
            },
        }
    }
    _, col_driver, col_clock, col_runtimes = _make_driver_env(tmp_path, collision_behaviors)

    orig_factory = col_driver._playwright_factory

    class _CollisionPage(_FakePage):
        def locator(self, selector: str) -> _FakeLocator:
            if selector == "model-response":
                items = ["Old turn"]
                if self.submitted_prompts:
                    items.append("Full parent model-response answer")
                return _FakeLocator(lambda lst=items: [_FakeElementHandle(text=t) for t in lst])
            if selector == "message-content":
                items = ["Old child"]
                if self.submitted_prompts:
                    items.extend(["Partial child A", "Partial child B"])
                return _FakeLocator(lambda lst=items: [_FakeElementHandle(text=t) for t in lst])
            return super().locator(selector)

    async def col_pw_factory() -> _FakePlaywrightRuntime:
        rt = await orig_factory()

        async def _launch(**kwargs: Any) -> _FakeBrowserContext:
            rt.launch_calls.append(dict(kwargs))
            ctx = _FakeBrowserContext(rt.site_behaviors, kwargs)

            async def _new_page() -> _FakePage:
                p = _CollisionPage(ctx, rt.site_behaviors)
                ctx.pages.append(p)
                ctx.all_created_pages.append(p)
                return p

            ctx.new_page = _new_page  # type: ignore[method-assign]
            rt.contexts.append(ctx)
            return ctx

        rt.chromium.launch_persistent_context = _launch  # type: ignore[method-assign]
        return rt

    col_driver._playwright_factory = col_pw_factory
    col_res = await _run_with_clock(
        col_driver.query("Check parent child", preferred_site="gemini"), col_clock
    )
    assert col_res.content == "Full parent model-response answer"
    await col_driver.aclose()

    # 2) End-to-end redesigned site: ALL site selectors return 0 matches, grace window elapses,
    # and <main> block-diff extracts the streaming answer while ignoring echoed prompt!
    behaviors: dict[str, Any] = {
        "https://gemini.google.com/app": {
            "disable_site_selectors": True,
            "main_pre_blocks": ["Previous user Q", "Previous assistant A"],
            "stop_visible_polls": 1,
            "main_stream_blocks": [
                ["Previous user Q", "Previous assistant A", "Explain cgroups v2"],
                [
                    "Previous user Q",
                    "Previous assistant A",
                    "You said\nExplain cgroups v2",
                    "Cgroups v2 provides a unified hierarchy...",
                ],
                [
                    "Previous user Q",
                    "Previous assistant A",
                    "You said\nExplain cgroups v2",
                    (
                        "Cgroups v2 provides a unified hierarchy for resource control."
                        "\n\nCopy\nGood response"
                    ),
                ],
                [
                    "Previous user Q",
                    "Previous assistant A",
                    "You said\nExplain cgroups v2",
                    (
                        "Cgroups v2 provides a unified hierarchy for resource control."
                        "\n\nCopy\nGood response"
                    ),
                ],
            ],
        }
    }
    _, driver, clock, _ = _make_driver_env(
        tmp_path,
        behaviors,
        block_diff_grace_seconds=0.1,
    )
    res = await _run_with_clock(
        driver.query("Explain cgroups v2", preferred_site="gemini"), clock, steps=60
    )
    assert res.site == "gemini"
    assert res.content == "Cgroups v2 provides a unified hierarchy for resource control."
    await driver.aclose()


@pytest.mark.anyio
async def test_tier3_local_llm_aria_resolver_triggers_only_without_captcha_or_login_wall(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    tier3_calls: list[tuple[str, int, str]] = []

    async def fake_tier3_resolver(task: str, aria_ai: str, context: str) -> dict[str, Any] | None:
        tier3_calls.append((task, len(aria_ai), context))
        if task == "locate_prompt":
            return {"role": "textbox", "name": "Hidden Redesigned Input"}
        if task == "extract_response":
            return {"response": "Recovered via Tier 3 AI ARIA!\nCopy"}
        return None

    oversized_aria = '- main:\n  - paragraph "' + ("X" * 7500) + '"\n'
    behaviors: dict[str, Any] = {
        "https://gemini.google.com/app": {
            # Force Tiers 1 & 2 to fail locating the prompt on first load,
            # while Tier 3 returns name "Hidden Redesigned Input"
            "hide_textboxes": True,
            "aria_snapshot_yaml": '- main:\n  - paragraph "No textbox role in default tree"\n',
            "aria_snapshot_ai_yaml": oversized_aria,
            "disable_site_selectors": True,
            "main_pre_blocks": [],
            "main_stream_blocks": [],
        }
    }
    reg, driver, clock, runtimes = _make_driver_env(
        tmp_path,
        behaviors,
        max_wait_seconds=1.0,
        block_diff_grace_seconds=0.05,
        llm_aria_resolver=fake_tier3_resolver,
    )

    # Allow _FakePage.get_by_role to resolve "Hidden Redesigned Input" once Tier 3 names it
    orig_pw_factory = driver._playwright_factory

    class _Tier3FakePage(_FakePage):
        def get_by_role(self, role: str, name: Any = None) -> _FakeLocator:
            if role == "textbox" and name == "Hidden Redesigned Input":
                return _FakeLocator(
                    lambda: [
                        _FakeElementHandle(
                            visible=True,
                            on_fill=self._handle_fill,
                            on_press=lambda _k: self._handle_submit(),
                        )
                    ]
                )
            return super().get_by_role(role, name=name)

    class _Tier3Runtime(_FakePlaywrightRuntime):
        async def stop(self) -> None:
            await super().stop()

    async def tier3_pw_factory() -> _FakePlaywrightRuntime:
        rt = await orig_pw_factory()

        async def _launch(**kwargs: Any) -> _FakeBrowserContext:
            rt.launch_calls.append(dict(kwargs))
            ctx = _FakeBrowserContext(rt.site_behaviors, kwargs)
            orig_new_page = ctx.new_page

            async def _new_page() -> _FakePage:
                p = _Tier3FakePage(ctx, rt.site_behaviors)
                ctx.pages.append(p)
                ctx.all_created_pages.append(p)
                return p

            _ = orig_new_page
            ctx.new_page = _new_page  # type: ignore[method-assign]
            rt.contexts.append(ctx)
            return ctx

        rt.chromium.launch_persistent_context = _launch  # type: ignore[method-assign]
        return rt

    driver._playwright_factory = tier3_pw_factory

    with caplog.at_level(logging.WARNING, logger="assistant_agent.web_llm.driver"):
        res = await _run_with_clock(
            driver.query("Tier 3 rescue test", preferred_site="gemini"), clock, steps=80
        )

    assert res.content == "Recovered via Tier 3 AI ARIA!"
    assert [c[0] for c in tier3_calls] == ["locate_prompt", "extract_response"]
    assert all(c[1] <= 6000 for c in tier3_calls)
    assert any("Tier 3 self-healing triggered" in rec.message for rec in caplog.records)
    page = runtimes[0].contexts[0].all_created_pages[1]
    assert any(
        call.get("depth") == 6 and call.get("mode") == "ai" for call in page.aria_snapshot_calls
    )

    # CAPTCHA or login wall MUST NEVER invoke Tier 3
    tier3_calls.clear()
    behaviors["https://gemini.google.com/app"] = {
        "captcha_text": "Verify you are human",
        "has_turnstile_iframe": True,
        "aria_snapshot_ai_yaml": oversized_aria,
    }
    behaviors["https://chatgpt.com"] = {
        "body_text": "Log in\nWelcome back",
        "hide_textboxes": True,
        "aria_snapshot_ai_yaml": oversized_aria,
    }
    with pytest.raises((WebLlmNeedsHumanError, WebLlmUnavailableError)):
        await driver.query("Must not call Tier 3 on CAPTCHA or login wall")
    assert tier3_calls == []
    assert reg.get_effective_site_status("gemini")["status"] == "needs_human_login"
    assert reg.get_effective_site_status("chatgpt")["status"] == "needs_human_login"

    await driver.aclose()


@pytest.mark.anyio
async def test_create_fast_llm_aria_resolver_uses_fast_profile_and_strict_json() -> None:
    recorded_calls: list[dict[str, Any]] = []

    class _FakeLlmClient:
        async def chat_completion(
            self,
            profile: Any,
            messages: list[dict[str, Any]],
            *,
            tools: Any = None,
            max_tokens: int | None = None,
        ) -> LLMResponse:
            recorded_calls.append(
                {
                    "model": profile.model,
                    "messages": messages,
                    "tools": tools,
                    "max_tokens": max_tokens,
                }
            )
            return LLMResponse(
                content='```json\n{"role": "combobox", "name": "Ask Gemini"}\n```',
                reasoning_content=None,
                tool_calls=(),
                model="fast",
                usage={},
            )

    cfg = DaemonConfig()
    resolver = create_fast_llm_aria_resolver(_FakeLlmClient(), cfg.get_profile("fast"))
    out = await resolver("locate_prompt", "- main:\n" + ("A" * 7000), "gemini")
    assert out == {"role": "combobox", "name": "Ask Gemini"}
    assert len(recorded_calls) == 1
    assert recorded_calls[0]["model"] == "fast"
    assert recorded_calls[0]["max_tokens"] == 400
    assert len(recorded_calls[0]["messages"][1]["content"]) < 6100


@pytest.mark.anyio
async def test_manual_chrome_close_resets_state_and_next_query_relaunches(
    tmp_path: Path,
) -> None:
    behaviors: dict[str, Any] = {
        "https://gemini.google.com/app": {
            "stream_chunks": ["First window reply", "First window reply"],
        },
        "https://chatgpt.com": {
            "stream_chunks": ["ChatGPT backup", "ChatGPT backup"],
        },
    }
    reg, driver, clock, runtimes = _make_driver_env(tmp_path, behaviors)

    res1 = await _run_with_clock(driver.query("First query", preferred_site="gemini"), clock)
    assert res1.site == "gemini"
    assert res1.content == "First window reply"
    assert driver.is_browser_open is True
    assert len(runtimes) == 1
    assert len(runtimes[0].launch_calls) == 1
    ctx1 = runtimes[0].contexts[0]
    first_query_page = ctx1.all_created_pages[1]
    assert first_query_page.brought_to_front >= 1

    # Manually close Chrome window -> close event immediately resets driver state
    ctx1.simulate_manual_close()
    assert driver.is_browser_open is False
    assert driver.active_tabs == 0

    # Next query launches a fresh Chrome context cleanly and succeeds
    behaviors["https://gemini.google.com/app"] = {
        "stream_chunks": ["Relaunched window reply", "Relaunched window reply"],
    }
    res2 = await _run_with_clock(driver.query("Second query", preferred_site="gemini"), clock)
    assert res2.site == "gemini"
    assert res2.content == "Relaunched window reply"
    assert sum(len(rt.launch_calls) for rt in runtimes) == 2
    assert driver.is_browser_open is True
    assert reg.get_effective_site_status("gemini")["status"] == "healthy"
    assert reg.get_effective_site_status("chatgpt")["status"] == "healthy"
    await driver.aclose()


@pytest.mark.anyio
async def test_new_page_closed_target_race_relaunches_once_without_cooling_down(
    tmp_path: Path,
) -> None:
    behaviors: dict[str, Any] = {
        "https://gemini.google.com/app": {
            "stream_chunks": ["Initial reply", "Initial reply"],
        },
        "https://chatgpt.com": {
            "stream_chunks": ["ChatGPT reply", "ChatGPT reply"],
        },
    }
    reg, driver, clock, runtimes = _make_driver_env(tmp_path, behaviors)

    res1 = await _run_with_clock(driver.query("Warm up", preferred_site="gemini"), clock)
    assert res1.site == "gemini"
    assert len(runtimes) == 1
    stale_ctx = runtimes[0].contexts[0]

    # Simulate stale context race: ctx still appears open, but new_page() raises closed error
    async def failing_new_page() -> _FakePage:
        raise RuntimeError(
            "BrowserContext.new_page: Target page, context or browser has been closed"
        )

    stale_ctx.new_page = failing_new_page  # type: ignore[method-assign]
    behaviors["https://gemini.google.com/app"] = {
        "stream_chunks": ["Recovered on same site", "Recovered on same site"],
    }

    res2 = await _run_with_clock(driver.query("What is KV caching", preferred_site="gemini"), clock)
    assert res2.site == "gemini"
    assert res2.content == "Recovered on same site"
    assert sum(len(rt.launch_calls) for rt in runtimes) == 2
    assert reg.get_effective_site_status("gemini")["status"] == "healthy"
    assert reg.get_effective_site_status("chatgpt")["status"] == "healthy"
    await driver.aclose()


def test_clean_extracted_response_strips_speaker_labels_and_disclaimers() -> None:
    assert clean_extracted_response("Gemini said\n\n14 × 26 = 364\nCopy") == "14 × 26 = 364"
    assert (
        clean_extracted_response(
            "ChatGPT said\n\nAnswer\nChatGPT can make mistakes. Check important info."
        )
        == "Answer"
    )
    assert (
        clean_extracted_response(
            "Assistant said:\n\n89 × 36 = 3204\nShare\nRegenerate\nSee Cookie Preferences."
        )
        == "89 × 36 = 3204"
    )
    assert clean_extracted_response("ChatGPT is AI and can make mistakes.") == ""
    assert (
        clean_extracted_response("Gemini said hello to the user.")
        == "Gemini said hello to the user."
    )


def test_disclaimer_filter_and_main_blocks_js_exclusions() -> None:
    for footer_sel in ("footer", '[role="contentinfo"]', "form"):
        assert footer_sel in _EXTRACT_MAIN_BLOCKS_JS

    for boilerplate in (
        "ChatGPT can make mistakes. Check important info.",
        "ChatGPT is AI and can make mistakes.",
        "See Cookie Preferences.",
        "Gemini can make mistakes, so double-check it",
        "Gemini is AI and can make mistakes.",
        "Google Terms",
        "Google Privacy Policy",
        "Temporary Chat",
        "Free Research Preview",
        "Get responses tailored to you",
        "Gemini said",
        "ChatGPT said",
    ):
        assert _is_ui_disclaimer_or_chrome(boilerplate) is True

    assert _is_ui_disclaimer_or_chrome("KV caching reuses attention tensors.") is False

    assert (
        _diff_main_blocks(
            [],
            [
                "You said\nWhat is kv cache",
                "ChatGPT can make mistakes. Check important info.",
                "ChatGPT is AI and can make mistakes.",
                "Temporary Chat",
            ],
            "What is kv cache",
        )
        is None
    )


@pytest.mark.anyio
async def test_chatgpt_disclaimer_regression_delayed_tier1_and_block_diff_fallback(
    tmp_path: Path,
) -> None:
    # Case 1: Delayed Tier 1 mount (> block_diff_grace_seconds) while disclaimer sits in <main>
    behaviors: dict[str, Any] = {
        "https://chatgpt.com": {
            "title": "ChatGPT",
        }
    }
    _, driver, clock, _ = _make_driver_env(
        tmp_path,
        behaviors,
        default_provider="chatgpt",
        block_diff_grace_seconds=0.04,
    )

    orig_factory = driver._playwright_factory

    class _DelayedTier1Page(_FakePage):
        def __init__(self, context: _FakeBrowserContext, site_behaviors: dict[str, Any]) -> None:
            super().__init__(context, site_behaviors)
            self._tier1_polls = 0

        async def evaluate(self, script: str) -> Any:
            if "document.querySelector('main" in script:
                if not self.submitted_prompts:
                    return []
                return [
                    "You said\nWhat is kv cache",
                    "ChatGPT can make mistakes. Check important info.",
                    "ChatGPT is AI and can make mistakes.",
                    "See Cookie Preferences.",
                ]
            return await super().evaluate(script)

        def locator(self, selector: str) -> _FakeLocator:
            if selector in _RESPONSE_SELECTORS_BY_SITE["chatgpt"]:

                def _items() -> list[_FakeElementHandle]:
                    if not self.submitted_prompts:
                        return []
                    self._tier1_polls += 1
                    # Keep Tier 1 unmounted for first 6 polls (past grace + stability windows)
                    if self._tier1_polls <= 6:
                        return []
                    return [
                        _FakeElementHandle(
                            visible=True,
                            text=(
                                "ChatGPT said\n\nKV cache stores past keys and values."
                                "\nChatGPT can make mistakes. Check important info."
                            ),
                        )
                    ]

                return _FakeLocator(_items)
            return super().locator(selector)

    async def delayed_pw_factory() -> _FakePlaywrightRuntime:
        rt = await orig_factory()

        async def _launch(**kwargs: Any) -> _FakeBrowserContext:
            rt.launch_calls.append(dict(kwargs))
            ctx = _FakeBrowserContext(rt.site_behaviors, kwargs)

            async def _new_page() -> _FakePage:
                p = _DelayedTier1Page(ctx, rt.site_behaviors)
                ctx.pages.append(p)
                ctx.all_created_pages.append(p)
                return p

            ctx.new_page = _new_page  # type: ignore[method-assign]
            rt.contexts.append(ctx)
            return ctx

        rt.chromium.launch_persistent_context = _launch  # type: ignore[method-assign]
        return rt

    driver._playwright_factory = delayed_pw_factory
    res1 = await _run_with_clock(
        driver.query("What is kv cache", preferred_site="chatgpt"), clock, steps=60
    )
    assert res1.site == "chatgpt"
    assert res1.content == "KV cache stores past keys and values."
    assert "can make mistakes" not in res1.content.lower()
    await driver.aclose()

    # Case 2: <main> block-diff fallback where disclaimer appears immediately before real answer
    fallback_behaviors: dict[str, Any] = {
        "https://chatgpt.com": {
            "disable_site_selectors": True,
            "main_pre_blocks": ["Temporary Chat"],
            "main_stream_blocks": [
                ["Temporary Chat", "ChatGPT can make mistakes. Check important info."],
                ["Temporary Chat", "ChatGPT is AI and can make mistakes."],
                ["Temporary Chat", "ChatGPT can make mistakes. Check important info."],
                [
                    "Temporary Chat",
                    "You said\nWhat is kv cache",
                    "KV cache avoids recomputing key/value projections.\n\nCopy\n"
                    "ChatGPT can make mistakes. Check important info.",
                    "See Cookie Preferences.",
                ],
                [
                    "Temporary Chat",
                    "You said\nWhat is kv cache",
                    "KV cache avoids recomputing key/value projections.\n\nCopy\n"
                    "ChatGPT can make mistakes. Check important info.",
                    "See Cookie Preferences.",
                ],
            ],
        }
    }
    _, fb_driver, fb_clock, _ = _make_driver_env(
        tmp_path / "fallback",
        fallback_behaviors,
        default_provider="chatgpt",
        block_diff_grace_seconds=0.02,
    )
    res2 = await _run_with_clock(
        fb_driver.query("What is kv cache", preferred_site="chatgpt"), fb_clock, steps=60
    )
    assert res2.site == "chatgpt"
    assert res2.content == "KV cache avoids recomputing key/value projections."
    await fb_driver.aclose()


@pytest.mark.anyio
async def test_transient_site_error_triggers_failover_while_long_answer_passes(
    tmp_path: Path,
) -> None:
    behaviors: dict[str, Any] = {
        "https://gemini.google.com/app": {
            "stream_chunks": [
                "Gemini said\n\nI'm having a hard time fulfilling your request. Try again later.",
                "Gemini said\n\nI'm having a hard time fulfilling your request. Try again later.",
            ],
        },
        "https://chatgpt.com": {
            "stream_chunks": [
                "ChatGPT said\n\n3204\nCopy",
                "ChatGPT said\n\n3204\nCopy",
            ],
        },
    }
    reg, driver, clock, _ = _make_driver_env(tmp_path, behaviors, default_provider="gemini")

    res = await _run_with_clock(
        driver.query("What is 89 x 36 ?", preferred_site="gemini"), clock, steps=60
    )
    assert res.site == "chatgpt"
    assert res.content == "3204"
    assert len(res.failover_attempts) == 1
    assert "gemini:" in res.failover_attempts[0]
    assert "hard time fulfilling" in res.failover_attempts[0].lower()
    assert reg.get_effective_site_status("gemini")["status"] == "cooling_down"

    # A long normal answer (>280 chars) mentioning "something went wrong" is NOT rejected
    long_normal = (
        "When troubleshooting a failed systemd user unit, an error message stating that "
        "'something went wrong' is usually too generic on its own. Instead, inspect the "
        "journal with journalctl --user -u service-name -n 100 --no-pager to locate the "
        "exact exit code, missing binary path, or environment variable mismatch."
    )
    assert len(long_normal) > 280
    assert _detect_transient_site_error(long_normal) is None
    assert (
        _detect_transient_site_error(
            "I seem to be encountering an error. Can I try something else for you?"
        )
        is not None
    )
    assert (
        _detect_transient_site_error(
            "I encountered an error doing what you asked. Could you try again?"
        )
        is not None
    )

    driver.resume_site("gemini")
    behaviors["https://gemini.google.com/app"] = {
        "stream_chunks": [f"Gemini said\n\n{long_normal}\nCopy", f"Gemini said\n\n{long_normal}"],
    }
    res_long = await _run_with_clock(
        driver.query("How do I debug systemd errors?", preferred_site="gemini"),
        clock,
        steps=60,
    )
    assert res_long.site == "gemini"
    assert res_long.content == long_normal
    await driver.aclose()


@pytest.mark.anyio
async def test_multiline_prompt_inserted_atomically_before_single_submit(
    tmp_path: Path,
) -> None:
    events: list[tuple[str, str]] = []
    behaviors: dict[str, Any] = {
        "https://gemini.google.com/app": {
            "stream_chunks": ["Follow-up handled!", "Follow-up handled!"],
        }
    }
    _, driver, clock, _ = _make_driver_env(tmp_path, behaviors, default_provider="gemini")
    orig_factory = driver._playwright_factory

    class _ContentEditableTextbox(_FakeElementHandle):
        async def click(self) -> None:
            events.append(("click", ""))
            await super().click()

        async def fill(self, value: str) -> None:
            events.append(("fill", value))
            raise AssertionError("fill() must not be used for contenteditable multi-line prompt")

        async def press(self, key: str) -> None:
            events.append(("press", key))
            await super().press(key)

        async def evaluate(self, script: str) -> Any:
            if "isContentEditable" in script:
                return True
            return await super().evaluate(script)

    class _RichEditorPage(_FakePage):
        def __init__(self, context: _FakeBrowserContext, site_behaviors: dict[str, Any]) -> None:
            super().__init__(context, site_behaviors)
            self._editor = _ContentEditableTextbox(
                visible=True,
                in_main=True,
                on_press=lambda _k: self._handle_submit(),
            )

            class _RecordingKeyboard(_FakeKeyboard):
                async def insert_text(self, text: str) -> None:
                    events.append(("insert_text", text))
                    await super().insert_text(text)

            self.keyboard = _RecordingKeyboard(on_insert=self._handle_fill)

        def get_by_role(self, role: str, name: Any = None) -> _FakeLocator:
            if role == "textbox":
                return _FakeLocator(lambda: [self._editor])
            if role == "button":
                name_str = name.pattern if hasattr(name, "pattern") else str(name or "")
                if "send" in name_str.lower():
                    # Force single final Enter submission path
                    return _FakeLocator(lambda: [])
            return super().get_by_role(role, name=name)

    async def rich_pw_factory() -> _FakePlaywrightRuntime:
        rt = await orig_factory()

        async def _launch(**kwargs: Any) -> _FakeBrowserContext:
            rt.launch_calls.append(dict(kwargs))
            ctx = _FakeBrowserContext(rt.site_behaviors, kwargs)

            async def _new_page() -> _FakePage:
                p = _RichEditorPage(ctx, rt.site_behaviors)
                ctx.pages.append(p)
                ctx.all_created_pages.append(p)
                return p

            ctx.new_page = _new_page  # type: ignore[method-assign]
            rt.contexts.append(ctx)
            return ctx

        rt.chromium.launch_persistent_context = _launch  # type: ignore[method-assign]
        return rt

    driver._playwright_factory = rich_pw_factory
    multi_prompt = (
        "Recent conversation:\nUser: What is 14 x 26 ?\nAssistant: 364\n\nNow compute 89 x 36."
    )
    res = await _run_with_clock(driver.query(multi_prompt, preferred_site="gemini"), clock)
    assert res.content == "Follow-up handled!"
    assert events == [
        ("click", ""),
        ("insert_text", multi_prompt),
        ("press", "Enter"),
    ]
    await driver.aclose()


@pytest.mark.anyio
async def test_chatgpt_logged_out_slow_hydration_and_transient_cloudflare_grace(
    tmp_path: Path,
) -> None:
    # 1) Logged-out ChatGPT with "Log in", "Sign up for free", "Get responses tailored to you",
    #    and "Log in or sign up" plus visible composer succeeds immediately
    behaviors: dict[str, Any] = {
        "https://chatgpt.com": {
            "title": "ChatGPT",
            "body_text": (
                "ChatGPT\nLog in\nSign up for free\n"
                "Get responses tailored to you\nLog in or sign up\nAsk anything"
            ),
            "textboxes": [{"role": "textbox", "name": "Ask ChatGPT", "in_main": True}],
            "stream_chunks": ["KV cache answer!", "KV cache answer!"],
        }
    }
    reg, driver, clock, _ = _make_driver_env(tmp_path, behaviors, default_provider="chatgpt")
    res = await _run_with_clock(
        driver.query("What is KV caching?", preferred_site="chatgpt"), clock
    )
    assert res.site == "chatgpt"
    assert res.content == "KV cache answer!"
    assert reg.get_effective_site_status("chatgpt")["status"] == "healthy"
    await driver.aclose()

    # 2) Slow composer hydration + brief transient "Just a moment..." that clears within grace
    grace_behaviors: dict[str, Any] = {
        "https://chatgpt.com": {
            "title": "Just a moment...",
            "body_text": "Checking if the site connection is secure",
            "stream_chunks": ["Resolved after grace!", "Resolved after grace!"],
        }
    }
    g_reg, g_driver, g_clock, _ = _make_driver_env(
        tmp_path / "grace", grace_behaviors, default_provider="chatgpt"
    )
    orig_factory = g_driver._playwright_factory

    class _TransientThenReadyPage(_FakePage):
        def __init__(self, context: _FakeBrowserContext, site_behaviors: dict[str, Any]) -> None:
            super().__init__(context, site_behaviors)
            self._checks = 0

        async def title(self) -> str:
            self._checks += 1
            if self._checks <= 4:
                return "Just a moment..."
            return "ChatGPT"

        def locator(self, selector: str) -> _FakeLocator:
            if selector == "body" and self._checks > 4:
                return _FakeLocator(
                    lambda: [
                        _FakeElementHandle(
                            visible=True,
                            text=(
                                "ChatGPT\nLog in\nSign up for free\nGet responses tailored to you"
                            ),
                        )
                    ]
                )
            return super().locator(selector)

        def get_by_role(self, role: str, name: Any = None) -> _FakeLocator:
            if role in {"textbox", "combobox"} and self._checks <= 5:
                # Composer hydrates slowly after Cloudflare JS check clears
                return _FakeLocator(lambda: [])
            return super().get_by_role(role, name=name)

    async def grace_pw_factory() -> _FakePlaywrightRuntime:
        rt = await orig_factory()

        async def _launch(**kwargs: Any) -> _FakeBrowserContext:
            rt.launch_calls.append(dict(kwargs))
            ctx = _FakeBrowserContext(rt.site_behaviors, kwargs)

            async def _new_page() -> _FakePage:
                p = _TransientThenReadyPage(ctx, rt.site_behaviors)
                ctx.pages.append(p)
                ctx.all_created_pages.append(p)
                return p

            ctx.new_page = _new_page  # type: ignore[method-assign]
            rt.contexts.append(ctx)
            return ctx

        rt.chromium.launch_persistent_context = _launch  # type: ignore[method-assign]
        return rt

    g_driver._playwright_factory = grace_pw_factory
    res_grace = await _run_with_clock(
        g_driver.query("What is KV caching?", preferred_site="chatgpt"), g_clock, steps=60
    )
    assert res_grace.site == "chatgpt"
    assert res_grace.content == "Resolved after grace!"
    assert g_reg.get_effective_site_status("chatgpt")["status"] == "healthy"

    # 3) Persistent "Just a moment..." past the grace window still raises WebLlmNeedsHumanError
    class _StuckCloudflarePage(_FakePage):
        async def title(self) -> str:
            return "Just a moment..."

        def get_by_role(self, role: str, name: Any = None) -> _FakeLocator:
            if role in {"textbox", "combobox"}:
                return _FakeLocator(lambda: [])
            return super().get_by_role(role, name=name)

    async def stuck_pw_factory() -> _FakePlaywrightRuntime:
        rt = await orig_factory()

        async def _launch(**kwargs: Any) -> _FakeBrowserContext:
            rt.launch_calls.append(dict(kwargs))
            ctx = _FakeBrowserContext(rt.site_behaviors, kwargs)

            async def _new_page() -> _FakePage:
                p = _StuckCloudflarePage(ctx, rt.site_behaviors)
                ctx.pages.append(p)
                ctx.all_created_pages.append(p)
                return p

            ctx.new_page = _new_page  # type: ignore[method-assign]
            rt.contexts.append(ctx)
            return ctx

        rt.chromium.launch_persistent_context = _launch  # type: ignore[method-assign]
        return rt

    await g_driver.close_browser()
    g_driver._playwright_factory = stuck_pw_factory
    with pytest.raises((WebLlmNeedsHumanError, WebLlmUnavailableError)):
        await g_driver.query("Should fail when Cloudflare never clears", preferred_site="chatgpt")
    assert g_reg.get_effective_site_status("chatgpt")["status"] == "needs_human_login"
    await g_driver.aclose()


@pytest.mark.anyio
async def test_handoff_pages_deduplicate_and_close_stale_tabs(tmp_path: Path) -> None:
    behaviors: dict[str, Any] = {
        "https://chatgpt.com": {
            "body_text": "Sign in to continue\nCreate an account",
            "hide_textboxes": True,
        }
    }
    reg, driver, _clock, runtimes = _make_driver_env(
        tmp_path, behaviors, default_provider="chatgpt"
    )
    reg.update_settings(
        providers={
            "gemini": {"enabled": False},
            "chatgpt": {"enabled": True},
        }
    )

    with pytest.raises(WebLlmNeedsHumanError):
        await driver.query("First attempt", preferred_site="chatgpt")
    ctx = runtimes[0].contexts[0]
    tab1 = ctx.all_created_pages[1]
    assert not tab1.is_closed()
    assert driver.active_tabs == 1

    # Resume and hit a second handoff: tab1 must be closed so only tab2 remains open
    driver.resume_site("chatgpt")
    with pytest.raises(WebLlmNeedsHumanError):
        await driver.query("Second attempt", preferred_site="chatgpt")
    tab2 = ctx.all_created_pages[2]
    assert tab1.is_closed()
    assert not tab2.is_closed()
    assert driver.active_tabs == 1

    # Direct _set_handoff_page replacement also closes prior tab
    tab3 = await ctx.new_page()
    await driver._set_handoff_page("chatgpt", tab3)
    assert tab2.is_closed()
    assert not tab3.is_closed()
    assert driver.active_tabs == 1
    await driver.aclose()


@pytest.mark.anyio
async def test_katex_dom_to_markdown_extractor_and_contract(tmp_path: Path) -> None:
    # 1) Verify JS serializer contract for KaTeX/MathJax, Markdown, and chrome stripping
    assert "closest" not in _EXTRACT_RESPONSE_MARKDOWN_JS
    for token in (
        'annotation[encoding="application/x-tex"]',
        "data-math",
        "katex-display",
        "katex-html",
        "katex-mathml",
        "sr-only",
        "Opens in a new window",
        "serializeNodeToMarkdown",
    ):
        assert token in _EXTRACT_RESPONSE_MARKDOWN_JS
    assert "serializeNodeToMarkdown" in _EXTRACT_MAIN_BLOCKS_JS

    # 2) Python helper prefers DOM-to-Markdown evaluate output over raw inner_text
    class _KatexElement(_FakeElementHandle):
        async def evaluate(self, script: str) -> Any:
            if "serializeNodeToMarkdown" in script:
                return (
                    "## How KV Caching Works\n\n"
                    "Generating token $t + 1$ projects $Q_{t+1}$:\n\n"
                    "$$\n"
                    "\\text{Attn}(Q_{t+1}, K_{\\le t+1}, V_{\\le t+1})\n"
                    "$$\n\n"
                    "```python\n"
                    "cache.append((k_new, v_new))\n"
                    "```"
                )
            return await super().evaluate(script)

    katex_el = _KatexElement(
        visible=True,
        text=("Opens in a new window\nSource: Medium\nGenerating token t + 1 t+1 projects Q Q t+1"),
    )
    extracted = await _extract_element_response_text(katex_el)
    assert "$Q_{t+1}$" in extracted
    assert "$t + 1$" in extracted
    assert "$$" in extracted
    assert "## How KV Caching Works" in extracted
    assert "```python\ncache.append((k_new, v_new))\n```" in extracted
    assert "Q Q" not in extracted
    assert "t + 1 t+1" not in extracted
    assert "Opens in a new window" not in extracted

    # Fallback to inner_text when evaluate returns None
    plain_el = _FakeElementHandle(visible=True, text="Plain inner_text fallback")
    assert await _extract_element_response_text(plain_el) == "Plain inner_text fallback"

    # 3) End-to-end driver.query() picks up DOM-to-Markdown serializer output cleanly
    behaviors: dict[str, Any] = {
        "https://chatgpt.com": {
            "stream_chunks": ["raw fallback unused"],
        }
    }
    _, driver, clock, _ = _make_driver_env(tmp_path, behaviors, default_provider="chatgpt")
    orig_factory = driver._playwright_factory

    class _KatexPage(_FakePage):
        def _response_items(self) -> list[_FakeElementHandle]:
            if not self.submitted_prompts:
                return []
            self._poll_step += 1
            return [_KatexElement(visible=True, text="Q Q doubled fallback")]

    async def katex_pw_factory() -> _FakePlaywrightRuntime:
        rt = await orig_factory()

        async def _launch(**kwargs: Any) -> _FakeBrowserContext:
            rt.launch_calls.append(dict(kwargs))
            ctx = _FakeBrowserContext(rt.site_behaviors, kwargs)

            async def _new_page() -> _FakePage:
                p = _KatexPage(ctx, rt.site_behaviors)
                ctx.pages.append(p)
                ctx.all_created_pages.append(p)
                return p

            ctx.new_page = _new_page  # type: ignore[method-assign]
            rt.contexts.append(ctx)
            return ctx

        rt.chromium.launch_persistent_context = _launch  # type: ignore[method-assign]
        return rt

    driver._playwright_factory = katex_pw_factory
    res = await _run_with_clock(
        driver.query("What is KV caching?", preferred_site="chatgpt"), clock
    )
    assert res.content == extracted
    await driver.aclose()


@pytest.mark.anyio
async def test_chatgpt_form_and_footer_composer_and_guest_nudge_autodismiss(
    tmp_path: Path,
) -> None:
    # 1) Prompt-finding chrome exclusion must NEVER exclude <form>, <footer>, [role="contentinfo"]
    for forbidden in ("form", "footer", "contentinfo"):
        assert forbidden not in _CHROME_ANCESTOR_JS
    for required in ("nav", "aside", "header"):
        assert required in _CHROME_ANCESTOR_JS

    # Response selectors include ChatGPT guest-mode unauth-mweb selectors
    assert '[data-message-role="assistant"]' in _RESPONSE_SELECTORS_BY_SITE["chatgpt"]
    assert "[data-assistant-markdown]" in _RESPONSE_SELECTORS_BY_SITE["chatgpt"]
    assert "display === 'contents'" in _EXTRACT_MAIN_BLOCKS_JS

    # ARIA parser retains [role="contentinfo"] composer and extracts [ref=...]
    contentinfo_snap = (
        '- navigation:\n  - textbox "Search"\n'
        '- contentinfo:\n  - textbox "Ask ChatGPT" [ref=e155] [box=431,344,618,24]\n'
    )
    assert _parse_aria_snapshot_candidates(contentinfo_snap) == [("textbox", "Ask ChatGPT", "e155")]
    assert _parse_aria_snapshot_editables(contentinfo_snap) == [("textbox", "Ask ChatGPT")]

    # 2) Logged-out ChatGPT with <form>/<footer> composer + soft "Stay logged out" modal
    #    auto-dismisses the soft nudge and succeeds; a blocking login modal still fails.
    behaviors: dict[str, Any] = {
        "https://chatgpt.com": {
            "title": "ChatGPT: Chat, Work, Create & Code with AI",
            "body_text": "Log in\nSign up for free\nGet responses tailored to you\nAsk ChatGPT",
            "stream_chunks": [
                "ChatGPT said:\n\n364\nCopy response",
                "ChatGPT said:\n\n364\nCopy response",
            ],
        }
    }
    reg, driver, clock, _ = _make_driver_env(tmp_path, behaviors, default_provider="chatgpt")
    reg.update_settings(
        providers={
            "gemini": {"enabled": False},
            "chatgpt": {"enabled": True},
        }
    )
    orig_factory = driver._playwright_factory

    nudge_clicks: list[str] = []
    login_clicks: list[str] = []

    class _GuestNudgePage(_FakePage):
        def __init__(self, context: _FakeBrowserContext, site_behaviors: dict[str, Any]) -> None:
            super().__init__(context, site_behaviors)
            self._nudge_open = True
            self._blocking_only = bool(site_behaviors.get(self.url, {}).get("blocking_only", False))

        async def goto(self, url: str, **kwargs: Any) -> None:
            await super().goto(url, **kwargs)
            self._blocking_only = bool(self._behaviors.get(url, {}).get("blocking_only", False))
            self._nudge_open = True
            self._dialogs = [
                _FakeElementHandle(
                    visible=True,
                    text=(
                        "Welcome back. Log in or sign up"
                        if self._blocking_only
                        else "Log in or sign up\nStay logged out"
                    ),
                )
            ]

        def get_by_role(self, role: str, name: Any = None) -> _FakeLocator:
            if role == "button":
                pattern = name.pattern if hasattr(name, "pattern") else str(name or "")
                if "stay" in pattern.lower():
                    if not self._nudge_open:
                        return _FakeLocator(lambda: [])
                    if self._blocking_only:
                        return _FakeLocator(
                            lambda: [
                                _FakeElementHandle(
                                    visible=True,
                                    name="Log in",
                                    text="Log in",
                                    on_click=lambda: login_clicks.append("Log in"),
                                )
                            ]
                        )

                    def _dismiss() -> None:
                        nudge_clicks.append("Stay logged out")
                        self._nudge_open = False
                        self._dialogs = []

                    return _FakeLocator(
                        lambda: [
                            _FakeElementHandle(
                                visible=True,
                                name="Stay logged out",
                                text="Stay logged out",
                                on_click=_dismiss,
                            )
                        ]
                    )
            return super().get_by_role(role, name=name)

    async def nudge_pw_factory() -> _FakePlaywrightRuntime:
        rt = await orig_factory()

        async def _launch(**kwargs: Any) -> _FakeBrowserContext:
            rt.launch_calls.append(dict(kwargs))
            ctx = _FakeBrowserContext(rt.site_behaviors, kwargs)

            async def _new_page() -> _FakePage:
                p = _GuestNudgePage(ctx, rt.site_behaviors)
                ctx.pages.append(p)
                ctx.all_created_pages.append(p)
                return p

            ctx.new_page = _new_page  # type: ignore[method-assign]
            rt.contexts.append(ctx)
            return ctx

        rt.chromium.launch_persistent_context = _launch  # type: ignore[method-assign]
        return rt

    driver._playwright_factory = nudge_pw_factory
    res = await _run_with_clock(driver.query("What is 14 x 26 ?", preferred_site="chatgpt"), clock)
    assert res.site == "chatgpt"
    assert res.content == "364"
    assert nudge_clicks == ["Stay logged out"]
    assert login_clicks == []
    assert reg.get_effective_site_status("chatgpt")["status"] == "healthy"

    # Real blocking modal without guest dismiss option is NOT clicked and fails with NeedsHuman
    behaviors["https://chatgpt.com"] = {
        "title": "ChatGPT",
        "body_text": "ChatGPT\nLog in\nSign up",
        "blocking_only": True,
    }
    with pytest.raises((WebLlmNeedsHumanError, WebLlmUnavailableError)):
        await driver.query("Blocked modal test", preferred_site="chatgpt")
    assert login_clicks == []
    assert reg.get_effective_site_status("chatgpt")["status"] == "needs_human_login"
    await driver.aclose()


@pytest.mark.anyio
async def test_gemini_placeholder_guard_and_tier3_ref_boxes(tmp_path: Path) -> None:
    # 1) Bare brand/status placeholders never count as completed replies
    for ph in ("Gemini", "ChatGPT", "Thinking", "Thinking...", "Just a second...", "Show thinking"):
        assert _is_placeholder_response(ph) is True
        assert _is_ui_disclaimer_or_chrome(ph) is True
    assert _is_placeholder_response("KV caching stores past K and V tensors.") is False
    assert (
        clean_extracted_response("Gemini said\n\nOpens in a new window\n364\nCopy response")
        == "364"
    )

    # 2) Gemini <model-response> emitting "Gemini" / "Thinking..." before streaming real answer
    behaviors: dict[str, Any] = {
        "https://gemini.google.com/app": {
            "stop_visible_polls": 0,  # Even without stop button, placeholder must not settle!
            "stream_chunks": [
                "Gemini",
                "Thinking...",
                "Show thinking",
                "Gemini said\n\nKV caching reuses $K_{1:t}$ for query $Q_t$.\nCopy",
                "Gemini said\n\nKV caching reuses $K_{1:t}$ for query $Q_t$.\nCopy",
            ],
        }
    }
    reg, driver, clock, _ = _make_driver_env(tmp_path, behaviors, default_provider="gemini")
    res = await _run_with_clock(
        driver.query("Explain KV caching", preferred_site="gemini"), clock, steps=60
    )
    assert res.site == "gemini"
    assert res.content == "KV caching reuses $K_{1:t}$ for query $Q_t$."
    assert reg.get_effective_site_status("gemini")["status"] == "healthy"
    await driver.aclose()

    # 3) Tier 3 uses boxes=True and page.get_by_ref(ref) when available
    ref_calls: list[str] = []

    async def ref_resolver(task: str, aria_ai: str, context: str) -> dict[str, Any] | None:
        if task == "locate_prompt":
            return {"role": "textbox", "name": "Ask ChatGPT", "ref": "e155"}
        return None

    ref_behaviors: dict[str, Any] = {
        "https://chatgpt.com": {
            "hide_textboxes": True,
            "aria_snapshot_yaml": '- main:\n  - paragraph "No textbox"\n',
            "aria_snapshot_ai_yaml": (
                "- contentinfo [ref=e135]:\n"
                '  - textbox "Ask ChatGPT" [ref=e155] [box=431,344,618,24]\n'
            ),
            "stream_chunks": ["Resolved via get_by_ref!", "Resolved via get_by_ref!"],
        }
    }
    _, ref_driver, ref_clock, ref_runtimes = _make_driver_env(
        tmp_path / "ref",
        ref_behaviors,
        default_provider="chatgpt",
        llm_aria_resolver=ref_resolver,
    )
    orig_ref_factory = ref_driver._playwright_factory

    class _RefPage(_FakePage):
        def get_by_ref(self, ref: str) -> _FakeLocator:
            ref_calls.append(ref)
            if ref == "e155":
                return _FakeLocator(
                    lambda: [
                        _FakeElementHandle(
                            visible=True,
                            on_fill=self._handle_fill,
                            on_press=lambda _k: self._handle_submit(),
                        )
                    ]
                )
            return _FakeLocator(lambda: [])

    async def ref_pw_factory() -> _FakePlaywrightRuntime:
        rt = await orig_ref_factory()

        async def _launch(**kwargs: Any) -> _FakeBrowserContext:
            rt.launch_calls.append(dict(kwargs))
            ctx = _FakeBrowserContext(rt.site_behaviors, kwargs)

            async def _new_page() -> _FakePage:
                p = _RefPage(ctx, rt.site_behaviors)
                ctx.pages.append(p)
                ctx.all_created_pages.append(p)
                return p

            ctx.new_page = _new_page  # type: ignore[method-assign]
            rt.contexts.append(ctx)
            return ctx

        rt.chromium.launch_persistent_context = _launch  # type: ignore[method-assign]
        return rt

    ref_driver._playwright_factory = ref_pw_factory
    res_ref = await _run_with_clock(
        ref_driver.query("Test ref locator", preferred_site="chatgpt"), ref_clock, steps=60
    )
    assert res_ref.content == "Resolved via get_by_ref!"
    assert ref_calls == ["e155"]
    ref_page = ref_runtimes[0].contexts[0].all_created_pages[1]
    assert any(
        c.get("depth") == 6 and c.get("mode") == "ai" and c.get("boxes") is True
        for c in ref_page.aria_snapshot_calls
    )
    await ref_driver.aclose()
