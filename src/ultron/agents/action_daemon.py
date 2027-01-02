import asyncio
import io
import json
import logging
import os
import time
from typing import Any, Dict

import edge_tts
import pygame
from nats.aio.client import Client as NATS
from ultron.control.reply_delivery import VOICE_PART_SUBJECT, SpeechQueue
from ultron.control.operations import OPS_PREFIX, heartbeat_loop
from ultron.control.pointer_input import POINTER_SUBJECT, VISION_STATE_SUBJECT, PointerController
from ultron.control.window_control import WINDOW_SUBJECT, WindowController
from ultron.control.keyboard_input import SHORTCUT_SUBJECT, ShortcutController

NATS_URL = os.getenv("NATS_URL", "nats://127.0.0.1:4222")
# The daemon speaks replies. It deliberately does not subscribe to "ultron.>":
# a wildcard let any bus message reach speech or desktop actions without the
# brain's checks. The old experiment's "ultron.gestures" (FIST DETECTED locked
# the PC) and "ultron.audio" handlers were removed: gesture mode replaced them.
VOICE_SUBJECT = "ultron.voice"
SUBJECTS = (VOICE_SUBJECT,)

# How long to wait, microphone closed, for the rest of a reply after its first sentence.
REST_TIMEOUT_SEC = 60

# Voice configuration tuned for Ultron's dark, imposing tone
ULTRON_VOICE = "en-US-ChristopherNeural"
ULTRON_PITCH = "-12Hz"
ULTRON_RATE = "-2%"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("UltronDaemon")


class UltronVoiceEngine:
    """Non-blocking streaming TTS Engine with hardware-bound sequential acoustic lock."""

    def __init__(self, nats_client: NATS, loop: asyncio.AbstractEventLoop):
        self.nc = nats_client
        self.loop = loop
        self._lock = asyncio.Lock()
        self.speaking = False
        self.state_version = time.time_ns()
        pygame.mixer.init(frequency=24000)

    async def _notify_speaking_state(self, is_speaking: bool):
        """Notifies the voice listener when Ultron is emitting sound to prevent acoustic loops."""
        self.speaking = is_speaking
        self.state_version = time.time_ns()
        if self.nc and self.nc.is_connected:
            try:
                await self.nc.publish(
                    "ultron.status.speaking",
                    json.dumps({"speaking": is_speaking, "version": self.state_version}).encode(),
                )
                await asyncio.wait_for(self.nc.flush(), timeout=1)
            except Exception as e:
                logger.error(f"[ULTRON VOICE STATUS ERROR]: {e}")

    async def _synthesize(self, text: str) -> bytes:
        communicate = edge_tts.Communicate(
            text,
            ULTRON_VOICE,
            pitch=ULTRON_PITCH,
            rate=ULTRON_RATE,
        )
        audio_data = bytearray()
        async with asyncio.timeout(20):
            async for chunk in communicate.stream():
                if chunk["type"] == "audio":
                    audio_data.extend(chunk["data"])
        if not audio_data:
            raise RuntimeError('Speech synthesis returned no audio')
        logger.info('[TTS READY]: synthesized_bytes=%d', len(audio_data))
        return bytes(audio_data)

    async def _play(self, audio_data: bytes):
        sound_file = io.BytesIO(audio_data)
        pygame.mixer.music.load(sound_file)
        pygame.mixer.music.play()
        if not pygame.mixer.music.get_busy():
            raise RuntimeError('Audio mixer did not start playback')
        started = time.monotonic()
        logger.info('[TTS PLAYBACK STARTED]: mixer active; physical audibility unverified')
        async with asyncio.timeout(90):
            while pygame.mixer.music.get_busy():
                await asyncio.sleep(0.05)
        logger.info('[TTS PLAYBACK FINISHED]: elapsed_seconds=%.3f', time.monotonic() - started)

    async def _prepare_rest(self, rest) -> bytes | None:
        """Download the rest of a reply while its first sentence is playing."""
        async with asyncio.timeout(REST_TIMEOUT_SEC):
            text = await rest
        if not text:
            return None
        logger.info(f'>>> [ULTRON SPEAKING]: "{text}"')
        return await self._synthesize(text)

    async def speak_and_wait(self, text: str, rest=None):
        """Wait for mixer playback; software status cannot prove physical audibility.

        With ``rest`` (a future), the microphone stays closed until that is spoken too.
        """
        if not text:
            return

        async with self._lock:
            logger.info(f'>>> [ULTRON SPEAKING]: "{text}"')
            preparing = asyncio.create_task(self._prepare_rest(rest)) if rest else None
            try:
                await self._notify_speaking_state(True)
                await self._play(await self._synthesize(text))
                if preparing:
                    audio_data = await preparing
                    if audio_data:
                        await self._play(audio_data)

            except TimeoutError:
                logger.error('[ULTRON VOICE ERROR]: Speech timed out; stopping playback and releasing microphone gate.')
            except Exception as e:
                logger.error(f"[ULTRON VOICE ERROR]: {e}")

            finally:
                if preparing:
                    preparing.cancel()
                    await asyncio.gather(preparing, return_exceptions=True)
                pygame.mixer.music.stop()
                # Buffer gap to absorb room reverberation
                await asyncio.sleep(0.3)
                await self._notify_speaking_state(False)


class ActionDaemon:

    def __init__(self, nats_url: str = NATS_URL):
        self.nats_url = nats_url
        self.nc = NATS()
        self.voice: UltronVoiceEngine = None
        self._shutdown_event = asyncio.Event()
        self.rests = {}  # task id -> future with the rest of a reply being written
        # Air mouse (gesture stage G2): acts only while gesture mode is on.
        self.pointer = PointerController.for_this_platform()
        # Window gestures (G3): throw to another monitor, two-hand resize. Gesture mode only.
        self.windows = WindowController.for_this_platform()
        # Shortcut gestures (G4): media, volume, copy/paste, screenshot, lock. Gesture mode only.
        self.shortcuts = ShortcutController.for_this_platform()

    async def speak_and_wait(self, text: str, rest=None):
        """Delegates voice execution to UltronVoiceEngine."""
        if not text or not self.voice:
            return
        await self.voice.speak_and_wait(text, rest)

    def _rest_of(self, task_id: str) -> asyncio.Future:
        """Created by whichever message arrives first: the subjects have no shared order."""
        if task_id not in self.rests:
            self.rests[task_id] = asyncio.get_running_loop().create_future()
            for old in list(self.rests)[:-8]:
                del self.rests[old]
        return self.rests[task_id]

    async def part_handler(self, msg):
        """Speak the first sentence of a reply that is still being written."""
        try:
            payload = json.loads(msg.data.decode())
            text, task_id = payload["speech"], payload["taskId"]
        except (ValueError, KeyError, TypeError):
            return
        if isinstance(text, str) and text and isinstance(task_id, str):
            self.speech_queue.submit(text, rest=self._rest_of(task_id))

    async def message_handler(self, msg):
        """Speak replies. Nothing else."""
        if msg.subject not in SUBJECTS or msg.subject.startswith(OPS_PREFIX):
            return
        try:
            payload: Dict[str, Any] = json.loads(msg.data.decode())
        except (json.JSONDecodeError, UnicodeDecodeError):
            logger.error(f"[DAEMON ERROR] Invalid JSON on subject '{msg.subject}'")
            return
        if not isinstance(payload, dict):
            return
        try:
            speech_text = payload.get("speech") if "speech" in payload else payload.get("text")
            if payload.get("continues") and isinstance(payload.get("taskId"), str):
                # Its first sentence is already being spoken, or was cancelled with the rest.
                rest = self._rest_of(payload["taskId"])
                if not rest.done():
                    rest.set_result("" if payload.get("silent") else speech_text)
                return
            if speech_text and not payload.get("silent"):
                key = payload.get("statusKey")
                self.speech_queue.submit(speech_text, key=key if isinstance(key, str) else None,
                                         ttl=20 if key else None)
        except Exception as e:
            logger.error(f"[DAEMON ERROR] Failed to process message: {e}")

    async def start(self):
        # Retry forever: a restarted bus must never stop the daemon (the library
        # default gives up after about two minutes).
        await self.nc.connect(self.nats_url, max_reconnect_attempts=-1, reconnect_time_wait=2)

        if self.pointer.mouse is not None:
            self.pointer.mouse.up()  # A crash during a drag would leave the button pressed.

        # Capture running asyncio loop and bind Ultron Voice Engine
        loop = asyncio.get_running_loop()
        self.voice = UltronVoiceEngine(self.nc, loop=loop)

        self.speech_queue = SpeechQueue(self.speak_and_wait)
        speech_worker = asyncio.create_task(self.speech_queue.run())

        async def cancel_speech(msg):
            await self.speech_queue.cancel()

        async def voice_state(msg):
            if msg.reply:
                await self.nc.publish(msg.reply, json.dumps({
                    "speaking": self.voice.speaking,
                    "version": self.voice.state_version,
                }).encode())

        async def pointer_command(msg):
            try:
                payload = json.loads(msg.data.decode())
                if self.pointer.handle(payload) and isinstance(payload, dict) and payload.get("op") in ("down", "up"):
                    self.windows.pointer(payload["op"])
            except (json.JSONDecodeError, UnicodeDecodeError):
                pass
            except Exception as e:
                self.pointer.release()  # never leave the button pressed
                logger.error(f"[POINTER] {e}")

        async def vision_state(msg):
            try:
                state = json.loads(msg.data.decode())
                self.pointer.vision_state(state)
                self.windows.vision_state(state)
                self.shortcuts.vision_state(state)
            except (json.JSONDecodeError, UnicodeDecodeError):
                pass

        async def window_command(msg):
            try:
                payload = json.loads(msg.data.decode())
                if isinstance(payload, dict) and payload.get("op") == "throw":
                    await asyncio.sleep(0.05)  # let Windows finish the title-bar drag first
                self.windows.handle(payload)
            except (json.JSONDecodeError, UnicodeDecodeError):
                pass
            except Exception as e:
                logger.error(f"[WINDOW] {e}")

        await self.nc.subscribe(POINTER_SUBJECT, cb=pointer_command)
        await self.nc.subscribe(VISION_STATE_SUBJECT, cb=vision_state)
        async def shortcut_command(msg):
            try:
                self.shortcuts.handle(json.loads(msg.data.decode()))
            except (json.JSONDecodeError, UnicodeDecodeError):
                pass
            except Exception as e:
                logger.error(f"[SHORTCUT] {e}")

        await self.nc.subscribe(WINDOW_SUBJECT, cb=window_command)
        await self.nc.subscribe(SHORTCUT_SUBJECT, cb=shortcut_command)
        try:  # learn the current gesture state; off until the vision service says otherwise
            reply = await self.nc.request("ultron.vision.control", b'{"command": "status", "source": "daemon"}', timeout=1.5)
            state = json.loads(reply.data.decode())
            self.pointer.vision_state(state)
            self.windows.vision_state(state)
            self.shortcuts.vision_state(state)
        except Exception:
            pass
        await self.nc.subscribe("ultron.voice.cancel", cb=cancel_speech)
        await self.nc.subscribe("ultron.voice.state", cb=voice_state)
        await self.nc.subscribe(VOICE_PART_SUBJECT, cb=self.part_handler)
        for subject in SUBJECTS:
            await self.nc.subscribe(subject, cb=self.message_handler)
        await self.nc.flush()
        heartbeat = asyncio.create_task(heartbeat_loop(self.nc, "action_daemon"))
        logger.info(f"[ULTRON] Action daemon online. Subscribed to {', '.join(SUBJECTS)}.")
        self.speech_queue.submit("Ultron core action daemon online.")
        try:
            await self._shutdown_event.wait()
        finally:
            heartbeat.cancel()
            self.pointer.release()
            speech_worker.cancel()
            try:
                await speech_worker
            except asyncio.CancelledError:
                pass
            await self.nc.close()

async def main():
    # Instantiate your actual action daemon class defined in this file
    daemon = ActionDaemon()
    try:
        await daemon.start()
    except asyncio.CancelledError:
        pass


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\n[ULTRON] Action daemon offline.")
