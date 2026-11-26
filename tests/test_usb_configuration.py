import builtins
import json
import socket
import struct
import subprocess

import pytest

from controller_mapper.usb_configuration import (
    UsbConfiguration,
    evaluate_native_coexistence,
    parse_configuration_descriptor,
)

# Every descriptor in this file is a generated regression fixture, not a
# descriptor captured from the local iPad.


def endpoint(address, *, packet_size=64, attributes=0x02, interval=0):
    return struct.pack("<BBBBHB", 7, 5, address, attributes, packet_size, interval)


def interface(number, subclass, endpoints, *, alternate=0, class_code=0xFF):
    return struct.pack(
        "<BBBBBBBBB", 9, 4, number, alternate, len(endpoints), class_code,
        subclass, 0, 0,
    ) + b"".join(endpoints)


def configuration(value, interfaces, *, declared_interface_count=None, extra=b""):
    body = extra + b"".join(interfaces)
    interface_count = (
        len({item[2] for item in interfaces})
        if declared_interface_count is None
        else declared_interface_count
    )
    header = struct.pack(
        "<BBHBBBBB", 9, 2, 9 + len(body), interface_count, value, 0, 0x80, 50,
    )
    return header + body


def mux_interface(number=0, *, alternate=0, in_address=0x81, out_address=0x01):
    return interface(
        number, 0xFE,
        [endpoint(in_address), endpoint(out_address)],
        alternate=alternate,
    )


def video_interface(number=0, *, alternate=0, in_address=0x82, out_address=0x02):
    return interface(
        number, 0x2A,
        [endpoint(in_address, packet_size=512), endpoint(out_address, packet_size=512)],
        alternate=alternate,
    )


def test_synthetic_config_one_mux_and_config_five_video_mux_report_only_config_five():
    mux_only = parse_configuration_descriptor(configuration(1, [mux_interface()]))
    video_and_mux = parse_configuration_descriptor(configuration(
        5, [video_interface(0), mux_interface(1, in_address=0x83, out_address=0x03)],
    ))

    report = evaluate_native_coexistence([mux_only, video_and_mux], active_configuration=1)

    assert report["candidate_configuration_values"] == [5]
    assert report["coexistence_candidate_found"] is True
    assert report["ambiguous"] is False
    assert report["active_configuration_matches_candidate"] is False
    candidate = report["candidates"][0]
    assert candidate["configuration_value"] == 5
    assert candidate["active_configuration_matches"] is False
    assert candidate["video_interface"]["interface_number"] == 0
    assert candidate["video_interface"]["endpoints"]["bulk_in"] == [
        {"address": 0x82, "max_packet_size": 512}
    ]
    assert candidate["mux_interface"]["interface_number"] == 1
    assert candidate["mux_interface"]["endpoints"]["bulk_out"] == [
        {"address": 0x03, "max_packet_size": 64}
    ]
    json.dumps(report)


def test_video_and_mux_split_between_configurations_never_form_candidate():
    video = parse_configuration_descriptor(configuration(1, [video_interface()]))
    mux = parse_configuration_descriptor(configuration(5, [mux_interface()]))

    report = evaluate_native_coexistence([video, mux])

    assert report["candidate_configuration_values"] == []
    assert report["candidates"] == []
    assert report["coexistence_candidate_found"] is False
    assert report["ambiguous"] is False


def test_ptp_and_mux_do_not_form_a_quicktime_video_candidate():
    ptp = interface(0, 0x01, [
        endpoint(0x81), endpoint(0x01),
        endpoint(0x82, packet_size=16, attributes=0x03, interval=10),
    ], class_code=0x06)
    config_three = parse_configuration_descriptor(configuration(
        3, [ptp, mux_interface(1, in_address=0x83, out_address=0x03)],
    ))

    report = evaluate_native_coexistence([config_three], active_configuration=3)

    assert report["candidate_configuration_values"] == []
    assert report["coexistence_candidate_found"] is False
    assert report["active_configuration_matches_candidate"] is False


def test_config_four_fd_placeholder_alt_zero_may_have_no_endpoints_and_is_not_video():
    fd_alt_zero = interface(1, 0xFD, [], alternate=0)
    fd_alt_one = interface(
        1, 0xFD, [endpoint(0x82), endpoint(0x02)], alternate=1,
    )
    fd_alt_two = interface(
        1, 0xFD, [endpoint(0x82), endpoint(0x02)], alternate=2,
    )
    config_four = parse_configuration_descriptor(configuration(4, [
        mux_interface(0), fd_alt_zero, fd_alt_one, fd_alt_two,
    ]))

    report = evaluate_native_coexistence([config_four], active_configuration=3)

    assert [item.alternate_setting for item in config_four.interfaces if item.interface_number == 1] == [
        0, 1, 2,
    ]
    assert config_four.interfaces[1].endpoints == ()
    assert report["candidate_configuration_values"] == []
    assert report["coexistence_candidate_found"] is False


def test_multiple_candidate_configurations_are_reported_as_ambiguous():
    configs = [
        parse_configuration_descriptor(configuration(
            value,
            [video_interface(0), mux_interface(1, in_address=0x83, out_address=0x03)],
        ))
        for value in (7, 3)
    ]

    report = evaluate_native_coexistence(configs, active_configuration=3)

    assert report["candidate_configuration_values"] == [3, 7]
    assert [candidate["configuration_value"] for candidate in report["candidates"]] == [3, 7]
    assert [candidate["active_configuration_matches"] for candidate in report["candidates"]] == [
        True, False,
    ]
    assert report["ambiguous"] is True


def test_multiple_interface_pairs_in_one_configuration_are_also_ambiguous():
    parsed = parse_configuration_descriptor(configuration(5, [
        video_interface(0),
        video_interface(1, in_address=0x83, out_address=0x03),
        mux_interface(2, in_address=0x84, out_address=0x04),
    ]))

    report = evaluate_native_coexistence([parsed])

    assert report["candidate_configuration_values"] == [5]
    assert len(report["candidates"]) == 2
    assert report["ambiguous"] is True


@pytest.mark.parametrize("bad_data", [
    b"",
    configuration(1, [mux_interface()])[:-1],
    b"\x00\x02\x09\x00\x01\x01\x00\x80\x32",
    b"\x09\x03\x09\x00\x01\x01\x00\x80\x32",
])
def test_parser_rejects_truncated_or_invalid_configuration_header(bad_data):
    with pytest.raises(ValueError):
        parse_configuration_descriptor(bad_data)


def test_parser_rejects_descriptor_with_zero_length():
    raw = configuration(1, [mux_interface()])
    malformed = raw[:9] + b"\x00\x24" + raw[11:]
    with pytest.raises(ValueError, match="length"):
        parse_configuration_descriptor(malformed)


@pytest.mark.parametrize("malformed_descriptor", [
    bytes([8, 4, 0, 0, 2, 0xFF, 0xFE, 0]),
    bytes([10, 4, 0, 0, 2, 0xFF, 0xFE, 0, 0, 0]),
    bytes([6, 5, 0x81, 2, 64, 0]),
    bytes([8, 5, 0x81, 2, 64, 0, 0, 0]),
])
def test_parser_rejects_nonstandard_lengths_for_known_descriptors(malformed_descriptor):
    if malformed_descriptor[1] == 4:
        body = malformed_descriptor
    else:
        body = interface(0, 0xFE, [malformed_descriptor, endpoint(0x01)])
    raw = struct.pack("<BBHBBBBB", 9, 2, 9 + len(body), 1, 1, 0, 0x80, 50) + body

    with pytest.raises(ValueError, match="length"):
        parse_configuration_descriptor(raw)


def test_parser_accepts_nine_byte_audio_streaming_isochronous_endpoint_descriptor():
    audio_endpoint = struct.pack("<BBBBHBBB", 9, 5, 0x81, 0x01, 192, 4, 0, 0)
    raw = configuration(2, [interface(0, 0x02, [audio_endpoint], class_code=0x01)])

    parsed = parse_configuration_descriptor(raw)

    assert parsed.interfaces[0].endpoints[0].max_packet_size == 192


def test_parser_rejects_bad_total_length_and_interface_count():
    raw = configuration(1, [mux_interface()])
    bad_total = raw[:2] + struct.pack("<H", len(raw) - 1) + raw[4:]
    bad_count = raw[:4] + b"\x02" + raw[5:]

    with pytest.raises(ValueError, match="total length"):
        parse_configuration_descriptor(bad_total)
    with pytest.raises(ValueError, match="interface count"):
        parse_configuration_descriptor(bad_count)


def test_parser_rejects_duplicate_interface_alternate_setting():
    raw = configuration(1, [mux_interface(0), mux_interface(0)])
    with pytest.raises(ValueError, match="duplicate interface"):
        parse_configuration_descriptor(raw)


@pytest.mark.parametrize("address,packet_size,attributes", [
    (0x00, 64, 0x02),  # endpoint zero
    (0x11, 64, 0x02),  # reserved endpoint-address bit
    (0x81, 9, 0x02),  # illegal bulk packet size
    (0x81, 64, 0x12),  # reserved bulk attributes
    (0x81, 64, 0x00),  # control endpoint in an interface
    (0x81, 64, 0x02),  # reserved wMaxPacketSize bits, set separately below
])
def test_parser_rejects_illegal_endpoint_fields(address, packet_size, attributes):
    descriptor = endpoint(address, packet_size=packet_size, attributes=attributes)
    if address == 0x81 and packet_size == 64 and attributes == 0x02:
        descriptor = descriptor[:4] + struct.pack("<H", 0xE040) + descriptor[6:]
    raw = configuration(1, [interface(0, 0xFE, [descriptor, endpoint(0x01)])])
    with pytest.raises(ValueError, match="endpoint"):
        parse_configuration_descriptor(raw)


def test_parser_rejects_endpoint_count_mismatch_and_cross_interface_alias():
    too_few = bytearray(interface(0, 0xFE, [endpoint(0x81)]))
    too_few[4] = 2
    with pytest.raises(ValueError, match="endpoint count"):
        parse_configuration_descriptor(configuration(1, [bytes(too_few)]))

    alias = configuration(1, [
        video_interface(0, in_address=0x81, out_address=0x01),
        mux_interface(1, in_address=0x81, out_address=0x03),
    ])
    with pytest.raises(ValueError, match="shared by distinct interfaces"):
        parse_configuration_descriptor(alias)


def test_parser_skips_unknown_legal_descriptors_and_evaluator_marks_unknown_active_state():
    iad = struct.pack("<BBBBBBBB", 8, 0x0B, 0, 1, 0xFF, 0, 0, 0)
    parsed = parse_configuration_descriptor(configuration(
        5,
        [video_interface(0), mux_interface(1, in_address=0x83, out_address=0x03)],
        extra=iad,
    ))

    report = evaluate_native_coexistence([parsed])

    assert report["active_configuration"] is None
    assert report["active_configuration_matches_candidate"] is None
    assert report["candidates"][0]["active_configuration_matches"] is None
    assert len(report["limitations"]) == 3


def test_parser_and_evaluator_do_not_open_devices_or_start_external_operations(monkeypatch):
    raw = configuration(5, [
        video_interface(0), mux_interface(1, in_address=0x83, out_address=0x03),
    ])
    forbidden_imports = ("usb", "hid", "win32", "pymobiledevice3")
    original_import = builtins.__import__

    def fail(*_args, **_kwargs):
        raise AssertionError("pure descriptor functions must not perform external operations")

    def guarded_import(name, *args, **kwargs):
        if name.split(".", 1)[0] in forbidden_imports:
            fail()
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", guarded_import)
    monkeypatch.setattr(builtins, "open", fail)
    monkeypatch.setattr(socket, "socket", fail)
    monkeypatch.setattr(subprocess, "run", fail)

    parsed = parse_configuration_descriptor(raw)
    report = evaluate_native_coexistence([parsed], active_configuration=5)

    assert report["coexistence_candidate_found"] is True
    assert report["candidates"][0]["active_configuration_matches"] is True


def test_evaluator_rejects_invalid_configuration_arguments():
    parsed = parse_configuration_descriptor(configuration(1, [mux_interface()]))
    with pytest.raises(TypeError, match="sequence"):
        evaluate_native_coexistence(b"not a configuration sequence")
    with pytest.raises(TypeError, match="UsbConfiguration"):
        evaluate_native_coexistence([parsed, object()])
    with pytest.raises(ValueError, match="active_configuration"):
        evaluate_native_coexistence([parsed], active_configuration=True)
    unconfigured = evaluate_native_coexistence([parsed], active_configuration=0)
    assert unconfigured["active_configuration_matches_candidate"] is False
    with pytest.raises(ValueError, match="unique"):
        evaluate_native_coexistence([parsed, parsed])
