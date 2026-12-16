"""KDE Plasma 6 KRunner DBus2 ServiceInterface (org.kde.krunner1)."""

import asyncio
import hashlib
import subprocess
from collections import OrderedDict
from collections.abc import Callable
from typing import Any

from dbus_fast import Variant
from dbus_fast.service import ServiceInterface, method

from .config import KRunnerConfig
from .daemon_client import DaemonClient, DaemonClientError

BUS_NAME = "org.assistantagent.KRunner"
OBJECT_PATH = "/KRunner"
INTERFACE_NAME = "org.kde.krunner1"

MAX_NOTIFY_BODY_CHARS = 400
_TRUNCATION_MARKER = "... [truncated]"

NotifyFn = Callable[..., None]
OpenUrlFn = Callable[[str], None]


def truncate_notification(text: str, max_chars: int = MAX_NOTIFY_BODY_CHARS) -> str:
    """Sanitize null bytes and truncate notification text cleanly."""
    cleaned = text.replace("\x00", "").strip()
    if len(cleaned) <= max_chars:
        return cleaned
    keep = max(0, max_chars - len(_TRUNCATION_MARKER))
    return cleaned[:keep].rstrip() + _TRUNCATION_MARKER


def send_notification(
    title: str,
    body: str,
    *,
    urgency: str = "normal",
    timeout_ms: int = 8000,
) -> None:
    """Send a local KDE desktop notification via notify-send (shell=False)."""
    clean_title = truncate_notification(title, 120) or "Assistant Agent"
    clean_body = truncate_notification(body, MAX_NOTIFY_BODY_CHARS) or "(empty)"
    subprocess.run(
        [
            "notify-send",
            "--app-name=assistant-agent",
            f"--urgency={urgency}",
            f"--expire-time={timeout_ms}",
            "--",
            clean_title,
            clean_body,
        ],
        shell=False,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=5,
        check=False,
    )


def open_console_url(url: str) -> None:
    """Open the local Web UI URL in the default browser via xdg-open (shell=False)."""
    subprocess.Popen(
        ["xdg-open", url],
        shell=False,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


class AssistantKRunnerInterface(ServiceInterface):
    """Plasma 6 KRunner DBus2 interface for local assistant-agent queries."""

    def __init__(
        self,
        config: KRunnerConfig,
        daemon_client: DaemonClient,
        *,
        notify_fn: NotifyFn = send_notification,
        open_url_fn: OpenUrlFn = open_console_url,
    ) -> None:
        super().__init__(INTERFACE_NAME)
        self.config = config
        self.daemon_client = daemon_client
        self._notify = notify_fn
        self._open_url = open_url_fn
        self._query_cache: OrderedDict[str, str] = OrderedDict()
        self._tasks: set[asyncio.Task[None]] = set()

    def _cache_prompt(self, prompt: str) -> str:
        digest = hashlib.sha256(prompt.encode("utf-8")).hexdigest()[:12]
        match_id = f"ask:{digest}"
        if match_id in self._query_cache:
            self._query_cache.move_to_end(match_id)
        else:
            self._query_cache[match_id] = prompt
            while len(self._query_cache) > self.config.max_cached_queries:
                self._query_cache.popitem(last=False)
        return match_id

    def get_actions(self) -> list[list[str]]:
        """Return secondary KRunner actions for assistant matches."""
        return [
            ["open-console", "Open Web UI", "internet-web-browser"],
            ["run-primary", "Ask with Primary (gpt-oss-20b)", "system-run"],
        ]

    @method()
    def Actions(self) -> "a(sss)":  # noqa: F821
        """D-Bus method: return secondary KRunner actions."""
        return self.get_actions()

    def match_query(self, query: str) -> list[list[Any]]:
        """Synchronously match 'ai' / 'ai <prompt>' without calling daemon or LLM."""
        stripped = query.strip()
        if stripped == "ai":
            return [
                [
                    "open-console",
                    "Open Local Assistant Console (127.0.0.1:8787)",
                    "utilities-terminal",
                    100,
                    0.9,
                    {
                        "subtext": Variant(
                            "s",
                            "Type 'ai <question>' to ask fast local model",
                        )
                    },
                ]
            ]

        if query.startswith("ai "):
            prompt = query[3:].strip()
            if not prompt:
                return [
                    [
                        "open-console",
                        "Open Local Assistant Console (127.0.0.1:8787)",
                        "utilities-terminal",
                        100,
                        0.9,
                        {
                            "subtext": Variant(
                                "s",
                                "Type 'ai <question>' to ask fast local model",
                            )
                        },
                    ]
                ]
            match_id = self._cache_prompt(prompt)
            display_prompt = truncate_notification(prompt, 80)
            return [
                [
                    match_id,
                    f"Ask Assistant (fast): {display_prompt}",
                    "utilities-terminal",
                    100,
                    1.0,
                    {
                        "subtext": Variant(
                            "s",
                            "Local Ling-3.0-tiny via 127.0.0.1:8787",
                        ),
                        "actions": Variant("as", ["run-primary", "open-console"]),
                    },
                ],
                [
                    "open-console",
                    "Open Local Assistant Web UI",
                    "internet-web-browser",
                    100,
                    0.7,
                    {
                        "subtext": Variant("s", f"{self.config.daemon_base_url}/"),
                    },
                ],
            ]

        return []

    @method()
    def Match(self, query: "s") -> "a(sssida{sv})":  # noqa: F722, F821
        """D-Bus method: match 'ai' / 'ai <prompt>'."""
        return self.match_query(query)

    def run_match(self, match_id: str, action_id: str) -> None:
        """Dispatch selected KRunner match without blocking the D-Bus loop."""
        if match_id == "open-console" or action_id == "open-console":
            self._open_url(f"{self.config.daemon_base_url}/")
            return

        if match_id.startswith("ask:"):
            prompt = self._query_cache.get(match_id)
            if not prompt:
                self._notify(
                    "Assistant Agent",
                    "Query expired from KRunner cache; please re-run your query.",
                    urgency="normal",
                    timeout_ms=6000,
                )
                return
            profile = "primary" if action_id == "run-primary" else "fast"
            task = asyncio.get_running_loop().create_task(self.execute_ask(prompt, profile))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

    @method()
    def Run(self, matchId: "s", actionId: "s"):  # noqa: F821
        """D-Bus method: dispatch selected KRunner match."""
        self.run_match(matchId, actionId)

    async def execute_ask(self, prompt: str, model_profile: str) -> None:
        """Query the local daemon and surface the outcome via desktop notification."""
        self._notify(
            "Assistant thinking...",
            f"Profile '{model_profile}': {truncate_notification(prompt, 120)}",
            urgency="low",
            timeout_ms=3000,
        )
        try:
            result = await self.daemon_client.ask(prompt, model_profile=model_profile)
        except DaemonClientError as exc:
            self._notify(
                "Assistant Error",
                str(exc),
                urgency="critical",
                timeout_ms=10000,
            )
            return
        except Exception as exc:
            self._notify(
                "Assistant Error",
                f"Unexpected KRunner error: {exc}",
                urgency="critical",
                timeout_ms=10000,
            )
            return

        status = result.get("status")
        if status == "awaiting_approval":
            pending = result.get("pending_approvals") or []
            tool_name = (
                str(pending[0].get("tool_name"))
                if pending and isinstance(pending[0], dict)
                else "unknown_tool"
            )
            self._notify(
                "Assistant Approval Required",
                (
                    f"Approval required: {tool_name}. "
                    f"Open {self.config.daemon_base_url}/ to review & approve."
                ),
                urgency="normal",
                timeout_ms=12000,
            )
            return

        assistant_msg: dict[str, Any] = result.get("assistant_message") or {}
        reply = str(assistant_msg.get("content") or "").strip()
        self._notify(
            f"Assistant ({model_profile})",
            reply or "(Completed with empty reply)",
            urgency="normal",
            timeout_ms=12000,
        )

    async def shutdown(self) -> None:
        """Cancel any in-flight background ask tasks cleanly."""
        for task in list(self._tasks):
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
