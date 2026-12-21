"""Hermetic unit & API tests for Task 15C.1 Telegram outbound long-polling integration."""

from __future__ import annotations

import asyncio
import json
import stat
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from assistant_agent.agent.orchestrator import ApprovalResolutionResult, TurnResult
from assistant_agent.api.app import create_app
from assistant_agent.api.event_bus import EventBus
from assistant_agent.config import DaemonConfig, ModelProfile
from assistant_agent.memory.dlp import contains_runtime_secret
from assistant_agent.policy import PolicyEngine, PolicyTier
from assistant_agent.storage import ApprovalStatus
from assistant_agent.telegram import (
    TelegramBotService,
    TelegramConfigStore,
    TelegramValidationError,
    chunk_telegram_text,
)
from assistant_agent.telegram.service import TELEGRAM_MAX_CALLBACK_BYTES

TEST_TOKEN = "phase15c1-test-token"
AUTH_HEADERS = {"Authorization": f"Bearer {TEST_TOKEN}"}
FAKE_BOT_TOKEN = "123456789:AAFakeTelegramBotTokenSecret_ab12"
ALLOWED_UID = 111222333
OTHER_UID = 999888777


class _NoopLLM:
    async def health_check(self) -> bool:
        return True

    async def aclose(self) -> None:
        return None


class _NoopHub:
    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None

    def list_connected_servers(self) -> dict[str, int]:
        return {}

    def list_openai_tools(self) -> list[dict[str, Any]]:
        return []


class _FakeBot:
    def __init__(self, token: str = FAKE_BOT_TOKEN, *, username: str = "assistant_test_bot"):
        self.token = token
        self.username = username
        self.sent_messages: list[dict[str, Any]] = []
        self.edited_messages: list[dict[str, Any]] = []
        self._next_msg_id = 100

    async def get_me(self) -> Any:
        return SimpleNamespace(username=self.username)

    async def send_message(
        self,
        *,
        chat_id: int,
        text: str,
        reply_markup: Any = None,
    ) -> Any:
        msg_id = self._next_msg_id
        self._next_msg_id += 1
        self.sent_messages.append(
            {
                "chat_id": chat_id,
                "message_id": msg_id,
                "text": text,
                "reply_markup": reply_markup,
            }
        )
        return SimpleNamespace(message_id=msg_id)

    async def edit_message_text(
        self,
        *,
        chat_id: int,
        message_id: int,
        text: str,
        reply_markup: Any = None,
    ) -> Any:
        self.edited_messages.append(
            {
                "chat_id": chat_id,
                "message_id": message_id,
                "text": text,
                "reply_markup": reply_markup,
            }
        )
        return SimpleNamespace(message_id=message_id)


class _FakeUpdater:
    def __init__(self) -> None:
        self.running = False
        self.start_calls: list[dict[str, Any]] = []
        self.stop_calls = 0

    async def start_polling(self, *, drop_pending_updates: bool = False) -> None:
        self.start_calls.append({"drop_pending_updates": drop_pending_updates})
        self.running = True

    async def stop(self) -> None:
        self.stop_calls += 1
        self.running = False


class _FakeApplication:
    def __init__(self, token: str) -> None:
        self.token = token
        self.bot = _FakeBot(token)
        self.updater = _FakeUpdater()
        self.running = False
        self.initialized = False
        self.shutdown_called = False
        self.run_polling_called = False

    async def initialize(self) -> None:
        self.initialized = True

    async def start(self) -> None:
        self.running = True

    async def stop(self) -> None:
        self.running = False

    async def shutdown(self) -> None:
        self.shutdown_called = True

    def run_polling(self, *args: Any, **kwargs: Any) -> None:
        self.run_polling_called = True
        raise AssertionError("run_polling() must NEVER be called")


class _FakeCallbackQuery:
    def __init__(self, data: str, text: str = "Approval prompt") -> None:
        self.data = data
        self.message = SimpleNamespace(text=text)
        self.answers: list[dict[str, Any]] = []
        self.edits: list[dict[str, Any]] = []
        self.markup_edits: list[Any] = []

    async def answer(self, *, text: str = "", show_alert: bool = False) -> None:
        self.answers.append({"text": text, "show_alert": show_alert})

    async def edit_message_text(self, *, text: str, reply_markup: Any = None) -> None:
        self.edits.append({"text": text, "reply_markup": reply_markup})

    async def edit_message_reply_markup(self, *, reply_markup: Any = None) -> None:
        self.markup_edits.append(reply_markup)


def _make_update(
    user_id: int,
    *,
    chat_id: int | None = None,
    text: str | None = None,
    callback_query: _FakeCallbackQuery | None = None,
) -> Any:
    return SimpleNamespace(
        effective_user=SimpleNamespace(id=user_id),
        effective_chat=SimpleNamespace(id=chat_id if chat_id is not None else user_id),
        effective_message=SimpleNamespace(text=text) if text is not None else None,
        callback_query=callback_query,
    )


def _make_context(args: list[str] | None = None) -> Any:
    return SimpleNamespace(args=list(args or []))


def _make_app(
    tmp_path: Path,
    *,
    created_apps: list[_FakeApplication] | None = None,
    created_bots: list[_FakeBot] | None = None,
) -> tuple[Any, TelegramConfigStore, TelegramBotService]:
    dist_dir = tmp_path / "dist"
    (dist_dir / "assets").mkdir(parents=True, exist_ok=True)
    (dist_dir / "index.html").write_text(
        "<!doctype html><html><head></head><body><div id='root'></div></body></html>",
        encoding="utf-8",
    )
    tg_path = tmp_path / "credentials" / "telegram.json"
    store = TelegramConfigStore(tg_path)
    bus = EventBus()

    def _app_factory(token: str) -> _FakeApplication:
        fake = _FakeApplication(token)
        if created_apps is not None:
            created_apps.append(fake)
        return fake

    def _bot_factory(token: str) -> _FakeBot:
        fake = _FakeBot(token)
        if created_bots is not None:
            created_bots.append(fake)
        return fake

    cfg = DaemonConfig(
        db_path=tmp_path / "tg15c1.db",
        token_path=tmp_path / "tg15c1.token",
        default_profile="primary",
        model_profiles={
            "primary": ModelProfile(model="local-primary", display_name="Primary Local"),
            "fast": ModelProfile(model="local-fast", display_name="Fast Local"),
        },
        google_credentials_dir=tmp_path / "creds",
        github_credentials_dir=tmp_path / "creds",
    )

    app_ref: dict[str, Any] = {}

    service = TelegramBotService(
        store=store,
        get_state=lambda: app_ref["app"].state.daemon,
        event_bus=bus,
        application_factory=_app_factory,
        bot_factory=_bot_factory,
    )
    app = create_app(
        config=cfg,
        repo_root=tmp_path,
        static_dir=dist_dir,
        policy=PolicyEngine(home_dir=tmp_path, repo_root=tmp_path),
        llm_client=_NoopLLM(),  # type: ignore[arg-type]
        mcp_hub=_NoopHub(),  # type: ignore[arg-type]
        telegram_store=store,
        telegram_service=service,
        api_token=TEST_TOKEN,
    )
    app_ref["app"] = app
    service._event_bus = app.state.event_bus if hasattr(app.state, "event_bus") else bus
    return app, store, service


# ------------------------------------------------------------------
# 1. Store Security & Fail-Closed Validation
# ------------------------------------------------------------------


def test_store_missing_does_not_create_file_and_enforces_0600_0700(tmp_path: Path) -> None:
    cred_dir = tmp_path / "credentials"
    tg_path = cred_dir / "telegram.json"
    store = TelegramConfigStore(tg_path)

    assert not tg_path.exists()
    cfg = store.get()
    assert cfg.bot_token is None
    assert cfg.enabled is False
    assert cfg.allowed_user_ids == []
    assert cfg.default_coding_mode == "ask"
    assert not cfg.is_configured

    # Fail-closed: cannot enable without token or whitelist.
    with pytest.raises(TelegramValidationError):
        store.update(enabled=True)
    with pytest.raises(TelegramValidationError):
        store.update(bot_token=FAKE_BOT_TOKEN, enabled=True)
    with pytest.raises(TelegramValidationError):
        store.update(allowed_user_ids=[ALLOWED_UID], enabled=True)
    # Reject invalid IDs (zero, negative, bool).
    for bad_id in (0, -5, True, False):
        with pytest.raises(TelegramValidationError):
            store.update(allowed_user_ids=[bad_id])  # type: ignore[list-item]

    updated = store.update(
        bot_token=FAKE_BOT_TOKEN,
        allowed_user_ids=[ALLOWED_UID, ALLOWED_UID, 444555666],
        enabled=True,
        default_coding_mode="code",
    )
    assert updated.allowed_user_ids == [ALLOWED_UID, 444555666]
    assert updated.token_hint == "...ab12"
    assert updated.is_configured is True

    # Permissions strictly 0700 dir and 0600 file.
    dir_mode = stat.S_IMODE(cred_dir.stat().st_mode)
    file_mode = stat.S_IMODE(tg_path.stat().st_mode)
    assert dir_mode == 0o700
    assert file_mode == 0o600

    # Safe dict never leaks raw token.
    safe = updated.to_safe_dict()
    assert "bot_token" not in safe
    assert FAKE_BOT_TOKEN not in json.dumps(safe)
    assert safe["has_token"] is True
    assert safe["token_hint"] == "...ab12"

    # DLP runtime secret registered.
    assert contains_runtime_secret(FAKE_BOT_TOKEN) is True

    # Chat session mapping persists across reload.
    store.set_active_session_id(ALLOWED_UID, "sess-persisted-123")
    reloaded = TelegramConfigStore(tg_path)
    assert reloaded.get_active_session_id(ALLOWED_UID) == "sess-persisted-123"
    assert reloaded.get_chats_for_session("sess-persisted-123") == [ALLOWED_UID]

    # Clear token removes secret from disk & DLP and disables bot.
    cleared = store.clear_token()
    assert cleared.bot_token is None
    assert cleared.enabled is False
    assert contains_runtime_secret(FAKE_BOT_TOKEN) is False
    assert stat.S_IMODE(tg_path.stat().st_mode) == 0o600


def test_chunk_telegram_text_respects_4096_limit_and_code_fences() -> None:
    code_body = "\n".join(f"print('line {i}')" for i in range(400))
    text = f"```python\n{code_body}\n```"
    chunks = chunk_telegram_text(text)
    assert len(chunks) > 1
    assert all(len(c) <= 4096 for c in chunks)
    # First chunk opens and closes code fence cleanly; next chunk reopens it.
    assert chunks[0].startswith("```python")
    assert chunks[0].endswith("```")
    assert chunks[1].startswith("```python")


# ------------------------------------------------------------------
# 2. API Router (/telegram/*)
# ------------------------------------------------------------------


def test_telegram_router_lifecycle_auth_and_no_raw_token_leak(tmp_path: Path) -> None:
    created_apps: list[_FakeApplication] = []
    created_bots: list[_FakeBot] = []
    app, store, _ = _make_app(tmp_path, created_apps=created_apps, created_bots=created_bots)

    with TestClient(app) as client:
        # Unauthenticated rejected.
        assert client.get("/telegram/status").status_code == 401
        assert client.put("/telegram/config", json={"enabled": False}).status_code == 401
        assert client.delete("/telegram/token").status_code == 401
        assert client.post("/telegram/start").status_code == 401
        assert client.post("/telegram/stop").status_code == 401
        assert client.post("/telegram/test-ping").status_code == 401

        # Default unconfigured state.
        st0 = client.get("/telegram/status", headers=AUTH_HEADERS)
        assert st0.status_code == 200
        d0 = st0.json()
        assert d0["configured"] is False
        assert d0["has_token"] is False
        assert d0["running"] is False
        assert d0["state"] == "unconfigured"
        assert "bot_token" not in d0

        # Fail-closed start without token/whitelist -> 400.
        assert client.post("/telegram/start", headers=AUTH_HEADERS).status_code == 400
        assert (
            client.put("/telegram/config", json={"enabled": True}, headers=AUTH_HEADERS).status_code
            == 400
        )

        # Configure and hot-start.
        put1 = client.put(
            "/telegram/config",
            json={
                "bot_token": FAKE_BOT_TOKEN,
                "allowed_user_ids": [ALLOWED_UID],
                "enabled": True,
                "default_model_id": "primary",
                "default_coding_mode": "ask",
            },
            headers=AUTH_HEADERS,
        )
        assert put1.status_code == 200
        d1 = put1.json()
        assert d1["configured"] is True
        assert d1["has_token"] is True
        assert d1["token_hint"] == "...ab12"
        assert d1["running"] is True
        assert d1["state"] == "running"
        assert d1["bot_username"] == "assistant_test_bot"
        assert FAKE_BOT_TOKEN not in json.dumps(d1)
        assert len(created_apps) == 1
        assert created_apps[0].initialized is True
        assert created_apps[0].running is True
        assert created_apps[0].updater.start_calls == [{"drop_pending_updates": True}]
        assert created_apps[0].run_polling_called is False

        # Omitting bot_token preserves existing token.
        put2 = client.put(
            "/telegram/config",
            json={"default_coding_mode": "code"},
            headers=AUTH_HEADERS,
        )
        assert put2.status_code == 200
        assert put2.json()["has_token"] is True
        assert put2.json()["default_coding_mode"] == "code"
        assert store.get().bot_token == FAKE_BOT_TOKEN

        # Null bot_token preserves existing token.
        put3 = client.put(
            "/telegram/config",
            json={"bot_token": None, "allowed_user_ids": [ALLOWED_UID, 222333444]},
            headers=AUTH_HEADERS,
        )
        assert put3.status_code == 200
        assert store.get().bot_token == FAKE_BOT_TOKEN

        # Test ping to specific whitelisted user & reject non-whitelisted.
        ping_bad = client.post(
            "/telegram/test-ping",
            json={"user_id": OTHER_UID},
            headers=AUTH_HEADERS,
        )
        assert ping_bad.status_code == 400

        ping_ok = client.post(
            "/telegram/test-ping",
            json={"user_id": ALLOWED_UID},
            headers=AUTH_HEADERS,
        )
        assert ping_ok.status_code == 200
        assert ping_ok.json() == {"ok": True, "sent_to": [ALLOWED_UID], "error": None}
        assert any("test ping" in m["text"] for m in created_apps[0].bot.sent_messages)

        # Explicit stop & start.
        stop_r = client.post("/telegram/stop", headers=AUTH_HEADERS)
        assert stop_r.status_code == 200
        assert stop_r.json()["running"] is False
        assert created_apps[0].updater.stop_calls == 1
        assert created_apps[0].shutdown_called is True

        start_r = client.post("/telegram/start", headers=AUTH_HEADERS)
        assert start_r.status_code == 200
        assert start_r.json()["running"] is True
        assert len(created_apps) == 2

        # Delete token stops polling and clears secret.
        del_r = client.delete("/telegram/token", headers=AUTH_HEADERS)
        assert del_r.status_code == 200
        d_del = del_r.json()
        assert d_del["has_token"] is False
        assert d_del["enabled"] is False
        assert d_del["running"] is False
        assert store.get().bot_token is None


# ------------------------------------------------------------------
# 3. Whitelist Gate, Sessions, last_model_id, Commands
# ------------------------------------------------------------------


@pytest.mark.anyio
async def test_whitelist_blocks_unauthorized_users_silently(tmp_path: Path) -> None:
    created_apps: list[_FakeApplication] = []
    app, store, service = _make_app(tmp_path, created_apps=created_apps)
    store.update(bot_token=FAKE_BOT_TOKEN, allowed_user_ids=[ALLOWED_UID], enabled=True)

    async with app.router.lifespan_context(app):
        st = app.state.daemon
        bot = created_apps[0].bot

        await service.handle_text_message(
            _make_update(OTHER_UID, text="hello stealth"), _make_context()
        )
        await service.handle_new(_make_update(OTHER_UID), _make_context(["evil"]))
        cb = _FakeCallbackQuery("tg_apr:deadbeef0000:a")
        await service.handle_callback_query(
            _make_update(OTHER_UID, callback_query=cb), _make_context()
        )

        assert bot.sent_messages == []
        assert cb.answers == []
        assert st.db.list_sessions() == []


@pytest.mark.anyio
async def test_two_way_chat_persists_last_model_id_chunks_and_blocks_unavailable_model(
    tmp_path: Path,
) -> None:
    created_apps: list[_FakeApplication] = []
    app, store, service = _make_app(tmp_path, created_apps=created_apps)
    store.update(
        bot_token=FAKE_BOT_TOKEN,
        allowed_user_ids=[ALLOWED_UID],
        enabled=True,
        default_model_id="primary",
    )

    async with app.router.lifespan_context(app):
        st = app.state.daemon
        bot = created_apps[0].bot
        captured_calls: list[dict[str, Any]] = []
        long_reply = "\n".join(f"Paragraph line {i} " + ("x" * 60) for i in range(90))

        async def _fake_run_turn(
            session_id: str,
            content: str,
            *,
            model_profile: str | None = None,
            on_event: Any = None,
            **_: Any,
        ) -> TurnResult:
            captured_calls.append(
                {"session_id": session_id, "content": content, "model_profile": model_profile}
            )
            st.db.update_session(session_id, last_model_id=model_profile)
            msg = st.db.add_message(session_id, "assistant", long_reply)
            return TurnResult(
                session_id=session_id,
                assistant_message=msg,
                tool_events=[],
                pending_approvals=(),
                status="completed",
            )

        st.orchestrator.run_turn = _fake_run_turn  # type: ignore[method-assign]

        # Authorized message creates telegram session and chunks > 4096 reply.
        await service.handle_text_message(
            _make_update(ALLOWED_UID, text="Give me a long report"), _make_context()
        )
        assert len(captured_calls) == 1
        assert captured_calls[0]["model_profile"] == "primary"
        sessions = st.db.list_sessions()
        assert len(sessions) == 1
        sess = sessions[0]
        assert sess.client_source == "telegram"
        assert sess.last_model_id == "primary"
        assert len(bot.sent_messages) > 1
        assert all(len(m["text"]) <= 4096 for m in bot.sent_messages)

        # Unavailable last_model_id fails loudly with /model prompt and zero silent fallback.
        bot.sent_messages.clear()
        st.db.update_session(sess.id, last_model_id="cloud:deleted:missing-model")
        await service.handle_text_message(
            _make_update(ALLOWED_UID, text="Should not fall back"), _make_context()
        )
        assert len(captured_calls) == 1  # No new orchestrator turn ran.
        assert len(bot.sent_messages) == 1
        assert "/model" in bot.sent_messages[0]["text"]


@pytest.mark.anyio
async def test_remote_commands_flow(tmp_path: Path) -> None:
    created_apps: list[_FakeApplication] = []
    app, store, service = _make_app(tmp_path, created_apps=created_apps)
    store.update(bot_token=FAKE_BOT_TOKEN, allowed_user_ids=[ALLOWED_UID], enabled=True)

    ws_dir = tmp_path / "allowed_ws"
    ws_dir.mkdir()
    outside_dir = tmp_path / "outside_ws"
    outside_dir.mkdir()
    protected_dir = tmp_path / "protected_ws"
    protected_dir.mkdir()

    async with app.router.lifespan_context(app):
        st = app.state.daemon
        bot = created_apps[0].bot
        st.coding_policy_store.update(
            allowed_directories=[str(ws_dir)],
            protected_directories=[str(protected_dir)],
            confirm_protected_override=True,
        )

        # Seed a Web session.
        web_sess = st.db.create_session(
            title="Web Thread",
            model_profile="fast",
            last_model_id="fast",
            client_source="web",
        )

        # /new creates a new Telegram session.
        await service.handle_new(_make_update(ALLOWED_UID), _make_context(["My", "Bot"]))
        tg_sid = store.get_active_session_id(ALLOWED_UID)
        assert tg_sid is not None
        assert tg_sid != web_sess.id
        assert st.db.get_session(tg_sid).title == "My Bot"  # type: ignore[union-attr]

        # /sessions lists both sessions.
        bot.sent_messages.clear()
        await service.handle_sessions(_make_update(ALLOWED_UID), _make_context())
        listed_text = bot.sent_messages[-1]["text"]
        assert "[Web]" in listed_text
        assert "[Telegram]" in listed_text

        # /resume by exact ID attaches to Web thread and reports restored model.
        bot.sent_messages.clear()
        await service.handle_resume(_make_update(ALLOWED_UID), _make_context([web_sess.id]))
        assert store.get_active_session_id(ALLOWED_UID) == web_sess.id
        assert "fast" in bot.sent_messages[-1]["text"]

        # /model lists and switches model; rejects unavailable.
        bot.sent_messages.clear()
        await service.handle_model(_make_update(ALLOWED_UID), _make_context())
        assert "primary" in bot.sent_messages[-1]["text"]
        await service.handle_model(_make_update(ALLOWED_UID), _make_context(["nonexistent"]))
        assert "unavailable" in bot.sent_messages[-1]["text"].lower()
        await service.handle_model(_make_update(ALLOWED_UID), _make_context(["primary"]))
        assert st.db.get_session(web_sess.id).last_model_id == "primary"  # type: ignore[union-attr]

        # /mode updates valid mode and rejects invalid.
        await service.handle_mode(_make_update(ALLOWED_UID), _make_context(["code"]))
        assert st.db.get_session(web_sess.id).coding_mode == "code"  # type: ignore[union-attr]
        bot.sent_messages.clear()
        await service.handle_mode(_make_update(ALLOWED_UID), _make_context(["yolo"]))
        assert "Invalid mode" in bot.sent_messages[-1]["text"]

        # /workspace enforces allowed and protected roots and supports clear.
        bot.sent_messages.clear()
        await service.handle_workspace(
            _make_update(ALLOWED_UID), _make_context([str(protected_dir)])
        )
        assert "protected" in bot.sent_messages[-1]["text"].lower()
        await service.handle_workspace(_make_update(ALLOWED_UID), _make_context([str(outside_dir)]))
        assert "outside allowed_directories" in bot.sent_messages[-1]["text"].lower()
        await service.handle_workspace(_make_update(ALLOWED_UID), _make_context([str(ws_dir)]))
        assert st.db.get_session(web_sess.id).workspace_path == str(ws_dir.resolve())  # type: ignore[union-attr]
        await service.handle_workspace(_make_update(ALLOWED_UID), _make_context(["clear"]))
        assert st.db.get_session(web_sess.id).workspace_path is None  # type: ignore[union-attr]

        # /stop handles idle gracefully and stops an active run.
        bot.sent_messages.clear()
        await service.handle_stop(_make_update(ALLOWED_UID), _make_context())
        assert "No active run" in bot.sent_messages[-1]["text"]

        started = asyncio.Event()

        async def _slow_runner(_on_event: Any) -> Any:
            started.set()
            await asyncio.sleep(30)

        st.run_manager.start_run(
            session_id=web_sess.id,
            resource_pool="local_gpu",
            runner=_slow_runner,
        )
        await started.wait()
        bot.sent_messages.clear()
        await service.handle_stop(_make_update(ALLOWED_UID), _make_context())
        assert "Stopped" in bot.sent_messages[-1]["text"]
        assert st.run_manager.get_active_run(web_sess.id) is None


# ------------------------------------------------------------------
# 4. Inline Approvals & Tier 2 Desktop-Only Guardrail
# ------------------------------------------------------------------


@pytest.mark.anyio
async def test_inline_approvals_coding_4choice_external_sync_and_tier2_guardrail(
    tmp_path: Path,
) -> None:
    created_apps: list[_FakeApplication] = []
    app, store, service = _make_app(tmp_path, created_apps=created_apps)
    store.update(bot_token=FAKE_BOT_TOKEN, allowed_user_ids=[ALLOWED_UID], enabled=True)

    async with app.router.lifespan_context(app):
        st = app.state.daemon
        bot = created_apps[0].bot
        sess = st.db.create_session(title="Approval Test", model_profile="primary")
        store.set_active_session_id(ALLOWED_UID, sess.id)

        # Seed a coding 4-choice approval in DB and verify live EventBus delivery.
        audit1 = st.db.record_audit_event(
            session_id=sess.id,
            tool_name="coding.code_run",
            arguments={"command": "pytest -q", "cwd": str(tmp_path)},
            policy_tier=PolicyTier.TIER_1_LOCAL_WRITE.value,
            decision="require_approval",
            approval_status=ApprovalStatus.PENDING.value,
        )
        ap1 = st.db.create_approval(
            audit_id=audit1.id,
            session_id=sess.id,
            tool_name="coding.code_run",
            arguments={"command": "pytest -q", "cwd": str(tmp_path)},
            policy_tier=PolicyTier.TIER_1_LOCAL_WRITE.value,
            dry_run_preview="Run pytest -q",
            payload_preview={
                "kind": "coding_command",
                "command": "pytest -q",
                "cwd": str(tmp_path),
                "sandboxed": True,
            },
        )

        # Publish on the service's subscribed EventBus to test live async dispatch.
        service._event_bus.publish(
            "approval_required",
            {
                "approval_id": ap1.id,
                "session_id": sess.id,
                "tool_name": ap1.tool_name,
                "policy_tier": ap1.policy_tier,
                "dry_run_preview": ap1.dry_run_preview,
                "payload_preview": {
                    "kind": "coding_command",
                    "command": "pytest -q",
                    "cwd": str(tmp_path),
                    "sandboxed": True,
                },
            },
            session_id=sess.id,
        )
        for _ in range(20):
            if bot.sent_messages:
                break
            await asyncio.sleep(0.01)

        assert len(bot.sent_messages) == 1
        sent1 = bot.sent_messages[0]
        assert "pytest -q" in sent1["text"]
        assert "Sandboxed: yes" in sent1["text"]
        kb = sent1["reply_markup"]
        all_buttons = [btn for row in kb.inline_keyboard for btn in row]
        assert [b.text for b in all_buttons] == [
            "Allow Once",
            "Always Allow",
            "Deny Once",
            "Block",
        ]
        for btn in all_buttons:
            assert len(btn.callback_data.encode("utf-8")) <= TELEGRAM_MAX_CALLBACK_BYTES

        # Mock orchestrator.resolve_approval and tap "Allow Once".
        resolve_calls: list[tuple[str, str, str]] = []

        async def _fake_resolve(
            approval_id: str,
            decision: str,
            *,
            approved_by: str = "user",
            on_event: Any = None,
            **_: Any,
        ) -> ApprovalResolutionResult:
            resolve_calls.append((approval_id, decision, approved_by))
            resolved_rec = st.db.resolve_approval(
                approval_id, ApprovalStatus.APPROVED, resolved_by=f"{approved_by}:{decision}"
            )
            assert resolved_rec is not None
            return ApprovalResolutionResult(
                approval=resolved_rec,
                assistant_message=None,
                result_summary="ok",
            )

        st.orchestrator.resolve_approval = _fake_resolve  # type: ignore[method-assign]
        cb = _FakeCallbackQuery(all_buttons[0].callback_data, text=sent1["text"])
        await service.handle_callback_query(
            _make_update(ALLOWED_UID, callback_query=cb), _make_context()
        )
        assert resolve_calls == [(ap1.id, "allow_once", "telegram")]
        assert cb.edits and cb.edits[0]["reply_markup"] is None
        assert "allow_once" in cb.edits[0]["text"]

        # Second approval: resolved remotely from Web UI -> Telegram message buttons cleared.
        bot.sent_messages.clear()
        bot.edited_messages.clear()
        audit2 = st.db.record_audit_event(
            session_id=sess.id,
            tool_name="dev_ops.git_commit",
            arguments={"message": "wip"},
            policy_tier=PolicyTier.TIER_1_LOCAL_WRITE.value,
            decision="require_approval",
            approval_status=ApprovalStatus.PENDING.value,
        )
        ap2 = st.db.create_approval(
            audit_id=audit2.id,
            session_id=sess.id,
            tool_name="dev_ops.git_commit",
            arguments={"message": "wip"},
            policy_tier=PolicyTier.TIER_1_LOCAL_WRITE.value,
            dry_run_preview="Commit wip",
        )
        await service._handle_approval_required_event(
            {
                "approval_id": ap2.id,
                "session_id": sess.id,
                "tool_name": ap2.tool_name,
                "policy_tier": ap2.policy_tier,
                "dry_run_preview": ap2.dry_run_preview,
                "payload_preview": {},
            }
        )
        service._event_bus.publish(
            "approval_resolved",
            {"approval_id": ap2.id, "status": "approved", "decision": "approved"},
            session_id=sess.id,
        )
        for _ in range(20):
            if bot.edited_messages:
                break
            await asyncio.sleep(0.01)

        assert len(bot.edited_messages) == 1
        assert bot.edited_messages[0]["reply_markup"] is None
        assert "Resolved: approved" in bot.edited_messages[0]["text"]

        # Tier 2 (pkexec) guardrail: NO inline buttons AND direct callback refused.
        bot.sent_messages.clear()
        resolve_calls.clear()
        audit3 = st.db.record_audit_event(
            session_id=sess.id,
            tool_name="fedora_sys.dnf_install_upgrade",
            arguments={"packages": ["ripgrep"]},
            policy_tier=PolicyTier.TIER_2_PRIVILEGED.value,
            decision="require_approval_and_pkexec",
            approval_status=ApprovalStatus.PENDING.value,
        )
        ap3 = st.db.create_approval(
            audit_id=audit3.id,
            session_id=sess.id,
            tool_name="fedora_sys.dnf_install_upgrade",
            arguments={"packages": ["ripgrep"]},
            policy_tier=PolicyTier.TIER_2_PRIVILEGED.value,
            dry_run_preview="Install ripgrep via dnf5",
        )
        await service._handle_approval_required_event(
            {
                "approval_id": ap3.id,
                "session_id": sess.id,
                "tool_name": ap3.tool_name,
                "policy_tier": PolicyTier.TIER_2_PRIVILEGED.value,
                "dry_run_preview": ap3.dry_run_preview,
            }
        )
        assert len(bot.sent_messages) == 1
        assert bot.sent_messages[0]["reply_markup"] is None
        assert "Polkit" in bot.sent_messages[0]["text"]

        # Simulate forged callback trying to approve Tier 2 remotely.
        forged_cb_data = "tg_apr:forged000001:y"
        service._callback_map[forged_cb_data] = (ap3.id, "approved")
        forged_cb = _FakeCallbackQuery(forged_cb_data)
        await service.handle_callback_query(
            _make_update(ALLOWED_UID, callback_query=forged_cb), _make_context()
        )
        assert resolve_calls == []
        assert forged_cb.answers[0]["show_alert"] is True
        assert "Polkit" in forged_cb.answers[0]["text"]
