#!/usr/bin/env python3
"""Standalone auth setup helper for the opt-in @github MCP server."""

from __future__ import annotations

import argparse
import getpass
import os
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

import httpx

REPO_ROOT = Path(__file__).resolve().parents[1]
GITHUB_USER_API = "https://api.github.com/user"
GITHUB_API_VERSION = "2022-11-28"


def atomic_write_text_0600(path: Path, text: str) -> None:
    """Atomically write trimmed text with 0700 parent dir and 0600 file permissions."""
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    payload = text.strip() + "\n"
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
    http_client: httpx.Client | None = None,
) -> str:
    """Verify a GitHub token against GET /user and return the authenticated login."""
    cleaned = token.strip()
    if not cleaned:
        raise ValueError("GitHub token must not be empty.")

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

    login = str(payload.get("login") or "").strip() if isinstance(payload, dict) else ""
    if not login:
        raise RuntimeError(
            "GitHub API response did not include authenticated user login."
        )
    return login


def check_github_auth(credentials_dir: Path) -> int:
    """Read-only check of GitHub token configuration without creating files."""
    token_path = credentials_dir / "github_token"
    if not token_path.is_file():
        print(
            f"GitHub MCP is not configured (missing {token_path}).\n"
            "Configure with either:\n"
            "  python3 scripts/setup_github_auth.py --from-gh\n"
            "  python3 scripts/setup_github_auth.py",
            file=sys.stderr,
        )
        return 1

    try:
        token = token_path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        print(f"Failed to read {token_path}: {exc}", file=sys.stderr)
        return 1

    if not token:
        print(f"GitHub token file {token_path} is empty.", file=sys.stderr)
        return 1

    mode = stat.S_IMODE(token_path.stat().st_mode)
    if mode != 0o600:
        print(
            f"Warning: {token_path} has mode {oct(mode)}; expected 0o600.",
            file=sys.stderr,
        )
    print(f"GitHub token configured at: {token_path} (mode {oct(mode)})")
    return 0


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for opt-in @github MCP authentication setup."""
    parser = argparse.ArgumentParser(
        description="Configure 0600 GitHub token for the opt-in @github MCP server."
    )
    parser.add_argument(
        "--credentials-dir",
        type=Path,
        default=REPO_ROOT / "runtime" / "credentials",
        help="Directory holding github_token (default: runtime/credentials)",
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
        if args.from_gh:
            token = read_token_from_gh_cli()
        else:
            token = getpass.getpass(
                "Enter GitHub Personal Access Token (input hidden): "
            ).strip()
            if not token:
                print("GitHub token must not be empty.", file=sys.stderr)
                return 1

        login = verify_github_token(token)
        token_path = creds_dir / "github_token"
        atomic_write_text_0600(token_path, token)
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"GitHub auth setup failed: {exc}", file=sys.stderr)
        return 1

    print(f"Verified GitHub user @{login} and saved token (0600) to: {token_path}")
    print(
        "Next step: restart the daemon so @github auto-connects:\n"
        "  systemctl --user restart assistant-agent-daemon.service"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
