#!/usr/bin/env python3
"""Standalone loopback OAuth2 PKCE setup helper for opt-in Google Workspace MCP."""

from __future__ import annotations

import argparse
import base64
import hashlib
import html
import http.server
import json
import os
import secrets
import sys
import tempfile
import threading
import time
import webbrowser
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse

import httpx

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_AUTH_URI = "https://accounts.google.com/o/oauth2/v2/auth"
DEFAULT_TOKEN_URI = "https://oauth2.googleapis.com/token"

GOOGLE_WORKSPACE_SCOPES: tuple[str, ...] = (
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.compose",
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/calendar",
    "https://www.googleapis.com/auth/drive",
)


def atomic_write_json_0600(path: Path, payload: dict[str, Any]) -> None:
    """Atomically write JSON with 0700 parent dir and 0600 file permissions."""
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    serialized = json.dumps(payload, indent=2, sort_keys=True) + "\n"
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


def load_client_secret(secret_path: Path) -> tuple[str, str, str, str]:
    """Load (client_id, client_secret, auth_uri, token_uri) from Google OAuth JSON."""
    raw = json.loads(secret_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise TypeError("Client secret JSON must be an object.")
    section = raw.get("installed") or raw.get("web") or raw
    if not isinstance(section, dict):
        raise TypeError("Client secret JSON missing 'installed' or 'web' section.")
    client_id = str(section.get("client_id") or "").strip()
    client_secret = str(section.get("client_secret") or "").strip()
    auth_uri = str(section.get("auth_uri") or DEFAULT_AUTH_URI).strip()
    token_uri = str(section.get("token_uri") or DEFAULT_TOKEN_URI).strip()
    if not client_id or not client_secret:
        raise ValueError(
            "Client secret JSON must include non-empty client_id and client_secret."
        )
    return client_id, client_secret, auth_uri, token_uri


def build_pkce_pair() -> tuple[str, str]:
    """Return (code_verifier, S256 code_challenge) for OAuth2 PKCE."""
    verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def _print_missing_secret_instructions(secret_path: Path) -> None:
    print(f"Missing Google OAuth client secret file: {secret_path}", file=sys.stderr)
    print(
        "\nSetup instructions:\n"
        "1. Open Google Cloud Console -> APIs & Services -> Library and enable:\n"
        "   - Gmail API\n"
        "   - Google Calendar API\n"
        "   - Google Drive API\n"
        "2. Configure OAuth Consent Screen (External -> Testing, add your email as a Test user).\n"
        "3. Create Credentials -> OAuth client ID -> Application type: Desktop app.\n"
        f"4. Download the JSON file and save it as:\n   {secret_path}\n"
        "5. Restrict its permissions (`chmod 600`) and re-run:\n"
        "   python3 scripts/setup_google_oauth.py\n",
        file=sys.stderr,
    )


def run_loopback_oauth(
    *,
    credentials_dir: Path,
    port: int = 0,
    timeout_seconds: int = 180,
    open_browser: bool = True,
) -> Path:
    """Run local 127.0.0.1 loopback OAuth2 PKCE flow and persist 0600 token JSON."""
    secret_path = credentials_dir / "google_client_secret.json"
    token_path = credentials_dir / "google_token.json"
    if not secret_path.is_file():
        _print_missing_secret_instructions(secret_path)
        raise FileNotFoundError(str(secret_path))

    credentials_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(credentials_dir, 0o700)

    client_id, client_secret, auth_uri, token_uri = load_client_secret(secret_path)
    code_verifier, code_challenge = build_pkce_pair()
    expected_state = secrets.token_urlsafe(32)

    result: dict[str, str] = {}
    done = threading.Event()

    class _CallbackHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            if parsed.path != "/callback":
                self.send_response(404)
                self.end_headers()
                return

            params = parse_qs(parsed.query)
            state = (params.get("state") or [""])[0]
            error = (params.get("error") or [""])[0]
            code = (params.get("code") or [""])[0]

            if state != expected_state:
                result["error"] = "OAuth state mismatch; authorization rejected."
                body = "<h2>Authorization rejected (state mismatch).</h2>"
                status = 400
            elif error:
                result["error"] = f"Google OAuth returned error: {error}"
                body = f"<h2>Authorization failed: {html.escape(error)}</h2>"
                status = 400
            elif not code:
                result["error"] = "Missing authorization code in callback."
                body = "<h2>Missing authorization code.</h2>"
                status = 400
            else:
                result["code"] = code
                body = (
                    "<h2>Google Workspace connected!</h2>"
                    "<p>You may close this tab and return to the terminal.</p>"
                )
                status = 200

            encoded = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)
            done.set()

        def log_message(self, format: str, *args: Any) -> None:
            return

    server = http.server.ThreadingHTTPServer(("127.0.0.1", port), _CallbackHandler)
    bound_port = server.server_address[1]
    redirect_uri = f"http://127.0.0.1:{bound_port}/callback"

    auth_params = urlencode(
        {
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": " ".join(GOOGLE_WORKSPACE_SCOPES),
            "access_type": "offline",
            "prompt": "consent",
            "state": expected_state,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
        }
    )
    consent_url = f"{auth_uri}?{auth_params}"

    serve_thread = threading.Thread(target=server.serve_forever, daemon=True)
    serve_thread.start()
    try:
        print(f"Listening for OAuth callback on {redirect_uri}")
        if open_browser:
            webbrowser.open(consent_url, new=1, autoraise=True)
        print(f"\nIf the browser did not open, visit:\n{consent_url}\n")

        if not done.wait(timeout=max(10, timeout_seconds)):
            raise TimeoutError(
                f"Timed out after {timeout_seconds}s waiting for OAuth callback."
            )
    finally:
        server.shutdown()
        server.server_close()

    if "error" in result:
        raise RuntimeError(result["error"])

    resp = httpx.post(
        token_uri,
        data={
            "client_id": client_id,
            "client_secret": client_secret,
            "code": result["code"],
            "code_verifier": code_verifier,
            "grant_type": "authorization_code",
            "redirect_uri": redirect_uri,
        },
        timeout=20.0,
    )
    if resp.status_code != 200:
        raise RuntimeError(f"Token exchange failed with HTTP {resp.status_code}.")

    token_payload = resp.json()
    access_token = str(token_payload.get("access_token") or "").strip()
    if not access_token:
        raise RuntimeError("Google token response did not include access_token.")

    expires_in = float(token_payload.get("expires_in") or 3600)
    stored = {
        "access_token": access_token,
        "refresh_token": str(token_payload.get("refresh_token") or "").strip(),
        "token_type": str(token_payload.get("token_type") or "Bearer"),
        "scope": str(token_payload.get("scope") or " ".join(GOOGLE_WORKSPACE_SCOPES)),
        "expires_at": time.time() + expires_in,
        "token_uri": token_uri,
        "client_id": client_id,
        "client_secret": client_secret,
    }
    atomic_write_json_0600(token_path, stored)
    return token_path


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for Google Workspace OAuth2 setup."""
    parser = argparse.ArgumentParser(
        description="Interactive loopback OAuth2 setup for @google MCP server."
    )
    parser.add_argument(
        "--credentials-dir",
        type=Path,
        default=REPO_ROOT / "runtime" / "credentials",
        help="Directory holding google_client_secret.json and google_token.json",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=0,
        help="Local 127.0.0.1 callback port (default: ephemeral free port)",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=180,
        help="Seconds to wait for OAuth browser callback",
    )
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help="Print consent URL without opening a browser window",
    )
    args = parser.parse_args(argv)

    try:
        token_path = run_loopback_oauth(
            credentials_dir=args.credentials_dir.expanduser().resolve(strict=False),
            port=args.port,
            timeout_seconds=args.timeout,
            open_browser=not args.no_browser,
        )
    except FileNotFoundError:
        return 1
    except (
        OSError,
        RuntimeError,
        TimeoutError,
        TypeError,
        ValueError,
        httpx.HTTPError,
    ) as exc:
        print(f"Google OAuth setup failed: {exc}", file=sys.stderr)
        return 1

    print(f"Saved Google OAuth token (0600) to: {token_path}")
    print(
        "Next step: restart the daemon so @google auto-connects:\n"
        "  systemctl --user restart assistant-agent-daemon.service"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
