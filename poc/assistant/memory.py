"""Multi-turn memory in SQL (SQLite here, Postgres in the target design).

Every turn is stored (after PII redaction). What goes into the prompt is a hybrid:
  * the last RECENT_TURNS turns word for word,
  * a rolling summary of everything older (compaction),
  * pinned facts that must never be summarised away (order id, country, language).
"""
import json
import sqlite3
import time

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
  session_id TEXT PRIMARY KEY, user_id TEXT NOT NULL, country TEXT NOT NULL,
  summary TEXT DEFAULT '', pinned TEXT DEFAULT '{}', state TEXT DEFAULT 'ANSWERING',
  created_at REAL);
CREATE TABLE IF NOT EXISTS turns (
  id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT NOT NULL, turn_no INTEGER,
  role TEXT, content TEXT, tokens INTEGER, citations TEXT, created_at REAL);
CREATE TABLE IF NOT EXISTS audit_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, user_id TEXT, role TEXT, tool TEXT,
  args TEXT, outcome TEXT, ms REAL, created_at REAL);
CREATE TABLE IF NOT EXISTS approvals (
  id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, user_id TEXT, action TEXT,
  payload TEXT, status TEXT DEFAULT 'PENDING_APPROVAL', created_at REAL);
"""


def est_tokens(text):
    return int(len(text.split()) * 1.3) + 1


class ConversationStore:
    def __init__(self, path=None):
        config.STATE_DIR.mkdir(exist_ok=True)
        self.db = sqlite3.connect(str(path or config.DB_FILE))
        # PoC state is disposable, so skip fsyncs (slow on WSL-mounted drives). Postgres in prod.
        self.db.execute("PRAGMA journal_mode=MEMORY")
        self.db.execute("PRAGMA synchronous=OFF")
        self.db.executescript(SCHEMA)
        try:  # older PoC databases don't have this column yet
            self.db.execute("ALTER TABLE sessions ADD COLUMN summarized_upto INTEGER DEFAULT 0")
        except sqlite3.OperationalError:
            pass

    def start(self, session_id, user_id, country):
        self.db.execute("INSERT OR IGNORE INTO sessions(session_id, user_id, country, pinned, created_at) "
                        "VALUES (?,?,?,?,?)", (session_id, user_id, country, json.dumps({"country": country}),
                                               time.time()))
        self.db.commit()

    def session(self, session_id):
        row = self.db.execute("SELECT user_id, country, summary, pinned, state, summarized_upto FROM sessions "
                              "WHERE session_id=?", (session_id,)).fetchone()
        return {"user_id": row[0], "country": row[1], "summary": row[2], "pinned": json.loads(row[3]),
                "state": row[4], "summarized_upto": row[5] or 0}

    def add_turn(self, session_id, role, content, citations=()):
        n = self.db.execute("SELECT COUNT(*) FROM turns WHERE session_id=?", (session_id,)).fetchone()[0]
        self.db.execute("INSERT INTO turns(session_id, turn_no, role, content, tokens, citations, created_at) "
                        "VALUES (?,?,?,?,?,?,?)", (session_id, n + 1, role, content, est_tokens(content),
                                                   json.dumps(list(citations)), time.time()))
        self.db.commit()

    def turns(self, session_id):
        return self.db.execute("SELECT turn_no, role, content FROM turns WHERE session_id=? ORDER BY turn_no",
                               (session_id,)).fetchall()

    def pin(self, session_id, **facts):
        s = self.session(session_id)
        s["pinned"].update({k: v for k, v in facts.items() if v})
        self.db.execute("UPDATE sessions SET pinned=? WHERE session_id=?", (json.dumps(s["pinned"]), session_id))
        self.db.commit()

    def set_state(self, session_id, state):
        self.db.execute("UPDATE sessions SET state=? WHERE session_id=?", (state, session_id))
        self.db.commit()

    def context(self, session_id, summarize=None):
        """Recent turns verbatim + compacted summary of older turns + pinned facts.

        Short chats are sent as they are. Once the older part passes COMPACT_AFTER_TOKENS (~600) it is
        summarised, and the summary is only refreshed when new turns have been folded in."""
        s, all_turns = self.session(session_id), self.turns(session_id)
        recent, older = all_turns[-config.RECENT_TURNS:], all_turns[:-config.RECENT_TURNS]
        summary = s["summary"]
        if sum(est_tokens(c) for _, _, c in older) <= config.COMPACT_AFTER_TOKENS:
            recent, summary = all_turns, ""
        elif len(older) > s["summarized_upto"]:
            older_text = "\n".join(f"{r}: {c}" for _, r, c in older)
            summary = (summarize(older_text) if summarize else None) or self._cheap_summary(older)
            self.db.execute("UPDATE sessions SET summary=?, summarized_upto=? WHERE session_id=?",
                            (summary, len(older), session_id))
            self.db.commit()
        return {"recent": [(r, c) for _, r, c in recent], "summary": summary, "pinned": s["pinned"],
                "tokens": sum(est_tokens(c) for _, _, c in recent) + est_tokens(summary)}

    @staticmethod
    def _cheap_summary(older):
        asked = [c[:80] for _, r, c in older if r == "user"]
        return "Earlier in this chat the customer asked: " + " | ".join(asked)

    def audit(self, session_id, user_id, role, tool, args, outcome, ms):
        self.db.execute("INSERT INTO audit_log(session_id, user_id, role, tool, args, outcome, ms, created_at) "
                        "VALUES (?,?,?,?,?,?,?,?)", (session_id, user_id, role, tool, json.dumps(args), outcome, ms,
                                                     time.time()))
        self.db.commit()

    def request_approval(self, session_id, user_id, action, payload):
        """HITL hook: write actions are never executed by the assistant, only queued."""
        cur = self.db.execute("INSERT INTO approvals(session_id, user_id, action, payload, created_at) "
                              "VALUES (?,?,?,?,?)", (session_id, user_id, action, json.dumps(payload), time.time()))
        self.db.commit()
        self.set_state(session_id, "PENDING_APPROVAL")
        return cur.lastrowid
