"""Adding, listing and cancelling events in ULTRON's own Google calendar, against a fake Google."""
from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace

import pytest

from ultron.control import google_calendar
from ultron.control.google_calendar import GoogleCalendar, ScheduleDesk
from ultron.control.google_updates import WRITE_SCOPE

NOW = datetime(2026, 12, 30, 14, 20)


class HttpError(Exception):
    def __init__(self, status):
        self.resp = SimpleNamespace(status=status)
        super().__init__('SECRET')


class Google:
    """Only the calls ULTRON makes; ``fail`` maps a call name to errors to raise in turn."""

    def __init__(self):
        self.calendars_, self.fail, self.calls, self.closed = {'primary': {}}, {}, [], 0
        self.zone = None  # another UTC offset for the times sent back

    def _run(self, name, work):
        def execute(num_retries=0):
            self.calls.append(name)
            error = self.fail.get(name, []).pop(0) if self.fail.get(name) else None
            if error and not getattr(error, 'after', False):
                raise error
            result = work()
            if error:  # Google did it, but the answer was lost.
                raise error
            return result
        return SimpleNamespace(execute=execute)

    def _of(self, calendar):
        if calendar not in self.calendars_:
            raise HttpError(404)
        return self.calendars_[calendar]

    def close(self): self.closed += 1
    def events(self): return SimpleNamespace(insert=self._insert, get=self._get, list=self._list, delete=self._delete)
    def calendars(self): return SimpleNamespace(insert=self._make)

    def _make(self, body):
        def work():
            assert body == {'summary': 'ULTRON', 'timeZone': 'Asia/Kolkata'}
            name = f'made-{len(self.calendars_)}'
            self.calendars_[name] = {}
            return {'id': name}
        return self._run('make', work)

    def _insert(self, calendarId, body):
        def work():
            assert calendarId != 'primary'  # never the user's own calendar
            events = self._of(calendarId)
            if body['id'] in events:
                raise HttpError(409)
            saved = json.loads(json.dumps(body))
            if self.zone and 'dateTime' in saved['start']:
                saved['start']['dateTime'] = datetime.fromisoformat(saved['start']['dateTime']).astimezone(self.zone).isoformat()
            events[body['id']] = saved
            return saved
        return self._run('insert', work)

    def _get(self, calendarId, eventId): return self._run('get', lambda: self._of(calendarId)[eventId])

    def _delete(self, calendarId, eventId):
        def work():
            assert calendarId != 'primary'
            if self._of(calendarId).pop(eventId, None) is None:
                raise HttpError(410)
        return self._run('delete', work)

    def _list(self, calendarId, maxResults, timeMin=None, timeMax=None, singleEvents=False, orderBy=None):
        def work():
            items = []
            for event in self._of(calendarId).values():
                if timeMin and 'dateTime' in event['start']:
                    if not timeMin <= event['start']['dateTime'] < timeMax:
                        continue
                items.append(event)
                if event.get('recurrence'):  # two instances, as Google expands them
                    items[-1] = {**event, 'id': event['id'] + '_1', 'recurringEventId': event['id']}
                    items.append({**event, 'id': event['id'] + '_2', 'recurringEventId': event['id']})
            return {'timeZone': 'Asia/Kolkata', 'items': items}
        return self._run('list', work)

    @property
    def own(self):
        return [event for name, events in self.calendars_.items() if name != 'primary' for event in events.values()]


@pytest.fixture
def google():
    return Google()


@pytest.fixture
def ask(google, tmp_path):
    desk = ScheduleDesk(lambda: GoogleCalendar(google, tmp_path))

    def ask(prompt, now=NOW):
        request = desk.understand(prompt, now)
        return request and desk.reply(request, now)[0]
    ask.desk = desk
    return ask


def test_an_event_is_saved_with_every_detail(ask, google):
    assert ask('Schedule a dentist appointment on 5 January at 4 PM for 30 minutes at City Clinic') == (
        'Added: dentist appointment, Tuesday 5 January 2027, 4 PM to 4:30 PM, at City Clinic.')
    event, = google.own
    assert event['summary'] == 'Dentist appointment' and event['location'] == 'City Clinic'
    assert event['start'] == {'dateTime': datetime(2027, 1, 5, 16).astimezone().isoformat()}
    assert event['end'] == {'dateTime': datetime(2027, 1, 5, 16, 30).astimezone().isoformat()}
    assert event['reminders'] == {'useDefault': False, 'overrides': [{'method': 'popup', 'minutes': 30}]}
    assert google.calendars_['primary'] == {}


def test_a_reminder_alerts_at_its_time_and_repeats(ask, google):
    assert ask('Remind me every Monday at 8 to take my sports kit').startswith('Reminder added: take my sports kit, every Monday, 8 AM')
    event, = google.own
    assert event['recurrence'] == ['RRULE:FREQ=WEEKLY;BYDAY=MO'] and event['start']['timeZone'] == 'Asia/Kolkata'
    assert event['reminders']['overrides'] == [{'method': 'popup', 'minutes': 0}]


def test_all_day(ask, google):
    ask("Add Mum's birthday on 5 March all day to my calendar")
    assert google.own[0]['start'] == {'date': '2027-03-05'} and google.own[0]['end'] == {'date': '2027-03-06'}


def test_the_calendar_is_made_once_and_made_again_if_deleted(ask, google):
    ask('Remind me to call mum at 5'); ask('Remind me to call dad at 6')
    assert google.calls.count('make') == 1
    del google.calendars_['made-1']
    assert ask('Remind me to call Sam at 7').startswith('Reminder added')
    assert google.calls.count('make') == 2 and len(google.own) == 1


def lost(error):
    error.after = True
    return error


@pytest.mark.parametrize('error', [lost(TimeoutError()), TimeoutError(), HttpError(503)])
def test_a_lost_answer_never_adds_it_twice(ask, google, error):
    google.fail['insert'] = [error]
    assert ask('Remind me to call mum at 5').startswith('Reminder added')
    assert len(google.own) == 1


def test_failures_say_so_and_keep_error_text_private(ask, google):
    google.fail['insert'] = [HttpError(403)]
    reply = ask('Remind me to call mum at 5')
    assert reply.startswith('I did not add it.') and 'SECRET' not in reply and google.own == []
    google.fail['insert'] = [TimeoutError(), TimeoutError()]
    assert ask('Remind me to call mum at 5').startswith("I couldn't confirm that")


def test_a_sign_in_failure_is_certain(monkeypatch, tmp_path):
    from ultron.control.google_updates import GoogleStageError
    def offline(): raise GoogleStageError('token_refresh', TimeoutError())
    monkeypatch.setattr(google_calendar, 'credentials', offline)
    monkeypatch.setattr(google_calendar, 'private_dir', lambda: tmp_path)
    desk = ScheduleDesk()
    assert desk.reply(desk.understand('Remind me to call mum at 5', NOW), NOW)[0].startswith('I did not add it.')


def test_a_different_time_zone_is_refused_instead_of_shifting_repeats(ask, google):
    google.zone = timezone(datetime.now().astimezone().utcoffset() + timedelta(hours=2))
    assert ask('Remind me to call mum at 5').startswith('Reminder added')  # the same moment either way
    assert 'different time zones' in ask('Remind me every Monday at 8 to take my sports kit')
    assert len(google.own) == 1


def test_question_then_answer(ask, google):
    assert ask('Schedule a dentist appointment on 5 January') == 'At what time?'
    assert ask('4 pm').startswith('Added: dentist appointment, Tuesday 5 January 2027, 4 PM')
    assert ask('4 pm') is None  # answered once
    ask('Schedule a dentist appointment on 5 January')
    assert ask('4 pm', NOW + timedelta(minutes=5)) is None  # too long ago


def test_cancel_that(ask, google):
    assert ask('Cancel that') is None  # nothing was added, so it means something else
    ask('Remind me to call mum at 5')
    assert ask('Cancel that') == 'Cancelled: call mum, Wednesday 30 December, 5 PM.'
    assert google.own == [] and ask('Cancel that') is None
    ask('Remind me to call mum at 5')
    assert ask('Cancel that', NOW + timedelta(minutes=10)) is None


def test_cancel_by_name(ask, google):
    ask('Schedule a dentist appointment on 5 January at 4 PM')
    ask('Remind me to call mum at 5')
    ask('Remind me to call dad at 6')
    google.calendars_['primary']['theirs'] = {'id': 'theirs', 'summary': 'Team meeting', 'start': {'date': '2027-01-04'}}
    assert "can't find that" in ask('Cancel my team meeting')
    assert ask('Cancel my mum reminder') == 'Cancelled: Call mum, Wednesday 30 December, 5 PM.'
    assert ask('Cancel my dentist appointment').startswith('Cancelled: Dentist appointment')
    assert ask('Cancel my reminder').startswith('Cancelled: Call dad')
    assert list(google.calendars_['primary']) == ['theirs']


def test_cancel_asks_which_one(ask, google):
    ask('Remind me to call mum at 5')
    ask('Remind me every Monday at 8 to call mum')
    assert ask('Cancel my mum reminder') == (
        'Which one? 1: Call mum, Wednesday 30 December, 5 PM; 2: Call mum, Monday 4 January 2027, 8 AM. Say cancel and the number.')
    assert 'only 2 choices' in ask('Cancel number 3')
    assert ask('Cancel number 2').startswith('Cancelled: Call mum, Monday')
    assert [event.get('recurrence') for event in google.own] == [None]
    assert ask('Cancel number 1') is None


def test_listing_reads_both_calendars_but_changes_neither(ask, google):
    ask('Schedule a dentist appointment tomorrow at 4 PM')
    moment = datetime(2026, 12, 31, 9).astimezone().isoformat()
    google.calendars_['primary']['x'] = {'id': 'x', 'summary': 'School\n  trip', 'start': {'dateTime': moment}}
    assert ask("What's on my schedule tomorrow?") == 'You have 2 things tomorrow: School trip, 9 AM; Dentist appointment, 4 PM.'
    assert ask('What are my reminders?') == 'You have no reminders coming up.'
    ask('Remind me to call mum at 5')
    assert ask('What are my reminders?') == 'Your next reminders: Call mum, Wednesday 30 December, 5 PM.'
    assert ask('What do I have on 9 January?') == 'You have nothing on your calendar on Saturday 9 January 2027.'


def test_old_sign_in_without_the_new_permission(monkeypatch, tmp_path):
    monkeypatch.setattr(google_calendar, 'credentials', lambda: SimpleNamespace(has_scopes=lambda scopes: scopes != [WRITE_SCOPE]))
    monkeypatch.setattr(google_calendar, 'private_dir', lambda: tmp_path)
    desk = ScheduleDesk()
    reply, ok = desk.reply(desk.understand('Remind me to call mum at 5', NOW), NOW)
    assert 'run the Google connect command again' in reply and not ok


def test_not_connected(monkeypatch, tmp_path):
    from ultron.control.google_updates import GoogleNotConnectedError
    def nothing(): raise GoogleNotConnectedError('x')
    monkeypatch.setattr(google_calendar, 'credentials', nothing)
    monkeypatch.setattr(google_calendar, 'private_dir', lambda: tmp_path)
    desk = ScheduleDesk()
    assert desk.reply(desk.understand('Remind me to call mum at 5', NOW), NOW) == (
        'I did not add it. Google Calendar is not connected on this computer.', False)


def test_a_saved_sign_in_keeps_its_own_permissions(monkeypatch):
    """Asking Google for the new permission while refreshing an old sign-in would break email sync."""
    pytest.importorskip('google.oauth2.credentials')
    from ultron.control import google_updates
    old = google_updates.SCOPES[:2]
    saved = json.dumps({'token': 't', 'refresh_token': 'r', 'client_id': 'c', 'client_secret': 's', 'scopes': old,
                        'expiry': (datetime.now(timezone.utc) + timedelta(hours=1)).strftime('%Y-%m-%dT%H:%M:%SZ')})
    monkeypatch.setattr(google_updates, 'vault', lambda: SimpleNamespace(get_password=lambda *args: saved))
    creds = google_updates.credentials()
    assert creds.scopes == old and not creds.has_scopes([WRITE_SCOPE])


def test_requests_fit_the_real_google_client(tmp_path):
    """The real library checks every parameter name and builds the web request."""
    discovery = pytest.importorskip('googleapiclient.discovery')
    start = datetime(2027, 1, 5, 16).astimezone().isoformat()
    answers = [{'timeZone': 'Asia/Kolkata'}, {'id': 'made'}, {'id': 'x', 'start': {'dateTime': start}},
               {'items': []}, {'items': [{'id': 'x', 'summary': 'Dentist', 'start': {'dateTime': start}}]}, None]
    sent = []

    def request(uri, method='GET', body=None, headers=None, **kwargs):
        import httplib2
        sent.append((method, uri.partition('/v3/')[2].partition('?')[0]))
        answer = answers.pop(0)
        return httplib2.Response({'status': '200' if answer else '204'}), json.dumps(answer).encode() if answer else b''
    service = discovery.build('calendar', 'v3', http=SimpleNamespace(request=request, close=lambda: None), cache_discovery=False)
    desk = ScheduleDesk(lambda: GoogleCalendar(service, tmp_path))
    for prompt in ('Schedule a dentist appointment on 5 January at 4 PM', "What's on my schedule on 5 January?", 'Cancel that'):
        reply, ok = desk.reply(desk.understand(prompt, NOW), NOW)
        assert ok, reply
    assert sent == [('GET', 'calendars/primary/events'), ('POST', 'calendars'), ('POST', 'calendars/made/events'),
                    ('GET', 'calendars/made/events'), ('GET', 'calendars/primary/events'),
                    ('DELETE', 'calendars/made/events/' + sent[-1][1].rpartition('/')[2])]


# --------------------------------------------------- the brain, end to end

def test_brain_answers_without_the_model(monkeypatch, tmp_path):
    from test_user_facts import run_brain
    brain_agent = pytest.importorskip('ultron.agents.brain_agent')
    google = Google()
    monkeypatch.setattr(brain_agent, 'ScheduleDesk', lambda: ScheduleDesk(lambda: GoogleCalendar(google, tmp_path)))
    published, calls, _ = run_brain(monkeypatch, {'say': [
        'Remember to buy milk', 'Tomorrow at 5 pm', 'Remind me to check my email tomorrow at 9 am',
        "What's on my calendar tomorrow?", 'Cancel that', 'Why is the sky blue?']})
    assert published[0] == 'When? Please say the day and time.'
    assert published[1].startswith('Reminder added: buy milk') and published[2].startswith('Reminder added: check my email')
    assert published[3].startswith('You have 2 things') and published[4].startswith('Cancelled: check my email')
    assert [call['diagnostic_phase'] for call in calls][:1] == ['plan'] and published[5] == 'Moles count particles.'
    assert 'milk' not in json.dumps(calls[0]['messages'])
