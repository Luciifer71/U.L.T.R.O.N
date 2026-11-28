"""Which tier answered each request, and how much model time it used.

A request is answered by the cheapest path that can handle it:

- ``local_answer``: a direct reply from the computer (time, disk, status)
- ``rule_plan``: a rule-based plan, no model (open apps, Spotify, files)
- ``replay``: repeating the last safe task
- ``clarify``: Ultron asked for more detail without using the model
- ``model_plan``: the local model planned the request

The brain prints one ``[BRAIN TIER]`` line per request. It holds labels and
numbers only, never the user's words. ``run_ultron.py tier-report`` reads those
lines from ``runtime/logs`` and summarises them. This is measurement only: it
does not change how any request is handled.
"""
from __future__ import annotations

import json
import statistics
from dataclasses import dataclass, field

TIERS = ("local_answer", "rule_plan", "replay", "clarify", "model_plan")
LINE_PREFIX = "[BRAIN TIER] "


@dataclass
class TierRecord:
    task_id: str
    tier: str | None = None
    route: str | None = None
    model_calls: dict[str, int] = field(default_factory=dict)
    model_seconds: float = 0.0

    def mark(self, tier: str, route: str) -> None:
        if tier not in TIERS:
            raise ValueError(f"unknown tier: {tier}")
        self.tier, self.route = tier, route

    def add_model_call(self, phase: str, seconds: float) -> None:
        self.model_calls[phase] = self.model_calls.get(phase, 0) + 1
        self.model_seconds += max(0.0, seconds)

    def as_row(self, total_seconds: float, outcome: str) -> dict:
        calls = sum(self.model_calls.values())
        tier = self.tier or ("model_plan" if calls else "unlabelled")
        return {
            "task_id": self.task_id,
            "tier": tier,
            "route": self.route or "unknown",
            "model_calls": calls,
            "model_phases": dict(sorted(self.model_calls.items())),
            "model_seconds": round(self.model_seconds, 3),
            "total_seconds": round(max(0.0, total_seconds), 3),
            "outcome": outcome,
        }


def format_line(row: dict) -> str:
    return LINE_PREFIX + json.dumps(row, separators=(", ", ": "))


def parse_lines(lines) -> list[dict]:
    """Return the tier rows found in log text, skipping anything malformed."""
    rows = []
    for line in lines:
        start = line.find(LINE_PREFIX)
        if start < 0:
            continue
        try:
            row = json.loads(line[start + len(LINE_PREFIX):].strip())
        except ValueError:
            continue
        if isinstance(row, dict) and isinstance(row.get("tier"), str):
            rows.append(row)
    return rows


def _seconds(row: dict, key: str) -> float | None:
    value = row.get(key)
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def summarise(rows: list[dict]) -> dict:
    """Count requests per tier with median total and model time."""
    tiers: dict[str, dict] = {}
    phases: dict[str, int] = {}
    for row in rows:
        entry = tiers.setdefault(row["tier"], {"count": 0, "total": [], "model": [], "routes": {}})
        entry["count"] += 1
        route = str(row.get("route") or "unknown")
        entry["routes"][route] = entry["routes"].get(route, 0) + 1
        total = _seconds(row, "total_seconds")
        if total is not None:
            entry["total"].append(total)
        model = _seconds(row, "model_seconds")
        if model is not None and (row.get("model_calls") or 0) > 0:
            entry["model"].append(model)
        for phase, count in (row.get("model_phases") or {}).items():
            if isinstance(count, int):
                phases[phase] = phases.get(phase, 0) + count
    result = {}
    for name, entry in tiers.items():
        result[name] = {
            "count": entry["count"],
            "median_total_seconds": statistics.median(entry["total"]) if entry["total"] else None,
            "median_model_seconds": statistics.median(entry["model"]) if entry["model"] else None,
            "routes": dict(sorted(entry["routes"].items(), key=lambda item: (-item[1], item[0]))),
        }
    return {"requests": len(rows), "tiers": result, "model_phases": dict(sorted(phases.items()))}


def format_report(summary: dict) -> str:
    total = summary["requests"]
    if not total:
        return "No [BRAIN TIER] lines found yet. Use Ultron for a while, then run this again."
    lines = [f"Requests: {total}", "",
             f"{'tier':<14}{'count':>6}{'share':>8}{'median total':>15}{'median model':>15}"]
    order = [t for t in TIERS if t in summary["tiers"]] + sorted(set(summary["tiers"]) - set(TIERS))
    for name in order:
        entry = summary["tiers"][name]
        share = f"{entry['count'] / total:.0%}"
        med_total = "-" if entry["median_total_seconds"] is None else f"{entry['median_total_seconds']:.2f} s"
        med_model = "-" if entry["median_model_seconds"] is None else f"{entry['median_model_seconds']:.2f} s"
        lines.append(f"{name:<14}{entry['count']:>6}{share:>8}{med_total:>15}{med_model:>15}")
    lines.append("")
    phases = summary["model_phases"]
    calls = sum(phases.values())
    detail = ", ".join(f"{count} {phase}" for phase, count in phases.items())
    lines.append(f"Model calls: {calls}" + (f" ({detail})" if detail else ""))
    lines.append("")
    lines.append("Routes per tier:")
    for name in order:
        routes = ", ".join(f"{route} {count}" for route, count in summary["tiers"][name]["routes"].items())
        lines.append(f"  {name}: {routes}")
    return "\n".join(lines)
