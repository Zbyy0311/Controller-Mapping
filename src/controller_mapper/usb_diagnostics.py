"""Read-only, bounded USB connection diagnostics for the selected iPad."""
from __future__ import annotations

import asyncio
import contextlib
import json
import re
import subprocess
import sys
from typing import Any

from pymobiledevice3.usbmux import list_devices

_MUX_TIMEOUT_SECONDS = 2.0
_WINDOWS_TIMEOUT_SECONDS = 3.0
_UDID_RE = re.compile(r"[A-Za-z0-9-]{8,64}\Z")
_NORMALIZE_RE = re.compile(r"[^A-Za-z0-9]")
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

_MESSAGES = {
    "usbmux_empty": "Windows 仍识别到 iPad，但 Apple USB 视频/调试通道未枚举到设备。请解锁并重插；若仍无效，再重启 iPad。",
    "device_not_found": "Apple USB 视频/调试设备列表中未找到所选 iPad。请确认所选设备并检查 Apple 设备连接。",
    "usbmux_unavailable": "无法查询 Apple USB 视频/调试设备列表。请检查 Apple Mobile Device Service 与 Apple 设备连接后重试。",
    "developer_mode_off": "此 iPad 未开启开发者模式。请在 iPad 设置中开启开发者模式后重试。",
    "locked_or_untrusted": "请解锁 iPad，并在提示中选择“信任此电脑”后重试。",
    "usb_connection_failed": "USB 连接未能启动，请检查 iPad 解锁状态与连接后重试。",
}

# The UDID is sent as a JSON string on stdin. It is never interpolated into
# PowerShell source or interpreted by a shell. This fixed script only reads
# PnP, service, listener, and pair-record existence metadata.
_WINDOWS_SNAPSHOT_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$inputJson = [Console]::In.ReadLine()
$udid = [string](ConvertFrom-Json -InputObject $inputJson)
$target = ([regex]::Replace($udid, '[^A-Za-z0-9]', '')).ToUpperInvariant()

function ErrorText($record) {
    $message = [string]$record.Exception.Message
    if ($message.Length -gt 300) { return $message.Substring(0, 300) }
    return $message
}

$devicePresent = $null
$deviceClass = $null
$friendlyName = $null
$pnpError = $null
try {
    $devicePresent = $false
    foreach ($device in @(Get-PnpDevice -PresentOnly -ErrorAction Stop)) {
        $instanceId = [string]$device.InstanceId
        if ($instanceId -match '^USB\\VID_05AC&PID_[^\\]+\\(?<serial>[^\\]+)$') {
            $serial = ([regex]::Replace($Matches['serial'], '[^A-Za-z0-9]', '')).ToUpperInvariant()
            if ([string]::Equals($serial, $target, [StringComparison]::OrdinalIgnoreCase)) {
                $devicePresent = $true
                $deviceClass = [string]$device.Class
                $friendlyName = [string]$device.FriendlyName
                break
            }
        }
    }
} catch { $devicePresent = $null; $pnpError = ErrorText $_ }

$amdsState = $null
$serviceError = $null
try {
    $service = Get-Service -ErrorAction Stop |
        Where-Object {
            $_.Name -ieq 'Apple Mobile Device Service' -or
            $_.Name -ieq 'AppleMobileDeviceService' -or
            $_.DisplayName -ieq 'Apple Mobile Device Service'
        } |
        Select-Object -First 1
    if ($null -ne $service) { $amdsState = [string]$service.Status }
} catch { $serviceError = ErrorText $_ }

$portListening = $null
$listenerError = $null
try {
    $listeners = [Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners()
    $portListening = [bool](@($listeners | Where-Object { $_.Port -eq 27015 }).Count -gt 0)
} catch { $listenerError = ErrorText $_ }

$pairRecordExists = $null
$pairRecordError = $null
try {
    $programData = [Environment]::GetFolderPath('CommonApplicationData')
    $serial = [regex]::Replace($udid, '[^A-Za-z0-9]', '')
    $recordPaths = @(
        (Join-Path $programData ("Apple\Lockdown\{0}.plist" -f $udid)),
        (Join-Path $programData ("Apple\Lockdown\{0}.plist" -f $serial))
    )
    $pairRecordExists = [bool](@($recordPaths | Where-Object { Test-Path -LiteralPath $_ -PathType Leaf }).Count -gt 0)
} catch { $pairRecordExists = $null; $pairRecordError = ErrorText $_ }

[ordered]@{
    device_present = $devicePresent
    device_class = $deviceClass
    friendly_name = $friendlyName
    amds_state = $amdsState
    port_27015_listening = $portListening
    pair_record_exists = $pairRecordExists
    errors = [ordered]@{
        pnp = $pnpError
        service = $serviceError
        listener = $listenerError
        pair_record = $pairRecordError
    }
} | ConvertTo-Json -Depth 4 -Compress
""".strip()


class UsbConnectionError(RuntimeError):
    """A classified USB preflight failure with its diagnostic evidence."""

    def __init__(self, code: str, message: str | None = None, diagnostics: dict | None = None):
        self.code = code
        self.diagnostics = diagnostics
        super().__init__(message or _MESSAGES.get(code, _MESSAGES["usb_connection_failed"]))


def _normalize_udid(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    return _NORMALIZE_RE.sub("", value).upper()


def _validated_udid(udid: str) -> str:
    if not isinstance(udid, str):
        raise ValueError("USB diagnostics require a device UDID")
    value = udid.strip()
    if not _UDID_RE.fullmatch(value) or len(_normalize_udid(value)) < 8:
        raise ValueError("USB diagnostics require a valid device UDID")
    return value


def _empty_windows_snapshot(*, available: bool, status: str) -> dict:
    return {
        "available": available,
        "query_status": status,
        "device_present": None,
        "device_class": None,
        "friendly_name": None,
        "amds_state": None,
        "port_27015_listening": None,
        "pair_record_exists": None,
        "errors": {},
    }


def _device_serial_matches(device: Any, normalized_udid: str) -> bool:
    serial = getattr(device, "serial", None)
    if isinstance(serial, str):
        return _normalize_udid(serial) == normalized_udid

    # Keep compatibility with mux-like device objects that expose only the
    # library matcher. Real pymobiledevice3 devices also expose ``serial``.
    matcher = getattr(device, "matches_udid", None)
    if callable(matcher):
        try:
            return bool(matcher(normalized_udid))
        except Exception:
            return False
    return False


async def _collect_usbmux(udid: str) -> dict:
    try:
        devices = await asyncio.wait_for(list_devices(), timeout=_MUX_TIMEOUT_SECONDS)
    except asyncio.TimeoutError:
        return {"status": "timeout", "devices": [], "matching_device": None, "error": "query timed out"}
    except Exception as exc:
        return {"status": "error", "devices": [], "matching_device": None, "error": str(exc)[:500]}

    normalized_udid = _normalize_udid(udid)
    reported_devices = []
    matching_device = None
    matching_usb_device = None
    for device in devices:
        serial = getattr(device, "serial", None)
        connection_type = getattr(device, "connection_type", None)
        record = {
            "serial": serial if isinstance(serial, str) else None,
            "connection_type": connection_type if isinstance(connection_type, str) else None,
        }
        reported_devices.append(record)
        if matching_device is None and _device_serial_matches(device, normalized_udid):
            matching_device = record
        if (_device_serial_matches(device, normalized_udid) and
                isinstance(connection_type, str) and connection_type.casefold() == "usb" and
                matching_usb_device is None):
            matching_usb_device = record

    return {
        "status": "ok",
        "devices": reported_devices,
        "matching_device": matching_device,
        "matching_usb_device": matching_usb_device,
        "error": None,
    }


async def _terminate_process(process: Any) -> None:
    if process.returncode is None:
        with contextlib.suppress(ProcessLookupError):
            process.kill()
    # Reap the PowerShell process after termination so timeout/cancellation
    # cannot leave this subprocess running in the background.
    with contextlib.suppress(ProcessLookupError):
        await asyncio.shield(process.wait())


async def _spawn_powershell(udid: str):
    spawn = asyncio.create_task(asyncio.create_subprocess_exec(
        "powershell.exe",
        "-NoLogo",
        "-NoProfile",
        "-NonInteractive",
        "-Command",
        _WINDOWS_SNAPSHOT_SCRIPT,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        creationflags=_CREATE_NO_WINDOW,
    ))
    try:
        return await asyncio.shield(spawn)
    except asyncio.CancelledError:
        # If cancellation races process creation, wait for the handle and then
        # terminate/reap it instead of abandoning an untracked child.
        try:
            process = await spawn
        except Exception:
            raise
        await _terminate_process(process)
        raise


async def _query_windows(udid: str) -> dict:
    process = await _spawn_powershell(udid)
    try:
        stdout, stderr = await asyncio.wait_for(
            process.communicate(input=(json.dumps(udid) + "\n").encode("ascii")),
            timeout=_WINDOWS_TIMEOUT_SECONDS,
        )
    except BaseException:
        await _terminate_process(process)
        raise

    if process.returncode != 0:
        detail = stderr.decode("utf-8", errors="replace").strip()[:500]
        raise RuntimeError(detail or f"PowerShell exited with status {process.returncode}")
    try:
        result = json.loads(stdout.decode("utf-8", errors="replace"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuntimeError("PowerShell returned invalid diagnostic data") from exc
    if not isinstance(result, dict):
        raise RuntimeError("PowerShell returned an invalid diagnostic object")
    return result


async def _collect_windows(udid: str) -> dict:
    if sys.platform != "win32":
        return _empty_windows_snapshot(available=False, status="not_supported")
    try:
        result = await _query_windows(udid)
    except asyncio.TimeoutError:
        snapshot = _empty_windows_snapshot(available=True, status="timeout")
        snapshot["error"] = "PowerShell query timed out"
        return snapshot
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        snapshot = _empty_windows_snapshot(available=True, status="error")
        snapshot["error"] = str(exc)[:500]
        return snapshot

    return {
        "available": True,
        "query_status": "ok",
        "device_present": result.get("device_present") if isinstance(result.get("device_present"), bool) else None,
        "device_class": result.get("device_class") if isinstance(result.get("device_class"), str) else None,
        "friendly_name": result.get("friendly_name") if isinstance(result.get("friendly_name"), str) else None,
        "amds_state": result.get("amds_state") if isinstance(result.get("amds_state"), str) else None,
        "port_27015_listening": result.get("port_27015_listening") if isinstance(result.get("port_27015_listening"), bool) else None,
        "pair_record_exists": result.get("pair_record_exists") if isinstance(result.get("pair_record_exists"), bool) else None,
        "errors": result.get("errors") if isinstance(result.get("errors"), dict) else {},
    }


async def collect_usb_diagnostics(udid: str) -> dict:
    """Collect one bounded mux enumeration and, on Windows, one read-only snapshot."""
    selected_udid = _validated_udid(udid)
    mux_task = asyncio.create_task(_collect_usbmux(selected_udid))
    windows_task = asyncio.create_task(_collect_windows(selected_udid))
    try:
        mux, windows = await asyncio.gather(mux_task, windows_task)
    except asyncio.CancelledError:
        mux_task.cancel()
        windows_task.cancel()
        await asyncio.gather(mux_task, windows_task, return_exceptions=True)
        raise
    return {"udid": selected_udid, "usbmux": mux, "windows": windows}


async def check_usb_connection(udid: str) -> dict:
    """Return diagnostics when the selected device is in mux over USB."""
    diagnostics = await collect_usb_diagnostics(udid)
    mux = diagnostics["usbmux"]
    windows = diagnostics["windows"]

    if mux["status"] != "ok":
        raise UsbConnectionError("usbmux_unavailable", diagnostics=diagnostics)
    if mux.get("matching_usb_device") is not None:
        return diagnostics
    if not mux["devices"] and windows.get("device_present") is True:
        raise UsbConnectionError("usbmux_empty", diagnostics=diagnostics)
    raise UsbConnectionError("device_not_found", diagnostics=diagnostics)


def _specific_error_code(exc: BaseException) -> str | None:
    class_name = type(exc).__name__.casefold()
    message = str(exc).casefold()
    if "developermode" in class_name or (
        ("developer mode" in message or "开发者模式" in message) and
        any(word in message for word in ("disabled", "not enabled", "off", "required", "尚未开启", "未开启"))
    ):
        return "developer_mode_off"
    if any(name in class_name for name in ("notpaired", "passcoderequired", "pairingdialog")) or any(
        phrase in message for phrase in (
            "device is locked", "locked device", "not paired", "pairing dialog",
            "trust this computer", "user denied pairing", "passcode is required",
        )
    ):
        return "locked_or_untrusted"
    if "devicenotfound" in class_name or "device not found" in message:
        return "device_not_found"
    return None


def _diagnostic_error_code(diagnostics: dict | None) -> str | None:
    if not isinstance(diagnostics, dict):
        return None
    mux = diagnostics.get("usbmux")
    if not isinstance(mux, dict):
        return None
    if mux.get("status") in ("timeout", "error"):
        return "usbmux_unavailable"
    if mux.get("status") != "ok":
        return None
    devices = mux.get("devices")
    if not isinstance(devices, list):
        return None
    matching_usb = mux.get("matching_usb_device")
    if matching_usb is not None:
        return None
    windows = diagnostics.get("windows")
    if not devices and isinstance(windows, dict) and windows.get("device_present") is True:
        return "usbmux_empty"
    return "device_not_found"


def describe_usb_error(exc: BaseException, diagnostics: dict | None = None) -> dict[str, str]:
    """Map a connection exception and optional diagnostics to UI-safe text."""
    code = _specific_error_code(exc)
    diagnostic_code = _diagnostic_error_code(diagnostics)
    if code not in ("developer_mode_off", "locked_or_untrusted"):
        code = diagnostic_code or code
    if code is None:
        candidate = getattr(exc, "code", None)
        if isinstance(candidate, str) and candidate in _MESSAGES:
            code = candidate
    if code is None:
        code = "usb_connection_failed"
    message = _MESSAGES[code]
    if code == "usb_connection_failed":
        message = str(exc).strip() or message
    return {"errorCode": code, "message": message}
