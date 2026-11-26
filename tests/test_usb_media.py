import asyncio
import struct
from fractions import Fraction

import pytest

from controller_mapper.usb_media import (
    CoreDeviceMediaSession, HevcDecoder, _TimestampedQueue,
    length_prefixed_to_annex_b, usb_stream_options,
)


def access_unit(nals, frame_kind=0):
    body = b"".join(struct.pack(">I", len(nal)) + nal for nal in nals)
    return struct.pack(">I", len(body) + 1) + bytes([frame_kind]) + body


def test_usb_defaults_to_ltrp_off_without_forcing_resolution_adaptation_off(monkeypatch):
    monkeypatch.delenv("CM_USB_LTRP", raising=False)
    sharp = usb_stream_options("sharp")
    assert sharp["ltrp_enabled"] is False
    assert usb_stream_options("balanced")["ltrp_enabled"] is False
    assert sharp["motion_idr"] is False
    assert sharp["rctl_enabled"] is True
    assert "avc_features" not in sharp and "hevc_features" not in sharp
    with pytest.raises(ValueError):
        usb_stream_options("unknown")


def test_ltrp_override_changes_only_the_ltrp_flag_for_the_ab_test(monkeypatch):
    monkeypatch.setenv("CM_USB_LTRP", "0")
    disabled = usb_stream_options("sharp")
    assert disabled["ltrp_enabled"] is False
    assert disabled["motion_idr"] is False and disabled["rctl_enabled"] is True
    monkeypatch.setenv("CM_USB_LTRP", "1")
    assert usb_stream_options("balanced")["ltrp_enabled"] is True
    monkeypatch.setenv("CM_USB_LTRP", "auto")
    assert usb_stream_options("sharp")["ltrp_enabled"] is False
    monkeypatch.setenv("CM_USB_LTRP", "invalid")
    with pytest.raises(ValueError, match="CM_USB_LTRP"):
        usb_stream_options("sharp")


def test_timestamped_queue_preserves_encoded_order_and_carries_receive_time():
    queue = _TimestampedQueue(maxsize=2)
    queue.put_nowait(b"first")
    queue.put_nowait(b"second")
    assert queue.qsize() == 2
    with pytest.raises(asyncio.QueueFull):
        queue.put_nowait(b"third")
    first_time, first = queue.get_nowait()
    second_time, second = queue.get_nowait()
    assert (first, second) == (b"first", b"second")
    assert 0 < first_time <= second_time


def test_pipeline_snapshot_summarizes_queue_and_decode_stages():
    session = CoreDeviceMediaSession("fixture", lambda *args: None, lambda error: None)
    for index, value in enumerate((10.0, 11.0, 12.0)):
        session._record_pipeline(float(index), index, {
            "timings": {"annexb_ms": 1.0, "decode_ms": value, "rotate_ms": 0.0,
                        "reformat_ms": 5.0, "copy_ms": 2.0, "total_ms": 20.0},
            "scaled": index == 2,
        })
    snapshot = session.pipeline_snapshot()
    assert snapshot["decoded_frames"] == 3
    assert snapshot["decode_errors"] == 0
    assert snapshot["decode_ms"]["p50"] == 11.0
    assert snapshot["queue_ms"]["max"] == 2.0
    assert snapshot["queue_depth_last"] == 2
    assert snapshot["queue_depth_max"] == 2
    assert snapshot["scaled"] is True
    assert snapshot["decode_hz"] is not None


async def test_quality_switch_requires_a_new_media_session_and_hiding_video_preserves_quality():
    session = CoreDeviceMediaSession("fixture", lambda *args: None, lambda error: None)
    try:
        session.set_video(True, "balanced")
        session.stream_quality = "balanced"
        session.set_video(False)
        assert session.quality == "balanced"
        with pytest.raises(RuntimeError, match="停止映射和投屏"):
            session.set_video(True, "sharp")
        assert session.video_enabled is False
        assert session.quality == "balanced"
    finally:
        await session.__aexit__(None, None, None)


def test_length_prefixed_access_unit_converts_all_nals_and_reports_keyframe():
    first, second = b"\x26\x01first", b"\x02\x01second"
    key, annex_b = length_prefixed_to_annex_b(access_unit((first, second), frame_kind=0))
    assert key is True
    assert annex_b == b"\x00\x00\x00\x01" + first + b"\x00\x00\x00\x01" + second

    key, annex_b = length_prefixed_to_annex_b(access_unit((first,), frame_kind=1))
    assert key is False
    assert annex_b.endswith(first)


@pytest.mark.parametrize("message", [
    b"",
    b"\x00\x00\x00\x00",
    b"\x00\x00\x00\x01\x03",  # unsupported access-unit kind
    b"\x00\x00\x00\x02\x00",  # declared framing length does not match
    b"\x00\x00\x00\x03\x00\x00\x00",  # truncated NAL length
    b"\x00\x00\x00\x06\x00\x00\x00\x01\x00\x00",  # NAL shorter than HEVC header
    b"\x00\x00\x00\x07\x00\x00\x00\x03\x26\x01",  # NAL body truncated
    b"\x00\x00\x00\x01\x00",  # no NALs
])
def test_length_prefixed_access_unit_rejects_malformed_framing(message):
    with pytest.raises(ValueError):
        length_prefixed_to_annex_b(message)


def test_length_prefixed_access_unit_rejects_oversized_message():
    with pytest.raises(ValueError, match="bounds"):
        length_prefixed_to_annex_b(b"\x00" * (16 * 1024 * 1024 + 1))


def annex_b_packet_to_length_prefixed(packet):
    data = bytes(packet)
    start_codes = []
    offset = 0
    while offset < len(data) - 2:
        if data[offset:offset + 4] == b"\x00\x00\x00\x01":
            start_codes.append((offset, offset + 4))
            offset += 4
        elif data[offset:offset + 3] == b"\x00\x00\x01":
            start_codes.append((offset, offset + 3))
            offset += 3
        else:
            offset += 1

    nals = []
    for index, (_, body_start) in enumerate(start_codes):
        end = start_codes[index + 1][0] if index + 1 < len(start_codes) else len(data)
        nal = data[body_start:end]
        # Annex-B trailing_zero_8bits are outside the NAL unit.
        nal = nal.rstrip(b"\x00")
        if len(nal) >= 2:
            nals.append(nal)
    if not nals:
        raise ValueError("HEVC encoder returned no Annex-B NAL units")
    body = b"".join(struct.pack(">I", len(nal)) + nal for nal in nals)
    return struct.pack(">I", len(body) + 1) + b"\x00" + body


def encode_gray_hevc(av, y_value):
    try:
        encoder = av.CodecContext.create("libx265", "w")
        encoder.width = encoder.height = 64
        encoder.pix_fmt = "yuv420p"
        encoder.time_base = Fraction(1, 30)
        encoder.framerate = Fraction(30, 1)
        encoder.options = {
            "x265-params": "log-level=error:pools=none:frame-threads=1:bframes=0:repeat-headers=1:lossless=1:keyint=1"
        }
        encoder.open()
    except Exception as exc:
        pytest.skip(f"PyAV libx265 encoder is unavailable: {exc}")

    frame = av.VideoFrame(64, 64, "yuv420p")
    for plane, sample in zip(frame.planes, (y_value, 128, 128)):
        plane.update(bytes([sample]) * plane.buffer_size)
    packets = list(encoder.encode(frame)) + list(encoder.encode(None))
    if not packets:
        pytest.skip("PyAV libx265 did not produce a sample access unit")
    return annex_b_packet_to_length_prefixed(packets[0])


@pytest.mark.parametrize(("limited_y", "expected_full_range_y"), [(16, 0), (235, 255)])
def test_hevc_decode_produces_i420_and_converts_limited_to_full_range(limited_y, expected_full_range_y):
    av = pytest.importorskip("av")
    message = encode_gray_hevc(av, limited_y)
    metadata, payload = HevcDecoder().decode(message, reset=True, quality="sharp")

    assert metadata["fullRange"] is True
    assert metadata["width"] == metadata["height"] == 64
    assert metadata["strides"] == [64, 32, 32]
    assert metadata["planeSizes"] == [4096, 1024, 1024]
    assert sum(metadata["planeSizes"]) == len(payload)
    y_plane = payload[:metadata["planeSizes"][0]]
    assert min(y_plane) == max(y_plane) == expected_full_range_y


def test_hevc_display_bounds_trim_coding_padding_without_changing_plane_strides():
    av = pytest.importorskip("av")
    message = encode_gray_hevc(av, 16)
    metadata, payload = HevcDecoder().decode(message, reset=True, quality="sharp", display_size=(60, 62))
    assert (metadata["width"], metadata["height"]) == (62, 60)
    assert metadata["strides"] == [64, 32, 32]
    assert metadata["planeSizes"] == [4096, 1024, 1024]
    assert sum(metadata["planeSizes"]) == len(payload)
