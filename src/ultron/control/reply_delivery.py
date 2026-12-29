"""Bounded speech delivery and a separate read-only request lane."""
import asyncio
from collections import deque
import json
import re
import time

from ultron.control.earthquakes import Earthquakes, quake_request
from ultron.control.intent_guard import contains_execution_claim
from ultron.control.read_requests import read_request_kinds, read_request_reply
from ultron.control.vault import VaultError, add_note, note_to_add, vault_root
from ultron.gestures.activation import CONTROL_SUBJECT as VISION_CONTROL, gesture_command


# The first sentence of a reply, sent while the model is still writing the rest.
# Only the action daemon listens here; everyone else gets the complete reply.
VOICE_PART_SUBJECT = 'ultron.voice.part'
MIN_FIRST_SENTENCE = 20  # characters; shorter openings are not worth a separate download
_SENTENCE_END = re.compile(r'[.!?]["\')]?(?=\s)')
_NOT_AN_END = re.compile(r'(?:\b(?:mr|mrs|ms|dr|st|vs|etc|no|e\.g|i\.e|[a-z])|\d)\.$', re.I)


def first_sentence(text):
    """The first complete sentence of a reply still being written, or None."""
    text = text.lstrip()
    for match in _SENTENCE_END.finditer(text):
        sentence = text[:match.end()]
        if len(sentence) >= MIN_FIRST_SENTENCE and not _NOT_AN_END.search(sentence):
            return sentence
    return None


class EarlySpeech:
    """Sends the first sentence of one reply to be spoken, at most once."""
    def __init__(self, send, stopped):
        self.send, self.stopped = send, stopped
        self.spoken = None

    async def on_text(self, text):
        if self.spoken or '<tool_call>' in text or self.stopped():
            return
        sentence = first_sentence(text)
        # A sentence that says something was done waits for the brain's checks.
        if sentence and not contains_execution_claim(sentence):
            self.spoken = sentence
            await self.send(sentence)

    def rest(self, reply):
        """What is still to be said: all of it if the final reply turned out different."""
        reply = reply.lstrip()
        if self.spoken and reply.startswith(self.spoken):
            return reply[len(self.spoken):].strip()
        return reply


class SpeechQueue:
    def __init__(self, speak, *, clock=time.monotonic, limit=16):
        self.speak = speak
        self.clock = clock
        self.limit = limit
        self.pending = deque()
        self.ready = asyncio.Event()
        self.active = None
        self.active_key = None
        self.recent = {}

    def submit(self, text, key=None, ttl=None, rest=None):
        """``rest`` is a future with the remainder of a reply that is still being written."""
        if not text:
            return False
        now = self.clock()
        self.recent = {k: v for k, v in self.recent.items() if now - v < 10}
        if key:
            if key == self.active_key or key in self.recent:
                return False
            self.pending = deque(item for item in self.pending if item[1] != key)
        if len(self.pending) >= self.limit:
            self.pending.popleft()  # Speech only; never physical actions.
        self.pending.append((text, key, now + ttl if ttl else None, rest))
        self.ready.set()
        return True

    async def cancel(self):
        self.pending.clear()
        self.ready.clear()
        if self.active:
            self.active.cancel()
            try:
                await self.active
            except asyncio.CancelledError:
                pass

    async def run(self):
        try:
            while True:
                await self.ready.wait()
                while self.pending:
                    text, key, deadline, rest = self.pending.popleft()
                    if deadline is not None and self.clock() > deadline:
                        continue
                    self.active_key = key
                    self.active = asyncio.create_task(self.speak(text, rest) if rest else self.speak(text))
                    try:
                        await self.active
                    except asyncio.CancelledError:
                        if asyncio.current_task().cancelling():
                            raise
                    finally:
                        if key:
                            self.recent[key] = self.clock()
                        self.active = None
                        self.active_key = None
                self.ready.clear()
        finally:
            await self.cancel()


class IntentInbox:
    """NATS callbacks return promptly; mutating actions remain sequential."""
    def __init__(self, brain, nc, handle, classify, limit=16):
        self.brain, self.nc, self.handle, self.classify = brain, nc, handle, classify
        self.pending = asyncio.Queue(maxsize=limit)
        self.earthquakes = Earthquakes()
        self.lookups = set()  # running web lookups; asyncio only keeps weak references

    async def receive(self, msg):
        started = time.perf_counter()
        try:
            data = json.loads(msg.data.decode())
            if not isinstance(data, dict):
                return
            prompt = str(data.get('prompt', '')).strip()
            if not prompt:
                return
        except (ValueError, UnicodeError):
            return
        gesture = gesture_command(prompt)
        if gesture:
            await self._gesture_mode(gesture, data.get('requestId'))
            print(f'[FAST REPLY] kind={gesture} handler_seconds={time.perf_counter() - started:.3f}', flush=True)
            return
        quake = quake_request(prompt)
        if quake:
            # In the background: a slow download must not hold up "stop speaking".
            lookup = asyncio.create_task(self._earthquakes(quake, data.get('requestId'), started))
            self.lookups.add(lookup)
            lookup.add_done_callback(self.lookups.discard)
            return
        note, vault = note_to_add(prompt), vault_root()
        if note and vault:  # Without a vault, the brain handles it as before.
            await self._add_note(vault, note, data.get('requestId'))
            print(f'[FAST REPLY] kind=note handler_seconds={time.perf_counter() - started:.3f}', flush=True)
            return
        stop = prompt.lower().strip(' .!?') in {'stop speaking', 'cancel speech', 'be quiet'}
        reads = read_request_kinds(prompt) if not stop else None
        kind = '+'.join(reads) if reads else self.classify(prompt)
        if stop or kind:
            player = getattr(self.brain, 'youtube_playback', None)
            if player is not None:
                player.clear_choice()
            if stop:
                await self.nc.publish('ultron.voice.cancel', b'{}')
                reply = 'Speech cancelled. Running actions were not cancelled.'
            elif reads:
                reply = await asyncio.to_thread(read_request_reply, reads, self.brain.google_updates)
            else:
                reply = self.brain.google_updates.spoken_reply(kind)
            speech = reply
            if reads == ('capabilities',):
                speech = ('I can open apps and files, search websites, report system stats, '
                          'play songs through YouTube or connected Spotify. '
                          'Google email and calendar updates need setup. The full capability list is in the terminal.')
            payload = {'text': reply, 'speech': '' if stop else speech,
                       'silent': stop, 'requestId': data.get('requestId'),
                       # A repeated key is not spoken again for ten seconds; always repeat the time.
                       'statusKey': 'google-' + kind if kind and not (reads and {'clock', 'date', 'disk'} & set(reads)) else None,
                       'speechTtl': 20, 'execution': {'success': True, 'error': None}}
            await self.nc.publish('ultron.voice', json.dumps(payload).encode())
            print(f'[FAST REPLY] kind={kind or "speech-control"} handler_seconds={time.perf_counter() - started:.3f} ' + reply, flush=True)
            return
        try:
            self.pending.put_nowait(msg)
        except asyncio.QueueFull:
            await self.nc.publish('ultron.voice', json.dumps({
                'text': 'The command queue is full. Please wait before trying again.',
                'requestId': data.get('requestId'), 'statusKey': 'queue-full',
                'execution': {'success': False, 'error': 'queue_full'}}).encode())

    async def _earthquakes(self, request, request_id, started):
        reply = await asyncio.to_thread(self.earthquakes.reply, request)
        await self.nc.publish('ultron.voice', json.dumps({
            'text': reply, 'speech': reply, 'requestId': request_id, 'speechTtl': 20,
            'execution': {'success': True, 'error': None}}).encode())
        print(f'[FAST REPLY] kind=earthquakes handler_seconds={time.perf_counter() - started:.3f}', flush=True)

    async def _add_note(self, vault, note, request_id):
        try:
            reply, error = await asyncio.to_thread(add_note, vault, note), None
        except VaultError as exc:
            reply, error = str(exc), 'note'
        await self.nc.publish('ultron.voice', json.dumps({
            'text': reply, 'speech': reply, 'requestId': request_id, 'speechTtl': 20,
            'execution': {'success': error is None, 'error': error}}).encode())

    async def _gesture_mode(self, command, request_id):
        """Ask the vision service to switch gesture mode and say what happened."""
        try:
            reply = await self.nc.request(VISION_CONTROL, json.dumps(
                {'command': command, 'source': 'voice'}).encode(), timeout=1.5)
            state = json.loads(reply.data.decode())
            silent = False
            if command in ('calibrate', 'calibrate_pinch', 'calibrate_motion'):
                # The vision service speaks each calibration step itself.
                ok = bool(state.get('calibrating'))
                silent = ok
                text = 'Starting gesture calibration.' if ok else (
                    "I couldn't start calibration: " + str(state.get('error') or 'the air mouse is off') + '.')
            elif command == 'calibrate_cancel':
                ok = True
                text = 'Calibration cancelled.'
            elif state.get('gesture'):
                text = 'Gesture mode on. Show me your hands.'
            elif command == 'gesture_on':
                text = "I couldn't start gesture mode: " + str(state.get('error') or 'the camera is unavailable') + '.'
            else:
                text = 'Gesture mode off.'
            if command in ('gesture_on', 'gesture_off'):
                ok = bool(state.get('gesture')) == (command == 'gesture_on')
        except Exception:
            text = 'The vision service is not running, so gesture mode is unavailable.'
            ok = silent = False
        await self.nc.publish('ultron.voice', json.dumps({
            'text': text, 'speech': text, 'silent': silent, 'requestId': request_id,
            'execution': {'success': ok, 'error': None if ok else 'gesture_mode'}}).encode())

    def clear_pending(self):
        """Drop queued (not yet started) requests; returns how many were dropped."""
        cleared = 0
        while True:
            try:
                self.pending.get_nowait()
            except asyncio.QueueEmpty:
                return cleared
            self.pending.task_done()
            cleared += 1

    async def run(self):
        while True:
            msg = await self.pending.get()
            try:
                await self.handle(msg)
            finally:
                self.pending.task_done()
