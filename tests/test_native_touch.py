import contextlib
import os
import plistlib
from types import SimpleNamespace

import pytest

from controller_mapper.native_touch import NativeTouchSession, _explicit_tunnel


def test_explicit_tunnel_has_owned_lifecycle_without_replacing_global_provider(monkeypatch):
    from pymobiledevice3.remote import userspace_tunnel as upstream
    original = upstream._create_no_root_tunnel_provider
    tunnel = _explicit_tunnel(SimpleNamespace(udid="selected-usb-ipad"))
    assert isinstance(tunnel, upstream.UserspaceRsdTunnel)
    assert upstream._create_no_root_tunnel_provider is original
    assert tunnel.serial == "selected-usb-ipad"
    assert tunnel.remotepairing_fallback is False


async def test_native_touch_uses_only_owned_mux_existing_pair_and_media_auth_then_unwinds(monkeypatch):
    from pymobiledevice3 import lockdown
    from pymobiledevice3.remote.core_device import hid_service
    from controller_mapper import native_mux, native_touch
    calls = []
    original_env = dict(os.environ)
    pair = {"HostID": "existing", "HostPrivateKey": b"private-in-memory"}
    capture = SimpleNamespace(udid="00008110-00123D090285401E", mux_endpoint={"owned": True,"udid":"00008110-00123D090285401E"},
                              pair_identity={"pairRecord": plistlib.dumps(pair)})

    class Relay:
        def __init__(self, endpoint):
            assert endpoint is capture.mux_endpoint
        async def start(self):
            calls.append("relay-start")
            return "127.0.0.1:12345"
        async def close(self): calls.append("relay-close")

    class Device:
        paired = True
        udid = capture.udid
        async def get_developer_mode_status(self): return True
        async def close(self): calls.append("lockdown-close")

    async def connect(**kwargs):
        assert kwargs == {"serial": capture.udid, "autopair": False, "connection_type": "USB",
                          "usbmux_address": "127.0.0.1:12345", "pair_record": pair}
        calls.append("lockdown-through-owned-mux")
        return Device()

    @contextlib.asynccontextmanager
    async def tunnel(device):
        assert isinstance(device, Device)
        calls.append("tunnel-start")
        try:
            yield "owned-rsd"
        finally:
            calls.append("tunnel-close")

    class Hid:
        async def send_multitouch(self, contacts): calls.append(("touch", len(contacts)))

    @contextlib.asynccontextmanager
    async def touch_session(rsd):
        assert rsd == "owned-rsd"
        calls.append("media-auth-and-hid-start")
        try:
            yield Hid()
        finally:
            calls.append("hid-and-media-auth-close")

    monkeypatch.setattr(native_mux, "NativeMuxRelay", Relay)
    monkeypatch.setattr(lockdown, "create_using_usbmux", connect)
    monkeypatch.setattr(native_touch, "_explicit_tunnel", tunnel)
    monkeypatch.setattr(hid_service, "touch_session", touch_session)
    session = NativeTouchSession(capture, lambda _: pytest.fail("Unexpected callback"))
    await session.__aenter__()
    assert calls == ["relay-start", "lockdown-through-owned-mux", "tunnel-start", "media-auth-and-hid-start"]
    assert dict(os.environ) == original_env
    # Construction/authentication never synthesizes touches.
    await session.send([])
    assert calls[-1] == ("touch", 0)
    await session.__aexit__(None, None, None)
    assert calls[-4:] == [
        "hid-and-media-auth-close", "tunnel-close", "lockdown-close", "relay-close"]
    assert calls[-1] == "relay-close"
    before = list(calls)
    await session.__aexit__(None, None, None)
    assert calls == before
    with pytest.raises(ConnectionError):
        await session.send([])


async def test_native_touch_without_owned_mux_refuses_before_any_apple_connection(monkeypatch):
    from pymobiledevice3 import lockdown
    async def forbidden(**_): pytest.fail("Must not reopen Apple USB")
    monkeypatch.setattr(lockdown, "create_using_usbmux", forbidden)
    capture = SimpleNamespace(mux_endpoint=None, pair_identity={"pairRecord": b"unused"})
    with pytest.raises(RuntimeError, match="共享 USB 通道"):
        await NativeTouchSession(capture, lambda _: None).__aenter__()


@pytest.mark.parametrize("fail_rsd", [False, True])
async def test_explicit_tunnel_uses_selected_provider_and_cleans_failed_or_normal_open(monkeypatch, fail_rsd):
    import asyncio
    from pymobiledevice3.remote import userspace_tunnel as upstream, tunnel_service
    assert upstream._active_tunnel is None
    calls = []
    original = upstream._create_no_root_tunnel_provider
    device = SimpleNamespace(udid="explicit-device")
    async def close_device(): calls.append("device-close")
    device.close = close_device
    class Client:
        tun = SimpleNamespace(set_peer=lambda address: calls.append(("peer", address)))
        async def wait_closed(self): await asyncio.Future()
    class Provider:
        async def close(self): calls.append("provider-close")
        @contextlib.asynccontextmanager
        async def start_tcp_tunnel(self):
            calls.append("transport-start")
            try:
                yield SimpleNamespace(client=Client(), address="fd00::1", port=1234, auxiliary_metadata={})
            finally:
                calls.append("transport-close")
    async def create_provider(selected):
        assert selected is device
        calls.append("explicit-provider")
        return Provider()
    class Plane:
        def __init__(self, tun, address): assert address == "fd00::1"
        async def __aenter__(self): calls.append("plane-start"); return self
        async def __aexit__(self, *_): calls.append("plane-close")
        async def dial(self, *_): pytest.fail("No network access in this fixture")
    class Rsd:
        def __init__(self, address, *, open_connection, auxiliary_metadata):
            assert address == ("fd00::1", 1234)
            assert isinstance(open_connection.__self__, Plane)
        async def connect(self):
            calls.append("rsd-connect")
            if fail_rsd: raise ConnectionError("fixture rsd failure")
        async def close(self): calls.append("rsd-close")
    monkeypatch.setattr(tunnel_service.CoreDeviceTunnelProxy, "create", create_provider)
    monkeypatch.setattr(upstream, "UserspaceDialPlane", Plane)
    monkeypatch.setattr(upstream, "RemoteServiceDiscoveryService", Rsd)
    tunnel = _explicit_tunnel(device)
    if fail_rsd:
        with pytest.raises(ConnectionError):
            await tunnel.aopen()
    else:
        async with tunnel as rsd:
            assert isinstance(rsd, Rsd)
            assert upstream._active_tunnel is tunnel
    assert upstream._active_tunnel is None
    assert upstream.USERSPACE_ACTIVE is False
    assert tunnel_service.USE_USERSPACE_TUNNEL is False
    assert upstream._create_no_root_tunnel_provider is original
    assert calls[-5:] == ["rsd-close", "plane-close", "transport-close", "provider-close", "device-close"]
