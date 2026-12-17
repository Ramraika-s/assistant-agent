"""Web-LLM browser driver, Chrome manager, 0600 registry, and profile lifecycle management."""

from .chrome_manager import GOOGLE_CHROME_RPM_URL, ChromeInstallError, ChromeManager
from .driver import (
    WebLlmChromeMissingError,
    WebLlmDriver,
    WebLlmDriverError,
    WebLlmNeedsHumanError,
    WebLlmNotInitializedError,
    WebLlmQueryResult,
    WebLlmUnavailableError,
    clean_extracted_response,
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
    "ChromeInstallError",
    "ChromeManager",
    "GOOGLE_CHROME_RPM_URL",
    "WEB_LLM_SITES",
    "WebLlmChromeMissingError",
    "WebLlmConfig",
    "WebLlmDriver",
    "WebLlmDriverError",
    "WebLlmNeedsHumanError",
    "WebLlmNotInitializedError",
    "WebLlmProviderConfig",
    "WebLlmQueryResult",
    "WebLlmRegistry",
    "WebLlmSiteHealth",
    "WebLlmSiteId",
    "WebLlmSiteStatus",
    "WebLlmUnavailableError",
    "clean_extracted_response",
    "resolve_browser_mcp_profile_dir",
]
