"""Telegram outbound long-polling control and status APIRouter."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from assistant_agent.telegram.store import (
    _UNSET,
    TelegramValidationError,
    validate_ready_to_enable,
)

from ..context import ApiContext


class TelegramStatusResponse(BaseModel):
    configured: bool
    has_token: bool
    token_hint: str | None = None
    enabled: bool
    running: bool
    state: Literal["unconfigured", "disabled", "starting", "running", "stopping", "error"]
    bot_username: str | None = None
    allowed_user_ids: list[int] = Field(default_factory=list)
    default_model_id: str | None = None
    default_coding_mode: Literal["plan", "ask", "code"] = "ask"
    last_error: str | None = None
    active_chat_count: int = 0


class UpdateTelegramConfigRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    bot_token: str | None = Field(default=None, max_length=256)
    enabled: bool | None = None
    allowed_user_ids: list[int] | None = None
    default_model_id: str | None = Field(default=None, max_length=256)
    default_coding_mode: Literal["plan", "ask", "code"] | None = None


class TelegramTestPingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user_id: int | None = None


class TelegramTestPingResponse(BaseModel):
    ok: bool
    sent_to: list[int] = Field(default_factory=list)
    error: str | None = None


def build_telegram_router(ctx: ApiContext) -> APIRouter:
    """Build APIRouter serving all /telegram/* endpoints."""
    router = APIRouter()
    _state = ctx.get_state
    require_bearer_auth = ctx.require_bearer_auth

    @router.get(
        "/telegram/status",
        response_model=TelegramStatusResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def get_telegram_status() -> TelegramStatusResponse:
        return TelegramStatusResponse(**_state().telegram_service.get_status())

    @router.put(
        "/telegram/config",
        response_model=TelegramStatusResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def update_telegram_config(
        req: UpdateTelegramConfigRequest,
    ) -> TelegramStatusResponse:
        st = _state()
        service = st.telegram_service
        store = st.telegram_store
        prev_cfg = store.get()
        was_running = service.is_running
        fields = req.model_fields_set

        token_arg = _UNSET
        if "bot_token" in fields and req.bot_token is not None:
            if not req.bot_token.strip():
                raise HTTPException(
                    status_code=400,
                    detail="bot_token must be non-empty; use DELETE /telegram/token to remove it.",
                )
            token_arg = req.bot_token

        enabled_arg = req.enabled if "enabled" in fields else _UNSET
        allowed_arg = req.allowed_user_ids if "allowed_user_ids" in fields else _UNSET
        model_arg = req.default_model_id if "default_model_id" in fields else _UNSET
        mode_arg = (
            req.default_coding_mode
            if "default_coding_mode" in fields and req.default_coding_mode is not None
            else _UNSET
        )

        try:
            updated = store.update(
                bot_token=token_arg,
                enabled=enabled_arg,
                allowed_user_ids=allowed_arg,
                default_model_id=model_arg,
                default_coding_mode=mode_arg,
            )
        except TelegramValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        token_changed = updated.bot_token != prev_cfg.bot_token
        if updated.enabled:
            try:
                if was_running and token_changed:
                    await service.restart()
                elif not was_running:
                    await service.start()
            except TelegramValidationError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            except Exception:
                # Status endpoint payload exposes state="error" and last_error cleanly.
                pass
        elif was_running:
            await service.stop()

        return TelegramStatusResponse(**service.get_status())

    @router.delete(
        "/telegram/token",
        response_model=TelegramStatusResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def delete_telegram_token() -> TelegramStatusResponse:
        st = _state()
        await st.telegram_service.stop()
        st.telegram_store.clear_token()
        return TelegramStatusResponse(**st.telegram_service.get_status())

    @router.post(
        "/telegram/start",
        response_model=TelegramStatusResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def start_telegram_bot() -> TelegramStatusResponse:
        st = _state()
        try:
            validate_ready_to_enable(st.telegram_store.get())
        except TelegramValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        st.telegram_store.update(enabled=True)
        try:
            await st.telegram_service.start()
        except TelegramValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(
                status_code=502, detail=f"Failed to start Telegram bot: {exc}"
            ) from exc
        return TelegramStatusResponse(**st.telegram_service.get_status())

    @router.post(
        "/telegram/stop",
        response_model=TelegramStatusResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def stop_telegram_bot() -> TelegramStatusResponse:
        st = _state()
        await st.telegram_service.stop()
        if st.telegram_store.exists():
            st.telegram_store.update(enabled=False)
        return TelegramStatusResponse(**st.telegram_service.get_status())

    @router.post(
        "/telegram/test-ping",
        response_model=TelegramTestPingResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def test_telegram_ping(
        req: TelegramTestPingRequest | None = None,
    ) -> TelegramTestPingResponse:
        st = _state()
        target_uid = req.user_id if req is not None else None
        try:
            result = await st.telegram_service.test_ping(user_id=target_uid)
        except TelegramValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return TelegramTestPingResponse(**result)

    return router
