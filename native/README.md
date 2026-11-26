# Controller Mapping native capture extension

## Portable build tools

Pinned package URLs, hashes, and archive-to-toolchain paths are in
`build-tools/native-usb/native-toolchain-manifest.json`. Verify the existing
cache and extracted files with the read-only default:

```powershell
py -3 scripts/prepare-native-tools.py
# SDK packages only (also available as build-tools/native-usb/prepare-sdk.ps1)
py -3 scripts/prepare-native-tools.py --scope sdk
```

To explicitly extract already-cached packages into `build-tools/native-usb`,
pass `--mode Prepare`; missing packages are fetched from their pinned official
URLs. The script checks package hashes against the official CMake checksum,
GitHub release digest, Visual Studio manifest, or NuGet registration catalog.
It never runs an installer or changes a system toolchain. Windows SDK headers
go from NuGet `c/Include` to `toolchain/Windows Kits/10/Include`, x64 SDK tools
from `c/bin/10.0.26100.0/x64` to the matching SDK `bin` directory, and the x64
libraries from `c/um/x64` and `c/ucrt/x64` to SDK `Lib/10.0.26100.0/um/x64`
and `ucrt/x64`. `sdk-x64-provenance.json` records the verified 490 library
files (482 UM and 8 UCRT).

The old MSI/CAB reader is retained only as a historical, read-only investigation
helper; it is not part of SDK preparation.

`iphonemirror-core/` is a project-local GPL-3.0 source copy of the existing
iPhoneMirror Core reference. The original installed application and reference
checkout are not edited. The resulting `ControllerMapping.Native.dll` retains
the ABI 18 video exports and adds versioned `cm_session_mux_*` exports.

The extension claims the mux interface through the *already open* QuickTime
USB handle. It must not reopen or reconfigure the device to obtain mux access.
Unsupported legacy transports fail explicitly. Driver availability remains a
separate prerequisite; no part of the build installs or repairs a USB driver.

Python owns the local mux protocol bridge and passes an explicit address and
existing in-memory pair record to its CoreDevice companion. Pairing keys stay
inside the backend. The bridge refuses pair-record reads and writes and does
not modify the global USBMUXD_SOCKET_ADDRESS.

Native fixture tests do not prove hardware capture or encoder/HID coexistence.
Before a hardware trial, complete the driver confirmation in
`docs/NATIVE_USB_COEXISTENCE.md` and verify normal USB restoration after capture.
