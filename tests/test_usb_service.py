import pytest

from controller_mapper.service import Service


class FakeBroker:
    def __init__(self):
        self.started = []
        self.stop_calls = 0
        self.status_calls = 0
        self.close_calls = 0

    def start_video(self, udid, quality):
        result = {"port": 3210, "token": "fixture-token", "status": {"running": True}}
        self.started.append((udid, quality))
        return result

    def stop_video(self):
        self.stop_calls += 1
        return {"running": False}

    def get_status(self):
        self.status_calls += 1
        return {"running": bool(self.started and not self.stop_calls)}

    def close(self):
        self.close_calls += 1

    def touch_backend(self, udid):
        return ("shared-usb-touch", udid)


def rpc(method, params=None, request_id=1):
    return {"id": request_id, "method": method, "params": params or {}}


def test_usb_broker_creation_is_lazy_and_usb_mirror_rpcs_delegate_and_close():
    created = []

    def factory():
        broker = FakeBroker()
        created.append(broker)
        return broker

    service = Service(usb_broker_factory=factory)
    assert created == []
    assert service.handle(rpc("ping"))["result"]["version"]
    assert created == []

    started = service.handle(rpc("usb_mirror_start", {"udid": " ipad-A ", "quality": "balanced"}))
    assert started["result"]["port"] == 3210
    assert created[0].started == [("ipad-A", "balanced")]
    assert service.handle(rpc("usb_mirror_status"))["result"] == {"running": True}
    assert created[0].status_calls == 1
    assert service.handle(rpc("usb_mirror_stop"))["result"] == {"running": False}
    assert created[0].stop_calls == 1

    service.close()
    assert created[0].close_calls == 1


def test_default_live_backend_is_lazy_shared_usb_broker_and_old_injection_is_preserved():
    created = []
    service = Service(usb_broker_factory=lambda: created.append(FakeBroker()) or created[-1])
    assert created == []
    assert service._live_backend_factory("ipad-A") == ("shared-usb-touch", "ipad-A")
    assert len(created) == 1
    service.close()
    assert created[0].close_calls == 1

    injected = object()
    old_factory = lambda _udid: injected
    legacy_service = Service(live_backend_factory=old_factory, usb_broker_factory=lambda: pytest.fail("legacy injection must remain independent"))
    assert legacy_service._live_backend_factory("ipad-A") is injected
    legacy_service.close()


def test_usb_mirror_rpc_rejects_invalid_device_and_quality_without_creating_broker():
    created = []
    service = Service(usb_broker_factory=lambda: created.append(FakeBroker()) or created[-1])

    missing_udid = service.handle(rpc("usb_mirror_start", {}))
    bad_udid = service.handle(rpc("usb_mirror_start", {"udid": "  "}))
    bad_quality = service.handle(rpc("usb_mirror_start", {"udid": "ipad-A", "quality": "lossless"}))

    assert missing_udid["error"]["code"] == "invalid_params"
    assert bad_udid["error"]["code"] == "invalid_params"
    assert bad_quality["error"]["code"] == "invalid_params"
    assert created == []


def test_capture_uses_existing_usb_frame_without_opening_another_tunnel():
    from io import BytesIO
    from PIL import Image
    output = BytesIO()
    Image.new("RGB", (4, 4), "green").save(output, format="PNG")
    broker = FakeBroker()
    broker.udid = "ipad-A"
    calls = []
    broker.capture_frame = lambda udid: calls.append(udid) or output.getvalue()
    service = Service(usb_broker_factory=lambda: broker)
    service._usb()
    response = service.handle(rpc("capture", {"udid": "ipad-A"}))
    assert response["result"]["width"] == 4
    assert calls == ["ipad-A"]
    response = service.handle(rpc("capture", {"udid": "ipad-B"}))
    assert response["error"]["code"] == "capture_failed"
    assert calls == ["ipad-A"]
    service.close()
