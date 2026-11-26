#include "Device/AppleUsbDiscovery.h"
#include "Device/LibUsb0DeviceModePolicy.h"

#include <Windows.h>
#include <SetupAPI.h>
#include <cfgmgr32.h>
#include <bcrypt.h>

#include <algorithm>
#include <array>
#include <cwctype>
#include <filesystem>
#include <fstream>
#include <string>
#include <vector>

namespace iPhoneMirror::device {
namespace {
constexpr DEVPROPKEY StackKey{
    {0x540b947e, 0x8b40, 0x45bc, {0xa8, 0xa2, 0x6a, 0x0b, 0x89, 0x4c, 0xbd, 0xa2}}, 14};
constexpr DEVPROPKEY VersionKey{
    {0xa8b865dd, 0x2e3d, 0x4094, {0xad, 0x97, 0xe5, 0x93, 0xa7, 0x0c, 0x75, 0xd6}}, 3};
constexpr DEVPROPKEY RebootKey{
    {0x540b947e, 0x8b40, 0x45bc, {0xa8, 0xa2, 0x6a, 0x0b, 0x89, 0x4c, 0xbd, 0xa2}}, 16};
constexpr std::string_view DriverHash =
    "cda0070fe4f7c5de5d3bb06fa6d7e29e6f6740c0f2fa319fb5c1af235d78d616";
constexpr std::string_view DllHash =
    "0cd18719d5701e9cc642fc93a83f13830931d6f29f664fedbdf212bcb7c349bd";

std::string file_hash(const std::filesystem::path& path) {
    std::ifstream input(path, std::ios::binary | std::ios::ate);
    if (!input) return {};
    const auto length = input.tellg();
    if (length <= 0 || length > 16 * 1024 * 1024) return {};
    std::vector<unsigned char> bytes(static_cast<std::size_t>(length));
    input.seekg(0);
    if (!input.read(reinterpret_cast<char*>(bytes.data()), length)) return {};
    BCRYPT_ALG_HANDLE algorithm{};
    if (BCryptOpenAlgorithmProvider(&algorithm, BCRYPT_SHA256_ALGORITHM, nullptr, 0) < 0)
        return {};
    std::array<unsigned char, 32> hash{};
    const auto status = BCryptHash(algorithm, nullptr, 0, bytes.data(),
        static_cast<ULONG>(bytes.size()), hash.data(), static_cast<ULONG>(hash.size()));
    BCryptCloseAlgorithmProvider(algorithm, 0);
    if (status < 0) return {};
    constexpr char digits[] = "0123456789abcdef";
    std::string result;
    for (const auto value : hash) {
        result.push_back(digits[value >> 4U]);
        result.push_back(digits[value & 15U]);
    }
    return result;
}

std::vector<wchar_t> node_property(DEVINST node, const DEVPROPKEY& key,
    DEVPROPTYPE expected) {
    std::vector<wchar_t> result(32768, L'\0');
    ULONG bytes = static_cast<ULONG>(result.size() * sizeof(wchar_t));
    DEVPROPTYPE kind{};
    if (CM_Get_DevNode_PropertyW(node, &key, &kind,
            reinterpret_cast<BYTE*>(result.data()), &bytes, 0) != CR_SUCCESS ||
        kind != expected || bytes % sizeof(wchar_t) != 0 || bytes < sizeof(wchar_t))
        return {};
    result.resize(bytes / sizeof(wchar_t));
    if (result.back() != L'\0') return {};
    return result;
}

bool approved_service_binary(bool& running) {
    SC_HANDLE manager = OpenSCManagerW(nullptr, nullptr, SC_MANAGER_CONNECT);
    if (!manager) return false;
    SC_HANDLE service = OpenServiceW(manager, L"libusb0", SERVICE_QUERY_CONFIG | SERVICE_QUERY_STATUS);
    CloseServiceHandle(manager);
    if (!service) return false;
    SERVICE_STATUS_PROCESS status{};
    DWORD size{};
    running = QueryServiceStatusEx(service, SC_STATUS_PROCESS_INFO,
        reinterpret_cast<BYTE*>(&status), sizeof(status), &size) &&
        status.dwCurrentState == SERVICE_RUNNING;
    QueryServiceConfigW(service, nullptr, 0, &size);
    std::vector<BYTE> buffer(size);
    const bool read = size >= sizeof(QUERY_SERVICE_CONFIGW) &&
        QueryServiceConfigW(service, reinterpret_cast<QUERY_SERVICE_CONFIGW*>(buffer.data()), size, &size);
    std::wstring path;
    if (read) path = reinterpret_cast<QUERY_SERVICE_CONFIGW*>(buffer.data())->lpBinaryPathName;
    CloseServiceHandle(service);
    if (!read || path.empty()) return false;
    if (path.starts_with(L"\\??\\")) path.erase(0, 4);
    if (path.starts_with(L"\\SystemRoot\\")) {
        std::array<wchar_t, MAX_PATH> windows{};
        const auto count = GetWindowsDirectoryW(windows.data(), static_cast<UINT>(windows.size()));
        if (!count || count >= windows.size()) return false;
        path = std::wstring(windows.data(), count) + path.substr(11);
    }
    return file_hash(path) == DriverHash;
}

bool approved_loaded_dll() {
    const auto module = GetModuleHandleW(L"libusb0.dll");
    std::array<wchar_t, 32768> path{};
    if (!module) return false;
    const auto count = GetModuleFileNameW(module, path.data(), static_cast<DWORD>(path.size()));
    return count && count < path.size() && file_hash(std::wstring(path.data(), count)) == DllHash;
}
} // namespace

bool is_verified_libusb0_wdm_device(std::string_view serial) noexcept {
    try {
        HDEVINFO set = SetupDiGetClassDevsW(nullptr, nullptr, nullptr, DIGCF_ALLCLASSES | DIGCF_PRESENT);
        if (set == INVALID_HANDLE_VALUE) return false;
        LibUsb0DeviceModeEvidence evidence;
        unsigned matches{};
        for (DWORD index{};; ++index) {
            SP_DEVINFO_DATA data{};
            data.cbSize = sizeof(data);
            if (!SetupDiEnumDeviceInfo(set, index, &data)) break;
            std::array<wchar_t, MAX_DEVICE_ID_LEN> id{};
            if (!SetupDiGetDeviceInstanceIdW(set, &data, id.data(), static_cast<DWORD>(id.size()), nullptr) ||
                !is_apple_mobile_capture_parent_instance_id(id.data()) ||
                !apple_usb_parent_instance_matches_serial(id.data(), serial)) continue;
            ++matches;
            ULONG status{}, problem{};
            evidence.exact_started_parent = CM_Get_DevNode_Status(&status, &problem, data.DevInst, 0) == CR_SUCCESS &&
                (status & DN_STARTED) != 0 && problem == 0;
            std::array<wchar_t, 128> service{};
            DWORD kind{};
            evidence.function_service = SetupDiGetDeviceRegistryPropertyW(set, &data, SPDRP_SERVICE,
                &kind, reinterpret_cast<BYTE*>(service.data()), static_cast<DWORD>(service.size() * sizeof(wchar_t)), nullptr) &&
                kind == REG_SZ && _wcsicmp(service.data(), L"libusb0") == 0;
            const auto version = node_property(data.DevInst, VersionKey, DEVPROP_TYPE_STRING);
            evidence.approved_device_version = !version.empty() && std::wstring_view(version.data()) == L"1.4.0.2";
            BYTE reboot{};
            ULONG reboot_size = sizeof(reboot);
            DEVPROPTYPE reboot_type{};
            evidence.reboot_status_known = CM_Get_DevNode_PropertyW(data.DevInst,
                &RebootKey, &reboot_type, &reboot, &reboot_size, 0) == CR_SUCCESS &&
                reboot_type == DEVPROP_TYPE_BOOLEAN && reboot_size == sizeof(reboot);
            evidence.reboot_required = reboot != 0;
            auto stack = node_property(data.DevInst, StackKey, DEVPROP_TYPE_STRING_LIST);
            evidence.actual_stack_read = stack.size() >= 2 && stack[stack.size() - 2] == L'\0';
            std::transform(stack.begin(), stack.end(), stack.begin(), [](wchar_t value) { return std::towlower(value); });
            std::size_t cursor{};
            while (cursor < stack.size() && stack[cursor]) {
                const std::wstring_view entry(stack.data() + cursor);
                evidence.actual_stack_has_libusb0 |= entry == L"\\driver\\libusb0";
                evidence.actual_stack_has_conflict |= entry.find(L"apple") != std::wstring_view::npos ||
                    entry.find(L"usbdk") != std::wstring_view::npos || entry == L"\\driver\\usbccgp";
                cursor += entry.size() + 1;
            }
        }
        SetupDiDestroyDeviceInfoList(set);
        if (matches != 1 || !evidence.exact_started_parent || !evidence.function_service ||
            !evidence.actual_stack_read || evidence.actual_stack_has_conflict) return false;
        evidence.approved_driver_binary = approved_service_binary(evidence.service_running);
        evidence.approved_loaded_dll = approved_loaded_dll();
        return permits_libusb0_wdm_configuration_selection(evidence);
    } catch (...) {
        return false;
    }
}
} // namespace iPhoneMirror::device
