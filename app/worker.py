"""Background worker: one meeting at a time, convert -> transcribe (local GPU) -> summarize (Claude) -> notify."""
from __future__ import annotations

import json
import logging
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path

from . import db
from .notify import notify_discord
from .settings import CFG

log = logging.getLogger("worker")


def _members_for(mid: int) -> list[dict]:
    people = {u["id"]: u for u in db.participants(mid)}
    for u in db.users():
        if u["role"] == "prof":
            people[u["id"]] = u
    members = [
        {"id": u["id"], "name": u["name"], "role": "지도교수" if u["role"] == "prof" else "대학원생",
         "aliases": [a.strip() for a in u["aliases"].split(",") if a.strip()]}
        for u in people.values()
    ]
    taken = {m["name"] for m in members}
    members += [{"id": None, "name": g, "role": "외부 참석자", "aliases": []}
                for g in db.guests_of(db.meeting(mid)) if g not in taken]
    return members


def _resolve(name: str, members: list[dict]) -> int | None:
    for m in members:
        if name == m["name"] or name in m["aliases"]:
            return m["id"]
    return None


def to_m4a(src: Path) -> tuple[Path, float]:
    """브라우저 녹음(webm/mp4 조각)을 어디서나 재생·탐색되는 m4a로 정리."""
    dst = src.with_suffix(".m4a") if src.suffix != ".m4a" else src.with_name(src.stem + "_clean.m4a")
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-i", str(src), "-vn", "-ac", "1", "-c:a", "aac", "-b:a", "64k", str(dst)],
        check=True,
    )
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", str(dst)],
        capture_output=True, text=True, check=True,
    )
    src.unlink(missing_ok=True)
    return dst, float(out.stdout.strip() or 0)


def run_summary(mid: int) -> None:
    from .summarize import summarize

    m = db.meeting(mid)
    members = _members_for(mid)
    date_str = datetime.fromisoformat(m["started_at"]).strftime("%Y-%m-%d (%a) %H:%M")
    with db.tx() as c:
        c.execute("UPDATE meetings SET status='summarizing' WHERE id=?", (mid,))
    notes = summarize(m["transcript"], CFG, members=members, meeting_date=date_str, note=m["memo"] or None)
    todos = notes.pop("todos", [])
    with db.tx() as c:
        c.execute("DELETE FROM todos WHERE meeting_id=? AND done=0", (mid,))  # 다시 요약하면 미완료 to-do는 교체
        done_tasks = {r[0] for r in c.execute("SELECT task FROM todos WHERE meeting_id=? AND done=1", (mid,))}
        guest_names = {m["name"] for m in members if m["id"] is None}
        for t in todos:
            if t["assignee"] in guest_names:  # 멤버가 아닌 참석자의 할 일: 이름을 할 일 앞에 남김
                t["task"] = f"[{t['assignee']}] {t['task']}"
            if t["task"] in done_tasks:  # 이미 완료 체크한 일은 다시 만들지 않기
                continue
            c.execute(
                "INSERT INTO todos(meeting_id, assignee_id, task, due, due_date, created_at) VALUES (?,?,?,?,?,?)",
                (mid, _resolve(t["assignee"], members), t["task"], t.get("due"), t.get("due_date"), db.now()),
            )
        title = m["title"] or notes.get("title", "")
        c.execute("UPDATE meetings SET notes=?, title=?, status='done', error=NULL WHERE id=?",
                  (json.dumps(notes, ensure_ascii=False), title, mid))


def process(mid: int) -> None:
    from .transcribe import transcribe

    m = db.meeting(mid)
    src = Path(m["audio_path"])
    with db.tx() as c:
        c.execute("UPDATE meetings SET status='transcribing' WHERE id=?", (mid,))
    audio, duration = to_m4a(src)
    with db.tx() as c:
        c.execute("UPDATE meetings SET audio_path=?, mime='audio/mp4', duration=? WHERE id=?", (str(audio), duration, mid))
    names = [p["name"] for p in _members_for(mid)]
    transcript, _ = transcribe(str(audio), CFG, names)
    if not transcript.strip():
        raise RuntimeError("녹음에서 말소리를 찾지 못했어요.")
    with db.tx() as c:
        c.execute("UPDATE meetings SET transcript=? WHERE id=?", (transcript, mid))
    run_summary(mid)


def step() -> bool:
    """Process one pending job. Returns True if something was done."""
    row = db.conn().execute(
        "SELECT id, status FROM meetings WHERE status IN ('queued','resummarize') ORDER BY id LIMIT 1"
    ).fetchone()
    if not row:
        return False
    mid, status = row["id"], row["status"]
    try:
        if status == "queued":
            process(mid)
        else:
            run_summary(mid)
        if not db.meeting(mid)["notified"]:
            notify_discord(mid)
            with db.tx() as c:
                c.execute("UPDATE meetings SET notified=1 WHERE id=?", (mid,))
    except Exception as e:  # noqa: BLE001
        log.exception("meeting %s failed", mid)
        with db.tx() as c:
            c.execute("UPDATE meetings SET status='error', error=? WHERE id=?", (f"{type(e).__name__}: {e}"[:1000], mid))
    return True


def loop() -> None:
    while True:
        try:
            if not step():
                time.sleep(3)
        except Exception:  # noqa: BLE001
            log.exception("worker loop")
            time.sleep(10)


def start() -> None:
    threading.Thread(target=loop, daemon=True, name="meeting-worker").start()
