"""Tests for deterministic tiered policy gatekeeper."""

from pathlib import Path

import pytest

from assistant_agent.policy import PolicyDecision, PolicyEngine, PolicyTier


def test_fail_closed_denies_unknown_tool() -> None:
    engine = PolicyEngine()
    ev = engine.evaluate("unknown.arbitrary_tool", {"arg": "value"})
    assert ev.decision is PolicyDecision.DENY
    assert ev.tier is None
    assert ev.requires_dry_run is False
    assert ev.requires_pkexec is False


def test_tier_0_read_only_auto_allows() -> None:
    engine = PolicyEngine()
    ev = engine.evaluate("fedora_sys.systemd_status", {"unit": "firewalld.service"})
    assert ev.tier is PolicyTier.TIER_0_READ_ONLY
    assert ev.decision is PolicyDecision.AUTO_ALLOW
    assert ev.requires_dry_run is False
    assert ev.requires_pkexec is False


def test_tier_1_local_write_requires_approval_and_dry_run() -> None:
    engine = PolicyEngine()
    ev = engine.evaluate("dev_ops.git_commit", {"message": "feat: test"})
    assert ev.tier is PolicyTier.TIER_1_LOCAL_WRITE
    assert ev.decision is PolicyDecision.REQUIRE_APPROVAL
    assert ev.requires_dry_run is True
    assert ev.requires_pkexec is False


def test_tier_2_privileged_requires_approval_and_pkexec() -> None:
    engine = PolicyEngine()
    ev = engine.evaluate("fedora_sys.dnf_install_upgrade", {"packages": ["ripgrep"]})
    assert ev.tier is PolicyTier.TIER_2_PRIVILEGED
    assert ev.decision is PolicyDecision.REQUIRE_APPROVAL_AND_PKEXEC
    assert ev.requires_dry_run is True
    assert ev.requires_pkexec is True


@pytest.mark.parametrize(
    "bad_args",
    [
        {"cmd": "sudo dnf upgrade"},
        {"cmd": "sudo -S systemctl restart sshd"},
        {"cmd": "setenforce 0"},
        {"cmd": "rm -rf /"},
        {"cmd": "rm --no-preserve-root -rf /tmp"},
        {"cmd": "mkfs.ext4 /dev/nvme0n1p2"},
        {"cmd": "dd if=/dev/zero of=/dev/sda bs=1M"},
        {"cmd": "xdotool key Return"},
        {"cmd": "xclip -selection clipboard"},
        {"cmd": "xsel --clipboard"},
        {"bind": "0.0.0.0:8080"},
        {"nested": ["ok", {"host": "0.0.0.0"}]},
        {"path": "/tmp/safe\x00evil"},
    ],
)
def test_hard_deny_guards_block_even_registered_tools(bad_args: dict[str, object]) -> None:
    engine = PolicyEngine()
    tools = (
        "fedora_sys.systemd_status",
        "dev_ops.git_commit",
        "fedora_sys.dnf_install_upgrade",
    )
    for tool in tools:
        ev = engine.evaluate(tool, bad_args)
        assert ev.decision is PolicyDecision.DENY
        assert ev.requires_dry_run is False
        assert ev.requires_pkexec is False


def test_allowlist_blocks_traversal_and_symlink_escape(tmp_path: Path) -> None:
    allowed = tmp_path / "allowed"
    outside = tmp_path / "outside"
    allowed.mkdir()
    outside.mkdir()
    secret = outside / "secret.txt"
    secret.write_text("top-secret", encoding="utf-8")

    # Symlink inside allowed dir pointing outside
    escape_link = allowed / "escape"
    escape_link.symlink_to(outside)

    # Symlink inside allowed dir pointing to another file inside allowed dir
    safe_target = allowed / "notes.txt"
    safe_target.write_text("safe", encoding="utf-8")
    safe_link = allowed / "notes_link.txt"
    safe_link.symlink_to(safe_target)

    engine = PolicyEngine()

    # Inside allowlist -> allowed
    ev_ok = engine.evaluate(
        "dev_ops.git_status",
        {"repo_path": str(safe_link)},
        allowlisted_roots=[allowed],
    )
    assert ev_ok.decision is PolicyDecision.AUTO_ALLOW

    # Traversal via .. -> denied
    ev_traversal = engine.evaluate(
        "dev_ops.git_status",
        {"repo_path": str(allowed / ".." / "outside" / "secret.txt")},
        allowlisted_roots=[allowed],
    )
    assert ev_traversal.decision is PolicyDecision.DENY

    # Symlink escape outside root -> denied
    ev_symlink = engine.evaluate(
        "dev_ops.git_status",
        {"repo_path": str(escape_link / "secret.txt")},
        allowlisted_roots=[allowed],
    )
    assert ev_symlink.decision is PolicyDecision.DENY

    # Empty allowlist -> denied
    ev_empty = engine.evaluate(
        "dev_ops.git_status",
        {"repo_path": str(safe_target)},
        allowlisted_roots=[],
    )
    assert ev_empty.decision is PolicyDecision.DENY


@pytest.mark.parametrize(
    ("tool_name", "expected_tier", "expected_decision", "expected_dry_run", "expected_pkexec"),
    [
        (
            "fedora_sys.systemd_status",
            PolicyTier.TIER_0_READ_ONLY,
            PolicyDecision.AUTO_ALLOW,
            False,
            False,
        ),
        (
            "fedora_sys.journalctl_query",
            PolicyTier.TIER_0_READ_ONLY,
            PolicyDecision.AUTO_ALLOW,
            False,
            False,
        ),
        (
            "fedora_sys.dnf_check_update",
            PolicyTier.TIER_0_READ_ONLY,
            PolicyDecision.AUTO_ALLOW,
            False,
            False,
        ),
        (
            "fedora_sys.disk_usage",
            PolicyTier.TIER_0_READ_ONLY,
            PolicyDecision.AUTO_ALLOW,
            False,
            False,
        ),
        (
            "fedora_sys.system_health",
            PolicyTier.TIER_0_READ_ONLY,
            PolicyDecision.AUTO_ALLOW,
            False,
            False,
        ),
        (
            "fedora_sys.systemd_user_action",
            PolicyTier.TIER_1_LOCAL_WRITE,
            PolicyDecision.REQUIRE_APPROVAL,
            True,
            False,
        ),
        (
            "fedora_sys.systemd_system_action",
            PolicyTier.TIER_2_PRIVILEGED,
            PolicyDecision.REQUIRE_APPROVAL_AND_PKEXEC,
            True,
            True,
        ),
        (
            "fedora_sys.dnf_install_upgrade",
            PolicyTier.TIER_2_PRIVILEGED,
            PolicyDecision.REQUIRE_APPROVAL_AND_PKEXEC,
            True,
            True,
        ),
    ],
)
def test_aligned_fedora_sys_rules(
    tool_name: str,
    expected_tier: PolicyTier,
    expected_decision: PolicyDecision,
    expected_dry_run: bool,
    expected_pkexec: bool,
) -> None:
    engine = PolicyEngine()
    ev = engine.evaluate(tool_name, {})
    assert ev.tier is expected_tier
    assert ev.decision is expected_decision
    assert ev.requires_dry_run is expected_dry_run
    assert ev.requires_pkexec is expected_pkexec


@pytest.mark.parametrize(
    ("tool_name", "expected_tier", "expected_decision", "expected_dry_run", "expected_pkexec"),
    [
        (
            "dev_ops.git_status",
            PolicyTier.TIER_0_READ_ONLY,
            PolicyDecision.AUTO_ALLOW,
            False,
            False,
        ),
        (
            "dev_ops.git_diff",
            PolicyTier.TIER_0_READ_ONLY,
            PolicyDecision.AUTO_ALLOW,
            False,
            False,
        ),
        (
            "dev_ops.git_log",
            PolicyTier.TIER_0_READ_ONLY,
            PolicyDecision.AUTO_ALLOW,
            False,
            False,
        ),
        (
            "dev_ops.podman_ps",
            PolicyTier.TIER_0_READ_ONLY,
            PolicyDecision.AUTO_ALLOW,
            False,
            False,
        ),
        (
            "dev_ops.podman_logs",
            PolicyTier.TIER_0_READ_ONLY,
            PolicyDecision.AUTO_ALLOW,
            False,
            False,
        ),
        (
            "dev_ops.git_commit",
            PolicyTier.TIER_1_LOCAL_WRITE,
            PolicyDecision.REQUIRE_APPROVAL,
            True,
            False,
        ),
        (
            "dev_ops.podman_container_action",
            PolicyTier.TIER_1_LOCAL_WRITE,
            PolicyDecision.REQUIRE_APPROVAL,
            True,
            False,
        ),
        (
            "dev_ops.podman_sandbox_run",
            PolicyTier.TIER_1_LOCAL_WRITE,
            PolicyDecision.REQUIRE_APPROVAL,
            True,
            False,
        ),
    ],
)
def test_aligned_dev_ops_rules(
    tool_name: str,
    expected_tier: PolicyTier,
    expected_decision: PolicyDecision,
    expected_dry_run: bool,
    expected_pkexec: bool,
) -> None:
    engine = PolicyEngine()
    ev = engine.evaluate(tool_name, {})
    assert ev.tier is expected_tier
    assert ev.decision is expected_decision
    assert ev.requires_dry_run is expected_dry_run
    assert ev.requires_pkexec is expected_pkexec


@pytest.mark.parametrize(
    ("tool_name", "expected_tier", "expected_decision", "expected_dry_run", "expected_pkexec"),
    [
        (
            "web_search.web_search",
            PolicyTier.TIER_0_READ_ONLY,
            PolicyDecision.AUTO_ALLOW,
            False,
            False,
        ),
        (
            "web_search.fetch_page",
            PolicyTier.TIER_0_READ_ONLY,
            PolicyDecision.AUTO_ALLOW,
            False,
            False,
        ),
    ],
)
def test_aligned_web_search_rules(
    tool_name: str,
    expected_tier: PolicyTier,
    expected_decision: PolicyDecision,
    expected_dry_run: bool,
    expected_pkexec: bool,
) -> None:
    engine = PolicyEngine()
    ev = engine.evaluate(tool_name, {})
    assert ev.tier is expected_tier
    assert ev.decision is expected_decision
    assert ev.requires_dry_run is expected_dry_run
    assert ev.requires_pkexec is expected_pkexec
