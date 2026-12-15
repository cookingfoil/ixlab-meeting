"""Internal API for the Discord bot. Not exposed through Caddy; auth by shared BOT_SECRET."""
from __future__ import annotations

import asyncio
import hmac
import logging
import re
from datetime import date

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel

from . import db
from .settings import BASE_URL, BOT_SECRET

log = logging.getLogger("bot_api")
router = APIRouter(prefix="/api/bot")


def bot_auth(authorization: str = Header("")):
    if not BOT_SECRET or not hmac.compare_digest(authorization, f"Bearer {BOT_SECRET}"):
        raise HTTPException(401, "bad bot token")


def _who(discord_id: str):
    u = db.user_by_discord(discord_id)
    if not u:
        raise HTTPException(404, f"웹 멤버 페이지에 디스코드 ID가 등록되지 않은 사용자예요. (내 디스코드 ID: {discord_id})")
    return u


def todo_out(t) -> dict:
    return {
        "id": t["id"], "task": t["task"], "due": t["due"], "due_date": t["due_date"], "done": bool(t["done"]),
        "source": t["source"], "assignee": t["assignee_name"], "assignee_discord_id": t["assignee_discord_id"],
        "requester": t["requester_name"], "meeting_title": t["meeting_title"],
        "source_url": t["source_url"], "channel_id": t["discord_channel_id"], "message_id": t["discord_message_id"],
        "web_url": f"{BASE_URL}/meetings/{t['meeting_id']}#todos" if t["meeting_id"] else f"{BASE_URL}/todos",
    }


def parse_due(text: str | None, today: date | None = None) -> str | None:
    """'2026-12-20', '12/20', '12월 20일' -> ISO date. 그 외 표현은 None."""
    if not text:
        return None
    today = today or date.today()
    m = re.search(r"(\d{4})-(\d{1,2})-(\d{1,2})", text)
    if m:
        y, mo, d = map(int, m.groups())
    else:
        m = re.search(r"(\d{1,2})\s*(?:/|월)\s*(\d{1,2})", text)
        if not m:
            return None
        mo, d = map(int, m.groups())
        y = today.year + (1 if (mo, d) < (today.month, today.day) else 0)
    try:
        return date(y, mo, d).isoformat()
    except ValueError:
        return None


def _create_request(student, prof, task: str, due: str | None, due_date: str | None, *, source_url=None,
                    channel_id=None, message_id=None, original_text=None) -> int:
    with db.tx() as c:
        cur = c.execute(
            "INSERT INTO todos(meeting_id, assignee_id, requester_id, task, due, due_date, source, source_url, "
            "discord_channel_id, discord_message_id, original_text, created_at) VALUES (NULL,?,?,?,?,?, 'discord', ?,?,?,?,?)",
            (prof["id"], student["id"], task.strip(), due, due_date, source_url, channel_id, message_id, original_text, db.now()),
        )
        return cur.lastrowid


def _target_prof(mentioned: list[str]):
    for d in mentioned:
        u = db.user_by_discord(d)
        if u and u["role"] == "prof":
            return u
    return db.first_prof()


# ---------- endpoints ----------

@router.get("/members", dependencies=[Depends(bot_auth)])
def members():
    return [{"discord_id": u["discord_id"], "name": u["name"], "role": u["role"]}
            for u in db.users() if u["discord_id"]]


class DetectIn(BaseModel):
    author_discord_id: str
    text: str
    channel_id: str
    channel_name: str
    message_id: str
    message_url: str
    sent_at: str
    context: list[dict] = []
    mentioned_discord_ids: list[str] = []


@router.post("/detect", dependencies=[Depends(bot_auth)])
async def detect(body: DetectIn):
    from .detect import classify

    student = db.user_by_discord(body.author_discord_id)
    if not student or student["role"] != "student":
        return {"created": False, "reason": "not a registered student"}
    if db.conn().execute("SELECT 1 FROM todos WHERE discord_message_id=?", (body.message_id,)).fetchone():
        return {"created": False, "reason": "already processed"}
    open_reqs = [{"id": t["id"], "task": t["task"]} for t in db.requests_by(student["id"], 0) if not t["done"]]
    r = await asyncio.to_thread(
        classify, body.text, author=student["name"], channel=body.channel_name, sent_at=body.sent_at,
        context=body.context, open_requests=open_reqs,
    )
    if not r.get("is_request") or not r.get("task"):
        return {"created": False, "reason": "not a request"}
    if r.get("duplicate_of") in {o["id"] for o in open_reqs}:
        return {"created": False, "duplicate": True, "todo": todo_out(db.todo(r["duplicate_of"]))}
    prof = _target_prof(body.mentioned_discord_ids)
    tid = _create_request(student, prof, r["task"], r.get("due_text"), r.get("due_date"),
                          source_url=body.message_url, channel_id=body.channel_id, message_id=body.message_id,
                          original_text=body.text[:2000])
    log.info("request captured: %s -> %s", student["name"], r["task"])
    return {"created": True, "todo": todo_out(db.todo(tid))}


class RequestIn(BaseModel):
    discord_id: str
    task: str
    due: str | None = None
    channel_id: str | None = None
    message_url: str | None = None


@router.post("/requests", dependencies=[Depends(bot_auth)])
def explicit_request(body: RequestIn):
    """학생이 /request 명령으로 직접 올린 요청 (AI 판단 없이 바로 등록)."""
    student = _who(body.discord_id)
    prof = db.first_prof()
    tid = _create_request(student, prof, body.task, body.due, parse_due(body.due),
                          source_url=body.message_url, channel_id=body.channel_id)
    return {"created": True, "todo": todo_out(db.todo(tid))}


@router.get("/todos", dependencies=[Depends(bot_auth)])
def my_todos(discord_id: str):
    u = _who(discord_id)
    return [todo_out(t) for t in db.open_todos(u, assignee_id=u["id"])]


@router.post("/todos/{tid}/done", dependencies=[Depends(bot_auth)])
def mark_done(tid: int, discord_id: str):
    u = _who(discord_id)
    t = db.todo(tid)
    if not t or not (u["role"] == "prof" or u["id"] in (t["assignee_id"], t["requester_id"])):
        raise HTTPException(404)
    with db.tx() as c:
        c.execute("UPDATE todos SET done=1, done_at=? WHERE id=? AND done=0", (db.now(), tid))
    return todo_out(db.todo(tid))


@router.post("/todos/{tid}/dismiss", dependencies=[Depends(bot_auth)])
def dismiss(tid: int, discord_id: str):
    """교수가 '요청 아님'을 눌렀을 때: 할 일에서 지움."""
    u = _who(discord_id)
    t = db.todo(tid)
    if not t or u["role"] != "prof":
        raise HTTPException(404)
    with db.tx() as c:
        c.execute("DELETE FROM todos WHERE id=?", (tid,))
    return todo_out(t)


@router.get("/completed_requests", dependencies=[Depends(bot_auth)])
def completed_requests():
    rows = db.conn().execute(
        db.TODO_SELECT + "WHERE t.source='discord' AND t.done=1 AND t.done_announced=0"
    ).fetchall()
    return [todo_out(t) | {"requester_discord_id": (db.user(t["requester_id"]) or {"discord_id": ""})["discord_id"]}
            for t in rows]


@router.post("/todos/{tid}/announced", dependencies=[Depends(bot_auth)])
def announced(tid: int):
    with db.tx() as c:
        c.execute("UPDATE todos SET done_announced=1 WHERE id=?", (tid,))
    return {"ok": True}


@router.get("/digest", dependencies=[Depends(bot_auth)])
def digest():
    """리마인더용: 디스코드 ID가 있는 사람별 열린 할 일."""
    out = []
    for u in db.users():
        if not u["discord_id"]:
            continue
        todos = [todo_out(t) for t in db.open_todos(u, assignee_id=u["id"])]
        out.append({"discord_id": u["discord_id"], "name": u["name"], "role": u["role"], "todos": todos})
    return out


@router.get("/meetings/latest", dependencies=[Depends(bot_auth)])
def latest_meeting(discord_id: str, student: str = ""):
    u = _who(discord_id)
    sid = None
    if student and u["role"] == "prof":
        s = db.conn().execute("SELECT id FROM users WHERE name=? OR aliases LIKE ?", (student, f"%{student}%")).fetchone()
        sid = s["id"] if s else None
    rows = [m for m in db.visible_meetings(u, student_id=sid, limit=5) if m["status"] == "done"]
    if not rows:
        return {"found": False}
    m = rows[0]
    notes = db.notes_of(m)
    return {"found": True, "id": m["id"], "title": m["title"] or notes.get("title", ""), "date": m["started_at"][:10],
            "summary": notes.get("summary", []), "next_meeting": notes.get("next_meeting"),
            "participants": [p["name"] for p in db.participants(m["id"])],
            "todos": [todo_out(t) for t in db.todos_for_meeting(m["id"]) if not t["done"]],
            "url": f"{BASE_URL}/meetings/{m['id']}"}


class AskIn(BaseModel):
    discord_id: str
    question: str
    recent_chat: list[dict] = []


@router.post("/ask", dependencies=[Depends(bot_auth)])
async def ask(body: AskIn):
    """핑구에게 한 질문: 묻는 사람이 볼 수 있는 미팅·할 일 안에서만 답한다."""
    from .ask import answer

    u = _who(body.discord_id)
    text = await asyncio.to_thread(answer, u, body.question[:1500], body.recent_chat)
    return {"answer": text}


@router.get("/usage", dependencies=[Depends(bot_auth)])
def usage(discord_id: str):
    """/usage: Claude API 토큰 사용량 (교수만)."""
    from .usage import summary

    u = _who(discord_id)
    if u["role"] != "prof":
        raise HTTPException(403, "교수님만 볼 수 있어요.")
    return summary()


@router.post("/login_link", dependencies=[Depends(bot_auth)])
def login_link(discord_id: str):
    """디스코드 /login: 등록된 디스코드 계정이면 15분짜리 로그인 링크."""
    from .links import make_url, valid_for

    u = _who(discord_id)
    return {"url": make_url(u["id"]), "valid": valid_for("login"), "name": u["name"]}


# ---------- 핑구로 셀프 등록 ----------

class JoinIn(BaseModel):
    discord_id: str
    name: str
    discord_name: str = ""


@router.post("/join", dependencies=[Depends(bot_auth)])
def join(body: JoinIn):
    """학생이 핑구에게 이름을 알려주면 교수 승인 대기열에 올린다."""
    name = body.name.strip()[:30]
    if db.user_by_discord(body.discord_id):
        return {"status": "already"}
    if len(name) < 2:
        raise HTTPException(400, "이름이 너무 짧아요.")
    with db.tx() as c:
        c.execute(
            "INSERT INTO join_requests(discord_id, name, discord_name, created_at) VALUES (?,?,?,?) "
            "ON CONFLICT(discord_id) DO UPDATE SET name=excluded.name, discord_name=excluded.discord_name, "
            "status='pending', user_id=NULL, decided_at=NULL, announced=0, created_at=excluded.created_at",
            (body.discord_id, name, body.discord_name[:50], db.now()),
        )
    j = db.conn().execute("SELECT * FROM join_requests WHERE discord_id=?", (body.discord_id,)).fetchone()
    profs = [u["discord_id"] for u in db.users() if u["role"] == "prof" and u["discord_id"]]
    return {"status": "pending", "id": j["id"], "name": j["name"], "prof_discord_ids": profs}


@router.post("/join/{jid}/{action}", dependencies=[Depends(bot_auth)])
def decide(jid: int, action: str, discord_id: str):
    u = _who(discord_id)
    if u["role"] != "prof" or action not in ("approve", "reject"):
        raise HTTPException(404)
    j = db.decide_join(jid, action == "approve")
    if not j:
        raise HTTPException(404)
    return {"status": j["status"], "name": j["name"], "discord_id": j["discord_id"]}


@router.get("/join/decided", dependencies=[Depends(bot_auth)])
def decided():
    """승인·거절됐는데 아직 학생에게 안 알린 것 (웹에서 승인한 경우 포함)."""
    rows = db.conn().execute(
        "SELECT * FROM join_requests WHERE status IN ('approved','rejected') AND announced=0").fetchall()
    return [{"id": r["id"], "status": r["status"], "name": r["name"], "discord_id": r["discord_id"]} for r in rows]


@router.post("/join_announced/{jid}", dependencies=[Depends(bot_auth)])
def join_announced(jid: int):
    with db.tx() as c:
        c.execute("UPDATE join_requests SET announced=1 WHERE id=?", (jid,))
    return {"ok": True}
