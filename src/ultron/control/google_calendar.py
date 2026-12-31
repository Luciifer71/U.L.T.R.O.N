"""Add, list and cancel events by voice in a separate "ULTRON" Google calendar.

Google only lets ULTRON change the calendar it created; your own calendars are read.
Event titles are spoken but never reach the model: other people can write them.
"""
from datetime import date, datetime, time, timedelta
import re
import threading
import uuid

from ultron.control import schedule
from ultron.control.google_updates import WRITE_SCOPE, build_client, clean, credentials, failure_details, private_dir

CALENDAR_NAME = 'ULTRON'
EVENT_ALERT, ALL_DAY_ALERT = 30, 15 * 60  # minutes before; an all-day event alerts at 9 AM the day before
ANSWER_SECONDS, UNDO_SECONDS = 120, 300
MAX_SPOKEN = 8
KIND = 'ultronKind'
_KIND_WORDS = re.compile(r'\b(?:google|calendar|event|appointment|meeting|reminder)\b')


class CalendarError(Exception):
    """The message is written for the user."""


def _status(error):
    return getattr(getattr(error, 'resp', None), 'status', None)


class GoogleCalendar:
    """Blocking calls to Google; ``service`` is replaced in tests."""

    def __init__(self, service=None, root=None):
        self.id_file = (root or private_dir()) / 'ultron_calendar'
        self._service = service

    def __enter__(self):
        self.service = self._service or self._connect()
        return self

    def __exit__(self, *exc):
        if self._service is None:
            self.service.close()

    @staticmethod
    def _connect():
        creds = credentials()
        if not creds.has_scopes([WRITE_SCOPE]):
            raise CalendarError('I can read your calendar but not add to it yet. Please run the Google connect command '
                                'again and accept the new permission.')
        return build_client(creds, 'calendar', 'v3')

    def _calendar(self, create=False):
        """The id of the ULTRON calendar, or None."""
        saved = self.id_file.read_text(encoding='utf-8').strip() if self.id_file.exists() else ''
        if saved or not create:
            return saved or None
        made = self.service.calendars().insert(body={'summary': CALENDAR_NAME, 'timeZone': self._time_zone()}).execute(num_retries=0)
        self.id_file.write_text(made['id'], encoding='utf-8')
        return made['id']

    def _time_zone(self):
        return self.service.events().list(calendarId='primary', maxResults=1).execute(num_retries=1)['timeZone']

    def add(self, entry):
        """Create the event and return its id."""
        event_id = uuid.uuid4().hex  # chosen here, so that a repeated request cannot add it twice
        all_day = not isinstance(entry.start, datetime)
        if all_day:
            start, end = {'date': entry.start.isoformat()}, {'date': (entry.start + timedelta(days=1)).isoformat()}
        else:
            zone = {'timeZone': self._time_zone()} if entry.repeat else {}
            start, end = ({'dateTime': moment.astimezone().isoformat(), **zone}
                          for moment in (entry.start, entry.start + timedelta(minutes=entry.minutes)))
        body = {'id': event_id, 'summary': entry.title[0].upper() + entry.title[1:], 'start': start, 'end': end,
                'extendedProperties': {'private': {KIND: 'reminder' if entry.reminder else 'event'}},
                'reminders': {'useDefault': False, 'overrides': [
                    {'method': 'popup', 'minutes': ALL_DAY_ALERT if all_day else 0 if entry.reminder else EVENT_ALERT}]}}
        if entry.place:
            body['location'] = entry.place
        if entry.repeat:
            body['recurrence'] = ['RRULE:FREQ=DAILY' if entry.repeat == 'DAILY' else f'RRULE:FREQ=WEEKLY;BYDAY={entry.repeat}']
        calendar = self._calendar(create=True)
        try:
            made = self._insert(calendar, body)
        except Exception as error:
            if _status(error) not in (404, 410):
                raise
            self.id_file.unlink()  # The calendar was deleted in Google; make a new one.
            calendar = self._calendar(create=True)
            made = self._insert(calendar, body)
        if not all_day:
            saved, wanted = datetime.fromisoformat(made['start']['dateTime'].replace('Z', '+00:00')), entry.start.astimezone()
            # Repeats follow Google's time zone, so it must agree with this computer's.
            if saved != wanted or (entry.repeat and saved.utcoffset() != wanted.utcoffset()):
                self.delete(event_id)
                raise CalendarError('Google Calendar and this computer are set to different time zones, so I did not add it. '
                                    'Please set them to the same one.')
        return event_id

    def _insert(self, calendar, body):
        events = self.service.events()
        try:
            return events.insert(calendarId=calendar, body=body).execute(num_retries=0)
        except Exception as error:
            if _status(error) is not None and _status(error) < 500:
                raise
            # No clear answer: it may have been saved. The same id cannot be added twice.
            try:
                return events.insert(calendarId=calendar, body=body).execute(num_retries=0)
            except Exception as again:
                if _status(again) != 409:
                    raise
                return events.get(calendarId=calendar, eventId=body['id']).execute(num_retries=0)

    def delete(self, event_id):
        try:
            self.service.events().delete(calendarId=self._calendar(), eventId=event_id).execute(num_retries=1)
        except Exception as error:
            if _status(error) not in (404, 410):  # already gone
                raise

    def upcoming(self, start, end, own_only):
        """Events between two local times, soonest first."""
        calendars = [self._calendar()] + ([] if own_only else ['primary'])
        found = []
        for calendar in filter(None, calendars):
            try:
                page = self.service.events().list(
                    calendarId=calendar, timeMin=start.astimezone().isoformat(), timeMax=end.astimezone().isoformat(),
                    singleEvents=True, orderBy='startTime', maxResults=250).execute(num_retries=1)
            except Exception as error:
                if calendar == 'primary' or _status(error) not in (404, 410):
                    raise
                continue  # The ULTRON calendar was deleted in Google.
            found += [_event(item) for item in page.get('items', []) if item.get('status') != 'cancelled']
        return sorted(found, key=lambda event: _moment(event['start']))


def _event(item):
    start = item['start']
    if 'dateTime' in start:
        when = datetime.fromisoformat(start['dateTime'].replace('Z', '+00:00')).astimezone().replace(tzinfo=None)
    else:
        when = date.fromisoformat(start['date'])
    return {'id': item.get('recurringEventId') or item['id'], 'title': clean(item.get('summary') or 'untitled'), 'start': when,
            'reminder': item.get('extendedProperties', {}).get('private', {}).get(KIND) == 'reminder'}


def _moment(start):
    return start if isinstance(start, datetime) else datetime.combine(start, time.min)


def _words(text):
    return set(re.findall(r"\w+", text.lower().replace("'s", '')))


def _when(start, now):
    day = schedule.say_day(start.date() if isinstance(start, datetime) else start, now.date())
    return f'{day}, {schedule.say_time(start)}' if isinstance(start, datetime) else f'{day}, all day'


class ScheduleDesk:
    """Remembers what was just asked or added, and turns requests into spoken replies."""

    def __init__(self, calendar=GoogleCalendar):
        self.calendar = calendar
        self.lock = threading.Lock()  # one change at a time, in the order they were asked
        self.so_far, self.asked_at = '', datetime.min
        self.last, self.added_at = None, datetime.min  # (id, words) of the newest entry
        self.choices, self.chosen_at = [], datetime.min

    def understand(self, prompt, now):
        """The request in a prompt, or None if it is not about the schedule. No network."""
        so_far = self.so_far if now - self.asked_at < timedelta(seconds=ANSWER_SECONDS) else ''
        request = schedule.understand(prompt, now, so_far)
        self.so_far = ''
        if isinstance(request, schedule.Cancel) and not request.title:
            known = self.choices if request.number else self.last
            since = self.chosen_at if request.number else self.added_at
            if not known or now - since > timedelta(seconds=UNDO_SECONDS):
                return None
        if isinstance(request, schedule.Question):
            self.so_far, self.asked_at = request.so_far, now
        return request

    def reply(self, request, now):
        """(what to say, whether it worked). Blocking: run it in a thread."""
        if isinstance(request, schedule.Question):
            return request.text, True
        failed = {schedule.Entry: 'I did not add it. ', schedule.Cancel: 'I did not cancel it. '}.get(type(request), '')
        try:
            with self.lock, self.calendar() as calendar:
                if isinstance(request, schedule.Entry):
                    return self._add(calendar, request, now), True
                if isinstance(request, schedule.Listing):
                    return self._list(calendar, request, now), True
                return self._cancel(calendar, request, now)
        except CalendarError as error:
            return str(error), False
        except Exception as error:
            details = failure_details(error)
            if details['code'] == 'not_connected':
                return failed + 'Google Calendar is not connected on this computer.', False
            if failed and details['stage'] == 'api' and details['code'] in ('network', 'service', 'unknown'):
                # The answer was lost, so the change may have happened.
                return "I couldn't confirm that with Google Calendar. Please check your calendar. " + details['advice'].replace('; it will retry', ''), False
            return failed + details['advice'], False

    def _add(self, calendar, entry, now):
        words = schedule.say(entry, now)
        self.last, self.added_at = (calendar.add(entry), words), now
        return f"{'Reminder added' if entry.reminder else 'Added'}: {words}."

    def _list(self, calendar, listing, now):
        reminders = listing.label == 'reminders'
        start = max(now, datetime.combine(listing.first, time.min))
        events = calendar.upcoming(start, datetime.combine(listing.last + timedelta(days=1), time.min), own_only=reminders)
        if reminders:
            events = [event for event in _once_each(events) if event['reminder']]
        if not events:
            return 'You have no reminders coming up.' if reminders else f'You have nothing on your calendar {listing.label}.'
        one_day = listing.first == listing.last
        spoken = [f"{event['title']}, " + ((schedule.say_time(event['start']) if isinstance(event['start'], datetime) else 'all day')
                                           if one_day else _when(event['start'], now)) for event in events[:MAX_SPOKEN]]
        more = f' And {len(events) - MAX_SPOKEN} more.' if len(events) > MAX_SPOKEN else ''
        intro = 'Your next reminders' if reminders else f'You have {len(events)} {"thing" if len(events) == 1 else "things"} {listing.label}'
        return f"{intro}: {'; '.join(spoken)}.{more}"

    def _cancel(self, calendar, request, now):
        if request.number:
            if request.number > len(self.choices):
                return f'There are only {len(self.choices)} choices. Which number?', False
            chosen = self.choices[request.number - 1]
        elif not request.title:
            chosen = self.last
        else:
            events = _once_each(calendar.upcoming(now, now + timedelta(days=366), own_only=True))
            asked = request.title.lower()
            if re.search(r'\breminder$', asked):
                events = [event for event in events if event['reminder']]
            exact = [event for event in events if _words(asked) <= _words(event['title'])]
            named = _words(_KIND_WORDS.sub(' ', asked)) - {'the', 'my', 'a', 'an', 'with', 'to', 'for', 'about'}
            matches = exact or [event for event in events if named <= _words(event['title'])]
            if not matches:
                return "I can't find that in the ULTRON calendar. I can only cancel things I added.", False
            options = [(event['id'], f"{event['title']}, {_when(event['start'], now)}") for event in matches]
            if len(options) > 1:
                self.choices, self.chosen_at = options[:MAX_SPOKEN], now
                listed = '; '.join(f'{number}: {words}' for number, (_, words) in enumerate(self.choices, 1))
                return f'Which one? {listed}. Say cancel and the number.', True
            chosen = options[0]
        calendar.delete(chosen[0])
        self.last, self.choices = None, []
        return f'Cancelled: {chosen[1]}.', True


def _once_each(events):
    """A repeating event only once, at its next time."""
    seen = {}
    for event in events:
        seen.setdefault(event['id'], event)
    return list(seen.values())
