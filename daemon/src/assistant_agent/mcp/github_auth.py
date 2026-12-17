"""Daemon-hosted multi-account GitHub PAT / gh CLI verification, token swap, and DLP sync."""

from __future__ import annotations

import asyncio
import logging
import shutil
import subprocess
import sys
from collections.abc import Awaitable, Callable
from contextlib import suppress
from pathlib import Path
from typing import Any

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

from mcp_servers.github_mcp.accounts import (  # noqa: E402
    GITHUB_API_BASE,
    GITHUB_API_VERSION,
    GITHUB_TOKEN_PREFIX,
    GitHubAccountError,
    GitHubAccountNotFoundError,
    GitHubAccountRecord,
    atomic_write_text_0600,
    delete_account,
    derive_account_id,
    get_account,
    infer_token_type,
    load_accounts,
    parse_scopes_header,
    token_path_for_account,
    update_account,
    upsert_account,
    utc_now_iso,
    validate_account_id,
    validate_account_name,
)

logger = logging.getLogger(__name__)


class GitHubAuthManagerError(Exception):
    """Base error for GitHub multi-account management."""


class GitHubAuthValidationError(GitHubAuthManagerError, ValueError):
    """Raised when GitHub account parameters or slugs fail validation (422)."""


class GitHubAccountAlreadyExistsError(GitHubAuthManagerError, ValueError):
    """Raised when connecting a GitHub account ID that already exists (409)."""


class GitHubAuthNotFoundError(GitHubAuthManagerError, KeyError):
    """Raised when a GitHub account ID does not exist (404)."""


class GitHubCliUnavailableError(GitHubAuthManagerError, RuntimeError):
    """Raised when 'gh auth token' is unavailable or returns no token (400)."""


class GitHubTokenVerificationError(GitHubAuthManagerError):
    """Raised when live GitHub token verification fails (401 / 422 / 502)."""

    def __init__(self, detail: str, *, status_code: int = 401) -> None:
        super().__init__(detail)
        self.status_code = status_code


def _sanitize_github_error(text: str, *, secrets_to_scrub: tuple[str, ...] = ()) -> str:
    cleaned = redact_secrets(str(text or ""), extra_secrets=secrets_to_scrub)
    return cleaned[:320]


def gh_cli_available() -> bool:
    """Return True if the GitHub CLI ('gh') executable is available on PATH."""
    return shutil.which("gh") is not None


def _read_token_from_gh_cli() -> str:
    """Read an active token from 'gh auth token' without invoking a shell."""
    try:
        proc = subprocess.run(
            ["gh", "auth", "token"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except FileNotFoundError as exc:
        raise GitHubCliUnavailableError("GitHub CLI ('gh') is not installed.") from exc
    except subprocess.TimeoutExpired as exc:
        raise GitHubCliUnavailableError("Timed out running 'gh auth token'.") from exc
    except OSError as exc:
        raise GitHubCliUnavailableError(f"Failed to execute 'gh auth token': {exc}") from exc

    token = (proc.stdout or "").strip()
    if proc.returncode != 0 or not token:
        raise GitHubCliUnavailableError(
            "No active token returned by 'gh auth token'. Run 'gh auth login' first."
        )
    return token


class GitHubAccountManager:
    """Manages multi-account GitHub PAT / gh CLI verification, token swaps, tests, and DLP sync."""

    def __init__(
        self,
        *,
        credentials_dir: Path,
        sync_callback: Callable[[], Awaitable[None]] | None = None,
        http_client_factory: Callable[[], httpx.AsyncClient] | None = None,
        api_base: str = GITHUB_API_BASE,
    ) -> None:
        self.credentials_dir = credentials_dir.resolve(strict=False)
        self._sync_callback = sync_callback
        self._http_client_factory = http_client_factory
        self.api_base = api_base.rstrip("/")

    def _new_http_client(self) -> tuple[httpx.AsyncClient, bool]:
        if self._http_client_factory is not None:
            return self._http_client_factory(), False
        return httpx.AsyncClient(timeout=20.0), True

    async def _trigger_sync(self) -> None:
        if self._sync_callback is not None:
            await self._sync_callback()

    def _is_token_in_other_files(self, token: str, *, exclude_account_id: str) -> bool:
        if not token or not self.credentials_dir.is_dir():
            return False
        excluded_name = f"{GITHUB_TOKEN_PREFIX}{exclude_account_id}"
        for path in self.credentials_dir.glob(f"{GITHUB_TOKEN_PREFIX}*"):
            if not path.is_file() or path.name == excluded_name:
                continue
            with suppress(OSError):
                if path.read_text(encoding="utf-8").strip() == token:
                    return True
        return False

    def _unregister_if_unused(self, token: str, *, exclude_account_id: str) -> None:
        cleaned = token.strip()
        if not cleaned:
            return
        if not self._is_token_in_other_files(cleaned, exclude_account_id=exclude_account_id):
            unregister_runtime_secret(cleaned)

    async def verify_token(
        self,
        token: str,
        *,
        source: str | None = None,
    ) -> dict[str, Any]:
        """Verify a GitHub token against GET /user and return non-secret profile metadata."""
        if not isinstance(token, str):
            raise GitHubTokenVerificationError("GitHub token must be a string.", status_code=422)
        cleaned = token.strip()
        if not cleaned:
            raise GitHubTokenVerificationError("GitHub token must not be empty.", status_code=422)
        if any(ch.isspace() or ch == "\x00" for ch in cleaned):
            raise GitHubTokenVerificationError(
                "GitHub token contains invalid whitespace or control characters.",
                status_code=422,
            )

        headers = {
            "Authorization": f"Bearer {cleaned}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": GITHUB_API_VERSION,
            "User-Agent": "assistant-agent-github-auth/1.0",
        }
        client, should_close = self._new_http_client()
        try:
            try:
                resp = await client.get(f"{self.api_base}/user", headers=headers)
            except httpx.HTTPError as exc:
                safe_err = _sanitize_github_error(
                    f"Failed to contact GitHub API ({type(exc).__name__}): {exc}",
                    secrets_to_scrub=(cleaned,),
                )
                raise GitHubTokenVerificationError(safe_err, status_code=502) from exc
        finally:
            if should_close:
                await client.aclose()

        if resp.status_code in (401, 403):
            raise GitHubTokenVerificationError(
                f"GitHub rejected token (HTTP {resp.status_code}).",
                status_code=401,
            )
        if resp.status_code >= 400:
            raise GitHubTokenVerificationError(
                f"GitHub token verification failed (HTTP {resp.status_code}).",
                status_code=502,
            )

        try:
            payload = resp.json()
        except ValueError as exc:
            raise GitHubTokenVerificationError(
                "GitHub API returned invalid JSON during verification.",
                status_code=502,
            ) from exc

        if not isinstance(payload, dict):
            raise GitHubTokenVerificationError(
                "GitHub API returned unexpected user response format.",
                status_code=502,
            )

        username = str(payload.get("login") or "").strip().lstrip("@")
        if not username:
            raise GitHubTokenVerificationError(
                "GitHub API response did not include authenticated user login.",
                status_code=502,
            )

        raw_name = str(payload.get("name") or "").strip()
        display_name = " ".join(raw_name.split())[:120] if raw_name else None
        scopes = parse_scopes_header(resp.headers.get("x-oauth-scopes"))
        token_type = infer_token_type(cleaned, source=source)

        return {
            "username": username,
            "display_name": display_name,
            "token_type": token_type,
            "scopes": scopes,
        }

    async def _connect_verified_token(
        self,
        *,
        account_id: str | None,
        name: str,
        token: str,
        source: str | None,
    ) -> GitHubAccountRecord:
        clean_id: str | None = None
        if account_id is not None and account_id.strip():
            try:
                clean_id = validate_account_id(account_id)
            except GitHubAccountError as exc:
                raise GitHubAuthValidationError(str(exc)) from exc
            if get_account(self.credentials_dir, clean_id) is not None:
                raise GitHubAccountAlreadyExistsError(
                    f"GitHub account {clean_id!r} already exists; "
                    "use token swap to rotate its token."
                )

        clean_name = ""
        if name and name.strip():
            try:
                clean_name = validate_account_name(name)
            except GitHubAccountError as exc:
                raise GitHubAuthValidationError(str(exc)) from exc

        verified = await self.verify_token(token, source=source)
        cleaned_token = token.strip()
        username = verified["username"]

        existing_ids = {a.id for a in load_accounts(self.credentials_dir)}
        resolved_id = clean_id or derive_account_id(
            clean_name or username or "github",
            existing_ids=existing_ids,
        )
        resolved_name = clean_name or verified["display_name"] or username
        try:
            resolved_name = validate_account_name(resolved_name)
        except GitHubAccountError as exc:
            raise GitHubAuthValidationError(str(exc)) from exc

        tpath = token_path_for_account(self.credentials_dir, resolved_id)
        atomic_write_text_0600(tpath, cleaned_token)
        register_runtime_secret(cleaned_token)

        acct = upsert_account(
            self.credentials_dir,
            account_id=resolved_id,
            name=resolved_name,
            username=username,
            display_name=verified["display_name"],
            token_type=verified["token_type"],
            scopes=verified["scopes"],
            allow_writes=False,
            enabled=True,
            health="active",
            last_error=None,
            last_checked_at=utc_now_iso(),
        )
        await self._trigger_sync()
        return acct

    async def connect_pat(
        self,
        *,
        account_id: str | None = None,
        name: str = "",
        token: str,
    ) -> GitHubAccountRecord:
        """Verify a GitHub PAT live, persist 0600 credentials, register DLP, and hot-sync."""
        return await self._connect_verified_token(
            account_id=account_id,
            name=name,
            token=token,
            source=None,
        )

    async def import_from_gh_cli(
        self,
        *,
        account_id: str | None = None,
        name: str = "",
    ) -> GitHubAccountRecord:
        """Import token from 'gh auth token', verify live, persist 0600 credentials, and sync."""
        token = await asyncio.to_thread(_read_token_from_gh_cli)
        return await self._connect_verified_token(
            account_id=account_id,
            name=name,
            token=token,
            source="gh_cli",
        )

    async def swap_token(
        self,
        account_id: str,
        *,
        token: str | None = None,
        from_gh: bool = False,
    ) -> GitHubAccountRecord:
        """Verify replacement token live, atomically swap 0600 token file, and update DLP."""
        try:
            clean_id = validate_account_id(account_id)
        except GitHubAccountError as exc:
            raise GitHubAuthValidationError(str(exc)) from exc

        existing = get_account(self.credentials_dir, clean_id)
        if existing is None:
            raise GitHubAuthNotFoundError(f"GitHub account not found: {clean_id!r}")

        if from_gh:
            new_token = await asyncio.to_thread(_read_token_from_gh_cli)
            source: str | None = "gh_cli"
        else:
            if not isinstance(token, str) or not token.strip():
                raise GitHubAuthValidationError(
                    "Provide a non-empty 'token' or set 'from_gh=true'."
                )
            new_token = token.strip()
            source = None

        verified = await self.verify_token(new_token, source=source)

        tpath = token_path_for_account(self.credentials_dir, clean_id)
        old_token = ""
        if tpath.is_file():
            with suppress(OSError):
                old_token = tpath.read_text(encoding="utf-8").strip()

        atomic_write_text_0600(tpath, new_token)
        if old_token and old_token != new_token:
            self._unregister_if_unused(old_token, exclude_account_id=clean_id)
        register_runtime_secret(new_token)

        try:
            updated = update_account(
                self.credentials_dir,
                clean_id,
                username=verified["username"],
                display_name=verified["display_name"],
                clear_display_name=verified["display_name"] is None,
                token_type=verified["token_type"],
                scopes=verified["scopes"],
                health="active",
                clear_last_error=True,
                last_checked_at=utc_now_iso(),
            )
        except GitHubAccountNotFoundError as exc:
            raise GitHubAuthNotFoundError(str(exc)) from exc

        await self._trigger_sync()
        return updated

    async def test_account(self, account_id: str) -> tuple[bool, str, GitHubAccountRecord]:
        """Verify stored token via GET /user and update account health."""
        try:
            clean_id = validate_account_id(account_id)
        except GitHubAccountError as exc:
            raise GitHubAuthValidationError(str(exc)) from exc

        acct = get_account(self.credentials_dir, clean_id)
        if acct is None:
            raise GitHubAuthNotFoundError(f"GitHub account not found: {clean_id!r}")

        tpath = token_path_for_account(self.credentials_dir, clean_id)
        if not tpath.is_file():
            updated = update_account(
                self.credentials_dir,
                clean_id,
                health="needs_reauth",
                last_error="Token file is missing; swap token or re-connect this account.",
                last_checked_at=utc_now_iso(),
            )
            return False, updated.last_error or "Missing token", updated

        try:
            token = tpath.read_text(encoding="utf-8").strip()
        except OSError:
            updated = update_account(
                self.credentials_dir,
                clean_id,
                health="error",
                last_error="Unable to read token file.",
                last_checked_at=utc_now_iso(),
            )
            return False, updated.last_error or "Token read error", updated

        if not token:
            updated = update_account(
                self.credentials_dir,
                clean_id,
                health="needs_reauth",
                last_error="Token file is empty; swap token or re-connect this account.",
                last_checked_at=utc_now_iso(),
            )
            return False, updated.last_error or "Empty token", updated

        source = "gh_cli" if acct.token_type == "gh_cli" else None
        try:
            verified = await self.verify_token(token, source=source)
        except GitHubTokenVerificationError as exc:
            health_state = "needs_reauth" if exc.status_code == 401 else "error"
            err_msg = _sanitize_github_error(str(exc), secrets_to_scrub=(token,))
            updated = update_account(
                self.credentials_dir,
                clean_id,
                health=health_state,
                last_error=err_msg,
                last_checked_at=utc_now_iso(),
            )
            return False, err_msg, updated

        updated = update_account(
            self.credentials_dir,
            clean_id,
            username=verified["username"],
            display_name=verified["display_name"],
            clear_display_name=verified["display_name"] is None,
            scopes=verified["scopes"],
            health="active",
            clear_last_error=True,
            last_checked_at=utc_now_iso(),
        )
        return True, f"Connected as {updated.display_label()}.", updated

    async def delete_account(self, account_id: str) -> GitHubAccountRecord:
        """Delete 0600 token file, unregister DLP secret, remove registry entry, and hot-sync."""
        try:
            clean_id = validate_account_id(account_id)
        except GitHubAccountError as exc:
            raise GitHubAuthValidationError(str(exc)) from exc

        existing = get_account(self.credentials_dir, clean_id)
        if existing is None:
            raise GitHubAuthNotFoundError(f"GitHub account not found: {clean_id!r}")

        tpath = token_path_for_account(self.credentials_dir, clean_id)
        old_token = ""
        if tpath.is_file():
            with suppress(OSError):
                old_token = tpath.read_text(encoding="utf-8").strip()

        try:
            removed, _ = delete_account(self.credentials_dir, clean_id)
        except GitHubAccountNotFoundError as exc:
            raise GitHubAuthNotFoundError(str(exc)) from exc

        if old_token:
            self._unregister_if_unused(old_token, exclude_account_id=clean_id)

        await self._trigger_sync()
        return removed
