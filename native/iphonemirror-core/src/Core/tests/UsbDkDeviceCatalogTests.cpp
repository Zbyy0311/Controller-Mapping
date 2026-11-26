#include "Transport/UsbDkDeviceCatalog.h"

#include <array>
#include <exception>
#include <iostream>
#include <span>
#include <string>
#include <utility>

namespace {

int failures{};

void check(bool condition, const char* description) {
    if (condition) return;
    ++failures;
    std::cerr << "FAIL: " << description << '\n';
}

template <typename Function>
bool throws(Function&& function) {
    try {
        function();
    } catch (const std::exception&) {
        return true;
    }
    return false;
}

void test_exact_identity_matching() {
    using iPhoneMirror::transport::UsbDkDeviceIdentity;
    using iPhoneMirror::transport::find_usbdk_serial;

    constexpr std::uint8_t target_bus = 4;
    constexpr std::uint8_t target_port = 7;
    constexpr std::uint16_t target_vendor = 0x05ac;
    constexpr std::uint16_t target_product = 0x12a8;
    const std::array identities{
        UsbDkDeviceIdentity{target_bus, target_port, target_vendor,
            target_product, "fixture-serial"},
        UsbDkDeviceIdentity{target_bus, static_cast<std::uint8_t>(target_port + 1),
            target_vendor, target_product, "different-port"},
        UsbDkDeviceIdentity{target_bus, target_port,
            static_cast<std::uint16_t>(target_vendor + 1), target_product,
            "different-vendor"},
        UsbDkDeviceIdentity{target_bus, target_port, target_vendor,
            static_cast<std::uint16_t>(target_product + 1), "different-product"},
        UsbDkDeviceIdentity{static_cast<std::uint8_t>(target_bus + 1), target_port,
            target_vendor, target_product, "different-bus"},
    };

    check(find_usbdk_serial(identities, target_bus, target_port,
            target_vendor, target_product) == "fixture-serial",
        "the full bus, port, vendor, and product tuple selects its serial");
    check(find_usbdk_serial(identities, target_bus,
            static_cast<std::uint8_t>(target_port + 2), target_vendor,
            target_product).empty(),
        "the exact port is required to select the target device");
    check(find_usbdk_serial(identities, target_bus, target_port,
            static_cast<std::uint16_t>(target_vendor + 2), target_product).empty(),
        "a different vendor is not treated as the target device");
    check(find_usbdk_serial(identities, target_bus, target_port,
            target_vendor, static_cast<std::uint16_t>(target_product + 2)).empty(),
        "a different product is not treated as the target device");
    check(find_usbdk_serial(identities,
            static_cast<std::uint8_t>(target_bus + 2), target_port,
            target_vendor, target_product).empty(),
        "the exact bus is required to select the target device");
    check(find_usbdk_serial(std::span<const UsbDkDeviceIdentity>{}, target_bus,
            target_port, target_vendor, target_product).empty(),
        "an empty snapshot returns an empty serial");
}

void test_duplicate_identity_fails_closed() {
    using iPhoneMirror::transport::UsbDkDeviceIdentity;
    using iPhoneMirror::transport::find_usbdk_serial;

    const std::array duplicates{
        UsbDkDeviceIdentity{2, 9, 0x05ac, 0x12a8, "first"},
        UsbDkDeviceIdentity{2, 9, 0x05ac, 0x12a8, "second"},
    };
    check(throws([&] {
            (void)find_usbdk_serial(duplicates, 2, 9, 0x05ac, 0x12a8);
        }),
        "duplicate exact identities throw instead of choosing one serial");
}

void test_malformed_lookup_serial_fails_closed() {
    using iPhoneMirror::transport::UsbDkDeviceIdentity;
    using iPhoneMirror::transport::find_usbdk_serial;

    const auto rejected = [](std::string serial) {
        const std::array identity_set{
            UsbDkDeviceIdentity{3, 5, 0x05ac, 0x12a8, std::move(serial)},
        };
        return throws([&] {
            (void)find_usbdk_serial(identity_set, 3, 5, 0x05ac, 0x12a8);
        });
    };

    check(rejected(std::string("bad\x01serial", 10)),
        "control characters are rejected for a matching serial");
    check(rejected(std::string("bad\0serial", 10)),
        "an embedded NUL is rejected as a truncated serial");
    check(rejected(std::string(200, 'x')),
        "a serial too long to terminate in the 200-WCHAR field is rejected");
    check(rejected(std::string(1, static_cast<char>(0x80))),
        "non-ASCII serial bytes are rejected");
}

} // namespace

int main() {
    test_exact_identity_matching();
    test_duplicate_identity_fails_closed();
    test_malformed_lookup_serial_fails_closed();
    if (failures != 0) {
        std::cerr << failures << " test(s) failed\n";
        return 1;
    }
    std::cout << "UsbDk device catalog fixture tests passed\n";
    return 0;
}
