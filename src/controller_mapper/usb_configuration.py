"""Strict, offline parsing of USB configuration descriptor byte strings."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence


@dataclass(frozen=True, slots=True)
class UsbEndpoint:
    """One endpoint descriptor, including its USB address and packet size."""

    address: int
    attributes: int
    max_packet_size: int
    interval: int

    @property
    def transfer_type(self) -> int:
        return self.attributes & 0x03

    @property
    def direction(self) -> str:
        return "in" if self.address & 0x80 else "out"


@dataclass(frozen=True, slots=True)
class UsbInterface:
    """An interface alternate setting and the endpoints declared by it."""

    interface_number: int
    alternate_setting: int
    class_code: int
    subclass_code: int
    protocol_code: int
    endpoints: tuple[UsbEndpoint, ...]


@dataclass(frozen=True, slots=True)
class UsbConfiguration:
    """A parsed USB configuration descriptor set."""

    configuration_value: int
    interfaces: tuple[UsbInterface, ...]


def _fail(message: str) -> ValueError:
    return ValueError(f"Invalid USB configuration descriptor: {message}")


def _parse_endpoint(
    descriptor: bytes,
    interface_class_code: int,
    interface_subclass_code: int,
) -> UsbEndpoint:
    if len(descriptor) not in (7, 9):
        raise _fail("endpoint descriptor length must be 7 bytes, or 9 for audio streaming")

    address = descriptor[2]
    if address & 0x70 or (address & 0x0F) == 0:
        raise _fail("endpoint address has reserved bits set or uses endpoint zero")

    attributes = descriptor[3]
    transfer_type = attributes & 0x03
    if len(descriptor) == 9 and (
        interface_class_code != 0x01
        or interface_subclass_code != 0x02
        or transfer_type != 1
    ):
        raise _fail("9-byte endpoint descriptor is only valid for audio streaming isochronous endpoints")
    if len(descriptor) == 9:
        refresh = descriptor[7]
        synchronization_address = descriptor[8]
        if refresh > 9:
            raise _fail("illegal audio endpoint refresh value")
        if synchronization_address and (
            synchronization_address & 0x70 or (synchronization_address & 0x0F) == 0
        ):
            raise _fail("invalid audio endpoint synchronization address")
    raw_packet_size = int.from_bytes(descriptor[4:6], "little")
    packet_size = raw_packet_size & 0x07FF
    additional_transactions = (raw_packet_size >> 11) & 0x03
    if raw_packet_size & 0xE000:
        raise _fail("endpoint maximum packet size has reserved bits set")

    if transfer_type == 0:
        # Endpoint zero is the only control endpoint and is never described
        # by an interface endpoint descriptor.
        raise _fail("control endpoint appears in an interface descriptor")
    if transfer_type == 1:  # isochronous
        if packet_size == 0 or packet_size > 1024 or additional_transactions == 3:
            raise _fail("illegal isochronous endpoint maximum packet size")
        if ((attributes >> 4) & 0x03) == 3:
            raise _fail("reserved isochronous endpoint usage type")
        if not 1 <= descriptor[6] <= 16:
            raise _fail("illegal isochronous endpoint interval")
    elif transfer_type == 2:  # bulk
        if attributes & 0xFC:
            raise _fail("bulk endpoint has reserved attribute bits set")
        if packet_size not in (8, 16, 32, 64, 512, 1024) or additional_transactions:
            raise _fail("illegal bulk endpoint maximum packet size")
    else:  # interrupt
        if attributes & 0xFC:
            raise _fail("interrupt endpoint has reserved attribute bits set")
        if packet_size == 0 or packet_size > 1024 or additional_transactions == 3:
            raise _fail("illegal interrupt endpoint maximum packet size")
        if descriptor[6] == 0:
            raise _fail("illegal interrupt endpoint interval")

    return UsbEndpoint(
        address=address,
        attributes=attributes,
        max_packet_size=packet_size,
        interval=descriptor[6],
    )


def parse_configuration_descriptor(data: bytes) -> UsbConfiguration:
    """Parse exactly one complete USB configuration descriptor set.

    The parser only examines the supplied bytes. It does not enumerate devices,
    query Windows, or perform USB I/O.
    """
    if not isinstance(data, bytes):
        raise TypeError("data must be bytes")
    if len(data) < 9:
        raise _fail("configuration descriptor is truncated")

    first_length = data[0]
    if first_length != 9 or first_length > len(data) or data[1] != 0x02:
        raise _fail("invalid configuration descriptor header")

    total_length = int.from_bytes(data[2:4], "little")
    if total_length != len(data) or total_length < first_length:
        raise _fail("total length does not match the supplied descriptor set")

    declared_interface_count = data[4]
    configuration_value = data[5]
    attributes = data[7]
    if configuration_value == 0:
        raise _fail("configuration value must be nonzero")
    if declared_interface_count == 0:
        raise _fail("configuration declares no interfaces")
    if not attributes & 0x80 or attributes & 0x1F:
        raise _fail("configuration attributes have invalid reserved bits")

    parsed_interfaces: list[UsbInterface] = []
    seen_interface_settings: set[tuple[int, int]] = set()
    declared_endpoint_count: int | None = None
    current_interface: tuple[int, int, int, int, int] | None = None
    current_endpoints: list[UsbEndpoint] = []
    current_endpoint_addresses: set[int] = set()

    def finish_interface() -> None:
        if current_interface is None:
            return
        if declared_endpoint_count != len(current_endpoints):
            raise _fail("interface endpoint count does not match its descriptors")
        number, alternate, class_code, subclass_code, protocol_code = current_interface
        parsed_interfaces.append(
            UsbInterface(
                interface_number=number,
                alternate_setting=alternate,
                class_code=class_code,
                subclass_code=subclass_code,
                protocol_code=protocol_code,
                endpoints=tuple(current_endpoints),
            )
        )

    offset = first_length
    while offset < total_length:
        if offset + 2 > total_length:
            raise _fail("truncated descriptor header")
        descriptor_length = data[offset]
        descriptor_type = data[offset + 1]
        if descriptor_length < 2:
            raise _fail("descriptor length is smaller than its header")
        if descriptor_type == 0:
            raise _fail("descriptor type zero is reserved")
        end = offset + descriptor_length
        if end > total_length:
            raise _fail("descriptor extends beyond total length")
        descriptor = data[offset:end]

        if descriptor_type == 0x02:
            raise _fail("unexpected second configuration descriptor")
        if descriptor_type == 0x04:  # interface
            if descriptor_length != 9:
                raise _fail("interface descriptor length must be 9 bytes")
            finish_interface()
            number, alternate = descriptor[2], descriptor[3]
            if number >= declared_interface_count:
                raise _fail("interface number is outside the declared interface count")
            key = (number, alternate)
            if key in seen_interface_settings:
                raise _fail("duplicate interface number and alternate setting")
            seen_interface_settings.add(key)
            declared_endpoint_count = descriptor[4]
            current_interface = (number, alternate, descriptor[5], descriptor[6], descriptor[7])
            current_endpoints = []
            current_endpoint_addresses = set()
        elif descriptor_type == 0x05:  # endpoint
            if current_interface is None:
                raise _fail("endpoint descriptor appears before an interface")
            assert current_interface is not None
            endpoint = _parse_endpoint(descriptor, current_interface[2], current_interface[3])
            if endpoint.address in current_endpoint_addresses:
                raise _fail("duplicate endpoint address in one alternate setting")
            current_endpoint_addresses.add(endpoint.address)
            current_endpoints.append(endpoint)
        elif descriptor_type == 0x0B and descriptor_length != 8:  # IAD
            raise _fail("interface association descriptor length must be 8 bytes")
        elif descriptor_type == 0x30 and descriptor_length != 6:  # SS endpoint companion
            raise _fail("SuperSpeed endpoint companion descriptor length must be 6 bytes")
        elif descriptor_type == 0x31 and descriptor_length != 8:  # SSP isoch companion
            raise _fail("SuperSpeed isochronous companion descriptor length must be 8 bytes")
        # Other legal descriptor types (including class-specific descriptors)
        # do not affect interface or endpoint accounting.
        offset = end

    finish_interface()

    interface_numbers = {interface.interface_number for interface in parsed_interfaces}
    if len(interface_numbers) != declared_interface_count:
        raise _fail("unique interface count does not match bNumInterfaces")
    if interface_numbers != set(range(declared_interface_count)):
        raise _fail("interface numbers are not a contiguous zero-based range")
    for number in interface_numbers:
        if (number, 0) not in seen_interface_settings:
            raise _fail("interface is missing alternate setting zero")

    # An endpoint address may be reused by alternate settings of one interface,
    # but never by two distinct interfaces in the same configuration.
    endpoint_owners: dict[int, int] = {}
    for interface in parsed_interfaces:
        for endpoint in interface.endpoints:
            owner = endpoint_owners.setdefault(endpoint.address, interface.interface_number)
            if owner != interface.interface_number:
                raise _fail("endpoint address is shared by distinct interfaces")

    parsed_interfaces.sort(key=lambda item: (item.interface_number, item.alternate_setting))
    return UsbConfiguration(configuration_value, tuple(parsed_interfaces))


def _bulk_endpoints(interface: UsbInterface) -> tuple[list[UsbEndpoint], list[UsbEndpoint]]:
    bulk = [endpoint for endpoint in interface.endpoints if endpoint.transfer_type == 2]
    return (
        [endpoint for endpoint in bulk if endpoint.direction == "in"],
        [endpoint for endpoint in bulk if endpoint.direction == "out"],
    )


def _interface_report(
    interface: UsbInterface,
    bulk_in: list[UsbEndpoint],
    bulk_out: list[UsbEndpoint],
) -> dict:
    return {
        "interface_number": interface.interface_number,
        "alternate_setting": interface.alternate_setting,
        "class_code": interface.class_code,
        "subclass_code": interface.subclass_code,
        "endpoints": {
            "bulk_in": [
                {"address": endpoint.address, "max_packet_size": endpoint.max_packet_size}
                for endpoint in bulk_in
            ],
            "bulk_out": [
                {"address": endpoint.address, "max_packet_size": endpoint.max_packet_size}
                for endpoint in bulk_out
            ],
        },
    }


def evaluate_native_coexistence(
    configurations: Sequence[UsbConfiguration],
    active_configuration: int | None = None,
) -> dict:
    """Report same-configuration QuickTime-video/mux bulk endpoint candidates.

    A candidate is descriptor evidence only. No configuration is selected or
    changed, and no stream, frame, or HID behavior is inferred.
    """
    if active_configuration is not None and (
        isinstance(active_configuration, bool)
        or not isinstance(active_configuration, int)
        or not 0 <= active_configuration <= 255
    ):
        raise ValueError("active_configuration must be None or an integer from 0 to 255")
    if isinstance(configurations, (bytes, bytearray, str)) or not isinstance(configurations, Sequence):
        raise TypeError("configurations must be a sequence of UsbConfiguration values")

    config_values: set[int] = set()
    for configuration in configurations:
        if not isinstance(configuration, UsbConfiguration):
            raise TypeError("configurations must contain only UsbConfiguration values")
        value = configuration.configuration_value
        if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 255:
            raise ValueError("configuration values must be integers from 1 to 255")
        if value in config_values:
            raise ValueError("configuration values must be unique")
        config_values.add(value)

    candidates: list[dict] = []
    for configuration in sorted(configurations, key=lambda item: item.configuration_value):
        eligible: list[tuple[UsbInterface, list[UsbEndpoint], list[UsbEndpoint]]] = []
        for interface in configuration.interfaces:
            if interface.class_code != 0xFF or interface.subclass_code not in (0x2A, 0xFE):
                continue
            bulk_in, bulk_out = _bulk_endpoints(interface)
            if bulk_in and bulk_out:
                eligible.append((interface, bulk_in, bulk_out))

        videos = [item for item in eligible if item[0].subclass_code == 0x2A]
        muxes = [item for item in eligible if item[0].subclass_code == 0xFE]
        for video, mux in ((video, mux) for video in videos for mux in muxes):
            video_interface, video_in, video_out = video
            mux_interface, mux_in, mux_out = mux
            if video_interface.interface_number == mux_interface.interface_number:
                continue
            video_addresses = {endpoint.address for endpoint in video_interface.endpoints}
            mux_addresses = {endpoint.address for endpoint in mux_interface.endpoints}
            if video_addresses & mux_addresses:
                continue
            candidates.append({
                "configuration_value": configuration.configuration_value,
                "video_interface": _interface_report(video_interface, video_in, video_out),
                "mux_interface": _interface_report(mux_interface, mux_in, mux_out),
                "active_configuration_matches": (
                    None if active_configuration is None
                    else active_configuration == configuration.configuration_value
                ),
            })

    candidates.sort(key=lambda item: (
        item["configuration_value"],
        item["video_interface"]["interface_number"],
        item["video_interface"]["alternate_setting"],
        item["mux_interface"]["interface_number"],
        item["mux_interface"]["alternate_setting"],
    ))
    candidate_values = sorted({item["configuration_value"] for item in candidates})
    return {
        "active_configuration": active_configuration,
        "active_configuration_matches_candidate": (
            None if active_configuration is None else active_configuration in candidate_values
        ),
        "candidate_configuration_values": candidate_values,
        "candidates": candidates,
        "coexistence_candidate_found": bool(candidates),
        "ambiguous": len(candidates) > 1,
        "limitations": [
            "A candidate reflects descriptor structure only; it does not prove that video frames were received.",
            "A candidate does not prove physical-device behavior or successful HID operation.",
            "This evaluator does not select or change a USB configuration.",
        ],
    }
