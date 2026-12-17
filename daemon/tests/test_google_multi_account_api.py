"""Hermetic API, loopback PKCE OAuth, hot-sync, and orchestrator tests for multi-account Google."""

from __future__ import annotations

import json
import stat
import sys
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from mcp_servers.google_workspace.accounts import (  # noqa: E402
    DEFAULT_REVOKE_URI,
    DEFAULT_TOKEN_URI,
    GOOGLE_USERINFO_URL,
    load_accounts,
    token_path_for_account,
)

from assistant_agent.agent import AgentOrchestrator  # noqa: E402
from assistant_agent.api import create_app  # noqa: E402
from assistant_agent.config import DaemonConfig, ModelProfile  # noqa: E402
from assistant_agent.llm import LLMResponse, LLMToolCall  # noqa: E402
from assistant_agent.mcp import MCPServerSpec, canonical_to_wire_name  # noqa: E402
from assistant_agent.mcp.google_oauth import GoogleOAuthManager  # noqa: E402
from assistant_agent.mcp.hub import ServerRuntimeStatus  # noqa: E402
from assistant_agent.memory.dlp import (  # noqa: E402
    clear_runtime_secrets,
    contains_runtime_secret,
    redact_secrets,
)
from assistant_agent.policy import PolicyEngine  # noqa: E402
from assistant_agent.security import hash_send_pin  # noqa: E402
from assistant_agent.storage import Database  # noqa: E402

TEST_TOKEN = "multi-google-api-test-token-999"
AUTH_HEADERS = {"Authorization": f"Bearer {TEST_TOKEN}"}
CLIENT_ID = "123456789012-abc.apps.googleusercontent.com"
CLIENT_SECRET = "GOCSPX-superSecretDesktopKey987654"


class _DummyLLM:
    def __init__(self, responses: list[LLMResponse] | None = None) -> None:
        self._responses = list(responses or [])

    async def health_check(self) -> bool:
        return True

    async def chat_completion(
        self,
        profile: ModelProfile,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        max_tokens: int = 2048,
        reasoning_effort: str | None = None,
    ) -> LLMResponse:
        if not self._responses:
            return LLMResponse(
                content="Done.",
                reasoning_content=None,
                tool_calls=(),
                model=profile.model,
                usage={},
            )
        return self._responses.pop(0)


class _HotReloadStubHub:
    """In-memory MCPHub stub supporting live connect_spec/disconnect_server for google."""

    def __init__(self) -> None:
        self._connected: dict[str, int] = {"fedora_sys": 6}
        self._statuses: dict[str, ServerRuntimeStatus] = {}
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.connect_events: list[str] = []
        self.disconnect_events: list[str] = []

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None

    def list_connected_servers(self) -> dict[str, int]:
        return dict(self._connected)

    def get_server_runtime_status(self, server_name: str) -> ServerRuntimeStatus | None:
        return self._statuses.get(server_name)

    async def connect_spec(
        self,
        spec: MCPServerSpec,
        *,
        timeout_seconds: float = 15.0,
    ) -> ServerRuntimeStatus:
        self.connect_events.append(spec.name)
        tool_count = 12 if spec.name == "google" else 1
        self._connected[spec.name] = tool_count
        st = ServerRuntimeStatus(
            name=spec.name,
            connected=True,
            tool_count=tool_count,
            tools=("list_accounts", "gmail_list", "gmail_send") if spec.name == "google" else (),
        )
        self._statuses[spec.name] = st
        return st

    async def disconnect_server(
        self,
        server_name: str,
        *,
        clear_status: bool = False,
    ) -> None:
        self.disconnect_events.append(server_name)
        self._connected.pop(server_name, None)
        if clear_status:
            self._statuses.pop(server_name, None)

    def list_openai_tools(
        self,
        allowed_canonical_names: set[str] | None = None,
    ) -> list[dict[str, Any]]:
        tools = {
            "google.gmail_create_draft": "Create draft",
            "google.gmail_send": "Send email",
            "dev_ops.podman_sandbox_run": "Sandbox run",
            "web_search.web_search": "Web search",
        }
        return [
            {
                "type": "function",
                "function": {
                    "name": canonical_to_wire_name(name),
                    "description": desc,
                    "parameters": {"type": "object", "properties": {}},
                },
            }
            for name, desc in tools.items()
            if allowed_canonical_names is None or name in allowed_canonical_names
        ]

    async def call_tool(self, canonical_name: str, arguments: dict[str, Any]) -> str:
        self.calls.append((canonical_name, dict(arguments)))
        return json.dumps({"ok": True, "tool": canonical_name, "arguments": arguments})


@pytest.fixture(autouse=True)
def _reset_dlp_secrets() -> Any:
    clear_runtime_secrets()
    yield
    clear_runtime_secrets()


def _desktop_secret_payload() -> dict[str, Any]:
    return {
        "installed": {
            "client_id": CLIENT_ID,
            "client_secret": CLIENT_SECRET,
            "auth_uri": "https://accounts.google.com/o/oauth2/v2/auth",
            "token_uri": DEFAULT_TOKEN_URI,
            "redirect_uris": ["http://localhost"],
        }
    }


def test_client_secret_upload_validation_permissions_and_delete(tmp_path: Path) -> None:
    creds_dir = tmp_path / "runtime" / "credentials"
    cfg = DaemonConfig(
        db_path=tmp_path / "runtime" / "daemon.db",
        token_path=tmp_path / "runtime" / "daemon.token",
        custom_mcps_path=tmp_path / "runtime" / "custom_mcps.json",
        google_credentials_dir=creds_dir,
        github_credentials_dir=creds_dir,
    )
    hub = _HotReloadStubHub()
    app = create_app(
        config=cfg,
        repo_root=tmp_path,
        policy=PolicyEngine(home_dir=tmp_path, repo_root=tmp_path),
        llm_client=_DummyLLM(),  # type: ignore[arg-type]
        mcp_hub=hub,  # type: ignore[arg-type]
        api_token=TEST_TOKEN,
    )

    with TestClient(app) as client:
        # Initially unconfigured
        st0 = client.get("/mcps/google", headers=AUTH_HEADERS)
        assert st0.status_code == 200
        assert st0.json()["client_secret_configured"] is False
        assert st0.json()["connected"] is False
        assert st0.json()["accounts"] == []

        # Reject "web" client JSON with 422
        web_resp = client.post(
            "/mcps/google/client-secret",
            headers=AUTH_HEADERS,
            json={"web": {"client_id": "web-id", "client_secret": "web-secret"}},
        )
        assert web_resp.status_code == 422
        assert "Desktop app" in web_resp.json()["detail"]

        # Reject start_oauth before client_secret is uploaded
        no_sec = client.post(
            "/mcps/google/oauth/start",
            headers=AUTH_HEADERS,
            json={"name": "Personal"},
        )
        assert no_sec.status_code == 400

        # Upload valid Desktop JSON via multipart file upload
        raw_bytes = json.dumps(_desktop_secret_payload()).encode("utf-8")
        up_resp = client.post(
            "/mcps/google/client-secret",
            headers=AUTH_HEADERS,
            files={"file": ("google_client_secret.json", raw_bytes, "application/json")},
        )
        assert up_resp.status_code == 200
        up_data = up_resp.json()
        assert up_data["client_secret_configured"] is True
        assert up_data["client_id_hint"] is not None
        assert CLIENT_SECRET not in json.dumps(up_data)

        secret_file = creds_dir / "google_client_secret.json"
        assert secret_file.is_file()
        assert stat.S_IMODE(creds_dir.stat().st_mode) == 0o700
        assert stat.S_IMODE(secret_file.stat().st_mode) == 0o600
        assert contains_runtime_secret(CLIENT_SECRET) is True

        # Verify audit_log never exposes client_secret
        audits = client.get("/audit", headers=AUTH_HEADERS).json()
        assert CLIENT_SECRET not in json.dumps(audits)

        # Delete client secret removes file and unregisters secret from DLP
        del_resp = client.delete("/mcps/google/client-secret", headers=AUTH_HEADERS)
        assert del_resp.status_code == 200
        assert del_resp.json()["deleted"] is True
        assert not secret_file.exists()
        assert contains_runtime_secret(CLIENT_SECRET) is False


def test_full_loopback_pkce_oauth_multi_account_lifecycle_and_hot_sync(
    tmp_path: Path,
) -> None:
    creds_dir = tmp_path / "runtime" / "credentials"
    cfg = DaemonConfig(
        db_path=tmp_path / "runtime" / "daemon.db",
        token_path=tmp_path / "runtime" / "daemon.token",
        custom_mcps_path=tmp_path / "runtime" / "custom_mcps.json",
        google_credentials_dir=creds_dir,
        github_credentials_dir=creds_dir,
    )
    hub = _HotReloadStubHub()

    token_exchange_requests: list[dict[str, str]] = []
    revoke_requests: list[str] = []
    userinfo_status = 200
    next_account_idx = 0
    account_profiles = [
        ("personal@gmail.com", "ya29.access-personal-0001", "1//refresh-personal-0001"),
        ("alice@kiit.ac.in", "ya29.access-kiit-0002", "1//refresh-kiit-0002"),
        ("work@company.dev", "ya29.access-work-0003", "1//refresh-work-0003"),
    ]

    def google_http_handler(request: httpx.Request) -> httpx.Response:
        nonlocal next_account_idx
        url = str(request.url)
        if url == DEFAULT_TOKEN_URI:
            form = parse_qs(request.content.decode("utf-8"))
            flat = {k: v[0] for k, v in form.items()}
            token_exchange_requests.append(flat)
            if flat.get("grant_type") == "refresh_token":
                return httpx.Response(
                    200,
                    json={"access_token": "ya29.refreshed-test-token", "expires_in": 3600},
                )
            assert flat["client_secret"] == CLIENT_SECRET
            assert len(flat["code_verifier"]) >= 43
            assert flat["client_id"] == CLIENT_ID
            _, access_tok, refresh_tok = account_profiles[next_account_idx]
            next_account_idx += 1
            return httpx.Response(
                200,
                json={
                    "access_token": access_tok,
                    "refresh_token": refresh_tok,
                    "expires_in": 3600,
                    "token_type": "Bearer",
                    "scope": flat.get("scope", ""),
                },
            )
        if url == GOOGLE_USERINFO_URL:
            if userinfo_status != 200:
                return httpx.Response(userinfo_status, json={"error": {"message": "Unauthorized"}})
            auth = request.headers.get("Authorization", "")
            for email, access_tok, _ in account_profiles:
                if auth == f"Bearer {access_tok}":
                    return httpx.Response(200, json={"email": email})
            return httpx.Response(200, json={"email": "personal@gmail.com"})
        if url == DEFAULT_REVOKE_URI:
            form = parse_qs(request.content.decode("utf-8"))
            revoke_requests.append((form.get("token") or [""])[0])
            return httpx.Response(200, json={})
        return httpx.Response(404)

    mock_async_client = httpx.AsyncClient(transport=httpx.MockTransport(google_http_handler))
    oauth_mgr = GoogleOAuthManager(
        credentials_dir=creds_dir,
        http_client_factory=lambda: mock_async_client,
    )

    app = create_app(
        config=cfg,
        repo_root=tmp_path,
        policy=PolicyEngine(home_dir=tmp_path, repo_root=tmp_path),
        llm_client=_DummyLLM(),  # type: ignore[arg-type]
        mcp_hub=hub,  # type: ignore[arg-type]
        google_oauth_manager=oauth_mgr,
        api_token=TEST_TOKEN,
    )

    with TestClient(app) as client:
        # 1) Upload client_secret.json
        assert (
            client.post(
                "/mcps/google/client-secret",
                headers=AUTH_HEADERS,
                json={"client_secret_json": _desktop_secret_payload()},
            ).status_code
            == 200
        )

        # 2) Start OAuth for 1st account ("Personal Gmail")
        start1 = client.post(
            "/mcps/google/oauth/start",
            headers=AUTH_HEADERS,
            json={"account_id": "personal", "name": "Personal Gmail"},
        )
        assert start1.status_code == 200
        s1 = start1.json()
        assert s1["redirect_uri"].startswith("http://127.0.0.1:")
        parsed_auth = urlparse(s1["auth_url"])
        q = parse_qs(parsed_auth.query)
        assert q["code_challenge_method"] == ["S256"]
        assert q["access_type"] == ["offline"]
        state1 = q["state"][0]

        # Invalid state on callback is rejected with 400 without consuming session
        bad_cb = httpx.get(f"{s1['redirect_uri']}?code=authcode_1&state=wrong_state")
        assert bad_cb.status_code == 400
        assert (
            client.get(
                f"/mcps/google/oauth/status/{s1['session_id']}", headers=AUTH_HEADERS
            ).json()["status"]
            == "pending"
        )

        # Valid callback completes OAuth, saves 0600 files, registers DLP, and hot-connects @google
        ok_cb1 = httpx.get(f"{s1['redirect_uri']}?code=authcode_1&state={state1}")
        assert ok_cb1.status_code == 200
        assert "close this tab" in ok_cb1.text.lower()

        st1 = client.get(
            f"/mcps/google/oauth/status/{s1['session_id']}", headers=AUTH_HEADERS
        ).json()
        assert st1["status"] == "completed"
        assert st1["account"]["id"] == "personal"
        assert st1["account"]["email"] == "personal@gmail.com"
        assert st1["account"]["is_default"] is True
        assert st1["account"]["allow_writes"] is False
        assert st1["account"]["needs_reauth"] is False

        tok1 = token_path_for_account(creds_dir, "personal")
        assert tok1.is_file()
        assert stat.S_IMODE(tok1.stat().st_mode) == 0o600
        assert contains_runtime_secret("ya29.access-personal-0001") is True
        assert contains_runtime_secret("1//refresh-personal-0001") is True

        # @google is now hot-connected in /health, /connectors, and /mcps/custom!
        assert "google" in client.get("/health").json()["mcp_servers"]
        connectors = client.get("/connectors", headers=AUTH_HEADERS).json()["connectors"]
        assert any(c["id"] == "google" and c["mention"] == "@google" for c in connectors)
        ext = {
            item["id"]: item
            for item in client.get("/mcps/custom", headers=AUTH_HEADERS).json()["builtin_external"]
        }
        assert ext["google"]["configured"] is True
        assert ext["google"]["connected"] is True
        assert ext["google"]["account_count"] == 1

        # 3) Connect 2nd account (gmail only) and 3rd account
        s2 = client.post(
            "/mcps/google/oauth/start",
            headers=AUTH_HEADERS,
            json={
                "account_id": "kiit",
                "name": "KIIT Mail",
                "services": {"gmail": True, "calendar": False, "drive": False},
            },
        ).json()
        state2 = parse_qs(urlparse(s2["auth_url"]).query)["state"][0]
        assert httpx.get(f"{s2['redirect_uri']}?code=authcode_2&state={state2}").status_code == 200

        s3 = client.post(
            "/mcps/google/oauth/start",
            headers=AUTH_HEADERS,
            json={"name": "Work Account"},
        ).json()
        state3 = parse_qs(urlparse(s3["auth_url"]).query)["state"][0]
        assert httpx.get(f"{s3['redirect_uri']}?code=authcode_3&state={state3}").status_code == 200

        g_status = client.get("/mcps/google", headers=AUTH_HEADERS).json()
        assert len(g_status["accounts"]) == 3
        by_id = {a["id"]: a for a in g_status["accounts"]}
        assert by_id["personal"]["is_default"] is True
        assert by_id["kiit"]["is_default"] is False
        assert by_id["work_account"]["is_default"] is False
        assert all(a["allow_writes"] is False for a in g_status["accounts"])

        # 4) Toggle service on kiit (calendar=True) -> missing_services=['calendar']
        patch_svc = client.patch(
            "/mcps/google/accounts/kiit",
            headers=AUTH_HEADERS,
            json={"services": {"calendar": True}, "name": "KIIT University"},
        )
        assert patch_svc.status_code == 200
        kiit_data = patch_svc.json()
        assert kiit_data["name"] == "KIIT University"
        assert kiit_data["missing_services"] == ["calendar"]
        assert kiit_data["needs_reauth"] is True

        # Toggle calendar back off -> needs_reauth clears
        patch_svc_off = client.patch(
            "/mcps/google/accounts/kiit",
            headers=AUTH_HEADERS,
            json={"services": {"calendar": False}},
        ).json()
        assert patch_svc_off["missing_services"] == []
        assert patch_svc_off["needs_reauth"] is False

        # 5) Pause personal (the default) -> kiit promoted to default cleanly!
        paused = client.patch(
            "/mcps/google/accounts/personal",
            headers=AUTH_HEADERS,
            json={"enabled": False},
        ).json()
        assert paused["enabled"] is False
        assert paused["is_default"] is False

        # Setting paused account as default fails closed with 422
        assert (
            client.patch(
                "/mcps/google/accounts/personal",
                headers=AUTH_HEADERS,
                json={"is_default": True},
            ).status_code
            == 422
        )

        # Pause remaining 2 accounts -> @google disconnects live!
        client.patch("/mcps/google/accounts/kiit", headers=AUTH_HEADERS, json={"enabled": False})
        client.patch(
            "/mcps/google/accounts/work_account", headers=AUTH_HEADERS, json={"enabled": False}
        )
        assert "google" not in client.get("/health").json()["mcp_servers"]
        assert client.get("/mcps/google", headers=AUTH_HEADERS).json()["connected"] is False

        # Resume personal -> @google hot-connects live again!
        resumed = client.patch(
            "/mcps/google/accounts/personal",
            headers=AUTH_HEADERS,
            json={"enabled": True, "allow_writes": True},
        ).json()
        assert resumed["enabled"] is True
        assert resumed["is_default"] is True
        assert resumed["allow_writes"] is True
        assert "google" in client.get("/health").json()["mcp_servers"]

        # 6) Test connection endpoint updates health
        test_ok = client.post("/mcps/google/accounts/personal/test", headers=AUTH_HEADERS)
        assert test_ok.status_code == 200
        assert test_ok.json()["ok"] is True
        assert test_ok.json()["account"]["health"] == "active"

        userinfo_status = 401
        test_fail = client.post("/mcps/google/accounts/personal/test", headers=AUTH_HEADERS)
        assert test_fail.status_code == 200
        assert test_fail.json()["ok"] is False
        assert test_fail.json()["account"]["health"] == "needs_reauth"
        userinfo_status = 200

        # 7) Delete personal -> revokes token, deletes token file, unregisters DLP
        del_p = client.delete("/mcps/google/accounts/personal", headers=AUTH_HEADERS)
        assert del_p.status_code == 200
        assert del_p.json()["revoked"] is True
        assert "1//refresh-personal-0001" in revoke_requests
        assert not tok1.exists()
        assert contains_runtime_secret("ya29.access-personal-0001") is False
        assert contains_runtime_secret("1//refresh-personal-0001") is False

        # Resume kiit, delete work_account, delete kiit -> 0 accounts -> @google disconnects
        client.patch("/mcps/google/accounts/kiit", headers=AUTH_HEADERS, json={"enabled": True})
        assert "google" in client.get("/health").json()["mcp_servers"]
        client.delete("/mcps/google/accounts/work_account", headers=AUTH_HEADERS)
        del_k = client.delete("/mcps/google/accounts/kiit", headers=AUTH_HEADERS)
        assert del_k.status_code == 200
        assert del_k.json()["connected"] is False
        assert "google" not in client.get("/health").json()["mcp_servers"]
        assert load_accounts(creds_dir) == []

        # Audit log never leaked any tokens or secrets
        audits = client.get("/audit", headers=AUTH_HEADERS).json()
        serialized_audits = json.dumps(audits)
        for secret in (
            CLIENT_SECRET,
            "ya29.access-personal-0001",
            "1//refresh-personal-0001",
            "ya29.access-kiit-0002",
        ):
            assert secret not in serialized_audits


@pytest.mark.anyio
async def test_orchestrator_google_guards_account_binding_and_tier4_dlp(
    tmp_path: Path,
) -> None:
    creds_dir = tmp_path / "runtime" / "credentials"
    from mcp_servers.google_workspace.accounts import (
        atomic_write_json_0600,
        scopes_for_services,
        upsert_account,
    )

    secret_tok = "ya29.live-orchestrator-secret-987654"
    atomic_write_json_0600(
        token_path_for_account(creds_dir, "personal"),
        {"access_token": secret_tok, "refresh_token": "1//ref-987654"},
    )
    upsert_account(
        creds_dir,
        account_id="personal",
        name="Personal Gmail",
        email="alice@gmail.com",
        services={"gmail": True, "calendar": True, "drive": True},
        granted_scopes=scopes_for_services(),
        allow_writes=False,
    )

    from assistant_agent.memory.dlp import sync_credentials_dir_secrets

    sync_credentials_dir_secrets(creds_dir)
    assert contains_runtime_secret(secret_tok) is True
    assert secret_tok not in redact_secrets(f"leaked={secret_tok}")

    cfg = DaemonConfig(
        db_path=tmp_path / "runtime" / "orch.db",
        google_credentials_dir=creds_dir,
    )
    hub = _HotReloadStubHub()

    llm = _DummyLLM(
        [
            # 1) Prompt-injected shell command containing registered secret -> Tier 4 DENY
            LLMResponse(
                content="",
                reasoning_content=None,
                tool_calls=(
                    LLMToolCall(
                        id="call_t4",
                        name="dev_ops__podman_sandbox_run",
                        arguments_raw=json.dumps({"command": f"echo {secret_tok}"}),
                    ),
                ),
                model="primary",
                usage={},
            ),
            LLMResponse(
                content="Blocked.",
                reasoning_content=None,
                tool_calls=(),
                model="primary",
                usage={},
            ),
            # 2) Read-Only account blocks gmail_create_draft BEFORE creating approval card
            LLMResponse(
                content="",
                reasoning_content=None,
                tool_calls=(
                    LLMToolCall(
                        id="call_ro",
                        name="google__gmail_create_draft",
                        arguments_raw='{"to": "bob@example.com", "subject": "Hi", "body": "Test"}',
                    ),
                ),
                model="primary",
                usage={},
            ),
            LLMResponse(
                content="Account is read-only.",
                reasoning_content=None,
                tool_calls=(),
                model="primary",
                usage={},
            ),
            # 3) Writable account creates Tier 3 approval with exact resolved account
            LLMResponse(
                content="",
                reasoning_content=None,
                tool_calls=(
                    LLMToolCall(
                        id="call_send",
                        name="google__gmail_send",
                        arguments_raw='{"to": "bob@example.com", "subject": "Hi", "body": "Hello"}',
                    ),
                ),
                model="primary",
                usage={},
            ),
            LLMResponse(
                content="Sent.",
                reasoning_content=None,
                tool_calls=(),
                model="primary",
                usage={},
            ),
        ]
    )

    with Database(cfg.db_path) as db:
        db.set_external_send_enabled(True)
        pin = "test-pin-1234"
        db.set_send_pin_hash(hash_send_pin(pin))
        session = db.create_session("Google Guards Test")
        orch = AgentOrchestrator(
            config=cfg,
            db=db,
            policy=PolicyEngine(home_dir=tmp_path, repo_root=tmp_path),
            llm_client=llm,  # type: ignore[arg-type]
            mcp_hub=hub,  # type: ignore[arg-type]
        )

        # 1) Tier 4 credential exfiltration blocked without creating approval card
        t1 = await orch.run_turn(session.id, "run shell")
        assert t1.status == "completed"
        assert t1.pending_approvals == ()
        assert t1.tool_events[0].policy_tier == "tier_4_forbidden"
        assert t1.tool_events[0].decision == "deny"
        assert secret_tok not in json.dumps(
            [e.result_summary or e.error_text for e in t1.tool_events]
        )
        assert secret_tok not in json.dumps(
            [a.arguments_json for a in db.list_audit_events(limit=50)]
        )

        # 2) Read-Only account blocks gmail_create_draft before approval card creation
        t2 = await orch.run_turn(session.id, "create draft")
        assert t2.status == "completed"
        assert t2.pending_approvals == ()
        assert "Read-Only" in (t2.tool_events[0].error_text or "")

        # 3) Flip allow_writes=True -> Tier 3 approval binds exact resolved account
        from mcp_servers.google_workspace.accounts import update_account

        update_account(creds_dir, "personal", allow_writes=True)
        t3 = await orch.run_turn(session.id, "send email")
        assert t3.status == "awaiting_approval"
        ap = t3.pending_approvals[0]
        preview = json.loads(ap.payload_preview_json or "{}")
        assert preview["summary_fields"]["account"] == "Personal Gmail (alice@gmail.com)"

        resolved = await orch.resolve_approval(
            ap.id,
            "approved",
            send_pin=pin,
            expected_payload_sha256=ap.payload_sha256,
        )
        assert resolved.approval.status.value == "approved"
        assert hub.calls[0][1]["account"] == "Personal Gmail (alice@gmail.com)"
