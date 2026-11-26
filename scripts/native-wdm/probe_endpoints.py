"""Bounded exact-iPad endpoint diagnostic; no HID, touches, or pairing mutations."""
from __future__ import annotations

import argparse
import asyncio
import ctypes as C
import hashlib
import json
import plistlib
import re
import struct
import subprocess
import sys
import time
from pathlib import Path

import wdm_driver as wdm


class Device(C.Structure):
    _pack_ = 1


class Bus(C.Structure):
    _pack_ = 1


Device._fields_ = [("next", C.POINTER(Device)), ("prev", C.c_void_p),
                   ("filename", C.c_char * 512), ("bus", C.POINTER(Bus)),
                   ("descriptor", C.c_ubyte * 18)]
Bus._fields_ = [("next", C.POINTER(Bus)), ("prev", C.c_void_p),
                ("dirname", C.c_char * 512), ("devices", C.POINTER(Device)),
                ("location", C.c_uint32), ("root", C.c_void_p)]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute-endpoint-check", action="store_true")
    parser.add_argument("--check-shared-lockdown", action="store_true")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not args.execute_endpoint_check:
        parser.error("Requires explicit --execute-endpoint-check after driver approval")
    state = wdm.read_state()
    if (state["target"] != wdm.TARGET or state["service"] != "libusb0" or
            state["version"] != "1.4.0.2" or state["status"] != "OK" or
            state["restartRequired"] or state["otherLibusbDevices"] or state["apps"] or
            state["appleParents"] != [wdm.TARGET]):
        raise RuntimeError("Exact approved WDM binding is not idle and ready")
    if any("apple" in x.lower() or "usbdk" in x.lower() for x in state["stack"]):
        raise RuntimeError("Unexpected device stack")
    running = next(x for x in state["drivers"] if x["Name"] == "libusb0")
    system_file = Path(running["PathName"].removeprefix("\\??\\"))
    if running["State"] != "Running" or wdm.digest(system_file) != wdm.EXPECTED_SYS:
        raise RuntimeError("Approved kernel binary is not running")
    dll_path = wdm.ROOT / "vendor/iphonemirror/libusb0.dll"
    if wdm.digest(dll_path) != wdm.EXPECTED_DLL:
        raise RuntimeError("User-mode binary hash changed")
    dll = C.CDLL(str(dll_path), use_last_error=True)
    signatures = {
        "usb_init": ([], None), "usb_find_busses": ([], C.c_int),
        "usb_find_devices": ([], C.c_int), "usb_get_busses": ([], C.POINTER(Bus)),
        "usb_open": ([C.POINTER(Device)], C.c_void_p), "usb_close": ([C.c_void_p], C.c_int),
        "usb_get_string_simple": ([C.c_void_p, C.c_int, C.c_void_p, C.c_size_t], C.c_int),
        "usb_control_msg": ([C.c_void_p, C.c_int, C.c_int, C.c_int, C.c_int, C.c_void_p, C.c_int, C.c_int], C.c_int),
        "usb_claim_interface": ([C.c_void_p, C.c_int], C.c_int),
        "usb_release_interface": ([C.c_void_p, C.c_int], C.c_int),
        "usb_set_altinterface": ([C.c_void_p, C.c_int], C.c_int),
        "usb_clear_halt": ([C.c_void_p, C.c_uint], C.c_int),
        "usb_bulk_read": ([C.c_void_p, C.c_int, C.c_void_p, C.c_int, C.c_int], C.c_int),
        "usb_bulk_write": ([C.c_void_p, C.c_int, C.c_void_p, C.c_int, C.c_int], C.c_int),
        "usb_strerror": ([], C.c_char_p),
    }
    for name, (params, result) in signatures.items():
        getattr(dll, name).argtypes, getattr(dll, name).restype = params, result
    events = []
    start = time.monotonic()

    def record(stage, **values):
        event = {"stage": stage, "seconds": round(time.monotonic() - start, 3), **values}
        events.append(event)
        print(json.dumps(event), flush=True)

    def exact_open():
        dll.usb_find_busses()
        dll.usb_find_devices()
        bus = dll.usb_get_busses()
        selected = []
        for _ in range(128):
            if not bus:
                break
            node = bus.contents.devices
            for _ in range(128):
                if not node:
                    break
                descriptor = bytes(node.contents.descriptor)
                if descriptor[8:12] == bytes.fromhex("ac05ab12"):
                    selected.append(node)
                node = node.contents.next
            bus = bus.contents.next
        if len(selected) != 1:
            raise RuntimeError("Exact VID/PID selection is absent or ambiguous")
        node = selected[0]
        handle = dll.usb_open(node)
        if not handle:
            raise RuntimeError("Cannot open exact WDM device")
        serial = C.create_string_buffer(256)
        length = dll.usb_get_string_simple(handle, node.contents.descriptor[16], serial, len(serial))
        if length <= 0 or serial.value.decode("ascii").replace("-", "").lower() != wdm.UDID.replace("-", "").lower():
            dll.usb_close(handle)
            raise RuntimeError("Live serial does not match approved iPad")
        bus = node.contents.bus.contents
        topology = bus.dirname.decode() + ":" + format(bus.location, "08x") + ":" + node.contents.filename.decode()
        return handle, topology

    def control(handle, kind, request, value, index, length):
        data = C.create_string_buffer(max(length, 1))
        result = dll.usb_control_msg(handle, kind, request, value, index, data, length, 750)
        return result, data.raw[:max(result, 0)]

    def read(handle, stage, endpoint, size=512, timeout=1000):
        data = C.create_string_buffer(size)
        result = dll.usb_bulk_read(handle, endpoint, data, size, timeout)
        record(stage, endpoint=endpoint, size=size, result=result,
               header=data.raw[:min(result, 8)].hex() if result > 0 else None,
               error=dll.usb_strerror().decode(errors="replace") if result < 0 else None)
        return result

    def write(handle, stage, endpoint, payload):
        data = C.create_string_buffer(payload)
        result = dll.usb_bulk_write(handle, endpoint, data, len(payload), 750)
        record(stage, endpoint=endpoint, result=result,
               error=dll.usb_strerror().decode(errors="replace") if result < 0 else None)

    async def shared_lockdown(handle, video, mux, vin, mout, min_):
        sys.path.insert(0, str(wdm.ROOT / "src"))
        from controller_mapper.native_mux import NativeMuxBridge, NativeMuxRelay, capture_pair_identity
        from pymobiledevice3.lockdown import create_using_usbmux
        from pymobiledevice3.services.os_trace import OsTraceService, OsActivityStreamFlag
        from pymobiledevice3.remote.core_device.device_info import DeviceInfoService
        from controller_mapper.native_touch import _explicit_tunnel

        packet_count = 0
        def trace(direction, data):
            nonlocal packet_count
            packet_count += 1
            if packet_count > 24 or len(data) < 8:
                return
            proto, length = struct.unpack_from("!II", data)
            values = {"direction": direction, "protocol": proto, "length": length}
            if proto == 0 and len(data) >= 20:
                values["version"] = list(struct.unpack_from("!III", data, 8))
            elif len(data) >= 16:
                magic, tx, rx = struct.unpack_from("!IHH", data, 8)
                values.update(magic=hex(magic), tx=tx, rx=rx)
                if proto == 6 and len(data) >= 36:
                    sport, dport, seq, ack, offset, flags, window = struct.unpack_from("!HHIIBBH", data, 16)
                    values.update(sport=sport, dport=dport, seq=seq, ack=ack, offset=offset, flags=flags, window=window,
                                  tcpHeader=data[16:36].hex())
                    if flags & 4 and len(data) > 36:
                        values["resetReason"] = data[36:196].decode("ascii", errors="replace")
            record("mux_packet_header", **values)

        class Adapter:
            def mux_open(self):
                if dll.usb_claim_interface(handle, mux["interface"]) < 0:
                    raise RuntimeError("Mux claim failed")
                claimed.append(mux["interface"])
                if dll.usb_claim_interface(handle, video["interface"]) < 0:
                    raise RuntimeError("Video interface selection failed")

            def mux_read(self, timeout_ms=200):
                data = C.create_string_buffer(65536)
                n = dll.usb_bulk_read(handle, min_, data, len(data), max(1, min(timeout_ms, 1000)))
                if n == -116:
                    return b""
                if n < 0:
                    raise RuntimeError("Mux read error " + str(n))
                if n:
                    trace("in", data.raw[:n])
                return data.raw[:n]

            def mux_write(self, data):
                trace("out", data)
                offset = 0
                deadline = time.monotonic() + 1
                while offset < len(data):
                    payload = C.create_string_buffer(data[offset:])
                    remaining = max(1, int((deadline - time.monotonic()) * 1000))
                    if time.monotonic() >= deadline:
                        raise TimeoutError("Mux write deadline")
                    n = dll.usb_bulk_write(handle, mout, payload, len(data) - offset, remaining)
                    if n <= 0:
                        raise RuntimeError("Mux write error " + str(n))
                    offset += n
                packet_size = next(e["packet"] for e in mux["endpoints"] if e["address"] == mout)
                if len(data) % packet_size == 0:
                    empty = C.create_string_buffer(1)
                    if dll.usb_bulk_write(handle, mout, empty, 0, 750) != 0:
                        raise RuntimeError("Mux ZLP failed")

            def mux_close(self):
                if mux["interface"] in claimed:
                    n = dll.usb_release_interface(handle, mux["interface"])
                    claimed.remove(mux["interface"])
                    dll.usb_claim_interface(handle, video["interface"])
                    if n < 0:
                        raise RuntimeError("Mux release failed")

        identity = capture_pair_identity(wdm.UDID)
        bridge = NativeMuxBridge(Adapter(), wdm.UDID, identity)
        relay = None
        try:
            endpoint = await bridge.start()
            record("shared_mux_ready", ready=True)
            relay = NativeMuxRelay(endpoint)
            address = await relay.start()
            pair = plistlib.loads(identity["pairRecord"])
            async with await asyncio.wait_for(create_using_usbmux(
                serial=wdm.UDID, autopair=False, connection_type="USB",
                usbmux_address=address, pair_record=pair), 8) as lockdown:
                record("shared_lockdown", paired=lockdown.paired,
                       productType=await lockdown.get_value(key="ProductType"),
                       productVersion=await lockdown.get_value(key="ProductVersion"),
                       developerMode=await lockdown.get_developer_mode_status())
                async with _explicit_tunnel(lockdown) as rsd:
                    async with DeviceInfoService(rsd) as device_info:
                        before = time.monotonic()
                        displays = await asyncio.wait_for(device_info.get_display_info(), 5)
                        record("shared_coredevice_display", displays=displays,
                               hostRpcMs=round((time.monotonic() - before) * 1000, 2))
                # Existing paired read-only diagnostics only; no CoreDevice HID.
                # The tunnel owns its lockdown client and has now closed it;
                # use a fresh explicitly owned connection for read-only logs.
            async with await asyncio.wait_for(create_using_usbmux(
                serial=wdm.UDID, autopair=False, connection_type="USB",
                usbmux_address=address, pair_record=pair), 8) as log_device:
                async with OsTraceService(log_device) as syslog:
                    log_count = 0
                    async def watch():
                        nonlocal log_count
                        flags = OsActivityStreamFlag.HISTORICAL | OsActivityStreamFlag.INFO | OsActivityStreamFlag.NO_SENSITIVE
                        async for entry in syslog.syslog(stream_flags=int(flags)):
                            log_count += 1
                            if re.search(r"quicktime|valeria|FigAccessory|Fig.*USB|USB.*(video|config)|StreamUSB", entry.message, re.I):
                                record("device_video_log", timestamp=str(entry.timestamp), process=entry.filename,
                                       message=entry.message[:1600])
                            if log_count >= 5000:
                                return
                    watch_task = asyncio.create_task(watch())
                    try:
                        await asyncio.sleep(0.5)
                        await asyncio.to_thread(read, handle, "video_after_paired_lockdown", vin, 512, 1500)
                        n, _ = control(handle, 0x40, 0x40, 0x6400, 0x6400, 0)
                        record("paired_video_control_kick", result=n)
                        await asyncio.to_thread(read, handle, "video_after_paired_kick", vin, 512, 1500)
                        await asyncio.sleep(3)
                    finally:
                        watch_task.cancel()
                        await asyncio.gather(watch_task, return_exceptions=True)
                        record("device_log_count", records=log_count)
        except Exception:
            failure = bridge.mux._failure
            if failure:
                record("shared_mux_failure", error=type(failure).__name__ + ": " + str(failure))
            raise
        finally:
            if relay:
                await relay.close()
            await bridge.close()

    dll.usb_init()
    handle = None
    claimed = []
    failed = False
    try:
        handle, topology = exact_open()
        result, active = control(handle, 0x80, 8, 0, 0, 1)
        record("initial", result=result, active=list(active))
        mode_result, mode = control(handle, 0xc0, 0x45, 0, 0, 4)
        record("apple_mode_initial", result=mode_result, response=list(mode))
        if result != 1:
            raise RuntimeError("Cannot read active configuration")
        if active != b"\x05":
            dll.usb_close(handle)
            handle = None
            helper = wdm.ROOT / "vendor/iphonemirror/iPhoneMirror.UsbConfigurationSwitch.exe"
            receipt = json.loads((helper.parent / "native-extension.json").read_text())
            if hashlib.sha256(helper.read_bytes()).hexdigest() != receipt["configurationHelper"]["sha256"]:
                raise RuntimeError("Configuration helper receipt mismatch")
            result = subprocess.run([str(helper), "activate", wdm.UDID, "5", topology],
                                    capture_output=True, timeout=20, creationflags=0x08000000)
            record("activate", result=result.returncode, report=result.stdout.decode(errors="replace"))
            if result.returncode not in (0, 20):
                raise RuntimeError("Verified configuration helper failed")
            handle, topology = exact_open()
        result, active = control(handle, 0x80, 8, 0, 0, 1)
        if result != 1 or active != b"\x05":
            raise RuntimeError("Configuration 5 is not active")
        mode_result, mode = control(handle, 0xc0, 0x45, 0, 0, 4)
        record("apple_mode_activated", result=mode_result, response=list(mode))
        interfaces = {}
        for index in range(8):
            n, raw = control(handle, 0x80, 6, 0x200 | index, 0, 4096)
            if n < 9:
                continue
            if raw[5] != 5:
                continue
            current = None
            offset = 9
            while offset + 2 <= len(raw) and raw[offset] >= 2:
                d = raw[offset:offset + raw[offset]]
                if len(d) != raw[offset]:
                    raise RuntimeError("Truncated descriptor")
                if d[1] == 4:
                    current = None
                    if len(d) >= 9 and d[3] == 0 and d[5] == 255 and d[6] in (42, 254):
                        current = {"interface": d[2], "subclass": d[6], "endpoints": []}
                        interfaces[d[6]] = current
                elif d[1] == 5 and current and len(d) >= 7 and d[3] & 3 == 2:
                    current["endpoints"].append({"address": d[2], "packet": int.from_bytes(d[4:6], "little")})
                offset += len(d)
        if set(interfaces) != {42, 254}:
            raise RuntimeError("Native video/mux descriptors absent")
        record("descriptors", interfaces=interfaces)
        video, mux = interfaces[42], interfaces[254]
        if video["interface"] == mux["interface"]:
            raise RuntimeError("Interfaces overlap")
        vin = next(e["address"] for e in video["endpoints"] if e["address"] & 128)
        vout = next(e["address"] for e in video["endpoints"] if not e["address"] & 128)
        min_ = next(e["address"] for e in mux["endpoints"] if e["address"] & 128)
        mout = next(e["address"] for e in mux["endpoints"] if not e["address"] & 128)
        result = dll.usb_claim_interface(handle, video["interface"])
        record("claim_video", result=result)
        if result < 0:
            raise RuntimeError("Video claim failed")
        claimed.append(video["interface"])
        if args.check_shared_lockdown:
            asyncio.run(shared_lockdown(handle, video, mux, vin, mout, min_))
            return 0
        for endpoint in (vin, vout, min_, mout):
            n, value = control(handle, 0x82, 0, 0, endpoint, 2)
            record("endpoint_status", endpoint=endpoint, result=n, value=list(value))
        read(handle, "video_baseline", vin, timeout=1500)
        record("video_alt_zero", result=dll.usb_set_altinterface(handle, 0))
        read(handle, "video_after_alt_zero", vin, timeout=1500)
        for endpoint in (vin, vout):
            record("video_pipe_reset", endpoint=endpoint, result=dll.usb_clear_halt(handle, endpoint))
        read(handle, "video_after_pipe_reset", vin, timeout=1500)
        ping = struct.pack("<IIII", 16, int.from_bytes(b"ping", "big"), 0, 1)
        write(handle, "video_ping", vout, ping)
        read(handle, "video_after_host_ping", vin)
        result = dll.usb_claim_interface(handle, mux["interface"])
        record("claim_mux", result=result)
        if result < 0:
            raise RuntimeError("Mux claim failed")
        claimed.append(mux["interface"])
        dll.usb_claim_interface(handle, video["interface"])
        write(handle, "mux_version_write", mout, struct.pack("!IIIII", 0, 20, 2, 0, 0))
        read(handle, "mux_version_read", min_, size=65536)
        read(handle, "video_after_mux", vin)
        n, _ = control(handle, 0x40, 0x40, 0x6400, 0x6400, 0)
        record("video_control_kick", result=n)
        read(handle, "video_after_kick", vin, timeout=1500)
    except Exception as error:
        failed = True
        record("failure", error=type(error).__name__ + ": " + str(error))
    finally:
        if handle:
            for interface in reversed(claimed):
                record("release", interface=interface, result=dll.usb_release_interface(handle, interface))
            record("close", result=dll.usb_close(handle))
        args.output.write_text(json.dumps({"events": events, "hidOpened": False,
            "touchesSent": False, "requiresExternalAppleRestore": True}, indent=2), encoding="utf-8")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
