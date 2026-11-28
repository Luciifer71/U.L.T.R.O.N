# Request tiers

Ultron answers each request with the cheapest path that can handle it. Only
requests that no rule understands reach the local model. This page explains how
to see how often each path is used, so changes that reduce model use can be
chosen from real numbers instead of guesses.

This is measurement only. It does not change how any request is handled.

## Tiers

| Tier | Meaning | Uses the model? |
| --- | --- | --- |
| `local_answer` | Direct reply from the computer: time, date, disk, status | No |
| `rule_plan` | A rule recognised the request: open apps, Spotify, files, YouTube choice | No |
| `replay` | Repeated the last safe task | No |
| `clarify` | Asked for a missing detail (incomplete list, unknown app) | No |
| `model_plan` | The local model planned the request | Yes |

`route` names the specific path, for example `spotify`, `launch`, `file` or `planner`.

## The log line

The brain prints one line per request, after the reply is sent:

```text
[BRAIN TIER] {"task_id": "…", "tier": "rule_plan", "route": "launch", "model_calls": 0, "model_phases": {}, "model_seconds": 0.0, "total_seconds": 0.41, "outcome": "ok"}
```

- `model_calls` / `model_phases`: model requests made: `plan`, `plan_retry` (second try
  after an unusable first answer) and `followup` (wording a reply from tool results).
- `model_seconds`: time spent waiting for the model, including any model loading.
- `total_seconds`: from receiving the request to sending the reply. Action time is included.
- `outcome`: `ok`, `failed`, `cancelled` or `error`.

The line holds labels and numbers only, never the request's words. Route names are
fixed words in the code; a test enforces this.

## Report

Start Ultron with `start-ultron.cmd` (the launcher writes `runtime/logs/brain_agent.log`),
use it normally, then run:

```powershell
.\.venv\Scripts\python.exe .\run_ultron.py tier-report
```

Add `--json` for a machine-readable summary, or pass log files explicitly. The log
rotates at about 2 MB and keeps one older file, so the report covers recent sessions
only. Medians are used so a single slow request (for example a cold model load)
does not distort the result.

Read `model_plan`'s share and its routes first: those are the requests a new rule or a
lighter tier could take over.
