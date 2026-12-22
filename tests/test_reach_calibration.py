"""Air-mouse reach calibration (G6): four held corners make the user's own reach box."""
import json
from types import SimpleNamespace

from ultron.gestures.calibration import (
    CORNERS,
    MARGIN,
    STEP_TIMEOUT_SEC,
    ReachCalibration,
    load_profile,
    reach_area,
    save_profile,
    valid_area,
)
from ultron.gestures.pointer import ACTIVE_AREA

FPS = 30
TL, TR, BR, BL = (0.25, 0.2), (0.75, 0.2), (0.75, 0.7), (0.25, 0.7)


def hand(x, y):
    return SimpleNamespace(near=True, engaged=True, landmarks=[(x, y, 0.0)] * 21)


class Run:
    def __init__(self):
        self.cal = ReachCalibration()
        self.now = 0.0
        self.events, self.speech = self.cal.start(self.now)

    def hold(self, point, seconds=1.2, jitter=0.0):
        for i in range(int(seconds * FPS)):
            self.now += 1 / FPS
            offset = jitter if i % 2 else -jitter
            events, speech = self.cal.update(hand(point[0] + offset, point[1]), self.now)
            self.events += events
            self.speech += speech
        return self


def test_four_held_corners_make_the_reach_box_with_a_margin():
    run = Run()
    assert run.events[0]['step'] == 1 and run.events[0]['of'] == 4
    assert 'top left' in run.speech[0] and run.speech[0].startswith('Gesture calibration.')
    run.hold(TL).hold(TR).hold(BR).hold(BL)
    assert [e['step'] for e in run.events] == [1, 2, 3, 4, 0]
    assert [c.replace('-', ' ') in s for c, s in zip(CORNERS, run.speech)] == [True] * 4
    assert not run.cal.active
    assert run.events[-1]['done'] and run.events[-1]['ok']
    expected = (0.25 + MARGIN, 0.2 + MARGIN, 0.75 - MARGIN, 0.7 - MARGIN)
    assert run.cal.area == tuple(round(v, 4) for v in expected)
    assert run.speech[-1].startswith('Calibration done')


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
    run = Run().hold((0.4, 0.4)).hold((0.6, 0.4)).hold((0.6, 0.6)).hold((0.4, 0.6))
    assert not run.cal.active and run.cal.area is None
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


def test_profile_saves_and_loads(tmp_path):
    path = tmp_path / 'runtime' / 'gesture-profile.json'
    assert load_profile(path) == ACTIVE_AREA
    assert save_profile(path, (0.2, 0.25, 0.8, 0.7))
    assert load_profile(path) == (0.2, 0.25, 0.8, 0.7)
    assert json.loads(path.read_text())['version'] == 1


def test_a_broken_profile_falls_back_to_the_default(tmp_path):
    path = tmp_path / 'gesture-profile.json'
    for text in ('not json', '[]', '{"reach": [0.4, 0.4, 0.5, 0.5]}', '{"reach": "wide"}'):
        path.write_text(text)
        assert load_profile(path) == ACTIVE_AREA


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


def test_calibrating_pauses_the_desktop_and_saves_the_new_area(tmp_path):
    service, sent, emitted, spoken, frames = service_and_bus(tmp_path)
    state = service.control('calibrate', 'ops')
    assert state['calibrating'] is True
    assert spoken[0].startswith('Gesture calibration.')
    assert ('gesture', {'type': 'calibration', 'step': 1, 'of': 4, 'prompt': spoken[0][len('Gesture calibration. '):]}) \
        in emitted
    sent.clear()
    for corner in (TL, TR, BR, BL):
        for _ in range(int(1.3 * FPS)):
            if service.calibration is not None:
                frames(pointing(*corner))
    desktop = [s for s, _ in sent if s in ('ultron.pointer', 'ultron.window', 'ultron.shortcut')]
    assert desktop == [], 'no desktop command while calibrating'
    frames(pointing(0.6, 0.6), count=3)
    assert any(s == 'ultron.pointer' for s, _ in sent), 'the air mouse is back afterwards'
    assert service.state()['calibrating'] is False
    assert spoken[-1].startswith('Calibration done')
    assert service.air_mouse.area == (0.28, 0.23, 0.72, 0.67)
    assert load_profile(tmp_path / 'gesture-profile.json') == (0.28, 0.23, 0.72, 0.67)
    assert ('ultron.vision.state', {**service.state(), 'source': 'calibration'}) in sent


def test_a_saved_area_is_used_from_startup(tmp_path):
    save_profile(tmp_path / 'gesture-profile.json', (0.2, 0.2, 0.8, 0.8))
    service, *_ = service_and_bus(tmp_path)
    assert service.air_mouse.area == (0.2, 0.2, 0.8, 0.8)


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
