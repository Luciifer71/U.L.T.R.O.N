"""The audit log is capped like the session logs, so it can never fill the disk."""
from ultron.control import audit as audit_module
from ultron.control.audit import AuditLogger
from ultron.control.models import AuditRecord


def record(i):
    return AuditRecord(task_id=f't{i}', capability='pointer.click', operation='click', target=None,
                       success=True, timestamp_ms=i, metadata={'padding': 'x' * 200})


def test_audit_log_rotates_at_the_size_cap_and_keeps_one_old_file(tmp_path, monkeypatch):
    monkeypatch.setattr(audit_module, 'MAX_BYTES', 2000)
    log = AuditLogger(tmp_path / 'control.jsonl')
    for i in range(40):
        log.record(record(i))
    current, old = tmp_path / 'control.jsonl', tmp_path / 'control.jsonl.1'
    assert current.stat().st_size <= 2000 + 400, 'the live file stays near the cap'
    assert old.exists() and old.stat().st_size <= 2000 + 400
    assert sorted(p.name for p in tmp_path.iterdir()) == ['control.jsonl', 'control.jsonl.1'], 'one old file only'
    assert '"t39"' in current.read_text(), 'the newest record is never lost'


def test_small_logs_are_left_alone(tmp_path):
    log = AuditLogger(tmp_path / 'control.jsonl')
    log.record(record(1))
    assert [p.name for p in tmp_path.iterdir()] == ['control.jsonl']
