"""Hermetic unit tests for BrowserSubagent, sliding window, guardrails, and checkpoints."""

from __future__ import annotations

import asyncio
import json
import struct
import zlib
from pathlib import Path
from typing import Any

import pytest

import assistant_agent.agent.activity  # noqa: F401
from assistant_agent.browser.client import BrowserStaleRefError
from assistant_agent.browser.policy import (
    BrowserDomainApprovalRequiredError,
    BrowserDomainBlockedError,
    BrowserPolicyStore,
)
from assistant_agent.browser.subagent import BrowserSubagent
from assistant_agent.config import ModelProfile, default_model_profiles
from assistant_agent.llm import LLMResponse, LLMToolCall


def _make_png_bytes() -> bytes:
    row = b"\x00\x10\x20\x30"
    ihdr = struct.pack("!IIBBBBB", 1, 1, 8, 2, 0, 0, 0)

    def _chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack("!I", len(data)) + tag + data + struct.pack("!I", crc)

    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IDAT", zlib.compress(row))
        + _chunk(b"IEND", b"")
    )


class _ScriptedLocalLLM:
    def __init__(self, responses: list[LLMResponse]) -> None:
        self._responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    async def health_check(self) -> bool:
        return True

    async def chat_completion(
        self,
        profile: ModelProfile,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        max_tokens: int | None = None,
        reasoning_effort: str | None = None,
    ) -> LLMResponse:
        self.calls.append(
            {
                "profile": profile.model,
                "messages": list(messages),
                "tools": tools,
                "reasoning_effort": reasoning_effort,
            }
        )
        if not self._responses:
            raise AssertionError("ScriptedLocalLLM ran out of responses")
        return self._responses.pop(0)


class _FakeVisionInspector:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, bool]] = []

    async def inspect_image(
        self,
        path: str,
        prompt: str = "",
        dry_run: bool = False,
    ) -> dict[str, Any]:
        self.calls.append((path, prompt, dry_run))
        return {"ok": True, "analysis": "Canvas shows a green Check badge at @e3."}


class _FakeBrowserClient:
    def __init__(self, policy_store: BrowserPolicyStore, repo_root: Path) -> None:
        self.policy_store = policy_store
        self.repo_root = repo_root
        self.profile_dir = repo_root / "runtime" / "browser-profiles" / "browser_agent"
        self.session_name = "browser_agent"
        self._active = False
        self._last_snapshot_tree: str | None = None
        self._last_snapshot_refs: dict[str, Any] | None = None
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.click_errors: list[Exception] = []
        self.unchanged_clicks: bool = False
        self.current_url = "about:blank"

    async def open(
        self,
        url: str = "about:blank",
        *,
        run_allowed_domains: Any = None,
        timeout_ms: int | None = None,
        wait_until: str = "load",
    ) -> dict[str, Any]:
        self.calls.append(("open", {"url": url, "wait_until": wait_until}))
        decision = self.policy_store.evaluate_url(url, run_allowed_domains=run_allowed_domains)
        if decision.decision == "blocked":
            raise BrowserDomainBlockedError(url, decision.domain, decision.reason)
        if decision.decision == "needs_approval":
            raise BrowserDomainApprovalRequiredError(url, decision.domain, decision.reason)
        self._active = True
        self.current_url = url
        return {"url": url, "title": f"Title for {decision.domain}"}

    async def snapshot(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("snapshot", dict(kwargs)))
        tree = self._last_snapshot_tree or (
            '- textbox "Search" [ref=e1]\n- button "Go" [ref=e2]\n'
            '- link "Download PDF" [ref=e3]\n- button "Sign in" [ref=e4]'
        )
        refs = self._last_snapshot_refs or {
            "e1": {"role": "textbox", "name": "Search"},
            "e2": {"role": "button", "name": "Go"},
            "e3": {"role": "link", "name": "Download PDF"},
            "e4": {"role": "button", "name": "Sign in"},
        }
        self._last_snapshot_tree = tree
        self._last_snapshot_refs = refs
        return {"snapshot": tree, "refs": refs, "url": self.current_url}

    async def read(self, url: str | None = None, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("read", {"url": url, **kwargs}))
        if url is not None:
            decision = self.policy_store.evaluate_url(
                url, run_allowed_domains=kwargs.get("run_allowed_domains")
            )
            if decision.decision == "blocked":
                raise BrowserDomainBlockedError(url, decision.domain, decision.reason)
            if decision.decision == "needs_approval":
                raise BrowserDomainApprovalRequiredError(url, decision.domain, decision.reason)
        return {"url": url or self.current_url, "markdown": "# Page Content\nHello world."}

    async def click(self, ref_or_selector: str, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("click", {"ref": ref_or_selector, **kwargs}))
        if self.click_errors:
            raise self.click_errors.pop(0)
        if self.unchanged_clicks:
            return {
                "clicked": ref_or_selector,
                "observation": {
                    "url": self.current_url,
                    "snapshot": {"kind": "unchanged", "baseRevision": 1, "revision": 2},
                },
            }
        return {
            "clicked": ref_or_selector,
            "observation": {
                "url": self.current_url,
                "snapshot": {"kind": "delta", "tree": "- text: Updated", "refs": {}},
            },
        }

    async def fill(self, ref_or_selector: str, text: str, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("fill", {"ref": ref_or_selector, "text": text, **kwargs}))
        return {
            "filled": ref_or_selector,
            "observation": {"url": self.current_url, "snapshot": {"kind": "delta"}},
        }

    async def press(self, key: str, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("press", {"key": key, **kwargs}))
        return {
            "pressed": key,
            "observation": {"url": self.current_url, "snapshot": {"kind": "delta"}},
        }

    async def select(self, ref_or_selector: str, value: Any, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("select", {"ref": ref_or_selector, "value": value}))
        return {"selected": value}

    async def scroll(self, direction: str = "down", **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("scroll", {"direction": direction, **kwargs}))
        return {"scrolled": direction}

    async def wait(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("wait", dict(kwargs)))
        return {"waited": True}

    async def batch(self, steps: Any, **kwargs: Any) -> list[dict[str, Any]]:
        self.calls.append(("batch", {"steps": steps, **kwargs}))
        return [
            {
                "success": True,
                "result": {
                    "observation": {
                        "url": self.current_url,
                        "snapshot": {"kind": "delta", "tree": "- heading 'Results'"},
                    }
                },
            }
        ]

    async def upload(self, ref_or_selector: str, files: Any) -> dict[str, Any]:
        self.calls.append(("upload", {"ref": ref_or_selector, "files": files}))
        return {"uploaded": files}

    async def pdf(self, path: Any) -> dict[str, Any]:
        self.calls.append(("pdf", {"path": str(path)}))
        return {"path": str(path)}

    async def tabs(self, action: str = "list", **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("tabs", {"action": action, **kwargs}))
        return {"tabs": [{"id": "t1", "url": self.current_url}]}

    async def screenshot(self, path: Path | None = None, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("screenshot", {"path": str(path), **kwargs}))
        assert path is not None
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(_make_png_bytes())
        return {"path": str(path)}

    async def close(self, **kwargs: Any) -> bool:
        self._active = False
        return True


def _tc(cid: str, name: str, args: dict[str, Any]) -> LLMToolCall:
    return LLMToolCall(id=cid, name=name, arguments_raw=json.dumps(args))


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.mark.anyio
async def test_sliding_snapshot_window_and_action_batching(tmp_path: Path) -> None:
    policy = BrowserPolicyStore(tmp_path / "policy.json")
    policy.add_allowlist("example.com")
    client = _FakeBrowserClient(policy, tmp_path)
    vision = _FakeVisionInspector()

    llm = _ScriptedLocalLLM(
        [
            LLMResponse(
                "", None, (_tc("1", "browser_open", {"url": "https://example.com"}),), "primary", {}
            ),
            LLMResponse(
                "", None, (_tc("2", "browser_snapshot", {"interactive": True}),), "primary", {}
            ),
            LLMResponse(
                "",
                None,
                (_tc("3", "browser_fill", {"ref": "@e1", "text": "fedora", "press_enter": True}),),
                "primary",
                {},
            ),
            LLMResponse("", None, (_tc("4", "browser_click", {"ref": "@e2"}),), "primary", {}),
            LLMResponse("", None, (_tc("5", "browser_read", {}),), "primary", {}),
            LLMResponse("Done reading results.", None, (), "primary", {}),
        ]
    )

    events: list[dict[str, Any]] = []
    subagent = BrowserSubagent(
        llm_client=llm,  # type: ignore[arg-type]
        browser_client=client,  # type: ignore[arg-type]
        policy_store=policy,
        vision_inspector=vision,  # type: ignore[arg-type]
        default_profile=default_model_profiles()["primary"],
        snapshot_window=2,
    )

    _, res = await subagent.start_run(
        "Search example.com for fedora",
        on_step=events.append,
    )
    assert res.status == "completed"
    assert res.steps_completed == 5
    assert vision.calls == []  # Vision NOT called unless explicitly requested

    # Verify default wait_until="domcontentloaded" and fill+Enter batching
    assert client.calls[0] == (
        "open",
        {"url": "https://example.com", "wait_until": "domcontentloaded"},
    )
    assert client.calls[2][0] == "batch"
    assert client.calls[2][1]["steps"] == [
        ["fill", "@e1", "--", "fedora"],
        ["press", "--", "Enter"],
    ]

    # Verify sliding snapshot window collapsed steps 1..3 on final LLM call (#6)
    final_msgs = llm.calls[-1]["messages"]
    summary_msgs = [
        m for m in final_msgs if "[Prior Browser Steps Summary]" in str(m.get("content", ""))
    ]
    assert len(summary_msgs) == 1
    assert "Step 1: open https://example.com" in summary_msgs[0]["content"]
    assert "Step 2: snapshot" in summary_msgs[0]["content"]
    assert "Step 3: fill @e1 & press Enter" in summary_msgs[0]["content"]
    # Only the latest 2 steps' tool messages remain in the prompt
    tool_msgs = [m for m in final_msgs if m.get("role") == "tool"]
    assert len(tool_msgs) == 2
    assert any(ev["status"] == "completed" for ev in events)


@pytest.mark.anyio
async def test_loop_breaker_allows_3_retries_and_aborts_on_4th(tmp_path: Path) -> None:
    policy = BrowserPolicyStore(tmp_path / "policy.json")
    policy.add_allowlist("example.com")

    # Case A: 3 consecutive failures -> 4th attempt succeeds! Must NOT abort.
    client_ok = _FakeBrowserClient(policy, tmp_path)
    client_ok.click_errors = [
        BrowserStaleRefError("Ref @e2 is stale"),
        BrowserStaleRefError("Ref @e2 is stale"),
        BrowserStaleRefError("Ref @e2 is stale"),
    ]
    llm_ok = _ScriptedLocalLLM(
        [
            LLMResponse("", None, (_tc("c1", "browser_click", {"ref": "@e2"}),), "primary", {}),
            LLMResponse("", None, (_tc("c2", "browser_click", {"ref": "@e2"}),), "primary", {}),
            LLMResponse("", None, (_tc("c3", "browser_click", {"ref": "@e2"}),), "primary", {}),
            LLMResponse("", None, (_tc("c4", "browser_click", {"ref": "@e2"}),), "primary", {}),
            LLMResponse("Recovered on 4th try.", None, (), "primary", {}),
        ]
    )
    sub_ok = BrowserSubagent(
        llm_client=llm_ok,  # type: ignore[arg-type]
        browser_client=client_ok,  # type: ignore[arg-type]
        policy_store=policy,
    )
    _, res_ok = await sub_ok.start_run("Click button")
    assert res_ok.status == "completed"
    assert res_ok.steps_completed == 4

    # Case B: 4 consecutive identical failures -> aborts cleanly
    client_fail = _FakeBrowserClient(policy, tmp_path)
    client_fail.click_errors = [BrowserStaleRefError("Ref @e2 is stale")] * 4
    llm_fail = _ScriptedLocalLLM(
        [
            LLMResponse("", None, (_tc("f1", "browser_click", {"ref": "@e2"}),), "primary", {}),
            LLMResponse("", None, (_tc("f2", "browser_click", {"ref": "@e2"}),), "primary", {}),
            LLMResponse("", None, (_tc("f3", "browser_click", {"ref": "@e2"}),), "primary", {}),
            LLMResponse("", None, (_tc("f4", "browser_click", {"ref": "@e2"}),), "primary", {}),
        ]
    )
    sub_fail = BrowserSubagent(
        llm_client=llm_fail,  # type: ignore[arg-type]
        browser_client=client_fail,  # type: ignore[arg-type]
        policy_store=policy,
    )
    _, res_fail = await sub_fail.start_run("Click broken button")
    assert res_fail.status == "loop_breaker_triggered"
    assert res_fail.repeated_failure is not None
    assert res_fail.repeated_failure["consecutive_count"] == 4


@pytest.mark.anyio
async def test_soft_checkpoint_and_continue_plus_15(tmp_path: Path) -> None:
    policy = BrowserPolicyStore(tmp_path / "policy.json")
    policy.update_settings(step_checkpoint=3)
    client = _FakeBrowserClient(policy, tmp_path)

    llm = _ScriptedLocalLLM(
        [
            LLMResponse("", None, (_tc("s1", "browser_snapshot", {}),), "primary", {}),
            LLMResponse(
                "", None, (_tc("s2", "browser_scroll", {"direction": "down"}),), "primary", {}
            ),
            LLMResponse(
                "", None, (_tc("s3", "browser_scroll", {"direction": "down"}),), "primary", {}
            ),
            # After checkpoint continue (+15 -> limit 18):
            LLMResponse("", None, (_tc("s4", "browser_read", {}),), "primary", {}),
            LLMResponse("Finished after checkpoint.", None, (), "primary", {}),
        ]
    )
    subagent = BrowserSubagent(
        llm_client=llm,  # type: ignore[arg-type]
        browser_client=client,  # type: ignore[arg-type]
        policy_store=policy,
    )
    state, res1 = await subagent.start_run("Long scroll task")
    assert res1.status == "checkpoint_reached"
    assert res1.steps_completed == 3
    assert res1.step_limit == 3

    res2 = await subagent.continue_from_checkpoint(state)
    assert res2.status == "completed"
    assert res2.step_limit == 18
    assert res2.steps_completed == 4


@pytest.mark.anyio
async def test_unknown_domain_3_choice_approvals(tmp_path: Path) -> None:
    # 1. allow_once: allows for this run without persisting to allowlist
    p1 = BrowserPolicyStore(tmp_path / "p1.json")
    c1 = _FakeBrowserClient(p1, tmp_path)
    llm1 = _ScriptedLocalLLM(
        [
            LLMResponse(
                "",
                None,
                (_tc("o1", "browser_open", {"url": "https://docs.python.org"}),),
                "primary",
                {},
            ),
            LLMResponse("Opened docs once.", None, (), "primary", {}),
        ]
    )
    sub1 = BrowserSubagent(llm_client=llm1, browser_client=c1, policy_store=p1)  # type: ignore[arg-type]
    st1, res1 = await sub1.start_run("Open python docs")
    assert res1.status == "awaiting_approval"
    assert res1.pending_approval is not None
    assert res1.pending_approval.kind == "browser_domain"
    assert res1.pending_approval.domain == "docs.python.org"
    assert res1.pending_approval.allowed_decisions == ("allow_once", "always_allow", "block")

    res1_done = await sub1.resume_after_approval(st1, decision="allow_once")
    assert res1_done.status == "completed"
    assert "docs.python.org" in res1_done.run_allowed_domains
    assert "docs.python.org" not in p1.get().allowlist

    # 2. always_allow: persists to allowlist
    p2 = BrowserPolicyStore(tmp_path / "p2.json")
    c2 = _FakeBrowserClient(p2, tmp_path)
    llm2 = _ScriptedLocalLLM(
        [
            LLMResponse(
                "",
                None,
                (_tc("o2", "browser_open", {"url": "https://docs.python.org"}),),
                "primary",
                {},
            ),
            LLMResponse("Always allowed docs.", None, (), "primary", {}),
        ]
    )
    sub2 = BrowserSubagent(llm_client=llm2, browser_client=c2, policy_store=p2)  # type: ignore[arg-type]
    st2, res2 = await sub2.start_run("Open python docs")
    assert res2.status == "awaiting_approval"
    res2_done = await sub2.resume_after_approval(st2, decision="always_allow")
    assert res2_done.status == "completed"
    assert "docs.python.org" in p2.get().allowlist

    # 3. block: adds to blocklist and aborts cleanly with zero page load
    p3 = BrowserPolicyStore(tmp_path / "p3.json")
    c3 = _FakeBrowserClient(p3, tmp_path)
    llm3 = _ScriptedLocalLLM(
        [
            LLMResponse(
                "",
                None,
                (_tc("o3", "browser_open", {"url": "https://untrusted.example"}),),
                "primary",
                {},
            ),
        ]
    )
    sub3 = BrowserSubagent(llm_client=llm3, browser_client=c3, policy_store=p3)  # type: ignore[arg-type]
    st3, res3 = await sub3.start_run("Open untrusted")
    assert res3.status == "awaiting_approval"
    res3_done = await sub3.resume_after_approval(st3, decision="block")
    assert res3_done.status == "blocked"
    assert "untrusted.example" in p3.get().blocklist
    assert c3._active is False


@pytest.mark.anyio
async def test_sensitive_action_guardrails_and_toggle(tmp_path: Path) -> None:
    policy = BrowserPolicyStore(tmp_path / "policy.json")
    policy.add_allowlist("example.com")
    client = _FakeBrowserClient(policy, tmp_path)

    llm = _ScriptedLocalLLM(
        [
            LLMResponse("", None, (_tc("s1", "browser_snapshot", {}),), "primary", {}),
            LLMResponse(
                "",
                None,
                (_tc("u1", "browser_upload", {"ref": "@e1", "files": ["a.txt"]}),),
                "primary",
                {},
            ),
            LLMResponse(
                "", None, (_tc("d1", "browser_click", {"ref": "@e3"}),), "primary", {}
            ),  # Download PDF
            LLMResponse(
                "", None, (_tc("a1", "browser_click", {"ref": "@e4"}),), "primary", {}
            ),  # Sign in
            LLMResponse("All guarded actions handled.", None, (), "primary", {}),
        ]
    )
    subagent = BrowserSubagent(llm_client=llm, browser_client=client, policy_store=policy)  # type: ignore[arg-type]

    # 1) Upload triggers guardrail -> approve -> executes
    st, r_up = await subagent.start_run("Upload, download, sign in")
    assert r_up.status == "awaiting_approval"
    assert r_up.pending_approval is not None
    assert r_up.pending_approval.kind == "browser_action"
    assert r_up.pending_approval.guardrail_key == "confirm_uploads"

    r_dl = await subagent.resume_after_approval(st, decision="approved")
    assert any(c[0] == "upload" for c in client.calls)
    # 2) Download click triggers guardrail -> deny -> does NOT click @e3
    assert r_dl.status == "awaiting_approval"
    assert r_dl.pending_approval is not None
    assert r_dl.pending_approval.guardrail_key == "confirm_downloads"

    r_auth = await subagent.resume_after_approval(st, decision="denied")
    assert not any(c[0] == "click" and c[1].get("ref") == "@e3" for c in client.calls)
    # 3) Auth submit click triggers guardrail -> approve -> executes
    assert r_auth.status == "awaiting_approval"
    assert r_auth.pending_approval is not None
    assert r_auth.pending_approval.guardrail_key == "confirm_auth_or_checkout_submits"

    r_fin = await subagent.resume_after_approval(st, decision="approved")
    assert r_fin.status == "completed"
    assert any(c[0] == "click" and c[1].get("ref") == "@e4" for c in client.calls)

    # Toggle guardrails OFF -> none prompt
    policy.update_settings(
        action_guardrails={
            "confirm_uploads": False,
            "confirm_downloads": False,
            "confirm_auth_or_checkout_submits": False,
        }
    )
    client2 = _FakeBrowserClient(policy, tmp_path)
    llm2 = _ScriptedLocalLLM(
        [
            LLMResponse("", None, (_tc("s2", "browser_snapshot", {}),), "primary", {}),
            LLMResponse(
                "",
                None,
                (_tc("u2", "browser_upload", {"ref": "@e1", "files": ["b.txt"]}),),
                "primary",
                {},
            ),
            LLMResponse("", None, (_tc("p2", "browser_pdf", {"path": "out.pdf"}),), "primary", {}),
            LLMResponse("", None, (_tc("a2", "browser_click", {"ref": "@e4"}),), "primary", {}),
            LLMResponse("Ran without prompts.", None, (), "primary", {}),
        ]
    )
    sub2 = BrowserSubagent(llm_client=llm2, browser_client=client2, policy_store=policy)  # type: ignore[arg-type]
    _, r_off = await sub2.start_run("Run unguarded")
    assert r_off.status == "completed"


@pytest.mark.anyio
async def test_vision_escalation_and_takeover_signal(tmp_path: Path) -> None:
    policy = BrowserPolicyStore(tmp_path / "policy.json")
    client = _FakeBrowserClient(policy, tmp_path)
    vision = _FakeVisionInspector()

    llm = _ScriptedLocalLLM(
        [
            LLMResponse(
                "",
                None,
                (_tc("v1", "browser_visual_inspect", {"question": "Where is the green badge?"}),),
                "primary",
                {},
            ),
            LLMResponse("Badge is at @e3.", None, (), "primary", {}),
        ]
    )
    subagent = BrowserSubagent(
        llm_client=llm,  # type: ignore[arg-type]
        browser_client=client,  # type: ignore[arg-type]
        policy_store=policy,
        vision_inspector=vision,  # type: ignore[arg-type]
    )
    _, res = await subagent.start_run("Inspect badge visually")
    assert res.status == "completed"
    assert len(vision.calls) == 1
    assert any(c[0] == "screenshot" and c[1].get("annotate") is True for c in client.calls)

    # Takeover signal stops cleanly without closing browser
    takeover_ev = asyncio.Event()
    takeover_ev.set()
    client._active = True
    _, res_to = await subagent.start_run("Run something", takeover_event=takeover_ev)
    assert res_to.status == "takeover_requested"
    assert client._active is True
