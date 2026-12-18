"""Hermetic unit tests for BrowserPolicyStore and SQLite browser_domain_history."""

from __future__ import annotations

import json
import stat
from pathlib import Path

import pytest

import assistant_agent.agent.activity  # noqa: F401  # avoid pre-existing storage->agent circular import
from assistant_agent.browser.policy import (
    DEFAULT_BROWSER_ALLOWLIST,
    BrowserPolicyStore,
    domain_matches,
    normalize_domain,
)
from assistant_agent.storage.db import Database


def test_policy_store_preseeds_defaults_and_atomic_permissions(tmp_path: Path) -> None:
    policy_path = tmp_path / "nested" / "browser_policy.json"
    store = BrowserPolicyStore(policy_path)

    assert policy_path.exists()
    mode = stat.S_IMODE(policy_path.stat().st_mode)
    assert mode == 0o600

    cfg = store.get()
    assert cfg.allowlist == list(DEFAULT_BROWSER_ALLOWLIST)
    assert cfg.blocklist == []
    assert cfg.headless is False
    assert cfg.profile_mode == "isolated"
    assert cfg.idle_close_seconds == 300
    assert cfg.step_checkpoint == 25
    assert cfg.max_identical_failures == 4
    assert cfg.action_guardrails.confirm_uploads is True
    assert cfg.action_guardrails.confirm_downloads is True
    assert cfg.action_guardrails.confirm_auth_or_checkout_submits is True

    # Reload from disk produces identical config and leaves no leftover temp files
    reloaded = BrowserPolicyStore(policy_path).get()
    assert reloaded == cfg
    assert [p.name for p in policy_path.parent.iterdir()] == ["browser_policy.json"]


def test_domain_normalization_and_subdomain_matching() -> None:
    assert normalize_domain("https://Gemini.Google.COM:443/app") == "gemini.google.com"
    assert normalize_domain("localhost:8787") == "localhost"
    assert normalize_domain("*.Example.ORG.") == "example.org"
    assert normalize_domain("[::1]:8080") == "::1"

    assert domain_matches("gemini.google.com", "google.com") is True
    assert domain_matches("auth.chatgpt.com", "chatgpt.com") is True
    assert domain_matches("chatgpt.com", "chatgpt.com") is True
    assert domain_matches("evilchatgpt.com", "chatgpt.com") is False
    assert domain_matches("127.0.0.1", "127.0.0.1") is True
    assert domain_matches("127.0.0.2", "127.0.0.1") is False

    with pytest.raises(ValueError):
        normalize_domain("   ")
    with pytest.raises(ValueError):
        normalize_domain("bad domain.com")


def test_evaluate_url_schemes_blocklist_precedence_and_allow_once(tmp_path: Path) -> None:
    store = BrowserPolicyStore(tmp_path / "policy.json")

    # Pre-seeded allowlist matches (including subdomains)
    assert store.evaluate_url("http://127.0.0.1:8787/").decision == "allowed"
    assert store.evaluate_url("http://localhost:3000/test").decision == "allowed"
    assert store.evaluate_url("https://chatgpt.com/").decision == "allowed"
    assert store.evaluate_url("https://auth.chatgpt.com/login").decision == "allowed"
    assert store.evaluate_url("https://gemini.google.com/app").decision == "allowed"
    assert store.evaluate_url("about:blank").decision == "allowed"

    # Dangerous schemes rejected cleanly
    for dangerous in (
        "file:///etc/passwd",
        "javascript:alert(1)",
        "chrome://settings",
        "chrome-extension://abc/index.html",
        "data:text/html,<h1>x</h1>",
        "about:config",
        "example.com",
    ):
        res = store.evaluate_url(dangerous)
        assert res.decision == "blocked", f"Expected blocked for {dangerous}, got {res}"

    # Unlisted domain requires approval unless transiently allowed
    res_docs = store.evaluate_url("https://docs.python.org/3/")
    assert res_docs.decision == "needs_approval"
    assert res_docs.domain == "docs.python.org"

    res_once = store.evaluate_url(
        "https://docs.python.org/3/",
        run_allowed_domains=["python.org"],
    )
    assert res_once.decision == "allowed"

    # Blocklist takes strict precedence over allowlist and run_allowed_domains
    store.add_blocklist("chatgpt.com")
    assert "chatgpt.com" not in store.get().allowlist
    res_blocked = store.evaluate_url(
        "https://auth.chatgpt.com/login",
        run_allowed_domains=["chatgpt.com", "auth.chatgpt.com"],
    )
    assert res_blocked.decision == "blocked"
    assert res_blocked.domain == "auth.chatgpt.com"

    # Re-adding to allowlist removes from blocklist
    store.add_allowlist("chatgpt.com")
    assert "chatgpt.com" not in store.get().blocklist
    assert store.evaluate_url("https://chatgpt.com/").decision == "allowed"


def test_policy_store_mutations_and_settings_update(tmp_path: Path) -> None:
    policy_path = tmp_path / "policy.json"
    store = BrowserPolicyStore(policy_path)

    store.add_allowlist("https://example.com/path")
    assert "example.com" in store.get().allowlist
    store.remove_allowlist("example.com")
    assert "example.com" not in store.get().allowlist

    store.add_blocklist("bad.example")
    assert "bad.example" in store.get().blocklist
    store.remove_blocklist("bad.example")
    assert "bad.example" not in store.get().blocklist

    updated = store.update_settings(
        headless=True,
        profile_mode="attach",
        idle_close_seconds=120,
        step_checkpoint=10,
        max_identical_failures=2,
        action_guardrails={"confirm_uploads": False},
    )
    assert updated.headless is True
    assert updated.profile_mode == "attach"
    assert updated.idle_close_seconds == 120
    assert updated.step_checkpoint == 10
    assert updated.max_identical_failures == 2
    assert updated.action_guardrails.confirm_uploads is False
    assert updated.action_guardrails.confirm_downloads is True

    persisted = json.loads(policy_path.read_text(encoding="utf-8"))
    assert persisted["headless"] is True
    assert persisted["profile_mode"] == "attach"


def test_sqlite_browser_domain_history_crud(tmp_path: Path) -> None:
    with Database(tmp_path / "history.db") as db:
        tables = {
            row[0]
            for row in db.connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        assert "browser_domain_history" in tables

        r1 = db.record_domain_visit(
            domain="ChatGPT.com.",
            url="https://chatgpt.com/",
            mode="isolated",
            decision="allowed",
        )
        assert r1.domain == "chatgpt.com"
        assert r1.visit_count == 1
        assert r1.first_visited_at == r1.last_visited_at

        r1_again = db.record_domain_visit(
            domain="chatgpt.com",
            url="https://chatgpt.com/c/123",
            mode="isolated",
            decision="allowed",
        )
        assert r1_again.visit_count == 2
        assert r1_again.first_visited_at == r1.first_visited_at
        assert r1_again.last_url == "https://chatgpt.com/c/123"

        db.record_domain_visit(
            domain="gemini.google.com",
            url="https://gemini.google.com/app",
            mode="attach",
            decision="allowed",
        )

        items = db.list_domain_history(limit=10)
        assert len(items) == 2
        assert items[0].domain == "gemini.google.com"
        assert items[1].domain == "chatgpt.com"
        assert items[1].visit_count == 2

        assert db.delete_domain_history_entry("chatgpt.com") is True
        assert db.delete_domain_history_entry("chatgpt.com") is False
        assert [i.domain for i in db.list_domain_history()] == ["gemini.google.com"]

        cleared = db.clear_domain_history()
        assert cleared == 1
        assert db.list_domain_history() == []
