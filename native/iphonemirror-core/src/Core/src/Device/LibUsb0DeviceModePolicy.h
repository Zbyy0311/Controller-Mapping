#pragma once

namespace iPhoneMirror::device {

struct LibUsb0DeviceModeEvidence {
    bool exact_started_parent{};
    bool function_service{};
    bool actual_stack_read{};
    bool actual_stack_has_libusb0{};
    bool actual_stack_has_conflict{};
    bool approved_device_version{};
    bool service_running{};
    bool approved_driver_binary{};
    bool approved_loaded_dll{};
    bool reboot_status_known{};
    bool reboot_required{true};
};

[[nodiscard]] constexpr bool permits_libusb0_wdm_configuration_selection(
    LibUsb0DeviceModeEvidence evidence) noexcept {
    return evidence.exact_started_parent && evidence.function_service &&
        evidence.actual_stack_read && evidence.actual_stack_has_libusb0 &&
        !evidence.actual_stack_has_conflict && evidence.approved_device_version &&
        evidence.service_running && evidence.approved_driver_binary &&
        evidence.approved_loaded_dll && evidence.reboot_status_known &&
        !evidence.reboot_required;
}

} // namespace iPhoneMirror::device
