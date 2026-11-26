// Compile the actual transport against an isolated fake libusb backend. No
// libusb-1 DLL is linked into this executable and no device API is invoked.
#include "Transport/QtUsbTransport.h"
#include "Transport/UsbDkDeviceCatalog.h"

#include <algorithm>
#include <array>
#include <cstdarg>
#include <cstring>
#include <iostream>
#include <stdexcept>
#include <string>
#include <vector>

namespace {
using namespace iPhoneMirror::transport;
constexpr char Target[] = "0000811000123D090285401E";
int failures{};
struct FakeState {
    int opens{}, closes{}, cached_queries{}, live_queries{}, serial_queries{};
    int activate{}, restore{}, claims{}, releases{};
    bool quicktime{}, missing_next_list{}, omit_catalog{}, wrong_serial{};
    int config_response_size{1};
    unsigned char active_configuration{5};
    std::vector<std::string> events;
} fake;
int device_token, context_token, handle_token;
libusb_device* dev() { return reinterpret_cast<libusb_device*>(&device_token); }
libusb_device_handle* handle() { return reinterpret_cast<libusb_device_handle*>(&handle_token); }

void check(bool condition, const char* label) {
    if (!condition) { std::cerr << "FAIL: " << label << '\n'; ++failures; }
}
template <typename Callback> void rejects(Callback callback, const char* label) {
    try { callback(); check(false, label); }
    catch (const std::exception&) {}
}
AppleUsbIdentity identity() {
    return {.serial = "00008110-00123D090285401E", .topology_id = "6:2",
            .original_product_id = 0x12ab, .expected_quicktime_configuration = 5};
}
} // namespace

// Only the catalogue boundary is faked. Its actual parser and exact-match
// policy have a separate native test target.
namespace iPhoneMirror::transport {
std::vector<UsbDkDeviceIdentity> enumerate_usbdk_identities() {
    if (fake.omit_catalog) return {};
    return {{6, 2, 0x05ac, 0x12ab, Target}};
}
std::string find_usbdk_serial(std::span<const UsbDkDeviceIdentity> rows,
    std::uint8_t bus, std::uint8_t port, std::uint16_t vendor, std::uint16_t product) {
    for (const auto& row : rows)
        if (row.bus == bus && row.port == port && row.vendor_id == vendor && row.product_id == product)
            return row.serial;
    return {};
}
} // namespace iPhoneMirror::transport

extern "C" {
int LIBUSB_CALL libusb_init(libusb_context** context) {
    *context = reinterpret_cast<libusb_context*>(&context_token); return 0;
}
void LIBUSB_CALL libusb_exit(libusb_context*) {}
int LIBUSB_CALL libusb_set_option(libusb_context*, libusb_option, ...) { return 0; }
ssize_t LIBUSB_CALL libusb_get_device_list(libusb_context*, libusb_device*** list) {
    static libusb_device* devices[] = {dev(), nullptr};
    static libusb_device* missing[] = {nullptr};
    if (fake.missing_next_list) { fake.missing_next_list = false; *list = missing; return 0; }
    *list = devices; return 1;
}
void LIBUSB_CALL libusb_free_device_list(libusb_device**, int) {}
int LIBUSB_CALL libusb_get_device_descriptor(libusb_device*, libusb_device_descriptor* out) {
    *out = {}; out->idVendor = 0x05ac; out->idProduct = 0x12ab;
    out->iSerialNumber = 1; out->bNumConfigurations = fake.quicktime ? 5 : 4; return 0;
}
std::uint8_t LIBUSB_CALL libusb_get_bus_number(libusb_device*) { return 6; }
std::uint8_t LIBUSB_CALL libusb_get_device_address(libusb_device*) { return 3; }
std::uint8_t LIBUSB_CALL libusb_get_port_number(libusb_device*) { return 2; }
int LIBUSB_CALL libusb_get_port_numbers(libusb_device*, std::uint8_t* ports, int length) {
    if (length < 1) return LIBUSB_ERROR_OVERFLOW; ports[0] = 2; return 1;
}
int LIBUSB_CALL libusb_get_config_descriptor(libusb_device*, std::uint8_t index,
    libusb_config_descriptor** out) {
    static libusb_endpoint_descriptor endpoints[4];
    static libusb_interface_descriptor alternates[2];
    static libusb_interface interfaces[2];
    static libusb_config_descriptor config;
    config = {}; config.bConfigurationValue = index + 1;
    if (fake.quicktime && index == 4) {
        for (auto& endpoint : endpoints) {
            endpoint = {}; endpoint.bmAttributes = LIBUSB_TRANSFER_TYPE_BULK;
            endpoint.wMaxPacketSize = 512;
        }
        endpoints[0].bEndpointAddress = 0x86; endpoints[1].bEndpointAddress = 0x05;
        endpoints[2].bEndpointAddress = 0x84; endpoints[3].bEndpointAddress = 0x03;
        for (auto& alternate : alternates) {
            alternate = {}; alternate.bInterfaceClass = 0xff; alternate.bNumEndpoints = 2;
        }
        alternates[0].bInterfaceSubClass = 0x2a; alternates[0].bInterfaceNumber = 2;
        alternates[0].endpoint = endpoints;
        alternates[1].bInterfaceSubClass = 0xfe; alternates[1].bInterfaceNumber = 1;
        alternates[1].endpoint = endpoints + 2;
        interfaces[0] = {alternates, 1}; interfaces[1] = {alternates + 1, 1};
        config.bNumInterfaces = 2; config.interface = interfaces;
    }
    *out = &config; return 0;
}
void LIBUSB_CALL libusb_free_config_descriptor(libusb_config_descriptor*) {}
libusb_device* LIBUSB_CALL libusb_ref_device(libusb_device* device) { return device; }
void LIBUSB_CALL libusb_unref_device(libusb_device*) {}
int LIBUSB_CALL libusb_open(libusb_device*, libusb_device_handle** out) {
    ++fake.opens; fake.events.push_back("open"); *out = handle(); return 0;
}
void LIBUSB_CALL libusb_close(libusb_device_handle*) {
    ++fake.closes; fake.events.push_back("close");
    // UsbDk StopRedirect tears the Windows devnode down and brings it back.
    // Discovery immediately after release can legitimately be empty.
    fake.missing_next_list = true;
}
int LIBUSB_CALL libusb_get_string_descriptor_ascii(libusb_device_handle*,
    std::uint8_t, unsigned char* output, int capacity) {
    ++fake.serial_queries;
    const std::string serial = fake.wrong_serial ? "000081100000000000000000" : Target;
    const int size = (std::min)(capacity, static_cast<int>(serial.size()));
    std::memcpy(output, serial.data(), size); return size;
}
int LIBUSB_CALL libusb_get_configuration(libusb_device_handle*, int* configuration) {
    ++fake.cached_queries; *configuration = 0; return 0; // actual UsbDk backend behavior
}
int LIBUSB_CALL libusb_control_transfer(libusb_device_handle*, std::uint8_t type,
    std::uint8_t request, std::uint16_t value, std::uint16_t index,
    unsigned char* data, std::uint16_t size, unsigned timeout) {
    if (request == LIBUSB_REQUEST_GET_CONFIGURATION) {
        check(type == 0x80 && value == 0 && index == 0 && size == 1 && timeout > 0 && timeout <= 1000,
            "live configuration uses bounded standard device GET_CONFIGURATION");
        ++fake.live_queries;
        if (data && fake.config_response_size == 1) *data = fake.active_configuration;
        return fake.config_response_size;
    }
    if (type == 0x40 && request == 0x52 && index == 2) {
        ++fake.activate; fake.quicktime = true; fake.events.push_back("activate"); return 0;
    }
    if (type == 0x40 && request == 0x52 && index == 0) {
        ++fake.restore; fake.quicktime = false; fake.events.push_back("restore"); return 0;
    }
    return 0;
}
int LIBUSB_CALL libusb_claim_interface(libusb_device_handle*, int) {
    ++fake.claims; fake.events.push_back("claim"); return 0;
}
int LIBUSB_CALL libusb_release_interface(libusb_device_handle*, int) {
    ++fake.releases; fake.events.push_back("release"); return 0;
}
int LIBUSB_CALL libusb_set_configuration(libusb_device_handle*, int) {
    check(false, "descriptor-backed UsbDk path never uses no-op SET_CONFIGURATION API"); return 0;
}
int LIBUSB_CALL libusb_set_interface_alt_setting(libusb_device_handle*, int, int) { return 0; }
int LIBUSB_CALL libusb_clear_halt(libusb_device_handle*, unsigned char) { return 0; }
int LIBUSB_CALL libusb_bulk_transfer(libusb_device_handle*, unsigned char,
    unsigned char*, int, int* transferred, unsigned) {
    *transferred = 0; return LIBUSB_ERROR_TIMEOUT;
}
const char* LIBUSB_CALL libusb_error_name(int) { return "fixture error"; }
const libusb_version* LIBUSB_CALL libusb_get_version() { return nullptr; }
} // extern "C"

int main() {
    {
        fake = {};
        QtUsbContext context(true);
        const auto selected = context.find_apple_device(identity());
        check(selected && selected->serial == Target, "read-only discovery selects exact catalogue serial");
        check(fake.opens == 0 && fake.closes == 0, "preflight never redirects the device for metadata");
        check(selected && !selected->active_configuration_known, "catalogue does not invent active configuration");
        const auto devices = context.enumerate();
        check(devices.size() == 1 && fake.opens == 0, "enumeration does not open exclusive device");
        check(QtUsbConnection::enable_quicktime_configuration(context, identity()), "activation succeeds after read-only preflight");
        check(fake.opens == 1 && fake.closes == 1 && fake.activate == 1,
            "activation owns one handle instead of probing and reopening");
        check(!context.find_apple_device(identity(), true), "transient absence after redirect release is observed");
        const auto ready = context.find_apple_device(identity(), true);
        check(ready && quicktime_candidate_ready(*ready, true), "QuickTime metadata waits for owner configuration query");
        check(ready && !quicktime_candidate_ready(*ready, false), "WinUSB still requires known matching active configuration");
        auto stream = QtUsbConnection::open_quicktime(context, identity());
        check(fake.opens == 2 && fake.closes == 1 && fake.cached_queries == 0 && fake.live_queries == 1,
            "stream verifies real configuration on its single retained owner");
        auto moved = std::move(stream);
        moved.mux_open();
        check(fake.opens == 2 && fake.live_queries == 2 && fake.cached_queries == 0,
            "mux shares owner and preserves UsbDk query policy after move");
        check(moved.request_normal_configuration(), "normal configuration request succeeds");
        check(fake.releases == 2 && fake.restore == 1, "both claimed interfaces release before normal restore");
        const auto restore = std::find(fake.events.begin(), fake.events.end(), "restore");
        check(restore != fake.events.end() && *(restore - 1) == "release", "normal restore follows interface release");
        moved.close();
        check(fake.opens == fake.closes, "normal teardown closes every owned handle");
    }
    for (const int response : {0, static_cast<int>(LIBUSB_ERROR_IO)}) {
        fake = {}; fake.quicktime = true; fake.config_response_size = response;
        QtUsbContext context(true);
        rejects([&] { (void)QtUsbConnection::open_quicktime(context, identity()); },
            "short or failed real configuration response cannot claim QuickTime");
        check(fake.claims == 0 && fake.opens == fake.closes, "failed query closes owner without claiming interfaces");
    }
    {
        fake = {}; fake.quicktime = true; fake.active_configuration = 4;
        QtUsbContext context(true);
        rejects([&] { (void)QtUsbConnection::open_quicktime(context, identity()); },
            "retained QuickTime descriptor with normal active configuration is rejected");
        check(fake.claims == 0, "mismatched real configuration is never claimed");
    }
    {
        fake = {}; fake.wrong_serial = true;
        QtUsbContext context(true);
        rejects([&] { (void)QtUsbConnection::enable_quicktime_configuration(context, identity()); },
            "owned device identity is checked again before vendor activation");
        check(fake.activate == 0 && fake.opens == fake.closes, "a changed identity never receives activation");
    }
    {
        fake = {}; fake.omit_catalog = true;
        QtUsbContext context(true);
        check(!context.find_apple_device(identity()), "missing catalogue cannot use a port-only fallback");
        check(fake.opens == 0, "missing identity proof never redirects a candidate");
    }
    if (failures) return 1;
    std::cout << "Qt USB lifecycle fixtures passed; no hardware accessed\n";
}
