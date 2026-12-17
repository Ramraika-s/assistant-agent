"""Shared multi-account Google Workspace registry and 0600 atomic credential helpers."""

from __future__ import annotations

import json
import os
import re
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

GOOGLE_ACCOUNTS_FILENAME = "google_accounts.json"
GOOGLE_CLIENT_SECRET_FILENAME = "google_client_secret.json"
GOOGLE_TOKEN_PREFIX = "google_token_"

DEFAULT_AUTH_URI = "https://accounts.google.com/o/oauth2/v2/auth"
DEFAULT_TOKEN_URI = "https://oauth2.googleapis.com/token"
DEFAULT_REVOKE_URI = "https://oauth2.googleapis.com/revoke"
GOOGLE_USERINFO_URL = "https://www.googleapis.com/oauth2/v2/userinfo"

GOOGLE_SERVICES: tuple[str, ...] = ("gmail", "calendar", "drive")
BASE_IDENTITY_SCOPE = "https://www.googleapis.com/auth/userinfo.email"
SERVICE_SCOPES: dict[str, tuple[str, ...]] = {
    "gmail": (
        "https://www.googleapis.com/auth/gmail.readonly",
        "https://www.googleapis.com/auth/gmail.compose",
        "https://www.googleapis.com/auth/gmail.send",
    ),
    "calendar": ("https://www.googleapis.com/auth/calendar",),
    "drive": ("https://www.googleapis.com/auth/drive",),
}
_GMAIL_EQUIVALENT_SCOPES = frozenset(
    {
        "https://www.googleapis.com/auth/gmail.modify",
        "https://mail.google.com/",
    }
)

ACCOUNT_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{1,31}$")
RESERVED_ACCOUNT_IDS = frozenset({"all", "default"})
VALID_HEALTH_STATES = frozenset({"active", "needs_reauth", "error"})


class GoogleAccountError(ValueError):
    """Base error for Google multi-account registry and safety guards."""


class GoogleAccountValidationError(GoogleAccountError):
    """Raised when account metadata or slugs fail validation."""


class GoogleAccountNotFoundError(GoogleAccountError, KeyError):
    """Raised when a requested Google account ID does not exist."""


class GoogleAccountGuardError(GoogleAccountError):
    """Raised when an account is paused, read-only, or has a disabled service."""


def utc_now_iso() -> str:
    """Return current UTC ISO-8601 timestamp."""
    return datetime.now(UTC).isoformat()


def atomic_write_json_0600(path: Path, payload: Mapping[str, Any]) -> None:
    """Atomically write JSON to path with 0700 parent dir and 0600 file permissions."""
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    serialized = json.dumps(dict(payload), indent=2, sort_keys=True) + "\n"
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=str(path.parent),
    )
    tmp_path = Path(tmp_name)
    try:
        os.chmod(tmp_path, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(serialized)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, path)
        os.chmod(path, 0o600)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def default_credentials_dir() -> Path:
    """Resolve runtime/credentials directory from GOOGLE_CREDENTIALS_DIR or repo root."""
    env_dir = os.environ.get("GOOGLE_CREDENTIALS_DIR", "").strip()
    if env_dir:
        return Path(env_dir).expanduser().resolve(strict=False)
    repo_root = Path(__file__).resolve().parents[2]
    return (repo_root / "runtime" / "credentials").resolve(strict=False)


def accounts_registry_path(credentials_dir: Path) -> Path:
    """Return path to google_accounts.json inside credentials_dir."""
    return credentials_dir / GOOGLE_ACCOUNTS_FILENAME


def client_secret_path(credentials_dir: Path) -> Path:
    """Return path to google_client_secret.json inside credentials_dir."""
    return credentials_dir / GOOGLE_CLIENT_SECRET_FILENAME


def token_path_for_account(credentials_dir: Path, account_id: str) -> Path:
    """Return isolated 0600 token file path google_token_<id>.json for account_id."""
    clean_id = validate_account_id(account_id)
    return credentials_dir / f"{GOOGLE_TOKEN_PREFIX}{clean_id}.json"


def validate_account_id(account_id: str) -> str:
    """Validate immutable Google account slug against ^[a-z][a-z0-9_-]{1,31}$."""
    if not isinstance(account_id, str):
        raise GoogleAccountValidationError("Account id must be a string.")
    cleaned = account_id.strip()
    if cleaned in RESERVED_ACCOUNT_IDS:
        raise GoogleAccountValidationError(
            f"Account id {cleaned!r} is reserved; choose another slug."
        )
    if not ACCOUNT_ID_RE.fullmatch(cleaned):
        raise GoogleAccountValidationError(
            f"Invalid account id {account_id!r}; expected 2..32 chars matching "
            "^[a-z][a-z0-9_-]{1,31}$."
        )
    return cleaned


def validate_account_name(name: str) -> str:
    """Validate editable account display label (1..64 non-empty chars)."""
    if not isinstance(name, str):
        raise GoogleAccountValidationError("Account name must be a string.")
    cleaned = " ".join(name.split()).strip()
    if not cleaned:
        raise GoogleAccountValidationError("Account name must not be empty.")
    if len(cleaned) > 64:
        raise GoogleAccountValidationError(
            "Account name must be at most 64 characters."
        )
    return cleaned


def derive_account_id(
    raw_hint: str,
    *,
    existing_ids: Sequence[str] | set[str] | frozenset[str] = frozenset(),
) -> str:
    """Derive a valid, collision-free account slug from a human label or email."""
    taken = set(existing_ids)
    slug = re.sub(r"[^a-z0-9_-]+", "_", (raw_hint or "").strip().lower()).strip("_-")
    if not slug or not slug[0].isalpha():
        slug = f"acct_{slug}" if slug else "google_acct"
    slug = slug[:32].rstrip("_-")
    if len(slug) < 2:
        slug = f"{slug}_1"
    if slug in RESERVED_ACCOUNT_IDS:
        slug = f"{slug}_acct"[:32]

    candidate = slug
    idx = 2
    while candidate in taken or candidate in RESERVED_ACCOUNT_IDS:
        suffix = f"_{idx}"
        candidate = f"{slug[: 32 - len(suffix)]}{suffix}"
        idx += 1
    return validate_account_id(candidate)


def normalize_services(
    services: Mapping[str, Any] | None,
    *,
    base: Mapping[str, bool] | None = None,
) -> dict[str, bool]:
    """Normalize gmail/calendar/drive boolean service flags."""
    result: dict[str, bool] = {
        svc: bool(base.get(svc, True)) if base is not None else True
        for svc in GOOGLE_SERVICES
    }
    if services is None:
        return result
    if not isinstance(services, Mapping):
        raise GoogleAccountValidationError(
            "services must be a mapping of service names to booleans."
        )
    for key, val in services.items():
        if key not in GOOGLE_SERVICES:
            raise GoogleAccountValidationError(
                f"Unknown Google service {key!r}; expected one of {list(GOOGLE_SERVICES)}."
            )
        if not isinstance(val, bool):
            raise GoogleAccountValidationError(
                f"Service toggle for {key!r} must be a boolean."
            )
        result[key] = val
    return result


def scopes_for_services(services: Mapping[str, bool] | None = None) -> list[str]:
    """Return deduplicated OAuth scopes for base identity plus enabled services."""
    norm = normalize_services(services)
    ordered: list[str] = [BASE_IDENTITY_SCOPE]
    seen = {BASE_IDENTITY_SCOPE}
    for svc in GOOGLE_SERVICES:
        if norm.get(svc, False):
            for scope in SERVICE_SCOPES[svc]:
                if scope not in seen:
                    seen.add(scope)
                    ordered.append(scope)
    return ordered


def parse_granted_scopes(raw_scopes: Sequence[str] | str | None) -> list[str]:
    """Normalize space-delimited or sequence OAuth scopes into a deduplicated list."""
    if raw_scopes is None:
        return []
    if isinstance(raw_scopes, str):
        parts = raw_scopes.split()
    else:
        parts = [str(item).strip() for item in raw_scopes if isinstance(item, str)]
    ordered: list[str] = []
    seen: set[str] = set()
    for scope in parts:
        cleaned = scope.strip()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            ordered.append(cleaned)
    return ordered


def has_service_scopes(service: str, granted_scopes: Sequence[str]) -> bool:
    """Return True if granted_scopes satisfies all required operations for service."""
    granted = {s.strip() for s in granted_scopes if isinstance(s, str) and s.strip()}
    if service == "gmail":
        if granted & _GMAIL_EQUIVALENT_SCOPES:
            return True
        return all(req in granted for req in SERVICE_SCOPES["gmail"])
    if service in SERVICE_SCOPES:
        return all(req in granted for req in SERVICE_SCOPES[service])
    return False


@dataclass(slots=True)
class GoogleAccountRecord:
    """Single connected Google Workspace account metadata stored in google_accounts.json."""

    id: str
    name: str
    email: str
    is_default: bool = False
    enabled: bool = True
    allow_writes: bool = False
    services: dict[str, bool] | None = None
    granted_scopes: list[str] | None = None
    health: Literal["active", "needs_reauth", "error"] = "active"
    last_error: str | None = None
    last_checked_at: str | None = None
    created_at: str = ""
    updated_at: str = ""

    def __post_init__(self) -> None:
        self.id = validate_account_id(self.id)
        self.name = validate_account_name(self.name)
        self.email = str(self.email or "").strip().lower()
        self.is_default = bool(self.is_default)
        self.enabled = bool(self.enabled)
        self.allow_writes = bool(self.allow_writes)
        self.services = normalize_services(self.services)
        self.granted_scopes = parse_granted_scopes(self.granted_scopes)
        if self.health not in VALID_HEALTH_STATES:
            self.health = "active"
        now = utc_now_iso()
        if not self.created_at:
            self.created_at = now
        if not self.updated_at:
            self.updated_at = now

    @property
    def missing_services(self) -> list[str]:
        """Enabled services whose required OAuth scopes are not in granted_scopes."""
        svc_map = self.services or {}
        scopes = self.granted_scopes or []
        return [
            svc
            for svc in GOOGLE_SERVICES
            if svc_map.get(svc, False) and not has_service_scopes(svc, scopes)
        ]

    @property
    def needs_reauth(self) -> bool:
        """True if account health requires re-auth or an enabled service lacks scopes."""
        return bool(self.missing_services) or self.health == "needs_reauth"

    def display_label(self) -> str:
        """Human-readable '<name> (<email>)' label for approvals and previews."""
        if self.email:
            return f"{self.name} ({self.email})"
        return self.name

    def to_storage_dict(self) -> dict[str, Any]:
        """Serialize metadata for google_accounts.json (zero secrets)."""
        return {
            "id": self.id,
            "name": self.name,
            "email": self.email,
            "is_default": self.is_default,
            "enabled": self.enabled,
            "allow_writes": self.allow_writes,
            "services": dict(self.services or {}),
            "granted_scopes": list(self.granted_scopes or []),
            "health": self.health,
            "last_error": self.last_error,
            "last_checked_at": self.last_checked_at,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    def to_public_dict(self) -> dict[str, Any]:
        """Serialize full non-secret account status including computed re-auth flags."""
        return {
            **self.to_storage_dict(),
            "missing_services": self.missing_services,
            "needs_reauth": self.needs_reauth,
        }

    def to_mcp_list_dict(self) -> dict[str, Any]:
        """Serialize Tier 0 list_accounts() item without token or internal error blobs."""
        return {
            "id": self.id,
            "name": self.name,
            "email": self.email,
            "is_default": self.is_default,
            "allow_writes": self.allow_writes,
            "services": dict(self.services or {}),
            "health": self.health,
        }


def _normalize_defaults(
    accounts: list[GoogleAccountRecord],
) -> list[GoogleAccountRecord]:
    """Enforce invariant: exactly one enabled account is default iff >=1 enabled exists."""
    enabled_accounts = [acct for acct in accounts if acct.enabled]
    for acct in accounts:
        if not acct.enabled:
            acct.is_default = False

    if not enabled_accounts:
        return accounts

    defaults = [acct for acct in enabled_accounts if acct.is_default]
    if not defaults:
        enabled_accounts[0].is_default = True
    elif len(defaults) > 1:
        winner = defaults[0]
        for acct in enabled_accounts:
            acct.is_default = acct is winner
    return accounts


def load_accounts(credentials_dir: Path) -> list[GoogleAccountRecord]:
    """Load and normalize GoogleAccountRecord entries from google_accounts.json."""
    reg_path = accounts_registry_path(credentials_dir)
    if not reg_path.is_file():
        return []
    try:
        raw = json.loads(reg_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise GoogleAccountError("Failed to read google_accounts.json.") from exc
    if not isinstance(raw, Mapping):
        raise GoogleAccountError("Invalid google_accounts.json format.")
    raw_list = raw.get("accounts")
    if raw_list is None:
        return []
    if not isinstance(raw_list, list):
        raise GoogleAccountError("google_accounts.json 'accounts' must be a list.")

    records: list[GoogleAccountRecord] = []
    seen_ids: set[str] = set()
    for item in raw_list:
        if not isinstance(item, Mapping):
            continue
        rec = GoogleAccountRecord(
            id=str(item.get("id") or ""),
            name=str(item.get("name") or item.get("id") or "Google"),
            email=str(item.get("email") or ""),
            is_default=bool(item.get("is_default", False)),
            enabled=bool(item.get("enabled", True)),
            allow_writes=bool(item.get("allow_writes", False)),
            services=normalize_services(
                item.get("services")
                if isinstance(item.get("services"), Mapping)
                else None
            ),
            granted_scopes=parse_granted_scopes(item.get("granted_scopes")),
            health=str(item.get("health") or "active"),  # type: ignore[arg-type]
            last_error=(
                str(item["last_error"]) if item.get("last_error") is not None else None
            ),
            last_checked_at=(
                str(item["last_checked_at"])
                if item.get("last_checked_at") is not None
                else None
            ),
            created_at=str(item.get("created_at") or ""),
            updated_at=str(item.get("updated_at") or ""),
        )
        if rec.id in seen_ids:
            continue
        seen_ids.add(rec.id)
        records.append(rec)

    return _normalize_defaults(records)


def save_accounts(
    credentials_dir: Path,
    accounts: Sequence[GoogleAccountRecord],
) -> list[GoogleAccountRecord]:
    """Normalize defaults and atomically write google_accounts.json with 0600 perms."""
    normalized = _normalize_defaults(list(accounts))
    payload = {
        "version": 1,
        "accounts": [acct.to_storage_dict() for acct in normalized],
    }
    atomic_write_json_0600(accounts_registry_path(credentials_dir), payload)
    return normalized


def has_enabled_accounts(credentials_dir: Path) -> bool:
    """Return True if google_accounts.json exists and has at least one enabled account."""
    try:
        return any(acct.enabled for acct in load_accounts(credentials_dir))
    except GoogleAccountError:
        return False


def get_account(credentials_dir: Path, account_id: str) -> GoogleAccountRecord | None:
    """Return account matching account_id, or None."""
    clean_id = validate_account_id(account_id)
    for acct in load_accounts(credentials_dir):
        if acct.id == clean_id:
            return acct
    return None


def upsert_account(
    credentials_dir: Path,
    *,
    account_id: str,
    name: str,
    email: str,
    services: Mapping[str, bool] | None = None,
    granted_scopes: Sequence[str] = (),
    allow_writes: bool | None = None,
    enabled: bool = True,
    is_default: bool | None = None,
    health: Literal["active", "needs_reauth", "error"] = "active",
    last_error: str | None = None,
    last_checked_at: str | None = None,
) -> GoogleAccountRecord:
    """Create or re-authorize a Google account entry in google_accounts.json."""
    clean_id = validate_account_id(account_id)
    clean_name = validate_account_name(name)
    clean_email = str(email or "").strip().lower()
    now = utc_now_iso()

    accounts = load_accounts(credentials_dir)
    existing_idx: int | None = None
    for idx, acct in enumerate(accounts):
        if acct.id == clean_id:
            existing_idx = idx
            break

    if existing_idx is not None:
        existing = accounts[existing_idx]
        merged_scopes = parse_granted_scopes(
            [*(existing.granted_scopes or []), *list(granted_scopes)]
        )
        updated = GoogleAccountRecord(
            id=clean_id,
            name=clean_name,
            email=clean_email or existing.email,
            is_default=existing.is_default if is_default is None else bool(is_default),
            enabled=bool(enabled),
            allow_writes=existing.allow_writes
            if allow_writes is None
            else bool(allow_writes),
            services=normalize_services(services, base=existing.services),
            granted_scopes=merged_scopes or parse_granted_scopes(granted_scopes),
            health=health,
            last_error=last_error,
            last_checked_at=last_checked_at or now,
            created_at=existing.created_at,
            updated_at=now,
        )
        accounts[existing_idx] = updated
    else:
        has_enabled_default = any(a.enabled and a.is_default for a in accounts)
        updated = GoogleAccountRecord(
            id=clean_id,
            name=clean_name,
            email=clean_email,
            is_default=(
                bool(is_default)
                if is_default is not None
                else (bool(enabled) and not has_enabled_default)
            ),
            enabled=bool(enabled),
            allow_writes=False if allow_writes is None else bool(allow_writes),
            services=normalize_services(services),
            granted_scopes=parse_granted_scopes(granted_scopes),
            health=health,
            last_error=last_error,
            last_checked_at=last_checked_at or now,
            created_at=now,
            updated_at=now,
        )
        accounts.append(updated)

    saved = save_accounts(credentials_dir, accounts)
    for acct in saved:
        if acct.id == clean_id:
            return acct
    return updated  # pragma: no cover - defensive fallback


def update_account(
    credentials_dir: Path,
    account_id: str,
    *,
    name: str | None = None,
    is_default: bool | None = None,
    enabled: bool | None = None,
    allow_writes: bool | None = None,
    services: Mapping[str, bool] | None = None,
    health: Literal["active", "needs_reauth", "error"] | None = None,
    last_error: str | None = None,
    clear_last_error: bool = False,
    last_checked_at: str | None = None,
) -> GoogleAccountRecord:
    """Update editable fields for an existing Google account while preserving invariants."""
    clean_id = validate_account_id(account_id)
    accounts = load_accounts(credentials_dir)
    target: GoogleAccountRecord | None = None
    for acct in accounts:
        if acct.id == clean_id:
            target = acct
            break
    if target is None:
        raise GoogleAccountNotFoundError(f"Google account not found: {clean_id!r}")

    if name is not None:
        target.name = validate_account_name(name)
    if enabled is not None:
        target.enabled = bool(enabled)
        if not target.enabled:
            target.is_default = False
    if allow_writes is not None:
        target.allow_writes = bool(allow_writes)
    if services is not None:
        target.services = normalize_services(services, base=target.services)
    if health is not None:
        if health not in VALID_HEALTH_STATES:
            raise GoogleAccountValidationError(f"Invalid health status: {health!r}")
        target.health = health
    if clear_last_error:
        target.last_error = None
    elif last_error is not None:
        target.last_error = last_error
    if last_checked_at is not None:
        target.last_checked_at = last_checked_at

    if is_default is not None:
        if is_default:
            if not target.enabled:
                raise GoogleAccountValidationError(
                    "Cannot set a paused Google account as default; resume it first."
                )
            for acct in accounts:
                acct.is_default = acct.id == clean_id
        else:
            target.is_default = False

    target.updated_at = utc_now_iso()
    saved = save_accounts(credentials_dir, accounts)
    for acct in saved:
        if acct.id == clean_id:
            return acct
    return target  # pragma: no cover - defensive fallback


def delete_account(
    credentials_dir: Path,
    account_id: str,
) -> tuple[GoogleAccountRecord, list[GoogleAccountRecord]]:
    """Remove account from google_accounts.json and delete its token file."""
    clean_id = validate_account_id(account_id)
    accounts = load_accounts(credentials_dir)
    removed: GoogleAccountRecord | None = None
    remaining: list[GoogleAccountRecord] = []
    for acct in accounts:
        if acct.id == clean_id:
            removed = acct
        else:
            remaining.append(acct)
    if removed is None:
        raise GoogleAccountNotFoundError(f"Google account not found: {clean_id!r}")

    token_path_for_account(credentials_dir, clean_id).unlink(missing_ok=True)
    saved = save_accounts(credentials_dir, remaining)
    return removed, saved


def _match_account_by_selector(
    accounts: Sequence[GoogleAccountRecord],
    selector: str,
) -> GoogleAccountRecord | None:
    needle = selector.strip().lower()
    if not needle:
        return None
    for acct in accounts:
        if acct.id.lower() == needle:
            return acct
    for acct in accounts:
        if acct.email and acct.email.lower() == needle:
            return acct
    for acct in accounts:
        if acct.name.lower() == needle:
            return acct
    for acct in accounts:
        if acct.display_label().lower() == needle:
            return acct
    return None


def resolve_account(
    credentials_dir: Path,
    *,
    account_selector: str = "",
    service: str,
    is_write: bool = False,
) -> GoogleAccountRecord:
    """Resolve a single Google account and enforce pause, service, and read-only guards."""
    if service not in GOOGLE_SERVICES:
        raise GoogleAccountValidationError(f"Unknown Google service: {service!r}")

    accounts = load_accounts(credentials_dir)
    if not accounts:
        raise GoogleAccountGuardError(
            "Google Workspace credentials are not configured. "
            "Connect an account in MCPs or run 'python3 scripts/setup_google_oauth.py'."
        )

    sel = str(account_selector or "").strip()
    if sel.lower() == "all":
        if is_write:
            raise GoogleAccountGuardError(
                "Write/send actions cannot target account='all'; specify a single account."
            )
        raise GoogleAccountGuardError(
            "Single-item read actions cannot target account='all'; "
            "specify a single account or leave account empty for the default account."
        )

    if sel == "":
        enabled = [acct for acct in accounts if acct.enabled]
        if not enabled:
            raise GoogleAccountGuardError(
                "No enabled Google account is available (all accounts are paused)."
            )
        target = next((acct for acct in enabled if acct.is_default), enabled[0])
    else:
        target = _match_account_by_selector(accounts, sel)
        if target is None:
            raise GoogleAccountGuardError(f"Google account {sel!r} not found.")

    if not target.enabled:
        raise GoogleAccountGuardError(f"Google account '{target.name}' is paused.")

    if not (target.services or {}).get(service, False):
        raise GoogleAccountGuardError(
            f"{service.capitalize()} is disabled for Google account '{target.name}'."
        )

    if is_write and not target.allow_writes:
        raise GoogleAccountGuardError(
            f"Google account '{target.name}' is Read-Only (allow_writes is disabled)."
        )

    return target


def resolve_collection_accounts(
    credentials_dir: Path,
    *,
    account_selector: str = "",
    service: str,
) -> list[GoogleAccountRecord]:
    """Resolve one account or all enabled accounts with service enabled (for collection reads)."""
    if service not in GOOGLE_SERVICES:
        raise GoogleAccountValidationError(f"Unknown Google service: {service!r}")

    sel = str(account_selector or "").strip()
    if sel.lower() != "all":
        return [resolve_account(credentials_dir, account_selector=sel, service=service)]

    accounts = load_accounts(credentials_dir)
    if not accounts:
        raise GoogleAccountGuardError(
            "Google Workspace credentials are not configured. "
            "Connect an account in MCPs or run 'python3 scripts/setup_google_oauth.py'."
        )
    enabled = [acct for acct in accounts if acct.enabled]
    if not enabled:
        raise GoogleAccountGuardError(
            "No enabled Google account is available (all accounts are paused)."
        )
    matching = [acct for acct in enabled if (acct.services or {}).get(service, False)]
    if not matching:
        raise GoogleAccountGuardError(
            f"{service.capitalize()} is disabled for all enabled Google accounts."
        )
    return matching
