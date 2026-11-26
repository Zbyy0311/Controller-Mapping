"""Serialize native capture output without putting pipe writes on the mux loop.

Control packets are FIFO and bounded. Video has a single replaceable pending
slot, so a slow consumer drops stale frames instead of building a frame queue.
The writer thread only owns the output stream and immutable frame data; it
never calls or retains the native capture Core.
"""
from __future__ import annotations

from collections import deque
import json
import math
import threading


class NativeVideoOutput:
    MAX_CONTROL_PACKETS = 32
    MAX_TERMINAL_PACKETS = 2
    MAX_CLOSE_WAIT_SECONDS = 0.25

    def __init__(self, output, *, control_capacity=MAX_CONTROL_PACKETS):
        if type(control_capacity) is not int or control_capacity < 1:
            raise ValueError("Native video output control capacity must be positive")
        self._output = output
        self._control_capacity = control_capacity
        self._condition = threading.Condition()
        self._controls = deque()
        self._queued_control_packets = 0
        self._queued_terminal_packets = 0
        self._pending_frame = None
        self._next_sequence = 0
        self._active_frame_bytes = 0
        self._max_buffered_frame_bytes = 0
        self._max_pending_frame_count = 0
        self._failure = None
        self._closing = False
        self._thread = None

    def start(self):
        with self._condition:
            if self._thread is not None:
                raise RuntimeError("Native video output has already started")
            if self._closing:
                raise RuntimeError("Native video output is already closed")
            thread = threading.Thread(
                target=self._run, name="native-video-output", daemon=True
            )
            thread.start()
            self._thread = thread
        return self

    def write_control(self, kind, metadata, data=b"", *, terminal=False):
        # Control packets are small and encoding them here keeps their exact
        # enqueue order relative to frames. Their writes still happen off-loop.
        from .native_usb_worker import packet

        if kind == 2 or data:
            raise ValueError("Native video control packets cannot carry video payloads")
        if type(terminal) is not bool:
            raise TypeError("Native video terminal marker must be boolean")
        encoded = packet(kind, metadata, data)
        with self._condition:
            self._ensure_writable()
            if terminal and self._queued_terminal_packets >= self.MAX_TERMINAL_PACKETS:
                raise RuntimeError("Native video output terminal queue is full")
            if not terminal and self._queued_control_packets >= self._control_capacity:
                raise RuntimeError("Native video output control queue is full")
            sequence = self._sequence()
            self._controls.append((sequence, encoded, terminal))
            if terminal:
                self._queued_terminal_packets += 1
            else:
                self._queued_control_packets += 1
            self._condition.notify()

    def write_frame(self, metadata, data):
        from .native_usb_worker import MAX_FRAME_BYTES

        if not isinstance(metadata, dict):
            raise TypeError("Native video frame metadata must be an object")
        if not isinstance(data, bytes):
            raise TypeError("Native video frame payload must be immutable bytes")
        if len(data) > MAX_FRAME_BYTES:
            raise ValueError("Native USB packet exceeds its bounds")
        frame_metadata = dict(metadata)
        with self._condition:
            self._ensure_writable()
            self._pending_frame = (self._sequence(), frame_metadata, data)
            self._max_pending_frame_count = max(self._max_pending_frame_count, 1)
            self._record_frame_high_water()
            self._condition.notify()

    def raise_if_failed(self):
        with self._condition:
            failure = self._failure
        if failure is not None:
            raise RuntimeError(f"Native video output failed: {failure}") from failure

    @property
    def failure(self):
        with self._condition:
            return self._failure

    @property
    def started(self):
        with self._condition:
            return self._thread is not None

    @property
    def pending_frame_count(self):
        with self._condition:
            return int(self._pending_frame is not None)

    @property
    def max_pending_frame_count(self):
        with self._condition:
            return self._max_pending_frame_count

    @property
    def buffered_frame_bytes(self):
        with self._condition:
            pending = len(self._pending_frame[2]) if self._pending_frame else 0
            return self._active_frame_bytes + pending

    @property
    def max_buffered_frame_bytes(self):
        with self._condition:
            return self._max_buffered_frame_bytes

    @property
    def queued_control_count(self):
        with self._condition:
            return len(self._controls)

    def close(self, *, timeout=0.1):
        if not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout < 0:
            raise ValueError("Native video output close timeout must be finite and non-negative")
        with self._condition:
            self._closing = True
            thread = self._thread
            self._condition.notify_all()
        if thread is None:
            return True
        if thread is threading.current_thread():
            return False
        thread.join(min(timeout, self.MAX_CLOSE_WAIT_SECONDS))
        return not thread.is_alive()

    def _sequence(self):
        sequence = self._next_sequence
        self._next_sequence += 1
        return sequence

    def _ensure_writable(self):
        if self._failure is not None:
            raise RuntimeError(f"Native video output failed: {self._failure}") from self._failure
        if self._thread is None:
            raise RuntimeError("Native video output has not started")
        if self._closing:
            raise RuntimeError("Native video output is closing")

    def _record_frame_high_water(self):
        pending = len(self._pending_frame[2]) if self._pending_frame else 0
        self._max_buffered_frame_bytes = max(
            self._max_buffered_frame_bytes, self._active_frame_bytes + pending
        )

    def _run(self):
        try:
            while True:
                with self._condition:
                    while not self._controls and self._pending_frame is None and not self._closing:
                        self._condition.wait()
                    if not self._controls and self._pending_frame is None and self._closing:
                        return

                    control_sequence = self._controls[0][0] if self._controls else None
                    frame_sequence = self._pending_frame[0] if self._pending_frame else None
                    if control_sequence is not None and (
                        frame_sequence is None or control_sequence < frame_sequence
                    ):
                        _, item, terminal = self._controls.popleft()
                        if terminal:
                            self._queued_terminal_packets -= 1
                        else:
                            self._queued_control_packets -= 1
                        frame = None
                    else:
                        _, metadata, payload = self._pending_frame
                        self._pending_frame = None
                        self._active_frame_bytes = len(payload)
                        self._record_frame_high_water()
                        item = None
                        frame = (metadata, payload)

                if frame is None:
                    self._write_all(item)
                else:
                    self._write_frame_packet(*frame)
                self._output.flush()
                if frame is not None:
                    with self._condition:
                        self._active_frame_bytes = 0
                        self._record_frame_high_water()
                    frame = metadata = payload = None
                item = None
        except BaseException as exc:
            with self._condition:
                self._failure = exc
                self._controls.clear()
                self._queued_control_packets = 0
                self._queued_terminal_packets = 0
                self._pending_frame = None
                self._active_frame_bytes = 0
                self._closing = True
                self._condition.notify_all()

    def _write_frame_packet(self, metadata, payload):
        from .native_usb_worker import HEADER, MAX_FRAME_BYTES

        encoded_metadata = json.dumps(
            metadata, ensure_ascii=False, allow_nan=False, separators=(",", ":")
        ).encode("utf-8")
        if len(encoded_metadata) > 16384 or len(payload) > MAX_FRAME_BYTES:
            raise ValueError("Native USB packet exceeds its bounds")
        header = HEADER.pack(b"CMU1", 1, 2, 0, len(encoded_metadata), len(payload))
        self._write_all(header)
        self._write_all(encoded_metadata)
        self._write_all(payload)

    def _write_all(self, data):
        view = memoryview(data)
        while view:
            written = self._output.write(view)
            # Some lightweight file-like fixtures use append-only write methods
            # returning None; match their conventional all-bytes behavior.
            if written is None:
                return
            if type(written) is not int or written <= 0 or written > len(view):
                raise OSError("Native video output write made no valid progress")
            view = view[written:]
