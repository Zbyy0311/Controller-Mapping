import asyncio
import json
from types import SimpleNamespace

import pytest

import controller_mapper.usb_diagnostics as diagnostics


UDID = "00008110-00123D090285401E"


def mux_device(serial, connection_type="USB", matcher=None):
    value = SimpleNamespace(serial=serial, connection_type=connection_type)
    if matcher is not None:
        value.matches_udid = matcher
    return value


def windows_snapshot(*, present):
    return {
        "device_present": present,
        "amds_state": "Running",
        "port_27015_listening": True,
        "pair_record_exists": True,
        "errors": {},
    }


async def test_collect_reports_mux_serial_connection_and_normalized_match_without_windows_calls(monkeypatch):
    calls = []

    async def list_devices():
        calls.append("mux")
        return [mux_device("0000811000123d090285401e", "USB"), mux_device("other-device-1234", "Network")]

    async def powershell_must_not_run(_udid):
        pytest.fail("non-Windows diagnostics must not start PowerShell")

    monkeypatch.setattr(diagnostics, "list_devices", list_devices)
    monkeypatch.setattr(diagnostics, "_query_windows", powershell_must_not_run)
    monkeypatch.setattr(diagnostics.sys, "platform", "linux")

    result = await diagnostics.collect_usb_diagnostics(UDID)

    assert calls == ["mux"]
    assert result["usbmux"]["status"] == "ok"
    assert result["usbmux"]["devices"] == [
        {"serial": "0000811000123d090285401e", "connection_type": "USB"},
        {"serial": "other-device-1234", "connection_type": "Network"},
    ]
    assert result["usbmux"]["matching_device"] == result["usbmux"]["devices"][0]
    assert result["usbmux"]["matching_usb_device"] == result["usbmux"]["devices"][0]
    assert result["windows"]["query_status"] == "not_supported"


@pytest.mark.parametrize("connection_type", ["USB", "usb"])
async def test_check_succeeds_for_exact_selected_usb_device_after_udid_normalization(monkeypatch, connection_type):
    async def list_devices():
        return [mux_device("00008110-00123D090285401E", connection_type)]

    async def windows_not_supported(_udid):
        return diagnostics._empty_windows_snapshot(available=False, status="not_supported")

    monkeypatch.setattr(diagnostics, "list_devices", list_devices)
    monkeypatch.setattr(diagnostics, "_collect_windows", windows_not_supported)

    result = await diagnostics.check_usb_connection("0000811000123d090285401e")

    assert result["usbmux"]["matching_usb_device"]["serial"] == "00008110-00123D090285401E"


async def test_wrong_udid_and_matching_network_device_do_not_pass_usb_preflight(monkeypatch):
    async def list_devices():
        return [mux_device(UDID, "Network"), mux_device("other-serial-1234", "USB")]

    async def windows_not_supported(_udid):
        return diagnostics._empty_windows_snapshot(available=False, status="not_supported")

    monkeypatch.setattr(diagnostics, "list_devices", list_devices)
    monkeypatch.setattr(diagnostics, "_collect_windows", windows_not_supported)

    with pytest.raises(diagnostics.UsbConnectionError) as raised:
        await diagnostics.check_usb_connection("different-serial-1234")

    assert raised.value.code == "device_not_found"
    assert raised.value.diagnostics["usbmux"]["matching_usb_device"] is None


@pytest.mark.parametrize(
    ("windows_present", "expected_code"),
    [(True, "usbmux_empty"), (False, "device_not_found"), (None, "device_not_found")],
)
async def test_empty_mux_is_classified_only_when_windows_confirms_selected_apple_device(
    monkeypatch, windows_present, expected_code
):
    calls = 0

    async def list_devices():
        nonlocal calls
        calls += 1
        return []

    async def windows(_udid):
        return windows_snapshot(present=windows_present)

    monkeypatch.setattr(diagnostics, "list_devices", list_devices)
    monkeypatch.setattr(diagnostics, "_collect_windows", windows)

    with pytest.raises(diagnostics.UsbConnectionError) as raised:
        await diagnostics.check_usb_connection(UDID)

    assert calls == 1
    assert raised.value.code == expected_code
    if expected_code == "usbmux_empty":
        assert str(raised.value) == "Windows 仍识别到 iPad，但 Apple USB 视频/调试通道未枚举到设备。请解锁并重插；若仍无效，再重启 iPad。"
        assert "再重启" in str(raised.value)


async def test_nonempty_mux_without_selected_device_is_device_not_found_even_if_windows_sees_it(monkeypatch):
    async def list_devices():
        return [mux_device("another-device-0001")]

    async def windows(_udid):
        return windows_snapshot(present=True)

    monkeypatch.setattr(diagnostics, "list_devices", list_devices)
    monkeypatch.setattr(diagnostics, "_collect_windows", windows)

    with pytest.raises(diagnostics.UsbConnectionError) as raised:
        await diagnostics.check_usb_connection(UDID)

    assert raised.value.code == "device_not_found"


async def test_usbmux_query_error_and_timeout_are_distinct_from_successful_empty_enumeration(monkeypatch):
    async def fail_query():
        raise OSError("mux socket unavailable")

    async def windows_not_supported(_udid):
        return diagnostics._empty_windows_snapshot(available=False, status="not_supported")

    monkeypatch.setattr(diagnostics, "list_devices", fail_query)
    monkeypatch.setattr(diagnostics, "_collect_windows", windows_not_supported)
    failed = await diagnostics.collect_usb_diagnostics(UDID)
    assert failed["usbmux"]["status"] == "error"
    assert failed["usbmux"]["devices"] == []
    with pytest.raises(diagnostics.UsbConnectionError) as raised:
        await diagnostics.check_usb_connection(UDID)
    assert raised.value.code == "usbmux_unavailable"

    async def hang_query():
        await asyncio.Event().wait()

    monkeypatch.setattr(diagnostics, "_MUX_TIMEOUT_SECONDS", 0.01)
    monkeypatch.setattr(diagnostics, "list_devices", hang_query)
    timed_out = await diagnostics.collect_usb_diagnostics(UDID)
    assert timed_out["usbmux"]["status"] == "timeout"
    assert timed_out["usbmux"]["error"] == "query timed out"


async def test_describe_usb_error_supports_immediate_generic_and_later_diagnostic_refinement():
    error = RuntimeError("capture startup failed")

    immediate = diagnostics.describe_usb_error(error)
    refined = diagnostics.describe_usb_error(error, {
        "usbmux": {"status": "ok", "devices": [], "matching_usb_device": None},
        "windows": {"device_present": True},
    })

    assert immediate["errorCode"] == "usb_connection_failed"
    assert refined["errorCode"] == "usbmux_empty"
    assert refined["message"].startswith("Windows 仍识别到 iPad")
    assert diagnostics.describe_usb_error(RuntimeError("Developer mode is disabled"))["errorCode"] == "developer_mode_off"
    assert diagnostics.describe_usb_error(RuntimeError("iPad 开发者模式尚未开启，请开启后重试"))["errorCode"] == "developer_mode_off"
    assert diagnostics.describe_usb_error(RuntimeError("device is locked"))["errorCode"] == "locked_or_untrusted"
    assert diagnostics.describe_usb_error(RuntimeError("existing EOF: stream closed")) == {
        "errorCode": "usb_connection_failed",
        "message": "existing EOF: stream closed",
    }


def test_describe_usb_error_recognizes_pymobiledevice_device_not_found_class():
    class DeviceNotFoundError(Exception):
        pass

    assert diagnostics.describe_usb_error(DeviceNotFoundError("not on the mux list"))["errorCode"] == "device_not_found"


class FakeProcess:
    def __init__(self, stdout=b"{}", stderr=b"", returncode=0):
        self.stdout = stdout
        self.stderr = stderr
        self.returncode = returncode
        self.input = None
        self.killed = False
        self.waited = False
        self.communicate_started = asyncio.Event()
        self.release_communicate = asyncio.Event()

    async def communicate(self, input=None):
        self.input = input
        self.communicate_started.set()
        if self.returncode is None:
            await self.release_communicate.wait()
        return self.stdout, self.stderr

    def kill(self):
        self.killed = True
        self.returncode = -9
        self.release_communicate.set()

    async def wait(self):
        self.waited = True
        return self.returncode


async def test_windows_query_uses_fixed_hidden_powershell_and_passes_udid_as_stdin_parameter(monkeypatch):
    payload = {
        "device_present": True,
        "device_class": "USB",
        "friendly_name": "Apple Mobile Device USB Composite Device",
        "amds_state": "Running",
        "port_27015_listening": True,
        "pair_record_exists": True,
        "errors": {},
    }
    process = FakeProcess(stdout=json.dumps(payload).encode("utf-8"))
    invocation = {}

    async def create_subprocess_exec(*args, **kwargs):
        invocation["args"] = args
        invocation["kwargs"] = kwargs
        return process

    monkeypatch.setattr(diagnostics.asyncio, "create_subprocess_exec", create_subprocess_exec)
    monkeypatch.setattr(diagnostics.sys, "platform", "win32")

    result = await diagnostics._query_windows(UDID)

    assert result == payload
    assert invocation["args"][0] == "powershell.exe"
    assert invocation["args"][1:4] == ("-NoLogo", "-NoProfile", "-NonInteractive")
    assert "-Command" in invocation["args"]
    assert UDID not in invocation["args"]
    assert "shell" not in invocation["kwargs"]
    assert invocation["kwargs"]["creationflags"] & diagnostics._CREATE_NO_WINDOW
    assert json.loads(process.input.decode("ascii")) == UDID
    assert process.killed is False
    assert r"^USB\\VID_05AC&PID_[^\\]+\\(?<serial>[^\\]+)$" in diagnostics._WINDOWS_SNAPSHOT_SCRIPT
    assert "'Apple Mobile Device Service'" in diagnostics._WINDOWS_SNAPSHOT_SCRIPT


async def test_windows_snapshot_retains_matching_pnp_class_and_friendly_name(monkeypatch):
    async def query(_udid):
        return {
            "device_present": True,
            "device_class": "USB",
            "friendly_name": "Apple Mobile Device USB Composite Device",
            "amds_state": "Running",
            "port_27015_listening": True,
            "pair_record_exists": True,
            "errors": {},
        }

    monkeypatch.setattr(diagnostics, "_query_windows", query)
    monkeypatch.setattr(diagnostics.sys, "platform", "win32")

    result = await diagnostics._collect_windows(UDID)

    assert result["device_present"] is True
    assert result["device_class"] == "USB"
    assert result["friendly_name"] == "Apple Mobile Device USB Composite Device"


async def test_windows_subprocess_timeout_kills_and_reaps_process(monkeypatch):
    process = FakeProcess(returncode=None)

    async def create_subprocess_exec(*_args, **_kwargs):
        return process

    monkeypatch.setattr(diagnostics.asyncio, "create_subprocess_exec", create_subprocess_exec)
    monkeypatch.setattr(diagnostics.sys, "platform", "win32")
    monkeypatch.setattr(diagnostics, "_WINDOWS_TIMEOUT_SECONDS", 0.01)

    result = await diagnostics._collect_windows(UDID)

    assert result["query_status"] == "timeout"
    assert result["device_present"] is None
    assert process.killed is True
    assert process.waited is True


async def test_windows_subprocess_cancellation_kills_and_reaps_process(monkeypatch):
    process = FakeProcess(returncode=None)

    async def create_subprocess_exec(*_args, **_kwargs):
        return process

    monkeypatch.setattr(diagnostics.asyncio, "create_subprocess_exec", create_subprocess_exec)
    monkeypatch.setattr(diagnostics.sys, "platform", "win32")
    task = asyncio.create_task(diagnostics._query_windows(UDID))
    await process.communicate_started.wait()
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task

    assert process.killed is True
    assert process.waited is True


@pytest.mark.parametrize("udid", [None, "", "short", "../not-a-serial", "serial\nvalue"])
async def test_invalid_udid_is_rejected_before_device_or_platform_queries(monkeypatch, udid):
    async def must_not_run():
        pytest.fail("invalid UDID must be rejected before querying usbmux")

    monkeypatch.setattr(diagnostics, "list_devices", must_not_run)
    with pytest.raises(ValueError, match="valid device UDID|require a device UDID"):
        await diagnostics.collect_usb_diagnostics(udid)
