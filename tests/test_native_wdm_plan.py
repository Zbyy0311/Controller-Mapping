"""Safety-policy fixtures for the explicitly executed single-device driver tool."""
import ctypes
import importlib.util
from pathlib import Path

import pytest

_path = Path(__file__).resolve().parents[1] / "scripts/native-wdm/wdm_driver.py"
_spec = importlib.util.spec_from_file_location("native_wdm_tool", _path)
wdm = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(wdm)


def baseline():
    return {"target": wdm.TARGET, "status": "OK", "service": "usbccgp", "inf": "oem36.inf",
            "version": "538.0.0.0", "upper": [], "lower": ["AppleLowerFilter"],
            "otherLibusbDevices": [], "drivers": [{"Name": "libusb0", "State": "Stopped"}]}


@pytest.mark.parametrize("key,value", [
    ("target", "another iPad"), ("status", "Error"), ("service", "libusb0"),
    ("restartRequired", True), ("appleParents", [wdm.TARGET, "another iPad"]),
    ("inf", "other.inf"), ("upper", ["libusb0"]), ("lower", ["AppleLowerFilter", "other"]),
    ("otherLibusbDevices", ["unrelated device"]),
    ("drivers", [{"Name": "libusb0", "State": "Running"}]),
])
def test_driver_install_refuses_changed_target_stack_or_other_service_owner(key, value):
    state = baseline()
    wdm.validate_baseline(state)
    state[key] = value
    with pytest.raises(ValueError):
        wdm.validate_baseline(state)


def test_only_unambiguous_modern_device_section_can_be_selected():
    modern = (object(), {"version": "1.4.0.2", "section": "LIBUSB_WIN32_DEV_NEW"})
    old = (object(), {"version": "1.2.6.0", "section": "LIBUSB_WIN32_DEV"})
    assert wdm.select_node([old, modern]) == modern
    with pytest.raises(ValueError):
        wdm.select_node([old])
    with pytest.raises(ValueError):
        wdm.select_node([modern, modern])


def test_execute_cannot_reach_any_system_api_without_exact_approval_and_receipt(tmp_path, monkeypatch):
    snapshot = tmp_path / "snapshot.json"
    snapshot.write_text("{}")
    monkeypatch.setattr(wdm, "Setup", lambda: pytest.fail("must reject before any system API"))
    monkeypatch.setattr(wdm, "package_receipt", lambda: pytest.fail("must reject before package execution"))
    with pytest.raises(ValueError, match="approval"):
        wdm.execute("install", snapshot, wdm.digest(snapshot), "other-device")
    with pytest.raises(ValueError, match="digest"):
        wdm.execute("install", snapshot, "wrong-digest", wdm.UDID)
    with pytest.raises(ValueError, match="source/target"):
        wdm.execute("install", snapshot, wdm.digest(snapshot), wdm.UDID)


@pytest.mark.skipif(ctypes.sizeof(ctypes.c_void_p) != 8, reason="x64 SetupAPI ABI")
def test_windows_setupapi_structures_have_native_x64_layout():
    assert ctypes.sizeof(wdm.DeviceInfo) == 32
    assert ctypes.sizeof(wdm.InstallParams) == 584
    assert ctypes.sizeof(wdm.DriverInfo) == 1568
    assert ctypes.sizeof(wdm.DriverDetail) == 1584


def test_restore_skips_an_already_absent_optional_filter_instead_of_failing(monkeypatch):
    import contextlib
    import winreg
    from types import SimpleNamespace
    monkeypatch.setattr(winreg, "OpenKey", lambda root, key: contextlib.nullcontext(None)
                        if key == wdm.ENUM_KEY else pytest.fail("must read only the exact target"))
    def absent(*_):
        raise FileNotFoundError("optional property is absent")
    monkeypatch.setattr(winreg, "QueryValueEx", absent)
    setup = object.__new__(wdm.Setup)
    setup.api = SimpleNamespace(SetupDiSetDeviceRegistryPropertyW=lambda *_: pytest.fail("absent removal must be a no-op"))
    setup.set_filters(None, None, "UpperFilters", [])
