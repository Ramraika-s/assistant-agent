"""Shared multi-account GitHub registry and 0600 atomic credential helpers."""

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

GITHUB_ACCOUNTS_FILENAME = "github_accounts.json"
GITHUB_TOKEN_PREFIX = "github_token_"
GITHUB_API_BASE = "https://api.github.com"
GITHUB_API_VERSION = "2022-11-28"

ACCOUNT_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{1,31}$")
RESERVED_ACCOUNT_IDS = frozenset({"all", "default"})
VALID_HEALTH_STATES = frozenset({"active", "needs_reauth", "error"})
VALID_TOKEN_TYPES = frozenset(
    {"pat_fine_grained", "pat_classic", "gh_cli", "oauth", "unknown"}
)

TokenType = Literal["pat_fine_grained", "pat_classic", "gh_cli", "oauth", "unknown"]
HealthState = Literal["active", "needs_reauth", "error"]


class GitHubAccountError(ValueError):
    """Base error for GitHub multi-account registry and safety guards."""


class GitHubAccountValidationError(GitHubAccountError):
    """Raised when account metadata or slugs fail validation."""


class GitHubAccountNotFoundError(GitHubAccountError, KeyError):
    """Raised when a requested GitHub account ID does not exist."""


class GitHubAccountGuardError(GitHubAccountError):
    """Raised when an account is paused, read-only, or cannot be resolved."""


def utc_now_iso() -> str:
    """Return current UTC ISO-8601 timestamp."""
    return datetime.now(UTC).isoformat()


def _atomic_write_text_0600_raw(path: Path, payload: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=str(path.parent),
    )
    tmp_path = Path(tmp_name)
    try:
        os.chmod(tmp_path, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, path)
        os.chmod(path, 0o600)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def atomic_write_text_0600(path: Path, text: str) -> None:
    """Atomically write trimmed text to path with 0700 parent dir and 0600 file perms."""
    _atomic_write_text_0600_raw(path, text.strip() + "\n")


def atomic_write_json_0600(path: Path, payload: Mapping[str, Any]) -> None:
    """Atomically write JSON to path with 0700 parent dir and 0600 file permissions."""
    serialized = json.dumps(dict(payload), indent=2, sort_keys=True) + "\n"
    _atomic_write_text_0600_raw(path, serialized)


def default_credentials_dir() -> Path:
    """Resolve runtime/credentials directory from GITHUB_CREDENTIALS_DIR or repo root."""
    env_dir = os.environ.get("GITHUB_CREDENTIALS_DIR", "").strip()
    if env_dir:
        return Path(env_dir).expanduser().resolve(strict=False)
    repo_root = Path(__file__).resolve().parents[2]
    return (repo_root / "runtime" / "credentials").resolve(strict=False)


def accounts_registry_path(credentials_dir: Path) -> Path:
    """Return path to github_accounts.json inside credentials_dir."""
    return credentials_dir / GITHUB_ACCOUNTS_FILENAME


def token_path_for_account(credentials_dir: Path, account_id: str) -> Path:
    """Return isolated 0600 token file path github_token_<id> for account_id."""
    clean_id = validate_account_id(account_id)
    return credentials_dir / f"{GITHUB_TOKEN_PREFIX}{clean_id}"


def validate_account_id(account_id: str) -> str:
    """Validate immutable GitHub account slug against ^[a-z][a-z0-9_-]{1,31}$."""
    if not isinstance(account_id, str):
        raise GitHubAccountValidationError("Account id must be a string.")
    cleaned = account_id.strip()
    if cleaned in RESERVED_ACCOUNT_IDS:
        raise GitHubAccountValidationError(
            f"Account id {cleaned!r} is reserved; choose another slug."
        )
    if not ACCOUNT_ID_RE.fullmatch(cleaned):
        raise GitHubAccountValidationError(
            f"Invalid account id {account_id!r}; expected 2..32 chars matching "
            "^[a-z][a-z0-9_-]{1,31}$."
        )
    return cleaned


def validate_account_name(name: str) -> str:
    """Validate editable account display label (1..64 non-empty chars)."""
    if not isinstance(name, str):
        raise GitHubAccountValidationError("Account name must be a string.")
    cleaned = " ".join(name.split()).strip()
    if not cleaned:
        raise GitHubAccountValidationError("Account name must not be empty.")
    if len(cleaned) > 64:
        raise GitHubAccountValidationError(
            "Account name must be at most 64 characters."
        )
    return cleaned


def derive_account_id(
    raw_hint: str,
    *,
    existing_ids: Sequence[str] | set[str] | frozenset[str] = frozenset(),
) -> str:
    """Derive a valid, collision-free account slug from a human label or username."""
    taken = set(existing_ids)
    slug = re.sub(r"[^a-z0-9_-]+", "_", (raw_hint or "").strip().lower()).strip("_-")
    if not slug or not slug[0].isalpha():
        slug = f"acct_{slug}" if slug else "github_acct"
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


def infer_token_type(token: str, *, source: str | None = None) -> TokenType:
    """Infer non-secret GitHub token classification from source or prefix."""
    if source == "gh_cli":
        return "gh_cli"
    cleaned = (token or "").strip()
    if cleaned.startswith("github_pat_"):
        return "pat_fine_grained"
    if cleaned.startswith("ghp_"):
        return "pat_classic"
    if cleaned.startswith(("gho_", "ghu_", "ghs_", "ghr_")):
        return "oauth"
    return "unknown"


def parse_scopes_header(raw_scopes: Sequence[str] | str | None) -> list[str]:
    """Parse X-OAuth-Scopes comma-delimited string or sequence into a deduplicated list."""
    if raw_scopes is None:
        return []
    if isinstance(raw_scopes, str):
        parts = [part.strip() for part in raw_scopes.split(",")]
    else:
        parts = [str(item).strip() for item in raw_scopes if isinstance(item, str)]
    ordered: list[str] = []
    seen: set[str] = set()
    for scope in parts:
        if scope and scope not in seen:
            seen.add(scope)
            ordered.append(scope)
    return ordered


@dataclass(slots=True)
class GitHubAccountRecord:
    """Single connected GitHub account metadata stored in github_accounts.json."""

    id: str
    name: str
    username: str
    display_name: str | None = None
    token_type: TokenType = "unknown"
    scopes: list[str] | None = None
    is_default: bool = False
    enabled: bool = True
    allow_writes: bool = False
    health: HealthState = "active"
    last_error: str | None = None
    last_checked_at: str | None = None
    created_at: str = ""
    updated_at: str = ""

    def __post_init__(self) -> None:
        self.id = validate_account_id(self.id)
        self.name = validate_account_name(self.name)
        self.username = str(self.username or "").strip().lstrip("@")
        if self.display_name is not None:
            cleaned_display = " ".join(str(self.display_name).split()).strip()
            self.display_name = cleaned_display[:120] if cleaned_display else None
        if self.token_type not in VALID_TOKEN_TYPES:
            self.token_type = "unknown"
        self.scopes = parse_scopes_header(self.scopes)
        self.is_default = bool(self.is_default)
        self.enabled = bool(self.enabled)
        self.allow_writes = bool(self.allow_writes)
        if self.health not in VALID_HEALTH_STATES:
            self.health = "active"
        now = utc_now_iso()
        if not self.created_at:
            self.created_at = now
        if not self.updated_at:
            self.updated_at = now

    def display_label(self) -> str:
        """Human-readable '<name> (@<username>)' label for approvals and previews."""
        if self.username:
            return f"{self.name} (@{self.username})"
        return self.name

    def to_storage_dict(self) -> dict[str, Any]:
        """Serialize metadata for github_accounts.json (zero secrets)."""
        return {
            "id": self.id,
            "name": self.name,
            "username": self.username,
            "display_name": self.display_name,
            "token_type": self.token_type,
            "scopes": list(self.scopes or []),
            "is_default": self.is_default,
            "enabled": self.enabled,
            "allow_writes": self.allow_writes,
            "health": self.health,
            "last_error": self.last_error,
            "last_checked_at": self.last_checked_at,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    def to_public_dict(self) -> dict[str, Any]:
        """Serialize non-secret account status for daemon HTTP responses."""
        return self.to_storage_dict()

    def to_mcp_list_dict(self) -> dict[str, Any]:
        """Serialize Tier 0 list_accounts() item without token or internal error blobs."""
        return {
            "id": self.id,
            "name": self.name,
            "username": self.username,
            "is_default": self.is_default,
            "allow_writes": self.allow_writes,
            "token_type": self.token_type,
            "scopes": list(self.scopes or []),
            "health": self.health,
        }


def _normalize_defaults(
    accounts: list[GitHubAccountRecord],
) -> list[GitHubAccountRecord]:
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


def load_accounts(credentials_dir: Path) -> list[GitHubAccountRecord]:
    """Load and normalize GitHubAccountRecord entries from github_accounts.json."""
    reg_path = accounts_registry_path(credentials_dir)
    if not reg_path.is_file():
        return []
    try:
        raw = json.loads(reg_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise GitHubAccountError("Failed to read github_accounts.json.") from exc
    if not isinstance(raw, Mapping):
        raise GitHubAccountError("Invalid github_accounts.json format.")
    raw_list = raw.get("accounts")
    if raw_list is None:
        return []
    if not isinstance(raw_list, list):
        raise GitHubAccountError("github_accounts.json 'accounts' must be a list.")

    records: list[GitHubAccountRecord] = []
    seen_ids: set[str] = set()
    for item in raw_list:
        if not isinstance(item, Mapping):
            continue
        rec = GitHubAccountRecord(
            id=str(item.get("id") or ""),
            name=str(item.get("name") or item.get("id") or "GitHub"),
            username=str(item.get("username") or ""),
            display_name=(
                str(item["display_name"])
                if item.get("display_name") is not None
                else None
            ),
            token_type=str(item.get("token_type") or "unknown"),  # type: ignore[arg-type]
            scopes=parse_scopes_header(item.get("scopes")),
            is_default=bool(item.get("is_default", False)),
            enabled=bool(item.get("enabled", True)),
            allow_writes=bool(item.get("allow_writes", False)),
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
    accounts: Sequence[GitHubAccountRecord],
) -> list[GitHubAccountRecord]:
    """Normalize defaults and atomically write github_accounts.json with 0600 perms."""
    normalized = _normalize_defaults(list(accounts))
    payload = {
        "version": 1,
        "accounts": [acct.to_storage_dict() for acct in normalized],
    }
    atomic_write_json_0600(accounts_registry_path(credentials_dir), payload)
    return normalized


def has_enabled_accounts(credentials_dir: Path) -> bool:
    """Return True if github_accounts.json exists and has at least one enabled account."""
    try:
        return any(acct.enabled for acct in load_accounts(credentials_dir))
    except GitHubAccountError:
        return False


def get_account(credentials_dir: Path, account_id: str) -> GitHubAccountRecord | None:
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
    username: str,
    display_name: str | None = None,
    token_type: TokenType = "unknown",
    scopes: Sequence[str] = (),
    allow_writes: bool | None = None,
    enabled: bool = True,
    is_default: bool | None = None,
    health: HealthState = "active",
    last_error: str | None = None,
    last_checked_at: str | None = None,
) -> GitHubAccountRecord:
    """Create or update a GitHub account entry in github_accounts.json."""
    clean_id = validate_account_id(account_id)
    clean_name = validate_account_name(name)
    clean_username = str(username or "").strip().lstrip("@")
    now = utc_now_iso()

    accounts = load_accounts(credentials_dir)
    existing_idx: int | None = None
    for idx, acct in enumerate(accounts):
        if acct.id == clean_id:
            existing_idx = idx
            break

    if existing_idx is not None:
        existing = accounts[existing_idx]
        updated = GitHubAccountRecord(
            id=clean_id,
            name=clean_name,
            username=clean_username or existing.username,
            display_name=(
                display_name if display_name is not None else existing.display_name
            ),
            token_type=token_type if token_type != "unknown" else existing.token_type,
            scopes=parse_scopes_header(scopes),
            is_default=existing.is_default if is_default is None else bool(is_default),
            enabled=bool(enabled),
            allow_writes=existing.allow_writes
            if allow_writes is None
            else bool(allow_writes),
            health=health,
            last_error=last_error,
            last_checked_at=last_checked_at or now,
            created_at=existing.created_at,
            updated_at=now,
        )
        accounts[existing_idx] = updated
    else:
        has_enabled_default = any(a.enabled and a.is_default for a in accounts)
        updated = GitHubAccountRecord(
            id=clean_id,
            name=clean_name,
            username=clean_username,
            display_name=display_name,
            token_type=token_type,
            scopes=parse_scopes_header(scopes),
            is_default=(
                bool(is_default)
                if is_default is not None
                else (bool(enabled) and not has_enabled_default)
            ),
            enabled=bool(enabled),
            allow_writes=False if allow_writes is None else bool(allow_writes),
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
    username: str | None = None,
    display_name: str | None = None,
    clear_display_name: bool = False,
    token_type: TokenType | None = None,
    scopes: Sequence[str] | None = None,
    is_default: bool | None = None,
    enabled: bool | None = None,
    allow_writes: bool | None = None,
    health: HealthState | None = None,
    last_error: str | None = None,
    clear_last_error: bool = False,
    last_checked_at: str | None = None,
) -> GitHubAccountRecord:
    """Update editable fields for an existing GitHub account while preserving invariants."""
    clean_id = validate_account_id(account_id)
    accounts = load_accounts(credentials_dir)
    target: GitHubAccountRecord | None = None
    for acct in accounts:
        if acct.id == clean_id:
            target = acct
            break
    if target is None:
        raise GitHubAccountNotFoundError(f"GitHub account not found: {clean_id!r}")

    if name is not None:
        target.name = validate_account_name(name)
    if username is not None:
        target.username = str(username).strip().lstrip("@")
    if clear_display_name:
        target.display_name = None
    elif display_name is not None:
        cleaned_display = " ".join(str(display_name).split()).strip()
        target.display_name = cleaned_display[:120] if cleaned_display else None
    if token_type is not None:
        if token_type not in VALID_TOKEN_TYPES:
            raise GitHubAccountValidationError(f"Invalid token_type: {token_type!r}")
        target.token_type = token_type
    if scopes is not None:
        target.scopes = parse_scopes_header(scopes)
    if enabled is not None:
        target.enabled = bool(enabled)
        if not target.enabled:
            target.is_default = False
    if allow_writes is not None:
        target.allow_writes = bool(allow_writes)
    if health is not None:
        if health not in VALID_HEALTH_STATES:
            raise GitHubAccountValidationError(f"Invalid health status: {health!r}")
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
                raise GitHubAccountValidationError(
                    "Cannot set a paused GitHub account as default; resume it first."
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
) -> tuple[GitHubAccountRecord, list[GitHubAccountRecord]]:
    """Remove account from github_accounts.json and delete its token file."""
    clean_id = validate_account_id(account_id)
    accounts = load_accounts(credentials_dir)
    removed: GitHubAccountRecord | None = None
    remaining: list[GitHubAccountRecord] = []
    for acct in accounts:
        if acct.id == clean_id:
            removed = acct
        else:
            remaining.append(acct)
    if removed is None:
        raise GitHubAccountNotFoundError(f"GitHub account not found: {clean_id!r}")

    token_path_for_account(credentials_dir, clean_id).unlink(missing_ok=True)
    saved = save_accounts(credentials_dir, remaining)
    return removed, saved


def _match_account_by_selector(
    accounts: Sequence[GitHubAccountRecord],
    selector: str,
) -> GitHubAccountRecord | None:
    needle = selector.strip().lower()
    if not needle:
        return None
    needle_no_at = needle.lstrip("@")
    ordered = sorted(accounts, key=lambda a: (not a.enabled,))

    for acct in ordered:
        if acct.id.lower() == needle:
            return acct
    for acct in ordered:
        if acct.username and acct.username.lower() == needle_no_at:
            return acct
    for acct in ordered:
        if acct.name.lower() == needle:
            return acct
    for acct in ordered:
        if acct.display_label().lower() == needle:
            return acct
    return None


def resolve_account(
    credentials_dir: Path,
    *,
    account_selector: str = "",
    is_write: bool = False,
) -> GitHubAccountRecord:
    """Resolve a single GitHub account and enforce pause and read-only guards."""
    accounts = load_accounts(credentials_dir)
    if not accounts:
        raise GitHubAccountGuardError(
            "GitHub credentials are not configured. "
            "Connect an account in MCPs or run 'python3 scripts/setup_github_auth.py'."
        )

    sel = str(account_selector or "").strip()
    if sel.lower() == "all":
        if is_write:
            raise GitHubAccountGuardError(
                "Write actions cannot target account='all'; specify a single account."
            )
        raise GitHubAccountGuardError(
            "Single-item read actions cannot target account='all'; "
            "specify a single account or leave account empty for the default account."
        )

    if sel == "":
        enabled = [acct for acct in accounts if acct.enabled]
        if not enabled:
            raise GitHubAccountGuardError(
                "No enabled GitHub account is available (all accounts are paused)."
            )
        target = next((acct for acct in enabled if acct.is_default), enabled[0])
    else:
        target = _match_account_by_selector(accounts, sel)
        if target is None:
            raise GitHubAccountGuardError(f"GitHub account {sel!r} not found.")

    if not target.enabled:
        raise GitHubAccountGuardError(f"GitHub account '{target.name}' is paused.")

    if is_write and not target.allow_writes:
        raise GitHubAccountGuardError(
            f"GitHub account '{target.name}' is Read-Only (allow_writes is disabled)."
        )

    return target


def resolve_collection_accounts(
    credentials_dir: Path,
    *,
    account_selector: str = "",
) -> list[GitHubAccountRecord]:
    """Resolve one account or all enabled accounts (for collection reads)."""
    sel = str(account_selector or "").strip()
    if sel.lower() != "all":
        return [resolve_account(credentials_dir, account_selector=sel, is_write=False)]

    accounts = load_accounts(credentials_dir)
    if not accounts:
        raise GitHubAccountGuardError(
            "GitHub credentials are not configured. "
            "Connect an account in MCPs or run 'python3 scripts/setup_github_auth.py'."
        )
    enabled = [acct for acct in accounts if acct.enabled]
    if not enabled:
        raise GitHubAccountGuardError(
            "No enabled GitHub account is available (all accounts are paused)."
        )
    return enabled
