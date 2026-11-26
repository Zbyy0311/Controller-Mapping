import struct

import pytest

from controller_mapper.usb_descriptor_probe import (
    WindowsHubReader, _GET_CONNECTION, _GET_DESCRIPTOR, _decode_usb_string, _serial,
)


def test_apple_serial_trailing_utf16_padding_is_allowed_but_not_embedded_content():
    payload = "0000811000123D090285401E\0\0".encode("utf-16-le")
    descriptor = bytes((len(payload) + 2, 3)) + payload
    assert _serial(_decode_usb_string(descriptor)) == _serial("00008110-00123D090285401E")
    payload = "00008110\0other-device".encode("utf-16-le")
    with pytest.raises(ValueError, match="padding"):
        _decode_usb_string(bytes((len(payload) + 2, 3)) + payload)


@pytest.mark.parametrize("descriptor", [b"", b"\x04\x03x", b"\x03\x03x", b"\x04\x02xx", b"\x02\x03"])
def test_string_descriptor_must_have_complete_even_length_and_correct_type(descriptor):
    with pytest.raises(ValueError):
        _serial(_decode_usb_string(descriptor))


def test_exact_serial_validation_does_not_accept_path_or_control_characters():
    for value in ("../device-id", "00008110\n", "", None):
        with pytest.raises(ValueError):
            _serial(value)


class _KernelFixture:
    def __init__(self):
        self.closed = []

    def CreateFileW(self, path, *_):
        assert path == "exact-parent-hub"
        return 42

    def CloseHandle(self, handle):
        self.closed.append(handle)


class _HubFixture(WindowsHubReader):
    serial = "00008110-0000000000000001"

    def __init__(self, *, other_serial=False, changed=False):
        self.k = _KernelFixture()
        self.requests = []
        self.connections = 0
        self.other_serial = other_serial
        self.changed = changed

    def exact_parent(self, serial):
        assert serial == self.serial
        return "USB\\VID_05AC&PID_12AB\\" + _serial(serial)

    def property(self, instance, fmtid, pid, expected_type):
        return "exact-hub-instance" if pid == 8 else 1

    def hub_path(self, parent):
        assert parent == "exact-hub-instance"
        return "exact-parent-hub"

    def ioctl(self, handle, code, request, size):
        assert handle == 42
        self.requests.append((code, request))
        if code == _GET_CONNECTION:
            self.connections += 1
            result = bytearray(35)
            result[4:22] = struct.pack("<BBHBBBBHHHBBBB", 18, 1, 0x200, 0, 0, 0, 64,
                                      0x05AC, 0x12AB, 0x1401, 1, 2, 3, 1)
            result[22] = 3 if self.changed and self.connections > 1 else 5
            struct.pack_into("<I", result, 31, 1)
            return bytes(result)
        assert code == _GET_DESCRIPTOR
        port, request_type, operation, value, language, count = struct.unpack("<IBBHHH", request)
        assert (port, request_type, operation) == (1, 0x80, 6)
        kind, index = value >> 8, value & 255
        assert kind in (2, 3)  # Never submit a configuration-changing request.
        if kind == 3:
            if index == 0:
                data = b"\x04\x03\x09\x04"
            else:
                text = "other-ipad-00000001" if self.other_serial else _serial(self.serial)
                encoded = (text + "\0\0").encode("utf-16-le")
                data = bytes((len(encoded) + 2, 3)) + encoded
        else:
            data = bytes.fromhex(
                "0902370002050080fa"
                "0904000002ff2a0100" "07058602000200" "07050502000200"
                "0904010002fffe0200" "07058402000200" "07050302000200")
        return bytes(12) + data[:count]


def test_exact_serial_probe_reads_only_hub_and_reports_same_configuration_candidate():
    fixture = _HubFixture()
    result = fixture.probe(fixture.serial)
    assert result["exactSerialVerified"] is True
    assert result["activeConfiguration"] == 5
    assert result["assessment"]["candidate_configuration_values"] == [5]
    assert result["configurationChanged"] is False
    assert result["captureStarted"] is False and result["touchesSent"] is False
    assert fixture.k.closed == [42]


def test_other_serial_at_same_port_is_rejected_before_configuration_reads():
    fixture = _HubFixture(other_serial=True)
    with pytest.raises(RuntimeError, match="serial"):
        fixture.probe(fixture.serial)
    assert not any(code == _GET_DESCRIPTOR and struct.unpack_from("<H", request, 6)[0] >> 8 == 2
                   for code, request in fixture.requests)
    assert fixture.k.closed == [42]


def test_configuration_change_during_inventory_is_not_reported_as_readiness():
    fixture = _HubFixture(changed=True)
    with pytest.raises(RuntimeError, match="changed"):
        fixture.probe(fixture.serial)
    assert fixture.k.closed == [42]


def test_hub_ioctl_refuses_non_read_operations_before_entering_windows_api():
    fixture = WindowsHubReader.__new__(WindowsHubReader)
    with pytest.raises(ValueError, match="descriptor reads"):
        fixture.ioctl(42, 0x220444, b"\x01\0\0\0", 4)
