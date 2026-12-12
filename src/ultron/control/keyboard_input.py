"""Shortcut execution in the action daemon (gesture stage G4).

The vision service decides *what* the hands mean; this module is the only place
that presses keys for gestures or locks the PC. Every command is validated and
nothing happens unless gesture mode is on (as last announced on
``ultron.vision.state``), so a stray bus message can never press keys when the
user is not using gestures. Every action is written to the audit log.
"""
from __future__ import annotations

import sys
import time

from .audit import AuditLogger
from .models import AuditRecord
from .policy import CapabilityPolicy

SHORTCUT_SUBJECT = 'ultron.shortcut'
MEDIA_KEYS = ('play_pause', 'next', 'previous')
MAX_VOLUME_STEPS = 10  # per message (each step is 2%)
MAX_COMMANDS_PER_SEC = 20  # gestures produce a few a second at most
# Audit capability per command (the gesture-config action names).
CAPABILITY = {'volume': 'volume.adjust', 'copy': 'clipboard.copy_paste',
              'paste': 'clipboard.copy_paste', 'screenshot': 'screen.screenshot', 'lock': 'system.lock'}


def parse_command(payload):
    """A validated command dict, or None for anything malformed."""
    if not isinstance(payload, dict):
        return None
    op = payload.get('op')
    if op == 'media':
        key = payload.get('key')
        return {'op': 'media', 'key': key} if key in MEDIA_KEYS else None
    if op == 'volume':
        steps = payload.get('steps')
        if not isinstance(steps, int) or isinstance(steps, bool) or steps == 0 or abs(steps) > MAX_VOLUME_STEPS:
            return None
        return {'op': 'volume', 'steps': steps}
    if op in ('copy', 'paste', 'screenshot', 'lock'):
        return {'op': op}
    return None


class WindowsKeyboard:
    """SendInput keyboard (media, volume, Ctrl+C/V, Win+PrtScn) and LockWorkStation."""

    INPUT_KEYBOARD = 1
    EXTENDEDKEY, KEYUP = 0x0001, 0x0002
    VK = {'play_pause': 0xB3, 'next': 0xB0, 'previous': 0xB1, 'volume_up': 0xAF, 'volume_down': 0xAE,
          'ctrl': 0x11, 'c': 0x43, 'v': 0x56, 'win': 0x5B, 'print_screen': 0x2C}
    MEDIA = frozenset({0xB3, 0xB0, 0xB1, 0xAF, 0xAE})

    def __init__(self, send=None, lock=None):
        import ctypes

        # Fixed-width types matching Windows; the union is padded to the size of
        # MOUSEINPUT so INPUT is 40 bytes on 64-bit Windows, or SendInput ignores it.
        class KEYBDINPUT(ctypes.Structure):
            _fields_ = [('wVk', ctypes.c_uint16), ('wScan', ctypes.c_uint16), ('dwFlags', ctypes.c_uint32),
                        ('time', ctypes.c_uint32), ('dwExtraInfo', ctypes.c_size_t)]

        class INPUT(ctypes.Structure):
            class _U(ctypes.Union):
                _fields_ = [('ki', KEYBDINPUT), ('_pad', ctypes.c_byte * 32)]
            _anonymous_ = ('u',)
            _fields_ = [('type', ctypes.c_uint32), ('u', _U)]

        self._ctypes, self._KEYBDINPUT, self._INPUT = ctypes, KEYBDINPUT, INPUT
        user32 = ctypes.windll.user32 if send is None or lock is None else None
        self._send = send or user32.SendInput
        self._lock = lock or user32.LockWorkStation

    def press(self, *names, times=1):
        """Press the keys together (in order) and release them in reverse, ``times`` times."""
        codes = [self.VK[name] for name in names]
        events = []
        for _ in range(times):
            for code in codes:
                events.append(self._event(code, 0))
            for code in reversed(codes):
                events.append(self._event(code, self.KEYUP))
        array = (self._INPUT * len(events))(*events)
        self._send(len(events), array, self._ctypes.sizeof(self._INPUT))

    def _event(self, code, flags):
        if code in self.MEDIA:
            flags |= self.EXTENDEDKEY
        return self._INPUT(type=self.INPUT_KEYBOARD, ki=self._KEYBDINPUT(code, 0, flags, 0, 0))

    def lock(self):
        self._lock()


class ShortcutController:
    """Applies validated shortcut commands while gesture mode is on."""

    def __init__(self, keyboard=None, *, audit=None, policy=None, clock=time.monotonic):
        self.keyboard = keyboard
        self.audit = audit or AuditLogger()
        self.policy = policy or CapabilityPolicy()
        self.clock = clock
        self.gesture_mode = False
        self._window_start = 0.0
        self._window_count = 0

    @classmethod
    def for_this_platform(cls, **kwargs):
        return cls(WindowsKeyboard() if sys.platform == 'win32' else None, **kwargs)

    def vision_state(self, payload):
        if isinstance(payload, dict) and isinstance(payload.get('gesture'), bool):
            self.gesture_mode = payload['gesture']

    def _rate_ok(self):
        now = self.clock()
        if now - self._window_start >= 1.0:
            self._window_start, self._window_count = now, 0
        self._window_count += 1
        return self._window_count <= MAX_COMMANDS_PER_SEC

    def handle(self, payload):
        """Apply one command. Returns True if it reached the keyboard."""
        command = parse_command(payload)
        if command is None or not self.gesture_mode or self.keyboard is None or not self._rate_ok():
            return False
        op = command['op']
        capability = 'media.' + command['key'] if op == 'media' else CAPABILITY[op]
        if not self.policy.decide(capability).allowed:
            return False
        try:
            if op == 'media':
                self.keyboard.press(command['key'])
            elif op == 'volume':
                steps = command['steps']
                self.keyboard.press('volume_up' if steps > 0 else 'volume_down', times=abs(steps))
            elif op == 'copy':
                self.keyboard.press('ctrl', 'c')
            elif op == 'paste':
                self.keyboard.press('ctrl', 'v')
            elif op == 'screenshot':
                self.keyboard.press('win', 'print_screen')  # Windows saves it to Pictures\\Screenshots
            else:
                self.keyboard.lock()
        except Exception as error:
            self._record(capability, op, False, str(error)[:200], command)
            raise
        self._record(capability, op, True, None, command)
        return True

    def _record(self, capability, op, success, error, command):
        metadata = {'source': 'gesture'}
        if 'key' in command:
            metadata['key'] = command['key']
        if 'steps' in command:
            metadata['steps'] = command['steps']
        try:
            self.audit.record(AuditRecord(
                task_id='gesture', capability=capability, operation=op, target=None, success=success,
                timestamp_ms=AuditLogger.now_ms(), error=error, metadata=metadata))
        except OSError:
            pass  # auditing must never break input
