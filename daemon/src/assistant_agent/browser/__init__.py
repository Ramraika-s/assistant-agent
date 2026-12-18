"""Isolated agent-browser client, domain policy store, and diagnostics."""

from .client import (
    AgentBrowserClient,
    AgentBrowserError,
    AgentBrowserNotFoundError,
    BrowserCoveredElementError,
    BrowserElementStateError,
    BrowserStaleRefError,
    BrowserTimeoutError,
    ChromeExecutableNotFoundError,
    apply_snapshot_delta,
    resolve_agent_browser_binary,
    resolve_chrome_executable,
)
from .doctor import run_browser_doctor
from .policy import (
    DEFAULT_BROWSER_ALLOWLIST,
    ActionGuardrails,
    BrowserDomainApprovalRequiredError,
    BrowserDomainBlockedError,
    BrowserPolicyConfig,
    BrowserPolicyError,
    BrowserPolicyStore,
    UrlPolicyDecision,
    domain_matches,
    normalize_domain,
)

__all__ = [
    "ActionGuardrails",
    "AgentBrowserClient",
    "AgentBrowserError",
    "AgentBrowserNotFoundError",
    "BrowserCoveredElementError",
    "BrowserDomainApprovalRequiredError",
    "BrowserDomainBlockedError",
    "BrowserElementStateError",
    "BrowserPolicyConfig",
    "BrowserPolicyError",
    "BrowserPolicyStore",
    "BrowserStaleRefError",
    "BrowserTimeoutError",
    "ChromeExecutableNotFoundError",
    "DEFAULT_BROWSER_ALLOWLIST",
    "UrlPolicyDecision",
    "apply_snapshot_delta",
    "domain_matches",
    "normalize_domain",
    "resolve_agent_browser_binary",
    "resolve_chrome_executable",
    "run_browser_doctor",
]
