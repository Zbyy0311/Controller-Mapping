from controller_mapper.engine import MappingEngine
from controller_mapper.model import Contact, ControllerState, Point, Profile, StickRegion


def make_profile(*, buttons=None):
    return Profile(
        name="right-stick-press-test",
        left_stick=StickRegion(Point(0.2, 0.5), Point(0.2, 0.4)),
        right_stick=StickRegion(Point(0.8, 0.7), Point(0.1, 0.2)),
        buttons={} if buttons is None else buttons,
        deadzone=0.1,
    )


def by_identity(contacts):
    return {contact.identity: contact for contact in contacts}


def test_rs_holds_center_only_at_axis_neutral_and_tracks_right_axis():
    center = Point(0.8, 0.7)
    engine = MappingEngine(make_profile(buttons={"rs": center}))

    pressed = engine.update(
        ControllerState(buttons=frozenset({"rs"})), now=1.0
    )
    expected_center = Contact(0, round(center.x * 65535), round(center.y * 65535), True)
    assert pressed == [expected_center]

    held = engine.update(
        ControllerState(buttons=frozenset({"rs"}), rx=1.0), now=1.01
    )
    expected_edge = Contact(0, round(0.9 * 65535), round(center.y * 65535), True)
    assert held == [expected_edge]

    centered_while_pressed = engine.update(
        ControllerState(buttons=frozenset({"rs"}), rx=0.02, ry=-0.03), now=1.02
    )
    assert centered_while_pressed == [expected_center]
    assert engine.active_contacts == (expected_center,)

    axis_still_deflected = engine.update(
        ControllerState(rx=1.0), now=1.03
    )
    assert axis_still_deflected == [expected_edge]
    assert engine.active_contacts == (expected_edge,)

    released = engine.update(ControllerState(), now=1.04)
    assert released == [Contact(0, expected_edge.x, expected_edge.y, False)]
    assert engine.active_contacts == ()


def test_rs_and_right_axis_share_one_contact_while_left_stick_and_lb_remain_stable():
    center = Point(0.8, 0.7)
    lb_point = Point(0.9, 0.9)
    engine = MappingEngine(make_profile(buttons={"rs": center, "lb": lb_point}))

    state = ControllerState(lx=0.6, rx=0.6, buttons=frozenset({"lb"}))
    started = by_identity(engine.update(state, now=2.0))
    assert set(started) == {0, 1, 2}
    assert started[0].touching
    assert started[1] == Contact(1, round(center.x * 65535), round(center.y * 65535), True)
    assert started[2] == Contact(2, round(lb_point.x * 65535), round(lb_point.y * 65535), True)

    moved = by_identity(engine.update(state, now=2.01))
    assert moved[1].x > started[1].x
    assert moved[1].touching

    rs_held = by_identity(
        engine.update(
            ControllerState(
                lx=0.6,
                rx=-0.8,
                ry=0.8,
                buttons=frozenset({"rs", "lb"}),
            ),
            now=2.02,
        )
    )
    assert len(engine.active_contacts) == 3
    assert rs_held[1].identity == started[1].identity
    assert rs_held[1].x < moved[1].x
    assert rs_held[1].y > moved[1].y
    assert rs_held[1].touching
    assert rs_held[0] == moved[0]
    assert rs_held[2] == moved[2]

    assert engine.update(
        ControllerState(lx=0.6, rx=-0.8, ry=0.8, buttons=frozenset({"lb"})), now=2.03
    ) is None
    rs_released = by_identity(engine.active_contacts)
    assert set(rs_released) == {0, 1, 2}
    assert rs_released[1].identity == started[1].identity
    assert rs_released[1] == rs_held[1]
    assert rs_released[1].touching
    assert rs_released[0] == moved[0]
    assert rs_released[2] == moved[2]

    centered = by_identity(
        engine.update(ControllerState(lx=0.6, buttons=frozenset({"lb"})), now=2.04)
    )
    assert centered[1].touching is False
    assert centered[0] == moved[0]
    assert centered[2] == moved[2]


def test_custom_rs_point_remains_an_independent_button_contact():
    rs_point = Point(0.3, 0.4)
    engine = MappingEngine(make_profile(buttons={"rs": rs_point}))
    state = ControllerState(rx=0.6, buttons=frozenset({"rs"}))

    started = by_identity(engine.update(state, now=3.0))
    assert set(started) == {0, 1}
    assert started[0] == Contact(0, round(0.8 * 65535), round(0.7 * 65535), True)
    assert started[1] == Contact(1, round(rs_point.x * 65535), round(rs_point.y * 65535), True)

    moved = by_identity(engine.update(state, now=3.01))
    assert moved[0].x > started[0].x
    assert moved[1] == started[1]
    assert len(engine.active_contacts) == 2


def test_profile_without_rs_mapping_keeps_legacy_right_axis_behavior():
    engine = MappingEngine(make_profile())
    state = ControllerState(rx=0.6, buttons=frozenset({"rs"}))

    started = engine.update(state, now=4.0)
    assert started == [Contact(0, round(0.8 * 65535), round(0.7 * 65535), True)]

    moved = engine.update(state, now=4.01)
    assert moved is not None
    assert len(moved) == 1
    assert moved[0].identity == 0
    assert moved[0].x > started[0].x
    assert moved[0].touching
    assert len(engine.active_contacts) == 1
