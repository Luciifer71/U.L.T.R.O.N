"""ULTRON Brain Agent — canonical production runtime.



Single active brain process. Visual state is published through the shared

ULTRON NATS event bus, while reasoning/execution remains in the core.



This revision adds a typed action lifecycle so EXECUTING represents real

action dispatch/completion rather than an instantaneous Popen call.

"""



import asyncio

import json

import os

import shutil
from pathlib import Path

import subprocess

import sys

import urllib.parse

import webbrowser

import re

import inspect

from datetime import datetime

import uuid

import time

from dataclasses import dataclass

from typing import Any, Callable, Literal



import keyboard

from nats.aio.client import Client as NATS

from ultron.core.ollama_runtime import OllamaRuntime, OllamaRuntimeConfig

import psutil



from ultron.core.visual_events import publish_visual_event

from ultron.control.system_info import collect_telemetry, format_telemetry, format_uptime, format_runtime_status
from ultron.control.capability_broker import CapabilityBroker
from ultron.control.reply_delivery import VOICE_PART_SUBJECT, EarlySpeech, IntentInbox
from ultron.control.read_requests import read_request_kinds, read_request_reply
from ultron.control.local_facts import clock_reply, disk_reply, capabilities_reply
from ultron.control.vault import VaultError, answer_messages, notes_topic, search as search_notes, vault_root
from ultron.control import user_facts
from ultron.control.windows_reminders import ReminderDesk
from ultron.control.google_updates import GoogleUpdates, route_request as google_request_kind
from ultron.control.request_planning import explicit_launch_plan, explicit_resource_plan, PlanClarification, validate_application_targets
from ultron.resources.config import create_service as create_resource_service
from ultron.resources.file_workflow import prepare_file, open_prepared_file, FileSelectionRequired, selection_number, MEDIA
from ultron.control.spotify import open_spotify_search
from ultron.control.spotify_api import SpotifyClient, configured as spotify_configured
from ultron.control.spotify_routing import spotify_request
from ultron.control.youtube_playback import playback_plan, YouTubePlayback, first_result_request
from ultron.control.request_planning import explicit_file_plan, explicit_sequence_plan
from ultron.resources.catalog import ResourceError, AmbiguousResource, AccessDenied
from ultron.resources.native_apps import ExactApplicationDiscovery
from ultron.control.intent_guard import (
    build_replay_plan,
    contains_physical_action_request,
    extract_replay_plan,
    is_conversational_only,
    local_information_kind,
    is_replay_request,
    is_task_status_request,
    looks_incomplete_request,
    normalize_tool_calls,
    contains_execution_claim,
)



from ultron.control.signals import ModelActivity, SignalPublisher, step_signal, vitals_loop
from ultron.control.request_tiers import TierRecord, format_line as format_tier_line
from ultron.control.operations import (
    STATUS_SUBJECT, STOP_SUBJECT, HEARTBEAT_SUBJECT,
    OperationsState, heartbeat_loop, recent_task_rows,
)
from ultron.core.memory_db import (

    init_memory_db,

    log_chat,


    create_task,

    update_task,

    get_latest_task,

    get_recent_tasks,

    fail_unfinished_tasks,

)



# Optional extra dependencies for advanced tools

try:

    import pyperclip

except ImportError:

    pyperclip = None



try:
    from ddgs import DDGS
except ImportError:
    try:
        from duckduckgo_search import DDGS  # Compatibility for existing installations.
    except ImportError:
        DDGS = None



NATS_URL = os.getenv(

    "NATS_URL",

    "nats://127.0.0.1:4222",

)



OLLAMA_HOST = os.getenv(

    "OLLAMA_HOST",

    "http://127.0.0.1:11434",

)



MODEL_NAME = os.getenv(

    "LLM_MODEL",

    "qwen3:8b",

)



# =========================================================

# ACTION EXECUTION LIFECYCLE

# =========================================================



EXECUTION_MIN_HOLD_SEC = float(

    os.getenv("ULTRON_EXECUTION_MIN_HOLD_SEC", "1.20")

)



EXECUTION_ACTION_ACK_SEC = float(

    os.getenv("ULTRON_EXECUTION_ACTION_ACK_SEC", "0.20")

)   






def organizable_folder_error(folder):
    """Why a folder may not be organised, or None.

    Only folders inside the user's own profile qualify (Downloads, Desktop,
    Documents, OneDrive...), never AppData, hidden folders or anything outside
    the profile such as C:\\Windows or Program Files.
    """
    home = Path.home().resolve()
    try:
        target = Path(folder).resolve()
    except (OSError, ValueError):
        return f"I could not read the folder '{folder}'."
    if target == home or not target.is_relative_to(home):
        return f"I only organise folders inside your user profile, not '{folder}'."
    inside = target.relative_to(home).parts
    if inside[0].casefold() == "appdata" or any(part.startswith(".") for part in inside):
        return f"'{folder}' holds program or hidden files. I will not reorganise it."
    if not target.is_dir():
        return f"The folder '{folder}' does not exist."
    return None


# terminate_process: a plain executable name only (letters, digits, . _ -), and
# never a process Windows itself depends on.
SAFE_PROCESS_NAME = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
PROTECTED_PROCESSES = frozenset({
    "system", "smss", "csrss", "wininit", "winlogon", "services", "lsass", "lsaiso",
    "svchost", "dwm", "fontdrvhost", "registry", "memory compression", "sihost",
})

@dataclass(slots=True)

class PendingAction:

    """A typed action with an explicit completion policy."""



    name: str

    execute: Callable[[], Any]

    completion: Literal["dispatch", "wait"] = "dispatch"

    preflight: Callable[[], Any] | None = None
    stop_on_failure: bool = False





# --- ALL AGENTIC TOOLS DEFINITION ---

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "get_runtime_status",
            "description": "Check Ultron status/errors using the responding brain, its NATS connection, and the latest recorded task. Does not diagnose the whole OS, microphone or speaker. Use for health/error questions; never offer an unspecified alternate check.",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },

    {

        "type": "function",

        "function": {

            "name": "get_system_telemetry",

            "description": (

                "Read current CPU and RAM usage, battery percentage, plugged-in status, "
                "and system uptime since boot. Not a full health check; unavailable readings are explicit."

            ),

            "parameters": {"type": "object", "properties": {"metric": {"type": "string", "enum": ["all", "uptime"], "description": "Choose uptime when only time since boot is requested; otherwise all."}}, "required": []},

        },

    },

    {

        "type": "function",

        "function": {

            "name": "query_knowledge_base",

            "description": "Searches static project documentation and local manuals ingested in ChromaDB. Never use this for internet/web searches or for searching inside a website.",

            "parameters": {

                "type": "object",

                "properties": {

                    "query": {

                        "type": "string",

                        "description": "The search query for static project documents."

                    }

                },

                "required": ["query"]

            }

        }

    },





{

        "type": "function",

        "function": {

            "name": "run_python_script",

            "description": (

                "Legacy Python-only execution tool. Prefer operate_resource with operation=run_script. "
                "Use this only when the user explicitly supplies a literal .py filename or path. "
                "Copy that target exactly; never derive a filename from a spoken name, "
                "append an extension, or correct an extension such as .py5."

            ),

            "parameters": {

                "type": "object",

                "properties": {

                    "script_path": {

                        "type": "string",

                        "description": (

                            "The relative or absolute file path to the Python"

                            " script in snake_case (e.g., 'example.py' or 'scripts/example.py')."

                        ),

                    },

                    "args": {
                        "type": "array",
                        "items": {"type": "string"},
                        "maxItems": 64,

                        "description": (

                            "Optional command line arguments to pass to the"

                            " script."

                        ),

                    },

                },

                "required": ["script_path"],

            },

        },

    },

    {

        "type": "function",

        "function": {

            "name": "control_media",

            "description": (

                "Control system audio playback (mute, play/pause, volume up,"

                " volume down)."

            ),

            "parameters": {

                "type": "object",

                "properties": {

                    "action": {

                        "type": "string",

                        "enum": [

                            "volume_up",

                            "volume_down",

                            "mute",

                            "play_pause",

                        ],

                    }

                },

                "required": ["action"],

            },

        },

    },

    {

        "type": "function",

        "function": {

            "name": "open_application",

            "description": (

                "Open installed Windows applications, system utilities, or local"

                " folders. Use this for browser applications such as Chrome, Edge,"

                " Opera, Firefox, and Brave."

            ),

            "parameters": {

                "type": "object",

                "properties": {

                    "app_name": {

                        "type": "string",

                        "description": (

                            "Target application, folder, or system utility."

                        ),

                    }

                },

                "required": ["app_name"],

            },

        },

    },

   {

        "type": "function",

        "function": {

            "name": "open_website",

            "description": (

                "Navigate to a web destination. For a site-specific search, provide"

                " BOTH target and query in the SAME call whenever supported."

                " Use this for websites, not installed browser applications."

            ),

            "parameters": {

                "type": "object",

                "properties": {

                    "target": {

                        "type": "string",

                        "description": "The URL, domain, or common site name (e.g., youtube, netflix, google)."

                    },

                    "query": {

                        "type": "string",

                        "description": "Optional search query to execute on the target website."

                    },

                    "count": {

                        "type": "integer",

                        "description": "Number of tabs/navigation requests. Defaults to 1; maximum 15."

                    }

                },

                "required": ["target"]

            }

        }

    },

    # --- NEW EXTENDED TOOLS ---

    {

        "type": "function",

        "function": {

            "name": "activate_protocol",

            "description": (

                "Trigger automated system environment presets like dev_mode,"

                " media_mode, or stealth_mode."

            ),

            "parameters": {

                "type": "object",

                "properties": {

                    "protocol": {

                        "type": "string",

                        "enum": ["dev_mode", "stealth_mode", "gaming_mode"],

                        "description": "The system macro state to load.",

                    }

                },

                "required": ["protocol"],

            },

        },

    },

    {

        "type": "function",

        "function": {

            "name": "terminate_process",

            "description": (

                "Forcefully terminate a running system task or non-responsive"

                " process."

            ),

            "parameters": {

                "type": "object",

                "properties": {

                    "process_name": {

                        "type": "string",

                        "description": (

                            "Name of executable or application to kill (e.g.,"

                            " chrome, discord, notepad)."

                        ),

                    }

                },

                "required": ["process_name"],

            },

        },

    },

    {

        "type": "function",

        "function": {

            "name": "manage_clipboard",

            "description": (

                "Read current clipboard text or write new text/code directly"

                " into the system clipboard."

            ),

            "parameters": {

                "type": "object",

                "properties": {

                    "action": {

                        "type": "string",

                        "enum": ["read", "write"],

                        "description": (

                            "Read from clipboard or write text to clipboard."

                        ),

                    },

                    "content": {

                        "type": "string",

                        "description": "Text to write if action is 'write'.",

                    },

                },

                "required": ["action"],

            },

        },

    },

    {

        "type": "function",

        "function": {

            "name": "system_power_control",

            "description": (

                "Lock workstation, sleep system, or initiate reboot/shutdown."

            ),

            "parameters": {

                "type": "object",

                "properties": {

                    "command": {

                        "type": "string",

                        "enum": ["lock", "sleep", "restart", "shutdown"],

                        "description": "Power state action.",

                    }

                },

                "required": ["command"],

            },

        },

    },

    {

        "type": "function",

        "function": {

            "name": "organize_folder",

            "description": (

                "Clean and structure messy folders by categorizing files by"

                " extension."

            ),

            "parameters": {

                "type": "object",

                "properties": {

                    "target_folder": {

                        "type": "string",

                        "description": (

                            "Folder alias like 'downloads', 'desktop', or full"

                            " path."

                        ),

                    }

                },

                "required": ["target_folder"],

            },

        },

    },

    {

        "type": "function",

        "function": {

            "name": "live_web_search",

            "description": (

                "Fetch real-time information, news, or live data from the internet."

                " Do not use this for searching inside a named website when"

                " open_website target+query expresses the request."

            ),

            "parameters": {

                "type": "object",

                "properties": {

                    "query": {

                        "type": "string",

                        "description": "Search prompt query.",

                    }

                },

                "required": ["query"],

            },

        },

    },

]



# System & Folder Mappings

APP_MAP = {

    "calculator": "calc",

    "calc": "calc",

    "notepad": "notepad",

    "task manager": "taskmgr",

    "taskmgr": "taskmgr",

    "cmd": "start cmd",

    "terminal": "start wt",

    "powershell": "start powershell",

    "explorer": "explorer",

    "file explorer": "explorer",

    "downloads": "explorer shell:Downloads",

    "documents": "explorer shell:Personal",

    "ultron core": r"explorer C:\Users\Krish\Ultron-core",

    "ultron folder": r"explorer C:\Users\Krish\Ultron-core",

    "ultron": r"explorer C:\Users\Krish\Ultron-core",

    "settings": "start ms-settings:",

    "bluetooth": "start ms-settings:bluetooth",

    "wifi": "start ms-settings:network-wifi",

    "display": "start ms-settings:display",

    "sound": "start ms-settings:sound",

    "vscode": "code",

    "code": "code",

    "chrome": "start chrome",

    "edge": "start msedge",

    "spotify": "start spotify",

    "discord": "start discord",

}



SITE_MAP = {

    "netflix": "https://www.netflix.com",

    "hotstar": "https://www.hotstar.com",

    "disney hotstar": "https://www.hotstar.com",

    "google docs": "https://docs.google.com",

    "docs": "https://docs.google.com",

    "google drive": "https://drive.google.com",

    "youtube": "https://www.youtube.com",

    "github": "https://www.github.com",

    "google": "https://www.google.com",

    "reddit": "https://www.reddit.com",

    "chatgpt": "https://chat.openai.com",

}



def resolve_script_filename(requested_name: str, base_dir: str = ".") -> str | None:

    """

    Resolves spoken/transcribed file names (e.g. 'audio lesson.py' or 'voice listener')

    to actual existing .py files in your project directory.

    """

    clean_req = requested_name.strip().lower()

    if not clean_req.endswith(".py"):

        clean_req += ".py"



    # Get all .py files in project directory

    try:

        existing_files = [f for f in os.listdir(base_dir) if f.endswith(".py")]

    except Exception:

        return None



    # 1. Direct exact match

    if clean_req in existing_files:

        return clean_req



    # 2. Convert spaces and hyphens to underscores (snake_case)

    snake_case = clean_req.replace(" ", "_").replace("-", "_")

    if snake_case in existing_files:

        return snake_case



    # 3. Strip non-alphanumeric characters for clean comparison

    def simplify(name: str) -> str:

        return "".join(c for c in name.replace(".py", "").lower() if c.isalnum())



    req_simple = simplify(clean_req)

    for f in existing_files:

        if simplify(f) == req_simple:

            return f



    # Spelling substitutions are never executable authorization. The runtime
    # now uses ResourceCatalog instead; keep this legacy helper exact only.
    return None





TOOLS.extend([
    {"type": "function", "function": {
        "name": "find_and_open_file", "description": "Open a uniquely matching supported document or media file in an explicitly named user folder. Copy the literal query. play requests require media_only=true. No fuzzy correction; ambiguous or incomplete scans do not open anything. Supported phrasing: play the movie Supergirl from my Downloads folder.",
        "parameters": {"type": "object", "properties": {
            "query": {"type": "string"}, "folder": {"type": "string", "enum": ["downloads", "documents", "desktop", "videos", "music", "pictures"]},
            "media_only": {"type": "boolean"}}, "required": ["query", "folder", "media_only"]}}},
    {"type": "function", "function": {
        "name": "find_resources", "description": "Search the local resource metadata catalog for files, folders, executables, or scripts. Returns candidates only; never executes. Use the user's literal target name and explicit folder/drive scope. Indexing is performed separately with resource_cli.py.",
        "parameters": {"type": "object", "properties": {"query": {"type": "string"}, "root": {"type": "string"}}, "required": ["query"]}}},
    {"type": "function", "function": {
        "name": "operate_resource", "description": "Perform an explicitly requested local resource operation under normal account permissions. Exact paths or unique exact catalog names only. open uses file association; an editor can be Notepad on Windows or TextEdit on macOS. launch starts an .exe/.app. run_script uses a matching interpreter. Preserve the user's target wording; never invent a path, change the name, or use this for shell commands. Ambiguous/missing resources require clarification.",
        "parameters": {"type": "object", "properties": {
            "operation": {"type": "string", "enum": ["open", "launch", "read", "run_script"]},
            "target": {"type": "string"}, "root": {"type": "string"}, "editor": {"type": "string"},
            "arguments": {"type": "array", "items": {"type": "string"}, "maxItems": 64}},
            "required": ["operation", "target"]}}},
])


class UltronBrain:

    """Core ULTRON reasoning/orchestration engine."""



    def __init__(self, nc: NATS):

        self.nc = nc
        self.google_updates = GoogleUpdates()

        self.ollama = OllamaRuntime(

            OllamaRuntimeConfig.from_env(

                host=OLLAMA_HOST,

                model=MODEL_NAME,

            )

        )

        self.task_lock = asyncio.Lock()
        self.operations = OperationsState()
        # Display-only live signals for the visual entity (content-free).
        self.signals = SignalPublisher(nc)
        self.ollama.activity = ModelActivity(self.signals)

        # Centralized Windows capability control plane.
        # Physical system actions should flow through the broker rather than
        # directly through shell commands wherever a broker capability exists.
        self.capabilities = CapabilityBroker()
        self.capabilities.apps = ExactApplicationDiscovery()
        self.capabilities.resources.applications = self.capabilities.apps
        self.resource_service = None

        self.current_task_id: str | None = None

        # Bounded, explicit replay state. Only replay-safe operations are stored.
        self.last_replay_plan: list[dict[str, Any]] | None = None
        self.execution_ledger: dict[str, list[dict[str, Any]]] = {}

        self.refresh_system_prompt()



    async def _publish_visual(

        self,

        mode: str,

        *,

        task_id: str | None = None,

    ) -> None:

        """Publish visual state without allowing the visual bus to break the brain."""

        try:

            await publish_visual_event(

                self.nc,

                mode,  # type: ignore[arg-type]

                source="brain_agent",

                task_id=task_id or self.current_task_id,

            )

        except Exception as exc:

            print(f"[VISUAL EVENT WARNING]: Failed to publish {mode.upper()} state: {exc}")



    def refresh_system_prompt(self):

        shown, self.older_facts = user_facts.split_facts()
        facts_summary = user_facts.prompt_section(shown)

        self.system_prompt = (
            f"""You are Ultron, an advanced AI assistant. Keep all spoken responses concise and direct.

CONFIGURED ARCHITECTURE: Python, an Ollama local model, NATS component messaging, SQLite task memory, Faster-Whisper speech recognition and Edge TTS speech output. These are configuration facts, not evidence that every component is healthy. Never describe this as a secret proprietary stack.

GROUNDING: For Ultron health or error questions, call get_runtime_status and report its evidence without offering another unspecified method. For current system usage, battery or uptime call get_system_telemetry. Battery percentage is not a power source. A successful task does not prove the whole system has no errors. State the scope of available evidence. If no available tool can retrieve a fact, say so; do not offer an unspecified alternate method or search the web for this computer's live state. Ambiguous speech needs a brief clarification, not a reprimand. Interpret the current request independently of unrelated previous answers.

CRITICAL RULES:

1. MEMORY: What the user told you about themselves is under STORED USER FACTS at the end, if anything is stored. New facts are saved automatically later; never claim that you saved, changed or deleted one yourself.

2. PERSONAL QUESTIONS: For questions about the user's own life, people, plans or preferences ('when is my exam?', 'what is my name?'), answer in words from STORED USER FACTS and this conversation. Say 'your exam', never 'my exam': the facts are the user's words, so 'I' and 'my' there mean the user. Do not call any tool for them.

3. ZERO HALLUCINATION: If a tool or memory search returns no matching information, explicitly state that you do not have that stored in memory. NEVER make up or guess user preferences, games, or movies.

4. APPLICATIONS VS WEBSITES: `open_application` is for installed Windows applications such as Chrome, Edge, VS Code, Notion, Steam, File Explorer, and Task Manager. Do NOT treat a browser application name as a website.

5. WEBSITE SEARCH: To search inside a website, use ONE `open_website` call with both `target` and `query` whenever supported. Example: target=`youtube`, query=`quantum computers`. Do NOT use `query_knowledge_base` or `live_web_search` for an on-site search requested by the user.

6. INCOMPLETE REQUESTS: Never invent missing targets, application names, search destinations, or arguments. Ask the user for the missing information. 'Open the file' requires clarification; 'file' is not a supplied filename.

7. EXECUTION TRUTH: Tool calls are only a plan. Never claim a physical action happened merely because a tool call was produced. The execution layer is authoritative.

8. REPEAT REQUESTS: When the user asks to repeat or redo a previous task, use the stored replay plan supplied by the execution system. Never invent a previous task from conversational wording alone. Negated, quoted, hypothetical, and explanatory requests do not authorize execution. A conversational check such as 'Can you hear me?' does not authorize running a listener or repeating a previous task. Do not turn these requests into unrelated memory lookups.

TARGET FIDELITY: Copy resource names and paths from the current request, preserving spaces, punctuation and extensions. Never convert a spoken script name to an invented filename. Never change report.py5 to report.py. For 'run Ultron smoke script', use operate_resource(operation='run_script', target='Ultron smoke script'). For 'open report in Notepad', use operate_resource(operation='open', target='report', editor='Notepad'); opening only Notepad omits the requested document. Unknown extensions or uncertain targets require clarification, not correction. These examples illustrate the rule; they do not authorize actions unless requested in the current turn.

9. LOCAL RESOURCES: Use operate_resource for explicitly requested files, folders, games, or scripts. Preserve the user's literal target name; exact paths or unique exact catalog names are resolved by the service. Use launch for native executables, run_script for scripts, open for documents/folders or a requested editor, and read for UTF-8 text. find_resources searches metadata only. Do not invent paths, executable names, arguments, permissions, security restrictions, or success. Report the actual tool error and ask for a folder/path when a target is missing or ambiguous. Scripts execute as the current user; resource scope is not a script sandbox.{facts_summary}"""
        )

        # Legacy chat rows mix conversation with task failures and staging text.
        # Keep the audit log in SQLite, but do not replay it as model dialogue.
        conversation = getattr(self, "history", [])[1:]
        self.history = [{"role": "system", "content": self.system_prompt}, *conversation]



    def _get_resource_service(self):
        if getattr(self, "resource_service", None) is None:
            self.resource_service = create_resource_service()
        return self.resource_service

    def _compose_latest_task_status(self) -> str:
        """Return status from durable task memory, never from model inference."""
        task = get_latest_task()

        if not task:
            return "I do not have a previous task recorded yet."

        status = str(task.get("status") or "unknown").replace("_", " ").lower()
        prompt = str(task.get("prompt") or "").strip()
        result = str(task.get("result_text") or "").strip()
        error = str(task.get("error_text") or "").strip()

        response = f"Task status: {status}. Last task: {prompt}"
        if result:
            response += f" Result: {result}"
        if error and error not in result:
            response += f" Error: {error}"

        return response



    def _runtime_status(self, exclude_task_id=None):
        snapshot = {
            "observed_at": time.time(),
            "brain_responding": True,
            "nats_connected": getattr(getattr(self, "nc", None), "is_connected", None),
            "scope": "Brain connection and latest recorded task only; OS, microphone, speaker and other component health unverified",
        }
        try:
            task = get_latest_task(exclude_task_id=exclude_task_id) if exclude_task_id else get_latest_task()
            snapshot["latest_task"] = ({
                "task_id": task.get("task_id"), "status": task.get("status"),
                "updated_at": task.get("updated_at"), "error": task.get("error_text"),
            } if task else None)
        except Exception as exc:
            snapshot["task_lookup_error"] = type(exc).__name__
        return snapshot

    # Request tiers (measurement only): which path answered a request and how
    # much model time it used. Absent outside a live request, e.g. in tests.
    def _mark_tier(self, tier: str, route: str) -> None:
        record = getattr(self, "_tier_record", None)
        if record is not None:
            record.mark(tier, route)

    async def _model_chat(self, **kwargs):
        started = time.perf_counter()
        early = getattr(self, "_early_speech", None)
        if early is not None:
            kwargs["on_text"] = early.on_text
        try:
            return await self.ollama.chat(**kwargs)
        finally:
            record = getattr(self, "_tier_record", None)
            if record is not None:
                record.add_model_call(kwargs.get("diagnostic_phase") or "chat", time.perf_counter() - started)

    def _compose_local_reply(self, prompt: str) -> str | None:
        if user_facts.is_memory_request(prompt):
            return None  # "Remember that my email is ..." is not a question about email.
        reads = read_request_kinds(prompt)
        if reads and (len(reads) > 1 or reads[0] in {'greeting', 'capabilities'}):
            return read_request_reply(reads, getattr(self, 'google_updates', None))
        google_kind = google_request_kind(prompt)
        if google_kind:
            return self.google_updates.spoken_reply(google_kind)
        kind = local_information_kind(prompt)
        if kind in {'clock', 'date'}:
            return clock_reply(kind)
        if kind == 'disk':
            return disk_reply()
        if kind == 'capabilities':
            return capabilities_reply()
        if kind == "telemetry":
            return format_telemetry(collect_telemetry())
        if kind == "uptime":
            return format_uptime(collect_telemetry())
        if kind == "health":
            return format_runtime_status(self._runtime_status())
        if kind == "stack":
            return (
                f"My brain runs in Python using Ollama with {MODEL_NAME}. "
                "NATS connects my components, SQLite stores task memory, "
                "Faster-Whisper handles speech recognition and Edge TTS generates spoken replies. "
                "That describes my configured architecture, not a live health check."
            )
        if is_task_status_request(prompt):
            return self._compose_latest_task_status()
        if is_conversational_only(prompt):
            text = re.sub(r"[^a-z0-9']+", " ", prompt.lower()).strip()
            if text in {"do you hear me", "can you hear me", "are you listening"}:
                return "Yes, I received your message. I'm listening."
            if "thank" in text.split() or "thanks" in text.split():
                return "You're welcome."
            return "Understood. Please state the action you want me to perform."
        return None

    def _signal_step(self, task_id, index, total, name, state):
        signals = getattr(self, "signals", None)
        if signals is not None:
            signals.emit("step", step_signal(task_id, index, total, name, state))

    async def _run_pending_actions(
        self,
        actions: list[PendingAction],
        task_id: str,
    ) -> tuple[bool, str | None]:
        """Execute staged actions and persist authoritative execution evidence."""

        if not actions:
            self.execution_ledger[task_id] = []
            return True, None

        # Resolve every application before starting any action in this batch.
        # This prevents resolution failures causing avoidable partial launches;
        # runtime failures after successful preflight still cannot be rolled back.
        try:
            for action in actions:
                if action.preflight is not None:
                    if inspect.iscoroutinefunction(action.preflight):
                        await action.preflight()
                    else:
                        await asyncio.to_thread(action.preflight)
        except Exception as exc:
            error = f"Could not prepare {self._friendly_action_name(action.name)}: {exc}. No actions were started."
            self.execution_ledger[task_id] = [{
                "name": action.name, "success": False, "state": "preflight_failed",
                "error": error, "message": error,
            }]
            print(f"[PREFLIGHT REJECTED] [task={task_id}]: {error}")
            return False, error

        execution_started = asyncio.get_running_loop().time()
        update_task(
            task_id,
            "executing",
            event_message="Physical action execution started.",
        )
        await self._publish_visual("executing", task_id=task_id)

        errors: list[str] = []
        outcomes: list[dict[str, Any]] = []

        operations = getattr(self, "operations", None)
        if operations:
            operations.stage(task_id, "executing")

        for action in actions:
            if operations and operations.stop_requested(task_id):
                # Cooperative stop: steps already run are kept and reported;
                # nothing is undone and no further step starts.
                for skipped in actions[len(outcomes):]:
                    outcomes.append({
                        "name": skipped.name, "success": False, "state": "cancelled",
                        "error": "Stopped from the dashboard before this step started.",
                        "message": "Stopped from the dashboard before this step started.",
                    })
                    operations.step(task_id, skipped.name, "cancelled")
                    self._signal_step(task_id, len(outcomes) - 1, len(actions), skipped.name, "cancelled")
                errors.append("Stopped from the dashboard.")
                print(f"[ACTION STOPPED] [task={task_id}] remaining steps cancelled")
                break

            outcome: dict[str, Any] = {
                "name": action.name,
                "success": False,
                "message": "",
                "error": None,
                "state": None,
                "verification": None,
                "verificationReason": None,
            }

            try:
                print(
                    f"[ACTION START] [task={task_id}] "
                    f"{action.name}"
                )
                if operations:
                    operations.step(task_id, action.name, "running")
                self._signal_step(task_id, len(outcomes), len(actions), action.name, "running")

                if inspect.iscoroutinefunction(action.execute):
                    result = await action.execute()
                else:
                    result = await asyncio.to_thread(action.execute)

                if hasattr(result, "success"):
                    result_data = getattr(result, "data", None)
                    capability_failed = getattr(result, "success") is False

                    if (
                        not capability_failed
                        and isinstance(result_data, dict)
                        and result_data.get("success") is False
                    ):
                        capability_failed = True

                    outcome["success"] = not capability_failed
                    outcome["message"] = str(
                        getattr(result, "message", "") or ""
                    )
                    outcome["error"] = (
                        getattr(result, "error", None)
                        or (
                            result_data.get("error")
                            if isinstance(result_data, dict)
                            else None
                        )
                    )

                    if isinstance(result_data, dict):
                        for key in (
                            "state",
                            "verification",
                            "verificationReason",
                            "pid",
                            "target",
                            "resolved",
                            "launchMethod",
                            "source",
                            "exitCode",
                            "stdout",
                            "stderr",
                            "outputTruncated",
                        ):
                            if key in result_data:
                                outcome[key] = result_data[key]

                    if capability_failed:
                        raise RuntimeError(
                            str(
                                outcome["error"]
                                or outcome["message"]
                                or "Capability execution failed."
                            )
                        )

                elif isinstance(result, subprocess.Popen):
                    if action.completion == "wait":
                        return_code = await asyncio.to_thread(result.wait)
                        if return_code != 0:
                            raise RuntimeError(
                                f"Action '{action.name}' exited with code {return_code}."
                            )
                    else:
                        await asyncio.sleep(EXECUTION_ACTION_ACK_SEC)
                        if result.poll() not in (None, 0):
                            raise RuntimeError(
                                f"Action '{action.name}' exited with code {result.returncode}."
                            )

                    outcome["success"] = True
                    outcome["message"] = "Process action completed."

                else:
                    outcome["success"] = True
                    outcome["message"] = "Action completed."

                print(
                    f"[ACTION COMPLETE] [task={task_id}] "
                    f"{action.name}"
                )

            except Exception as exc:
                outcome["success"] = False
                outcome["error"] = str(exc)
                outcome["message"] = (
                    outcome["message"]
                    or "Action execution failed."
                )

                error_text = f"{action.name}: {exc}"
                errors.append(error_text)

                print(
                    f"[ACTION FAILED] [task={task_id}] "
                    f"{error_text}"
                )

            outcomes.append(outcome)
            if operations:
                operations.step(task_id, action.name, outcome.get("state") or (
                    "completed" if outcome["success"] else "failed"), outcome.get("error"))
            self._signal_step(task_id, len(outcomes) - 1, len(actions), action.name,
                              (outcome.get("state") or "completed") if outcome["success"] else "failed")
            if not outcome['success'] and action.stop_on_failure:
                for skipped in actions[len(outcomes):]:
                    outcomes.append({'name': skipped.name, 'success': False, 'state': 'not_started',
                                     'error': 'Not started because an earlier step failed.',
                                     'message': 'Not started because an earlier step failed.'})
                    self._signal_step(task_id, len(outcomes) - 1, len(actions), skipped.name, "not_started")
                break

        self.execution_ledger[task_id] = outcomes

        while len(self.execution_ledger) > 100:
            oldest_task = next(iter(self.execution_ledger))
            self.execution_ledger.pop(oldest_task, None)

        elapsed = (
            asyncio.get_running_loop().time()
            - execution_started
        )
        remaining = EXECUTION_MIN_HOLD_SEC - elapsed
        if remaining > 0:
            await asyncio.sleep(remaining)

        if errors:
            return False, " | ".join(errors)

        return True, None

    def _compose_execution_response(self, task_id: str) -> str:
        """Create a truthful action response from the execution ledger only."""

        outcomes = self.execution_ledger.get(task_id, [])
        if not outcomes:
            return "No physical actions were executed."

        verified: list[str] = []
        dispatched: list[str] = []
        failed: list[str] = []
        completed: list[str] = []
        playing: list[str] = []
        spotify_replies: list[str] = []

        for outcome in outcomes:
            name = str(outcome.get("name") or "action")
            verification = outcome.get("verification")
            state = outcome.get("state")
            error = str(outcome.get("error") or "").strip()

            if not outcome.get("success"):
                label = self._friendly_action_name(name)
                failed.append(f"{label} ({error})" if error else label)
                continue

            if name.startswith('spotify:'):
                spotify_replies.append(str(outcome.get('message') or 'Spotify request accepted; playback unverified.'))
            elif name.startswith("play_youtube:") and state == "verified" and isinstance(verification, dict) and verification.get('playing') is True:
                playing.append(name.split(':', 1)[1])
            elif state == "completed" and outcome.get("exitCode") == 0:
                completed.append(self._friendly_action_name(name))
            elif (
                state == "dispatched"
                or verification == "not_observable"
            ):
                dispatched.append(
                    self._friendly_action_name(name)
                )
            elif (
                state == "verified"
                or (
                    isinstance(verification, dict)
                    and verification.get("running") is True
                )
            ):
                verified.append(
                    self._friendly_action_name(name)
                )
            else:
                dispatched.append(
                    self._friendly_action_name(name)
                )

        parts: list[str] = list(spotify_replies)

        if playing:
            parts.append("YouTube playback verified: " + ", ".join(playing) + ".")

        if completed:
            parts.append("Completed: " + ", ".join(completed) + ".")

        if verified:
            parts.append(
                "Opened and verified: "
                + ", ".join(verified)
                + "."
            )

        if dispatched:
            parts.append(
                "Dispatched: "
                + ", ".join(dispatched)
                + "."
            )

        if failed:
            parts.append(
                "Could not complete: "
                + ", ".join(failed)
                + "."
            )

        return " ".join(parts)

    @staticmethod
    def _friendly_action_name(action_name: str) -> str:
        if action_name.startswith("open_spotify_search:"):
            return "Spotify search (playback not verified)"
        if action_name.startswith("operate_resource:"):
            return action_name.split(":", 2)[-1]
        if action_name.startswith("open_application:"):
            return action_name.split(":", 1)[1]

        if action_name.startswith("open_website:"):
            target = action_name.split(":", 1)[1]
            try:
                parsed = urllib.parse.urlparse(target)
                host = (
                    parsed.netloc
                    or ""
                ).lower().removeprefix("www.")

                if host == "youtube.com":
                    if "search_query" in urllib.parse.parse_qs(
                        parsed.query
                    ):
                        return "YouTube search"
                    return "YouTube navigation"

                if host:
                    return f"web navigation to {host}"

            except Exception:
                pass

            return "website navigation"

        if action_name.startswith("control_media:"):
            return (
                action_name
                .split(":", 1)[1]
                .replace("_", " ")
            )

        if action_name.startswith("run_python_script:"):
            return action_name.split(":", 1)[1]

        return action_name



    async def process_intent(
        self,
        prompt: str,
        task_id: str,
    ) -> tuple[str, list]:
        memory = user_facts.memory_reply(prompt)
        if memory:
            self.last_plan_error = None
            self._mark_tier('local_answer', 'memory')
            if user_facts.is_forget_request(prompt):
                del self.history[1:]  # The conversation may still mention it.
            self.refresh_system_prompt()
            return memory, []
        topic, vault = notes_topic(prompt), vault_root()
        if topic and vault:
            return await self._answer_from_notes(prompt, topic, vault, task_id), []
        spotify_command = spotify_request(prompt, connected=spotify_configured())
        if spotify_command:
            self._file_selection = None
            self.last_plan_error = None
            player = getattr(self, 'youtube_playback', None)
            if player:
                player.clear_choice()
            if spotify_command['action'] == 'clarify':
                self._mark_tier('clarify', 'spotify')
                return 'Please give the song title and artist, or say "resume Spotify" to continue its current track.', []
            self._mark_tier('rule_plan', 'spotify')
            open_first = spotify_command.pop('open_first', False)
            create_task(task_id, prompt, status='thinking')
            async def spotify_action():
                if open_first:
                    opened = await self.capabilities.open_resource('Spotify', task_id=task_id, verify=True)
                    if getattr(opened, 'success', False) is not True:
                        return opened
                    await asyncio.sleep(1)  # Allow the app to register with Spotify Connect.
                return await asyncio.to_thread(SpotifyClient().perform, **spotify_command)
            return 'Spotify request staged; outcome not yet confirmed.', [PendingAction(
                name='spotify:' + spotify_command['action'], execute=spotify_action, completion='wait')]
        player = getattr(self, 'youtube_playback', None)
        if re.match(r"(?:please\s+)?play (?:the )?first result\b", prompt.strip(), re.I) and not first_result_request(prompt):
            self.last_plan_error = None
            self._mark_tier('clarify', 'youtube_choice')
            return 'Please say "play the first result" to select the offered video, or give a new song and artist.', []
        if first_result_request(prompt):
            self._file_selection = None
            self.last_plan_error = None
            self._mark_tier('rule_plan', 'youtube_choice')
            choice = player.take_first_choice() if player else None
            if not choice:
                return 'There is no current YouTube result choice. Repeat the song and artist.', []
            create_task(task_id, prompt, status='thinking')
            async def play_choice():
                return await player.play(choice['query'], selected=choice)
            return 'Selected YouTube result staged; playback not yet verified.', [PendingAction(
                name='play_youtube:' + choice['title'], execute=play_choice, completion='wait')]
        if player:
            player.clear_choice()  # A choice belongs only to the next request.
        previous = list(self.history)
        selection = getattr(self, '_file_selection', None)
        self._file_selection = None  # A choice is single-use and scoped to the next request.
        number = selection_number(prompt)
        if number is not None:
            self.last_plan_error = None
            self._mark_tier('rule_plan', 'file_choice')
            if not selection or time.monotonic() > selection['expires']:
                return 'There is no current file choice. Repeat the file title and folder.', []
            if number > len(selection['files']):
                return 'That number was not offered. Repeat the file title and folder.', []
            prepared = selection['files'][number - 1]
            if re.match(r'(?:please\s+)?play\b', prompt.strip(), re.I) and prepared.path.suffix.casefold() not in MEDIA:
                return 'That choice is not a supported media file. Repeat the file request.', []
            service = selection['service']
            async def execute_choice():
                return await asyncio.to_thread(open_prepared_file, service, prepared)
            create_task(task_id, prompt, status='thinking')
            return 'Selected file staged for opening.', [PendingAction(
                name=f'operate_resource:open:{prepared.path.name}', execute=execute_choice)]
        if selection and re.fullmatch(r"(?:cancel|never mind|nevermind|stop)[.!?]*", prompt.strip(), re.I):
            self.last_plan_error = None
            self._mark_tier('clarify', 'file_choice')
            return 'File selection cancelled. Nothing was opened.', []
        try:
            reply, actions = await self._process_intent(prompt, task_id)
            # Only complete, ordinary conversation belongs in future dialogue.
            # Tool traces remain available within this turn; task outcomes and
            # replay plans have their own authoritative stores.
            new_messages = self.history[len(previous):]
            conversation_only = (
                not actions
                and not self.last_plan_error
                and not contains_physical_action_request(prompt)
                and len(new_messages) == 2
                and [m.get("role") for m in new_messages] == ["user", "assistant"]
                and not any(m.get("tool_calls") for m in new_messages)
            )
            if conversation_only:
                previous = [previous[0], *(previous[1:] + new_messages)[-10:]]
            return reply, actions
        finally:
            self.history = previous

    async def _word_tool_results(self, task_id) -> str:
        """Word the reply from the tool results already in the history.

        Sending the same tools as the planning call lets Ollama reuse that prompt,
        for this call and for the next request. Only the text is used: a tool call
        in the answer is never executed. Without room for the tools, or without an
        answer, the results are worded without them.
        """
        config = getattr(self.ollama, "config", None)
        size = len(json.dumps([self.history, TOOLS], ensure_ascii=False, default=str).encode())
        # About four bytes per token; 160 more are reserved for the answer.
        fits = size / 4 + 160 <= (getattr(config, "num_ctx", None) or 4096)
        for extra in ([{"tools": TOOLS}, {}] if fits else [{}]):
            response = await self._model_chat(
                diagnostic_task_id=task_id, diagnostic_phase="followup",
                model=MODEL_NAME, messages=self.history,
                options={"num_predict": 160, "temperature": 0.2}, **extra,
            )
            message = response.get("message", {}) if isinstance(response, dict) else response.message
            get = message.get if isinstance(message, dict) else lambda name: getattr(message, name, None)
            text = get("content") or ""
            if extra and (get("tool_calls") or "<tool_call>" in text):
                continue  # It wants another tool instead of answering.
            text = re.sub(r"<tool_call>.*?(?:</tool_call>|$)", "", text, flags=re.DOTALL).strip()
            if text:
                return text
        return ""

    async def learn_facts(self):
        """Pick up facts from what the user said, then read the main prompt again so
        the next question starts as fast as usual."""
        async def ask(messages):
            response = await self.ollama.chat(  # not part of any request's timing
                diagnostic_phase="learn", model=MODEL_NAME, messages=messages,
                options={"num_predict": 300, "temperature": 0},
            )
            message = response.get("message", {}) if isinstance(response, dict) else response.message
            return (message.get("content") if isinstance(message, dict) else message.content) or ""

        if await user_facts.learn(ask, self.refresh_system_prompt):
            await self.ollama.chat(
                diagnostic_phase="warm", model=MODEL_NAME, messages=self.history,
                tools=TOOLS, options={"num_predict": 1},
            )

    async def _answer_from_notes(self, prompt, topic, vault, task_id) -> str:
        """Answer from the user's notes. The model gets no tools, and the note text
        stays out of the history, so nothing written in a note can start an action."""
        self._mark_tier('local_answer', 'notes')
        await self._publish_visual("thinking", task_id=task_id)
        try:
            excerpts = await asyncio.to_thread(search_notes, vault, topic)
        except VaultError as exc:
            return str(exc)
        if not excerpts:
            return f"I found nothing about {topic} in your notes."
        self._mark_tier('model_plan', 'notes')
        try:
            response = await self._model_chat(
                diagnostic_task_id=task_id, diagnostic_phase="notes",
                model=MODEL_NAME, messages=answer_messages(prompt, excerpts),
                options={"num_predict": 160, "temperature": 0.2},
            )
            message = response.get("message", {}) if isinstance(response, dict) else response.message
            text = message.get("content") if isinstance(message, dict) else message.content
        except Exception as exc:
            print(f"[NOTES ERROR]: {type(exc).__name__}: {exc!r}")
            text = None
        # Still useful when the model is down: say where to look.
        titles = ", ".join(dict.fromkeys(title for title, _ in excerpts))
        return (text or "").strip() or f"I couldn't summarise them, but these notes mention it: {titles}."

    async def _process_intent(self, prompt: str, task_id: str) -> tuple[str, list]:
        self.current_task_id = task_id
        self.last_plan_error = None
        local_reply = self._compose_local_reply(prompt)
        if local_reply is not None:
            self._mark_tier('local_answer', 'local')
            return local_reply, []
        await self._publish_visual("thinking", task_id=task_id)

        self.history.append(
            {
                "role": "user",
                "content": user_facts.with_older_facts(prompt, getattr(self, "older_facts", [])),
            }
        )

        if looks_incomplete_request(prompt):
            self._mark_tier('clarify', 'incomplete')
            return (
                "I need one more detail before I execute that. "
                "Which app, file, folder, or target did you mean?",
                [],
            )

        # Rule-based planners, tried in order; the first plan found is used.
        explicit_calls, plan_route = None, None
        try:
            for plan_route, planner in (
                    ('youtube', playback_plan), ('sequence', explicit_sequence_plan),
                    ('file', explicit_file_plan), ('resource', explicit_resource_plan),
                    ('launch', explicit_launch_plan)):
                explicit_calls = planner(prompt)
                if explicit_calls:
                    break
        except PlanClarification as exc:
            self.last_plan_error = str(exc)
            self._mark_tier('clarify', plan_route or 'plan')
            return str(exc), []

        replay_request = is_replay_request(prompt)
        replay_calls = extract_replay_plan(
            prompt,
            self.last_replay_plan,
        )

        if replay_request and not replay_calls:
            self._mark_tier('clarify', 'replay')
            return (
                "I do not have a safe previous task to repeat yet. "
                "Please give me the task again once.",
                [],
            )

        # A validated executable request becomes a durable task here.
        # Incomplete, status, acknowledgement, and invalid replay requests
        # never reach this point.
        create_task(task_id, prompt, status="thinking")

        selected_calls = replay_calls or explicit_calls
        if replay_calls:
            self._mark_tier('replay', 'replay')
        elif explicit_calls:
            self._mark_tier('rule_plan', plan_route)
        else:
            self._mark_tier('model_plan', 'planner')
        if selected_calls:
            message = {
                "role": "assistant",
                "content": "",
                "tool_calls": selected_calls,
            }
            tool_calls = list(selected_calls)
            content_text = ""
        else:
            fast_options = {
                "num_predict": 256,
                "temperature": 0.2,
            }
            try:
                response = await self._model_chat(
                    diagnostic_task_id=task_id, diagnostic_phase="plan",
                    model=MODEL_NAME,
                    messages=self.history,
                    tools=TOOLS,
                    options=fast_options,
                )
            except Exception as e:
                print(
                    "[BRAIN ERROR]: LLM inference failed: "
                    f"{type(e).__name__}: {e!r}"
                )
                await self._publish_visual(
                    "alert",
                    task_id=task_id,
                )
                return (
                    "An anomaly occurred within my core processing.",
                    [],
                )

            if hasattr(response, "message"):
                msg_obj = response.message
                message = {
                    "role": getattr(
                        msg_obj,
                        "role",
                        "assistant",
                    ),
                    "content": getattr(
                        msg_obj,
                        "content",
                        "",
                    )
                    or "",
                    "tool_calls": getattr(
                        msg_obj,
                        "tool_calls",
                        [],
                    )
                    or [],
                }
            else:
                message = response.get(
                    "message",
                    {},
                )

            content_text = message.get(
                "content",
                "",
            ) or ""

            tool_calls = list(
                message.get(
                    "tool_calls",
                    [],
                )
                or []
            )

        # A prose answer cannot execute a physical request. Retry planning once,
        # retaining context and the same validation/execution path.
        if (
            not tool_calls
            and "<tool_call>" not in content_text
            and contains_physical_action_request(prompt)
        ):
            print(f"[PLAN RETRY] [task={task_id}]: model returned no tool calls.")
            retry_messages = [
                *self.history,
                {
                    "role": "user",
                    "content": (
                        "For my latest request, return the necessary tool calls "
                        "using the provided tools. Nothing has executed yet. "
                        "Do not claim success or invent missing targets. If the "
                        "request is ambiguous or unsupported, ask for clarification."
                    ),
                },
            ]
            try:
                retry = await self._model_chat(
                    diagnostic_task_id=task_id, diagnostic_phase="plan_retry",
                    model=MODEL_NAME, messages=retry_messages, tools=TOOLS,
                    options={"num_predict": 256, "temperature": 0},
                )
                retry_msg = getattr(retry, "message", None)
                if retry_msg is None:
                    retry_msg = retry.get("message", {})
                if isinstance(retry_msg, dict):
                    message = dict(retry_msg)
                else:
                    message = {
                        "role": getattr(retry_msg, "role", "assistant"),
                        "content": getattr(retry_msg, "content", "") or "",
                        "tool_calls": getattr(retry_msg, "tool_calls", []) or [],
                    }
                content_text = message.get("content", "") or ""
                tool_calls = list(message.get("tool_calls", []) or [])
            except Exception as exc:
                print(f"[PLAN RETRY ERROR]: {type(exc).__name__}: {exc!r}")

        if "<tool_call>" in content_text:
            matches = re.findall(
                r"<tool_call>\s*(.*?)\s*</tool_call>",
                content_text,
                re.DOTALL,
            )

            for match in matches:
                try:
                    parsed = json.loads(
                        match.strip()
                    )
                    tool_calls.append(
                        {
                            "function": {
                                "name": parsed.get("name"),
                                "arguments": parsed.get(
                                    "arguments",
                                    {},
                                ),
                            }
                        }
                    )
                except Exception as exc:
                    print(
                        f"[TOOL PARSE ERROR]: "
                        f"{type(exc).__name__}: {exc!r}"
                    )

            content_text = re.sub(
                r"<tool_call>.*?</tool_call>",
                "",
                content_text,
                flags=re.DOTALL,
            ).strip()

            message["content"] = content_text

        if tool_calls:
            normalized_calls, clarification = normalize_tool_calls(
                prompt,
                tool_calls,
            )

            if clarification:
                self.last_plan_error = clarification
                return clarification, []

            tool_calls = normalized_calls
            if not replay_calls:
                grounding_error = validate_application_targets(prompt, tool_calls)
                if grounding_error:
                    self.last_plan_error = grounding_error
                    print(f"[PLAN REJECTED] [task={task_id}]: {grounding_error}")
                    return grounding_error, []
            message["tool_calls"] = tool_calls

            replay_plan = build_replay_plan(tool_calls)
            if replay_plan:
                self.last_replay_plan = replay_plan

        if not tool_calls and contains_physical_action_request(prompt):
            self.last_plan_error = "No validated execution plan was produced."
            # Do not ask a tools-disabled synthesis pass to invent an outcome.
            reply = "I could not produce a validated execution plan. Please restate the action and its target."
            self.history.append({"role": "assistant", "content": reply})
            return reply, []

        pending_actions: list[PendingAction] = []
        telemetry_reply = None
        runtime_reply = None

        if tool_calls:
            self.history.append(message)

            for tool in tool_calls:
                if isinstance(tool, dict):
                    function = tool.get(
                        "function",
                        {},
                    ) or {}
                    func_name = function.get("name")
                    args = function.get(
                        "arguments",
                        {},
                    )
                else:
                    function = getattr(
                        tool,
                        "function",
                        None,
                    )
                    func_name = getattr(
                        function,
                        "name",
                        None,
                    )
                    args = getattr(
                        function,
                        "arguments",
                        {},
                    )

                if isinstance(args, str):
                    try:
                        args = json.loads(args)
                    except Exception:
                        args = {}

                args = dict(args or {})

                print(
                    f"[BRAIN EXECUTING TOOL]: "
                    f"{func_name}({args})"
                )

                if func_name == "find_and_open_file":
                    query = str(args.get("query", ""))
                    folder = str(args.get("folder", ""))
                    prepared = {}
                    async def prepare_open_file(q=query, f=folder, media=args.get("media_only", False), state=prepared):
                        service = await asyncio.to_thread(self._get_resource_service)
                        state['service'] = service
                        try:
                            state['file'] = await asyncio.to_thread(prepare_file, service, q, f, media_only=media)
                        except FileSelectionRequired as exc:
                            # A follow-up must never silently resume a larger failed batch.
                            if len(pending_actions) == 1:
                                self._file_selection = {'files': exc.prepared, 'service': service,
                                                        'expires': time.monotonic() + 60}
                                raise ResourceError(str(exc) + ' Say open the first one (or another listed number) within 60 seconds.') from exc
                            raise
                    async def execute_open_file(state=prepared):
                        return await asyncio.to_thread(open_prepared_file, state['service'], state['file'])
                    pending_actions.append(PendingAction(name=f"operate_resource:open:{query}",
                        execute=execute_open_file, preflight=prepare_open_file))
                    res = f"Scoped file search staged for '{query}' in {folder}; nothing opened yet."

                elif func_name == "find_resources":
                    service = await asyncio.to_thread(self._get_resource_service)
                    matches = await asyncio.to_thread(service.catalog.search, str(args.get("query", "")), root=args.get("root"))
                    res = json.dumps({"candidates": [item.to_dict() for item in matches], "executed": False}, ensure_ascii=False)

                elif func_name == "operate_resource":
                    operation = str(args.get("operation", ""))
                    target = str(args.get("target", ""))
                    options = {"root": args.get("root")}
                    if operation == "open":
                        options["editor"] = args.get("editor")
                    elif operation in {"launch", "run_script"}:
                        options["arguments"] = args.get("arguments", [])
                    if operation == "read":
                        service = await asyncio.to_thread(self._get_resource_service)
                        res = await asyncio.to_thread(service.read_text, target, root=args.get("root"), max_bytes=20_000)
                    else:
                        async def execute_resource(op=operation, name=target, kwargs=options):
                            service = await asyncio.to_thread(self._get_resource_service)
                            return await asyncio.to_thread(getattr(service, op), name, **kwargs)
                        pending_actions.append(PendingAction(
                            name=f"operate_resource:{operation}:{target}", execute=execute_resource,
                        ))
                        res = f"Resource operation '{operation}' staged for '{target}'."

                elif func_name == "get_runtime_status":
                    snapshot = self._runtime_status(exclude_task_id=task_id)
                    res = json.dumps(snapshot)
                    runtime_reply = format_runtime_status(snapshot)

                elif func_name == "get_system_telemetry":
                    metrics = await asyncio.to_thread(collect_telemetry)
                    res = json.dumps(metrics)
                    telemetry_reply = format_uptime(metrics) if args.get("metric") == "uptime" else format_telemetry(metrics)

                elif func_name == "run_python_script":
                    raw_path = str(args.get('script_path', '')).strip()
                    async def run_python_resource(target=raw_path, arguments=args.get('args') or []):
                        service = await asyncio.to_thread(self._get_resource_service)
                        return await asyncio.to_thread(service.run_script, target, arguments=arguments)
                    pending_actions.append(PendingAction(
                        name=f'operate_resource:run_script:{raw_path}', execute=run_python_resource,
                    ))
                    res = f"Python script '{raw_path}' staged through the resource service."

                elif func_name == "control_media":
                    action = args.get("action")

                    key_map = {
                        "volume_up": "volume up",
                        "volume_down": "volume down",
                        "mute": "volume mute",
                        "play_pause": "play/pause media",
                    }

                    target_key = key_map.get(
                        action
                    )

                    if target_key:
                        pending_actions.append(
                            PendingAction(
                                name=(
                                    "control_media:"
                                    f"{action}"
                                ),
                                execute=lambda k=target_key: keyboard.send(k),
                            )
                        )
                        res = (
                            f"Media action '{action}' staged."
                        )
                    else:
                        res = (
                            f"Unknown action '{action}'."
                        )

                elif func_name == "open_application":
                    app_name = str(
                        args.get(
                            "app_name",
                            "",
                        )
                    ).strip()

                    if not app_name:
                        res = "No application name was provided."
                    else:
                        async def preflight_app(target_app: str = app_name) -> None:
                            service = await asyncio.to_thread(self._get_resource_service)
                            try:
                                resource = await asyncio.to_thread(service.catalog.resolve, target_app, suffixes={'.exe', '.app'})
                            except (AmbiguousResource, AccessDenied):
                                raise
                            except ResourceError:
                                resource = None
                            if resource is not None and os.path.splitext(resource.path)[1].casefold() in {'.exe', '.app'}:
                                return
                            # Read-only resolution, using the same resolver as execution.
                            resolved = await asyncio.to_thread(self.capabilities.resources.resolve, target_app)
                            if resolved is None:
                                raise ValueError(f"Application '{target_app}' could not be resolved")

                        async def open_app(
                            target_app: str = app_name,
                        ) -> Any:
                            service = await asyncio.to_thread(self._get_resource_service)
                            try:
                                resource = await asyncio.to_thread(service.catalog.resolve, target_app, suffixes={'.exe', '.app'})
                            except (AmbiguousResource, AccessDenied):
                                raise
                            except ResourceError:
                                resource = None
                            if resource is not None and os.path.splitext(resource.path)[1].casefold() in {'.exe', '.app'}:
                                return await asyncio.to_thread(service.launch, resource.path)
                            return await self.capabilities.open_resource(
                                target_app,
                                task_id=task_id,
                                verify=True,
                            )

                        pending_actions.append(
                            PendingAction(
                                name=(
                                    "open_application:"
                                    f"{app_name}"
                                ),
                                execute=open_app,
                                completion="dispatch",
                                preflight=preflight_app,
                            )
                        )

                        res = (
                            f"Application '{app_name}' "
                            "staged through the capability broker."
                        )

                elif func_name == "open_spotify_search":
                    async def spotify_search(query=args['query']):
                        return await open_spotify_search(query)
                    pending_actions.append(PendingAction(
                        name="open_spotify_search:" + args['query'], execute=spotify_search, completion="wait"))
                    res = "Spotify search staged; automatic Spotify playback is not connected."

                elif func_name == "play_youtube":
                    if not hasattr(self, 'youtube_playback'):
                        self.youtube_playback = YouTubePlayback()
                    async def play_video(query=args['query']):
                        return await self.youtube_playback.play(query)
                    pending_actions.append(PendingAction(
                        name="play_youtube:" + args['query'], execute=play_video, completion="wait"))
                    res = "YouTube playback staged; not yet verified."

                elif func_name == "open_website":
                    raw_target = str(
                        args.get(
                            "target",
                            "",
                        )
                    ).strip()
                    target = raw_target.lower()
                    search_query = str(
                        args.get(
                            "query",
                            "",
                        )
                    ).strip()

                    try:
                        count = int(
                            args.get(
                                "count",
                                1,
                            )
                        )
                        count = max(
                            1,
                            min(count, 15),
                        )
                    except (
                        ValueError,
                        TypeError,
                    ):
                        count = 1

                    if not raw_target:
                        res = (
                            "No website target was provided."
                        )
                    else:
                        site_search_templates = {
                            "youtube": (
                                "https://www.youtube.com/"
                                "results?search_query={}"
                            ),
                            "google": (
                                "https://www.google.com/"
                                "search?q={}"
                            ),
                            "github": (
                                "https://github.com/"
                                "search?q={}"
                            ),
                            "reddit": (
                                "https://www.reddit.com/"
                                "search/?q={}"
                            ),
                            "bing": (
                                "https://www.bing.com/"
                                "search?q={}"
                            ),
                            "duckduckgo": (
                                "https://duckduckgo.com/"
                                "?q={}"
                            ),
                        }

                        normalized_domain = (
                            target
                            .replace(
                                "https://",
                                "",
                            )
                            .replace(
                                "http://",
                                "",
                            )
                            .removeprefix(
                                "www."
                            )
                            .rstrip("/")
                        )

                        site_key = (
                            normalized_domain
                            if normalized_domain
                            in site_search_templates
                            else target
                        )

                        template = site_search_templates.get(
                            site_key
                        )

                        if search_query and template:
                            url = template.format(
                                urllib.parse.quote_plus(
                                    search_query
                                )
                            )
                        elif (
                            search_query
                            and "."
                            in raw_target
                            and " "
                            not in raw_target
                        ):
                            url = (
                                "https://www.google.com/"
                                "search?q="
                                + urllib.parse.quote_plus(
                                    f"site:{normalized_domain} "
                                    f"{search_query}"
                                )
                            )
                        elif target in SITE_MAP:
                            url = SITE_MAP[target]
                        elif target.startswith(
                            (
                                "http://",
                                "https://",
                            )
                        ):
                            url = raw_target
                        elif (
                            "."
                            in raw_target
                            and " "
                            not in raw_target
                        ):
                            url = (
                                f"https://{raw_target}"
                            )
                        else:
                            encoded_query = urllib.parse.quote(
                                raw_target,
                                safe="",
                            )
                            url = (
                                "https://www.google.com/"
                                "search?q="
                                f"{encoded_query}"
                            )

                        for _ in range(count):
                            async def open_web(
                                target_url: str = url,
                            ) -> Any:
                                return await self.capabilities.open_resource(
                                    target_url,
                                    task_id=task_id,
                                    verify=False,
                                )

                            pending_actions.append(
                                PendingAction(
                                    name=(
                                        "open_website:"
                                        f"{url}"
                                    ),
                                    execute=open_web,
                                    completion="dispatch",
                                )
                            )

                        if search_query:
                            res = (
                                f"Website search navigation to "
                                f"'{url}' staged ({count} time(s))."
                            )
                        else:
                            res = (
                                f"Website destination '{url}' staged "
                                f"({count} time(s))."
                            )

                elif func_name == "activate_protocol":
                    protocol = args.get("protocol")

                    if protocol == "dev_mode":
                        pending_actions.append(
                            PendingAction(
                                name="activate_protocol:dev_mode:ide",
                                execute=lambda: subprocess.Popen(
                                    "code",
                                    shell=True,
                                ),
                            )
                        )

                        pending_actions.append(
                            PendingAction(
                                name="activate_protocol:dev_mode:terminal",
                                execute=lambda: subprocess.Popen(
                                    "start wt",
                                    shell=True,
                                ),
                            )
                        )

                        pending_actions.append(
                            PendingAction(
                                name="activate_protocol:dev_mode:github",
                                execute=lambda: webbrowser.open(
                                    "https://github.com"
                                ),
                            )
                        )

                        res = (
                            "Dev protocol initiated. IDE, terminal, "
                            "and repository staged."
                        )

                    elif protocol == "stealth_mode":
                        pending_actions.append(
                            PendingAction(
                                name="activate_protocol:stealth_mode:mute",
                                execute=lambda: keyboard.send(
                                    "volume mute"
                                ),
                            )
                        )

                        pending_actions.append(
                            PendingAction(
                                name="activate_protocol:stealth_mode:chrome",
                                execute=lambda: subprocess.Popen(
                                    "taskkill /F /IM chrome.exe",
                                    shell=True,
                                ),
                            )
                        )

                        res = (
                            "Stealth protocol active. Audio muted and "
                            "browser instances terminated."
                        )

                    else:
                        res = (
                            f"Protocol '{protocol}' acknowledged."
                        )

                elif func_name == "terminate_process":
                    proc = (
                        str(
                            args.get(
                                "process_name",
                                "",
                            )
                        )
                        .lower()
                        .replace(
                            ".exe",
                            "",
                        )
                        .strip()
                    )

                    if not SAFE_PROCESS_NAME.fullmatch(proc):
                        res = (
                            f"I can only close a program by its plain process name; "
                            f"'{proc}' is not one. Nothing was closed."
                        )
                    elif proc in PROTECTED_PROCESSES:
                        res = f"'{proc}' is part of Windows. I will not close it."
                    else:
                        pending_actions.append(
                            PendingAction(
                                name=(
                                    "terminate_process:"
                                    f"{proc}"
                                ),
                                # An argument list, never a shell: the name cannot run anything else.
                                execute=lambda p=proc: subprocess.Popen(
                                    ["taskkill", "/F", "/IM", f"{p}.exe"],
                                ),
                            )
                        )

                        res = (
                            f"Termination signal dispatched for "
                            f"process '{proc}'."
                        )

                elif func_name == "manage_clipboard":
                    if pyperclip is None:
                        res = (
                            "Clipboard module unavailable. Install using "
                            "'pip install pyperclip'."
                        )
                    else:
                        action = args.get("action")

                        if action == "read":
                            # The clipboard may hold a password: show it only in the
                            # Ops panel (silent, never spoken) and tell the model its size.
                            clip_text = pyperclip.paste() or ""
                            nc = getattr(self, "nc", None)
                            if clip_text and nc is not None:
                                await nc.publish("ultron.voice", json.dumps({
                                    "text": "Clipboard: " + clip_text[:500],
                                    "silent": True,
                                    "requestId": task_id,
                                }).encode())
                            res = (
                                f"The clipboard holds {len(clip_text)} characters of text. "
                                "They are shown in the Ops panel and must not be read aloud."
                                if clip_text else "The clipboard is empty."
                            )

                        elif action == "write":
                            pyperclip.copy(
                                args.get(
                                    "content",
                                    "",
                                )
                            )
                            res = (
                                "New text successfully written to "
                                "system clipboard."
                            )

                        else:
                            res = "Invalid clipboard action."

                elif func_name == "system_power_control":
                    cmd_type = args.get("command")

                    if cmd_type == "lock":
                        pending_actions.append(
                            PendingAction(
                                name="system_power_control:lock",
                                execute=lambda: subprocess.Popen(
                                    "rundll32.exe user32.dll,LockWorkStation",
                                    shell=True,
                                ),
                            )
                        )
                        res = "Workstation lock staged."

                    elif cmd_type == "sleep":
                        pending_actions.append(
                            PendingAction(
                                name="system_power_control:sleep",
                                execute=lambda: subprocess.Popen(
                                    "rundll32.exe powrprof.dll,SetSuspendState 0,1,0",
                                    shell=True,
                                ),
                            )
                        )
                        res = "System sleep staged."

                    else:
                        res = (
                            f"Power action '{cmd_type}' "
                            "is not implemented."
                        )

                elif func_name == "organize_folder":
                    target_dir = str(
                        args.get(
                            "target_folder",
                            "",
                        )
                    ).strip()

                    if target_dir:
                        resolved_dir = os.path.expanduser(
                            target_dir
                        )
                    else:
                        resolved_dir = os.path.expanduser(
                            "~/Downloads"
                        )

                    refusal = organizable_folder_error(resolved_dir)
                    if refusal:
                        res = refusal
                    else:
                        def sanitize(
                            folder: str = resolved_dir,
                        ) -> Any:
                            categories = {
                                "Images": [
                                    ".png",
                                    ".jpg",
                                    ".jpeg",
                                    ".svg",
                                ],
                                "Documents": [
                                    ".pdf",
                                    ".docx",
                                    ".txt",
                                    ".csv",
                                ],
                                "Software": [
                                    ".exe",
                                    ".msi",
                                ],
                            }

                            failed = []
                            for file in os.listdir(folder):
                                ext = os.path.splitext(
                                    file
                                )[1].lower()

                                for cat, exts in categories.items():
                                    if ext in exts:
                                        cat_folder = os.path.join(
                                            folder,
                                            cat,
                                        )

                                        os.makedirs(
                                            cat_folder,
                                            exist_ok=True,
                                        )

                                        try:
                                            shutil.move(
                                                os.path.join(
                                                    folder,
                                                    file,
                                                ),
                                                os.path.join(
                                                    cat_folder,
                                                    file,
                                                ),
                                            )
                                        except Exception as exc:
                                            failed.append(f"'{file}' ({exc})")
                            if failed:
                                # Report what did not move instead of claiming success.
                                raise RuntimeError(
                                    f"{len(failed)} file(s) could not be moved: "
                                    + "; ".join(failed[:3])
                                )

                        pending_actions.append(
                            PendingAction(
                                name=(
                                    "organize_folder:"
                                    f"{resolved_dir}"
                                ),
                                execute=sanitize,
                                completion="wait",
                            )
                        )

                        res = (
                            f"Folder organization for "
                            f"'{resolved_dir}' staged."
                        )

                elif func_name == "live_web_search":
                    if DDGS is None:
                        res = (
                            "Search module unavailable. Install using "
                            "'pip install -r requirements/search.txt'."
                        )
                    else:
                        query = str(
                            args.get(
                                "query",
                                "",
                            )
                        ).strip()

                        try:
                            with DDGS() as ddgs:
                                search_results = [
                                    r["body"]
                                    for r in ddgs.text(
                                        query,
                                        max_results=2,
                                    )
                                ]

                            res = (
                                "Live Search Results: "
                                + " ".join(
                                    search_results
                                )
                            )
                        except Exception as e:
                            res = (
                                f"Web search encountered an error: "
                                f"{e}"
                            )

                elif func_name == "query_knowledge_base":
                    query_text = str(
                        args.get(
                            "query",
                            "",
                        )
                    ).strip()

                    try:
                        import chromadb
                        from ollama import Client as SyncOllamaClient

                        chroma_client = (
                            chromadb.PersistentClient(
                                path="./chroma_db"
                            )
                        )

                        collection = (
                            chroma_client.get_or_create_collection(
                                name="ultron_knowledge"
                            )
                        )

                        ollama_sync = SyncOllamaClient()

                        emb_res = ollama_sync.embed(
                            model="nomic-embed-text",
                            input=query_text,
                        )

                        query_emb = emb_res[
                            "embeddings"
                        ][0]

                        results = collection.query(
                            query_embeddings=[
                                query_emb
                            ],
                            n_results=3,
                        )

                        matched_docs = results.get(
                            "documents",
                            [[]],
                        )[0]

                        if matched_docs:
                            res = (
                                "Knowledge Base Content:\n"
                                + "\n---\n".join(
                                    matched_docs
                                )
                            )
                        else:
                            res = (
                                "No matching documents found "
                                "in knowledge base."
                            )

                    except Exception as e:
                        res = (
                            f"Knowledge base search error: "
                            f"{e}"
                        )

                else:
                    res = "Tool unavailable."

                print(
                    f"[TOOL RESULT]: {res}"
                )

                self.history.append(
                    {
                        "role": "tool",
                        "content": res,
                    }
                )

        # For physical actions the final response is deliberately deferred
        # to the authoritative execution ledger in main().
        if not tool_calls:
            # The initial response already answers a conversational request.
            # A second tools-disabled call has no new evidence to summarize.
            final_text = content_text or "Could you clarify your question?"
        elif len(tool_calls) == 1 and runtime_reply is not None:
            final_text = runtime_reply
        elif len(tool_calls) == 1 and telemetry_reply is not None:
            final_text = telemetry_reply
        elif not pending_actions:
            try:
                final_text = await self._word_tool_results(task_id)

            except Exception as e:
                print(
                    "[BRAIN ERROR]: Synthesis pass failed: "
                    f"{type(e).__name__}: {e!r}"
                )

                final_text = (
                    content_text
                    or "The requested information was processed."
                )
        else:
            final_text = (
                content_text
                or "The requested actions have been staged for execution."
            )

        self.history.append(
            {
                "role": "assistant",
                "content": final_text,
            }
        )


        if explicit_calls and explicit_sequence_plan(prompt):
            for action in pending_actions:
                action.stop_on_failure = True
        return final_text, pending_actions






async def main():

    nc = NATS()



    try:

        await nc.connect(

            servers=[NATS_URL],

            name="ultron-brain",

            max_reconnect_attempts=-1,

            reconnect_time_wait=2,

        )

    except Exception as e:

        print(f"[NATS CONNECTION ERROR]: {e}")

        return



    heartbeat = asyncio.create_task(heartbeat_loop(nc, "brain"))  # noqa: F841 - the start window watches this

    try:

        init_memory_db()
        unfinished = fail_unfinished_tasks()

    except Exception as e:

        print(f"[MEMORY DB ERROR]: {e}")

        await nc.drain()

        await nc.close()

        return



    brain = UltronBrain(nc)



    # Ollama is a required dependency for intent processing.

    # Do not accept intents until the endpoint and configured model are healthy.

    await brain.ollama.wait_until_ready()



    print(

        f"[ULTRON BRAIN]: Synchronized Professional Engine ({MODEL_NAME})."

    )



    learner = user_facts.WhenQuiet(brain.learn_facts)
    learner.start()  # Messages from before a restart may be waiting.

    async def intent_handler(msg):
        received_at = time.perf_counter()
        await learner.stop()
        async with brain.task_lock:
            task_id = str(uuid.uuid4())
            print(f"[BRAIN TIMING] [task={task_id}] handler_lock_wait_seconds={time.perf_counter() - received_at:.3f}", flush=True)
            brain._tier_record = TierRecord(task_id)
            tier_outcome, replied_at, prompt = "error", None, ""
            early = None

            try:
                data = json.loads(msg.data.decode())
                prompt = str(data.get("prompt", "")).strip()

                if not prompt:
                    return

                print(
                    f"\n[ULTRON INTENT RECEIVED] "
                    f"[task={task_id}]: '{prompt}'"
                )
                brain.operations.begin(task_id, prompt)

                log_chat("user", prompt)

                # Status and courtesy messages must never be handed to the LLM
                # as fresh physical-action decisions. These are deterministic
                # conversational paths.
                local_reply = brain._compose_local_reply(prompt)
                if local_reply is not None:
                    if hasattr(brain, 'youtube_playback'):
                        brain.youtube_playback.clear_choice()
                    await brain._publish_visual("thinking", task_id=task_id)
                    brain._mark_tier("local_answer", "local")
                    reply_text = local_reply
                    pending_actions = []
                    action_ok = True
                    action_error = None

                else:
                    planning_started = time.perf_counter()
                    brain.operations.stage(task_id, "planning")
                    if not contains_physical_action_request(prompt):
                        async def speak_early(sentence):
                            await nc.publish(VOICE_PART_SUBJECT, json.dumps(
                                {"speech": sentence, "taskId": task_id}).encode())
                        early = brain._early_speech = EarlySpeech(
                            speak_early, lambda: brain.operations.stop_requested(task_id))
                    reply_text, pending_actions = await brain.process_intent(
                        prompt,
                        task_id,
                    )

                    # -------------------------------------------------
                    # PHYSICAL ACTION EXECUTION
                    # -------------------------------------------------

                    print(f"[BRAIN TIMING] [task={task_id}] plan_and_prepare_seconds={time.perf_counter() - planning_started:.3f}", flush=True)
                    execution_started = time.perf_counter()
                    action_ok, action_error = await brain._run_pending_actions(
                        pending_actions,
                        task_id,
                    )
                    print(f"[BRAIN TIMING] [task={task_id}] execution_seconds={time.perf_counter() - execution_started:.3f}", flush=True)
                    if brain.last_plan_error:
                        action_ok = False
                        action_error = brain.last_plan_error

                if pending_actions:
                    # The execution ledger, not the model's planning text, is
                    # authoritative for physical action claims.
                    reply_text = brain._compose_execution_response(
                        task_id
                    )

                    if not action_ok and action_error:
                        print(
                            f"[EXECUTION SUMMARY ERROR] "
                            f"[task={task_id}]: {action_error}"
                        )

                                # Never allow an LLM-generated response to claim physical
                # execution when the execution layer has no evidence.
                execution_evidence = brain.execution_ledger.get(task_id) or []

                if (
                    not execution_evidence
                    and contains_physical_action_request(prompt)
                    and contains_execution_claim(reply_text)
                    and not is_task_status_request(prompt)
                ):
                    print(
                        f"[EXECUTION TRUTH GUARD] "
                        f"[task={task_id}]: blocked unsupported execution claim."
                    )
                    reply_text = (
                        "I did not execute that action because no validated "
                        "execution plan was produced."
                    )
                    action_ok = False
                    action_error = "No validated execution evidence."

                print(
                    f"[ULTRON BRAIN RESPONSE] "
                    f"[task={task_id}]: '{reply_text}'"
                )

                log_chat("assistant", reply_text)

                stopped = brain.operations.stop_requested(task_id)
                if stopped and pending_actions:
                    ledger = brain.execution_ledger.get(task_id) or []
                    ran = [entry for entry in ledger if entry.get("state") != "cancelled"]
                    reply_text = (
                        f"Stopped. {len(ran)} of {len(ledger)} steps had already run"
                        + (": " + ", ".join(brain._friendly_action_name(e["name"]) for e in ran) if ran else "")
                        + ". Nothing was undone."
                    )
                if local_reply is None:
                    final_status = "cancelled" if stopped else ("completed" if action_ok else "failed")
                    update_task(
                        task_id,
                        final_status,
                        result_text=reply_text,
                        error_text=action_error,
                        execution=brain.execution_ledger.get(task_id),
                        event_message=(
                            "Task stopped from the dashboard."
                            if stopped
                            else "Task completed successfully."
                            if action_ok
                            else "Task completed with execution failures."
                        ),
                    )

                # -------------------------------------------------
                # SPEECH RESPONSE
                # -------------------------------------------------

                payload = json.dumps(
                    {
                        "text": reply_text,
                        "speech": early.rest(reply_text) if early else reply_text,
                        # Its first sentence was sent to the daemon already.
                        "continues": bool(early and early.spoken),
                        "taskId": task_id,
                        "requestId": data.get("requestId") if isinstance(data.get("requestId"), str) else None,
                        # A stopped task's reply is shown on the dashboard, not spoken.
                        "silent": stopped,
                        "cancelled": stopped,
                        "execution": {
                            "success": action_ok,
                            "error": action_error,
                        },
                    },
                    separators=(",", ":"),
                ).encode()

                await nc.publish(
                    "ultron.voice",
                    payload,
                )

                await nc.flush()
                replied_at = time.perf_counter()
                tier_outcome = "cancelled" if stopped else ("ok" if action_ok else "failed")

                # -------------------------------------------------
                # TASK COMPLETE / TERMINAL VISUAL STATE
                # -------------------------------------------------

                if action_ok:
                    await brain._publish_visual(
                        "idle",
                        task_id=task_id,
                    )
                else:
                    await brain._publish_visual(
                        "alert",
                        task_id=task_id,
                    )

                    # Keep ALERT visibly present before returning
                    # to the neutral idle state.
                    await asyncio.sleep(0.75)

                    await brain._publish_visual(
                        "idle",
                        task_id=task_id,
                    )

            except Exception as e:
                print(
                    f"[INTENT HANDLING ERROR] "
                    f"[task={task_id}]: {e}"
                )

                try:
                    update_task(
                        task_id,
                        "failed",
                        error_text=str(e),
                        event_message="Task handling raised an unexpected error.",
                    )
                except Exception as memory_error:
                    print(
                        f"[TASK MEMORY ERROR] [task={task_id}]: {memory_error}"
                    )

                await brain._publish_visual(
                    "alert",
                    task_id=task_id,
                )

                try:
                    error_payload = json.dumps(
                        {
                            "text": (
                                "An internal error occurred "
                                "while processing your request."
                            ),
                            "speech": (
                                "An internal error occurred "
                                "while processing your request."
                            ),
                            "continues": bool(early and early.spoken),
                            "taskId": task_id,
                        },
                        separators=(",", ":"),
                    ).encode()

                    await nc.publish(
                        "ultron.voice",
                        error_payload,
                    )

                    await nc.flush()

                except Exception as voice_error:
                    print(
                        f"[VOICE ERROR] "
                        f"[task={task_id}]: {voice_error}"
                    )

                # Give ALERT a short visual window before returning
                # to the neutral entity state.
                await asyncio.sleep(0.25)

                await brain._publish_visual(
                    "idle",
                    task_id=task_id,
                )
            finally:
                brain._early_speech = None
                brain.operations.finish(task_id)
                learner.start()
                record, brain._tier_record = brain._tier_record, None
                if prompt:  # An empty message is not a request.
                    try:
                        row = record.as_row((replied_at or time.perf_counter()) - received_at, tier_outcome)
                        print(format_tier_line(row), flush=True)
                    except Exception as tier_error:  # Measurement must never break a task.
                        print(f"[BRAIN TIER ERROR] [task={task_id}]: {tier_error}", flush=True)

    async def google_notify(text):
        await nc.publish("ultron.voice", json.dumps({"text": text, "speech": text, "statusKey": "google-background", "speechTtl": 20}).encode())

    google_worker = asyncio.create_task(brain.google_updates.run(google_notify))
    vitals_worker = asyncio.create_task(vitals_loop(brain.signals))

    inbox = IntentInbox(brain, nc, intent_handler, google_request_kind)
    intent_worker = asyncio.create_task(inbox.run())

    # -----------------------------------------------------------------
    # OPERATIONS DASHBOARD: status, stop and component heartbeats
    # -----------------------------------------------------------------
    def services_status():
        google = brain.google_updates
        return {
            "ollama": {"ok": brain.ollama.is_ready, "detail": MODEL_NAME},
            "spotify": {"ok": bool(spotify_configured()),
                        "detail": "connected" if spotify_configured() else "not connected"},
            "google": {"ok": bool(google.enabled) and "unavailable" not in google.status.lower()
                       and "failed" not in google.status.lower(),
                       "detail": google.status[:160]},
        }

    async def ops_status(msg):
        if not msg.reply:
            return
        try:
            rows = await asyncio.to_thread(get_recent_tasks, 20)
            recent = recent_task_rows(rows)
        except Exception as exc:
            recent = []
            print(f"[OPS STATUS] recent tasks unavailable: {type(exc).__name__}")
        snapshot = brain.operations.snapshot(
            queued=inbox.pending.qsize(), recent=recent, services=services_status())
        await nc.publish(msg.reply, json.dumps(snapshot, default=str).encode())

    async def ops_stop(msg):
        await nc.publish("ultron.voice.cancel", b"{}")
        cleared = inbox.clear_pending()
        stopped = brain.operations.request_stop()
        print(f"[OPS STOP] task={stopped} cleared_queued={cleared}", flush=True)
        if msg.reply:
            await nc.publish(msg.reply, json.dumps(
                {"stoppedTask": stopped, "clearedQueued": cleared}).encode())

    desk = ReminderDesk()
    desk_jobs = set()  # asyncio only keeps weak references

    async def answer_schedule(request, now, request_id):
        reply, ok = await asyncio.to_thread(desk.reply, request, now)
        await nc.publish("ultron.voice", json.dumps({
            "text": reply, "speech": reply, "requestId": request_id, "speechTtl": 20,
            "execution": {"success": ok, "error": None if ok else "schedule"}}).encode())
        print(f"[FAST REPLY] kind=schedule success={ok}", flush=True)

    async def receive_intent(msg):
        try:
            data = json.loads(msg.data.decode())
            prompt, request_id = data.get("prompt"), data.get("requestId")
        except (ValueError, AttributeError):
            prompt = request_id = None
        now = datetime.now()
        request = desk.understand(prompt, now)
        if request:
            # In the background: a slow Google reply must not hold up "stop speaking".
            job = asyncio.create_task(answer_schedule(request, now, request_id))
            desk_jobs.add(job)
            job.add_done_callback(desk_jobs.discard)
            return
        # "Remember that my email is ..." must not be answered as a question about email.
        memory = user_facts.is_memory_request(prompt)
        await (inbox.pending.put(msg) if memory else inbox.receive(msg))

    async def ops_heartbeat(msg):
        brain.operations.record_heartbeat(msg.data)

    await nc.subscribe(STATUS_SUBJECT, cb=ops_status)
    await nc.subscribe(STOP_SUBJECT, cb=ops_stop)
    await nc.subscribe(HEARTBEAT_SUBJECT, cb=ops_heartbeat)
    await nc.subscribe(

        "ultron.intent",

        cb=receive_intent,

    )



    print(

        "[ULTRON BRAIN]: Intent bus online. "

        "Autonomous visual state synchronization active."

    )



    if unfinished:
        text = (f'I was restarted before I finished this request: "{unfinished[:200]}". '
                'I did not repeat it. Check what was done before you ask again.')
        await nc.publish("ultron.voice", json.dumps({
            "text": text, "speech": text, "speechTtl": 60,
            "execution": {"success": False, "error": "interrupted"}}).encode())

    try:



        while True:

            await asyncio.sleep(3600)



    except asyncio.CancelledError:

        pass



    finally:
        vitals_worker.cancel()
        await learner.stop()
        intent_worker.cancel()
        try:
            await intent_worker
        except asyncio.CancelledError:
            pass
        if hasattr(brain, "youtube_playback"):
            try:
                await asyncio.wait_for(brain.youtube_playback.close(), timeout=10)
            except Exception:
                print("[YOUTUBE]: Browser cleanup did not complete.")
        google_worker.cancel()
        try:
            await google_worker
        except asyncio.CancelledError:
            pass

        print(

            "[ULTRON BRAIN]: "

            "Shutting down NATS connection gracefully..."

        )



        try:

            await nc.drain()

        except Exception:

            pass



        try:

            await nc.close()

        except Exception:

            pass





if __name__ == "__main__":



    try:

        asyncio.run(main())



    except KeyboardInterrupt:



        print(

            "\n[ULTRON] Brain agent offline."

        )
