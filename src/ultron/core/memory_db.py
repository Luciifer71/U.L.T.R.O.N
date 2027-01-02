from contextlib import closing
import json
import sqlite3
from pathlib import Path
from typing import Any

# DB file stored in local project directory
from ultron.paths import project_root

DB_PATH = project_root() / "ultron_memory.db"


def get_db_connection() -> sqlite3.Connection:
    """Connect to SQLite and return dictionary-like rows."""
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_memory_db():
    """Initialize durable user, conversation, and task-memory tables."""
    with closing(get_db_connection()) as conn, conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS user_facts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                key TEXT UNIQUE NOT NULL,
                value TEXT NOT NULL,
                category TEXT DEFAULT 'general',
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS chat_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS tasks (
                task_id TEXT PRIMARY KEY,
                prompt TEXT NOT NULL,
                status TEXT NOT NULL,
                result_text TEXT,
                error_text TEXT,
                execution_json TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                completed_at TIMESTAMP
            );

            CREATE INDEX IF NOT EXISTS idx_tasks_updated_at
                ON tasks(updated_at DESC);

            CREATE TABLE IF NOT EXISTS task_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id TEXT NOT NULL,
                status TEXT NOT NULL,
                message TEXT,
                data_json TEXT,
                timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(task_id) REFERENCES tasks(task_id)
            );

            CREATE INDEX IF NOT EXISTS idx_task_events_task_id
                ON task_events(task_id, id);

            CREATE TABLE IF NOT EXISTS learning (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                last_chat_id INTEGER NOT NULL
            );
            INSERT OR IGNORE INTO learning
                SELECT 1, COALESCE(MAX(id), 0) FROM chat_logs;

            CREATE TABLE IF NOT EXISTS reminders (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                start TEXT NOT NULL,
                lead INTEGER NOT NULL,
                repeat TEXT NOT NULL
            );
            """
        )
        conn.commit()
    print("[SQLITE MEMORY]: Database initialized successfully.")


# --- Fact Management Tools ---

def save_fact(key: str, value: str, category: str = "general", said_at: str | None = None) -> str:
    """Insert or update a key-value fact in long-term memory.

    ``said_at`` is when the user said it (UTC, default now).
    """
    key = key.lower().strip()
    with closing(get_db_connection()) as conn, conn:
        conn.execute(
            """
            INSERT INTO user_facts (key, value, category, updated_at)
            VALUES (?, ?, ?, COALESCE(?, CURRENT_TIMESTAMP))
            ON CONFLICT(key) DO UPDATE SET
                value = excluded.value,
                category = excluded.category,
                updated_at = excluded.updated_at
            """,
            (key, value, category, said_at),
        )
        conn.commit()
    return f"Fact stored: '{key}' = '{value}'"


def delete_fact(key: str) -> None:
    with closing(get_db_connection()) as conn, conn:
        conn.execute("DELETE FROM user_facts WHERE key = ?", (key,))


def get_all_facts() -> list[dict]:
    """Retrieve all stored user facts, newest first."""
    with closing(get_db_connection()) as conn, conn:
        cursor = conn.execute(
            "SELECT key, value, category, date(updated_at, 'localtime') AS said"
            " FROM user_facts ORDER BY updated_at DESC, id DESC"
        )
        return [dict(row) for row in cursor.fetchall()]


def query_facts(search_term: str) -> list[dict]:
    """Search for specific facts matching a key or value keyword."""
    term = f"%{search_term.lower().strip()}%"
    with closing(get_db_connection()) as conn, conn:
        cursor = conn.execute(
            """
            SELECT key, value, category FROM user_facts
            WHERE key LIKE ? OR value LIKE ? OR category LIKE ?
            ORDER BY updated_at DESC
            """,
            (term, term, term),
        )
        return [dict(row) for row in cursor.fetchall()]


# --- Reminders with a pop-up on this PC ---

def save_reminder(row: dict) -> None:
    with closing(get_db_connection()) as conn, conn:
        conn.execute("INSERT OR REPLACE INTO reminders (id, title, start, lead, repeat)"
                     " VALUES (:id, :title, :start, :lead, :repeat)", row)


def get_reminder(reminder_id: str) -> dict | None:
    with closing(get_db_connection()) as conn, conn:
        row = conn.execute("SELECT * FROM reminders WHERE id = ?", (reminder_id,)).fetchone()
        return dict(row) if row else None


def get_reminders() -> list[dict]:
    with closing(get_db_connection()) as conn, conn:
        return [dict(row) for row in conn.execute("SELECT * FROM reminders ORDER BY start")]


def delete_reminder(reminder_id: str) -> None:
    with closing(get_db_connection()) as conn, conn:
        conn.execute("DELETE FROM reminders WHERE id = ?", (reminder_id,))


# --- Chat History Persistence ---

def log_chat(role: str, content: str):
    """Save a chat message turn to persistent history."""
    if not content:
        return
    with closing(get_db_connection()) as conn, conn:
        conn.execute(
            "INSERT INTO chat_logs (role, content) VALUES (?, ?)",
            (role, content),
        )
        conn.commit()


def get_recent_chat_history(limit: int = 10) -> list[dict]:
    """Load the last N chat turns in chronological order."""
    limit = max(1, min(int(limit), 100))
    with closing(get_db_connection()) as conn, conn:
        cursor = conn.execute(
            "SELECT role, content FROM chat_logs ORDER BY id DESC LIMIT ?",
            (limit,),
        )
        rows = cursor.fetchall()
        return [
            {"role": row["role"], "content": row["content"]}
            for row in reversed(rows)
        ]


def messages_to_learn() -> list[dict]:
    """The user's own messages that were not read for facts yet, oldest first."""
    with closing(get_db_connection()) as conn, conn:
        rows = conn.execute(
            """
            SELECT id, content AS text, timestamp AS time FROM chat_logs
            WHERE role = 'user' AND id > (SELECT last_chat_id FROM learning)
            ORDER BY id
            """
        )
        return [dict(row) for row in rows]


def mark_learned(chat_id: int) -> None:
    with closing(get_db_connection()) as conn, conn:
        conn.execute("UPDATE learning SET last_chat_id = MAX(last_chat_id, ?)", (chat_id,))


# --- Durable Task Memory ---

def _serialize_execution(execution: list[dict[str, Any]] | None) -> str | None:
    if execution is None:
        return None
    return json.dumps(execution, separators=(",", ":"), default=str)


def create_task(task_id: str, prompt: str, status: str = "received") -> None:
    """Create one durable task record and its initial lifecycle event."""
    with closing(get_db_connection()) as conn, conn:
        conn.execute(
            """
            INSERT INTO tasks (task_id, prompt, status)
            VALUES (?, ?, ?)
            ON CONFLICT(task_id) DO UPDATE SET
                prompt = excluded.prompt,
                status = excluded.status,
                updated_at = CURRENT_TIMESTAMP
            """,
            (task_id, prompt, status),
        )
        conn.execute(
            """
            INSERT INTO task_events (task_id, status, message)
            VALUES (?, ?, ?)
            """,
            (task_id, status, "Task created."),
        )
        conn.commit()


def update_task(
    task_id: str,
    status: str,
    *,
    result_text: str | None = None,
    error_text: str | None = None,
    execution: list[dict[str, Any]] | None = None,
    event_message: str | None = None,
) -> None:
    """Persist task state, result/error, execution evidence, and lifecycle event."""
    terminal = status in {"completed", "failed", "cancelled"}
    execution_json = _serialize_execution(execution)
    with closing(get_db_connection()) as conn, conn:
        conn.execute(
            """
            UPDATE tasks
            SET status = ?,
                result_text = COALESCE(?, result_text),
                error_text = COALESCE(?, error_text),
                execution_json = COALESCE(?, execution_json),
                updated_at = CURRENT_TIMESTAMP,
                completed_at = CASE
                    WHEN ? THEN COALESCE(completed_at, CURRENT_TIMESTAMP)
                    ELSE completed_at
                END
            WHERE task_id = ?
            """,
            (
                status,
                result_text,
                error_text,
                execution_json,
                terminal,
                task_id,
            ),
        )
        conn.execute(
            """
            INSERT INTO task_events (task_id, status, message, data_json)
            VALUES (?, ?, ?, ?)
            """,
            (
                task_id,
                status,
                event_message or status.replace("_", " ").capitalize() + ".",
                execution_json,
            ),
        )
        conn.commit()


def fail_unfinished_tasks() -> str | None:
    """Close tasks left open by a crash; returns the request of a recent one (10 minutes)."""
    open_tasks = "status NOT IN ('completed', 'failed', 'cancelled')"
    with closing(get_db_connection()) as conn, conn:
        row = conn.execute(f"SELECT prompt FROM tasks WHERE {open_tasks} AND updated_at > datetime('now', '-10 minutes')"
                           " ORDER BY updated_at DESC, rowid DESC LIMIT 1").fetchone()
        conn.execute("UPDATE tasks SET status = 'failed', error_text = 'Interrupted by a restart.',"
                     f" updated_at = CURRENT_TIMESTAMP, completed_at = CURRENT_TIMESTAMP WHERE {open_tasks}")
        return row["prompt"] if row else None


def get_task(task_id: str) -> dict | None:
    """Retrieve one durable task by ID."""
    with closing(get_db_connection()) as conn, conn:
        row = conn.execute(
            "SELECT * FROM tasks WHERE task_id = ?",
            (task_id,),
        ).fetchone()
        return dict(row) if row else None


def get_latest_task(exclude_task_id: str | None = None) -> dict | None:
    """Retrieve the most recently updated task."""
    with closing(get_db_connection()) as conn, conn:
        row = conn.execute(
            """
            SELECT * FROM tasks
            WHERE (? IS NULL OR task_id != ?)
            ORDER BY datetime(updated_at) DESC, rowid DESC
            LIMIT 1
            """,
            (exclude_task_id, exclude_task_id),
        ).fetchone()
        return dict(row) if row else None


def get_recent_tasks(limit: int = 20) -> list[dict]:
    """Retrieve recent durable tasks for future task-history tools."""
    limit = max(1, min(int(limit), 100))
    with closing(get_db_connection()) as conn, conn:
        rows = conn.execute(
            """
            SELECT * FROM tasks
            ORDER BY datetime(updated_at) DESC, rowid DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        return [dict(row) for row in rows]


if __name__ == "__main__":
    init_memory_db()
