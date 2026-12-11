"""Discord notification through channel webhooks (no bot needed)."""
from __future__ import annotations

import logging

import httpx

from . import db
from .settings import BASE_URL

log = logging.getLogger("notify")


def _split(text: str, limit: int = 1900) -> list[str]:
    chunks, cur = [], ""
    for line in text.split("\n"):
        if len(cur) + len(line) + 1 > limit:
            chunks.append(cur)
            cur = ""
        cur += line + "\n"
    if cur.strip():
        chunks.append(cur)
    return chunks


def build_message(mid: int) -> str:
    m = db.meeting(mid)
    notes = db.notes_of(m)
    date = m["started_at"][:10]
    out = [f"## 📝 {m['title'] or notes.get('title', '미팅')}", f"-# {date} 미팅 · 자동 정리", ""]
    out += [f"- {s}" for s in notes.get("summary", [])]
    todos = db.todos_for_meeting(mid)
    if todos:
        out += ["", "**✅ To-do**"]
        for t in todos:
            who = "(담당 미정)"
            if t["assignee_id"]:
                u = db.user(t["assignee_id"])
                who = f"<@{u['discord_id']}>" if u["discord_id"] else f"**{u['name']}**"
            due = f" _(~{t['due']})_" if t["due"] else ""
            out.append(f"- {who} {t['task']}{due}")
    if notes.get("next_meeting"):
        out += ["", f"📅 다음 미팅: {notes['next_meeting']}"]
    out += ["", f"🔗 전체 노트·전사본: {BASE_URL}/meetings/{mid}"]
    return "\n".join(out)


def notify_discord(mid: int) -> None:
    hooks = {u["discord_webhook"] for u in db.participants(mid) if u["discord_webhook"]}
    if not hooks:
        return
    text = build_message(mid)
    for hook in hooks:
        for chunk in _split(text):
            try:
                r = httpx.post(hook, json={"content": chunk, "allowed_mentions": {"parse": ["users"]}}, timeout=15)
                r.raise_for_status()
            except httpx.HTTPError:
                log.exception("discord webhook failed for meeting %s", mid)
                break
