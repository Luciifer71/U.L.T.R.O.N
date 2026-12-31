"""Understanding events and reminders: every day and time is worked out by fixed rules."""
from datetime import date, datetime, timedelta

import pytest

from ultron.control import schedule
from ultron.control.schedule import Cancel, Entry, Listing, Question, understand

NOW = datetime(2026, 12, 30, 14, 20, 35)  # a Wednesday


def ask(prompt, now=NOW, **kwargs):
    return understand(prompt, now, **kwargs)


@pytest.mark.parametrize('prompt,title,start,minutes,place', [
    ('Schedule a dentist appointment on 5 January at 4 PM for 30 minutes at City Clinic.',
     'dentist appointment', (2027, 1, 5, 16), 30, 'City Clinic'),
    ('Hey Ultron, schedule a meeting with Rohan tomorrow from 3 to 4:30 pm', 'meeting with Rohan', (2026, 12, 31, 15), 90, ''),
    ('Add a physics test on January 12th at 9 am to my calendar', 'physics test', (2027, 1, 12, 9), 60, ''),
    ('Add physics test to my Google calendar on Friday at 9 in the morning', 'physics test', (2027, 1, 1, 9), 60, ''),
    ('Keep a Google calendar event for project review on the 4th at 11', 'project review', (2027, 1, 4, 11), 60, ''),
    ("I've got a haircut tomorrow at 5 pm, add it to my calendar", 'haircut', (2026, 12, 31, 17), 60, ''),
    ('Create an event called Movie Night on Saturday at 8 pm at Priya\u2019s house for 3 hours',
     'Movie Night', (2027, 1, 2, 20), 180, "Priya's house"),
    ('Schedule lunch in Room 4 tomorrow at noon', 'lunch', (2026, 12, 31, 12), 60, 'Room 4'),
    ('Set up a meeting on Tuesday 5 January at half past 4 PM', 'meeting', (2027, 1, 5, 16, 30), 60, ''),
    ('Schedule gym at 18:30', 'gym', (2026, 12, 30, 18, 30), 60, ''),
    ('Schedule a flight on 2027-03-04 at 6 am for an hour and a half', 'flight', (2027, 3, 4, 6), 90, ''),
    ('Schedule a call from 11 pm to 1 am', 'call', (2026, 12, 30, 23), 120, ''),
    ('Schedule a Google Calendar event called Launch on January 10 at 5 p.m.', 'Launch', (2027, 1, 10, 17), 60, ''),
    ('Schedule yoga tomorrow 7 to 8 am', 'yoga', (2026, 12, 31, 7), 60, ''),
])
def test_events(prompt, title, start, minutes, place):
    assert ask(prompt) == Entry(title, datetime(*start), minutes, place)


@pytest.mark.parametrize('prompt,title,start', [
    ('Remind me to call mum at 5', 'call mum', (2026, 12, 30, 17)),           # the next 5 o'clock
    ('Remind me to call mum at 2', 'call mum', (2026, 12, 31, 2)),
    ('Remind me at 2 PM to call mum', 'call mum', (2026, 12, 31, 14)),        # already passed today
    ('Remind me tomorrow at 5 to call mum', 'call mum', (2026, 12, 31, 17)),
    ('Remind me tomorrow at 8 to call mum', 'call mum', (2026, 12, 31, 8)),
    ('Remind me tomorrow evening at 8 to call mum', 'call mum', (2026, 12, 31, 20)),
    ('Remind me to sleep tonight at 11', 'sleep', (2026, 12, 30, 23)),
    ('Remind me to take my pill tonight at 1', 'take my pill', (2026, 12, 31, 1)),
    ('Remind me to take my pill at midnight', 'take my pill', (2026, 12, 31, 0)),
    ('Remind me this evening at 7 to water the plants', 'water the plants', (2026, 12, 30, 19)),
    ('Remind me about my calendar meeting tomorrow at 3', 'my calendar meeting', (2026, 12, 31, 15)),
    ('Remind me to open Spotify at 6', 'open Spotify', (2026, 12, 30, 18)),
    ('Set a reminder for my exam on 29 February at 9 am', 'my exam', (2028, 2, 29, 9)),
    ('Remember to buy milk tomorrow at quarter to 6 pm', 'buy milk', (2026, 12, 31, 17, 45)),
    ('Remind me to pay 500 rupees to Sam at 6 pm', 'pay 500 rupees to Sam', (2026, 12, 30, 18)),
    ('Remind me in 3 days at 4 pm to return the book', 'return the book', (2027, 1, 2, 16)),
    ('Remind me to call mum at five thirty', 'call mum', (2026, 12, 30, 17, 30)),
    ('Remind me to call mum at 5 45 pm', 'call mum', (2026, 12, 30, 17, 45)),
    ('Remind me to read chapter 5 at 7 pm', 'read chapter 5', (2026, 12, 30, 19)),
    ('Remind me to meet April on Friday at 4 pm', 'meet April', (2027, 1, 1, 16)),
    ('Remind me on Wednesday at 5 pm to call mum', 'call mum', (2027, 1, 6, 17)),
])
def test_reminders(prompt, title, start):
    assert ask(prompt) == Entry(title, datetime(*start), schedule.REMINDER_MINUTES, reminder=True)


@pytest.mark.parametrize('words,wait', [
    ('in 10 minutes', 10), ('in half an hour', 30), ('in an hour', 60), ('in two hours', 120), ('in an hour and a half', 90),
])
def test_after_a_while(words, wait):
    entry = ask(f'Remind me {words} to check the oven')
    assert entry.title == 'check the oven'
    assert timedelta(0) <= NOW + timedelta(minutes=wait) - entry.start < timedelta(minutes=1)


@pytest.mark.parametrize('prompt,repeat,start', [
    ('Remind me every Monday at 8 to take my sports kit', 'MO', (2027, 1, 4, 8)),
    ('Remind me every day at 9 pm to journal', 'DAILY', (2026, 12, 30, 21)),
    ('Remind me every day at 7 am to journal', 'DAILY', (2026, 12, 31, 7)),
    ('Schedule standup every weekday at 10 am', 'MO,TU,WE,TH,FR', (2026, 12, 31, 10)),
    ('Schedule tennis every Tuesday and Friday at 5 pm', 'TU,FR', (2027, 1, 1, 17)),
    ('Schedule tennis on Saturdays at 5 pm', 'SA', (2027, 1, 2, 17)),
])
def test_repeating(prompt, repeat, start):
    entry = ask(prompt)
    assert (entry.repeat, entry.start) == (repeat, datetime(*start))


def test_all_day():
    assert ask("Add Mum's birthday on 5 March all day to my calendar") == Entry("Mum's birthday", date(2027, 3, 5), 1440)


@pytest.mark.parametrize('prompt,part', [
    ('Remind me to buy milk', 'When'), ('Remember to buy milk', 'When'),
    ('Schedule a dentist appointment on 5 January', 'what time'),
    ('Remind me tomorrow morning to buy milk', 'what time'),
    ('Remind me to call mum at 5 and at 7', 'more than one'),
    ('Remind me on Monday and on Tuesday at 5 to call mum', 'more than one'),
    ('Schedule a test on 30 February at 9 am', 'does not exist'),
    ('Schedule a test on Monday 5 January at 9 am', 'is a Tuesday'),
    ('Schedule a test on 5 January 2026 at 9 am', 'already passed'),
    ('Remind me today at 9 am to call mum', 'already passed'),
    ('Remind me to call mum next Friday at 5', 'Friday 1 January 2027 or Friday 8 January 2027'),
    ('Schedule a test on 5/1 at 9 am', "didn't understand"),
    ('Remind me next week at 5 to call mum', "didn't understand"),
    ('Remind me every month at 5 pm to pay rent', "didn't understand"),
    ('Remind me to drink water every hour', "didn't understand"),
    ('Remind me two days before my exam to study', "didn't understand"),
    ('Schedule a meeting tomorrow at 5 pm with a reminder 10 minutes before', "didn't understand"),
    ('Schedule a meeting tomorrow at 5 pm GMT', "didn't understand"),
    ('Remind me to take medicine at 8 am and 8 pm', 'more than one'),
    ('Cancel all my reminders', 'one at a time'),
    ('Remind me to call mum at 25:00', ''),
    ('Schedule a trip on Friday at 5 pm for 3 days', "didn't understand"),
    ('Remind me tomorrow at 5', 'What is it for'),
])
def test_asks_instead_of_guessing(prompt, part):
    answer = ask(prompt)
    assert isinstance(answer, Question) and part in answer.text


@pytest.mark.parametrize('first,answer,start', [
    ('Remind me to buy milk', 'Tomorrow at 5 PM.', (2026, 12, 31, 17)),
    ('Remind me to buy milk', 'in 2 hours', (2026, 12, 30, 16, 20)),
    ('Schedule a dentist appointment on 5 January', 'at 4 pm', (2027, 1, 5, 16)),
    ('Remind me to call mum next Friday at 5', 'Friday 8 January', (2027, 1, 8, 17)),
    ('Remind me today at 9 am to call mum', 'tomorrow at 9 am', (2026, 12, 31, 9)),
])
def test_an_answer_completes_the_request(first, answer, start):
    question = ask(first)
    entry = ask(answer, so_far=question.so_far)
    assert entry.start == datetime(*start) and entry.title in ('buy milk', 'dentist appointment', 'call mum')


def test_another_request_is_not_taken_for_an_answer():
    assert ask('What time is it?', so_far='Remind me to buy milk') is None
    assert ask('Open Notepad', so_far='Remind me to buy milk') is None


@pytest.mark.parametrize('prompt', [
    'Remind me what a pointer is', "Don't remind me to buy milk", 'How do I schedule an event in Google Calendar?',
    'What is a calendar?', 'Schedule a shutdown at 10 pm', 'Check my calendar', 'Cancel', 'Cancel speech', 'Stop',
    'Add two and three', 'Make a note to buy milk', 'Create a folder', 'Set the volume to 40', 'Show me the news',
    'Play the reminder song', 'What do I have to do to win?', 'Delete the file report', 'Remember that my exam is on Friday',
    'What is on YouTube?', 'Make a meeting summary', 'Create a meeting agenda document', 'Add event listener code', 'Open calendar', 'Tell me about today', None, '',
])
def test_other_requests_are_left_alone(prompt):
    assert ask(prompt) is None


@pytest.mark.parametrize('prompt,first,last', [
    ("What's on my schedule tomorrow?", (2026, 12, 31), (2026, 12, 31)),
    ("What's on my calendar today", (2026, 12, 30), (2026, 12, 30)),
    ('What do I have on Friday?', (2027, 1, 1), (2027, 1, 1)),
    ('Show my schedule for this week', (2026, 12, 30), (2027, 1, 3)),
    ("What's on my schedule for 5 January?", (2027, 1, 5), (2027, 1, 5)),
])
def test_listing(prompt, first, last):
    listing = ask(prompt)
    assert (listing.first, listing.last) == (date(*first), date(*last))


def test_reminder_list_and_cancelling():
    assert isinstance(ask('What are my reminders?'), Listing)
    assert ask('Cancel that') == ask('Undo that.') == Cancel()
    assert ask('Cancel my dentist appointment') == Cancel('dentist appointment')
    assert ask('Delete haircut from my calendar') == Cancel('haircut')
    assert ask('Cancel number two') == Cancel(number=2)
    assert ask('Cancel my mum reminder') == Cancel('mum reminder')


def test_the_words_said_back():
    def said(prompt):
        return schedule.say(ask(prompt), NOW)
    assert said('Schedule a dentist appointment on 5 January at 4 PM for 30 minutes at City Clinic') == (
        'dentist appointment, Tuesday 5 January 2027, 4 PM to 4:30 PM, at City Clinic')
    assert said('Remind me to call mum at 5') == 'call mum, Wednesday 30 December, 5 PM'
    assert said('Schedule tennis every Tuesday and Friday at 5 pm') == (
        'tennis, every Tuesday and Friday, 5 PM to 6 PM, starting Friday 1 January 2027')
    assert said("Add Mum's birthday on 5 March all day to my calendar") == "Mum's birthday, Friday 5 March 2027, all day"


def test_every_day_of_two_years_and_every_hour_come_back_exactly():
    for number in range(1, 730):
        day = NOW.date() + timedelta(days=number)
        hour = number % 24
        spoken = f'{day.day} {schedule.MONTHS[day.month - 1]} {day.year} at {hour % 12 or 12} {"am" if hour < 12 else "pm"}'
        assert ask(f'Schedule a test on {spoken}').start == datetime(day.year, day.month, day.day, hour), spoken
