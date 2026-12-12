"""Exercise actual daemon cancellation without a speaker or external TTS."""
import asyncio
import importlib.util
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import pytest


@pytest.fixture
def daemon_module(monkeypatch):
    music = SimpleNamespace(load=lambda _: None, play=lambda: None,
                            get_busy=lambda: True, stop=lambda: None)
    monkeypatch.setitem(sys.modules, 'pygame', SimpleNamespace(mixer=SimpleNamespace(init=lambda **kw: None, music=music)))
    monkeypatch.setitem(sys.modules, 'edge_tts', SimpleNamespace())
    spec = importlib.util.spec_from_file_location('testable_action_daemon', (Path(__file__).resolve().parents[1] / 'src/ultron/agents/action_daemon.py'))
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    return module


def test_cancel_stops_playback_and_releases_speaking_state(daemon_module):
    module = daemon_module
    async def run():
        states, stopped = [], []
        started = asyncio.Event()
        async def publish(subject, payload): states.append(json.loads(payload)['speaking'])
        async def flush(): pass
        class Communicate:
            def __init__(self, *args, **kwargs): pass
            async def stream(self): yield {'type':'audio','data':b'audio'}
        module.edge_tts.Communicate = Communicate
        module.pygame.mixer.music.play = started.set
        module.pygame.mixer.music.stop = lambda: stopped.append(True)
        voice = module.UltronVoiceEngine(SimpleNamespace(is_connected=True, publish=publish, flush=flush), asyncio.get_running_loop())
        task = asyncio.create_task(voice.speak_and_wait('test'))
        await asyncio.wait_for(started.wait(), 1)
        assert voice.speaking and states == [True]
        task.cancel()
        with pytest.raises(asyncio.CancelledError): await task
        assert stopped and states == [True, False] and not voice.speaking
    asyncio.run(run())


def test_daemon_registers_snapshot_before_startup_speech(daemon_module):
    module = daemon_module
    async def run():
        handlers, replies = {}, []
        class Nats:
            is_connected = True
            async def connect(self, *a, **kw): pass
            async def subscribe(self, subject, cb): handlers[subject] = cb
            async def flush(self): pass
            async def close(self): pass
            async def publish(self, subject, payload): replies.append((subject,json.loads(payload)))
        daemon = module.ActionDaemon(); daemon.nc = Nats()
        class Voice:
            speaking = True
            state_version = 123
            def __init__(self, *a, **kw): pass
            async def speak_and_wait(self, text):
                assert 'ultron.voice.state' in handlers
                await asyncio.Event().wait()
        module.UltronVoiceEngine = Voice
        task = asyncio.create_task(daemon.start())
        for _ in range(10): await asyncio.sleep(0)
        await handlers['ultron.voice.state'](SimpleNamespace(reply='reply'))
        assert replies[-1] == ('reply', {'speaking': True, 'version':123})
        await handlers['ultron.voice.cancel'](SimpleNamespace())
        daemon._shutdown_event.set()
        await asyncio.wait_for(task, 1)
    asyncio.run(run())


@pytest.mark.parametrize('stalled_phase', ['synthesis', 'playback'])
def test_speech_timeout_releases_microphone_gate(daemon_module, monkeypatch, stalled_phase):
    module = daemon_module
    async def run():
        states, stopped = [], []
        async def publish(subject, payload): states.append(json.loads(payload)['speaking'])
        async def flush(): pass
        class Communicate:
            def __init__(self, *args, **kwargs): pass
            async def stream(self):
                if stalled_phase == 'synthesis': await asyncio.Event().wait()
                yield {'type': 'audio', 'data': b'audio'}
        module.edge_tts.Communicate = Communicate
        module.pygame.mixer.music.stop = lambda: stopped.append(True)
        original_timeout = asyncio.timeout
        monkeypatch.setattr(module.asyncio, 'timeout', lambda delay: original_timeout(0.01))
        voice = module.UltronVoiceEngine(SimpleNamespace(is_connected=True, publish=publish, flush=flush), asyncio.get_running_loop())
        await voice.speak_and_wait('test')
        assert stopped and states == [True, False] and not voice.speaking
    asyncio.run(run())


def test_cancel_during_speaking_notification_still_releases_gate(daemon_module):
    module = daemon_module
    async def run():
        entered = asyncio.Event()
        states = []
        async def publish(subject, payload):
            state = json.loads(payload)['speaking']
            states.append(state)
            if state:
                entered.set()
                await asyncio.Event().wait()
        async def flush(): pass
        voice = module.UltronVoiceEngine(SimpleNamespace(is_connected=True, publish=publish, flush=flush), asyncio.get_running_loop())
        task = asyncio.create_task(voice.speak_and_wait('test'))
        await asyncio.wait_for(entered.wait(), 1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError): await task
        assert states == [True, False] and not voice.speaking
    asyncio.run(run())


@pytest.mark.parametrize('payload, expected', [
    ({'text': 'full detailed response', 'speech': 'short response'}, 'short response'),
    ({'text': 'text-only response'}, 'text-only response'),
    ({'text': 'do not speak', 'speech': ''}, None),
])
def test_daemon_uses_explicit_speech_instead_of_full_text(daemon_module, payload, expected):
    module = daemon_module
    async def run():
        spoken = []
        daemon = module.ActionDaemon()
        daemon.speech_queue = SimpleNamespace(submit=lambda text, **kw: spoken.append(text))
        await daemon.message_handler(SimpleNamespace(subject='ultron.voice', data=json.dumps(payload).encode()))
        assert spoken == ([] if expected is None else [expected])
    asyncio.run(run())


@pytest.mark.parametrize('audio,busy,expected', [
    (b'', [], 'returned no audio'),
    (b'audio', [False], 'did not start playback'),
    (b'audio', [True, False], 'TTS PLAYBACK FINISHED'),
])
def test_playback_evidence_and_no_automatic_replay(daemon_module, caplog, audio, busy, expected):
    module = daemon_module
    async def run():
        plays = []
        class Communicate:
            def __init__(self, *args, **kwargs): pass
            async def stream(self):
                yield {'type': 'audio', 'data': audio}
        module.edge_tts.Communicate = Communicate
        states = iter(busy)
        module.pygame.mixer.music.get_busy = lambda: next(states)
        module.pygame.mixer.music.play = lambda: plays.append(True)
        voice = module.UltronVoiceEngine(None, asyncio.get_running_loop())
        with caplog.at_level('INFO'):
            await voice.speak_and_wait('startup')
        assert expected in caplog.text
        assert len(plays) == bool(audio)
        assert not voice.speaking
    asyncio.run(run())


def test_action_daemon_never_speaks_or_acts_on_ops_messages(daemon_module):
    daemon = object.__new__(daemon_module.ActionDaemon)
    spoken, executed = [], []
    daemon.speech_queue = SimpleNamespace(submit=lambda *a, **k: spoken.append(a))
    async def execute(task):
        executed.append(task)
    daemon.execute_single_action = execute
    daemon.event_handlers = {}
    for subject in ('ultron.ops.status', 'ultron.ops.heartbeat', 'ultron.ops.stop'):
        msg = SimpleNamespace(subject=subject, data=json.dumps(
            {'text': 'say this', 'action': 'lock_workstation', 'event': 'x'}).encode())
        asyncio.run(daemon.message_handler(msg))
    assert spoken == [] and executed == []


def _bare_daemon(module):
    daemon = module.ActionDaemon()  # builds the real handler table; does not connect
    daemon.speech_queue = SimpleNamespace(submit=lambda *a, **k: None)
    return daemon


def test_bus_messages_cannot_launch_processes_or_urls(daemon_module, monkeypatch):
    import subprocess
    import webbrowser
    launched = []
    monkeypatch.setattr(subprocess, 'Popen', lambda *a, **k: launched.append(('popen', a, k)))
    monkeypatch.setattr(webbrowser, 'open', lambda *a, **k: launched.append(('url', a)))
    daemon = _bare_daemon(daemon_module)
    hostile = [
        {'action': 'open_app', 'app': 'calc & whoami'},
        {'actions': ['lock_pc', {'action': 'launch_app', 'target': 'cmd /c echo pwned'}]},
        {'action': 'get_diagnostics'},
    ]
    for subject in ('ultron.voice', 'ultron.intent', 'ultron.visual', 'ultron.anything', 'ultron.gestures', 'ultron.audio'):
        for payload in hostile:
            msg = SimpleNamespace(subject=subject, data=json.dumps(payload).encode())
            asyncio.run(daemon.message_handler(msg))
    assert launched == []
    assert not hasattr(daemon_module.ActionDaemon, 'execute_single_action')
    assert not hasattr(daemon_module.ActionDaemon, 'open_application')
    assert 'ultron.>' not in daemon_module.SUBJECTS


@pytest.mark.parametrize('subject,payload', [
    ('ultron.gestures', {'gesture': 'FIST DETECTED'}),
    ('ultron.gestures', {'gesture': 'PALM OPEN'}),
    ('ultron.audio', {'event': 'clap_detected'}),
])
def test_old_experiment_messages_never_lock_or_open_anything(daemon_module, monkeypatch, subject, payload):
    """Regression: any local program could lock the PC by publishing 'FIST DETECTED'."""
    import ctypes
    import subprocess
    import webbrowser
    module = daemon_module
    acted = []
    monkeypatch.setattr(subprocess, 'Popen', lambda *a, **kw: acted.append(('popen', a)))
    monkeypatch.setattr(webbrowser, 'open', lambda *a, **kw: acted.append(('browser', a)))
    lock = SimpleNamespace(LockWorkStation=lambda: acted.append(('lock',)))
    monkeypatch.setattr(ctypes, 'windll', SimpleNamespace(user32=lock), raising=False)
    monkeypatch.setattr(sys, 'platform', 'win32')  # the Windows path, where the lock used to run
    # The air mouse, window and shortcut control would open real Windows backends; this
    # test is only about the removed experiment handlers.
    monkeypatch.setattr(module.PointerController, 'for_this_platform', classmethod(lambda cls: cls(None)))
    monkeypatch.setattr(module.WindowController, 'for_this_platform', classmethod(lambda cls: cls(None)))
    monkeypatch.setattr(module.ShortcutController, 'for_this_platform', classmethod(lambda cls: cls(None)))
    daemon = module.ActionDaemon()
    daemon.speech_queue = SimpleNamespace(submit=lambda *a, **kw: None)
    asyncio.run(daemon.message_handler(SimpleNamespace(subject=subject, data=json.dumps(payload).encode())))
    assert acted == []
    assert subject not in module.SUBJECTS, 'the daemon no longer listens there'
