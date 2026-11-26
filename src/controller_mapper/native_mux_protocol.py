"""Bounded device-side usbmuxd TCP-over-USB protocol engine.

The transport is injected by the caller.  In particular, this module never
touches USB hardware and never appends a ZLP; the native transport owns that.
"""
from __future__ import annotations

import queue
import struct
import threading
import time
from dataclasses import dataclass
from typing import Callable


PROTO_VERSION = 0
PROTO_CONTROL = 1
PROTO_SETUP = 2
PROTO_TCP = 6
MUX_MAGIC = 0xFEEDFACE
# Apple device-to-host v2 packets use FACEFACE on this iPad. Host packets
# retain FEEDFACE; older device implementations may echo that host marker.
_DEVICE_MUX_MAGICS = (MUX_MAGIC, 0xFACEFACE)

TH_FIN = 0x01
TH_SYN = 0x02
TH_RST = 0x04
TH_PUSH = 0x08
TH_ACK = 0x10
TH_URG = 0x20
_TCP_FLAGS = TH_FIN | TH_SYN | TH_RST | TH_PUSH | TH_ACK | TH_URG

MAX_MUX_FRAME = 65536
MAX_CONNECTIONS = 32
MAX_RECV_BUFFER = 1024 * 1024
_MUX_V1 = struct.Struct("!II")
_MUX_V2 = struct.Struct("!IIIHH")
_TCP = struct.Struct("!HHIIBBHHH")
_TCP_HEADER_SIZE = _TCP.size
_MAX_TCP_PAYLOAD = MAX_MUX_FRAME - _MUX_V2.size - _TCP_HEADER_SIZE
_WRITE_QUEUE_SIZE = 128
_SEQ32_MASK = 0xFFFFFFFF
_SEQ16_MASK = 0xFFFF


class MuxError(ConnectionError):
    """The mux session or one of its TCP streams cannot continue safely."""


class MuxProtocolError(MuxError):
    """Malformed or out-of-window peer protocol data."""


class MuxConnectionRefused(MuxError):
    """The device rejected a TCP-over-USB connection attempt."""


def _seq_after(a: int, b: int, mask: int) -> bool:
    distance = (a - b) & mask
    return 0 < distance < ((mask + 1) >> 1)


def _seq_before(a: int, b: int, mask: int) -> bool:
    return _seq_after(b, a, mask)


def _tcp_packet(sport: int, dport: int, seq: int, ack: int, flags: int,
                window: int, payload: bytes = b"") -> bytes:
    wire_window = min(0xFFFF, max(0, window) >> 8)
    return _TCP.pack(sport, dport, seq & _SEQ32_MASK, ack & _SEQ32_MASK,
                     0x50, flags, wire_window, 0, 0) + payload


@dataclass(frozen=True)
class _Segment:
    sport: int
    dport: int
    seq: int
    ack: int
    flags: int
    window: int
    payload: bytes


def _parse_tcp(data: bytes) -> _Segment:
    if len(data) < _TCP_HEADER_SIZE:
        raise MuxProtocolError("short TCP-over-mux header")
    sport, dport, seq, ack, offset_reserved, flags, window, _checksum, _urgent = _TCP.unpack_from(data)
    header_size = (offset_reserved >> 4) * 4
    # Apple leaves the low reserved nibble (and checksum/urgent storage)
    # unspecified in usbmux packets. Only the high data-offset nibble carries
    # a header length; real paired-device replies include 0x5c here.
    if header_size < _TCP_HEADER_SIZE or header_size > len(data):
        raise MuxProtocolError(f"invalid TCP-over-mux data offset (value={offset_reserved:#04x}, length={len(data)})")
    if flags & ~_TCP_FLAGS or flags & TH_URG:
        raise MuxProtocolError("unsupported TCP-over-mux flags")
    if not sport or not dport:
        raise MuxProtocolError("invalid TCP-over-mux port")
    return _Segment(sport, dport, seq, ack, flags, window << 8, data[header_size:])


@dataclass
class _WriteJob:
    packet: bytes
    done: threading.Event
    error: BaseException | None = None


class MuxConnection:
    """A TCP byte stream carried by one mux TCP tuple."""

    def __init__(self, mux: "MuxDevice", sport: int, dport: int, isn: int) -> None:
        self.mux = mux
        self.sport = sport
        self.dport = dport
        self.state = "connecting"
        self.closed = False
        self.refused = False
        self.close_reason = ""
        self._error: BaseException | None = None
        self._inbox = bytearray()
        self._send_lock = threading.Lock()
        self._iss = isn & _SEQ32_MASK
        self._snd_una = self._iss
        self._snd_nxt = self._iss
        self._rcv_nxt: int | None = None
        self._peer_window = 0
        self._peer_fin = False

    @property
    def bytes_rx(self) -> int:
        return getattr(self, "_bytes_rx", 0)

    @property
    def bytes_tx(self) -> int:
        return getattr(self, "_bytes_tx", 0)

    def _raise_if_unusable_locked(self) -> None:
        if self.mux._failure is not None:
            raise self.mux._failure
        if self.closed or self.state != "connected":
            if self.refused:
                raise MuxConnectionRefused(self.close_reason or "device refused connection")
            raise MuxError(self.close_reason or "connection is closed")

    def _wait_connected(self, deadline: float) -> None:
        with self.mux._cv:
            while self.state == "connecting" and self.mux._failure is None and not self.closed:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("usbmux TCP connect timed out")
                self.mux._cv.wait(remaining)
            if self.mux._failure is not None:
                raise self.mux._failure
            if self.refused:
                raise MuxConnectionRefused(self.close_reason or "device refused connection")
            if self.state != "connected" or self.closed:
                raise MuxError(self.close_reason or "connection closed during connect")

    def _on_segment(self, seg: _Segment) -> tuple[list[tuple[int, int, int, int, int, int, bytes]], bool]:
        """Validate/update under the device condition; return ACK specs to emit."""
        replies: list[tuple[int, int, int, int, int, int, bytes]] = []
        remove = False
        with self.mux._cv:
            if self.mux._failure is not None or self.closed:
                return replies, remove
            if self.state == "connecting":
                if seg.flags & TH_RST:
                    if seg.flags & TH_ACK and seg.ack != ((self._iss + 1) & _SEQ32_MASK):
                        raise MuxProtocolError("RST acknowledges an unexpected SYN sequence")
                    self.refused = True
                    self.closed = True
                    self.state = "dead"
                    self.close_reason = "device refused TCP-over-mux connection"
                    remove = True
                    self.mux._cv.notify_all()
                    return replies, remove
                if seg.flags != (TH_SYN | TH_ACK) or seg.ack != ((self._iss + 1) & _SEQ32_MASK):
                    raise MuxProtocolError("invalid TCP-over-mux SYN/ACK")
                self._snd_una = seg.ack
                self._snd_nxt = seg.ack
                self._rcv_nxt = (seg.seq + 1) & _SEQ32_MASK
                self._peer_window = seg.window
                self.state = "connected"
                self.mux._cv.notify_all()
                replies.append((self.sport, self.dport, self._snd_nxt, self._rcv_nxt,
                                TH_ACK, MAX_RECV_BUFFER, b""))
                return replies, remove

            if self.state != "connected":
                return replies, remove
            if seg.flags & TH_SYN:
                raise MuxProtocolError("unexpected SYN on established TCP-over-mux stream")
            if seg.flags & TH_RST:
                assert self._rcv_nxt is not None
                if seg.seq != self._rcv_nxt:
                    raise MuxProtocolError("out-of-window TCP-over-mux RST")
                self.closed = True
                self.state = "dead"
                self.close_reason = "device reset TCP-over-mux stream"
                remove = True
                self.mux._cv.notify_all()
                return replies, remove
            if not seg.flags & TH_ACK:
                raise MuxProtocolError("established TCP-over-mux segment omitted ACK")
            if _seq_after(seg.ack, self._snd_nxt, _SEQ32_MASK):
                raise MuxProtocolError("TCP-over-mux ACK exceeds sent sequence")
            if _seq_after(seg.ack, self._snd_una, _SEQ32_MASK):
                self._snd_una = seg.ack
            self._peer_window = seg.window

            assert self._rcv_nxt is not None
            seq = seg.seq
            data_len = len(seg.payload)
            fin = bool(seg.flags & TH_FIN)
            if seq != self._rcv_nxt:
                behind = (self._rcv_nxt - seq) & _SEQ32_MASK
                if (data_len and behind < 0x80000000 and
                        data_len + int(fin) <= behind):
                    # A fully covered retransmission is ACKed but never delivered twice.
                    replies.append((self.sport, self.dport, self._snd_nxt, self._rcv_nxt,
                                    TH_ACK, MAX_RECV_BUFFER - len(self._inbox), b""))
                    self.mux._cv.notify_all()
                    return replies, remove
                raise MuxProtocolError("TCP-over-mux segment is outside the receive window")

            required = data_len + int(fin)
            available = MAX_RECV_BUFFER - len(self._inbox)
            if required > available:
                raise MuxProtocolError("TCP-over-mux peer exceeded receive buffer window")
            if data_len:
                self._inbox.extend(seg.payload)
                self._bytes_rx = self.bytes_rx + data_len
                self._rcv_nxt = (self._rcv_nxt + data_len) & _SEQ32_MASK
            if fin:
                self._rcv_nxt = (self._rcv_nxt + 1) & _SEQ32_MASK
                self._peer_fin = True
                self.closed = True
                self.state = "dead"
                self.close_reason = "device closed TCP-over-mux stream"
                remove = True
            if data_len or fin:
                replies.append((self.sport, self.dport, self._snd_nxt, self._rcv_nxt,
                                TH_ACK, MAX_RECV_BUFFER - len(self._inbox), b""))
            self.mux._cv.notify_all()
        return replies, remove

    def send(self, data: bytes, timeout: float = 10.0) -> None:
        if not isinstance(data, (bytes, bytearray, memoryview)):
            raise TypeError("send data must be bytes-like")
        view = memoryview(data)
        if not view:
            with self.mux._cv:
                self._raise_if_unusable_locked()
            return
        deadline = time.monotonic() + max(0.0, timeout)
        remaining = deadline - time.monotonic()
        if not self._send_lock.acquire(timeout=max(0.0, remaining)):
            raise TimeoutError("TCP-over-mux send timed out waiting for another sender")
        try:
            offset = 0
            while offset < len(view):
                with self.mux._cv:
                    self._raise_if_unusable_locked()
                    inflight = (self._snd_nxt - self._snd_una) & _SEQ32_MASK
                    if inflight >= 0x80000000:
                        raise MuxProtocolError("invalid local TCP-over-mux send window")
                    available = max(0, self._peer_window - inflight)
                    while not available:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise TimeoutError("TCP-over-mux peer send window timed out")
                        self.mux._cv.wait(remaining)
                        self._raise_if_unusable_locked()
                        inflight = (self._snd_nxt - self._snd_una) & _SEQ32_MASK
                        available = max(0, self._peer_window - inflight)
                    count = min(len(view) - offset, available, _MAX_TCP_PAYLOAD)
                    chunk = bytes(view[offset:offset + count])
                    seq = self._snd_nxt
                    self._snd_nxt = (self._snd_nxt + count) & _SEQ32_MASK
                    ack = self._rcv_nxt
                    window = MAX_RECV_BUFFER - len(self._inbox)
                # usbmux is a constrained TCP dialect. Apple expects data
                # packets with ACK only, matching usbmuxd's send_tcp path;
                # ordinary TCP's PSH bit makes this iPad reset the stream.
                self.mux._emit_tcp(self, seq, ack, TH_ACK, window, chunk,
                                   wait=True, deadline=deadline)
                offset += count
            with self.mux._cv:
                while self._snd_una != self._snd_nxt:
                    self._raise_if_unusable_locked()
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError("TCP-over-mux acknowledgement timed out")
                    self.mux._cv.wait(remaining)
                self._raise_if_unusable_locked()
                self._bytes_tx = self.bytes_tx + len(view)
        finally:
            self._send_lock.release()

    def recv(self, max_bytes: int = 65536, timeout: float | None = None) -> bytes:
        if type(max_bytes) is not int or max_bytes <= 0:
            raise ValueError("max_bytes must be a positive integer")
        deadline = None if timeout is None else time.monotonic() + max(0.0, timeout)
        with self.mux._cv:
            while not self._inbox and not self.closed and self.mux._failure is None:
                if deadline is None:
                    self.mux._cv.wait()
                else:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError("TCP-over-mux receive timed out")
                    self.mux._cv.wait(remaining)
            if self._inbox:
                out = bytes(self._inbox[:max_bytes])
                del self._inbox[:len(out)]
                ack = self._rcv_nxt
                seq = self._snd_nxt
                window = MAX_RECV_BUFFER - len(self._inbox)
                send_window_update = self.state == "connected" and self._rcv_nxt is not None
            else:
                if self.mux._failure is not None:
                    raise self.mux._failure
                return b""
        if send_window_update:
            self.mux._emit_tcp(self, seq, ack, TH_ACK, window, b"", wait=False)
        return out

    def close(self) -> None:
        self.mux._close_connection(self)


class MuxDevice:
    """Thread-safe usbmuxd session over an injected write callback."""

    def __init__(self, write: Callable[[bytes], None], serial: str = "") -> None:
        if not callable(write):
            raise TypeError("write must be callable")
        self._write_raw = write
        self.serial = serial
        self.version = 0
        self.ready = threading.Event()
        self.closed = False
        self._failure: BaseException | None = None
        self._cv = threading.Condition(threading.RLock())
        self._feed_lock = threading.Lock()
        self._out_lock = threading.Lock()
        self._connections: dict[int, MuxConnection] = {}
        self._next_port = 49152
        self._next_isn = 0x13572468
        self._rx_expected16: int | None = None
        self._rx_last16 = 0xFFFF
        self._tx_next16 = 0
        self._v2 = False
        self._buffer = bytearray()
        self._frame_length: int | None = None
        self._started = False
        self._writer_thread: threading.Thread | None = None
        self._writes: queue.Queue[_WriteJob | None] = queue.Queue(maxsize=_WRITE_QUEUE_SIZE)
        self._active_job: _WriteJob | None = None
        self._on_control: Callable[[bytes], None] | None = None

    @property
    def on_control(self) -> Callable[[bytes], None] | None:
        return self._on_control

    @on_control.setter
    def on_control(self, callback: Callable[[bytes], None] | None) -> None:
        self._on_control = callback

    def _ensure_writer(self) -> None:
        with self._cv:
            if self._failure is not None:
                raise self._failure
            if self._writer_thread is None:
                thread = threading.Thread(target=self._writer_main, name="usbmux-protocol-writer", daemon=True)
                self._writer_thread = thread
                thread.start()

    def start(self) -> None:
        with self._cv:
            if self._failure is not None:
                raise self._failure
            if self._started:
                return
            self._started = True
        self._ensure_writer()
        self._queue_frame(PROTO_VERSION, struct.pack("!III", 2, 0, 0), wait=True,
                          deadline=time.monotonic() + 10.0, force_v1=True)

    def _writer_main(self) -> None:
        while True:
            job = self._writes.get()
            if job is None:
                return
            with self._cv:
                if self._failure is not None:
                    if job.error is None:
                        job.error = self._failure
                    job.done.set()
                    continue
                self._active_job = job
            try:
                # USB packet termination belongs to the injected transport.
                self._write_raw(job.packet)
            except BaseException as exc:
                self.fail(MuxError(f"mux transport write failed: {exc}"))
            finally:
                with self._cv:
                    if job.error is None and self._failure is not None:
                        job.error = self._failure
                    if self._active_job is job:
                        self._active_job = None
                    job.done.set()

    def _queue_frame(self, proto: int, payload: bytes, *, wait: bool,
                     deadline: float, force_v1: bool = False,
                     force_v2: bool = False) -> None:
        self._ensure_writer()
        with self._out_lock:
            with self._cv:
                if self._failure is not None:
                    raise self._failure
                use_v2 = force_v2 or (self._v2 and not force_v1)
                if use_v2:
                    tx = self._tx_next16
                    packet = _MUX_V2.pack(proto, _MUX_V2.size + len(payload), MUX_MAGIC,
                                          tx, self._rx_last16) + payload
                    self._tx_next16 = (self._tx_next16 + 1) & _SEQ16_MASK
                else:
                    packet = _MUX_V1.pack(proto, _MUX_V1.size + len(payload)) + payload
                if len(packet) > MAX_MUX_FRAME:
                    raise MuxProtocolError("outgoing mux frame exceeds 65536 bytes")
                job = _WriteJob(packet, threading.Event())
                try:
                    self._writes.put_nowait(job)
                except queue.Full as exc:
                    raise MuxError("mux outgoing write queue is full") from exc
        if not wait:
            return
        remaining = deadline - time.monotonic()
        if remaining <= 0 or not job.done.wait(remaining):
            error = TimeoutError("mux transport write timed out")
            self.fail(error)
            raise error
        if job.error is not None:
            raise job.error

    def _writer_error(self, error: BaseException) -> None:
        self.fail(error)

    def _emit_tcp(self, conn: MuxConnection, seq: int, ack: int | None, flags: int,
                  window: int, payload: bytes, *, wait: bool, deadline: float | None = None) -> None:
        if ack is None:
            raise MuxProtocolError("TCP-over-mux stream has no receive sequence")
        body = _tcp_packet(conn.sport, conn.dport, seq, ack, flags, window, payload)
        self._queue_frame(PROTO_TCP, body, wait=wait,
                          deadline=deadline if deadline is not None else time.monotonic() + 10.0)

    def _emit_reply(self, reply: tuple[int, int, int, int, int, int, bytes]) -> None:
        sport, dport, seq, ack, flags, window, payload = reply
        body = _tcp_packet(sport, dport, seq, ack, flags, window, payload)
        self._queue_frame(PROTO_TCP, body, wait=False, deadline=time.monotonic() + 10.0)

    def feed(self, data: bytes) -> None:
        if not isinstance(data, (bytes, bytearray, memoryview)):
            error = MuxProtocolError("mux feed requires bytes-like input")
            self.fail(error)
            raise error
        raw = bytes(data)
        if len(raw) > 4 * 1024 * 1024:
            error = MuxProtocolError("mux feed chunk exceeds bounded parser input")
            self.fail(error)
            raise error
        try:
            with self._feed_lock:
                if self.closed:
                    return
                offset = 0
                while offset < len(raw):
                    if self._frame_length is None:
                        take = min(8 - len(self._buffer), len(raw) - offset)
                        self._buffer.extend(raw[offset:offset + take])
                        offset += take
                        if len(self._buffer) < 8:
                            continue
                        length = struct.unpack_from("!I", self._buffer, 4)[0]
                        minimum = _MUX_V2.size if self._v2 else _MUX_V1.size
                        if length < minimum or length > MAX_MUX_FRAME:
                            raise MuxProtocolError(f"invalid mux frame length {length}")
                        self._frame_length = length
                    needed = self._frame_length - len(self._buffer)
                    if needed:
                        take = min(needed, len(raw) - offset)
                        self._buffer.extend(raw[offset:offset + take])
                        offset += take
                    if len(self._buffer) == self._frame_length:
                        packet = bytes(self._buffer)
                        self._buffer.clear()
                        self._frame_length = None
                        self._handle_frame(packet)
        except BaseException as exc:
            if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                raise
            error = exc if isinstance(exc, MuxError) else MuxProtocolError(f"invalid mux input: {exc}")
            self.fail(error)
            raise error

    def _handle_frame(self, packet: bytes) -> None:
        proto, length = _MUX_V1.unpack_from(packet)
        if length != len(packet):
            raise MuxProtocolError("mux frame length does not match packet")
        if self._v2:
            if len(packet) < _MUX_V2.size:
                raise MuxProtocolError("short v2 mux frame")
            _proto, _length, magic, _tx_seq, rx_seq = _MUX_V2.unpack_from(packet)
            if magic not in _DEVICE_MUX_MAGICS:
                raise MuxProtocolError("invalid v2 mux magic")
            with self._cv:
                # usbmuxd's device.c copies the received rx_seq into dev.rx_seq
                # and emits that value unchanged. tx_seq is independently owned
                # by each sender; upstream does not require peer tx_seq continuity.
                self._rx_last16 = rx_seq
            body = packet[_MUX_V2.size:]
        else:
            body = packet[_MUX_V1.size:]

        if proto == PROTO_VERSION:
            if self.version or len(body) != 12:
                raise MuxProtocolError("invalid or repeated mux VERSION response")
            major, minor, _padding = struct.unpack("!III", body)
            if major not in (1, 2):
                raise MuxProtocolError(f"unsupported mux protocol version {major}.{minor}")
            with self._cv:
                self.version = major
                if major == 2:
                    self._v2 = True
                    self._tx_next16 = 0
                    self._rx_expected16 = None
                    self._rx_last16 = 0xFFFF
            if major == 2:
                self._queue_frame(PROTO_SETUP, b"\x07", wait=False,
                                  deadline=time.monotonic() + 10.0, force_v2=True)
            self.ready.set()
            with self._cv:
                self._cv.notify_all()
            return
        if not self.version:
            raise MuxProtocolError("mux data arrived before VERSION negotiation")
        if proto == PROTO_CONTROL:
            callback = self._on_control
            if callback is not None:
                callback(body)
            return
        if proto == PROTO_SETUP and self.version == 2:
            return
        if proto != PROTO_TCP:
            raise MuxProtocolError(f"unsupported mux protocol {proto}")
        segment = _parse_tcp(body)
        with self._cv:
            conn = self._connections.get(segment.dport)
        if conn is None or conn.sport != segment.dport or conn.dport != segment.sport:
            if not segment.flags & TH_RST:
                self._queue_unmatched_reset(segment)
            return
        replies, remove = conn._on_segment(segment)
        if remove:
            self._forget(conn)
        for reply in replies:
            self._emit_reply(reply)

    def _queue_unmatched_reset(self, seg: _Segment) -> None:
        consumed = len(seg.payload) + int(bool(seg.flags & TH_SYN)) + int(bool(seg.flags & TH_FIN))
        ack = (seg.seq + consumed) & _SEQ32_MASK
        body = _tcp_packet(seg.dport, seg.sport, 0, ack, TH_RST | TH_ACK, 0)
        try:
            self._queue_frame(PROTO_TCP, body, wait=False, deadline=time.monotonic() + 10.0)
        except MuxError:
            if not self.closed:
                raise

    def connect(self, port: int, timeout: float = 10.0) -> MuxConnection:
        if type(port) is not int or not 1 <= port <= 65535:
            raise ValueError("port must be in 1..65535")
        deadline = time.monotonic() + max(0.0, timeout)
        with self._cv:
            while not self.ready.is_set() and self._failure is None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("usbmux version handshake timed out")
                self._cv.wait(remaining)
            if self._failure is not None:
                raise self._failure
            if self.closed:
                raise MuxError("mux device is closed")
            if len(self._connections) >= MAX_CONNECTIONS:
                raise MuxError("mux connection limit reached")
            sport = None
            for _ in range(65535):
                candidate = self._next_port
                self._next_port = 1 if candidate >= 65535 else candidate + 1
                if candidate and candidate not in self._connections:
                    sport = candidate
                    break
            if sport is None:
                raise MuxError("no mux source ports available")
            isn = self._next_isn
            self._next_isn = (self._next_isn + 0x10203) & _SEQ32_MASK
            conn = MuxConnection(self, sport, port, isn)
            self._connections[sport] = conn
        try:
            self._emit_tcp(conn, isn, 0, TH_SYN, MAX_RECV_BUFFER, b"", wait=True, deadline=deadline)
            conn._wait_connected(deadline)
            return conn
        except BaseException:
            self._forget(conn)
            with self._cv:
                if not conn.closed:
                    conn.closed = True
                    conn.state = "dead"
                    conn.close_reason = "connect failed or timed out"
                    self._cv.notify_all()
            raise

    def _forget(self, conn: MuxConnection) -> None:
        with self._cv:
            if self._connections.get(conn.sport) is conn:
                del self._connections[conn.sport]
            self._cv.notify_all()

    def _close_connection(self, conn: MuxConnection) -> None:
        reset = None
        with self._cv:
            if conn.closed:
                return
            if conn.state == "connected" and conn._rcv_nxt is not None:
                reset = (conn._snd_nxt, conn._rcv_nxt,
                         MAX_RECV_BUFFER - len(conn._inbox))
            conn.closed = True
            conn.state = "dead"
            conn.close_reason = "closed by host"
            if self._connections.get(conn.sport) is conn:
                del self._connections[conn.sport]
            self._cv.notify_all()
        if reset is not None and self._failure is None:
            seq, ack, window = reset
            try:
                self._emit_tcp(conn, seq, ack, TH_RST, window, b"", wait=False)
            except MuxError:
                pass

    def close_all(self) -> None:
        with self._cv:
            connections = tuple(self._connections.values())
        for conn in connections:
            self._close_connection(conn)

    def join(self, timeout: float = 2.0) -> bool:
        """Join the protocol writer; false means its injected write is still blocked."""
        thread = self._writer_thread
        if thread is None:
            return True
        thread.join(max(0.0, timeout))
        return not thread.is_alive()

    def fail(self, error: BaseException) -> None:
        """Atomically stop the session and wake all waiters without waiting on USB writes."""
        if not isinstance(error, BaseException):
            error = MuxError(str(error))
        with self._cv:
            if self._failure is not None:
                return
            self._failure = error
            self.closed = True
            self.ready.set()
            connections = tuple(self._connections.values())
            self._connections.clear()
            active = self._active_job
            if active is not None:
                active.error = error
                active.done.set()
            while True:
                try:
                    job = self._writes.get_nowait()
                except queue.Empty:
                    break
                if job is not None:
                    job.error = error
                    job.done.set()
            if self._writer_thread is not None and self._writer_thread.is_alive():
                # The queue was drained above, so this cannot block. The active
                # callback is not interrupted; it will consume the sentinel when
                # it returns. Waiting callers have already been woken above.
                self._writes.put_nowait(None)
            for conn in connections:
                conn.closed = True
                conn.state = "dead"
                conn._error = error
                conn.close_reason = "mux transport failed"
            self._cv.notify_all()

