"""Window gestures (stage G3): throw a window to another monitor, two-hand resize.

Pure logic, driven once per camera frame by the vision service, like the air
mouse. It decides *what* the hands mean and returns small commands that the
vision service sends to the action daemon on ``ultron.window``; the daemon
finds the window and the monitors and does the moving (gesture mode only).

* **Throw**: drag a window by its title bar with the air mouse and flick your
  hand as you let go. A fast, clearly directed flick sends the window to the
  monitor in that direction (the daemon uses Windows' real monitor layout, so
  side by side, stacked or offset screens all work). A slow drop does nothing
  extra: the window simply stays where you dragged it.
* **Stretch**: pinch with both hands and pull them apart or together to make
  the window in front bigger or smaller, like zooming a photo.
"""
from collections import deque
from dataclasses import dataclass, field
import math

from ultron.gestures.pointer import KNUCKLE, PinchDetector, THUMB_TIP, INDEX_TIP, to_desktop

WINDOW_SUBJECT = 'ultron.window'

THROW_WINDOW_SEC = 0.2  # the flick is measured over the last moments of the drag
THROW_MIN_SPEED = 1.1  # desktop widths per second: a deliberate flick, not a drop
THROW_MIN_DISTANCE = 0.1  # fraction of the desktop covered during that window
STRETCH_MIN_CHANGE = 0.02  # send a new size when it changes by at least 2%
STRETCH_LIMITS = (0.4, 2.5)  # never shrink below 40% or grow past 250% in one gesture
STRETCH_MIN_SPAN = 0.06  # hands this close (fraction of the picture) cannot be measured reliably


@dataclass
class ThrowDetector:
    """Watches a drag and reports a flick at the moment it ends."""
    trail: deque = field(default_factory=lambda: deque(maxlen=20))  # (time, x, y) while dragging

    def update(self, dragging, hand, now, drag_ended):
        """Feed one frame. Returns a throw command or None."""
        landmarks = getattr(hand, 'landmarks', None) or []
        if dragging and len(landmarks) == 21:
            self.trail.append((now, *to_desktop(*landmarks[KNUCKLE][:2])))
        if not drag_ended:
            if not dragging:
                self.trail.clear()
            return None
        command = self._flick(now)
        self.trail.clear()
        return command

    def _flick(self, now):
        recent = [p for p in self.trail if p[0] >= now - THROW_WINDOW_SEC - 0.15]
        if len(recent) < 3:
            return None
        # Fastest sustained movement over any THROW_WINDOW_SEC span near the end
        # (opening the pinch at the end slows the hand, so look just before it).
        best = None
        for i, (t0, x0, y0) in enumerate(recent):
            for t1, x1, y1 in recent[i + 1:]:
                span = t1 - t0
                if span <= 0 or span > THROW_WINDOW_SEC:
                    continue
                dx, dy = x1 - x0, y1 - y0
                distance = math.hypot(dx, dy)
                if best is None or distance > best[0]:
                    best = (distance, dx, dy, span)
        if best is None:
            return None
        distance, dx, dy, span = best
        if distance < THROW_MIN_DISTANCE or distance / span < THROW_MIN_SPEED:
            return None
        return {'op': 'throw', 'dx': round(dx / distance, 4), 'dy': round(dy / distance, 4)}


def _pinch_point(hand):
    a, b = hand.landmarks[THUMB_TIP], hand.landmarks[INDEX_TIP]
    return (a[0] + b[0]) / 2, (a[1] + b[1]) / 2


@dataclass
class StretchDetector:
    """Two-hand pinch-and-pull resize."""
    dominant_pinch: PinchDetector = field(default_factory=PinchDetector)
    other_pinch: PinchDetector = field(default_factory=PinchDetector)
    active: bool = False
    start_span: float = 0.0
    last_scale: float = 1.0

    def update(self, dominant, other, now):
        """Feed both hands (tracker states or None). Returns (commands, events)."""
        dominant_down = self._pinched(self.dominant_pinch, dominant)
        other_down = self._pinched(self.other_pinch, other)
        both = dominant_down and other_down
        if not self.active:
            if both:
                span = math.dist(_pinch_point(dominant), _pinch_point(other))
                if span >= STRETCH_MIN_SPAN:
                    self.active, self.start_span, self.last_scale = True, span, 1.0
                    return [{'op': 'resize_start'}], [{'type': 'window', 'action': 'resize_start'}]
            return [], []
        if not both:
            self.active = False
            return [{'op': 'resize_end'}], [{'type': 'window', 'action': 'resize_end'}]
        span = math.dist(_pinch_point(dominant), _pinch_point(other))
        scale = min(STRETCH_LIMITS[1], max(STRETCH_LIMITS[0], span / self.start_span))
        if abs(scale - self.last_scale) >= STRETCH_MIN_CHANGE:
            self.last_scale = scale
            return [{'op': 'resize', 'scale': round(scale, 4)}], []
        return [], []

    @staticmethod
    def _pinched(detector, hand):
        usable = (hand is not None and getattr(hand, 'near', False)
                  and len(getattr(hand, 'landmarks', None) or []) == 21)
        if not usable:
            detector.cancel()
            return False
        detector.update(hand.pinch, getattr(hand, 'pinch_2d', None))
        return detector.pressed

    def reset(self):
        """Gesture mode ended (or a hand was lost): end any resize."""
        self.dominant_pinch.cancel()
        self.other_pinch.cancel()
        if self.active:
            self.active = False
            return [{'op': 'resize_end'}]
        return []
