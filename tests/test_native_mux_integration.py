"""Real local client + protocol engine; the USB transport is an independent peer."""
import asyncio
import queue
import struct

from pymobiledevice3 import usbmux

from controller_mapper.native_mux import NativeMuxBridge, NativeMuxRelay


class RawDevicePeer:
    def __init__(self):
        self.packets = queue.Queue()
        self.streams = {}
        self.opened = self.closed = False
        self.version = 0
        self.sequence = 0

    def mux_open(self):
        self.opened = True

    def mux_read(self, timeout_ms):
        try:
            return self.packets.get(timeout=timeout_ms / 1000)
        except queue.Empty:
            return b""

    def mux_close(self):
        self.closed = True

    def mux_write(self, packet):
        kind, length = struct.unpack_from("!II", packet)
        assert len(packet) == length
        if not self.version:
            assert kind == 0
            self.version = 2
            response = struct.pack("!IIIII", 0, 20, 2, 0, 0)
            # Exercise the real reader's partial USB transfer handling.
            self.packets.put(response[:5])
            self.packets.put(response[5:])
            return
        assert struct.unpack_from("!I", packet, 8)[0] == 0xFEEDFACE
        if kind == 2:
            assert packet[16:] == b"\x07"
            return
        assert kind == 6
        sport, dport, seq, ack, offset, flags, *_ = struct.unpack_from("!HHIIBBHHH", packet, 16)
        payload = packet[16 + (offset >> 4) * 4:]
        if flags & 2:
            assert dport == 62078
            peer_seq = 0x1000 + sport
            self.streams[sport] = [dport, peer_seq + 1]
            self.respond(dport, sport, peer_seq, (seq + 1) & 0xFFFFFFFF, 0x12)
        elif payload:
            _, peer_seq = self.streams[sport]
            assert ack == peer_seq
            self.respond(dport, sport, peer_seq, (seq + len(payload)) & 0xFFFFFFFF, 0x18, payload)
            self.streams[sport][1] += len(payload)

    def respond(self, sport, dport, seq, ack, flags, payload=b""):
        tcp = struct.pack("!HHIIBBHHH", sport, dport, seq, ack, 0x50, flags, 0x1000, 0, 0) + payload
        self.sequence = (self.sequence + 1) & 0xFFFF
        self.packets.put(struct.pack("!IIIHH", 6, 16 + len(tcp), 0xFEEDFACE, self.sequence, 0) + tcp)


async def test_real_usbmux_client_through_owned_relay_bridge_and_raw_protocol():
    udid = "00008110-00123D090285401E"
    core = RawDevicePeer()
    bridge = NativeMuxBridge(core, udid, {"buid": "fixture-existing-buid"})
    relay = None
    writer = None
    try:
        endpoint = await asyncio.wait_for(bridge.start(), 3)
        relay = NativeMuxRelay(endpoint)
        address = await relay.start()
        devices = await asyncio.wait_for(usbmux.list_devices(usbmux_address=address), 3)
        assert [device.serial for device in devices] == [udid]
        sock = await asyncio.wait_for(devices[0].connect(62078, usbmux_address=address), 3)
        reader, writer = await asyncio.open_connection(sock=sock)
        payload = b"fixture lockdown data over the original native owner"
        writer.write(payload)
        await writer.drain()
        assert await asyncio.wait_for(reader.readexactly(len(payload)), 3) == payload
        assert core.opened and not core.closed
    finally:
        if writer:
            writer.close()
            await writer.wait_closed()
        if relay:
            await relay.close()
        await bridge.close()
    assert core.closed and bridge.mux.closed
    assert not bridge.reader.is_alive()
    assert bridge.mux.join(0)
    assert not bridge.tasks
