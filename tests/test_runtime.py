from threading import Event

import pytest

import controller_mapper.runtime as runtime_module
from controller_mapper.backends import CoreDeviceBackend, open_coredevice
from controller_mapper.model import Contact, ControllerState, Point, Profile, StickRegion
from controller_mapper.runtime import run_mapping
from controller_mapper.xinput import _Gamepad, decode_state


def profile():
    return Profile("test", StickRegion(Point(.2, .7), Point(.1, .1)), {"a": Point(.8, .8)})


class SequenceReader:
    def __init__(self, states):
        self.states = iter(states)

    def read(self):
        return next(self.states)


class RecordingBackend:
    def __init__(self, stop=None):
        self.frames = []
        self.stop = stop

    async def send(self, contacts):
        self.frames.append(tuple(contacts))
        if self.stop:
            self.stop.set()


async def test_stop_releases_last_held_contacts(monkeypatch):
    async def simulated_sleep(_delay):
        return None

    monkeypatch.setattr(runtime_module.asyncio, "sleep", simulated_sleep)
    stop = Event()
    backend = RecordingBackend(stop)
    await run_mapping(profile(), SequenceReader([ControllerState(buttons=frozenset({"a"}))]), backend, stop, require_neutral=False)
    assert len(backend.frames) == 2
    assert backend.frames[0][0].touching
    assert not backend.frames[1][0].touching
    assert backend.frames[1][0].identity == backend.frames[0][0].identity


async def test_reset_releases_then_rebuilds_current_input_and_stop_releases(monkeypatch):
    simulated_time = 0.0
    sleep_calls = []

    async def simulated_sleep(delay):
        nonlocal simulated_time
        sleep_calls.append(delay)
        simulated_time += delay

    monkeypatch.setattr(runtime_module.asyncio, "sleep", simulated_sleep)
    reset = Event()
    stop = Event()
    held_state = ControllerState(buttons=frozenset({"a"}), lx=0.6)

    class ResettingReader:
        def __init__(self):
            self.reads = 0

        def read(self):
            self.reads += 1
            if self.reads == 2:
                reset.set()
            if self.reads == 4:
                stop.set()
            return held_state

    backend = RecordingBackend()
    await run_mapping(
        profile(),
        ResettingReader(),
        backend,
        stop,
        require_neutral=False,
        reset_touches=reset,
        stick_settle_ms=0,
    )

    assert simulated_time >= 0.025
    assert 0.025 in sleep_calls
    assert len(backend.frames) == 5
    assert backend.frames[0] == (
        Contact(0, round(0.2 * 65535), round(0.7 * 65535), True),
        Contact(1, round(0.8 * 65535), round(0.8 * 65535), True),
    )
    assert backend.frames[1] == (
        Contact(0, round(0.2 * 65535), round(0.7 * 65535), False),
        Contact(1, round(0.8 * 65535), round(0.8 * 65535), False),
    )
    rebuilt = {contact.identity: contact for contact in backend.frames[2]}
    assert rebuilt[0] == Contact(0, round(0.2 * 65535), round(0.7 * 65535), True)
    assert rebuilt[1] == Contact(1, round(0.8 * 65535), round(0.8 * 65535), True)
    moved = {contact.identity: contact for contact in backend.frames[3]}
    assert moved[0].x > rebuilt[0].x
    assert moved[1] == rebuilt[1]
    assert {contact.identity for contact in backend.frames[4]} == {0, 1}
    assert all(not contact.touching for contact in backend.frames[4])


async def test_disconnect_releases_contacts_before_reporting_failure():
    backend = RecordingBackend()
    reader = SequenceReader([ControllerState(buttons=frozenset({"a"})), ControllerState(connected=False)])
    with pytest.raises(ConnectionError, match="手柄"):
        await run_mapping(profile(), reader, backend, Event(), require_neutral=False)
    assert len(backend.frames) == 2
    assert backend.frames[-1][0].touching is False


async def test_already_held_input_waits_until_neutral():
    stop = Event()
    backend = RecordingBackend(stop)
    reader = SequenceReader([
        ControllerState(buttons=frozenset({"a"})),
        ControllerState(),
        ControllerState(buttons=frozenset({"a"})),
    ])
    statuses = []
    await run_mapping(profile(), reader, backend, stop, statuses.append)
    assert "松开" in statuses[0].message
    assert len(backend.frames) == 2  # exactly one press and one release


async def test_emergency_key_stops_without_sending_a_touch():
    backend = RecordingBackend()
    stop = Event()
    await run_mapping(profile(), SequenceReader([ControllerState(buttons=frozenset({"a"}))]), backend, stop, require_neutral=False, emergency=lambda: True)
    assert stop.is_set()
    assert not backend.frames


async def test_read_failure_still_attempts_release():
    backend = RecordingBackend()
    reader = SequenceReader([ControllerState(buttons=frozenset({"a"}))])
    with pytest.raises(RuntimeError):  # StopIteration inside async becomes RuntimeError
        await run_mapping(profile(), reader, backend, Event(), require_neutral=False)
    assert backend.frames[-1][0].touching is False


async def test_upstream_adapter_preserves_all_contacts_and_release_bits():
    from controller_mapper.model import Contact

    class Service:
        async def send_multitouch(self, contacts):
            self.contacts = contacts

    service = Service()
    await CoreDeviceBackend(service).send([Contact(0, 100, 200), Contact(4, 300, 400, False)])
    assert [(c.identity, c.x, c.y, c.touching) for c in service.contacts] == [(0, 100, 200, True), (4, 300, 400, False)]


async def test_real_backend_requires_an_explicit_device():
    with pytest.raises(ValueError, match="UDID"):
        async with open_coredevice(""):
            pytest.fail("must not open an arbitrary device")


async def test_real_backend_stops_before_tunnel_when_developer_mode_is_disabled(monkeypatch):
    import controller_mapper.backends as backends

    async def disabled(serial):
        return {"ProductType": "iPad14,1", "ProductVersion": "27.0", "developer_mode": False}

    monkeypatch.setattr(backends, "get_device_info", disabled)
    with pytest.raises(RuntimeError, match="开发者模式尚未开启"):
        async with open_coredevice("test-device"):
            pytest.fail("must not open HID when Developer Mode is disabled")


def test_xinput_full_range_axis_sign_and_triggers():
    raw = _Gamepad(0x1001, 255, 128, -32768, 32767, 32767, -32768)
    state = decode_state(raw)
    assert state.buttons == frozenset({"a", "dpad_up"})
    assert (state.lx, state.ly, state.rx, state.ry) == (-1, -1, 1, 1)
    assert state.lt == 1 and state.rt == pytest.approx(128 / 255)


async def test_failed_release_is_reported_instead_of_claiming_stopped_cleanly():
    stop = Event()

    class FailsOnRelease(RecordingBackend):
        async def send(self, contacts):
            if any(not c.touching for c in contacts):
                raise OSError("lost transport")
            await super().send(contacts)

    with pytest.raises(RuntimeError, match="释放触点失败"):
        await run_mapping(profile(), SequenceReader([ControllerState(buttons=frozenset({"a"}))]), FailsOnRelease(stop), stop, require_neutral=False)
