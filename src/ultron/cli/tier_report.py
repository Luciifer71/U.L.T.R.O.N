"""Summarise which tier answered recent requests, from the brain's logs.

Usage:
    python run_ultron.py tier-report            # runtime/logs/brain_agent.log*
    python run_ultron.py tier-report FILE ...   # specific log files
    python run_ultron.py tier-report --json     # machine-readable summary

Reads only the [BRAIN TIER] lines, which hold labels and numbers, never the
user's words. Nothing is sent anywhere.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from ultron.control.request_tiers import format_report, parse_lines, summarise
from ultron.paths import project_root


def default_logs(root: Path) -> list[Path]:
    folder = root / "runtime" / "logs"
    # The rotated older file first, so rows stay in time order.
    return [path for path in (folder / "brain_agent.log.1", folder / "brain_agent.log") if path.is_file()]


def read_rows(paths: list[Path]) -> list[dict]:
    rows = []
    for path in paths:
        with path.open(encoding="utf-8", errors="replace") as handle:
            rows.extend(parse_lines(handle))
    return rows


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="run_ultron.py tier-report",
                                     description="Show which tier answered recent requests.")
    parser.add_argument("logs", nargs="*", type=Path, help="log files (default: runtime/logs/brain_agent.log*)")
    parser.add_argument("--json", action="store_true", help="print the summary as JSON")
    args = parser.parse_args(argv)
    paths = args.logs or default_logs(project_root())
    missing = [str(path) for path in paths if not path.is_file()]
    if missing:
        print("Log file not found: " + ", ".join(missing), file=sys.stderr)
        return 2
    if not paths:
        print("No brain log found in runtime/logs. Start Ultron with start-ultron.cmd, "
              "use it for a while, then run this again.")
        return 0
    summary = summarise(read_rows(paths))
    if args.json:
        print(json.dumps(summary, indent=2))
    else:
        print("Logs: " + ", ".join(str(path) for path in paths))
        print(format_report(summary))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
