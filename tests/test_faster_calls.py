"""Less waiting: prompt reuse in the second model call, and quick facts that skip the queue."""
import asyncio
import json
from types import SimpleNamespace

import pytest

from ultron.control import read_requests
from ultron.control.reply_delivery import IntentInbox


def word_results(replies, *, num_ctx=4096, result='Rain at noon.'):
    brain_agent = pytest.importorskip('ultron.agents.brain_agent')
    brain = object.__new__(brain_agent.UltronBrain)
    brain.history = [{'role': 'system', 'content': 'x' * 4500}, {'role': 'user', 'content': 'news?'},
                     {'role': 'tool', 'content': result}]
    calls, replies = [], iter(replies)

    async def chat(**kwargs):
        calls.append('tools' in kwargs)
        if 'tools' in kwargs:
            assert kwargs['tools'] is brain_agent.TOOLS  # identical, or Ollama cannot reuse the prompt
        assert kwargs['messages'] is brain.history
        return {'message': next(replies)}

    brain.ollama = SimpleNamespace(chat=chat, config=SimpleNamespace(num_ctx=num_ctx))
    return asyncio.run(brain._word_tool_results('task')), calls


def test_second_call_keeps_the_tools():
    assert word_results([{'content': 'Rain at noon.'}]) == ('Rain at noon.', [True])


@pytest.mark.parametrize('first', [
    {'content': ''}, {'content': None},
    {'content': 'Let me look again.', 'tool_calls': [{'function': {'name': 'live_web_search', 'arguments': {}}}]},
    {'content': 'Sure. <tool_call>{"name": "open_application"}</tool_call>'},
])
def test_another_tool_call_is_dropped_and_the_answer_worded_without_tools(first):
    assert word_results([first, {'content': 'Rain at noon.'}]) == ('Rain at noon.', [True, False])


def test_long_results_leave_the_tools_out():
    assert word_results([{'content': 'Long.'}], result='word ' * 2000) == ('Long.', [False])
    assert word_results([{'content': 'Long.'}], result='word ' * 2000, num_ctx=16384) == ('Long.', [True])


@pytest.mark.parametrize('prompt,expected', [
    ('What time is it?', ['local time']),
    ("What's the date?", ['local date']),
    ('How much disk space is free?', ['home folder']),
    ('What time is it and what is the date', ['local time', 'local date']),
])
def test_quick_facts_skip_the_queue_and_can_be_repeated(prompt, expected):
    async def run():
        sent = []

        async def publish(subject, payload):
            sent.append(json.loads(payload))

        inbox = IntentInbox(SimpleNamespace(google_updates=None), SimpleNamespace(publish=publish), None, lambda text: None)
        await inbox.receive(SimpleNamespace(data=json.dumps({'prompt': prompt}).encode()))
        assert inbox.pending.empty()
        return sent[0]
    reply = asyncio.run(run())
    assert all(text in reply['speech'] for text in expected)
    assert reply['statusKey'] is None


@pytest.mark.parametrize('prompt', ['What time is it in Tokyo?', 'What time is it and open Spotify', 'Are you healthy?'])
def test_other_questions_still_go_to_the_brain(prompt):
    assert read_requests.read_request_kinds(prompt) is None
