import hashlib
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from bright_protocol import Message, Session

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
  id TEXT PRIMARY KEY,
  parent_id TEXT REFERENCES sessions(id),
  origin TEXT NOT NULL,
  harness TEXT NOT NULL,
  sandbox TEXT,
  model TEXT,
  trace_id TEXT,
  status TEXT NOT NULL,
  created_at TEXT NOT NULL,
  agent_session_id TEXT,
  archived INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS sessions_parent ON sessions(parent_id);

CREATE TABLE IF NOT EXISTS tokens (
  hash TEXT PRIMARY KEY,
  session_id TEXT NOT NULL REFERENCES sessions(id)
);

CREATE TABLE IF NOT EXISTS events (
  seq INTEGER PRIMARY KEY AUTOINCREMENT,
  session_id TEXT NOT NULL REFERENCES sessions(id),
  message TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS events_session ON events(session_id, seq);

CREATE TABLE IF NOT EXISTS mailbox (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  session_id TEXT NOT NULL REFERENCES sessions(id),
  message TEXT NOT NULL,
  event_seq INTEGER REFERENCES events(seq)
);
CREATE INDEX IF NOT EXISTS mailbox_session ON mailbox(session_id, id);

CREATE TABLE IF NOT EXISTS questions (
  id TEXT PRIMARY KEY,
  asker_id TEXT NOT NULL REFERENCES sessions(id),
  target_id TEXT REFERENCES sessions(id),
  text TEXT NOT NULL,
  answer TEXT,
  created_at TEXT NOT NULL,
  answered_at TEXT,
  trace_id TEXT
);
CREATE INDEX IF NOT EXISTS questions_target ON questions(target_id) WHERE answer IS NULL;
CREATE INDEX IF NOT EXISTS questions_asker ON questions(asker_id) WHERE answer IS NULL;

CREATE TABLE IF NOT EXISTS devices (
  name TEXT PRIMARY KEY,
  hash TEXT NOT NULL UNIQUE,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS reads (
  session_id TEXT PRIMARY KEY REFERENCES sessions(id),
  seq INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS loops (
  name TEXT PRIMARY KEY,
  definition TEXT NOT NULL,
  created_at TEXT NOT NULL,
  seeded INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS loop_runs (
  loop TEXT NOT NULL,
  key TEXT NOT NULL,
  session_id TEXT NOT NULL UNIQUE REFERENCES sessions(id),
  event TEXT NOT NULL,
  concurrency TEXT,
  PRIMARY KEY (loop, key)
);

CREATE TABLE IF NOT EXISTS loop_pending (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  loop TEXT NOT NULL,
  event TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS cursors (
  name TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS photos (
  id TEXT PRIMARY KEY,
  media_type TEXT NOT NULL,
  data BLOB NOT NULL,
  created_at TEXT NOT NULL
);
"""

SESSION_COLUMNS = (
    "id, parent_id, origin, harness, sandbox, model, trace_id, status, created_at"
)


@dataclass(frozen=True)
class Question:
    id: str
    asker_id: str
    target_id: str | None
    text: str
    answer: str | None
    trace_id: str | None = None
    """The trace of the question's span, so its answer can be filed under it."""


@dataclass(frozen=True)
class Event:
    seq: int
    message: Message


def now() -> datetime:
    return datetime.now(UTC)


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _session(row: sqlite3.Row) -> Session:
    return Session.model_validate(dict(row))


class Store:
    def __init__(self, path: str | Path = ":memory:"):
        self.db = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys = ON")
        self.db.execute("PRAGMA journal_mode = WAL")
        self.db.executescript(SCHEMA)
        columns = {r["name"] for r in self.db.execute("PRAGMA table_info(sessions)")}
        if "archived" not in columns:
            self.db.execute(
                "ALTER TABLE sessions ADD COLUMN archived INTEGER NOT NULL DEFAULT 0"
            )
        columns = {r["name"] for r in self.db.execute("PRAGMA table_info(loop_runs)")}
        if "concurrency" not in columns:
            self.db.execute("ALTER TABLE loop_runs ADD COLUMN concurrency TEXT")
        columns = {r["name"] for r in self.db.execute("PRAGMA table_info(questions)")}
        if "trace_id" not in columns:
            self.db.execute("ALTER TABLE questions ADD COLUMN trace_id TEXT")

    def close(self) -> None:
        self.db.close()

    def insert_session(self, s: Session) -> None:
        self.db.execute(
            f"INSERT INTO sessions ({SESSION_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                s.id,
                s.parent_id,
                s.origin.root,
                s.harness,
                s.sandbox,
                s.model,
                s.trace_id,
                s.status.root,
                s.created_at.isoformat(),
            ),
        )

    def get_session(self, session_id: str) -> Session | None:
        row = self.db.execute(
            f"SELECT {SESSION_COLUMNS} FROM sessions WHERE id = ?", (session_id,)
        ).fetchone()
        return row and _session(row)

    def children(self, session_id: str) -> list[Session]:
        rows = self.db.execute(
            f"SELECT {SESSION_COLUMNS} FROM sessions WHERE parent_id = ? ORDER BY created_at",
            (session_id,),
        )
        return [_session(r) for r in rows]

    def descendants(self, session_id: str) -> list[Session]:
        rows = self.db.execute(
            f"""
            WITH RECURSIVE tree(id) AS (
              SELECT id FROM sessions WHERE parent_id = ?
              UNION ALL
              SELECT s.id FROM sessions s JOIN tree t ON s.parent_id = t.id
            )
            SELECT {SESSION_COLUMNS} FROM sessions WHERE id IN (SELECT id FROM tree)
            ORDER BY created_at
            """,
            (session_id,),
        )
        return [_session(r) for r in rows]

    def set_status(self, session_id: str, status: str) -> None:
        self.db.execute(
            "UPDATE sessions SET status = ? WHERE id = ?", (status, session_id)
        )

    def set_trace_id(self, session_id: str, trace_id: str) -> None:
        """Points the session at its latest turn's trace."""
        self.db.execute(
            "UPDATE sessions SET trace_id = ? WHERE id = ?", (trace_id, session_id)
        )

    def sessions(self) -> list[Session]:
        """Every session, oldest first."""
        rows = self.db.execute(
            f"SELECT {SESSION_COLUMNS} FROM sessions ORDER BY created_at"
        ).fetchall()
        return [_session(r) for r in rows]

    def sessions_with_status(self, status: str) -> list[Session]:
        rows = self.db.execute(
            f"SELECT {SESSION_COLUMNS} FROM sessions WHERE status = ? ORDER BY created_at",
            (status,),
        ).fetchall()
        return [_session(r) for r in rows]

    def agent_session_id(self, session_id: str) -> str | None:
        row = self.db.execute(
            "SELECT agent_session_id FROM sessions WHERE id = ?", (session_id,)
        ).fetchone()
        return row and row[0]

    def set_agent_session_id(self, session_id: str, agent_session_id: str) -> None:
        self.db.execute(
            "UPDATE sessions SET agent_session_id = ? WHERE id = ?",
            (agent_session_id, session_id),
        )

    def add_token(self, session_id: str, token: str) -> None:
        self.db.execute(
            "INSERT INTO tokens (hash, session_id) VALUES (?, ?)",
            (_hash(token), session_id),
        )

    def token_session(self, token: str) -> str | None:
        row = self.db.execute(
            "SELECT session_id FROM tokens WHERE hash = ?", (_hash(token),)
        ).fetchone()
        return row and row[0]

    def revoke_tokens(self, session_id: str) -> None:
        self.db.execute("DELETE FROM tokens WHERE session_id = ?", (session_id,))

    def append_event(self, message: Message) -> int:
        return self.db.execute(
            "INSERT INTO events (session_id, message) VALUES (?, ?)",
            (message.session_id, message.model_dump_json(exclude_none=True)),
        ).lastrowid

    def events(self, session_id: str, after: int = 0) -> list[Event]:
        rows = self.db.execute(
            "SELECT seq, message FROM events WHERE session_id = ? AND seq > ? ORDER BY seq",
            (session_id, after),
        )
        return [Event(r[0], Message.model_validate_json(r[1])) for r in rows]

    def enqueue(self, message: Message) -> None:
        self.db.execute(
            "INSERT INTO mailbox (session_id, message) VALUES (?, ?)",
            (message.session_id, message.model_dump_json(exclude_none=True)),
        )

    def take_mailbox(self, session_id: str) -> tuple[list[int], list[Event]]:
        """Moves pending mail into the transcript. Mail taken by a turn that never
        finished (e.g. a crash) is returned again without being appended twice."""
        ids, events = [], []
        with self.db:
            self.db.execute("BEGIN")
            rows = self.db.execute(
                "SELECT id, message, event_seq FROM mailbox WHERE session_id = ? ORDER BY id",
                (session_id,),
            ).fetchall()
            for mail_id, raw, seq in rows:
                message = Message.model_validate_json(raw)
                if seq is None:
                    seq = self.append_event(message)
                    self.db.execute(
                        "UPDATE mailbox SET event_seq = ? WHERE id = ?", (seq, mail_id)
                    )
                ids.append(mail_id)
                events.append(Event(seq, message))
        return ids, events

    def ack_mailbox(self, ids: list[int]) -> None:
        self.db.executemany("DELETE FROM mailbox WHERE id = ?", [(i,) for i in ids])

    def sessions_with_mail(self) -> list[str]:
        return [r[0] for r in self.db.execute("SELECT DISTINCT session_id FROM mailbox")]

    def insert_question(self, q: Question) -> None:
        self.db.execute(
            "INSERT INTO questions (id, asker_id, target_id, text, created_at) VALUES (?, ?, ?, ?, ?)",
            (q.id, q.asker_id, q.target_id, q.text, now().isoformat()),
        )

    def get_question(self, question_id: str) -> Question | None:
        row = self.db.execute(
            "SELECT id, asker_id, target_id, text, answer, trace_id FROM questions WHERE id = ?",
            (question_id,),
        ).fetchone()
        return row and Question(*row)

    def open_questions_for(self, target_id: str) -> list[Question]:
        rows = self.db.execute(
            "SELECT id, asker_id, target_id, text, answer, trace_id FROM questions "
            "WHERE target_id = ? AND answer IS NULL ORDER BY created_at",
            (target_id,),
        )
        return [Question(*r) for r in rows]

    def open_questions_from(self, asker_id: str) -> list[Question]:
        rows = self.db.execute(
            "SELECT id, asker_id, target_id, text, answer, trace_id FROM questions "
            "WHERE asker_id = ? AND answer IS NULL ORDER BY created_at",
            (asker_id,),
        )
        return [Question(*r) for r in rows]

    def set_question_trace_id(self, question_id: str, trace_id: str) -> None:
        self.db.execute(
            "UPDATE questions SET trace_id = ? WHERE id = ?", (trace_id, question_id)
        )

    def retarget_question(self, question_id: str, target_id: str | None) -> None:
        self.db.execute(
            "UPDATE questions SET target_id = ? WHERE id = ?", (target_id, question_id)
        )

    def answer_question(self, question_id: str, answer: str) -> None:
        self.db.execute(
            "UPDATE questions SET answer = ?, answered_at = ? WHERE id = ?",
            (answer, now().isoformat(), question_id),
        )

    def drop_question(self, question_id: str) -> None:
        self.db.execute("DELETE FROM questions WHERE id = ?", (question_id,))

    def roots(self, archived: bool = False) -> list[Session]:
        rows = self.db.execute(
            f"SELECT {SESSION_COLUMNS} FROM sessions WHERE parent_id IS NULL AND archived = ? "
            "ORDER BY created_at",
            (archived,),
        )
        return [_session(r) for r in rows]

    def archived(self, session_id: str) -> bool:
        row = self.db.execute(
            "SELECT archived FROM sessions WHERE id = ?", (session_id,)
        ).fetchone()
        return bool(row and row[0])

    def set_archived(self, session_id: str, archived: bool) -> None:
        self.db.execute(
            "UPDATE sessions SET archived = ? WHERE id = ?", (archived, session_id)
        )

    def last_seq(self, session_ids: list[str]) -> int | None:
        marks = ",".join("?" * len(session_ids))
        return self.db.execute(
            f"SELECT max(seq) FROM events WHERE session_id IN ({marks})", session_ids
        ).fetchone()[0]

    def last_message(self, session_ids: list[str], role: str) -> Message | None:
        marks = ",".join("?" * len(session_ids))
        row = self.db.execute(
            f"SELECT message FROM events WHERE session_id IN ({marks}) "
            "AND message ->> '$.role' = ? ORDER BY seq DESC LIMIT 1",
            [*session_ids, role],
        ).fetchone()
        return row and Message.model_validate_json(row[0])

    def last_seq_not_from_me(self, session_id: str) -> int | None:
        return self.db.execute(
            "SELECT max(seq) FROM events WHERE session_id = ? AND ("
            "message ->> '$.role' != 'user' OR message ->> '$.sender_id' IS NOT NULL)",
            (session_id,),
        ).fetchone()[0]

    def read_seq(self, session_id: str) -> int:
        row = self.db.execute(
            "SELECT seq FROM reads WHERE session_id = ?", (session_id,)
        ).fetchone()
        return row[0] if row else 0

    def mark_read(self, session_id: str, seq: int) -> None:
        self.db.execute(
            "INSERT INTO reads (session_id, seq) VALUES (?, ?) "
            "ON CONFLICT (session_id) DO UPDATE SET seq = max(seq, excluded.seq)",
            (session_id, seq),
        )

    def add_device(self, name: str, token: str) -> None:
        self.db.execute(
            "INSERT INTO devices (name, hash, created_at) VALUES (?, ?, ?)",
            (name, _hash(token), now().isoformat()),
        )

    def remove_device(self, name: str) -> bool:
        return self.db.execute("DELETE FROM devices WHERE name = ?", (name,)).rowcount > 0

    def devices(self) -> list[str]:
        return [r[0] for r in self.db.execute("SELECT name FROM devices ORDER BY name")]

    def loops(self) -> list[tuple[str, datetime]]:
        """Each loop's definition (JSON) and when it was first saved."""
        rows = self.db.execute("SELECT definition, created_at FROM loops ORDER BY name")
        return [(r[0], datetime.fromisoformat(r[1])) for r in rows]

    def get_loop(self, name: str) -> tuple[str, datetime] | None:
        row = self.db.execute(
            "SELECT definition, created_at FROM loops WHERE name = ?", (name,)
        ).fetchone()
        return row and (row[0], datetime.fromisoformat(row[1]))

    def put_loop(self, name: str, definition: str, seeded: bool = False) -> None:
        """Saving over a loop keeps when it was first saved."""
        self.db.execute(
            "INSERT INTO loops (name, definition, created_at, seeded) VALUES (?, ?, ?, ?) "
            "ON CONFLICT (name) DO UPDATE SET "
            "definition = excluded.definition, seeded = excluded.seeded",
            (name, definition, now().isoformat(), seeded),
        )

    def seed_loops(self, definitions: dict[str, str]) -> None:
        """Makes the seeded loops exactly these, by name."""
        with self.db:
            self.db.execute("BEGIN")
            marks = ",".join("?" * len(definitions))
            self.db.execute(
                f"DELETE FROM loops WHERE seeded AND name NOT IN ({marks})", list(definitions)
            )
            for name, definition in definitions.items():
                self.put_loop(name, definition, seeded=True)

    def seeded_loops(self) -> set[str]:
        return {r[0] for r in self.db.execute("SELECT name FROM loops WHERE seeded")}

    def delete_loop(self, name: str) -> bool:
        return self.db.execute("DELETE FROM loops WHERE name = ?", (name,)).rowcount > 0

    def has_loop_run(self, loop: str, key: str, rerun_when_archived: bool = False) -> bool:
        """Whether the loop already ran for the key. With rerun_when_archived a run whose
        session was archived no longer counts, so a later event runs it again."""
        sql = "SELECT 1 FROM loop_runs WHERE loop = ? AND key = ?"
        if rerun_when_archived:
            sql += " AND session_id NOT IN (SELECT id FROM sessions WHERE archived)"
        return self.db.execute(sql, (loop, key)).fetchone() is not None

    def loop_sessions(self, loop: str) -> list[str]:
        return [
            r[0]
            for r in self.db.execute(
                "SELECT session_id FROM loop_runs WHERE loop = ?", (loop,)
            )
        ]

    def loop_run_sessions(self, loop: str, concurrency: str) -> list[str]:
        return [
            r[0]
            for r in self.db.execute(
                "SELECT session_id FROM loop_runs WHERE loop = ? AND concurrency = ?",
                (loop, concurrency),
            )
        ]

    def insert_loop_run(
        self, loop: str, key: str, session_id: str, event: str, concurrency: str | None = None
    ) -> None:
        """Records the run, taking over the key a freed run left behind."""
        self.db.execute(
            "INSERT INTO loop_runs (loop, key, session_id, event, concurrency) "
            "VALUES (?, ?, ?, ?, ?) ON CONFLICT (loop, key) DO UPDATE SET "
            "session_id = excluded.session_id, event = excluded.event, "
            "concurrency = excluded.concurrency",
            (loop, key, session_id, event, concurrency),
        )

    def loop_runs(self, loop: str, limit: int) -> list[tuple[str, str]]:
        """(key, session id) of the loop's latest runs, newest first."""
        return self.db.execute(
            "SELECT key, session_id FROM loop_runs WHERE loop = ? ORDER BY rowid DESC LIMIT ?",
            (loop, limit),
        ).fetchall()

    def loop_of(self, session_id: str) -> tuple[str, str] | None:
        """(loop, key) of the loop run that started the session."""
        row = self.db.execute(
            "SELECT loop, key FROM loop_runs WHERE session_id = ?", (session_id,)
        ).fetchone()
        return row and (row[0], row[1])

    def loop_run_event(self, session_id: str) -> str | None:
        row = self.db.execute(
            "SELECT event FROM loop_runs WHERE session_id = ?", (session_id,)
        ).fetchone()
        return row and row[0]

    def insert_pending(self, loop: str, event: str) -> None:
        """Remembers an event a loop could not start yet, to run it once the block clears."""
        self.db.execute(
            "INSERT INTO loop_pending (loop, event) VALUES (?, ?)", (loop, event)
        )

    def pending(self) -> list[tuple[int, str, str]]:
        """(id, loop, event) of the deferred events, oldest first."""
        return self.db.execute(
            "SELECT id, loop, event FROM loop_pending ORDER BY id"
        ).fetchall()

    def delete_pending(self, pending_id: int) -> None:
        self.db.execute("DELETE FROM loop_pending WHERE id = ?", (pending_id,))

    def cursor(self, name: str) -> str | None:
        row = self.db.execute("SELECT value FROM cursors WHERE name = ?", (name,)).fetchone()
        return row and row[0]

    def set_cursor(self, name: str, value: str) -> None:
        self.db.execute(
            "INSERT INTO cursors (name, value) VALUES (?, ?) "
            "ON CONFLICT (name) DO UPDATE SET value = excluded.value",
            (name, value),
        )

    def token_device(self, token: str) -> str | None:
        row = self.db.execute(
            "SELECT name FROM devices WHERE hash = ?", (_hash(token),)
        ).fetchone()
        return row and row[0]

    def add_photo(self, photo_id: str, media_type: str, data: bytes) -> None:
        self.db.execute(
            "INSERT INTO photos (id, media_type, data, created_at) VALUES (?, ?, ?, ?)",
            (photo_id, media_type, data, now().isoformat()),
        )

    def get_photo(self, photo_id: str) -> tuple[str, bytes] | None:
        """(media type, data) of an attached photo, or None when there is none."""
        row = self.db.execute(
            "SELECT media_type, data FROM photos WHERE id = ?", (photo_id,)
        ).fetchone()
        return row and (row[0], row[1])
