"""Show one due reminder. Windows Task Scheduler runs this; ULTRON does not need to be open."""
from datetime import datetime
import sys

TITLE = 'ULTRON reminder'


def show(text):
    """A window with the Windows alert sound, on top of the others until OK is pressed."""
    import ctypes
    information, topmost, foreground = 0x40, 0x40000, 0x10000
    ctypes.windll.user32.MessageBoxW(None, text, TITLE, information | topmost | foreground)


def main():
    from ultron.control import windows_reminders
    from ultron.core import memory_db
    if len(sys.argv) != 2:
        print('Usage: python run_ultron.py remind <reminder id>')
        return 2
    row = memory_db.get_reminder(sys.argv[1])
    if row is None:
        return 0  # cancelled
    text = windows_reminders.check(row, datetime.now(), windows_reminders.PcCalendar)
    if text:
        if not row['repeat']:
            windows_reminders.remove(row['id'])
        show(text)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
