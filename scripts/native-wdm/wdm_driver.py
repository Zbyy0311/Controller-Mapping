"""Exact-iPad WDM trial preparation. No system change without install/restore --execute.

The original signed INF is intentionally unchanged. The install path selects its
explicit driver node, like Windows 'Have Disk', on ONE exact device. Preparation
only builds in-memory SetupAPI lists and reads descriptors/driver properties.
"""
from __future__ import annotations

import argparse
import contextlib
import ctypes as C
from ctypes import wintypes as W
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
TARGET = r"USB\VID_05AC&PID_12AB\0000811000123D090285401E"
UDID = "00008110-00123D090285401E"
PACKAGE = Path(__file__).resolve().parent / "prepared/libusb-win32-bin-1.4.0.2/bin"
SIGNTOOL = ROOT / "build-tools/native-usb/toolchain/Windows Kits/10/bin/10.0.26100.0/x64/signtool.exe"
EXPECTED_SYS = "cda0070fe4f7c5de5d3bb06fa6d7e29e6f6740c0f2fa319fb5c1af235d78d616"
EXPECTED_DLL = "0cd18719d5701e9cc642fc93a83f13830931d6f29f664fedbdf212bcb7c349bd"
ENUM_KEY = "SYSTEM\\CurrentControlSet\\Enum\\" + TARGET
SERVICE_KEY = r"SYSTEM\CurrentControlSet\Services\libusb0"


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class Guid(C.Structure):
    _fields_ = [("data", C.c_ubyte * 16)]


class DeviceInfo(C.Structure):
    _fields_ = [("cbSize", W.DWORD), ("ClassGuid", Guid), ("DevInst", W.DWORD), ("Reserved", C.c_size_t)]


class InstallParams(C.Structure):
    _fields_ = [("cbSize", W.DWORD), ("Flags", W.DWORD), ("FlagsEx", W.DWORD),
                ("hwndParent", W.HWND), ("InstallMsgHandler", C.c_void_p),
                ("InstallMsgHandlerContext", C.c_void_p), ("FileQueue", C.c_void_p),
                ("ClassInstallReserved", C.c_size_t), ("Reserved", W.DWORD),
                ("DriverPath", W.WCHAR * 260)]


class DriverInfo(C.Structure):
    _fields_ = [("cbSize", W.DWORD), ("DriverType", W.DWORD), ("Reserved", C.c_size_t),
                ("Description", W.WCHAR * 256), ("MfgName", W.WCHAR * 256),
                ("ProviderName", W.WCHAR * 256), ("DriverDate", W.FILETIME),
                ("DriverVersion", C.c_ulonglong)]


class DriverDetail(C.Structure):
    _fields_ = [("cbSize", W.DWORD), ("InfDate", W.FILETIME),
                ("CompatIDsOffset", W.DWORD), ("CompatIDsLength", W.DWORD),
                ("Reserved", C.c_size_t), ("SectionName", W.WCHAR * 256),
                ("InfFileName", W.WCHAR * 260), ("DrvDescription", W.WCHAR * 256),
                ("HardwareID", W.WCHAR * 1)]


def version(value):
    return ".".join(str((value >> shift) & 65535) for shift in (48, 32, 16, 0))


class Setup:
    def __init__(self):
        if os.name != "nt" or C.sizeof(C.c_void_p) != 8:
            raise RuntimeError("Requires 64-bit Windows")
        self.api = C.WinDLL("setupapi", use_last_error=True)
        self.newdev = C.WinDLL("newdev", use_last_error=True)
        signatures = {
            "SetupDiCreateDeviceInfoList": ([C.c_void_p, W.HWND], W.HANDLE),
            "SetupDiDestroyDeviceInfoList": ([W.HANDLE], W.BOOL),
            "SetupDiGetDeviceInstallParamsW": ([W.HANDLE, C.c_void_p, C.POINTER(InstallParams)], W.BOOL),
            "SetupDiSetDeviceInstallParamsW": ([W.HANDLE, C.c_void_p, C.POINTER(InstallParams)], W.BOOL),
            "SetupDiBuildDriverInfoList": ([W.HANDLE, C.c_void_p, W.DWORD], W.BOOL),
            "SetupDiOpenDeviceInfoW": ([W.HANDLE, W.LPCWSTR, W.HWND, W.DWORD, C.POINTER(DeviceInfo)], W.BOOL),
            "SetupDiEnumDriverInfoW": ([W.HANDLE, C.c_void_p, W.DWORD, W.DWORD, C.POINTER(DriverInfo)], W.BOOL),
            "SetupDiGetDriverInfoDetailW": ([W.HANDLE, C.c_void_p, C.POINTER(DriverInfo), C.c_void_p, W.DWORD, C.POINTER(W.DWORD)], W.BOOL),
            "SetupDiSetDeviceRegistryPropertyW": ([W.HANDLE, C.POINTER(DeviceInfo), W.DWORD, C.c_void_p, W.DWORD], W.BOOL),
            "SetupDiOpenDevRegKey": ([W.HANDLE, C.POINTER(DeviceInfo), W.DWORD, W.DWORD, W.DWORD, W.DWORD], W.HKEY),
            "SetupCopyOEMInfW": ([W.LPCWSTR, W.LPCWSTR, W.DWORD, W.DWORD, W.LPWSTR, W.DWORD, C.POINTER(W.DWORD), C.c_void_p], W.BOOL),
        }
        for name, (arguments, result) in signatures.items():
            function = getattr(self.api, name)
            function.argtypes, function.restype = arguments, result
        self.newdev.DiInstallDevice.argtypes = [W.HWND, W.HANDLE, C.POINTER(DeviceInfo), C.POINTER(DriverInfo), W.DWORD, C.POINTER(W.BOOL)]
        self.newdev.DiInstallDevice.restype = W.BOOL

    @staticmethod
    def check(result, operation):
        if not result:
            raise C.WinError(C.get_last_error(), operation)

    @contextlib.contextmanager
    def nodes(self, inf, *, compatible=False):
        inf = str(Path(inf).resolve())
        if len(inf) >= 260:
            raise ValueError("INF path exceeds SetupAPI's bounded DriverPath")
        handle = self.api.SetupDiCreateDeviceInfoList(None, None)
        if handle == C.c_void_p(-1).value:
            raise C.WinError(C.get_last_error())
        try:
            device = DeviceInfo(cbSize=C.sizeof(DeviceInfo))
            target = C.byref(device) if compatible else None
            if compatible:
                self.check(self.api.SetupDiOpenDeviceInfoW(handle, TARGET, None, 0, C.byref(device)), "open exact target")
            params = InstallParams(cbSize=C.sizeof(InstallParams))
            self.check(self.api.SetupDiGetDeviceInstallParamsW(handle, target, C.byref(params)), "read memory install params")
            params.Flags |= 0x00010000  # DI_ENUMSINGLEINF
            params.FlagsEx |= 0x00000800  # DI_FLAGSEX_ALLOWEXCLUDEDDRVS
            params.DriverPath = inf
            self.check(self.api.SetupDiSetDeviceInstallParamsW(handle, target, C.byref(params)), "set memory single-INF params")
            driver_type = 2 if compatible else 1
            self.check(self.api.SetupDiBuildDriverInfoList(handle, target, driver_type), "build memory driver list")
            if not compatible:
                self.check(self.api.SetupDiOpenDeviceInfoW(handle, TARGET, None, 2, C.byref(device)), "inherit class drivers on exact target")
                target = C.byref(device)
            rows = []
            for index in range(256):
                info = DriverInfo(cbSize=C.sizeof(DriverInfo))
                if not self.api.SetupDiEnumDriverInfoW(handle, target, driver_type, index, C.byref(info)):
                    if C.get_last_error() == 259:
                        break
                    raise C.WinError(C.get_last_error(), "enumerate exact device driver nodes")
                needed = W.DWORD()
                self.api.SetupDiGetDriverInfoDetailW(handle, target, C.byref(info), None, 0, C.byref(needed))
                if not C.sizeof(DriverDetail) <= needed.value <= 1024 * 1024:
                    raise RuntimeError("Invalid bounded driver-detail size")
                buffer = C.create_string_buffer(needed.value)
                detail = DriverDetail.from_buffer(buffer)
                detail.cbSize = C.sizeof(DriverDetail)
                self.check(self.api.SetupDiGetDriverInfoDetailW(handle, target, C.byref(info), buffer, len(buffer), None), "read driver node detail")
                rows.append((info, {"description": info.Description, "provider": info.ProviderName,
                    "version": version(info.DriverVersion), "section": detail.SectionName,
                    "inf": detail.InfFileName}))
            if not rows:
                raise RuntimeError("The original signed INF exposes no driver node on this exact target")
            yield handle, device, rows
        finally:
            self.api.SetupDiDestroyDeviceInfoList(handle)

    def set_filters(self, handle, device, name, values):
        # Removing an absent optional filter returns ERROR_INVALID_DATA on
        # Windows. Treat the already-absent property as the desired state;
        # never let it prevent restoration of the real lower filter/binding.
        if not values:
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, ENUM_KEY) as key:
                try:
                    winreg.QueryValueEx(key, name)
                except FileNotFoundError:
                    return
        property_id = {"UpperFilters": 0x11, "LowerFilters": 0x12}[name]
        raw = ("\0".join(values) + "\0\0").encode("utf-16-le") if values else None
        buffer = C.create_string_buffer(raw) if raw is not None else None
        self.check(self.api.SetupDiSetDeviceRegistryPropertyW(handle, C.byref(device), property_id, buffer,
                   len(raw) if raw is not None else 0), "set exact target filters")

    def stage(self, inf):
        destination = C.create_unicode_buffer(32768)
        needed = W.DWORD()
        self.check(self.api.SetupCopyOEMInfW(str(inf), str(inf.parent), 1, 0,
                   destination, len(destination), C.byref(needed), None), "stage unchanged signed package")
        return Path(destination.value)

    def install_node(self, handle, device, info):
        restart = W.BOOL()
        self.check(self.newdev.DiInstallDevice(None, handle, C.byref(device), C.byref(info), 0, C.byref(restart)),
                   "install specified driver on exact target")
        return bool(restart.value)

    def initial_config(self, handle, device, *, restore=False, saved=None):
        import winreg
        access = winreg.KEY_QUERY_VALUE | (winreg.KEY_SET_VALUE if restore else 0)
        key = self.api.SetupDiOpenDevRegKey(handle, C.byref(device), 1, 0, 1, access)
        if key == C.c_void_p(-1).value:
            if C.get_last_error() in (2, 13, 0xE0000204) and saved is None:
                return None
            raise C.WinError(C.get_last_error(), "open exact device hardware parameters")
        try:
            if restore:
                if saved is None:
                    try: winreg.DeleteValue(key, "InitialConfigValue")
                    except FileNotFoundError: pass
                else:
                    winreg.SetValueEx(key, "InitialConfigValue", 0, winreg.REG_DWORD, saved)
                return None
            try:
                value, kind = winreg.QueryValueEx(key, "InitialConfigValue")
                if kind != winreg.REG_DWORD:
                    raise ValueError("Unexpected original InitialConfigValue type")
                return value
            except FileNotFoundError:
                return None
        finally:
            winreg.CloseKey(key)


def powershell(script):
    result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
        capture_output=True, text=True, encoding="utf-8-sig", errors="replace", timeout=30,
        creationflags=0x08000000)
    if result.returncode:
        raise RuntimeError(result.stderr.strip())
    return json.loads(result.stdout)


def read_state():
    # Constant target; no shell-interpolated user input and no mutating cmdlets.
    return powershell(r"""
$ErrorActionPreference='Stop'
[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)
$targetId='USB\VID_05AC&PID_12AB\0000811000123D090285401E'
$device=Get-PnpDevice -PresentOnly -InstanceId $targetId
$properties=@{}
Get-PnpDeviceProperty -InstanceId $targetId | ForEach-Object {$properties[$_.KeyName]=$_.Data}
$other=@(Get-CimInstance Win32_PnPEntity -Filter "Service='libusb0'" |
  Where-Object {$_.Present -and $_.PNPDeviceID -ne $targetId} | Select-Object -ExpandProperty PNPDeviceID)
$drivers=@(Get-CimInstance Win32_SystemDriver | Where-Object Name -in 'libusb0','UsbDk' | Select-Object Name,State,PathName)
$apps=@(Get-CimInstance Win32_Process | Where-Object Name -in 'Controller Mapping.exe','mapper-backend.exe' | Select-Object ProcessId,ExecutablePath)
$appleParents=@(Get-PnpDevice -PresentOnly | Where-Object {$_.InstanceId -like 'USB\VID_05AC&PID_*' -and $_.InstanceId -notmatch '&MI_'} | Select-Object -ExpandProperty InstanceId)
[pscustomobject]@{target=$targetId;status=[string]$device.Status;service=$properties.DEVPKEY_Device_Service;
 inf=$properties.DEVPKEY_Device_DriverInfPath;version=$properties.DEVPKEY_Device_DriverVersion;
 stack=@($properties.DEVPKEY_Device_Stack);upper=@($properties.DEVPKEY_Device_UpperFilters);
 lower=@($properties.DEVPKEY_Device_LowerFilters);otherLibusbDevices=$other;drivers=$drivers;apps=$apps;
 restartRequired=[bool]$properties.DEVPKEY_Device_IsRebootRequired;appleParents=$appleParents} | ConvertTo-Json -Depth 5 -Compress
""")


def validate_baseline(state):
    if state.get("target") != TARGET or state.get("status") != "OK":
        raise ValueError("Exact iPad is absent or not started")
    if state.get("restartRequired"):
        raise ValueError("Windows still marks this device as requiring a reboot; no driver change attempted")
    if state.get("appleParents", [TARGET]) != [TARGET]:
        raise ValueError("Another Apple parent is connected; refuse a shared management-service transition")
    if state.get("service") != "usbccgp" or state.get("inf") != "oem36.inf":
        raise ValueError("Original Apple binding differs; prepare a fresh reviewed plan")
    upper = [x for x in state.get("upper", []) if x]
    lower = [x for x in state.get("lower", []) if x]
    if upper or lower != ["AppleLowerFilter"]:
        raise ValueError("Unexpected target filter chain")
    if state.get("otherLibusbDevices"):
        raise ValueError("Another present device uses the shared libusb0 service")
    if any(row["State"] != "Stopped" for row in state.get("drivers", [])):
        raise ValueError("An old libusb0/UsbDk kernel driver is still running")


def package_receipt():
    if digest(PACKAGE / "amd64/libusb0.sys") != EXPECTED_SYS or digest(PACKAGE / "amd64/libusb0.dll") != EXPECTED_DLL:
        raise ValueError("Reviewed x64 package binary hash mismatch")
    for name in ("libusb0.inf", "amd64/libusb0.sys", "amd64/libusb0.dll", "x86/libusb0_x86.dll"):
        result = subprocess.run([str(SIGNTOOL), "verify", "/kp", "/c", str(PACKAGE / "libusb0.cat"), str(PACKAGE / name)],
            capture_output=True, timeout=30, creationflags=0x08000000)
        if result.returncode:
            raise RuntimeError("Kernel catalog verification failed for " + name)
    return {str(path.relative_to(PACKAGE)).replace("\\", "/"): digest(path)
            for path in PACKAGE.rglob("*") if path.is_file() and path.suffix in (".inf", ".cat", ".sys", ".dll")}


def service_values():
    import winreg
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, SERVICE_KEY) as key:
        result = []
        for index in range(winreg.QueryInfoKey(key)[1]):
            name, value, kind = winreg.EnumValue(key, index)
            result.append([name, value.hex() if isinstance(value, bytes) else value, kind])
        return result


def select_node(rows, *, original=False):
    matches = [(info, row) for info, row in rows if original or
               (row["version"] == "1.4.0.2" and row["section"].upper().startswith("LIBUSB_WIN32_DEV_NEW"))]
    if len(matches) != 1:
        raise ValueError("Driver selection is absent or ambiguous; refusing to choose by rank")
    return matches[0]


def prepare(snapshot):
    state = read_state()
    validate_baseline(state)
    files = package_receipt()
    setup = Setup()
    with setup.nodes(PACKAGE / "libusb0.inf") as (_, _, rows):
        candidate = select_node(rows)[1]
    original_inf = Path(os.environ["WINDIR"]) / "INF" / state["inf"]
    with setup.nodes(original_inf, compatible=True) as (_, _, rows):
        original = select_node(rows, original=True)[1]
    with setup.nodes(original_inf, compatible=True) as (handle, device, _):
        initial_config = setup.initial_config(handle, device)
    sys.path.insert(0, str(ROOT / "src"))
    from controller_mapper.usb_descriptor_probe import WindowsHubReader
    descriptors = WindowsHubReader().probe(UDID)
    if not descriptors.get("exactSerialVerified"):
        raise ValueError("Exact serial could not be read")
    report = {"schema": 1, "state": state, "candidate": candidate, "original": original,
        "package": str(PACKAGE), "files": files, "originalInf": str(original_inf),
        "originalInfSha256": digest(original_inf), "serviceValues": service_values(),
        "initialConfigValue": initial_config,
        "descriptors": descriptors, "sourceSha256": digest(__file__),
        "driverChanged": False, "touchesSent": False,
        "note": "Explicit nonmatching signed-INF device selection; runtime driver trial still requires human approval"}
    snapshot.parent.mkdir(parents=True, exist_ok=True)
    with snapshot.open("x", encoding="utf-8") as output:
        json.dump(report, output, ensure_ascii=False, indent=2)
    return {"prepared": True, "snapshot": str(snapshot), "sha256": digest(snapshot),
            "candidate": candidate, "original": original, "driverChanged": False}


class ServiceStatus(C.Structure):
    _fields_ = [(name, W.DWORD) for name in (
        "serviceType", "currentState", "controlsAccepted", "win32ExitCode",
        "serviceExitCode", "checkPoint", "waitHint", "processId", "serviceFlags")]


@contextlib.contextmanager
def pause_apple_management():
    """Release the sole iPad's old MI_01 handle before its driver is changed."""
    api = C.WinDLL("advapi32", use_last_error=True)
    api.OpenSCManagerW.argtypes, api.OpenSCManagerW.restype = [W.LPCWSTR, W.LPCWSTR, W.DWORD], W.HANDLE
    api.OpenServiceW.argtypes, api.OpenServiceW.restype = [W.HANDLE, W.LPCWSTR, W.DWORD], W.HANDLE
    api.CloseServiceHandle.argtypes = [W.HANDLE]
    api.ControlService.argtypes = [W.HANDLE, W.DWORD, C.POINTER(ServiceStatus)]
    api.QueryServiceStatusEx.argtypes = [W.HANDLE, W.DWORD, C.c_void_p, W.DWORD, C.POINTER(W.DWORD)]
    api.StartServiceW.argtypes = [W.HANDLE, W.DWORD, C.c_void_p]
    manager = api.OpenSCManagerW(None, None, 1)
    if not manager:
        raise C.WinError(C.get_last_error())
    service = api.OpenServiceW(manager, "Apple Mobile Device Service", 0x34)
    api.CloseServiceHandle(manager)
    if not service:
        raise C.WinError(C.get_last_error())

    def state():
        status, needed = ServiceStatus(), W.DWORD()
        Setup.check(api.QueryServiceStatusEx(service, 0, C.byref(status), C.sizeof(status), C.byref(needed)), "read Apple management service")
        return status.currentState

    def wait(wanted):
        deadline = time.monotonic() + 10
        while state() != wanted:
            if time.monotonic() >= deadline:
                raise TimeoutError("Apple management service did not complete its bounded transition")
            time.sleep(0.1)

    was_running = state() == 4
    try:
        if was_running:
            status = ServiceStatus()
            Setup.check(api.ControlService(service, 1, C.byref(status)), "release old Apple management handles")
            wait(1)
        elif state() != 1:
            raise RuntimeError("Apple management service is already transitioning")
        yield
    finally:
        try:
            if was_running and state() != 4:
                Setup.check(api.StartServiceW(service, 0, None), "restore Apple management service")
                wait(4)
        finally:
            api.CloseServiceHandle(service)


def execute(action, snapshot, receipt_sha, approved_target):
    if action not in ("install", "restore"):
        raise ValueError("Unsupported driver action")
    if approved_target != UDID or digest(snapshot) != receipt_sha:
        raise ValueError("Explicit target approval or snapshot digest does not match")
    report = json.loads(snapshot.read_text(encoding="utf-8"))
    if report.get("sourceSha256") != digest(__file__) or report.get("state", {}).get("target") != TARGET:
        raise ValueError("Prepared source/target changed; prepare a new reviewed plan")
    if package_receipt() != report["files"] or digest(report["originalInf"]) != report["originalInfSha256"]:
        raise ValueError("Original or candidate signed package changed")
    if not C.windll.shell32.IsUserAnAdmin():
        raise PermissionError("Run the reviewed command in an elevated terminal after confirmation")
    state = read_state()
    if state.get("apps"):
        raise RuntimeError("Stop the workbench and its backend before changing the device driver")
    if state.get("otherLibusbDevices"):
        raise RuntimeError("Another device now uses libusb0; no change attempted")
    if state.get("appleParents") != [TARGET]:
        raise RuntimeError("Apple devices changed; no shared service transition attempted")
    setup = Setup()

    def restore():
        with setup.nodes(report["originalInf"], compatible=True) as (handle, device, rows):
            info, _ = select_node(rows, original=True)
            for name, values in (("UpperFilters", report["state"]["upper"]), ("LowerFilters", report["state"]["lower"])):
                setup.set_filters(handle, device, name, [v for v in values if v])
            restart = setup.install_node(handle, device, info)
            setup.initial_config(handle, device, restore=True, saved=report.get("initialConfigValue"))
        # Keep the original system binary; restore service registration only
        # after the new driver is no longer running or used by another device.
        restored = read_state()
        active = next((row for row in restored["drivers"] if row["Name"] == "libusb0"), None)
        if not restored["otherLibusbDevices"] and (not active or active["State"] == "Stopped"):
            import winreg
            saved = {name.lower() for name, _, _ in report["serviceValues"]}
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, SERVICE_KEY, 0, winreg.KEY_READ | winreg.KEY_SET_VALUE) as key:
                current = [winreg.EnumValue(key, i)[0] for i in range(winreg.QueryInfoKey(key)[1])]
                for name in current:
                    if name.lower() not in saved:
                        winreg.DeleteValue(key, name)
                for name, value, kind in report["serviceValues"]:
                    winreg.SetValueEx(key, name, 0, kind, bytes.fromhex(value) if kind == winreg.REG_BINARY else value)
        kernel_stopped = not active or active["State"] == "Stopped"
        return {"restored": kernel_stopped and restored["service"] == "usbccgp" and restored["inf"] == report["state"]["inf"],
                "restartRequired": restart or not kernel_stopped, "state": read_state()}

    if action == "restore":
        with pause_apple_management():
            return restore()
    validate_baseline(state)
    for key in ("service", "inf", "version", "stack", "upper", "lower"):
        if state[key] != report["state"][key]:
            raise ValueError("Target binding changed after preparation: " + key)
    with pause_apple_management():
        staged = setup.stage(PACKAGE / "libusb0.inf")
        changed = False
        try:
            with setup.nodes(staged) as (handle, device, rows):
                info, _ = select_node(rows)
                changed = True
                setup.set_filters(handle, device, "LowerFilters", [])
                restart = setup.install_node(handle, device, info)
            after = read_state()
            print(json.dumps({"installObservation": {"restartRequired": restart, "state": after}}, ensure_ascii=False), file=sys.stderr)
            actual = [str(row).lower() for row in after["stack"]]
            passed = after["service"] == "libusb0" and after["version"] == "1.4.0.2" and any("libusb0" in row for row in actual) and not any("apple" in row or "usbdk" in row for row in actual)
            if restart or after.get("restartRequired") or not passed:
                raise RuntimeError("WDM stack is not ready without a Windows restart; native capture was not attempted")
            return {"installed": True, "restartRequired": False, "state": after,
                    "captureStarted": False, "touchesSent": False}
        except BaseException:
            if changed:
                rollback = restore()
                print(json.dumps({"automaticRollback": rollback}, ensure_ascii=False), file=sys.stderr)
            raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "install", "restore"), nargs="?", default="prepare")
    parser.add_argument("--snapshot", type=Path, required=True)
    parser.add_argument("--sha256")
    parser.add_argument("--approve-target")
    parser.add_argument("--execute", action="store_true")
    args = parser.parse_args()
    if args.action == "prepare":
        if args.execute:
            parser.error("prepare never executes system changes")
        result = prepare(args.snapshot.resolve())
    else:
        if not args.execute:
            parser.error("No driver action executed; explicit --execute is required after human confirmation")
        result = execute(args.action, args.snapshot.resolve(), args.sha256, args.approve_target)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
