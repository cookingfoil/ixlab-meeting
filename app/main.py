"""IXLab meeting notes web app."""
from __future__ import annotations

import json
import logging
import re
import shutil
from datetime import date, datetime
from pathlib import Path

from authlib.integrations.starlette_client import OAuth, OAuthError
from fastapi import Depends, FastAPI, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware

from . import db, worker
from .bot_api import parse_due, router as bot_router
from .notify import notify_discord
from .settings import (ADMIN_EMAILS, AUDIO_DIR, BASE_URL, CFG, DEV_LOGIN, GOOGLE_CLIENT_ID,
                       GOOGLE_CLIENT_SECRET, SESSION_SECRET)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
HERE = Path(__file__).parent

if not SESSION_SECRET:
    raise SystemExit("SESSION_SECRET 환경변수를 설정하세요 (README 참고).")

app = FastAPI(title="IXLab Meetings", docs_url=None, redoc_url=None)
app.add_middleware(SessionMiddleware, secret_key=SESSION_SECRET, same_site="lax",
                   https_only=BASE_URL.startswith("https"), max_age=60 * 60 * 24 * 30)
app.include_router(bot_router)
app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
tpl = Jinja2Templates(directory=HERE / "templates")
tpl.env.globals["lab_name"] = CFG.get("lab_name", "IXLab")
# 정적 파일이 바뀌면 브라우저가 옛 JS/CSS를 쓰지 않도록 URL에 버전을 붙임
tpl.env.globals["static_v"] = str(int(max(p.stat().st_mtime for p in (HERE / "static").iterdir())))

STATUS_KO = {"recording": "녹음 중", "queued": "대기 중", "transcribing": "받아쓰는 중", "summarizing": "정리 중",
             "resummarize": "다시 정리 중", "done": "완료", "error": "오류"}
tpl.env.globals["STATUS_KO"] = STATUS_KO
tpl.env.filters["date"] = lambda s: s[:10] if s else ""
tpl.env.filters["datetime"] = lambda s: s[:16].replace("T", " ") if s else ""
tpl.env.filters["days_left"] = lambda d: (date.fromisoformat(d) - datetime.now(db.KST).date()).days
tpl.env.filters["real_email"] = lambda e: "" if db.is_placeholder_email(e or "") else e
tpl.env.filters["mins"] = lambda d: f"{max(1, round(d / 60))}분" if d else ""

oauth = OAuth()
oauth.register(
    name="google",
    server_metadata_url="https://accounts.google.com/.well-known/openid-configuration",
    client_id=GOOGLE_CLIENT_ID,
    client_secret=GOOGLE_CLIENT_SECRET,
    client_kwargs={"scope": "openid email profile"},
)


@app.on_event("startup")
def _startup():
    db.init(ADMIN_EMAILS)
    worker.start()


# ---------- auth ----------

class NeedLogin(Exception):
    pass


@app.exception_handler(NeedLogin)
async def _need_login(request: Request, exc: NeedLogin):
    if request.url.path.startswith("/api/"):
        return JSONResponse({"error": "login required"}, status_code=401)
    return RedirectResponse("/login", status_code=303)


def current_user(request: Request):
    uid = request.session.get("uid")
    u = db.user(uid) if uid else None
    if not u or not u["active"]:
        raise NeedLogin()
    return u


def prof_only(u=Depends(current_user)):
    if u["role"] != "prof":
        raise HTTPException(403, "교수 권한이 필요해요.")
    return u


def render(request: Request, name: str, u=None, **ctx):
    return tpl.TemplateResponse(request, name, {"me": u, **ctx})


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request, error: str = ""):
    return render(request, "login.html", error=error, dev_login=DEV_LOGIN)


@app.get("/login/google")
async def login_google(request: Request):
    return await oauth.google.authorize_redirect(request, f"{BASE_URL}/auth/callback", prompt="select_account")


@app.get("/auth/callback")
async def auth_callback(request: Request):
    try:
        token = await oauth.google.authorize_access_token(request)
    except OAuthError as e:
        return RedirectResponse(f"/login?error=구글 로그인 실패: {e.error}", status_code=303)
    info = token.get("userinfo") or {}
    email = (info.get("email") or "").lower()
    if not info.get("email_verified"):
        return RedirectResponse("/login?error=이메일 인증이 안 된 구글 계정이에요.", status_code=303)
    u = db.user_by_email(email)
    if not u:
        return RedirectResponse(f"/login?error={email} 은(는) 등록되지 않은 계정이에요. 교수님께 등록을 요청하세요.", status_code=303)
    if u["name"] == email.split("@")[0] and info.get("name"):  # 첫 로그인 때 구글 이름으로 채우기
        with db.tx() as c:
            c.execute("UPDATE users SET name=? WHERE id=?", (info["name"], u["id"]))
    request.session["uid"] = u["id"]
    return RedirectResponse("/", status_code=303)


@app.get("/login/token")
def login_token(request: Request, t: str, k: str = "login"):
    """구글 없이 들어오는 링크: 디스코드 /login, 핑구, 서버 명령(15분) 또는 멤버 페이지 초대 링크(3일)."""
    from .links import read

    uid = read(t, k)
    u = db.user(uid) if uid else None
    if not u or not u["active"]:
        return RedirectResponse("/login?error=링크가 만료됐거나 잘못됐어요. 디스코드에서 /login 으로 새 링크를 받으세요.", status_code=303)
    request.session["uid"] = u["id"]
    return RedirectResponse("/", status_code=303)


@app.post("/login/dev")
def login_dev(request: Request, email: str = Form(...)):
    if not DEV_LOGIN:
        raise HTTPException(404)
    u = db.user_by_email(email)
    if not u:
        return RedirectResponse("/login?error=등록되지 않은 이메일", status_code=303)
    request.session["uid"] = u["id"]
    return RedirectResponse("/", status_code=303)


@app.get("/logout")
def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/login", status_code=303)


# ---------- pages ----------

@app.get("/", response_class=HTMLResponse)
def home(request: Request, u=Depends(current_user)):
    meetings = db.visible_meetings(u, limit=8)
    if u["role"] == "prof":
        mine = db.open_todos(u, assignee_id=u["id"])
        others = db.open_todos(u, exclude_assignee=u["id"])
        board = []
        for s in db.students():
            last = db.visible_meetings(u, student_id=s["id"], limit=1)
            board.append({"s": s, "open": sum(1 for t in others if t["assignee_id"] == s["id"]),
                          "last": last[0] if last else None})
        return render(request, "home.html", u, mine=mine, board=board, meetings=meetings, requests=[],
                      profs=[])
    mine = db.open_todos(u, assignee_id=u["id"])
    return render(request, "home.html", u, mine=mine, board=[], meetings=meetings,
                  requests=db.requests_by(u["id"]), profs=[p for p in db.users() if p["role"] == "prof"])


@app.get("/meetings", response_class=HTMLResponse)
def meetings_list(request: Request, q: str = "", student: int | None = None, u=Depends(current_user)):
    rows = db.visible_meetings(u, q=q.strip(), student_id=student if u["role"] == "prof" else None)
    parts = {m["id"]: db.participants(m["id"]) for m in rows}
    return render(request, "meetings.html", u, meetings=rows, parts=parts, q=q, student=student,
                  students=db.students() if u["role"] == "prof" else [])


@app.get("/meetings/new", response_class=HTMLResponse)
def meeting_new(request: Request, student: int | None = None, u=Depends(current_user)):
    return render(request, "record.html", u, members=db.users(), preselect=student)


@app.get("/meetings/{mid}", response_class=HTMLResponse)
def meeting_detail(request: Request, mid: int, u=Depends(current_user)):
    m = db.meeting(mid)
    if not m or not db.can_view(u, mid):
        raise HTTPException(404)
    transcript = []
    for line in (m["transcript"] or "").splitlines():
        mt = re.match(r"\[(?:(\d+):)?(\d+):(\d+)\]\s*(.*)", line)
        if mt:
            h, mi, s, text = mt.groups()
            transcript.append({"t": int(h or 0) * 3600 + int(mi) * 60 + int(s), "label": line[1:line.index("]")], "text": text})
    parts = db.participants(mid)
    return render(request, "meeting.html", u, m=m, notes=db.notes_of(m), todos=db.todos_for_meeting(mid),
                  parts=parts, guests=db.guests_of(m), transcript=transcript, assignable=_assignable(mid), members=db.users(),
                  can_edit=u["role"] == "prof", can_finalize=(u["role"] == "prof" or m["created_by"] == u["id"]))


def _assignable(mid: int):
    people = {p["id"]: p for p in db.participants(mid)}
    for p in db.users():
        if p["role"] == "prof":
            people[p["id"]] = p
    return sorted(people.values(), key=lambda p: p["name"])


@app.get("/meetings/{mid}/audio")
def meeting_audio(mid: int, u=Depends(current_user)):
    m = db.meeting(mid)
    if not m or not db.can_view(u, mid) or not m["audio_path"] or not Path(m["audio_path"]).exists():
        raise HTTPException(404)
    return FileResponse(m["audio_path"], media_type=m["mime"] or "audio/mp4")


@app.get("/todos", response_class=HTMLResponse)
def todos_page(request: Request, student: int | None = None, u=Depends(current_user)):
    todos = db.open_todos(u, student if u["role"] == "prof" else u["id"])
    # 담당자별 묶기 (담당자 없는 할 일은 맨 뒤 '담당 미정'으로)
    groups: dict[str | None, list] = {}
    for t in todos:
        groups.setdefault(t["assignee_name"], []).append(t)
    grouped = sorted(groups.items(), key=lambda kv: (kv[0] is None, kv[0] or ""))
    grouped = [(name or "담당 미정", items) for name, items in grouped]
    return render(request, "todos.html", u, todos=todos, grouped=grouped, student=student,
                  students=db.students() if u["role"] == "prof" else [], assignable=db.users())


@app.get("/members", response_class=HTMLResponse)
def members_page(request: Request, u=Depends(prof_only)):
    return render(request, "members.html", u, members=db.users(active_only=False), invite=None,
                  pending=db.pending_joins())


@app.post("/members/join/{jid}/{action}")
def decide_join(jid: int, action: str, u=Depends(prof_only)):
    if action not in ("approve", "reject"):
        raise HTTPException(404)
    db.decide_join(jid, action == "approve")
    return RedirectResponse("/members", status_code=303)


@app.get("/members/{uid}/invite", response_class=HTMLResponse)
def member_invite(request: Request, uid: int, u=Depends(prof_only)):
    from .links import make_url, valid_for

    m = db.user(uid)
    if not m:
        raise HTTPException(404)
    return render(request, "members.html", u, members=db.users(active_only=False), pending=db.pending_joins(),
                  invite={"name": m["name"], "url": make_url(uid, "invite"), "valid": valid_for("invite")})


# ---------- recording API ----------

@app.post("/api/meetings")
def api_create(request: Request, participants: str = Form(""), guests: str = Form(""), memo: str = Form(""), title: str = Form(""),
               mime: str = Form("audio/webm"), u=Depends(current_user)):
    ids = {int(x) for x in participants.split(",") if x.strip().isdigit()}
    if u["role"] != "prof":
        ids.add(u["id"])  # 학생이 녹음하면 본인은 항상 참석자
    guests = db.clean_guests(guests) if u["role"] == "prof" else ""
    if not ids and not guests:
        raise HTTPException(400, "참석자를 한 명 이상 고르거나 입력해 주세요.")
    ext = "mp4" if "mp4" in mime else "webm"
    with db.tx() as c:
        cur = c.execute(
            "INSERT INTO meetings(title, memo, created_by, started_at, status, mime, guests) VALUES (?,?,?,?, 'recording', ?, ?)",
            (title.strip(), memo.strip(), u["id"], db.now(), mime, guests),
        )
        mid = cur.lastrowid
        path = AUDIO_DIR / f"{mid}.{ext}"
        c.execute("UPDATE meetings SET audio_path=? WHERE id=?", (str(path), mid))
        c.executemany("INSERT OR IGNORE INTO meeting_participants VALUES (?,?)", [(mid, i) for i in ids])
    return {"id": mid}


def _own_recording(mid: int, u):
    m = db.meeting(mid)
    if not m or m["created_by"] != u["id"]:
        raise HTTPException(404)
    return m


@app.post("/api/meetings/{mid}/chunk")
async def api_chunk(request: Request, mid: int, seq: int, u=Depends(current_user)):
    m = _own_recording(mid, u)
    if m["status"] != "recording":
        raise HTTPException(409, "이미 녹음이 끝난 미팅이에요.")
    if seq <= m["last_seq"]:
        return {"ok": True, "dup": True}  # 재전송된 조각
    if seq != m["last_seq"] + 1:
        return JSONResponse({"error": "out of order", "expected": m["last_seq"] + 1}, status_code=409)
    data = await request.body()
    with open(m["audio_path"], "ab") as f:
        f.write(data)
    with db.tx() as c:
        c.execute("UPDATE meetings SET last_seq=? WHERE id=?", (seq, mid))
    return {"ok": True}


@app.post("/api/meetings/{mid}/finish")
def api_finish(mid: int, u=Depends(current_user)):
    m = _own_recording(mid, u)
    if m["status"] == "recording":
        with db.tx() as c:
            c.execute("UPDATE meetings SET status='queued' WHERE id=?", (mid,))
    return {"ok": True, "url": f"/meetings/{mid}"}


@app.post("/api/meetings/upload")
def api_upload(file: UploadFile, participants: str = Form(""), guests: str = Form(""), memo: str = Form(""), title: str = Form(""),
               u=Depends(current_user)):
    ids = {int(x) for x in participants.split(",") if x.strip().isdigit()}
    if u["role"] != "prof":
        ids.add(u["id"])
    guests = db.clean_guests(guests) if u["role"] == "prof" else ""
    if not ids and not guests:
        raise HTTPException(400, "참석자를 한 명 이상 고르거나 입력해 주세요.")
    ext = Path(file.filename or "audio.m4a").suffix.lower() or ".m4a"
    with db.tx() as c:
        cur = c.execute(
            "INSERT INTO meetings(title, memo, created_by, started_at, status, guests) VALUES (?,?,?,?, 'recording', ?)",
            (title.strip(), memo.strip(), u["id"], db.now(), guests),
        )
        mid = cur.lastrowid
        c.executemany("INSERT OR IGNORE INTO meeting_participants VALUES (?,?)", [(mid, i) for i in ids])
    path = AUDIO_DIR / f"{mid}_upload{ext}"
    with open(path, "wb") as f:
        shutil.copyfileobj(file.file, f)
    with db.tx() as c:
        c.execute("UPDATE meetings SET audio_path=?, status='queued' WHERE id=?", (str(path), mid))
    return {"ok": True, "url": f"/meetings/{mid}"}


@app.get("/api/meetings/{mid}/status")
def api_status(mid: int, u=Depends(current_user)):
    m = db.meeting(mid)
    if not m or not db.can_view(u, mid):
        raise HTTPException(404)
    ahead = db.conn().execute(
        "SELECT COUNT(*) FROM meetings WHERE status IN ('queued','transcribing','summarizing','resummarize') AND id<?",
        (mid,),
    ).fetchone()[0]
    return {"status": m["status"], "label": STATUS_KO.get(m["status"]), "ahead": ahead, "error": m["error"]}


# ---------- meeting actions ----------

def _back(mid: int, anchor: str = ""):
    return RedirectResponse(f"/meetings/{mid}{anchor}", status_code=303)


@app.post("/meetings/{mid}/notes")
def save_notes(mid: int, title: str = Form(""), summary: str = Form(""), decisions: str = Form(""),
               open_questions: str = Form(""), next_meeting: str = Form(""), u=Depends(prof_only)):
    m = db.meeting(mid)
    if not m:
        raise HTTPException(404)

    def lines(s: str) -> list[str]:
        return [x.strip().lstrip("-•").strip() for x in s.splitlines() if x.strip()]

    notes = db.notes_of(m)
    notes.update(summary=lines(summary), decisions=lines(decisions), open_questions=lines(open_questions),
                 next_meeting=next_meeting.strip() or None)
    with db.tx() as c:
        c.execute("UPDATE meetings SET title=?, notes=? WHERE id=?", (title.strip(), json.dumps(notes, ensure_ascii=False), mid))
    return _back(mid)


@app.post("/meetings/{mid}/resummarize")
def resummarize(mid: int, u=Depends(prof_only)):
    m = db.meeting(mid)
    if m and m["transcript"]:
        with db.tx() as c:
            c.execute("UPDATE meetings SET status='resummarize' WHERE id=?", (mid,))
    return _back(mid)


@app.post("/meetings/{mid}/retry")
def retry(mid: int, u=Depends(prof_only)):
    """받아쓰기 단계에서 오류가 난 미팅을 처음부터 다시 처리."""
    m = db.meeting(mid)
    if m and m["status"] == "error" and not m["transcript"] and m["audio_path"] and Path(m["audio_path"]).exists():
        with db.tx() as c:
            c.execute("UPDATE meetings SET status='queued' WHERE id=?", (mid,))
    return _back(mid)


@app.post("/meetings/{mid}/finalize")
def finalize(mid: int, u=Depends(current_user)):
    """브라우저가 닫혀서 녹음이 '녹음 중'에 멈춘 경우, 받은 데까지 처리."""
    m = db.meeting(mid)
    if not m or not (u["role"] == "prof" or m["created_by"] == u["id"]):
        raise HTTPException(404)
    if m["status"] == "recording" and m["audio_path"] and Path(m["audio_path"]).exists():
        with db.tx() as c:
            c.execute("UPDATE meetings SET status='queued' WHERE id=?", (mid,))
    return _back(mid)


@app.post("/meetings/{mid}/notify")
def resend(mid: int, u=Depends(prof_only)):
    notify_discord(mid)
    return _back(mid)


@app.post("/meetings/{mid}/delete")
def delete_meeting(mid: int, u=Depends(prof_only)):
    m = db.meeting(mid)
    if m:
        if m["audio_path"]:
            Path(m["audio_path"]).unlink(missing_ok=True)
        with db.tx() as c:
            c.execute("DELETE FROM meetings WHERE id=?", (mid,))
    return RedirectResponse("/meetings", status_code=303)


@app.post("/meetings/{mid}/participants")
def set_participants(mid: int, participants: list[int] = Form([]), guests: str = Form(""), u=Depends(prof_only)):
    with db.tx() as c:
        c.execute("UPDATE meetings SET guests=? WHERE id=?", (db.clean_guests(guests), mid))
        c.execute("DELETE FROM meeting_participants WHERE meeting_id=?", (mid,))
        c.executemany("INSERT INTO meeting_participants VALUES (?,?)", [(mid, i) for i in participants])
    return _back(mid)


# ---------- todos ----------

@app.post("/meetings/{mid}/todos")
def add_todo(mid: int, task: str = Form(...), assignee: int | None = Form(None), due: str = Form(""),
             u=Depends(current_user)):
    if not db.can_view(u, mid):
        raise HTTPException(404)
    with db.tx() as c:
        c.execute("INSERT INTO todos(meeting_id, assignee_id, task, due, due_date, created_at) VALUES (?,?,?,?,?,?)",
                  (mid, assignee or (None if u["role"] == "prof" else u["id"]), task.strip(), due.strip() or None,
                   parse_due(due), db.now()))
    return _back(mid, "#todos")


def _todo(tid: int, u, need_prof: bool = False):
    t = db.todo(tid)
    if not t or not db.can_view_todo(u, t) or (need_prof and u["role"] != "prof"):
        raise HTTPException(404)
    return t


def _back_todo(t, request: Request):
    ref = request.headers.get("referer", "")
    if t["meeting_id"] and f"/meetings/{t['meeting_id']}" in ref:
        return _back(t["meeting_id"], "#todos")
    return RedirectResponse(ref or "/todos", status_code=303)


@app.post("/todos")
def add_free_todo(request: Request, task: str = Form(...), assignee: int | None = Form(None), due: str = Form(""),
                  u=Depends(current_user)):
    """미팅과 상관없는 할 일. 학생이 교수를 담당자로 고르면 '요청'으로 기록."""
    target = db.user(assignee) if assignee else u
    if not target or (u["role"] != "prof" and target["id"] != u["id"] and target["role"] != "prof"):
        raise HTTPException(400)
    requester = u["id"] if (u["role"] != "prof" and target["role"] == "prof") else None
    with db.tx() as c:
        c.execute("INSERT INTO todos(meeting_id, assignee_id, requester_id, task, due, due_date, source, created_at) "
                  "VALUES (NULL,?,?,?,?,?, 'manual', ?)",
                  (target["id"], requester, task.strip(), due.strip() or None, parse_due(due), db.now()))
    return RedirectResponse(request.headers.get("referer") or "/todos", status_code=303)


@app.post("/todos/{tid}/toggle")
def toggle_todo(tid: int, u=Depends(current_user)):
    t = _todo(tid, u)
    done = 0 if t["done"] else 1
    with db.tx() as c:
        c.execute("UPDATE todos SET done=?, done_at=? WHERE id=?", (done, db.now() if done else None, tid))
    return {"done": bool(done)}


@app.post("/todos/{tid}/edit")
def edit_todo(request: Request, tid: int, task: str = Form(...), assignee: int | None = Form(None), due: str = Form(""),
              u=Depends(current_user)):
    t = _todo(tid, u, need_prof=True)
    due_date = parse_due(due) if due.strip() != (t["due"] or "") else t["due_date"]
    with db.tx() as c:
        c.execute("UPDATE todos SET task=?, assignee_id=?, due=?, due_date=? WHERE id=?",
                  (task.strip(), assignee, due.strip() or None, due_date, tid))
    return _back_todo(t, request)


@app.post("/todos/{tid}/delete")
def delete_todo(request: Request, tid: int, u=Depends(current_user)):
    t = _todo(tid, u, need_prof=True)
    with db.tx() as c:
        c.execute("DELETE FROM todos WHERE id=?", (tid,))
    return _back_todo(t, request)


# ---------- members ----------

@app.post("/members")
def save_member(id: int | None = Form(None), email: str = Form(""), name: str = Form(...), role: str = Form("student"),
                aliases: str = Form(""), discord_id: str = Form(""), discord_webhook: str = Form(""),
                active: str | None = Form(None), u=Depends(prof_only)):
    if discord_webhook and not discord_webhook.startswith("https://discord.com/api/webhooks/"):
        raise HTTPException(400, "디스코드 웹후크 URL 형식이 아니에요.")
    email = email.strip().lower()
    if not email:  # 디스코드로만 로그인하는 멤버: 이메일 없이도 등록
        if not discord_id.strip():
            raise HTTPException(400, "이메일이나 디스코드 ID 중 하나는 있어야 해요.")
        email = db.placeholder_email(discord_id.strip())
    vals = (email, name.strip(), role if role in ("prof", "student") else "student",
            aliases.strip(), discord_id.strip(), discord_webhook.strip(), 1 if active or not id else 0)
    with db.tx() as c:
        if id:
            if id == u["id"] and (vals[2] != "prof" or not vals[6]):
                raise HTTPException(400, "본인 계정의 교수 권한이나 활성 상태는 끌 수 없어요.")
            c.execute("UPDATE users SET email=?, name=?, role=?, aliases=?, discord_id=?, discord_webhook=?, active=? WHERE id=?",
                      (*vals, id))
        else:
            c.execute("INSERT INTO users(email, name, role, aliases, discord_id, discord_webhook, active) VALUES (?,?,?,?,?,?,?)", vals)
    return RedirectResponse("/members", status_code=303)
