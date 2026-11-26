"""Owned, bounded usbmuxd bridge over the native capture's existing USB handle.

No device discovery, driver operations, environment changes or pair-record writes
live here. The worker provides the already-open transport and in-memory identity.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import plistlib
import re
import secrets
import socket
import struct
import threading
from pathlib import Path

_HEADER = struct.Struct("<IIII")
_MAX_REQUEST = 64 * 1024
_MAX_CLIENTS = 32
_MAX_PAIR_RECORD = 1024 * 1024
_MAX_IDENTITY = 2 * 1024 * 1024
_SERIAL = re.compile(r"[A-Za-z0-9-]{8,64}\Z")
_LOG = logging.getLogger(__name__)


def normalize_serial(serial):
    if not isinstance(serial, str) or not _SERIAL.fullmatch(serial):
        raise ValueError("Invalid native USB device identity")
    return serial.replace("-", "").upper()


def validate_mux_endpoint(endpoint):
    if not isinstance(endpoint, dict) or set(endpoint) != {"host", "port", "token", "udid"}:
        raise ValueError("Invalid native USB mux endpoint")
    if (endpoint["host"] != "127.0.0.1" or type(endpoint["port"]) is not int or
        not 1 <= endpoint["port"] <= 65535 or not isinstance(endpoint["token"], str) or
        not re.fullmatch(r"[0-9a-f]{64}", endpoint["token"])):
        raise ValueError("Native USB mux endpoint is not a bounded local capability")
    normalize_serial(endpoint["udid"])
    return endpoint


def capture_pair_identity(udid):
    """Snapshot only the selected device's existing Apple pairing in memory."""
    serial = normalize_serial(udid)
    directory = Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData")) / "Apple" / "Lockdown"
    candidates = (directory / f"{udid}.plist", directory / f"{serial}.plist")
    record = None
    for path in candidates:
        try:
            if path.stat().st_size > _MAX_PAIR_RECORD:
                raise ValueError("Native USB pairing record exceeds its bounds")
            record = path.read_bytes()
            if len(record) > _MAX_PAIR_RECORD:
                raise ValueError("Native USB pairing record exceeds its bounds")
            break
        except FileNotFoundError:
            continue
    if record is None:
        raise RuntimeError("原生 USB 共用通道缺少这台 iPad 的现有配对记录，请先在普通 USB 模式完成信任。")
    pair = plistlib.loads(record)
    if not isinstance(pair, dict) or not all(pair.get(key) for key in ("HostID", "SystemBUID", "HostCertificate", "HostPrivateKey")):
        raise RuntimeError("原生 USB 共用通道的现有配对记录不完整，请先检查普通 USB 信任连接。")
    return {"udid": udid, "buid": pair["SystemBUID"], "pairRecord": record}


def encode_identity(identity):
    # Private pairing keys remain in the backend. The mux worker needs only
    # the existing BUID; Lockdown receives the record explicitly in-process.
    body = plistlib.dumps({"udid": identity["udid"], "buid": identity["buid"]}, fmt=plistlib.FMT_BINARY)
    if len(body) > _MAX_IDENTITY:
        raise ValueError("Native USB owner identity exceeds its bounds")
    return struct.pack("<I", len(body)) + body


def read_identity(stream, udid):
    def exact(size):
        chunks = bytearray()
        while len(chunks) < size:
            part = stream.read(size - len(chunks))
            if not part:
                raise EOFError("Native USB owner closed before identity arrived")
            chunks.extend(part)
        return bytes(chunks)
    size = struct.unpack("<I", exact(4))[0]
    if not 1 <= size <= _MAX_IDENTITY:
        raise ValueError("Native USB identity exceeds its bounds")
    value = plistlib.loads(exact(size))
    if not isinstance(value, dict) or set(value) != {"udid", "buid"}:
        raise ValueError("Invalid native USB identity message")
    if normalize_serial(value["udid"]) != normalize_serial(udid):
        raise ValueError("Native USB owner identity does not match the capture device")
    if not isinstance(value["buid"], str) or not 1 <= len(value["buid"]) <= 128:
        raise ValueError("Invalid native USB pairing identity")
    return value


class NativeMuxBridge:
    def __init__(self, core, udid, identity):
        from .native_mux_protocol import MuxDevice
        self.core, self.udid, self.identity = core, udid, identity
        self.mux = MuxDevice(core.mux_write, serial=udid)
        self.stop = threading.Event()
        self.reader = None
        self.server = None
        self.tasks = set()
        self.token = secrets.token_hex(32)
        self.opened = False
        self.closing = False
        self.close_task = None

    async def start(self):
        try:
            await asyncio.to_thread(self.core.mux_open)
            self.opened = True
            self.reader = threading.Thread(target=self._read, name="native-owned-usbmux", daemon=True)
            self.reader.start()
            await asyncio.to_thread(self.mux.start)
            if not await asyncio.to_thread(self.mux.ready.wait, 5):
                raise TimeoutError("原生 USB 设备未完成共享 mux 握手。")
            if self.mux.closed:
                raise ConnectionError("原生 USB 共享 mux 握手失败。")
            self.server = await asyncio.start_server(self._accept, "127.0.0.1", 0, limit=_MAX_REQUEST)
            port = self.server.sockets[0].getsockname()[1]
            return {"host": "127.0.0.1", "port": port, "token": self.token, "udid": self.udid}
        except BaseException:
            await self.close()
            raise

    def _read(self):
        try:
            while not self.stop.is_set():
                data = self.core.mux_read(200)
                if data:
                    self.mux.feed(data)
        except Exception:
            # Never propagate transport exceptions containing binary payloads.
            self.mux.fail(ConnectionError("Native USB shared transport stopped"))

    async def _accept(self, reader, writer):
        if self.closing or len(self.tasks) >= _MAX_CLIENTS:
            writer.close()
            return
        task = asyncio.current_task()
        self.tasks.add(task)
        connection = None
        try:
            auth = await asyncio.wait_for(reader.readline(), 3)
            if len(auth) > 256:
                return
            claimed = json.loads(auth)
            if not isinstance(claimed, dict) or set(claimed) != {"token"} or not isinstance(claimed["token"], str):
                return
            if not secrets.compare_digest(claimed["token"], self.token):
                return
            while not self.closing:
                header = await asyncio.wait_for(reader.readexactly(_HEADER.size), 10)
                size, version, kind, tag = _HEADER.unpack(header)
                if version != 1 or kind != 8 or not _HEADER.size < size <= _MAX_REQUEST:
                    return
                request = plistlib.loads(await asyncio.wait_for(reader.readexactly(size - _HEADER.size), 10))
                if not isinstance(request, dict):
                    return
                method = request.get("MessageType")
                if method == "ReadBUID":
                    await self._reply(writer, tag, {"BUID": self.identity["buid"]})
                elif method == "ListDevices":
                    await self._reply(writer, tag, {"DeviceList": [self._entry()]})
                elif method == "Listen":
                    await self._reply(writer, tag, {"MessageType": "Result", "Number": 0})
                    await self._reply(writer, 0, self._entry())
                    await reader.read(1)
                    return
                elif method == "Connect":
                    port = request.get("PortNumber")
                    if type(request.get("DeviceID")) is not int or request["DeviceID"] != 1 or type(port) is not int or not 1 <= port <= 65535:
                        await self._reply(writer, tag, {"MessageType": "Result", "Number": 2})
                        return
                    try:
                        connection = await asyncio.wait_for(asyncio.to_thread(self.mux.connect, socket.ntohs(port), 5), 6)
                    except Exception:
                        await self._reply(writer, tag, {"MessageType": "Result", "Number": 3})
                        return
                    await self._reply(writer, tag, {"MessageType": "Result", "Number": 0})
                    await self._relay(reader, writer, connection)
                    return
                else:
                    # Pairing mutations are forbidden; existing records are read-only.
                    await self._reply(writer, tag, {"MessageType": "Result", "Number": 1})
        except (Exception, asyncio.CancelledError):
            pass
        finally:
            if connection is not None:
                with contextlib.suppress(Exception):
                    await asyncio.to_thread(connection.close)
            writer.close()
            with contextlib.suppress(Exception, asyncio.CancelledError):
                await asyncio.wait_for(writer.wait_closed(), 1)
            self.tasks.discard(task)

    def _entry(self):
        return {"MessageType": "Attached", "DeviceID": 1, "Properties": {
            "DeviceID": 1, "SerialNumber": self.udid, "ConnectionType": "USB"}}

    async def _reply(self, writer, tag, value):
        body = plistlib.dumps(value)
        if len(body) > _MAX_IDENTITY:
            raise ValueError("Native USB mux response exceeds its bounds")
        writer.write(_HEADER.pack(len(body) + _HEADER.size, 1, 8, tag) + body)
        await asyncio.wait_for(writer.drain(), 5)

    async def _relay(self, reader, writer, connection):
        async def outgoing():
            while data := await reader.read(65536):
                await asyncio.to_thread(connection.send, data, 5)
        async def incoming():
            while not self.closing:
                try:
                    data = await asyncio.to_thread(connection.recv, 65536, 0.25)
                except TimeoutError:
                    continue
                if not data:
                    return
                writer.write(data)
                await asyncio.wait_for(writer.drain(), 5)
        tasks = [asyncio.create_task(outgoing()), asyncio.create_task(incoming())]
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        finally:
            await asyncio.to_thread(connection.close)
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def close(self):
        if self.close_task is None:
            self.close_task = asyncio.create_task(self._close())
        return await asyncio.shield(self.close_task)

    async def _close(self):
        self.closing = True
        if self.server:
            self.server.close()
            await self.server.wait_closed()
        self.stop.set()
        self.mux.fail(ConnectionError("Native USB shared bridge is closing"))
        for task in tuple(self.tasks):
            task.cancel()
        if self.tasks:
            await asyncio.gather(*tuple(self.tasks), return_exceptions=True)
        self.tasks.clear()
        # Each native transfer has a bounded deadline, but OS scheduling can
        # delay its Python owner. A cleanup timeout must not let main's finally
        # advance to core.close() while that owner still uses the shared handle.
        # Keep this owned close task alive; the UI can report a pending stop.
        if self.reader:
            await asyncio.to_thread(self.reader.join, 2)
            if self.reader.is_alive():
                _LOG.warning("Waiting for native USB shared reader before restoring USB")
                while self.reader.is_alive():
                    await asyncio.to_thread(self.reader.join, 1)
        if hasattr(self.mux, "join") and not await asyncio.to_thread(self.mux.join, 2):
            _LOG.warning("Waiting for native USB shared writer before restoring USB")
            while not await asyncio.to_thread(self.mux.join, 1):
                pass
        if self.opened:
            await asyncio.to_thread(self.core.mux_close)
            self.opened = False
        self.identity = {}


class NativeMuxRelay:
    """Local protocol adapter; capability stays inside the owning backend/worker."""
    def __init__(self, endpoint):
        self.endpoint = validate_mux_endpoint(endpoint)
        self.server = None
        self.tasks = set()
        self.address = None
        self.closing = False
        self.close_task = None
        self.owner_pid = os.getpid()

    async def start(self):
        self.server = await asyncio.start_server(self._accept, "127.0.0.1", 0, limit=_MAX_REQUEST)
        self.address = f"127.0.0.1:{self.server.sockets[0].getsockname()[1]}"
        return self.address

    async def _accept(self, reader, writer):
        if self.closing or len(self.tasks) >= _MAX_CLIENTS:
            writer.close()
            return
        task = asyncio.current_task()
        self.tasks.add(task)
        remote = None
        try:
            # A loopback address alone does not identify the owner. Accept only
            # sockets opened by this backend process before forwarding its
            # capability to the worker (Windows-specific, fail closed).
            peer = writer.get_extra_info("peername")
            if os.name == "nt" and _loopback_client_pid(peer) != self.owner_pid:
                return
            source, remote = await asyncio.wait_for(asyncio.open_connection(self.endpoint["host"], self.endpoint["port"]), 3)
            remote.write(json.dumps({"token": self.endpoint["token"]}).encode() + b"\n")
            await remote.drain()
            async def pipe(source_reader, target_writer):
                while data := await source_reader.read(65536):
                    target_writer.write(data)
                    await asyncio.wait_for(target_writer.drain(), 5)
            tasks = [asyncio.create_task(pipe(reader, remote)), asyncio.create_task(pipe(source, writer))]
            try:
                done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for completed in done:
                    completed.result()
            finally:
                for child in tasks:
                    child.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
        except (Exception, asyncio.CancelledError):
            pass
        finally:
            for stream in (writer, remote):
                if stream:
                    stream.close()
                    with contextlib.suppress(Exception, asyncio.CancelledError):
                        await asyncio.wait_for(stream.wait_closed(), 1)
            self.tasks.discard(task)

    async def close(self):
        if self.close_task is None:
            self.close_task = asyncio.create_task(self._close())
        return await asyncio.shield(self.close_task)

    async def _close(self):
        self.closing = True
        if self.server:
            self.server.close()
            await self.server.wait_closed()
        for task in tuple(self.tasks):
            task.cancel()
        if self.tasks:
            await asyncio.gather(*tuple(self.tasks), return_exceptions=True)
        self.tasks.clear()
        self.endpoint = None


def _loopback_client_pid(peer):
    """Read the Windows TCP owner table; no driver/process mutation."""
    import ctypes as C
    if not isinstance(peer, tuple) or peer[0] != "127.0.0.1":
        return None
    class Row(C.Structure):
        _fields_ = [("state", C.c_uint32), ("local_address", C.c_uint32), ("local_port", C.c_uint32),
                    ("remote_address", C.c_uint32), ("remote_port", C.c_uint32), ("pid", C.c_uint32)]
    api = C.WinDLL("iphlpapi.dll").GetExtendedTcpTable
    api.argtypes = [C.c_void_p, C.POINTER(C.c_uint32), C.c_int, C.c_uint32, C.c_uint32, C.c_uint32]
    api.restype = C.c_uint32
    size = C.c_uint32()
    result = api(None, C.byref(size), 0, 2, 5, 0)  # AF_INET, TCP_TABLE_OWNER_PID_ALL
    if result != 122 or not 4 <= size.value <= 16 * 1024 * 1024:
        return None
    data = C.create_string_buffer(size.value)
    if api(data, C.byref(size), 0, 2, 5, 0):
        return None
    count = C.c_uint32.from_buffer(data).value
    if 4 + count * C.sizeof(Row) > size.value:
        return None
    address = int.from_bytes(socket.inet_aton("127.0.0.1"), "little")
    for index in range(count):
        row = Row.from_buffer(data, 4 + index * C.sizeof(Row))
        if row.local_address == address and socket.ntohs(row.local_port & 0xFFFF) == peer[1]:
            return row.pid
    return None
