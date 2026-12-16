"""Plasma 6 StatusNotifierItem (org.kde.StatusNotifierItem) & DBusMenu interfaces."""

import contextlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from dbus_fast import Message, MessageType, Variant
from dbus_fast.aio import MessageBus
from dbus_fast.service import PropertyAccess, ServiceInterface, dbus_property, method, signal

from .notifications import open_console_url

TRAY_BUS_NAME = "org.assistantagent.Tray"
SNI_OBJECT_PATH = "/StatusNotifierItem"
SNI_INTERFACE = "org.kde.StatusNotifierItem"
MENU_OBJECT_PATH = "/MenuBar"
MENU_INTERFACE = "com.canonical.dbusmenu"

WATCHER_BUS_NAME = "org.kde.StatusNotifierWatcher"
WATCHER_OBJECT_PATH = "/StatusNotifierWatcher"
WATCHER_INTERFACE = "org.kde.StatusNotifierWatcher"

OpenUrlFn = Callable[[str], None]
RefreshFn = Callable[[], Awaitable[Any]]


@dataclass(frozen=True, slots=True)
class TraySnapshot:
    """Normalized daemon health & pending approval state for the KDE tray icon."""

    daemon_ok: bool
    llm_reachable: bool
    mcp_count: int
    pending_count: int
    daemon_base_url: str = "http://127.0.0.1:8787"

    @property
    def status(self) -> str:
        """Return StatusNotifierItem Status ('Active' or 'NeedsAttention')."""
        if self.daemon_ok and self.pending_count == 0:
            return "Active"
        return "NeedsAttention"

    @property
    def icon_name(self) -> str:
        """Return freedesktop icon name reflecting current daemon/approval state."""
        if not self.daemon_ok:
            return "network-offline"
        if self.pending_count > 0:
            return "dialog-warning"
        return "utilities-terminal"

    @property
    def status_line(self) -> str:
        """Return concise status summary for tooltip and disabled menu header."""
        if not self.daemon_ok:
            return f"Daemon: Offline ({self.daemon_base_url})"
        llm_state = "OK" if self.llm_reachable else "Down"
        return (
            f"Daemon: OK | LLM: {llm_state} | {self.mcp_count} MCPs | Pending: {self.pending_count}"
        )


class DBusMenuInterface(ServiceInterface):
    """Minimal com.canonical.dbusmenu interface for Plasma 6 tray context menu."""

    def __init__(
        self,
        *,
        daemon_base_url: str = "http://127.0.0.1:8787",
        open_url_fn: OpenUrlFn = open_console_url,
        on_refresh: RefreshFn | None = None,
    ) -> None:
        super().__init__(MENU_INTERFACE)
        self._daemon_base_url = daemon_base_url.rstrip("/")
        self._open_url = open_url_fn
        self._on_refresh = on_refresh
        self._revision = 1
        self._status_label = f"Daemon: Connecting ({self._daemon_base_url})"

    @dbus_property(access=PropertyAccess.READ)
    def Version(self) -> "u":  # noqa: F821
        return 3

    @dbus_property(access=PropertyAccess.READ)
    def TextDirection(self) -> "s":  # noqa: F821
        return "ltr"

    @dbus_property(access=PropertyAccess.READ)
    def Status(self) -> "s":  # noqa: F821
        return "normal"

    @dbus_property(access=PropertyAccess.READ)
    def IconThemePath(self) -> "as":  # noqa: F722, F821
        return []

    def _menu_items(self) -> list[Any]:
        return [
            Variant(
                "(ia{sv}av)",
                [
                    1,
                    {
                        "label": Variant("s", self._status_label),
                        "enabled": Variant("b", False),
                    },
                    [],
                ],
            ),
            Variant(
                "(ia{sv}av)",
                [
                    2,
                    {
                        "label": Variant("s", f"Open Web UI ({self._daemon_base_url})"),
                        "icon-name": Variant("s", "internet-web-browser"),
                        "enabled": Variant("b", True),
                    },
                    [],
                ],
            ),
            Variant(
                "(ia{sv}av)",
                [
                    3,
                    {
                        "label": Variant("s", "Refresh Status"),
                        "icon-name": Variant("s", "view-refresh"),
                        "enabled": Variant("b", True),
                    },
                    [],
                ],
            ),
        ]

    def get_layout_data(self, parent_id: int) -> list[Any]:
        """Build the dbusmenu layout tuple (revision, root_node)."""
        children = self._menu_items() if parent_id == 0 else []
        root_props = {"children-display": Variant("s", "submenu")}
        return [self._revision, [parent_id, root_props, children]]

    @method()
    def GetLayout(
        self,
        parentId: "i",  # noqa: F821
        recursionDepth: "i",  # noqa: F821
        propertyNames: "as",  # noqa: F722, F821
    ) -> "u(ia{sv}av)":  # noqa: F722, F821
        del recursionDepth, propertyNames
        return self.get_layout_data(parentId)

    @method()
    def GetGroupProperties(
        self,
        ids: "ai",  # noqa: F821
        propertyNames: "as",  # noqa: F722, F821
    ) -> "a(ia{sv})":  # noqa: F722, F821
        del propertyNames
        items = {
            1: {"label": Variant("s", self._status_label), "enabled": Variant("b", False)},
            2: {
                "label": Variant("s", f"Open Web UI ({self._daemon_base_url})"),
                "enabled": Variant("b", True),
            },
            3: {"label": Variant("s", "Refresh Status"), "enabled": Variant("b", True)},
        }
        return [[item_id, items[item_id]] for item_id in ids if item_id in items]

    @method()
    def GetProperty(self, id: "i", name: "s") -> "v":  # noqa: F821
        if id == 1 and name == "label":
            return Variant("s", self._status_label)
        return Variant("s", "")

    def handle_event(self, item_id: int, event_id: str) -> None:
        """Handle dbusmenu click events cleanly."""
        if event_id != "clicked":
            return
        if item_id == 2:
            self._open_url(f"{self._daemon_base_url}/")
        elif item_id == 3 and self._on_refresh is not None:
            import asyncio

            asyncio.get_running_loop().create_task(self._on_refresh())

    @method()
    def Event(
        self,
        id: "i",  # noqa: F821
        eventId: "s",  # noqa: F821
        data: "v",  # noqa: F821
        timestamp: "u",  # noqa: F821
    ):
        del data, timestamp
        self.handle_event(id, eventId)

    @method()
    def AboutToShow(self, id: "i") -> "b":  # noqa: F821
        del id
        return False

    @signal()
    def LayoutUpdated(self, revision: "u", parent: "i") -> "ui":  # noqa: F821
        return [revision, parent]

    def update_status_label(self, label: str) -> bool:
        """Update the disabled header label and emit LayoutUpdated if changed."""
        if label == self._status_label:
            return False
        self._status_label = label
        self._revision += 1
        with contextlib.suppress(Exception):
            self.LayoutUpdated(self._revision, 0)
        return True


class StatusNotifierItemInterface(ServiceInterface):
    """KDE Plasma 6 org.kde.StatusNotifierItem interface."""

    def __init__(
        self,
        *,
        daemon_base_url: str = "http://127.0.0.1:8787",
        open_url_fn: OpenUrlFn = open_console_url,
    ) -> None:
        super().__init__(SNI_INTERFACE)
        self._daemon_base_url = daemon_base_url.rstrip("/")
        self._open_url = open_url_fn
        self._snapshot = TraySnapshot(
            daemon_ok=False,
            llm_reachable=False,
            mcp_count=0,
            pending_count=0,
            daemon_base_url=self._daemon_base_url,
        )

    @property
    def snapshot(self) -> TraySnapshot:
        return self._snapshot

    @dbus_property(access=PropertyAccess.READ)
    def Category(self) -> "s":  # noqa: F821
        return "ApplicationStatus"

    @dbus_property(access=PropertyAccess.READ)
    def Id(self) -> "s":  # noqa: F821
        return "assistant-agent"

    @dbus_property(access=PropertyAccess.READ)
    def Title(self) -> "s":  # noqa: F821
        return "Local Assistant Agent"

    @dbus_property(access=PropertyAccess.READ)
    def Status(self) -> "s":  # noqa: F821
        return self._snapshot.status

    @dbus_property(access=PropertyAccess.READ)
    def WindowId(self) -> "i":  # noqa: F821
        return 0

    @dbus_property(access=PropertyAccess.READ)
    def IconName(self) -> "s":  # noqa: F821
        return self._snapshot.icon_name

    @dbus_property(access=PropertyAccess.READ)
    def IconPixmap(self) -> "a(iiay)":  # noqa: F821
        return []

    @dbus_property(access=PropertyAccess.READ)
    def OverlayIconName(self) -> "s":  # noqa: F821
        return ""

    @dbus_property(access=PropertyAccess.READ)
    def AttentionIconName(self) -> "s":  # noqa: F821
        return "dialog-warning"

    @dbus_property(access=PropertyAccess.READ)
    def ToolTip(self) -> "(sa(iiay)ss)":  # noqa: F722, F821
        return [
            self._snapshot.icon_name,
            [],
            "Local Assistant Agent",
            self._snapshot.status_line,
        ]

    @dbus_property(access=PropertyAccess.READ)
    def Menu(self) -> "o":  # noqa: F821
        return MENU_OBJECT_PATH

    @dbus_property(access=PropertyAccess.READ)
    def ItemIsMenu(self) -> "b":  # noqa: F821
        return False

    def handle_activate(self) -> None:
        """Open the local Web UI when the tray icon is clicked."""
        self._open_url(f"{self._daemon_base_url}/")

    @method()
    def Activate(self, x: "i", y: "i"):  # noqa: F821
        del x, y
        self.handle_activate()

    @method()
    def SecondaryActivate(self, x: "i", y: "i"):  # noqa: F821
        del x, y
        self.handle_activate()

    @method()
    def ContextMenu(self, x: "i", y: "i"):  # noqa: F821
        del x, y

    @method()
    def Scroll(self, delta: "i", orientation: "s"):  # noqa: F821
        del delta, orientation

    @signal()
    def NewIcon(self):
        return None

    @signal()
    def NewStatus(self, status: "s") -> "s":  # noqa: F821
        return status

    @signal()
    def NewToolTip(self):
        return None

    def update_snapshot(self, new_snapshot: TraySnapshot) -> bool:
        """Update tray state and emit SNI signals whenever state changes."""
        if new_snapshot == self._snapshot:
            return False
        prev = self._snapshot
        self._snapshot = new_snapshot
        try:
            if new_snapshot.icon_name != prev.icon_name:
                self.NewIcon()
            if new_snapshot.status != prev.status:
                self.NewStatus(new_snapshot.status)
            if new_snapshot.status_line != prev.status_line:
                self.NewToolTip()
        except Exception:
            pass
        return True


async def register_with_watcher(
    bus: MessageBus,
    service_name: str = TRAY_BUS_NAME,
) -> bool:
    """Register this StatusNotifierItem with KDE's StatusNotifierWatcher if available."""
    try:
        reply = await bus.call(
            Message(
                destination=WATCHER_BUS_NAME,
                path=WATCHER_OBJECT_PATH,
                interface=WATCHER_INTERFACE,
                member="RegisterStatusNotifierItem",
                signature="s",
                body=[service_name],
            )
        )
        return reply.message_type != MessageType.ERROR
    except Exception:
        return False
