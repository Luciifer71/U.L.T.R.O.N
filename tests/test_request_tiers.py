"""Request tier labels: measurement only, numbers and labels, never user words."""
from __future__ import annotations

import ast
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from ultron.agents.brain_agent import UltronBrain
from ultron.cli import tier_report
from ultron.control.request_tiers import (
    LINE_PREFIX, TIERS, TierRecord, format_line, format_report, parse_lines, summarise,
)

ROOT = Path(__file__).resolve().parents[1]


def bare_brain() -> UltronBrain:
    brain = object.__new__(UltronBrain)
    brain.execution_ledger = {}
    brain.last_replay_plan = None
    brain.history = [{"role": "system", "content": "test"}]
    brain._tier_record = TierRecord("task")

    async def visual(*args, **kwargs):
        pass

    brain._publish_visual = visual
    return brain


# ---------------------------------------------------------------- brain paths

def test_model_plan_counts_plan_and_retry_calls(monkeypatch):
    async def run():
        brain = bare_brain()
        calls = []

        async def chat(**kwargs):
            calls.append(kwargs)
            if len(calls) == 1:
                return {"message": {"content": "I opened Calculator."}}
            return {"message": {"tool_calls": [{"function": {
                "name": "open_application", "arguments": {"app_name": "Calculator"}}}]}}

        brain.ollama = SimpleNamespace(chat=chat)
        brain.capabilities = SimpleNamespace(open_resource=lambda *a, **kw: None)
        monkeypatch.setattr("ultron.agents.brain_agent.create_task", lambda *a, **kw: None)
        await brain.process_intent("I would like you to open calculator.", "task")
        row = brain._tier_record.as_row(1.0, "ok")
        assert row["tier"] == "model_plan"
        assert row["model_calls"] == 2
        assert row["model_phases"] == {"plan": 1, "plan_retry": 1}
        assert row["model_seconds"] >= 0
    asyncio.run(run())


def test_explicit_app_list_is_rule_plan_with_no_model_calls(monkeypatch):
    async def run():
        brain = bare_brain()

        async def unexpected_chat(**kwargs):
            raise AssertionError("a complete app list must not use the model")

        brain.ollama = SimpleNamespace(chat=unexpected_chat)
        brain.capabilities = SimpleNamespace(open_resource=lambda *a, **kw: None)
        monkeypatch.setattr("ultron.agents.brain_agent.create_task", lambda *a, **kw: None)
        _, actions = await brain.process_intent("Open Calculator and Notion.", "task")
        assert [a.name for a in actions] == ["open_application:Calculator", "open_application:Notion"]
        row = brain._tier_record.as_row(0.2, "ok")
        assert row["tier"] == "rule_plan"
        assert row["route"] in {"launch", "sequence", "resource"}
        assert row["model_calls"] == 0
    asyncio.run(run())


def test_partial_app_list_is_clarify_without_model():
    async def run():
        brain = bare_brain()

        async def unexpected_chat(**kwargs):
            raise AssertionError("a clarification must not use the model")

        brain.ollama = SimpleNamespace(chat=unexpected_chat)
        _, actions = await brain.process_intent("Open calculator mysteryapp notion.", "task")
        assert actions == []
        row = brain._tier_record.as_row(0.1, "failed")
        assert row["tier"] == "clarify"
        assert row["model_calls"] == 0
    asyncio.run(run())


def test_clock_question_is_local_answer():
    async def run():
        brain = bare_brain()
        reply, actions = await brain.process_intent("What time is it?", "task")
        assert actions == [] and reply
        assert brain._tier_record.as_row(0.0, "ok")["tier"] == "local_answer"
    asyncio.run(run())


def test_brain_without_a_record_still_works():
    async def run():
        brain = bare_brain()
        del brain._tier_record
        reply, _ = await brain.process_intent("What time is it?", "task")
        assert reply
    asyncio.run(run())


def test_every_tier_label_in_the_brain_is_a_fixed_word():
    """Routes come from code, never from the request, so no user words can leak."""
    tree = ast.parse((ROOT / "src/ultron/agents/brain_agent.py").read_text(encoding="utf-8"))
    marks = [node for node in ast.walk(tree) if isinstance(node, ast.Call)
             and isinstance(node.func, ast.Attribute) and node.func.attr == "_mark_tier"]
    assert len(marks) >= 12
    for call in marks:
        tier, route = call.args
        assert isinstance(tier, ast.Constant) and tier.value in TIERS
        assert isinstance(route, ast.Constant) or ast.unparse(route) in {"plan_route", "plan_route or 'plan'"}


# ---------------------------------------------------------------- records

def test_row_holds_only_labels_and_numbers():
    record = TierRecord("abc")
    record.mark("model_plan", "planner")
    record.add_model_call("plan", 1.25)
    record.add_model_call("followup", 0.5)
    row = record.as_row(2.0, "ok")
    assert set(row) == {"task_id", "tier", "route", "model_calls", "model_phases",
                        "model_seconds", "total_seconds", "outcome"}
    assert row["model_calls"] == 2 and row["model_seconds"] == 1.75


def test_unknown_tier_is_rejected():
    with pytest.raises(ValueError):
        TierRecord("x").mark("magic", "route")


def test_unlabelled_request_with_model_calls_counts_as_model_plan():
    record = TierRecord("x")
    record.add_model_call("plan", 0.3)
    assert record.as_row(0.5, "ok")["tier"] == "model_plan"
    assert TierRecord("y").as_row(0.1, "ok")["tier"] == "unlabelled"


# ---------------------------------------------------------------- report

def sample_lines():
    rows = []
    for tier, route, total, model, phases in [
        ("rule_plan", "spotify", 0.4, 0.0, {}),
        ("rule_plan", "launch", 0.2, 0.0, {}),
        ("rule_plan", "launch", 0.3, 0.0, {}),
        ("local_answer", "local", 0.01, 0.0, {}),
        ("model_plan", "planner", 2.0, 1.5, {"plan": 1}),
        ("model_plan", "planner", 4.0, 3.5, {"plan": 1, "followup": 1}),
    ]:
        record = TierRecord("t")
        record.mark(tier, route)
        for phase, count in phases.items():
            for _ in range(count):
                record.add_model_call(phase, model / sum(phases.values()))
        rows.append("12:00:00 " + format_line(record.as_row(total, "ok")) + "\n")
    return rows


def test_parse_skips_other_and_broken_lines():
    lines = ["[BRAIN TIMING] x=1\n", LINE_PREFIX + "{not json\n", LINE_PREFIX + '{"no": "tier"}\n',
             *sample_lines()]
    assert len(parse_lines(lines)) == 6


def test_summary_counts_and_medians():
    summary = summarise(parse_lines(sample_lines()))
    assert summary["requests"] == 6
    assert summary["tiers"]["rule_plan"]["count"] == 3
    assert summary["tiers"]["rule_plan"]["median_total_seconds"] == 0.3
    assert summary["tiers"]["rule_plan"]["routes"] == {"launch": 2, "spotify": 1}
    assert summary["tiers"]["rule_plan"]["median_model_seconds"] is None
    assert summary["tiers"]["model_plan"]["median_model_seconds"] == 2.5
    assert summary["model_phases"] == {"followup": 1, "plan": 2}
    text = format_report(summary)
    assert "Requests: 6" in text and "50%" in text and "Model calls: 3" in text


def test_empty_report_explains_what_to_do():
    assert "No [BRAIN TIER] lines" in format_report(summarise([]))


def test_cli_reads_given_log_file(tmp_path, capsys):
    log = tmp_path / "brain_agent.log"
    log.write_text("".join(sample_lines()), encoding="utf-8")
    assert tier_report.main([str(log)]) == 0
    assert "Requests: 6" in capsys.readouterr().out
    assert tier_report.main([str(log), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["requests"] == 6


def test_cli_default_reads_rotated_then_current_log(tmp_path, monkeypatch):
    logs = tmp_path / "runtime" / "logs"
    logs.mkdir(parents=True)
    (logs / "brain_agent.log").write_text("", encoding="utf-8")
    (logs / "brain_agent.log.1").write_text("", encoding="utf-8")
    assert [p.name for p in tier_report.default_logs(tmp_path)] == ["brain_agent.log.1", "brain_agent.log"]


def test_cli_missing_file_and_no_logs(tmp_path, monkeypatch, capsys):
    assert tier_report.main([str(tmp_path / "nope.log")]) == 2
    monkeypatch.setattr(tier_report, "project_root", lambda: tmp_path)
    assert tier_report.main([]) == 0
    assert "No brain log found" in capsys.readouterr().out
