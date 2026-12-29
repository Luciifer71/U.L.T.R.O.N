"""Spoken earthquake answers from the public USGS feed: no key, no model.

"Any earthquakes today?", "biggest earthquake this week", "any earthquakes in
Japan?". The idea and the checking rules (reject a malformed snapshot whole,
keep the last good one, always say when data is old) come from God's Eye View
(github.com/bilawalsidhu/gods-eye-view, MIT); this is an independent
implementation. Only the feed's name is requested: the user's words never
leave the computer.
"""
from dataclasses import dataclass
import json
import math
import re
import time
from urllib.request import Request, urlopen

FEED = 'https://earthquake.usgs.gov/earthquakes/feed/v1.0/summary/2.5_{}.geojson'
PERIODS = {'day': 'past 24 hours', 'week': 'past 7 days', 'month': 'past 30 days'}
MIN_MAGNITUDE = 2.5
TIMEOUT_SEC = 8
MAX_BYTES = 10_000_000
REUSE_SEC = 60  # USGS refreshes its feeds about once a minute
OLD_SEC = 15 * 60  # older than this is said out loud

_WHEN = (
    ('month', r'(?:this month|(?:in|over|for) the (?:last|past) (?:month|30 days))'),
    ('week', r'(?:this week|(?:in|over|for) the (?:last|past) (?:week|7 days|seven days))'),
    ('day', r'(?:today|right now|recently|lately|(?:in|over|for) the (?:last|past) (?:day|24 hours))'),
)
_KIND = r'(?:(?:big|major|strong|large|recent|new|latest) )?(?:earthquakes?|quakes?)'
_PLACE = r"(?: (?:in|near|around) (?:the )?(?P<place>[a-z][a-z'-]*(?: [a-z][a-z'-]*){0,3}))?"
_ANY = re.compile(rf"(?:(?:(?:are|were|was|is) there|(?:have|has) there been) (?:any |an )?|any ){_KIND}{_PLACE}")
_LIST = re.compile(rf"(?:(?:tell me|show me|give me|what are|check) )?(?:about )?(?:the )?"
                   rf"(?:(?:latest|recent) (?:earthquakes?|quakes?)|earthquake (?:updates?|news|report)){_PLACE}")
_BIGGEST = re.compile(rf"(?:(?:what was|what is|what's|tell me|tell me about) )?(?:the )?"
                      rf"(?:biggest|strongest|largest) (?:earthquake|quake){_PLACE}")
# USGS writes some places in a short form.
_ALIASES = {'california': ('california', 'ca'), 'uk': ('uk', 'united kingdom')}
# USGS names a town plus a country or US state, so these can never be matched honestly.
_NOT_NAMED = {'usa', 'us', 'america', 'united states', 'europe', 'asia', 'africa', 'north america', 'south america',
              'the world', 'world', 'here', 'me'}
_POINTS = {'N': 'north', 'E': 'east', 'S': 'south', 'W': 'west'}


@dataclass(frozen=True)
class QuakeRequest:
    period: str = 'day'
    place: str | None = None
    biggest: bool = False


def quake_request(prompt):
    """A QuakeRequest when the whole prompt asks for recent earthquakes, else None."""
    if not isinstance(prompt, str) or len(prompt) > 200:
        return None
    text = re.sub(r"[^a-z0-9'-]+", ' ', prompt.lower().replace('’', "'")).strip()
    text = re.sub(r'^(?:(?:hey|hello|okay|ok|please|ultron|can you|could you) )+', '', text)
    text = re.sub(r' please$', '', text)
    period = 'day'
    for name, pattern in _WHEN:
        text, found = re.subn(rf'\b{pattern}\b', ' ', text)
        if found:
            period = name
            break
    text = ' '.join(text.split())
    for pattern in (_ANY, _LIST, _BIGGEST):
        match = pattern.fullmatch(text)
        if match:
            return QuakeRequest(period, match['place'], pattern is _BIGGEST)
    return None


def _finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def parse_feed(payload):
    """(rows, generated_seconds). Raises ValueError for a malformed feed, so it never replaces a good one."""
    if not isinstance(payload, dict) or not isinstance(payload.get('features'), list):
        raise ValueError('not a USGS feed')
    generated = (payload.get('metadata') or {}).get('generated')
    if not _finite(generated):
        raise ValueError('feed has no time')
    rows = {}
    for index, feature in enumerate(payload['features']):
        properties = feature.get('properties') if isinstance(feature, dict) else None
        if not isinstance(properties, dict):
            raise ValueError('malformed event')
        magnitude, when, place = properties.get('mag'), properties.get('time'), properties.get('place')
        if magnitude is not None and (not _finite(magnitude) or magnitude > 10):
            raise ValueError('malformed magnitude')
        # The feed also lists quarry blasts and explosions.
        if properties.get('type', 'earthquake') != 'earthquake' or magnitude is None or magnitude < MIN_MAGNITUDE:
            continue
        rows[feature.get('id') or index] = {
            'mag': float(magnitude), 'place': place if isinstance(place, str) else None,
            'time': when / 1000 if _finite(when) else None}
    return list(rows.values()), generated / 1000


def _download(period):
    request = Request(FEED.format(period), headers={'User-Agent': 'desktop-assistant'})
    with urlopen(request, timeout=TIMEOUT_SEC) as response:
        data = response.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError('feed too large')
    return json.loads(data)


def _ago(seconds):
    minutes = max(1, round(seconds / 60))
    for size, unit in ((1440, 'day'), (60, 'hour'), (1, 'minute')):
        if minutes >= size:
            count = round(minutes / size)
            return f"{count} {unit}{'' if count == 1 else 's'}"


def _speakable(place):
    """'12 km SSW of Hihifo, Tonga' reads badly aloud: spell out the unit and direction."""
    def words(match):
        return f"{match[1]} kilometres {'-'.join(_POINTS[point] for point in match[2])} of"
    return re.sub(r'^(\d+) km ([NESW]{1,3}) of', words, place)


class Earthquakes:
    def __init__(self, download=_download, clock=time.time):
        self.download, self.clock = download, clock
        self.good = {}  # period -> (rows, generated, fetched)

    def _snapshot(self, period):
        """(rows, generated, reached): the current feed, or the last good one if USGS is unreachable."""
        saved = self.good.get(period)
        if saved and 0 <= self.clock() - saved[2] < REUSE_SEC:
            return saved[0], saved[1], True
        try:
            rows, generated = parse_feed(self.download(period))
        except Exception as error:  # offline, HTTP error or a bad feed: all mean "no new data"
            print(f'[EARTHQUAKES] feed unavailable: {type(error).__name__}', flush=True)
            if not saved:
                raise
            return saved[0], saved[1], False
        self.good[period] = (rows, generated, self.clock())
        return rows, generated, True

    def reply(self, request):
        """The spoken answer. Blocking: call it from a worker thread."""
        if request.place and (request.place in _NOT_NAMED or request.place.startswith('my ')):
            return ('The US Geological Survey lists earthquakes by town and country or US state, '
                    "so I can't check that area. Try a country, such as Japan.")
        try:
            rows, generated, reached = self._snapshot(request.period)
        except Exception:
            return "I can't reach the US Geological Survey right now, so I don't know."
        now = self.clock()
        age = now - generated
        caveat = ''
        if not reached:
            caveat = f' I could not reach the survey just now; this data is {_ago(age)} old.'
        elif age > OLD_SEC:
            caveat = f' This data is {_ago(age)} old.'
        period, where = PERIODS[request.period], ''
        if request.place:
            names = _ALIASES.get(request.place, (request.place,))
            rows = [row for row in rows if row['place'] and any(
                re.search(rf'\b{re.escape(name)}\b', row['place'], re.I) for name in names)]
            where = f' with {request.place.title()} in the location'
        if not rows:
            return (f'The US Geological Survey lists no earthquakes of magnitude {MIN_MAGNITUDE} or more'
                    f'{where} in the {period}.{caveat}')
        top = max(rows, key=lambda row: row['mag'])
        detail = f"magnitude {top['mag']:.1f}"
        if top['place']:
            detail += f", {_speakable(top['place'])}"
        if top['time'] is not None:
            detail += f", {_ago(now - top['time'])} ago"
        if request.biggest:
            return f'The strongest earthquake{where} in the {period} was {detail}.{caveat}'
        if len(rows) == 1:
            return f'One earthquake of magnitude {MIN_MAGNITUDE} or more{where} in the {period}: {detail}.{caveat}'
        return (f'{len(rows)} earthquakes of magnitude {MIN_MAGNITUDE} or more{where} in the {period}. '
                f'The strongest was {detail}.{caveat}')
