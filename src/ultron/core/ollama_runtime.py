from __future__ import annotations

import asyncio
import logging
import json
import time
import os
import re
from dataclasses import dataclass

from ollama import AsyncClient


logger = logging.getLogger("ultron.ollama")


@dataclass(frozen=True, slots=True)
class OllamaRuntimeConfig:
    host: str = "http://127.0.0.1:11434"
    model: str = "qwen3:8b"
    startup_retry_sec: float = 3.0
    request_timeout_sec: float = 90.0
    retry_attempts: int = 3
    retry_backoff_sec: float = 1.5
    think: bool | None = None
    num_ctx: int | None = None
    temperature: float | None = None
    seed: int | None = None
    # False reads the model file in large chunks instead of memory-mapping it.
    # On some Windows PCs mmap loading crawls (disk 100% busy at ~30 MB/s).
    use_mmap: bool | None = None

    def load_options(self):
        """(name, value) pairs every request must send identically: a different
        value would make Ollama reload the model."""
        return [(key, value) for key, value in (('num_ctx', self.num_ctx), ('temperature', self.temperature),
                                                ('seed', self.seed), ('use_mmap', self.use_mmap))
                if value is not None]

    def __post_init__(self):
        if self.num_ctx is not None and self.num_ctx < 1:
            raise ValueError('LLM_CONTEXT must be positive')
        if self.temperature is not None and not 0 <= self.temperature <= 2:
            raise ValueError('LLM_TEMPERATURE must be between 0 and 2')

    @classmethod
    def from_env(cls, **kwargs):
        kwargs.setdefault('model', os.getenv('LLM_MODEL', 'qwen3:8b'))
        qwen3 = kwargs['model'] == 'qwen3:8b'
        thinking = os.getenv('LLM_THINKING', 'off' if qwen3 else 'default').strip().lower()
        if thinking not in {'default', 'off', 'on'}:
            raise ValueError('LLM_THINKING must be default, off, or on')
        context = os.getenv('LLM_CONTEXT', '4096' if qwen3 else '').strip()
        temperature = os.getenv('LLM_TEMPERATURE', '0' if qwen3 else '').strip()
        seed = os.getenv('LLM_SEED', '42' if qwen3 else '').strip()
        mmap = os.getenv('LLM_USE_MMAP', 'default').strip().lower()
        if mmap not in {'default', 'off', 'on'}:
            raise ValueError('LLM_USE_MMAP must be default, off, or on')
        return cls(**kwargs, think={'default': None, 'off': False, 'on': True}[thinking],
                   use_mmap={'default': None, 'off': False, 'on': True}[mmap],
                   num_ctx=int(context) if context else None,
                   temperature=float(temperature) if temperature else None,
                   seed=int(seed) if seed else None)


DEFAULT_KEEP_ALIVE = '10m'
_DURATION = re.compile(r'\d+(\.\d+)?(ms|s|m|h)')


def model_keep_alive():
    """How long Ollama keeps the model loaded after a request.

    ULTRON_MODEL_KEEP_ALIVE: a duration such as 30m or 2h, "forever" (or -1)
    to keep it loaded while Ollama runs, or 0 to unload at once. Loading can
    take minutes on some machines, so a longer value avoids paying that again;
    the cost is GPU memory held while idle. Invalid values fall back to 10m.
    """
    value = os.getenv('ULTRON_MODEL_KEEP_ALIVE', '').strip().lower()
    if value in {'forever', '-1'}:
        return -1  # Ollama expects a negative number, not a string, for "forever"
    if value == '0':
        return 0
    if _DURATION.fullmatch(value):
        return value
    return DEFAULT_KEEP_ALIVE


class OllamaRuntime:
    """Production runtime boundary for ULTRON's Ollama dependency."""

    def __init__(self, config: OllamaRuntimeConfig) -> None:
        if config.retry_attempts < 1:
            raise ValueError("retry_attempts must be >= 1")
        if config.request_timeout_sec <= 0:
            raise ValueError("request_timeout_sec must be > 0")

        self.config = config
        self.client = AsyncClient(host=config.host)

        self._ready = False
        self._ready_lock = asyncio.Lock()
        self._last_error: str | None = None
        # Optional observer with start()/end(), e.g. signals.ModelActivity, so the
        # visual entity can show inference. Never given request content.
        self.activity = None

    @property
    def is_ready(self) -> bool:
        return self._ready

    @property
    def last_error(self) -> str | None:
        return self._last_error

    async def health_check(self) -> None:
        """Verify Ollama is reachable and the required model exists."""
        response = await asyncio.wait_for(
            self.client.list(),
            timeout=self.config.request_timeout_sec,
        )

        models = getattr(response, "models", []) or []
        available_models = {
            str(getattr(model, "model", "")).strip()
            for model in models
            if getattr(model, "model", None)
        }

        if self.config.model not in available_models:
            raise RuntimeError(
                f"Required Ollama model '{self.config.model}' is unavailable. "
                f"Available models: {sorted(available_models) or ['<none>']}. "
                f"Run: ollama pull {self.config.model}"
            )

    async def wait_until_ready(self) -> None:
        """Block startup until Ollama and the required model are available."""
        if self._ready:
            return

        async with self._ready_lock:
            if self._ready:
                return

            while not self._ready:
                try:
                    await self.health_check()
                    self._ready = True
                    self._last_error = None

                    logger.info(
                        "Ollama ready: host=%s model=%s",
                        self.config.host,
                        self.config.model,
                    )
                    return

                except asyncio.CancelledError:
                    raise

                except Exception as exc:
                    self._ready = False
                    self._last_error = str(exc)

                    logger.warning(
                        "Ollama unavailable: %s | retrying in %.1fs",
                        exc,
                        self.config.startup_retry_sec,
                    )

                    await asyncio.sleep(self.config.startup_retry_sec)

    async def chat(self, **kwargs):
        """Execute a chat request with bounded retries and recovery."""
        activity = self.activity
        if activity is not None:
            activity.start()
        try:
            return await self._chat(**kwargs)
        finally:
            if activity is not None:
                activity.end()

    async def _stream(self, on_text, kwargs):
        """One streamed request, returned like a complete one. ``on_text`` is awaited
        with all the text so far each time more arrives."""
        content, tool_calls, response = "", [], {}
        async for chunk in await self.client.chat(**kwargs, stream=True):
            response = chunk if isinstance(chunk, dict) else dict(chunk)
            message = response.get("message") or {}
            get = message.get if isinstance(message, dict) else lambda name: getattr(message, name, None)
            tool_calls.extend(get("tool_calls") or [])
            if get("content"):
                content += get("content")
                await on_text(content)
        if not response.get("done"):
            raise RuntimeError("Ollama ended the reply early")
        # The last chunk carries the timing numbers.
        return {**response, "message": {"role": "assistant", "content": content, "tool_calls": tool_calls}}

    async def _chat(self, *, diagnostic_task_id=None, diagnostic_phase="chat", on_text=None, **kwargs):
        # A configured trial profile applies to every brain request, including
        # retries and follow-up summaries. Never mutate a caller's options.
        kwargs = dict(kwargs)
        if self.config.model == 'qwen3:8b':
            kwargs.setdefault('keep_alive', model_keep_alive())
        options = dict(kwargs.get('options') or {})
        for key, value in self.config.load_options():
            if value is not None:
                options[key] = value
        if options:
            kwargs['options'] = options
        if self.config.think is not None:
            kwargs['think'] = self.config.think
        request_started = time.perf_counter()
        await self.wait_until_ready()
        ready_seconds = time.perf_counter() - request_started

        def report(outcome, attempt, started, response=None):
            row = {
                "task_id": diagnostic_task_id, "phase": diagnostic_phase,
                "outcome": outcome, "attempt": attempt,
                "ready_seconds": round(ready_seconds, 3),
                "attempt_seconds": round(time.perf_counter() - started, 3),
                "request_seconds": round(time.perf_counter() - request_started, 3),
            }
            # Only numerical performance metadata: never log message content.
            for field in ("total_duration", "load_duration", "prompt_eval_duration",
                          "eval_duration", "prompt_eval_count", "eval_count"):
                value = response.get(field) if isinstance(response, dict) else getattr(response, field, None)
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    if field.endswith("_duration"):
                        row[field.replace("_duration", "_seconds")] = round(value / 1e9, 3)
                    else:
                        row[field] = value
            print("[OLLAMA TIMING] " + json.dumps(row), flush=True)

        last_error: Exception | None = None

        for attempt in range(1, self.config.retry_attempts + 1):
            started = time.perf_counter()
            try:
                response = await asyncio.wait_for(
                    self._stream(on_text, kwargs) if on_text else self.client.chat(**kwargs),
                    timeout=self.config.request_timeout_sec,
                )
                report("ok", attempt, started, response)
                return response

            except asyncio.CancelledError:
                report("cancelled", attempt, started)
                raise

            except Exception as exc:
                report(type(exc).__name__, attempt, started)
                last_error = exc
                self._ready = False
                self._last_error = str(exc)

                logger.warning(
                    "Ollama chat attempt %d/%d failed: %s",
                    attempt,
                    self.config.retry_attempts,
                    exc,
                )

                if attempt >= self.config.retry_attempts:
                    break

                delay = self.config.retry_backoff_sec * (2 ** (attempt - 1))
                await asyncio.sleep(delay)
                await self.wait_until_ready()

        raise RuntimeError(
            f"Ollama chat failed after {self.config.retry_attempts} attempts: "
            f"{last_error}"
        )

