"""Pure data models and JSON profile validation for controller mapping."""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import math
from pathlib import Path
from types import MappingProxyType
from typing import Any, Mapping


_ORIENTATIONS = frozenset({"portrait", "landscape-left", "landscape-right"})


def _finite_number(value: Any, field_name: str) -> float:
    """Return a finite float, rejecting bools and non-JSON numeric types."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field_name} must be a finite number")
    try:
        converted = float(value)
    except (OverflowError, ValueError) as exc:
        raise ValueError(f"{field_name} must be a finite number") from exc
    if not math.isfinite(converted):
        raise ValueError(f"{field_name} must be a finite number")
    return converted


def _bounded_number(value: Any, field_name: str, minimum: float, maximum: float) -> float:
    converted = _finite_number(value, field_name)
    if not minimum <= converted <= maximum:
        raise ValueError(f"{field_name} must be between {minimum} and {maximum}")
    return converted


def _bounded_integer(value: Any, field_name: str, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{field_name} must be an integer between {minimum} and {maximum}")
    if not minimum <= value <= maximum:
        raise ValueError(f"{field_name} must be an integer between {minimum} and {maximum}")
    return value


@dataclass(frozen=True, slots=True)
class Point:
    """A normalized coordinate in the selected profile orientation."""

    x: float
    y: float

    def __post_init__(self) -> None:
        object.__setattr__(self, "x", _bounded_number(self.x, "x", 0.0, 1.0))
        object.__setattr__(self, "y", _bounded_number(self.y, "y", 0.0, 1.0))


@dataclass(frozen=True, slots=True)
class StickRegion:
    """Center and per-axis radius of a normalized analog stick area."""

    center: Point
    radius: Point

    def __post_init__(self) -> None:
        if not isinstance(self.center, Point) or not isinstance(self.radius, Point):
            raise ValueError("stick center and radius must be Point values")
        if (
            self.center.x - self.radius.x < 0.0
            or self.center.x + self.radius.x > 1.0
            or self.center.y - self.radius.y < 0.0
            or self.center.y + self.radius.y > 1.0
        ):
            raise ValueError("stick center and radius must fit within normalized bounds")

    @classmethod
    def from_dict(cls, value: Any, field_name: str = "stick") -> StickRegion:
        if not isinstance(value, dict):
            raise ValueError(f"{field_name} must be an object")
        extra = set(value) - {"center", "radius"}
        missing = {"center", "radius"} - set(value)
        if extra or missing:
            detail = []
            if missing:
                detail.append(f"missing {', '.join(sorted(missing))}")
            if extra:
                detail.append(f"unknown {', '.join(sorted(extra))}")
            raise ValueError(f"{field_name}: {'; '.join(detail)}")
        return cls(
            center=_point_from_pair(value["center"], f"{field_name}.center"),
            radius=_point_from_pair(value["radius"], f"{field_name}.radius"),
        )

    def to_dict(self) -> dict[str, list[float]]:
        return {
            "center": [self.center.x, self.center.y],
            "radius": [self.radius.x, self.radius.y],
        }


def _point_from_pair(value: Any, field_name: str) -> Point:
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise ValueError(f"{field_name} must contain exactly two coordinates")
    return Point(
        _bounded_number(value[0], f"{field_name}[0]", 0.0, 1.0),
        _bounded_number(value[1], f"{field_name}[1]", 0.0, 1.0),
    )


@dataclass(frozen=True, slots=True)
class ControllerState:
    """A hardware-independent snapshot of controller inputs.

    Stick axes are in [-1, 1], with positive y pointing down. Triggers are in
    [0, 1]. Platform adapters are responsible for normalizing their values.
    """

    buttons: frozenset[str] = frozenset()
    lx: float = 0.0
    ly: float = 0.0
    rx: float = 0.0
    ry: float = 0.0
    lt: float = 0.0
    rt: float = 0.0
    connected: bool = True

    def __post_init__(self) -> None:
        if not isinstance(self.buttons, frozenset):
            raise ValueError("buttons must be a frozenset of names")
        if any(not isinstance(button, str) or not button for button in self.buttons):
            raise ValueError("button names must be non-empty strings")
        for name in ("lx", "ly", "rx", "ry"):
            object.__setattr__(self, name, _bounded_number(getattr(self, name), name, -1.0, 1.0))
        for name in ("lt", "rt"):
            object.__setattr__(self, name, _bounded_number(getattr(self, name), name, 0.0, 1.0))
        if not isinstance(self.connected, bool):
            raise ValueError("connected must be a bool")


@dataclass(frozen=True, slots=True)
class Contact:
    """One native HID contact; coordinates use the inclusive 0..65535 range."""

    identity: int
    x: int
    y: int
    touching: bool = True

    def __post_init__(self) -> None:
        for name, minimum, maximum in (
            ("identity", 0, 4),
            ("x", 0, 65535),
            ("y", 0, 65535),
        ):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
                raise ValueError(f"{name} must be an integer between {minimum} and {maximum}")
        if not isinstance(self.touching, bool):
            raise ValueError("touching must be a bool")


@dataclass(frozen=True, slots=True)
class Profile:
    """Validated mapping configuration with JSON load/save helpers."""

    name: str
    left_stick: StickRegion
    buttons: Mapping[str, Point] = field(default_factory=dict)
    orientation: str = "portrait"
    deadzone: float = 0.15
    threshold: float = 0.55
    poll_hz: int = 60
    keepalive_ms: int = 100
    right_stick: StickRegion | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("name must be a non-empty string")
        if not isinstance(self.orientation, str) or self.orientation not in _ORIENTATIONS:
            raise ValueError("orientation must be portrait, landscape-left, or landscape-right")
        if not isinstance(self.left_stick, StickRegion):
            raise ValueError("left_stick must be a StickRegion")
        if self.right_stick is not None and not isinstance(self.right_stick, StickRegion):
            raise ValueError("right_stick must be None or a StickRegion")
        object.__setattr__(self, "deadzone", _bounded_number(self.deadzone, "deadzone", 0.0, 0.9))
        object.__setattr__(self, "threshold", _bounded_number(self.threshold, "threshold", 0.0, 1.0))
        if self.threshold == 0:
            raise ValueError("threshold must be greater than zero so resting triggers do not press")
        object.__setattr__(self, "poll_hz", _bounded_integer(self.poll_hz, "poll_hz", 1, 500))
        object.__setattr__(self, "keepalive_ms", _bounded_integer(self.keepalive_ms, "keepalive_ms", 20, 1000))

        if not isinstance(self.buttons, Mapping):
            raise ValueError("buttons must be an object mapping names to points")
        normalized_buttons: dict[str, Point] = {}
        for button, point in self.buttons.items():
            if not isinstance(button, str) or not button:
                raise ValueError("button mapping names must be non-empty strings")
            if not isinstance(point, Point):
                raise ValueError(f"buttons[{button!r}] must be a Point")
            normalized_buttons[button] = point
        object.__setattr__(self, "buttons", MappingProxyType(normalized_buttons))

    @classmethod
    def from_dict(cls, value: Any) -> Profile:
        if not isinstance(value, dict):
            raise ValueError("profile JSON must contain an object")
        allowed = {
            "name",
            "orientation",
            "deadzone",
            "threshold",
            "poll_hz",
            "keepalive_ms",
            "left_stick",
            "right_stick",
            "buttons",
        }
        extra = set(value) - allowed
        if extra:
            raise ValueError(f"unknown profile fields: {', '.join(sorted(extra))}")
        if "name" not in value or "left_stick" not in value:
            missing = [key for key in ("name", "left_stick") if key not in value]
            raise ValueError(f"missing profile fields: {', '.join(missing)}")

        raw_buttons = value.get("buttons", {})
        if not isinstance(raw_buttons, dict):
            raise ValueError("buttons must be an object mapping names to coordinates")
        buttons = {
            button: _point_from_pair(coords, f"buttons.{button}")
            for button, coords in raw_buttons.items()
        }
        raw_right = value.get("right_stick")
        return cls(
            name=value["name"],
            orientation=value.get("orientation", "portrait"),
            deadzone=value.get("deadzone", 0.15),
            threshold=value.get("threshold", 0.55),
            poll_hz=value.get("poll_hz", 60),
            keepalive_ms=value.get("keepalive_ms", 100),
            left_stick=StickRegion.from_dict(value["left_stick"], "left_stick"),
            right_stick=None if raw_right is None else StickRegion.from_dict(raw_right, "right_stick"),
            buttons=buttons,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "orientation": self.orientation,
            "deadzone": self.deadzone,
            "threshold": self.threshold,
            "poll_hz": self.poll_hz,
            "keepalive_ms": self.keepalive_ms,
            "left_stick": self.left_stick.to_dict(),
            "right_stick": None if self.right_stick is None else self.right_stick.to_dict(),
            "buttons": {
                button: [point.x, point.y]
                for button, point in sorted(self.buttons.items())
            },
        }

    @classmethod
    def load(cls, path: str | Path) -> Profile:
        """Load and validate a UTF-8 JSON profile from ``path``."""
        profile_path = Path(path)
        try:
            raw = json.loads(profile_path.read_text(encoding="utf-8-sig"))
        except json.JSONDecodeError as exc:
            raise ValueError(f"invalid profile JSON in {profile_path}: {exc.msg}") from exc
        return cls.from_dict(raw)

    def save(self, path: str | Path) -> None:
        """Write this profile as readable UTF-8 JSON."""
        Path(path).write_text(
            json.dumps(self.to_dict(), ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
