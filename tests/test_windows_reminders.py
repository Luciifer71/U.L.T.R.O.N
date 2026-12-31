"""Pop-ups through Windows Task Scheduler: faked everywhere, and real tasks on Windows."""
from datetime import datetime, timedelta
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
from xml.etree import ElementTree

import pytest

from test_google_calendar import NOW, Google, HttpError
from ultron.cli import remind
from ultron.control import windows_reminders as pc
from ultron.control.schedule import Cancel, Question, Timer, understand
from ultron.core import memory_db

NS = '{http://schemas.microsoft.com/windows/2004/02/mit/task}'


@pytest.fixture(autouse=True)
def database(monkeypatch, tmp_path):
    monkeypatch.setattr(memory_db, 'DB_PATH', tmp_path / 'memory.db')
    memory_db.init_memory_db()


@pytest.fixture
def tasks(monkeypatch):
    """A stand-in for schtasks: name -> definition."""
    saved = {}

    def schtasks(verb, *args):
        name = args[1]
        if verb == '/Create':
            if saved.get('broken'):
                raise OSError('broken')
            with open(args[3], encoding='utf-16') as file:
                saved[name] = file.read()
        else:
            del saved[name]
    monkeypatch.setattr(pc, '_schtasks', schtasks)
    monkeypatch.setattr(pc, 'available', lambda: True)
    return saved


@pytest.fixture
def google():
    return Google()


@pytest.fixture
def ask(google, tasks, tmp_path, monkeypatch):
    class AnyDatetime(type):
        def __instancecheck__(cls, value): return isinstance(value, datetime)

    class Clock(datetime, metaclass=AnyDatetime):
        @classmethod
        def now(cls, tz=None): return NOW
    monkeypatch.setattr(pc, 'datetime', Clock)
    desk = pc.ReminderDesk(lambda: pc.PcCalendar(google, tmp_path))

    def ask(prompt, now=NOW):
        request = desk.understand(prompt, now)
        return request and desk.reply(request, now)[0]
    ask.calendar = desk.calendar
    return ask


def only(tasks):
    (name, xml), = tasks.items()
    row, = memory_db.get_reminders()
    assert name == '\\Ultron\\' + row['id'] and row['title'] not in xml
    return row, ElementTree.fromstring(xml.partition('?>')[2])


def due(row, now, ask):
    return pc.check(row, now, ask.calendar)


# ------------------------------------------------------------- phrases

@pytest.mark.parametrize('prompt,title,seconds', [
    ('Set a timer for 5 minutes', '5 minute timer', 300), ('Start a 10-minute timer.', '10 minute timer', 600),
    ('Hey Ultron, set a pasta timer for 8 minutes', 'pasta timer', 480),
    ('Set a timer for 12 minutes for the eggs', 'eggs timer', 720), ('timer for half an hour', 'half an hour timer', 1800),
    ('Set a timer for an hour and a half', 'an hour and a half timer', 5400),
    ('Set a timer for 1 hour and 30 minutes', '1 hour and 30 minute timer', 5400),
    ('Can you set a timer for five minutes please', 'five minute timer', 300),
    ('Set a timer for 5 minutes to check the oven', 'check the oven timer', 300),
    ('Set a 30 second timer', '30 second timer', 30),
])
def test_timer_phrases(prompt, title, seconds):
    assert understand(prompt, NOW) == Timer(title, seconds)


def test_timer_questions_and_other_requests():
    question = understand('Set a timer', NOW)
    assert question == Question('For how long?', 'Set a timer')
    assert understand('5 minutes', NOW, question.so_far).seconds == 300
    assert isinstance(understand('Set a timer for 2 seconds', NOW), Question)
    for prompt in ('Set a timer at 5 pm', 'Set two timers', 'Set a timer for twenty five minutes', 'Put a timer on for 10 minutes'):
        assert "didn't understand how long" in understand(prompt, NOW).text
    assert understand('Stop the timer', NOW) == Cancel('timer')
    assert understand('Cancel the pasta timer', NOW) == Cancel('pasta timer')
    for prompt in ('What is a timer?', 'Create a timer app', 'Write a timer in Python', 'How does an egg timer work?'):
        assert understand(prompt, NOW) is None


# ------------------------------------------------------------- scheduling

def test_an_event_gets_a_popup_ten_minutes_before(ask, tasks):
    ask('Schedule a dentist appointment on 5 January at 4 PM')
    row, task = only(tasks)
    assert task.find(f'.//{NS}TimeTrigger/{NS}StartBoundary').text == '2027-01-05T15:50:00'
    assert task.find(f'.//{NS}StartWhenAvailable').text == 'true'
    assert task.find(f'.//{NS}DisallowStartIfOnBatteries').text == 'false'
    assert task.find(f'.//{NS}Arguments').text.endswith('run_ultron.py" remind ' + row['id'])
    ask('Cancel that')
    assert tasks == {} and memory_db.get_reminders() == []


def test_an_event_that_starts_soon_pops_up_at_its_start(ask, tasks):
    ask('Schedule a call at 2:25 pm')
    assert only(tasks)[1].find(f'.//{NS}StartBoundary').text == '2026-12-30T14:25:00'


@pytest.mark.parametrize('prompt,boundary,days', [
    ('Remind me every Monday and Thursday at 8 to train', '2026-12-31T08:00:00', ['Monday', 'Thursday']),
    ('Schedule prayers every Friday at 12:05 am', '2026-12-31T23:55:00', ['Thursday']),
    ('Remind me every day at 9 pm to journal', '2026-12-30T21:00:00', None),
])
def test_repeats(ask, tasks, prompt, boundary, days):
    ask(prompt)
    _, task = only(tasks)
    assert task.find(f'.//{NS}CalendarTrigger/{NS}StartBoundary').text == boundary
    if days:
        assert [day.tag.removeprefix(NS) for day in task.find(f'.//{NS}DaysOfWeek')] == days
    else:
        assert task.find(f'.//{NS}DaysInterval').text == '1'


def test_windows_refusing_is_said(ask, tasks, google):
    tasks['broken'] = True
    assert ask('Remind me to call mum at 5') == ('Added to Google Calendar: call mum, Wednesday 30 December, 5 PM. '
                                                 'But I could not set the pop-up on this computer.')
    assert len(google.own) == 1 and memory_db.get_reminders() == []
    assert 'did not accept' in ask('Set a timer for 5 minutes')


def test_nothing_is_scheduled_when_google_refuses(ask, tasks, google):
    google.fail['insert'] = [HttpError(403)]
    assert ask('Remind me to call mum at 5').startswith('I did not add it')
    assert tasks == {}


def test_timers_never_touch_google(ask, tasks, google):
    assert ask('Set a timer for 5 minutes') == '5 minute timer set. It ends at 2:25 PM.'
    assert only(tasks)[1].find(f'.//{NS}StartBoundary').text == '2026-12-30T14:25:00'
    assert ask('Cancel that') == 'Cancelled: 5 minute timer.' and tasks == {}
    ask('Set a pasta timer for 8 minutes'); ask('Set an egg timer for 6 minutes')
    assert ask('Cancel my timer') == 'Which one? egg timer; pasta timer. Say cancel and its name.'
    assert ask('Cancel the egg timer') == 'Cancelled: egg timer.'
    assert ask('Cancel my timer') == 'Cancelled: pasta timer.'
    assert "can't find" in ask('Cancel my timer')
    assert google.calls == [] and tasks == {}


# ------------------------------------------------------------- when it is due

def test_due_late_and_offline(ask, google):
    ask('Remind me to call mum at 5')
    row, = memory_db.get_reminders()
    assert due(row, datetime(2026, 12, 30, 17), ask) == 'Call mum\nWednesday 30 December, 5 PM'
    assert due(row, datetime(2026, 12, 31, 9), ask) == 'You missed: Call mum\nWednesday 30 December, 5 PM'
    google.fail['get'] = [TimeoutError()]
    assert due(row, datetime(2026, 12, 30, 17), ask) == 'call mum\nWednesday 30 December, 5 PM'


def test_deleted_or_moved_on_the_phone(ask, tasks, google):
    ask('Remind me to call mum at 5')
    row, = memory_db.get_reminders()
    event, = google.own
    event['start']['dateTime'] = datetime(2026, 12, 30, 18).astimezone().isoformat()
    assert due(row, datetime(2026, 12, 30, 17), ask) is None
    row, task = only(tasks)
    assert task.find(f'.//{NS}StartBoundary').text == '2026-12-30T18:00:00'
    event['status'] = 'cancelled'
    assert due(row, datetime(2026, 12, 30, 18), ask) is None and memory_db.get_reminders() == []


def test_a_repeat_shows_the_right_day_and_skips_a_deleted_one(ask, google, monkeypatch):
    ask('Remind me every Monday and Thursday at 8 to train')
    row, = memory_db.get_reminders()
    on = []
    monkeypatch.setattr(pc.PcCalendar, 'upcoming', lambda self, start, end, own_only: [
        {'id': row['id'], 'title': 'Train', 'start': start}] if start in on else [])
    monday, thursday = datetime(2027, 1, 4, 8), datetime(2027, 1, 7, 8)
    on.append(monday)
    assert due(row, monday + timedelta(seconds=2), ask) == 'Train\nMonday 4 January, 8 AM'
    assert due(row, monday + timedelta(days=1), ask).startswith('You missed: Train\nMonday 4')
    assert due(row, thursday, ask) is None and memory_db.get_reminders() == [row]


def test_remind_shows_once_then_cleans_up(ask, tasks, monkeypatch):
    ask('Set a pasta timer for 8 minutes')
    row, = memory_db.get_reminders()
    shown = []
    monkeypatch.setattr(remind, 'show', shown.append)
    monkeypatch.setattr(remind, 'datetime', SimpleNamespace(now=lambda: NOW + timedelta(minutes=8)))
    monkeypatch.setattr(sys, 'argv', ['remind', row['id']])
    assert remind.main() == remind.main() == 0
    assert shown == ['Time is up: pasta timer'] and tasks == {}


# ------------------------------------------------------------- real Windows

windows = pytest.mark.skipif(sys.platform != 'win32', reason='needs Windows')


@windows
@pytest.mark.parametrize('repeat', ['', 'DAILY', 'MO,TH'])
def test_real_task_scheduler_accepts_the_task(repeat):
    row = {'id': f'test-{time.time_ns()}', 'title': 'Test', 'start': '2099-01-01T08:00:00', 'lead': 10, 'repeat': repeat}
    query = ['schtasks', '/Query', '/TN', pc._task_name(row['id']), '/XML']
    try:
        pc.save(row)
        saved = subprocess.run(query, capture_output=True, text=True)
        assert '2099-01-01T07:50:00' in saved.stdout and 'remind ' + row['id'] in saved.stdout
        assert '<StartWhenAvailable>true' in saved.stdout and 'pythonw.exe' in saved.stdout
    finally:
        pc.remove(row['id'])
    assert subprocess.run(query, capture_output=True).returncode != 0


@windows
def test_real_window_opens_and_closes():
    import ctypes
    user32 = ctypes.windll.user32
    box = threading.Thread(target=remind.show, args=('Test',), daemon=True)
    box.start()
    for _ in range(100):
        window = user32.FindWindowW(None, remind.TITLE)
        if window:
            break
        time.sleep(0.1)
    assert window
    user32.PostMessageW(window, 0x10, 0, 0)  # close
    box.join(5)
    assert not box.is_alive()
