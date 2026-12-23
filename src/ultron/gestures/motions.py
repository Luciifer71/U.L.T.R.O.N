"""Shortcut gestures (stage G4): media, volume, copy/paste, screenshot, lock, stop.

Pure logic, driven once per camera frame by the vision service, like the air
mouse. The right hand stays the mouse, so every one-hand gesture here is made
with the **other** hand (the left, for a right-handed setup):

* **Swipe** left / right with an open palm: previous / next track.
* **Twist**: pinch and turn the wrist like a knob: volume up (clockwise) / down.
* **Palm hold**: an open palm held still for 1 s: pause / play.
* **Grab** (open hand closing into a fist) copies the selection. Click the target
  with the right hand, then open the left hand to paste. Opening without a
  click in between never pastes.
* **Fist hold** for 2 s: asks "Lock the PC? Thumbs up to confirm." Only a thumbs
  up within 5 s locks; anything else, or the time running out, cancels.

And with both hands:

* **Frame**: both hands in an L (index up, thumb out), held for half a second:
  screenshot.
* **Push**: both open palms pushed quickly toward the camera: STOP everything.

Commands go to the action daemon on ``ultron.shortcut`` (gesture mode only);
``stop`` is turned into the Ops stop by the vision service.
"""
from collections import deque
from dataclasses import dataclass, field
import math

from ultron.gestures.hands import INDEX, PINKY, features

SHORTCUT_SUBJECT = 'ultron.shortcut'

SWIPE_WINDOW_SEC = 0.35  # the swipe is measured over this much time
SWIPE_MIN_DISTANCE = 0.22  # fraction of the picture width
SWIPE_MAX_SLOPE = 0.6  # vertical / horizontal: a mostly sideways movement
SWIPE_COOLDOWN_SEC = 0.6
HOLD_SEC = 1.0  # palm hold
HOLD_MAX_DRIFT = 0.04  # palm centre movement (picture fraction) still counting as still
GRAB_AFTER_OPEN_SEC = 0.8  # a fist this soon after an open hand is a grab
LOCK_HOLD_SEC = 2.0
LOCK_CONFIRM_SEC = 5.0
TWIST_STEP_DEG = 12.0  # one volume step (2%) per this much turn
TWIST_MAX_STEPS = 5  # per message
FRAME_HOLD_SEC = 0.5
FRAME_MIN_SPAN = 0.2  # hands at least this far apart (picture width)
FRAME_COOLDOWN_SEC = 3.0
PUSH_WINDOW_SEC = 0.5
PUSH_GROWTH = 1.3  # both palms look this much bigger: pushed toward the camera
PUSH_COOLDOWN_SEC = 2.0

LOCK_PROMPT = 'Lock the PC? Thumbs up to confirm.'
LOCK_CANCELLED = 'Lock cancelled.'
# While asking, these left-hand poses keep waiting (thumbs up is the answer).
LOCK_WAIT_POSES = frozenset({'fist', 'unknown', 'thumbs_up'})


@dataclass(frozen=True)
class Seen:
    """One engaged hand this frame: its confirmed pose and measurements."""
    pose: str
    centre: tuple
    size: float
    thumb_out: bool
    roll: float  # angle of the knuckle line in degrees, in true picture proportions


def _seen(hand, aspect):
    """A Seen for an engaged hand with readable landmarks, else None (measured once per frame)."""
    landmarks = getattr(hand, 'landmarks', None) or []
    if hand is None or not getattr(hand, 'engaged', False) or len(landmarks) != 21:
        return None
    try:
        f = features(landmarks)
    except ValueError:
        return None
    a, b = landmarks[INDEX[0]], landmarks[PINKY[0]]
    roll = math.degrees(math.atan2(b[1] - a[1], (b[0] - a[0]) * aspect))
    return Seen(hand.pose, f.palm_center, f.palm_size, f.extended.get('thumb') is True, roll)


def _pose(seen):
    return seen.pose if seen is not None else None


def _l_shape(seen):
    """Index up, thumb out, other fingers curled (one corner of a frame)."""
    return _pose(seen) == 'point' and seen.thumb_out


@dataclass
class ShortcutGestures:
    enabled: frozenset = frozenset()  # gesture-config actions that are switched on
    swipe_distance: float = SWIPE_MIN_DISTANCE  # per user after calibration (G6)
    twist_step: float = TWIST_STEP_DEG  # per user after calibration (G6)
    trail: deque = field(default_factory=lambda: deque(maxlen=30))  # (time, x, y) of the open palm
    last_swipe: float = -math.inf
    palm_episode: dict = None  # one open-palm stretch: {'anchor', 'since', 'used'}
    last_open: float = -math.inf
    grab: dict = None  # {'clicked'} from the grab until the hand opens
    fist_since: float = None
    lock_asked: bool = False
    lock_until: float = None  # waiting for a thumbs up until then
    twist_angle: float = None
    frame_since: float = None
    last_frame: float = -math.inf
    sizes: deque = field(default_factory=lambda: deque(maxlen=30))  # (time, left size, right size)
    last_push: float = -math.inf

    def update(self, other, dominant, now, *, clicked=False, stretching=False, aspect=16 / 9):
        """Feed one frame. Returns (commands, events, speech).

        ``clicked``: the air mouse clicked this frame. ``stretching``: a two-hand
        resize is running (its pinches are not a twist).
        """
        out = ([], [], [])
        other, dominant = _seen(other, aspect), _seen(dominant, aspect)
        if self.lock_until is not None:
            self._confirm_lock(other, dominant, now, out)
            return out
        self._both_hands(other, dominant, now, out)
        pose = _pose(other)
        self._grab(pose, now, clicked, out)
        self._palm(other, pose, dominant, now, out)
        self._twist(other, pose, stretching, out)
        return out

    def _emit(self, out, action, command, event=None):
        if action in self.enabled:
            out[0].append(command)
            out[1].append({'type': 'shortcut', 'action': event or command['op']})

    # ---- left hand --------------------------------------------------------
    def _grab(self, pose, now, clicked, out):
        if self.grab is not None and clicked:
            self.grab['clicked'] = True  # the right hand chose where to paste
        if pose == 'fist':
            if self.fist_since is None:
                self.fist_since = now
                if now - self.last_open <= GRAB_AFTER_OPEN_SEC:
                    self.grab = {'clicked': False}
                    self._emit(out, 'clipboard.copy_paste', {'op': 'copy'})
            if (not self.lock_asked and now - self.fist_since >= LOCK_HOLD_SEC
                    and not (self.grab and self.grab['clicked']) and 'system.lock' in self.enabled):
                self.lock_asked = True
                self.lock_until = now + LOCK_CONFIRM_SEC
                out[1].append({'type': 'shortcut', 'action': 'lock_prompt'})
                out[2].append(LOCK_PROMPT)
        elif pose == 'open_palm':
            if self.grab is not None and self.grab['clicked']:
                self._emit(out, 'clipboard.copy_paste', {'op': 'paste'})
                self.palm_episode = {'anchor': None, 'since': now, 'used': True}  # not a pause too
            self.grab, self.fist_since, self.lock_asked = None, None, False
            self.last_open = now
        elif pose != 'unknown':  # another pose, or the hand is gone: nothing is pasted
            self.grab, self.fist_since, self.lock_asked = None, None, False

    def _confirm_lock(self, other, dominant, now, out):
        if _pose(other) == 'thumbs_up' or _pose(dominant) == 'thumbs_up':
            self.lock_until = None
            self._emit(out, 'system.lock', {'op': 'lock'})
            self.grab = None
            return
        if now > self.lock_until or _pose(other) not in LOCK_WAIT_POSES:
            self.lock_until = None
            self.grab = None
            out[1].append({'type': 'shortcut', 'action': 'lock_cancelled'})
            out[2].append(LOCK_CANCELLED)

    def _palm(self, other, pose, dominant, now, out):
        if pose != 'open_palm':
            self.trail.clear()
            if pose != 'unknown':
                self.palm_episode = None
            return
        x, y = other.centre
        self.trail.append((now, x, y))
        episode = self.palm_episode
        if episode is None:
            episode = self.palm_episode = {'anchor': None, 'since': now, 'used': False}
        if episode['anchor'] is None:
            episode['anchor'], episode['since'] = (x, y), now
        if math.dist(episode['anchor'], (x, y)) > HOLD_MAX_DRIFT:
            episode['anchor'], episode['since'] = (x, y), now
        swipe = self._swipe(now)
        if swipe:
            episode['used'] = True  # a swipe, then stopping, is not a pause
            self._emit(out, 'media.' + swipe, {'op': 'media', 'key': swipe}, 'swipe_' + ('left' if swipe == 'previous' else 'right'))
            return
        # Both palms open is "leave gesture mode" (or the push), never a pause.
        if _pose(dominant) == 'open_palm':
            episode['since'] = now
            return
        if not episode['used'] and now - episode['since'] >= HOLD_SEC:
            episode['used'] = True
            self._emit(out, 'media.play_pause', {'op': 'media', 'key': 'play_pause'}, 'palm_hold')

    def _swipe(self, now):
        if now - self.last_swipe < SWIPE_COOLDOWN_SEC:
            return None
        recent = [p for p in self.trail if p[0] >= now - SWIPE_WINDOW_SEC]
        if len(recent) < 3:
            return None
        dx, dy = recent[-1][1] - recent[0][1], recent[-1][2] - recent[0][2]
        if abs(dx) < self.swipe_distance or abs(dy) > SWIPE_MAX_SLOPE * abs(dx):
            return None
        self.last_swipe = now
        self.trail.clear()
        return 'next' if dx > 0 else 'previous'  # the picture is mirrored: +x is your right

    def _twist(self, other, pose, stretching, out):
        if pose != 'pinch' or stretching:
            if pose != 'unknown':
                self.twist_angle = None
            return
        angle = other.roll
        if self.twist_angle is None:
            self.twist_angle = angle
            return
        turned = (angle - self.twist_angle + 180) % 360 - 180
        steps = int(turned / self.twist_step)
        if steps:
            steps = max(-TWIST_MAX_STEPS, min(TWIST_MAX_STEPS, steps))
            self.twist_angle += steps * self.twist_step
            # Clockwise as you see it in the mirrored picture: volume up.
            self._emit(out, 'volume.adjust', {'op': 'volume', 'steps': steps}, 'twist')

    # ---- both hands -------------------------------------------------------
    def _both_hands(self, other, dominant, now, out):
        if _l_shape(other) and _l_shape(dominant) and \
                abs(other.centre[0] - dominant.centre[0]) >= FRAME_MIN_SPAN:
            self.frame_since = now if self.frame_since is None else self.frame_since
            if now - self.frame_since >= FRAME_HOLD_SEC and now - self.last_frame >= FRAME_COOLDOWN_SEC:
                self.last_frame = now
                self._emit(out, 'screen.screenshot', {'op': 'screenshot'}, 'frame')
        else:
            self.frame_since = None
        if _pose(other) == 'open_palm' and _pose(dominant) == 'open_palm':
            self.sizes.append((now, other.size, dominant.size))
            start = next((s for s in self.sizes if s[0] >= now - PUSH_WINDOW_SEC), None)
            if (start is not None and now - self.last_push >= PUSH_COOLDOWN_SEC
                    and self.sizes[-1][1] >= start[1] * PUSH_GROWTH and self.sizes[-1][2] >= start[2] * PUSH_GROWTH):
                self.last_push = now
                self.sizes.clear()
                self._emit(out, 'system.stop', {'op': 'stop'}, 'push')
        else:
            self.sizes.clear()

    def reset(self):
        """Gesture mode ended: forget everything, including a pending lock question."""
        self.trail.clear()
        self.sizes.clear()
        self.palm_episode = self.grab = self.fist_since = self.lock_until = None
        self.twist_angle = self.frame_since = None
        self.lock_asked = False
