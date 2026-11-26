"""Pure-Python controller-to-HID mapping and five-contact state machine."""

from __future__ import annotations

import math
from typing import TypeAlias

from .model import Contact, ControllerState, Point, Profile, StickRegion


_HID_MAX = 65535
_MAX_CONTACTS = 5
_LEFT_STICK = ("stick", "left_stick")
_RIGHT_STICK = ("stick", "right_stick")
_InputKey: TypeAlias = tuple[str, str]


def _radial_deadzone(x: float, y: float, deadzone: float) -> tuple[float, float] | None:
    magnitude = math.hypot(x, y)
    if magnitude <= deadzone:
        return None
    clamped_magnitude = min(magnitude, 1.0)
    mapped_magnitude = (clamped_magnitude - deadzone) / (1.0 - deadzone)
    scale = mapped_magnitude / magnitude
    return x * scale, y * scale


class MappingEngine:
    """Map snapshots to stable HID contact IDs 0 through 4.

    Profile points are normalized in their declared orientation. ``portrait``
    uses ``(x, y)`` directly. ``landscape-left`` maps to ``(1-y, x)`` and
    ``landscape-right`` maps to ``(y, 1-x)`` in native portrait HID space.
    Names follow Apple's device-orientation values; landscape-left has been
    checked against a real iPad mini 6 on iPadOS 27.0.
    Each normalized HID coordinate is rounded after scaling by 65535.

    A newly allocated stick contact reports its configured center once, then
    follows the radial-deadzoned stick position on later updates. Existing
    held inputs keep their IDs; newly available IDs go to left stick, right
    stick, then mapped buttons in sorted-name order. A released ID is excluded
    from allocation until the next update. Inputs that remain active without a
    slot are exposed in ``dropped_inputs`` and are reconsidered on every update.

    ``now`` must be a finite, non-decreasing monotonic timestamp in seconds.
    """

    def __init__(self, profile: Profile, *, stick_settle_ms: float = 0.0) -> None:
        if not isinstance(profile, Profile):
            raise TypeError("profile must be a Profile")
        self.profile = profile
        if not math.isfinite(stick_settle_ms) or not 0 <= stick_settle_ms <= 100:
            raise ValueError("stick_settle_ms must be between 0 and 100")
        self._stick_settle_seconds = stick_settle_ms / 1000.0
        self._stick_started_at: dict[_InputKey, float] = {}
        self._rs_shares_right_stick = (
            profile.right_stick is not None
            and profile.buttons.get("rs") == profile.right_stick.center
        )
        self._assignments: dict[_InputKey, int] = {}
        self._points: dict[int, Point] = {}
        self._started_sticks: set[_InputKey] = set()
        self._dropped: tuple[str, ...] = ()
        self._last_report_time: float | None = None
        self._last_now: float | None = None

    @property
    def active_contacts(self) -> tuple[Contact, ...]:
        """Currently held contacts, ordered by persistent finger identity."""
        return tuple(
            self._contact(identity, self._points[identity], touching=True)
            for identity in sorted(self._points)
        )

    @property
    def dropped_inputs(self) -> tuple[str, ...]:
        """Active mapped inputs waiting for capacity, in acquisition priority order."""
        return self._dropped

    def update(self, state: ControllerState, now: float) -> list[Contact] | None:
        """Consume one controller snapshot and return a HID report if needed.

        Reports contain every currently held contact plus any contacts released
        in this update. A release appears once with its last reported point.
        ``None`` means the contact set and positions are unchanged and the
        keepalive interval has not elapsed.
        """
        if not isinstance(state, ControllerState):
            raise TypeError("state must be a ControllerState")
        if isinstance(now, bool) or not isinstance(now, (int, float)) or not math.isfinite(float(now)):
            raise ValueError("now must be a finite monotonic timestamp")
        timestamp = float(now)
        if self._last_now is not None and timestamp < self._last_now:
            raise ValueError("now must not move backwards")
        self._last_now = timestamp

        desired, targets, order = self._desired_inputs(state)
        if not state.connected:
            desired = set()
            targets = {}
            order = []

        released_ids: set[int] = set()
        released_contacts: list[Contact] = []
        for key in tuple(self._assignments):
            if key in desired:
                continue
            identity = self._assignments.pop(key)
            released_ids.add(identity)
            point = self._points.pop(identity)
            released_contacts.append(self._contact(identity, point, touching=False))
            self._started_sticks.discard(key)
            self._stick_started_at.pop(key, None)

        new_keys: set[_InputKey] = set()
        occupied = set(self._assignments.values())
        for key in order:
            if key in self._assignments:
                continue
            available = next(
                (
                    identity
                    for identity in range(_MAX_CONTACTS)
                    if identity not in occupied and identity not in released_ids
                ),
                None,
            )
            if available is None:
                continue
            self._assignments[key] = available
            occupied.add(available)
            new_keys.add(key)
            if key[0] == "stick":
                self._started_sticks.add(key)
                self._stick_started_at[key] = timestamp
                point = self._stick_region(key).center
            else:
                point = targets[key]
            self._points[available] = point

        moved = False
        for key, identity in tuple(self._assignments.items()):
            if key in new_keys:
                continue
            if key[0] == "stick":
                # Give the game's update loop a brief center-down phase before
                # dragging into the outer acceleration ring. Other fingers
                # continue to update while this new stick contact settles.
                point = self._stick_region(key).center if timestamp - self._stick_started_at[key] < self._stick_settle_seconds else targets[key]
            else:
                point = targets[key]
            if self._points[identity] != point:
                self._points[identity] = point
                moved = True

        self._dropped = tuple(
            self._display_name(key) for key in order if key not in self._assignments
        )
        current = list(self.active_contacts)
        report = sorted((*current, *released_contacts), key=lambda contact: contact.identity)
        changed = bool(new_keys or released_contacts or moved)
        keepalive_due = (
            bool(current)
            and self._last_report_time is not None
            and timestamp - self._last_report_time >= self.profile.keepalive_ms / 1000.0
        )
        if not changed and not keepalive_due:
            return None

        self._last_report_time = timestamp
        return report

    def release_all(self) -> list[Contact]:
        """Release every held contact once and clear queued inputs."""
        released = [
            self._contact(identity, self._points[identity], touching=False)
            for identity in sorted(self._points)
        ]
        self._assignments.clear()
        self._points.clear()
        self._started_sticks.clear()
        self._stick_started_at.clear()
        self._dropped = ()
        self._last_report_time = None
        return released

    def _desired_inputs(
        self, state: ControllerState
    ) -> tuple[set[_InputKey], dict[_InputKey, Point], list[_InputKey]]:
        targets: dict[_InputKey, Point] = {}
        order: list[_InputKey] = []

        left = self._stick_target(_LEFT_STICK, state.lx, state.ly, self.profile.left_stick)
        if left is not None:
            targets[_LEFT_STICK] = left
            order.append(_LEFT_STICK)

        right_region = self.profile.right_stick
        rs_pressed = self._rs_shares_right_stick and "rs" in state.buttons
        if right_region is not None:
            right = self._stick_target(_RIGHT_STICK, state.rx, state.ry, right_region)
            if rs_pressed and right is None:
                right = right_region.center
            if right is not None:
                targets[_RIGHT_STICK] = right
                order.append(_RIGHT_STICK)

        active_buttons = set(state.buttons)
        if self._rs_shares_right_stick:
            active_buttons.discard("rs")
        if state.lt >= self.profile.threshold:
            active_buttons.add("lt")
        if state.rt >= self.profile.threshold:
            active_buttons.add("rt")
        mapped_buttons = sorted(active_buttons.intersection(self.profile.buttons))
        order.extend(("button", name) for name in mapped_buttons)
        targets.update(
            {("button", name): self.profile.buttons[name] for name in mapped_buttons}
        )
        return set(targets), targets, order

    def _stick_target(
        self, key: _InputKey, x: float, y: float, region: StickRegion
    ) -> Point | None:
        vector = _radial_deadzone(x, y, self.profile.deadzone)
        if vector is None:
            return None
        mapped_x, mapped_y = vector
        return Point(
            region.center.x + region.radius.x * mapped_x,
            region.center.y + region.radius.y * mapped_y,
        )

    def _stick_region(self, key: _InputKey) -> StickRegion:
        return self.profile.left_stick if key == _LEFT_STICK else self.profile.right_stick  # type: ignore[return-value]

    def _contact(self, identity: int, point: Point, *, touching: bool) -> Contact:
        x, y = point.x, point.y
        if self.profile.orientation == "landscape-left":
            x, y = 1.0 - y, x
        elif self.profile.orientation == "landscape-right":
            x, y = y, 1.0 - x
        return Contact(
            identity=identity,
            x=round(x * _HID_MAX),
            y=round(y * _HID_MAX),
            touching=touching,
        )

    @staticmethod
    def _display_name(key: _InputKey) -> str:
        return key[1] if key[0] == "button" else key[1]
