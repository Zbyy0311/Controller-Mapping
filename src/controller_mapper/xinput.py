"""Read standard Windows XInput without installing a controller driver."""

from __future__ import annotations

import ctypes
import sys
from dataclasses import dataclass

from .model import ControllerState


class XInputUnavailable(RuntimeError):
    pass


class _Gamepad(ctypes.Structure):
    _fields_ = [
        ("buttons", ctypes.c_uint16),
        ("lt", ctypes.c_uint8),
        ("rt", ctypes.c_uint8),
        ("lx", ctypes.c_int16),
        ("ly", ctypes.c_int16),
        ("rx", ctypes.c_int16),
        ("ry", ctypes.c_int16),
    ]


class _State(ctypes.Structure):
    _fields_ = [("packet", ctypes.c_uint32), ("gamepad", _Gamepad)]


BUTTONS = {
    0x0001: "dpad_up", 0x0002: "dpad_down", 0x0004: "dpad_left", 0x0008: "dpad_right",
    0x0010: "start", 0x0020: "back", 0x0040: "ls", 0x0080: "rs",
    0x0100: "lb", 0x0200: "rb", 0x1000: "a", 0x2000: "b", 0x4000: "x", 0x8000: "y",
}


def normalize_axis(value: int) -> float:
    return value / (32768.0 if value < 0 else 32767.0)


def decode_state(gamepad: _Gamepad) -> ControllerState:
    return ControllerState(
        buttons=frozenset(name for mask, name in BUTTONS.items() if gamepad.buttons & mask),
        lx=normalize_axis(gamepad.lx), ly=-normalize_axis(gamepad.ly),
        rx=normalize_axis(gamepad.rx), ry=-normalize_axis(gamepad.ry),
        lt=gamepad.lt / 255.0, rt=gamepad.rt / 255.0,
    )


@dataclass(frozen=True)
class ControllerInfo:
    index: int
    description: str


class XInputReader:
    def __init__(self, index: int = 0):
        if not 0 <= index <= 3:
            raise ValueError("XInput slot must be 0..3")
        if sys.platform != "win32":
            raise XInputUnavailable("此版本的手柄输入需要 Windows XInput。")
        self.index = index
        self._dll = None
        for name in ("xinput1_4.dll", "xinput1_3.dll", "xinput9_1_0.dll"):
            try:
                self._dll = ctypes.WinDLL(name)
                break
            except OSError:
                continue
        if self._dll is None:
            raise XInputUnavailable("未找到 Windows XInput。")
        self._get_state = self._dll.XInputGetState
        self._get_state.argtypes = [ctypes.c_uint32, ctypes.POINTER(_State)]
        self._get_state.restype = ctypes.c_uint32

    def read(self) -> ControllerState:
        raw = _State()
        result = self._get_state(self.index, ctypes.byref(raw))
        if result == 1167:  # ERROR_DEVICE_NOT_CONNECTED
            return ControllerState(connected=False)
        if result:
            raise XInputUnavailable(f"XInputGetState failed: {result}")
        return decode_state(raw.gamepad)

    @classmethod
    def discover(cls) -> list[ControllerInfo]:
        return [ControllerInfo(i, f"XInput 手柄 #{i}") for i in range(4) if cls(i).read().connected]


def emergency_pressed() -> bool:
    """Global F8 stop key, including while another application has focus."""
    if sys.platform != "win32":
        return False
    return bool(ctypes.windll.user32.GetAsyncKeyState(0x77) & 0x8000)
