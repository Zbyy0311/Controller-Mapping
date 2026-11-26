#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <Windows.h>

#include "Transport/UsbDkDeviceCatalog.h"

#include <cstddef>
#include <cstdint>
#include <limits>
#include <stdexcept>
#include <type_traits>
#include <utility>
#include <string_view>

namespace iPhoneMirror::transport {
namespace {

constexpr std::size_t kUsbDkMaxDeviceIdLength = 200;
constexpr std::uint16_t kAppleVendorId = 0x05ac;
constexpr ULONG kMaximumUsbDkDeviceCount = 4096;

struct UsbDkDeviceIdRaw {
    WCHAR DeviceID[kUsbDkMaxDeviceIdLength];
    WCHAR InstanceID[kUsbDkMaxDeviceIdLength];
};

struct UsbDeviceDescriptorRaw {
    std::uint8_t bLength;
    std::uint8_t bDescriptorType;
    std::uint16_t bcdUSB;
    std::uint8_t bDeviceClass;
    std::uint8_t bDeviceSubClass;
    std::uint8_t bDeviceProtocol;
    std::uint8_t bMaxPacketSize0;
    std::uint16_t idVendor;
    std::uint16_t idProduct;
    std::uint16_t bcdDevice;
    std::uint8_t iManufacturer;
    std::uint8_t iProduct;
    std::uint8_t iSerialNumber;
    std::uint8_t bNumConfigurations;
};

struct UsbDkDeviceInfoRaw {
    UsbDkDeviceIdRaw ID;
    ULONGLONG FilterID;
    ULONGLONG Port;
    ULONGLONG Speed;
    UsbDeviceDescriptorRaw DeviceDescriptor;
};

// ABI layout follows the official UsbDk v1.00-22 UsbDkData.h and
// UsbDkHelperAPI.h declarations: two WCHAR[200] IDs, three 64-bit topology
// values, and USB_DEVICE_DESCRIPTOR under the default Windows structure
// alignment. Keep these assertions here so an ABI drift fails compilation.
static_assert(sizeof(WCHAR) == 2);
static_assert(std::is_standard_layout_v<UsbDkDeviceIdRaw>);
static_assert(offsetof(UsbDkDeviceIdRaw, DeviceID) == 0);
static_assert(offsetof(UsbDkDeviceIdRaw, InstanceID) == 400);
static_assert(sizeof(UsbDkDeviceIdRaw) == 800);
static_assert(sizeof(UsbDeviceDescriptorRaw) == 18);
static_assert(offsetof(UsbDeviceDescriptorRaw, idVendor) == 8);
static_assert(offsetof(UsbDeviceDescriptorRaw, idProduct) == 10);
static_assert(offsetof(UsbDeviceDescriptorRaw, iSerialNumber) == 16);
static_assert(std::is_standard_layout_v<UsbDkDeviceInfoRaw>);
static_assert(offsetof(UsbDkDeviceInfoRaw, ID) == 0);
static_assert(offsetof(UsbDkDeviceInfoRaw, FilterID) == 800);
static_assert(offsetof(UsbDkDeviceInfoRaw, Port) == 808);
static_assert(offsetof(UsbDkDeviceInfoRaw, Speed) == 816);
static_assert(offsetof(UsbDkDeviceInfoRaw, DeviceDescriptor) == 824);
static_assert(sizeof(UsbDkDeviceInfoRaw) == 848);

using UsbDkGetDevicesList = BOOL(__cdecl*)(UsbDkDeviceInfoRaw**, PULONG);
using UsbDkReleaseDevicesList = void(__cdecl*)(UsbDkDeviceInfoRaw*);

class ModuleReference final {
public:
    explicit ModuleReference(HMODULE module) noexcept : module_(module) {}
    ModuleReference(const ModuleReference&) = delete;
    ModuleReference& operator=(const ModuleReference&) = delete;

    ~ModuleReference() {
        if (module_ != nullptr) FreeLibrary(module_);
    }

    [[nodiscard]] HMODULE get() const noexcept { return module_; }

private:
    HMODULE module_{};
};

class DeviceListReference final {
public:
    DeviceListReference(UsbDkDeviceInfoRaw* devices,
        UsbDkReleaseDevicesList release) noexcept
        : devices_(devices), release_(release) {}
    DeviceListReference(const DeviceListReference&) = delete;
    DeviceListReference& operator=(const DeviceListReference&) = delete;

    ~DeviceListReference() {
        if (devices_ != nullptr) release_(devices_);
    }

private:
    UsbDkDeviceInfoRaw* devices_{};
    UsbDkReleaseDevicesList release_{};
};

[[nodiscard]] std::string read_ascii_serial(
    const WCHAR (&instance_id)[kUsbDkMaxDeviceIdLength]) {
    std::size_t length{};
    while (length < kUsbDkMaxDeviceIdLength && instance_id[length] != L'\0')
        ++length;

    if (length == kUsbDkMaxDeviceIdLength || length == 0)
        throw std::runtime_error("UsbDk device list contains an invalid serial field");

    std::string serial;
    serial.reserve(length);
    for (std::size_t index{}; index < length; ++index) {
        const auto code_unit = static_cast<unsigned long>(instance_id[index]);
        if (code_unit > 0x7f || code_unit < 0x20 || code_unit == 0x7f)
            throw std::runtime_error("UsbDk device list contains an invalid serial field");
        serial.push_back(static_cast<char>(code_unit));
    }
    return serial;
}

void validate_lookup_serial(std::string_view serial) {
    // A 200-WCHAR UsbDk field must contain its terminator within the array,
    // leaving at most 199 serial characters. Embedded NUL also signals a
    // truncated or malformed value at this interface boundary.
    if (serial.size() >= kUsbDkMaxDeviceIdLength)
        throw std::runtime_error("UsbDk identity contains an overlong serial field");
    for (const unsigned char character : serial) {
        if (character > 0x7f || character < 0x20 || character == 0x7f)
            throw std::runtime_error("UsbDk identity contains an invalid serial field");
    }
}

} // namespace

std::vector<UsbDkDeviceIdentity> enumerate_usbdk_identities() {
    HMODULE loaded_module{};
    if (!GetModuleHandleExW(0, L"UsbDkHelper.dll", &loaded_module) ||
        loaded_module == nullptr) {
        throw std::runtime_error("UsbDkHelper.dll is not loaded");
    }
    const ModuleReference module_reference(loaded_module);

    const auto get_devices = reinterpret_cast<UsbDkGetDevicesList>(
        GetProcAddress(module_reference.get(), "UsbDk_GetDevicesList"));
    const auto release_devices = reinterpret_cast<UsbDkReleaseDevicesList>(
        GetProcAddress(module_reference.get(), "UsbDk_ReleaseDevicesList"));
    if (get_devices == nullptr || release_devices == nullptr)
        throw std::runtime_error("UsbDkHelper.dll is missing a required device-list API");

    UsbDkDeviceInfoRaw* raw_devices{};
    ULONG device_count{};
    const BOOL listed = get_devices(&raw_devices, &device_count);
    const DeviceListReference device_list_reference(raw_devices, release_devices);
    if (!listed)
        throw std::runtime_error("UsbDk device-list API failed");
    if (device_count > kMaximumUsbDkDeviceCount)
        throw std::runtime_error("UsbDk device-list API returned too many devices");
    if (device_count != 0 && raw_devices == nullptr)
        throw std::runtime_error("UsbDk device-list API returned an invalid snapshot");

    std::vector<UsbDkDeviceIdentity> identities;
    identities.reserve(device_count);
    for (ULONG index{}; index < device_count; ++index) {
        const auto& device = raw_devices[index];
        if (device.DeviceDescriptor.idVendor != kAppleVendorId) continue;
        if (device.FilterID > std::numeric_limits<std::uint8_t>::max() ||
            device.Port > std::numeric_limits<std::uint8_t>::max()) {
            throw std::runtime_error("UsbDk device-list topology value exceeds libusb range");
        }

        std::string serial;
        if (device.DeviceDescriptor.iSerialNumber != 0)
            serial = read_ascii_serial(device.ID.InstanceID);

        identities.push_back({
            static_cast<std::uint8_t>(device.FilterID),
            static_cast<std::uint8_t>(device.Port),
            device.DeviceDescriptor.idVendor,
            device.DeviceDescriptor.idProduct,
            std::move(serial),
        });
    }
    return identities;
}

std::string find_usbdk_serial(std::span<const UsbDkDeviceIdentity> identities,
    std::uint8_t bus, std::uint8_t port, std::uint16_t vendor,
    std::uint16_t product) {
    const UsbDkDeviceIdentity* match{};
    for (const auto& identity : identities) {
        if (identity.bus != bus || identity.port != port ||
            identity.vendor_id != vendor || identity.product_id != product) {
            continue;
        }
        if (match != nullptr)
            throw std::runtime_error("multiple UsbDk devices match the requested identity");
        match = &identity;
    }
    if (match == nullptr) return {};
    validate_lookup_serial(match->serial);
    return match->serial;
}

} // namespace iPhoneMirror::transport
