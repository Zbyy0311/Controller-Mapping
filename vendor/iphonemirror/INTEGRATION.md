# iPhoneMirror runtime integration

Copied read-only from E:/software/iphonemirror/Wireless for personal local use.
The installed project was not edited. File SHA-256 values are in runtime-manifest.json.

Upstream: https://github.com/RayrenSX/iPhoneMirror, GPL-3.0.
Local source reference: E:/workspace/iphonemirror-input-fix/source/src/WirelessHost.
Protocol reference: IpcProtocol.h, packed 392-byte header, version 7.

The independent AirPlay receiver is reused. 0.5.2 also includes unmodified
iPhoneMirror.Core.dll, libusb user-mode DLLs and the USB configuration helper
for an opt-in experimental QuickTime video source. No kernel driver is
installed automatically. The WPF UI, Bluetooth input, driver manager and
original application's settings are not launched or changed.

The native host runs in an owned subprocess; the upstream libusb0 helper is
placed next to that process executable, as required by the original ABI.
Known libusb0 + AppleLowerFilter/AppleKmdfFilter conflicts are rejected before
capture activation. This machine currently has no usable native USB interface;
neither native-video quality nor native-video/multitouch coexistence is verified.
Receiver ports in this application default to 15001/17001 so its settings and
listening ports do not replace the original application. Media stays local.
See LICENSE, THIRD_PARTY_NOTICES.md and licenses/SOURCE.md for component notices
and corresponding-source URLs. Original runtime binaries are copied as-is, unmodified.

Controller Mapping 0.5.7 additionally builds ControllerMapping.Native.dll from
the project-local GPL-3.0 source copy in native/iphonemirror-core. This separate
DLL retains ABI 18 video exports and adds a versioned shared-mux extension;
the original iPhoneMirror.Core.dll and its recorded hash remain unchanged.
native-extension.json records the source and built output hashes. No kernel
driver installation is part of this extension. Hardware capture and HID
coexistence remain separate from its software fixture tests.
