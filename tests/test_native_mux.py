import asyncio
import io
import json
import plistlib
import secrets
import socket
import struct
from types import SimpleNamespace

import pytest

from controller_mapper.native_mux import (
    NativeMuxBridge, NativeMuxRelay, capture_pair_identity, encode_identity,
    read_identity, validate_mux_endpoint,
)

UDID = "00008110-00123D090285401E"
HEADER = struct.Struct("<IIII")


def test_identity_pipe_never_contains_private_pair_record_and_is_exact_device_scoped(tmp_path, monkeypatch):
    monkeypatch.setenv("PROGRAMDATA", str(tmp_path))
    directory = tmp_path / "Apple" / "Lockdown"
    directory.mkdir(parents=True)
    secret = b"private-pairing-key-never-leave-backend"
    (directory / f"{UDID}.plist").write_bytes(plistlib.dumps({
        "HostID": "existing-host", "SystemBUID": "existing-buid",
        "HostCertificate": b"existing-cert", "HostPrivateKey": secret,
    }))
    identity = capture_pair_identity(UDID)
    wire = encode_identity(identity)
    assert secret not in wire
    assert read_identity(io.BytesIO(wire), UDID) == {"udid": UDID, "buid": "existing-buid"}
    with pytest.raises(ValueError, match="match"):
        read_identity(io.BytesIO(wire), "00008110-00123D090285401F")
    with pytest.raises(ValueError):
        capture_pair_identity("../../another-device")
    with pytest.raises(ValueError):
        read_identity(io.BytesIO(struct.pack("<I", 3 * 1024 * 1024)), UDID)
    assert identity["pairRecord"] == (directory / f"{UDID}.plist").read_bytes()


def test_mux_endpoint_rejects_remote_hosts_and_invalid_capabilities():
    valid = {"host": "127.0.0.1", "port": 12345, "token": "a" * 64, "udid": UDID}
    assert validate_mux_endpoint(valid) is valid
    for update in ({"host": "example.com"}, {"port": True}, {"port": 65536}, {"token": "bad"}, {"extra": 1}):
        with pytest.raises(ValueError):
            validate_mux_endpoint({**valid, **update})


async def request(reader, writer, message, tag=7):
    body = plistlib.dumps(message)
    writer.write(HEADER.pack(len(body) + 16, 1, 8, tag) + body)
    await writer.drain()
    size, version, kind, response_tag = HEADER.unpack(await reader.readexactly(16))
    assert (version, kind, response_tag) == (1, 8, tag)
    return plistlib.loads(await reader.readexactly(size - 16))


class FakeConnection:
    def __init__(self):
        self.closed = False
        self.sent = []

    def close(self):
        self.closed = True

    def send(self, data, timeout):
        self.sent.append(data)

    def recv(self, size, timeout):
        import time
        time.sleep(0.01)
        if self.closed:
            return b""
        raise TimeoutError


@pytest.fixture
def fake_protocol(monkeypatch):
    import sys
    class MuxDevice:
        def __init__(self, write, serial):
            self.serial = serial
            self.closed = False
            self.calls = []
            self.connections = []
        def connect(self, port, timeout):
            self.calls.append(port)
            connection = FakeConnection()
            self.connections.append(connection)
            return connection
        def fail(self, error):
            self.closed = True
            for connection in self.connections:
                connection.close()
    monkeypatch.setitem(sys.modules, "controller_mapper.native_mux_protocol", SimpleNamespace(MuxDevice=MuxDevice))
    return MuxDevice


async def test_worker_bridge_requires_capability_and_never_serves_pairing_keys(fake_protocol):
    core = SimpleNamespace(mux_write=lambda _: None)
    bridge = NativeMuxBridge(core, UDID, {"buid": "existing-buid"})
    bridge.server = await asyncio.start_server(bridge._accept, "127.0.0.1", 0)
    port = bridge.server.sockets[0].getsockname()[1]
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(json.dumps({"token": "b" * 64}).encode() + b"\n")
    await writer.drain()
    assert await asyncio.wait_for(reader.read(), 2) == b""
    writer.close()
    await writer.wait_closed()
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(json.dumps({"token": bridge.token}).encode() + b"\n")
    await writer.drain()
    assert await request(reader, writer, {"MessageType": "ReadBUID"}) == {"BUID": "existing-buid"}
    devices = await request(reader, writer, {"MessageType": "ListDevices"})
    assert devices["DeviceList"][0]["Properties"]["SerialNumber"] == UDID
    for method in ("ReadPairRecord", "SavePairRecord", "DeletePairRecord"):
        reply = await request(reader, writer, {"MessageType": method, "PairRecordID": UDID})
        assert reply == {"MessageType": "Result", "Number": 1}
    writer.close()
    await writer.wait_closed()
    await bridge.close()
    assert bridge.mux.closed


async def test_authenticated_relay_supports_real_pymobiledevice_client_and_exact_port(fake_protocol):
    from pymobiledevice3 import usbmux
    bridge = NativeMuxBridge(SimpleNamespace(mux_write=lambda _: None), UDID, {"buid": "existing-buid"})
    bridge.server = await asyncio.start_server(bridge._accept, "127.0.0.1", 0)
    endpoint = {"host": "127.0.0.1", "port": bridge.server.sockets[0].getsockname()[1],
                "token": bridge.token, "udid": UDID}
    relay = NativeMuxRelay(endpoint)
    try:
        address = await relay.start()
        devices = await usbmux.list_devices(usbmux_address=address)
        assert len(devices) == 1
        assert devices[0].serial == UDID
        sock = await devices[0].connect(62078, usbmux_address=address)
        try:
            assert bridge.mux.calls == [62078]
        finally:
            sock.close()
        await relay.close()
        assert not relay.tasks
    finally:
        await relay.close()
        await bridge.close()
    assert all(connection.closed for connection in bridge.mux.connections)


async def test_bridge_rejects_oversized_or_partial_requests_before_device_connect(fake_protocol):
    bridge = NativeMuxBridge(SimpleNamespace(mux_write=lambda _: None), UDID, {"buid": "buid"})
    bridge.server = await asyncio.start_server(bridge._accept, "127.0.0.1", 0)
    port = bridge.server.sockets[0].getsockname()[1]
    try:
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(json.dumps({"token": bridge.token}).encode() + b"\n" + HEADER.pack(1024 * 1024, 1, 8, 1))
        await writer.drain()
        assert await asyncio.wait_for(reader.read(), 2) == b""
        writer.close()
        await writer.wait_closed()
        assert bridge.mux.calls == []
    finally:
        await bridge.close()


@pytest.mark.skipif(__import__('os').name != 'nt', reason="Windows process-owner table")
async def test_relay_rejects_other_local_process_before_forwarding_owner_token(monkeypatch):
    from controller_mapper import native_mux
    contacts = []
    async def forbidden(reader, writer):
        contacts.append(True)
        writer.close()
    remote = await asyncio.start_server(forbidden, "127.0.0.1", 0)
    endpoint = {"host": "127.0.0.1", "port": remote.sockets[0].getsockname()[1],
                "token": secrets.token_hex(32), "udid": UDID}
    monkeypatch.setattr(native_mux, "_loopback_client_pid", lambda _: -1)
    relay = NativeMuxRelay(endpoint)
    try:
        address = await relay.start()
        reader, writer = await asyncio.open_connection("127.0.0.1", int(address.split(':')[1]))
        assert await asyncio.wait_for(reader.read(), 2) == b""
        writer.close()
        await writer.wait_closed()
        assert contacts == []
    finally:
        await relay.close()
        remote.close()
        await remote.wait_closed()


async def test_bridge_shutdown_keeps_handle_owned_when_thread_joins_need_more_time(fake_protocol):
    import threading
    order = []
    bridge = NativeMuxBridge(SimpleNamespace(mux_write=lambda _: None,
        mux_close=lambda: order.append("native-mux-close")), UDID, {"buid": "existing"})
    bridge.opened = True
    reader_entered, writer_entered = threading.Event(), threading.Event()
    release_reader, release_writer = threading.Event(), threading.Event()

    class Reader:
        attempts = 0
        def join(self, timeout):
            self.attempts += 1
            order.append("reader-join")
            if self.attempts > 1:
                reader_entered.set()
                assert release_reader.wait(3)
        def is_alive(self):
            return not release_reader.is_set()

    bridge.reader = Reader()
    writer_attempts = []
    def writer_join(timeout):
        writer_attempts.append(timeout)
        order.append("writer-join")
        if len(writer_attempts) == 1:
            return False
        writer_entered.set()
        assert release_writer.wait(3)
        return True
    bridge.mux.join = writer_join
    close = asyncio.create_task(bridge.close())
    try:
        assert await asyncio.to_thread(reader_entered.wait, 2)
        assert not close.done() and "native-mux-close" not in order
        release_reader.set()
        assert await asyncio.to_thread(writer_entered.wait, 2)
        assert not close.done() and "native-mux-close" not in order
        release_writer.set()
        await asyncio.wait_for(close, 2)
    finally:
        release_reader.set()
        release_writer.set()
        await bridge.close()
    assert order[-1] == "native-mux-close"
    assert bridge.reader.attempts == 2 and writer_attempts == [2, 1]
