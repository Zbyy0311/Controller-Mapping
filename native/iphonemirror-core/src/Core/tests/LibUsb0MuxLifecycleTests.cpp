// Offline lifecycle fixture for the real LibUsb0Transport implementation.
// This file provides fake libusb0 entry points; it never loads libusb0.dll or
// opens a physical device.
#include "Device/AppleUsbDiscovery.h"
#include "Transport/LibUsb0Transport.h"
#include "Logging.h"

#include <lusb0_usb.h>

#include <algorithm>
#include <array>
#include <chrono>
#include <condition_variable>
#include <cstdint>
#include <cstring>
#include <exception>
#include <iostream>
#include <limits>
#include <mutex>
#include <set>
#include <span>
#include <string>
#include <string_view>
#include <thread>
#include <vector>

struct usb_dev_handle {
    int current_interface{-1};
    std::set<int> claimed_interfaces;
};

namespace {
using namespace iPhoneMirror::transport;
using Clock = std::chrono::steady_clock;
constexpr std::string_view Serial = "0000811000123D090285401E";
constexpr std::uint8_t VideoInterface = 2;
constexpr std::uint8_t MuxInterface = 1;
constexpr std::uint8_t VideoIn = 0x86;
constexpr std::uint8_t VideoOut = 0x05;
constexpr std::uint8_t MuxIn = 0x84;
constexpr std::uint8_t MuxOut = 0x03;
constexpr int TransferTimedOut = -116;

enum class FixtureShape { Valid, VideoAlternate, EndpointAlias, MuxOtherConfiguration, NoMux };

struct Fixture {
    std::mutex mutex;
    std::condition_variable cv;
    usb_dev_handle handle{};
    usb_bus bus{};
    struct usb_device device{};
    std::array<usb_config_descriptor, 5> configs{};
    std::array<std::array<usb_interface, 2>, 5> interfaces{};
    std::array<std::array<usb_interface_descriptor, 2>, 5> alternates{};
    std::array<std::array<usb_endpoint_descriptor, 4>, 5> endpoints{};
    std::vector<std::string> events;
    std::vector<int> claim_interfaces;
    std::vector<int> release_interfaces;
    std::vector<int> write_sizes;
    std::vector<unsigned> write_timeouts;
    std::vector<int> read_endpoints;
    std::vector<unsigned> read_timeouts;
    std::vector<std::uint8_t> written_bytes;
    int opens{};
    int closes{};
    int config_sets{};
    int raw_descriptor_calls{};
    int config_queries{};
    int restore_requests{};
    int claim_count{};
    int fail_video_claim_from{};
    int fail_mux_claims{};
    int active_configuration{5};
    int video_read_result{4};
    int mux_read_result{TransferTimedOut};
    int max_write_chunk{std::numeric_limits<int>::max()};
    int write_delay_ms{};
    bool write_delay_uses_timeout{};
    bool verified_wdm{};
    int wdm_verification_calls{};
    std::string wdm_serial;
    bool synchronize_reads{};
    int active_reads{};
    int max_active_reads{};
    int read_arrivals{};
    FixtureShape shape{FixtureShape::Valid};
} fixture;

int failures{};
int init_token{};
usb_dev_handle* opened_handle() { return &fixture.handle; }

void check(bool condition, std::string_view label) {
    if (!condition) {
        std::cerr << "FAIL: " << label << '\n';
        ++failures;
    }
}

template<class F>
void rejects(F&& f, std::string_view label) {
    try { f(); check(false, label); }
    catch (const std::exception&) {}
}

void set_endpoint(usb_endpoint_descriptor& endpoint, std::uint8_t address,
                  std::uint16_t packet = 512) {
    endpoint = {};
    endpoint.bLength = USB_DT_ENDPOINT_SIZE;
    endpoint.bDescriptorType = USB_DT_ENDPOINT;
    endpoint.bEndpointAddress = address;
    endpoint.bmAttributes = USB_ENDPOINT_TYPE_BULK;
    endpoint.wMaxPacketSize = packet;
}

void set_interface(usb_interface_descriptor& descriptor, std::uint8_t number,
                   std::uint8_t alternate, std::uint8_t subclass,
                   std::uint8_t protocol, usb_endpoint_descriptor* endpoints) {
    descriptor = {};
    descriptor.bLength = USB_DT_INTERFACE_SIZE;
    descriptor.bDescriptorType = USB_DT_INTERFACE;
    descriptor.bInterfaceNumber = number;
    descriptor.bAlternateSetting = alternate;
    descriptor.bNumEndpoints = 2;
    descriptor.bInterfaceClass = USB_CLASS_VENDOR_SPEC;
    descriptor.bInterfaceSubClass = subclass;
    descriptor.bInterfaceProtocol = protocol;
    descriptor.endpoint = endpoints;
}

void reset_fixture(FixtureShape shape = FixtureShape::Valid, int active = 5) {
    std::scoped_lock lock(fixture.mutex);
    fixture.events.clear();
    fixture.claim_interfaces.clear();
    fixture.release_interfaces.clear();
    fixture.write_sizes.clear();
    fixture.write_timeouts.clear();
    fixture.read_endpoints.clear();
    fixture.read_timeouts.clear();
    fixture.written_bytes.clear();
    fixture.opens = fixture.closes = fixture.config_sets = 0;
    fixture.raw_descriptor_calls = fixture.config_queries = 0;
    fixture.restore_requests = fixture.claim_count = 0;
    fixture.fail_video_claim_from = fixture.fail_mux_claims = 0;
    fixture.active_configuration = active;
    fixture.video_read_result = 4;
    fixture.mux_read_result = TransferTimedOut;
    fixture.max_write_chunk = std::numeric_limits<int>::max();
    fixture.write_delay_ms = 0;
    fixture.write_delay_uses_timeout = false;
    fixture.verified_wdm = false;
    fixture.wdm_verification_calls = 0;
    fixture.wdm_serial.clear();
    fixture.synchronize_reads = false;
    fixture.active_reads = fixture.max_active_reads = fixture.read_arrivals = 0;
    fixture.shape = shape;
    fixture.handle = {};
    fixture.bus = {};
    fixture.device = {};
    fixture.configs = {};
    fixture.interfaces = {};
    fixture.alternates = {};
    fixture.endpoints = {};

    for (std::size_t i = 0; i < fixture.configs.size(); ++i) {
        auto& config = fixture.configs[i];
        config.bLength = USB_DT_CONFIG_SIZE;
        config.bDescriptorType = USB_DT_CONFIG;
        config.bConfigurationValue = static_cast<unsigned char>(i + 1);
        config.bNumInterfaces = 0;
        config.interface = fixture.interfaces[i].data();
    }
    const std::size_t video_config = 4;
    const std::size_t mux_config = shape == FixtureShape::MuxOtherConfiguration ? 3 : 4;
    const bool has_mux = shape != FixtureShape::NoMux;
    auto& video_ep = fixture.endpoints[video_config];
    set_endpoint(video_ep[0], VideoIn);
    set_endpoint(video_ep[1], VideoOut);
    const auto video_alt = shape == FixtureShape::VideoAlternate ? 1 : 0;
    set_interface(fixture.alternates[video_config][0], VideoInterface,
        video_alt, 0x2a, 0, video_ep.data());
    fixture.interfaces[video_config][0] = {&fixture.alternates[video_config][0], 1};
    fixture.configs[video_config].bNumInterfaces = 1;

    if (has_mux) {
        auto* mux_ep = fixture.endpoints[mux_config].data() +
            (mux_config == video_config ? 2 : 0);
        set_endpoint(mux_ep[0], shape == FixtureShape::EndpointAlias ? VideoIn : MuxIn);
        set_endpoint(mux_ep[1], shape == FixtureShape::EndpointAlias ? VideoOut : MuxOut);
        set_interface(fixture.alternates[mux_config][1], MuxInterface, 0,
            0xfe, 2, mux_ep);
        const auto group = mux_config == video_config ? 1U : 0U;
        fixture.interfaces[mux_config][group] = {&fixture.alternates[mux_config][1], 1};
        fixture.configs[mux_config].bNumInterfaces = static_cast<unsigned char>(group + 1);
    }

    fixture.bus.location = 1;
    std::memcpy(fixture.bus.dirname, "001", 4);
    fixture.bus.devices = &fixture.device;
    fixture.device.bus = &fixture.bus;
    fixture.device.devnum = 3;
    std::memcpy(fixture.device.filename, "libusb0-fake-apple", sizeof("libusb0-fake-apple"));
    fixture.device.config = fixture.configs.data();
    fixture.device.descriptor.bLength = USB_DT_DEVICE_SIZE;
    fixture.device.descriptor.bDescriptorType = USB_DT_DEVICE;
    fixture.device.descriptor.bcdUSB = 0x0200;
    fixture.device.descriptor.bMaxPacketSize0 = 64;
    fixture.device.descriptor.idVendor = 0x05ac;
    fixture.device.descriptor.idProduct = 0x12ab;
    fixture.device.descriptor.iSerialNumber = 1;
    fixture.device.descriptor.bNumConfigurations = 5;
}

iPhoneMirror::transport::AppleUsbIdentity identity() {
    return {.serial = std::string(Serial), .original_product_id = 0x12ab,
            .expected_quicktime_configuration = 5};
}

LibUsb0Connection open_video(LibUsb0QuickTimeOpenOptions options = {}) {
    return LibUsb0Connection::open_quicktime(identity(), options);
}

std::vector<std::uint8_t> raw_configuration(std::uint8_t value) {
    std::vector<std::uint8_t> bytes{9, USB_DT_CONFIG, 0, 0, 0, value, 0, 0x80, 50};
    const bool video = value == 5;
    const bool mux = value == 5 && fixture.shape != FixtureShape::NoMux &&
        fixture.shape != FixtureShape::MuxOtherConfiguration;
    const auto append_interface = [&](std::uint8_t number, std::uint8_t subclass,
                                      std::uint8_t protocol, std::uint8_t in,
                                      std::uint8_t out, std::uint8_t alternate) {
        bytes.insert(bytes.end(), {9, USB_DT_INTERFACE, number, alternate, 2,
            USB_CLASS_VENDOR_SPEC, subclass, protocol, 0});
        bytes.insert(bytes.end(), {7, USB_DT_ENDPOINT, in, USB_ENDPOINT_TYPE_BULK,
            0, 2, 0, 7, USB_DT_ENDPOINT, out, USB_ENDPOINT_TYPE_BULK, 0, 2, 0});
    };
    if (video) {
        append_interface(VideoInterface, 0x2a, 0, VideoIn, VideoOut,
            fixture.shape == FixtureShape::VideoAlternate ? 1 : 0);
        ++bytes[4];
    }
    if (mux) {
        append_interface(MuxInterface, 0xfe, 2,
            fixture.shape == FixtureShape::EndpointAlias ? VideoIn : MuxIn,
            fixture.shape == FixtureShape::EndpointAlias ? VideoOut : MuxOut, 0);
        ++bytes[4];
    }
    const auto total = static_cast<std::uint16_t>(bytes.size());
    bytes[2] = static_cast<std::uint8_t>(total & 0xff);
    bytes[3] = static_cast<std::uint8_t>(total >> 8);
    return bytes;
}

int event_index(std::string_view event) {
    const auto found = std::find(fixture.events.begin(), fixture.events.end(), event);
    return found == fixture.events.end()
        ? -1 : static_cast<int>(std::distance(fixture.events.begin(), found));
}
} // namespace

namespace iPhoneMirror::device {
bool is_verified_libusb0_wdm_device(std::string_view serial) noexcept {
    std::scoped_lock lock(fixture.mutex);
    ++fixture.wdm_verification_calls;
    fixture.wdm_serial.assign(serial);
    return fixture.verified_wdm;
}
} // namespace iPhoneMirror::device

namespace iPhoneMirror::logging {
void initialize() {}
void write(std::string_view) noexcept {}
void write(Level, std::string_view, std::string_view) noexcept {}
void write_event(Level, std::string_view, std::string_view, std::string_view) noexcept {}
std::string fingerprint(std::string_view) noexcept { return {}; }
void shutdown() {}
} // namespace iPhoneMirror::logging

extern "C" {
void usb_init(void) {}
int usb_find_busses(void) { return 0; }
int usb_find_devices(void) { return 0; }
struct usb_bus* usb_get_busses(void) { return &fixture.bus; }
struct usb_device* usb_device(usb_dev_handle*) { return &fixture.device; }

usb_dev_handle* usb_open(struct usb_device*) {
    std::scoped_lock lock(fixture.mutex);
    ++fixture.opens;
    fixture.events.emplace_back("open");
    fixture.handle.current_interface = -1;
    fixture.handle.claimed_interfaces.clear();
    return opened_handle();
}
int usb_close(usb_dev_handle* handle) {
    std::scoped_lock lock(fixture.mutex);
    if (handle != opened_handle()) return -1;
    ++fixture.closes;
    fixture.events.emplace_back("close");
    handle->claimed_interfaces.clear();
    handle->current_interface = -1;
    return 0;
}
int usb_get_string_simple(usb_dev_handle*, int, char* output, size_t capacity) {
    const auto count = (std::min)(capacity, Serial.size());
    std::memcpy(output, Serial.data(), count);
    return static_cast<int>(count);
}
int usb_get_descriptor(usb_dev_handle*, unsigned char type, unsigned char index,
                       void* output, int size) {
    std::scoped_lock lock(fixture.mutex);
    ++fixture.raw_descriptor_calls;
    fixture.events.emplace_back(type == USB_DT_DEVICE ? "descriptor:device" : "descriptor:config");
    if (size < 0 || !output) return -1;
    if (type == USB_DT_DEVICE && index == 0) {
        const int count = (std::min)(size, static_cast<int>(sizeof(fixture.device.descriptor)));
        std::memcpy(output, &fixture.device.descriptor, static_cast<std::size_t>(count));
        return count;
    }
    if (type != USB_DT_CONFIG || index >= 5) return -1;
    auto bytes = raw_configuration(static_cast<std::uint8_t>(index + 1));
    const int count = (std::min)(size, static_cast<int>(bytes.size()));
    std::memcpy(output, bytes.data(), static_cast<std::size_t>(count));
    return count;
}
int usb_control_msg(usb_dev_handle* handle, int request_type, int request,
                    int value, int index, char* bytes, int size, int timeout) {
    std::scoped_lock lock(fixture.mutex);
    if (handle != opened_handle()) return -1;
    if (request_type == 0x80 && request == USB_REQ_GET_CONFIGURATION) {
        ++fixture.config_queries;
        fixture.events.emplace_back("get_configuration");
        if (size != 1 || !bytes || timeout <= 0) return -1;
        bytes[0] = static_cast<char>(fixture.active_configuration);
        return 1;
    }
    if (request_type == 0x40 && request == 0x52 && value == 0 && index == 0) {
        ++fixture.restore_requests;
        fixture.events.emplace_back("control:52");
        return 0;
    }
    return 0;
}
int usb_set_configuration(usb_dev_handle* handle, int configuration) {
    std::scoped_lock lock(fixture.mutex);
    if (handle != opened_handle()) return -1;
    ++fixture.config_sets;
    fixture.events.emplace_back("set_configuration");
    fixture.active_configuration = configuration;
    return 0;
}
int usb_claim_interface(usb_dev_handle* handle, int interface_number) {
    std::scoped_lock lock(fixture.mutex);
    if (handle != opened_handle()) return -1;
    ++fixture.claim_count;
    fixture.claim_interfaces.push_back(interface_number);
    fixture.events.emplace_back("claim:" + std::to_string(interface_number));
    if ((interface_number == static_cast<int>(VideoInterface) &&
            fixture.fail_video_claim_from != 0 &&
            fixture.claim_count >= fixture.fail_video_claim_from) ||
        (interface_number == static_cast<int>(MuxInterface) && fixture.fail_mux_claims > 0)) {
        if (interface_number == static_cast<int>(MuxInterface)) --fixture.fail_mux_claims;
        return -1;
    }
    // libusb-win32 exposes one mutable dev->interface slot while the FileObject
    // can retain claims for both interfaces.
    handle->current_interface = interface_number;
    handle->claimed_interfaces.insert(interface_number);
    return 0;
}
int usb_release_interface(usb_dev_handle* handle, int interface_number) {
    std::scoped_lock lock(fixture.mutex);
    if (handle != opened_handle()) return -1;
    fixture.release_interfaces.push_back(interface_number);
    fixture.events.emplace_back("release:" + std::to_string(interface_number));
    handle->claimed_interfaces.erase(interface_number);
    // Model the Windows DLL behavior: every successful release clears the
    // selected-interface slot, including a release of a different interface.
    handle->current_interface = -1;
    return 0;
}
int usb_set_altinterface(usb_dev_handle* handle, int alternate) {
    std::scoped_lock lock(fixture.mutex);
    if (handle != opened_handle()) return -1;
    fixture.events.emplace_back("alt:" + std::to_string(alternate));
    return 0;
}
int usb_clear_halt(usb_dev_handle*, unsigned int) { return 0; }
int usb_bulk_read(usb_dev_handle* handle, int endpoint, char* bytes, int size, int timeout) {
    std::unique_lock lock(fixture.mutex);
    if (handle != opened_handle() || size < 0) return -1;
    const bool video = endpoint == VideoIn;
    const bool mux = endpoint == MuxIn;
    if ((!video && !mux) || !handle->claimed_interfaces.contains(
            video ? VideoInterface : MuxInterface)) return -1;
    fixture.read_endpoints.push_back(endpoint);
    fixture.read_timeouts.push_back(static_cast<unsigned>(timeout));
    ++fixture.active_reads;
    ++fixture.read_arrivals;
    fixture.max_active_reads = (std::max)(fixture.max_active_reads, fixture.active_reads);
    fixture.cv.notify_all();
    if (fixture.synchronize_reads) {
        fixture.cv.wait_for(lock, std::chrono::milliseconds(500), [] {
            return fixture.read_arrivals >= 2;
        });
    }
    const int result = video ? fixture.video_read_result : fixture.mux_read_result;
    if (result > 0 && bytes && size > 0)
        std::memset(bytes, video ? 0x56 : 0x4d,
            static_cast<std::size_t>((std::min)(result, size)));
    --fixture.active_reads;
    fixture.cv.notify_all();
    return result > size ? size : result;
}
int usb_bulk_write(usb_dev_handle* handle, int endpoint, char* bytes, int size, int timeout) {
    int delay{};
    int result{};
    {
        std::scoped_lock lock(fixture.mutex);
        if (handle != opened_handle() || endpoint != MuxOut || size < 0 ||
            !handle->claimed_interfaces.contains(MuxInterface)) return -1;
        fixture.write_sizes.push_back(size);
        fixture.write_timeouts.push_back(static_cast<unsigned>(timeout));
        fixture.events.emplace_back("write:" + std::to_string(size));
        if (size == 0) return 0;
        result = (std::min)(size, fixture.max_write_chunk);
        if (result > 0 && bytes)
            fixture.written_bytes.insert(fixture.written_bytes.end(),
                reinterpret_cast<std::uint8_t*>(bytes),
                reinterpret_cast<std::uint8_t*>(bytes) + result);
        delay = fixture.write_delay_uses_timeout ? timeout : fixture.write_delay_ms;
    }
    if (delay > 0) {
        if (fixture.write_delay_uses_timeout) {
            std::this_thread::sleep_for(std::chrono::milliseconds(delay));
            return TransferTimedOut;
        }
        if (delay >= timeout) {
            std::this_thread::sleep_for(std::chrono::milliseconds(timeout));
            return TransferTimedOut;
        }
        std::this_thread::sleep_for(std::chrono::milliseconds(delay));
    }
    return result;
}
char* usb_strerror(void) {
    static char error[] = "offline fake libusb0 error";
    return error;
}
} // extern "C"

int main() try {
    {
        reset_fixture();
        auto connection = open_video();
        check(fixture.opens == 1 && fixture.config_sets == 0 &&
              fixture.raw_descriptor_calls == 0,
              "default config-5 open uses one handle and no WDM selection calls");
        check(fixture.active_configuration == 5 && fixture.claim_interfaces.size() == 1 &&
              fixture.claim_interfaces.front() == VideoInterface,
              "video claims the live config-5 interface");
        connection.mux_open();
        check(fixture.opens == 1 && fixture.config_sets == 0,
              "mux shares the video handle and active configuration");
        check(connection.active_topology_id().empty() || fixture.opens == 1,
              "mux does not open another FileObject");
        check(fixture.handle.current_interface == VideoInterface &&
              fixture.handle.claimed_interfaces.contains(VideoInterface) &&
              fixture.handle.claimed_interfaces.contains(MuxInterface),
              "one FileObject retains both claims and video is reselected after mux claim");

        std::array<std::uint8_t, 32> buffer{};
        fixture.video_read_result = TransferTimedOut;
        fixture.mux_read_result = TransferTimedOut;
        check(connection.read(buffer, 25) == 0,
              "video timeout remains the established zero-byte result");
        const auto timed_out = connection.mux_read(buffer, 0);
        check(!timed_out && !fixture.read_timeouts.empty() &&
              fixture.read_timeouts.back() == 1,
              "mux timeout is nullopt and zero timeout is clamped to one millisecond");
        fixture.mux_read_result = 0;
        const auto empty = connection.mux_read(buffer, 20);
        check(empty.has_value() && *empty == 0,
              "successful zero-byte mux read differs from timeout");

        std::vector<std::uint8_t> payload(512);
        for (std::size_t i = 0; i < payload.size(); ++i)
            payload[i] = static_cast<std::uint8_t>(i & 0xff);
        fixture.max_write_chunk = 73;
        connection.mux_write(payload, 1000);
        check(!fixture.write_sizes.empty() && fixture.write_sizes.back() == 0,
              "packet-aligned short writes finish with an explicit ZLP");
        check(fixture.written_bytes == payload,
              "short mux writes advance through the complete payload");
        check(std::all_of(fixture.write_timeouts.begin(), fixture.write_timeouts.end(),
              [](unsigned timeout) { return timeout > 0 && timeout <= 1000; }),
              "each mux write call has a bounded timeout");

        fixture.write_sizes.clear();
        fixture.write_timeouts.clear();
        fixture.written_bytes.clear();
        fixture.max_write_chunk = std::numeric_limits<int>::max();
        std::vector<std::uint8_t> maximum(65536, 0xa5);
        connection.mux_write(maximum, 1000);
        check(fixture.write_sizes.size() == 2 && fixture.write_sizes[0] == 65536 &&
              fixture.write_sizes[1] == 0,
              "64 KiB mux payload is accepted and terminated with ZLP");
        const auto before_invalid = fixture.write_sizes.size();
        std::vector<std::uint8_t> too_large(65537);
        rejects([&] { connection.mux_write(too_large, 1000); },
                "mux write rejects payloads above 64 KiB");
        rejects([&] { connection.mux_write(payload, 1001); },
                "mux write rejects timeout above 1000 ms");
        check(fixture.write_sizes.size() == before_invalid,
              "rejected writes make no fake API calls");
        connection.mux_close();
        check(fixture.handle.current_interface == VideoInterface &&
              fixture.handle.claimed_interfaces.contains(VideoInterface) &&
              !fixture.handle.claimed_interfaces.contains(MuxInterface),
              "releasing mux clears the DLL slot then reclaims video");
        connection.close();
        check(fixture.opens == fixture.closes,
              "the shared handle is closed exactly once");
    }

    {
        reset_fixture();
        auto connection = open_video();
        connection.mux_open();
        fixture.events.clear();
        check(connection.request_normal_configuration(),
              "normal configuration request succeeds on the shared handle");
        connection.close();
        const int mux_release = event_index("release:1");
        const int video_release = event_index("release:2");
        const int restore = event_index("control:52");
        const int close = event_index("close");
        check(mux_release >= 0 && mux_release < video_release &&
              video_release < restore && restore < close,
              "teardown orders release-mux, release-video, 0x52, then close");
        check(event_index("claim:2") > mux_release,
              "video is reselected after mux release clears dev->interface");
    }

    {
        reset_fixture();
        auto connection = open_video();
        fixture.fail_video_claim_from = fixture.claim_count + 2;
        rejects([&] { connection.mux_open(); },
                "mux open fails when video reselection fails");
        check(fixture.opens == 1 && fixture.closes == 1 &&
              fixture.release_interfaces.size() == 1 &&
              fixture.release_interfaces.front() == MuxInterface &&
              fixture.handle.current_interface == -1,
              "failed mux setup releases mux and closes the uncertain FileObject");
    }

    for (const auto shape : {FixtureShape::VideoAlternate,
                             FixtureShape::EndpointAlias,
                             FixtureShape::MuxOtherConfiguration,
                             FixtureShape::NoMux}) {
        reset_fixture(shape);
        auto connection = open_video();
        const auto claims_before = fixture.claim_interfaces.size();
        rejects([&] { connection.mux_open(); },
                "mux rejects nonzero alternate, endpoint alias, or missing same-config endpoints");
        check(fixture.claim_interfaces.size() == claims_before,
              "invalid mux descriptors are rejected before claiming mux");
        connection.close();
    }

    {
        reset_fixture();
        LibUsb0QuickTimeOpenOptions options;
        options.allow_wdm_configuration_selection = true;
        // The fake verifier defaults to false. The opt-in alone must not read
        // raw descriptors or issue SET_CONFIGURATION.
        auto connection = open_video(options);
        check(fixture.wdm_verification_calls == 1 && !fixture.verified_wdm &&
              fixture.raw_descriptor_calls == 0 && fixture.config_sets == 0,
              "unverified WDM opt-in stays on the ordinary config-5 path");
        connection.close();
    }

    {
        reset_fixture(FixtureShape::Valid, 1);
        fixture.verified_wdm = true;
        LibUsb0QuickTimeOpenOptions options;
        options.allow_wdm_configuration_selection = true;
        auto connection = open_video(options);
        check(fixture.wdm_verification_calls == 1 && fixture.wdm_serial == Serial,
              "WDM gate receives the exact selected serial");
        check(fixture.raw_descriptor_calls > 0 && fixture.config_sets == 1 &&
              fixture.active_configuration == 5,
              "verified WDM path reads raw descriptors and selects config 5 once");
        const int set_config = event_index("set_configuration");
        const int video_claim = event_index("claim:2");
        check(set_config >= 0 && video_claim > set_config,
              "WDM selection completes before the video claim");
        connection.close();
    }

    {
        reset_fixture();
        auto connection = open_video();
        connection.mux_open();
        fixture.synchronize_reads = true;
        fixture.video_read_result = 3;
        fixture.mux_read_result = 5;
        std::array<std::uint8_t, 16> video_buffer{}, mux_buffer{};
        std::size_t video_count{};
        std::optional<std::size_t> mux_count;
        std::exception_ptr video_error, mux_error;
        std::thread video([&] {
            try { video_count = connection.read(video_buffer, 200); }
            catch (...) { video_error = std::current_exception(); }
        });
        std::thread mux([&] {
            try { mux_count = connection.mux_read(mux_buffer, 200); }
            catch (...) { mux_error = std::current_exception(); }
        });
        video.join();
        mux.join();
        check(!video_error && !mux_error && video_count == 3 && mux_count &&
              *mux_count == 5,
              "video and mux reads both complete on their shared handle");
        check(fixture.max_active_reads == 2,
              "api_mutex shared-read paths permit overlapping video and mux reads");
        connection.close();
    }

    if (failures != 0) return 1;
    std::cout << "LibUsb0 mux lifecycle fake-API tests passed; no DLL or device used\n";
    return 0;
} catch (const std::exception& error) {
    std::cerr << "Unexpected fixture exception: " << error.what() << '\n';
    return 1;
}
