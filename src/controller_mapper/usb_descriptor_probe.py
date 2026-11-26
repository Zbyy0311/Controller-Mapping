"""Read standard USB descriptors through the existing Windows parent hub.

This probe never redirects the device, selects a configuration, resets a port,
installs a driver or opens a touch session. The exact serial is checked before
any configuration is reported. Run explicitly with --udid; never auto-select.
"""
from __future__ import annotations

import argparse
import ctypes as C
from ctypes import wintypes as W
import json
import os
import re
import struct
import uuid


_SERIAL = re.compile(r"[A-Za-z0-9-]{8,64}\Z")
_HUB_GUID = "f18a0e88-c30c-11d0-8815-00a0c906bed8"
_GET_CONNECTION = 0x220448
_GET_DESCRIPTOR = 0x220410


def _serial(value: str) -> str:
    if not isinstance(value, str) or not _SERIAL.fullmatch(value):
        raise ValueError("Invalid exact USB serial")
    return value.replace("-", "").upper()


def _decode_usb_string(data: bytes) -> str:
    if len(data) < 2 or data[1] != 3 or data[0] < 2 or data[0] % 2 or data[0] > len(data):
        raise ValueError("Invalid USB string descriptor")
    # Apple pads its USB serial descriptor with UTF-16 NULs. Only trailing
    # padding may be discarded; embedded NULs followed by text stay invalid.
    text = data[2:data[0]].decode("utf-16-le", errors="strict").rstrip("\0")
    if "\0" in text or any(ord(ch) < 32 for ch in text):
        raise ValueError("Invalid embedded USB string padding")
    return text


class _Guid(C.Structure):
    _fields_ = [("data", C.c_ubyte * 16)]


class _PropertyKey(C.Structure):
    _fields_ = [("fmtid", _Guid), ("pid", W.DWORD)]


class WindowsHubReader:
    def __init__(self):
        if os.name != "nt":
            raise RuntimeError("The descriptor probe requires Windows")
        self.cm = C.WinDLL("cfgmgr32", use_last_error=True)
        self.k = C.WinDLL("kernel32", use_last_error=True)
        self.cm.CM_Get_Device_ID_List_SizeW.argtypes = [C.POINTER(W.ULONG), W.LPCWSTR, W.ULONG]
        self.cm.CM_Get_Device_ID_ListW.argtypes = [W.LPCWSTR, W.LPWSTR, W.ULONG, W.ULONG]
        self.cm.CM_Locate_DevNodeW.argtypes = [C.POINTER(W.ULONG), W.LPWSTR, W.ULONG]
        self.cm.CM_Get_DevNode_PropertyW.argtypes = [W.ULONG, C.POINTER(_PropertyKey), C.POINTER(W.ULONG), W.LPVOID, C.POINTER(W.ULONG), W.ULONG]
        self.cm.CM_Get_Device_Interface_List_SizeW.argtypes = [C.POINTER(W.ULONG), C.POINTER(_Guid), W.LPCWSTR, W.ULONG]
        self.cm.CM_Get_Device_Interface_ListW.argtypes = [C.POINTER(_Guid), W.LPCWSTR, W.LPWSTR, W.ULONG, W.ULONG]
        self.k.CreateFileW.argtypes = [W.LPCWSTR, W.DWORD, W.DWORD, W.LPVOID, W.DWORD, W.DWORD, W.HANDLE]
        self.k.CreateFileW.restype = W.HANDLE
        self.k.DeviceIoControl.argtypes = [W.HANDLE, W.DWORD, W.LPVOID, W.DWORD, W.LPVOID, W.DWORD, C.POINTER(W.DWORD), W.LPVOID]
        self.k.CloseHandle.argtypes = [W.HANDLE]

    def present_apple_parents(self):
        flags = 0x100  # CM_GETIDLIST_FILTER_PRESENT; no phantom registry nodes.
        size = W.ULONG()
        result = self.cm.CM_Get_Device_ID_List_SizeW(C.byref(size), None, flags)
        if result or not 1 <= size.value <= 4 * 1024 * 1024:
            raise RuntimeError(f"Present device list failed ({result})")
        data = C.create_unicode_buffer(size.value)
        result = self.cm.CM_Get_Device_ID_ListW(None, data, size.value, flags)
        if result:
            raise RuntimeError(f"Present device list changed ({result})")
        matches = []
        for instance in data[:].split("\0"):
            parts = instance.upper().split("\\")
            if len(parts) != 3 or parts[0] != "USB" or not parts[1].startswith("VID_05AC&PID_") or "&MI_" in parts[1]:
                continue
            matches.append(instance)
        return matches

    def exact_parent(self, serial):
        wanted = _serial(serial)
        matches = [instance for instance in self.present_apple_parents()
                   if instance.rsplit("\\", 1)[1].replace("-", "").upper() == wanted]
        if len(matches) != 1:
            raise RuntimeError("The exact connected Apple USB parent is absent or ambiguous")
        return matches[0]

    def property(self, instance, fmtid, pid, expected_type):
        node = W.ULONG()
        if self.cm.CM_Locate_DevNodeW(C.byref(node), C.create_unicode_buffer(instance), 0):
            raise RuntimeError("Exact USB node disappeared")
        key = _PropertyKey(_Guid.from_buffer_copy(uuid.UUID(fmtid).bytes_le), pid)
        kind, size = W.ULONG(), W.ULONG(32768)
        value = C.create_string_buffer(size.value)
        result = self.cm.CM_Get_DevNode_PropertyW(node, C.byref(key), C.byref(kind), value, C.byref(size), 0)
        if result or kind.value != expected_type:
            raise RuntimeError(f"Exact USB property unavailable ({result})")
        if expected_type == 7 and size.value == 4:
            return struct.unpack_from("<I", value.raw)[0]
        if expected_type == 18 and size.value % 2 == 0:
            return value.raw[:size.value].decode("utf-16-le").rstrip("\0")
        raise RuntimeError("Unexpected USB property layout")

    def hub_path(self, parent):
        guid = _Guid.from_buffer_copy(uuid.UUID(_HUB_GUID).bytes_le)
        size = W.ULONG()
        result = self.cm.CM_Get_Device_Interface_List_SizeW(C.byref(size), C.byref(guid), parent, 0)
        if result or not 1 <= size.value <= 32768:
            raise RuntimeError("Exact parent hub interface unavailable")
        data = C.create_unicode_buffer(size.value)
        result = self.cm.CM_Get_Device_Interface_ListW(C.byref(guid), parent, data, size.value, 0)
        paths = [item for item in data[:].split("\0") if item]
        if result or len(paths) != 1:
            raise RuntimeError("Exact parent hub interface changed or is ambiguous")
        return paths[0]

    def ioctl(self, handle, code, request, size):
        if code not in (_GET_CONNECTION, _GET_DESCRIPTOR) or not len(request) <= size <= 65547:
            raise ValueError("Only bounded USB descriptor reads are allowed")
        data = C.create_string_buffer(size)
        C.memmove(data, request, len(request))
        count = W.DWORD()
        if not self.k.DeviceIoControl(handle, code, data, size, data, size, C.byref(count), None):
            raise C.WinError(C.get_last_error())
        if count.value > size:
            raise RuntimeError("USB hub returned more data than requested")
        return data.raw[:count.value]

    def probe(self, serial):
        from .usb_configuration import parse_configuration_descriptor, evaluate_native_coexistence
        target = self.exact_parent(serial)
        parent = self.property(target, "4340a6c5-93fa-4706-972c-7b648008a5a7", 8, 18)
        port = self.property(target, "a45c254e-df1c-4efd-8020-67d146a850e0", 30, 7)
        if not 1 <= port <= 255:
            raise RuntimeError("USB parent port is out of bounds")
        path = self.hub_path(parent)
        handle = self.k.CreateFileW(path, 0xC0000000, 3, None, 3, 0, None)
        if handle == C.c_void_p(-1).value:
            raise C.WinError(C.get_last_error())
        try:
            def connection():
                value = self.ioctl(handle, _GET_CONNECTION, struct.pack("<I", port), 4096)
                if len(value) < 35 or struct.unpack_from("<I", value, 31)[0] != 1:
                    raise RuntimeError("Exact hub port is not connected")
                return value

            info = connection()
            descriptor = info[4:22]
            vendor, product = struct.unpack_from("<HH", descriptor, 8)
            if vendor != 0x05AC or f"PID_{product:04X}" not in target.upper():
                raise RuntimeError("USB hub port identity changed")

            def read_descriptor(kind, index, count, language=0):
                request = struct.pack("<IBBHHH", port, 0x80, 6, (kind << 8) | index, language, count)
                result = self.ioctl(handle, _GET_DESCRIPTOR, request, 12 + count)
                if len(result) < 14 or result[13] != kind:
                    raise RuntimeError("USB descriptor is incomplete")
                return result[12:]

            languages = read_descriptor(3, 0, 255)
            if len(languages) < 4 or languages[0] < 4 or languages[0] > len(languages) or languages[0] % 2:
                raise RuntimeError("USB language descriptor is invalid")
            if not descriptor[16]:
                raise RuntimeError("Exact USB serial is unavailable")
            language = struct.unpack_from("<H", languages, 2)[0]
            observed = _decode_usb_string(read_descriptor(3, descriptor[16], 255, language))
            if _serial(observed) != _serial(serial):
                raise RuntimeError("USB hub serial does not match the selected iPad")
            if not 1 <= descriptor[17] <= 32:
                raise RuntimeError("USB configuration count is out of bounds")
            configurations, raw = [], []
            for index in range(descriptor[17]):
                header = read_descriptor(2, index, 9)
                if len(header) < 9:
                    raise RuntimeError("USB configuration header is incomplete")
                total = struct.unpack_from("<H", header, 2)[0]
                if not 9 <= total <= 65535:
                    raise RuntimeError("USB configuration length is out of bounds")
                config_data = read_descriptor(2, index, total)
                configurations.append(parse_configuration_descriptor(config_data))
                raw.append({"descriptorIndex": index, "rawHex": config_data.hex()})
            after = connection()
            serial_after = _decode_usb_string(read_descriptor(3, descriptor[16], 255, language))
            if after[4:35] != info[4:35] or _serial(serial_after) != _serial(serial):
                raise RuntimeError("USB device changed while descriptors were read")
            return {
                "target": serial, "exactSerialVerified": True, "parentInstance": target,
                "hubInstance": parent, "port": port, "activeConfiguration": info[22],
                "configurationCount": descriptor[17], "descriptors": raw,
                "assessment": evaluate_native_coexistence(configurations, info[22]),
                "driverChanged": False, "configurationChanged": False,
                "captureStarted": False, "touchesSent": False,
                "activeConfigurationSource": "Windows hub connection information",
            }
        finally:
            self.k.CloseHandle(handle)


def main(args=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--udid", required=True)
    options = parser.parse_args(args)
    _serial(options.udid)
    try:
        result = WindowsHubReader().probe(options.udid)
    except Exception as error:
        print(json.dumps({"probePassed": False, "error": str(error), "driverChanged": False,
                          "configurationChanged": False, "captureStarted": False, "touchesSent": False}, ensure_ascii=False))
        return 1
    print(json.dumps({"probePassed": True, **result}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
