"""List only controller HID collections and XInput slots; no keyboard input capture."""

import ctypes
import json
from ctypes import wintypes

from controller_mapper.xinput import XInputReader


class RawList(ctypes.Structure):
    _fields_ = [("device", wintypes.HANDLE), ("kind", wintypes.DWORD)]


class MouseInfo(ctypes.Structure):
    _fields_ = [("id", wintypes.DWORD), ("buttons", wintypes.DWORD), ("sample_rate", wintypes.DWORD), ("horizontal", wintypes.BOOL)]


class KeyboardInfo(ctypes.Structure):
    _fields_ = [("fields", wintypes.DWORD * 6)]


class HidInfo(ctypes.Structure):
    _fields_ = [("vendor", wintypes.DWORD), ("product", wintypes.DWORD), ("version", wintypes.DWORD), ("page", wintypes.USHORT), ("usage", wintypes.USHORT)]


class InfoUnion(ctypes.Union):
    _fields_ = [("mouse", MouseInfo), ("keyboard", KeyboardInfo), ("hid", HidInfo)]


class DeviceInfo(ctypes.Structure):
    _anonymous_ = ("data",)
    _fields_ = [("size", wintypes.DWORD), ("kind", wintypes.DWORD), ("data", InfoUnion)]


def controller_devices():
    user = ctypes.WinDLL("user32", use_last_error=True)
    get_list = user.GetRawInputDeviceList
    get_list.argtypes = [ctypes.POINTER(RawList), ctypes.POINTER(wintypes.UINT), wintypes.UINT]
    get_list.restype = wintypes.UINT
    get_info = user.GetRawInputDeviceInfoW
    get_info.argtypes = [wintypes.HANDLE, wintypes.UINT, wintypes.LPVOID, ctypes.POINTER(wintypes.UINT)]
    get_info.restype = wintypes.UINT
    count = wintypes.UINT()
    if get_list(None, ctypes.byref(count), ctypes.sizeof(RawList)) == 0xFFFFFFFF:
        raise ctypes.WinError(ctypes.get_last_error())
    entries = (RawList * count.value)()
    size = get_list(entries, ctypes.byref(count), ctypes.sizeof(RawList))
    if size == 0xFFFFFFFF:
        raise ctypes.WinError(ctypes.get_last_error())
    result = []
    for entry in entries[:size]:
        if entry.kind != 2:
            continue
        info = DeviceInfo()
        info.size = ctypes.sizeof(info)
        info_size = wintypes.UINT(info.size)
        if get_info(entry.device, 0x2000000B, ctypes.byref(info), ctypes.byref(info_size)) == 0xFFFFFFFF:
            continue
        if info.hid.page == 1 and info.hid.usage in (4, 5, 8):
            result.append({"vendor": f"{info.hid.vendor:04X}", "product": f"{info.hid.product:04X}", "usage_page": info.hid.page, "usage": info.hid.usage})
    return result


if __name__ == "__main__":
    print(json.dumps({"xinput_slots": [d.index for d in XInputReader.discover()], "controller_hid_collections": controller_devices()}, indent=2))
