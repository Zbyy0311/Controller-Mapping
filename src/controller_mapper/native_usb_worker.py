"""Isolated iPhoneMirror QuickTime capture host; never installs USB drivers.

The copied C ABI owns activation/restoration. stdout is a bounded CMU1 pipe,
stdin EOF requests a normal stop. This process never sends controller input.
"""
from __future__ import annotations

import ctypes as C
import json
import os
from pathlib import Path
import re
import shutil
import struct
import sys
import threading
import time

API_VERSION = 18
MAX_FRAME_BYTES = 64 * 1024 * 1024
HEADER = struct.Struct("<4sBBHII")


class CaptureOptions(C.Structure):
    _fields_ = [("struct_size", C.c_uint32), ("api_version", C.c_uint32),
                ("width", C.c_uint32), ("height", C.c_uint32),
                ("fps", C.c_uint32), ("audio", C.c_int32),
                ("volume", C.c_float), ("reserved", C.c_uint32 * 5)]


class FrameInfo(C.Structure):
    _fields_ = [("struct_size", C.c_uint32), ("api_version", C.c_uint32),
                ("width", C.c_uint32), ("height", C.c_uint32),
                ("stride", C.c_uint32), ("pixel_format", C.c_uint32),
                ("timestamp", C.c_int64)]


class CaptureStatus(C.Structure):
    _fields_ = [("struct_size", C.c_uint32), ("api_version", C.c_uint32),
                ("state", C.c_int32), ("width", C.c_uint32), ("height", C.c_uint32),
                ("fps", C.c_double), ("latency", C.c_double),
                ("frames", C.c_uint64), ("audio_packets", C.c_uint64),
                ("sample_rate", C.c_uint32), ("channels", C.c_uint32),
                ("failure_kind", C.c_int32), ("failure_stage", C.c_int32),
                ("error_code", C.c_int32), ("message", C.c_wchar * 192)]


def sized(cls):
    value = cls()
    value.struct_size, value.api_version = C.sizeof(cls), API_VERSION
    return value


def runtime_directory() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent.parent / "mirror-runtime"
    return Path(__file__).resolve().parents[2] / "vendor" / "iphonemirror"


def native_log_path() -> Path:
    return (Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) /
            "Controller Mapping" / "logs" / "native-usb.log").resolve()


def capture_status_error(message):
    mismatch = re.search(
        r"QuickTime configuration is not active on the owned UsbDk handle: expected=(\d+), actual=(\d+)",
        message,
    )
    if mismatch and all(0 <= int(value) <= 255 for value in mismatch.groups()):
        expected, actual = mismatch.groups()
        print(f"Native USB configuration mismatch: {message}", file=sys.stderr)
        return RuntimeError(
            f"UsbDk 已找到 iPad，但接管后使用 USB 配置 {actual}，原生采集接口需要配置 {expected}。"
            "当前驱动未提供所需的采集配置，不能仅凭设备已识别判定原生投屏可用。"
            "请改用兼容 USB；暂不继续重装驱动或重启试错。"
            f"诊断日志：{native_log_path()}。")
    return RuntimeError(message)


def prepare_configuration_helper(directory):
    # The upstream libusb0 backend locates its bounded configuration helper
    # next to the process EXE. The release bundles it there. Source runs use
    # this project's virtualenv only; never write into a global Python install.
    executable_dir = Path(sys.executable).resolve().parent
    source_root = Path(__file__).resolve().parents[2]
    local_venv = source_root / ".venv" / "Scripts"
    for filename in ("iPhoneMirror.UsbConfigurationSwitch.exe", "libusb0.dll"):
        source, target = directory / filename, executable_dir / filename
        if target.is_file() and source.is_file() and target.read_bytes() == source.read_bytes():
            continue
        if not getattr(sys, "frozen", False) and executable_dir == local_venv and source.is_file():
            if target.is_symlink():
                raise RuntimeError("原生 USB 本地运行库路径不能为符号链接。")
            shutil.copyfile(source, target)


def validate_filter_stack(upper, lower):
    # Upstream identifies this particular combination as a WDF lifetime
    # hazard, but can still fall back to libusb0. Do not enter that fallback.
    if "libusb0" in {name.lower() for name in upper} and {name.lower() for name in lower} & {"applelowerfilter", "applekmdffilter"}:
        raise RuntimeError("原生 USB 已停止：此设备的 libusb0 与 Apple USB 过滤驱动存在已知冲突。请保留兼容 USB 或 AirPlay，勿直接叠加旧过滤驱动。")


def check_target_filter_stack(udid):
    import winreg
    serial = udid.replace("-", "").upper()
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Enum\USB") as usb:
        for index in range(winreg.QueryInfoKey(usb)[0]):
            device = winreg.EnumKey(usb, index)
            if not device.upper().startswith("VID_05AC&") or "&MI_" in device.upper():
                continue
            with winreg.OpenKey(usb, device) as model:
                for instance_index in range(winreg.QueryInfoKey(model)[0]):
                    instance = winreg.EnumKey(model, instance_index)
                    if instance.replace("-", "").upper() != serial:
                        continue
                    with winreg.OpenKey(model, instance) as key:
                        def filters(name):
                            try:
                                value, _ = winreg.QueryValueEx(key, name)
                                return value if isinstance(value, list) else [value]
                            except FileNotFoundError:
                                return []
                        validate_filter_stack(filters("UpperFilters"), filters("LowerFilters"))


def packet(kind, metadata, payload=b""):
    meta = json.dumps(metadata, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
    if len(meta) > 16384 or len(payload) > MAX_FRAME_BYTES:
        raise ValueError("Native USB packet exceeds its bounds")
    return HEADER.pack(b"CMU1", 1, kind, 0, len(meta), len(payload)) + meta + payload


def nv12_to_i420(width, height, payload):
    if not isinstance(width, int) or not isinstance(height, int) or min(width, height) < 2 or max(width, height) > 8192 or width % 2 or height % 2:
        raise ValueError("Native USB dimensions are invalid")
    y_size = width * height
    if y_size * 3 // 2 != len(payload) or len(payload) > MAX_FRAME_BYTES:
        raise ValueError("Native USB NV12 length is invalid")
    uv = memoryview(payload)[y_size:]
    result = payload[:y_size] + bytes(uv[::2]) + bytes(uv[1::2])
    return {"width": width, "height": height, "strides": [width, width // 2, width // 2],
            "planeSizes": [y_size, y_size // 4, y_size // 4], "fullRange": True,
            "captureBackend": "quicktime"}, result


class NativeCore:
    def __init__(self, directory=None):
        if os.name != "nt" or C.sizeof(C.c_void_p) != 8:
            raise RuntimeError("原生 USB 采集仅支持 64 位 Windows。")
        directory = Path(directory or runtime_directory()).resolve()
        self.search = os.add_dll_directory(str(directory))
        shared_runtime = directory / "ControllerMapping.Native.dll"
        self.dll = C.CDLL(str(shared_runtime if shared_runtime.is_file() else directory / "iPhoneMirror.Core.dll"))
        self.handle = C.c_uint64()
        self.initialized = False
        signatures = {
            "im_api_version": ([], C.c_uint32),
            "im_initialize": ([], C.c_int32), "im_shutdown": ([], None),
            "im_last_error": ([], C.c_wchar_p),
            "im_is_libusb0_device_available": ([C.c_wchar_p, C.POINTER(C.c_int32)], C.c_int32),
            "im_session_create": ([C.c_wchar_p, C.POINTER(CaptureOptions), C.POINTER(C.c_uint64)], C.c_int32),
            "im_session_stop": ([C.c_uint64], C.c_int32),
            "im_session_destroy": ([C.c_uint64], None),
            "im_session_get_status": ([C.c_uint64, C.POINTER(CaptureStatus)], C.c_int32),
            "im_session_get_latest_video_timestamp": ([C.c_uint64, C.POINTER(C.c_int64)], C.c_int32),
            "im_session_copy_latest_video_frame": ([C.c_uint64, C.POINTER(FrameInfo), C.c_void_p, C.POINTER(C.c_uint32), C.c_uint32, C.c_uint32], C.c_int32),
            "im_session_copy_latest_video_frame_nv12": ([C.c_uint64, C.POINTER(FrameInfo), C.c_void_p, C.POINTER(C.c_uint32), C.c_uint32, C.c_uint32], C.c_int32),
        }
        for name, (arguments, result) in signatures.items():
            function = getattr(self.dll, name)
            function.argtypes, function.restype = arguments, result
        version = self.dll.im_api_version()
        if version != API_VERSION:
            raise RuntimeError(f"原生 USB 组件 ABI {version} 与本版本要求的 {API_VERSION} 不一致。")
        # ABI assertions are meaningful on Windows (wchar_t is 2 bytes).
        if (C.sizeof(CaptureOptions), C.sizeof(FrameInfo), C.sizeof(CaptureStatus)) != (48, 32, 464):
            raise RuntimeError("原生 USB 数据结构布局不兼容。")
        self.check(self.dll.im_initialize(), "初始化原生 USB 组件")
        self.initialized = True
        self.buffer, self.capacity = None, 0
        self.mux_available = False
        if shared_runtime.is_file():
            extensions = {
                "cm_mux_api_version": ([], C.c_uint32),
                "cm_session_mux_open": ([C.c_uint64], C.c_int32),
                "cm_session_mux_read": ([C.c_uint64, C.c_void_p, C.c_uint32, C.POINTER(C.c_uint32), C.c_uint32], C.c_int32),
                "cm_session_mux_write": ([C.c_uint64, C.c_void_p, C.c_uint32, C.c_uint32], C.c_int32),
                "cm_session_mux_close": ([C.c_uint64], C.c_int32),
            }
            for name, (arguments, result) in extensions.items():
                function = getattr(self.dll, name)
                function.argtypes, function.restype = arguments, result
            self.mux_available = self.dll.cm_mux_api_version() == 1

    def check(self, result, action):
        if result != 0:
            raise RuntimeError(f"{action}失败 ({result})：{self.dll.im_last_error() or '未知原因'}")

    def probe(self, udid):
        available = C.c_int32()
        self.check(self.dll.im_is_libusb0_device_available(udid, C.byref(available)), "检查 USB 过滤驱动")
        return {"apiVersion": API_VERSION, "runtimeAvailable": True, "libusb0DeviceAvailable": bool(available.value),
                "sharedMuxAvailable": self.mux_available,
                "captureStarted": False, "configurationChanged": False,
                "message": "检查未启动采集。libusb0 不可用不排除其他 WinUSB 后端；实际连接仍需单独验证。"}

    def mux_open(self):
        if not self.mux_available:
            raise RuntimeError("原生采集组件未包含共享 USB 接口扩展。")
        self.check(self.dll.cm_session_mux_open(self.handle), "打开原生共享 USB 接口")

    def mux_read(self, timeout_ms=200):
        buffer = C.create_string_buffer(65536)
        size = C.c_uint32()
        result = self.dll.cm_session_mux_read(self.handle, buffer, len(buffer), C.byref(size), timeout_ms)
        if result == -7 and not size.value:
            return b""
        self.check(result, "读取原生共享 USB 接口")
        if size.value > len(buffer):
            raise RuntimeError("Native USB mux read exceeded its bounds")
        return buffer.raw[:size.value]

    def mux_write(self, data):
        if not 1 <= len(data) <= 65536:
            raise ValueError("Native USB mux write exceeds its bounds")
        self.check(self.dll.cm_session_mux_write(self.handle, data, len(data), 1000), "写入原生共享 USB 接口")

    def mux_close(self):
        self.check(self.dll.cm_session_mux_close(self.handle), "关闭原生共享 USB 接口")

    def start(self, udid):
        check_target_filter_stack(udid)
        prepare_configuration_helper(runtime_directory())
        options = sized(CaptureOptions)
        # Use the upstream's standard QuickTime/Valeria negotiation. The
        # AirPlay-style USB projection can negotiate clocks without producing
        # video on this iPad. No local downscale; automatic decoder and SDR.
        options.fps = 60
        options.reserved[:] = (0, 0, 0, 0, 1)
        result = self.dll.im_session_create(udid, C.byref(options), C.byref(self.handle))
        if result:
            detail = self.dll.im_last_error() or "未知原因"
            # Keep the complete backend attempts in the owner's backend.log too.
            print(f"Native USB startup failed ({result}): {detail}", file=sys.stderr)
            if result == -4 and "target_not_found" in detail:
                raise RuntimeError(
                    "当前驱动未提供可访问的原生 USB 采集接口；检测到 iPad 不代表原生采集可用。"
                    "请先停止投屏和映射，将 USB 画质改为“清晰优先”或“流畅优先”后重新开启投屏，或使用 AirPlay。"
                    "程序不会自动安装驱动，请勿直接叠加旧 libusb0 过滤驱动。"
                    f"诊断日志：{native_log_path()}。")
            raise RuntimeError(f"启动原生 USB 采集失败 ({result})：{detail}。诊断日志：{native_log_path()}。")
        self.check(result, "启动原生 USB 采集")

    def frame(self, last_timestamp):
        timestamp = C.c_int64()
        self.check(self.dll.im_session_get_latest_video_timestamp(self.handle, C.byref(timestamp)), "读取 USB 帧时间")
        if not timestamp.value or timestamp.value == last_timestamp:
            return None
        info, required = sized(FrameInfo), C.c_uint32()
        result = self.dll.im_session_copy_latest_video_frame(self.handle, C.byref(info), None, C.byref(required), 0, 0)
        if result == -7:  # Startup/rotation: there is no frame to copy yet.
            return None
        if result != -3:
            self.check(result, "读取原生画面尺寸")
        width, height = info.width, info.height
        if min(width, height) < 2 or max(width, height) > 8192 or width % 2 or height % 2:
            raise RuntimeError("原生 USB 画面尺寸不受支持")
        size = width * height * 3 // 2
        if size > MAX_FRAME_BYTES:
            raise RuntimeError("原生 USB 画面超出内存上限")
        if self.capacity < size:
            self.buffer, self.capacity = C.create_string_buffer(size), size
        capacity = C.c_uint32(self.capacity)
        self.check(self.dll.im_session_copy_latest_video_frame_nv12(self.handle, C.byref(info), self.buffer,
                   C.byref(capacity), width, height), "读取原生 USB 画面")
        if capacity.value != size or info.pixel_format != 2 or info.stride != width or (info.width, info.height) != (width, height):
            raise RuntimeError("原生 USB 画面布局无效")
        metadata, data = nv12_to_i420(width, height, self.buffer.raw[:size])
        return info.timestamp, metadata, data

    def status(self):
        status = sized(CaptureStatus)
        self.check(self.dll.im_session_get_status(self.handle, C.byref(status)), "读取采集状态")
        if status.state in (5, 6, 7):
            raise capture_status_error(status.message or f"原生 USB 采集已停止 ({status.state})")

    def close(self):
        try:
            if self.handle.value:
                result = self.dll.im_session_stop(self.handle)
                self.dll.im_session_destroy(self.handle)
                self.handle.value = 0
                self.check(result, "停止原生 USB 采集 / 恢复 USB 配置")
        finally:
            if self.initialized:
                self.dll.im_shutdown()
                self.initialized = False


async def _capture(core, options, output, identity, stop=None):
    import asyncio
    from .native_mux import NativeMuxBridge
    if stop is None:
        stop = threading.Event()
        def wait_for_stop():
            sys.stdin.buffer.read(1)
            stop.set()
        threading.Thread(target=wait_for_stop, daemon=True, name="native-usb-owner").start()
    if stop.is_set():
        return
    core.start(options.udid)
    bridge = None
    try:
        # Start mux lazily after the QuickTime owner has received a real frame;
        # activation may still be changing descriptors before that point.
        previous, last_frame, last_status = 0, time.monotonic(), 0.0
        bridge_attempted = False
        output.write_control(1, {"phase": "waiting", "message": "原生 USB 采集已启动，等待真实画面…"})
        while not stop.is_set():
            output.raise_if_failed()
            start = time.monotonic()
            result = core.frame(previous)
            if result:
                previous, metadata, data = result
                last_frame = start
                if not bridge_attempted:
                    bridge_attempted = True
                    if core.mux_available:
                        candidate = NativeMuxBridge(core, options.udid, identity)
                        try:
                            endpoint = await candidate.start()
                        except Exception:
                            # Keep failed initialization's resources owned;
                            # teardown must wait for any remaining read call.
                            bridge = candidate
                            # Video-only capture remains valid; mapping refuses
                            # without a mux capability instead of reopening USB.
                            output.write_control(1, {"phase": "mux-unavailable", "message": "原生 USB 共享通道尚未就绪，暂不能同时启动多指映射。"})
                        else:
                            bridge = candidate
                            output.write_control(1, {"phase": "mux-ready", "endpoint": endpoint})
                output.write_frame(metadata, data)
                del result, metadata, data
            if start - last_status >= 0.5:
                core.status()
                last_status = start
            if start - last_frame > 15:
                raise TimeoutError("原生 USB 15 秒未收到画面。请检查驱动与解锁状态，或退回兼容 USB 模式。")
            await asyncio.sleep(max(0, 1 / 60 - (time.monotonic() - start)))
    finally:
        if bridge:
            await bridge.close()


def main(args=None):
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--udid")
    parser.add_argument("--probe", action="store_true")
    parser.add_argument("--runtime-only", action="store_true")
    options = parser.parse_args(args)
    if not options.runtime_only and (not options.udid or not options.udid.strip() or len(options.udid) > 256 or any(ord(char) < 32 for char in options.udid)):
        parser.error("Invalid UDID")
    log_path = native_log_path()
    log_path.parent.mkdir(parents=True, exist_ok=True)
    os.environ["IPHONE_MIRROR_LOG_FILE"] = str(log_path)
    core = None
    # Bypass BufferedWriter's lock: a synchronous pipe write can remain blocked
    # in the daemon output thread while Python is shutting stdout down.
    output = getattr(sys.stdout.buffer, "raw", sys.stdout.buffer)
    video_output = None
    try:
        if not options.runtime_only and not options.probe:
            from .native_video_output import NativeVideoOutput
            video_output = NativeVideoOutput(output)
            video_output.start()
        core = NativeCore()
        if options.runtime_only:
            print(json.dumps({"apiVersion": API_VERSION, "sharedMuxApiVersion": 1 if core.mux_available else None,
                              "runtimeAvailable": True, "captureStarted": False, "deviceEnumerated": False,
                              "configurationChanged": False}, ensure_ascii=False))
            return 0
        if options.probe:
            print(json.dumps(core.probe(options.udid), ensure_ascii=False))
            return 0
        import asyncio
        from .native_mux import read_identity
        identity = read_identity(sys.stdin.buffer, options.udid)
        asyncio.run(_capture(core, options, video_output, identity))
        return 0
    except Exception as exc:
        if options.probe or options.runtime_only:
            print(json.dumps({"runtimeAvailable": False, "error": str(exc), "captureStarted": False}, ensure_ascii=False))
        elif video_output is None or not video_output.started:
            print(f"Native USB video output initialization failed: {exc}", file=sys.stderr)
        else:
            try:
                video_output.write_control(1, {"phase": "error", "error": str(exc), "message": str(exc)}, terminal=True)
            except Exception as output_exc:
                print(f"Native USB worker failed: {exc}; status output failed: {output_exc}", file=sys.stderr)
        return 1
    finally:
        try:
            if core:
                try:
                    core.close()
                except Exception as exc:
                    print(f"Native USB cleanup: {exc}", file=sys.stderr)
                    if not options.probe:
                        try:
                            if video_output:
                                video_output.write_control(1, {"phase": "error", "error": str(exc), "message": str(exc)}, terminal=True)
                        except Exception as output_exc:
                            print(f"Native USB cleanup status output failed: {output_exc}", file=sys.stderr)
                    # Cleanup failure must override an otherwise successful return.
                    # Raising is reported by the owner as a failed worker exit.
                    raise RuntimeError(f"Native USB cleanup failed: {exc}") from exc
        finally:
            if video_output:
                # A synchronous Windows pipe write cannot be cancelled reliably.
                # The isolated daemon writer owns no Core/native handles, so a
                # bounded join preserves USB teardown and process exit.
                video_output.close(timeout=0.1)


if __name__ == "__main__":
    raise SystemExit(main())
