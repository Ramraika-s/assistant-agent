"""Async loopback HTTP client for polling health and resolving approvals."""

from __future__ import annotations

from typing import Any, Literal

import httpx

from .config import TrayConfig


class DaemonClientError(RuntimeError):
    """Raised when the local daemon is unreachable, times out, or returns an error."""


class DaemonClient:
    """Thin async HTTP client targeting strictly the configured loopback daemon."""

    def __init__(
        self,
        config: TrayConfig | None = None,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.config = config if config is not None else TrayConfig()
        self._client = httpx.AsyncClient(
            base_url=self.config.daemon_base_url,
            timeout=httpx.Timeout(self.config.health_timeout_seconds),
            transport=transport,
        )

    async def aclose(self) -> None:
        """Close the underlying httpx AsyncClient."""
        await self._client.aclose()

    def _auth_headers(self) -> dict[str, str]:
        try:
            token = self.config.token_path.read_text(encoding="utf-8").strip()
        except OSError:
            return {}
        if not token:
            return {}
        return {"Authorization": f"Bearer {token}"}

    async def get_health(self) -> dict[str, Any]:
        """Fetch GET /health with a short timeout."""
        try:
            resp = await self._client.get(
                "/health",
                headers=self._auth_headers(),
                timeout=httpx.Timeout(self.config.health_timeout_seconds),
            )
        except httpx.HTTPError as exc:
            raise DaemonClientError(
                f"Local daemon unreachable at {self.config.daemon_base_url}: {exc}"
            ) from exc

        if resp.status_code != 200:
            raise DaemonClientError(
                f"Daemon /health returned HTTP {resp.status_code}: {resp.text[:200]}"
            )
        try:
            data = resp.json()
        except ValueError as exc:
            raise DaemonClientError(f"Invalid /health JSON from daemon: {exc}") from exc
        if not isinstance(data, dict):
            raise DaemonClientError("Unexpected non-object /health response from daemon.")
        return data

    async def list_pending_approvals(self) -> list[dict[str, Any]]:
        """Fetch GET /approvals?status=pending."""
        try:
            resp = await self._client.get(
                "/approvals",
                params={"status": "pending"},
                headers=self._auth_headers(),
                timeout=httpx.Timeout(self.config.health_timeout_seconds),
            )
        except httpx.HTTPError as exc:
            raise DaemonClientError(
                f"Failed to query pending approvals at {self.config.daemon_base_url}: {exc}"
            ) from exc

        if resp.status_code != 200:
            raise DaemonClientError(
                f"Daemon /approvals returned HTTP {resp.status_code}: {resp.text[:200]}"
            )
        try:
            data = resp.json()
        except ValueError as exc:
            raise DaemonClientError(f"Invalid /approvals JSON from daemon: {exc}") from exc
        if not isinstance(data, list):
            raise DaemonClientError("Unexpected non-list /approvals response from daemon.")
        return [item for item in data if isinstance(item, dict)]

    async def resolve_approval(
        self,
        approval_id: str,
        decision: Literal["approved", "denied"],
    ) -> dict[str, Any]:
        """Resolve a pending approval via POST /approvals/{id}/resolve."""
        try:
            resp = await self._client.post(
                f"/approvals/{approval_id}/resolve",
                json={"decision": decision, "approved_by": "kde_notification"},
                headers=self._auth_headers(),
                timeout=httpx.Timeout(self.config.resolve_timeout_seconds),
            )
        except httpx.TimeoutException as exc:
            raise DaemonClientError(f"Timed out resolving approval {approval_id}: {exc}") from exc
        except httpx.HTTPError as exc:
            raise DaemonClientError(f"Failed to resolve approval {approval_id}: {exc}") from exc

        if resp.status_code != 200:
            raise DaemonClientError(
                f"Daemon /approvals/{approval_id}/resolve returned HTTP {resp.status_code}: "
                f"{resp.text[:200]}"
            )
        try:
            data = resp.json()
        except ValueError as exc:
            raise DaemonClientError(f"Invalid resolve JSON from daemon: {exc}") from exc
        if not isinstance(data, dict):
            raise DaemonClientError("Unexpected non-object resolve response from daemon.")
        return data
