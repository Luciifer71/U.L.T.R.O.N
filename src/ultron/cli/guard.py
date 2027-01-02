"""Restart the parts of ULTRON that crash or freeze. Runs in the start window.

A part you stop yourself (Ctrl+C or closing its window) stays closed. A part that keeps
failing is left off. Requests are never repeated, so no action can happen twice.
"""
from __future__ import annotations

import asyncio
from collections import deque
import json
import threading
import time

from ultron.control.operations import HEARTBEAT_SUBJECT

TICK = 1.0
FROZEN_SECONDS = 90  # without a heartbeat; they normally come every 5 seconds
LOADING_SECONDS = 600  # before the first heartbeat, while speech models load or download
SLEPT_SECONDS = 15  # a longer gap between two ticks means the PC was asleep
DELAYS = (2, 10, 30)  # before the first, second and third restart
WINDOW_SECONDS = 600
SEARCH_SECONDS = 30  # how often to look for a closed part that you started again
# Exit codes of a part you stopped: Ctrl+C, and Windows closing a console window.
STOPPED = {0, 0xC000013A}
VOICE = 'action_daemon'
SPOKEN = {'action_daemon': 'voice', 'brain_agent': 'brain', 'voice_listener': 'listener', 'vision_service': 'camera service'}
HEARTBEAT_NAMES = {'action_daemon': 'action_daemon', 'brain': 'brain_agent', 'listener': 'voice_listener', 'vision': 'vision_service'}


class Limit:
    """At most three restarts in ten minutes."""

    def __init__(self):
        self.times = deque()

    def next_delay(self, now):
        """Seconds to wait before another restart, or None when there were too many."""
        while self.times and now - self.times[0] > WINDOW_SECONDS:
            self.times.popleft()
        if len(self.times) == len(DELAYS):
            return None
        self.times.append(now)
        return DELAYS[len(self.times) - 1]


class Adopted:
    """A part started by something else: waits in a thread, because its exit code is lost afterwards."""

    def __init__(self, process):
        self.pid, self.code, self.ended = process.pid, None, False
        threading.Thread(target=self._wait, args=(process,), daemon=True).start()

    def _wait(self, process):
        try:
            self.code = process.wait()
        except Exception:
            pass
        self.ended = True

    def poll(self):
        return (0 if self.code is None else self.code) if self.ended else None


class Part:
    def __init__(self, process, now):
        self.limit = Limit()
        self.retry_at = None
        self.news = ''  # said once it is working again
        self.run(process, now)

    def run(self, process, now):
        self.process, self.since, self.seen, self.retry_at = process, now, False, None


class Guard:
    """Decides what to restart; ``start``, ``kill`` and ``find`` do it."""

    def __init__(self, processes, start, kill, find, clock=time.monotonic):
        self.start, self.kill, self.find, self.clock = start, kill, find, clock
        now = clock()
        self.parts = {name: Part(process, now) for name, process in processes.items()}
        self.ticked = self.searched = now
        self.to_say = []

    def heard(self, name):
        part = self.parts.get(name)
        if part and part.process:
            part.since, part.seen = self.clock(), True
            if part.news:
                self.say(part.news)
                part.news = ''

    def say(self, text):
        print('[GUARD] ' + text, flush=True)
        self.to_say.append(text)

    def patience(self):
        """Start waiting for heartbeats afresh: the PC slept or the bus was away."""
        for part in self.parts.values():
            part.since = self.clock()

    def tick(self):
        now = self.clock()
        if now - self.ticked > SLEPT_SECONDS:
            self.patience()
        self.ticked = now
        for name, part in self.parts.items():
            if part.process is None:
                if part.retry_at is not None and now >= part.retry_at:
                    self._restart(name, part, now)
                continue
            code = part.process.poll()
            if code is not None:
                if code & 0xFFFFFFFF in STOPPED:
                    part.process = None
                    print(f'[GUARD] You closed {name}, so it stays closed.', flush=True)
                else:
                    self._failed(name, part, now, f'stopped (code {code & 0xFFFFFFFF:#x})', 'stopped')
            elif now - part.since > (FROZEN_SECONDS if part.seen else LOADING_SECONDS):
                self.kill(name, part.process)
                self._failed(name, part, now, 'did not respond', 'froze')
        if now - self.searched > SEARCH_SECONDS:
            self.searched = now
            idle = [name for name, part in self.parts.items() if part.process is None and part.retry_at is None]
            if idle:
                found = self.find(idle)
                for name in idle:
                    if name in found:
                        self.parts[name].run(found[name], now)
                        print(f'[GUARD] Watching {name} again.', flush=True)

    def _failed(self, name, part, now, detail, spoken):
        part.process, delay = None, part.limit.next_delay(now)
        print(f'[GUARD] {name} {detail}.', flush=True)
        if delay is None:
            part.news = ''
            self.say(f'My {SPOKEN[name]} keeps failing, so I left it off. The reason is in runtime/logs/{name}.log.')
        else:
            part.retry_at, part.news = now + delay, f'My {SPOKEN[name]} {spoken}, so I restarted it.'
            print(f'[GUARD] Restarting {name} in {delay} seconds.', flush=True)

    def _restart(self, name, part, now):
        try:
            part.run(self.start(name), now)
        except OSError as error:
            self._failed(name, part, now, f'could not start ({error})', 'stopped')

    def finished(self):
        return all(part.process is None and part.retry_at is None for part in self.parts.values())

    def speech(self):
        """Messages that can be spoken now; they wait while the voice itself is restarting."""
        voice = self.parts.get(VOICE)
        if voice and (voice.retry_at is not None or (voice.process and not voice.seen)):
            return []
        ready, self.to_say = self.to_say, []
        return ready


async def watch_service(guard, name, healthy, start, interval, misses):
    """Start a local server again after several failed checks in a row."""
    limit, missed = Limit(), 0
    while True:
        await asyncio.sleep(interval)
        try:
            missed = 0 if await asyncio.to_thread(healthy) else missed + 1
            if missed < misses:
                continue
            missed = 0
            delay = limit.next_delay(guard.clock())
            if delay is None:
                guard.say(f'My {name} keeps stopping, so I left it off.')
                return
            print(f'[GUARD] The {name} is not answering; starting it.', flush=True)
            await asyncio.to_thread(start)
            guard.say(f'My {name} stopped, so I restarted it.')
        except Exception as error:
            print(f'[GUARD] {name}: {error}', flush=True)


async def watch(guard, url, services):
    """Run until every part is closed. ``services`` are (name, healthy, start, interval, misses)."""
    from nats.aio.client import Client as NATS
    nc = NATS()

    async def heartbeat(msg):
        try:
            guard.heard(HEARTBEAT_NAMES.get(json.loads(msg.data)['component']))
        except (ValueError, KeyError, TypeError):
            pass

    async def reconnected():
        guard.patience()

    async def quiet(error):
        pass  # The library would print every failed attempt while the bus restarts.

    await nc.connect(url, max_reconnect_attempts=-1, reconnect_time_wait=2, reconnected_cb=reconnected, error_cb=quiet)
    await nc.subscribe(HEARTBEAT_SUBJECT, cb=heartbeat)
    guard.patience()
    jobs = [asyncio.create_task(watch_service(guard, *service)) for service in services]
    try:
        while not guard.finished():
            if not nc.is_connected:
                guard.patience()  # No heartbeat can arrive.
            guard.tick()
            if nc.is_connected:
                for text in guard.speech():
                    await nc.publish('ultron.voice', json.dumps({'text': text, 'speech': text, 'speechTtl': 60}).encode())
            await asyncio.sleep(TICK)
    finally:
        for job in jobs:
            job.cancel()
        await nc.close()
