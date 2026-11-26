"""One USB session, independent video/touch leases, and a bounded local frame pipe."""
from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import copy
from io import BytesIO
import hmac
import json
import logging
import secrets
import struct
import threading
import time
from collections import deque

from .usb_media import CoreDeviceMediaSession


_LOG = logging.getLogger(__name__)
_CLEANUP_TIMEOUT = 30
_NATIVE_CLEANUP_TIMEOUT = 40
_HANDSHAKE_CLOSE_GRACE = 1.5


def media_packet(kind: int, metadata: dict, payload: bytes = b"") -> bytes:
    meta = json.dumps(metadata, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
    if kind not in (1, 2, 3) or len(meta) > 16384 or len(payload) > 64 * 1024 * 1024:
        raise ValueError("USB local media packet is outside its bounds")
    return struct.pack("<4sBBHII", b"CMU1", 1, kind, 0, len(meta), len(payload)) + meta + payload


def idle_status():
    return {"source": "usb", "audioSupported": False, "phase": "idle", "running": False,
            "receiverName": "USB", "quality": "sharp", "devices": [], "selectedDeviceId": None,
            "width": 0, "height": 0, "fps": 0, "receivedFrames": 0, "droppedFrames": 0,
            "frameAgeMs": None, "message": "连接 iPad 数据线后开启 USB 投屏"}


class _Peer:
    def __init__(self, writer):
        self.writer, self.event = writer, asyncio.Event()
        self.frame = None
        self.status = None

    async def run(self):
        while True:
            await self.event.wait()
            self.event.clear()
            if self.status is not None:
                packet, self.status = self.status, None
                self.writer.write(packet)
            if self.frame is not None:
                packet, self.frame = self.frame, None
                self.writer.write(packet)
            await asyncio.wait_for(self.writer.drain(), 1.5)


class _TouchProxy:
    def __init__(self, broker, token):
        self.broker, self.token = broker, token

    async def send(self, contacts):
        await self.broker._await(self.broker._send(self.token, tuple(contacts)))


class UsbSessionBroker:
    def __init__(self, *, media_factory=CoreDeviceMediaSession, connection_check=None):
        self.factory = media_factory
        self.connection_check = connection_check
        self.lock = threading.RLock()
        self.thread = None
        self.loop = None
        self.ready = threading.Event()
        self.closed = False
        self.status = idle_status()
        self.udid = None
        self.media = None
        self.connect_task = None
        self.video = False
        self.touch_tokens: set[str] = set()
        self.tcp_server = None
        self.peers: set[_Peer] = set()
        self.peer_tasks: set[asyncio.Task] = set()
        self.token = None
        self.port = None
        self.heartbeat = None
        self.last_frame_at = None
        self.frame_times = deque(maxlen=120)
        self.sequence = 0
        self.latest_frame = None
        self.lifecycle = None
        self.video_generation = 0
        self.media_generation = 0
        self.opening_quality = None
        self.opening_media = None
        self.cleanup_task = None
        self.cleanup_quality = None
        self.diagnostics_task = None
        self._rtp_first_ext = None
        self._rtp_last_packets = 0
        self._rtp_last_highest = 0

    def _start_loop(self):
        with self.lock:
            if self.closed:
                raise RuntimeError("USB 会话管理器已关闭")
            if self.thread is None:
                self.thread = threading.Thread(target=self._thread_main, name="usb-device-session", daemon=True)
                self.thread.start()
        if not self.ready.wait(2):
            raise TimeoutError("USB 会话线程启动超时")

    def _thread_main(self):
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        self.lifecycle = asyncio.Lock()
        self.ready.set()
        try:
            self.loop.run_forever()
        finally:
            tasks = asyncio.all_tasks(self.loop)
            for task in tasks:
                task.cancel()
            if tasks:
                self.loop.run_until_complete(asyncio.gather(*tasks, return_exceptions=True))
            self.loop.close()

    def _submit(self, coroutine):
        try:
            self._start_loop()
            return asyncio.run_coroutine_threadsafe(coroutine, self.loop)
        except BaseException:
            coroutine.close()
            raise

    async def _await(self, coroutine):
        return await asyncio.wrap_future(self._submit(coroutine))

    def get_status(self):
        with self.lock:
            status = copy.deepcopy(self.status)
        task = self.cleanup_task
        status["cleanupPending"] = task is not None and not task.done()
        status["cleanupFailed"] = bool(task is not None and task.done() and
                                       not task.cancelled() and task.exception() is not None)
        return status

    def start_video(self, udid: str, quality: str = "sharp"):
        if not isinstance(udid, str) or not udid.strip() or len(udid) > 256:
            raise ValueError("USB 投屏必须选择已连接 iPad 的 UDID")
        if quality not in ("sharp", "balanced", "native"):
            raise ValueError("USB 投屏画质必须是 sharp、balanced 或 native")
        future = self._submit(self._start_video(udid.strip(), quality))
        try:
            return future.result(3)
        except concurrent.futures.TimeoutError:
            future.cancel()
            raise TimeoutError("USB 投屏本地通道启动超时") from None

    def stop_video(self):
        if self.thread is None:
            return self.get_status()
        return self._submit(self._stop_video()).result(45)

    def capture_frame(self, udid: str) -> bytes:
        """Read the already received frame; never create a competing USB tunnel."""
        async def latest():
            if udid != self.udid or self.latest_frame is None or self.last_frame_at is None or time.monotonic() - self.last_frame_at > 1.5:
                raise RuntimeError("USB 画面尚未到帧或已中断，暂时无法读取截图。")
            return self.latest_frame
        packet = self._submit(latest()).result(2)
        meta_size = struct.unpack_from("<I", packet, 8)[0]
        metadata = json.loads(packet[16:16 + meta_size])
        data = packet[16 + meta_size:]
        import av
        frame = av.VideoFrame(metadata["width"], metadata["height"], "yuv420p")
        offset = 0
        for plane, stride, size in zip(frame.planes, metadata["strides"], metadata["planeSizes"]):
            packed = bytearray(plane.buffer_size)
            for row in range(plane.height):
                start = offset + row * stride
                packed[row * plane.line_size:row * plane.line_size + plane.width] = data[start:start + plane.width]
            plane.update(packed)
            offset += size
        frame.color_range = 2
        frame.colorspace = 1
        output = BytesIO()
        frame.to_image().save(output, format="PNG")
        return output.getvalue()

    def touch_backend(self, udid: str):
        @contextlib.asynccontextmanager
        async def lease():
            if not isinstance(udid, str) or not udid.strip():
                raise ValueError("真实输出必须指定 iPad UDID")
            token = secrets.token_hex(16)
            try:
                await self._await(self._acquire_touch(udid.strip(), token))
                yield _TouchProxy(self, token)
            finally:
                await self._await(self._release_touch(token))
        return lease()

    def _bind_device(self, udid):
        if self.udid is not None and self.udid != udid:
            raise RuntimeError("USB 视频与映射必须使用同一台 iPad；请先停止当前会话。")
        self.udid = udid

    async def _ensure_media(self):
        await self._wait_cleanup()
        if not self.video and not self.touch_tokens:
            raise asyncio.CancelledError
        if self.media is not None:
            return self.media
        if self.connect_task is None:
            self.connect_task = asyncio.create_task(self._open_media())
        return await asyncio.shield(self.connect_task)

    async def _open_media(self):
        generation = self.media_generation
        requested_quality = self.status["quality"]
        self.opening_quality = requested_quality
        def on_frame(metadata, data):
            if generation == self.media_generation:
                self._frame(metadata, data)
        def on_error(error):
            if generation == self.media_generation:
                self._media_error(error)
        if requested_quality != "native":
            connection_check = self.connection_check
            if connection_check is None and self.factory is CoreDeviceMediaSession:
                from .usb_diagnostics import check_usb_connection
                connection_check = check_usb_connection
            if connection_check is not None:
                await connection_check(self.udid)
        adapter = self.factory(self.udid, on_frame, on_error)
        self.opening_media = adapter
        # Enable decoding before negotiation can deliver its one initial IDR.
        # Waiting until __aenter__ returns would drain that keyframe as unused.
        adapter.set_video(self.video, requested_quality)
        media = await adapter.__aenter__()
        if generation != self.media_generation:
            # The retirement task owns this adapter, including a late successful
            # handshake. Never publish it into a newer video/touch session.
            raise asyncio.CancelledError
        self.media, self.opening_media = media, None
        self.media.set_video(self.video, requested_quality)
        self._rtp_first_ext = None
        self._rtp_last_packets = 0
        self._rtp_last_highest = 0
        return self.media

    async def _start_video(self, udid, quality):
        async with self.lifecycle:
            return await self._start_video_locked(udid, quality)

    async def _start_video_locked(self, udid, quality):
        if self.video and self.status["phase"] == "error":
            await self._stop_video_locked(wait_for_media=False)
        if quality == "native" and self.touch_tokens and self.media is None:
            raise RuntimeError("原生 USB 采集需要先停止映射，待 USB 重新连接后再开启。")
        self._bind_device(udid)
        stream_quality = getattr(self.media, "stream_quality", None) or self.opening_quality
        if stream_quality is not None and stream_quality != quality:
            raise RuntimeError("切换 USB 画质需要先停止映射和投屏，再重新开启。")
        if self.video:
            return {"port": self.port, "token": self.token, "status": self.get_status()}
        self.token = secrets.token_hex(32)
        try:
            self.tcp_server = await asyncio.start_server(self._accept, "127.0.0.1", 0, limit=1024)
            self.port = self.tcp_server.sockets[0].getsockname()[1]
            self.video = True
            self.last_frame_at, self.latest_frame = None, None
            self.frame_times.clear()
            self.sequence = 0
            with self.lock:
                history = {key: self.status[key] for key in ("lastFatalError", "lastFatalDiagnostics") if key in self.status}
                self.status = {**idle_status(), "quality": quality, "phase": "starting", "running": True,
                               "selectedDeviceId": f"usb:{udid}",
                               "devices": [{"id": f"usb:{udid}", "name": "iPad · USB"}],
                               "message": "正在通过 USB 建立画面连接…"}
                self.status.update(history)
            self.heartbeat = asyncio.create_task(self._heartbeat())
            self.video_generation += 1
            asyncio.create_task(self._warm_video(self.video_generation))
            return {"port": self.port, "token": self.token, "status": self.get_status()}
        except BaseException:
            await self._stop_video_locked()
            raise

    async def _warm_video(self, generation):
        try:
            media = await self._ensure_media()
            if self.video and generation == self.video_generation:
                media.set_video(True, self.status["quality"])
                if self.last_frame_at is None:
                    self._status_update(phase="waiting", message="USB 会话已建立，等待首帧…")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if self.video and generation == self.video_generation:
                self._media_error(exc)

    async def _acquire_touch(self, udid, token):
        async with self.lifecycle:
            self._bind_device(udid)
            self.touch_tokens.add(token)
        try:
            media = await self._ensure_media()
            if token not in self.touch_tokens or media is not self.media:
                raise ConnectionError("USB 映射会话已失效，请重新开始映射。")
            await media.enable_touch()
            if token not in self.touch_tokens or media is not self.media:
                raise ConnectionError("USB 映射会话已失效，请重新开始映射。")
        except BaseException:
            await self._release_touch(token)
            raise

    async def _send(self, token, contacts):
        if token not in self.touch_tokens or self.media is None:
            raise ConnectionError("USB 映射会话已失效")
        media = self.media
        try:
            await asyncio.wait_for(media.send(contacts), 1.25)
        except Exception as exc:
            if media is self.media:
                self._media_error(exc)
            raise

    async def _release_touch(self, token):
        async with self.lifecycle:
            self.touch_tokens.discard(token)
            await self._close_if_unused()

    async def _close_if_unused(self, *, wait=True):
        if self.video or self.touch_tokens:
            return
        self._retire_media()
        if wait:
            await self._wait_cleanup()
        self.udid = None

    def _retire_media(self):
        if self.cleanup_task is not None:
            return
        self.media_generation += 1
        task, self.connect_task = self.connect_task, None
        media = self.media if self.media is not None else self.opening_media
        self.media, self.opening_media = None, None
        quality, self.opening_quality = self.opening_quality, None
        if media is None and task is None:
            return
        self.cleanup_quality = quality
        if media is not None and hasattr(media, "request_close"):
            media.request_close()
        self.cleanup_task = asyncio.create_task(self._dispose_media(task, media, quality))
        self.cleanup_task.add_done_callback(self._cleanup_finished)

    @staticmethod
    def _cleanup_finished(task):
        if not task.cancelled() and task.exception() is not None:
            exc = task.exception()
            _LOG.error("USB session teardown failed; reopening remains blocked",
                       exc_info=(type(exc), exc, exc.__traceback__))

    async def _dispose_media(self, task, media, quality):
        started = time.monotonic()
        _LOG.info("USB session teardown begin quality=%s connecting=%s", quality, task is not None and not task.done())
        if task is not None and not task.done():
            # A compatible handshake checks request_close at ownership
            # boundaries. Give it time to roll back before cancelling a wait.
            if media is not None and hasattr(media, "request_close") and quality != "native":
                await asyncio.wait((task,), timeout=_HANDSHAKE_CLOSE_GRACE)
            if not task.done():
                task.cancel()
        if task is not None:
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception as exc:
                _LOG.info("USB handshake ended during teardown: %s: %s", type(exc).__name__, exc)
        if media is not None:
            await media.__aexit__(None, None, None)
        _LOG.info("USB session teardown complete elapsed_ms=%.1f", (time.monotonic() - started) * 1000)

    async def _wait_cleanup(self):
        task = self.cleanup_task
        if task is None:
            return
        timeout = _NATIVE_CLEANUP_TIMEOUT if self.cleanup_quality == "native" else _CLEANUP_TIMEOUT
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout)
        except asyncio.TimeoutError:
            if task.done():
                raise
            _LOG.warning("USB teardown still pending after %ss; keeping the session barrier", timeout)
            raise RuntimeError("USB 上次会话仍在清理，请等待清理完成后再重试。") from None
        if self.cleanup_task is task:
            self.cleanup_task, self.cleanup_quality = None, None

    async def _finish_diagnostics(self):
        task, self.diagnostics_task = self.diagnostics_task, None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    def _status_update(self, **changes):
        with self.lock:
            self.status.update(changes)
        if self.video:
            packet = media_packet(1, self.get_status())
            for peer in self.peers:
                peer.status = packet
                peer.event.set()

    def _media_error(self, exc):
        if self.status["phase"] == "error" and self.media is None and self.connect_task is None:
            return
        snapshot = self._pipeline_snapshot()
        had_frames = self.sequence > 0
        detail = f"{type(exc).__name__}: {exc}"
        self.latest_frame = None
        self.last_frame_at = None
        self.frame_times.clear()
        for peer in self.peers:
            peer.frame = None
        # Tokens belong to the retired session. An old mapping proxy must not
        # become valid again when another USB session is opened.
        self.touch_tokens.clear()
        self.video_generation += 1
        self._retire_media()
        prefix = "USB 投屏中断" if had_frames else "USB 投屏启动失败"
        diagnostics = getattr(exc, "diagnostics", None)
        error_info = self._describe_error(exc, prefix, diagnostics)
        self._status_update(phase="error", fps=0, frameAgeMs=None, error=error_info["message"],
                            errorCode=error_info["errorCode"], lastFatalDiagnostics=diagnostics,
                            lastFatalError=detail, pipeline=snapshot,
                            message=error_info["message"])
        _LOG.error("%s: %s pipeline=%s", prefix, detail, json.dumps(snapshot, ensure_ascii=False))
        if diagnostics is not None:
            _LOG.error("USB connection snapshot after error: %s", json.dumps(diagnostics, ensure_ascii=False))
        elif self.factory is CoreDeviceMediaSession and self.status["quality"] != "native":
            if self.diagnostics_task is not None:
                self.diagnostics_task.cancel()
            self.diagnostics_task = asyncio.create_task(
                self._diagnose_error(exc, prefix, detail, self.udid, self.media_generation))

    @staticmethod
    def _describe_error(exc, prefix, diagnostics=None):
        from .usb_diagnostics import describe_usb_error
        result = describe_usb_error(exc, diagnostics)
        message = str(exc) if result["errorCode"] == "usb_connection_failed" else result["message"]
        return {"errorCode": result["errorCode"], "message": f"{prefix}：{message}"}

    async def _diagnose_error(self, exc, prefix, detail, udid, generation):
        from .usb_diagnostics import collect_usb_diagnostics
        try:
            diagnostics = await collect_usb_diagnostics(udid)
        except asyncio.CancelledError:
            raise
        except Exception:
            _LOG.warning("Unable to collect USB connection snapshot", exc_info=True)
            return
        _LOG.error("USB connection snapshot after %s: %s", detail, json.dumps(diagnostics, ensure_ascii=False))
        if generation == self.media_generation and self.status.get("lastFatalError") == detail:
            changes = {"lastFatalDiagnostics": diagnostics}
            if self.status["phase"] == "error":
                error_info = self._describe_error(exc, prefix, diagnostics)
                changes.update(error=error_info["message"], **error_info)
            self._status_update(**changes)

    def _frame(self, metadata, data):
        if not self.video or self.status["phase"] == "error":
            return
        self.sequence += 1
        now = time.monotonic()
        self.last_frame_at = now
        self.frame_times.append(now)
        metadata = {**metadata, "sequence": self.sequence, "deviceId": f"usb:{self.udid}"}
        self.latest_frame = media_packet(2, metadata, data)
        for peer in self.peers:
            if peer.frame is not None:
                with self.lock:
                    self.status["droppedFrames"] += 1
            peer.frame = self.latest_frame
            peer.event.set()
        # Status broadcasts are paced by the heartbeat, not one JSON event per frame.
        with self.lock:
            self.status.update(phase="streaming", width=metadata["width"], height=metadata["height"],
                               receivedFrames=self.sequence, message="正在通过 USB 接收画面", frameAgeMs=0)
            self.status.pop("error", None)

    def _pipeline_snapshot(self, receive_hz: float | None = None) -> dict:
        media = self.media if self.media is not None else self.opening_media
        pipeline = media.pipeline_snapshot() if media is not None and hasattr(media, "pipeline_snapshot") else {}
        pipeline["receive_hz"] = receive_hz if receive_hz is not None else self.status.get("fps")
        server = getattr(media, "server", None)
        if server is not None:
            received = int(getattr(server, "_rtp_packets_received", 0) or 0)
            highest = int(getattr(server, "_rtp_highest_seq", 0) or 0)
            frames = int(getattr(server, "_rtp_frames_received", 0) or 0)
            # The pinned client keeps these counters private and only logs RTP
            # gaps. Treat a reset as a new stream and label the estimate as
            # since the first observed packet, not as a device-side count.
            if received < self._rtp_last_packets or highest < self._rtp_last_highest:
                self._rtp_first_ext = None
            self._rtp_last_packets, self._rtp_last_highest = received, highest
            if self._rtp_first_ext is None and received:
                self._rtp_first_ext = highest
            expected = (highest - self._rtp_first_ext + 1) if self._rtp_first_ext is not None else 0
            loss = max(0, expected - received) if expected > 0 else 0
            pipeline["rtp"] = {
                "packets": received, "frames": frames, "expected": expected,
                "loss_packets": loss,
                "loss_pct": round(loss * 100.0 / expected, 2) if expected > 0 else None,
            }
        return pipeline

    async def _heartbeat(self):
        while True:
            await asyncio.sleep(0.25)
            if not self.video:
                return
            now = time.monotonic()
            while self.frame_times and self.frame_times[0] < now - 1:
                self.frame_times.popleft()
            age = None if self.last_frame_at is None else max(0, (now - self.last_frame_at) * 1000)
            receive_hz = float(len(self.frame_times))
            changes = {"fps": receive_hz, "frameAgeMs": age}
            if self.status["phase"] != "error":
                changes["pipeline"] = self._pipeline_snapshot(receive_hz)
            if age is not None and age > 1500 and self.status["phase"] != "error":
                if self.status["phase"] != "waiting":
                    _LOG.warning("USB video has no fresh decoded frame age_ms=%.1f pipeline=%s",
                                 age, json.dumps(changes["pipeline"], ensure_ascii=False))
                changes.update(phase="waiting", message="USB 暂未收到新画面；请确认 iPad 已解锁且画面正在变化。")
            self._status_update(**changes)

    async def _accept(self, reader, writer):
        task = asyncio.current_task()
        self.peer_tasks.add(task)
        peer = None
        try:
            auth = await asyncio.wait_for(reader.readline(), 3)
            decoded = json.loads(auth)
            if not self.video or not isinstance(decoded, dict) or not isinstance(decoded.get("token"), str):
                return
            if not hmac.compare_digest(decoded["token"], self.token) or self.peers:
                return
            peer = _Peer(writer)
            self.peers.add(peer)
            writer.transport.set_write_buffer_limits(high=8 * 1024 * 1024, low=1024 * 1024)
            peer.status = media_packet(1, self.get_status())
            if self.last_frame_at is not None and time.monotonic() - self.last_frame_at <= 1.5:
                peer.frame = self.latest_frame
            peer.event.set()
            outgoing = asyncio.create_task(peer.run())
            incoming = asyncio.create_task(reader.read(1))
            try:
                await asyncio.wait((outgoing, incoming), return_when=asyncio.FIRST_COMPLETED)
            finally:
                outgoing.cancel()
                incoming.cancel()
                await asyncio.gather(outgoing, incoming, return_exceptions=True)
        except (Exception, asyncio.CancelledError):
            pass
        finally:
            if peer is not None:
                self.peers.discard(peer)
            writer.close()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(writer.wait_closed(), 1)
            self.peer_tasks.discard(task)

    async def _stop_video(self):
        async with self.lifecycle:
            return await self._stop_video_locked()

    async def _stop_video_locked(self, *, wait_for_media=True):
        self.video = False
        self.video_generation += 1
        if self.heartbeat is not None:
            self.heartbeat.cancel()
            await asyncio.gather(self.heartbeat, return_exceptions=True)
            self.heartbeat = None
        if self.media is not None:
            self.media.set_video(False, getattr(self.media, "stream_quality", None) or self.opening_quality or self.status["quality"])
        if self.tcp_server is not None:
            self.tcp_server.close()
            await self.tcp_server.wait_closed()
            self.tcp_server = None
        for task in tuple(self.peer_tasks):
            task.cancel()
        if self.peer_tasks:
            await asyncio.gather(*tuple(self.peer_tasks), return_exceptions=True)
        self.peers.clear()
        self.latest_frame, self.token, self.port = None, None, None
        with self.lock:
            history = {key: self.status[key] for key in ("lastFatalError", "lastFatalDiagnostics") if key in self.status}
            self.status = idle_status()
            self.status.update(history)
        try:
            await self._close_if_unused(wait=wait_for_media)
        except Exception as exc:
            self._status_update(phase="error", error=f"{type(exc).__name__}: {exc}", message=str(exc))
            raise
        return self.get_status()

    def close(self):
        if self.thread is None or self.closed:
            self.closed = True
            return
        async def shutdown():
            if self.touch_tokens:
                raise RuntimeError("USB 映射尚未释放，不能关闭共用会话")
            await self._stop_video()
            await self._finish_diagnostics()
        future = self._submit(shutdown())
        future.result(48)
        self.closed = True
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(2)
