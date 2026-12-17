"""Hermetic tests for CloudRouter rate limits, circuit breaker, failover, budgets & concurrency."""

from __future__ import annotations

import asyncio
import contextlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from assistant_agent.api import create_app
from assistant_agent.cloud import (
    CloudBudgetExceededError,
    CloudProviderRegistry,
    CloudRouter,
    CloudUnavailableError,
)
from assistant_agent.config import DaemonConfig, ModelProfile
from assistant_agent.llm import LLMResponse
from assistant_agent.mcp import canonical_to_wire_name
from assistant_agent.memory.dlp import clear_runtime_secrets
from assistant_agent.policy import PolicyEngine
from assistant_agent.security import hash_send_pin
from assistant_agent.storage import Database

TEST_API_TOKEN = "test-cloud-router-token"
AUTH_HEADERS = {"Authorization": f"Bearer {TEST_API_TOKEN}"}


@pytest.fixture(autouse=True)
def _clean_dlp() -> Any:
    clear_runtime_secrets()
    yield
    clear_runtime_secrets()


class _MutableClock:
    def __init__(self, start: float = 1000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.mark.anyio
async def test_rpm_toggle_on_and_off_and_rate_limited_failover(tmp_path: Path) -> None:
    db = Database(tmp_path / "router.db")
    reg = CloudProviderRegistry(tmp_path / "cloud.json")
    clock = _MutableClock()

    nim = reg.create_provider(
        preset="nvidia_nim",
        api_key="nvapi-nim-key-1234567890",
        rpm_limit_enabled=True,
        rpm_limit=1,
    )
    nim_m = reg.create_model(
        provider_id=nim.id,
        model_id="meta/llama-3.3-70b-instruct",
        display_name="NIM Llama",
        pool="free",
        priority=1,
    )
    groq = reg.create_provider(
        preset="groq",
        api_key="gsk_groq_key_1234567890",
        rpm_limit_enabled=False,
        rpm_limit=1,
    )
    groq_m = reg.create_model(
        provider_id=groq.id,
        model_id="llama-3.3-70b-versatile",
        display_name="Groq Llama",
        pool="free",
        priority=2,
    )

    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        calls.append(body["model"])
        return httpx.Response(
            200,
            json={
                "model": body["model"],
                "choices": [{"message": {"role": "assistant", "content": f"from:{body['model']}"}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            },
        )

    router = CloudRouter(
        registry=reg,
        db=db,
        transport=httpx.MockTransport(handler),
        clock=clock,
    )

    # First consult uses NIM (priority 1), consuming its 1 RPM slot
    r1 = await router.consult(task="Solve A")
    assert r1["model_slug"] == nim_m.id
    assert r1["content"] == "from:meta/llama-3.3-70b-instruct"

    # Second consult hits NIM 1 RPM limit -> rate_limited (not unusable) & fails over to Groq
    r2 = await router.consult(task="Solve B")
    assert r2["model_slug"] == groq_m.id
    nim_health = router.get_model_health(nim_m.id)
    assert nim_health.status == "rate_limited"
    assert nim_health.retry_after_seconds(clock()) is not None

    # Groq has rpm_limit_enabled=False, so third consult also succeeds on Groq despite rpm_limit=1
    r3 = await router.consult(task="Solve C")
    assert r3["model_slug"] == groq_m.id
    assert calls.count("llama-3.3-70b-versatile") == 2

    # Advance 61s -> NIM auto-recovers from rate_limited back to healthy
    clock.advance(61.0)
    assert router.get_model_health(nim_m.id).status == "healthy"
    r4 = await router.consult(task="Solve D")
    assert r4["model_slug"] == nim_m.id
    db.close()


@pytest.mark.anyio
async def test_5xx_retry_once_hard_error_unusable_and_reset(tmp_path: Path) -> None:
    db = Database(tmp_path / "breaker.db")
    reg = CloudProviderRegistry(tmp_path / "cloud.json")

    p1 = reg.create_provider(
        preset="nvidia_nim",
        api_key="nvapi-key-111111111111",
        rpm_limit_enabled=False,
    )
    m_flaky = reg.create_model(
        provider_id=p1.id,
        model_id="flaky-model",
        display_name="Flaky",
        pool="free",
        priority=1,
    )
    p2 = reg.create_provider(preset="groq", api_key="gsk-key-222222222222", rpm_limit_enabled=False)
    m_bad = reg.create_model(
        provider_id=p2.id,
        model_id="deprecated-model",
        display_name="Bad",
        pool="free",
        priority=2,
    )
    p3 = reg.create_provider(
        preset="gemini",
        api_key="AIza-key-333333333333333",
        rpm_limit_enabled=False,
    )
    m_good = reg.create_model(
        provider_id=p3.id,
        model_id="gemini-2.5-flash",
        display_name="Gemini Good",
        pool="free",
        priority=3,
    )

    # 1st call: 503->200 stays healthy; 2nd call: 502->502 marks unusable
    flaky_outcomes = [503, 200, 502, 502]
    bad_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal bad_calls
        body = json.loads(request.content.decode("utf-8"))
        mid = body["model"]
        if mid == "flaky-model":
            code = flaky_outcomes.pop(0)
            if code != 200:
                return httpx.Response(code, json={"error": f"upstream {code}"})
            return httpx.Response(
                200,
                json={
                    "model": mid,
                    "choices": [{"message": {"role": "assistant", "content": "recovered"}}],
                    "usage": {"prompt_tokens": 5, "completion_tokens": 5, "total_tokens": 10},
                },
            )
        if mid == "deprecated-model":
            bad_calls += 1
            return httpx.Response(404, json={"error": "model deprecated"})
        return httpx.Response(
            200,
            json={
                "model": mid,
                "choices": [{"message": {"role": "assistant", "content": "gemini ok"}}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 5, "total_tokens": 10},
            },
        )

    router = CloudRouter(
        registry=reg,
        db=db,
        transport=httpx.MockTransport(handler),
        enable_background_probes=False,
    )

    # 1st consult: flaky returns 503 then retries -> 200, stays healthy!
    r1 = await router.consult(task="Attempt 1")
    assert r1["model_slug"] == m_flaky.id
    assert router.get_model_health(m_flaky.id).status == "healthy"

    # 2nd consult: flaky 502x2 -> cooling_down; bad 404 (no retry) -> deprecated; Gemini succeeds
    r2 = await router.consult(task="Attempt 2")
    assert r2["model_slug"] == m_good.id
    assert bad_calls == 1
    assert router.get_model_health(m_flaky.id).status == "cooling_down"
    assert router.get_model_health(m_flaky.id).last_status_code == 502
    assert router.get_model_health(m_bad.id).status == "deprecated"
    assert router.get_model_health(m_bad.id).last_status_code == 404
    bad_rec = reg.get_model(m_bad.id)
    assert bad_rec.deprecated is True
    assert bad_rec.enabled is False
    assert m_bad.id not in [m.id for m in reg.list_models(enabled_only=True)]

    # Reset clears cooling_down (and deprecation) back to healthy
    reset_dict = router.reset_model_health(m_flaky.id)
    assert reset_dict["health_status"] == "healthy"
    assert reset_dict["last_error"] is None
    await router.aclose()
    db.close()


@pytest.mark.anyio
async def test_free_to_paid_spillover_and_budget_caps_fail_closed(tmp_path: Path) -> None:
    db = Database(tmp_path / "budgets.db")
    reg = CloudProviderRegistry(tmp_path / "cloud.json")

    free_p = reg.create_provider(preset="nvidia_nim", api_key="nvapi-free-1234567890")
    free_m = reg.create_model(
        provider_id=free_p.id,
        model_id="free-model",
        display_name="Free Model",
        pool="free",
        priority=1,
    )
    paid_p = reg.create_provider(preset="anthropic", api_key="sk-ant-paid-1234567890")
    paid_m = reg.create_model(
        provider_id=paid_p.id,
        model_id="claude-sonnet-4-6",
        display_name="Claude Sonnet",
        pool="paid",
        priority=1,
        input_cost_per_1m_usd=1000.0,  # high mock price to trigger $2.00 cap quickly
        output_cost_per_1m_usd=1000.0,
    )

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        if body["model"] == "free-model":
            return httpx.Response(429, headers={"Retry-After": "120"}, json={"error": "rate limit"})
        return httpx.Response(
            200,
            json={
                "id": "msg_paid",
                "type": "message",
                "role": "assistant",
                "model": paid_m.model_id,
                "content": [{"type": "text", "text": "Paid answer"}],
                # 2200 tokens * $1000/1M = $2.20
                "usage": {"input_tokens": 1200, "output_tokens": 1000},
            },
        )

    router = CloudRouter(registry=reg, db=db, transport=httpx.MockTransport(handler))

    # Free fails with 429 -> auto-spills over to Paid within default $2.00 / 200k budget
    res = await router.consult(task="Hard architecture question")
    assert res["model_slug"] == paid_m.id
    assert res["pool"] == "paid"
    assert res["estimated_cost_usd"] == pytest.approx(2.2, rel=1e-4)
    assert router.get_model_health(free_m.id).status == "rate_limited"

    # Next consult tries paid spillover again, sees $2.20 >= $2.00 cap -> fails closed!
    with pytest.raises(CloudBudgetExceededError, match="daily budget exceeded"):
        await router.consult(task="Should be blocked by USD cap")

    # Raise USD cap above $2.20, but test token cap (200,000) fail-closed
    reg.update_budgets(daily_usd_cap=50.0)
    db.record_cloud_usage(
        caller="chat",
        session_id=None,
        provider_id=paid_p.id,
        model_slug=paid_m.id,
        upstream_model_id=paid_m.model_id,
        pool="paid",
        prompt_tokens=150_000,
        completion_tokens=50_000,
        estimated_cost_usd=0.10,
    )
    with pytest.raises(CloudBudgetExceededError, match="daily budget exceeded"):
        await router.consult(task="Should be blocked by 200k token cap")
    db.close()


class _BlockingLocalLLM:
    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def health_check(self) -> bool:
        return True

    async def chat_completion(
        self,
        profile: ModelProfile,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        max_tokens: int | None = None,
        reasoning_effort: str | None = None,
    ) -> LLMResponse:
        self.started.set()
        await self.release.wait()
        return LLMResponse(
            content="Local done.",
            reasoning_content=None,
            tool_calls=(),
            model=profile.model,
            usage={"prompt_tokens": 5, "completion_tokens": 5, "total_tokens": 10},
        )


class _PolicyTestHub:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None

    def list_connected_servers(self) -> dict[str, int]:
        return {"dev_ops": 1, "google": 1}

    def list_openai_tools(
        self, allowed_canonical_names: set[str] | None = None
    ) -> list[dict[str, Any]]:
        all_tools = [
            {
                "type": "function",
                "function": {
                    "name": canonical_to_wire_name("dev_ops.git_commit"),
                    "description": "Commit repo changes.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "repo_path": {"type": "string"},
                            "message": {"type": "string"},
                        },
                        "required": ["repo_path", "message"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": canonical_to_wire_name("google.gmail_send"),
                    "description": "Send Gmail.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "to": {"type": "string"},
                            "subject": {"type": "string"},
                            "body": {"type": "string"},
                        },
                        "required": ["to", "subject", "body"],
                    },
                },
            },
        ]
        if allowed_canonical_names is None:
            return all_tools
        return [
            t
            for t in all_tools
            if t["function"]["name"].replace("__", ".") in allowed_canonical_names
        ]

    async def call_tool(self, canonical_name: str, arguments: dict[str, Any]) -> str:
        self.calls.append((canonical_name, dict(arguments)))
        return json.dumps({"ok": True, "dry_run": bool(arguments.get("dry_run"))})


@pytest.mark.anyio
async def test_cloud_chat_runs_concurrently_with_local_gpu_and_enforces_policy(
    tmp_path: Path,
) -> None:
    creds_dir = tmp_path / "runtime" / "credentials"
    creds_dir.mkdir(parents=True)
    # Seed a cloud provider in the isolated runtime/credentials vault
    vault_path = creds_dir / "cloud_providers.json"
    reg = CloudProviderRegistry(vault_path)
    prov = reg.create_provider(preset="nvidia_nim", api_key="nvapi-concurrent-1234567890")
    cloud_model = reg.create_model(
        provider_id=prov.id,
        model_id="qwen/qwen3-coder",
        display_name="Qwen Coder Cloud",
    )

    cloud_turn = 0

    def cloud_handler(request: httpx.Request) -> httpx.Response:
        nonlocal cloud_turn
        cloud_turn += 1
        if cloud_turn == 1:
            # Simple cloud chat reply while local_gpu is blocked
            return httpx.Response(
                200,
                json={
                    "model": cloud_model.model_id,
                    "choices": [
                        {"message": {"role": "assistant", "content": "Cloud concurrent ok"}}
                    ],
                    "usage": {"prompt_tokens": 12, "completion_tokens": 4, "total_tokens": 16},
                },
            )
        if cloud_turn == 2:
            # Cloud model requests Tier 1 dev_ops.git_commit -> MUST require approval
            return httpx.Response(
                200,
                json={
                    "model": cloud_model.model_id,
                    "choices": [
                        {
                            "message": {
                                "role": "assistant",
                                "content": "",
                                "tool_calls": [
                                    {
                                        "id": "tc_commit",
                                        "type": "function",
                                        "function": {
                                            "name": "dev_ops__git_commit",
                                            "arguments": json.dumps(
                                                {"repo_path": str(tmp_path), "message": "test"}
                                            ),
                                        },
                                    }
                                ],
                            }
                        }
                    ],
                    "usage": {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30},
                },
            )
        # Cloud model attempts Tier 3 google.gmail_send while kill-switch is OFF -> DENY
        return httpx.Response(
            200,
            json={
                "model": cloud_model.model_id,
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": "",
                            "tool_calls": [
                                {
                                    "id": "tc_send",
                                    "type": "function",
                                    "function": {
                                        "name": "google__gmail_send",
                                        "arguments": json.dumps(
                                            {
                                                "to": "bob@example.com",
                                                "subject": "Hi",
                                                "body": "Hello",
                                            }
                                        ),
                                    },
                                }
                            ],
                        }
                    }
                ],
                "usage": {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30},
            },
        )

    cfg = DaemonConfig(
        db_path=tmp_path / "runtime" / "daemon.db",
        token_path=tmp_path / "runtime" / "daemon.token",
        custom_mcps_path=tmp_path / "runtime" / "custom_mcps.json",
        google_credentials_dir=creds_dir,
        github_credentials_dir=creds_dir,
    )
    local_llm = _BlockingLocalLLM()
    hub = _PolicyTestHub()
    app = create_app(
        config=cfg,
        repo_root=tmp_path,
        policy=PolicyEngine(home_dir=tmp_path, repo_root=tmp_path),
        llm_client=local_llm,  # type: ignore[arg-type]
        mcp_hub=hub,  # type: ignore[arg-type]
        cloud_registry=reg,
        cloud_transport=httpx.MockTransport(cloud_handler),
        api_token=TEST_API_TOKEN,
    )

    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://127.0.0.1:8787",
            headers=AUTH_HEADERS,
        ) as client:
            await client.put("/profile", json={"auto_episodic_summary": False})
            s_local = (await client.post("/sessions", json={"title": "Local"})).json()["id"]
            s_cloud = (
                await client.post(
                    "/sessions",
                    json={"title": "Cloud", "model_profile": cloud_model.id},
                )
            ).json()["id"]

            # Occupy local_gpu in background
            local_task = asyncio.create_task(
                client.post(f"/sessions/{s_local}/chat", json={"content": "Block local GPU"})
            )
            await asyncio.wait_for(local_llm.started.wait(), timeout=2.0)

            # Cloud session runs concurrently WITHOUT 409 local_model_busy
            c1 = await client.post(f"/sessions/{s_cloud}/chat", json={"content": "Ping cloud"})
            assert c1.status_code == 200
            assert c1.json()["assistant_message"]["content"] == "Cloud concurrent ok"

            local_llm.release.set()
            local_res = await local_task
            assert local_res.status_code == 200

            # Cloud session Tier 1 local tool -> awaiting_approval
            c2 = await client.post(f"/sessions/{s_cloud}/chat", json={"content": "Commit repo"})
            assert c2.status_code == 200
            assert c2.json()["status"] == "awaiting_approval"
            assert c2.json()["pending_approvals"][0]["tool_name"] == "dev_ops.git_commit"

            # Cloud session Tier 3 google.gmail_send with kill-switch OFF -> policy_denied
            app.state.daemon.db.set_send_pin_hash(hash_send_pin("123456"))
            s_cloud_t3 = (
                await client.post(
                    "/sessions",
                    json={"title": "Cloud T3", "model_profile": cloud_model.id},
                )
            ).json()["id"]
            c3 = await client.post(f"/sessions/{s_cloud_t3}/chat", json={"content": "Send email"})
            assert c3.status_code == 200
            # Policy denies google.gmail_send and loops until max_steps without executing MCP
            assert any(
                ev["tool_name"] == "google.gmail_send" and ev["decision"] == "deny"
                for ev in c3.json()["tool_events"]
            )
            # Ensure google.gmail_send was NEVER executed on MCPHub
            assert not any(name == "google.gmail_send" for name, _ in hub.calls)


@pytest.mark.anyio
async def test_multi_key_per_key_isolation_and_headroom_concurrent_spread(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "spread.db")
    reg = CloudProviderRegistry(tmp_path / "cloud.json")

    prov = reg.create_provider(
        preset="nvidia_nim",
        api_keys=[
            {"id": "k1", "label": "Key 1", "api_key": "nvapi-key-one-1234567890", "rpm_limit": 10},
            {"id": "k2", "label": "Key 2", "api_key": "nvapi-key-two-1234567890", "rpm_limit": 10},
            {
                "id": "k3",
                "label": "Key 3",
                "api_key": "nvapi-key-three-1234567890",
                "rpm_limit": 10,
            },
        ],
    )
    model = reg.create_model(
        provider_id=prov.id,
        model_id="qwen/qwen3-235b",
        display_name="Qwen 235B",
    )

    active_gate = asyncio.Event()
    in_flight_seen = 0
    used_keys: list[str] = []
    fail_k2_with_401 = {"active": False}

    async def async_handler(request: httpx.Request) -> httpx.Response:
        nonlocal in_flight_seen
        auth = request.headers.get("authorization", "")
        token = auth.removeprefix("Bearer ").strip()
        used_keys.append(token)
        if fail_k2_with_401["active"] and token == "nvapi-key-two-1234567890":
            return httpx.Response(401, json={"error": "invalid key 2"})
        in_flight_seen += 1
        if in_flight_seen >= 3:
            active_gate.set()
        else:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(active_gate.wait(), timeout=0.2)
        return httpx.Response(
            200,
            json={
                "model": model.model_id,
                "choices": [{"message": {"role": "assistant", "content": "ok"}}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 2, "total_tokens": 7},
            },
        )

    router = CloudRouter(
        registry=reg,
        db=db,
        transport=httpx.MockTransport(async_handler),
        enable_background_probes=False,
    )

    # 4 concurrent calls across 3 keys spread across all 3 keys cleanly
    results = await asyncio.gather(
        router.chat_completion(model.id, [{"role": "user", "content": "1"}]),
        router.chat_completion(model.id, [{"role": "user", "content": "2"}]),
        router.chat_completion(model.id, [{"role": "user", "content": "3"}]),
        router.chat_completion(model.id, [{"role": "user", "content": "4"}]),
    )
    assert len(results) == 4
    assert set(used_keys) == {
        "nvapi-key-one-1234567890",
        "nvapi-key-two-1234567890",
        "nvapi-key-three-1234567890",
    }
    usage_rows = db.list_cloud_usage(limit=10)
    assert len(usage_rows) == 4
    assert {r.key_id for r in usage_rows} == {"k1", "k2", "k3"}

    # Now isolate Key 2 with 401 -> ONLY k2 becomes unusable while k1 and k3 continue serving
    used_keys.clear()
    fail_k2_with_401["active"] = True
    for idx in range(4):
        resp = await router.chat_completion(model.id, [{"role": "user", "content": f"post-{idx}"}])
        assert resp.content == "ok"

    assert router.get_key_health_dict(prov.id, "k2")["health_status"] == "unusable"
    assert router.get_key_health_dict(prov.id, "k1")["health_status"] == "healthy"
    assert router.get_key_health_dict(prov.id, "k3")["health_status"] == "healthy"
    assert router.get_model_health(model.id).status == "healthy"

    await router.aclose()
    db.close()


@pytest.mark.anyio
async def test_sticky_turn_affinity_and_openrouter_zero_quota_skip(tmp_path: Path) -> None:
    db = Database(tmp_path / "sticky.db")
    reg = CloudProviderRegistry(tmp_path / "cloud.json")
    clock = _MutableClock()

    prov = reg.create_provider(
        preset="openrouter",
        api_keys=[
            {"id": "k_empty", "label": "Empty Quota", "api_key": "sk-or-empty-1234567890"},
            {"id": "k1", "label": "Key 1", "api_key": "sk-or-one-1234567890", "rpm_limit": 10},
            {"id": "k2", "label": "Key 2", "api_key": "sk-or-two-1234567890", "rpm_limit": 10},
        ],
    )
    reg.update_provider_key(prov.id, "k_empty", daily_quota_remaining=0)
    model = reg.create_model(
        provider_id=prov.id,
        model_id="deepseek/deepseek-r1:free",
        display_name="DeepSeek R1",
    )

    tokens_used: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        tok = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
        tokens_used.append(tok)
        return httpx.Response(
            200,
            json={
                "model": model.model_id,
                "choices": [{"message": {"role": "assistant", "content": "ok"}}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 2, "total_tokens": 7},
            },
        )

    router = CloudRouter(
        registry=reg,
        db=db,
        transport=httpx.MockTransport(handler),
        clock=clock,
        enable_background_probes=False,
    )

    # First 7 calls in session stay sticky on Key 1 while headroom > 30% (10->3 used=70%..30%):
    # Used 0..6 -> headroom before call: 100%, 90%, 80%, 70%, 60%, 50%, 40% (all > 30%)!
    sess = db.create_session("Sticky Turn Affinity")
    for idx in range(7):
        await router.chat_completion(
            model.id,
            [{"role": "user", "content": f"turn-{idx}"}],
            session_id=sess.id,
        )
    assert tokens_used == ["sk-or-one-1234567890"] * 7
    assert "sk-or-empty-1234567890" not in tokens_used

    # 8th call: Key 1 has 7/10 used (30% headroom, not > 30%), so router spreads to Key 2!
    await router.chat_completion(
        model.id,
        [{"role": "user", "content": "turn-7"}],
        session_id=sess.id,
    )
    assert tokens_used[-1] == "sk-or-two-1234567890"

    await router.aclose()
    db.close()


@pytest.mark.anyio
async def test_background_recovery_prober_recovers_and_marks_unusable_after_exhaustion(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "prober.db")
    reg = CloudProviderRegistry(tmp_path / "cloud.json")

    prov = reg.create_provider(preset="nvidia_nim", api_key="nvapi-probe-1234567890")
    m_recover = reg.create_model(
        provider_id=prov.id,
        model_id="recovering-model",
        display_name="Recovering",
    )
    m_dead = reg.create_model(
        provider_id=prov.id,
        model_id="dead-model",
        display_name="Dead",
    )

    recover_calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        mid = body["model"]
        if mid == "recovering-model":
            recover_calls["n"] += 1
            if recover_calls["n"] <= 2:
                return httpx.Response(503, json={"error": "temporary outage"})
            return httpx.Response(
                200,
                json={
                    "model": mid,
                    "choices": [{"message": {"role": "assistant", "content": "OK"}}],
                    "usage": {"prompt_tokens": 3, "completion_tokens": 1, "total_tokens": 4},
                },
            )
        return httpx.Response(502, json={"error": "permanent 502"})

    router = CloudRouter(
        registry=reg,
        db=db,
        transport=httpx.MockTransport(handler),
        recovery_backoff_seconds=(0.01, 0.01, 0.01),
    )

    # 1) recovering-model fails 503x2 -> cooling_down -> background probe succeeds -> healthy
    with pytest.raises(CloudUnavailableError):
        await router.chat_completion(m_recover.id, [{"role": "user", "content": "hi"}])
    assert router.get_model_health(m_recover.id).status == "cooling_down"

    await asyncio.sleep(0.06)
    assert router.get_model_health(m_recover.id).status == "healthy"

    # 2) dead-model fails 502x2 -> cooling_down -> 3 background probes fail -> unusable
    with pytest.raises(CloudUnavailableError):
        await router.chat_completion(m_dead.id, [{"role": "user", "content": "hi"}])
    assert router.get_model_health(m_dead.id).status == "cooling_down"

    await asyncio.sleep(0.10)
    assert router.get_model_health(m_dead.id).status == "unusable"

    await router.aclose()
    db.close()


@pytest.mark.anyio
async def test_rolling_24h_bayesian_penalty_only_reliability_and_recovery(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "reliability.db")
    reg = CloudProviderRegistry(tmp_path / "cloud.json")

    prov = reg.create_provider(
        preset="nvidia_nim",
        api_key="nvapi-rel-1234567890",
        rpm_limit_enabled=False,
    )
    m_big = reg.create_model(
        provider_id=prov.id,
        model_id="big/frontier-90",
        display_name="Big Frontier",
        quality_score=90,
    )
    m_mid = reg.create_model(
        provider_id=prov.id,
        model_id="mid/solid-85",
        display_name="Mid Solid",
        quality_score=85,
    )
    m_small = reg.create_model(
        provider_id=prov.id,
        model_id="small/tiny-40",
        display_name="Small Tiny",
        quality_score=40,
    )

    now = datetime.now(UTC)

    # 1) < 5 calls -> 0 penalty (1/2 big model stays untouched at Q90)
    db.record_cloud_usage(
        caller="chat",
        session_id=None,
        provider_id=prov.id,
        model_slug=m_big.id,
        upstream_model_id=m_big.model_id,
        pool="free",
        status="ok",
        created_at=(now - timedelta(minutes=30)).isoformat(),
    )
    db.record_cloud_usage(
        caller="cloud.consult",
        session_id=None,
        provider_id=prov.id,
        model_slug=m_big.id,
        upstream_model_id=m_big.model_id,
        pool="free",
        status="error",
        error_summary="HTTP 502 Bad Gateway",
        created_at=(now - timedelta(minutes=29)).isoformat(),
    )

    # Also add 10 HTTP 429 & 401 errors -> MUST NOT penalize m_big!
    for idx in range(5):
        db.record_cloud_usage(
            caller="chat",
            session_id=None,
            provider_id=prov.id,
            model_slug=m_big.id,
            upstream_model_id=m_big.model_id,
            pool="free",
            status="rate_limited",
            error_summary="HTTP 429 rate limited",
            created_at=(now - timedelta(minutes=25 - idx)).isoformat(),
        )
        db.record_cloud_usage(
            caller="cloud.consult",
            session_id=None,
            provider_id=prov.id,
            model_slug=m_big.id,
            upstream_model_id=m_big.model_id,
            pool="free",
            status="error",
            error_summary="NVIDIA NIM returned HTTP 401: invalid api key",
            created_at=(now - timedelta(minutes=20 - idx)).isoformat(),
        )

    # 2) 10/10 passes on small Q40 model -> ZERO bonus, stays Q40
    for idx in range(10):
        db.record_cloud_usage(
            caller="chat",
            session_id=None,
            provider_id=prov.id,
            model_slug=m_small.id,
            upstream_model_id=m_small.model_id,
            pool="free",
            status="ok",
            created_at=(now - timedelta(minutes=15 - idx)).isoformat(),
        )

    # 3) Old failures > 24h ago must NOT count against m_mid
    for _ in range(10):
        db.record_cloud_usage(
            caller="cloud.consult",
            session_id=None,
            provider_id=prov.id,
            model_slug=m_mid.id,
            upstream_model_id=m_mid.model_id,
            pool="free",
            status="error",
            error_summary="HTTP 503",
            created_at=(now - timedelta(hours=30)).isoformat(),
        )

    called_models: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        called_models.append(body["model"])
        return httpx.Response(
            200,
            json={
                "model": body["model"],
                "choices": [{"message": {"role": "assistant", "content": "ok"}}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 2, "total_tokens": 7},
            },
        )

    router = CloudRouter(
        registry=reg,
        db=db,
        transport=httpx.MockTransport(handler),
        enable_background_probes=False,
    )

    big_rel_1 = router.get_model_reliability_dict(m_big.id, m_big.quality_score)
    assert big_rel_1["reliability_sample_count"] == 2
    assert big_rel_1["reliability_penalty"] == 0
    assert big_rel_1["effective_quality_score"] == 90

    small_rel = router.get_model_reliability_dict(m_small.id, m_small.quality_score)
    assert small_rel["reliability_sample_count"] == 10
    assert small_rel["reliability_penalty"] == 0
    assert small_rel["effective_quality_score"] == 40  # zero bonus!

    mid_rel = router.get_model_reliability_dict(m_mid.id, m_mid.quality_score)
    assert mid_rel["reliability_sample_count"] == 0
    assert mid_rel["effective_quality_score"] == 85

    # 4) Make m_big flaky (total 3/10 real outcomes -> 2 ok + 6 503s), penalty <= 8
    for _ in range(2):
        db.record_cloud_usage(
            caller="cloud.consult",
            session_id=None,
            provider_id=prov.id,
            model_slug=m_big.id,
            upstream_model_id=m_big.model_id,
            pool="free",
            status="ok",
            created_at=(now - timedelta(minutes=10)).isoformat(),
        )
    for _ in range(6):
        db.record_cloud_usage(
            caller="cloud.consult",
            session_id=None,
            provider_id=prov.id,
            model_slug=m_big.id,
            upstream_model_id=m_big.model_id,
            pool="free",
            status="error",
            error_summary="HTTP 503 Service Unavailable",
            created_at=(now - timedelta(minutes=9)).isoformat(),
        )

    big_rel_flaky = router.get_model_reliability_dict(m_big.id, m_big.quality_score)
    assert big_rel_flaky["reliability_sample_count"] == 10
    assert 1 <= big_rel_flaky["reliability_penalty"] <= 8
    assert big_rel_flaky["effective_quality_score"] == 90 - big_rel_flaky["reliability_penalty"]
    assert big_rel_flaky["effective_quality_score"] < 85

    # CloudRouter.consult() now prefers healthy Q85 m_mid over penalized Q83 m_big!
    res = await router.consult(task="Route based on effective quality")
    assert res["model_slug"] == m_mid.id

    # 5) Subsequent passing calls recover m_big back up to base 90 (never > 90)
    for _ in range(80):
        db.record_cloud_usage(
            caller="chat",
            session_id=None,
            provider_id=prov.id,
            model_slug=m_big.id,
            upstream_model_id=m_big.model_id,
            pool="free",
            status="ok",
            created_at=datetime.now(UTC).isoformat(),
        )
    big_rel_recovered = router.get_model_reliability_dict(m_big.id, m_big.quality_score)
    assert big_rel_recovered["reliability_penalty"] == 0
    assert big_rel_recovered["effective_quality_score"] == 90

    await router.aclose()
    db.close()


@pytest.mark.anyio
async def test_consult_prefer_web_llm_disabled_or_uninitialized_does_not_fallback_to_cloud(
    tmp_path: Path,
) -> None:
    import os

    from assistant_agent.web_llm import ChromeManager, WebLlmDriver, WebLlmRegistry

    db = Database(tmp_path / "router_webllm.db")
    reg = CloudProviderRegistry(tmp_path / "cloud.json")
    nim = reg.create_provider(preset="nvidia_nim", api_key="nvapi-nim-key-1234567890")
    reg.create_model(
        provider_id=nim.id,
        model_id="meta/llama-3.3-70b-instruct",
        display_name="NIM Llama",
        pool="free",
        priority=1,
    )

    cloud_calls = 0

    def handler(_req: httpx.Request) -> httpx.Response:
        nonlocal cloud_calls
        cloud_calls += 1
        return httpx.Response(
            200,
            json={
                "model": "meta/llama-3.3-70b-instruct",
                "choices": [{"message": {"role": "assistant", "content": "silent-cloud"}}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 5, "total_tokens": 10},
            },
        )

    runtime_dir = tmp_path / "runtime"
    web_reg = WebLlmRegistry(runtime_dir / "credentials" / "web_llm.json")
    fake_chrome = tmp_path / "google-chrome"
    fake_chrome.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    os.chmod(fake_chrome, 0o755)
    cm = ChromeManager(
        repo_root=tmp_path,
        runtime_dir=runtime_dir,
        registry=web_reg,
        system_chrome_paths=(fake_chrome,),
        which_fn=lambda _n: None,
    )
    driver = WebLlmDriver(runtime_dir=runtime_dir, registry=web_reg, chrome_manager=cm)
    router = CloudRouter(
        registry=reg,
        db=db,
        transport=httpx.MockTransport(handler),
        enable_background_probes=False,
        web_llm_driver=driver,
    )

    # 1. Disabled in APIs -> ok=False, 0 Cloud API calls
    res_disabled = await router.consult(task="2 x 6", prefer_web_llm=True)
    assert res_disabled["ok"] is False
    assert "disabled" in res_disabled["error"].lower()
    assert "APIs -> Web-LLM Browser Fallback" in res_disabled["error"]
    assert cloud_calls == 0

    # 2. Enabled but Chrome not initialized -> ok=False, 0 Cloud API calls
    web_reg.update_settings(enabled=True)
    res_uninit = await router.consult(
        task="2 x 6",
        prefer_web_llm=True,
        preferred_web_llm_site="gemini",
    )
    assert res_uninit["ok"] is False
    assert "initialization" in res_uninit["error"].lower()
    assert "APIs -> Web-LLM Browser Fallback" in res_uninit["error"]
    assert cloud_calls == 0

    await router.aclose()
    db.close()


@pytest.mark.anyio
async def test_consult_rejects_empty_content_from_reasoning_model_and_fails_over(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "router_empty.db")
    reg = CloudProviderRegistry(tmp_path / "cloud.json")

    nim = reg.create_provider(preset="nvidia_nim", api_key="nvapi-nim-key-1234567890")
    m_reasoning = reg.create_model(
        provider_id=nim.id,
        model_id="z-ai/glm4.7",
        display_name="GLM Reasoning",
        pool="free",
        priority=1,
        priority_override=True,
    )
    groq = reg.create_provider(preset="groq", api_key="gsk_groq_key_1234567890")
    m_backup = reg.create_model(
        provider_id=groq.id,
        model_id="llama-3.3-70b-versatile",
        display_name="Groq Backup",
        pool="free",
        priority=2,
        priority_override=True,
    )

    seen_models: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen_models.append(body["model"])
        if body["model"] == m_reasoning.model_id:
            return httpx.Response(
                200,
                json={
                    "model": m_reasoning.model_id,
                    "choices": [
                        {
                            "message": {
                                "role": "assistant",
                                "content": "   ",
                                "reasoning_content": "Internal thought truncated...",
                            }
                        }
                    ],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 50, "total_tokens": 60},
                },
            )
        return httpx.Response(
            200,
            json={
                "model": m_backup.model_id,
                "choices": [{"message": {"role": "assistant", "content": "Answer is 12."}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            },
        )

    router = CloudRouter(
        registry=reg,
        db=db,
        transport=httpx.MockTransport(handler),
        enable_background_probes=False,
    )
    res = await router.consult(task="What is 2 x 6?")
    assert res["ok"] is True
    assert res["model_slug"] == m_backup.id
    assert res["content"] == "Answer is 12."
    assert seen_models == [m_reasoning.model_id, m_backup.model_id]
    assert any("empty_content" in item for item in res["failover_attempts"])

    await router.aclose()
    db.close()
