"""Speaking the first sentence of a reply while the model is still writing the rest."""
import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from ultron.control.reply_delivery import EarlySpeech, SpeechQueue, first_sentence


@pytest.mark.parametrize('text,expected', [
    ('Black holes bend light. They', 'Black holes bend light.'),
    (' Is it really that simple? Yes', 'Is it really that simple?'),
    ('Yes. Black holes bend light. They', 'Yes. Black holes bend light.'),
    ('It was described by Dr. Hawking in detail. He', 'It was described by Dr. Hawking in detail.'),
    ('Pi is roughly equal to 3.14 in value. So', 'Pi is roughly equal to 3.14 in value.'),
    ('Here are the main steps: 1. Mix it', None),
    ('Black holes bend light.', None),  # more of this word may follow, as in "3.14"
    ('Black holes bend', None), ('', None),
])
def test_first_sentence(text, expected):
    assert first_sentence(text) == expected


def early(stopped=False):
    sent = []

    async def send(sentence):
        sent.append(sentence)
    return EarlySpeech(send, lambda: stopped), sent


def feed(speech, text):
    async def run():
        for end in range(1, len(text) + 1):
            await speech.on_text(text[:end])
    asyncio.run(run())


def test_first_sentence_is_sent_once_and_the_rest_is_left_over():
    speech, sent = early()
    reply = ' Black holes bend light. They are dense. They grow.'
    feed(speech, reply)
    assert sent == ['Black holes bend light.']
    assert speech.rest(reply) == 'They are dense. They grow.'


def test_a_changed_reply_is_spoken_in_full():
    speech, _ = early()
    feed(speech, 'Let me check the news for you. One moment')
    assert speech.rest('Rain is expected at noon.') == 'Rain is expected at noon.'


@pytest.mark.parametrize('text', [
    'I have opened Spotify for you. Enjoy', 'The timer was started just now. Enjoy',
    '<tool_call>{"name": "x"} is a long sentence. Then more',
])
def test_claims_and_tool_calls_are_never_spoken_early(text):
    speech, sent = early()
    feed(speech, text)
    assert sent == [] and speech.rest(text) == text


def test_nothing_is_spoken_early_after_stop():
    speech, sent = early(stopped=True)
    feed(speech, 'Black holes bend light. They')
    assert sent == []


def test_queue_hands_the_rest_to_the_speaker():
    async def run():
        spoken = []

        async def speak(text, rest=None):
            spoken.append((text, await rest if rest else None))
        queue = SpeechQueue(speak)
        rest = asyncio.get_running_loop().create_future()
        rest.set_result('second')
        queue.submit('first', rest=rest)
        queue.submit('other')
        worker = asyncio.create_task(queue.run())
        for _ in range(10):
            await asyncio.sleep(0)
        worker.cancel()
        with pytest.raises(asyncio.CancelledError):
            await worker
        assert spoken == [('first', 'second'), ('other', None)]
    asyncio.run(run())


# ------------------------------------------------------------ model runtime

def serve(chunks):
    """A local stand-in for Ollama that streams these chunks, one JSON object per line."""
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            requests.append(json.loads(self.rfile.read(int(self.headers['Content-Length']))))
            self.send_response(200)
            self.send_header('Content-Type', 'application/x-ndjson')
            self.end_headers()
            for chunk in chunks:
                self.wfile.write(json.dumps({'model': 'qwen3:8b', **chunk}).encode() + b'\n')

        def log_message(self, *args):
            pass
    server = HTTPServer(('127.0.0.1', 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, requests


def stream(chunks, capsys, **config):
    runtime_module = pytest.importorskip('ultron.core.ollama_runtime')
    server, requests = serve(chunks)
    texts = []

    async def on_text(text):
        texts.append(text)

    async def run():
        runtime = runtime_module.OllamaRuntime(runtime_module.OllamaRuntimeConfig(
            model='qwen3:8b', host=f'http://127.0.0.1:{server.server_port}', **config))
        runtime._ready = True
        return await runtime.chat(model='qwen3:8b', messages=[{'role': 'user', 'content': 'hi'}], on_text=on_text)
    try:
        return asyncio.run(run()), texts, requests, capsys.readouterr().out
    finally:
        server.shutdown()
        server.server_close()


def test_stream_is_returned_like_a_complete_reply(capsys):
    call = {'function': {'name': 'live_web_search', 'arguments': {'query': 'x'}}}
    response, texts, requests, log = stream([
        {'message': {'role': 'assistant', 'content': 'Hello '}, 'done': False},
        {'message': {'role': 'assistant', 'content': 'there.'}, 'done': False},
        {'message': {'role': 'assistant', 'content': '', 'tool_calls': [call]}, 'done': False},
        {'message': {'role': 'assistant', 'content': ''}, 'done': True, 'eval_count': 7},
    ], capsys)
    assert texts == ['Hello ', 'Hello there.']
    assert response['message']['content'] == 'Hello there.'
    assert response['message']['tool_calls'][0].function.name == 'live_web_search'
    assert requests[0]['stream'] is True and 'on_text' not in requests[0]
    assert '"eval_count": 7' in log


def test_a_reply_that_stops_midway_is_an_error(capsys):
    with pytest.raises(RuntimeError, match='ended the reply early'):
        stream([{'message': {'role': 'assistant', 'content': 'Hel'}, 'done': False}], capsys, retry_attempts=1)


# --------------------------------------------------- the brain, end to end

def ask_brain(monkeypatch, tmp_path, prompt, chunks, fail=False):
    """Run the brain's real main() with a fake bus and model; returns what it published."""
    brain_agent = pytest.importorskip('ultron.agents.brain_agent')
    from types import SimpleNamespace

    from ultron.core import memory_db
    monkeypatch.setattr(memory_db, 'DB_PATH', str(tmp_path / 'memory.db'))
    published, handlers = [], {}

    class Bus:
        is_connected = True

        async def connect(self, *args, **kwargs): pass
        async def flush(self): pass
        async def drain(self): pass
        async def close(self): pass

        async def subscribe(self, subject, cb): handlers[subject] = cb

        async def publish(self, subject, payload):
            if subject.startswith('ultron.voice'):
                published.append((subject, json.loads(payload)))

    async def chat(self, on_text=None, **kwargs):
        text = ''
        for chunk in chunks:
            text += chunk
            if on_text:
                await on_text(text)
        if fail:
            raise SystemError('model crashed')
        return {'message': {'content': text}}

    async def ready(self): pass
    monkeypatch.setattr(brain_agent, 'NATS', Bus)
    monkeypatch.setattr(brain_agent.OllamaRuntime, 'chat', chat)
    monkeypatch.setattr(brain_agent.OllamaRuntime, 'wait_until_ready', ready)

    async def run():
        memory_db.init_memory_db()
        task = asyncio.create_task(brain_agent.main())
        for _ in range(500):
            if 'ultron.intent' in handlers:
                break
            await asyncio.sleep(0.01)
        await handlers['ultron.intent'](SimpleNamespace(data=json.dumps({'prompt': prompt}).encode()))
        for _ in range(500):
            if any(subject == 'ultron.voice' for subject, _ in published):
                break
            await asyncio.sleep(0.01)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    asyncio.run(run())
    return published


def test_brain_sends_the_first_sentence_then_only_the_rest(monkeypatch, tmp_path):
    part, final = ask_brain(monkeypatch, tmp_path, 'Why are black holes black?',
                            ['Black holes bend light. ', 'They are dense.'])
    assert part[0] == 'ultron.voice.part' and part[1]['speech'] == 'Black holes bend light.'
    assert final[1]['text'] == 'Black holes bend light. They are dense.'
    assert final[1]['speech'] == 'They are dense.' and final[1]['continues'] is True
    assert final[1]['taskId'] == part[1]['taskId']


def test_brain_never_speaks_early_for_a_request_to_do_something(monkeypatch, tmp_path):
    published = ask_brain(monkeypatch, tmp_path, 'I would like you to open calculator.',
                          ['Certainly, I will do that right away. ', 'Done.'])
    assert [subject for subject, _ in published] == ['ultron.voice']
    assert published[0][1]['continues'] is False


def test_brain_failure_after_the_first_sentence_still_ends_the_reply(monkeypatch, tmp_path):
    part, final = ask_brain(monkeypatch, tmp_path, 'Why are black holes black?',
                            ['Black holes bend light. ', 'They'], fail=True)
    assert part[0] == 'ultron.voice.part'
    assert final[1]['continues'] is True and final[1]['speech']
