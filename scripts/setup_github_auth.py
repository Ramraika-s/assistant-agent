#!/usr/bin/env python3
"""Standalone multi-account auth setup helper for the opt-in @github MCP server."""

from __future__ import annotations

import argparse
import getpass
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

import httpx

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from mcp_servers.github_mcp.accounts import (
    GITHUB_API_BASE,
    GITHUB_API_VERSION,
    GitHubAccountError,
    accounts_registry_path,
    atomic_write_text_0600,
    derive_account_id,
    infer_token_type,
    load_accounts,
    parse_scopes_header,
    token_path_for_account,
    upsert_account,
    validate_account_id,
    validate_account_name,
)

GITHUB_USER_API = f"{GITHUB_API_BASE}/user"


def read_token_from_gh_cli() -> str:
    """Read an existing GitHub token from 'gh auth token' without invoking a shell."""
    try:
        proc = subprocess.run(
            ["gh", "auth", "token"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except FileNotFoundError as exc:
        raise RuntimeError("GitHub CLI ('gh') is not installed.") from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("Timed out running 'gh auth token'.") from exc
    except OSError as exc:
        raise RuntimeError(f"Failed to execute 'gh auth token': {exc}") from exc

    token = (proc.stdout or "").strip()
    if proc.returncode != 0 or not token:
        raise RuntimeError(
            "No active token returned by 'gh auth token'. Run 'gh auth login' first."
        )
    return token


def verify_github_token(
    token: str,
    *,
    source: str | None = None,
    http_client: httpx.Client | None = None,
) -> dict[str, Any]:
    """Verify a GitHub token against GET /user and return non-secret account metadata."""
    cleaned = token.strip()
    if not cleaned:
        raise ValueError("GitHub token must not be empty.")
    if any(ch.isspace() or ch == "\x00" for ch in cleaned):
        raise ValueError("GitHub token must not contain whitespace or null bytes.")

    headers = {
        "Authorization": f"Bearer {cleaned}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": GITHUB_API_VERSION,
        "User-Agent": "assistant-agent-github-setup/1.0",
    }
    owns_client = http_client is None
    client = http_client if http_client is not None else httpx.Client(timeout=15.0)
    try:
        resp = client.get(GITHUB_USER_API, headers=headers)
    except httpx.HTTPError as exc:
        raise RuntimeError(
            f"Failed to contact GitHub API ({type(exc).__name__})."
        ) from exc
    finally:
        if owns_client:
            client.close()

    if resp.status_code != 200:
        raise RuntimeError(
            f"GitHub token verification failed with HTTP {resp.status_code}."
        )

    try:
        payload = resp.json()
    except ValueError as exc:
        raise RuntimeError(
            "GitHub API returned invalid JSON during verification."
        ) from exc

    if not isinstance(payload, dict):
        raise TypeError("GitHub API returned unexpected user response format.")

    login = str(payload.get("login") or "").strip().lstrip("@")
    if not login:
        raise RuntimeError(
            "GitHub API response did not include authenticated user login."
        )
    display_name = str(payload.get("name") or "").strip() or None
    scopes = parse_scopes_header(resp.headers.get("X-OAuth-Scopes"))
    return {
        "username": login,
        "display_name": display_name,
        "token_type": infer_token_type(cleaned, source=source),
        "scopes": scopes,
    }


def check_github_auth(credentials_dir: Path) -> int:
    """Read-only check of multi-account GitHub configuration without creating files."""
    reg_path = accounts_registry_path(credentials_dir)
    if not reg_path.is_file():
        print(
            f"GitHub MCP is not configured (missing {reg_path}).\n"
            "Configure with either:\n"
            "  python3 scripts/setup_github_auth.py --id personal --name 'Personal GitHub' --from-gh\n"
            "  python3 scripts/setup_github_auth.py --id personal --name 'Personal GitHub'",
            file=sys.stderr,
        )
        return 1

    try:
        accounts = load_accounts(credentials_dir)
    except GitHubAccountError as exc:
        print(f"Failed to load {reg_path}: {exc}", file=sys.stderr)
        return 1

    if not accounts:
        print(f"No GitHub accounts found in {reg_path}.", file=sys.stderr)
        return 1

    reg_mode = stat.S_IMODE(reg_path.stat().st_mode)
    if reg_mode != 0o600:
        print(
            f"Warning: {reg_path} has mode {oct(reg_mode)}; expected 0o600.",
            file=sys.stderr,
        )

    enabled_count = 0
    missing_tokens: list[str] = []
    for acct in accounts:
        tpath = token_path_for_account(credentials_dir, acct.id)
        if not tpath.is_file():
            missing_tokens.append(acct.id)
            continue
        try:
            tok = tpath.read_text(encoding="utf-8").strip()
        except OSError as exc:
            print(f"Failed to read {tpath}: {exc}", file=sys.stderr)
            return 1
        if not tok:
            missing_tokens.append(acct.id)
            continue
        tmode = stat.S_IMODE(tpath.stat().st_mode)
        if tmode != 0o600:
            print(
                f"Warning: {tpath} has mode {oct(tmode)}; expected 0o600.",
                file=sys.stderr,
            )
        if acct.enabled:
            enabled_count += 1
        flags = [
            "default" if acct.is_default else "secondary",
            "enabled" if acct.enabled else "paused",
            "writable" if acct.allow_writes else "read-only",
            acct.token_type,
        ]
        print(
            f"  - {acct.id}: {acct.display_label()} [{', '.join(flags)}] -> {tpath} ({oct(tmode)})"
        )

    if missing_tokens:
        print(
            f"Missing or empty token file(s) for account(s): {', '.join(missing_tokens)}",
            file=sys.stderr,
        )
        return 1
    if enabled_count == 0:
        print("All configured GitHub accounts are paused.", file=sys.stderr)
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for opt-in multi-account @github MCP authentication setup."""
    parser = argparse.ArgumentParser(
        description="Configure 0600 GitHub account token for the opt-in @github MCP server."
    )
    parser.add_argument(
        "--credentials-dir",
        type=Path,
        default=REPO_ROOT / "runtime" / "credentials",
        help="Directory holding github_accounts.json and github_token_<id> (default: runtime/credentials)",
    )
    parser.add_argument(
        "--id",
        dest="account_id",
        default=None,
        help="Immutable account slug (e.g. 'personal', 'work')",
    )
    parser.add_argument(
        "--name",
        default=None,
        help="Human-readable account label (e.g. 'Personal GitHub')",
    )
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument(
        "--from-gh",
        action="store_true",
        help="Import and verify token from 'gh auth token'",
    )
    mode_group.add_argument(
        "--check",
        action="store_true",
        help="Read-only status check (exits 1 if unconfigured without creating files)",
    )
    args = parser.parse_args(argv)
    creds_dir = args.credentials_dir.expanduser().resolve(strict=False)

    if args.check:
        return check_github_auth(creds_dir)

    try:
        clean_id = validate_account_id(args.account_id) if args.account_id else None
        clean_name = validate_account_name(args.name) if args.name else None

        if args.from_gh:
            token = read_token_from_gh_cli()
            source: str | None = "gh_cli"
        else:
            token = getpass.getpass(
                "Enter GitHub Personal Access Token (input hidden): "
            ).strip()
            if not token:
                print("GitHub token must not be empty.", file=sys.stderr)
                return 1
            source = None

        verified = verify_github_token(token, source=source)
        username = verified["username"]
        existing_accounts = load_accounts(creds_dir)
        existing_ids = {a.id for a in existing_accounts}
        resolved_id = clean_id or derive_account_id(
            clean_name or username or "github",
            existing_ids=existing_ids,
        )
        existing_rec = next((a for a in existing_accounts if a.id == resolved_id), None)
        resolved_name = (
            clean_name
            or (existing_rec.name if existing_rec is not None else "")
            or verified["display_name"]
            or username
        )

        token_path = token_path_for_account(creds_dir, resolved_id)
        atomic_write_text_0600(token_path, token)
        acct = upsert_account(
            creds_dir,
            account_id=resolved_id,
            name=resolved_name,
            username=username,
            display_name=verified["display_name"],
            token_type=verified["token_type"],
            scopes=verified["scopes"],
        )
    except (OSError, RuntimeError, TypeError, ValueError) as exc:
        print(f"GitHub auth setup failed: {exc}", file=sys.stderr)
        return 1

    print(
        f"Verified GitHub user @{acct.username} and saved account '{acct.id}' "
        f"(Read-Only={not acct.allow_writes}, 0600) to: {token_path}"
    )
    print(
        "Next step: restart the daemon if not already running to hot-connect @github:\n"
        "  systemctl --user restart assistant-agent-daemon.service"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
