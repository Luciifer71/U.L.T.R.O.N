"""Saved facts: instant phrases, background learning from the user's own words, and forgetting."""
import asyncio
import json
from types import SimpleNamespace

import pytest

from ultron.control import user_facts
from ultron.core import memory_db


@pytest.fixture(autouse=True)
def database(monkeypatch, tmp_path):
    monkeypatch.setattr(memory_db, 'DB_PATH', tmp_path / 'memory.db')
    monkeypatch.delenv('ULTRON_LEARN', raising=False)
    memory_db.init_memory_db()


def facts():
    return {fact['key']: fact['value'] for fact in memory_db.get_all_facts()}


def learn(*replies, error=None):
    """Run one learning pass with a stand-in model; returns the message texts it was shown."""
    shown, replies = [], iter(replies)

    async def ask(messages):
        shown.append(messages[-1]['content'])
        if error:
            raise error
        return json.dumps({'facts': [{'about': about, 'detail': detail} for about, detail in next(replies, [])]})
    asyncio.run(user_facts.learn(ask, lambda: None))
    return shown


# ------------------------------------------------------------- instant phrases

@pytest.mark.parametrize('prompt,key,value', [
    ('Remember that my favorite game is Halo.', 'favourite game', 'Halo'),
    ('Hey Ultron, please remember my sister is called Ana', 'sister', 'called Ana'),
    ('My name is Sam', 'name', 'Sam'),
    ("My name's Sam.", 'name', 'Sam'),
    ('My favourite game is Halo!', 'favourite game', 'Halo'),
    ('Remember that I open the gym at 6', 'i open the gym at 6', 'I open the gym at 6'),
    ("Remember I'm allergic to peanuts", "i'm allergic to peanuts", "I'm allergic to peanuts"),
    ('Remember that my wife said my dog is too loud', 'my wife said my dog is too loud',
     'my wife said my dog is too loud'),
    ('Remember that my exams are on Friday and Monday', 'exams', 'on Friday and Monday'),
])
def test_clear_phrases_are_saved_at_once(prompt, key, value):
    assert value in user_facts.memory_reply(prompt)
    assert facts() == {key: value}


@pytest.mark.parametrize('prompt', [
    'Do you remember my name?', 'Remember when we met?', 'Remember what I said', 'What is my favourite game?',
    'Is my name Sam?', 'My name is Sam and open Spotify', 'Remember that my name is Sam and then open Spotify',
    'Forget it', 'Forget about it', 'Open Notepad', 'My favourite game is what?', 'Forget I said that',
    'My name is Sam, tell me a joke', 'I have an exam on Friday',
])
def test_other_requests_are_left_alone(prompt):
    assert user_facts.memory_reply(prompt) is None
    assert facts() == {}


def test_a_new_value_replaces_the_old_one():
    user_facts.memory_reply('My favourite game is Halo')
    user_facts.memory_reply('Remember that my favorite game is Celeste')
    assert facts() == {'favourite game': 'Celeste'}


def test_reminders_and_secrets_are_declined():
    assert user_facts.memory_reply('Remember to buy milk') is None  # a reminder; see schedule.py
    assert 'password' in user_facts.memory_reply('Remember that my wifi password is hunter2')
    assert facts() == {}


def test_listing_and_searching():
    assert "don't have anything" in user_facts.memory_reply('What do you remember about me?')
    user_facts.memory_reply('My name is Sam')
    user_facts.memory_reply('Remember that I like tea')
    reply = user_facts.memory_reply('What do you know about me?')
    assert 'name: Sam' in reply and 'I like tea' in reply and 'i like tea' not in reply
    assert user_facts.memory_reply('What do you remember about my name?').count(':') == 2


def test_forgetting_one_fact():
    memory_db.save_fact('chemistry exam', 'Friday')
    memory_db.save_fact('physics exam', 'Monday')
    assert 'more than one' in user_facts.memory_reply('Forget my exam')
    assert len(facts()) == 2
    assert 'chemistry exam' in user_facts.memory_reply('Forget my chemistry exam')
    assert facts() == {'physics exam': 'Monday'}
    assert 'nothing' in user_facts.memory_reply('Forget my dog')
    assert 'one thing at a time' in user_facts.memory_reply('Forget everything about me')
    assert facts() == {'physics exam': 'Monday'}


# --------------------------------------------------------- learning while quiet

def test_learns_from_ordinary_messages_once():
    memory_db.log_chat('user', "I've got a chemistry exam on Friday, so explain moles to me.")
    memory_db.log_chat('assistant', 'I like cheese.')
    shown = learn([('chemistry exam', 'Friday')])
    assert list(facts().values()) == ["I've got a chemistry exam on Friday"]
    assert len(shown) == 1 and 'cheese' not in shown[0]  # only the user's own words
    assert learn([('x', 'Friday')]) == []


def test_messages_without_personal_words_never_reach_the_model():
    for text in ('What time is it in Tokyo?', 'Why is the sky blue?', 'Yes'):
        memory_db.log_chat('user', text)
    assert learn() == []


def test_secrets_never_reach_the_model():
    memory_db.log_chat('user', 'My email password is hunter2')
    memory_db.log_chat('user', 'My PIN is 1234')
    assert learn() == []


@pytest.mark.parametrize('message,fact', [
    ('My dog is lovely', ('dog', 'called Rex')),               # never said
    ('My dog is lovely', ('', 'lovely')),
    ('My dog ' + 'x ' * 200 + 'is lovely', ('dog', 'lovely')),  # too long to keep
    ('My dog is lovely', ('dog', ['lovely'])),
    ('My dog is lovely', ('dog', 'is')),                       # says nothing
])
def test_invented_or_empty_facts_are_rejected(message, fact):
    memory_db.log_chat('user', message)
    learn([fact])
    assert facts() == {}


@pytest.mark.parametrize('message,quote,saved', [
    # Qwen3 8B really labelled the first one "allergy", as if it were the user's own.
    ('My friend Rohan is allergic to nuts', 'allergic to nuts', 'My friend Rohan is allergic to nuts'),
    ('My friend Rohan, who lives in Pune, is allergic to nuts', 'nuts',
     'My friend Rohan, who lives in Pune, is allergic to nuts'),
    ("I don't like mushrooms", 'mushrooms', "I don't like mushrooms"),
    ('I no longer play Valorant, I switched to Celeste.', 'Celeste', 'I switched to Celeste'),
    ("It's late. I've got a test on Friday, so explain moles", 'Friday', "I've got a test on Friday"),
    ('Friday is my exam!', 'Friday', 'Friday is my exam'),
    ('We moved to Mumbai last year.', 'Mumbai', 'We moved to Mumbai last year'),
])
def test_the_whole_statement_is_kept(message, quote, saved):
    memory_db.log_chat('user', message)
    learn([('label', quote)])
    assert list(facts().values()) == [saved]


def test_pieces_of_one_statement_are_saved_once():
    memory_db.log_chat('user', 'My brother Arjun is coming home tomorrow')
    learn([('brother', 'Arjun'), ('arrival', 'tomorrow'), ('arrival day', 'tomorrow')])
    assert list(facts().values()) == ['My brother Arjun is coming home tomorrow']


@pytest.mark.parametrize('answer', ['', 'no facts', '{"facts": [', '[]', '{"facts": "none"}', '{"facts": [1]}'])
def test_a_bad_answer_saves_nothing_and_is_not_retried(answer):
    memory_db.log_chat('user', 'My dog is lovely')

    async def ask(messages):
        return answer
    asyncio.run(user_facts.learn(ask, lambda: None))
    assert facts() == {} and learn([('dog', 'lovely')]) == []


def test_messages_wait_when_the_model_fails():
    memory_db.log_chat('user', 'My dog is lovely')
    with pytest.raises(RuntimeError):
        learn(error=RuntimeError('model down'))
    assert len(learn([('dog', 'lovely')])) == 1
    assert list(facts().values()) == ['My dog is lovely']


def test_learned_facts_add_up_and_the_latest_statement_comes_last():
    memory_db.log_chat('user', 'I think my favourite game is Halo these days')
    with memory_db.get_db_connection() as conn:
        conn.execute("UPDATE chat_logs SET timestamp = datetime('now', '-1 hour')")
    user_facts.memory_reply('My favourite game is Celeste')
    learn([('favourite game', 'Halo')])
    section = user_facts.prompt_section(user_facts.split_facts()[0])
    assert section.index('Halo') < section.index('Celeste')


def test_the_same_loose_label_never_replaces_another_fact():
    memory_db.log_chat('user', 'I hate coriander')
    learn([('dislike', 'coriander')])
    memory_db.log_chat('user', 'I hate cricket')
    memory_db.log_chat('user', 'I hate coriander')
    learn([('dislike', 'cricket'), ('dislike', 'coriander')])
    assert sorted(facts().values()) == ['I hate coriander', 'I hate cricket']
    assert 'more than one' in user_facts.memory_reply('Forget my dislike')
    assert 'coriander' in user_facts.memory_reply('What do you remember about my dislikes?')


def test_a_forgotten_fact_is_not_learned_again_from_waiting_messages():
    memory_db.log_chat('user', "I've got a chemistry exam on Friday")
    memory_db.log_chat('user', 'My dog is lovely')
    memory_db.log_chat('user', 'Forget my exam')
    shown = learn([('dog', 'lovely')])
    assert len(shown) == 1 and 'exam' not in shown[0]
    assert list(facts().values()) == ['My dog is lovely']


def test_forgetting_covers_what_is_still_waiting():
    """Nothing is saved yet, but the message is in the log: the reply must not claim there was nothing."""
    memory_db.log_chat('user', "I've got a chemistry exam on Friday")
    memory_db.log_chat('user', 'Forget my exam')
    assert "won't save" in user_facts.memory_reply('Forget my exam')


def test_old_chat_from_before_this_feature_is_not_read():
    with memory_db.get_db_connection() as conn:
        conn.execute('DROP TABLE learning')
        conn.execute("INSERT INTO chat_logs (role, content) VALUES ('user', 'My dog is lovely')")
    memory_db.init_memory_db()
    assert learn([('dog', 'lovely')]) == []


def test_many_messages_are_split_into_small_requests():
    for number in range(60):
        memory_db.log_chat('user', f'My locker number {number} is ' + 'really ' * 20 + 'far away')
    shown = learn()
    assert len(shown) > 1 and all(len(text) < 4000 for text in shown)
    assert sum(text.count('locker') for text in shown) == 60


# ------------------------------------------------------------ what the model sees

def test_prompt_section_is_bounded_and_older_facts_come_when_mentioned():
    memory_db.save_fact('cat', 'called Tom', said_at='2020-01-01 10:00:00')
    for number in range(60):
        memory_db.save_fact(f'locker {number}', 'somewhere far away in the building')
    shown, older = user_facts.split_facts()
    section = user_facts.prompt_section(shown)
    assert len(section) < user_facts.PROMPT_CHARS + 200
    assert 'Tom' not in section and 'locker 59' in section
    assert 'Tom' in user_facts.with_older_facts('What is my cat called?', older)
    assert user_facts.with_older_facts('Why is the sky blue?', older) == 'Why is the sky blue?'


def test_few_facts_leave_the_question_unchanged():
    memory_db.save_fact('cat', 'called Tom')
    assert user_facts.with_older_facts('What is my cat called?', user_facts.split_facts()[1]) == 'What is my cat called?'


def test_a_day_is_shown_with_the_date_it_was_said():
    memory_db.save_fact('exam', 'Friday', said_at='2026-12-30 12:00:00')
    memory_db.save_fact('name', 'Sam', said_at='2026-12-30 12:00:00')
    section = user_facts.prompt_section(user_facts.split_facts()[0])
    assert 'exam: Friday (said 2026-12-30)' in section and 'name: Sam\n' in section + '\n'


# ------------------------------------------------------------------- the timer

def test_learning_waits_for_quiet_and_stops_when_the_user_speaks():
    async def run():
        log = []

        async def work():
            log.append('start')
            try:
                await asyncio.sleep(5)
            except asyncio.CancelledError:
                log.append('stopped')
                raise
        timer = user_facts.WhenQuiet(work, delay=0.05)
        timer.start()
        await asyncio.sleep(0.02)
        timer.start()  # another request: the wait begins again
        await asyncio.sleep(0.04)
        assert log == []
        await asyncio.sleep(0.05)
        assert log == ['start']
        await timer.stop()
        assert log == ['start', 'stopped']
    asyncio.run(run())


def test_a_learning_error_is_contained(capsys):
    async def run():
        async def work():
            raise RuntimeError('secret words')
        timer = user_facts.WhenQuiet(work, delay=0)
        timer.start()
        await asyncio.sleep(0.02)
    asyncio.run(run())
    out = capsys.readouterr().out
    assert 'RuntimeError' in out and 'secret words' not in out


def test_switch_off(monkeypatch):
    monkeypatch.setenv('ULTRON_LEARN', '0')

    async def run():
        ran = []

        async def work():
            ran.append(1)
        timer = user_facts.WhenQuiet(work, delay=0)
        timer.start()
        await asyncio.sleep(0.02)
        return ran
    assert asyncio.run(run()) == []


# --------------------------------------------------- the brain, end to end

def run_brain(monkeypatch, script):
    """Run the brain's real main() with a fake bus and model."""
    brain_agent = pytest.importorskip('ultron.agents.brain_agent')
    published, handlers, calls = [], {}, []

    class Bus:
        is_connected = True

        async def connect(self, *args, **kwargs): pass
        async def flush(self): pass
        async def drain(self): pass
        async def close(self): pass

        async def subscribe(self, subject, cb): handlers[subject] = cb

        async def publish(self, subject, payload):
            if subject == 'ultron.voice':
                published.append(json.loads(payload)['text'])

    async def chat(self, on_text=None, **kwargs):
        calls.append(kwargs)
        if kwargs['diagnostic_phase'] == 'learn':
            if script.get('slow'):
                try:
                    await asyncio.sleep(30)
                except asyncio.CancelledError:
                    calls.append('cancelled')
                    raise
            return {'message': {'content': '{"facts": [{"about": "exam", "detail": "Friday"}]}'}}
        return {'message': {'content': 'Moles count particles.'}}

    async def ready(self): pass
    monkeypatch.setattr(brain_agent, 'NATS', Bus)
    monkeypatch.setattr(brain_agent.OllamaRuntime, 'chat', chat)
    monkeypatch.setattr(brain_agent.OllamaRuntime, 'wait_until_ready', ready)
    monkeypatch.setattr(user_facts, 'QUIET_SECONDS', 0.05)

    async def until(done):
        for _ in range(500):
            if done():
                return
            await asyncio.sleep(0.01)
        raise AssertionError('timed out')

    async def run():
        task = asyncio.create_task(brain_agent.main())
        await until(lambda: 'ultron.intent' in handlers)
        for step in script['say']:
            count = len(published)
            await handlers['ultron.intent'](SimpleNamespace(data=json.dumps({'prompt': step}).encode()))
            await until(lambda: len(published) > count)
            if script.get('wait_for'):
                await until(lambda: any(c != 'cancelled' and c['diagnostic_phase'] == script['wait_for'] for c in calls))
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    asyncio.run(run())
    return published, calls, brain_agent


def test_brain_learns_when_quiet_then_reloads_its_prompt(monkeypatch):
    _, calls, brain_agent = run_brain(monkeypatch, {
        'say': ['My exam is on Friday so explain moles'], 'wait_for': 'warm'})
    assert [call['diagnostic_phase'] for call in calls] == ['plan', 'learn', 'warm']
    _, learned, warm = calls
    assert 'tools' not in learned  # nothing said can start an action here
    assert list(facts().values()) == ['My exam is on Friday']
    assert '- My exam is on Friday (said ' in warm['messages'][0]['content']
    assert warm['tools'] is brain_agent.TOOLS and warm['options']['num_predict'] == 1


def test_brain_stops_learning_when_asked_something(monkeypatch):
    published, calls, _ = run_brain(monkeypatch, {
        'say': ['My exam is on Friday so explain moles', 'Why is the sky blue?'], 'wait_for': 'learn', 'slow': True})
    order = [call if call == 'cancelled' else call['diagnostic_phase'] for call in calls]
    assert len(published) == 2
    assert order[:4] == ['plan', 'learn', 'cancelled', 'plan']  # stopped before the answer, not after it
    assert facts() == {}


@pytest.mark.parametrize('prompt', [
    'Remember that I open the gym at 6', 'Remember that my email is on my card', 'Remember my calendar is a mess',
    'Remember that my battery is old', 'Remember that my alarm time is 7',
])
def test_brain_saves_at_once_without_the_model(monkeypatch, prompt):
    published, calls, _ = run_brain(monkeypatch, {'say': [prompt]})
    assert published[0].startswith("Got it. I'll remember") and calls == [] and len(facts()) == 1


def test_brain_forgets_in_the_conversation_too(monkeypatch):
    _, calls, _ = run_brain(monkeypatch, {
        'say': ['My name is Sam', 'Why is the sky blue?', 'Forget my name', 'Why is grass green?']})
    first, last = [call['messages'] for call in calls if call['diagnostic_phase'] == 'plan']
    assert 'name: Sam' in first[0]['content']
    assert 'Sam' not in json.dumps(last) and 'sky' not in json.dumps(last)


def test_the_broken_lookup_tool_is_gone():
    brain_agent = pytest.importorskip('ultron.agents.brain_agent')
    assert not {'recall_facts', 'remember_fact'} & {tool['function']['name'] for tool in brain_agent.TOOLS}
