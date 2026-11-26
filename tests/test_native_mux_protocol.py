import struct
import threading
import time

import pytest

from controller_mapper import native_mux_protocol as protocol


def mux_packet(proto, body, *, version=1, tx=0, rx=0xFFFF):
    if version == 2:
        return struct.pack("!IIIHH", proto, 16 + len(body), protocol.MUX_MAGIC, tx, rx) + body
    return struct.pack("!II", proto, 8 + len(body)) + body


def tcp_packet(sport, dport, seq, ack, flags, window=4096, body=b""):
    return struct.pack("!HHIIBBHHH", sport, dport, seq & 0xFFFFFFFF, ack & 0xFFFFFFFF,
                       0x50, flags, min(window >> 8, 0xFFFF), 0, 0) + body


class DeviceFixture:
    """Small independent peer implementing the device.c v1/v2 exchange."""

    def __init__(self, version=2, *, syn_window=4096, response_rx=0xBEEF):
        self.version = version
        self.syn_window = syn_window
        self.response_rx = response_rx
        self.mux = None
        self.host_packets = []
        self._peer_tx = 0x3210
        self._peer_isn = 0x76543210
        self._host_sport = None
        self._host_dport = None
        self._host_next = None
        self._peer_next = None
        self.drop_syn = False

    def attach(self, mux):
        self.mux = mux
        mux._write_raw = self.write

    def write(self, packet):
        self.host_packets.append(packet)
        proto, length = struct.unpack_from("!II", packet)
        assert length == len(packet)
        if not self.version:
            major = struct.unpack("!I", packet[8:12])[0]
            assert major == 2
            raise AssertionError("fixture version must be selected")
        if self.mux.version == 0:
            assert proto == protocol.PROTO_VERSION
            self.mux.feed(mux_packet(protocol.PROTO_VERSION,
                                     struct.pack("!III", self.version, 0, 0)))
            return
        header_size = 16 if self.version == 2 else 8
        if self.version == 2:
            proto, length, magic, host_tx, host_rx = struct.unpack_from("!IIIHH", packet)
            assert magic == protocol.MUX_MAGIC and length == len(packet)
        body = packet[header_size:]
        if proto == protocol.PROTO_SETUP:
            assert self.version == 2 and body == b"\x07"
            assert host_tx == 0 and host_rx == 0xFFFF
            return
        if proto != protocol.PROTO_TCP:
            return
        sport, dport, seq, ack, off, flags, win, _csum, _urp = struct.unpack_from("!HHIIBBHHH", body)
        payload = body[(off >> 4) * 4:]
        if flags & protocol.TH_SYN:
            self._host_sport, self._host_dport = sport, dport
            self._host_next = (seq + 1) & 0xFFFFFFFF
            self._peer_next = (self._peer_isn + 1) & 0xFFFFFFFF
            if not self.drop_syn:
                self._respond(sport, dport, self._peer_isn, self._host_next,
                              protocol.TH_SYN | protocol.TH_ACK, self.syn_window)
            return
        if payload:
            self._host_next = (seq + len(payload)) & 0xFFFFFFFF
            self._respond(sport, dport, self._peer_next, self._host_next,
                          protocol.TH_ACK, self.syn_window)

    def _respond(self, host_sport, host_dport, seq, ack, flags, window, payload=b""):
        if self.version == 2:
            # Deliberately non-contiguous: device.c does not make tx_seq a
            # host-side continuity contract. rx_seq is an independently echoed field.
            tx = self._peer_tx
            self._peer_tx = (self._peer_tx + 7) & 0xFFFF
            packet = mux_packet(protocol.PROTO_TCP,
                                tcp_packet(host_dport, host_sport, seq, ack, flags, window, payload),
                                version=2, tx=tx, rx=self.response_rx)
        else:
            packet = mux_packet(protocol.PROTO_TCP,
                                tcp_packet(host_dport, host_sport, seq, ack, flags, window, payload))
        self.mux.feed(packet)

    def send_data(self, payload, *, seq=None, flags=protocol.TH_ACK):
        assert self._host_sport is not None
        seq = self._peer_next if seq is None else seq
        packet = tcp_packet(self._host_dport, self._host_sport, seq,
                            self._host_next, flags, self.syn_window, payload)
        if self.version == 2:
            tx = self._peer_tx
            self._peer_tx = (self._peer_tx + 7) & 0xFFFF
            packet = mux_packet(protocol.PROTO_TCP, packet, version=2,
                                tx=tx, rx=self.response_rx)
        else:
            packet = mux_packet(protocol.PROTO_TCP, packet)
        self.mux.feed(packet)
        self._peer_next = (seq + len(payload) + int(bool(flags & protocol.TH_FIN))) & 0xFFFFFFFF


def connected_fixture(version=2, *, syn_window=4096):
    mux = protocol.MuxDevice(lambda _packet: None, serial="fixture")
    peer = DeviceFixture(version, syn_window=syn_window)
    peer.attach(mux)
    mux.start()
    assert mux.ready.wait(1)
    conn = mux.connect(62078, timeout=1)
    return mux, peer, conn


def test_v2_handshake_data_and_peer_rx_echo_with_nonconsecutive_tx_sequence():
    mux, peer, conn = connected_fixture()
    try:
        setup = next(packet for packet in peer.host_packets
                     if struct.unpack_from("!I", packet)[0] == protocol.PROTO_SETUP)
        assert struct.unpack_from("!IIIHH", setup)[3:] == (0, 0xFFFF)
        conn.send(b"from host")
        assert peer._host_next is not None
        peer.send_data(b"from device")
        assert conn.recv(64, timeout=1) == b"from device"
        # The device implementation copies incoming rx_seq into its outgoing
        # header. Our next host packet must echo that field, not peer tx_seq.
        outgoing = [p for p in peer.host_packets if struct.unpack_from("!I", p)[0] == protocol.PROTO_TCP]
        assert any(struct.unpack_from("!IIIHH", p)[4] == 0xBEEF for p in outgoing)
        assert not mux.closed
    finally:
        conn.close()
        mux.fail(protocol.MuxError("fixture done"))
        assert mux.join(1)


def test_v1_negotiation_and_stream_data():
    mux, peer, conn = connected_fixture(1)
    try:
        assert mux.version == 1
        assert not any(struct.unpack_from("!I", p)[0] == protocol.PROTO_SETUP
                       for p in peer.host_packets)
        conn.send(b"v1")
        peer.send_data(b"ok")
        assert conn.recv(8, timeout=1) == b"ok"
    finally:
        conn.close()
        mux.fail(protocol.MuxError("fixture done"))
        assert mux.join(1)


def test_host_mux_data_uses_ack_without_psh_like_apple_usbmuxd():
    mux, peer, conn = connected_fixture()
    try:
        conn.send(b"lockdown request")
        data_packets = [p for p in peer.host_packets
                        if struct.unpack_from("!I", p)[0] == protocol.PROTO_TCP and len(p) > 36]
        assert len(data_packets) == 1
        assert data_packets[0][29] == protocol.TH_ACK
    finally:
        conn.close()
        mux.fail(protocol.MuxError("fixture done"))
        assert mux.join(1)


def test_feed_accepts_arbitrary_fragmentation_and_multiple_frames():
    mux = protocol.MuxDevice(lambda _packet: None)
    version = mux_packet(protocol.PROTO_VERSION, struct.pack("!III", 1, 0, 0))
    for byte in version:
        mux.feed(bytes((byte,)))
    assert mux.ready.is_set() and mux.version == 1
    values = []
    mux.on_control = values.append
    control = mux_packet(protocol.PROTO_CONTROL, b"ok")
    mux.feed(control + control)
    assert values == [b"ok", b"ok"]
    with pytest.raises(protocol.MuxProtocolError):
        mux.feed(version)
    assert mux.closed
    assert mux.join(1)


@pytest.mark.parametrize("packet", [
    struct.pack("!II", protocol.PROTO_VERSION, 7),
    struct.pack("!II", protocol.PROTO_VERSION, 65537),
])
def test_malformed_frame_fails_session_and_wakes_connect(packet):
    mux = protocol.MuxDevice(lambda _packet: None)
    mux.start()
    with pytest.raises(protocol.MuxProtocolError):
        mux.feed(packet)
    assert mux.closed and mux.ready.is_set()
    with pytest.raises(protocol.MuxError):
        mux.connect(1234, timeout=0.1)
    assert mux.join(1)


def test_actual_ipad_v2_synack_magic_and_following_data():
    sent = []
    mux = protocol.MuxDevice(sent.append)
    mux.start()
    mux.feed(mux_packet(protocol.PROTO_VERSION, struct.pack("!III", 2, 0, 0)))
    outcomes = []
    worker = threading.Thread(target=lambda: _capture(outcomes, lambda: outcomes.append(mux.connect(62078, 1))))
    worker.start()
    deadline = time.monotonic() + 1
    while len(sent) < 3 and time.monotonic() < deadline:
        time.sleep(0.001)
    # Sanitized real iPad mini 6 v2 SYN/ACK header. Device marker differs
    # from the FEEDFACE sent in SETUP and SYN by the host.
    incoming = bytes.fromhex(
        "0000000600000024faceface00000001"
        "f27ec00000000000135724695012020000000000")
    mux.feed(incoming)
    worker.join(1)
    try:
        assert len(outcomes) == 1 and isinstance(outcomes[0], protocol.MuxConnection)
        conn = outcomes[0]
        assert conn.state == "connected"
        data = bytearray(tcp_packet(62078, 49152, 1, 0x13572469, protocol.TH_ACK, body=b"ok"))
        data[12] = 0x5C  # Real Apple reply: valid offset plus unspecified low bits.
        mux.feed(struct.pack("!IIIHH", protocol.PROTO_TCP, 16 + len(data), 0xFACEFACE, 1, 2) + data)
        assert conn.recv(2, 1) == b"ok"
        assert all(struct.unpack_from("!I", packet, 8)[0] == 0xFEEDFACE for packet in sent[1:])
    finally:
        mux.fail(protocol.MuxError("fixture done"))
        assert mux.join(1)


def test_bad_v2_magic_and_malformed_tcp_are_fatal():
    mux, peer, conn = connected_fixture()
    conn.close()
    with pytest.raises(protocol.MuxProtocolError):
        mux.feed(struct.pack("!IIIHH", protocol.PROTO_TCP, 36, 0x12345678, 99, 0xBEEF) + b"x" * 20)
    assert mux.closed
    assert mux.join(1)


def test_duplicate_tcp_payload_is_acked_without_duplicate_delivery():
    mux, peer, conn = connected_fixture()
    try:
        peer.send_data(b"once")
        assert conn.recv(16, timeout=1) == b"once"
        peer.send_data(b"once", seq=(peer._peer_next - 4) & 0xFFFFFFFF)
        with pytest.raises(TimeoutError):
            conn.recv(16, timeout=0.05)
        assert not mux.closed
    finally:
        conn.close()
        mux.fail(protocol.MuxError("fixture done"))
        assert mux.join(1)


def test_out_of_window_tcp_data_fails_closed():
    mux, peer, conn = connected_fixture()
    with pytest.raises(protocol.MuxProtocolError):
        peer.send_data(b"bad", seq=(peer._peer_next + 10) & 0xFFFFFFFF)
    assert mux.closed
    with pytest.raises(protocol.MuxError):
        conn.recv(4, timeout=0.1)
    assert mux.join(1)


def test_recv_timeout_is_not_eof_and_fin_is_eof_after_buffer_drains():
    mux, peer, conn = connected_fixture()
    with pytest.raises(TimeoutError):
        conn.recv(8, timeout=0.01)
    peer.send_data(b"last", flags=protocol.TH_ACK | protocol.TH_FIN)
    assert conn.recv(8, timeout=1) == b"last"
    assert conn.recv(8, timeout=1) == b""
    mux.fail(protocol.MuxError("fixture done"))
    assert mux.join(1)


def test_connection_limit_is_bounded(monkeypatch):
    monkeypatch.setattr(protocol, "MAX_CONNECTIONS", 1)
    mux, _peer, conn = connected_fixture()
    with pytest.raises(protocol.MuxError, match="limit"):
        mux.connect(62079, timeout=0.1)
    conn.close()
    mux.fail(protocol.MuxError("fixture done"))
    assert mux.join(1)


def test_receive_buffer_limit_is_enforced(monkeypatch):
    monkeypatch.setattr(protocol, "MAX_RECV_BUFFER", 4)
    mux, peer, conn = connected_fixture()
    with pytest.raises(protocol.MuxProtocolError):
        peer.send_data(b"12345")
    assert mux.closed
    assert mux.join(1)


def test_blocked_send_and_recv_are_woken_by_transport_failure():
    mux, _peer, conn = connected_fixture(syn_window=0)
    outcomes = []
    send_thread = threading.Thread(target=lambda: _capture(outcomes, lambda: conn.send(b"x", timeout=5)))
    recv_thread = threading.Thread(target=lambda: _capture(outcomes, lambda: conn.recv(4, timeout=None)))
    send_thread.start()
    recv_thread.start()
    time.sleep(0.03)
    mux.fail(ConnectionError("fixture transport failed"))
    send_thread.join(1)
    recv_thread.join(1)
    assert not send_thread.is_alive() and not recv_thread.is_alive()
    assert len(outcomes) == 2 and all(isinstance(item, ConnectionError) for item in outcomes)
    assert mux.join(1)


def _capture(outcomes, callback):
    try:
        callback()
    except BaseException as exc:
        outcomes.append(exc)


def test_fail_wakes_start_without_waiting_for_blocked_writer_and_join_reports_it():
    entered, release, start_result = threading.Event(), threading.Event(), []

    def write(_packet):
        entered.set()
        release.wait(2)

    mux = protocol.MuxDevice(write)
    starter = threading.Thread(target=lambda: _capture(start_result, mux.start))
    starter.start()
    assert entered.wait(1)
    mux.fail(ConnectionError("read side failed"))
    starter.join(0.5)
    assert not starter.is_alive()
    assert start_result and isinstance(start_result[0], ConnectionError)
    assert mux.join(0.01) is False
    release.set()
    assert mux.join(1) is True


def test_close_all_wakes_connect_and_is_idempotent():
    mux = protocol.MuxDevice(lambda _packet: None)
    peer = DeviceFixture(2)
    peer.drop_syn = True
    peer.attach(mux)
    mux.start()
    errors = []
    thread = threading.Thread(target=lambda: _capture(errors, lambda: mux.connect(62078, timeout=5)))
    thread.start()
    time.sleep(0.03)
    mux.close_all()
    thread.join(1)
    assert not thread.is_alive()
    assert errors and isinstance(errors[0], protocol.MuxError)
    mux.fail(protocol.MuxError("fixture done"))
    assert mux.join(1)

