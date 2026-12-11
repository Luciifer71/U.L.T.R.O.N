"""Window gestures (G3): throw to a monitor in any direction, two-hand resize."""
import asyncio
from types import SimpleNamespace

import pytest

from ultron.control.window_control import (
    MIN_SIZE, Monitor, Rect, WindowController, monitor_of, parse_command, pick_monitor, place_on, scale_rect,
)
from ultron.gestures import config as gesture_config
from ultron.gestures.pointer import AirMouse
from ultron.gestures.windows import StretchDetector, ThrowDetector

FPS = 30


def screen(left, top, width, height, taskbar=48):
    return Monitor(Rect(left, top, left + width, top + height), Rect(left, top, left + width, top + height - taskbar))


LAPTOP = screen(0, 0, 1920, 1080)
FOUR_K = screen(1920, -540, 3840, 2160)  # the owner's setup: laptop left, 27" 4K right, centres not aligned
ABOVE = screen(0, -1080, 1920, 1080)
LEFT_OF = screen(-2560, 0, 2560, 1440)


# ---- choosing the monitor ---------------------------------------------------------

def test_flick_right_from_the_laptop_lands_on_the_4k_monitor_and_back():
    monitors = [LAPTOP, FOUR_K]
    assert pick_monitor(monitors, LAPTOP, 1, 0) == FOUR_K
    assert pick_monitor(monitors, LAPTOP, 0.9, -0.3) == FOUR_K, 'a slightly upward flick still counts'
    assert pick_monitor(monitors, FOUR_K, -1, 0) == LAPTOP
    assert pick_monitor(monitors, LAPTOP, -1, 0) is None, 'nothing to the left'
    assert pick_monitor(monitors, LAPTOP, 0, 1) is None, 'nothing below'


@pytest.mark.parametrize('monitors,start,direction,expected', [
    ([LAPTOP, ABOVE], LAPTOP, (0, -1), ABOVE),  # stacked
    ([LAPTOP, ABOVE], ABOVE, (0, 1), LAPTOP),
    ([LEFT_OF, LAPTOP, FOUR_K], LAPTOP, (-1, 0), LEFT_OF),  # three screens
    ([LEFT_OF, LAPTOP, FOUR_K], LAPTOP, (1, 0), FOUR_K),
    ([LEFT_OF, LAPTOP, FOUR_K], LEFT_OF, (1, 0), LAPTOP),  # the nearest one in that direction
])
def test_any_monitor_layout_works(monitors, start, direction, expected):
    assert pick_monitor(monitors, start, *direction) == expected


def test_a_window_belongs_to_the_monitor_holding_its_centre():
    assert monitor_of([LAPTOP, FOUR_K], Rect(1800, 100, 2600, 700)) == FOUR_K
    assert monitor_of([LAPTOP, FOUR_K], Rect(100, 100, 900, 700)) == LAPTOP


def test_a_thrown_window_keeps_its_relative_place_and_size_and_stays_on_screen():
    window = Rect(960, 0, 1920, 516)  # top-right quarter of the laptop's work area
    placed = place_on(window, LAPTOP, FOUR_K)
    work = FOUR_K.work
    assert placed.width == work.width // 2
    assert work.left <= placed.left and placed.right <= work.right
    assert work.top <= placed.top and placed.bottom <= work.bottom
    huge = place_on(Rect(0, 0, 3840, 2112), FOUR_K, LAPTOP)
    assert huge.width <= LAPTOP.work.width and huge.height <= LAPTOP.work.height


def test_resizing_scales_around_the_centre_within_limits():
    window = Rect(500, 300, 1300, 800)
    bigger = scale_rect(window, 1.5, LAPTOP.work)
    assert bigger.width == 1200 and bigger.centre == window.centre
    tiny = scale_rect(window, 0.1, LAPTOP.work)
    assert (tiny.width, tiny.height) == MIN_SIZE
    full = scale_rect(window, 10, LAPTOP.work)
    assert full == LAPTOP.work


@pytest.mark.parametrize('payload', [
    None, {}, {'op': 'close'}, {'op': 'throw', 'dx': 'left', 'dy': 0}, {'op': 'throw', 'dx': 0, 'dy': 0},
    {'op': 'throw', 'dx': float('nan'), 'dy': 1}, {'op': 'resize', 'scale': 'big'}, {'op': 'resize', 'scale': True},
])
def test_malformed_window_commands_are_refused(payload):
    assert parse_command(payload) is None


def test_resize_scale_is_clamped():
    assert parse_command({'op': 'resize', 'scale': 99})['scale'] == 2.5


# ---- the daemon's window controller ----------------------------------------------------

class FakeDesktop:
    def __init__(self, monitors=(LAPTOP, FOUR_K)):
        self._monitors = list(monitors)
        self.rects = {1: Rect(100, 100, 900, 700), 2: Rect(0, 0, 1920, 1032)}
        self.classes = {1: 'Notepad', 2: 'Progman'}
        self.maximised = set()
        self.calls = []
        self.title_bar = 1
        self.front = 1

    def monitors(self):
        return self._monitors

    def window_title_bar_under_cursor(self):
        return self.title_bar

    def foreground(self):
        return self.front

    def class_name(self, hwnd):
        return self.classes.get(hwnd, 'Window')

    def rect(self, hwnd):
        return self.rects.get(hwnd)

    def is_maximised(self, hwnd):
        return hwnd in self.maximised

    def restore(self, hwnd):
        self.calls.append(('restore', hwnd))
        self.maximised.discard(hwnd)

    def maximise(self, hwnd):
        self.calls.append(('maximise', hwnd))

    def set_rect(self, hwnd, rect):
        self.calls.append(('set', hwnd, rect))
        self.rects[hwnd] = rect


class FakeAudit:
    def __init__(self):
        self.records = []

    def record(self, record):
        self.records.append(record)


def controller(**kwargs):
    desktop, audit, now = FakeDesktop(**kwargs), FakeAudit(), [0.0]
    windows = WindowController(desktop, audit=audit, clock=lambda: now[0])
    windows.vision_state({'gesture': True})
    return windows, desktop, audit, now


def test_a_title_bar_drag_flicked_right_moves_the_window_to_the_4k_monitor():
    windows, desktop, audit, now = controller()
    windows.pointer('down')
    windows.pointer('up')
    assert windows.handle({'op': 'throw', 'dx': 1, 'dy': 0})
    moved = desktop.rects[1]
    assert FOUR_K.work.contains(*moved.centre)
    assert audit.records[-1].capability == 'window.throw' and audit.records[-1].success


def test_nothing_happens_unless_gesture_mode_is_on():
    windows, desktop, _, _ = controller()
    windows.vision_state({'gesture': False})
    windows.pointer('down')
    windows.pointer('up')
    assert not windows.handle({'op': 'throw', 'dx': 1, 'dy': 0})
    assert not windows.handle({'op': 'resize_start'})
    assert desktop.calls == []


def test_flicking_something_that_is_not_a_title_bar_never_throws_a_window():
    """Dragging a file inside a folder and flicking must not throw the folder."""
    windows, desktop, _, _ = controller()
    desktop.title_bar = None
    windows.pointer('down')
    windows.pointer('up')
    assert not windows.handle({'op': 'throw', 'dx': 1, 'dy': 0})
    assert desktop.calls == []


def test_the_desktop_and_taskbar_are_never_moved():
    windows, desktop, _, _ = controller()
    desktop.title_bar = desktop.front = 2  # Progman: the desktop itself
    windows.pointer('down')
    windows.pointer('up')
    assert not windows.handle({'op': 'throw', 'dx': 1, 'dy': 0})
    assert not windows.handle({'op': 'resize_start'})
    assert desktop.calls == []


def test_a_late_throw_is_ignored():
    windows, desktop, _, now = controller()
    windows.pointer('down')
    windows.pointer('up')
    now[0] = 5.0
    assert not windows.handle({'op': 'throw', 'dx': 1, 'dy': 0})


def test_a_maximised_window_arrives_maximised():
    windows, desktop, _, _ = controller()
    desktop.maximised.add(1)
    windows.pointer('down')
    windows.pointer('up')
    windows.handle({'op': 'throw', 'dx': 1, 'dy': 0})
    assert [c[0] for c in desktop.calls] == ['restore', 'set', 'maximise']


def test_no_monitor_that_way_changes_nothing_and_is_audited():
    windows, desktop, audit, _ = controller()
    windows.pointer('down')
    windows.pointer('up')
    assert not windows.handle({'op': 'throw', 'dx': -1, 'dy': 0})
    assert desktop.calls == [] and audit.records[-1].success is False


def test_two_hand_resize_scales_the_front_window_and_is_audited_once():
    windows, desktop, audit, _ = controller()
    original = desktop.rects[1]
    assert windows.handle({'op': 'resize_start'})
    windows.handle({'op': 'resize', 'scale': 1.4})
    windows.handle({'op': 'resize', 'scale': 1.2})
    assert desktop.rects[1].width == round(original.width * 1.2), 'scaled from the original, not compounded'
    assert windows.handle({'op': 'resize_end'})
    assert [r.capability for r in audit.records] == ['window.resize']
    assert not windows.handle({'op': 'resize', 'scale': 2.0}), 'nothing after the end'


def test_without_a_desktop_backend_nothing_happens():
    windows = WindowController(None, audit=FakeAudit())
    windows.vision_state({'gesture': True})
    assert not windows.handle({'op': 'resize_start'})


# ---- detecting the gestures ------------------------------------------------------

def hand(x=0.5, y=0.45, pinch=0.9, near=True, pose='point'):
    points = [[x, y, 0.0] for _ in range(21)]
    return SimpleNamespace(landmarks=points, pinch=pinch, pinch_2d=None, near=near, engaged=near, pose=pose)


def two_hands(left_x, right_x, pinch=0.2):
    left, right = hand(x=left_x, pinch=pinch), hand(x=right_x, pinch=pinch)
    for h, x in ((left, left_x), (right, right_x)):
        h.landmarks[4] = [x - 0.01, 0.45, 0.0]
        h.landmarks[8] = [x + 0.01, 0.45, 0.0]
    return right, left


def test_a_fast_flick_at_the_end_of_a_drag_is_a_throw_in_that_direction():
    thrower, now = ThrowDetector(), 0.0
    for i in range(10):
        now += 1 / FPS
        thrower.update(True, hand(x=0.4 + i * 0.002), now, False)
    for i in range(5):  # flick right
        now += 1 / FPS
        thrower.update(True, hand(x=0.42 + i * 0.04), now, False)
    throw = thrower.update(False, hand(x=0.6), now + 1 / FPS, True)
    assert throw['op'] == 'throw' and throw['dx'] > 0.9 and abs(throw['dy']) < 0.3


def test_a_slow_drag_and_drop_is_not_a_throw():
    thrower, now = ThrowDetector(), 0.0
    for i in range(30):
        now += 1 / FPS
        thrower.update(True, hand(x=0.4 + i * 0.004), now, False)
    assert thrower.update(False, hand(x=0.52), now + 1 / FPS, True) is None


def test_stretching_apart_grows_and_together_shrinks():
    stretch, commands, now = StretchDetector(), [], 0.0
    for gap in [0.2] * 3 + [0.2 + i * 0.02 for i in range(10)]:
        now += 1 / FPS
        right, left = two_hands(0.5 - gap / 2, 0.5 + gap / 2)
        commands += stretch.update(right, left, now)[0]
    assert commands[0] == {'op': 'resize_start'}
    scales = [c['scale'] for c in commands if c['op'] == 'resize']
    assert scales[-1] > 1.8 and scales == sorted(scales)
    right, left = two_hands(0.4, 0.6, pinch=0.9)
    for _ in range(3):
        now += 1 / FPS
        commands += stretch.update(right, left, now)[0]
    assert commands[-1] == {'op': 'resize_end'}


def test_one_hand_pinching_is_never_a_resize():
    stretch = StretchDetector()
    right, left = two_hands(0.3, 0.7)
    left.pinch = 0.9
    assert stretch.update(right, left, 0.1) == ([], [])
    assert stretch.update(right, None, 0.2) == ([], [])


# ---- click vs resize -----------------------------------------------------------

def test_two_hand_pinch_never_clicks_and_one_hand_still_does():
    from ultron.agents import vision_service
    recorder = SimpleNamespace(raw=[], signals=[])
    recorder.emit = lambda kind, payload: recorder.signals.append((kind, payload))
    recorder.emit_raw = lambda subject, payload: recorder.raw.append((subject, payload))
    clock = [0.0]
    service = vision_service.VisionService(recorder, open_camera=None, make_hands=None, make_faces=None,
                                           clock=lambda: clock[0], config=gesture_config.load())
    assert service.stretch is not None and service.thrower is not None
    service.gesture = True

    def frames(states):
        for right, left in states:
            clock[0] += 1 / FPS
            service.tracker.hands = {k: v for k, v in (('Right', right), ('Left', left)) if v is not None}
            service._hand_actions(clock[0])

    # Both hands pinch at almost the same moment (right first): a resize, no click.
    open_r, open_l = two_hands(0.3, 0.7, pinch=0.9)
    pinch_r, pinch_l = two_hands(0.3, 0.7)
    frames([(open_r, open_l)] * 3 + [(pinch_r, open_l)] + [(pinch_r, pinch_l)] * 6 + [(open_r, open_l)] * 4)
    pointer = [p['op'] for s, p in recorder.raw if s == 'ultron.pointer']
    window = [p['op'] for s, p in recorder.raw if s == 'ultron.window']
    assert 'down' not in pointer, 'two-hand pinch must never press the mouse button'
    assert window[0] == 'resize_start' and window[-1] == 'resize_end'

    # A quick tap with the right hand while the left hand rests in view: still a click.
    recorder.raw.clear()
    frames([(open_r, open_l)] * 10 + [(pinch_r, open_l)] * 3 + [(open_r, open_l)] * 5)
    pointer = [p['op'] for s, p in recorder.raw if s == 'ultron.pointer']
    assert pointer.count('down') == 1 and pointer.count('up') == 1

    # With only one hand in view the press is instant (no waiting).
    recorder.raw.clear()
    frames([(open_r, None)] * 10 + [(pinch_r, None)])
    assert [p['op'] for s, p in recorder.raw if s == 'ultron.pointer'][-1] == 'down'


def test_g3_is_live_in_the_config():
    assert 'G3' in gesture_config.LIVE_STAGES
