import asyncio
import json
import struct
import threading

import pytest

from controller_mapper.usb_broker import UsbSessionBroker, _Peer, media_packet


class FakeMedia:
    def __init__(self, on_frame, *, fail_enter=False, block_enter=False):
        self.on_frame = on_frame
        self.fail_enter = fail_enter
        self.block_enter = block_enter
        self.enter_started = threading.Event()
        self.enter_cancelled = threading.Event()
        self.allow_enter = asyncio.Event()
        if not block_enter:
            self.allow_enter.set()
        self.video_calls = []
        self.video_started = threading.Event()
        self.touch_enables = 0
        self.sent = []
        self.exit_calls = 0

    async def __aenter__(self):
        self.enter_started.set()
        if self.block_enter:
            try:
                await self.allow_enter.wait()
            finally:
                self.enter_cancelled.set()
        if self.fail_enter:
            raise OSError("fixture media connection failure")
        return self

    async def __aexit__(self, *_):
        self.exit_calls += 1

    def set_video(self, enabled, quality="sharp"):
        self.video_calls.append((enabled, quality))
        if enabled:
            self.video_started.set()

    async def enable_touch(self):
        self.touch_enables += 1

    async def send(self, contacts):
        self.sent.append(tuple(contacts))


class FakeMediaFactory:
    def __init__(self, *, failures=0, block_first_enter=False):
        self.failures = failures
        self.block_first_enter = block_first_enter
        self.instances = []
        self.lock = threading.Lock()

    def __call__(self, _udid, on_frame, on_error):
        with self.lock:
            index = len(self.instances)
            media = FakeMedia(
                on_frame,
                fail_enter=index < self.failures,
                block_enter=self.block_first_enter and index == 0,
            )
            media.on_error = on_error
            self.instances.append(media)
            return media


@pytest.fixture
def make_broker():
    brokers = []

    def create(media_factory=None, **options):
        broker = UsbSessionBroker(media_factory=media_factory or FakeMediaFactory(), **options)
        brokers.append(broker)
        return broker

    yield create

    for broker in reversed(brokers):
        broker.close()


async def wait_thread_event(event, timeout=1.5):
    deadline = asyncio.get_running_loop().time() + timeout
    while not event.is_set():
        if asyncio.get_running_loop().time() >= deadline:
            pytest.fail("background USB operation did not reach the expected state")
        await asyncio.sleep(0.005)


async def wait_until(predicate, timeout=1.5):
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        if asyncio.get_running_loop().time() >= deadline:
            pytest.fail("USB broker state did not reach the expected value")
        await asyncio.sleep(0.005)


async def start_video(broker, udid="ipad-A", quality="sharp"):
    return await asyncio.to_thread(broker.start_video, udid, quality)


async def stop_video(broker):
    return await asyncio.to_thread(broker.stop_video)


@pytest.mark.asyncio
async def test_video_and_touch_share_one_media_session_and_video_stop_keeps_touch(make_broker):
    factory = FakeMediaFactory()
    broker = make_broker(factory)

    async with broker.touch_backend("ipad-A") as touch:
        assert len(factory.instances) == 1
        media = factory.instances[0]

        started = await start_video(broker, "ipad-A", "sharp")
        assert started["port"] > 0
        await wait_thread_event(media.video_started)
        assert len(factory.instances) == 1

        stopped = await stop_video(broker)
        assert stopped["running"] is False
        assert media.exit_calls == 0
        assert media.video_calls[-1][0] is False

        await touch.send(("contact",))
        assert media.sent == [("contact",)]

    assert media.exit_calls == 1


@pytest.mark.asyncio
async def test_quality_change_cannot_renegotiate_the_session_holding_live_touches(make_broker):
    factory = FakeMediaFactory()
    broker = make_broker(factory)
    async with broker.touch_backend("ipad-A") as touch:
        with pytest.raises(RuntimeError, match="停止映射和投屏"):
            await start_video(broker, "ipad-A", "balanced")
        with pytest.raises(RuntimeError, match="停止映射和投屏"):
            await start_video(broker, "ipad-A", "native")
        assert not broker.video
        assert factory.instances[0].exit_calls == 0
        await touch.send(("still-active",))
        assert factory.instances[0].sent == [("still-active",)]


@pytest.mark.asyncio
async def test_releasing_touch_keeps_video_alive_until_video_is_stopped(make_broker):
    factory = FakeMediaFactory()
    broker = make_broker(factory)
    await start_video(broker)
    await wait_until(lambda: len(factory.instances) == 1)
    media = factory.instances[0]
    await wait_thread_event(media.video_started)

    async with broker.touch_backend("ipad-A") as touch:
        await touch.send(("while-video-runs",))
    assert media.exit_calls == 0
    assert broker.get_status()["running"] is True
    assert media.sent == [("while-video-runs",)]

    await stop_video(broker)
    assert media.exit_calls == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("first", ["touch", "video"])
async def test_video_and_touch_reject_a_different_bound_device(make_broker, first):
    factory = FakeMediaFactory()
    broker = make_broker(factory)

    if first == "touch":
        async with broker.touch_backend("ipad-A"):
            assert broker.udid == "ipad-A"
            with pytest.raises(RuntimeError, match="同一台 iPad"):
                await start_video(broker, "ipad-B")
        assert broker.udid is None
    else:
        await start_video(broker)
        with pytest.raises(RuntimeError, match="同一台 iPad"):
            await broker._await(broker._acquire_touch("ipad-B", "conflicting-token"))

        assert broker.udid == "ipad-A"
    await stop_video(broker)


@pytest.mark.asyncio
async def test_touch_connection_failure_cleans_lease_and_can_retry(make_broker):
    factory = FakeMediaFactory(failures=1)
    broker = make_broker(factory)

    with pytest.raises(OSError, match="fixture media connection failure"):
        async with broker.touch_backend("ipad-A"):
            pytest.fail("failed media connection must not yield a touch lease")

    assert broker.udid is None
    assert broker.media is None
    assert broker.connect_task is None
    assert broker.touch_tokens == set()

    async with broker.touch_backend("ipad-A") as touch:
        await touch.send(("retry",))
    assert len(factory.instances) == 2
    assert factory.instances[1].sent == [("retry",)]
    assert factory.instances[1].exit_calls == 1


@pytest.mark.asyncio
async def test_cancelling_touch_acquire_cancels_pending_connect_and_allows_retry(make_broker):
    factory = FakeMediaFactory(block_first_enter=True)
    broker = make_broker(factory)
    lease = broker.touch_backend("ipad-A")
    acquire = asyncio.create_task(lease.__aenter__())
    await wait_until(lambda: len(factory.instances) == 1)
    await wait_thread_event(factory.instances[0].enter_started)

    acquire.cancel()
    with pytest.raises(asyncio.CancelledError):
        await acquire
    await wait_thread_event(factory.instances[0].enter_cancelled)
    assert broker.touch_tokens == set()
    assert broker.media is None
    assert broker.connect_task is None
    assert broker.udid is None

    async with broker.touch_backend("ipad-A") as touch:
        await touch.send(("after-cancel",))
    assert len(factory.instances) == 2
    assert factory.instances[1].sent == [("after-cancel",)]


@pytest.mark.asyncio
async def test_cancelling_one_concurrent_touch_acquire_preserves_the_other_lease(make_broker):
    factory = FakeMediaFactory(block_first_enter=True)
    broker = make_broker(factory)
    cancelled_lease = broker.touch_backend("ipad-A")
    retained_lease = broker.touch_backend("ipad-A")
    cancelled_acquire = asyncio.create_task(cancelled_lease.__aenter__())
    await wait_until(lambda: len(factory.instances) == 1)
    await wait_thread_event(factory.instances[0].enter_started)
    retained_acquire = asyncio.create_task(retained_lease.__aenter__())
    await wait_until(lambda: len(broker.touch_tokens) == 2)

    cancelled_acquire.cancel()
    with pytest.raises(asyncio.CancelledError):
        await cancelled_acquire

    media = factory.instances[0]
    assert not media.enter_cancelled.is_set()
    assert len(broker.touch_tokens) == 1
    assert broker.connect_task is not None and not broker.connect_task.cancelled()
    await broker._await(_allow_media_enter(media))
    retained_touch = await retained_acquire
    await retained_touch.send(("retained",))
    assert media.sent == [("retained",)]
    await retained_lease.__aexit__(None, None, None)
    assert media.exit_calls == 1


async def _allow_media_enter(media):
    media.allow_enter.set()


@pytest.mark.asyncio
async def test_failed_video_connect_can_be_stopped_and_started_again(make_broker):
    factory = FakeMediaFactory(failures=1)
    broker = make_broker(factory)
    await start_video(broker)
    await wait_until(lambda: len(factory.instances) == 1)
    await wait_until(lambda: broker.get_status()["phase"] == "error")

    stopped = await stop_video(broker)
    assert stopped["running"] is False
    assert broker.connect_task is None
    assert broker.media is None
    assert broker.udid is None

    await start_video(broker)
    await wait_until(lambda: len(factory.instances) == 2)
    await wait_thread_event(factory.instances[1].video_started)
    assert broker.get_status()["phase"] in {"waiting", "streaming"}
    await stop_video(broker)
    assert factory.instances[1].exit_calls == 1


@pytest.mark.asyncio
async def test_close_refuses_to_touch_an_active_touch_lease(make_broker):
    factory = FakeMediaFactory()
    broker = make_broker(factory)

    async with broker.touch_backend("ipad-A") as touch:
        with pytest.raises(RuntimeError, match="映射尚未释放"):
            broker.close()
        assert factory.instances[0].exit_calls == 0
        assert broker.thread.is_alive()
        await touch.send(("still-active",))
        assert factory.instances[0].sent == [("still-active",)]

    assert factory.instances[0].exit_calls == 1


class GatedWriter:
    def __init__(self):
        self.writes = []
        self.drain_started = asyncio.Event()
        self.allow_drain = asyncio.Event()

    def write(self, packet):
        self.writes.append(packet)

    async def drain(self):
        self.drain_started.set()
        await self.allow_drain.wait()


def unpack_packet(packet):
    magic, version, kind, reserved, meta_size, payload_size = struct.unpack("<4sBBHII", packet[:16])
    assert (magic, version, reserved) == (b"CMU1", 1, 0)
    assert len(packet) == 16 + meta_size + payload_size
    metadata = json.loads(packet[16:16 + meta_size])
    payload = packet[16 + meta_size:]
    return kind, metadata, payload


def test_media_packet_enforces_kind_metadata_and_payload_bounds():
    class OversizedPayload:
        def __len__(self):
            return 64 * 1024 * 1024 + 1

    with pytest.raises(ValueError):
        media_packet(9, {})
    with pytest.raises(ValueError, match="bounds"):
        media_packet(1, {"text": "x" * 16_384})
    with pytest.raises(ValueError, match="bounds"):
        media_packet(2, {}, OversizedPayload())
    with pytest.raises(ValueError):
        media_packet(1, {"invalid": float("nan")})


@pytest.mark.asyncio
async def test_peer_frame_queue_is_latest_only_while_writer_is_backpressured(make_broker):
    broker = make_broker()
    broker.video = True
    broker.udid = "ipad-A"
    writer = GatedWriter()
    peer = _Peer(writer)
    peer.frame = media_packet(2, {"sequence": 0}, b"baseline")
    peer.event.set()
    broker.peers.add(peer)
    runner = asyncio.create_task(peer.run())
    try:
        await asyncio.wait_for(writer.drain_started.wait(), 1)
        broker._frame({"width": 2, "height": 2}, b"old-frame")
        broker._frame({"width": 2, "height": 2}, b"latest-frame")
        writer.allow_drain.set()
        await wait_until(lambda: len(writer.writes) >= 2)

        sent = [unpack_packet(packet) for packet in writer.writes]
        assert [entry[2] for entry in sent] == [b"baseline", b"latest-frame"]
        assert sent[-1][1]["sequence"] == 2
        assert broker.get_status()["droppedFrames"] == 1
    finally:
        runner.cancel()
        await asyncio.gather(runner, return_exceptions=True)
        broker.peers.clear()


async def read_packet(reader):
    header = await asyncio.wait_for(reader.readexactly(16), 1)
    magic, version, kind, reserved, meta_size, payload_size = struct.unpack("<4sBBHII", header)
    assert (magic, version, reserved) == (b"CMU1", 1, 0)
    body = await asyncio.wait_for(reader.readexactly(meta_size + payload_size), 1)
    return kind, json.loads(body[:meta_size]), body[meta_size:]


async def wait_no_peers(broker):
    await wait_until(lambda: not broker.peers and not broker.peer_tasks)


@pytest.mark.asyncio
async def test_tcp_token_auth_disconnect_and_peer_cancel_leave_session_well_formed(make_broker):
    factory = FakeMediaFactory()
    broker = make_broker(factory)
    connection = await start_video(broker)
    await wait_until(lambda: len(factory.instances) == 1)
    media = factory.instances[0]
    await wait_thread_event(media.video_started)

    wrong_reader, wrong_writer = await asyncio.open_connection("127.0.0.1", connection["port"])
    wrong_writer.write(b'{"token":"wrong"}\n')
    await wrong_writer.drain()
    assert await asyncio.wait_for(wrong_reader.read(), 1) == b""
    wrong_writer.close()
    await wrong_writer.wait_closed()
    await wait_no_peers(broker)

    reader, writer = await asyncio.open_connection("127.0.0.1", connection["port"])
    writer.write((json.dumps({"token": connection["token"]}) + "\n").encode())
    await writer.drain()
    kind, status, _ = await read_packet(reader)
    assert kind == 1
    assert status["running"] is True

    async def emit_frame():
        broker.media.on_frame({"width": 4, "height": 2}, b"frame-bytes")

    await broker._await(emit_frame())
    kind, metadata, payload = await read_packet(reader)
    assert kind == 2
    assert metadata["deviceId"] == "usb:ipad-A"
    assert payload == b"frame-bytes"

    writer.close()
    await writer.wait_closed()
    await wait_no_peers(broker)
    assert broker.get_status()["running"] is True
    assert media.exit_calls == 0

    reader2, writer2 = await asyncio.open_connection("127.0.0.1", connection["port"])
    writer2.write((json.dumps({"token": connection["token"]}) + "\n").encode())
    await writer2.drain()
    assert (await read_packet(reader2))[0] == 1
    assert (await read_packet(reader2))[2] == b"frame-bytes"

    async def cancel_connected_peer():
        tasks = tuple(broker.peer_tasks)
        assert tasks
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    await broker._await(cancel_connected_peer())
    assert await asyncio.wait_for(reader2.read(), 1) == b""
    await wait_no_peers(broker)
    assert broker.get_status()["running"] is True
    assert media.exit_calls == 0

    await stop_video(broker)
    writer2.close()
    await writer2.wait_closed()
    await wait_no_peers(broker)
    assert broker.get_status()["running"] is False
    assert media.exit_calls == 1


@pytest.mark.asyncio
async def test_late_frame_callback_from_old_video_session_cannot_pollute_new_session(make_broker):
    factory = FakeMediaFactory()
    broker = make_broker(factory)

    await start_video(broker)
    await wait_until(lambda: len(factory.instances) == 1)
    old_media = factory.instances[0]
    await wait_thread_event(old_media.video_started)
    await stop_video(broker)

    await start_video(broker)
    await wait_until(lambda: len(factory.instances) == 2)
    new_media = factory.instances[1]
    await wait_thread_event(new_media.video_started)

    # A callback already queued by the previous media object may arrive after restart.
    old_media.on_frame({"width": 1920, "height": 1080}, b"stale")
    assert broker.get_status()["receivedFrames"] == 0
    assert broker.latest_frame is None
    await stop_video(broker)


@pytest.mark.asyncio
async def test_fatal_video_error_retires_media_and_late_frames_cannot_clear_it(make_broker):
    factory = FakeMediaFactory()
    broker = make_broker(factory)
    await start_video(broker)
    await wait_until(lambda: broker.media is not None)
    old = factory.instances[0]

    async def fail():
        old.on_frame({"width": 4, "height": 2}, b"before-error")
        old.on_error(ConnectionError("fixture receiver EOF"))
        old.on_frame({"width": 4, "height": 2}, b"after-error")

    await broker._await(fail())
    await wait_until(lambda: old.exit_calls == 1)
    assert broker.media is None
    assert broker.connect_task is None
    assert broker.latest_frame is None
    fatal = broker.get_status()["lastFatalError"]
    assert "receiver EOF" in fatal
    assert "中断" in broker.get_status()["message"]
    await asyncio.sleep(0.3)  # A heartbeat must preserve the terminal error.
    assert broker.get_status()["phase"] == "error"

    await start_video(broker)  # A direct retry must create a fresh adapter.
    await wait_until(lambda: len(factory.instances) == 2 and broker.media is not None)
    assert broker.media is factory.instances[1]
    assert broker.get_status()["lastFatalError"] == fatal
    old.on_error(ConnectionError("late failure"))
    assert broker.get_status()["phase"] != "error"
    assert old.exit_calls == 1


@pytest.mark.asyncio
async def test_start_failure_is_distinct_from_interruption_and_is_closed(make_broker):
    factory = FakeMediaFactory(failures=1)
    broker = make_broker(factory)
    await start_video(broker)
    await wait_until(lambda: broker.get_status()["phase"] == "error")
    await wait_until(lambda: factory.instances[0].exit_calls == 1)
    assert "启动失败" in broker.get_status()["message"]
    assert "中断" not in broker.get_status()["message"]
    await stop_video(broker)
    assert "fixture media connection failure" in broker.get_status()["lastFatalError"]


@pytest.mark.asyncio
async def test_cleanup_timeout_keeps_ownership_and_blocks_a_competing_open(make_broker, monkeypatch):
    from controller_mapper import usb_broker
    monkeypatch.setattr(usb_broker, "_CLEANUP_TIMEOUT", 0.03)
    factory = FakeMediaFactory()
    broker = make_broker(factory)
    await start_video(broker)
    await wait_until(lambda: broker.media is not None)
    old = factory.instances[0]
    gate, entered = threading.Event(), threading.Event()

    async def delayed_exit(*_):
        old.exit_calls += 1
        entered.set()
        while not gate.is_set():
            await asyncio.sleep(0.002)

    old.__aexit__ = delayed_exit
    try:
        with pytest.raises(RuntimeError, match="仍在清理"):
            await stop_video(broker)
        await wait_thread_event(entered)
        cleanup = broker.cleanup_task
        assert cleanup is not None and not cleanup.done()
        # Restore the normal wait budget for the next attempt; the first
        # timed-out caller must not have cancelled the underlying cleanup.
        monkeypatch.setattr(usb_broker, "_CLEANUP_TIMEOUT", 1)
        await start_video(broker)
        await asyncio.sleep(0.02)
        assert len(factory.instances) == 1
        assert not cleanup.done()
        gate.set()
        await wait_until(lambda: len(factory.instances) == 2 and broker.media is not None)
        assert cleanup.done() and not cleanup.cancelled()
        assert old.exit_calls == 1
    finally:
        gate.set()


@pytest.mark.asyncio
async def test_handshake_close_request_can_roll_back_without_forced_cancel(make_broker):
    factory = FakeMediaFactory(block_first_enter=True)
    broker = make_broker(factory)
    await start_video(broker)
    await wait_until(lambda: len(factory.instances) == 1)
    media = factory.instances[0]
    await wait_thread_event(media.enter_started)
    close_requests = []

    def request_close():
        close_requests.append(True)
        media.allow_enter.set()

    media.request_close = request_close
    await stop_video(broker)
    assert close_requests == [True]
    assert media.exit_calls == 1
    assert broker.media is None
    assert broker.opening_media is None
    assert broker.connect_task is None
    assert broker.cleanup_task is None


@pytest.mark.asyncio
async def test_fatal_callback_during_handshake_cannot_publish_the_failed_adapter(make_broker):
    factory = FakeMediaFactory(block_first_enter=True)
    broker = make_broker(factory)
    await start_video(broker)
    await wait_until(lambda: len(factory.instances) == 1)
    media = factory.instances[0]
    await wait_thread_event(media.enter_started)

    async def fail_during_enter():
        media.on_error(ConnectionError("fixture handshake transport failed"))
        media.allow_enter.set()

    await broker._await(fail_during_enter())
    await wait_until(lambda: media.exit_calls == 1)
    assert broker.media is None
    assert broker.get_status()["phase"] == "error"
    assert broker.get_status()["receivedFrames"] == 0
    await start_video(broker)
    await wait_until(lambda: len(factory.instances) == 2 and broker.media is not None)
    assert broker.media is factory.instances[1]


@pytest.mark.asyncio
async def test_old_touch_token_stays_invalid_after_video_failure_and_reconnect(make_broker):
    factory = FakeMediaFactory()
    broker = make_broker(factory)
    await start_video(broker)
    await wait_until(lambda: broker.media is not None)
    async with broker.touch_backend("ipad-A") as old_touch:
        old = factory.instances[0]

        async def fail():
            old.on_error(ConnectionError("fixture shared USB transport failed"))

        await broker._await(fail())
        assert not broker.touch_tokens
        await start_video(broker)
        await wait_until(lambda: len(factory.instances) == 2 and broker.media is not None)
        with pytest.raises(ConnectionError, match="已失效"):
            await old_touch.send(("must-not-replay",))
        assert factory.instances[1].sent == []
        async with broker.touch_backend("ipad-A") as new_touch:
            await new_touch.send(("new-contact",))
        assert factory.instances[1].sent == [("new-contact",)]


@pytest.mark.asyncio
async def test_overlapping_stop_and_start_wait_for_the_old_adapter_to_close(make_broker):
    factory = FakeMediaFactory()
    broker = make_broker(factory)
    await start_video(broker)
    await wait_until(lambda: broker.media is not None)
    old = factory.instances[0]
    entered, gate = threading.Event(), threading.Event()

    async def delayed_exit(*_):
        old.exit_calls += 1
        entered.set()
        while not gate.is_set():
            await asyncio.sleep(0.002)

    old.__aexit__ = delayed_exit
    stopping = asyncio.create_task(stop_video(broker))
    await wait_thread_event(entered)
    restarting = asyncio.create_task(start_video(broker))
    try:
        await asyncio.sleep(0.02)
        assert len(factory.instances) == 1
        gate.set()
        await asyncio.gather(stopping, restarting)
        await wait_until(lambda: len(factory.instances) == 2 and broker.media is not None)
        assert old.exit_calls == 1
    finally:
        gate.set()
        await asyncio.gather(stopping, restarting, return_exceptions=True)


@pytest.mark.asyncio
async def test_empty_mux_preflight_stops_before_creating_a_media_session(make_broker):
    from controller_mapper.usb_diagnostics import UsbConnectionError
    factory = FakeMediaFactory()
    snapshot = {"usbmux": {"status": "ok", "devices": [], "matching_usb_device": None},
                "windows": {"device_present": True, "amds_state": "Running"}}
    calls = []

    async def preflight(udid):
        calls.append(udid)
        raise UsbConnectionError("usbmux_empty", diagnostics=snapshot)

    broker = make_broker(factory, connection_check=preflight)
    await start_video(broker)
    await wait_until(lambda: broker.get_status()["phase"] == "error")
    status = broker.get_status()
    assert factory.instances == []
    assert calls == ["ipad-A"]
    assert status["errorCode"] == "usbmux_empty"
    assert "视频/调试通道" in status["error"]
    assert "重启 iPad" in status["message"]
    assert status["lastFatalDiagnostics"] == snapshot
    await stop_video(broker)
    assert broker.get_status()["lastFatalDiagnostics"] == snapshot


@pytest.mark.asyncio
async def test_fatal_error_keeps_the_last_pipeline_instead_of_overwriting_it_on_heartbeat(make_broker):
    factory = FakeMediaFactory()
    broker = make_broker(factory)
    await start_video(broker)
    await wait_until(lambda: broker.media is not None)
    media = factory.instances[0]
    media.pipeline_snapshot = lambda: {"decoded_frames": 408, "decode_errors": 0}

    async def fail():
        media.on_error(ConnectionError("fixture RTP receiver failed"))

    await broker._await(fail())
    await asyncio.sleep(0.3)
    assert broker.get_status()["pipeline"]["decoded_frames"] == 408
    assert broker.get_status()["pipeline"]["decode_errors"] == 0


@pytest.mark.asyncio
async def test_fifty_quick_start_stop_cycles_leave_no_open_adapter_or_pending_connect(make_broker):
    factory = FakeMediaFactory(block_first_enter=True)
    broker = make_broker(factory)
    for index in range(50):
        await start_video(broker)
        await wait_until(lambda: len(factory.instances) == index + 1)
        await stop_video(broker)
        assert broker.connect_task is None
        assert broker.media is None
        assert broker.opening_media is None
        assert broker.cleanup_task is None
        assert broker.touch_tokens == set()
    assert all(media.exit_calls == 1 for media in factory.instances)
