import pytest

from controller_mapper import backends


@pytest.mark.parametrize("apple_fails", [False, True])
async def test_native_pnp_candidate_is_discoverable_when_apple_mux_is_absent(monkeypatch, apple_fails):
    from pymobiledevice3 import usbmux

    async def apple():
        if apple_fails:
            raise ConnectionError("Apple connection absent under function driver")
        return []

    monkeypatch.setattr(usbmux, "list_devices", apple)
    candidate = {"udid": "00008110-00123D090285401E", "connection": "USB",
                 "native_only": True, "developer_mode": None}
    monkeypatch.setattr(backends, "_list_native_wdm_devices", lambda: [candidate])
    assert await backends.list_devices() == [candidate]


async def test_native_inventory_does_not_replace_real_apple_readiness_or_duplicate_serial(monkeypatch):
    from pymobiledevice3 import usbmux
    from types import SimpleNamespace

    async def apple():
        return [SimpleNamespace(serial="00008110-00123D090285401E", connection_type="USB")]

    async def info(serial):
        assert serial == "00008110-00123D090285401E"
        return {"developer_mode": True, "ProductType": "iPad14,1"}

    monkeypatch.setattr(usbmux, "list_devices", apple)
    monkeypatch.setattr(backends, "get_device_info", info)
    monkeypatch.setattr(backends, "_list_native_wdm_devices", lambda: [
        {"udid": "0000811000123D090285401E", "native_only": True}])
    result = await backends.list_devices()
    assert len(result) == 1
    assert result[0]["developer_mode"] is True
    assert "native_only" not in result[0]


async def test_device_discovery_preserves_apple_failure_without_any_native_candidate(monkeypatch):
    from pymobiledevice3 import usbmux

    async def apple():
        raise ConnectionError("original Apple error")

    monkeypatch.setattr(usbmux, "list_devices", apple)
    monkeypatch.setattr(backends, "_list_native_wdm_devices", lambda: [])
    with pytest.raises(ConnectionError, match="original Apple error"):
        await backends.list_devices()
