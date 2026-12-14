"""Connections to the server under test.

Each connection runs in its own task (an "actor"): it opens the SDK transport (stdio or Streamable
HTTP), builds a `ClientSession` on a `JSONRPCDispatcher` we own, runs the `initialize` handshake, then
parks until it is closed. Checks talk to it through `Connection.request`, which sends raw JSON-RPC
through the dispatcher so a probe can carry any params, and turns every outcome (result, error,
timeout, closed connection) into a `Reply`.

Keeping the transport inside one task means its cancel scopes are entered and exited in the same task,
whatever the checks do, and a crashed stdio server can be replaced by a fresh process (`ServerLink`).
"""

from __future__ import annotations

import os
import tempfile
import time
from collections.abc import Mapping
from contextlib import AbstractAsyncContextManager, AsyncExitStack
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar, TextIO

import anyio
import anyio.abc
import httpx2
from mcp import types
from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.dispatcher import CallOptions
from mcp.shared.exceptions import MCPError
from mcp.shared.jsonrpc_dispatcher import JSONRPCDispatcher
from pydantic import ValidationError

from mcp_testkit._version import __version__
from mcp_testkit.config import Config, Timeouts

CLIENT_INFO = types.Implementation(name="mcp-testkit", version=__version__)
PROTOCOL_VERSION_HEADER = "MCP-Protocol-Version"


@dataclass(frozen=True)
class StdioTarget:
    """A server the testkit starts itself and talks to over stdin/stdout."""

    command: list[str]
    env: Mapping[str, str] = field(default_factory=dict)
    cwd: str | None = None
    inherit_env: bool = True
    transport: ClassVar[str] = "stdio"
    restartable: ClassVar[bool] = True

    def describe(self) -> dict[str, Any]:
        return {"transport": self.transport, "command": list(self.command)}


@dataclass(frozen=True)
class HttpTarget:
    """A running server reached over Streamable HTTP. Header values are never written to reports."""

    url: str
    headers: Mapping[str, str] = field(default_factory=dict)
    transport: ClassVar[str] = "http"
    restartable: ClassVar[bool] = False

    def describe(self) -> dict[str, Any]:
        return {"transport": self.transport, "url": self.url}


Target = StdioTarget | HttpTarget


class ConnectError(Exception):
    """The server could not be started or reached, or did not complete the handshake."""


class ServerGone(Exception):
    """The server is gone and cannot be replaced (HTTP target, restart limit, or a failed restart)."""


@dataclass
class Reply:
    """What came back for one request."""

    method: str
    elapsed_s: float
    result: dict[str, Any] | None = None
    code: int | None = None
    message: str | None = None
    data: Any = None
    timed_out: bool = False
    closed: bool = False
    timeout_s: float | None = None

    @property
    def ok(self) -> bool:
        return self.result is not None

    @property
    def is_rpc_error(self) -> bool:
        return self.code is not None

    def short(self) -> str:
        if self.closed:
            return "the connection closed before an answer arrived"
        if self.timed_out:
            return f"no answer within {self.timeout_s:g} s"
        if self.code is not None:
            return f"JSON-RPC error {self.code}: {self.message}"
        return "a result"


@dataclass
class WireLog:
    """Lines on a stdio server's stdout that were not JSON-RPC messages, over every connection of a run."""

    count: int = 0
    samples: list[str] = field(default_factory=list)

    def record(self, exc: Exception) -> None:
        self.count += 1
        text = _offending_text(exc)
        if len(self.samples) < 5 and text not in self.samples:
            self.samples.append(text)


def _offending_text(exc: Exception) -> str:
    if isinstance(exc, ValidationError):
        for error in exc.errors():
            value = error.get("input")
            if isinstance(value, str):
                return value[:200]
    text = str(exc).strip().splitlines()
    return text[0][:200] if text else type(exc).__name__


class Connection:
    """One session with the server, served by its own task."""

    def __init__(self, target: Target, timeouts: Timeouts, wire: WireLog, *, initialize: bool = True) -> None:
        self.target = target
        self.timeouts = timeouts
        self.wire = wire
        self.initialize = initialize
        self.init: types.InitializeResult | None = None
        self.session: ClientSession | None = None
        self.dead = False
        self._dispatcher: JSONRPCDispatcher | None = None
        self._stop = anyio.Event()
        self._done = anyio.Event()
        self._stderr_path: Path | None = None
        self._stderr_file: TextIO | None = None

    async def start(self, task_group: anyio.abc.TaskGroup) -> None:
        """Open the transport and run the handshake. Raises ConnectError with a readable reason."""
        await task_group.start(self._serve)

    async def close(self) -> None:
        """Stop the connection and wait for its transport to shut down. Safe to call more than once."""
        self._stop.set()
        with anyio.move_on_after(20):
            await self._done.wait()
        stderr_file, self._stderr_file = self._stderr_file, None
        if stderr_file is not None:
            stderr_file.close()

    def discard_stderr(self) -> None:
        if self._stderr_path is not None:
            self._stderr_path.unlink(missing_ok=True)
            self._stderr_path = None

    async def _serve(self, *, task_status: anyio.abc.TaskStatus[None] = anyio.TASK_STATUS_IGNORED) -> None:
        started = False
        try:
            async with AsyncExitStack() as stack:
                try:
                    read, write = await stack.enter_async_context(self._open_transport(stack))
                    dispatcher: JSONRPCDispatcher = JSONRPCDispatcher(
                        read, write, on_stream_exception=self._on_stream_exception
                    )
                    session = await stack.enter_async_context(
                        ClientSession(dispatcher=dispatcher, client_info=CLIENT_INFO)
                    )
                    if self.initialize:
                        with anyio.fail_after(self.timeouts.connect_s):
                            self.init = await session.initialize()
                except Exception as exc:
                    raise ConnectError(self._explain(exc)) from exc
                self.session, self._dispatcher = session, dispatcher
                started = True
                task_status.started()
                await self._stop.wait()
        except ConnectError:
            if not started:
                raise
        except Exception as exc:
            # Before start: a transport task that failed (an unreachable URL, for example) tears its task
            # group down and surfaces here as an exception group, outside the inner handler.
            if not started:
                raise ConnectError(self._explain(exc)) from exc
            # After start: the server went away while we were parked, or its transport failed on the way out.
        finally:
            self.dead = True
            self._done.set()

    def _open_transport(self, stack: AsyncExitStack) -> AbstractAsyncContextManager[tuple[Any, Any]]:
        if isinstance(self.target, StdioTarget):
            if not self.target.command:
                raise ConnectError("no server command given")
            env = (dict(os.environ) if self.target.inherit_env else {}) | dict(self.target.env)
            fd, name = tempfile.mkstemp(prefix="mcp-testkit-stderr-", suffix=".log")
            os.close(fd)
            self._stderr_path = Path(name)
            # Opened in append mode and kept open for the life of the process, which writes to it directly.
            self._stderr_file = open(name, "a", encoding="utf-8", errors="replace")  # noqa: SIM115
            params = StdioServerParameters(
                command=self.target.command[0],
                args=list(self.target.command[1:]),
                env=env,
                cwd=self.target.cwd,
            )
            return stdio_client(params, errlog=self._stderr_file)
        client = httpx2.AsyncClient(
            headers=dict(self.target.headers), timeout=httpx2.Timeout(30.0, read=300.0)
        )
        stack.push_async_callback(client.aclose)
        return streamable_http_client(self.target.url, http_client=client)

    async def _on_stream_exception(self, exc: Exception) -> None:
        if isinstance(self.target, StdioTarget):
            self.wire.record(exc)

    def _explain(self, exc: BaseException) -> str:
        leaf = _leaf_exception(exc)
        if isinstance(leaf, ConnectError):
            reason = str(leaf)
        elif isinstance(leaf, FileNotFoundError | PermissionError):
            reason = (
                f"could not start the server: {leaf.strerror}: {leaf.filename or self._describe_target()}"
            )
        elif isinstance(leaf, OSError):
            reason = f"could not start the server: {leaf}"
        elif isinstance(leaf, TimeoutError):
            reason = f"the server did not answer initialize within {self.timeouts.connect_s:g} s"
        elif isinstance(leaf, MCPError):
            if leaf.message == "Connection closed":
                reason = "the server closed the connection before answering initialize"
            else:
                reason = f"initialize failed with JSON-RPC error {leaf.code}: {leaf.message}"
        elif isinstance(leaf, httpx2.HTTPError):
            reason = f"could not reach {self._describe_target()}: {leaf}"
        else:
            reason = f"could not connect: {type(leaf).__name__}: {leaf}"
        tail = self.stderr_tail()
        if tail:
            reason += f" (server stderr: {tail[-1]})"
        return reason

    def _describe_target(self) -> str:
        if isinstance(self.target, StdioTarget):
            return " ".join(self.target.command)
        return self.target.url

    @property
    def protocol_version(self) -> str:
        return self.init.protocol_version if self.init is not None else types.LATEST_PROTOCOL_VERSION

    async def request(
        self,
        method: str,
        params: Mapping[str, Any] | None = None,
        *,
        timeout: float,
        cancel_on_abandon: bool = True,
    ) -> Reply:
        """Send one JSON-RPC request. Never raises for server behavior; every outcome is a Reply."""
        dispatcher = self._dispatcher
        if dispatcher is None or self.dead:
            return Reply(method, 0.0, closed=True)
        opts: CallOptions = {"timeout": timeout, "cancel_on_abandon": cancel_on_abandon}
        if isinstance(self.target, HttpTarget) and self.init is not None:
            opts["headers"] = {PROTOCOL_VERSION_HEADER: self.init.protocol_version}
        started = time.perf_counter()
        try:
            result = await dispatcher.send_raw_request(method, params, opts)
        except MCPError as exc:
            elapsed = time.perf_counter() - started
            if exc.code == types.REQUEST_TIMEOUT and exc.message == f"Request {method!r} timed out":
                return Reply(method, elapsed, timed_out=True, timeout_s=timeout)
            if exc.code == types.CONNECTION_CLOSED and exc.message == "Connection closed":
                self.dead = True
                return Reply(method, elapsed, closed=True)
            return Reply(method, elapsed, code=exc.code, message=exc.message, data=exc.data)
        except (anyio.ClosedResourceError, anyio.BrokenResourceError, httpx2.TransportError, OSError):
            self.dead = True
            return Reply(method, time.perf_counter() - started, closed=True)
        return Reply(method, time.perf_counter() - started, result=result)

    async def ping(self, timeout: float) -> Reply:
        return await self.request("ping", None, timeout=timeout, cancel_on_abandon=False)

    async def request_watched(
        self,
        method: str,
        params: Mapping[str, Any] | None,
        *,
        timeout: float,
        ping_timeout: float,
        watch_after: float = 0.25,
        watch_every: float = 1.0,
    ) -> Reply:
        """Like `request`, but pings the server while waiting, so a crash is seen at once.

        A stdio server whose handler crashed may linger until its stdin is written to; the watchdog's
        ping does that, and the closed connection resolves the pending call at once, not at its timeout.
        """
        outcome: list[Reply] = []
        async with anyio.create_task_group() as tg:

            async def call() -> None:
                outcome.append(await self.request(method, params, timeout=timeout))
                tg.cancel_scope.cancel()

            async def watchdog() -> None:
                await anyio.sleep(watch_after)
                while not self.dead:
                    await self.ping(ping_timeout)
                    await anyio.sleep(watch_every)

            tg.start_soon(call)
            tg.start_soon(watchdog)
        return outcome[0]

    def stderr_tail(self, lines: int = 3) -> list[str]:
        """The last non-empty lines the server wrote to stderr (stdio targets only)."""
        if self._stderr_path is None:
            return []
        if self._stderr_file is not None:
            self._stderr_file.flush()
        try:
            text = self._stderr_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return []
        return [line.strip() for line in text.splitlines() if line.strip()][-lines:]


def _leaf_exception(exc: BaseException) -> BaseException:
    """The innermost useful exception: unwrap ConnectError causes and single-member exception groups."""
    current = exc
    for _ in range(10):
        if isinstance(current, ConnectError) and current.__cause__ is not None:
            current = current.__cause__
        elif isinstance(current, BaseExceptionGroup) and current.exceptions:
            current = current.exceptions[0]
        else:
            break
    return current


class _Pending:
    """A connection being opened in the background."""

    def __init__(self) -> None:
        self.done = anyio.Event()
        self.connection: Connection | None = None
        self.error: str | None = None


class ServerLink:
    """The run's view of the server: one live connection, replaced by a fresh process after a stdio crash.

    Starting a server process can take seconds (most of it Python imports), so the link overlaps that cost:
    the side connection for the `server/discover` probe opens next to the main one, dead processes are closed
    in the background, and after a crash one spare process is kept warm so later restarts are instant.
    """

    def __init__(
        self, target: Target, config: Config, wire: WireLog, task_group: anyio.abc.TaskGroup
    ) -> None:
        self.target = target
        self.config = config
        self.wire = wire
        self.task_group = task_group
        self.restarts = 0
        self.current: Connection | None = None
        self._retired: list[Connection] = []
        self._spare: _Pending | None = None
        self._side: _Pending | None = None

    async def connect(self) -> Connection:
        connection = await self._open(initialize=True)
        self.current = connection
        return connection

    async def _open(self, *, initialize: bool) -> Connection:
        connection = Connection(self.target, self.config.timeouts, self.wire, initialize=initialize)
        try:
            await connection.start(self.task_group)
        except BaseException:
            await connection.close()
            connection.discard_stderr()
            raise
        return connection

    def _open_in_background(self, *, initialize: bool) -> _Pending:
        pending = _Pending()

        async def opener() -> None:
            try:
                pending.connection = await self._open(initialize=initialize)
            except Exception as exc:
                pending.error = str(exc)
            finally:
                pending.done.set()

        self.task_group.start_soon(opener)
        return pending

    async def live(self) -> Connection:
        """The current connection, or a new one when the server died since the last request."""
        if self.current is not None and not self.current.dead:
            return self.current
        return await self.restart("the server process ended")

    async def restart(self, reason: str) -> Connection:
        if not self.target.restartable:
            raise ServerGone(f"{reason}; an HTTP server is not restarted by the testkit")
        if self.restarts >= self.config.run.max_restarts:
            raise ServerGone(f"{reason}; the limit of {self.config.run.max_restarts} restarts is reached")
        if self.current is not None:
            self.retire(self.current)
            self.current = None
        self.restarts += 1
        connection = await self._take(self._spare)
        self._spare = None
        if connection is None:
            try:
                connection = await self._open(initialize=True)
            except ConnectError as exc:
                raise ServerGone(f"{reason}; the restart failed: {exc}") from exc
        self.current = connection
        if self.restarts < self.config.run.max_restarts:
            # A server that crashed once tends to crash again: keep the next process ready.
            self._spare = self._open_in_background(initialize=True)
        return connection

    async def _take(self, pending: _Pending | None) -> Connection | None:
        if pending is None:
            return None
        await pending.done.wait()
        connection = pending.connection
        if connection is not None and connection.dead:
            self.retire(connection)
            return None
        return connection

    def prepare_side_connection(self) -> None:
        """Start opening a second connection, without a handshake, for the `server/discover` probe."""
        if self._side is None:
            self._side = self._open_in_background(initialize=False)

    async def take_side_connection(self) -> Connection:
        """The second connection; the caller hands it back with `retire`. Raises ConnectError."""
        self.prepare_side_connection()
        pending, self._side = self._side, None
        connection = await self._take(pending)
        if connection is None:
            raise ConnectError(
                pending.error if pending is not None and pending.error else "no second connection"
            )
        return connection

    def retire(self, connection: Connection) -> None:
        """Close a connection in the background; `close` waits for it."""
        self._retired.append(connection)
        self.task_group.start_soon(connection.close)

    async def close(self) -> None:
        if self.current is not None:
            self.retire(self.current)
            self.current = None
        for pending in (self._spare, self._side):
            connection = await self._take(pending)
            if connection is not None:
                self.retire(connection)
        self._spare = self._side = None
        for connection in self._retired:
            await connection.close()
            connection.discard_stderr()
        self._retired.clear()
