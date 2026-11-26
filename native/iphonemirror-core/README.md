# ControllerMapping.Native

This directory is a standalone buildable copy of the iPhoneMirror Core sources
used by Controller Mapping. It builds the native DLL and retains the Core
protocol fixtures and default-on native tests. It does not build or reference a
WPF application.

## Build

Configure with a Visual Studio CMake toolchain on Windows, then build the
`iPhoneMirror.Core` target. The DLL output is
`<build-dir>/src/Core/ControllerMapping.Native.dll`. The project uses the
static MSVC runtime; hardware-changing USB tools remain disabled by default.

## Shared native USB mux ABI

The existing Core ABI remains version 18. `cm_mux_api_version()` reports the
independent mux extension version 1. The `cm_session_mux_*` calls accept the
existing wired capture session handle and share its already-open QuickTime
libusb-1/UsbDk handle. They do not open another USB handle, switch
configuration, or reset the device. The caller controls when to open mux (for
example, after its first video frame).

- `cm_session_mux_open(session)` claims the descriptor-backed subclass `0xFE`
  interface in the active QuickTime configuration.
- `cm_session_mux_read(session, buf, capacity, out_size, timeout_ms)` accepts
  capacity 1 through 65536 and timeout 0 through 1000 ms. It returns `-7` for
  timeout and sets `*out_size` to zero; partial bytes returned by libusb on a
  timeout are delivered as a successful read.
- `cm_session_mux_write(session, data, size, timeout_ms)` accepts size 0
  through 65536 and timeout 0 through 1000 ms. Writes are serialized by
  direction, use a single deadline across partial transfers, and send a ZLP
  when the payload length is a multiple of the descriptor's OUT max packet.
- `cm_session_mux_close(session)` releases the mux interface while retaining
  QuickTime ownership.

Read and write have separate serialization, so a long read does not hold up a
write. Capture teardown rejects new mux calls, drains in-flight operations, and
closes the mux interface before normal USB configuration restoration. Other
failures return a nonzero status and set `im_last_error()` for the calling
thread.

Mux sharing reports unsupported when the active configuration has no usable
subclass `0xFE` bulk IN/OUT endpoints, when mux descriptors exist only in a
different configuration, or when the capture uses the legacy libusb0 backend.
The native endpoint selection reads the live device descriptors and does not
invent endpoint addresses.
