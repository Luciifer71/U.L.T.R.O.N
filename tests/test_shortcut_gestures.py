"""Shortcut gestures (G4): media, volume, copy/paste, screenshot, lock, stop."""
import ctypes
import math
from types import SimpleNamespace

import pytest

from gesture_fixtures import synthetic_hand
from ultron.control import keyboard_input
from ultron.control.keyboard_input import ShortcutController, WindowsKeyboard, parse_command
from ultron.gestures import config as gesture_config
from ultron.gestures import motions
from ultron.gestures.motions import LOCK_CANCELLED, LOCK_PROMPT, ShortcutGestures

FPS = 30
ALL = frozenset({'clipboard.copy_paste', 'media.previous', 'media.next', 'media.play_pause', 'volume.adjust',
                 'screen.screenshot', 'system.lock', 'system.stop'})
OPEN = ('thumb', 'index', 'middle', 'ring', 'pinky')


def hand(pose, centre=(0.3, 0.5), size=0.12, extended=OPEN, angle=0.0, pinch=False):
    points = synthetic_hand(extended=extended, centre=centre, size=size, pinch=pinch)
    if angle:  # turn the hand in the picture around its centre (true proportions, 16:9)
        a = math.radians(angle)
        cx, cy = centre
        turned = []
        for x, y, z in points:
            dx, dy = (x - cx) * 16 / 9, y - cy
            turned.append([cx + (dx * math.cos(a) - dy * math.sin(a)) * 9 / 16, cy + dx * math.sin(a) + dy * math.cos(a), z])
        points = turned
    # near / pinch readings are what the air mouse reads from the right hand.
    return SimpleNamespace(pose=pose, landmarks=points, engaged=True, near=True, pinch=1.0, pinch_2d=1.0)


PALM = lambda **kw: hand('open_palm', **kw)  # noqa: E731
FIST = lambda **kw: hand('fist', extended=(), **kw)  # noqa: E731
THUMBS_UP = lambda **kw: hand('thumbs_up', extended=('thumb',), **kw)  # noqa: E731
L_SHAPE = lambda **kw: hand('point', extended=('thumb', 'index'), **kw)  # noqa: E731
POINT = lambda **kw: hand('point', extended=('index',), centre=(0.7, 0.5), **kw)  # noqa: E731


class Run:
    """Feeds frames at 30 fps and collects what the detector produced."""

    def __init__(self, enabled=ALL):
        self.g = ShortcutGestures(enabled=enabled)
        self.now = 0.0
        self.commands, self.events, self.speech = [], [], []

    def frames(self, other, dominant=None, count=1, clicked_at=None, stretching=False):
        for i in range(count):
            self.now += 1 / FPS
            o = other(i) if callable(other) else other
            commands, events, speech = self.g.update(o, dominant, self.now, clicked=(i == clicked_at),
                                                     stretching=stretching)
            self.commands += commands
            self.events += events
            self.speech += speech
        return self

    def ops(self):
        return [c['key'] if c['op'] == 'media' else c['op'] for c in self.commands]


# ---- swipes ---------------------------------------------------------------------

@pytest.mark.parametrize('direction,key', [(1, 'next'), (-1, 'previous')])
def test_a_quick_sideways_swipe_changes_track(direction, key):
    start = 0.5 - direction * 0.2
    run = Run().frames(PALM(centre=(start, 0.5)), count=3)
    run.frames(lambda i: PALM(centre=(start + direction * 0.05 * (i + 1), 0.5)), count=8)
    assert run.ops() == [key], 'one swipe, one track'


def test_a_slow_or_vertical_movement_is_not_a_swipe():
    run = Run().frames(lambda i: PALM(centre=(0.2 + 0.004 * i, 0.5)), count=100)  # 0.12 widths a second
    run.frames(lambda i: PALM(centre=(0.5, 0.2 + 0.05 * i)), count=10)  # quick, but up and down
    assert [c for c in run.commands if c.get('key') in ('next', 'previous')] == []


def test_stopping_after_a_swipe_does_not_also_pause():
    run = Run().frames(lambda i: PALM(centre=(0.2 + 0.05 * i, 0.5)), count=8)
    run.frames(PALM(centre=(0.6, 0.5)), count=60)
    assert run.ops() == ['next']


# ---- palm hold ------------------------------------------------------------------

def test_an_open_palm_held_still_for_a_second_pauses_once():
    run = Run().frames(PALM(), count=25)
    assert run.ops() == [], 'not before a second'
    run.frames(PALM(), count=60)
    assert run.ops() == ['play_pause'], 'once per hold, not every second'
    run.frames(FIST(), count=3).frames(hand('point', extended=('index',)), count=3).frames(PALM(), count=35)
    assert run.ops().count('play_pause') == 2, 'a new hold pauses again'


def test_both_palms_open_is_never_a_pause():
    run = Run().frames(PALM(), dominant=PALM(centre=(0.7, 0.5)), count=90)
    assert run.ops() == [], 'both palms is "leave gesture mode", not play/pause'


def test_a_drifting_hand_does_not_pause():
    run = Run().frames(lambda i: PALM(centre=(0.3 + 0.003 * i, 0.5)), count=90)
    assert 'play_pause' not in run.ops()


# ---- copy / paste ---------------------------------------------------------------

def test_grab_copies_and_opening_after_a_click_pastes():
    run = Run().frames(PALM(), count=5).frames(FIST(), count=20, clicked_at=10).frames(PALM(), count=40)
    assert run.ops() == ['copy', 'paste'], 'and the open hand after pasting is not a pause'


def test_opening_without_a_click_never_pastes():
    run = Run().frames(PALM(), count=5).frames(FIST(), count=20).frames(PALM(), count=3)
    assert run.ops() == ['copy']


def test_a_fist_made_slowly_from_another_pose_is_not_a_grab():
    run = Run().frames(PALM(), count=5).frames(hand('point', extended=('index',)), count=40)
    run.frames(FIST(), count=20, clicked_at=5).frames(PALM(), count=3)
    assert run.ops() == []


def test_a_grab_abandoned_for_another_pose_pastes_nothing():
    run = Run().frames(PALM(), count=5).frames(FIST(), count=10, clicked_at=2)
    run.frames(hand('victory', extended=('index', 'middle')), count=5).frames(PALM(), count=3)
    assert run.ops() == ['copy']


# ---- lock -----------------------------------------------------------------------

def test_holding_a_fist_asks_and_a_thumbs_up_locks():
    run = Run().frames(FIST(), count=55)
    assert run.speech == [] and 'lock' not in run.ops(), 'not before 2 s'
    run.frames(FIST(), count=10)
    assert run.speech == [LOCK_PROMPT] and 'lock' not in run.ops(), 'asking, not locking'
    run.frames(THUMBS_UP(), count=1)
    assert run.ops() == ['lock'] and run.speech == [LOCK_PROMPT]


def test_the_lock_question_is_asked_once_and_times_out():
    run = Run().frames(FIST(), count=65 + 5 * FPS + 5)
    assert run.speech == [LOCK_PROMPT, LOCK_CANCELLED]
    assert 'lock' not in run.ops()


def test_any_other_pose_cancels_the_lock():
    run = Run().frames(FIST(), count=65).frames(PALM(), count=1).frames(THUMBS_UP(), count=5)
    assert run.speech == [LOCK_PROMPT, LOCK_CANCELLED] and 'lock' not in run.ops()


def test_a_thumbs_up_with_the_right_hand_also_confirms():
    run = Run().frames(FIST(), count=65).frames(FIST(), dominant=THUMBS_UP(centre=(0.7, 0.5)), count=1)
    assert run.ops() == ['lock']


def test_holding_the_copy_fist_while_clicking_the_target_never_asks_to_lock():
    run = Run().frames(PALM(), count=5).frames(FIST(), count=90, clicked_at=30).frames(PALM(), count=3)
    assert run.speech == [] and run.ops() == ['copy', 'paste']


def test_leaving_gesture_mode_drops_the_lock_question():
    run = Run().frames(FIST(), count=65)
    run.g.reset()
    run.frames(THUMBS_UP(), count=5)
    assert 'lock' not in run.ops()


# ---- twist ----------------------------------------------------------------------

def test_turning_a_pinch_clockwise_raises_and_anticlockwise_lowers_the_volume():
    pinch = lambda angle: hand('pinch', extended=('index',), pinch=True, angle=angle)  # noqa: E731
    run = Run().frames(pinch(0), count=3)
    run.frames(lambda i: pinch(3 * (i + 1)), count=12)  # 36 degrees clockwise
    assert sum(c['steps'] for c in run.commands) == 3
    run.frames(lambda i: pinch(36 - 3 * (i + 1)), count=24)  # back past the start to -36
    assert sum(c['steps'] for c in run.commands) == -3, 'from +36 back to -36 degrees'
    assert all(c['op'] == 'volume' for c in run.commands)


def test_a_two_hand_resize_is_never_a_twist():
    pinch = lambda angle: hand('pinch', extended=('index',), pinch=True, angle=angle)  # noqa: E731
    run = Run().frames(lambda i: pinch(4 * i), count=15, stretching=True)
    assert run.commands == []


# ---- both hands -----------------------------------------------------------------

def test_a_two_hand_frame_takes_one_screenshot():
    run = Run().frames(L_SHAPE(), dominant=L_SHAPE(centre=(0.7, 0.5)), count=12)
    assert run.ops() == [], 'held half a second first'
    run.frames(L_SHAPE(), dominant=L_SHAPE(centre=(0.7, 0.5)), count=60)
    assert run.ops() == ['screenshot'], 'one per hold (3 s cooldown)'


def test_pointing_with_both_hands_is_not_a_frame():
    run = Run().frames(hand('point', extended=('index',)), dominant=POINT(), count=60)
    assert run.ops() == []


def test_pushing_both_palms_toward_the_camera_stops_everything():
    grow = lambda i: 0.10 + 0.006 * i  # noqa: E731
    run = Run()
    for i in range(12):
        run.frames(PALM(size=grow(i)), dominant=PALM(centre=(0.7, 0.5), size=grow(i)))
    assert run.ops() == ['stop']


def test_both_palms_held_still_is_not_a_push():
    run = Run().frames(PALM(), dominant=PALM(centre=(0.7, 0.5)), count=60)
    assert 'stop' not in run.ops()


# ---- config ---------------------------------------------------------------------

def test_switched_off_actions_do_nothing():
    run = Run(enabled=frozenset({'media.next'}))
    run.frames(PALM(), count=5).frames(FIST(), count=70, clicked_at=5).frames(PALM(), count=40)
    assert run.commands == [] and run.speech == []


def test_g4_is_live_and_made_with_the_other_hand():
    config = gesture_config.load()
    assert 'G4' in gesture_config.LIVE_STAGES
    for gesture in ('grab_release', 'swipe_left', 'swipe_right', 'twist', 'palm_hold', 'fist_hold'):
        assert config.for_gesture(gesture).hands == 'other'
    assert motions.SHORTCUT_SUBJECT == keyboard_input.SHORTCUT_SUBJECT


# ---- vision service -------------------------------------------------------------

def test_the_vision_service_sends_shortcuts_stop_and_speech():
    from ultron.agents import vision_service
    sent, said = [], []
    publisher = SimpleNamespace(emit=lambda *a: None, emit_raw=lambda subject, payload: sent.append((subject, payload)))
    clock = [0.0]
    service = vision_service.VisionService(publisher, open_camera=None, make_hands=None, make_faces=None,
                                           clock=lambda: clock[0], config=gesture_config.load(), speak=said.append)
    service.gesture = True

    def frames(left, right=None, count=1):
        for _ in range(count):
            clock[0] += 1 / FPS
            service.tracker.hands = {k: v for k, v in (('Left', left), ('Right', right)) if v is not None}
            service._hand_actions(clock[0])

    frames(PALM(), count=40)
    assert ('ultron.shortcut', {'op': 'media', 'key': 'play_pause'}) in sent
    frames(FIST(), count=65)
    assert said == [LOCK_PROMPT]
    for i in range(12):
        size = 0.10 + 0.006 * i
        frames(PALM(size=size), PALM(centre=(0.7, 0.5), size=size))
    assert ('ultron.ops.stop', {'source': 'gesture'}) in sent
    service.control('gesture_off', 'test')
    assert service.shortcuts.lock_until is None


def test_without_the_air_mouse_there_are_no_shortcut_gestures():
    from ultron.agents import vision_service
    service = vision_service.VisionService(SimpleNamespace(emit=None, emit_raw=None), open_camera=None,
                                           make_hands=None, make_faces=None, config=gesture_config.load(),
                                           air_mouse=False)
    assert service.shortcuts is None


# ---- action daemon: executing -----------------------------------------------------

class FakeKeyboard:
    def __init__(self):
        self.pressed, self.locked = [], 0

    def press(self, *names, times=1):
        self.pressed.append((names, times))

    def lock(self):
        self.locked += 1


class FakeAudit:
    def __init__(self):
        self.records = []

    def record(self, record):
        self.records.append(record)


def controller():
    keyboard, audit = FakeKeyboard(), FakeAudit()
    c = ShortcutController(keyboard, audit=audit)
    c.vision_state({'gesture': True})
    return c, keyboard, audit


@pytest.mark.parametrize('payload', [
    None, [], 'lock', {}, {'op': 'shutdown'}, {'op': 'media', 'key': 'stop'}, {'op': 'media'},
    {'op': 'volume', 'steps': 0}, {'op': 'volume', 'steps': 11}, {'op': 'volume', 'steps': True},
    {'op': 'volume', 'steps': 1.5}, {'op': 'volume'},
])
def test_malformed_shortcut_commands_are_refused(payload):
    assert parse_command(payload) is None
    c, keyboard, audit = controller()
    assert c.handle(payload) is False and keyboard.pressed == [] and keyboard.locked == 0


@pytest.mark.parametrize('payload,pressed,capability', [
    ({'op': 'media', 'key': 'play_pause'}, (('play_pause',), 1), 'media.play_pause'),
    ({'op': 'media', 'key': 'next'}, (('next',), 1), 'media.next'),
    ({'op': 'media', 'key': 'previous'}, (('previous',), 1), 'media.previous'),
    ({'op': 'volume', 'steps': 3}, (('volume_up',), 3), 'volume.adjust'),
    ({'op': 'volume', 'steps': -2}, (('volume_down',), 2), 'volume.adjust'),
    ({'op': 'copy'}, (('ctrl', 'c'), 1), 'clipboard.copy_paste'),
    ({'op': 'paste'}, (('ctrl', 'v'), 1), 'clipboard.copy_paste'),
    ({'op': 'screenshot'}, (('win', 'print_screen'), 1), 'screen.screenshot'),
])
def test_each_shortcut_presses_its_keys_and_is_audited(payload, pressed, capability):
    c, keyboard, audit = controller()
    assert c.handle(payload) is True
    assert keyboard.pressed == [pressed]
    assert [(r.capability, r.success, r.metadata['source']) for r in audit.records] == [(capability, True, 'gesture')]


def test_lock_locks_and_is_audited():
    c, keyboard, audit = controller()
    assert c.handle({'op': 'lock'}) is True
    assert keyboard.locked == 1 and audit.records[0].capability == 'system.lock'


def test_nothing_happens_unless_gesture_mode_is_on():
    keyboard = FakeKeyboard()
    c = ShortcutController(keyboard, audit=FakeAudit())
    assert c.handle({'op': 'lock'}) is False
    c.vision_state({'gesture': True})
    c.vision_state({'gesture': False})
    assert c.handle({'op': 'copy'}) is False and keyboard.pressed == [] and keyboard.locked == 0


def test_a_flood_of_commands_is_cut_off():
    c, keyboard, _ = controller()
    c.clock = lambda: 5.0
    results = [c.handle({'op': 'media', 'key': 'next'}) for _ in range(50)]
    assert results.count(True) == keyboard_input.MAX_COMMANDS_PER_SEC


def test_without_a_keyboard_backend_nothing_happens():
    c = ShortcutController(None, audit=FakeAudit())
    c.vision_state({'gesture': True})
    assert c.handle({'op': 'lock'}) is False


def test_a_failed_key_press_is_audited_as_failed():
    c, keyboard, audit = controller()

    def broken(*a, **kw):
        raise OSError('SendInput failed')
    keyboard.press = broken
    with pytest.raises(OSError):
        c.handle({'op': 'copy'})
    assert audit.records[0].success is False and 'SendInput' in audit.records[0].error


@pytest.mark.skipif(ctypes.sizeof(ctypes.c_void_p) != 8, reason='64-bit layout')
def test_windows_keyboard_sends_a_correct_sendinput_batch():
    calls = []
    kb = WindowsKeyboard(send=lambda n, array, size: calls.append((n, array, size)), lock=lambda: None)
    assert ctypes.sizeof(kb._INPUT) == 40, 'SendInput ignores INPUT of the wrong size'
    kb.press('ctrl', 'c')
    n, array, size = calls[0]
    assert n == 4 and size == 40
    events = [(array[i].ki.wVk, array[i].ki.dwFlags) for i in range(n)]
    assert events == [(0x11, 0), (0x43, 0), (0x43, 2), (0x11, 2)], 'down in order, up in reverse'
    kb.press('volume_up', times=2)
    n, array, _ = calls[1]
    assert n == 4 and all(array[i].ki.wVk == 0xAF and array[i].ki.dwFlags & 1 for i in range(n)), \
        'media keys are extended keys'
