"""Gesture calibration (G6): fit the air mouse to *your* reach and *your* pinch.

Reach: the air mouse maps a box of the camera picture to the whole desktop
(``pointer.ACTIVE_AREA``). Hold the right hand still for a moment at the
top-left, top-right, bottom-right and bottom-left corners you can comfortably
reach; the four points give a new box, pulled in by a small margin so the
screen edges are easy to reach.

Pinch: hold a pinch (thumb and index tips together), then a fist. The pinch
reading becomes the level the pinch detector starts from, and the press
threshold is capped just under the fist reading, so a fist can never click.

"calibrate gestures" runs every step; "calibrate pinch" only the pinch steps.
A result that is too small or too alike, a step left too long, or gesture mode
turning off cancels and keeps the old values.

Results are saved to ``runtime/gesture-profile.json`` and loaded at startup;
a missing or broken part falls back to the defaults on its own. Pure logic: no
camera, no I/O except the profile helpers.
"""
import json
import logging
import math
import os
from collections import deque
from dataclasses import dataclass, field

from ultron.gestures.pointer import ACTIVE_AREA, KNUCKLE, PinchDetector

logger = logging.getLogger('ultron.vision')

CORNERS = ('top-left', 'top-right', 'bottom-right', 'bottom-left')
PINCH_STEPS = ('pinch', 'fist')
ALL_STEPS = CORNERS + PINCH_STEPS
HOLD_SEC = 1.0  # hold this long ...
HOLD_MAX_DRIFT = 0.03  # ... within this distance (picture fraction) of the average
PINCH_MAX_SPREAD = 0.05  # a held pinch or fist reading stays this close to its average
MIN_STEP_DISTANCE = 0.12  # each corner this far from the previous one, so one hold never counts twice
STEP_TIMEOUT_SEC = 20.0  # cancel if a step is not held within this long
MARGIN = 0.03  # pull the box in by this much, so the corners are easy to reach
MIN_WIDTH, MIN_HEIGHT = 0.25, 0.2  # smaller boxes make the pointer too twitchy
TOUCH_RANGE = (0.05, 0.32)  # a sensible touching reading (palm sizes)
MIN_FIST_GAP = 0.06  # the fist must read at least this far above the pinch
CEILING_GAP, CEILING_MAX = 0.03, 0.40  # press at most this far under the fist, and never above this

START_TEXT = 'Gesture calibration. '
PINCH_START_TEXT = 'Pinch calibration. '
STEP_TEXT = {
    'pinch': 'Pinch your thumb and index finger together and hold.',
    'fist': 'Now make a fist and hold.',
}
CORNER_TEXT = 'Hold your right hand still at the {corner} corner you can comfortably reach.'
DONE_TEXT = 'Calibration done. The air mouse now fits your reach and your pinch.'
PINCH_DONE_TEXT = 'Pinch calibration done.'
SMALL_TEXT = 'That area is too small, so calibration was cancelled.'
ALIKE_TEXT = 'Your pinch and fist look too alike, so calibration was cancelled.'
TIMEOUT_TEXT = 'Calibration cancelled: the step was not held.'


def _usable(hand):
    landmarks = getattr(hand, 'landmarks', None) or []
    return hand is not None and getattr(hand, 'near', getattr(hand, 'engaged', False)) and len(landmarks) == 21


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def reach_area(points):
    """The box (x0, y0, x1, y1) from the four corner points, or None if too small."""
    top_left, top_right, bottom_right, bottom_left = points
    x0 = (top_left[0] + bottom_left[0]) / 2 + MARGIN
    x1 = (top_right[0] + bottom_right[0]) / 2 - MARGIN
    y0 = (top_left[1] + top_right[1]) / 2 + MARGIN
    y1 = (bottom_left[1] + bottom_right[1]) / 2 - MARGIN
    return valid_area((x0, y0, x1, y1))


def valid_area(area):
    """The area as a tuple of four floats in the picture and big enough, or None."""
    if not isinstance(area, (list, tuple)) or len(area) != 4 or not all(_number(v) for v in area):
        return None
    x0, y0, x1, y1 = (min(1.0, max(0.0, float(v))) for v in area)
    if x1 - x0 < MIN_WIDTH or y1 - y0 < MIN_HEIGHT:
        return None
    return (round(x0, 4), round(y0, 4), round(x1, 4), round(y1, 4))


def measured_pinch(touch, fist):
    """(touch, fist) from a calibration if they are sensible and clearly apart, else None."""
    if not (_number(touch) and _number(fist)):
        return None
    if not TOUCH_RANGE[0] <= touch <= TOUCH_RANGE[1] or fist - touch < MIN_FIST_GAP or fist > 1.0:
        return None
    return round(touch, 3), round(fist, 3)


def pinch_ceiling(fist):
    """Highest press threshold for this fist reading: just under it, and never above CEILING_MAX."""
    return min(CEILING_MAX, fist - CEILING_GAP)


def apply_pinch(detector, touch=None, fist=None):
    """Start a pinch detector from saved values (either may be None: keep the default)."""
    if touch is not None:
        detector.touch = touch
    if fist is not None:
        detector.ceiling = pinch_ceiling(fist)


@dataclass
class GestureCalibration:
    """Held steps, one after another. Feed the dominant hand every frame."""
    steps: tuple = ALL_STEPS
    active: bool = False
    step: int = 0
    step_since: float = 0.0
    points: list = field(default_factory=list)  # corner points held
    readings: dict = field(default_factory=dict)  # pinch / fist readings held
    samples: deque = field(default_factory=deque)  # (time, values) of the current hold
    area: tuple | None = None  # set when calibration succeeds (if it measured reach)
    pinch: tuple | None = None  # (touch, fist), set when calibration succeeds (if it measured pinch)

    def start(self, now, steps=ALL_STEPS):
        """Begin at the first step. Returns (events, speech)."""
        self.steps, self.active, self.step = tuple(steps), True, 0
        self.points, self.readings, self.area, self.pinch = [], {}, None, None
        self._next_step(now)
        events, speech = self._prompt()
        intro = START_TEXT if self.steps[0] in CORNERS else PINCH_START_TEXT
        return events, [intro + speech[0]]

    def update(self, hand, now):
        """Returns (events, speech). ``active`` turns False when it ends."""
        if not self.active:
            return [], []
        if now - self.step_since >= STEP_TIMEOUT_SEC:
            return self._finish(TIMEOUT_TEXT, ok=False)
        kind = self.steps[self.step]
        value = self._reading(kind, hand)
        if value is None:
            self.samples.clear()
            return [], []
        self.samples.append((now, value))
        while self.samples and now - self.samples[0][0] > HOLD_SEC:
            self.samples.popleft()
        if now - self.samples[0][0] < HOLD_SEC * 0.9:
            return [], []
        mean = tuple(sum(s[1][i] for s in self.samples) / len(self.samples) for i in range(len(value)))
        limit = HOLD_MAX_DRIFT if kind in CORNERS else PINCH_MAX_SPREAD
        if any(math.dist(s[1], mean) > limit for s in self.samples):
            return [], []
        if kind in CORNERS:
            if self.points and math.dist(mean, self.points[-1]) < MIN_STEP_DISTANCE:
                return [], []  # still at the previous corner
            self.points.append(mean)
        else:
            self.readings[kind] = mean[0]
        if self.step + 1 < len(self.steps):
            self.step += 1
            self._next_step(now)
            return self._prompt()
        return self._result()

    def cancel(self):
        self.active, self.area, self.pinch = False, None, None
        self.samples.clear()

    @staticmethod
    def _reading(kind, hand):
        """The value held during this step, or None while the hand is not doing it."""
        if not _usable(hand):
            return None
        if kind in CORNERS:
            return tuple(hand.landmarks[KNUCKLE][:2])
        pinch = getattr(hand, 'pinch', None)
        if not _number(pinch):
            return None
        if kind == 'pinch':
            pinch_2d = getattr(hand, 'pinch_2d', None)
            touching = hand.pose == 'pinch' or (_number(pinch_2d) and pinch_2d < PinchDetector.TWO_D_TOUCH)
            return (pinch,) if touching else None
        return (pinch,) if hand.pose == 'fist' else None

    def _result(self):
        area = reach_area(self.points) if any(s in CORNERS for s in self.steps) else None
        if any(s in CORNERS for s in self.steps) and area is None:
            return self._finish(SMALL_TEXT, ok=False)
        pinch = measured_pinch(self.readings.get('pinch'), self.readings.get('fist'))
        if pinch is None:
            return self._finish(ALIKE_TEXT, ok=False)
        self.area, self.pinch = area, pinch
        return self._finish(DONE_TEXT if area else PINCH_DONE_TEXT, ok=True)

    def _next_step(self, now):
        self.step_since = now
        self.samples.clear()

    def _prompt(self):
        kind = self.steps[self.step]
        text = CORNER_TEXT.format(corner=kind.replace('-', ' ')) if kind in CORNERS else STEP_TEXT[kind]
        return [{'type': 'calibration', 'step': self.step + 1, 'of': len(self.steps), 'prompt': text}], [text]

    def _finish(self, text, ok):
        self.active = False
        self.samples.clear()
        event = {'type': 'calibration', 'step': 0, 'of': len(self.steps), 'done': True, 'ok': ok, 'prompt': text}
        return [event], [text]


@dataclass(frozen=True)
class Profile:
    """What is saved for this user. ``touch`` / ``fist`` are None when never measured."""
    reach: tuple = ACTIVE_AREA
    touch: float | None = None
    fist: float | None = None


def _read(path):
    try:
        with open(path, encoding='utf-8') as handle:
            data = json.load(handle)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as error:
        logger.warning('[VISION] Ignoring %s: %s', path, error)
        return {}
    return data if isinstance(data, dict) else {}


def load_profile(path):
    """The saved profile; each missing or broken part falls back to its default."""
    data = _read(path)
    reach = valid_area(data.get('reach')) or ACTIVE_AREA
    pinch = data.get('pinch') if isinstance(data.get('pinch'), dict) else {}
    touch, fist = pinch.get('touch'), pinch.get('fist')
    touch = round(touch, 3) if _number(touch) and TOUCH_RANGE[0] <= touch <= TOUCH_RANGE[1] else None
    fist = round(fist, 3) if touch is not None and _number(fist) and touch < fist <= 1.0 else None
    return Profile(reach, touch, fist)


def save_profile(path, reach=None, touch=None, fist=None):
    """Save the given parts, keeping the others already saved. Returns False if it failed."""
    data = _read(path)
    if reach is not None:
        data['reach'] = list(reach)
    if touch is not None or fist is not None:
        pinch = data.get('pinch') if isinstance(data.get('pinch'), dict) else {}
        if touch is not None:
            pinch['touch'] = round(touch, 3)
        if fist is not None:
            pinch['fist'] = round(fist, 3)
        data['pinch'] = pinch
    data['version'] = 1
    try:
        os.makedirs(os.path.dirname(os.fspath(path)) or '.', exist_ok=True)
        temporary = f'{os.fspath(path)}.tmp'
        with open(temporary, 'w', encoding='utf-8') as handle:
            json.dump(data, handle)
        os.replace(temporary, path)
        return True
    except OSError as error:
        logger.error('[VISION] Could not save %s: %s', path, error)
        return False
