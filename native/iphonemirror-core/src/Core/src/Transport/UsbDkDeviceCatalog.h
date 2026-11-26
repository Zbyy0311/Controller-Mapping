#pragma once

#include <cstdint>
#include <span>
#include <string>
#include <vector>

namespace iPhoneMirror::transport {

struct UsbDkDeviceIdentity {
    std::uint8_t bus;
    std::uint8_t port;
    std::uint16_t vendor_id;
    std::uint16_t product_id;
    std::string serial;
};

[[nodiscard]] std::vector<UsbDkDeviceIdentity> enumerate_usbdk_identities();

[[nodiscard]] std::string find_usbdk_serial(
    std::span<const UsbDkDeviceIdentity> identities,
    std::uint8_t bus,
    std::uint8_t port,
    std::uint16_t vendor,
    std::uint16_t product);

} // namespace iPhoneMirror::transport
