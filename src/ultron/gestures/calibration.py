"""Air-mouse reach calibration (G6): fit the pointer to the area *you* reach.

The air mouse maps a box of the camera picture to the whole desktop
(``pointer.ACTIVE_AREA``). People and camera placements differ, so the box can be
measured instead: hold the right hand still for a moment at the top-left,
top-right, bottom-right and bottom-left corners you can comfortably reach. The
four points give a new box, pulled in by a small margin so the screen edges are
easy to reach. A box that is too small, a step left too long, or gesture mode
turning off cancels and keeps the old box.

The result is saved to ``runtime/gesture-profile.json`` and loaded at startup;
a missing or broken file means the default box. Pure logic: no camera, no I/O
except the profile helpers.
"""
import json
import logging
import math
import os
from collections import deque
from dataclasses import dataclass, field

from ultron.gestures.pointer import ACTIVE_AREA, KNUCKLE

logger = logging.getLogger('ultron.vision')

CORNERS = ('top-left', 'top-right', 'bottom-right', 'bottom-left')
HOLD_SEC = 1.0  # hold this long ...
HOLD_MAX_DRIFT = 0.03  # ... within this distance (picture fraction) of the average
MIN_STEP_DISTANCE = 0.12  # each corner this far from the previous one, so one hold never counts twice
STEP_TIMEOUT_SEC = 20.0  # cancel if a corner is not held within this long
MARGIN = 0.03  # pull the box in by this much, so the corners are easy to reach
MIN_WIDTH, MIN_HEIGHT = 0.25, 0.2  # smaller boxes make the pointer too twitchy

START_TEXT = 'Gesture calibration. '
STEP_TEXT = 'Hold your right hand still at the {corner} corner you can comfortably reach.'
DONE_TEXT = 'Calibration done. The air mouse now fits your reach.'
SMALL_TEXT = 'That area is too small, so calibration was cancelled.'
TIMEOUT_TEXT = 'Calibration cancelled: no corner was held.'


def _usable(hand):
    landmarks = getattr(hand, 'landmarks', None) or []
    return hand is not None and getattr(hand, 'near', getattr(hand, 'engaged', False)) and len(landmarks) == 21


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
    if not isinstance(area, (list, tuple)) or len(area) != 4:
        return None
    if not all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in area):
        return None
    x0, y0, x1, y1 = (min(1.0, max(0.0, float(v))) for v in area)
    if x1 - x0 < MIN_WIDTH or y1 - y0 < MIN_HEIGHT:
        return None
    return (round(x0, 4), round(y0, 4), round(x1, 4), round(y1, 4))


@dataclass
class ReachCalibration:
    """Four held corners, one after another. Feed the dominant hand every frame."""
    active: bool = False
    step: int = 0
    step_since: float = 0.0
    points: list = field(default_factory=list)
    samples: deque = field(default_factory=deque)  # (time, x, y) of the knuckle
    area: tuple | None = None  # set when calibration succeeds

    def start(self, now):
        """Begin at the first corner. Returns (events, speech)."""
        self.active, self.step, self.points, self.area = True, 0, [], None
        self._next_step(now)
        events, speech = self._prompt()
        return events, [START_TEXT + speech[0]]

    def update(self, hand, now):
        """Returns (events, speech). ``active`` turns False when it ends."""
        if not self.active:
            return [], []
        if now - self.step_since >= STEP_TIMEOUT_SEC:
            return self._finish(TIMEOUT_TEXT)
        if not _usable(hand):
            self.samples.clear()
            return [], []
        x, y = hand.landmarks[KNUCKLE][:2]
        self.samples.append((now, x, y))
        while self.samples and now - self.samples[0][0] > HOLD_SEC:
            self.samples.popleft()
        if not self.samples or now - self.samples[0][0] < HOLD_SEC * 0.9:
            return [], []
        mx = sum(s[1] for s in self.samples) / len(self.samples)
        my = sum(s[2] for s in self.samples) / len(self.samples)
        if any(math.hypot(s[1] - mx, s[2] - my) > HOLD_MAX_DRIFT for s in self.samples):
            return [], []
        if self.points and math.hypot(mx - self.points[-1][0], my - self.points[-1][1]) < MIN_STEP_DISTANCE:
            return [], []  # still at the previous corner
        self.points.append((mx, my))
        if len(self.points) < len(CORNERS):
            self.step += 1
            self._next_step(now)
            return self._prompt()
        self.area = reach_area(self.points)
        return self._finish(DONE_TEXT if self.area else SMALL_TEXT)

    def cancel(self):
        self.active, self.area = False, None
        self.samples.clear()

    def _next_step(self, now):
        self.step_since = now
        self.samples.clear()

    def _prompt(self):
        text = STEP_TEXT.format(corner=CORNERS[self.step].replace('-', ' '))
        return [{'type': 'calibration', 'step': self.step + 1, 'of': len(CORNERS), 'prompt': text}], [text]

    def _finish(self, text):
        self.active = False
        self.samples.clear()
        event = {'type': 'calibration', 'step': 0, 'of': len(CORNERS), 'done': True,
                 'ok': self.area is not None, 'prompt': text}
        return [event], [text]


def load_profile(path):
    """The saved reach area, or ACTIVE_AREA when there is none or it is broken."""
    try:
        with open(path, encoding='utf-8') as handle:
            data = json.load(handle)
    except FileNotFoundError:
        return ACTIVE_AREA
    except (OSError, ValueError) as error:
        logger.warning('[VISION] Ignoring %s: %s', path, error)
        return ACTIVE_AREA
    area = valid_area(data.get('reach')) if isinstance(data, dict) else None
    if area is None:
        logger.warning('[VISION] Ignoring %s: no valid reach area.', path)
        return ACTIVE_AREA
    return area


def save_profile(path, area):
    """Write the reach area; returns False if it could not be saved."""
    try:
        os.makedirs(os.path.dirname(os.fspath(path)) or '.', exist_ok=True)
        temporary = f'{os.fspath(path)}.tmp'
        with open(temporary, 'w', encoding='utf-8') as handle:
            json.dump({'version': 1, 'reach': list(area)}, handle)
        os.replace(temporary, path)
        return True
    except OSError as error:
        logger.error('[VISION] Could not save %s: %s', path, error)
        return False
