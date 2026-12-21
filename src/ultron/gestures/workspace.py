"""Workspace focus (stage G5): reach into the holographic panels with your hands.

Pure logic, driven once per camera frame by the vision service. Holding the rock
sign (index and pinky up) with the right hand for a second turns focus on or off.
While focus is on, the vision service sends no air-mouse, window or shortcut
commands, so a pinch grabs a panel in the UI instead of clicking the desktop.
Focus also ends by itself after a while without a pinch, so the air mouse can
never stay switched off by accident.
"""
from dataclasses import dataclass

TOGGLE_HOLD_SEC = 1.0  # rock sign held this long toggles focus
IDLE_SEC = 15.0  # focus ends after this long without a pinch
ACTIVE_POSES = frozenset({'pinch', 'ok'})  # a pinch (or OK sign) counts as using the panels


def _pose(hand):
    return hand.pose if hand is not None and getattr(hand, 'engaged', False) else None


@dataclass
class WorkspaceFocus:
    active: bool = False
    rock_since: float = None
    toggled: bool = False  # this rock hold already toggled; release it first
    last_used: float = 0.0

    def update(self, dominant, other, now):
        """Feed one frame. Returns UI events (empty unless focus changed)."""
        if _pose(dominant) == 'rock':
            self.rock_since = now if self.rock_since is None else self.rock_since
            if not self.toggled and now - self.rock_since >= TOGGLE_HOLD_SEC:
                self.toggled = True
                return self._set(not self.active, now, 'rock')
        elif _pose(dominant) != 'unknown':  # one blurred frame does not restart the hold
            self.rock_since, self.toggled = None, False
        if not self.active:
            return []
        if _pose(dominant) in ACTIVE_POSES or _pose(other) in ACTIVE_POSES:
            self.last_used = now
        if now - self.last_used >= IDLE_SEC:
            return self._set(False, now, 'idle')
        return []

    def _set(self, active, now, reason):
        self.active, self.last_used = active, now
        return [{'type': 'workspace', 'action': 'focus_on' if active else 'focus_off', 'reason': reason}]

    def reset(self):
        """Gesture mode ended: focus is off."""
        self.active, self.rock_since, self.toggled = False, None, False
