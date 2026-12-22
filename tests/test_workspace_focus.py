"""Workspace focus (G5): the rock sign switches the hands from the desktop to the panels."""
from types import SimpleNamespace

from gesture_fixtures import synthetic_hand

from ultron.gestures import config as gesture_config
from ultron.gestures.workspace import IDLE_SEC, WorkspaceFocus

FPS = 30


def hand(pose, centre=(0.7, 0.5), pinch=1.0):
    extended = {'rock': ('index', 'pinky'), 'pinch': ('index',), 'fist': ()}.get(
        pose, ('thumb', 'index', 'middle', 'ring', 'pinky'))
    return SimpleNamespace(pose=pose, engaged=True, near=True, pinch=pinch, pinch_2d=pinch,
                           landmarks=synthetic_hand(extended=extended, centre=centre, pinch=pose == 'pinch'))


ROCK, OPEN, PINCH = hand('rock'), hand('open_palm'), hand('pinch', pinch=0.05)


class Run:
    def __init__(self):
        self.focus = WorkspaceFocus()
        self.now = 0.0
        self.events = []

    def frames(self, dominant, other=None, count=1):
        for _ in range(count):
            self.now += 1 / FPS
            self.events += self.focus.update(dominant, other, self.now)
        return self


# ---- the switch -------------------------------------------------------------------

def test_holding_the_rock_sign_for_a_second_turns_focus_on_once():
    run = Run().frames(ROCK, count=25)
    assert not run.focus.active, 'not before a second'
    run.frames(ROCK, count=60)
    assert run.focus.active
    assert [e['action'] for e in run.events] == ['focus_on'], 'one hold toggles once'


def test_the_rock_sign_again_turns_focus_off():
    run = Run().frames(ROCK, count=35).frames(OPEN, count=5).frames(ROCK, count=35)
    assert not run.focus.active
    assert [(e['action'], e['reason']) for e in run.events] == [('focus_on', 'rock'), ('focus_off', 'rock')]


def test_a_short_rock_sign_does_nothing():
    run = Run()
    for _ in range(5):
        run.frames(ROCK, count=20).frames(OPEN, count=5)
    assert not run.focus.active and run.events == []


def test_one_blurred_frame_does_not_restart_the_hold():
    run = Run().frames(ROCK, count=15).frames(hand('unknown'), count=1).frames(ROCK, count=16)
    assert run.focus.active


def test_the_left_hand_rock_sign_is_ignored():
    run = Run().frames(OPEN, other=hand('rock', centre=(0.3, 0.5)), count=60)
    assert not run.focus.active


def test_focus_ends_by_itself_without_a_pinch_but_pinching_keeps_it():
    run = Run().frames(ROCK, count=35).frames(OPEN, count=int(IDLE_SEC * FPS) - 40)
    assert run.focus.active, 'still on just before the timeout'
    run.frames(PINCH, count=3)
    run.frames(OPEN, count=int(IDLE_SEC * FPS) - 10)
    assert run.focus.active, 'a pinch (here with the right hand) restarted the timer'
    run.frames(OPEN, other=hand('pinch', centre=(0.3, 0.5), pinch=0.05), count=3)
    run.frames(OPEN, count=int(IDLE_SEC * FPS) + 5)
    assert not run.focus.active and run.events[-1] == {'type': 'workspace', 'action': 'focus_off', 'reason': 'idle'}


def test_leaving_gesture_mode_ends_focus():
    run = Run().frames(ROCK, count=35)
    run.focus.reset()
    assert not run.focus.active


def test_g5_is_live_in_the_config():
    config = gesture_config.load()
    assert 'G5' in gesture_config.LIVE_STAGES
    mapping = config.for_gesture('rock_hold')
    assert (mapping.action, mapping.hands, mapping.stage) == ('workspace.focus', 'dominant', 'G5')


# ---- the vision service -------------------------------------------------------------

def service_and_bus():
    from ultron.agents import vision_service
    sent = []
    publisher = SimpleNamespace(emit=lambda *a: None, emit_raw=lambda subject, payload: sent.append((subject, payload)))
    clock = [0.0]
    service = vision_service.VisionService(publisher, open_camera=None, make_hands=None, make_faces=None,
                                           clock=lambda: clock[0], config=gesture_config.load())
    service.gesture = True

    def frames(right, left=None, count=1):
        for _ in range(count):
            clock[0] += 1 / FPS
            service.tracker.hands = {k: v for k, v in (('Right', right), ('Left', left)) if v is not None}
            service._hand_actions(clock[0])
    return service, sent, frames


def test_in_focus_a_pinch_grabs_panels_and_never_reaches_the_desktop():
    service, sent, frames = service_and_bus()
    frames(OPEN, count=5)
    sent.clear()
    frames(ROCK, count=35)
    assert service.state()['workspace'] is True
    assert ('ultron.vision.state', {**service.state(), 'source': 'workspace'}) in sent, 'the UI is told'
    sent.clear()
    frames(OPEN, count=5)
    frames(PINCH, count=10)
    frames(OPEN, count=5)
    frames(OPEN, left=hand('open_palm', centre=(0.3, 0.5)), count=40)  # also no G4 palm hold
    desktop = [s for s, _ in sent if s in ('ultron.pointer', 'ultron.window', 'ultron.shortcut')]
    assert desktop == [], 'no mouse, window or shortcut command while in focus'


def test_entering_focus_releases_a_held_mouse_button_first():
    service, sent, frames = service_and_bus()
    frames(OPEN, count=10)
    frames(PINCH, count=20)  # pinch held: the air mouse presses the button
    assert ('ultron.pointer', {'op': 'down'}) in sent
    sent.clear()
    # The pinch reading stays closed while the rock sign is held, so only focus can release it.
    frames(hand('rock', pinch=0.05), count=35)
    assert service.state()['workspace'] is True
    assert [p['op'] for s, p in sent if s == 'ultron.pointer'] == ['up'], 'the button is released, once'


def test_after_focus_the_air_mouse_works_again():
    service, sent, frames = service_and_bus()
    frames(ROCK, count=35)
    frames(OPEN, count=5)
    frames(ROCK, count=35)
    assert service.state()['workspace'] is False
    sent.clear()
    for i in range(5):  # the air mouse sends a move only when the hand moves
        frames(hand('open_palm', centre=(0.5 + 0.02 * i, 0.5)))
    assert [p['op'] for s, p in sent if s == 'ultron.pointer'].count('move') >= 4


def test_gesture_mode_off_also_ends_focus():
    service, _, frames = service_and_bus()
    frames(ROCK, count=35)
    service.control('gesture_off', 'test')
    assert service.state()['workspace'] is False and service.workspace.active is False
