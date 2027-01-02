"""Crash recovery: what is restarted, what is left alone, and real crashes on Windows."""
import asyncio
import json
from pathlib import Path
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from ultron.cli import guard as g
from ultron.cli import start_ultron as launcher
from ultron.core import memory_db


class Process:
    def __init__(self): self.code = None
    def poll(self): return self.code


class World:
    """A guard with a hand-moved clock and fake processes."""

    def __init__(self, names=('action_daemon', 'brain_agent', 'voice_listener')):
        self.now, self.started, self.killed, self.outside = 1000.0, [], [], {}
        self.processes = {name: Process() for name in names}
        self.guard = g.Guard(self.processes, self.start, self.kill, lambda idle: {n: p for n, p in self.outside.items() if n in idle},
                             clock=lambda: self.now)
        self.beat()

    def start(self, name):
        self.started.append(name)
        self.processes[name] = Process()
        return self.processes[name]

    def kill(self, name, process):
        self.killed.append(name)
        process.code = 1

    def beat(self, *but):
        for name in self.processes:
            if name not in but:
                self.guard.heard(name)

    def run(self, seconds, silent=()):
        for _ in range(seconds):
            self.now += 1
            self.beat(*silent)
            self.guard.tick()


def test_a_crash_is_restarted_and_said_once_it_works():
    world = World()
    world.processes['brain_agent'].code = 1
    world.run(1, silent=['brain_agent'])
    assert world.started == []  # waits two seconds
    world.run(3, silent=['brain_agent'])
    assert world.started == ['brain_agent'] and world.guard.speech() == []
    world.run(5)
    assert world.guard.speech() == ['My brain stopped, so I restarted it.'] and world.guard.speech() == []
    assert world.started == ['brain_agent'] and world.killed == []


@pytest.mark.parametrize('code', [0, 0xC000013A, 0xC000013A - 2 ** 32])
def test_a_part_you_close_stays_closed_until_you_open_it(code):
    world = World()
    world.processes['brain_agent'].code = code
    world.run(700, silent=['brain_agent'])
    assert world.started == [] and world.guard.speech() == [] and not world.guard.finished()
    world.outside['brain_agent'] = world.processes['brain_agent'] = Process()
    world.run(40)
    world.processes['brain_agent'].code = 0xC0000005
    world.run(5, silent=['brain_agent'])
    assert world.started == ['brain_agent']


def test_a_frozen_part_is_ended_and_restarted():
    world = World()
    world.run(85, silent=['voice_listener'])
    assert world.killed == []
    world.run(10, silent=['voice_listener'])
    assert world.killed == world.started == ['voice_listener']
    world.run(300, silent=['voice_listener'])  # loading speech models takes time
    assert world.killed == ['voice_listener']
    world.run(310, silent=['voice_listener'])
    assert world.killed == ['voice_listener'] * 2


def test_sleep_and_a_missing_bus_are_not_freezes():
    world = World()
    world.now += 8 * 3600
    world.guard.tick()
    assert world.killed == []
    for _ in range(300):
        world.guard.patience()  # watch() does this while the bus is away
        world.run(1, silent=world.processes)
    assert world.killed == []


def test_a_part_that_keeps_failing_is_left_off():
    world = World()
    for _ in range(120):
        world.processes['voice_listener'].code = 1
        world.run(1, silent=['voice_listener'])
    assert world.started == ['voice_listener'] * 3
    assert world.guard.speech()[-1].startswith('My listener keeps failing, so I left it off.')


def test_old_failures_are_forgotten():
    world = World()
    for _ in range(5):
        world.processes['voice_listener'].code = 1
        world.run(320)
    assert len(world.started) == 5


def test_a_start_that_fails_counts_too():
    world = World()
    def broken(name): raise OSError('no')
    world.guard.start = broken
    world.processes['brain_agent'].code = 1
    world.run(60, silent=['brain_agent'])
    assert 'keeps failing' in world.guard.speech()[0]


def test_news_waits_for_the_voice():
    world = World()
    world.processes['brain_agent'].code = world.processes['action_daemon'].code = 1
    world.run(4, silent=['action_daemon'])
    world.run(1, silent=['action_daemon'])
    assert world.guard.speech() == []
    world.run(1)
    assert world.guard.speech() == ['My brain stopped, so I restarted it.', 'My voice stopped, so I restarted it.']


def test_it_finishes_when_everything_is_closed():
    world = World()
    for process in world.processes.values():
        process.code = 0
    world.run(1, silent=world.processes)
    assert world.guard.finished()


def test_a_server_is_started_after_repeated_misses(monkeypatch):
    world, started = World(), []
    answers = iter([False, True, False, False, True] + [False] * 50)
    asyncio.run(asyncio.wait_for(g.watch_service(world.guard, 'message bus', lambda: next(answers), lambda: started.append(1), 0, 2), 5))
    assert len(started) == 3  # a single miss is ignored, and it gives up after three
    assert world.guard.speech() == ['My message bus stopped, so I restarted it.'] * 3 + ['My message bus keeps stopping, so I left it off.']


def test_programs_opened_by_a_part_are_never_ended(monkeypatch):
    psutil = pytest.importorskip('psutil')
    killed = []
    def process(*command):
        return SimpleNamespace(info={'cwd': str(launcher.ROOT), 'cmdline': list(command)}, create_time=lambda: 1,
                               pid=1, wait=lambda: time.sleep(60), kill=lambda: killed.append(command))
    everything = [process('python', 'run_ultron.py', 'start', '--component', 'brain_agent'), process('notepad.exe'),
                  process('python', 'run_ultron.py', 'start', '--component', 'vision_service')]
    monkeypatch.setattr(psutil, 'process_iter', lambda attrs: everything)
    seen = {}
    async def watch(watcher, url, services):
        seen.update(watcher.parts)
        watcher.kill('brain_agent', None)
    monkeypatch.setattr(g, 'watch', watch)
    launcher.watch_components({}, 'python', psutil)
    assert set(seen) == {'brain_agent', 'vision_service'} and killed == [tuple(everything[0].info['cmdline'])]


# ------------------------------------------------------------- leftovers of a crash

@pytest.fixture
def database(monkeypatch, tmp_path):
    monkeypatch.setattr(memory_db, 'DB_PATH', tmp_path / 'memory.db')
    memory_db.init_memory_db()


def test_an_unfinished_request_is_reported_once(database):
    memory_db.create_task('old', 'Play a song', status='thinking')
    memory_db.update_task('old', 'completed')
    assert memory_db.fail_unfinished_tasks() is None
    memory_db.create_task('new', 'Open Notepad', status='thinking')
    memory_db.update_task('new', 'executing')
    assert memory_db.fail_unfinished_tasks() == 'Open Notepad'
    assert memory_db.get_task('new')['status'] == 'failed' and memory_db.get_task('old')['status'] == 'completed'
    assert memory_db.fail_unfinished_tasks() is None


def test_an_old_unfinished_request_is_closed_silently(database):
    memory_db.create_task('a', 'Open Notepad', status='thinking')
    with memory_db.get_db_connection() as db:
        db.execute("UPDATE tasks SET updated_at = datetime('now', '-1 hour')")
    db.close()
    assert memory_db.fail_unfinished_tasks() is None and memory_db.get_task('a')['status'] == 'failed'


def test_the_brain_says_so_and_does_not_repeat_it(database, monkeypatch):
    from test_user_facts import run_brain
    pytest.importorskip('ultron.agents.brain_agent')
    memory_db.create_task('a', 'Open Notepad', status='thinking')
    published, calls, _ = run_brain(monkeypatch, {'say': ['Why is the sky blue?']})
    assert 'before I finished this request: "Open Notepad"' in published[0]
    assert 'Notepad' not in json.dumps([message for call in calls for message in call['messages'] if message['role'] != 'system'])


def test_the_voice_releases_a_held_mouse_button_first(monkeypatch):
    daemon_module = pytest.importorskip('ultron.agents.action_daemon')
    events = []
    class Bus:
        async def connect(self, *args, **kwargs): events.append('connect')
    def engine(*args, **kwargs):
        raise RuntimeError('far enough')
    monkeypatch.setattr(daemon_module, 'UltronVoiceEngine', engine)
    daemon = daemon_module.ActionDaemon()
    daemon.nc, daemon.pointer.mouse = Bus(), SimpleNamespace(up=lambda: events.append('up'))
    with pytest.raises(RuntimeError):
        asyncio.run(daemon.start())
    assert events == ['connect', 'up']


# ------------------------------------------------------------- real Windows processes

windows = pytest.mark.skipif(sys.platform != 'win32', reason='needs Windows')
CHILD = '''
import sys, time
sys.path.insert(0, {source!r})
from ultron.cli import start_ultron as launcher
import ultron.agents
from pathlib import Path
launcher.ROOT = Path({root!r})
ultron.agents.__path__.insert(0, {root!r})
sys.exit(launcher.run_component('fake_part'))
'''


@pytest.fixture(scope='module')
def venv_python(tmp_path_factory):
    """Like the real installation: a virtual environment runs Python as two processes."""
    folder = tmp_path_factory.mktemp('env')
    subprocess.run([sys.executable, '-m', 'venv', '--without-pip', '--system-site-packages', str(folder)], check=True)
    return folder / 'Scripts' / 'python.exe'


def real(venv_python, tmp_path, body, *console):
    (tmp_path / 'fake_part.py').write_text('print("ready", flush=True)\n' + body)
    script = tmp_path / 'child.py'
    script.write_text(CHILD.format(source=str(Path(launcher.__file__).parents[2]), root=str(tmp_path)))
    child = subprocess.Popen([*console, str(venv_python), str(script)], creationflags=subprocess.CREATE_NEW_CONSOLE)
    log = tmp_path / 'runtime' / 'logs' / 'fake_part.log'
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if log.exists() and 'ready' in log.read_text():
            return child
        time.sleep(0.1)
    pytest.fail(f'The part did not start; exit code {child.poll()}')


def is_stop(code):
    return code & 0xFFFFFFFF in g.STOPPED


@windows
@pytest.mark.parametrize('body', ['raise RuntimeError("x")', 'pass', 'import os; os._exit(3)',
                                  'import faulthandler; faulthandler._sigsegv()'])
def test_real_endings_that_need_a_restart(venv_python, tmp_path, body):
    child = real(venv_python, tmp_path, body)
    assert not is_stop(child.wait(20))
    if 'sigsegv' in body:
        assert 'fake_part.py' in (tmp_path / 'runtime/logs/fake_part-crash.log').read_text()


LOOP = '''
import asyncio
async def main(): await asyncio.sleep(60)
try:
    asyncio.run(main())
except KeyboardInterrupt:
    print("stopped")
'''


def in_console_of(pid, action):
    """Run ``action`` from a helper that has joined the console of another process."""
    helper = f'''
import ctypes, time
from ctypes import wintypes
kernel, user = ctypes.WinDLL("kernel32", use_last_error=True), ctypes.WinDLL("user32", use_last_error=True)
kernel.GetConsoleWindow.restype = wintypes.HWND
user.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
kernel.FreeConsole()
if not kernel.AttachConsole({pid}): raise ctypes.WinError(ctypes.get_last_error())
window = kernel.GetConsoleWindow()
{action}
time.sleep(1)
'''
    return subprocess.run([sys.executable, '-c', helper], capture_output=True, text=True, timeout=20)


@windows
def test_real_ctrl_c_is_a_stop(venv_python, tmp_path):
    child = real(venv_python, tmp_path, LOOP)
    seen = in_console_of(child.pid, 'kernel.SetConsoleCtrlHandler(None, 1); assert kernel.GenerateConsoleCtrlEvent(0, 0)')
    assert is_stop(child.wait(20)), (hex(child.returncode & 0xFFFFFFFF), seen)


@windows
def test_real_window_close_is_a_stop(venv_python, tmp_path):
    psutil = pytest.importorskip('psutil')
    console = real(venv_python, tmp_path, LOOP, 'conhost.exe')  # the classic console window
    part, = psutil.Process(console.pid).children()
    adopted = g.Adopted(part)
    seen = in_console_of(part.pid, 'assert user.PostMessageW(window, 0x10, 0, 0), (window, ctypes.get_last_error())')
    for _ in range(200):
        if adopted.ended:
            break
        time.sleep(0.1)
    assert adopted.ended and adopted.code is not None and is_stop(adopted.code), (adopted.code, seen)


@windows
def test_real_adopted_process_keeps_its_exit_code():
    psutil = pytest.importorskip('psutil')
    child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(1); raise SystemExit(7)'])
    adopted = g.Adopted(psutil.Process(child.pid))
    assert adopted.poll() is None
    child.wait(20)
    time.sleep(0.5)
    assert adopted.poll() == 7
