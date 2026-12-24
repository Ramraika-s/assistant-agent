"""Outbound long-polling Telegram bot service integrated with daemon EventBus & RunManager."""

from __future__ import annotations

import asyncio
import logging
import secrets
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from telegram import Bot, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (
    Application,
    ApplicationBuilder,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from assistant_agent.agent.runs import ResourcePoolBusyError
from assistant_agent.api.event_bus import EventBus, Subscription
from assistant_agent.llm import LocalLLMUnavailableError
from assistant_agent.policy import PolicyTier
from assistant_agent.storage import ApprovalStatus, SessionRecord
from assistant_agent.utils import is_cloud_model_id, is_web_llm_model_id, parse_web_llm_site

from .store import (
    TelegramConfig,
    TelegramConfigStore,
    TelegramValidationError,
    validate_ready_to_enable,
)

if TYPE_CHECKING:
    from assistant_agent.api.app import AppState

logger = logging.getLogger(__name__)

TELEGRAM_MAX_MESSAGE_LENGTH = 4096
CALLBACK_DATA_PREFIX = "tg_apr:"
TELEGRAM_MAX_CALLBACK_BYTES = 64

ServiceState = Literal["unconfigured", "disabled", "starting", "running", "stopping", "error"]

_CODING_DECISION_BUTTONS: tuple[tuple[str, str, str], ...] = (
    ("Allow Once", "a", "allow_once"),
    ("Always Allow", "A", "always_allow"),
    ("Deny Once", "d", "deny_once"),
    ("Block", "b", "block"),
)
_BROWSER_DOMAIN_BUTTONS: tuple[tuple[str, str, str], ...] = (
    ("Allow Once", "a", "allow_once"),
    ("Always Allow", "A", "always_allow"),
    ("Block", "b", "block"),
)
_STANDARD_BUTTONS: tuple[tuple[str, str, str], ...] = (
    ("Approve", "y", "approved"),
    ("Deny", "n", "denied"),
)
_CLIENT_SOURCE_LABELS: dict[str, str] = {
    "web": "Web",
    "ide": "IDE",
    "telegram": "Telegram",
}


def chunk_telegram_text(text: str, *, max_len: int = TELEGRAM_MAX_MESSAGE_LENGTH) -> list[str]:
    """Split text into chunks strictly <= ``max_len`` preferring newline & code-fence splits."""
    if max_len < 64:
        raise ValueError("max_len must be >= 64")
    cleaned = text or ""
    if not cleaned:
        return ["(empty response)"]
    if len(cleaned) <= max_len:
        return [cleaned]

    chunks: list[str] = []
    remaining = cleaned
    open_fence: str | None = None

    while remaining:
        prefix = f"{open_fence}\n" if open_fence is not None else ""
        # Reserve space to close a code fence cleanly if this chunk stops mid-fence.
        fence_close = "\n```"
        budget = max_len - len(prefix)
        if len(prefix) + len(remaining) <= max_len:
            chunks.append(prefix + remaining)
            break

        # Leave room for a closing fence in case a split occurs inside a fenced block.
        soft_limit = max(32, budget - len(fence_close))
        window = remaining[:soft_limit]

        # Prefer paragraph boundary, then single newline, then space, then hard cut.
        split_at = window.rfind("\n\n")
        if split_at >= soft_limit // 4:
            split_at += 1  # Keep first newline inside chunk for cleaner break
        else:
            nl = window.rfind("\n")
            if nl >= soft_limit // 4:
                split_at = nl + 1
            else:
                sp = window.rfind(" ")
                split_at = sp + 1 if sp >= soft_limit // 4 else soft_limit

        piece = remaining[:split_at]
        remaining = remaining[split_at:]

        # Track triple-backtick code fences across ``prefix + piece``.
        active_fence = open_fence
        for line in piece.splitlines():
            stripped = line.lstrip()
            if stripped.startswith("```"):
                if active_fence is None:
                    active_fence = stripped.split()[0] if stripped.split() else "```"
                else:
                    active_fence = None

        if active_fence is not None:
            chunk_text = prefix + piece.rstrip("\n") + fence_close
            open_fence = active_fence
        else:
            chunk_text = prefix + piece.rstrip("\n")
            open_fence = None

        if len(chunk_text) > max_len:
            chunk_text = chunk_text[:max_len]
        chunks.append(chunk_text)

        if remaining.startswith("\n"):
            remaining = remaining.lstrip("\n")

    return [c for c in chunks if c]


@dataclass(slots=True)
class _SentApprovalMessage:
    chat_id: int
    message_id: int
    text: str
    resolved_edited: bool = False


class TelegramBotService:
    """Manages outbound long-polling Telegram bot, sessions, commands, and inline approvals."""

    def __init__(
        self,
        *,
        store: TelegramConfigStore,
        get_state: Callable[[], AppState],
        event_bus: EventBus,
        application_factory: Callable[[str], Any] | None = None,
        bot_factory: Callable[[str], Any] | None = None,
    ) -> None:
        self.store = store
        self._get_state = get_state
        self._event_bus = event_bus
        self._application_factory = application_factory
        self._bot_factory = bot_factory

        self._lifecycle_lock = asyncio.Lock()
        self._application: Any | None = None
        self._subscription: Subscription | None = None
        self._event_task: asyncio.Task[None] | None = None

        self._state: ServiceState = self._idle_state_for_config(self.store.get())
        self._bot_username: str | None = None
        self._last_error: str | None = None

        # Compact callback token map: callback_data -> (approval_id, decision)
        self._callback_map: dict[str, tuple[str, str]] = {}
        self._tokens_by_approval: dict[str, list[str]] = {}
        self._approval_messages: dict[str, list[_SentApprovalMessage]] = {}
        self._resolved_approvals: set[str] = set()
        # Per-chat cached lists so `/resume <index>` and `/model <index>` stay deterministic.
        self._last_sessions_index: dict[int, list[str]] = {}
        self._last_models_index: dict[int, list[str]] = {}

    @staticmethod
    def _idle_state_for_config(cfg: TelegramConfig) -> ServiceState:
        if not cfg.has_token or not cfg.allowed_user_ids:
            return "unconfigured"
        return "disabled"

    @property
    def is_running(self) -> bool:
        return self._state == "running" and self._application is not None

    def get_status(self) -> dict[str, Any]:
        """Return safe status payload without ever exposing raw ``bot_token``."""
        cfg = self.store.get()
        safe = cfg.to_safe_dict()
        safe.update(
            {
                "running": self.is_running,
                "state": self._state,
                "bot_username": self._bot_username,
                "last_error": self._last_error,
            }
        )
        return safe

    def _build_application(self, token: str) -> Any:
        if self._application_factory is not None:
            return self._application_factory(token)
        app = ApplicationBuilder().token(token).build()
        self._register_handlers(app)
        return app

    def _build_bot(self, token: str) -> Any:
        if self._bot_factory is not None:
            return self._bot_factory(token)
        return Bot(token=token)

    def _register_handlers(self, app: Application[Any, Any, Any, Any, Any, Any]) -> None:
        app.add_handler(CommandHandler("start", self.handle_start))
        app.add_handler(CommandHandler("help", self.handle_help))
        app.add_handler(CommandHandler("new", self.handle_new))
        app.add_handler(CommandHandler("sessions", self.handle_sessions))
        app.add_handler(CommandHandler("resume", self.handle_resume))
        app.add_handler(CommandHandler("model", self.handle_model))
        app.add_handler(CommandHandler("mode", self.handle_mode))
        app.add_handler(CommandHandler("workspace", self.handle_workspace))
        app.add_handler(CommandHandler("stop", self.handle_stop))
        app.add_handler(CallbackQueryHandler(self.handle_callback_query))
        app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, self.handle_text_message))

    async def start_if_enabled(self) -> None:
        """Start polling only if config enables it and passes fail-closed validation."""
        cfg = self.store.get()
        if not cfg.enabled:
            self._state = self._idle_state_for_config(cfg)
            self._last_error = None
            return
        try:
            await self.start()
        except Exception as exc:  # pragma: no cover - defensive startup guard
            logger.error("Telegram bot failed to start on daemon boot: %s", exc)

    async def start(self) -> None:
        """Start outbound long-polling using python-telegram-bot's non-blocking async API."""
        async with self._lifecycle_lock:
            if self.is_running:
                return
            cfg = self.store.get()
            try:
                validate_ready_to_enable(cfg)
            except TelegramValidationError as exc:
                self._state = "unconfigured"
                self._last_error = str(exc)
                raise

            assert cfg.bot_token is not None
            self._state = "starting"
            self._last_error = None
            app: Any | None = None
            try:
                app = self._build_application(cfg.bot_token)
                await app.initialize()
                bot_obj = getattr(app, "bot", None)
                if bot_obj is not None and callable(getattr(bot_obj, "get_me", None)):
                    with suppress(Exception):
                        me = await bot_obj.get_me()
                        self._bot_username = getattr(me, "username", None)
                await app.start()
                updater = getattr(app, "updater", None)
                if updater is None:
                    raise RuntimeError("Telegram Application updater is unavailable.")
                await updater.start_polling(drop_pending_updates=True)

                self._application = app
                self._subscription = self._event_bus.subscribe(global_events=True)
                self._event_task = asyncio.create_task(
                    self._consume_event_bus(self._subscription),
                    name="telegram-event-bus-consumer",
                )
                self._state = "running"
                logger.info(
                    "Telegram outbound long-polling started (username=%s, allowed_users=%d).",
                    self._bot_username or "unknown",
                    len(cfg.allowed_user_ids),
                )
            except Exception as exc:
                self._last_error = str(exc)
                self._state = "error"
                self._bot_username = None
                if app is not None:
                    await self._shutdown_application(app)
                self._application = None
                self._close_event_subscription()
                raise

    async def stop(self) -> None:
        """Stop polling, cancel EventBus consumer, and shut down Application cleanly."""
        async with self._lifecycle_lock:
            app = self._application
            self._application = None
            if app is None and self._event_task is None and self._subscription is None:
                self._state = self._idle_state_for_config(self.store.get())
                return
            self._state = "stopping"
            await self._stop_event_consumer()
            if app is not None:
                await self._shutdown_application(app)
            self._bot_username = None
            self._callback_map.clear()
            self._tokens_by_approval.clear()
            self._state = self._idle_state_for_config(self.store.get())
            logger.info("Telegram outbound long-polling stopped.")

    async def restart(self) -> None:
        """Cleanly restart polling with updated config."""
        await self.stop()
        await self.start()

    async def _shutdown_application(self, app: Any) -> None:
        updater = getattr(app, "updater", None)
        if updater is not None and getattr(updater, "running", False):
            with suppress(Exception):
                await updater.stop()
        if getattr(app, "running", False):
            with suppress(Exception):
                await app.stop()
        with suppress(Exception):
            await app.shutdown()

    def _close_event_subscription(self) -> None:
        sub = self._subscription
        self._subscription = None
        if sub is not None:
            sub.close()

    async def _stop_event_consumer(self) -> None:
        task = self._event_task
        self._event_task = None
        self._close_event_subscription()
        if task is not None:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    # ------------------------------------------------------------------
    # Whitelist Gate & Helpers
    # ------------------------------------------------------------------

    def _is_authorized_user(self, update: Update) -> bool:
        user = getattr(update, "effective_user", None)
        user_id = getattr(user, "id", None)
        if isinstance(user_id, bool) or not isinstance(user_id, int) or user_id <= 0:
            logger.warning("Dropping Telegram update with missing/invalid effective_user.id")
            return False
        allowed = self.store.get().allowed_user_ids
        if user_id not in allowed:
            logger.debug("Silently dropping unauthorized Telegram user_id=%d", user_id)
            return False
        return True

    def _chat_id(self, update: Update) -> int | None:
        chat = getattr(update, "effective_chat", None)
        cid = getattr(chat, "id", None)
        if isinstance(cid, bool) or not isinstance(cid, int):
            return None
        return cid

    async def _send_chunked(self, chat_id: int, text: str) -> None:
        bot = getattr(self._application, "bot", None) if self._application is not None else None
        if bot is None:
            return
        for chunk in chunk_telegram_text(text):
            await bot.send_message(chat_id=chat_id, text=chunk)

    def _make_event_publisher(
        self, session_id: str
    ) -> Callable[[str, dict[str, Any]], Awaitable[None]]:
        async def _publish(event_type: str, payload: dict[str, Any]) -> None:
            self._event_bus.publish(event_type, payload, session_id=session_id)

        _publish._publishes_to_event_bus = True  # type: ignore[attr-defined]
        return _publish

    def _is_model_available(self, st: AppState, model_id: str | None) -> bool:
        from assistant_agent.api.routers.sessions import _is_model_id_available

        return _is_model_id_available(st, model_id)

    def _list_available_model_ids(self, st: AppState) -> list[tuple[str, str]]:
        """Return ordered ``(model_id, display_label)`` tuples for all currently usable models."""
        items: list[tuple[str, str]] = []
        for name, profile in st.config.model_profiles.items():
            label = profile.display_name or name
            items.append((name, f"{label} [local]"))
        for cmodel in st.cloud_registry.list_models(enabled_only=True):
            if not cmodel.allow_in_chat:
                continue
            try:
                prov = st.cloud_registry.get_provider(cmodel.provider_id)
            except KeyError:
                continue
            if not prov.enabled:
                continue
            items.append((cmodel.id, f"{cmodel.display_name} [cloud:{cmodel.pool}]"))
        web_cfg = st.web_llm_registry.get_config()
        if web_cfg.enabled:
            for site, prov in web_cfg.providers.items():
                if prov.enabled:
                    items.append((f"web_llm:{site}", f"{prov.display_name or site} [web_llm]"))
        return items

    def _create_telegram_session(
        self,
        *,
        chat_id: int,
        title: str | None = None,
    ) -> SessionRecord:
        st = self._get_state()
        cfg = self.store.get()
        default_model = cfg.default_model_id or st.config.default_profile
        if is_web_llm_model_id(default_model):
            model_profile = st.config.default_profile
            last_model_id = default_model
        else:
            model_profile = default_model
            last_model_id = default_model
        if (
            not is_web_llm_model_id(model_profile)
            and not is_cloud_model_id(model_profile)
            and model_profile not in st.config.model_profiles
        ):
            model_profile = st.config.default_profile
            last_model_id = default_model if cfg.default_model_id else model_profile
        session_title = (title or "").strip() or "Telegram Chat"
        rec = st.db.create_session(
            title=session_title[:200],
            model_profile=model_profile,
            last_model_id=last_model_id,
            mode="solo",
            coding_mode=cfg.default_coding_mode,
            client_source="telegram",
        )
        self.store.set_active_session_id(chat_id, rec.id)
        from assistant_agent.api.routers.sessions import _to_session_response

        resp = _to_session_response(rec, st)
        self._event_bus.publish(
            "session_created",
            {"session": resp.model_dump(mode="json")},
            session_id=rec.id,
            scope="global",
        )
        return rec

    def _get_or_create_active_session(self, chat_id: int) -> SessionRecord:
        st = self._get_state()
        sid = self.store.get_active_session_id(chat_id)
        if sid:
            existing = st.db.get_session(sid)
            if existing is not None:
                return existing
        return self._create_telegram_session(chat_id=chat_id)

    def _emit_session_updated(self, st: AppState, session: SessionRecord) -> None:
        from assistant_agent.api.routers.sessions import _to_session_response

        resp = _to_session_response(session, st)
        self._event_bus.publish(
            "session_updated",
            {"session": resp.model_dump(mode="json")},
            session_id=session.id,
            scope="global",
        )

    def _format_status_header(self, st: AppState, session: SessionRecord) -> str:
        model_id = session.last_model_id or session.model_profile
        avail = "available" if self._is_model_available(st, model_id) else "UNAVAILABLE"
        coding_mode = session.coding_mode or st.coding_policy_store.get().default_coding_mode
        ws = session.workspace_path or "(none)"
        return (
            f"Session: {session.title} (`{session.id[:8]}`)\n"
            f"Model: `{model_id}` ({avail})\n"
            f"Mode: `{coding_mode}`\n"
            f"Workspace: `{ws}`"
        )

    def _resolve_resource_pool(self, st: AppState, model_id: str) -> str:
        if is_web_llm_model_id(model_id):
            return "web_llm"
        profile, _ = st.orchestrator.resolve_model_profile(model_id)
        return profile.resource_pool

    # ------------------------------------------------------------------
    # Command Handlers
    # ------------------------------------------------------------------

    async def handle_start(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await self.handle_help(update, context)

    async def handle_help(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_authorized_user(update):
            return
        chat_id = self._chat_id(update)
        if chat_id is None:
            return
        st = self._get_state()
        session = self._get_or_create_active_session(chat_id)
        header = self._format_status_header(st, session)
        body = (
            "assistant-agent Telegram commands:\n"
            "/new [title] — Create & switch to a fresh session\n"
            "/sessions — List recent sessions\n"
            "/resume <id_or_index> — Attach to an existing session\n"
            "/model [model_id_or_index] — List or switch model\n"
            "/mode [plan|ask|code] — Show or set coding mode\n"
            "/workspace [path|clear] — Show or update workspace\n"
            "/stop — Cancel the active run\n"
            "/help — Show this summary\n\n"
            f"{header}"
        )
        await self._send_chunked(chat_id, body)

    async def handle_new(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_authorized_user(update):
            return
        chat_id = self._chat_id(update)
        if chat_id is None:
            return
        title = " ".join(context.args).strip() if getattr(context, "args", None) else ""
        st = self._get_state()
        rec = self._create_telegram_session(chat_id=chat_id, title=title or "Telegram Chat")
        await self._send_chunked(
            chat_id,
            f"Started new session.\n{self._format_status_header(st, rec)}",
        )

    async def handle_sessions(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_authorized_user(update):
            return
        chat_id = self._chat_id(update)
        if chat_id is None:
            return
        st = self._get_state()
        sessions = st.db.list_sessions(limit=15)
        if not sessions:
            await self._send_chunked(chat_id, "No sessions yet. Use /new to start one.")
            return
        active_id = self.store.get_active_session_id(chat_id)
        self._last_sessions_index[chat_id] = [s.id for s in sessions]
        lines = ["Recent sessions (use /resume <index_or_id>):"]
        for idx, rec in enumerate(sessions, start=1):
            marker = "*" if rec.id == active_id else " "
            src = _CLIENT_SOURCE_LABELS.get(rec.client_source, rec.client_source)
            model_id = rec.last_model_id or rec.model_profile
            lines.append(f"{idx}.{marker} [{src}] {rec.title} (`{rec.id[:8]}`) — `{model_id}`")
        await self._send_chunked(chat_id, "\n".join(lines))

    async def handle_resume(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_authorized_user(update):
            return
        chat_id = self._chat_id(update)
        if chat_id is None:
            return
        args = getattr(context, "args", None) or []
        if not args:
            await self._send_chunked(chat_id, "Usage: /resume <id_or_index>")
            return
        target = args[0].strip()
        st = self._get_state()
        resolved: SessionRecord | None = None

        if target.isdigit():
            idx = int(target)
            cached = self._last_sessions_index.get(chat_id)
            if cached is None:
                cached = [s.id for s in st.db.list_sessions(limit=15)]
                self._last_sessions_index[chat_id] = cached
            if 1 <= idx <= len(cached):
                resolved = st.db.get_session(cached[idx - 1])

        if resolved is None:
            resolved = st.db.get_session(target)
        if resolved is None:
            matches = [s for s in st.db.list_sessions(limit=200) if s.id.startswith(target)]
            if len(matches) == 1:
                resolved = matches[0]
            elif len(matches) > 1:
                await self._send_chunked(
                    chat_id,
                    f"Prefix '{target}' matched multiple sessions; specify a longer ID.",
                )
                return

        if resolved is None:
            await self._send_chunked(chat_id, f"Session not found: {target}")
            return

        self.store.set_active_session_id(chat_id, resolved.id)
        model_id = resolved.last_model_id or resolved.model_profile
        note = ""
        if not self._is_model_available(st, model_id):
            note = (
                f"\nWarning: restored model `{model_id}` is currently unavailable. "
                "Use /model to select an available model before sending messages."
            )
        await self._send_chunked(
            chat_id,
            f"Attached to session.\n{self._format_status_header(st, resolved)}{note}",
        )

    async def handle_model(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_authorized_user(update):
            return
        chat_id = self._chat_id(update)
        if chat_id is None:
            return
        st = self._get_state()
        session = self._get_or_create_active_session(chat_id)
        available = self._list_available_model_ids(st)
        self._last_models_index[chat_id] = [mid for mid, _ in available]

        args = getattr(context, "args", None) or []
        if not args:
            current = session.last_model_id or session.model_profile
            lines = [f"Current model: `{current}`", "", "Available models (use /model <id_or_#>):"]
            for idx, (mid, label) in enumerate(available, start=1):
                mark = "*" if mid == current else " "
                lines.append(f"{idx}.{mark} `{mid}` — {label}")
            await self._send_chunked(chat_id, "\n".join(lines))
            return

        raw_choice = args[0].strip()
        target_model_id = raw_choice
        if raw_choice.isdigit():
            idx = int(raw_choice)
            if 1 <= idx <= len(available):
                target_model_id = available[idx - 1][0]
            else:
                await self._send_chunked(chat_id, f"Invalid model index: {raw_choice}")
                return

        if not self._is_model_available(st, target_model_id):
            await self._send_chunked(
                chat_id,
                f"Model `{target_model_id}` is disabled or unavailable. "
                "Use /model to list available models.",
            )
            return

        is_web = is_web_llm_model_id(target_model_id)
        if is_web:
            site = parse_web_llm_site(target_model_id)
            if site is None and target_model_id != "web_llm":
                await self._send_chunked(chat_id, f"Invalid web_llm target: `{target_model_id}`")
                return
            updated = st.db.update_session(session.id, last_model_id=target_model_id)
        else:
            updated = st.db.update_session(
                session.id,
                model_profile=target_model_id,
                last_model_id=target_model_id,
            )
        if updated is not None:
            self._emit_session_updated(st, updated)
        await self._send_chunked(chat_id, f"Switched session model to `{target_model_id}`.")

    async def handle_mode(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_authorized_user(update):
            return
        chat_id = self._chat_id(update)
        if chat_id is None:
            return
        st = self._get_state()
        session = self._get_or_create_active_session(chat_id)
        args = getattr(context, "args", None) or []
        if not args:
            current = session.coding_mode or st.coding_policy_store.get().default_coding_mode
            await self._send_chunked(
                chat_id,
                f"Current coding mode: `{current}`\nUsage: /mode plan|ask|code",
            )
            return
        next_mode = args[0].strip().lower()
        if next_mode not in {"plan", "ask", "code"}:
            await self._send_chunked(
                chat_id,
                f"Invalid mode `{next_mode}`. Choose one of: plan, ask, code.",
            )
            return
        updated = st.db.update_session(session.id, coding_mode=next_mode)
        if updated is not None:
            self._emit_session_updated(st, updated)
        await self._send_chunked(chat_id, f"Updated coding mode to `{next_mode}`.")

    async def handle_workspace(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_authorized_user(update):
            return
        chat_id = self._chat_id(update)
        if chat_id is None:
            return
        st = self._get_state()
        session = self._get_or_create_active_session(chat_id)
        cfg_policy = st.coding_policy_store.get()
        args = getattr(context, "args", None) or []
        if not args:
            ws = session.workspace_path or "(none)"
            await self._send_chunked(
                chat_id,
                f"Session workspace: `{ws}`\nUsage: /workspace <path> | /workspace clear",
            )
            return

        raw_arg = " ".join(args).strip()
        if raw_arg.lower() == "clear":
            updated = st.db.update_session(session.id, workspace_path=None)
            if updated is not None:
                self._emit_session_updated(st, updated)
            await self._send_chunked(chat_id, "Cleared session workspace.")
            return

        candidate = Path(raw_arg).expanduser().resolve(strict=False)
        if not candidate.exists() or not candidate.is_dir():
            await self._send_chunked(chat_id, f"Directory does not exist: `{candidate}`")
            return

        allowed_roots = [
            Path(p).expanduser().resolve(strict=False) for p in cfg_policy.allowed_directories
        ]
        protected_roots = [
            Path(p).expanduser().resolve(strict=False) for p in cfg_policy.protected_directories
        ]

        def _within(target: Path, parent: Path) -> bool:
            try:
                target.relative_to(parent)
                return True
            except ValueError:
                return False

        if any(_within(candidate, root) for root in protected_roots):
            await self._send_chunked(
                chat_id,
                f"Refused: `{candidate}` is inside a protected directory.",
            )
            return
        if not any(_within(candidate, root) for root in allowed_roots):
            await self._send_chunked(
                chat_id,
                f"Refused: `{candidate}` is outside allowed_directories.",
            )
            return

        updated = st.db.update_session(session.id, workspace_path=str(candidate))
        if updated is not None:
            self._emit_session_updated(st, updated)
        await self._send_chunked(chat_id, f"Session workspace set to `{candidate}`.")

    async def handle_stop(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_authorized_user(update):
            return
        chat_id = self._chat_id(update)
        if chat_id is None:
            return
        st = self._get_state()
        sid = self.store.get_active_session_id(chat_id)
        if not sid:
            await self._send_chunked(chat_id, "No active session.")
            return
        stopped, _ = await st.run_manager.stop_run(sid)
        if stopped:
            await self._send_chunked(chat_id, "Stopped the active run.")
        else:
            await self._send_chunked(chat_id, "No active run to stop on the current session.")

    # ------------------------------------------------------------------
    # Text Message Handler (Two-Way Chat)
    # ------------------------------------------------------------------

    async def handle_text_message(
        self,
        update: Update,
        context: ContextTypes.DEFAULT_TYPE,
    ) -> None:
        if not self._is_authorized_user(update):
            return
        chat_id = self._chat_id(update)
        msg = getattr(update, "effective_message", None)
        text = (getattr(msg, "text", None) or "").strip()
        if chat_id is None or not text:
            return

        st = self._get_state()
        session = self._get_or_create_active_session(chat_id)
        effective_model_id = session.last_model_id or session.model_profile

        # Hard invariant: never silently fall back when the session's model is unavailable.
        if not self._is_model_available(st, effective_model_id):
            await self._send_chunked(
                chat_id,
                f"Model `{effective_model_id}` is currently disabled or unavailable. "
                "Use /model to choose an available model before sending messages.",
            )
            return

        try:
            resource_pool = self._resolve_resource_pool(st, effective_model_id)
        except (KeyError, ValueError) as exc:
            await self._send_chunked(
                chat_id,
                f"Cannot use model `{effective_model_id}`: {exc}\nUse /model to pick another.",
            )
            return

        async def _runner(on_event: Callable[[str, dict[str, Any]], Awaitable[None]]) -> Any:
            return await st.orchestrator.run_turn(
                session.id,
                text,
                model_profile=effective_model_id,
                on_event=on_event,
            )

        try:
            run = st.run_manager.start_run(
                session_id=session.id,
                resource_pool=resource_pool,
                runner=_runner,
            )
            turn = await st.run_manager.await_run(run)
        except ResourcePoolBusyError as exc:
            await self._send_chunked(chat_id, f"Busy: {exc.message}\nUse /stop to cancel.")
            return
        except LocalLLMUnavailableError as exc:
            await self._send_chunked(
                chat_id,
                f"Local inference unavailable: {exc}\nNo silent fallback was performed.",
            )
            return
        except Exception as exc:
            logger.exception("Telegram chat turn failed for session=%s", session.id)
            await self._send_chunked(chat_id, f"Error: {exc}")
            return

        if turn is None:
            return
        assistant_msg = getattr(turn, "assistant_message", None)
        content = getattr(assistant_msg, "content", None)
        if isinstance(content, str) and content.strip():
            await self._send_chunked(chat_id, content)
        elif getattr(turn, "status", None) != "awaiting_approval":
            await self._send_chunked(chat_id, "(No response text produced.)")

    # ------------------------------------------------------------------
    # Inline-Keyboard Approvals via EventBus
    # ------------------------------------------------------------------

    async def _consume_event_bus(self, sub: Subscription) -> None:
        try:
            while True:
                event = await sub.queue.get()
                if event.event_type == "approval_required":
                    await self._handle_approval_required_event(event.payload)
                elif event.event_type == "approval_resolved":
                    await self._handle_approval_resolved_event(event.payload)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Telegram EventBus consumer crashed")

    def _build_approval_ui(
        self,
        approval_id: str,
        payload: dict[str, Any],
    ) -> tuple[str, InlineKeyboardMarkup | None, bool]:
        """Build Telegram prompt text, optional inline keyboard, and remote_allowed flag."""
        tool_name = str(payload.get("tool_name") or "unknown_tool")
        policy_tier = str(payload.get("policy_tier") or "")
        requires_send_pin = bool(payload.get("requires_send_pin", False))
        preview = payload.get("payload_preview")
        preview_dict = preview if isinstance(preview, dict) else {}
        preview_kind = str(preview_dict.get("kind") or "")
        dry_run = str(payload.get("dry_run_preview") or "").strip()

        if policy_tier == PolicyTier.TIER_2_PRIVILEGED.value:
            text = (
                f"Tier 2 Approval Required (Desktop Only)\n"
                f"Tool: {tool_name}\n"
                "Remote Telegram approval is disabled for Tier 2 (pkexec) actions. "
                "Please confirm locally via desktop Polkit."
            )
            return text, None, False

        if requires_send_pin or policy_tier == PolicyTier.TIER_3_EXTERNAL_SEND_WRITE.value:
            text = (
                f"External Send Approval Required (Desktop Only)\n"
                f"Tool: {tool_name}\n"
                "This action requires Send PIN verification in the local Web UI."
            )
            return text, None, False

        lines = [f"Approval Required: {tool_name}"]
        if preview_kind == "coding_command":
            cmd = str(preview_dict.get("command") or "")
            cwd = str(preview_dict.get("cwd") or "")
            sandboxed = preview_dict.get("sandboxed")
            if cmd:
                lines.append(f"Command: {cmd}")
            if cwd:
                lines.append(f"CWD: {cwd}")
            if sandboxed is not None:
                lines.append(f"Sandboxed: {'yes' if sandboxed else 'no'}")
            buttons = _CODING_DECISION_BUTTONS
        elif preview_kind == "coding_write":
            path = str(preview_dict.get("path") or "")
            inside_ws = preview_dict.get("inside_workspace")
            if path:
                lines.append(f"Path: {path}")
            if inside_ws is not None:
                lines.append(f"Inside workspace: {'yes' if inside_ws else 'no'}")
            buttons = _CODING_DECISION_BUTTONS
        elif preview_kind == "browser_domain":
            domain = str(preview_dict.get("domain") or preview_dict.get("url") or "")
            if domain:
                lines.append(f"Domain: {domain}")
            buttons = _BROWSER_DOMAIN_BUTTONS
        else:
            if dry_run:
                snippet = dry_run if len(dry_run) <= 800 else (dry_run[:797] + "...")
                lines.append(f"Preview:\n{snippet}")
            buttons = _STANDARD_BUTTONS

        short_tok = secrets.token_hex(6)
        kb_buttons: list[InlineKeyboardButton] = []
        created_tokens: list[str] = []
        for label, code_char, decision in buttons:
            cb_data = f"{CALLBACK_DATA_PREFIX}{short_tok}:{code_char}"
            if len(cb_data.encode("utf-8")) > TELEGRAM_MAX_CALLBACK_BYTES:
                raise ValueError("Generated Telegram callback_data exceeded 64-byte limit")
            self._callback_map[cb_data] = (approval_id, decision)
            created_tokens.append(cb_data)
            kb_buttons.append(InlineKeyboardButton(text=label, callback_data=cb_data))
        self._tokens_by_approval.setdefault(approval_id, []).extend(created_tokens)

        rows = [kb_buttons[:2], kb_buttons[2:]] if len(kb_buttons) == 4 else [kb_buttons]
        return "\n".join(lines), InlineKeyboardMarkup(rows), True

    def _clear_approval_tokens(self, approval_id: str) -> None:
        tokens = self._tokens_by_approval.pop(approval_id, [])
        for tok in tokens:
            self._callback_map.pop(tok, None)

    async def _handle_approval_required_event(self, payload: dict[str, Any]) -> None:
        approval_id = payload.get("approval_id")
        session_id = payload.get("session_id")
        if not isinstance(approval_id, str) or not approval_id:
            return
        if not isinstance(session_id, str) or not session_id:
            return
        if approval_id in self._resolved_approvals:
            return
        chat_ids = self.store.get_chats_for_session(session_id)
        if not chat_ids:
            return
        bot = getattr(self._application, "bot", None) if self._application is not None else None
        if bot is None:
            return
        if approval_id in self._approval_messages:
            return

        text, markup, _ = self._build_approval_ui(approval_id, payload)
        sent_list: list[_SentApprovalMessage] = []
        for chat_id in chat_ids:
            try:
                sent = await bot.send_message(
                    chat_id=chat_id,
                    text=text,
                    reply_markup=markup,
                )
                msg_id = getattr(sent, "message_id", None)
                if isinstance(msg_id, int):
                    sent_list.append(
                        _SentApprovalMessage(chat_id=chat_id, message_id=msg_id, text=text)
                    )
            except Exception as exc:
                logger.warning(
                    "Failed to send Telegram approval prompt for approval=%s chat=%d: %s",
                    approval_id,
                    chat_id,
                    exc,
                )
        if sent_list:
            self._approval_messages[approval_id] = sent_list

    async def _handle_approval_resolved_event(self, payload: dict[str, Any]) -> None:
        approval_id = payload.get("approval_id")
        if not isinstance(approval_id, str) or not approval_id:
            return
        self._resolved_approvals.add(approval_id)
        self._clear_approval_tokens(approval_id)
        sent_list = self._approval_messages.pop(approval_id, None)
        if not sent_list:
            return
        bot = getattr(self._application, "bot", None) if self._application is not None else None
        if bot is None:
            return

        status_label = str(payload.get("status") or "resolved")
        decision_label = str(payload.get("decision") or status_label)
        suffix = f"\n\nResolved: {decision_label} ({status_label})"
        for entry in sent_list:
            if entry.resolved_edited:
                continue
            updated_text = (entry.text + suffix)[:TELEGRAM_MAX_MESSAGE_LENGTH]
            with suppress(Exception):
                await bot.edit_message_text(
                    chat_id=entry.chat_id,
                    message_id=entry.message_id,
                    text=updated_text,
                    reply_markup=None,
                )
                entry.resolved_edited = True

    async def handle_callback_query(
        self,
        update: Update,
        context: ContextTypes.DEFAULT_TYPE,
    ) -> None:
        """Handle inline approval button taps with strict whitelist & Tier 2 guardrails."""
        if not self._is_authorized_user(update):
            return
        query = getattr(update, "callback_query", None)
        if query is None:
            return
        cb_data = getattr(query, "data", None) or ""
        entry = self._callback_map.get(cb_data)
        if entry is None:
            await query.answer(text="Approval prompt expired or already handled.", show_alert=False)
            return

        approval_id, decision = entry
        st = self._get_state()
        record = st.db.get_approval(approval_id)
        if record is None:
            self._clear_approval_tokens(approval_id)
            await query.answer(text="Approval not found.", show_alert=False)
            return

        # Hard invariant: never allow remote Telegram resolution of Tier 2 / Send-PIN approvals.
        if record.policy_tier == PolicyTier.TIER_2_PRIVILEGED.value:
            self._clear_approval_tokens(approval_id)
            await query.answer(
                text="Tier 2 approval requires local desktop Polkit confirmation.",
                show_alert=True,
            )
            with suppress(Exception):
                await query.edit_message_reply_markup(reply_markup=None)
            return
        if (
            record.requires_send_pin
            or record.policy_tier == PolicyTier.TIER_3_EXTERNAL_SEND_WRITE.value
        ):
            self._clear_approval_tokens(approval_id)
            await query.answer(
                text="This approval requires Send PIN verification in the local Web UI.",
                show_alert=True,
            )
            with suppress(Exception):
                await query.edit_message_reply_markup(reply_markup=None)
            return

        if record.status is not ApprovalStatus.PENDING:
            self._clear_approval_tokens(approval_id)
            await query.answer(text=f"Already {record.status.value}.", show_alert=False)
            with suppress(Exception):
                await query.edit_message_reply_markup(reply_markup=None)
            return

        self._clear_approval_tokens(approval_id)
        await query.answer(text=f"Applying: {decision}", show_alert=False)

        # Mark our tracked messages as edited before orchestrator emits approval_resolved
        # so we don't duplicate edit calls.
        tracked = self._approval_messages.get(approval_id, [])
        for msg_entry in tracked:
            msg_entry.resolved_edited = True

        session_id = record.session_id or ""
        on_event = self._make_event_publisher(session_id) if session_id else None
        try:
            res = await st.orchestrator.resolve_approval(
                approval_id,
                decision,  # type: ignore[arg-type]
                approved_by="telegram",
                on_event=on_event,
            )
        except Exception as exc:
            logger.exception("Failed to resolve approval=%s from Telegram", approval_id)
            with suppress(Exception):
                await query.edit_message_text(
                    text=f"Failed to resolve approval: {exc}",
                    reply_markup=None,
                )
            return

        self._resolved_approvals.add(approval_id)
        self._approval_messages.pop(approval_id, None)

        orig_msg = getattr(query, "message", None)
        orig_text = getattr(orig_msg, "text", None) or f"Approval {approval_id[:8]}"
        outcome_line = f"\n\nResolved via Telegram: {decision} ({res.approval.status.value})"
        if res.error_text:
            outcome_line += f"\nError: {res.error_text[:200]}"
        updated_text = (orig_text + outcome_line)[:TELEGRAM_MAX_MESSAGE_LENGTH]
        with suppress(Exception):
            await query.edit_message_text(text=updated_text, reply_markup=None)

        chat_id = self._chat_id(update)
        assistant_msg = getattr(res, "assistant_message", None)
        if chat_id is not None and assistant_msg is not None:
            content = getattr(assistant_msg, "content", None)
            if isinstance(content, str) and content.strip():
                await self._send_chunked(chat_id, content)

    # ------------------------------------------------------------------
    # Best-Effort Outbound Notifications (Task 22A Automations)
    # ------------------------------------------------------------------

    async def send_notification(self, text: str) -> bool:
        """Send a best-effort plain/chunked alert to whitelisted Telegram user(s).

        Returns True if delivered to at least one whitelisted chat, False when disabled,
        unconfigured, or delivery fails. Never raises and never mutates credentials.
        """
        cfg = self.store.get()
        if not cfg.enabled or not cfg.has_token or not cfg.bot_token or not cfg.allowed_user_ids:
            return False
        active_bot = (
            getattr(self._application, "bot", None) if self._application is not None else None
        )
        bot = active_bot if active_bot is not None else self._build_bot(cfg.bot_token)
        delivered = False
        chunks = chunk_telegram_text(text)
        for uid in cfg.allowed_user_ids:
            try:
                for chunk in chunks:
                    await bot.send_message(chat_id=uid, text=chunk)
                delivered = True
            except Exception as exc:
                logger.debug("Best-effort Telegram notification failed for chat=%d: %s", uid, exc)
        return delivered

    # ------------------------------------------------------------------
    # Test Ping
    # ------------------------------------------------------------------

    async def test_ping(self, *, user_id: int | None = None) -> dict[str, Any]:
        """Send a test ping message to configured whitelisted Telegram user(s)."""
        cfg = self.store.get()
        if not cfg.has_token or not cfg.bot_token:
            return {"ok": False, "sent_to": [], "error": "Telegram bot token is not configured."}
        if not cfg.allowed_user_ids:
            return {
                "ok": False,
                "sent_to": [],
                "error": "No allowed_user_ids configured in Telegram whitelist.",
            }

        if user_id is not None:
            if isinstance(user_id, bool) or not isinstance(user_id, int) or user_id <= 0:
                raise TelegramValidationError("user_id must be a positive integer.")
            if user_id not in cfg.allowed_user_ids:
                raise TelegramValidationError(
                    f"user_id {user_id} is not in allowed_user_ids whitelist."
                )
            targets = [user_id]
        else:
            targets = list(cfg.allowed_user_ids)

        active_bot = (
            getattr(self._application, "bot", None) if self._application is not None else None
        )
        bot = active_bot if active_bot is not None else self._build_bot(cfg.bot_token)
        sent_to: list[int] = []
        try:
            for uid in targets:
                await bot.send_message(
                    chat_id=uid,
                    text="assistant-agent Telegram test ping succeeded.",
                )
                sent_to.append(uid)
            return {"ok": True, "sent_to": sent_to, "error": None}
        except Exception as exc:
            return {"ok": False, "sent_to": sent_to, "error": str(exc)}
