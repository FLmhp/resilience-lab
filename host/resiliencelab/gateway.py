"""Host-side client for the ResilienceLab ``rl-gateway`` v1 wire protocol.

The client speaks the frozen newline-delimited JSON frames from
:mod:`resiliencelab.contracts` over either a TCP connection (through an SSH
local forward) or a ``--stdio`` child process.  It owns framing (partial and
coalesced reads, the 64 KiB bound), token authentication, idempotent request
retry, cursor-based event polling, event de-duplication and sequence-gap
detection.  It never writes the session token to logs or representations.
"""

from __future__ import annotations

import json
import queue
import re
import socket
import subprocess
import threading
import time
import uuid
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from resiliencelab import contracts

#: Frozen gateway command set; anything else is a protocol violation.
COMMANDS = ("HELLO", "START_RUN", "GET_STATUS", "STOP_RUN", "GET_EVENTS", "PING")

#: TCP port the target gateway binds on its loopback interface.
DEFAULT_GATEWAY_PORT = 8765

#: Largest frame accepted in either direction, including the trailing LF.
MAX_FRAME_BYTES = contracts.MAX_FRAME_BYTES

#: Smallest and largest ``GET_EVENTS`` batch sizes the host will request.
MIN_EVENTS_LIMIT = 1
MAX_EVENTS_LIMIT = 200

#: Default ``GET_EVENTS`` batch size and poll interval (200-500 ms window).
DEFAULT_EVENTS_LIMIT = 200
DEFAULT_POLL_INTERVAL_S = 0.25

#: Default per-read socket timeout in seconds.
DEFAULT_READ_TIMEOUT_S = 10.0

_RECV_CHUNK = 65_536
_UUID_RE = re.compile(contracts.UUID_RE)
_EVENT_KIND_RUN_END = "RUN_END"


class GatewayError(RuntimeError):
    """Base class for host-side gateway failures."""


class GatewayProtocolError(GatewayError):
    """The peer sent bytes or frames that violate the frozen protocol."""


class GatewayConnectionLost(GatewayError):
    """The transport closed or failed while a request was in flight."""


class GatewayTimeout(GatewayConnectionLost):
    """The transport produced no frame before the read deadline."""


class GatewaySessionChanged(GatewayError):
    """A reconnect reached a different gateway process (``boot_id`` changed)."""


class GatewayRemoteError(GatewayError):
    """The gateway answered with a frozen ``ERROR`` frame."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        retryable: bool = False,
        run_id: str | None = None,
    ) -> None:
        """Store the structured error body without any credential material."""
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.retryable = retryable
        self.run_id = run_id


class GatewayUnauthorized(GatewayRemoteError):
    """The gateway rejected the session token with ``UNAUTHORIZED``."""


@dataclass(frozen=True)
class EventsBatch:
    """One fully validated ``GET_EVENTS`` reply.

    Attributes:
        events: Event frames in file order, de-duplicated only by the caller.
        next_cursor: Byte cursor after the last whole line in this batch.
        has_more: ``False`` exactly when the run is terminal and the cursor
            reached the end of the completed events file.
    """

    events: tuple[contracts.EventFrame, ...]
    next_cursor: int
    has_more: bool


class FrameReader:
    """Incremental frame reader with an explicit 64 KiB bound.

    Args:
        recv: Callable returning the next transport bytes, or ``b""`` on EOF.
        read_timeout: Per-read deadline passed to ``recv``.

    Raises:
        GatewayTimeout: The transport produced nothing in time.
        GatewayConnectionLost: The peer closed the connection.
        GatewayProtocolError: A frame needs more than 64 KiB, is not valid
            UTF-8/JSON, or violates a frozen contract model.
    """

    def __init__(
        self,
        recv: Callable[[float], bytes],
        *,
        read_timeout: float = DEFAULT_READ_TIMEOUT_S,
    ) -> None:
        """Initialize an empty buffer around one transport read callable."""
        self._recv = recv
        self._buffer = bytearray()
        self._read_timeout = read_timeout

    def read_frame(self) -> contracts.ProtocolMessage:
        """Return exactly one parsed frame, consuming it from the buffer."""
        while True:
            index = self._buffer.find(b"\n")
            if index >= 0:
                if index + 1 > MAX_FRAME_BYTES:
                    raise GatewayProtocolError(
                        f"gateway frame exceeds {MAX_FRAME_BYTES} bytes including LF"
                    )
                line = bytes(self._buffer[: index + 1])
                del self._buffer[: index + 1]
                return _parse_inbound(line)
            if len(self._buffer) >= MAX_FRAME_BYTES:
                raise GatewayProtocolError(
                    f"gateway frame exceeds {MAX_FRAME_BYTES} bytes including LF"
                )
            chunk = self._recv(self._read_timeout)
            if not chunk:
                raise GatewayConnectionLost("gateway closed the connection")
            self._buffer.extend(chunk)


def _parse_inbound(line: bytes) -> contracts.ProtocolMessage:
    """Parse one raw line and convert contract errors to protocol errors."""
    try:
        return contracts.parse_frame(line)
    except contracts.ContractError as exc:
        raise GatewayProtocolError(f"invalid gateway frame: {exc}") from None


class GatewayTransport(Protocol):
    """Minimal duplex byte transport used by :class:`GatewayClient`."""

    @property
    def name(self) -> str:
        """Short transport label used in reports."""

    def connect(self) -> None:
        """Open the transport; raise :class:`GatewayConnectionLost` on failure."""

    def send(self, data: bytes) -> None:
        """Send all bytes or raise :class:`GatewayConnectionLost`."""

    def read(self, timeout: float) -> bytes:
        """Return available bytes, ``b""`` at EOF; raise on failure/timeout."""

    def close(self) -> None:
        """Close the transport and release local resources."""

    def stderr_tail(self) -> str:
        """Return bounded, possibly empty local transport diagnostics."""


class TcpTransport:
    """TCP transport for a loopback endpoint, normally an SSH local forward."""

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = DEFAULT_GATEWAY_PORT,
        *,
        connect_timeout: float = 5.0,
    ) -> None:
        """Record the endpoint without opening a connection."""
        self._host = host
        self._port = port
        self._connect_timeout = connect_timeout
        self._socket: socket.socket | None = None

    @property
    def name(self) -> str:
        """Return the transport label."""
        return "tcp"

    def __repr__(self) -> str:
        """Describe the endpoint only; no credential can be present."""
        return f"TcpTransport(host={self._host!r}, port={self._port!r})"

    def connect(self) -> None:
        """Open the TCP connection to the gateway endpoint."""
        try:
            sock = socket.create_connection(
                (self._host, self._port), timeout=self._connect_timeout
            )
        except OSError as exc:
            raise GatewayConnectionLost(
                f"cannot connect to gateway at {self._host}:{self._port}: "
                f"{type(exc).__name__}"
            ) from None
        try:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            pass
        self._socket = sock

    def send(self, data: bytes) -> None:
        """Send one complete frame."""
        sock = self._socket
        if sock is None:
            raise GatewayConnectionLost("gateway transport is not connected")
        try:
            sock.sendall(data)
        except OSError as exc:
            self.close()
            raise GatewayConnectionLost(
                f"gateway send failed: {type(exc).__name__}"
            ) from None

    def read(self, timeout: float) -> bytes:
        """Read one chunk or raise the documented transport errors."""
        sock = self._socket
        if sock is None:
            raise GatewayConnectionLost("gateway transport is not connected")
        try:
            sock.settimeout(timeout)
            chunk = sock.recv(_RECV_CHUNK)
        except socket.timeout:
            raise GatewayTimeout("gateway read timed out") from None
        except OSError as exc:
            self.close()
            raise GatewayConnectionLost(
                f"gateway read failed: {type(exc).__name__}"
            ) from None
        if not chunk:
            self.close()
            raise GatewayConnectionLost("gateway closed the connection")
        return chunk

    def close(self) -> None:
        """Close the socket, tolerating repeated calls."""
        sock, self._socket = self._socket, None
        if sock is None:
            return
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            sock.close()
        except OSError:
            pass

    def stderr_tail(self) -> str:
        """Return empty diagnostics; TCP has no local child process."""
        return ""


class StdioTransport:
    """Frame transport over a child process's stdin/stdout (``--stdio`` mode).

    The opening session token is written as the first stdin line.  It is kept
    only in memory, never in argv, and excluded from representations.
    """

    def __init__(
        self,
        argv: Sequence[str],
        *,
        token: str,
        cwd: str | None = None,
        read_timeout: float = DEFAULT_READ_TIMEOUT_S,
        stderr_limit: int = 8192,
    ) -> None:
        """Record the launch command and in-memory session token."""
        self._argv = tuple(str(item) for item in argv)
        self._token = token
        self._cwd = cwd
        self._read_timeout = read_timeout
        self._stderr_limit = stderr_limit
        self._process: subprocess.Popen[bytes] | None = None
        self._chunks: queue.Queue[bytes | None] = queue.Queue()
        self._stderr = bytearray()
        self._stderr_lock = threading.Lock()
        self._threads: list[threading.Thread] = []

    @property
    def name(self) -> str:
        """Return the transport label."""
        return "stdio"

    def __repr__(self) -> str:
        """Show only the executable name; the token stays private."""
        executable = self._argv[0] if self._argv else ""
        return f"StdioTransport(executable={executable!r}, connected={self._process is not None!r})"

    def connect(self) -> None:
        """Start the child, drain stderr, and send the token prelude."""
        if self._process is not None:
            raise GatewayConnectionLost("stdio transport is already connected")
        try:
            process = subprocess.Popen(
                self._argv,
                cwd=self._cwd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                bufsize=0,
                shell=False,
            )
        except OSError as exc:
            raise GatewayConnectionLost(
                f"cannot start gateway stdio process: {type(exc).__name__}"
            ) from None
        self._process = process
        self._start_reader(process.stdout, frame_channel=True)
        self._start_reader(process.stderr, frame_channel=False)
        self.send((self._token + "\n").encode("utf-8"))

    def _start_reader(self, stream: object, *, frame_channel: bool) -> None:
        """Drain one pipe in a daemon thread with a bounded stderr buffer."""
        handle = stream
        if handle is None:  # pragma: no cover - Popen guarantees the pipes
            return

        def pump() -> None:
            try:
                while True:
                    chunk = handle.read(8192)  # type: ignore[attr-defined]
                    if not chunk:
                        break
                    if frame_channel:
                        self._chunks.put(chunk)
                    else:
                        with self._stderr_lock:
                            self._stderr.extend(chunk)
                            excess = len(self._stderr) - self._stderr_limit
                            if excess > 0:
                                del self._stderr[:excess]
            except (OSError, ValueError):
                pass
            finally:
                if frame_channel:
                    self._chunks.put(None)

        thread = threading.Thread(target=pump, name="rl-gateway-stdio", daemon=True)
        thread.start()
        self._threads.append(thread)

    def send(self, data: bytes) -> None:
        """Write one complete frame to the child's stdin."""
        process = self._process
        if process is None or process.stdin is None:
            raise GatewayConnectionLost("gateway stdio transport is not connected")
        try:
            process.stdin.write(data)
            process.stdin.flush()
        except (OSError, ValueError) as exc:
            self.close()
            raise GatewayConnectionLost(
                f"gateway stdio write failed: {type(exc).__name__}"
            ) from None

    def read(self, timeout: float) -> bytes:
        """Read one chunk from the child's stdout."""
        try:
            chunk = self._chunks.get(timeout=timeout or self._read_timeout)
        except queue.Empty:
            raise GatewayTimeout("gateway stdio read timed out") from None
        if chunk is None:
            self.close()
            raise GatewayConnectionLost("gateway stdio process closed stdout")
        return chunk

    def close(self) -> None:
        """Close stdin, then terminate and reap the child."""
        process, self._process = self._process, None
        if process is None:
            return
        try:
            if process.stdin is not None:
                process.stdin.close()
        except (OSError, ValueError):
            pass
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.terminate()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    pass
        for stream in (process.stdout, process.stderr):
            try:
                if stream is not None:
                    stream.close()
            except (OSError, ValueError):
                pass

    def wait(self, timeout: float) -> int | None:
        """Wait for the child to exit and return its status when known."""
        process = self._process
        if process is None:
            return None
        try:
            return process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            return None

    def stderr_tail(self) -> str:
        """Return the bounded stderr tail for scrubbed reporting."""
        with self._stderr_lock:
            return bytes(self._stderr).decode("utf-8", errors="replace")


def _canonical_uuid(value: str, label: str) -> str:
    """Require a canonical lowercase UUID string."""
    if not isinstance(value, str) or not _UUID_RE.fullmatch(value):
        raise ValueError(f"{label} must be a canonical lowercase UUID")
    try:
        parsed = uuid.UUID(value)
    except ValueError as exc:  # pragma: no cover - the regex already guards this
        raise ValueError(f"{label} must be a canonical lowercase UUID") from exc
    if str(parsed) != value:
        raise ValueError(f"{label} must be a canonical lowercase UUID")
    return value


class CommandModel(Protocol):
    """Structural view of one frozen protocol command model."""

    request_id: str

    def model_dump(self, *, mode: str) -> dict[str, Any]:
        """Return the model as plain JSON-compatible data."""


def _encode_frame(model: CommandModel) -> bytes:
    """Serialize one command model as a bounded single-line JSON frame."""
    payload = model.model_dump(mode="json")
    try:
        text = json.dumps(
            payload,
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
            sort_keys=True,
        )
    except (TypeError, ValueError) as exc:
        raise GatewayProtocolError(f"gateway request is not encodable: {exc}") from None
    data = text.encode("utf-8") + b"\n"
    if len(data) > MAX_FRAME_BYTES:
        raise GatewayProtocolError(
            f"gateway request exceeds {MAX_FRAME_BYTES} bytes including LF"
        )
    return data


def _encode_start_run(command: contracts.StartRunCommand) -> bytes:
    """Encode ``START_RUN`` with the frozen canonical config bytes embedded.

    ``model_dump(mode="json")`` renders ``Decimal`` assertion values as JSON
    strings, which would not match the frozen canonical configuration.  The
    canonical config bytes are therefore embedded verbatim as the payload's
    ``config`` value, keeping the Host and target config hashes identical.
    """
    config_bytes = contracts.canonical_config(command.payload.config)
    config_hash = command.payload.config_hash.encode("ascii")
    frame = (
        b'{"payload":{"config":'
        + config_bytes
        + b',"config_hash":"'
        + config_hash
        + b'"},"request_id":"'
        + command.request_id.encode("ascii")
        + b'","run_id":"'
        + command.run_id.encode("ascii")
        + b'","type":"START_RUN","v":1}\n'
    )
    if len(frame) > MAX_FRAME_BYTES:
        raise GatewayProtocolError(
            f"gateway request exceeds {MAX_FRAME_BYTES} bytes including LF"
        )
    return frame


class GatewayClient:
    """One authenticated control connection to ``rl-gateway``.

    Args:
        transport: Byte transport, normally :class:`TcpTransport` or
            :class:`StdioTransport`.
        token: Session token generated locally by the Host runner.
        client_id: Optional stable client UUID; generated when omitted.
        read_timeout: Per-frame read deadline in seconds.

    The token is compared by the gateway, never echoed by this client, and
    excluded from ``repr`` output and from every raised error message.
    """

    def __init__(
        self,
        transport: GatewayTransport,
        token: str,
        *,
        client_id: str | None = None,
        read_timeout: float = DEFAULT_READ_TIMEOUT_S,
    ) -> None:
        """Store the transport and private token; no I/O happens yet."""
        if not isinstance(token, str) or not token:
            raise ValueError("gateway token must be a non-empty string")
        self._transport = transport
        self._token = token
        self._client_id = client_id or str(uuid.uuid4())
        _canonical_uuid(self._client_id, "client_id")
        self._read_timeout = read_timeout
        self._reader: FrameReader | None = None
        self._hello: contracts.HelloAck | None = None
        self._connected = False
        self.requests_sent = 0
        self.retries = 0

    @property
    def name(self) -> str:
        """Return the transport label."""
        return self._transport.name

    @property
    def client_id(self) -> str:
        """Return the stable client UUID sent in ``HELLO``."""
        return self._client_id

    @property
    def hello(self) -> contracts.HelloAck | None:
        """Return the last ``HELLO_ACK``, if authenticated."""
        return self._hello

    @property
    def connected(self) -> bool:
        """Report whether the transport is currently usable."""
        return self._connected

    def __repr__(self) -> str:
        """Describe the connection without ever including the token."""
        return (
            f"GatewayClient(transport={self._transport.name!r}, "
            f"client_id={self._client_id!r}, connected={self._connected!r})"
        )

    def _redact(self, text: str) -> str:
        """Replace the session token in any externally visible text."""
        if not text:
            return text
        return text.replace(self._token, "<redacted-token>")

    def connect(self) -> contracts.HelloAck:
        """Open the transport and complete the token-authenticated ``HELLO``."""
        self.close()
        try:
            self._transport.connect()
        except GatewayConnectionLost:
            self._connected = False
            raise
        self._reader = FrameReader(
            self._transport.read, read_timeout=self._read_timeout
        )
        self._connected = True
        request_id = str(uuid.uuid4())
        hello = contracts.HelloCommand(
            v=1,
            type="HELLO",
            request_id=request_id,
            token=self._token,
            client_id=self._client_id,
        )
        self.requests_sent += 1
        try:
            self._transport.send(_encode_frame(hello))
            reply = self._read_reply(request_id)
        except GatewayError:
            self._connected = False
            self._transport.close()
            raise
        if isinstance(reply, contracts.HelloAck):
            previous = self._hello
            if previous is not None and previous.boot_id != reply.boot_id:
                self._connected = False
                self._transport.close()
                raise GatewaySessionChanged(
                    "gateway process changed across reconnect; refusing to continue"
                )
            self._hello = reply
            return reply
        raise GatewayProtocolError(
            f"unexpected gateway HELLO reply {type(reply).__name__}"
        )

    def _read_reply(
        self, request_id: str, *, cached_run_id: str | None = None
    ) -> contracts.ProtocolMessage:
        """Read one frame, requiring the matching request ID.

        ``START_RUN`` replays return the byte-identical original ACK, which may
        carry the original request ID; ``cached_run_id`` permits exactly that
        case and nothing else.
        """
        reader = self._reader
        if reader is None:
            raise GatewayConnectionLost("gateway transport is not connected")
        try:
            frame = reader.read_frame()
        except GatewayError:
            self._connected = False
            self._transport.close()
            raise
        if frame.request_id != request_id:
            cached_ack = (
                cached_run_id is not None
                and isinstance(frame, contracts.AckResponse)
                and frame.run_id == cached_run_id
                and frame.ok is True
            )
            if not cached_ack:
                self._connected = False
                self._transport.close()
                raise GatewayProtocolError(
                    "gateway reply request_id does not match the request"
                )
        if isinstance(frame, contracts.ErrorResponse):
            self._raise_remote(frame)
        return frame

    def _raise_remote(self, frame: contracts.ErrorResponse) -> None:
        """Translate one ``ERROR`` frame into a typed exception."""
        body = frame.error
        message = self._redact(body.message)
        if body.code == "UNAUTHORIZED":
            raise GatewayUnauthorized(
                body.code, message, retryable=body.retryable, run_id=frame.run_id
            )
        raise GatewayRemoteError(
            body.code, message, retryable=body.retryable, run_id=frame.run_id
        )

    def _send_model(self, model: CommandModel) -> None:
        """Encode and send one command frame."""
        if not self._connected:
            raise GatewayConnectionLost("gateway transport is not connected")
        self._transport.send(_encode_frame(model))
        self.requests_sent += 1

    def _abort(self) -> None:
        """Mark the connection unusable and close the transport."""
        self._connected = False
        self._transport.close()

    def request(
        self,
        command: CommandModel,
        expected: tuple[type[contracts._ContractModel], ...],
        *,
        retry: bool = True,
        encoded: bytes | None = None,
        cached_run_id: str | None = None,
    ) -> contracts.ProtocolMessage:
        """Send one command and return its matching reply.

        A transport failure is retried exactly once with the *identical*
        encoded frame (same ``request_id`` and ``run_id``), so a cached reply
        is reused and no different run is ever started.
        """
        encoded = encoded if encoded is not None else _encode_frame(command)
        attempts = 2 if retry else 1
        last_error: GatewayError | None = None
        for attempt in range(attempts):
            if not self._connected:
                self.connect()
            try:
                self._transport.send(encoded)
                self.requests_sent += 1
                reply = self._read_reply(
                    command.request_id, cached_run_id=cached_run_id
                )
            except (GatewayConnectionLost, GatewayTimeout) as exc:
                last_error = exc
                self._abort()
                if attempt + 1 >= attempts:
                    raise
                self.retries += 1
                continue
            if not isinstance(reply, expected):
                self._abort()
                raise GatewayProtocolError(
                    f"unexpected gateway reply {type(reply).__name__}"
                )
            return reply
        raise last_error or GatewayConnectionLost("gateway request failed")

    # -- public commands ---------------------------------------------------

    def ping(
        self, *, request_id: str | None = None, retry: bool = True
    ) -> contracts.PongResponse:
        """Send ``PING`` and return the matching ``PONG``."""
        request_id = request_id or str(uuid.uuid4())
        _canonical_uuid(request_id, "request_id")
        command = contracts.PingCommand(v=1, type="PING", request_id=request_id)
        reply = self.request(command, (contracts.PongResponse,), retry=retry)
        return reply  # type: ignore[return-value]

    def start_run(
        self,
        run_id: str,
        experiment: contracts.Experiment,
        *,
        request_id: str | None = None,
        retry: bool = True,
    ) -> contracts.AckResponse:
        """Send ``START_RUN`` after validating the canonical config hash."""
        _canonical_uuid(run_id, "run_id")
        request_id = request_id or str(uuid.uuid4())
        _canonical_uuid(request_id, "request_id")
        config_hash = contracts.config_hash(experiment)
        command = contracts.StartRunCommand(
            v=1,
            type="START_RUN",
            request_id=request_id,
            run_id=run_id,
            payload=contracts.StartRunPayload(
                config=experiment, config_hash=config_hash
            ),
        )
        reply = self.request(
            command,
            (contracts.AckResponse,),
            retry=retry,
            encoded=_encode_start_run(command),
            cached_run_id=run_id,
        )
        ack = reply
        if ack.run_id != run_id:
            raise GatewayProtocolError("gateway ACK belongs to a different run")
        return ack  # type: ignore[return-value]

    def get_status(
        self, run_id: str, *, request_id: str | None = None, retry: bool = True
    ) -> contracts.AckResponse:
        """Send ``GET_STATUS`` and return the status-carrying ``ACK``."""
        _canonical_uuid(run_id, "run_id")
        request_id = request_id or str(uuid.uuid4())
        _canonical_uuid(request_id, "request_id")
        command = contracts.GetStatusCommand(
            v=1, type="GET_STATUS", request_id=request_id, run_id=run_id
        )
        reply = self.request(command, (contracts.AckResponse,), retry=retry)
        if reply.run_id != run_id:
            raise GatewayProtocolError("gateway ACK belongs to a different run")
        return reply  # type: ignore[return-value]

    def stop_run(
        self, run_id: str, *, request_id: str | None = None, retry: bool = True
    ) -> contracts.AckResponse:
        """Send ``STOP_RUN``; the gateway makes repeated stops idempotent."""
        _canonical_uuid(run_id, "run_id")
        request_id = request_id or str(uuid.uuid4())
        _canonical_uuid(request_id, "request_id")
        command = contracts.StopRunCommand(
            v=1, type="STOP_RUN", request_id=request_id, run_id=run_id
        )
        reply = self.request(command, (contracts.AckResponse,), retry=retry)
        if reply.run_id != run_id:
            raise GatewayProtocolError("gateway ACK belongs to a different run")
        return reply  # type: ignore[return-value]

    def get_events(
        self,
        run_id: str,
        *,
        cursor: int = 0,
        limit: int = DEFAULT_EVENTS_LIMIT,
        request_id: str | None = None,
        retry: bool = False,
    ) -> EventsBatch:
        """Send one ``GET_EVENTS`` request and validate the full event batch.

        The batch cursor advances only over whole event frames; a lost reply
        can therefore be retried from the caller's stored cursor without loss
        or duplication.
        """
        _canonical_uuid(run_id, "run_id")
        if not isinstance(cursor, int) or isinstance(cursor, bool) or cursor < 0:
            raise ValueError("cursor must be a non-negative integer")
        if (
            not isinstance(limit, int)
            or isinstance(limit, bool)
            or not MIN_EVENTS_LIMIT <= limit <= MAX_EVENTS_LIMIT
        ):
            raise ValueError(
                f"limit must be an integer in {MIN_EVENTS_LIMIT}..{MAX_EVENTS_LIMIT}"
            )
        request_id = request_id or str(uuid.uuid4())
        _canonical_uuid(request_id, "request_id")
        command = contracts.GetEventsCommand(
            v=1,
            type="GET_EVENTS",
            request_id=request_id,
            run_id=run_id,
            payload=contracts.GetEventsPayload(cursor=cursor, limit=limit),
        )
        encoded = _encode_frame(command)

        attempts = 2 if retry else 1
        for attempt in range(attempts):
            if not self._connected:
                self.connect()
            try:
                self._transport.send(encoded)
                self.requests_sent += 1
                return self._read_events(command, limit, cursor, request_id)
            except (GatewayConnectionLost, GatewayTimeout):
                self._abort()
                if attempt + 1 >= attempts:
                    raise
                self.retries += 1
        raise GatewayConnectionLost("gateway GET_EVENTS failed")

    def _read_events(
        self,
        command: contracts.GetEventsCommand,
        limit: int,
        cursor: int,
        request_id: str,
    ) -> EventsBatch:
        """Consume ``EVENT`` frames up to the single ``EVENTS_END`` reply."""
        reader = self._reader
        if reader is None:
            raise GatewayConnectionLost("gateway transport is not connected")
        events: list[contracts.EventFrame] = []
        last_cursor = cursor
        while True:
            try:
                frame = reader.read_frame()
            except GatewayError:
                self._abort()
                raise
            if frame.request_id != request_id:
                self._abort()
                raise GatewayProtocolError(
                    "gateway reply request_id does not match the request"
                )
            if isinstance(frame, contracts.EventFrame):
                if frame.run_id != command.run_id:
                    self._abort()
                    raise GatewayProtocolError(
                        "gateway EVENT frame belongs to a different run"
                    )
                if frame.cursor <= last_cursor:
                    self._abort()
                    raise GatewayProtocolError(
                        "gateway EVENT cursor did not advance monotonically"
                    )
                if len(events) >= limit:
                    self._abort()
                    raise GatewayProtocolError(
                        "gateway returned more events than the requested limit"
                    )
                events.append(frame)
                last_cursor = frame.cursor
                continue
            if isinstance(frame, contracts.EventsEnd):
                if frame.run_id != command.run_id:
                    self._abort()
                    raise GatewayProtocolError(
                        "gateway EVENTS_END belongs to a different run"
                    )
                if frame.next_cursor != last_cursor:
                    self._abort()
                    raise GatewayProtocolError(
                        "gateway EVENTS_END cursor does not match the last event"
                    )
                return EventsBatch(
                    events=tuple(events),
                    next_cursor=frame.next_cursor,
                    has_more=frame.has_more,
                )
            if isinstance(frame, contracts.ErrorResponse):
                self._raise_remote(frame)
            self._abort()
            raise GatewayProtocolError(
                f"unexpected gateway frame {type(frame).__name__} in GET_EVENTS"
            )

    def close(self) -> None:
        """Close the transport, tolerating repeated calls."""
        self._connected = False
        self._reader = None
        self._transport.close()

    def stderr_tail(self) -> str:
        """Return bounded local transport diagnostics for scrubbed logging."""
        return self._transport.stderr_tail()


class GatewayEventStream:
    """Cursor-driven, gap-checking view of one run's events.

    The stream owns the durable cursor, a bounded set of recently seen event
    IDs, and the expected next sequence per ``(source_id, generation)``.  It
    survives a client reconnect through :meth:`rebind`, so recovery continues
    from the last whole-line cursor without duplicates or gaps.

    Args:
        client: Connected gateway client.
        run_id: Canonical lowercase UUID of the run to observe.
        cursor: Stored byte cursor to resume from; ``0`` starts at the file head.
        limit: ``GET_EVENTS`` batch size, at most 200.
        max_seen: Bound on remembered event IDs used for de-duplication.
    """

    def __init__(
        self,
        client: GatewayClient,
        run_id: str,
        *,
        cursor: int = 0,
        limit: int = DEFAULT_EVENTS_LIMIT,
        max_seen: int = 8192,
        on_event: Callable[[contracts.Event], None] | None = None,
    ) -> None:
        """Initialize an empty, resumable event view."""
        _canonical_uuid(run_id, "run_id")
        if cursor < 0:
            raise ValueError("cursor must be a non-negative integer")
        self._client = client
        self.run_id = run_id
        self.cursor = cursor
        self._limit = limit
        self._on_event = on_event
        self._seen_order: deque[str] = deque()
        self._seen: set[str] = set()
        self._max_seen = max_seen
        self._next_seq: dict[tuple[str, int], int] = {}
        self._baseline_unknown = cursor > 0
        self._run_end_seen = False
        self.invalid_reason: str | None = None
        self.duplicates = 0
        self.events_seen = 0
        self.batches = 0
        self.has_more = True
        self.terminal = False
        self.status: contracts.RunState | None = None

    @property
    def invalid(self) -> bool:
        """Report whether a sequence gap or unaccounted cursor jump was seen."""
        return self.invalid_reason is not None

    def rebind(self, client: GatewayClient) -> None:
        """Attach a freshly connected client, preserving all cursor state."""
        self._client = client

    def _remember(self, event_id: str) -> None:
        """Record one event ID in the bounded de-duplication window."""
        if event_id in self._seen:
            return
        self._seen.add(event_id)
        self._seen_order.append(event_id)
        while len(self._seen_order) > self._max_seen:
            self._seen.discard(self._seen_order.popleft())

    def _apply(self, event: contracts.Event) -> bool:
        """Validate ordering, record identity; return whether it is new."""
        if event.event_id in self._seen:
            self.duplicates += 1
            return False
        self._remember(event.event_id)
        key = (event.source_id.value, event.generation)
        expected = self._next_seq.get(key)
        if expected is None:
            if event.seq != 1 and not self._baseline_unknown:
                self.invalid_reason = (
                    f"sequence gap for {key[0]} generation {key[1]}: "
                    f"expected 1, got {event.seq}"
                )
        elif event.seq != expected:
            self.invalid_reason = (
                f"sequence gap for {key[0]} generation {key[1]}: "
                f"expected {expected}, got {event.seq}"
            )
        self._next_seq[key] = event.seq + 1
        if event.kind == _EVENT_KIND_RUN_END:
            self._run_end_seen = True
        self.events_seen += 1
        if self._on_event is not None:
            self._on_event(event)
        return True

    def poll_once(self) -> EventsBatch:
        """Fetch and validate one batch, advancing the durable cursor."""
        batch = self._client.get_events(
            self.run_id, cursor=self.cursor, limit=self._limit
        )
        for frame in batch.events:
            self._apply(frame.event)
        if batch.next_cursor != self.cursor and not batch.events:
            self.invalid_reason = self.invalid_reason or (
                "gateway advanced the cursor without returning an event"
            )
        self.cursor = batch.next_cursor
        self.has_more = batch.has_more
        self.batches += 1
        if not batch.has_more:
            self.terminal = True
        return batch

    def poll_until_terminal(
        self,
        *,
        timeout_s: float,
        poll_interval_s: float = DEFAULT_POLL_INTERVAL_S,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Poll until the gateway reports a terminal, drained run.

        Raises:
            GatewayTimeout: The run did not become terminal in time.
        """
        deadline = clock() + timeout_s
        while True:
            batch = self.poll_once()
            if not batch.has_more:
                ack = self._client.get_status(self.run_id)
                self.status = ack.status
                if ack.status in contracts.TERMINAL_STATES:
                    self.terminal = True
                    return
                self.terminal = False
            if clock() >= deadline:
                raise GatewayTimeout(
                    f"run {self.run_id} did not reach a terminal state "
                    f"within {timeout_s:.0f} s"
                )
            sleep(poll_interval_s)


__all__ = [
    "COMMANDS",
    "DEFAULT_EVENTS_LIMIT",
    "DEFAULT_GATEWAY_PORT",
    "DEFAULT_POLL_INTERVAL_S",
    "EventsBatch",
    "FrameReader",
    "GatewayClient",
    "GatewayConnectionLost",
    "GatewayError",
    "GatewayEventStream",
    "GatewayProtocolError",
    "GatewayRemoteError",
    "GatewaySessionChanged",
    "GatewayTimeout",
    "GatewayTransport",
    "GatewayUnauthorized",
    "MAX_EVENTS_LIMIT",
    "MAX_FRAME_BYTES",
    "MIN_EVENTS_LIMIT",
    "StdioTransport",
    "TcpTransport",
]
