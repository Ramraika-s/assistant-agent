"""Kernel SO_PEERCRED authentication and dual-listener UDS runner for local IPC."""

from __future__ import annotations

import asyncio
import logging
import os
import signal
import socket
import stat
import struct
from collections.abc import Awaitable, Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import uvicorn
from uvicorn.protocols.http.h11_impl import H11Protocol
from uvicorn.protocols.websockets.websockets_sansio_impl import WebSocketsSansIOProtocol

logger = logging.getLogger(__name__)

_SO_PEERCRED_STRUCT = struct.Struct("3i")  # (pid, uid, gid)
_UDS_PEER_UID_KEY = "uds_peer_uid"
_UDS_PEER_PID_KEY = "uds_peer_pid"
_UDS_PEER_GID_KEY = "uds_peer_gid"


@dataclass(frozen=True, slots=True)
class PeerCredentials:
    """Linux kernel-verified credentials from SO_PEERCRED."""

    pid: int
    uid: int
    gid: int


def read_so_peercred(sock: Any) -> PeerCredentials | None:
    """Read Linux SO_PEERCRED (pid, uid, gid) from a connected AF_UNIX socket."""
    if sock is None:
        return None
    try:
        if sock.family != socket.AF_UNIX:
            return None
        raw = sock.getsockopt(
            socket.SOL_SOCKET,
            socket.SO_PEERCRED,
            _SO_PEERCRED_STRUCT.size,
        )
    except (AttributeError, OSError, ValueError):
        return None
    if len(raw) != _SO_PEERCRED_STRUCT.size:
        return None
    pid, uid, gid = _SO_PEERCRED_STRUCT.unpack(raw)
    return PeerCredentials(pid=pid, uid=uid, gid=gid)


def verify_uds_peer_cred(
    sock: Any,
    *,
    expected_uid: int | None = None,
    peercred_reader: Callable[[Any], PeerCredentials | None] = read_so_peercred,
) -> PeerCredentials | None:
    """Return peer credentials only if SO_PEERCRED matches expected_uid (default: current UID)."""
    target_uid = os.getuid() if expected_uid is None else expected_uid
    creds = peercred_reader(sock)
    if creds is None:
        return None
    if creds.uid != target_uid:
        return None
    return creds


def is_trusted_uds_scope(
    scope: Mapping[str, Any],
    *,
    expected_uid: int | None = None,
) -> bool:
    """Return True iff server-side UDS transport tagged a matching kernel-verified UID."""
    target_uid = os.getuid() if expected_uid is None else expected_uid
    peer_uid = scope.get(_UDS_PEER_UID_KEY)
    return isinstance(peer_uid, int) and not isinstance(peer_uid, bool) and peer_uid == target_uid


def _wrap_app_with_peer_cred(
    base_app: Any,
    creds: PeerCredentials,
) -> Any:
    async def _wrapped(
        scope: dict[str, Any],
        receive: Callable[[], Awaitable[dict[str, Any]]],
        send: Callable[[dict[str, Any]], Awaitable[None]],
    ) -> Any:
        if scope.get("type") in {"http", "websocket"}:
            tagged = dict(scope)
            tagged[_UDS_PEER_UID_KEY] = creds.uid
            tagged[_UDS_PEER_PID_KEY] = creds.pid
            tagged[_UDS_PEER_GID_KEY] = creds.gid
            return await base_app(tagged, receive, send)
        return await base_app(scope, receive, send)

    return _wrapped


def build_peercred_http_protocol_class(
    *,
    expected_uid: int | None = None,
    peercred_reader: Callable[[Any], PeerCredentials | None] = read_so_peercred,
) -> type[H11Protocol]:
    """Build a Uvicorn H11Protocol subclass enforcing SO_PEERCRED on UDS connections."""
    target_uid = os.getuid() if expected_uid is None else expected_uid

    class _PeerCredH11Protocol(H11Protocol):
        _peer_rejected: bool = False

        def connection_made(self, transport: asyncio.Transport) -> None:  # type: ignore[override]
            sock = transport.get_extra_info("socket")
            creds = verify_uds_peer_cred(
                sock,
                expected_uid=target_uid,
                peercred_reader=peercred_reader,
            )
            if creds is None:
                self._peer_rejected = True
                logger.warning("Rejected unauthorized UDS HTTP connection (SO_PEERCRED mismatch)")
                transport.close()
                return
            self._peer_rejected = False
            super().connection_made(transport)
            self.app = _wrap_app_with_peer_cred(self.app, creds)

        def data_received(self, data: bytes) -> None:
            if self._peer_rejected:
                return
            super().data_received(data)

    return _PeerCredH11Protocol


def build_peercred_ws_protocol_class(
    *,
    expected_uid: int | None = None,
    peercred_reader: Callable[[Any], PeerCredentials | None] = read_so_peercred,
) -> type[WebSocketsSansIOProtocol]:
    """Build a Uvicorn WebSocket protocol subclass enforcing SO_PEERCRED on UDS connections."""
    target_uid = os.getuid() if expected_uid is None else expected_uid

    class _PeerCredWebSocketProtocol(WebSocketsSansIOProtocol):
        _peer_rejected: bool = False

        def connection_made(self, transport: asyncio.BaseTransport) -> None:
            sock = transport.get_extra_info("socket")
            creds = verify_uds_peer_cred(
                sock,
                expected_uid=target_uid,
                peercred_reader=peercred_reader,
            )
            if creds is None:
                self._peer_rejected = True
                logger.warning(
                    "Rejected unauthorized UDS WebSocket connection (SO_PEERCRED mismatch)"
                )
                transport.close()
                return
            self._peer_rejected = False
            super().connection_made(transport)
            self.app = _wrap_app_with_peer_cred(self.app, creds)

        def data_received(self, data: bytes) -> None:
            if self._peer_rejected:
                return
            super().data_received(data)

    return _PeerCredWebSocketProtocol


def prepare_and_bind_uds(sock_path: Path) -> socket.socket:
    """Create 0700 parent dir, unlink stale socket, bind AF_UNIX socket, and chmod 0600."""
    resolved = sock_path.resolve(strict=False)
    parent = resolved.parent
    parent.mkdir(parents=True, exist_ok=True)
    os.chmod(parent, 0o700)

    if resolved.exists() or resolved.is_symlink():
        st = resolved.lstat()
        if not stat.S_ISSOCK(st.st_mode):
            raise RuntimeError(f"Refusing to unlink non-socket path at IPC socket: {resolved}")
        resolved.unlink()

    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        sock.bind(str(resolved))
        os.chmod(resolved, 0o600)
        sock.listen(128)
        sock.setblocking(False)
    except Exception:
        sock.close()
        with suppress(OSError):
            resolved.unlink(missing_ok=True)
        raise
    return sock


def resolve_ipc_socket_path(sock_path: Path | str, *, repo_root: Path) -> Path:
    """Resolve IPC socket path relative to repo_root when relative."""
    env_override = os.environ.get("ASSISTANT_IPC_SOCK", "").strip()
    candidate = Path(env_override) if env_override else Path(sock_path)
    if candidate.is_absolute():
        return candidate.resolve(strict=False)
    return (repo_root / candidate).resolve(strict=False)


class _NoSignalServer(uvicorn.Server):
    """Uvicorn server whose shutdown is coordinated by run_dual_servers."""

    def install_signal_handlers(self) -> None:  # pragma: no cover - trivial override
        return


def create_uds_uvicorn_server(
    app: Any,
    *,
    log_level: str = "info",
    expected_uid: int | None = None,
    peercred_reader: Callable[[Any], PeerCredentials | None] = read_so_peercred,
) -> uvicorn.Server:
    """Create a Uvicorn Server serving `app` over UDS with lifespan='off' and SO_PEERCRED auth."""
    http_cls = build_peercred_http_protocol_class(
        expected_uid=expected_uid,
        peercred_reader=peercred_reader,
    )
    ws_cls = build_peercred_ws_protocol_class(
        expected_uid=expected_uid,
        peercred_reader=peercred_reader,
    )
    config = uvicorn.Config(
        app,
        lifespan="off",
        http=http_cls,  # type: ignore[arg-type]
        ws=ws_cls,  # type: ignore[arg-type]
        log_level=log_level,
        access_log=False,
    )
    return _NoSignalServer(config)


async def run_dual_servers(
    app: Any,
    *,
    tcp_host: str,
    tcp_port: int,
    uds_path: Path,
    log_level: str = "info",
    expected_uid: int | None = None,
    peercred_reader: Callable[[Any], PeerCredentials | None] = read_so_peercred,
    install_signals: bool = True,
    tcp_socket: socket.socket | None = None,
    on_ready: Callable[[uvicorn.Server, uvicorn.Server], None] | None = None,
) -> None:
    """Run primary loopback TCP server (full lifespan) + secondary UDS server (lifespan='off')."""
    tcp_config = uvicorn.Config(
        app,
        host=tcp_host,
        port=tcp_port,
        log_level=log_level,
    )
    tcp_server = _NoSignalServer(tcp_config)
    uds_server = create_uds_uvicorn_server(
        app,
        log_level=log_level,
        expected_uid=expected_uid,
        peercred_reader=peercred_reader,
    )

    uds_sock = prepare_and_bind_uds(uds_path)
    resolved_uds = uds_path.resolve(strict=False)

    loop = asyncio.get_running_loop()
    installed_sigs: list[signal.Signals] = []

    def _trigger_shutdown() -> None:
        tcp_server.should_exit = True
        uds_server.should_exit = True

    if install_signals:
        for sig in (signal.SIGINT, signal.SIGTERM):
            with suppress(NotImplementedError, RuntimeError):
                loop.add_signal_handler(sig, _trigger_shutdown)
                installed_sigs.append(sig)

    try:
        tcp_sockets = [tcp_socket] if tcp_socket is not None else None
        tcp_task = asyncio.create_task(tcp_server.serve(sockets=tcp_sockets))
        # Wait for primary TCP server startup (lifespan runs ONLY here) before exposing UDS traffic.
        while not tcp_server.started and not tcp_task.done():
            await asyncio.sleep(0.01)
        if tcp_task.done():
            await tcp_task
            return

        uds_task = asyncio.create_task(uds_server.serve(sockets=[uds_sock]))
        while not uds_server.started and not uds_task.done():
            await asyncio.sleep(0.01)

        if on_ready is not None:
            on_ready(tcp_server, uds_server)

        done, pending = await asyncio.wait(
            {tcp_task, uds_task},
            return_when=asyncio.FIRST_COMPLETED,
        )
        _trigger_shutdown()
        for task in pending:
            with suppress(asyncio.CancelledError):
                await task
        for task in done:
            await task
    finally:
        for sig in installed_sigs:
            with suppress(NotImplementedError, RuntimeError):
                loop.remove_signal_handler(sig)
        with suppress(OSError):
            uds_sock.close()
        with suppress(OSError):
            resolved_uds.unlink(missing_ok=True)
