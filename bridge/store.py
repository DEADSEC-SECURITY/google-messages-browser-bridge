"""Private, restart-safe archive and collection cursor."""

from contextlib import contextmanager
import json
from pathlib import Path
import re
import sqlite3
import time

IDENTIFIER = re.compile(r"[A-Za-z0-9_.:-]{1,120}")
NUMBER = re.compile(r"\+[1-9][0-9]{6,14}")
ROW_KEYS = "MessageID ConversationID SenderName Body TimestampMS IsFromMe".split()
CURSOR_START = (10**14, chr(127))


def number(text):
    value = re.sub(r"[().\s-]", "", text or "")
    return value if NUMBER.fullmatch(value) else None


class Store:
    def __init__(self, state):
        self.state = Path(state)
        self.archive = self.state / "archive"
        self.archive.mkdir(parents=True, exist_ok=True, mode=0o700)
        with self.open() as db:
            db.executescript("""
                PRAGMA journal_mode=DELETE;
                CREATE TABLE IF NOT EXISTS conversations(
                    conversation_id TEXT PRIMARY KEY, is_group INTEGER NOT NULL,
                    source_platform TEXT NOT NULL, participants TEXT NOT NULL,
                    heading TEXT NOT NULL, revision TEXT NOT NULL, updated_ms INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS messages(
                    message_id TEXT NOT NULL, conversation_id TEXT NOT NULL, sender_name TEXT NOT NULL,
                    body TEXT NOT NULL, timestamp_ms INTEGER NOT NULL, is_from_me INTEGER NOT NULL,
                    source_platform TEXT NOT NULL, PRIMARY KEY(conversation_id,message_id)
                );
                CREATE INDEX IF NOT EXISTS messages_timeline ON messages(conversation_id,timestamp_ms,message_id);
                CREATE TABLE IF NOT EXISTS metadata (id INTEGER PRIMARY KEY CHECK(id=1), generation INTEGER);
                CREATE TABLE IF NOT EXISTS history_boundaries(
                    conversation_id TEXT PRIMARY KEY, checked_ms INTEGER NOT NULL
                );
            """)
            if db.execute("PRAGMA user_version").fetchone()[0] == 0:
                # Earlier releases interpreted the presence of a direction attribute as outgoing.
                db.execute("UPDATE messages SET is_from_me=-1")
                db.execute("PRAGMA user_version=1")

    @contextmanager
    def open(self):
        db = sqlite3.connect(self.archive / "messages.db", timeout=5)
        try:
            with db:
                yield db
        finally:
            db.close()

    def generation(self):
        with self.open() as db:
            row = db.execute("SELECT generation FROM metadata WHERE id=1").fetchone()
            return row[0] if row else None

    def set_ready(self, ready):
        current = self.generation()
        if (current is not None) == ready:
            return current
        stamp = time.time_ns() // 1_000_000 if ready else None
        marker = self.archive / "watch-start-ms"
        if stamp is None:
            marker.unlink(missing_ok=True)
        else:
            temporary = marker.with_suffix(".tmp")
            temporary.write_text(str(stamp), encoding="ascii")
            temporary.replace(marker)
        with self.open() as db:
            db.execute("INSERT OR REPLACE INTO metadata VALUES(1,?)", (stamp,))
        return stamp

    def revisions(self):
        with self.open() as db:
            return dict(db.execute("SELECT conversation_id,revision FROM conversations"))

    def record(self, chat, heading, recipient, group, revision, messages):
        participants = json.dumps([{"number": recipient}] if recipient and not group else [])
        updated = max((row[4] for row in messages), default=0)
        with self.open() as db:
            db.execute("""INSERT INTO conversations VALUES(?,?,'sms',?,?,?,?)
                ON CONFLICT(conversation_id) DO UPDATE SET is_group=excluded.is_group,
                    participants=excluded.participants,heading=excluded.heading,
                    revision=excluded.revision,updated_ms=max(updated_ms,excluded.updated_ms)""",
                (chat, group, participants, heading, revision, updated))
            db.executemany("""INSERT INTO messages VALUES(?,?,?,?,?,?,'sms')
                ON CONFLICT(conversation_id,message_id) DO UPDATE SET
                    is_from_me=excluded.is_from_me,sender_name=excluded.sender_name
                WHERE excluded.is_from_me IN (0,1) AND (
                    messages.is_from_me<>excluded.is_from_me OR messages.sender_name<>excluded.sender_name
                )""", (
                    (identifier, chat_id, sender, body, stamp, -1 if outgoing is None else outgoing)
                    for identifier, chat_id, sender, body, stamp, outgoing in messages
                ))

    def record_observed(self, kind, records):
        """Persist authenticated inbox updates without replacing an existing transcript."""
        if kind not in {"conversations", "messages"} or not isinstance(records, list):
            raise ValueError("Unexpected inbox update")
        with self.open() as db:
            for row in records:
                if not isinstance(row, dict):
                    continue
                chat, stamp = row.get("chat"), row.get("stamp")
                if (not isinstance(chat, str) or not IDENTIFIER.fullmatch(chat)
                        or type(stamp) is not int or not 0 < stamp < 10 ** 14):
                    continue
                if kind == "conversations":
                    self.record_observed_conversation(db, row, chat, stamp)
                else:
                    self.record_observed_message(db, row, chat, stamp)

    @staticmethod
    def record_observed_conversation(db, row, chat, stamp):
        group = row.get("group")
        title, recipient = row.get("title"), row.get("recipient")
        if type(group) is not bool or not isinstance(title, str) or not isinstance(recipient, str):
            return
        recipient = number(recipient) if not group else None
        participants = json.dumps([{"number": recipient}] if recipient else [])
        db.execute("""INSERT INTO conversations VALUES(?,?,'sms',?,?,'',?)
            ON CONFLICT(conversation_id) DO UPDATE SET
                is_group=CASE WHEN excluded.is_group OR excluded.participants <> '[]'
                    THEN excluded.is_group ELSE conversations.is_group END,
                participants=CASE WHEN excluded.is_group OR excluded.participants <> '[]'
                    THEN excluded.participants ELSE conversations.participants END,
                heading=CASE WHEN ? <> '' THEN excluded.heading ELSE conversations.heading END,
                updated_ms=max(conversations.updated_ms,excluded.updated_ms)""",
            (chat, group, participants, (title or "Google Messages")[:120], stamp, title))

    @staticmethod
    def record_observed_message(db, row, chat, stamp):
        identifier, text, sender = row.get("id"), row.get("text"), row.get("sender")
        if (not isinstance(identifier, str) or not IDENTIFIER.fullmatch(identifier)
                or not isinstance(text, str) or not text or not isinstance(sender, str)):
            return
        db.execute("""INSERT INTO conversations VALUES(?,1,'sms','[]',?,'',?)
            ON CONFLICT(conversation_id) DO UPDATE SET updated_ms=max(conversations.updated_ms,excluded.updated_ms)""",
            (chat, (sender or "Google Messages")[:120], stamp))
        db.execute("""INSERT INTO messages VALUES(?,?,?,?,?,0,'sms')
            ON CONFLICT(conversation_id,message_id) DO UPDATE SET is_from_me=0,
                sender_name=CASE WHEN ? <> '' THEN excluded.sender_name ELSE messages.sender_name END""",
            (identifier, chat, (sender or "Google Messages")[:120], text, stamp, sender))

    def history_boundaries(self):
        cutoff = time.time_ns() // 1_000_000 - 24 * 60 * 60 * 1000
        with self.open() as db:
            return {row[0] for row in db.execute(
                "SELECT conversation_id FROM history_boundaries WHERE checked_ms>=?", (cutoff,))}

    def mark_history_boundary(self, chat):
        with self.open() as db:
            db.execute("INSERT OR REPLACE INTO history_boundaries VALUES (?,?)",
                       (chat, time.time_ns() // 1_000_000))

    def history(self, chat):
        with self.open() as db:
            count, oldest, latest, unknown = db.execute(
                """SELECT count(*),min(timestamp_ms),max(timestamp_ms),count(CASE WHEN is_from_me=-1 THEN 1 END)
                   FROM messages WHERE conversation_id=?""", (chat,)).fetchone()
            checked = db.execute("SELECT checked_ms FROM history_boundaries WHERE conversation_id=?", (chat,)).fetchone()
        return {"archived_messages": count, "oldest_ms": oldest, "latest_ms": latest,
                "unknown_direction_messages": unknown, "web_boundary_checked_ms": checked[0] if checked else None}

    def conversations(self, limit, before=CURSOR_START[0], before_id=CURSOR_START[1]):
        sql = """SELECT conversation_id,heading,is_group,participants,updated_ms
                 FROM conversations WHERE (updated_ms,conversation_id)<(?,?)
                 ORDER BY updated_ms DESC,conversation_id DESC LIMIT ?"""
        with self.open() as db:
            rows = db.execute(sql, (before, before_id, limit)).fetchall()
        return [{"ConversationID": chat, "Name": heading, "DisplayName": heading,
                 "IsGroup": bool(group), "Participants": json.loads(participants),
                 "LastMessageTimestampMS": updated, "source_platform": "sms"}
                for chat, heading, group, participants, updated in rows]

    def messages(self, chat, limit, before, before_id):
        sql = """SELECT message_id,conversation_id,sender_name,body,timestamp_ms,nullif(is_from_me,-1)
                 FROM messages WHERE conversation_id=? AND (timestamp_ms,message_id)<(?,?)
                 ORDER BY timestamp_ms DESC,message_id DESC LIMIT ?"""
        with self.open() as db:
            rows = db.execute(sql, (chat, before, before_id, limit)).fetchall()
        return [dict(zip(ROW_KEYS, row, strict=True), source_platform="sms") for row in rows]

    def search(self, query, limit):
        sql = """SELECT message_id,conversation_id,sender_name,body,timestamp_ms,nullif(is_from_me,-1)
                 FROM messages WHERE instr(casefold(body),?)>0
                 ORDER BY timestamp_ms DESC,message_id DESC LIMIT ?"""
        with self.open() as db:
            db.create_function("casefold", 1, str.casefold, deterministic=True)
            rows = db.execute(sql, (query.casefold(), limit)).fetchall()
        return [dict(zip(ROW_KEYS, row, strict=True), source_platform="sms") for row in rows]
