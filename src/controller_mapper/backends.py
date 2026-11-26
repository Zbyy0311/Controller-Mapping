"""Transport adapters; constructing a backend never sends a touch."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from typing import Protocol

from .model import Contact


async def get_device_info(serial: str) -> dict:
    """Read only the device fields needed for connection readiness."""
    from pymobiledevice3.lockdown import create_using_usbmux

    async with await create_using_usbmux(serial=serial, autopair=False) as device:
        result = {key: device.all_values.get(key) for key in ("ProductType", "ProductVersion")}
        result["developer_mode"] = await device.get_developer_mode_status()
        return result


class TouchBackend(Protocol):
    async def send(self, contacts: Sequence[Contact]) -> None: ...


@dataclass
class DryRunBackend:
    """Keep only the latest frame; no unbounded event history or device traffic."""

    count: int = 0
    latest: tuple[Contact, ...] = field(default_factory=tuple)

    async def send(self, contacts: Sequence[Contact]) -> None:
        self.count += 1
        self.latest = tuple(contacts)


class CoreDeviceBackend:
    def __init__(self, service):
        self.service = service

    async def send(self, contacts: Sequence[Contact]) -> None:
        from pymobiledevice3.remote.core_device.hid_service import TouchscreenContact

        frame = [TouchscreenContact(c.identity, c.x, c.y, c.touching) for c in contacts]
        # Bound a stalled transport. The runtime then attempts release and closes the session.
        await asyncio.wait_for(self.service.send_multitouch(frame), timeout=1.0)


@contextlib.asynccontextmanager
async def open_coredevice(serial: str) -> AsyncIterator[CoreDeviceBackend]:
    if not serial or not serial.strip():
        raise ValueError("真实输出必须指定 iPad 的 UDID，不能自动选择另一台设备。")
    info = await asyncio.wait_for(get_device_info(serial), timeout=8)
    if info.get("developer_mode") is not True:
        raise RuntimeError("iPad 开发者模式尚未开启。请在设置 → 隐私与安全性 → 开发者模式中开启，重启后确认，再重新连接。")
    from pymobiledevice3.remote.rsd_tunnel import PreferredRsdTunnel
    from pymobiledevice3.remote.core_device.hid_service import touch_session

    # Mirrors the upstream public embedding API. No WDA, IPA or signing step.
    async with contextlib.AsyncExitStack() as stack:
        rsd = await asyncio.wait_for(
            stack.enter_async_context(PreferredRsdTunnel(serial=serial, autopair=False)), timeout=20.0,
        )
        service = await asyncio.wait_for(stack.enter_async_context(touch_session(rsd)), timeout=15.0)
        yield CoreDeviceBackend(service)


async def list_devices() -> list[dict]:
    """Read usbmux's already-discovered devices; do not pair, mount or install."""
    from pymobiledevice3.usbmux import list_devices as usbmux_devices

    error = None
    try:
        devices = await usbmux_devices()
    except Exception as exc:
        devices, error = [], exc
    results = []
    for device in devices:
        item = {"udid": device.serial, "connection": str(device.connection_type)}
        try:
            item.update(await asyncio.wait_for(get_device_info(device.serial), timeout=4))
        except Exception as exc:
            item["info_error"] = f"{type(exc).__name__}: {exc}"
        results.append(item)
    # A WDM function driver owns the entire parent, so Apple usbmuxd cannot
    # discover it. Read present PnP nodes and hub descriptors without opening a
    # second device handle; live pairing/developer-mode checks occur on the
    # owner's shared mux after the first native frame.
    native_devices = await asyncio.to_thread(_list_native_wdm_devices)
    seen = {item["udid"].replace("-", "").upper() for item in results}
    results.extend(item for item in native_devices if item["udid"].replace("-", "").upper() not in seen)
    if error is not None and not results:
        raise error
    return results


def _list_native_wdm_devices() -> list[dict]:
    import os
    if os.name != "nt":
        return []
    import winreg
    from .usb_descriptor_probe import WindowsHubReader
    result = []
    try:
        reader = WindowsHubReader()
        for parent in reader.present_apple_parents():
            try:
                with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                        "SYSTEM\\CurrentControlSet\\Enum\\" + parent) as key:
                    service = winreg.QueryValueEx(key, "Service")[0]
                    driver_key = winreg.QueryValueEx(key, "Driver")[0]
                if str(service).lower() != "libusb0":
                    continue
                with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                        "SYSTEM\\CurrentControlSet\\Control\\Class\\" + driver_key) as key:
                    if winreg.QueryValueEx(key, "DriverVersion")[0] != "1.4.0.2":
                        continue
                serial = parent.rsplit("\\", 1)[1].replace("-", "")
                udid = serial[:8] + "-" + serial[8:] if len(serial) == 24 else serial
                report = reader.probe(udid)
                if report.get("exactSerialVerified") is not True:
                    continue
                result.append({"udid": udid, "connection": "USB · 原生设备驱动",
                               "native_only": True, "developer_mode": None})
            except (OSError, ValueError, RuntimeError):
                continue
    except (OSError, ValueError, RuntimeError):
        pass
    return result
