#include "Device/LibUsb0DeviceModePolicy.h"
#include <iostream>

int main() {
    using namespace iPhoneMirror::device;
    const LibUsb0DeviceModeEvidence approved{
        true, true, true, true, false, true, true, true, true, true, false};
    if (!permits_libusb0_wdm_configuration_selection(approved)) return 1;
    auto check = [&](bool LibUsb0DeviceModeEvidence::*member, bool value) {
        auto evidence = approved;
        evidence.*member = value;
        return !permits_libusb0_wdm_configuration_selection(evidence);
    };
    if (!check(&LibUsb0DeviceModeEvidence::exact_started_parent, false) ||
        !check(&LibUsb0DeviceModeEvidence::function_service, false) ||
        !check(&LibUsb0DeviceModeEvidence::actual_stack_read, false) ||
        !check(&LibUsb0DeviceModeEvidence::actual_stack_has_libusb0, false) ||
        !check(&LibUsb0DeviceModeEvidence::actual_stack_has_conflict, true) ||
        !check(&LibUsb0DeviceModeEvidence::approved_device_version, false) ||
        !check(&LibUsb0DeviceModeEvidence::service_running, false) ||
        !check(&LibUsb0DeviceModeEvidence::approved_driver_binary, false) ||
        !check(&LibUsb0DeviceModeEvidence::approved_loaded_dll, false) ||
        !check(&LibUsb0DeviceModeEvidence::reboot_status_known, false) ||
        !check(&LibUsb0DeviceModeEvidence::reboot_required, true) ||
        permits_libusb0_wdm_configuration_selection({})) return 1;
    std::cout << "Modern WDM mode requires every independent ownership and binary receipt\n";
    return 0;
}
