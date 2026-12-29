"""SQLite storage. One file (data/meetings.db), no separate DB server needed."""
from __future__ import annotations

import json
import re
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime
from zoneinfo import ZoneInfo

from .settings import DATA_DIR

KST = ZoneInfo("Asia/Seoul")
DB_PATH = DATA_DIR / "meetings.db"
_local = threading.local()

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
  id INTEGER PRIMARY KEY,
  email TEXT UNIQUE NOT NULL,
  name TEXT NOT NULL,
  role TEXT NOT NULL DEFAULT 'student' CHECK (role IN ('prof','student')),
  aliases TEXT NOT NULL DEFAULT '',
  discord_id TEXT NOT NULL DEFAULT '',
  discord_webhook TEXT NOT NULL DEFAULT '',
  active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS meetings (
  id INTEGER PRIMARY KEY,
  title TEXT NOT NULL DEFAULT '',
  memo TEXT NOT NULL DEFAULT '',
  created_by INTEGER REFERENCES users(id),
  started_at TEXT NOT NULL,
  duration REAL,
  status TEXT NOT NULL,            -- recording | queued | transcribing | summarizing | resummarize | done | error
  audio_path TEXT,
  mime TEXT,
  last_seq INTEGER NOT NULL DEFAULT -1,
  transcript TEXT,
  notes TEXT,                      -- JSON: title, summary[], decisions[], open_questions[], next_meeting
  error TEXT,
  notified INTEGER NOT NULL DEFAULT 0,
  guests TEXT NOT NULL DEFAULT ''   -- 멤버가 아닌 참석자 이름, 쉼표로 구분
);
CREATE TABLE IF NOT EXISTS meeting_participants (
  meeting_id INTEGER REFERENCES meetings(id) ON DELETE CASCADE,
  user_id INTEGER REFERENCES users(id),
  PRIMARY KEY (meeting_id, user_id)
);
CREATE TABLE IF NOT EXISTS todos (
  id INTEGER PRIMARY KEY,
  meeting_id INTEGER REFERENCES meetings(id) ON DELETE CASCADE,
  assignee_id INTEGER REFERENCES users(id),
  task TEXT NOT NULL,
  due TEXT,
  done INTEGER NOT NULL DEFAULT 0,
  done_at TEXT,
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_todos_assignee ON todos(assignee_id, done);
CREATE INDEX IF NOT EXISTS idx_meetings_status ON meetings(status);
CREATE TABLE IF NOT EXISTS join_requests (      -- 핑구에게 "등록해줘"라고 한 사람 (교수 승인 대기)
  id INTEGER PRIMARY KEY,
  discord_id TEXT UNIQUE NOT NULL,
  name TEXT NOT NULL,
  discord_name TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT 'pending',       -- pending | approved | rejected
  user_id INTEGER REFERENCES users(id),
  created_at TEXT NOT NULL,
  decided_at TEXT,
  announced INTEGER NOT NULL DEFAULT 0          -- 봇이 결과를 학생에게 DM으로 알렸는지
);
CREATE TABLE IF NOT EXISTS api_usage (          -- Claude API 호출마다 한 줄 (app/usage.py, /usage)
  id INTEGER PRIMARY KEY,
  created_at TEXT NOT NULL,
  purpose TEXT NOT NULL,                        -- 미팅 요약 | 요청 감지 | 핑구 대화
  model TEXT NOT NULL,
  input_tokens INTEGER NOT NULL DEFAULT 0,
  output_tokens INTEGER NOT NULL DEFAULT 0,
  cache_read_tokens INTEGER NOT NULL DEFAULT 0,
  cache_write_tokens INTEGER NOT NULL DEFAULT 0,
  cost_usd REAL NOT NULL DEFAULT 0,             -- 기록 시점 단가로 계산한 추정치
  user_id INTEGER REFERENCES users(id)
);
CREATE INDEX IF NOT EXISTS idx_api_usage_time ON api_usage(created_at);
"""


def conn() -> sqlite3.Connection:
    c = getattr(_local, "conn", None)
    if c is None:
        c = sqlite3.connect(DB_PATH, timeout=30)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA foreign_keys = ON")
        c.execute("PRAGMA journal_mode = WAL")
        _local.conn = c
    return c


@contextmanager
def tx():
    c = conn()
    try:
        yield c
        c.commit()
    except Exception:
        c.rollback()
        raise


def init(admin_emails: list[str]) -> None:
    with tx() as c:
        c.executescript(SCHEMA)
        for email in admin_emails:
            c.execute(
                "INSERT INTO users(email, name, role) VALUES (?, ?, 'prof') "
                "ON CONFLICT(email) DO UPDATE SET role='prof', active=1",
                (email.lower(), email.split("@")[0]),
            )
        _migrate(c)
        # 서버가 처리 도중 재시작됐으면 다시 대기열로
        c.execute("UPDATE meetings SET status='queued' WHERE status IN ('transcribing','summarizing') AND transcript IS NULL")
        c.execute("UPDATE meetings SET status='resummarize' WHERE status='summarizing' AND transcript IS NOT NULL")


TODO_COLUMNS = {
    "source": "TEXT NOT NULL DEFAULT 'meeting'",   # meeting | discord | manual
    "requester_id": "INTEGER REFERENCES users(id)",  # 디스코드 요청을 한 학생
    "source_url": "TEXT",                            # 디스코드 원문 메시지 링크
    "discord_channel_id": "TEXT",
    "discord_message_id": "TEXT",
    "original_text": "TEXT",
    "due_date": "TEXT",                              # YYYY-MM-DD (알 수 있을 때만)
    "done_announced": "INTEGER NOT NULL DEFAULT 0",
}


MEETING_COLUMNS = {
    "guests": "TEXT NOT NULL DEFAULT ''",            # 멤버가 아닌 참석자 이름 (쉼표 구분)
}


def _migrate(c) -> None:
    for table, cols in (("todos", TODO_COLUMNS), ("meetings", MEETING_COLUMNS)):
        have = {r[1] for r in c.execute(f"PRAGMA table_info({table})")}
        for col, decl in cols.items():
            if col not in have:
                c.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")


def clean_guests(text: str) -> str:
    """'김교수, 이박사\n외부 연구원' → '김교수, 이박사, 외부 연구원' (중복·빈칸 제거)"""
    names: list[str] = []
    for n in re.split(r"[,\n、，]", text or ""):
        n = n.strip()
        if n and n not in names:
            names.append(n[:40])
    return ", ".join(names[:30])


def guests_of(m) -> list[str]:
    return [n.strip() for n in (m["guests"] or "").split(",") if n.strip()] if m else []


def attendee_names(mid: int) -> list[str]:
    """멤버 참석자 + 자유 입력 참석자 이름."""
    return [p["name"] for p in participants(mid)] + guests_of(meeting(mid))


def now() -> str:
    return datetime.now(KST).isoformat(timespec="seconds")


# ---------- users ----------

def user_by_email(email: str):
    return conn().execute("SELECT * FROM users WHERE email=? AND active=1", (email.lower(),)).fetchone()


def user(uid: int):
    return conn().execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()


def users(active_only: bool = True):
    q = "SELECT * FROM users" + (" WHERE active=1" if active_only else "") + " ORDER BY role='student', name"
    return conn().execute(q).fetchall()


def students():
    return conn().execute("SELECT * FROM users WHERE active=1 AND role='student' ORDER BY name").fetchall()


# ---------- meetings ----------

def meeting(mid: int):
    return conn().execute("SELECT * FROM meetings WHERE id=?", (mid,)).fetchone()


def participants(mid: int):
    return conn().execute(
        "SELECT u.* FROM users u JOIN meeting_participants p ON p.user_id=u.id WHERE p.meeting_id=? ORDER BY u.name",
        (mid,),
    ).fetchall()


def can_view(u, mid: int) -> bool:
    if u["role"] == "prof":
        return True
    return conn().execute(
        "SELECT 1 FROM meeting_participants WHERE meeting_id=? AND user_id=?", (mid, u["id"])
    ).fetchone() is not None


def visible_meetings(u, q: str = "", student_id: int | None = None, limit: int = 200):
    sql = "SELECT m.* FROM meetings m WHERE 1=1"
    args: list = []
    if u["role"] != "prof":
        sql += " AND EXISTS (SELECT 1 FROM meeting_participants p WHERE p.meeting_id=m.id AND p.user_id=?)"
        args.append(u["id"])
    if student_id:
        sql += " AND EXISTS (SELECT 1 FROM meeting_participants p WHERE p.meeting_id=m.id AND p.user_id=?)"
        args.append(student_id)
    if q:
        sql += " AND (m.title LIKE ? OR m.memo LIKE ? OR m.notes LIKE ? OR m.transcript LIKE ?)"
        args += [f"%{q}%"] * 4
    sql += " ORDER BY m.started_at DESC LIMIT ?"
    args.append(limit)
    return conn().execute(sql, args).fetchall()


def notes_of(m) -> dict:
    return json.loads(m["notes"]) if m and m["notes"] else {}


# ---------- todos ----------

TODO_SELECT = (
    "SELECT t.*, u.name AS assignee_name, u.discord_id AS assignee_discord_id, r.name AS requester_name, "
    "m.title AS meeting_title, m.started_at AS meeting_date "
    "FROM todos t LEFT JOIN meetings m ON m.id=t.meeting_id LEFT JOIN users u ON u.id=t.assignee_id "
    "LEFT JOIN users r ON r.id=t.requester_id "
)
TODO_ORDER = " ORDER BY t.due_date IS NULL, t.due_date, COALESCE(m.started_at, t.created_at) DESC"


def open_todos(u, assignee_id: int | None = None, exclude_assignee: int | None = None):
    sql = TODO_SELECT + "WHERE t.done=0"
    args: list = []
    if u["role"] != "prof":
        sql += (" AND (t.assignee_id=? OR t.requester_id=? OR EXISTS (SELECT 1 FROM meeting_participants p "
                "WHERE p.meeting_id=t.meeting_id AND p.user_id=?))")
        args += [u["id"]] * 3
    if assignee_id:
        sql += " AND t.assignee_id=?"
        args.append(assignee_id)
    if exclude_assignee:
        sql += " AND (t.assignee_id IS NULL OR t.assignee_id<>?)"
        args.append(exclude_assignee)
    return conn().execute(sql + TODO_ORDER, args).fetchall()


def todos_for_meeting(mid: int):
    return conn().execute(TODO_SELECT + "WHERE t.meeting_id=? ORDER BY t.done, t.id", (mid,)).fetchall()


def requests_by(student_id: int, include_done_days: int = 14):
    """학생이 교수님께 한 요청 (최근 완료 포함)."""
    return conn().execute(
        TODO_SELECT + "WHERE t.requester_id=? AND (t.done=0 OR t.done_at >= datetime('now', ?)) "
        "ORDER BY t.done, t.created_at DESC",
        (student_id, f"-{include_done_days} days"),
    ).fetchall()


def todo(tid: int):
    return conn().execute(TODO_SELECT + "WHERE t.id=?", (tid,)).fetchone()


def can_view_todo(u, t) -> bool:
    if u["role"] == "prof" or u["id"] in (t["assignee_id"], t["requester_id"]):
        return True
    return bool(t["meeting_id"]) and can_view(u, t["meeting_id"])


def first_prof():
    return conn().execute("SELECT * FROM users WHERE role='prof' AND active=1 ORDER BY id LIMIT 1").fetchone()


def user_by_discord(discord_id: str):
    return conn().execute("SELECT * FROM users WHERE discord_id=? AND active=1", (str(discord_id),)).fetchone()


# ---------- 디스코드 셀프 등록 ----------

def placeholder_email(discord_id: str) -> str:
    """이메일 없이 등록한 멤버용 자리표시 (구글 로그인에는 안 쓰임)."""
    return f"discord-{discord_id}@noemail.local"


def is_placeholder_email(email: str) -> bool:
    return email.endswith("@noemail.local")


def pending_joins():
    return conn().execute("SELECT * FROM join_requests WHERE status='pending' ORDER BY id").fetchall()


def decide_join(jid: int, approve: bool):
    """승인하면 멤버로 만들거나(같은 이름의 디스코드 미연결 멤버가 있으면 거기에 연결) 거절 기록. 결과 row 반환."""
    j = conn().execute("SELECT * FROM join_requests WHERE id=?", (jid,)).fetchone()
    if not j or j["status"] != "pending":
        return j
    with tx() as c:
        uid = None
        if approve:
            existing = c.execute("SELECT * FROM users WHERE discord_id=?", (j["discord_id"],)).fetchone()
            same_name = c.execute("SELECT * FROM users WHERE name=? AND discord_id='' ORDER BY id LIMIT 1",
                                  (j["name"],)).fetchone()
            if existing:
                uid = existing["id"]
                c.execute("UPDATE users SET active=1 WHERE id=?", (uid,))
            elif same_name:
                uid = same_name["id"]
                c.execute("UPDATE users SET discord_id=?, active=1 WHERE id=?", (j["discord_id"], uid))
            else:
                uid = c.execute("INSERT INTO users(email, name, role, discord_id) VALUES (?,?, 'student', ?)",
                                (placeholder_email(j["discord_id"]), j["name"], j["discord_id"])).lastrowid
        c.execute("UPDATE join_requests SET status=?, user_id=?, decided_at=? WHERE id=?",
                  ("approved" if approve else "rejected", uid, now(), jid))
    return conn().execute("SELECT * FROM join_requests WHERE id=?", (jid,)).fetchone()
