"""Understand spoken requests to add, list and cancel events and reminders.

Fixed rules, no model: the day and time are always calculated here. Anything missing
or with two meanings becomes a question instead of a guess. Times are the PC's local
time, as naive datetimes.
"""
from dataclasses import dataclass
from datetime import date, datetime, timedelta
import re

DAYS = ['monday', 'tuesday', 'wednesday', 'thursday', 'friday', 'saturday', 'sunday']
MONTHS = ['january', 'february', 'march', 'april', 'may', 'june', 'july', 'august', 'september', 'october',
          'november', 'december']
_WORDS = {word: number for number, word in enumerate(
    'zero one two three four five six seven eight nine ten eleven twelve'.split())}
_WORDS.update({'a': 1, 'an': 1, 'fifteen': 15, 'twenty': 20, 'thirty': 30, 'forty-five': 45, 'forty five': 45})
EVENT_MINUTES, REMINDER_MINUTES = 60, 15
MAX_TITLE = 200
MIN_TIMER = 10  # seconds; setting the timer itself takes a moment


@dataclass(frozen=True)
class Entry:
    title: str
    start: datetime | date  # a date is an all-day event
    minutes: int = EVENT_MINUTES
    place: str = ''
    repeat: str = ''  # '', 'DAILY', or weekly days such as 'MO' or 'MO,TU'
    reminder: bool = False


@dataclass(frozen=True)
class Question:
    text: str
    so_far: str = ''  # the request, to be completed by the user's answer


@dataclass(frozen=True)
class Timer:
    title: str
    seconds: int


@dataclass(frozen=True)
class Listing:
    first: date
    last: date
    label: str


@dataclass(frozen=True)
class Cancel:
    title: str = ''  # '' means the entry that was added last
    number: int = 0  # one of the choices read out before


_ADDRESS = r'(?:(?:hey|hello|okay|ok|please|ultron|can you|could you|will you|and)[\s,.!]+)*'
_CALENDAR = r'(?:my |the |a )?(?:google )?calendar'
_NUM = r'(?:\d{1,3}|' + '|'.join(sorted(_WORDS, key=len, reverse=True)) + ')'
_NOUN = r'(?:event|appointment|meeting|reminder|calendar event)'
_REMIND = re.compile(_ADDRESS + r'(?:remind me(?! (?:what|how|why|who|when|where|which|of|again|if)\b)|remember(?= to\b)|'
                     r'(?:set|add|create|make|keep)(?: up)? (?:a |me a )?(?:new )?reminder)\b(?P<rest>.*)', re.I)
_EVENT = tuple(re.compile(_ADDRESS + pattern, re.I) for pattern in (
    r'(?:schedule|(?:add|put|keep|create|make|set(?: up)?|save|enter)) (?P<rest>.+?) (?:to|on|in|into) ' + _CALENDAR
    + r'(?P<more>\b.*)',
    r'(?:keep|make|create|add|set(?: up)?) (?:a |an )?(?:new )?google calendar(?: event| entry| reminder)?(?P<rest>\b.*)',
    r'(?P<rest>(?:i have|i\'ve got|i got|there is|there\'s) .+?)[,.]? (?:and |so |can you |please )*'
    r'(?:add|put|keep|save|schedule) (?:it|that|this)(?: (?:to|on|in|into) ' + _CALENDAR + r')',
    r'schedule (?!(?:a |an |the |my )?(?:shut ?down|restart|reboot|message|email|mail|post|call to|text)\b)(?P<rest>.+)',
    r'(?:add|create|make|set(?: up)?|keep) (?=(?:a |an |my )?(?:new )?(?:[\w\'-]+ ){0,4}?' + _NOUN + r'(?:$|[,:]| (?:for|on|at|with|called|named|titled|to|about|from|in|tomorrow|today|tonight|next|this|every|\d)))(?P<rest>.+)',
))
_LIST = re.compile(_ADDRESS + r"(?:what(?:'s| is| do i have)(?: (?:on|in))?|show(?: me)?|read(?: me)?|tell me)"
                   r'(?: my| the)?(?: google)? ?(?P<what>schedule|calendar|agenda|)(?: (?:for|on))?(?: (?P<when>.+))?', re.I)
_REMINDERS = re.compile(_ADDRESS + r'(?:what are|what\'s|show(?: me)?|list|read(?: me)?|do i have)(?: my| any| all my)? reminders?', re.I)
_CANCEL_LAST = re.compile(_ADDRESS + r'(?:cancel|undo|delete|remove) (?:that|it|this)(?: ' + _NOUN + r')?', re.I)
_CANCEL_ALL = re.compile(_ADDRESS + r'(?:cancel|delete|remove|clear) (?:all|every|both|everything)\b.*\b(?:events?|appointments?|meetings?|reminders?|timers|calendar)', re.I)
_CANCEL_NUMBER = re.compile(_ADDRESS + r'(?:cancel|delete|remove) (?:number |event |reminder )?(?P<number>' + _NUM + ')', re.I)
_CANCEL = re.compile(_ADDRESS + r'(?:cancel|delete|remove) (?:my |the )?(?:(?P<title>.+?)(?: ' + _NOUN + r')?(?: from ' + _CALENDAR
                     + r')|(?P<named>.*?\b(?:timer|' + _NOUN + r')))', re.I)

_HOUR = r'(?:\d{1,2}|' + '|'.join(word for word in _WORDS if _WORDS[word] in range(1, 13) and word not in ('a', 'an')) + ')'
_CLOCK = (r"(?:noon|midday|midnight|(?:(?P<rel{n}>half past|quarter past|quarter to) )?(?P<h{n}>" + _HOUR + r")(?:[:. ](?P<m{n}>(?<=[:.])[0-5]\d|(?<= )(?:thirty|fifteen|forty[ -]five|ten|twenty|[0-5]\d(?= ?[ap]\.?m|$))\b))?"
          r"(?!\d|[/:-]\d|st\b|nd\b|rd\b|th\b)(?: ?(?P<ap{n}>[ap]\.?m\b\.?)| ?o'?clock)?)")
_PART = r"(?: (?:in the |at |this )?(?P<part{n}>morning|afternoon|evening|night|tonight)\b)?"
_TIME = re.compile(r"\b(?P<lead>at |by |from |around )?" + _CLOCK.replace('{n}', '1')
                   + r"(?: ?(?:to|until|till|-) ?" + _CLOCK.replace('{n}', '2') + ')?' + _PART.replace('{n}', '1'), re.I)
_AFTER = re.compile(rf"\bin (?:(?P<half>half an hour)|(?P<count>{_NUM}) (?P<unit>minute|min|hour|day|week)s?(?P<more> and a half)?)\b", re.I)
_LASTS = re.compile(rf"\bfor (?:about )?(?:(?P<half>half an hour)|(?P<count>{_NUM}) (?P<unit>minute|min|hour)s?(?P<more> and a half)?)\b", re.I)
_ALL_DAY = re.compile(r'\b(?:for )?(?:the )?(?:all|whole)[ -]day\b', re.I)
_DAY = '|'.join(DAYS)
_REPEAT = re.compile(rf'\b(?:on )?(?:every ?day|daily|every (?P<weekday>weekday)|every (?P<days>(?:{_DAY})s?(?:(?:,| and|, and) (?:{_DAY})s?)*)'
                     rf'|(?P<plural>(?:{_DAY})s))\b', re.I)
_MONTH = '|'.join(f'{month}|{month[:3]}' for month in MONTHS) + '|sept'
_DATE = re.compile(
    rf"\b(?:on |for |this coming |coming )?(?:(?P<word>day after tomorrow|the day after tomorrow|tomorrow|today|tonight|this (?:morning|afternoon|evening))"
    rf"|(?P<next>next |this )?(?P<day>{_DAY})(?:,? (?:the )?(?P<dayno>\d{{1,2}})(?:st|nd|rd|th)?(?: of)? (?P<daymonth>{_MONTH})\b(?:,? (?P<dayyear>20\d\d))?)?"
    rf"|(?:the )?(?P<d1>\d{{1,2}})(?:st|nd|rd|th)?(?: of)? (?P<mo1>{_MONTH})\b(?:,? (?P<y1>20\d\d))?"
    rf"|(?P<mo2>{_MONTH}) (?:the )?(?P<d2>\d{{1,2}})(?:st|nd|rd|th)?\b(?![:.]\d)(?:,? (?P<y2>20\d\d))?"
    rf"|(?P<iso>20\d\d-\d\d-\d\d)|the (?P<d3>\d{{1,2}})(?:st|nd|rd|th))\b" + _PART.replace('{n}', '3'), re.I)
# Words about time that were not understood: better to ask than to put them in the title.
_LEFTOVER = re.compile(rf"\b(?:(?:{_DAY})s?|tomorrow|today|tonight|(?:next|this|every|each) (?:week|month|year|weekend|morning|afternoon|evening|night|other)\w*"
                       rf"|\d{{1,2}}(?:st|nd|rd|th)|\d{{1,4}} ?[ap]\.?m\b|\d+[/:.-]\d+|(?:until|till|starting|before|after) \d+"
                       rf"|(?:in|for) {_NUM} (?:second|minute|hour|day|week|month|year)s?|(?:every|each) (?:hour|minute|second|\w+ (?:hour|minute|day|week|month)s?)|hourly|monthly|yearly|weekly|(?:minute|hour|day|week)s? (?:before|after|earlier|later)|IST|GMT|UTC|EST|PST|CET|BST|fortnight\w*|in the (?:morning|afternoon|evening))\b", re.I)
_LISTED = {'today', 'tomorrow', 'this week', 'next week', ''}


_LENGTH = (rf"(?:half an hour|{_NUM}[ -](?:hour|minute|min|second|sec)s?(?: and a half)?"
           rf"(?:,? (?:and )?{_NUM} (?:minute|min|second|sec)s?)?)")
_TIMER = re.compile(_ADDRESS + rf"(?:(?:set|start|create|make|add|begin)(?: up)?(?: me)? )?(?:(?:a |an |the )?(?:new )?"
                    rf"(?:(?P<first>{_LENGTH}) )?(?:(?P<before>\w+) )?timer(?: for)?(?: (?P<second>{_LENGTH}))?"
                    r"(?:(?: for| called| named| to)? (?:the |my )?(?P<after>.+))?)", re.I)

_ANY_TIMER = re.compile(_ADDRESS + r'(?:set|start|put) (?:a |an |the |two )?(?:[\w-]+ ){0,3}?timers?(?: on)?(?: (?:for|at|to|in) .+)?', re.I)
_STOP_TIMER = re.compile(_ADDRESS + r'(?:stop|end|turn off) (?:my |the )?(?P<title>(?:[\w-]+ ){0,3}?timer)', re.I)


def _seconds(text):
    if text.lower() == 'half an hour':
        return 1800
    parts = re.findall(rf"({_NUM})[ -](hour|minute|min|second|sec)s?( and a half)?", text, re.I)
    units = {'h': 3600, 'm': 60, 's': 1}
    return int(sum(_number(count) * units[unit[0].lower()] + (units[unit[0].lower()] / 2 if half else 0) for count, unit, half in parts))


def _timer(match, whole):
    length = match['first'] or match['second']
    if not length:
        return Question('For how long?', whole)
    seconds = _seconds(length)
    if seconds < MIN_TIMER:
        return Question(f'The shortest timer is {MIN_TIMER} seconds.')
    name = match['before'] or match['after'] or re.sub(r's$', '', length.lower().replace('-', ' '))
    return Timer(f'{name} timer', seconds)


def _number(word):
    return int(word) if word.isdigit() else _WORDS[' '.join(word.lower().split())]


def _length(match):
    """Minutes in "30 minutes", "an hour and a half" or "2 days"."""
    if match['half']:
        return 30
    unit = {'min': 1, 'minute': 1, 'hour': 60, 'day': 1440, 'week': 10080}[match['unit'].lower()]
    return int(_number(match['count']) * unit + (unit / 2 if match['more'] else 0))


def _clock(match, n, part=''):
    """(hour, minute, whether AM or PM is certain), or None for an impossible time."""
    text = match.group(0).lower()
    if match[f'h{n}'] is None:
        return (0, 0, True) if 'midnight' in text else (12, 0, True)
    hour, minute = _number(match[f'h{n}']), _number(match[f'm{n}'] or '0')
    half = (match[f'ap{n}'] or '')[:1].lower()
    if hour > 23 or (half and not 1 <= hour <= 12):
        return None
    if half:
        hour = hour % 12 + (12 if half == 'p' else 0)
    sure = bool(half) or hour > 12 or hour == 0
    if not sure and part:
        sure = True
        if part == 'morning':
            hour %= 12
        elif part in ('night', 'tonight') and (hour == 12 or hour < 5):
            hour %= 12  # "tonight at 1" is after midnight
        else:
            hour = hour % 12 + 12
    relative = (match[f'rel{n}'] or '').lower()
    if relative:
        if minute:
            return None
        shift = {'half past': 30, 'quarter past': 15, 'quarter to': -15}[relative]
        total = (hour * 60 + shift) % 1440
        hour, minute = divmod(total, 60)
    return hour, minute, sure


def _on(year, month, day):
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _the_date(match, today):
    """The day meant by a date phrase: a date, or a Question."""
    word = (match['word'] or '').lower()
    if word:
        return today + timedelta(days=2 if 'after' in word else 1 if word == 'tomorrow' else 0)
    if match['iso']:
        found = _on(*map(int, match['iso'].split('-')))
        return found or Question('That date does not exist. Which day do you mean?')
    number = match['dayno'] or match['d1'] or match['d2'] or match['d3']
    month_word = match['daymonth'] or match['mo1'] or match['mo2']
    if number:
        year = match['dayyear'] or match['y1'] or match['y2']
        if month_word:
            month = next(n for n, name in enumerate(MONTHS, 1) if name.startswith(month_word.lower()[:3]))
            options = [_on(int(year), month, int(number))] if year else [
                _on(today.year + n, month, int(number)) for n in range(5)]
        else:  # "the 5th": the next one that exists
            options = [_on(today.year + (today.month - 1 + n) // 12, (today.month - 1 + n) % 12 + 1, int(number)) for n in range(3)]
        found = next((day for day in options if day and (year or day >= today)), None)
        if not found:
            return Question('That date does not exist. Which day do you mean?')
        if found < today:
            return Question('That day has already passed. Which day do you mean?')
        if match['day'] and found.weekday() != DAYS.index(match['day'].lower()):
            return Question(f'{found.day} {MONTHS[found.month - 1].title()} is a {DAYS[found.weekday()].title()}. Which day do you mean?')
        return found
    ahead = (DAYS.index(match['day'].lower()) - today.weekday()) % 7
    soon = today + timedelta(days=ahead or 7)
    if (match['next'] or '').strip().lower() == 'next':
        # People mean either the coming one or the one in the next calendar week.
        later = today + timedelta(days=7 - today.weekday() + DAYS.index(match['day'].lower()))
        if soon != later:
            return Question(f'Do you mean {say_day(soon, today)} or {say_day(later, today)}?')
    return soon


def _daytime(hour):
    """A bare hour on another day: 7 to 11 in the morning, 12 to 6 in the afternoon."""
    return hour + 12 if 1 <= hour <= 6 else hour


def _entry(text, now, reminder, whole):
    """An Entry or a Question for the words after "remind me" or "schedule"."""
    text, today = ' ' + text, now.date()
    used = {}
    for name, pattern in (('all_day', _ALL_DAY), ('lasts', _LASTS), ('after', _AFTER), ('repeat', _REPEAT), ('date', _DATE)):
        found = list(pattern.finditer(text))
        if len(found) > 1:
            return Question('I heard more than one day or time. Please say it again with just one.')
        if found:
            used[name] = found[0]
            text = text[:found[0].start()] + ' ' * len(found[0][0]) + text[found[0].end():]
    # A bare number is only a time after "at", "by" or "from", or with AM or PM.
    times = [match for match in _TIME.finditer(text) if match['lead'] or match['h1'] is None or match['ap1'] or match['m1']
             or match['ap2'] or 'clock' in match[0].lower() or match['rel1']]
    if len(times) > 1:
        return Question('I heard more than one time. Please say it again with just one.')
    time = times[0] if times else None
    if time:
        text = text[:time.start()] + ' ' + text[time.end():]
    if _LEFTOVER.search(text):
        return Question("I didn't understand the day or time. Please say it again, for example: on 5 January at 4 PM.")
    title, place = _title(text, reminder)
    if not title:
        return Question('What is it for? Please say the whole request again.')
    if len(title) > MAX_TITLE:
        return Question('That is too long. Please say it again with a short name.')

    after, repeat, day_match = used.get('after'), used.get('repeat'), used.get('date')
    minutes = _length(used['lasts']) if 'lasts' in used else REMINDER_MINUTES if reminder else EVENT_MINUTES
    if after and (repeat or day_match or (time and after['unit'] not in ('day', 'week', 'Day', 'Week'))):
        return Question('I heard more than one time. Please say it again with just one.')
    if repeat and day_match:
        return Question('I can repeat something every day or on weekdays, but not from a certain date. Please say it again without the date.')
    day = None
    if day_match:
        day = _the_date(day_match, today)
        if isinstance(day, Question):
            return Question(day.text, whole.replace(day_match[0].strip(), ' ', 1))
    if after and not time:
        start = now + timedelta(minutes=_length(after))
        if (after['unit'] or '').lower() in ('day', 'week'):
            return Question('At what time?', whole)
        return Entry(title, start.replace(second=0, microsecond=0) if start - now >= timedelta(hours=1)
                     else start.replace(microsecond=0), minutes, place, '', reminder)
    if after:
        day = today + timedelta(minutes=_length(after))
    if 'all_day' in used and not time and not repeat:
        return Entry(title, day, 1440, place, '', reminder) if day else Question('On which day?', whole)
    if not time:
        return Question('At what time?' if day or repeat else 'When? Please say the day and time.', whole)

    part = (time['part1'] or (day_match and day_match['part3']) or '').lower()
    word = (day_match and day_match['word'] or '').lower()
    part = part or ('tonight' if word == 'tonight' else word.rpartition(' ')[2] if word.startswith('this ') else '')
    clock = _clock(time, 1, part)
    ends = time['h2'] is not None or bool(re.search(r'(?:to|until|till|-) ?(?:noon|midday|midnight)', time[0], re.I))
    until = _clock(time, 2, part) if ends and time['h2'] else ((0, 0, True) if 'midnight' in time[0].lower() else (12, 0, True)) if ends else None
    if clock is None or (ends and until is None):
        return Question('That time does not exist. What time do you mean?', whole.replace(time[0].strip(), ' ', 1))
    hour, minute, sure = clock
    if ends and until[2] and not sure and hour <= 12:
        # "4 to 5 PM": the start is the last such time before the end.
        options = [hour % 12, hour % 12 + 12]
        end_total = (until[0] * 60 + until[1]) or 1440
        before = [option for option in options if option * 60 + minute < end_total]
        hour, sure = (before[-1], True) if before else (hour, sure)
    if repeat:
        days = _repeat_days(repeat)
        hour = hour if sure else _daytime(hour)
        start = datetime.combine(today, datetime.min.time()).replace(hour=hour, minute=minute)
        while start <= now or (days != 'DAILY' and DAYS[start.weekday()][:2].upper() not in days.split(',')):
            start += timedelta(days=1)
    else:
        days, base = '', datetime.combine(day or today, datetime.min.time())
        if part in ('night', 'tonight') and hour < 5 and (not day or day_match):
            base += timedelta(days=1)  # the night after that day
        if sure:
            start = base.replace(hour=hour, minute=minute)
        elif day and day != today:
            start = base.replace(hour=_daytime(hour), minute=minute)
        else:  # the next time the clock shows it
            options = [base.replace(hour=option, minute=minute) for option in sorted({hour % 12, hour % 12 + 12})]
            start = next((option for option in options if option > now), options[0] if not day else options[-1])
        if start <= now:
            if day:
                return Question('That time has already passed. What day and time do you mean?',
                                whole.replace(time[0].strip(), ' ', 1).replace(day_match[0].strip() if day_match else '\0', ' ', 1))
            start += timedelta(days=1)
    if ends:
        end_hour, end_minute, end_sure = until
        options = [end_hour] if end_sure else sorted({end_hour % 12, end_hour % 12 + 12})
        gaps = [(option * 60 + end_minute - start.hour * 60 - start.minute) % 1440 for option in options]
        minutes = min(gap for gap in gaps) or 1440
    return Entry(title, start, minutes, place, days, reminder)


def _repeat_days(match):
    if match['weekday']:
        return 'MO,TU,WE,TH,FR'
    named = re.findall(_DAY, match['days'] or match['plural'] or '', re.I)
    return ','.join(day[:2].upper() for day in DAYS if day in {name.lower() for name in named}) or 'DAILY'


def _title(text, reminder):
    """What is left once the day and time are taken out: (title, place)."""
    text = ' '.join(text.split())
    text = re.sub(r"^(?:i have|i've got|i got|there is|there's|that|to|about|for|of|called|named|titled|saying|me)\b[\s,:]*", '', text, flags=re.I)
    text = re.sub(r"^(?:to|about|for|that|called|named|titled)\b\s*", '', text, flags=re.I)
    place = ''
    if not reminder:
        text = re.sub(r"^(?:a |an |the |my )?(?:new )?(?:google )?(?:calendar )?(?:event|entry)\b\s*(?:to|for|called|named|titled|about|:)?\s*", '', text, flags=re.I)
        text = re.sub(r'^(?:a|an|the|my)\s+(?:new\s+)?', '', text, flags=re.I)
        found = re.search(r'\b(?:at|in) (?P<place>(?!\d)[^,]+?)(?=(?: (?:with|about|for|to)\b)|,|$)', text, re.I)
        if found and text[:found.start()].strip(' ,'):
            place = found['place'].strip(' ,.')
            text = text[:found.start()] + text[found.end():]
    trim = r'(?:[\s,.!?:;-]|\b(?:at|on|by|from|and|for|in|to|please)$)+$'
    text = re.sub(trim, '', ' '.join(text.split()), flags=re.I)
    return text.strip(' ,.!?:;'), place


def _day_range(text, today):
    """(first, last, label) of the days asked about, or None."""
    text = ' '.join((text or '').lower().split())
    if text in ('', 'today'):
        return today, today, 'today'
    if text in ('this week', 'the week'):
        return today, today + timedelta(days=6 - today.weekday()), 'this week'
    if text == 'next week':
        monday = today + timedelta(days=7 - today.weekday())
        return monday, monday + timedelta(days=6), 'next week'
    match = _DATE.fullmatch(text)
    day = _the_date(match, today) if match and not match['part3'] and not text.startswith('next') else None
    return (day, day, 'tomorrow' if day == today + timedelta(days=1) else 'on ' + say_day(day, today)) if isinstance(day, date) else None


def understand(prompt, now, so_far=''):
    """An Entry, Question, Listing or Cancel for a request about the schedule, else None.

    ``so_far`` is the request a Question was asked about; an answer that is only a day
    or time completes it.
    """
    if not isinstance(prompt, str) or len(prompt) > 500:
        return None
    text = ' '.join(prompt.replace('\u2019', "'").split())
    plain = re.sub(r',? please$', '', text.rstrip(' .!?'), flags=re.I)
    if so_far and (_only_time(plain) or re.fullmatch(rf'(?:for )?{_LENGTH}', plain, re.I)):
        return understand(f'{so_far.rstrip(" .!?")} {plain}', now)
    match = _TIMER.fullmatch(plain)
    if match and (match['first'] or match['second'] or re.search(r'\b(?:set|start) (?:a |the )?(?:new )?(?:\w+ )?timer$', plain, re.I)):
        return _timer(match, plain)
    if _ANY_TIMER.fullmatch(plain):
        return Question("I didn't understand how long. Please say it again, for example: set a timer for 25 minutes.")
    match = _STOP_TIMER.fullmatch(plain)
    if match:
        return Cancel(match['title'])
    match = _REMINDERS.fullmatch(plain)
    if match:
        return Listing(now.date(), now.date() + timedelta(days=365), 'reminders')
    match = _LIST.fullmatch(plain)
    if match and (match['what'] or 'do i have' in plain.lower() and match['when']):
        days = _day_range(match['when'], now.date())
        if days:
            return Listing(*days)
    if _CANCEL_LAST.fullmatch(plain):
        return Cancel()
    if _CANCEL_ALL.fullmatch(plain):
        return Question('I can only cancel one at a time. Please name it.')
    match = _CANCEL_NUMBER.fullmatch(plain)
    if match:
        return Cancel(number=_number(match['number']))
    match = _CANCEL.fullmatch(plain)
    if match:
        return Cancel((match['title'] or match['named']).strip())
    match = _REMIND.fullmatch(plain)
    if match:
        return _entry(match['rest'], now, True, plain)
    for pattern in _EVENT:
        match = pattern.fullmatch(plain)
        if match:
            groups = match.groupdict()
            rest = f"{groups['rest']} {groups.get('more') or ''}"
            return _entry(rest, now, bool(re.match(r'\s*(?:a |an |my )?reminder\b', rest, re.I)), plain)
    return None


def _only_time(text):
    """Whether an answer holds a day or time and nothing else."""
    left = text
    for pattern in (_ALL_DAY, _LASTS, _AFTER, _REPEAT, _DATE):
        left = pattern.sub(' ', left)
    left = _TIME.sub(' ', left)
    return left != text and not re.sub(r"\b(?:at|on|by|please|make it|it's|the|and|um|uh)\b|[\s,.]", '', left, flags=re.I)


def say_time(moment):
    minute = f':{moment.minute:02}' if moment.minute else ''
    return f"{moment.hour % 12 or 12}{minute} {'AM' if moment.hour < 12 else 'PM'}"


def say_day(day, today):
    year = f' {day.year}' if day.year != today.year else ''
    return f'{DAYS[day.weekday()].title()} {day.day} {MONTHS[day.month - 1].title()}{year}'


def say(entry, now):
    """The whole entry in words, so a mistake is easy to notice."""
    if not isinstance(entry.start, datetime):
        when = say_day(entry.start, now.date()) + ', all day'
    else:
        if entry.repeat == 'DAILY':
            day = 'every day'
        elif entry.repeat:
            names = [name.title() for name in DAYS if name[:2].upper() in entry.repeat.split(',')]
            day = 'every ' + ' and '.join(filter(None, (', '.join(names[:-1]), names[-1])))
        else:
            day = say_day(entry.start.date(), now.date())
        when = f'{day}, {say_time(entry.start)}'
        if not entry.reminder:
            when += f' to {say_time(entry.start + timedelta(minutes=entry.minutes))}'
        if entry.repeat:
            when += f', starting {say_day(entry.start.date(), now.date())}'
    return f'{entry.title}, {when}' + (f', at {entry.place}' if entry.place else '')
