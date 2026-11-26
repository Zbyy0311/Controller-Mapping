import json

import pytest

from controller_mapper.engine import MappingEngine
from controller_mapper.model import (
    Contact,
    ControllerState,
    Point,
    Profile,
    StickRegion,
)


def make_profile(
    *,
    orientation="portrait",
    deadzone=0.15,
    buttons=None,
    right_stick=None,
    keepalive_ms=100,
):
    return Profile(
        name="test",
        orientation=orientation,
        deadzone=deadzone,
        keepalive_ms=keepalive_ms,
        left_stick=StickRegion(Point(0.2, 0.5), Point(0.2, 0.4)),
        right_stick=right_stick,
        buttons=buttons or {},
    )


def by_identity(contacts):
    return {contact.identity: contact for contact in contacts}


def test_stick_and_button_are_held_together_and_button_release_keeps_stick():
    profile = make_profile(buttons={"a": Point(0.8, 0.8)}, deadzone=0.1)
    engine = MappingEngine(profile)

    first = engine.update(ControllerState(buttons=frozenset({"a"}), lx=0.6), now=1.0)
    assert first is not None
    first_by_id = by_identity(first)
    assert first_by_id[0] == Contact(0, round(0.2 * 65535), round(0.5 * 65535), True)
    assert first_by_id[1] == Contact(1, round(0.8 * 65535), round(0.8 * 65535), True)

    moved = engine.update(ControllerState(buttons=frozenset({"a"}), lx=0.6), now=1.01)
    assert moved is not None
    assert by_identity(moved)[0].x == round((0.2 + 0.2 * ((0.6 - 0.1) / 0.9)) * 65535)
    assert by_identity(moved)[1].touching

    released = engine.update(ControllerState(lx=0.6), now=1.02)
    assert released is not None
    release_by_id = by_identity(released)
    assert release_by_id[0].touching
    assert release_by_id[1].touching is False
    assert release_by_id[1].x == round(0.8 * 65535)
    assert [contact.identity for contact in engine.active_contacts] == [0]
    assert engine.update(ControllerState(lx=0.6), now=1.03) is None


def test_new_stick_stays_centered_during_settle_window_then_moves():
    engine = MappingEngine(
        make_profile(deadzone=0.1, buttons={"lb": Point(0.8, 0.8)}),
        stick_settle_ms=25,
    )
    state = ControllerState(lx=0.6, buttons=frozenset({"lb"}))

    initial = engine.update(state, now=1.0)
    center = Contact(0, round(0.2 * 65535), round(0.5 * 65535), True)
    lb = Contact(1, round(0.8 * 65535), round(0.8 * 65535), True)
    assert initial == [center, lb]

    assert engine.update(state, now=1.024) is None
    assert engine.active_contacts == (center, lb)

    moved = by_identity(engine.update(state, now=1.026))
    assert moved is not None
    assert moved[0].x == round((0.2 + 0.2 * ((0.6 - 0.1) / 0.9)) * 65535)
    assert moved[0].y == center.y
    assert moved[1] == lb


def test_existing_right_stick_moves_while_new_left_stick_settles():
    engine = MappingEngine(
        make_profile(
            right_stick=StickRegion(Point(0.8, 0.5), Point(0.1, 0.2)),
            deadzone=0.1,
        ),
        stick_settle_ms=25,
    )
    initial = engine.update(ControllerState(rx=0.3), now=2.0)
    assert initial == [Contact(0, round(0.8 * 65535), round(0.5 * 65535), True)]
    settled = engine.update(ControllerState(rx=0.3), now=2.03)

    updated = by_identity(
        engine.update(ControllerState(lx=0.5, rx=0.8), now=2.04)
    )
    assert updated[1] == Contact(1, round(0.2 * 65535), round(0.5 * 65535), True)
    assert updated[0].touching
    assert updated[0].x > settled[0].x


def test_capacity_preserves_held_inputs_and_reuses_released_id_next_update():
    profile = make_profile(
        buttons={name: Point(0.1 + index * 0.1, 0.9) for index, name in enumerate("abcde")},
        right_stick=StickRegion(Point(0.8, 0.5), Point(0.1, 0.3)),
        deadzone=0.1,
    )
    engine = MappingEngine(profile)
    state = ControllerState(
        buttons=frozenset({"a", "b", "c"}), lx=0.5, rx=0.5
    )
    assert len(engine.update(state, now=2.0)) == 5
    assert engine.update(state, now=2.005) is not None

    overloaded = ControllerState(
        buttons=frozenset({"a", "b", "c", "d"}), lx=0.5, rx=0.5
    )
    unchanged = engine.update(overloaded, now=2.01)
    assert unchanged is None
    assert engine.dropped_inputs == ("d",)

    without_a = ControllerState(
        buttons=frozenset({"b", "c", "d"}), lx=0.5, rx=0.5
    )
    release_frame = engine.update(without_a, now=2.02)
    assert release_frame is not None
    assert by_identity(release_frame)[2].touching is False
    assert {contact.identity for contact in engine.active_contacts} == {0, 1, 3, 4}
    assert engine.dropped_inputs == ("d",)

    acquired = engine.update(without_a, now=2.03)
    assert acquired is not None
    assert by_identity(acquired)[2].touching
    assert engine.dropped_inputs == ()
    assert len(engine.active_contacts) == 5


def test_right_stick_moves_independently_and_recentering_keeps_left_stick_and_button():
    engine = MappingEngine(make_profile(
        right_stick=StickRegion(Point(.8, .7), Point(.05, .1)),
        buttons={"a": Point(.8, .9)},
    ))
    state = ControllerState(lx=.7, rx=.6, ry=-.5, buttons=frozenset({"a"}))
    start = by_identity(engine.update(state, 10.0))
    assert start[1] == Contact(1, round(.8*65535), round(.7*65535), True)
    moved = by_identity(engine.update(state, 10.02))
    assert moved[1].x > start[1].x and moved[1].y < start[1].y
    assert moved[0].touching and moved[2].touching
    centered = by_identity(engine.update(ControllerState(lx=.7, buttons=frozenset({"a"})), 10.04))
    assert centered[1].touching is False
    assert centered[1].x == moved[1].x and centered[1].y == moved[1].y
    assert centered[0].touching and centered[2].touching
    assert {c.identity for c in engine.active_contacts} == {0, 2}


def test_disconnect_releases_contacts_once_and_release_all_is_idempotent():
    engine = MappingEngine(make_profile(buttons={"a": Point(0.4, 0.6)}))
    assert engine.update(ControllerState(buttons=frozenset({"a"})), now=3.0)

    disconnected = engine.update(ControllerState(connected=False), now=3.01)
    assert disconnected == [Contact(0, round(0.4 * 65535), round(0.6 * 65535), False)]
    assert engine.active_contacts == ()
    assert engine.update(ControllerState(connected=False), now=3.02) is None

    engine.update(ControllerState(buttons=frozenset({"a"})), now=3.03)
    assert engine.release_all() == [
        Contact(0, round(0.4 * 65535), round(0.6 * 65535), False)
    ]
    assert engine.release_all() == []


def test_keepalive_repeats_held_contacts_only_after_configured_interval():
    engine = MappingEngine(
        make_profile(buttons={"a": Point(0.4, 0.6)}, keepalive_ms=100)
    )
    state = ControllerState(buttons=frozenset({"a"}))
    first = engine.update(state, now=4.0)
    assert first == [Contact(0, round(0.4 * 65535), round(0.6 * 65535), True)]
    assert engine.update(state, now=4.05) is None
    assert engine.update(state, now=4.101) == first


@pytest.mark.parametrize(
    ("orientation", "point", "expected"),
    [
        ("portrait", (0, 0), (0, 0)),
        ("portrait", (1, 0), (65535, 0)),
        ("portrait", (0, 1), (0, 65535)),
        ("portrait", (1, 1), (65535, 65535)),
        ("landscape-left", (0, 0), (65535, 0)),
        ("landscape-left", (1, 0), (65535, 65535)),
        ("landscape-left", (0, 1), (0, 0)),
        ("landscape-left", (1, 1), (0, 65535)),
        ("landscape-right", (0, 0), (0, 65535)),
        ("landscape-right", (1, 0), (0, 0)),
        ("landscape-right", (0, 1), (65535, 65535)),
        ("landscape-right", (1, 1), (65535, 0)),
    ],
)
def test_orientation_transforms_normalized_corners_to_native_hid(
    orientation, point, expected
):
    engine = MappingEngine(
        make_profile(orientation=orientation, buttons={"a": Point(*point)})
    )
    report = engine.update(ControllerState(buttons=frozenset({"a"})), now=5.0)
    assert report == [Contact(0, expected[0], expected[1], True)]


def test_radial_deadzone_and_circle_clamp_preserve_full_range():
    engine = MappingEngine(make_profile(deadzone=0.2))
    assert engine.update(ControllerState(lx=0.1), now=6.0) is None

    initial = engine.update(ControllerState(lx=0.6), now=6.01)
    assert initial == [Contact(0, round(0.2 * 65535), round(0.5 * 65535), True)]
    halfway = engine.update(ControllerState(lx=0.6), now=6.02)
    assert halfway is not None
    assert halfway[0].x == pytest.approx(round((0.2 + 0.2 * 0.5) * 65535), abs=1)

    engine = MappingEngine(make_profile(deadzone=0.2))
    engine.update(ControllerState(lx=1.0, ly=1.0), now=7.0)
    diagonal = engine.update(ControllerState(lx=1.0, ly=1.0), now=7.01)
    assert diagonal is not None
    assert diagonal[0].x == round((0.2 + 0.2 / 2**0.5) * 65535)
    assert diagonal[0].y == round((0.5 + 0.4 / 2**0.5) * 65535)


def test_profile_json_round_trip_and_validation(tmp_path):
    profile = make_profile(
        orientation="landscape-right",
        buttons={"a": Point(0.25, 0.75)},
        right_stick=StickRegion(Point(0.7, 0.5), Point(0.2, 0.3)),
    )
    path = tmp_path / "profile.json"
    profile.save(path)
    loaded = Profile.load(path)
    assert loaded == profile
    assert json.loads(path.read_text(encoding="utf-8")) == profile.to_dict()

    bad = profile.to_dict()
    bad["poll_hz"] = True
    with pytest.raises(ValueError, match="poll_hz"):
        Profile.from_dict(bad)

    bad = profile.to_dict()
    bad["threshold"] = 0
    with pytest.raises(ValueError, match="threshold"):
        Profile.from_dict(bad)

    with pytest.raises(ValueError, match="finite number"):
        Point(float("nan"), 0.5)
    with pytest.raises(ValueError, match="fit within"):
        StickRegion(Point(0.2, 0.5), Point(0.3, 0.1))


def test_500hz_profile_round_trip_preserves_mapping(tmp_path):
    original = make_profile().to_dict()
    original["poll_hz"] = 500
    path = tmp_path / "500hz.json"
    Profile.from_dict(original).save(path)
    assert Profile.load(path).to_dict() == original


@pytest.mark.parametrize("poll_hz", [0, 501, 1000, 500.5, True])
def test_sampling_rate_remains_bounded_to_500hz(poll_hz):
    value = make_profile().to_dict()
    value["poll_hz"] = poll_hz
    with pytest.raises(ValueError, match="poll_hz"):
        Profile.from_dict(value)
