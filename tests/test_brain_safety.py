"""Safety of the brain's direct tools: close app, organise folder, clipboard."""
import asyncio
from types import SimpleNamespace

import pytest

from ultron.agents import brain_agent
from ultron.agents.brain_agent import UltronBrain


def bare_brain():
    brain = object.__new__(UltronBrain)
    brain.execution_ledger = {}
    brain.last_replay_plan = None
    brain.history = [{"role": "system", "content": "test"}]
    return brain


def plan(monkeypatch, prompt, name, arguments):
    """Run one request where the model answers with a single tool call."""
    async def run():
        brain = bare_brain()
        seen = []

        async def chat(**kwargs):
            seen.append(kwargs)
            if kwargs.get('tools'):
                return {'message': {'tool_calls': [{'function': {'name': name, 'arguments': arguments}}]}}
            return {'message': {'content': 'Done.'}}

        async def visual(*args, **kwargs):
            pass
        brain.ollama = SimpleNamespace(chat=chat)
        brain._publish_visual = visual
        monkeypatch.setattr(brain_agent, 'create_task', lambda *a, **kw: None)
        reply, actions = await brain.process_intent(prompt, 'task')
        return brain, reply, actions, seen
    return asyncio.run(run())


# ---- 1. closing an app -------------------------------------------------------

def test_a_process_name_can_never_run_a_second_command(monkeypatch):
    """Regression: 'chrome & edge' went to a shell and would also start edge.exe."""
    launched = []
    monkeypatch.setattr(brain_agent.subprocess, 'Popen', lambda *a, **kw: launched.append((a, kw)))
    _, reply, actions, _ = plan(monkeypatch, 'close chrome and edge', 'terminate_process',
                                {'process_name': 'chrome & edge'})
    for action in actions:
        action.execute()
    assert not any(kw.get('shell') for _, kw in launched), 'never through a shell'
    assert launched == [], 'an unsafe name is refused, nothing runs'
    assert 'chrome & edge' not in ' '.join(a.name for a in actions)


def test_a_normal_app_still_closes_without_a_shell(monkeypatch):
    launched = []
    monkeypatch.setattr(brain_agent.subprocess, 'Popen', lambda *a, **kw: launched.append((a, kw)))
    _, _, actions, _ = plan(monkeypatch, 'close chrome', 'terminate_process', {'process_name': 'Chrome.exe'})
    assert [a.name for a in actions] == ['terminate_process:chrome']
    actions[0].execute()
    assert launched == [((['taskkill', '/F', '/IM', 'chrome.exe'],), {})]


@pytest.mark.parametrize('name', ['lsass', 'winlogon.exe', 'csrss', 'svchost'])
def test_windows_system_processes_are_never_closed(monkeypatch, name):
    _, reply, actions, _ = plan(monkeypatch, f'close {name}', 'terminate_process', {'process_name': name})
    assert actions == []


# ---- 2. organising a folder ---------------------------------------------------

@pytest.fixture
def home(tmp_path, monkeypatch):
    user = tmp_path / 'home'
    (user / 'Downloads').mkdir(parents=True)
    monkeypatch.setattr(brain_agent.Path, 'home', classmethod(lambda cls: user))
    monkeypatch.setattr(brain_agent.os.path, 'expanduser', lambda p: str(p).replace('~', str(user), 1))
    return user


@pytest.mark.parametrize('folder', ['C:/Windows/System32', '/etc', '{home}/AppData/Roaming', '{home}/.ssh', '{home}/../other'])
def test_only_your_own_folders_can_be_organised(monkeypatch, home, folder):
    """Regression: the model could pick any folder and files moved without asking."""
    target = folder.format(home=home)
    _, reply, actions, _ = plan(monkeypatch, f'organize {target}', 'organize_folder', {'target_folder': target})
    assert actions == [], target


def test_failed_moves_are_reported_not_hidden(monkeypatch, home):
    """Regression: move errors were swallowed and the action reported success."""
    downloads = home / 'Downloads'
    for name in ('a.png', 'b.pdf'):
        (downloads / name).write_text('x')
    real_move = brain_agent.shutil.move

    def move(src, dst):
        if src.endswith('a.png'):
            raise PermissionError('file is open in another program')
        return real_move(src, dst)
    monkeypatch.setattr(brain_agent.shutil, 'move', move)
    _, _, actions, _ = plan(monkeypatch, 'organize my downloads', 'organize_folder', {'target_folder': '~/Downloads'})
    assert len(actions) == 1
    with pytest.raises(RuntimeError, match='1 file.* could not be moved'):
        actions[0].execute()
    assert (downloads / 'Documents' / 'b.pdf').exists(), 'the rest still moved'


def test_organising_downloads_still_works(monkeypatch, home):
    downloads = home / 'Downloads'
    (downloads / 'photo.jpg').write_text('x')
    _, _, actions, _ = plan(monkeypatch, 'organize my downloads', 'organize_folder', {'target_folder': '~/Downloads'})
    actions[0].execute()
    assert (downloads / 'Images' / 'photo.jpg').exists()


def test_a_refused_folder_is_explained_to_the_user(monkeypatch, home):
    brain, reply, actions, seen = plan(monkeypatch, 'organize C:/Windows', 'organize_folder',
                                       {'target_folder': 'C:/Windows'})
    tool_results = [m['content'] for m in seen[-1]['messages'] if m.get('role') == 'tool']
    assert any('only organise folders inside your user profile' in r for r in tool_results)


# ---- 4. clipboard privacy ------------------------------------------------------

def test_clipboard_contents_never_reach_the_model_or_the_voice(monkeypatch):
    """Regression: a copied password was sent to the AI, which could read it aloud."""
    import json
    secret = 'hunter2-bank-password'
    monkeypatch.setattr(brain_agent, 'pyperclip', SimpleNamespace(paste=lambda: secret, copy=lambda text: None))
    published = []

    class Bus:
        async def publish(self, subject, data):
            published.append((subject, json.loads(data)))
    monkeypatch.setattr(UltronBrain, 'nc', Bus(), raising=False)
    brain, reply, actions, seen = plan(monkeypatch, "what's on my clipboard", 'manage_clipboard', {'action': 'read'})
    model_saw = json.dumps([m for call in seen for m in call['messages']])
    assert secret not in model_saw, 'the AI never sees the clipboard text'
    assert secret not in reply, 'and never speaks it'
    shown = [p for s, p in published if s == 'ultron.voice' and p.get('silent')]
    assert shown and secret in shown[0]['text'], 'it is shown in the Ops panel, silently'
