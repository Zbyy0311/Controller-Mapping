"""USB-only CoreDevice media and HID adapter for pinned pymobiledevice3 11.49.1.

The upstream RTP receiver handles HEVC packet loss, parameter sets and RTCP.
We use its bounded subscriber API without starting its HTTP or input server.
One media session authenticates both the displayed video and our five-finger HID.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import math
import os
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from typing import Callable

from .backends import CoreDeviceBackend

_LOG = logging.getLogger(__name__)

_DISPLAY_INFO_TIMEOUT = 8
_STREAM_START_TIMEOUT = 15
_SETUP_CLOSE_TIMEOUT = 3
_CLOSE_TASKS_TIMEOUT = 2
_CLOSE_MEDIA_STREAM_TIMEOUT = 5
_CLOSE_ACTIVE_STREAM_TIMEOUT = 5
_CLOSE_SERVICES_TIMEOUT = 12
_QUEUE_WAIT_TIMEOUT = 1


def _ltrp_override() -> bool | None:
    """Read the A/B switch so one variable can be tested without a UI change."""
    value = os.environ.get("CM_USB_LTRP", "").strip().lower()
    if not value or value == "auto":
        return None
    if value in ("1", "true", "on"):
        return True
    if value in ("0", "false", "off"):
        return False
    raise ValueError("CM_USB_LTRP 只接受 1、0 或 auto")


def usb_stream_options(quality: str, *, ltrp_enabled: bool | None = None) -> dict:
    if quality not in ("sharp", "balanced", "native"):
        raise ValueError("Unknown USB video quality")
    if ltrp_enabled is None:
        # Measured on iPad mini 6 / iPadOS 27.0 under sustained motion:
        # LTRP-off kept 60 FPS, drop_fps=0 and the same ~5.4 Mbps, while
        # device Enc_time fell from ~18.8 ms to ~14.5 ms per frame.
        # CM_USB_LTRP=1 still enables LTRP for comparison.
        ltrp_enabled = False
        override = _ltrp_override()
        if override is not None:
            ltrp_enabled = override
    return {"audio_default_on": False, "motion_idr": False,
            "rctl_enabled": True, "ltrp_enabled": ltrp_enabled}


def _percentile_summary(values) -> dict[str, float | None]:
    if not values:
        return {"p50": None, "p95": None, "max": None}
    ordered = sorted(values)

    def percentile(fraction: float) -> float:
        position = (len(ordered) - 1) * fraction
        lower = int(position)
        upper = min(lower + 1, len(ordered) - 1)
        return ordered[lower] + (ordered[upper] - ordered[lower]) * (position - lower)

    return {"p50": round(percentile(0.50), 3), "p95": round(percentile(0.95), 3),
            "max": round(ordered[-1], 3)}


def _elapsed_ms(started: int | float) -> float:
    return round((time.perf_counter() - started) * 1000.0, 3)


class _TimestampedQueue(asyncio.Queue):
    """Keep the encoded-AU order; attach receive time for queue-delay metrics."""

    def put_nowait(self, item):
        super().put_nowait((time.perf_counter_ns(), item))


def length_prefixed_to_annex_b(message: bytes) -> tuple[bool, bytes]:
    """Convert the upstream framed hvcC access unit, with strict length limits."""
    if len(message) < 5 or len(message) > 16 * 1024 * 1024:
        raise ValueError("USB video access unit is outside its bounds")
    if int.from_bytes(message[:4], "big") != len(message) - 4 or message[4] > 2:
        raise ValueError("USB video access unit framing is invalid")
    offset, parts = 5, []
    while offset < len(message):
        if offset + 4 > len(message):
            raise ValueError("USB video NAL length is truncated")
        size = int.from_bytes(message[offset:offset + 4], "big")
        offset += 4
        if size < 2 or offset + size > len(message):
            raise ValueError("USB video NAL is truncated")
        parts.extend((b"\x00\x00\x00\x01", message[offset:offset + size]))
        offset += size
    if not parts:
        raise ValueError("USB video access unit is empty")
    return message[4] != 1, b"".join(parts)


class HevcDecoder:
    """Used only by one executor thread; returns full-range BT.709 I420."""
    def __init__(self) -> None:
        self.codec = None
        self.reformatter = None
        self.hwaccel = None
        self.hwaccel_name = os.environ.get("CM_USB_HWACCEL", "").strip().lower() or None
        if self.hwaccel_name in ("off", "none", "software"):
            self.hwaccel_name = None
        self.hwaccel_failed = False
        self.last_hwaccel = None

    def _new_codec(self):
        import av
        if self.hwaccel_name and not self.hwaccel_failed:
            try:
                from av.codec.hwaccel import HWAccel
                hardware = HWAccel(self.hwaccel_name)
                codec = av.CodecContext.create("hevc", "r", hwaccel=hardware)
                self.hwaccel = hardware
                self.last_hwaccel = self.hwaccel_name
                _LOG.info("USB HEVC decoder requests hardware acceleration: %s", self.hwaccel_name)
                return codec
            except Exception as exc:
                # Interface presence is not proof this GPU/driver can decode.
                self.hwaccel_failed = True
                self.last_hwaccel = None
                _LOG.warning("USB HEVC hardware decoder %s unavailable; using software: %s",
                             self.hwaccel_name, exc)
        return av.CodecContext.create("hevc", "r")

    def prepare(self):
        # Load FFmpeg DLLs before the device starts its low-latency UDP stream.
        import av
        self.codec = self._new_codec()
        self.codec.thread_count = 2
        self.codec.thread_type = "SLICE"
        self.reformatter = av.video.reformatter.VideoReformatter()

    def decode(self, message: bytes, reset: bool, quality: str, parameter_sets: bytes = b"", display_size=None):
        import av
        started = time.perf_counter()
        is_key, annex_b = length_prefixed_to_annex_b(message)
        timings = {"annexb_ms": _elapsed_ms(started)}
        if self.codec is None or reset or message[4] == 2:
            if not is_key:
                return None
            init_started = time.perf_counter()
            self.codec = self._new_codec()
            self.codec.thread_count = 2
            self.codec.thread_type = "SLICE"
            self.reformatter = av.video.reformatter.VideoReformatter()
            timings["init_ms"] = _elapsed_ms(init_started)
        decode_started = time.perf_counter()
        decoded = self.codec.decode(av.Packet((parameter_sets if is_key else b"") + annex_b))
        timings["decode_ms"] = _elapsed_ms(decode_started)
        if not decoded:
            return None
        frame = decoded[-1]
        source_width, source_height = frame.width, frame.height
        source_format = frame.format.name
        # Apply an actual display-matrix rotation, never a guessed UI orientation.
        rotate_started = time.perf_counter()
        rotation = round(frame.rotation) % 360
        if rotation:
            image = frame.to_image().rotate(rotation, expand=True)
            frame = av.VideoFrame.from_image(image)
        timings["rotate_ms"] = _elapsed_ms(rotate_started)
        width, height = frame.width, frame.height
        rotated_width, rotated_height = width, height
        visible_width, visible_height = width, height
        if display_size is not None:
            short, long = sorted(display_size)
            target = (long, short) if width >= height else (short, long)
            # CoreDevice pads HEVC to coding blocks (mini 6: 2272x1504).
            # Only trim that small pad, using the device's actual display info.
            if 0 <= width - target[0] < 64 and 0 <= height - target[1] < 64:
                visible_width, visible_height = target
        limit = 1280 if quality == "balanced" else 2266
        if max(visible_width, visible_height) > limit:
            scale = limit / max(visible_width, visible_height)
            width = max(2, round(width * scale / 2) * 2)
            height = max(2, round(height * scale / 2) * 2)
            visible_width = max(2, round(visible_width * scale / 2) * 2)
            visible_height = max(2, round(visible_height * scale / 2) * 2)
        # swscale performs resize and colour conversion in one pass; these
        # timings report the combined stage and whether a resize was requested.
        scaled = (width, height) != (rotated_width, rotated_height)
        reformat_started = time.perf_counter()
        # The existing AirPlay renderer and OBS source use full-range BT.709.
        # Convert real samples too, rather than merely changing their metadata.
        frame = self.reformatter.reformat(
            frame, width=width, height=height, format="yuv420p",
            src_colorspace=frame.colorspace if frame.colorspace in (1, 4, 5, 7, 9) else None,
            dst_colorspace="ITU709", src_color_range=frame.color_range or 1,
            dst_color_range="JPEG", threads=2,
        )
        timings["reformat_ms"] = _elapsed_ms(reformat_started)
        copy_started = time.perf_counter()
        planes = [bytes(plane) for plane in frame.planes]
        data = b"".join(planes)
        timings["copy_ms"] = _elapsed_ms(copy_started)
        timings["total_ms"] = _elapsed_ms(started)
        return {
            "width": visible_width, "height": visible_height,
            "strides": [plane.line_size for plane in frame.planes],
            "planeSizes": [len(plane) for plane in planes], "fullRange": True,
            "timings": timings,
            "producedAtMs": round(time.time() * 1000.0, 3),
            "hwaccel": self.last_hwaccel if getattr(self.codec, "is_hwaccel", False) else None,
            "scaled": scaled,
            "sourceFormat": source_format,
            "sourceWidth": source_width,
            "sourceHeight": source_height,
        }, data


class CoreDeviceMediaSession:
    def __init__(self, udid: str, on_frame: Callable, on_error: Callable) -> None:
        self.udid, self.on_frame, self.on_error = udid, on_frame, on_error
        self.stack = contextlib.AsyncExitStack()
        self.server = None
        self.hid = None
        self.queue = None
        self.tasks: list[asyncio.Task] = []
        self.video_enabled = False
        self.quality = "sharp"
        self.reset_decoder = True
        self.error: Exception | None = None
        self.decoder = HevcDecoder()
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="usb-video-decode")
        self._stage_windows = {
            name: deque(maxlen=240) for name in
            ("queue_ms", "annexb_ms", "init_ms", "decode_ms", "rotate_ms",
             "reformat_ms", "copy_ms", "total_ms")
        }
        self._queue_depths = deque(maxlen=240)
        self._decode_finish = deque(maxlen=240)
        self._decoded_frames = 0
        self._decode_errors = 0
        self._last_hwaccel = None
        self._last_scaled = False
        self.closed = False
        self.close_requested = False
        self.hid_lock = asyncio.Lock()
        self.decode_failures = 0
        self.video_generation = 0
        self.display_size = None
        self.stream_quality = None
        self.native_capture = None
        self.native_ready = False
        self.close_task = None
        self.touch_companion = None
        self.lockdown_client = None
        self.tunnel = None
        self._owned_operations: dict[asyncio.Task, str] = {}
        self._task_roles: dict[str, asyncio.Task] = {}
        self._stream_start_failed = False
        self._upstream_receive = None
        self._receive_transport_error: Exception | None = None

    def request_close(self) -> None:
        """Ask an in-progress handshake to stop at its next safe checkpoint."""
        self.close_requested = True

    def _check_close_requested(self) -> None:
        if self.close_requested:
            raise asyncio.CancelledError("USB media session close requested")

    def _start_owned_operation(self, awaitable, label: str, timeout: float | None) -> asyncio.Task:
        async def bounded_operation():
            try:
                if timeout is None:
                    return await awaitable
                return await asyncio.wait_for(awaitable, timeout)
            except asyncio.TimeoutError:
                _LOG.warning("USB media setup operation %s timed out after %.1fs",
                             label, timeout)
                raise

        task = asyncio.create_task(bounded_operation(), name=f"usb-media-{label}")
        self._owned_operations[task] = label
        return task

    async def _await_owned_operation(self, awaitable, label, timeout: float | None):
        """Shield setup operations so cancellation cannot strand partial resources."""
        task = self._start_owned_operation(awaitable, label, timeout)
        try:
            return await asyncio.shield(task)
        finally:
            if task.done():
                self._owned_operations.pop(task, None)

    async def _close_lockdown_client(self) -> None:
        client = self.lockdown_client
        if client is None:
            return

        async def close_owned_client():
            await client.__aexit__(None, None, None)
            if self.lockdown_client is client:
                self.lockdown_client = None

        await self._await_owned_operation(
            close_owned_client(), "lockdown-close", _SETUP_CLOSE_TIMEOUT
        )

    async def __aenter__(self):
        from pymobiledevice3.lockdown import create_using_usbmux
        from pymobiledevice3.remote.userspace_tunnel import UserspaceRsdTunnel
        from pymobiledevice3.remote.core_device.screen_stream import ScreenStreamServer, _SubState
        try:
            self._check_close_requested()
            await asyncio.get_running_loop().run_in_executor(self.executor, self.decoder.prepare)
            self._check_close_requested()
            if self.quality == "native":
                from .native_usb import NativeUsbCapture
                self.native_capture = NativeUsbCapture(self.udid, self._native_frame, self._native_error)
                # QuickTime may re-enumerate USB. Complete it BEFORE creating
                # the CoreDevice tunnel and the authenticated HID surfaces.
                await self.native_capture.start()
                self._check_close_requested()
                self.stream_quality = "native"
                self.native_ready = True
                return self

            async def open_lockdown_client():
                client = await create_using_usbmux(
                    serial=self.udid, autopair=False, connection_type="USB"
                )
                # create_using_usbmux owns a partially opened ServiceConnection
                # until it returns; retain the result before this task completes
                # so teardown can close it even if the waiter was cancelled.
                self.lockdown_client = client
                return client

            device = await self._await_owned_operation(
                open_lockdown_client(), "lockdown-open", None
            )
            self._check_close_requested()
            developer_mode = await self._await_owned_operation(
                device.get_developer_mode_status(), "developer-mode-check", 8
            )
            self._check_close_requested()
            await self._close_lockdown_client()
            self._check_close_requested()
            if not developer_mode:
                raise RuntimeError("iPad 开发者模式尚未开启，请开启并解锁后重新连接。")

            # Explicitly disable the Bonjour/Wi-Fi fallback: USB must mean USB.
            self.tunnel = UserspaceRsdTunnel(
                serial=self.udid, autopair=False, remotepairing_fallback=False
            )
            self.rsd = await asyncio.wait_for(
                self.stack.enter_async_context(self.tunnel), 20
            )
            self._check_close_requested()
            from pymobiledevice3.remote.core_device.device_info import DeviceInfoService

            async def read_display_info():
                info_service = DeviceInfoService(self.rsd)
                try:
                    await info_service.connect()
                    return await asyncio.wait_for(info_service.get_display_info(), 4)
                finally:
                    # CoreDeviceService.close() is tolerant of a failed connect,
                    # unlike relying on __aexit__ after a failed __aenter__.
                    await info_service.close()

            display_info = await self._await_owned_operation(
                read_display_info(), "display-info", _DISPLAY_INFO_TIMEOUT
            )
            self._check_close_requested()
            primary = next((display for display in display_info.get("displays", []) if display.get("primary")), {})
            native_size = primary.get("nativeSize", [])
            if len(native_size) == 2 and all(isinstance(value, (int, float)) and 1 <= value <= 8192 for value in native_size):
                self.display_size = tuple(round(value) for value in native_size)
            self.stream_quality = self.quality
            stream_options = usb_stream_options(self.stream_quality)
            self.server = ScreenStreamServer(self.rsd, **stream_options)
            self._upstream_receive = self.server._udp_recv_and_depacketize
            # The pinned upstream loop intentionally returns on OSError. Wrap
            # recv so the original transport exception remains available to
            # terminal diagnostics instead of becoming a generic cable hint.
            self.server._udp_recv_and_depacketize = self._receive_with_diagnostics
            _LOG.info("USB video quality=%s ltrp=%s decoder=FFmpeg",
                      self.stream_quality, stream_options["ltrp_enabled"])
            self.queue = _TimestampedQueue(maxsize=8)
            self.server._subscribers[self.queue] = _SubState()

            async def start_stream():
                try:
                    await self.server._ensure_fresh_stream()
                except BaseException:
                    self._stream_start_failed = True
                    raise

            await self._await_owned_operation(
                start_stream(), "screen-stream-start", _STREAM_START_TIMEOUT
            )
            self._check_close_requested()
            self._task_roles = {
                "consume": asyncio.create_task(self._consume(), name="usb-media-consume"),
                "rctl": asyncio.create_task(
                    self._watch_background("RCTL feedback", self.server._rctl_feedback_loop()),
                    name="usb-media-rctl",
                ),
                "keyframe_recovery": asyncio.create_task(
                    self._watch_background("keyframe recovery", self._recover_keyframe()),
                    name="usb-media-keyframe-recovery",
                ),
            }
            self.tasks = list(self._task_roles.values())
            # Match the authentication settling used by upstream touch_session.
            await asyncio.sleep(0.5)
            self._check_close_requested()
            if self.error is not None:
                raise self.error
            self.native_ready = True
            return self
        except BaseException:
            self.request_close()
            try:
                await self.__aexit__(None, None, None)
            except Exception:
                _LOG.exception("USB media cleanup failed while unwinding session setup")
            raise

    def set_video(self, enabled: bool, quality: str | None = None) -> None:
        quality = quality or self.quality
        if self.stream_quality is not None and quality != self.stream_quality:
            raise RuntimeError("切换 USB 画质需要先停止映射和投屏，再重新开启。")
        if enabled != self.video_enabled or quality != self.quality:
            self.video_generation += 1
        self.video_enabled, self.quality = enabled, quality

    def _native_frame(self, metadata, data):
        if (self.native_ready and self.video_enabled and not self.closed
                and not self.close_requested and self.error is None):
            self.on_frame(metadata, data)

    def _native_error(self, error):
        self._report_fatal(error)

    async def _receive_with_diagnostics(self, transport) -> None:
        class ReceiveProxy:
            def __init__(proxy_self, original):
                proxy_self.original = original

            async def recv(proxy_self, size):
                try:
                    return await proxy_self.original.recv(size)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    self._receive_transport_error = exc
                    raise

            def __getattr__(proxy_self, name):
                return getattr(proxy_self.original, name)

        await self._upstream_receive(ReceiveProxy(transport))

    def _report_fatal(self, error: Exception) -> None:
        """Record terminal state before notifying the owner, exactly once."""
        if self.error is not None or self.closed or self.close_requested:
            return
        self.error = error
        _LOG.error("USB media session entered terminal error: %s: %s",
                   type(error).__name__, error)
        try:
            self.on_error(error)
        except Exception:
            _LOG.exception("USB media terminal-error callback failed")

    async def _watch_background(self, label: str, operation) -> None:
        try:
            await operation
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._report_fatal(ConnectionError(
                f"USB {label} task failed: {type(exc).__name__}: {exc}"
            ))
        else:
            if not self.closed and not self.close_requested:
                self._report_fatal(ConnectionError(f"USB {label} task ended unexpectedly"))

    async def enable_touch(self) -> None:
        from pymobiledevice3.remote.core_device.hid_service import UniversalHIDServiceService
        async with self.hid_lock:
            if self.quality == "native":
                if self.touch_companion is None:
                    from .native_touch import NativeTouchSession
                    # The native owner exports its existing USB handle's mux
                    # channel. Never reopen the detached device via Apple USB.
                    companion = NativeTouchSession(self.native_capture, self._native_error)
                    try:
                        await companion.__aenter__()
                    except BaseException:
                        await companion.__aexit__(None, None, None)
                        raise
                    self.touch_companion = companion
                return
            if self.hid is None:
                self.hid = await asyncio.wait_for(self.stack.enter_async_context(UniversalHIDServiceService(self.rsd)), 10)

    async def _recover_keyframe(self):
        # Recover a bounded encoded-queue drop without restarting the media
        # session that authenticates held game touches.
        while True:
            await asyncio.sleep(1)
            if self.server._subscribers[self.queue].needs_key:
                self.server._request_recovery_idr(reason="usb-waiting-for-key")

    async def send(self, contacts) -> None:
        if self.closed or self.close_requested or self.error is not None:
            raise ConnectionError(f"USB 会话已中断：{self.error or '已关闭'}")
        await self.enable_touch()
        if self.touch_companion is not None:
            return await self.touch_companion.send(contacts)
        await CoreDeviceBackend(self.hid).send(contacts)

    async def _consume(self) -> None:
        try:
            while True:
                try:
                    enqueued_ns, message = await asyncio.wait_for(
                        self.queue.get(), _QUEUE_WAIT_TIMEOUT
                    )
                except asyncio.TimeoutError:
                    receive_task = getattr(self.server, "_active_recv_task", None)
                    if receive_task is not None and receive_task.done():
                        if self._receive_transport_error is not None:
                            receive_error = self._receive_transport_error
                            detail = f"{type(receive_error).__name__}: {receive_error}"
                        elif receive_task.cancelled():
                            receive_error = None
                            detail = "接收任务被取消"
                        else:
                            receive_error = receive_task.exception()
                            detail = (
                                f"{type(receive_error).__name__}: {receive_error}"
                                if receive_error is not None else "接收任务已结束且未提供异常"
                            )
                        raise ConnectionError(f"USB RTP 视频接收已结束：{detail}") from (
                            receive_error if receive_task is not None and not receive_task.cancelled() else None
                        )
                    continue
                queue_ms = max(0.0, (time.perf_counter_ns() - enqueued_ns) / 1_000_000.0)
                queue_depth = self.queue.qsize()
                # Keep the HEVC reference pictures current while a mapping lease
                # holds the USB session open. Toggling video output must not wait
                # for a fresh IDR or restart the stream authenticating live HID.
                reset, self.reset_decoder = self.reset_decoder, False
                generation = self.video_generation
                parameters = b"".join(b"\x00\x00\x00\x01" + nal for nal in
                                      (self.server._vps_nal, self.server._sps_nal, self.server._pps_nal) if nal)
                try:
                    result = await asyncio.get_running_loop().run_in_executor(
                        self.executor, self.decoder.decode, message, reset, self.quality, parameters, self.display_size)
                    self.decode_failures = 0
                except Exception as exc:
                    self.decode_failures += 1
                    self._decode_errors += 1
                    if self.decode_failures == 1:
                        _LOG.warning("USB HEVC decode failed: %s: %s", type(exc).__name__, exc)
                    if self.decode_failures == 10:
                        self._report_fatal(RuntimeError(f"USB 视频解码连续失败：{exc}"))
                        return
                    self.reset_decoder = True
                    state = self.server._subscribers.get(self.queue)
                    if state is not None:
                        state.mark_needs_key(asyncio.get_running_loop().time())
                    self.server._request_recovery_idr(reason="usb-decoder-recovery")
                    continue
                if result is not None:
                    self._record_pipeline(queue_ms, queue_depth, result[0])
                if (result is not None and self.video_enabled and generation == self.video_generation
                        and self.error is None and not self.close_requested and not self.closed):
                    self.on_frame(*result)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._report_fatal(exc)

    def _record_pipeline(self, queue_ms: float, queue_depth: int, metadata: dict) -> None:
        timings = metadata.get("timings") or {}
        for name, window in self._stage_windows.items():
            value = queue_ms if name == "queue_ms" else timings.get(name)
            if isinstance(value, (int, float)) and math.isfinite(value) and value >= 0:
                window.append(float(value))
        self._queue_depths.append(queue_depth)
        self._decoded_frames += 1
        self._decode_finish.append(time.monotonic())
        self._last_hwaccel = metadata.get("hwaccel")
        self._last_scaled = bool(metadata.get("scaled"))

    def pipeline_snapshot(self) -> dict:
        """Host-observed stage timings; the encoded-AU queue is never display-held."""
        now = time.monotonic()
        while self._decode_finish and self._decode_finish[0] < now - 2.0:
            self._decode_finish.popleft()
        span = (self._decode_finish[-1] - self._decode_finish[0]) if len(self._decode_finish) > 1 else 0.0
        snapshot = {
            "samples": len(self._stage_windows["total_ms"]),
            "decode_hz": round((len(self._decode_finish) - 1) / span, 1) if span > 0 else None,
            "decoded_frames": self._decoded_frames,
            "decode_errors": self._decode_errors,
            "queue_depth_last": self._queue_depths[-1] if self._queue_depths else None,
            "queue_depth_max": max(self._queue_depths) if self._queue_depths else None,
            "hwaccel": self._last_hwaccel,
            "scaled": self._last_scaled,
        }
        server = self.server
        if server is not None:
            receive_task = getattr(server, "_active_recv_task", None)
            rtcp_task = getattr(server, "_active_rtcp_task", None)
            subscribers = getattr(server, "_subscribers", {})
            subscriber_state = subscribers.get(self.queue) if self.queue is not None else None
            snapshot.update({
                "rtp_packets_received": int(getattr(server, "_rtp_packets_received", 0) or 0),
                "rtp_frames_received": int(getattr(server, "_rtp_frames_received", 0) or 0),
                "active_recv_task": self._task_state(receive_task),
                "active_rtcp_task": self._task_state(rtcp_task),
                "subscriber_count": len(subscribers),
                "subscriber_attached": subscriber_state is not None,
                "subscriber_needs_key": (
                    bool(subscriber_state.needs_key) if subscriber_state is not None else None
                ),
                "subscriber_needs_key_age_ms": (
                    max(0.0, round((asyncio.get_running_loop().time() - subscriber_state.needs_key_since) * 1000, 1))
                    if subscriber_state is not None and subscriber_state.needs_key else None
                ),
                "rctl_task": self._task_state(self._task_roles.get("rctl")),
                "keyframe_recovery_task": self._task_state(self._task_roles.get("keyframe_recovery")),
                "receive_transport_error": (
                    f"{type(self._receive_transport_error).__name__}: {self._receive_transport_error}"
                    if self._receive_transport_error is not None else None
                ),
            })
        else:
            snapshot.update({
                "rtp_packets_received": 0,
                "rtp_frames_received": 0,
                "active_recv_task": "not_started",
                "active_rtcp_task": "not_started",
                "subscriber_count": 0,
                "subscriber_attached": False,
                "subscriber_needs_key": None,
                "subscriber_needs_key_age_ms": None,
                "rctl_task": "not_started",
                "keyframe_recovery_task": "not_started",
                "receive_transport_error": None,
            })
        if self.tunnel is not None:
            watcher = getattr(self.tunnel, "_transport_watcher", None)
            snapshot["tunnel_open"] = getattr(self.tunnel, "_exit_stack", None) is not None
            snapshot["tunnel_transport_watcher"] = self._task_state(watcher)
        else:
            snapshot["tunnel_open"] = False
            snapshot["tunnel_transport_watcher"] = "not_started"
        snapshot["terminal_error"] = (
            f"{type(self.error).__name__}: {self.error}" if self.error is not None else None
        )
        for name, window in self._stage_windows.items():
            snapshot[name] = _percentile_summary(window)
        return snapshot

    @staticmethod
    def _task_state(task) -> str:
        if task is None:
            return "not_started"
        if task.cancelled():
            return "cancelled"
        if not task.done():
            return "running"
        try:
            error = task.exception()
        except asyncio.CancelledError:
            return "cancelled"
        return f"failed:{type(error).__name__}" if error is not None else "completed"

    async def __aexit__(self, *_):
        self.request_close()
        if self.close_task is None:
            self.close_task = asyncio.create_task(self._close(), name="usb-media-close")
        return await asyncio.shield(self.close_task)

    async def _drain_owned_operations(self) -> None:
        pending = tuple(self._owned_operations.items())
        if not pending:
            return
        started = time.perf_counter()
        labels = ", ".join(label for _, label in pending)
        _LOG.info("USB media teardown waiting for in-flight setup operations: %s", labels)
        results = await asyncio.gather(
            *(asyncio.shield(task) for task, _ in pending), return_exceptions=True
        )
        for (task, label), result in zip(pending, results):
            self._owned_operations.pop(task, None)
            if isinstance(result, Exception):
                _LOG.warning("USB media setup operation %s failed during teardown: %s: %s",
                             label, type(result).__name__, result, exc_info=result)
            elif isinstance(result, asyncio.CancelledError):
                error = RuntimeError(f"USB media setup operation {label} was cancelled before cleanup")
                _LOG.warning("%s", error)
        _LOG.info("USB media teardown drained setup operations in %.1f ms", _elapsed_ms(started))

    async def _cleanup_step(self, label: str, operation, timeout: float | None,
                            errors: list[Exception], *, best_effort: bool = False):
        started = time.perf_counter()
        _LOG.info("USB media teardown step started: %s (timeout=%s)",
                  label, f"{timeout:.1f}s" if timeout is not None else "none")
        try:
            if timeout is None:
                result = await operation
            else:
                result = await asyncio.wait_for(operation, timeout)
        except Exception as exc:
            if not best_effort:
                errors.append(exc)
            if isinstance(exc, asyncio.TimeoutError):
                _LOG.warning("USB media teardown step timed out: %s after %.1f ms",
                             label, _elapsed_ms(started))
            else:
                _LOG.warning("USB media teardown step failed: %s after %.1f ms: %s: %s",
                             label, _elapsed_ms(started), type(exc).__name__, exc,
                             exc_info=(type(exc), exc, exc.__traceback__))
            return None
        _LOG.info("USB media teardown step completed: %s in %.1f ms",
                  label, _elapsed_ms(started))
        return result

    async def _cancel_and_join(self, tasks, label: str, timeout: float,
                               errors: list[Exception]) -> None:
        unique = tuple(dict.fromkeys(task for task in tasks if task is not None
                                     and task is not asyncio.current_task()))
        if not unique:
            return
        for task in unique:
            if not task.done():
                task.cancel()

        async def join_tasks():
            outcomes = await asyncio.gather(*unique, return_exceptions=True)
            for task, outcome in zip(unique, outcomes):
                if isinstance(outcome, Exception) and not isinstance(outcome, asyncio.CancelledError):
                    role = task.get_name()
                    _LOG.warning("USB media background task %s failed while stopping: %s: %s",
                                 role, type(outcome).__name__, outcome,
                                 exc_info=(type(outcome), outcome, outcome.__traceback__))

        await self._cleanup_step(label, join_tasks(), timeout, errors)

    async def _close(self):
        self.closed = True
        errors: list[Exception] = []

        # Shielded setup can still own a lockdown connection, DeviceInfo service,
        # or a partially established stream. Finish it before touching those
        # resources so teardown never races an opening and the broker's barrier
        # remains authoritative.
        await self._drain_owned_operations()

        if self.server is not None:
            if self.queue is not None:
                self.server._subscribers.pop(self.queue, None)
            pli_tasks = tuple(getattr(self.server, "_pli_tasks", ()))
            await self._cancel_and_join(
                (*self.tasks, *pli_tasks), "stop RTP subscriptions and feedback", 
                _CLOSE_TASKS_TIMEOUT, errors,
            )
            self.tasks.clear()
            self._task_roles.clear()
            if hasattr(self.server, "_pli_tasks"):
                self.server._pli_tasks.clear()

            service = getattr(self.server, "_active_service", None)
            if service is not None:
                response = await self._cleanup_step(
                    "device stop_media_stream(stop_all=True)",
                    service.stop_media_stream(stop_all=True),
                    _CLOSE_MEDIA_STREAM_TIMEOUT, errors, best_effort=True,
                )
                if response is not None:
                    _LOG.info("USB media device stop confirmation: %r", response)
            elif self._stream_start_failed and self.rsd is not None:
                # ScreenStreamServer only publishes its DisplayService after a
                # successful start response. If setup failed earlier, ask the
                # device to clear a possibly accepted partial start on a fresh
                # service connection while the tunnel is still available.
                from pymobiledevice3.remote.core_device.display_service import DisplayService
                response = await self._cleanup_step(
                    "device stop partial media start",
                    DisplayService.stop_all_streams(self.rsd),
                    _CLOSE_MEDIA_STREAM_TIMEOUT, errors, best_effort=True,
                )
                if response is not None:
                    _LOG.info("USB media partial-start stop confirmation: %r", response)

            await self._cleanup_step(
                "stop active RTP stream", self.server._stop_active_stream(),
                _CLOSE_ACTIVE_STREAM_TIMEOUT, errors,
            )

        if self.lockdown_client is not None:
            client = self.lockdown_client

            async def close_remaining_lockdown():
                await client.__aexit__(None, None, None)
                if self.lockdown_client is client:
                    self.lockdown_client = None

            await self._cleanup_step(
                "close remaining usbmux lockdown service", close_remaining_lockdown(),
                _SETUP_CLOSE_TIMEOUT, errors,
            )

        # AsyncExitStack is LIFO: HID services close before the RSD tunnel.
        await self._cleanup_step(
            "close HID/CoreDevice services and RSD tunnel", self.stack.aclose(),
            _CLOSE_SERVICES_TIMEOUT if self.quality != "native" else None, errors,
        )

        # Keep native teardown's established long, untimed behavior and retain
        # its failures. The companion owns the relay/HID first, then capture.
        if self.touch_companion is not None:
            await self._cleanup_step(
                "close native touch companion",
                self.touch_companion.__aexit__(None, None, None), None, errors,
            )
        if self.native_capture is not None:
            await self._cleanup_step(
                "close native USB capture", self.native_capture.close(), None, errors,
            )

        try:
            self.executor.shutdown(wait=False, cancel_futures=True)
        except Exception as exc:
            errors.append(exc)
            _LOG.warning("USB media decoder executor shutdown failed: %s: %s",
                         type(exc).__name__, exc, exc_info=True)

        if errors:
            if len(errors) == 1:
                raise errors[0]
            raise ExceptionGroup("USB media teardown had errors", errors)
