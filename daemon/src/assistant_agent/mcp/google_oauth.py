"""Daemon-hosted ephemeral 127.0.0.1 loopback PKCE OAuth manager for Google Workspace."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import html
import json
import logging
import secrets
import sys
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal
from urllib.parse import parse_qs, urlencode, urlparse

import httpx

from assistant_agent.memory.dlp import (
    redact_secrets,
    register_runtime_secret,
    unregister_runtime_secret,
)

from .hub import find_repo_root


def _ensure_repo_root_on_sys_path() -> None:
    root = str(find_repo_root())
    if root not in sys.path:
        sys.path.insert(0, root)


_ensure_repo_root_on_sys_path()

from mcp_servers.google_workspace.accounts import (  # noqa: E402
    DEFAULT_AUTH_URI,
    DEFAULT_REVOKE_URI,
    DEFAULT_TOKEN_URI,
    GOOGLE_USERINFO_URL,
    GoogleAccountError,
    GoogleAccountNotFoundError,
    GoogleAccountRecord,
    atomic_write_json_0600,
    client_secret_path,
    delete_account,
    derive_account_id,
    get_account,
    load_accounts,
    normalize_services,
    parse_granted_scopes,
    scopes_for_services,
    token_path_for_account,
    update_account,
    upsert_account,
    utc_now_iso,
    validate_account_id,
    validate_account_name,
)

logger = logging.getLogger(__name__)

DEFAULT_OAUTH_TTL_SECONDS = 300
_MAX_CLIENT_SECRET_BYTES = 128 * 1024
_MAX_CALLBACK_HEADER_BYTES = 16 * 1024


class GoogleOAuthError(Exception):
    """Base error for Google OAuth management."""


class GoogleOAuthValidationError(GoogleOAuthError, ValueError):
    """Raised when uploaded client secret or OAuth parameters fail validation (422)."""


class GoogleOAuthConfigError(GoogleOAuthError, RuntimeError):
    """Raised when Google client secret is missing or invalid (400)."""


class GoogleOAuthNotFoundError(GoogleOAuthError, KeyError):
    """Raised when an OAuth session or Google account does not exist (404)."""


def _mask_client_id(client_id: str) -> str:
    cleaned = client_id.strip()
    if len(cleaned) <= 20:
        return f"{cleaned[:6]}..." if len(cleaned) > 6 else cleaned
    return f"{cleaned[:12]}...{cleaned[-24:]}"


def _build_pkce_pair() -> tuple[str, str]:
    """Generate a 64-char PKCE code_verifier and S256 code_challenge."""
    verifier = secrets.token_urlsafe(48)[:64]
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def _sanitize_oauth_error(text: str, *, secrets_to_scrub: tuple[str, ...] = ()) -> str:
    cleaned = redact_secrets(str(text or ""), extra_secrets=secrets_to_scrub)
    return cleaned[:320]


@dataclass(slots=True)
class _OAuthSessionState:
    session_id: str
    account_id_hint: str | None
    is_reauth: bool
    name_hint: str
    services: dict[str, bool]
    requested_scopes: list[str]
    code_verifier: str
    state: str
    redirect_uri: str
    auth_url: str
    expires_at_epoch: float
    expires_at: str
    client_id: str
    client_secret: str
    token_uri: str
    status: Literal["pending", "completed", "error", "expired"] = "pending"
    account_id: str | None = None
    account: dict[str, Any] | None = None
    error: str | None = None
    consumed: bool = False
    server: asyncio.AbstractServer | None = field(default=None, repr=False)
    ttl_task: asyncio.Task[None] | None = field(default=None, repr=False)


def _http_html_response(status_code: int, status_text: str, body_html: str) -> bytes:
    encoded_body = body_html.encode("utf-8")
    headers = (
        f"HTTP/1.1 {status_code} {status_text}\r\n"
        "Content-Type: text/html; charset=utf-8\r\n"
        f"Content-Length: {len(encoded_body)}\r\n"
        "Cache-Control: no-store\r\n"
        "X-Content-Type-Options: nosniff\r\n"
        "Connection: close\r\n"
        "\r\n"
    ).encode("ascii")
    return headers + encoded_body


class GoogleOAuthManager:
    """Manages Google OAuth client secrets, ephemeral loopback PKCE flows, tests, and revokes."""

    def __init__(
        self,
        *,
        credentials_dir: Path,
        sync_callback: Callable[[], Awaitable[None]] | None = None,
        http_client_factory: Callable[[], httpx.AsyncClient] | None = None,
        session_ttl_seconds: int = DEFAULT_OAUTH_TTL_SECONDS,
        token_uri_override: str | None = None,
        userinfo_url_override: str | None = None,
        revoke_uri_override: str | None = None,
    ) -> None:
        self.credentials_dir = credentials_dir.resolve(strict=False)
        self._sync_callback = sync_callback
        self._http_client_factory = http_client_factory
        self._session_ttl_seconds = max(30, int(session_ttl_seconds))
        self._token_uri_override = token_uri_override
        self._userinfo_url_override = userinfo_url_override
        self._revoke_uri_override = revoke_uri_override
        self._sessions: dict[str, _OAuthSessionState] = {}
        self._lock = asyncio.Lock()

    def _new_http_client(self) -> tuple[httpx.AsyncClient, bool]:
        if self._http_client_factory is not None:
            return self._http_client_factory(), False
        return httpx.AsyncClient(timeout=20.0), True

    async def _trigger_sync(self) -> None:
        if self._sync_callback is not None:
            await self._sync_callback()

    def _parse_and_validate_installed_secret(
        self, raw_payload: Mapping[str, Any] | str | bytes
    ) -> tuple[str, str, str, str, dict[str, Any]]:
        if isinstance(raw_payload, bytes):
            if len(raw_payload) > _MAX_CLIENT_SECRET_BYTES:
                raise GoogleOAuthValidationError("Client secret JSON exceeds 128 KiB limit.")
            try:
                raw_payload = raw_payload.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise GoogleOAuthValidationError(
                    "Client secret file must be valid UTF-8 JSON."
                ) from exc

        if isinstance(raw_payload, str):
            if len(raw_payload.encode("utf-8")) > _MAX_CLIENT_SECRET_BYTES:
                raise GoogleOAuthValidationError("Client secret JSON exceeds 128 KiB limit.")
            try:
                parsed = json.loads(raw_payload)
            except ValueError as exc:
                raise GoogleOAuthValidationError(
                    "Invalid JSON in google_client_secret.json."
                ) from exc
        elif isinstance(raw_payload, Mapping):
            parsed = dict(raw_payload)
        else:
            raise GoogleOAuthValidationError("Client secret payload must be a JSON object.")

        if not isinstance(parsed, Mapping):
            raise GoogleOAuthValidationError("Client secret JSON must decode to an object.")

        if "installed" not in parsed:
            if "web" in parsed:
                raise GoogleOAuthValidationError(
                    "Detected a 'web' OAuth client JSON. Please create a 'Desktop app' "
                    "OAuth client ID in Google Cloud Console and upload that JSON instead."
                )
            raise GoogleOAuthValidationError(
                "Invalid Google OAuth client JSON: missing 'installed' Desktop app section."
            )

        section = parsed.get("installed")
        if not isinstance(section, Mapping):
            raise GoogleOAuthValidationError(
                "Client secret JSON 'installed' section must be an object."
            )

        client_id = str(section.get("client_id") or "").strip()
        client_secret = str(section.get("client_secret") or "").strip()
        auth_uri = str(section.get("auth_uri") or DEFAULT_AUTH_URI).strip() or DEFAULT_AUTH_URI
        token_uri = str(section.get("token_uri") or DEFAULT_TOKEN_URI).strip() or DEFAULT_TOKEN_URI
        if not client_id or not client_secret:
            raise GoogleOAuthValidationError(
                "Desktop OAuth JSON must contain non-empty 'client_id' and 'client_secret'."
            )

        normalized = {
            "installed": {
                **dict(section),
                "client_id": client_id,
                "client_secret": client_secret,
                "auth_uri": auth_uri,
                "token_uri": token_uri,
            }
        }
        return client_id, client_secret, auth_uri, token_uri, normalized

    def get_client_secret_status(self) -> tuple[bool, str | None]:
        """Return (configured, masked_client_id_hint) without exposing client_secret."""
        path = client_secret_path(self.credentials_dir)
        if not path.is_file():
            return False, None
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            client_id, _, _, _, _ = self._parse_and_validate_installed_secret(raw)
        except (OSError, ValueError, GoogleOAuthValidationError):
            return False, None
        return True, _mask_client_id(client_id)

    def _load_client_secret_values(self) -> tuple[str, str, str, str]:
        path = client_secret_path(self.credentials_dir)
        if not path.is_file():
            raise GoogleOAuthConfigError(
                "Google OAuth client secret is not configured. Upload your Desktop app "
                "google_client_secret.json first."
            )
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            client_id, client_secret, auth_uri, token_uri, _ = (
                self._parse_and_validate_installed_secret(raw)
            )
        except (OSError, ValueError, GoogleOAuthValidationError) as exc:
            raise GoogleOAuthConfigError(f"Invalid google_client_secret.json: {exc}") from exc
        if self._token_uri_override:
            token_uri = self._token_uri_override
        return client_id, client_secret, auth_uri, token_uri

    def save_client_secret(self, raw_payload: Mapping[str, Any] | str | bytes) -> tuple[bool, str]:
        """Validate Desktop app OAuth JSON, save atomically (0600), and register in DLP."""
        client_id, client_secret, _, _, normalized = self._parse_and_validate_installed_secret(
            raw_payload
        )
        old_secret: str | None = None
        existing_path = client_secret_path(self.credentials_dir)
        if existing_path.is_file():
            with suppress(OSError, ValueError, GoogleOAuthValidationError):
                _, old_secret, _, _, _ = self._parse_and_validate_installed_secret(
                    existing_path.read_text(encoding="utf-8")
                )

        atomic_write_json_0600(existing_path, normalized)
        if old_secret and old_secret != client_secret:
            unregister_runtime_secret(old_secret)
        register_runtime_secret(client_secret)
        return True, _mask_client_id(client_id)

    def delete_client_secret(self) -> bool:
        """Delete google_client_secret.json and unregister client_secret from DLP."""
        path = client_secret_path(self.credentials_dir)
        if not path.is_file():
            return False
        with suppress(OSError, ValueError, GoogleOAuthValidationError):
            _, old_secret, _, _, _ = self._parse_and_validate_installed_secret(
                path.read_text(encoding="utf-8")
            )
            unregister_runtime_secret(old_secret)
        path.unlink(missing_ok=True)
        return True

    async def _close_session_listener(self, sess: _OAuthSessionState) -> None:
        if sess.ttl_task is not None and sess.ttl_task is not asyncio.current_task():
            sess.ttl_task.cancel()
            sess.ttl_task = None
        if sess.server is not None:
            srv = sess.server
            sess.server = None
            srv.close()
            with suppress(Exception):
                await srv.wait_closed()

    async def _expire_session_after_ttl(self, session_id: str) -> None:
        try:
            await asyncio.sleep(self._session_ttl_seconds)
            sess = self._sessions.get(session_id)
            if sess is not None and sess.status == "pending":
                sess.status = "expired"
                sess.error = "OAuth session expired before authorization completed."
                await self._close_session_listener(sess)
        except asyncio.CancelledError:
            return

    async def _exchange_code_and_save(
        self,
        sess: _OAuthSessionState,
        code: str,
    ) -> GoogleAccountRecord:
        secrets_to_scrub = (sess.client_secret, sess.code_verifier, sess.state, code)
        client, should_close = self._new_http_client()
        try:
            resp = await client.post(
                sess.token_uri,
                data={
                    "client_id": sess.client_id,
                    "client_secret": sess.client_secret,
                    "code": code,
                    "code_verifier": sess.code_verifier,
                    "grant_type": "authorization_code",
                    "redirect_uri": sess.redirect_uri,
                },
            )
            if resp.status_code != 200:
                detail = _sanitize_oauth_error(
                    f"Google token exchange failed (HTTP {resp.status_code}).",
                    secrets_to_scrub=secrets_to_scrub,
                )
                raise GoogleOAuthError(detail)

            try:
                token_payload = resp.json()
            except ValueError as exc:
                raise GoogleOAuthError("Google token endpoint returned invalid JSON.") from exc

            access_token = str(token_payload.get("access_token") or "").strip()
            refresh_token = str(token_payload.get("refresh_token") or "").strip()
            if not access_token:
                raise GoogleOAuthError("Google token response did not contain an access_token.")

            userinfo_url = self._userinfo_url_override or GOOGLE_USERINFO_URL
            info_resp = await client.get(
                userinfo_url,
                headers={"Authorization": f"Bearer {access_token}"},
            )
            if info_resp.status_code != 200:
                raise GoogleOAuthError(
                    f"Failed to fetch Google account email (HTTP {info_resp.status_code})."
                )
            try:
                info_json = info_resp.json()
            except ValueError as exc:
                raise GoogleOAuthError("Google userinfo endpoint returned invalid JSON.") from exc
            email = str((info_json or {}).get("email") or "").strip().lower()
            if not email:
                raise GoogleOAuthError("Google userinfo response did not include an email address.")
        except httpx.HTTPError as exc:
            raise GoogleOAuthError(
                _sanitize_oauth_error(
                    f"Failed to contact Google OAuth endpoint: {exc}",
                    secrets_to_scrub=secrets_to_scrub,
                )
            ) from exc
        finally:
            if should_close:
                await client.aclose()

        existing_accounts = load_accounts(self.credentials_dir)
        existing_ids = {a.id for a in existing_accounts}
        if sess.account_id_hint:
            resolved_id = sess.account_id_hint
            existing_rec = next((a for a in existing_accounts if a.id == resolved_id), None)
        else:
            resolved_id = derive_account_id(
                sess.name_hint or email.split("@")[0] or "google",
                existing_ids=existing_ids,
            )
            existing_rec = None

        resolved_name = (
            sess.name_hint or (existing_rec.name if existing_rec is not None else "") or email
        )

        granted_scopes = parse_granted_scopes(token_payload.get("scope") or sess.requested_scopes)
        expires_in = float(token_payload.get("expires_in") or 3600)

        tpath = token_path_for_account(self.credentials_dir, resolved_id)
        existing_refresh = ""
        if tpath.is_file():
            with suppress(OSError, ValueError):
                prev = json.loads(tpath.read_text(encoding="utf-8"))
                if isinstance(prev, Mapping):
                    existing_refresh = str(prev.get("refresh_token") or "").strip()

        final_refresh = refresh_token or existing_refresh
        token_doc = {
            "access_token": access_token,
            "refresh_token": final_refresh,
            "token_type": str(token_payload.get("token_type") or "Bearer"),
            "scope": " ".join(granted_scopes),
            "expires_at": time.time() + expires_in,
            "token_uri": sess.token_uri,
            "client_id": sess.client_id,
            "client_secret": sess.client_secret,
        }
        atomic_write_json_0600(tpath, token_doc)

        register_runtime_secret(access_token)
        if final_refresh:
            register_runtime_secret(final_refresh)
        register_runtime_secret(sess.client_secret)

        acct = upsert_account(
            self.credentials_dir,
            account_id=resolved_id,
            name=resolved_name,
            email=email,
            services=sess.services,
            granted_scopes=granted_scopes,
            allow_writes=None if existing_rec is not None else False,
            enabled=existing_rec.enabled if existing_rec is not None else True,
            health="active",
            last_error=None,
            last_checked_at=utc_now_iso(),
        )
        await self._trigger_sync()
        return acct

    async def _handle_callback_connection(
        self,
        session_id: str,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        try:
            raw_head = await asyncio.wait_for(
                reader.readuntil(b"\r\n\r\n"),
                timeout=10.0,
            )
        except asyncio.IncompleteReadError as exc:
            raw_head = exc.partial
        except (TimeoutError, asyncio.LimitOverrunError, OSError):
            writer.close()
            with suppress(Exception):
                await writer.wait_closed()
            return

        if len(raw_head) > _MAX_CALLBACK_HEADER_BYTES:
            resp_bytes = _http_html_response(400, "Bad Request", "<h2>Request too large.</h2>")
            writer.write(resp_bytes)
            await writer.drain()
            writer.close()
            return

        first_line = (
            raw_head.decode("latin-1", errors="replace").splitlines()[0] if raw_head else ""
        )
        parts = first_line.split()
        if len(parts) < 2 or parts[0].upper() != "GET":
            writer.write(
                _http_html_response(405, "Method Not Allowed", "<h2>Method Not Allowed</h2>")
            )
            await writer.drain()
            writer.close()
            return

        parsed = urlparse(parts[1])
        if parsed.path != "/callback":
            writer.write(_http_html_response(404, "Not Found", "<h2>Not Found</h2>"))
            await writer.drain()
            writer.close()
            return

        sess = self._sessions.get(session_id)
        if sess is None or sess.status == "expired":
            writer.write(
                _http_html_response(410, "Gone", "<h2>OAuth session expired or unknown.</h2>")
            )
            await writer.drain()
            writer.close()
            return

        params = parse_qs(parsed.query)
        state = (params.get("state") or [""])[0]
        error = (params.get("error") or [""])[0]
        code = (params.get("code") or [""])[0]

        if not state or not hmac.compare_digest(state, sess.state):
            writer.write(
                _http_html_response(
                    400,
                    "Bad Request",
                    "<h2>Authorization rejected (state mismatch).</h2>"
                    "<p>You may close this tab and retry connecting from the app.</p>",
                )
            )
            await writer.drain()
            writer.close()
            return

        async with self._lock:
            if sess.consumed or sess.status != "pending":
                writer.write(
                    _http_html_response(
                        409,
                        "Conflict",
                        "<h2>OAuth session has already been used.</h2>",
                    )
                )
                await writer.drain()
                writer.close()
                return
            sess.consumed = True

        if error:
            safe_err = _sanitize_oauth_error(f"Google OAuth returned error: {error}")
            sess.status = "error"
            sess.error = safe_err
            writer.write(
                _http_html_response(
                    400,
                    "Bad Request",
                    f"<h2>Authorization failed</h2><p>{html.escape(safe_err)}</p>",
                )
            )
            await writer.drain()
            writer.close()
            await self._close_session_listener(sess)
            return

        if not code:
            sess.status = "error"
            sess.error = "Missing authorization code in callback."
            writer.write(
                _http_html_response(
                    400,
                    "Bad Request",
                    "<h2>Missing authorization code.</h2>",
                )
            )
            await writer.drain()
            writer.close()
            await self._close_session_listener(sess)
            return

        try:
            acct = await self._exchange_code_and_save(sess, code)
        except Exception as exc:
            safe_err = _sanitize_oauth_error(
                str(exc),
                secrets_to_scrub=(sess.client_secret, sess.code_verifier, sess.state, code),
            )
            sess.status = "error"
            sess.error = safe_err
            writer.write(
                _http_html_response(
                    500,
                    "Internal Server Error",
                    f"<h2>Failed to connect Google account</h2><p>{html.escape(safe_err)}</p>",
                )
            )
            await writer.drain()
            writer.close()
            await self._close_session_listener(sess)
            return

        sess.status = "completed"
        sess.account_id = acct.id
        sess.account = acct.to_public_dict()
        sess.error = None
        writer.write(
            _http_html_response(
                200,
                "OK",
                "<!doctype html><html><head><title>Google Account Connected</title></head>"
                "<body style='font-family:sans-serif;padding:2rem;'>"
                "<h2>Google account connected &mdash; you can close this tab.</h2>"
                f"<p>Connected <strong>{html.escape(acct.display_label())}</strong> "
                "in Read-Only mode.</p>"
                "</body></html>",
            )
        )
        await writer.drain()
        writer.close()
        await self._close_session_listener(sess)

    async def start_oauth_session(
        self,
        *,
        account_id: str | None = None,
        name: str = "",
        services: Mapping[str, bool] | None = None,
    ) -> dict[str, Any]:
        """Start an ephemeral 127.0.0.1 loopback PKCE OAuth session and return consent URL."""
        client_id, client_secret, auth_uri, token_uri = self._load_client_secret_values()

        clean_id: str | None = None
        is_reauth = False
        if account_id is not None and account_id.strip():
            try:
                clean_id = validate_account_id(account_id)
            except GoogleAccountError as exc:
                raise GoogleOAuthValidationError(str(exc)) from exc
            is_reauth = get_account(self.credentials_dir, clean_id) is not None

        clean_name = ""
        if name and name.strip():
            try:
                clean_name = validate_account_name(name)
            except GoogleAccountError as exc:
                raise GoogleOAuthValidationError(str(exc)) from exc

        try:
            svc_map = normalize_services(services)
        except GoogleAccountError as exc:
            raise GoogleOAuthValidationError(str(exc)) from exc

        requested_scopes = scopes_for_services(svc_map)
        code_verifier, code_challenge = _build_pkce_pair()
        state = secrets.token_urlsafe(32)
        session_id = uuid.uuid4().hex

        async def _client_connected(
            reader: asyncio.StreamReader, writer: asyncio.StreamWriter
        ) -> None:
            await self._handle_callback_connection(session_id, reader, writer)

        server = await asyncio.start_server(_client_connected, host="127.0.0.1", port=0)
        bound_port = int(server.sockets[0].getsockname()[1])
        redirect_uri = f"http://127.0.0.1:{bound_port}/callback"

        auth_params = urlencode(
            {
                "client_id": client_id,
                "redirect_uri": redirect_uri,
                "response_type": "code",
                "scope": " ".join(requested_scopes),
                "access_type": "offline",
                "prompt": "consent select_account",
                "include_granted_scopes": "true",
                "state": state,
                "code_challenge": code_challenge,
                "code_challenge_method": "S256",
            }
        )
        auth_url = f"{auth_uri}?{auth_params}"
        expires_dt = datetime.now(UTC) + timedelta(seconds=self._session_ttl_seconds)
        expires_iso = expires_dt.isoformat()

        sess = _OAuthSessionState(
            session_id=session_id,
            account_id_hint=clean_id,
            is_reauth=is_reauth,
            name_hint=clean_name,
            services=svc_map,
            requested_scopes=requested_scopes,
            code_verifier=code_verifier,
            state=state,
            redirect_uri=redirect_uri,
            auth_url=auth_url,
            expires_at_epoch=time.monotonic() + self._session_ttl_seconds,
            expires_at=expires_iso,
            client_id=client_id,
            client_secret=client_secret,
            token_uri=token_uri,
            server=server,
        )
        sess.ttl_task = asyncio.create_task(self._expire_session_after_ttl(session_id))
        self._sessions[session_id] = sess

        return {
            "session_id": session_id,
            "auth_url": auth_url,
            "expires_at": expires_iso,
            "redirect_uri": redirect_uri,
        }

    async def get_session_status(self, session_id: str) -> dict[str, Any]:
        """Return sanitized status of an OAuth PKCE session."""
        sess = self._sessions.get(session_id)
        if sess is None:
            raise GoogleOAuthNotFoundError(f"OAuth session not found: {session_id!r}")
        if sess.status == "pending" and time.monotonic() >= sess.expires_at_epoch:
            sess.status = "expired"
            sess.error = "OAuth session expired before authorization completed."
            await self._close_session_listener(sess)
        return {
            "session_id": sess.session_id,
            "status": sess.status,
            "account_id": sess.account_id,
            "account": sess.account,
            "error": sess.error,
            "expires_at": sess.expires_at,
        }

    async def test_account_connection(
        self, account_id: str
    ) -> tuple[bool, str, GoogleAccountRecord]:
        """Refresh token if needed, verify userinfo, and update account health."""
        try:
            clean_id = validate_account_id(account_id)
        except GoogleAccountError as exc:
            raise GoogleOAuthValidationError(str(exc)) from exc

        acct = get_account(self.credentials_dir, clean_id)
        if acct is None:
            raise GoogleOAuthNotFoundError(f"Google account not found: {clean_id!r}")

        tpath = token_path_for_account(self.credentials_dir, clean_id)
        if not tpath.is_file():
            updated = update_account(
                self.credentials_dir,
                clean_id,
                health="needs_reauth",
                last_error="Token file is missing; re-authorize this account.",
                last_checked_at=utc_now_iso(),
            )
            return False, updated.last_error or "Missing token", updated

        try:
            token_data = json.loads(tpath.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            updated = update_account(
                self.credentials_dir,
                clean_id,
                health="error",
                last_error="Unable to read token file.",
                last_checked_at=utc_now_iso(),
            )
            return False, updated.last_error or "Token read error", updated

        if not isinstance(token_data, dict):
            updated = update_account(
                self.credentials_dir,
                clean_id,
                health="error",
                last_error="Invalid token file format.",
                last_checked_at=utc_now_iso(),
            )
            return False, updated.last_error or "Invalid token format", updated

        access_token = str(token_data.get("access_token") or "").strip()
        refresh_token = str(token_data.get("refresh_token") or "").strip()
        client_id = str(token_data.get("client_id") or "").strip()
        client_secret = str(token_data.get("client_secret") or "").strip()
        token_uri = str(
            self._token_uri_override or token_data.get("token_uri") or DEFAULT_TOKEN_URI
        ).strip()

        if (not client_id or not client_secret) and client_secret_path(
            self.credentials_dir
        ).is_file():
            with suppress(GoogleOAuthConfigError):
                cs_id, cs_sec, _, cs_tok_uri = self._load_client_secret_values()
                client_id = client_id or cs_id
                client_secret = client_secret or cs_sec
                if not self._token_uri_override:
                    token_uri = cs_tok_uri

        secrets_to_scrub = tuple(s for s in (access_token, refresh_token, client_secret) if s)

        expires_at = token_data.get("expires_at")
        expired = False
        if expires_at is not None:
            try:
                expired = float(expires_at) <= (time.time() + 60.0)
            except (TypeError, ValueError):
                expired = True

        client, should_close = self._new_http_client()
        try:
            if expired or not access_token:
                if not refresh_token or not client_id or not client_secret:
                    updated = update_account(
                        self.credentials_dir,
                        clean_id,
                        health="needs_reauth",
                        last_error="Refresh token or client credentials missing; re-authorize.",
                        last_checked_at=utc_now_iso(),
                    )
                    return False, updated.last_error or "Needs re-auth", updated

                r_resp = await client.post(
                    token_uri,
                    data={
                        "client_id": client_id,
                        "client_secret": client_secret,
                        "refresh_token": refresh_token,
                        "grant_type": "refresh_token",
                    },
                )
                if r_resp.status_code != 200:
                    health_state: Literal["needs_reauth", "error"] = (
                        "needs_reauth" if r_resp.status_code in (400, 401, 403) else "error"
                    )
                    err_msg = _sanitize_oauth_error(
                        f"Token refresh failed (HTTP {r_resp.status_code}).",
                        secrets_to_scrub=secrets_to_scrub,
                    )
                    updated = update_account(
                        self.credentials_dir,
                        clean_id,
                        health=health_state,
                        last_error=err_msg,
                        last_checked_at=utc_now_iso(),
                    )
                    return False, err_msg, updated

                refreshed = r_resp.json()
                access_token = str(refreshed.get("access_token") or "").strip()
                if not access_token:
                    updated = update_account(
                        self.credentials_dir,
                        clean_id,
                        health="error",
                        last_error="Refresh response omitted access_token.",
                        last_checked_at=utc_now_iso(),
                    )
                    return False, updated.last_error or "Refresh failed", updated

                expires_in = float(refreshed.get("expires_in") or 3600)
                token_data["access_token"] = access_token
                token_data["expires_at"] = time.time() + expires_in
                if refreshed.get("refresh_token"):
                    token_data["refresh_token"] = str(refreshed["refresh_token"]).strip()
                    register_runtime_secret(token_data["refresh_token"])
                atomic_write_json_0600(tpath, token_data)
                register_runtime_secret(access_token)

            userinfo_url = self._userinfo_url_override or GOOGLE_USERINFO_URL
            u_resp = await client.get(
                userinfo_url,
                headers={"Authorization": f"Bearer {access_token}"},
            )
            if u_resp.status_code in (401, 403):
                err_msg = _sanitize_oauth_error(
                    f"Google rejected token (HTTP {u_resp.status_code}); re-authorize.",
                    secrets_to_scrub=secrets_to_scrub,
                )
                updated = update_account(
                    self.credentials_dir,
                    clean_id,
                    health="needs_reauth",
                    last_error=err_msg,
                    last_checked_at=utc_now_iso(),
                )
                return False, err_msg, updated
            if u_resp.status_code >= 400:
                err_msg = _sanitize_oauth_error(
                    f"Google userinfo check failed (HTTP {u_resp.status_code}).",
                    secrets_to_scrub=secrets_to_scrub,
                )
                updated = update_account(
                    self.credentials_dir,
                    clean_id,
                    health="error",
                    last_error=err_msg,
                    last_checked_at=utc_now_iso(),
                )
                return False, err_msg, updated

            updated = update_account(
                self.credentials_dir,
                clean_id,
                health="active",
                clear_last_error=True,
                last_checked_at=utc_now_iso(),
            )
            return True, f"Connected as {updated.display_label()}.", updated
        except httpx.HTTPError as exc:
            err_msg = _sanitize_oauth_error(
                f"Connection test failed: {exc}",
                secrets_to_scrub=secrets_to_scrub,
            )
            updated = update_account(
                self.credentials_dir,
                clean_id,
                health="error",
                last_error=err_msg,
                last_checked_at=utc_now_iso(),
            )
            return False, err_msg, updated
        finally:
            if should_close:
                await client.aclose()

    async def revoke_and_delete_account(
        self,
        account_id: str,
        *,
        revoke: bool = True,
    ) -> tuple[GoogleAccountRecord, bool]:
        """Best-effort revoke Google token, delete local token/registry entry, and hot-sync."""
        try:
            clean_id = validate_account_id(account_id)
        except GoogleAccountError as exc:
            raise GoogleOAuthValidationError(str(exc)) from exc

        existing = get_account(self.credentials_dir, clean_id)
        if existing is None:
            raise GoogleOAuthNotFoundError(f"Google account not found: {clean_id!r}")

        tpath = token_path_for_account(self.credentials_dir, clean_id)
        access_token = ""
        refresh_token = ""
        if tpath.is_file():
            with suppress(OSError, ValueError):
                raw = json.loads(tpath.read_text(encoding="utf-8"))
                if isinstance(raw, Mapping):
                    access_token = str(raw.get("access_token") or "").strip()
                    refresh_token = str(raw.get("refresh_token") or "").strip()

        revoked = False
        token_to_revoke = refresh_token or access_token
        if revoke and token_to_revoke:
            revoke_url = self._revoke_uri_override or DEFAULT_REVOKE_URI
            client, should_close = self._new_http_client()
            try:
                resp = await client.post(revoke_url, data={"token": token_to_revoke})
                revoked = resp.status_code == 200
            except httpx.HTTPError as exc:
                logger.warning(
                    "Best-effort Google token revocation failed for %s: %s",
                    clean_id,
                    type(exc).__name__,
                )
            finally:
                if should_close:
                    await client.aclose()

        try:
            removed, _ = delete_account(self.credentials_dir, clean_id)
        except GoogleAccountNotFoundError as exc:
            raise GoogleOAuthNotFoundError(str(exc)) from exc

        if access_token:
            unregister_runtime_secret(access_token)
        if refresh_token:
            unregister_runtime_secret(refresh_token)

        await self._trigger_sync()
        return removed, revoked

    async def aclose(self) -> None:
        """Close any open ephemeral loopback OAuth listeners on daemon shutdown."""
        for sess in list(self._sessions.values()):
            await self._close_session_listener(sess)
