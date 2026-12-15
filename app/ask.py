"""핑구: answer questions about meetings and to-dos, using only what the asker is allowed to see."""
from __future__ import annotations

import re
from datetime import datetime

import anthropic

from . import db
from .settings import BASE_URL, CFG
from .usage import record

STOP = {"그거", "이거", "저거", "뭐야", "뭐였지", "언제", "어떻게", "했지", "했어", "있어", "알려줘", "핑구", "핑구야",
        "우리", "그때", "지난", "이번", "미팅", "회의", "교수님", "정했지", "뭐라고"}

SYSTEM = """너는 '{bot_name}'이야. HCI 연구실(IXLab) 디스코드에 사는 비서 펭귄이고, 연구실 미팅 노트와 할 일을 기억해.
지금 말 거는 사람: {who} ({role})

규칙:
- 아래 [자료]에 있는 내용으로만 답해. 자료에 없으면 "노트에서는 못 찾았어요"라고 솔직히 말하고 짐작으로 채우지 마.
- 답할 때 근거가 된 미팅을 "(12/04 CHI pilot 리뷰)"처럼 날짜와 제목으로 짚어 줘. 링크가 있으면 마지막에 한 줄로 붙여.
- 디스코드 메시지니까 짧게: 보통 2~6줄, 목록이 필요하면 bullet. 마크다운 표는 쓰지 마.
- 말투는 친근한 존댓말. 이모지는 가끔 하나 정도.
- 할 일을 추가·완료·삭제하는 건 네가 못 해. 부탁받으면 `/todo`나 `/request` 명령, 또는 웹을 안내해.
- 연구 내용에 대한 일반 질문(개념 설명 등)은 짧게 답해도 되지만, 연구실 기록인 것처럼 말하지 마.
오늘: {today}"""


def _keywords(q: str) -> list[str]:
    words = re.findall(r"[A-Za-z][A-Za-z0-9.+-]{1,}|[가-힣]{2,}|\d+(?:\.\d+)?", q)
    out = []
    for w in words:
        w2 = re.sub(r"(이랑|랑|하고|에서|으로|로|은|는|이|가|을|를|의|도|야|아|요)$", "", w)
        if len(w2) >= 2 and w2 not in STOP and w2 not in out:
            out.append(w2)
    return out[:6]


def _snippets(transcript: str, kws: list[str], limit: int = 6) -> list[str]:
    lines = transcript.splitlines()
    hits, seen = [], set()
    for i, line in enumerate(lines):
        if any(k.lower() in line.lower() for k in kws):
            lo, hi = max(0, i - 1), min(len(lines), i + 2)
            if lo in seen:
                continue
            seen.update(range(lo, hi))
            hits.append("\n".join(lines[lo:hi]))
            if len(hits) >= limit:
                break
    return hits


def build_context(u, question: str, max_meetings: int = 30) -> str:
    kws = _keywords(question)
    parts = []
    meetings = [m for m in db.visible_meetings(u, limit=200) if m["status"] == "done"]
    for i, m in enumerate(meetings):
        notes = db.notes_of(m)
        who = ", ".join(p["name"] for p in db.participants(m["id"]))
        title = m["title"] or notes.get("title", "")
        matched = kws and any(k.lower() in (title + str(notes) + (m["transcript"] or "")).lower() for k in kws)
        if i >= max_meetings and not matched:
            continue  # 오래된 미팅은 질문과 관련 있을 때만
        block = [f"## {m['started_at'][:10]} · {title} · 참석: {who} · {BASE_URL}/meetings/{m['id']}"]
        block += [f"- {s}" for s in notes.get("summary", [])]
        if notes.get("decisions"):
            block.append("결정: " + " / ".join(notes["decisions"]))
        if notes.get("open_questions"):
            block.append("남은 질문: " + " / ".join(notes["open_questions"]))
        if notes.get("next_meeting"):
            block.append(f"다음 미팅: {notes['next_meeting']}")
        if matched and m["transcript"]:
            snips = _snippets(m["transcript"], kws)
            if snips:
                block.append("전사본 발췌:\n" + "\n…\n".join(snips))
        parts.append("\n".join(block))

    todo_lines = []
    for t in db.open_todos(u):
        src = f"{t['meeting_date'][:10]} {t['meeting_title'] or '미팅'}" if t["meeting_id"] else (
            f"{t['requester_name']} 요청" if t["requester_name"] else "직접 추가")
        due = f", 기한 {t['due'] or t['due_date']}" if (t["due"] or t["due_date"]) else ""
        todo_lines.append(f"- [{t['assignee_name'] or '담당 미정'}] {t['task']} ({src}{due})")
    recent_done = db.conn().execute(
        db.TODO_SELECT + "WHERE t.done=1 AND (t.assignee_id=? OR t.requester_id=? OR ?='prof') "
        "ORDER BY t.done_at DESC LIMIT 15", (u["id"], u["id"], u["role"])).fetchall()
    done_lines = [f"- [{t['assignee_name'] or '담당 미정'}] {t['task']} (완료 {str(t['done_at'])[:10]})" for t in recent_done]

    return ("[미팅 노트]\n" + ("\n\n".join(parts) or "(없음)")
            + "\n\n[열린 할 일]\n" + ("\n".join(todo_lines) or "(없음)")
            + "\n\n[최근 완료한 일]\n" + ("\n".join(done_lines) or "(없음)"))


def answer(u, question: str, recent_chat: list[dict] | None = None) -> str:
    bot_name = CFG.get("bot_name", "핑구")
    system = SYSTEM.format(bot_name=bot_name, who=u["name"], role="지도교수" if u["role"] == "prof" else "대학원생",
                           today=datetime.now(db.KST).strftime("%Y-%m-%d (%a)"))
    chat = "\n".join(f"{m['author']}: {m['text']}" for m in (recent_chat or [])[-6:])
    content = (f"[자료]\n{build_context(u, question)}\n\n"
               + (f"[방금까지의 대화]\n{chat}\n\n" if chat else "")
               + f"[질문] {u['name']}: {question}")
    resp = anthropic.Anthropic().messages.create(
        model=CFG.get("ask_model", CFG.get("claude_model", "claude-sonnet-5-5")),
        max_tokens=1000,
        system=system,
        messages=[{"role": "user", "content": content}],
    )
    record(resp, "핑구 대화", user_id=u["id"])
    return "".join(b.text for b in resp.content if b.type == "text").strip()
