"""Async owner for the isolated QuickTime host and its bounded frame pipe."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import struct
import sys

_LOG = logging.getLogger(__name__)
_HEADER = struct.Struct("<4sBBHII")


def worker_command(udid):
    if getattr(sys, "frozen", False):
        return [sys.executable, "--native-usb-worker", "--udid", udid]
    return [sys.executable, "-u", "-m", "controller_mapper.native_usb_worker", "--udid", udid]


async def read_packet(reader):
    magic, version, kind, reserved, meta_size, data_size = _HEADER.unpack(await reader.readexactly(_HEADER.size))
    if magic != b"CMU1" or version != 1 or kind not in (1, 2) or reserved or not 1 <= meta_size <= 16384 or data_size > 64 * 1024 * 1024:
        raise ValueError("Native USB worker packet is invalid")
    if kind == 1 and data_size:
        raise ValueError("Native USB status contains pixel data")
    metadata = json.loads(await reader.readexactly(meta_size))
    if not isinstance(metadata, dict):
        raise ValueError("Native USB metadata is not an object")
    if kind == 2:
        width, height = metadata.get("width"), metadata.get("height")
        if type(width) is not int or type(height) is not int or min(width, height) < 2 or max(width, height) > 8192 or width % 2 or height % 2:
            raise ValueError("Native USB frame dimensions are invalid")
        if data_size != width * height * 3 // 2 or metadata.get("strides") != [width, width // 2, width // 2] or metadata.get("planeSizes") != [width * height, width * height // 4, width * height // 4] or metadata.get("fullRange") is not True:
            raise ValueError("Native USB frame layout is invalid")
    return kind, metadata, await reader.readexactly(data_size)


class NativeUsbCapture:
    def __init__(self, udid, on_frame, on_error):
        self.udid, self.on_frame, self.on_error = udid, on_frame, on_error
        self.process = None
        self.reader_task = self.stderr_task = None
        self.first_frame = None
        self.closing = False
        self.close_task = None
        self.startup_succeeded = False
        self.mux_endpoint = None
        self.pair_identity = None

    async def start(self):
        from .native_mux import capture_pair_identity, encode_identity
        # Read the existing identity before native capture can detach Apple USB.
        self.pair_identity = await asyncio.to_thread(capture_pair_identity, self.udid)
        self.first_frame = asyncio.get_running_loop().create_future()
        self.process = await asyncio.create_subprocess_exec(
            *worker_command(self.udid), stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE, creationflags=0x08000000 if os.name == "nt" else 0,
            env={**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"})
        self.process.stdin.write(encode_identity(self.pair_identity))
        await self.process.stdin.drain()
        self.reader_task = asyncio.create_task(self._read())
        self.stderr_task = asyncio.create_task(self._stderr())
        await asyncio.wait_for(asyncio.shield(self.first_frame), 40)

    async def _read(self):
        try:
            while True:
                kind, metadata, data = await asyncio.wait_for(read_packet(self.process.stdout), 40)
                if kind == 1:
                    if metadata.get("phase") == "error":
                        raise RuntimeError(metadata.get("error") or "原生 USB 采集失败")
                    if metadata.get("phase") == "mux-ready":
                        from .native_mux import normalize_serial, validate_mux_endpoint
                        endpoint = validate_mux_endpoint(metadata.get("endpoint"))
                        if normalize_serial(endpoint["udid"]) != normalize_serial(self.udid):
                            raise ValueError("Native USB mux device does not match its owner")
                        self.mux_endpoint = endpoint
                else:
                    self.startup_succeeded = True
                    if not self.first_frame.done():
                        self.first_frame.set_result(True)
                    if not self.closing:
                        self.on_frame(metadata, data)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.mux_endpoint = None
            phase = "采集中断" if self.startup_succeeded else "启动失败"
            error = RuntimeError(f"原生 USB {phase}：{exc}")
            if not self.first_frame.done():
                self.first_frame.set_exception(error)
            if not self.closing:
                self.on_error(error)

    async def _stderr(self):
        while True:
            chunk = await self.process.stderr.read(2048)
            if not chunk:
                return
            _LOG.info("Native USB host: %s", chunk.decode("utf-8", errors="replace").rstrip())

    async def close(self):
        if self.close_task is None:
            self.close_task = asyncio.create_task(self._close())
        return await asyncio.shield(self.close_task)

    async def _close(self):
        self.closing = True
        if self.process is None:
            self.mux_endpoint = self.pair_identity = None
            return
        # Keep draining video while the native library restores the USB config.
        # Never kill this worker in the middle of a device configuration change.
        if self.process.stdin:
            self.process.stdin.close()
        try:
            code = await asyncio.wait_for(self.process.wait(), 30)
            if code and self.startup_succeeded:
                raise RuntimeError(f"原生 USB 采集退出异常 ({code})，请检查连接后再重试。")
        except asyncio.TimeoutError as exc:
            raise RuntimeError("原生 USB 正在恢复设备连接，请等待完成后重试；未强制终止采集进程。") from exc
        finally:
            for task in (self.reader_task, self.stderr_task):
                if task and self.process.returncode is not None:
                    task.cancel()
            if self.process.returncode is not None:
                await asyncio.gather(*(task for task in (self.reader_task, self.stderr_task) if task), return_exceptions=True)
            if self.first_frame and not self.first_frame.done():
                self.first_frame.cancel()
            if self.process.returncode is not None:
                self.mux_endpoint = self.pair_identity = None
