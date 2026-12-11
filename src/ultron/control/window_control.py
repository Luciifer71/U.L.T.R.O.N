"""Window control for gestures (stage G3), in the action daemon.

The vision service decides what the hands mean (``ultron.gestures.windows``);
this module is the only place that moves or resizes real windows. Nothing
happens unless gesture mode is on (as announced on ``ultron.vision.state``),
every command is validated, desktop and taskbar windows are never touched, and
each throw and resize is written to the audit log.

* **Throw** acts only on a window whose *title bar* was grabbed by the air
  mouse just before (so flicking a dragged file never throws its folder
  window). The target monitor comes from Windows' real monitor layout: the
  monitor whose centre lies most directly in the flick's direction, so any
  arrangement works (side by side in either order, stacked, offset, any
  number of screens). The window keeps its relative position and size on the
  new monitor, and a maximised window stays maximised.
* **Resize** scales the window in front around its centre, kept inside its
  monitor and never smaller than ``MIN_SIZE``.

The geometry is pure and unit tested; ``WindowsDesktop`` is the thin Win32
layer (per-monitor DPI aware, so a 4K screen with scaling is handled exactly).
"""
from __future__ import annotations

from dataclasses import dataclass
import math
import sys
import time

from .audit import AuditLogger
from .models import AuditRecord

WINDOW_SUBJECT = 'ultron.window'
OPS = frozenset({'throw', 'resize_start', 'resize', 'resize_end'})
MIN_SIZE = (320, 200)
THROW_AFTER_RELEASE_SEC = 0.8  # a throw must follow the title-bar drag it belongs to
MAX_ANGLE_COS = 0.5  # a monitor more than 60 degrees off the flick direction is not "that way"
PROTECTED_CLASSES = frozenset({'Progman', 'WorkerW', 'Shell_TrayWnd', 'Shell_SecondaryTrayWnd'})


@dataclass(frozen=True)
class Rect:
    left: int
    top: int
    right: int
    bottom: int

    @property
    def width(self):
        return self.right - self.left

    @property
    def height(self):
        return self.bottom - self.top

    @property
    def centre(self):
        return ((self.left + self.right) / 2, (self.top + self.bottom) / 2)

    def contains(self, x, y):
        return self.left <= x < self.right and self.top <= y < self.bottom


@dataclass(frozen=True)
class Monitor:
    bounds: Rect  # whole screen
    work: Rect  # without the taskbar


def monitor_of(monitors, rect):
    """The monitor that holds most of a window (by its centre, else the nearest)."""
    cx, cy = rect.centre
    for monitor in monitors:
        if monitor.bounds.contains(cx, cy):
            return monitor
    return min(monitors, key=lambda m: math.dist(m.bounds.centre, (cx, cy)))


def pick_monitor(monitors, current, dx, dy):
    """The monitor in direction (dx, dy) from ``current`` (y grows downward), or None.

    Prefers monitors straight in that direction, then the nearest: score is
    distance divided by how well the direction lines up.
    """
    norm = math.hypot(dx, dy)
    if norm == 0:
        return None
    ux, uy = dx / norm, dy / norm
    ox, oy = current.bounds.centre
    best, best_score = None, math.inf
    for monitor in monitors:
        if monitor == current:
            continue
        mx, my = monitor.bounds.centre
        vx, vy = mx - ox, my - oy
        distance = math.hypot(vx, vy)
        if distance == 0:
            continue
        alignment = (vx * ux + vy * uy) / distance
        if alignment < MAX_ANGLE_COS:
            continue
        score = distance / alignment
        if score < best_score:
            best, best_score = monitor, score
    return best


def place_on(rect, source, target):
    """Same relative position and size on the target monitor's work area, kept inside it."""
    s, t = source.work, target.work
    fx = (rect.left - s.left) / max(1, s.width)
    fy = (rect.top - s.top) / max(1, s.height)
    width = min(t.width, max(MIN_SIZE[0], round(rect.width * t.width / max(1, s.width))))
    height = min(t.height, max(MIN_SIZE[1], round(rect.height * t.height / max(1, s.height))))
    left = min(max(t.left, round(t.left + fx * t.width)), t.right - width)
    top = min(max(t.top, round(t.top + fy * t.height)), t.bottom - height)
    return Rect(left, top, left + width, top + height)


def scale_rect(rect, scale, work):
    """``rect`` scaled around its centre, at least ``MIN_SIZE`` and inside ``work``."""
    cx, cy = rect.centre
    width = min(work.width, max(MIN_SIZE[0], round(rect.width * scale)))
    height = min(work.height, max(MIN_SIZE[1], round(rect.height * scale)))
    left = min(max(work.left, round(cx - width / 2)), work.right - width)
    top = min(max(work.top, round(cy - height / 2)), work.bottom - height)
    return Rect(left, top, left + width, top + height)


def parse_command(payload):
    """A validated command dict, or None for anything malformed."""
    if not isinstance(payload, dict) or payload.get('op') not in OPS:
        return None
    op = payload['op']
    if op == 'throw':
        dx, dy = payload.get('dx'), payload.get('dy')
        if not all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in (dx, dy)):
            return None
        if math.hypot(dx, dy) < 0.5:
            return None
        return {'op': 'throw', 'dx': float(dx), 'dy': float(dy)}
    if op == 'resize':
        scale = payload.get('scale')
        if not isinstance(scale, (int, float)) or isinstance(scale, bool) or not math.isfinite(scale):
            return None
        return {'op': 'resize', 'scale': min(2.5, max(0.4, float(scale)))}
    return {'op': op}


class WindowsDesktop:
    """Thin Win32 layer: monitors, the window under the cursor, move and resize."""

    HTCAPTION = 2
    SW_RESTORE, SW_MAXIMIZE = 9, 3
    SWP_NOZORDER, SWP_NOACTIVATE = 0x0004, 0x0010
    GA_ROOT = 2
    WM_NCHITTEST = 0x0084
    SMTO_ABORTIFHUNG = 0x0002

    def __init__(self):
        import ctypes
        from ctypes import wintypes
        self._c, self._w = ctypes, wintypes
        self._user32 = user32 = ctypes.windll.user32
        # Exact types, so 64-bit window handles are never truncated.
        user32.WindowFromPoint.argtypes = [wintypes.POINT]
        user32.WindowFromPoint.restype = wintypes.HWND
        user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
        user32.GetAncestor.restype = wintypes.HWND
        user32.GetForegroundWindow.restype = wintypes.HWND
        user32.SendMessageTimeoutW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM,
                                               wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_size_t)]
        user32.SendMessageTimeoutW.restype = ctypes.c_size_t
        user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                        ctypes.c_int, ctypes.c_int, wintypes.UINT]
        user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        user32.IsZoomed.argtypes = [wintypes.HWND]
        user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.c_void_p]
        user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
        try:  # exact pixel coordinates on scaled (e.g. 4K at 150%) monitors
            self._user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))  # PER_MONITOR_AWARE_V2
        except Exception:
            pass

    def _rect(self, raw):
        return Rect(raw.left, raw.top, raw.right, raw.bottom)

    def monitors(self):
        c, w = self._c, self._w

        class MONITORINFO(c.Structure):
            _fields_ = [('cbSize', w.DWORD), ('rcMonitor', w.RECT), ('rcWork', w.RECT), ('dwFlags', w.DWORD)]
        found = []
        callback_type = c.WINFUNCTYPE(w.BOOL, w.HMONITOR, w.HDC, c.POINTER(w.RECT), w.LPARAM)

        def callback(handle, _dc, _rect, _data):
            info = MONITORINFO()
            info.cbSize = c.sizeof(MONITORINFO)
            if self._user32.GetMonitorInfoW(handle, c.byref(info)):
                found.append(Monitor(self._rect(info.rcMonitor), self._rect(info.rcWork)))
            return True
        self._user32.EnumDisplayMonitors(None, None, callback_type(callback), 0)
        return found

    def window_title_bar_under_cursor(self):
        """The top-level window whose title bar is under the cursor, or None."""
        c, w = self._c, self._w
        point = w.POINT()
        self._user32.GetCursorPos(c.byref(point))
        hwnd = self._user32.WindowFromPoint(point)
        if not hwnd:
            return None
        lparam = (point.y & 0xFFFF) << 16 | (point.x & 0xFFFF)  # MAKELPARAM, works for negative coords
        hit = c.c_size_t(0)
        # Time out instead of hanging the daemon if that window is not responding.
        if not self._user32.SendMessageTimeoutW(hwnd, self.WM_NCHITTEST, 0, lparam,
                                                self.SMTO_ABORTIFHUNG, 100, c.byref(hit)):
            return None
        hit = hit.value
        root = self._user32.GetAncestor(hwnd, self.GA_ROOT)
        return root if hit == self.HTCAPTION and root else None

    def foreground(self):
        return self._user32.GetForegroundWindow() or None

    def class_name(self, hwnd):
        buffer = self._c.create_unicode_buffer(256)
        self._user32.GetClassNameW(hwnd, buffer, 256)
        return buffer.value

    def rect(self, hwnd):
        raw = self._w.RECT()
        if not self._user32.GetWindowRect(hwnd, self._c.byref(raw)):
            return None
        return self._rect(raw)

    def is_maximised(self, hwnd):
        return bool(self._user32.IsZoomed(hwnd))

    def restore(self, hwnd):
        self._user32.ShowWindow(hwnd, self.SW_RESTORE)

    def maximise(self, hwnd):
        self._user32.ShowWindow(hwnd, self.SW_MAXIMIZE)

    def set_rect(self, hwnd, rect):
        self._user32.SetWindowPos(hwnd, None, rect.left, rect.top, rect.width, rect.height,
                                  self.SWP_NOZORDER | self.SWP_NOACTIVATE)


class WindowController:
    """Applies validated window commands while gesture mode is on."""

    def __init__(self, desktop=None, *, audit=None, clock=time.monotonic):
        self.desktop = desktop
        self.audit = audit or AuditLogger()
        self.clock = clock
        self.gesture_mode = False
        self.grabbed = None  # window whose title bar the air mouse pressed on
        self.released_at = None
        self.resizing = None  # (hwnd, original rect, monitor work area)

    @classmethod
    def for_this_platform(cls, **kwargs):
        return cls(WindowsDesktop() if sys.platform == 'win32' else None, **kwargs)

    def vision_state(self, payload):
        if isinstance(payload, dict) and isinstance(payload.get('gesture'), bool):
            self.gesture_mode = payload['gesture']
            if not self.gesture_mode:
                self.grabbed, self.resizing = None, None

    def pointer(self, op):
        """Told by the daemon after the air mouse pressed or released the button."""
        if self.desktop is None or not self.gesture_mode:
            return
        if op == 'down':
            self.grabbed, self.released_at = self._safe(self.desktop.window_title_bar_under_cursor()), None
        elif op == 'up' and self.grabbed is not None:
            self.released_at = self.clock()

    def _safe(self, hwnd):
        if not hwnd:
            return None
        try:
            return None if self.desktop.class_name(hwnd) in PROTECTED_CLASSES else hwnd
        except Exception:
            return None

    def handle(self, payload):
        """Apply one command. Returns True if a window was changed."""
        command = parse_command(payload)
        if command is None or not self.gesture_mode or self.desktop is None:
            return False
        op = command['op']
        if op == 'throw':
            return self._throw(command['dx'], command['dy'])
        if op == 'resize_start':
            return self._resize_start()
        if op == 'resize':
            return self._resize(command['scale'])
        return self._resize_end()

    def _throw(self, dx, dy):
        hwnd, released = self.grabbed, self.released_at
        self.grabbed = self.released_at = None
        # released is None when the release has not been processed yet (it arrives
        # on another subject); otherwise the throw must follow it closely.
        if hwnd is None or (released is not None and self.clock() - released > THROW_AFTER_RELEASE_SEC):
            return False
        monitors = self.desktop.monitors()
        rect = self.desktop.rect(hwnd)
        if rect is None or len(monitors) < 2:
            return False
        source = monitor_of(monitors, rect)
        target = pick_monitor(monitors, source, dx, dy)
        if target is None:
            self._record('throw', False, error='no monitor in that direction')
            return False
        maximised = self.desktop.is_maximised(hwnd)
        if maximised:
            self.desktop.restore(hwnd)
            rect = self.desktop.rect(hwnd) or rect
        self.desktop.set_rect(hwnd, place_on(rect, source, target))
        if maximised:
            self.desktop.maximise(hwnd)
        self._record('throw', True, metadata={'from': list(source.bounds.centre), 'to': list(target.bounds.centre)})
        return True

    def _resize_start(self):
        hwnd = self._safe(self.desktop.foreground())
        if hwnd is None:
            return False
        if self.desktop.is_maximised(hwnd):
            self.desktop.restore(hwnd)
        rect = self.desktop.rect(hwnd)
        if rect is None:
            return False
        self.resizing = (hwnd, rect, monitor_of(self.desktop.monitors(), rect).work)
        return True

    def _resize(self, scale):
        if self.resizing is None:
            return False
        hwnd, original, work = self.resizing
        self.desktop.set_rect(hwnd, scale_rect(original, scale, work))
        return True

    def _resize_end(self):
        if self.resizing is None:
            return False
        self.resizing = None
        self._record('resize', True)
        return True

    def _record(self, operation, success, error=None, metadata=None):
        try:
            self.audit.record(AuditRecord(
                task_id='gesture', capability='window.' + ('throw' if operation == 'throw' else 'resize'),
                operation=operation, target=None, success=success, timestamp_ms=AuditLogger.now_ms(),
                error=error, metadata={'source': 'gesture', **(metadata or {})}))
        except OSError:
            pass  # auditing must never break window control
