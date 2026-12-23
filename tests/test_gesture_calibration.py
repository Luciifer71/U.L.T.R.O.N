"""Gesture calibration (G6): four held corners make the user's reach box; a held pinch and
fist set the user's pinch level and the press ceiling."""
import json
from types import SimpleNamespace

from ultron.gestures.calibration import (
    CORNERS,
    MARGIN,
    MOTION_STEPS,
    PINCH_STEPS,
    STEP_TIMEOUT_SEC,
    GestureCalibration,
    Profile,
    load_profile,
    measured_motion,
    measured_pinch,
    pinch_ceiling,
    reach_area,
    save_profile,
    valid_area,
)
from ultron.gestures.pointer import ACTIVE_AREA, PinchDetector

FPS = 30
TL, TR, BR, BL = (0.25, 0.2), (0.75, 0.2), (0.75, 0.7), (0.25, 0.7)


def hand(x, y, pose='open_palm', pinch=1.0, pinch_2d=1.0):
    return SimpleNamespace(near=True, engaged=True, landmarks=[(x, y, 0.0)] * 21,
                           pose=pose, pinch=pinch, pinch_2d=pinch_2d)


PINCHED = {'pose': 'pinch', 'pinch': 0.2, 'pinch_2d': 0.1}
FIST = {'pose': 'fist', 'pinch': 0.4, 'pinch_2d': 0.3}


class Run:
    def __init__(self, steps=None):
        self.cal = GestureCalibration()
        self.now = 0.0
        self.events, self.speech = self.cal.start(self.now, *([steps] if steps else []))

    def hold(self, point=(0.5, 0.5), seconds=1.2, jitter=0.0, **shape):
        for i in range(int(seconds * FPS)):
            self.now += 1 / FPS
            offset = jitter if i % 2 else -jitter
            events, speech = self.cal.update(hand(point[0] + offset, point[1], **shape), self.now)
            self.events += events
            self.speech += speech
        return self

    def corners(self):
        return self.hold(TL).hold(TR).hold(BR).hold(BL)

    def pinch_and_fist(self, pinch=PINCHED, fist=FIST):
        return self.hold(**pinch).hold(**fist)


def test_four_corners_then_pinch_and_fist_make_the_whole_calibration():
    run = Run()
    assert run.events[0]['step'] == 1 and run.events[0]['of'] == 6
    assert 'top left' in run.speech[0] and run.speech[0].startswith('Gesture calibration.')
    run.corners()
    assert run.cal.active and 'Pinch your thumb' in run.speech[-1]
    run.pinch_and_fist()
    assert [e['step'] for e in run.events] == [1, 2, 3, 4, 5, 6, 0]
    assert [c.replace('-', ' ') in s for c, s in zip(CORNERS, run.speech)] == [True] * 4
    assert 'fist' in run.speech[5]
    assert not run.cal.active
    assert run.events[-1]['done'] and run.events[-1]['ok']
    expected = (0.25 + MARGIN, 0.2 + MARGIN, 0.75 - MARGIN, 0.7 - MARGIN)
    assert run.cal.area == tuple(round(v, 4) for v in expected)
    assert run.cal.pinch == (0.2, 0.4)
    assert run.speech[-1].startswith('Calibration done')


def test_pinch_only_calibration_has_two_steps():
    run = Run(PINCH_STEPS)
    assert run.events[0]['of'] == 2 and run.speech[0].startswith('Pinch calibration.')
    run.pinch_and_fist()
    assert [e['step'] for e in run.events] == [1, 2, 0]
    assert run.cal.area is None and run.cal.pinch == (0.2, 0.4)
    assert run.speech[-1] == 'Pinch calibration done.'


def test_the_pinch_step_needs_touching_tips_and_the_fist_step_a_fist():
    run = Run(PINCH_STEPS).hold(pose='open_palm', pinch=0.2, pinch_2d=0.5, seconds=2)
    assert run.cal.step == 0, 'tips apart in the picture is not a pinch'
    run.hold(pose='unknown', pinch=0.25, pinch_2d=0.1)  # the 2D cue alone counts
    assert run.cal.step == 1
    run.hold(pose='open_palm', pinch=0.4, seconds=2)
    assert run.cal.active, 'only a fist completes the fist step'
    run.hold(**FIST)
    assert run.cal.pinch == (0.25, 0.4)


def test_an_unsteady_pinch_does_not_count():
    run = Run(PINCH_STEPS)
    for i in range(int(2 * FPS)):
        run.now += 1 / FPS
        run.cal.update(hand(0.5, 0.5, pose='pinch', pinch=0.1 if i % 2 else 0.3, pinch_2d=0.1), run.now)
    assert run.cal.step == 0


def test_pinch_and_fist_too_alike_are_refused():
    run = Run(PINCH_STEPS).pinch_and_fist(fist={**FIST, 'pinch': 0.23})
    assert not run.cal.active and run.cal.pinch is None
    assert run.events[-1]['ok'] is False and 'too alike' in run.speech[-1]


def test_pinch_values_and_ceiling_rules():
    assert measured_pinch(0.2, 0.4) == (0.2, 0.4)
    assert measured_pinch(0.2, 0.25) is None  # too alike
    assert measured_pinch(0.01, 0.4) is None  # implausibly low
    assert measured_pinch(0.35, 0.6) is None  # too high to be a touch
    assert measured_pinch(None, 0.4) is None
    assert pinch_ceiling(0.36) == 0.36 - 0.03
    assert pinch_ceiling(0.9) == 0.40


def test_after_calibration_a_fist_reading_never_presses():
    from ultron.gestures.calibration import apply_pinch
    detector = PinchDetector()
    apply_pinch(detector, 0.28, 0.32)  # a user whose fist reads low
    press, _ = detector.thresholds()
    assert press < 0.32
    assert all(detector.update(0.32) is None for _ in range(10)), 'the fist reading is above the press level'
    assert detector.update(0.25) == 'press'


def test_a_moving_hand_never_counts_as_held():
    run = Run()
    for i in range(int(3 * FPS)):
        run.now += 1 / FPS
        run.cal.update(hand(0.2 + i * 0.004, 0.3), run.now)
    assert run.cal.points == []


def test_small_jitter_still_counts_as_held():
    run = Run().hold(TL, jitter=0.01)
    assert len(run.cal.points) == 1


def test_one_long_hold_does_not_fill_two_corners():
    run = Run().hold(TL, seconds=4)
    assert len(run.cal.points) == 1 and run.cal.step == 1


def test_a_lost_hand_restarts_the_hold():
    run = Run().hold(TL, seconds=0.6)
    run.now += 1 / FPS
    run.cal.update(None, run.now)
    run.hold(TL, seconds=0.6)
    assert run.cal.points == []


def test_a_too_small_box_is_refused():
    run = Run().hold((0.4, 0.4)).hold((0.6, 0.4)).hold((0.6, 0.6)).hold((0.4, 0.6)).pinch_and_fist()
    assert not run.cal.active and run.cal.area is None and run.cal.pinch is None
    assert run.events[-1]['ok'] is False and 'too small' in run.speech[-1]


def test_a_corner_not_held_in_time_cancels():
    run = Run()
    run.now += STEP_TIMEOUT_SEC + 0.1
    events, speech = run.cal.update(hand(*TL), run.now)
    assert not run.cal.active and run.cal.area is None
    assert events[0]['done'] and not events[0]['ok'] and 'cancelled' in speech[0]


def test_cancel_keeps_nothing():
    run = Run().hold(TL)
    run.cal.cancel()
    assert not run.cal.active and run.cal.area is None
    assert run.cal.update(hand(*TR), run.now + 5) == ([], [])


def test_area_validation():
    assert reach_area([TL, TR, BR, BL]) is not None
    assert valid_area([0.1, 0.1, 0.2, 0.9]) is None  # too narrow
    assert valid_area([0.1, 0.1, 0.9, 0.2]) is None  # too short
    assert valid_area([0.1, 0.1, 0.9]) is None
    assert valid_area([0.1, 'x', 0.9, 0.9]) is None
    assert valid_area([0.1, float('nan'), 0.9, 0.9]) is None
    assert valid_area([True, 0.1, 0.9, 0.9]) is None
    assert valid_area([-0.2, 0.1, 1.5, 0.9]) == (0.0, 0.1, 1.0, 0.9)


def test_profile_saves_and_loads_each_part_without_wiping_the_other(tmp_path):
    path = tmp_path / 'runtime' / 'gesture-profile.json'
    assert load_profile(path) == Profile()
    assert save_profile(path, (0.2, 0.25, 0.8, 0.7))
    assert load_profile(path) == Profile((0.2, 0.25, 0.8, 0.7))
    assert save_profile(path, touch=0.21, fist=0.38)
    assert load_profile(path) == Profile((0.2, 0.25, 0.8, 0.7), 0.21, 0.38)
    assert save_profile(path, touch=0.19)  # learned during use: keeps reach and fist
    assert load_profile(path) == Profile((0.2, 0.25, 0.8, 0.7), 0.19, 0.38)
    assert save_profile(path, (0.1, 0.1, 0.9, 0.9))
    assert load_profile(path) == Profile((0.1, 0.1, 0.9, 0.9), 0.19, 0.38)
    assert json.loads(path.read_text())['version'] == 1


def test_a_broken_profile_falls_back_part_by_part(tmp_path):
    path = tmp_path / 'gesture-profile.json'
    for text in ('not json', '[]', '{"reach": [0.4, 0.4, 0.5, 0.5]}', '{"reach": "wide"}', '{"pinch": 3}'):
        path.write_text(text)
        assert load_profile(path) == Profile()
    path.write_text('{"reach": "wide", "pinch": {"touch": 0.2, "fist": 0.4}}')
    assert load_profile(path) == Profile(ACTIVE_AREA, 0.2, 0.4)
    path.write_text('{"reach": [0.2, 0.2, 0.8, 0.8], "pinch": {"touch": 0.9, "fist": 0.4}}')
    assert load_profile(path) == Profile((0.2, 0.2, 0.8, 0.8))
    path.write_text('{"pinch": {"touch": 0.2, "fist": 0.1}}')
    assert load_profile(path) == Profile(ACTIVE_AREA, 0.2, None), 'a fist below the pinch is ignored'


def test_saving_where_it_cannot_write_reports_failure(tmp_path):
    blocker = tmp_path / 'file'
    blocker.write_text('x')
    assert save_profile(blocker / 'gesture-profile.json', ACTIVE_AREA) is False


# ---- the air mouse uses the calibrated area ---------------------------------------

def test_the_air_mouse_maps_the_calibrated_area_to_the_whole_desktop():
    from ultron.gestures.pointer import AirMouse, to_desktop
    assert AirMouse().area == ACTIVE_AREA
    area = (0.3, 0.3, 0.7, 0.7)
    assert to_desktop(0.3, 0.3, area) == (0.0, 0.0)
    assert to_desktop(0.7, 0.7, area) == (1.0, 1.0)
    mouse = AirMouse(area=area)
    point = SimpleNamespace(pose='open_palm', engaged=True, near=True, pinch=1.0, pinch_2d=1.0,
                            landmarks=[(0.7, 0.7, 0.0)] * 21)
    commands = []
    for i in range(10):
        commands += mouse.update(point, i / FPS)[0]
    moves = [c for c in commands if c['op'] == 'move']
    assert moves and moves[-1]['x'] > 0.95 and moves[-1]['y'] > 0.95


# ---- voice ------------------------------------------------------------------------

def test_calibration_voice_commands():
    from ultron.gestures.activation import gesture_command
    for prompt in ('Calibrate gestures', 'Ultron, calibrate my hands please', 'Gesture calibration',
                   'Start air mouse calibration', 'recalibrate the air mouse'):
        assert gesture_command(prompt) == 'calibrate', prompt
    for prompt in ('Calibrate pinch', 'Ultron, calibrate my pinch please', 'Pinch calibration'):
        assert gesture_command(prompt) == 'calibrate_pinch', prompt
    for prompt in ('Cancel calibration', 'Ultron stop the gesture calibration'):
        assert gesture_command(prompt) == 'calibrate_cancel', prompt
    for prompt in ('Calibrate the oven', 'How do I calibrate gestures?', 'calibrate gestures and open chrome'):
        assert gesture_command(prompt) is None, prompt


def test_voice_reply_for_calibration_stays_quiet_when_it_starts():
    import asyncio

    from ultron.control.reply_delivery import IntentInbox

    published = []

    class Bus:
        def __init__(self, state):
            self.state = state

        async def request(self, subject, data, timeout):
            return SimpleNamespace(data=json.dumps(self.state).encode())

        async def publish(self, subject, data):
            published.append(json.loads(data.decode()))

    for state, silent, ok in (({'gesture': True, 'calibrating': True}, True, True),
                              ({'gesture': False, 'calibrating': False}, False, False)):
        inbox = IntentInbox(SimpleNamespace(), Bus(state), None, lambda prompt: None)
        asyncio.run(inbox._gesture_mode('calibrate', 'r1'))
        assert published[-1]['silent'] is silent and published[-1]['execution']['success'] is ok
    assert published[0]['text'] == 'Starting gesture calibration.'
    assert published[1]['text'].startswith("I couldn't start calibration")
    inbox = IntentInbox(SimpleNamespace(), Bus({'gesture': True, 'calibrating': True}), None, lambda prompt: None)
    asyncio.run(inbox._gesture_mode('calibrate_pinch', 'r2'))
    assert published[-1]['silent'] is True


# ---- the vision service -----------------------------------------------------------

def service_and_bus(tmp_path, gesture=True):
    from ultron.agents import vision_service
    from ultron.gestures import config as gesture_config
    sent, emitted, spoken = [], [], []
    publisher = SimpleNamespace(emit=lambda name, payload: emitted.append((name, payload)),
                                emit_raw=lambda subject, payload: sent.append((subject, payload)))
    clock = [0.0]
    service = vision_service.VisionService(
        publisher, open_camera=None, make_hands=None, make_faces=None, clock=lambda: clock[0],
        config=gesture_config.load(), speak=spoken.append, profile_path=tmp_path / 'gesture-profile.json')
    service.gesture = gesture

    def frames(right, count=1):
        for _ in range(count):
            clock[0] += 1 / FPS
            service.tracker.hands = {'Right': right} if right is not None else {}
            service._hand_actions(clock[0])
    return service, sent, emitted, spoken, frames


def pointing(x, y, pinch=1.0):
    return SimpleNamespace(pose='open_palm', engaged=True, near=True, pinch=pinch, pinch_2d=pinch,
                           landmarks=[(x, y, 0.0)] * 21)


def pinching(x, y, pose, pinch, pinch_2d):
    return SimpleNamespace(pose=pose, engaged=True, near=True, pinch=pinch, pinch_2d=pinch_2d,
                           landmarks=[(x, y, 0.0)] * 21)


def run_steps(service, frames, holds):
    for held in holds:
        for _ in range(int(1.3 * FPS)):
            if service.calibration is not None:
                frames(held)


PINCH_HOLDS = (pinching(0.5, 0.5, **PINCHED), pinching(0.5, 0.5, **FIST))


def test_calibrating_pauses_the_desktop_and_saves_reach_and_pinch(tmp_path):
    service, sent, emitted, spoken, frames = service_and_bus(tmp_path)
    state = service.control('calibrate', 'ops')
    assert state['calibrating'] is True
    assert spoken[0].startswith('Gesture calibration.')
    assert ('gesture', {'type': 'calibration', 'step': 1, 'of': 6, 'prompt': spoken[0][len('Gesture calibration. '):]}) \
        in emitted
    sent.clear()
    run_steps(service, frames, [pointing(*c) for c in (TL, TR, BR, BL)] + list(PINCH_HOLDS))
    desktop = [s for s, _ in sent if s in ('ultron.pointer', 'ultron.window', 'ultron.shortcut')]
    assert desktop == [], 'no desktop command while calibrating'
    frames(pointing(0.6, 0.6), count=3)
    assert any(s == 'ultron.pointer' for s, _ in sent), 'the air mouse is back afterwards'
    assert service.state()['calibrating'] is False
    assert spoken[-1].startswith('Calibration done')
    assert service.air_mouse.area == (0.28, 0.23, 0.72, 0.67)
    for detector in (service.air_mouse.pinch, service.stretch.dominant_pinch, service.stretch.other_pinch):
        assert detector.touch == 0.2 and detector.ceiling == pinch_ceiling(0.4)
    assert load_profile(tmp_path / 'gesture-profile.json') == Profile((0.28, 0.23, 0.72, 0.67), 0.2, 0.4)
    assert ('ultron.vision.state', {**service.state(), 'source': 'calibration'}) in sent


def test_calibrate_pinch_keeps_the_saved_reach(tmp_path):
    save_profile(tmp_path / 'gesture-profile.json', (0.2, 0.2, 0.8, 0.8))
    service, _, _, spoken, frames = service_and_bus(tmp_path)
    assert service.control('calibrate_pinch', 'voice')['calibrating'] is True
    assert spoken[0].startswith('Pinch calibration.')
    run_steps(service, frames, PINCH_HOLDS)
    assert service.calibration is None and spoken[-1] == 'Pinch calibration done.'
    assert service.air_mouse.area == (0.2, 0.2, 0.8, 0.8)
    assert load_profile(tmp_path / 'gesture-profile.json') == Profile((0.2, 0.2, 0.8, 0.8), 0.2, 0.4)


def test_the_pinch_learned_during_use_is_saved_when_gesture_mode_ends(tmp_path):
    path = tmp_path / 'gesture-profile.json'
    save_profile(path, touch=0.2, fist=0.4)
    service, *_ = service_and_bus(tmp_path)
    assert service.air_mouse.pinch.touch == 0.2 and service.stretch.other_pinch.touch == 0.2
    service.control('gesture_off', 'test')
    assert load_profile(path).touch == 0.2, 'unchanged: nothing new to save'
    service.gesture = True
    service.air_mouse.pinch.touch = 0.16  # as if learned from the user's pinches
    service.control('gesture_off', 'test')
    assert load_profile(path) == Profile(ACTIVE_AREA, 0.16, 0.4)


def test_a_saved_profile_is_used_from_startup(tmp_path):
    save_profile(tmp_path / 'gesture-profile.json', (0.2, 0.2, 0.8, 0.8), 0.18, 0.36)
    service, *_ = service_and_bus(tmp_path)
    assert service.air_mouse.area == (0.2, 0.2, 0.8, 0.8)
    assert service.air_mouse.pinch.touch == 0.18 and service.air_mouse.pinch.ceiling == pinch_ceiling(0.36)


def test_starting_releases_a_held_button(tmp_path):
    service, sent, _, _, frames = service_and_bus(tmp_path)
    frames(pointing(0.5, 0.5), count=10)
    frames(pointing(0.5, 0.5, pinch=0.05), count=20)
    assert ('ultron.pointer', {'op': 'down'}) in sent
    sent.clear()
    service.control('calibrate', 'ops')
    assert [p['op'] for s, p in sent if s == 'ultron.pointer'] == ['up']


def test_calibrate_turns_gesture_mode_on(tmp_path):
    service, *_ = service_and_bus(tmp_path, gesture=False)
    service._ensure_camera = lambda mode: True
    state = service.control('calibrate', 'voice')
    assert state['gesture'] is True and state['calibrating'] is True


def test_gesture_off_or_cancel_ends_it_and_keeps_the_old_area(tmp_path):
    service, _, _, _, frames = service_and_bus(tmp_path)
    service.control('calibrate', 'ops')
    frames(pointing(*TL), count=40)
    service.control('gesture_off', 'test')
    assert service.calibration is None and service.air_mouse.area == ACTIVE_AREA
    service.gesture = True
    service.control('calibrate', 'ops')
    assert service.control('calibrate_cancel', 'voice')['calibrating'] is False
    assert service.air_mouse.area == ACTIVE_AREA
    assert not (tmp_path / 'gesture-profile.json').exists()


def test_without_the_air_mouse_there_is_nothing_to_calibrate(tmp_path):
    service, *_ = service_and_bus(tmp_path)
    service.air_mouse = None
    assert service.control('calibrate', 'ops')['calibrating'] is False


# ---- swipe and twist (left hand) --------------------------------------------------

def left(pose, centre=(0.3, 0.5), angle=0.0):
    """A left hand as the G4 shortcut tests build it, turned ``angle`` degrees in the picture."""
    import math

    from gesture_fixtures import synthetic_hand
    shape = {'open_palm': {}, 'pinch': {'extended': ('index',), 'pinch': True}, 'fist': {'extended': ()}}[pose]
    points = synthetic_hand(centre=centre, **shape)
    a, (cx, cy) = math.radians(angle), centre
    points = [[cx + ((x - cx) * 16 / 9 * math.cos(a) - (y - cy) * math.sin(a)) * 9 / 16,
               cy + (x - cx) * 16 / 9 * math.sin(a) + (y - cy) * math.cos(a), z] for x, y, z in points]
    return SimpleNamespace(pose=pose, landmarks=points, engaged=True, near=True, pinch=1.0, pinch_2d=1.0)


class Motion(Run):
    def __init__(self):
        super().__init__(MOTION_STEPS)

    def left(self, make, count):
        for i in range(count):
            self.now += 1 / FPS
            events, speech = self.cal.update(None, self.now, make(i))
            self.events += events
            self.speech += speech
        return self

    def swipe(self, direction, step=0.05, frames=6, pose='open_palm', dy=0.0):
        start = 0.5 - direction * step * frames / 2
        self.left(lambda i: left(pose, (start, 0.5)), 3)
        self.left(lambda i: left(pose, (start + direction * step * (i + 1), 0.5 + dy * (i + 1))), frames)
        end = start + direction * step * frames
        return self.left(lambda i: left(pose, (end, 0.5 + dy * frames)), 12)

    def twist(self, angle, seconds=1.2):
        return self.left(lambda i: left('pinch', angle=angle), int(seconds * FPS))


def test_swipes_and_a_comfortable_turn_set_the_swipe_distance_and_twist_step():
    run = Motion()
    assert run.events[0]['of'] == 4 and run.speech[0].startswith('Swipe and twist calibration.')
    run.swipe(1).swipe(1)
    assert run.cal.step == 1 and 'left' in run.speech[-1]
    run.swipe(-1).swipe(-1)
    assert run.cal.step == 2 and 'Pinch with your left hand' in run.speech[-1]
    run.twist(-30).twist(30)
    assert [e['step'] for e in run.events] == [1, 2, 3, 4, 0]
    assert not run.cal.active and run.events[-1]['ok']
    swipe, twist = run.cal.motion
    assert abs(swipe - 0.6 * 0.3) < 0.02, 'a swipe needs 60% of yours'
    assert abs(twist - 6.0) < 0.3, 'a 60 degree turn is ten steps'
    assert run.cal.area is None and run.cal.pinch is None
    assert run.speech[-1] == 'Swipe and twist calibration done.'


def test_slow_vertical_closed_or_wrong_way_swipes_do_not_count():
    run = Motion()
    run.left(lambda i: left('open_palm', (0.2 + 0.004 * i, 0.5)), 90)  # slow
    run.swipe(1, step=0.0, dy=0.05)  # quick, but up and down
    run.swipe(1, pose='fist')
    run.swipe(-1)  # the wrong way for this step
    assert run.cal.swipes == [] and run.cal.step == 0


def test_the_twist_needs_a_steady_pinch_and_a_real_turn():
    run = Motion().swipe(1).swipe(1).swipe(-1).swipe(-1)
    assert run.cal.step == 2
    run.left(lambda i: left('open_palm', angle=-30), 60)
    run.left(lambda i: left('pinch', angle=-30 + (10 if i % 2 else -10)), 60)
    assert run.cal.step == 2, 'an open hand or a shaking pinch is not held'
    run.twist(-30, seconds=4)
    assert run.cal.step == 3 and run.cal.active, 'one long hold does not fill both turns'
    run.twist(0)
    assert run.cal.active, '30 degrees is too small a turn'
    run.twist(40)
    assert not run.cal.active and abs(run.cal.motion[1] - 7.0) < 0.3, 'a 70 degree turn: 7 degrees a step'


def test_a_turn_across_the_half_circle_is_measured_correctly():
    run = Motion().swipe(1).swipe(1).swipe(-1).swipe(-1)
    run.twist(160).twist(220)  # 220 reads as -140 degrees
    assert abs(run.cal.motion[1] - 6.0) < 0.3


def test_motion_values_rules():
    assert measured_motion([0.3, 0.3], -30, 30) == (0.18, 6.0)
    assert measured_motion([0.05], -30, 30)[0] == 0.10, 'never below 0.10'
    assert measured_motion([0.9], -30, 30)[0] == 0.35, 'never above 0.35'
    assert measured_motion([0.3], -100, 200)[1] == 30.0
    assert measured_motion([0.3], 0, 30) is None
    assert measured_motion([], -30, 30) is None


def test_the_shortcut_gestures_use_the_calibrated_values():
    from ultron.gestures.calibration import apply_motion
    from ultron.gestures.motions import ShortcutGestures

    def media(gestures, distance):
        now, commands = 0.0, []
        for i in range(12):
            now += 1 / FPS
            x = 0.4 + min(i, 6) * distance / 6
            commands += gestures.update(left('open_palm', (x, 0.5)), None, now)[0]
        return [c['key'] for c in commands if c['op'] == 'media']

    def volume(gestures, turn):
        now, steps = 0.0, 0
        for i in range(12):
            now += 1 / FPS
            steps += sum(c['steps'] for c in gestures.update(left('pinch', angle=turn * min(i, 8) / 8), None, now)[0])
        return steps

    enabled = frozenset({'media.next', 'media.previous', 'volume.adjust'})
    assert media(ShortcutGestures(enabled=enabled), 0.15) == [], 'too short for the default'
    assert volume(ShortcutGestures(enabled=enabled), 25) == 2
    calibrated = ShortcutGestures(enabled=enabled)
    apply_motion(calibrated, 0.12, 20.0)
    assert media(calibrated, 0.15) == ['next']
    assert volume(ShortcutGestures(enabled=enabled, twist_step=20.0), 25) == 1


def test_the_profile_keeps_swipe_and_twist_beside_the_rest(tmp_path):
    path = tmp_path / 'gesture-profile.json'
    save_profile(path, (0.2, 0.2, 0.8, 0.8), 0.2, 0.4)
    assert save_profile(path, swipe=0.15, twist=8.0)
    assert load_profile(path) == Profile((0.2, 0.2, 0.8, 0.8), 0.2, 0.4, 0.15, 8.0)
    path.write_text('{"motion": {"swipe": 0.9, "twist": 8.0}}')
    assert load_profile(path) == Profile(twist=8.0)
    path.write_text('{"motion": "fast"}')
    assert load_profile(path) == Profile()


def run_motion_calibration(service, clock):
    feeds = []
    for direction in (1, 1, -1, -1):
        start = 0.5 - direction * 0.15
        feeds += [left('open_palm', (start, 0.5))] * 3
        feeds += [left('open_palm', (start + direction * 0.05 * (i + 1), 0.5)) for i in range(6)]
        feeds += [left('open_palm', (start + direction * 0.3, 0.5))] * 12
    feeds += [left('pinch', angle=-30)] * 36 + [left('pinch', angle=30)] * 36
    for other in feeds:
        if service.calibration is None:
            break
        clock[0] += 1 / FPS
        service.tracker.hands = {'Left': other}
        service._hand_actions(clock[0])


def test_the_vision_service_calibrates_swipe_and_twist_and_keeps_the_rest(tmp_path):
    path = tmp_path / 'gesture-profile.json'
    save_profile(path, (0.2, 0.2, 0.8, 0.8), 0.2, 0.4)
    service, sent, _, spoken, _ = service_and_bus(tmp_path)
    assert service.shortcuts is not None
    clock = [0.0]
    service.clock = lambda: clock[0]
    assert service.control('calibrate_motion', 'voice')['calibrating'] is True
    assert spoken[0].startswith('Swipe and twist calibration.')
    sent.clear()
    run_motion_calibration(service, clock)
    assert service.calibration is None and spoken[-1] == 'Swipe and twist calibration done.'
    assert [s for s, _ in sent if s == 'ultron.shortcut'] == [], 'no shortcut fires while calibrating'
    swipe, twist = service.shortcuts.swipe_distance, service.shortcuts.twist_step
    assert abs(swipe - 0.18) < 0.02 and abs(twist - 6.0) < 0.3
    assert load_profile(path) == Profile((0.2, 0.2, 0.8, 0.8), 0.2, 0.4, swipe, twist)
    again, *_ = service_and_bus(tmp_path)
    assert (again.shortcuts.swipe_distance, again.shortcuts.twist_step) == (swipe, twist), 'used from startup'


def test_without_shortcut_gestures_there_is_no_swipe_calibration(tmp_path):
    service, *_ = service_and_bus(tmp_path)
    service.shortcuts = None
    assert service.control('calibrate_motion', 'ops')['calibrating'] is False


def test_swipe_and_twist_voice_commands():
    from ultron.gestures.activation import gesture_command
    for prompt in ('Calibrate swipe and twist', 'Ultron, calibrate my swipes please', 'calibrate the twist',
                   'Swipe calibration', 'start swipe and twist calibration'):
        assert gesture_command(prompt) == 'calibrate_motion', prompt
    assert gesture_command('How do I calibrate swipes?') is None
