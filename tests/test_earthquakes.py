"""Spoken earthquake answers: sample feeds only, never the network."""
import asyncio
import json
from types import SimpleNamespace

import pytest

from ultron.control.earthquakes import Earthquakes, QuakeRequest, parse_feed, quake_request
from ultron.control.reply_delivery import IntentInbox

NOW = 1_800_000_000


def event(mag, place, hours_ago=1.0, **properties):
    return {'id': f'{mag}{place}', 'properties': {
        'mag': mag, 'place': place, 'time': (NOW - hours_ago * 3600) * 1000, 'type': 'earthquake', **properties}}


def feed(*events, age=60):
    return {'metadata': {'generated': (NOW - age) * 1000}, 'features': list(events)}


def service(payload, clock=lambda: NOW):
    return Earthquakes(download=lambda period: payload, clock=clock)


@pytest.mark.parametrize('text,expected', [
    ('Any earthquakes today?', QuakeRequest()),
    ('Hey Ultron, are there any earthquakes?', QuakeRequest()),
    ('Were there earthquakes this week', QuakeRequest('week')),
    ('Was there an earthquake in Japan?', QuakeRequest('day', 'japan')),
    ('Have there been any big earthquakes in New Zealand in the last week?', QuakeRequest('week', 'new zealand')),
    ("What's the biggest earthquake this month?", QuakeRequest('month', None, True)),
    ('Tell me about the strongest quake near Papua New Guinea in the past 30 days', QuakeRequest('month', 'papua new guinea', True)),
    ('Show me the latest earthquakes, please', QuakeRequest()),
    ('Earthquake news', QuakeRequest()),
])
def test_requests(text, expected):
    assert quake_request(text) == expected


@pytest.mark.parametrize('text', [
    'What causes earthquakes?', 'Search YouTube for the biggest earthquake', 'Open earthquake.txt',
    'What was the biggest earthquake in history ever recorded by scientists and why',
    'Any earthquakes today and open Spotify', 'Play Earthquake by Labrinth', 'What time is it?', '', None,
])
def test_other_requests_are_left_alone(text):
    assert quake_request(text) is None


def test_reply_counts_and_reads_well_aloud():
    reply = service(feed(event(4.6, '12 km SSW of Hihifo, Tonga', 3), event(6.25, '40 km E of Miyako, Japan', 2),
                         )).reply(QuakeRequest())
    assert reply == ('2 earthquakes of magnitude 2.5 or more in the past 24 hours. The strongest was '
                     'magnitude 6.2, 40 kilometres east of Miyako, Japan, 2 hours ago.')


def test_place_and_none_found():
    quakes = service(feed(event(4.6, '12 km SSW of Hihifo, Tonga'), event(3.1, '5 km N of Ridgecrest, CA', 0.5)))
    assert quakes.reply(QuakeRequest('day', 'tonga')).startswith('One earthquake of magnitude 2.5 or more with Tonga')
    assert 'south-south-west' in quakes.reply(QuakeRequest('day', 'tonga'))
    assert '30 minutes ago' in quakes.reply(QuakeRequest('day', 'california'))
    assert quakes.reply(QuakeRequest('day', 'japan')) == (
        'The US Geological Survey lists no earthquakes of magnitude 2.5 or more with Japan in the location '
        'in the past 24 hours.')


@pytest.mark.parametrize('place', ['me', 'my area', 'europe', 'usa'])
def test_areas_the_survey_does_not_name_are_not_reported_as_quiet(place):
    quakes = Earthquakes(download=lambda period: pytest.fail('should not download'))
    assert "can't check that area" in quakes.reply(QuakeRequest('day', place))


def test_non_earthquakes_and_unknown_magnitudes_are_skipped():
    rows, _ = parse_feed(feed(event(3.0, 'A'), event(3.5, 'B', type='quarry blast'), event(None, 'C'), event(2.0, 'D')))
    assert [row['place'] for row in rows] == ['A']


@pytest.mark.parametrize('payload', [
    None, [], {}, {'features': []}, {'metadata': {'generated': NOW}, 'features': [None]},
    feed(event('5', 'A')), feed(event(11, 'A')), feed(event(float('nan'), 'A')),
])
def test_malformed_feed_is_refused_whole(payload):
    with pytest.raises(ValueError):
        parse_feed(payload)


def test_last_good_data_is_kept_with_its_age_when_the_feed_fails():
    state = {'now': NOW, 'payload': feed(event(5.0, 'Chile'))}
    quakes = Earthquakes(download=lambda period: state['payload'], clock=lambda: state['now'])
    assert 'could not reach' not in quakes.reply(QuakeRequest())
    state.update(now=NOW + 7200, payload={'broken': True})
    reply = quakes.reply(QuakeRequest())
    assert 'Chile' in reply and 'could not reach the survey just now; this data is 2 hours old' in reply


def test_no_data_at_all_never_claims_no_earthquakes():
    def offline(period):
        raise OSError('offline')
    assert Earthquakes(download=offline).reply(QuakeRequest()) == (
        "I can't reach the US Geological Survey right now, so I don't know.")


def test_old_feed_says_so():
    assert 'This data is 3 hours old.' in service(feed(event(5.0, 'Chile'), age=3 * 3600)).reply(QuakeRequest())


def test_repeat_question_reuses_the_download():
    calls = []
    quakes = Earthquakes(download=lambda period: calls.append(period) or feed(), clock=lambda: NOW)
    quakes.reply(QuakeRequest())
    quakes.reply(QuakeRequest('day', 'japan'))
    quakes.reply(QuakeRequest('week'))
    assert calls == ['day', 'week']


def test_slow_download_does_not_block_other_requests():
    async def run():
        import threading
        release, sent = threading.Event(), []

        async def publish(subject, payload):
            sent.append((subject, json.loads(payload)))

        def slow(period):
            release.wait(5)
            return feed(event(5.0, 'Chile'))

        inbox = IntentInbox(SimpleNamespace(), SimpleNamespace(publish=publish), None, lambda prompt: None)
        inbox.earthquakes = Earthquakes(download=slow, clock=lambda: NOW)

        def message(prompt):
            return SimpleNamespace(data=json.dumps({'prompt': prompt, 'requestId': prompt}).encode())

        await inbox.receive(message('any earthquakes today'))
        await inbox.receive(message('stop speaking'))
        assert [subject for subject, _ in sent] == ['ultron.voice.cancel', 'ultron.voice']
        release.set()
        await asyncio.gather(*inbox.lookups)
        assert 'Chile' in sent[-1][1]['speech'] and sent[-1][1]['requestId'] == 'any earthquakes today'
        assert inbox.pending.empty()
    asyncio.run(run())
