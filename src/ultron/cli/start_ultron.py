"""Windows startup: check/start dependencies, then open ULTRON terminals.

Fast path (everything that can overlap does):

1. NATS and Ollama are started at the same time. NATS runs natively
   (tools/nats/nats-server.exe, see ``setup-nats``) and starts in under a
   second; Docker is only a fallback.
2. As soon as the bus is up, the action daemon, brain and vision service open.
   The brain waits for the model on its own.
3. The model is warmed while those start; the voice listener opens after the
   warmup so the model claims GPU memory first.
4. A timing report shows where the time went.
5. This window stays open and restarts parts that crash or freeze (see guard.py).
"""
from __future__ import annotations

import argparse
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import runpy
import shutil
import socket
import subprocess
import sys
import threading
import time
import traceback
from urllib.parse import urlparse
from urllib.request import ProxyHandler, Request, build_opener

from ultron.cli import native_nats
from ultron.paths import project_root

ROOT = project_root()
# vision_service owns the camera but keeps it closed until gesture mode (or
# presence, --presence / ULTRON_PRESENCE=1) asks for it.
COMPONENTS = ('action_daemon', 'brain_agent', 'voice_listener', 'vision_service')
OPTIONAL_COMPONENTS = ()
# Opened only after the model warmup, so the LLM gets GPU memory before Whisper.
AFTER_WARMUP = ('voice_listener',)
LOCAL_HOSTS = {'localhost', '127.0.0.1', '::1'}


class StartupError(RuntimeError):
    pass


class Timings:
    """Wall-clock time of each startup step, printed at the end."""

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.started = clock()
        self.steps = []

    def run(self, name, function, *args):
        began = self.clock()
        try:
            return function(*args)
        finally:
            self.steps.append((name, self.clock() - began))

    def report(self):
        lines = [f'  {name:<22}{seconds:6.1f}s' for name, seconds in self.steps]
        lines.append(f'  {"total":<22}{self.clock() - self.started:6.1f}s')
        return '[STARTUP TIMING]\n' + '\n'.join(lines)


def wait_for(check, description, timeout=120):
    deadline = time.monotonic() + timeout
    next_report = 0
    while True:
        result = check()
        if result:
            return result
        if time.monotonic() >= deadline:
            raise StartupError(f'Timed out waiting for {description}. Check its terminal or application.')
        if time.monotonic() >= next_report:
            print(f'Waiting for {description}...', flush=True)
            next_report = time.monotonic() + 10
        time.sleep(1)


def nats_ready(url):
    parsed = urlparse(url)
    if parsed.scheme != 'nats' or not parsed.hostname:
        raise StartupError('Launcher requires a nats:// NATS_URL.')
    try:
        with socket.create_connection((parsed.hostname, parsed.port or 4222), timeout=2) as connection:
            connection.settimeout(2)
            greeting = b''
            while len(greeting) < 5:
                chunk = connection.recv(5 - len(greeting))
                if not chunk:
                    return False
                greeting += chunk
            return greeting == b'INFO '
    except OSError:
        return False


def ollama_models(host):
    # Local dependency probes do not use machine-wide HTTP proxy settings.
    opener = build_opener(ProxyHandler({}))
    try:
        with opener.open(host.rstrip('/') + '/api/tags', timeout=3) as response:
            data = json.load(response)
        models = data.get('models')
        return data if isinstance(models, list) else None
    except (OSError, ValueError):
        return None


def find_executable(name, candidates=()):
    found = shutil.which(name)
    if found:
        return found
    for path in candidates:
        if path.is_file():
            return str(path)
    raise StartupError(f'{name} was not found. Install it or add its location to PATH.')


def start_console(command, **options):
    return subprocess.Popen(command, cwd=ROOT, creationflags=subprocess.CREATE_NEW_CONSOLE, **options)


def component_command(python, component):
    return [str(python), str(ROOT / "run_ultron.py"), "start", '--component', component]


def restart_component(python, component):
    startup = subprocess.STARTUPINFO()
    startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startup.wShowWindow = 7  # SW_SHOWMINNOACTIVE: does not interrupt what you are typing
    return start_console(component_command(python, component), startupinfo=startup)


def ensure_nats(url):
    if nats_ready(url):
        print('NATS is already reachable.', flush=True)
        return 'running'
    parsed = urlparse(url)
    if parsed.hostname not in LOCAL_HOSTS or (parsed.port or 4222) != 4222:
        raise StartupError('Configured NATS server is unavailable; this launcher only starts local NATS on port 4222.')
    exe = native_nats.find(ROOT)
    if exe:
        print('Starting NATS (native, no Docker)...', flush=True)
        native_nats.start(ROOT, exe)
        wait_for(lambda: nats_ready(url), 'NATS server', timeout=15)
        return 'native'
    print('Tip: run "run_ultron.py setup-nats" once so NATS starts in under a second without Docker.', flush=True)
    start_docker_nats()
    wait_for(lambda: nats_ready(url), 'NATS server', timeout=30)
    return 'docker'


def start_docker_nats():
    docker = find_executable('docker.exe')
    def docker_ready():
        try:
            return subprocess.run([docker, 'info', '--format', '{{.ServerVersion}}'],
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5).returncode == 0
        except subprocess.TimeoutExpired:
            return False
    if not docker_ready():
        desktop = find_executable('Docker Desktop.exe', [
            Path(os.environ.get('PROGRAMFILES', r'C:\Program Files')) / 'Docker' / 'Docker' / 'Docker Desktop.exe',
            Path(os.environ.get('LOCALAPPDATA', '')) / 'Programs' / 'DockerDesktop' / 'Docker Desktop.exe',
        ])
        print('Starting Docker Desktop...', flush=True)
        subprocess.Popen([desktop])
        wait_for(docker_ready, 'Docker engine')
    print('Starting the project NATS container...', flush=True)
    # Compose must reconcile changed bind mounts after a source update.
    # Reuse unchanged containers, but allow recreation when config changed.
    result = subprocess.run([docker, 'compose', 'up', '-d', '--no-deps', '--pull', 'never', 'nats'],
                            cwd=ROOT, timeout=90)
    if result.returncode:
        raise StartupError('Docker Compose could not start NATS. Review the output above; the NATS image must already be installed.')


def ensure_ollama(host, model):
    parsed = urlparse(host)
    if parsed.scheme not in {'http', 'https'} or not parsed.hostname:
        raise StartupError('OLLAMA_HOST must be an http:// or https:// URL.')
    data = ollama_models(host)
    if data is None:
        if parsed.hostname not in LOCAL_HOSTS:
            raise StartupError('Configured remote Ollama server is unavailable. Local startup would not repair that connection.')
        executable = find_executable('ollama.exe', [
            Path(os.environ.get('LOCALAPPDATA', '')) / 'Programs' / 'Ollama' / 'ollama.exe',
        ])
        print('Starting Ollama server...', flush=True)
        start_console([executable, 'serve'])
        data = wait_for(lambda: ollama_models(host), 'Ollama server', timeout=60)
    available = {entry.get('name', entry.get('model', '')) for entry in data['models']}
    if model not in available:
        raise StartupError(f'Required model {model!r} is missing. Install it once with: ollama pull {model}')
    print(f'Ollama is reachable; model {model} is installed.', flush=True)
    for entry in data['models']:
        if entry.get('name', entry.get('model', '')) == model and isinstance(entry.get('size'), (int, float)):
            return entry['size']
    return None


def running_components(root, processes):
    return set(component_processes(root, processes))


def component_processes(root, processes):
    """Component name -> its processes. Programs that a component opened are not included."""
    import psutil
    running = {}
    for process in processes:
        try:
            info = process.info
            command = info.get('cmdline') or []
            cwd = info.get('cwd')
            if not cwd or Path(cwd).resolve() != root.resolve():
                continue
            for component in COMPONENTS + OPTIONAL_COMPONENTS:
                if '--component' in command:
                    index = command.index('--component') + 1
                    if index < len(command) and command[index] == component:
                        running.setdefault(component, []).append(process)
                        continue
                if ('ultron.agents.' + component in command
                        or any(Path(argument).name == 'run_ultron.py' and index + 1 < len(command)
                               and command[index + 1] == component for index, argument in enumerate(command))
                        or any(Path(argument).name == component + '.py' for argument in command[1:])):
                    running.setdefault(component, []).append(process)
        except (psutil.NoSuchProcess, psutil.AccessDenied, OSError):
            continue
    return running


def warm_ollama(host, model):
    """Exercise selected inference before starting a fresh microphone session."""
    from ultron.core.ollama_runtime import OllamaRuntimeConfig, model_keep_alive
    try:
        config = OllamaRuntimeConfig.from_env(host=host, model=model)
        options = {'num_predict': 8, 'temperature': 0}
        for key, value in config.load_options():
            options[key] = value
        payload = {'model': model, 'messages': [{'role': 'user', 'content': 'Count from one to eight.'}],
                   'stream': False, 'keep_alive': model_keep_alive(), 'options': options}
        if config.think is not None:
            payload['think'] = config.think
        request = Request(host.rstrip('/') + '/api/chat', data=json.dumps(payload).encode(),
                          headers={'Content-Type': 'application/json'}, method='POST')
        print(f'Warming {model} before microphone startup (up to 300 seconds)...', flush=True)
        started = time.monotonic()
        with build_opener(ProxyHandler({})).open(request, timeout=300) as response:
            result = json.load(response)
        if not isinstance(result, dict) or result.get('error') or result.get('done') is not True:
            raise ValueError('Ollama did not return a completed warmup response')
        timing = {'wall_seconds': round(time.monotonic() - started, 3)}
        for field in ('load_duration', 'prompt_eval_duration', 'eval_duration', 'eval_count'):
            value = result.get(field)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                timing[field.replace('_duration', '_seconds')] = round(value / 1e9, 3) if field.endswith('_duration') else value
        print('[WARMUP TIMING] ' + json.dumps(timing), flush=True)
        print(f'Model warmup complete in {time.monotonic() - started:.1f}s. Starting components.', flush=True)
    except (OSError, ValueError) as exc:
        raise StartupError(f'Model warmup failed; microphone not started: {exc}') from exc


def launch_all(selected, python, psutil, timings=None, launch=None):
    """Start dependencies in parallel, open components as early as is safe."""
    timings = timings or Timings()
    nats_url = os.getenv('NATS_URL', 'nats://127.0.0.1:4222')
    host = os.getenv('OLLAMA_HOST', 'http://127.0.0.1:11434')
    model = os.getenv('LLM_MODEL', 'qwen3:8b')
    launch = launch or (lambda component: start_console(component_command(python, component)))

    def open_components(names, existing):
        for component in names:
            if component in existing:
                print(f'{component} is already running; skipped.', flush=True)
                continue
            launch(component)
            print(f'Launched {component}.', flush=True)

    with ThreadPoolExecutor(max_workers=2) as pool:
        ollama = pool.submit(timings.run, 'Ollama ready', ensure_ollama, host, model)
        timings.run('NATS ready', ensure_nats, nats_url)
        existing = running_components(ROOT, psutil.process_iter(['cmdline', 'cwd']))
        open_components([c for c in selected if c not in AFTER_WARMUP], existing)
        model_bytes = ollama.result()  # re-raises a missing model or unreachable Ollama
    if existing:
        print('Existing components detected; warmup skipped. Stop all components for a fresh model trial.', flush=True)
    else:
        warning = memory_warning(model_bytes, psutil)
        if warning:
            print(warning, flush=True)
        timings.run('Model warmup', warm_ollama, host, model)
        placement = model_placement(host, model)
        if placement:
            print(placement[1], flush=True)
    open_components([c for c in selected if c in AFTER_WARMUP], existing)
    print(timings.report(), flush=True)
    return timings


def model_placement(host, model, opener=None):
    """How much of the loaded model sits in GPU memory, from Ollama's /api/ps.

    Returns (fraction_on_gpu, message) or None if Ollama does not say.
    """
    opener = opener or build_opener(ProxyHandler({}))
    try:
        with opener.open(host.rstrip('/') + '/api/ps', timeout=5) as response:
            data = json.load(response)
    except (OSError, ValueError):
        return None
    for entry in data.get('models') or []:
        if entry.get('name') != model and entry.get('model') != model:
            continue
        size, vram = entry.get('size'), entry.get('size_vram')
        if not isinstance(size, (int, float)) or not isinstance(vram, (int, float)) or size <= 0:
            return None
        share = max(0.0, min(1.0, vram / size))
        if share >= 0.99:
            return share, f'[MODEL PLACEMENT] {model}: 100% on the GPU.'
        return share, (f'[MODEL PLACEMENT] WARNING: only {share:.0%} of {model} is on the GPU; '
                       f'the rest runs on the CPU, which makes loading and every reply much slower. '
                       f'Close GPU-heavy apps, check "ollama ps", and see docs/getting-started.md.')
    return None


GB = 1024 ** 3
# Loading needs roughly the model's size in free RAM as a staging area before it
# reaches the GPU, plus headroom. Below that, Windows pages to disk and a load
# that takes ~10 s took 3+ minutes on a real 16 GB laptop.
MEMORY_HEADROOM = 1.5 * GB


def memory_warning(model_bytes, psutil, top=5):
    """A warning (or None) when free RAM is too low to load the model quickly."""
    needed = (model_bytes or 5.5 * GB) + MEMORY_HEADROOM
    try:
        available = psutil.virtual_memory().available
    except Exception:
        return None
    if available >= needed:
        return None
    users = []
    for process in psutil.process_iter(['name', 'memory_info']):
        try:
            info = process.info
            users.append((info['memory_info'].rss, info['name'] or '?'))
        except Exception:
            continue
    totals = {}
    for rss, name in users:
        totals[name] = totals.get(name, 0) + rss
    biggest = sorted(totals.items(), key=lambda item: item[1], reverse=True)[:top]
    listing = ', '.join(f'{name} {size / GB:.1f} GB' for name, size in biggest)
    return (f'[MEMORY] WARNING: only {available / GB:.1f} GB of RAM is free; loading the model needs about '
            f'{needed / GB:.1f} GB. Windows will page to disk and the load can take minutes instead of seconds. '
            f'Close some programs first. Biggest users: {listing}.')


@contextmanager
def startup_lock(purpose=''):
    # Serializes launch attempts for this checkout; never locks other projects.
    import msvcrt
    location = Path(os.environ.get('LOCALAPPDATA', str(Path.home()))) / 'ULTRON' / 'startup'
    location.mkdir(parents=True, exist_ok=True)
    identity = hashlib.sha256(str(ROOT).casefold().encode()).hexdigest()[:20]
    with (location / (identity + purpose + '.lock')).open('a+b') as handle:
        handle.seek(0, os.SEEK_END)
        if handle.tell() == 0:
            handle.write(b'0'); handle.flush()
        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise StartupError('Another launcher is already starting this checkout.') from exc
        try:
            yield
        finally:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


def watch_components(launched, python, psutil):
    """Keep the parts running until they are all closed."""
    from ultron.cli import guard  # needs packages that main() checks for first

    def find():
        return component_processes(ROOT, psutil.process_iter(['cmdline', 'cwd']))

    def adopt(names):
        # A virtual environment runs each part as two processes; the older one ends last.
        return {name: guard.Adopted(min(found, key=lambda process: process.create_time()))
                for name, found in find().items() if name in names}

    def kill(name, process):
        for found in find().get(name, []):
            try:
                found.kill()
            except psutil.Error:
                pass  # It ended by itself.
        if isinstance(process, subprocess.Popen):
            process.kill()

    nats_url = os.getenv('NATS_URL', 'nats://127.0.0.1:4222')
    host = os.getenv('OLLAMA_HOST', 'http://127.0.0.1:11434')
    model = os.getenv('LLM_MODEL', 'qwen3:8b')
    services = []
    if urlparse(nats_url).hostname in LOCAL_HOSTS:
        services.append(('message bus', lambda: nats_ready(nats_url), lambda: ensure_nats(nats_url), 5, 2))
    if urlparse(host).hostname in LOCAL_HOSTS:
        services.append(('model server', lambda: ollama_models(host) is not None, lambda: ensure_ollama(host, model), 15, 3))
    parts = {**adopt(set(COMPONENTS) - set(launched)), **launched}
    watcher = guard.Guard(parts, lambda name: restart_component(python, name), kill, adopt)
    asyncio.run(guard.watch(watcher, nats_url, services))


def minimise_window():
    import ctypes
    window = ctypes.windll.kernel32.GetConsoleWindow()
    if window:
        ctypes.windll.user32.ShowWindow(window, 6)  # SW_MINIMIZE


def run_component(component):
    from ultron.control.session_logs import capture_console
    with capture_console(ROOT, component), crash_log(component):
        return _run_component(component)


@contextmanager
def crash_log(component):
    """Record crashes inside native libraries, which print nothing otherwise."""
    import faulthandler
    path = ROOT / 'runtime' / 'logs' / f'{component}-crash.log'
    with path.open('w' if path.exists() and path.stat().st_size > 500_000 else 'a') as file:
        faulthandler.enable(file)
        try:
            yield
        finally:
            faulthandler.disable()


def note_stop_request():
    """An event that is set when you press Ctrl+C or close this window."""
    import ctypes
    asked = threading.Event()
    if sys.platform != 'win32':
        return asked

    @ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_uint)
    def handler(kind):
        asked.set()
        return 0  # Python still handles it as usual.
    asked.handler = handler  # Windows keeps only the address.
    ctypes.windll.kernel32.SetConsoleCtrlHandler(handler, 1)
    return asked


def _run_component(component):
    stop_asked = note_stop_request()
    os.chdir(ROOT)
    sys.argv = [component]
    code = 0
    try:
        runpy.run_module('ultron.agents.' + component, run_name='__main__')
    except KeyboardInterrupt:
        print('\nComponent stopped.')
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 1
    except Exception:
        traceback.print_exc()
        code = 1
    # The guard restarts a part that ended by itself, even without an error.
    return 0 if stop_asked.is_set() else code or 1


def watch_until_closed(launched, python, psutil):
    from ultron.control.session_logs import capture_console
    try:
        with startup_lock('-guard'), capture_console(ROOT, 'guard'):
            print('This window restarts parts that crash. Keep it open; closing it turns that off.', flush=True)
            minimise_window()
            watch_components(launched, python, psutil)
            print('Every part is closed.')
    except StartupError:
        print('Another start window is already watching these parts.')
    except KeyboardInterrupt:
        print('Crash recovery is off. The parts keep running.')
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--component', choices=COMPONENTS + OPTIONAL_COMPONENTS, help=argparse.SUPPRESS)
    parser.add_argument('--presence', action='store_true',
                        help='Let the camera notice you sit down (face presence). Off by default.')
    args = parser.parse_args()
    if os.name != 'nt':
        print('This launcher currently supports Windows only.')
        return 1
    python = ROOT / '.venv' / 'Scripts' / 'python.exe'
    if not python.is_file():
        print('Project virtual environment is missing: .venv\\Scripts\\python.exe')
        return 1
    if Path(sys.executable).resolve() != python.resolve():
        return subprocess.call([str(python), str(ROOT / "run_ultron.py"), "start", *sys.argv[1:]])
    try:
        missing = [name for name in ('dotenv', 'psutil', 'keyboard', 'edge_tts', 'pygame', 'nats',
                                    'ollama', 'numpy', 'sounddevice', 'faster_whisper', 'ctranslate2')
                   if importlib.util.find_spec(name) is None]
        if missing:
            raise StartupError('Missing project packages: ' + ', '.join(missing) + '. Install the project requirements in .venv.')
        from dotenv import load_dotenv
        import psutil
        load_dotenv(ROOT / '.env', override=False)
        if args.component:
            return run_component(args.component)
        if args.presence:
            os.environ['ULTRON_PRESENCE'] = '1'  # inherited by the vision service window
        selected = COMPONENTS
        for component in selected:
            if not (ROOT / 'src' / 'ultron' / 'agents' / (component + '.py')).is_file():
                raise StartupError(f'Missing source file: {component}.py')
        launched = {}
        def launch(component):
            launched[component] = start_console(component_command(python, component))
        with startup_lock():
            launch_all(selected, python, psutil, launch=launch)
        print('Wait for the voice listener to finish calibration and show STANDBY MODE.')
        print('Stop each component with Ctrl+C in its window. Docker and Ollama remain running.')
        return watch_until_closed(launched, python, psutil)
    except (StartupError, OSError, subprocess.TimeoutExpired) as exc:
        print(f'Startup stopped: {exc}', flush=True)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
