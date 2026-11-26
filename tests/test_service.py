import io
import json
import threading
import asyncio
from contextlib import asynccontextmanager

import pytest

from controller_mapper.model import Contact, ControllerState
from controller_mapper import service as service_module
from controller_mapper.service import Service, serve


def profile_dict():
    return {
        "name": "service-test",
        "left_stick": {"center": [0.5, 0.5], "radius": [0.2, 0.2]},
        "buttons": {"a": [0.8, 0.8]},
    }


class FakeReader:
    def __init__(self, state=None):
        self.state = state or ControllerState(buttons=frozenset({"a"}))

    def read(self):
        return self.state


class ActivatingReader:
    """Starts neutral, then presses A after the runtime's neutral check."""

    def __init__(self):
        self.reads = 0

    def read(self):
        self.reads += 1
        if self.reads <= 2:
            return ControllerState()
        return ControllerState(buttons=frozenset({"a"}))


class FakeBackend:
    def __init__(self):
        self.frames = []
        self.first_frame = threading.Event()

    async def send(self, contacts):
        self.frames.append(tuple(contacts))
        self.first_frame.set()


def test_unknown_method_has_rpc_error_envelope():
    response = Service().handle({"id": "x", "method": "no_such_method", "params": {}})
    assert response == {
        "id": "x",
        "error": {"message": "unknown method: no_such_method", "code": "method_not_found"},
    }


def test_reset_touches_while_idle_returns_not_running():
    service = Service(reader_factory=lambda _index: pytest.fail("idle reset must not open a controller"))

    response = service.handle({"id": 10, "method": "reset_touches"})

    assert response == {
        "id": 10,
        "error": {"message": "没有正在运行的映射会话", "code": "not_running"},
    }


@pytest.mark.parametrize("settle", [-1, 101, True, "25", float("inf"), float("nan")])
def test_stick_settle_option_rejects_invalid_values_without_reading_controller(settle):
    service = Service(reader_factory=lambda _: pytest.fail("invalid settings must not read controller"))
    response = service.handle({"id": 20, "method": "start", "params": {
        "mode": "simulate", "profile": profile_dict(), "stick_settle_ms": settle,
    }})
    assert response["error"]["code"] == "invalid_params"


def test_reset_touches_rpc_releases_and_rebuilds_simulated_mapping():
    class GatedBackend(FakeBackend):
        def __init__(self):
            super().__init__()
            self.allow_first_send = threading.Event()
            self.reset_release_sent = threading.Event()
            self.reset_rebuild_sent = threading.Event()

        async def send(self, contacts):
            await super().send(contacts)
            if len(self.frames) == 1:
                await asyncio.to_thread(self.allow_first_send.wait, 2)
            elif any(not contact.touching for contact in contacts):
                self.reset_release_sent.set()
            elif self.reset_release_sent.is_set():
                self.reset_rebuild_sent.set()

    backend = GatedBackend()
    service = Service(
        reader_factory=lambda _index: ActivatingReader(),
        simulated_backend_factory=lambda: backend,
    )
    try:
        started = service.handle({
            "id": 11,
            "method": "start",
            "params": {"profile": profile_dict(), "mode": "simulate"},
        })
        assert started["result"]["running"]
        assert backend.first_frame.wait(2)

        requested = service.handle({"id": 12, "method": "reset_touches"})
        assert requested == {"id": 12, "result": {"requested": True}}
        backend.allow_first_send.set()

        assert backend.reset_release_sent.wait(2)
        assert backend.reset_rebuild_sent.wait(2)
        stopped = service.handle({"id": 13, "method": "stop"})
        assert stopped["result"]["running"] is False
        assert backend.frames[0] == (Contact(0, 52428, 52428, True),)
        assert backend.frames[1] == (Contact(0, 52428, 52428, False),)
        assert backend.frames[2] == (Contact(0, 52428, 52428, True),)
        assert backend.frames[-1] == (Contact(0, 52428, 52428, False),)
    finally:
        backend.allow_first_send.set()
        service.close()


def test_invalid_profile_is_rejected_without_touching_hardware():
    service = Service(reader_factory=lambda _index: pytest.fail("reader must not be constructed"))
    response = service.handle({
        "id": 1,
        "method": "validate_profile",
        "params": {"profile": {"name": "broken"}},
    })
    assert response["id"] == 1
    assert response["error"]["code"] == "invalid_profile"
    assert "left_stick" in response["error"]["message"]


@pytest.mark.parametrize("params", [
    {"profile": profile_dict(), "mode": "live", "calibrated": True},
    {"profile": profile_dict(), "mode": "live", "udid": "device", "calibrated": False},
])
def test_live_start_requires_udid_and_explicit_calibration(params):
    service = Service(reader_factory=lambda _index: pytest.fail("must reject before reader access"))
    response = service.handle({"id": 2, "method": "start", "params": params})
    assert response["error"]["code"] == "live_confirmation_required"


def test_simulate_start_stop_releases_contacts_and_reports_controller_state():
    backend = FakeBackend()
    notifications = []
    active_status_seen = threading.Event()

    def notify(event):
        notifications.append(event)
        if event.get("event") == "status" and event["data"]["active"]:
            active_status_seen.set()

    service = Service(
        notify=notify,
        reader_factory=lambda _index: ActivatingReader(),
        simulated_backend_factory=lambda: backend,
        live_backend_factory=lambda _udid: pytest.fail("simulate must not open a device"),
    )

    started = service.handle({
        "id": 3,
        "method": "start",
        "params": {"profile": profile_dict(), "mode": "simulate"},
    })
    assert started["result"]["running"]
    assert started["result"]["phase"] in {"running", "connecting"}
    assert backend.first_frame.wait(2)
    assert active_status_seen.wait(2)

    stopped = service.handle({"id": 4, "method": "stop"})
    assert stopped["result"]["running"] is False
    assert stopped["result"]["releaseSucceeded"] is True
    assert len(backend.frames) >= 2
    assert backend.frames[0] == (Contact(0, 52428, 52428, True),)
    assert backend.frames[-1] == (Contact(0, 52428, 52428, False),)

    status = next(
        event["data"] for event in reversed(notifications)
        if event["event"] == "status" and event["data"]["active"]
    )
    assert status["input"]["buttons"] == ["a"]
    assert status["active"] == [asdict_contact(Contact(0, 52428, 52428, True))]
    assert notifications[-1]["event"] == "state"
    assert notifications[-1]["data"]["releaseSucceeded"] is True
    assert service.handle({"id": 5, "method": "status"})["result"]["releaseSucceeded"] is True

    second = service.handle({
        "id": 6,
        "method": "start",
        "params": {"profile": profile_dict(), "mode": "simulate"},
    })
    assert second["result"]["releaseSucceeded"] is None
    service.handle({"id": 7, "method": "stop"})
    service._thread.join(timeout=2)


def asdict_contact(contact):
    return {
        "identity": contact.identity,
        "x": contact.x,
        "y": contact.y,
        "touching": contact.touching,
    }


def test_duplicate_start_is_rejected_while_simulation_is_active():
    backend = FakeBackend()
    service = Service(
        reader_factory=lambda _index: ActivatingReader(),
        simulated_backend_factory=lambda: backend,
    )
    first = service.handle({
        "id": 1,
        "method": "start",
        "params": {"profile": profile_dict(), "mode": "simulate"},
    })
    assert first.get("result", {}).get("running")
    assert backend.first_frame.wait(2)

    second = service.handle({
        "id": 2,
        "method": "start",
        "params": {"profile": profile_dict(), "mode": "simulate"},
    })
    assert second["error"]["code"] == "already_running"
    service.close()


def test_stop_cancels_pending_live_connection_before_it_can_start_mapping():
    connection_started = threading.Event()
    connection_cancelled = threading.Event()
    backend = FakeBackend()

    @asynccontextmanager
    async def pending_connection(_udid):
        connection_started.set()
        try:
            await asyncio.Event().wait()
        finally:
            connection_cancelled.set()
        yield backend

    service = Service(
        reader_factory=lambda _index: FakeReader(ControllerState()),
        live_backend_factory=pending_connection,
    )
    started = service.handle({
        "id": 1,
        "method": "start",
        "params": {
            "profile": profile_dict(),
            "mode": "live",
            "udid": "fake-device",
            "calibrated": True,
        },
    })
    assert started["result"]["phase"] == "connecting"
    assert connection_started.wait(2)

    stopped = service.handle({"id": 2, "method": "stop"})
    assert stopped["result"]["running"] is False
    assert connection_cancelled.is_set()
    assert backend.frames == []


def test_release_failure_is_reported_with_explicit_failure_state():
    class FailsOnRelease(FakeBackend):
        async def send(self, contacts):
            if any(not contact.touching for contact in contacts):
                raise OSError("fake transport failure")
            await super().send(contacts)

    backend = FailsOnRelease()
    notifications = []
    active_status_seen = threading.Event()

    def notify(event):
        notifications.append(event)
        if event.get("event") == "status" and event["data"]["active"]:
            active_status_seen.set()

    service = Service(
        notify=notify,
        reader_factory=lambda _index: ActivatingReader(),
        simulated_backend_factory=lambda: backend,
    )
    service.handle({
        "id": 1,
        "method": "start",
        "params": {"profile": profile_dict(), "mode": "simulate"},
    })
    assert backend.first_frame.wait(2)
    assert active_status_seen.wait(2)

    stopped = service.handle({"id": 2, "method": "stop"})
    assert stopped["result"]["running"] is False
    assert stopped["result"]["releaseSucceeded"] is False
    assert service.handle({"id": 3, "method": "status"})["result"]["releaseSucceeded"] is False
    error = next(event["data"] for event in notifications if event["event"] == "error")
    assert error["code"] == "release_failed"
    assert error["releaseSucceeded"] is False
    assert notifications[-1]["event"] == "state"
    assert notifications[-1]["data"]["releaseSucceeded"] is False


def test_stop_timeout_keeps_worker_running_until_release_completes():
    class BlockingReleaseBackend(FakeBackend):
        def __init__(self):
            super().__init__()
            self.release_started = threading.Event()
            self.allow_release = threading.Event()

        async def send(self, contacts):
            if any(not contact.touching for contact in contacts):
                self.release_started.set()
                await asyncio.to_thread(self.allow_release.wait, 2)
            await super().send(contacts)

    backend = BlockingReleaseBackend()
    active_status_seen = threading.Event()
    state_seen = threading.Event()

    def notify(event):
        if event.get("event") == "status" and event["data"]["active"]:
            active_status_seen.set()
        if event.get("event") == "state":
            state_seen.set()

    service = Service(
        notify=notify,
        reader_factory=lambda _index: ActivatingReader(),
        simulated_backend_factory=lambda: backend,
        worker_join_timeout=0.01,
    )
    service.handle({
        "id": 1,
        "method": "start",
        "params": {"profile": profile_dict(), "mode": "simulate"},
    })
    assert backend.first_frame.wait(2)
    assert active_status_seen.wait(2)

    stopped = service.handle({"id": 2, "method": "stop"})
    assert backend.release_started.wait(2)
    assert stopped["result"]["running"] is True
    assert stopped["result"]["phase"] == "stopping"
    assert stopped["result"]["releaseSucceeded"] is None
    assert service.handle({"id": 3, "method": "status"})["result"]["running"] is True

    backend.allow_release.set()
    assert state_seen.wait(2)
    service._thread.join(timeout=2)
    final_status = service.handle({"id": 4, "method": "status"})["result"]
    assert final_status["running"] is False
    assert final_status["releaseSucceeded"] is True


def test_service_forwards_back_start_and_cli_emergency_stop(monkeypatch):
    class StateReader:
        def __init__(self, state):
            self.state = state

        def read(self):
            return self.state

    backend = FakeBackend()
    state_seen = threading.Event()
    notifications = []

    def notify(event):
        notifications.append(event)
        if event.get("event") == "state":
            state_seen.set()

    monkeypatch.setattr(service_module, "emergency_pressed", lambda: False)
    service = Service(
        notify=notify,
        reader_factory=lambda _index: StateReader(
            ControllerState(buttons=frozenset({"back", "start"}))
        ),
        simulated_backend_factory=lambda: backend,
    )
    service.handle({
        "id": 1,
        "method": "start",
        "params": {"profile": profile_dict(), "mode": "simulate"},
    })
    assert state_seen.wait(2)
    service._thread.join(timeout=2)
    assert backend.frames == []
    assert notifications[-1]["data"]["releaseSucceeded"] is True

    f8_called = threading.Event()
    state_seen.clear()
    backend = FakeBackend()
    monkeypatch.setattr(service_module, "emergency_pressed", lambda: f8_called.set() or True)
    service = Service(
        notify=notify,
        reader_factory=lambda _index: StateReader(ControllerState()),
        simulated_backend_factory=lambda: backend,
    )
    service.handle({
        "id": 2,
        "method": "start",
        "params": {"profile": profile_dict(), "mode": "simulate"},
    })
    assert state_seen.wait(2)
    service._thread.join(timeout=2)
    assert f8_called.is_set()
    assert backend.frames == []
    assert notifications[-1]["data"]["releaseSucceeded"] is True


def test_controller_state_sorts_buttons_and_fails_clearly_when_disconnected():
    connected = Service(reader_factory=lambda _index: FakeReader(
        ControllerState(buttons=frozenset({"x", "a"}), lx=0.25)
    ))
    response = connected.handle({"id": 1, "method": "controller_state"})
    assert response["result"]["buttons"] == ["a", "x"]
    assert response["result"]["lx"] == 0.25

    disconnected = Service(reader_factory=lambda _index: FakeReader(ControllerState(connected=False)))
    failed_start = disconnected.handle({
        "id": 2,
        "method": "start",
        "params": {"profile": profile_dict(), "mode": "simulate"},
    })
    assert failed_start["error"]["code"] == "controller_not_connected"


def test_controller_preview_reuses_running_sample_only_for_the_selected_slot():
    opened_slots = []

    def reader_factory(index):
        opened_slots.append(index)
        return FakeReader(ControllerState(lx=-0.5))

    service = Service(reader_factory=reader_factory)
    service._session = service_module._Session(
        service_module.Profile.from_dict(profile_dict()), FakeReader(), "simulate", None,
        threading.Event(), latest_input=ControllerState(lx=0.75), controller=2,
    )
    service._phase = "running"
    for request_id in range(5):
        result = service.handle({"id": request_id, "method": "controller_state", "params": {"controller": 2}})
        assert result["result"]["lx"] == 0.75
    assert opened_slots == []

    other_slot = service.handle({"id": 6, "method": "controller_state", "params": {"controller": 1}})
    assert other_slot["result"]["lx"] == -0.5
    assert opened_slots == [1]

    service._phase = "stopping"
    after_stop = service.handle({"id": 7, "method": "controller_state", "params": {"controller": 2}})
    assert after_stop["result"]["lx"] == -0.5
    assert opened_slots == [1, 2]


def test_serve_eof_stops_worker_and_emits_only_json_lines():
    backend = FakeBackend()
    output = io.StringIO()

    class InputAfterStatus:
        def __init__(self):
            self._lines = iter([json.dumps({
                "id": 9,
                "method": "start",
                "params": {"profile": profile_dict(), "mode": "simulate"},
            }) + "\n"])

        def readline(self):
            try:
                return next(self._lines)
            except StopIteration:
                assert backend.first_frame.wait(2)
                return ""

    service = Service(
        reader_factory=lambda _index: ActivatingReader(),
        simulated_backend_factory=lambda: backend,
    )
    assert serve(InputAfterStatus(), output, service) == 0
    records = [json.loads(line) for line in output.getvalue().splitlines()]
    assert any(record.get("id") == 9 and "result" in record for record in records)
    assert all(isinstance(record, dict) for record in records)
    assert len(backend.frames) >= 2
    assert backend.frames[-1][0].touching is False


def test_capture_is_lazy_and_returns_png_data_url():
    from PIL import Image

    png = io.BytesIO()
    Image.new("RGB", (3, 2), "red").save(png, format="PNG")
    calls = []

    async def fake_capture(udid):
        calls.append(udid)
        return png.getvalue()

    service = Service(capture_bytes_factory=fake_capture)
    assert calls == []
    response = service.handle({"id": 1, "method": "capture", "params": {"udid": "device-1"}})
    assert response["result"]["dataUrl"].startswith("data:image/png;base64,")
    assert response["result"]["width"] == 3
    assert response["result"]["height"] == 2
    assert calls == ["device-1"]


def test_stop_is_processed_while_capture_waits_for_device():
    capture_started = threading.Event()
    allow_capture_to_finish = threading.Event()
    capture_response = threading.Event()
    output = io.StringIO()

    async def slow_capture(_udid):
        capture_started.set()
        await asyncio.to_thread(allow_capture_to_finish.wait, 2)
        return b"not an image"

    class InputLines:
        def __init__(self):
            self._lines = iter([
                json.dumps({"id": 1, "method": "capture", "params": {"udid": "fake-device"}}) + "\n",
                json.dumps({"id": 2, "method": "stop"}) + "\n",
            ])

        def readline(self):
            try:
                line = next(self._lines)
            except StopIteration:
                return ""
            if '"method":"stop"' in line.replace(" ", ""):
                assert capture_started.wait(2)
            return line

    class ObservedOutput(io.StringIO):
        def write(self, value):
            if '"id":2' in value:
                capture_response.set()
            return super().write(value)

    sink = ObservedOutput()
    service = Service(capture_bytes_factory=slow_capture)
    serve(InputLines(), sink, service)
    assert capture_response.is_set()
    stop_response = next(
        json.loads(line) for line in sink.getvalue().splitlines()
        if json.loads(line).get("id") == 2
    )
    assert stop_response["result"]["phase"] == "idle"
    allow_capture_to_finish.set()
