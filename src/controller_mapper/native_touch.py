"""CoreDevice HID routed explicitly through one native capture's mux bridge.

The userspace tunnel adapter is pinned to pymobiledevice3 11.49.1. It mirrors
that version's provider wiring while injecting THIS Lockdown client only;
it never changes usbmux globals, environment variables or other sessions.
"""
from __future__ import annotations

import asyncio
import contextlib
import plistlib

from .backends import CoreDeviceBackend


def _explicit_tunnel(lockdown):
    from importlib.metadata import version
    if version("pymobiledevice3") != "11.49.1":
        raise RuntimeError("原生 USB 共用隧道适配版本不匹配，请先更新应用中的隧道适配。")
    from pymobiledevice3.remote import userspace_tunnel as upstream
    from pymobiledevice3.remote import tunnel_service

    class ExplicitUserspaceRsdTunnel(upstream.UserspaceRsdTunnel):
        async def _aopen_locked(self):
            if upstream._active_tunnel is not None:
                raise RuntimeError("已有 USB 用户态隧道，不能争抢原生采集共享通道。")
            tunnel_service.USE_USERSPACE_TUNNEL = True
            stack = contextlib.AsyncExitStack()
            try:
                stack.push_async_callback(lockdown.close)
                provider = await tunnel_service.CoreDeviceTunnelProxy.create(lockdown)
                stack.push_async_callback(provider.close)
                result = await stack.enter_async_context(provider.start_tcp_tunnel())
                self.tun = result.client.tun
                self.tun.set_peer(result.address)
                plane = await stack.enter_async_context(upstream.UserspaceDialPlane(self.tun, result.address))
                rsd = upstream.RemoteServiceDiscoveryService(
                    (result.address, result.port), open_connection=plane.dial,
                    auxiliary_metadata=result.auxiliary_metadata)
                stack.push_async_callback(rsd.close)
                await rsd.connect()
            except BaseException:
                await stack.aclose()
                tunnel_service.USE_USERSPACE_TUNNEL = False
                self.tun = None
                raise
            self._exit_stack, self.rsd = stack, rsd
            upstream._active_tunnel = self
            upstream.USERSPACE_ACTIVE = True
            self._transport_watcher = asyncio.create_task(self._watch_transport_closed(result.client))
            return rsd

    return ExplicitUserspaceRsdTunnel(serial=lockdown.udid, autopair=False, remotepairing_fallback=False)


class NativeTouchSession:
    def __init__(self, capture, on_error):
        self.capture, self.on_error = capture, on_error
        self.stack = contextlib.AsyncExitStack()
        self.hid = None
        self.close_task = None

    async def __aenter__(self):
        from pymobiledevice3.lockdown import create_using_usbmux
        from pymobiledevice3.remote.core_device.hid_service import touch_session
        from .native_mux import NativeMuxRelay

        endpoint = self.capture.mux_endpoint
        identity = self.capture.pair_identity
        if not endpoint or not identity:
            raise RuntimeError("原生采集库未提供共享 USB 通道，不能同时启动多指映射。")
        from .native_mux import normalize_serial
        if normalize_serial(endpoint.get("udid")) != normalize_serial(self.capture.udid):
            raise RuntimeError("原生共享 USB 通道与所选 iPad 不匹配。")
        relay = NativeMuxRelay(endpoint)
        try:
            address = await relay.start()
            self.stack.push_async_callback(relay.close)
            pair = plistlib.loads(identity["pairRecord"])
            device = await asyncio.wait_for(create_using_usbmux(
                serial=self.capture.udid, autopair=False, connection_type="USB",
                usbmux_address=address, pair_record=pair), 10)
            self.stack.push_async_callback(device.close)
            if not device.paired:
                raise RuntimeError("共享 USB 通道未验证这台 iPad 的现有配对，不能开始真实映射。")
            if not await device.get_developer_mode_status():
                raise RuntimeError("iPad 开发者模式尚未开启。")
            rsd = await asyncio.wait_for(self.stack.enter_async_context(_explicit_tunnel(device)), 20)
            # Preserve the upstream media-auth gate; opening HID alone can
            # silently drop touch reports. Encoder coexistence needs hardware QA.
            self.hid = await asyncio.wait_for(self.stack.enter_async_context(touch_session(rsd)), 15)
            return self
        except BaseException:
            await self.__aexit__(None, None, None)
            raise

    async def send(self, contacts):
        if self.hid is None or self.close_task is not None:
            raise ConnectionError("原生 USB 多指会话已关闭。")
        await CoreDeviceBackend(self.hid).send(contacts)

    async def __aexit__(self, *_):
        if self.close_task is None:
            self.close_task = asyncio.create_task(self.stack.aclose())
        await asyncio.shield(self.close_task)
        self.hid = None
