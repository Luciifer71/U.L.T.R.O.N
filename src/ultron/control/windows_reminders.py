"""Pop-ups on this PC through Windows Task Scheduler, so they appear when ULTRON is closed.

Each reminder is a row in the local database and one scheduled task that only knows the
row's id. Events and reminders also go to Google Calendar; timers stay on this PC.
"""
from datetime import date, datetime, time, timedelta
import logging
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import uuid
from xml.sax.saxutils import escape

from ultron.control import schedule
from ultron.control.google_calendar import ALL_DAY_ALERT, CalendarError, GoogleCalendar, ScheduleDesk, _event, _status
from ultron.core import memory_db
from ultron.paths import project_root

EVENT_LEAD = 10  # minutes before an event
TIMER = 'timer-'
LATE = timedelta(minutes=5)
_XML_DAYS = {day[:2].upper(): day.title() for day in schedule.DAYS}


def available():
    return sys.platform == 'win32'


# ------------------------------------------------------------- scheduled tasks

def _schtasks(*args):
    result = subprocess.run(['schtasks', *args], capture_output=True, timeout=20,
                            creationflags=0x08000000 if available() else 0)  # no console window
    if result.returncode:
        raise OSError(f'schtasks {args[0]} failed with code {result.returncode}')


def _task_name(reminder_id):
    return rf'\Ultron\{reminder_id}'


def task_xml(row):
    """The scheduled task for a reminder. A missed one runs once the PC is on again."""
    start = _start(row)
    alert = _alert(start, row['lead'])
    boundary = f'<StartBoundary>{alert.isoformat(timespec="seconds")}</StartBoundary><Enabled>true</Enabled>'
    if not row['repeat']:
        trigger = f'<TimeTrigger>{boundary}</TimeTrigger>'
    elif row['repeat'] == 'DAILY':
        trigger = f'<CalendarTrigger>{boundary}<ScheduleByDay><DaysInterval>1</DaysInterval></ScheduleByDay></CalendarTrigger>'
    else:
        earlier = (alert.date() - start.date()).days  # an alert before midnight is on the day before
        codes = list(_XML_DAYS)
        days = ''.join(f'<{_XML_DAYS[codes[(codes.index(day) + earlier) % 7]]} />' for day in row['repeat'].split(','))
        trigger = (f'<CalendarTrigger>{boundary}<ScheduleByWeek><WeeksInterval>1</WeeksInterval>'
                   f'<DaysOfWeek>{days}</DaysOfWeek></ScheduleByWeek></CalendarTrigger>')
    python = Path(sys.executable).with_name('pythonw.exe')  # no console window
    root = project_root()
    arguments = f'"{root / "run_ultron.py"}" remind {row["id"]}'
    return f'''<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>Ultron reminder</Description></RegistrationInfo>
  <Triggers>{trigger}</Triggers>
  <Principals><Principal id="Author"><LogonType>InteractiveToken</LogonType><RunLevel>LeastPrivilege</RunLevel></Principal></Principals>
  <Settings>
    <MultipleInstancesPolicy>Parallel</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>true</StartWhenAvailable>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
  </Settings>
  <Actions Context="Author"><Exec>
    <Command>{escape(str(python if python.exists() else sys.executable))}</Command>
    <Arguments>{escape(arguments)}</Arguments>
    <WorkingDirectory>{escape(str(root))}</WorkingDirectory>
  </Exec></Actions>
</Task>'''


def save(row):
    """Store a reminder and schedule its pop-up, replacing an earlier one with the same id."""
    memory_db.save_reminder(row)
    handle, path = tempfile.mkstemp(suffix='.xml')
    try:
        with os.fdopen(handle, 'w', encoding='utf-16') as file:
            file.write(task_xml(row))
        _schtasks('/Create', '/TN', _task_name(row['id']), '/XML', path, '/F')
    except BaseException:
        memory_db.delete_reminder(row['id'])
        raise
    finally:
        os.unlink(path)


def remove(reminder_id):
    if memory_db.get_reminder(reminder_id):
        memory_db.delete_reminder(reminder_id)  # without its row, a leftover task shows nothing
        try:
            _schtasks('/Delete', '/TN', _task_name(reminder_id), '/F')
        except (OSError, subprocess.SubprocessError) as error:
            logging.getLogger(__name__).warning('[REMINDER TASK]: %s', error)


# ------------------------------------------------------------- times

def _start(row):
    return datetime.fromisoformat(row['start']) if 'T' in row['start'] else date.fromisoformat(row['start'])


def _alert(start, lead):
    moment = start if isinstance(start, datetime) else datetime.combine(start, time.min)
    return moment - timedelta(minutes=lead)


def _lead(entry, now):
    """Minutes before the start; none if that moment has already passed."""
    lead = 0 if entry.reminder else EVENT_LEAD if isinstance(entry.start, datetime) else ALL_DAY_ALERT
    return lead if entry.repeat or _alert(entry.start, lead) > now else 0


def due_start(row, now):
    """The start that this alert is for: for a repeating one, the latest whose alert time has come."""
    start = _start(row)
    if not row['repeat']:
        return start
    days = row['repeat'].split(',')
    for back in range(-1, 8):
        candidate = datetime.combine(now.date() - timedelta(days=back), start.time())
        if (candidate >= start and _alert(candidate, row['lead']) <= now
                and (row['repeat'] == 'DAILY' or schedule.DAYS[candidate.weekday()][:2].upper() in days)):
            return candidate
    return start


# ------------------------------------------------------------- when a task runs

def check(row, now, calendar=GoogleCalendar):
    """The text to show for a due reminder, or None if it was cancelled or moved in Google."""
    start, title = due_start(row, now), row['title']
    if not row['id'].startswith(TIMER):
        try:
            with calendar() as google:
                event = _in_google(google, row, start)
        except Exception as error:  # offline, or Google not reachable: better to remind than to stay silent
            logging.getLogger(__name__).warning('[REMINDER CHECK]: %s', type(error).__name__)
        else:
            if event is None:
                if not row['repeat']:
                    memory_db.delete_reminder(row['id'])
                return None
            title = event['title']
            if not row['repeat'] and event['start'] != start:
                start = event['start']
                moved = {**row, 'title': title, 'start': start.isoformat()}
                if _alert(start, row['lead']) > now:
                    save(moved)
                    return None
    if row['id'].startswith(TIMER):
        return f'Time is up: {title}' if now - start < LATE else f'Time was up at {schedule.say_time(start)}: {title}'
    when = schedule.say_day(start.date() if isinstance(start, datetime) else start, now.date())
    when += f', {schedule.say_time(start)}' if isinstance(start, datetime) else ', all day'
    late = isinstance(start, datetime) and now - start >= LATE
    return f"{'You missed: ' if late else ''}{title}\n{when}"


def _in_google(google, row, start):
    """The event as Google has it now, or None if it was deleted."""
    if row['repeat']:
        found = google.upcoming(start, start + timedelta(minutes=1), own_only=True)
        return next((event for event in found if event['id'] == row['id'] and event['start'] == start), None)
    return google.current(row['id'])


# ------------------------------------------------------------- requests

class PcCalendar(GoogleCalendar):
    """Google Calendar, with a pop-up on this PC for everything added."""

    def add(self, entry):
        event_id = super().add(entry)
        if available():
            now = datetime.now()
            row = {'id': event_id, 'title': entry.title, 'start': entry.start.isoformat(), 'lead': _lead(entry, now), 'repeat': entry.repeat}
            try:
                save(row)
            except Exception as error:
                logging.getLogger(__name__).warning('[REMINDER TASK]: %s', error)
                raise CalendarError(f'Added to Google Calendar: {schedule.say(entry, now)}. '
                                    'But I could not set the pop-up on this computer.') from None
        return event_id

    def delete(self, event_id):
        super().delete(event_id)
        remove(event_id)

    def current(self, event_id):
        """One event as it is now, or None if it was deleted."""
        calendar = self._calendar()
        if not calendar:
            return None
        try:
            item = self.service.events().get(calendarId=calendar, eventId=event_id).execute(num_retries=0)
        except Exception as error:
            if _status(error) in (404, 410):
                return None
            raise
        return None if item.get('status') == 'cancelled' else _event(item)


class ReminderDesk(ScheduleDesk):
    """The schedule desk, plus timers, which need neither Google nor the model."""

    def __init__(self, calendar=PcCalendar):
        super().__init__(calendar)

    def reply(self, request, now):
        try:
            if isinstance(request, schedule.Timer):
                return self._set_timer(request, now)
            if isinstance(request, schedule.Cancel):
                if request.title.lower().endswith('timer'):
                    return self._cancel_timer(request.title, now)
                if not request.title and not request.number and self.last and self.last[0].startswith(TIMER):
                    timer_id, words = self.last
                    self.last = None
                    remove(timer_id)
                    return f'Cancelled: {words}.', True
        except Exception as error:
            logging.getLogger(__name__).warning('[TIMER]: %s: %s', type(error).__name__, error)
            return 'Windows did not accept that timer change. Please try again.', False
        return super().reply(request, now)

    def _set_timer(self, timer, now):
        if not available():
            return 'Timers need Windows Task Scheduler, so I did not set it.', False
        row = {'id': TIMER + uuid.uuid4().hex, 'title': timer.title,
               'start': (now + timedelta(seconds=timer.seconds)).isoformat(timespec='seconds'), 'lead': 0, 'repeat': ''}
        with self.lock:
            save(row)
            self.last, self.added_at = (row['id'], timer.title), now
        return f"{timer.title[0].upper()}{timer.title[1:]} set. It ends at {schedule.say_time(_start(row))}.", True

    def _cancel_timer(self, title, now):
        words = set(title.lower().split()) - {'my', 'the', 'a', 'timer'}
        found = [row for row in memory_db.get_reminders() if row['id'].startswith(TIMER) and _start(row) > now
                 and words <= set(row['title'].lower().split())]
        if not found:
            return "I can't find a running timer like that.", False
        if len({row['title'] for row in found}) > 1:
            return 'Which one? ' + '; '.join(row['title'] for row in found) + '. Say cancel and its name.', True
        remove(found[0]['id'])  # the one that ends first
        return f"Cancelled: {found[0]['title']}.", True
