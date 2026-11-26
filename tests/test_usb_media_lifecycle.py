import asyncio
import logging

import pytest

from controller_mapper import usb_media


class FakeStack:
    def __init__(self, calls, *, close_error=None):
        self.calls = calls
        self.close_error = close_error

    async def aclose(self):
        self.calls.append("stack-close")
        if self.close_error is not None:
            raise self.close_error


class FakeDisplayService:
    def __init__(self, calls, *, stop_error=None, stop_wait=None):
        self.calls = calls
        self.stop_error = stop_error
        self.stop_wait = stop_wait

    async def stop_media_stream(self, *, stop_all):
        assert stop_all is True
        self.calls.append("device-stop")
        if self.stop_wait is not None:
            await self.stop_wait.wait()
        if self.stop_error is not None:
            raise self.stop_error
        return {"stopped": True}


class FakeServer:
    def __init__(self, calls, *, service=None, stop_error=None):
        self.calls = calls
        self._active_service = service
        self._subscribers = {}
        self._pli_tasks = []
        self.stop_error = stop_error

    async def _stop_active_stream(self):
        self.calls.append("active-stream-stop")
        if self.stop_error is not None:
            raise self.stop_error
        self._active_service = None


async def test_exit_is_ordered_and_idempotent():
    calls = []
    session = usb_media.CoreDeviceMediaSession("fixture", lambda *_: None, lambda _: None)
    session.stack = FakeStack(calls)
    session.server = FakeServer(calls, service=FakeDisplayService(calls))

    await session.__aexit__(None, None, None)
    await session.__aexit__(None, None, None)

    assert calls == ["device-stop", "active-stream-stop", "stack-close"]
    assert session.closed is True
    assert session.close_task.done()


async def test_cancelled_handshake_closes_acquired_lockdown_client(caplog, monkeypatch):
    from pymobiledevice3 import lockdown

    calls = []
    client_created = asyncio.Event()
    developer_check_started = asyncio.Event()
    allow_developer_check = asyncio.Event()

    class Client:
        async def get_developer_mode_status(self):
            developer_check_started.set()
            await allow_developer_check.wait()
            raise OSError("device disappeared during handshake")

        async def __aexit__(self, *_):
            calls.append("lockdown-close")

    async def create_client(**_):
        client_created.set()
        return Client()

    monkeypatch.setattr(lockdown, "create_using_usbmux", create_client)
    session = usb_media.CoreDeviceMediaSession("fixture", lambda *_: None, lambda _: None)
    session.decoder.prepare = lambda: None
    opening = asyncio.create_task(session.__aenter__())
    await client_created.wait()
    await developer_check_started.wait()

    session.request_close()
    opening.cancel()
    await asyncio.sleep(0)
    allow_developer_check.set()
    with caplog.at_level(logging.WARNING, logger="controller_mapper.usb_media"):
        with pytest.raises(asyncio.CancelledError):
            await opening

    assert calls == ["lockdown-close"]
    assert session.lockdown_client is None
    assert session.closed is True
    assert session.close_task.exception() is None
    assert any("developer-mode-check failed during teardown" in row.message
               and "device disappeared during handshake" in row.message for row in caplog.records)


async def test_remote_stop_failure_is_observable_but_local_close_allows_reuse(caplog):
    calls = []
    session = usb_media.CoreDeviceMediaSession("fixture", lambda *_: None, lambda _: None)
    session.stack = FakeStack(calls)
    session.server = FakeServer(
        calls, service=FakeDisplayService(calls, stop_error=OSError("device transport gone"))
    )

    with caplog.at_level(logging.WARNING, logger="controller_mapper.usb_media"):
        await session.__aexit__(None, None, None)

    assert calls == ["device-stop", "active-stream-stop", "stack-close"]
    assert any("device stop_media_stream(stop_all=True)" in row.message
               and "device transport gone" in row.message for row in caplog.records)
    assert session.close_task.done() and session.close_task.exception() is None


async def test_remote_stop_timeout_is_logged_and_local_teardown_continues(monkeypatch, caplog):
    calls = []
    stop_never_finishes = asyncio.Event()
    session = usb_media.CoreDeviceMediaSession("fixture", lambda *_: None, lambda _: None)
    session.stack = FakeStack(calls)
    session.server = FakeServer(
        calls, service=FakeDisplayService(calls, stop_wait=stop_never_finishes)
    )
    monkeypatch.setattr(usb_media, "_CLOSE_MEDIA_STREAM_TIMEOUT", 0.01)

    with caplog.at_level(logging.WARNING, logger="controller_mapper.usb_media"):
        await session.__aexit__(None, None, None)

    assert calls == ["device-stop", "active-stream-stop", "stack-close"]
    assert any("device stop_media_stream(stop_all=True)" in row.message
               and "timed out" in row.message for row in caplog.records)
    assert session.close_task.exception() is None


async def test_local_stack_close_error_propagates_as_unsafe_cleanup():
    calls = []
    close_error = OSError("RSD tunnel close failed")
    session = usb_media.CoreDeviceMediaSession("fixture", lambda *_: None, lambda _: None)
    session.stack = FakeStack(calls, close_error=close_error)
    session.server = FakeServer(calls)

    with pytest.raises(OSError, match="RSD tunnel close failed"):
        await session.__aexit__(None, None, None)

    assert calls == ["active-stream-stop", "stack-close"]
    assert session.close_task.done()
    assert session.close_task.exception() is close_error


async def test_receive_eof_preserves_transport_exception_and_reports_terminal_error(monkeypatch):
    callbacks = []
    session = usb_media.CoreDeviceMediaSession("fixture", lambda *_: None, callbacks.append)
    session.queue = asyncio.Queue()

    class Transport:
        async def recv(self, _size):
            raise OSError("RTP endpoint reset by peer (10054)")

    async def upstream_receive(transport):
        try:
            await transport.recv(65535)
        except OSError:
            # Matches the pinned ScreenStreamServer receive loop: it logs/ends
            # without re-raising, so the media wrapper must retain the cause.
            return

    class Server:
        _rtp_packets_received = 27
        _rtp_frames_received = 4
        _active_rtcp_task = None
        _subscribers = {}

    session.server = Server()
    session._upstream_receive = upstream_receive
    receive_task = asyncio.create_task(session._receive_with_diagnostics(Transport()))
    session.server._active_recv_task = receive_task
    await receive_task
    monkeypatch.setattr(usb_media, "_QUEUE_WAIT_TIMEOUT", 0.01)

    await session._consume()

    assert len(callbacks) == 1
    assert "RTP 视频接收已结束" in str(callbacks[0])
    assert "RTP endpoint reset by peer (10054)" in str(callbacks[0])
    assert session.error is callbacks[0]
    snapshot = session.pipeline_snapshot()
    assert snapshot["rtp_packets_received"] == 27
    assert snapshot["rtp_frames_received"] == 4
    assert snapshot["receive_transport_error"] == "OSError: RTP endpoint reset by peer (10054)"
