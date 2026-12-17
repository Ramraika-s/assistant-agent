#!/usr/bin/env python3
"""Standalone loopback OAuth2 PKCE setup helper for multi-account Google Workspace MCP."""

from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import html
import http.server
import json
import os
import secrets
import sys
import threading
import time
import webbrowser
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse

import httpx

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from mcp_servers.google_workspace.accounts import (
    DEFAULT_AUTH_URI,
    DEFAULT_TOKEN_URI,
    GOOGLE_SERVICES,
    GOOGLE_USERINFO_URL,
    atomic_write_json_0600,
    client_secret_path,
    derive_account_id,
    load_accounts,
    parse_granted_scopes,
    scopes_for_services,
    token_path_for_account,
    upsert_account,
    validate_account_id,
    validate_account_name,
)

GOOGLE_WORKSPACE_SCOPES: tuple[str, ...] = tuple(scopes_for_services())


def load_client_secret(secret_path: Path) -> tuple[str, str, str, str]:
    """Load (client_id, client_secret, auth_uri, token_uri) from Desktop OAuth JSON."""
    raw = json.loads(secret_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise TypeError("Client secret JSON must be an object.")
    if "installed" not in raw:
        if "web" in raw:
            raise ValueError(
                "Detected a 'web' OAuth client JSON. Create a 'Desktop app' OAuth client "
                "in Google Cloud Console and re-download google_client_secret.json."
            )
        raise ValueError(
            "Client secret JSON must contain an 'installed' Desktop app section."
        )
    section = raw.get("installed")
    if not isinstance(section, dict):
        raise TypeError("Client secret JSON 'installed' section must be an object.")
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


def parse_services_csv(raw_services: str) -> dict[str, bool]:
    """Parse comma-separated service list (gmail,calendar,drive) into boolean map."""
    selected = {
        part.strip().lower() for part in raw_services.split(",") if part.strip()
    }
    unknown = sorted(selected - set(GOOGLE_SERVICES))
    if unknown:
        raise ValueError(
            f"Unknown Google service(s): {', '.join(unknown)}. "
            f"Valid options: {', '.join(GOOGLE_SERVICES)}."
        )
    if not selected:
        raise ValueError(
            "At least one service (gmail, calendar, drive) must be enabled."
        )
    return {svc: (svc in selected) for svc in GOOGLE_SERVICES}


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
        "   python3 scripts/setup_google_oauth.py --id personal --name 'Personal Gmail'\n",
        file=sys.stderr,
    )


def run_loopback_oauth(
    *,
    credentials_dir: Path,
    account_id: str | None = None,
    name: str | None = None,
    services: dict[str, bool] | None = None,
    port: int = 0,
    timeout_seconds: int = 180,
    open_browser: bool = True,
) -> Path:
    """Run local 127.0.0.1 loopback OAuth2 PKCE flow and persist multi-account 0600 files."""
    secret_path = client_secret_path(credentials_dir)
    if not secret_path.is_file():
        _print_missing_secret_instructions(secret_path)
        raise FileNotFoundError(str(secret_path))

    credentials_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(credentials_dir, 0o700)

    clean_id = validate_account_id(account_id) if account_id else None
    clean_name = validate_account_name(name) if name else None
    svc_map = services or {svc: True for svc in GOOGLE_SERVICES}
    requested_scopes = scopes_for_services(svc_map)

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

            if not hmac.compare_digest(state, expected_state):
                body = "<h2>Authorization rejected (state mismatch).</h2>"
                encoded = body.encode("utf-8")
                self.send_response(400)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(encoded)))
                self.end_headers()
                self.wfile.write(encoded)
                return

            if error:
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
            "scope": " ".join(requested_scopes),
            "access_type": "offline",
            "prompt": "consent select_account",
            "include_granted_scopes": "true",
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

    email = ""
    info_resp = httpx.get(
        GOOGLE_USERINFO_URL,
        headers={"Authorization": f"Bearer {access_token}"},
        timeout=15.0,
    )
    if info_resp.status_code == 200:
        info_data = info_resp.json()
        if isinstance(info_data, dict):
            email = str(info_data.get("email") or "").strip().lower()

    existing_ids = {a.id for a in load_accounts(credentials_dir)}
    resolved_id = clean_id or derive_account_id(
        clean_name or (email.split("@")[0] if email else "personal"),
        existing_ids=existing_ids,
    )
    resolved_name = clean_name or (email if email else resolved_id)

    granted_scopes = parse_granted_scopes(
        token_payload.get("scope") or requested_scopes
    )
    expires_in = float(token_payload.get("expires_in") or 3600)
    stored = {
        "access_token": access_token,
        "refresh_token": str(token_payload.get("refresh_token") or "").strip(),
        "token_type": str(token_payload.get("token_type") or "Bearer"),
        "scope": " ".join(granted_scopes),
        "expires_at": time.time() + expires_in,
        "token_uri": token_uri,
        "client_id": client_id,
        "client_secret": client_secret,
    }
    token_path = token_path_for_account(credentials_dir, resolved_id)
    atomic_write_json_0600(token_path, stored)
    upsert_account(
        credentials_dir,
        account_id=resolved_id,
        name=resolved_name,
        email=email,
        services=svc_map,
        granted_scopes=granted_scopes,
        health="active",
        last_error=None,
    )
    return token_path


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for multi-account Google Workspace OAuth2 setup."""
    parser = argparse.ArgumentParser(
        description="Interactive loopback OAuth2 setup for multi-account @google MCP server."
    )
    parser.add_argument(
        "--credentials-dir",
        type=Path,
        default=REPO_ROOT / "runtime" / "credentials",
        help="Directory holding google_client_secret.json, google_accounts.json, and tokens",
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
        help="Human-readable account label (e.g. 'Personal Gmail')",
    )
    parser.add_argument(
        "--services",
        default="gmail,calendar,drive",
        help="Comma-separated enabled services (default: gmail,calendar,drive)",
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
        services_map = parse_services_csv(args.services)
        token_path = run_loopback_oauth(
            credentials_dir=args.credentials_dir.expanduser().resolve(strict=False),
            account_id=args.account_id,
            name=args.name,
            services=services_map,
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
        "Next step: restart the daemon if not already running to hot-connect @google:\n"
        "  systemctl --user restart assistant-agent-daemon.service"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
