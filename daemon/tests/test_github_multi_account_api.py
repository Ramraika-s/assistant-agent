"""Hermetic API, PAT, gh import, token swap, hot-sync, and orchestrator tests for GitHub."""

from __future__ import annotations

import json
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from mcp_servers.github_mcp.accounts import (  # noqa: E402
    atomic_write_text_0600,
    load_accounts,
    token_path_for_account,
    update_account,
    upsert_account,
)

from assistant_agent.agent import AgentOrchestrator  # noqa: E402
from assistant_agent.api import create_app  # noqa: E402
from assistant_agent.config import DaemonConfig, ModelProfile  # noqa: E402
from assistant_agent.llm import LLMResponse, LLMToolCall  # noqa: E402
from assistant_agent.mcp import MCPServerSpec, canonical_to_wire_name  # noqa: E402
from assistant_agent.mcp.github_auth import GitHubAccountManager  # noqa: E402
from assistant_agent.mcp.hub import ServerRuntimeStatus  # noqa: E402
from assistant_agent.memory.dlp import (  # noqa: E402
    clear_runtime_secrets,
    contains_runtime_secret,
    redact_secrets,
    sync_credentials_dir_secrets,
)
from assistant_agent.policy import PolicyEngine  # noqa: E402
from assistant_agent.security import hash_send_pin  # noqa: E402
from assistant_agent.storage import Database  # noqa: E402

TEST_TOKEN = "multi-github-api-test-token-999"
AUTH_HEADERS = {"Authorization": f"Bearer {TEST_TOKEN}"}

PAT_PERSONAL = "ghp_personalLivePat1234567890abcd"
PAT_ORG = "github_pat_11ORG_0123456789abcdefgh"
PAT_SWAPPED = "ghp_rotatedLivePat9876543210wxyz"
GH_CLI_TOKEN = "gho_cliImportedLiveToken12345678"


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


class _HotReloadGitHubHub:
    """In-memory MCPHub stub supporting live connect_spec/disconnect_server for github."""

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
        tool_count = 12 if spec.name == "github" else 1
        self._connected[spec.name] = tool_count
        st = ServerRuntimeStatus(
            name=spec.name,
            connected=True,
            tool_count=tool_count,
            tools=("list_accounts", "list_repos", "create_issue") if spec.name == "github" else (),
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
            "github.list_accounts": "List accounts",
            "github.list_repos": "List repos",
            "github.create_issue": "Create issue",
            "dev_ops.podman_sandbox_run": "Sandbox run",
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


def test_github_multi_account_pat_gh_import_swap_pause_test_and_delete(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    creds_dir = tmp_path / "runtime" / "credentials"
    cfg = DaemonConfig(
        db_path=tmp_path / "runtime" / "daemon.db",
        token_path=tmp_path / "runtime" / "daemon.token",
        custom_mcps_path=tmp_path / "runtime" / "custom_mcps.json",
        google_credentials_dir=creds_dir,
        github_credentials_dir=creds_dir,
    )
    hub = _HotReloadGitHubHub()

    personal_test_status = 200

    def github_http_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path != "/user":
            return httpx.Response(404)
        auth = request.headers.get("Authorization", "")
        if auth == f"Bearer {PAT_PERSONAL}":
            if personal_test_status != 200:
                return httpx.Response(personal_test_status, json={"message": "Bad credentials"})
            return httpx.Response(
                200,
                headers={"X-OAuth-Scopes": "repo, read:org"},
                json={"login": "alice", "name": "Alice Dev"},
            )
        if auth == f"Bearer {PAT_ORG}":
            return httpx.Response(
                200,
                json={"login": "kiit-bot", "name": "KIIT Bot"},
            )
        if auth == f"Bearer {PAT_SWAPPED}":
            return httpx.Response(
                200,
                headers={"X-OAuth-Scopes": "repo, workflow"},
                json={"login": "alice-new", "name": "Alice Rotated"},
            )
        if auth == f"Bearer {GH_CLI_TOKEN}":
            return httpx.Response(
                200,
                headers={"X-OAuth-Scopes": "repo, gist"},
                json={"login": "alice-gh", "name": "Alice GH"},
            )
        return httpx.Response(401, json={"message": "Bad credentials"})

    mock_async_client = httpx.AsyncClient(transport=httpx.MockTransport(github_http_handler))
    gh_mgr = GitHubAccountManager(
        credentials_dir=creds_dir,
        http_client_factory=lambda: mock_async_client,
    )
    monkeypatch.setattr("assistant_agent.api.app.gh_cli_available", lambda: True)

    app = create_app(
        config=cfg,
        repo_root=tmp_path,
        policy=PolicyEngine(home_dir=tmp_path, repo_root=tmp_path),
        llm_client=_DummyLLM(),  # type: ignore[arg-type]
        mcp_hub=hub,  # type: ignore[arg-type]
        github_auth_manager=gh_mgr,
        api_token=TEST_TOKEN,
    )

    with TestClient(app) as client:
        # 1) Initially unconfigured
        st0 = client.get("/mcps/github", headers=AUTH_HEADERS)
        assert st0.status_code == 200
        d0 = st0.json()
        assert d0["connected"] is False
        assert d0["tool_count"] == 0
        assert d0["gh_cli_available"] is True
        assert d0["accounts"] == []

        # Invalid PAT fails closed (401/422) without creating files or leaking token
        bad_pat = "ghp_invalidToken1234567890abcdef"
        r_bad = client.post(
            "/mcps/github/accounts",
            headers=AUTH_HEADERS,
            json={"id": "personal", "name": "Personal", "token": bad_pat},
        )
        assert r_bad.status_code == 401
        assert bad_pat not in r_bad.text
        assert not token_path_for_account(creds_dir, "personal").exists()

        r_ws = client.post(
            "/mcps/github/accounts",
            headers=AUTH_HEADERS,
            json={"id": "personal", "name": "Personal", "token": "   "},
        )
        assert r_ws.status_code == 422

        # Verify 502 on network error without leaking token
        def fail_handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError(f"boom Bearer {PAT_PERSONAL}", request=request)

        gh_mgr_fail = GitHubAccountManager(
            credentials_dir=creds_dir,
            http_client_factory=lambda: httpx.AsyncClient(
                transport=httpx.MockTransport(fail_handler)
            ),
        )
        old_factory = gh_mgr._http_client_factory
        gh_mgr._http_client_factory = gh_mgr_fail._http_client_factory
        r_502 = client.post(
            "/mcps/github/accounts",
            headers=AUTH_HEADERS,
            json={"id": "neterr", "name": "NetErr", "token": PAT_PERSONAL},
        )
        gh_mgr._http_client_factory = old_factory
        assert r_502.status_code == 502
        assert PAT_PERSONAL not in r_502.text

        # 2) Connect 1st account via PAT -> 201, 0600 file, Read-Only, auto-default, hot-connects
        r1 = client.post(
            "/mcps/github/accounts",
            headers=AUTH_HEADERS,
            json={"id": "personal", "name": "Personal GitHub", "token": PAT_PERSONAL},
        )
        assert r1.status_code == 201
        a1 = r1.json()
        assert a1["id"] == "personal"
        assert a1["name"] == "Personal GitHub"
        assert a1["username"] == "alice"
        assert a1["display_name"] == "Alice Dev"
        assert a1["token_type"] == "pat_classic"
        assert a1["scopes"] == ["repo", "read:org"]
        assert a1["is_default"] is True
        assert a1["enabled"] is True
        assert a1["allow_writes"] is False
        assert a1["health"] == "active"
        assert PAT_PERSONAL not in json.dumps(a1)

        tok1 = token_path_for_account(creds_dir, "personal")
        assert tok1.is_file()
        assert stat.S_IMODE(creds_dir.stat().st_mode) == 0o700
        assert stat.S_IMODE(tok1.stat().st_mode) == 0o600
        assert contains_runtime_secret(PAT_PERSONAL) is True

        # @github is now hot-connected in /health, /connectors, and /mcps/custom!
        assert "github" in client.get("/health").json()["mcp_servers"]
        connectors = client.get("/connectors", headers=AUTH_HEADERS).json()["connectors"]
        assert any(c["id"] == "github" and c["mention"] == "@github" for c in connectors)
        ext = {
            item["id"]: item
            for item in client.get("/mcps/custom", headers=AUTH_HEADERS).json()["builtin_external"]
        }
        assert ext["github"]["configured"] is True
        assert ext["github"]["connected"] is True
        assert ext["github"]["account_count"] == 1
        assert ext["github"]["credentials_path"] == "runtime/credentials/github_accounts.json"

        # Duplicate account id returns 409 Conflict
        dup = client.post(
            "/mcps/github/accounts",
            headers=AUTH_HEADERS,
            json={"id": "personal", "name": "Dup", "token": PAT_ORG},
        )
        assert dup.status_code == 409

        # 3) Connect 2nd account via PAT (auto-derived id, fine-grained PAT)
        r2 = client.post(
            "/mcps/github/accounts",
            headers=AUTH_HEADERS,
            json={"name": "KIIT Org", "token": PAT_ORG},
        )
        assert r2.status_code == 201
        a2 = r2.json()
        assert a2["id"] == "kiit_org"
        assert a2["token_type"] == "pat_fine_grained"
        assert a2["scopes"] == []
        assert a2["is_default"] is False
        assert a2["allow_writes"] is False

        # 4) Connect 3rd account via mocked `gh` CLI import
        def fake_gh_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
            assert cmd == ["gh", "auth", "token"]
            assert kwargs.get("shell") is not True
            assert kwargs.get("timeout") == 5
            return subprocess.CompletedProcess(cmd, 0, stdout=f"{GH_CLI_TOKEN}\n", stderr="")

        monkeypatch.setattr(subprocess, "run", fake_gh_run)
        r3 = client.post(
            "/mcps/github/accounts/import-gh",
            headers=AUTH_HEADERS,
            json={"id": "gh_local", "name": "Local GH CLI"},
        )
        assert r3.status_code == 201
        a3 = r3.json()
        assert a3["id"] == "gh_local"
        assert a3["username"] == "alice-gh"
        assert a3["token_type"] == "gh_cli"
        assert a3["scopes"] == ["repo", "gist"]
        assert a3["allow_writes"] is False
        assert contains_runtime_secret(GH_CLI_TOKEN) is True

        # 5) Test connection -> active vs needs_reauth
        t_ok = client.post("/mcps/github/accounts/personal/test", headers=AUTH_HEADERS)
        assert t_ok.status_code == 200
        assert t_ok.json()["ok"] is True
        assert t_ok.json()["account"]["health"] == "active"

        personal_test_status = 401
        t_fail = client.post("/mcps/github/accounts/personal/test", headers=AUTH_HEADERS)
        assert t_fail.status_code == 200
        assert t_fail.json()["ok"] is False
        assert t_fail.json()["account"]["health"] == "needs_reauth"
        personal_test_status = 200

        # 6) PATCH inline edit: rename, allow_writes, pause default promotes next enabled
        p1 = client.patch(
            "/mcps/github/accounts/personal",
            headers=AUTH_HEADERS,
            json={"name": "Personal Renamed", "allow_writes": True},
        )
        assert p1.status_code == 200
        assert p1.json()["name"] == "Personal Renamed"
        assert p1.json()["allow_writes"] is True

        # Swap token on personal -> preserves settings while updating username & DLP
        swapped = client.post(
            "/mcps/github/accounts/personal/token",
            headers=AUTH_HEADERS,
            json={"token": PAT_SWAPPED},
        )
        assert swapped.status_code == 200
        sw_data = swapped.json()
        assert sw_data["username"] == "alice-new"
        assert sw_data["display_name"] == "Alice Rotated"
        assert sw_data["scopes"] == ["repo", "workflow"]
        assert sw_data["name"] == "Personal Renamed"
        assert sw_data["allow_writes"] is True
        assert sw_data["is_default"] is True
        assert sw_data["health"] == "active"
        assert contains_runtime_secret(PAT_PERSONAL) is False
        assert contains_runtime_secret(PAT_SWAPPED) is True

        # Swap token via from_gh=True on kiit_org -> updates to gh_cli while preserving settings
        swapped_gh = client.post(
            "/mcps/github/accounts/kiit_org/token",
            headers=AUTH_HEADERS,
            json={"from_gh": True},
        )
        assert swapped_gh.status_code == 200
        assert swapped_gh.json()["token_type"] == "gh_cli"
        assert swapped_gh.json()["username"] == "alice-gh"

        # Pause personal -> kiit_org promoted to default
        paused = client.patch(
            "/mcps/github/accounts/personal",
            headers=AUTH_HEADERS,
            json={"enabled": False},
        ).json()
        assert paused["enabled"] is False
        assert paused["is_default"] is False

        # Setting paused account as default fails closed with 422
        assert (
            client.patch(
                "/mcps/github/accounts/personal",
                headers=AUTH_HEADERS,
                json={"is_default": True},
            ).status_code
            == 422
        )

        # Pause remaining 2 accounts -> @github disconnects live!
        client.patch(
            "/mcps/github/accounts/kiit_org", headers=AUTH_HEADERS, json={"enabled": False}
        )
        client.patch(
            "/mcps/github/accounts/gh_local", headers=AUTH_HEADERS, json={"enabled": False}
        )
        assert "github" not in client.get("/health").json()["mcp_servers"]
        assert client.get("/mcps/github", headers=AUTH_HEADERS).json()["connected"] is False

        # Resume personal -> @github hot-connects live again!
        resumed = client.patch(
            "/mcps/github/accounts/personal",
            headers=AUTH_HEADERS,
            json={"enabled": True},
        ).json()
        assert resumed["enabled"] is True
        assert resumed["is_default"] is True
        assert "github" in client.get("/health").json()["mcp_servers"]

        # 7) Delete accounts -> removes token, unregisters DLP, disconnects when 0 enabled remain
        del_p = client.delete("/mcps/github/accounts/personal", headers=AUTH_HEADERS)
        assert del_p.status_code == 200
        assert del_p.json()["deleted"] is True
        assert not tok1.exists()
        assert contains_runtime_secret(PAT_SWAPPED) is False

        # Only paused accounts remain -> @github disconnects live!
        assert del_p.json()["connected"] is False
        assert "github" not in client.get("/health").json()["mcp_servers"]

        client.delete("/mcps/github/accounts/kiit_org", headers=AUTH_HEADERS)
        client.delete("/mcps/github/accounts/gh_local", headers=AUTH_HEADERS)
        assert load_accounts(creds_dir) == []

        # Audit log never leaked any tokens
        audits = client.get("/audit", headers=AUTH_HEADERS).json()
        serialized_audits = json.dumps(audits)
        for secret in (bad_pat, PAT_PERSONAL, PAT_ORG, PAT_SWAPPED, GH_CLI_TOKEN):
            assert secret not in serialized_audits


@pytest.mark.anyio
async def test_orchestrator_github_guards_account_binding_and_tier4_dlp(
    tmp_path: Path,
) -> None:
    creds_dir = tmp_path / "runtime" / "credentials"
    secret_tok = "ghp_liveOrchestratorSecret987654321"
    atomic_write_text_0600(token_path_for_account(creds_dir, "personal"), secret_tok)
    upsert_account(
        creds_dir,
        account_id="personal",
        name="Personal GitHub",
        username="octocat",
        token_type="pat_classic",
        scopes=["repo"],
        allow_writes=False,
    )
    atomic_write_text_0600(
        token_path_for_account(creds_dir, "paused_acct"),
        "ghp_pausedOrchestratorSecret123456",
    )
    upsert_account(
        creds_dir,
        account_id="paused_acct",
        name="Paused Org",
        username="octo-paused",
        token_type="pat_classic",
        enabled=False,
        allow_writes=True,
    )

    sync_credentials_dir_secrets(creds_dir)
    assert contains_runtime_secret(secret_tok) is True
    assert secret_tok not in redact_secrets(f"leaked={secret_tok}")

    cfg = DaemonConfig(
        db_path=tmp_path / "runtime" / "orch.db",
        github_credentials_dir=creds_dir,
    )
    hub = _HotReloadGitHubHub()

    llm = _DummyLLM(
        [
            # 1) Prompt-injected shell command containing registered GitHub token -> Tier 4 DENY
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
            # 2) Read-Only account blocks create_issue BEFORE creating Tier 3 approval card
            LLMResponse(
                content="",
                reasoning_content=None,
                tool_calls=(
                    LLMToolCall(
                        id="call_ro",
                        name="github__create_issue",
                        arguments_raw='{"owner": "octocat", "repo": "demo", "title": "Bug"}',
                    ),
                ),
                model="primary",
                usage={},
            ),
            LLMResponse(
                content="Read-only.",
                reasoning_content=None,
                tool_calls=(),
                model="primary",
                usage={},
            ),
            # 3) account="all" on write blocks BEFORE creating Tier 3 approval card
            LLMResponse(
                content="",
                reasoning_content=None,
                tool_calls=(
                    LLMToolCall(
                        id="call_all",
                        name="github__create_issue",
                        arguments_raw=json.dumps(
                            {
                                "owner": "octocat",
                                "repo": "demo",
                                "title": "Bug",
                                "account": "all",
                            }
                        ),
                    ),
                ),
                model="primary",
                usage={},
            ),
            LLMResponse(
                content="Cannot target all.",
                reasoning_content=None,
                tool_calls=(),
                model="primary",
                usage={},
            ),
            # 4) Paused account blocks BEFORE creating Tier 3 approval card
            LLMResponse(
                content="",
                reasoning_content=None,
                tool_calls=(
                    LLMToolCall(
                        id="call_paused",
                        name="github__create_issue",
                        arguments_raw=json.dumps(
                            {
                                "owner": "octocat",
                                "repo": "demo",
                                "title": "Bug",
                                "account": "paused_acct",
                            }
                        ),
                    ),
                ),
                model="primary",
                usage={},
            ),
            LLMResponse(
                content="Paused.",
                reasoning_content=None,
                tool_calls=(),
                model="primary",
                usage={},
            ),
            # 5) Writable account creates Tier 3 approval with exact resolved account bound
            LLMResponse(
                content="",
                reasoning_content=None,
                tool_calls=(
                    LLMToolCall(
                        id="call_write",
                        name="github__create_issue",
                        arguments_raw=json.dumps(
                            {
                                "owner": "octocat",
                                "repo": "demo",
                                "title": "Bug",
                                "body": "Details",
                            }
                        ),
                    ),
                ),
                model="primary",
                usage={},
            ),
            LLMResponse(
                content="Created.",
                reasoning_content=None,
                tool_calls=(),
                model="primary",
                usage={},
            ),
            # 6) Writable account creates Tier 3 approval, then flipped read-only before resolve
            LLMResponse(
                content="",
                reasoning_content=None,
                tool_calls=(
                    LLMToolCall(
                        id="call_write_2",
                        name="github__create_issue",
                        arguments_raw=json.dumps(
                            {
                                "owner": "octocat",
                                "repo": "demo",
                                "title": "Bug 2",
                                "body": "Details 2",
                            }
                        ),
                    ),
                ),
                model="primary",
                usage={},
            ),
        ]
    )

    with Database(cfg.db_path) as db:
        db.set_external_send_enabled(True)
        pin = "test-pin-1234"
        db.set_send_pin_hash(hash_send_pin(pin))
        session = db.create_session("GitHub Guards Test")
        orch = AgentOrchestrator(
            config=cfg,
            db=db,
            policy=PolicyEngine(home_dir=tmp_path, repo_root=tmp_path),
            llm_client=llm,  # type: ignore[arg-type]
            mcp_hub=hub,  # type: ignore[arg-type]
        )

        # 1) Tier 4 credential exfiltration blocked
        t1 = await orch.run_turn(session.id, "run shell")
        assert t1.status == "completed"
        assert t1.pending_approvals == ()
        assert t1.tool_events[0].policy_tier == "tier_4_forbidden"
        assert t1.tool_events[0].decision == "deny"
        assert secret_tok not in json.dumps(
            [a.arguments_json for a in db.list_audit_events(limit=50)]
        )

        # 2) Read-Only account blocks create_issue before approval card creation
        t2 = await orch.run_turn(session.id, "create issue ro")
        assert t2.status == "completed"
        assert t2.pending_approvals == ()
        assert "Read-Only" in (t2.tool_events[0].error_text or "")

        # 3) account="all" blocked before approval card creation
        t3 = await orch.run_turn(session.id, "create issue all")
        assert t3.status == "completed"
        assert t3.pending_approvals == ()
        assert "account='all'" in (t3.tool_events[0].error_text or "")

        # 4) Paused account blocked before approval card creation
        t4 = await orch.run_turn(session.id, "create issue paused")
        assert t4.status == "completed"
        assert t4.pending_approvals == ()
        assert "is paused" in (t4.tool_events[0].error_text or "")

        # 5) Flip allow_writes=True -> Tier 3 approval binds exact resolved account
        update_account(creds_dir, "personal", allow_writes=True)
        t5 = await orch.run_turn(session.id, "create issue ok")
        assert t5.status == "awaiting_approval"
        ap = t5.pending_approvals[0]
        preview = json.loads(ap.payload_preview_json or "{}")
        assert preview["summary_fields"]["account"] == "Personal GitHub (@octocat)"
        assert json.loads(ap.arguments_json)["account"] == "Personal GitHub (@octocat)"

        resolved = await orch.resolve_approval(
            ap.id,
            "approved",
            send_pin=pin,
            expected_payload_sha256=ap.payload_sha256,
        )
        assert resolved.approval.status.value == "approved"
        assert hub.calls[0][1]["account"] == "Personal GitHub (@octocat)"

        # 6) Flipping allow_writes=False while approval is pending still blocks resolve_approval
        t6 = await orch.run_turn(session.id, "create issue then revoke")
        assert t6.status == "awaiting_approval"
        ap2 = t6.pending_approvals[0]
        update_account(creds_dir, "personal", allow_writes=False)
        with pytest.raises(ValueError, match="Read-Only"):
            await orch.resolve_approval(
                ap2.id,
                "approved",
                send_pin=pin,
                expected_payload_sha256=ap2.payload_sha256,
            )
