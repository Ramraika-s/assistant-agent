"""Async loopback HTTP client for talking to assistant-agent daemon."""

from __future__ import annotations

from typing import Any

import httpx

from .config import KRunnerConfig


class DaemonClientError(RuntimeError):
    """Raised when the local daemon or local inference is unreachable or errors."""


class DaemonClient:
    """Thin async HTTP client targeting strictly the configured loopback daemon."""

    def __init__(
        self,
        config: KRunnerConfig | None = None,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.config = config if config is not None else KRunnerConfig()
        self._client = httpx.AsyncClient(
            base_url=self.config.daemon_base_url,
            timeout=httpx.Timeout(self.config.request_timeout_seconds),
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

    async def ask(self, prompt: str, model_profile: str = "fast") -> dict[str, Any]:
        """Create a KRunner session and run one chat turn against the local daemon."""
        clean_prompt = prompt.strip()
        if not clean_prompt:
            raise DaemonClientError("Prompt cannot be empty.")

        short_title = clean_prompt[:60] + ("..." if len(clean_prompt) > 60 else "")
        try:
            sess_resp = await self._client.post(
                "/sessions",
                json={"title": f"KRunner: {short_title}", "model_profile": model_profile},
                headers=self._auth_headers(),
            )
        except httpx.TimeoutException as exc:
            raise DaemonClientError(
                f"Timed out connecting to local daemon at {self.config.daemon_base_url}"
            ) from exc
        except httpx.HTTPError as exc:
            raise DaemonClientError(
                f"Local daemon unreachable at {self.config.daemon_base_url}: {exc}"
            ) from exc

        if sess_resp.status_code not in {200, 201}:
            raise DaemonClientError(
                f"Daemon /sessions returned HTTP {sess_resp.status_code}: {sess_resp.text[:200]}"
            )

        try:
            session_id = sess_resp.json()["id"]
        except (ValueError, KeyError, TypeError) as exc:
            raise DaemonClientError(f"Invalid /sessions JSON from daemon: {exc}") from exc

        try:
            chat_resp = await self._client.post(
                f"/sessions/{session_id}/chat",
                json={"content": clean_prompt, "model_profile": model_profile},
                headers=self._auth_headers(),
            )
        except httpx.TimeoutException as exc:
            raise DaemonClientError("Local assistant timed out waiting for response.") from exc
        except httpx.HTTPError as exc:
            raise DaemonClientError(
                f"Lost connection to local daemon at {self.config.daemon_base_url}: {exc}"
            ) from exc

        if chat_resp.status_code == 503:
            detail = ""
            try:
                detail = str(chat_resp.json().get("detail") or "")
            except ValueError:
                detail = chat_resp.text[:200]
            raise DaemonClientError(
                f"Local LLM unavailable (HTTP 503): {detail or 'Start llama-swap service.'}"
            )

        if chat_resp.status_code != 200:
            raise DaemonClientError(
                f"Daemon /chat returned HTTP {chat_resp.status_code}: {chat_resp.text[:200]}"
            )

        try:
            data = chat_resp.json()
        except ValueError as exc:
            raise DaemonClientError(f"Invalid /chat JSON from daemon: {exc}") from exc

        if not isinstance(data, dict):
            raise DaemonClientError("Unexpected non-object /chat response from daemon.")
        return data
