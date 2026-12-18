"""Web-LLM browser driver, 0600 registry, and profile lifecycle management."""

from .driver import (
    WebLlmBrowserClosedError,
    WebLlmDriver,
    WebLlmDriverError,
    WebLlmNeedsHumanError,
    WebLlmQueryResult,
    WebLlmTransientError,
    WebLlmUnavailableError,
)
from .profiles import (
    CHROME_CACHE_SUBDIRS,
    BrowserProfileId,
    BrowserProfileInfo,
    BrowserProfileManager,
    resolve_browser_mcp_profile_dir,
)
from .registry import (
    WEB_LLM_SITES,
    WebLlmConfig,
    WebLlmProviderConfig,
    WebLlmRegistry,
    WebLlmSiteHealth,
    WebLlmSiteId,
    WebLlmSiteStatus,
)

__all__ = [
    "BrowserProfileId",
    "BrowserProfileInfo",
    "BrowserProfileManager",
    "CHROME_CACHE_SUBDIRS",
    "WEB_LLM_SITES",
    "WebLlmBrowserClosedError",
    "WebLlmConfig",
    "WebLlmDriver",
    "WebLlmDriverError",
    "WebLlmNeedsHumanError",
    "WebLlmProviderConfig",
    "WebLlmQueryResult",
    "WebLlmRegistry",
    "WebLlmSiteHealth",
    "WebLlmSiteId",
    "WebLlmSiteStatus",
    "WebLlmTransientError",
    "WebLlmUnavailableError",
    "resolve_browser_mcp_profile_dir",
]
