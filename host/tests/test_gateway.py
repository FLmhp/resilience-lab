"""HOST_ONLY tests for the rl-gateway host client.

These tests use an in-process fake TCP gateway server that speaks the frozen
``resiliencelab.contracts`` frames.  Nothing here is QNX or live-target
evidence; the live case is exercised separately by
``scripts/rl.ps1 integration --case t06-gateway``.
"""

from __future__ import annotations

import hmac
import json
import socket
import sys
import threading
from collections.abc import Sequence
from pathlib import Path
from uuid import uuid4

import pytest

from resiliencelab import contracts
from resiliencelab.gateway import (
    MAX_FRAME_BYTES,
    EventsBatch,
    FrameReader,
    GatewayClient,
    GatewayConnectionLost,
    GatewayEventStream,
    GatewayProtocolError,
    GatewayRemoteError,
    GatewaySessionChanged,
    GatewayTimeout,
    GatewayUnauthorized,
    StdioTransport,
    TcpTransport,
)

_ROOT = Path(__file__).resolve().parents[2]
_CRASH_EXPERIMENT = _ROOT / "experiments" / "fusion-crash.yaml"
_BASELINE_EXPERIMENT = _ROOT / "experiments" / "baseline.yaml"


def _experiment(path: Path) -> contracts.Experiment:
    return contracts.load_experiment_yaml(path.read_bytes())


def _line(obj: dict[str, object]) -> bytes:
    return json.dumps(obj, separators=(",", ":"), sort_keys=True).encode("utf-8") + b"\n"


def _event(
    run_id: str,
    *,
    source: str = "supervisor",
    generation: int = 1,
    seq: int = 1,
    kind: str = "HEARTBEAT",
) -> dict[str, object]:
    if kind == "RUN_END":
        data: dict[str, object] = {
            "status": "COMPLETED",
            "end_us": seq * 1000,
            "cleanup_ok": True,
            "expected_cycles": 0,
            "source_summaries": [],
        }
    else:
        data = {
            "service": "supervisor",
            "generation": generation,
            "state": "RUNNING",
            "reason": "periodic",
        }
    event = {
        "schema_version": 1,
        "event_id": f"{run_id}/{source}/{generation}/{seq}",
        "run_id": run_id,
        "target_boot_id": "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee",
        "source_id": source,
        "generation": generation,
        "seq": seq,
        "mono_us": seq * 1000,
        "kind": kind,
        "severity": "INFO",
        "data": data,
    }
    contracts.parse_event(json.dumps(event).encode("utf-8"))
    return event


def _frame_for(event: dict[str, object], request_id: str, cursor: int, run_id: str) -> contracts.EventFrame:
    frame = {
        "v": 1,
        "type": "EVENT",
        "request_id": request_id,
        "run_id": run_id,
        "cursor": cursor,
        "event": event,
    }
    parsed = contracts.parse_frame(_line(frame))
    assert isinstance(parsed, contracts.EventFrame)
    return parsed


class _ClientClosed(ConnectionError):
    """Fake server internal signal: stop handling this connection."""


class FakeGatewayServer:
    """In-process fake gateway implementing the frozen frame semantics.

    The server accepts one connection at a time, persists its request-id
    cache across connections (like the real gateway session), and validates
    every request with the frozen contract models.
    """

    def __init__(
        self,
        token: str,
        *,
        events: Sequence[dict[str, object]] = (),
        complete_on_start: bool = True,
        chunk_size: int | None = None,
        oversize_reply: bool = False,
        error_message: str | None = None,
    ) -> None:
        self.token = token
        self.events = list(events)
        self.complete_on_start = complete_on_start
        self.chunk_size = chunk_size
        self.oversize_reply = oversize_reply
        self.error_message = error_message
        self._lines = [
            json.dumps(event, separators=(",", ":"), sort_keys=True).encode("utf-8") + b"\n"
            for event in self.events
        ]
        self._offsets = [0]
        for line in self._lines:
            self._offsets.append(self._offsets[-1] + len(line))
        self.file_size = self._offsets[-1]
        self.session_id = str(uuid4())
        self.boot_id = str(uuid4())
        self.run_id: str | None = None
        self.run_state: str | None = None
        self.starts = 0
        self.stop_calls = 0
        self.connections = 0
        self.hellos = 0
        self.started_bodies: list[str] = []
        self._start_config: contracts.Experiment | None = None
        self._start_hash: str | None = None
        self._start_reply: dict[str, object] | None = None
        self._cache: dict[tuple[str, str], tuple[str, dict[str, object]]] = {}
        self._stop = threading.Event()
        self._socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._socket.bind(("127.0.0.1", 0))
        self._socket.listen(4)
        self.port = int(self._socket.getsockname()[1])
        self._thread = threading.Thread(target=self._serve, name="fake-gateway", daemon=True)
        self._thread.start()

    def close(self) -> None:
        """Stop accepting connections and join the server thread."""
        self._stop.set()
        try:
            self._socket.close()
        except OSError:
            pass
        self._thread.join(timeout=3)

    def _serve(self) -> None:
        self._socket.settimeout(0.2)
        while not self._stop.is_set():
            try:
                connection, _ = self._socket.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            self.connections += 1
            self.session_id = str(uuid4())
            try:
                self._handle(connection)
            except (_ClientClosed, OSError):
                pass
            finally:
                try:
                    connection.close()
                except OSError:
                    pass

    def _handle(self, connection: socket.socket) -> None:
        connection.settimeout(10)
        buffer = bytearray()
        authenticated = False
        while not self._stop.is_set():
            try:
                chunk = connection.recv(65536)
            except socket.timeout:
                return
            if not chunk:
                return
            buffer.extend(chunk)
            while True:
                index = buffer.find(b"\n")
                if index < 0:
                    if len(buffer) >= MAX_FRAME_BYTES:
                        return
                    break
                line = bytes(buffer[: index + 1])
                del buffer[: index + 1]
                authenticated = self._dispatch(connection, line, authenticated)

    def _send(self, connection: socket.socket, payload: dict[str, object] | bytes) -> None:
        data = payload if isinstance(payload, bytes) else _line(payload)
        if self.oversize_reply:
            connection.sendall(b"x" * (MAX_FRAME_BYTES + 64))
            raise _ClientClosed

        def write() -> None:
            if self.chunk_size:
                for start in range(0, len(data), self.chunk_size):
                    connection.sendall(data[start : start + self.chunk_size])
            else:
                connection.sendall(data)

        write()

    def _error(
        self,
        request_id: str,
        code: str,
        *,
        message: str = "rejected",
        retryable: bool = False,
        run_id: str | None = None,
    ) -> dict[str, object]:
        payload: dict[str, object] = {
            "v": 1,
            "type": "ERROR",
            "request_id": request_id,
            "ok": False,
            "error": {"code": code, "message": message, "retryable": retryable},
        }
        if run_id is not None:
            payload["run_id"] = run_id
        return payload

    def _ack(self, request_id: str, run_id: str, status: str) -> dict[str, object]:
        return {
            "v": 1,
            "type": "ACK",
            "request_id": request_id,
            "run_id": run_id,
            "ok": True,
            "status": status,
        }

    def _terminal(self) -> bool:
        return self.run_state in {"COMPLETED", "ABORTED", "ERROR"}

    def _dispatch(
        self, connection: socket.socket, line: bytes, authenticated: bool
    ) -> bool:
        try:
            frame = contracts.parse_frame(line)
        except contracts.ContractError:
            self._send(connection, self._error(str(uuid4()), "BAD_FRAME"))
            raise _ClientClosed from None
        raw = json.loads(line)
        if isinstance(frame, contracts.HelloCommand):
            if not hmac.compare_digest(frame.token, self.token):
                message = self.error_message or "token rejected"
                self._send(connection, self._error(frame.request_id, "UNAUTHORIZED", message=message))
                raise _ClientClosed
            self.hellos += 1
            self._send(
                connection,
                {
                    "v": 1,
                    "type": "HELLO_ACK",
                    "request_id": frame.request_id,
                    "boot_id": self.boot_id,
                    "session_id": self.session_id,
                    "qnx_version": "8.0.0",
                    "capabilities": ["events", "single_run", "token_auth"],
                },
            )
            return True
        if not authenticated:
            self._send(connection, self._error(frame.request_id, "UNAUTHORIZED"))
            raise _ClientClosed
        if isinstance(frame, contracts.PingCommand):
            if self.error_message is not None:
                self._send(
                    connection,
                    self._error(
                        frame.request_id, "INJECTED", message=self.error_message
                    ),
                )
                return True
            self._send(connection, {"v": 1, "type": "PONG", "request_id": frame.request_id})
            return True
        if isinstance(frame, contracts.StartRunCommand):
            self._start(connection, frame, raw, line.decode("utf-8"))
            return True
        if isinstance(frame, contracts.GetStatusCommand):
            if self.run_id is None or frame.run_id != self.run_id:
                self._send(connection, self._error(frame.request_id, "NOT_FOUND", run_id=frame.run_id))
            else:
                assert self.run_state is not None
                self._send(connection, self._ack(frame.request_id, frame.run_id, self.run_state))
            return True
        if isinstance(frame, contracts.StopRunCommand):
            if self.run_id is None or frame.run_id != self.run_id:
                self._send(connection, self._error(frame.request_id, "NOT_FOUND", run_id=frame.run_id))
                return True
            self.stop_calls += 1
            if self.run_state == "RUNNING":
                self.run_state = "ABORTED"
            assert self.run_state is not None
            self._send(connection, self._ack(frame.request_id, frame.run_id, self.run_state))
            return True
        if isinstance(frame, contracts.GetEventsCommand):
            self._events(connection, frame)
            return True
        self._send(connection, self._error(frame.request_id, "UNKNOWN_TYPE"))
        raise _ClientClosed

    def _start(
        self,
        connection: socket.socket,
        frame: contracts.StartRunCommand,
        raw: dict[str, object],
        raw_text: str,
    ) -> None:
        canonical = json.dumps(raw, sort_keys=True)
        key = (self.session_id, frame.request_id)
        cached = self._cache.get(key)
        if cached is not None:
            if cached[0] != canonical:
                self._send(
                    connection,
                    self._error(frame.request_id, "CONFLICT", run_id=frame.run_id),
                )
                return
            self._send(connection, cached[1])
            return
        if self.run_id is not None:
            same_run = frame.run_id == self.run_id
            same_payload = (
                frame.payload.config == self._start_config
                and frame.payload.config_hash == self._start_hash
            )
            if same_run and same_payload:
                assert self._start_reply is not None
                self._send(connection, self._start_reply)
                self._cache[key] = (canonical, self._start_reply)
            elif same_run:
                self._send(
                    connection,
                    self._error(frame.request_id, "CONFLICT", run_id=frame.run_id),
                )
            else:
                self._send(
                    connection,
                    self._error(frame.request_id, "BUSY", retryable=True, run_id=frame.run_id),
                )
            return
        self.run_id = frame.run_id
        self.run_state = "COMPLETED" if self.complete_on_start else "RUNNING"
        self._start_config = frame.payload.config
        self._start_hash = frame.payload.config_hash
        self.starts += 1
        self.started_bodies.append(raw_text)
        reply = self._ack(frame.request_id, frame.run_id, self.run_state)
        self._start_reply = reply
        self._cache[key] = (canonical, reply)
        self._send(connection, reply)

    def _events(
        self, connection: socket.socket, frame: contracts.GetEventsCommand
    ) -> None:
        if self.run_id is None or frame.run_id != self.run_id:
            self._send(connection, self._error(frame.request_id, "NOT_FOUND", run_id=frame.run_id))
            return
        if not self._lines:
            self._send(connection, self._error(frame.request_id, "EVENTS_UNAVAILABLE", run_id=frame.run_id))
            return
        cursor = frame.payload.cursor
        if cursor not in self._offsets:
            self._send(connection, self._error(frame.request_id, "INVALID_CURSOR", run_id=frame.run_id))
            return
        index = self._offsets.index(cursor)
        limit = min(frame.payload.limit, 200)
        selected = self._lines[index : index + limit]
        offset = cursor
        frames: list[dict[str, object]] = []
        for line in selected:
            offset += len(line)
            frames.append(
                {
                    "v": 1,
                    "type": "EVENT",
                    "request_id": frame.request_id,
                    "run_id": frame.run_id,
                    "cursor": offset,
                    "event": json.loads(line),
                }
            )
        has_more = offset < self.file_size or not self._terminal()
        frames.append(
            {
                "v": 1,
                "type": "EVENTS_END",
                "request_id": frame.request_id,
                "run_id": frame.run_id,
                "next_cursor": offset,
                "has_more": has_more,
            }
        )
        self._send(connection, b"".join(_line(frame) for frame in frames))


@pytest.fixture()
def token() -> str:
    return "0123456789abcdef" * 4


def _client(server: FakeGatewayServer, token: str) -> GatewayClient:
    return GatewayClient(TcpTransport(port=server.port), token, read_timeout=3.0)


# -- framing ---------------------------------------------------------------


class _Chunks:
    def __init__(self, chunks: Sequence[bytes]) -> None:
        self._chunks = list(chunks)

    def __call__(self, timeout: float) -> bytes:
        return self._chunks.pop(0) if self._chunks else b""


def test_frame_reader_handles_partial_and_coalesced_frames() -> None:
    request_id = str(uuid4())
    ping = _line({"v": 1, "type": "PING", "request_id": request_id})
    pong = _line({"v": 1, "type": "PONG", "request_id": request_id})
    reader = FrameReader(
        _Chunks([ping[:5], ping[5:9], ping[9:] + pong[:3], pong[3:]])
    )
    first = reader.read_frame()
    second = reader.read_frame()
    assert isinstance(first, contracts.PingCommand)
    assert isinstance(second, contracts.PongResponse)


def test_frame_reader_rejects_oversized_bad_json_and_partial_line() -> None:
    reader = FrameReader(_Chunks([b"x" * MAX_FRAME_BYTES]))
    with pytest.raises(GatewayProtocolError):
        reader.read_frame()

    oversized_line = b"x" * MAX_FRAME_BYTES + b"\n"
    with pytest.raises(GatewayProtocolError):
        FrameReader(_Chunks([oversized_line])).read_frame()

    duplicate = (
        b'{"v":1,"type":"PING","request_id":"' + str(uuid4()).encode() + b'",'
        b'"request_id":"' + str(uuid4()).encode() + b'"}\n'
    )
    with pytest.raises(GatewayProtocolError):
        FrameReader(_Chunks([duplicate])).read_frame()

    with pytest.raises(GatewayProtocolError):
        FrameReader(_Chunks([b"\xff\xfe\n"])).read_frame()

    nan = b'{"v":1,"type":"PING","request_id":"' + str(uuid4()).encode() + b'","x":NaN}\n'
    with pytest.raises(GatewayProtocolError):
        FrameReader(_Chunks([nan])).read_frame()


# -- authenticated protocol ------------------------------------------------


def test_partial_chunk_replies_round_trip(token: str) -> None:
    run_id = str(uuid4())
    events = [_event(run_id, seq=1), _event(run_id, seq=2, kind="RUN_END")]
    server = FakeGatewayServer(token, events=events, chunk_size=3)
    try:
        client = _client(server, token)
        hello = client.connect()
        assert hello.session_id == server.session_id
        assert "events" in hello.capabilities
        pong = client.ping()
        assert pong.type == "PONG"
        experiment = _experiment(_CRASH_EXPERIMENT)
        ack = client.start_run(run_id, experiment)
        assert ack.ok is True and ack.status is contracts.RunState.COMPLETED
        batch = client.get_events(run_id, cursor=0, limit=200)
        assert len(batch.events) == 2
        assert batch.next_cursor == server.file_size
        assert batch.has_more is False
        client.close()
    finally:
        server.close()


def test_unauthorized_token_is_rejected(token: str) -> None:
    server = FakeGatewayServer(token)
    try:
        client = GatewayClient(
            TcpTransport(port=server.port), "f" * len(token), read_timeout=3.0
        )
        with pytest.raises(GatewayUnauthorized) as info:
            client.connect()
        assert info.value.code == "UNAUTHORIZED"
        assert info.value.retryable is False
    finally:
        server.close()


def test_replayed_request_id_same_payload_and_conflict(token: str) -> None:
    run_id = str(uuid4())
    request_id = str(uuid4())
    crash = _experiment(_CRASH_EXPERIMENT)
    baseline = _experiment(_BASELINE_EXPERIMENT)
    server = FakeGatewayServer(token)
    try:
        client = _client(server, token)
        client.connect()
        first = client.start_run(run_id, crash, request_id=request_id)
        replay = client.start_run(run_id, crash, request_id=request_id)
        assert replay == first
        assert server.starts == 1
        with pytest.raises(GatewayRemoteError) as info:
            client.start_run(run_id, baseline, request_id=request_id)
        assert info.value.code == "CONFLICT"
        assert server.starts == 1
        assert '"value":0.01' in server.started_bodies[0]
        assert '"value":"0.01"' not in server.started_bodies[0]
        client.close()
    finally:
        server.close()


def test_duplicate_start_with_new_request_id_and_busy(token: str) -> None:
    run_id = str(uuid4())
    other_run = str(uuid4())
    experiment = _experiment(_CRASH_EXPERIMENT)
    server = FakeGatewayServer(token, complete_on_start=False)
    try:
        client = _client(server, token)
        client.connect()
        first = client.start_run(run_id, experiment)
        duplicate = client.start_run(run_id, experiment)
        assert duplicate.run_id == first.run_id
        assert duplicate.request_id == first.request_id
        assert duplicate.status is first.status
        assert server.starts == 1
        with pytest.raises(GatewayRemoteError) as info:
            client.start_run(other_run, experiment)
        assert info.value.code == "BUSY"
        assert info.value.retryable is True
        status = client.get_status(run_id)
        assert status.status is contracts.RunState.RUNNING
        with pytest.raises(GatewayRemoteError) as missing:
            client.get_status(other_run)
        assert missing.value.code == "NOT_FOUND"
        client.close()
    finally:
        server.close()


def test_stop_run_is_idempotent_after_completion(token: str) -> None:
    run_id = str(uuid4())
    server = FakeGatewayServer(token)
    try:
        client = _client(server, token)
        client.connect()
        client.start_run(run_id, _experiment(_CRASH_EXPERIMENT))
        first = client.stop_run(run_id)
        second = client.stop_run(run_id)
        assert first.ok is True and second.ok is True
        assert first.status is contracts.RunState.COMPLETED
        assert second.status is contracts.RunState.COMPLETED
        assert server.stop_calls == 2
        client.close()
    finally:
        server.close()


def test_reconnect_to_a_different_gateway_process_is_refused(token: str) -> None:
    server = FakeGatewayServer(token)
    try:
        client = _client(server, token)
        client.connect()
        server.boot_id = str(uuid4())
        client.close()
        with pytest.raises(GatewaySessionChanged):
            client.connect()
    finally:
        server.close()


def test_oversized_inbound_reply_is_rejected(token: str) -> None:
    server = FakeGatewayServer(token, oversize_reply=True)
    try:
        client = _client(server, token)
        with pytest.raises((GatewayProtocolError, GatewayConnectionLost)):
            client.connect()
    finally:
        server.close()


def test_remote_error_message_never_leaks_token(token: str) -> None:
    server = FakeGatewayServer(token, error_message=f"bad request {token}")
    try:
        client = _client(server, token)
        client.connect()
        with pytest.raises(GatewayRemoteError) as info:
            client.ping()
        assert token not in str(info.value)
        assert "<redacted-token>" in str(info.value)
        assert token not in repr(client)
        assert token not in repr(client._transport)
        client.close()
    finally:
        server.close()


# -- event stream ----------------------------------------------------------


def test_disconnect_and_reconnect_resume_from_cursor(token: str) -> None:
    run_id = str(uuid4())
    events = [
        _event(run_id, seq=1),
        _event(run_id, seq=2),
        _event(run_id, seq=3),
        _event(run_id, seq=4),
        _event(run_id, seq=5),
        _event(run_id, seq=6, kind="RUN_END"),
    ]
    server = FakeGatewayServer(token, events=events, complete_on_start=True)
    collected: list[contracts.Event] = []
    try:
        first_client = _client(server, token)
        first_hello = first_client.connect()
        first_client.start_run(run_id, _experiment(_CRASH_EXPERIMENT))
        stream = GatewayEventStream(
            first_client, run_id, limit=2, on_event=collected.append
        )
        batch = stream.poll_once()
        assert len(batch.events) == 2
        stored_cursor = stream.cursor
        assert stored_cursor > 0
        first_client.close()

        second_client = _client(server, token)
        second_hello = second_client.connect()
        assert second_hello.boot_id == first_hello.boot_id
        assert second_hello.session_id != first_hello.session_id
        stream.rebind(second_client)
        stream.poll_until_terminal(timeout_s=5, poll_interval_s=0.01)
        ids = [event.event_id for event in collected]
        expected = [event["event_id"] for event in events]
        assert ids == expected
        assert stream.duplicates == 0
        assert stream.invalid is False
        assert stream.cursor == server.file_size
        assert stream.terminal is True
        second_client.close()
    finally:
        server.close()


def test_event_stream_detects_sequence_gap(token: str) -> None:
    run_id = str(uuid4())
    events = [_event(run_id, seq=1), _event(run_id, seq=3, kind="RUN_END")]
    server = FakeGatewayServer(token, events=events)
    try:
        client = _client(server, token)
        client.connect()
        stream = GatewayEventStream(client, run_id, limit=200)
        server.run_id = run_id
        server.run_state = "COMPLETED"
        batch = stream.poll_once()
        assert len(batch.events) == 2
        assert stream.invalid is True
        assert stream.invalid_reason is not None
        assert "expected 2, got 3" in stream.invalid_reason
        client.close()
    finally:
        server.close()


class _ScriptedClient:
    def __init__(self, batches: Sequence[EventsBatch], status: contracts.RunState) -> None:
        self._batches = list(batches)
        self._status = status
        self.calls = 0

    def get_events(self, run_id: str, *, cursor: int, limit: int) -> EventsBatch:
        self.calls += 1
        index = min(self.calls - 1, len(self._batches) - 1)
        return self._batches[index]

    def get_status(self, run_id: str) -> contracts.AckResponse:
        return contracts.AckResponse(
            v=1,
            type="ACK",
            request_id=str(uuid4()),
            run_id=run_id,
            ok=True,
            status=self._status,
        )


def test_event_stream_deduplicates_event_ids() -> None:
    run_id = str(uuid4())
    request_id = str(uuid4())
    first = _event(run_id, seq=1)
    second = _event(run_id, seq=2)
    frame_one = _frame_for(first, request_id, 10, run_id)
    frame_two = _frame_for(second, request_id, 20, run_id)
    duplicate_one = _frame_for(first, request_id, 10, run_id)
    batches = [
        EventsBatch(events=(frame_one, frame_two), next_cursor=20, has_more=True),
        EventsBatch(events=(duplicate_one,), next_cursor=20, has_more=False),
    ]
    stream = GatewayEventStream(
        _ScriptedClient(batches, contracts.RunState.COMPLETED), run_id
    )
    first_batch = stream.poll_once()
    second_batch = stream.poll_once()
    assert len(first_batch.events) == 2
    assert len(second_batch.events) == 1
    assert stream.duplicates == 1
    assert stream.events_seen == 2
    assert stream.invalid is False


# -- stdio transport -------------------------------------------------------


_STDIO_FAKE = r"""
import json, sys
boot = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
session = "12345678-1234-4234-8234-123456789abc"
token = sys.stdin.readline().strip()
for line in sys.stdin:
    request = json.loads(line)
    if request["type"] == "HELLO":
        reply = {"v": 1, "type": "HELLO_ACK", "request_id": request["request_id"],
                 "boot_id": boot, "session_id": session, "qnx_version": "8.0.0",
                 "capabilities": ["events"]}
    elif request["type"] == "PING":
        reply = {"v": 1, "type": "PONG", "request_id": request["request_id"]}
    else:
        reply = {"v": 1, "type": "ERROR", "request_id": request["request_id"],
                 "ok": False, "error": {"code": "UNSUPPORTED", "message": "n/a",
                 "retryable": False}}
    sys.stdout.buffer.write(json.dumps(reply, separators=(",", ":")).encode("utf-8") + b"\n")
    sys.stdout.buffer.flush()
"""


def test_stdio_transport_round_trip_keeps_token_private() -> None:
    token = "abcdef0123456789" * 4
    transport = StdioTransport(
        [sys.executable, "-c", _STDIO_FAKE], token=token, read_timeout=5.0
    )
    assert token not in repr(transport)
    assert all(token not in item for item in transport._argv)
    client = GatewayClient(transport, token, read_timeout=5.0)
    try:
        hello = client.connect()
        assert hello.qnx_version == "8.0.0"
        pong = client.ping()
        assert pong.type == "PONG"
    finally:
        client.close()
    tail = transport.stderr_tail()
    assert token not in tail


# -- evidence scrubber -----------------------------------------------------


def test_evidence_scrubber_hides_registered_token(tmp_path: Path) -> None:
    scripts = str(_ROOT / "scripts")
    if scripts not in sys.path:
        sys.path.insert(0, scripts)
    from rl_evidence import Evidence

    evidence = Evidence(tmp_path, "20260101T000000Z-0123abcd")
    token = "feedface" * 8
    evidence.add_private(token)
    relative = evidence.record(
        "T06",
        "gateway-scrub",
        ["integration", "t06-gateway"],
        0,
        f'token={{}} "{token}"\nsecond line {token}',
        f"stderr {token}",
    )
    text = (tmp_path / relative).read_text(encoding="utf-8")
    assert token not in text
    assert "<private>" in text


def test_stream_poll_timeout() -> None:
    run_id = str(uuid4())
    frame = _frame_for(_event(run_id, seq=1), str(uuid4()), 10, run_id)
    scripted = _ScriptedClient(
        [EventsBatch(events=(frame,), next_cursor=10, has_more=True)],
        contracts.RunState.RUNNING,
    )
    stream = GatewayEventStream(scripted, run_id)
    ticks = iter([0.0, 0.2, 0.4, 0.6, 0.8, 1.0])
    with pytest.raises(GatewayTimeout):
        stream.poll_until_terminal(
            timeout_s=1,
            poll_interval_s=0.01,
            sleep=lambda _: None,
            clock=lambda: next(ticks),
        )
