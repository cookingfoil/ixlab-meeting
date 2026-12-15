"""IXLab Discord bot — talks only to the web app's internal API (the web is the single source of truth).

- 학생이 채널에서 교수에게 부탁하면 감지 → 교수 to-do로 등록 (메시지에 📌), 교수에게 DM
- 교수가 웹이나 디스코드에서 완료하면 원문 메시지에 "처리했어요" 답글
- /todo  내 할 일 보기·완료 체크   /request  교수님께 직접 요청   /meeting  지난 미팅 요약
- 매일 아침 교수에게 할 일 요약, 매주 월요일 학생들에게 to-do 리마인드
- "핑구야 ~" / @멘션 / DM 으로 물으면 미팅 노트·할 일을 찾아서 대답
- /login (또는 "핑구야 웹 링크") 으로 구글 없이 웹 로그인 링크 받기
- /usage (또는 "핑구야 토큰 얼마나 썼어?") 교수님만: Claude API 토큰 사용량·추정 비용
- 처음 온 학생은 "핑구야 내 이름은 홍길동이야" 또는 /join 홍길동 → 교수에게 승인 버튼 DM → 승인되면 멤버 등록
"""
from __future__ import annotations

import logging
import os
import re
from datetime import date, datetime, time
from zoneinfo import ZoneInfo

import aiohttp
import discord
from discord import app_commands
from discord.ext import tasks

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("ixlab-bot")

KST = ZoneInfo("Asia/Seoul")
WEB_API = os.getenv("WEB_API", "http://app:8000").rstrip("/")
BOT_SECRET = os.environ.get("BOT_SECRET", "")
GUILD_ID = os.getenv("GUILD_ID")
REMIND_AT = time(int(os.getenv("REMINDER_HOUR", "9")), int(os.getenv("REMINDER_MINUTE", "0")), tzinfo=KST)
STUDENT_WEEKDAY = int(os.getenv("STUDENT_REMINDER_WEEKDAY", "0"))  # 0=월요일, -1이면 끔
PROF_DAILY = os.getenv("PROF_DAILY_DIGEST", "1") == "1"
NOTIFY_PROF_NOW = os.getenv("NOTIFY_PROF_IMMEDIATELY", "1") == "1"
ANNOUNCE_DONE = os.getenv("ANNOUNCE_DONE", "1") == "1"
WATCH_CHANNELS = {c.strip() for c in os.getenv("WATCH_CHANNELS", "").split(",") if c.strip()}  # 비우면 모든 채널
PIN = "📌"
BOT_NAME = os.getenv("BOT_NAME", "핑구")
# "핑구야 ~", "핑구, ~", "핑구 ~" 로 시작하면 핑구에게 하는 말
CALL_NAME = re.compile(rf"^\s*{re.escape(BOT_NAME)}(?:야|아|이|님)?(?=[\s,!?~.]|$)[\s,!?~.]*")

# 교수에게 부탁하는 말투일 때만 AI 판단을 부른다 (비용·오탐 줄이기)
REQUEST_HINT = re.compile(
    r"교수님|부탁|검토|확인\s*(?:해|부탁|가능)|봐\s*주|봐주|써\s*주|써주|서명|사인|결재|승인|추천서|컨펌|피드백|리뷰|"
    r"(?:해|봐|써|내|잡아|알려)\s*주실|주실\s*수|가능하실|괜찮으실|여쭤|please|review|sign",
    re.I,
)

# 교수가 "핑구야 이번 달 토큰 얼마나 썼어?" 처럼 물으면 사용량을 바로 보여준다
USAGE_ASK = re.compile(r"토큰|사용량|API\s*(?:비용|요금)|클로드\s*(?:비용|요금)", re.I)

intents = discord.Intents.default()
intents.message_content = True
client = discord.Client(intents=intents)
tree = app_commands.CommandTree(client)
http: aiohttp.ClientSession | None = None
members: dict[str, dict] = {}  # discord_id -> {name, role}


# ---------- web API ----------

async def api(method: str, path: str, **kw):
    global http
    if http is None:
        http = aiohttp.ClientSession(headers={"Authorization": f"Bearer {BOT_SECRET}"},
                                     timeout=aiohttp.ClientTimeout(total=60))
    async with http.request(method, WEB_API + path, **kw) as r:
        if r.status >= 400:
            raise RuntimeError(f"{r.status} {await r.text()}")
        return await r.json()


async def refresh_members():
    global members
    try:
        members = {m["discord_id"]: m for m in await api("GET", "/api/bot/members")}
    except Exception:  # noqa: BLE001
        log.exception("member refresh failed")


def role_of(user_id: int) -> str | None:
    m = members.get(str(user_id))
    return m["role"] if m else None


# ---------- formatting ----------

def due_label(t: dict) -> str:
    if t.get("due_date"):
        d = (date.fromisoformat(t["due_date"]) - datetime.now(KST).date()).days
        tag = "⚠️ 마감 지남" if d < 0 else ("오늘 마감" if d == 0 else f"D-{d}")
        return f" · {t.get('due') or t['due_date']} ({tag})"
    return f" · ~{t['due']}" if t.get("due") else ""


def todo_line(t: dict, with_link: bool = True) -> str:
    who = f" — {t['requester']} 요청" if t.get("requester") else (f" — {t['meeting_title']}" if t.get("meeting_title") else "")
    link = f" [원문]({t['source_url']})" if with_link and t.get("source_url") else ""
    return f"• {t['task']}{who}{due_label(t)}{link}"


def usage_embed(u: dict) -> discord.Embed:
    def tok(n: int) -> str:
        return f"{n / 1_000_000:.2f}M" if n >= 1_000_000 else (f"{n / 1000:.1f}K" if n >= 1000 else str(n))

    emb = discord.Embed(title="🐧 Claude API 사용량", color=0x1F3A5F)
    for p in u["periods"]:
        lines = [f"**${p['cost']:.2f}** · {p['calls']}회 · 입력 {tok(p['input'])} / 출력 {tok(p['output'])}"]
        lines += [f"• {b['purpose']}: ${b['cost']:.2f} ({b['calls']}회)" for b in p["by_purpose"]]
        emb.add_field(name=p["label"], value="\n".join(lines) if p["calls"] else "사용 없음", inline=False)
    emb.set_footer(text=f"{u['since'] or '오늘'}부터 기록 · 단가로 계산한 추정치예요. 정확한 청구액은 console.anthropic.com")
    return emb


def short(s: str, n: int = 95) -> str:
    return s if len(s) <= n else s[: n - 1] + "…"


def done_select(todos: list[dict], placeholder: str = "끝낸 일을 골라 완료 처리") -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    opts = [discord.SelectOption(label=short(t["task"]), value=str(t["id"]),
                                 description=short((t.get("requester") and f"{t['requester']} 요청") or t.get("meeting_title") or "", 95) or None)
            for t in todos[:25]]
    view.add_item(discord.ui.Select(custom_id="ixl:sel", placeholder=placeholder, min_values=1,
                                    max_values=len(opts), options=opts))
    return view


def request_buttons(tid: int) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    view.add_item(discord.ui.Button(label="완료", emoji="✅", style=discord.ButtonStyle.success, custom_id=f"ixl:done:{tid}"))
    view.add_item(discord.ui.Button(label="요청 아님", emoji="🗑", style=discord.ButtonStyle.secondary, custom_id=f"ixl:dismiss:{tid}"))
    return view


async def dm(discord_id: str | int, **kw):
    try:
        user = client.get_user(int(discord_id)) or await client.fetch_user(int(discord_id))
        return await user.send(**kw)
    except discord.HTTPException:
        log.warning("DM failed to %s (DM이 막혀 있을 수 있음)", discord_id)


async def notify_prof_new_request(t: dict):
    if not NOTIFY_PROF_NOW or not t.get("assignee_discord_id"):
        return
    emb = discord.Embed(title="📥 새 요청", description=f"**{t['task']}**{due_label(t)}", color=0xE8913A)
    emb.set_footer(text=f"{t.get('requester') or ''} · 웹 할 일 목록에도 올라갔어요")
    if t.get("source_url"):
        emb.add_field(name="원문", value=f"[메시지 보기]({t['source_url']})")
    await dm(t["assignee_discord_id"], embed=emb, view=request_buttons(t["id"]))


# ---------- 핑구와 대화 ----------

LOGIN_ASK = re.compile(r"로그인|웹|홈페이지|사이트|링크|접속|login", re.I)


async def login_link_text(discord_id: int) -> str:
    r = await api("POST", "/api/bot/login_link", params={"discord_id": str(discord_id)})
    return (f"🔑 {r['name']}님 전용 로그인 링크예요 ({r['valid']} 동안 사용 가능, 다른 사람에게 보내지 마세요)\n{r['url']}")


# "내 이름은 홍길동이야", "제 이름은 홍길동입니다", "저는 홍길동이에요"
NAME_INTRO = re.compile(
    r"(?:(?:내|제)\s*이름은|저는|나는)\s*([가-힣]{2,5}?|[A-Za-z]{2,15}(?: [A-Za-z]{2,15})?)\s*"
    r"(?:이라고\s*해요?|라고\s*해요?|입니다|이에요|예요|에요|이야|야|이요|요)?\s*[.!~]*$")


def parse_name(text: str) -> str | None:
    m = NAME_INTRO.search(text.strip())
    if not m:
        return None
    name = m.group(1).strip()
    return name if 2 <= len(name) <= 20 else None


async def request_join(user: discord.abc.User, name: str) -> str:
    """교수 승인 대기열에 올리고 교수에게 승인 버튼 DM. 학생에게 보낼 답을 돌려준다."""
    r = await api("POST", "/api/bot/join", json={"discord_id": str(user.id), "name": name,
                                                 "discord_name": getattr(user, "display_name", "") or user.name})
    if r["status"] == "already":
        await refresh_members()
        return "이미 등록돼 있어요 🐧 `핑구야` 하고 불러 보세요."
    view = discord.ui.View(timeout=None)
    view.add_item(discord.ui.Button(label="승인", emoji="✅", style=discord.ButtonStyle.success, custom_id=f"ixl:jok:{r['id']}"))
    view.add_item(discord.ui.Button(label="거절", style=discord.ButtonStyle.secondary, custom_id=f"ixl:jno:{r['id']}"))
    emb = discord.Embed(title="🐧 멤버 등록 요청", color=0x1F3A5F,
                        description=f"**{r['name']}** (디스코드: {getattr(user, 'display_name', user.name)})\n"
                                    "승인하면 학생으로 등록돼요. 웹 멤버 페이지에서도 승인할 수 있어요.")
    for pid in r.get("prof_discord_ids", []):
        await dm(pid, embed=emb, view=view)
    return (f"{r['name']}님, 교수님께 등록 요청을 보냈어요 🐧 승인되면 DM으로 알려드릴게요.\n"
            "이름이 틀렸으면 다시 `핑구야 내 이름은 ○○○이야`라고 해 주세요.")


def addressed_to_me(message: discord.Message) -> bool:
    if message.guild is None:  # DM
        return True
    if client.user and client.user in message.mentions:
        return True
    return bool(CALL_NAME.match(message.content))


def strip_call(message: discord.Message) -> str:
    text = message.content
    if client.user:
        text = re.sub(rf"<@!?{client.user.id}>", "", text)
    return CALL_NAME.sub("", text, count=1).strip()


async def handle_ask(message: discord.Message):
    question = strip_call(message)
    if str(message.author.id) not in members:
        name = parse_name(question)
        if name:
            try:
                text = await request_join(message.author, name)
            except Exception:  # noqa: BLE001
                log.exception("join failed")
                text = "앗, 등록 요청을 못 보냈어요. 잠시 뒤에 다시 해 주세요 🐧"
        else:
            text = ("처음 뵙네요! 🐧 이름을 알려주시면 교수님께 멤버 등록을 요청할게요.\n"
                    "`핑구야 내 이름은 홍길동이야` 또는 `/join 홍길동`")
        await message.reply(text, mention_author=False)
        return
    if not question:
        await message.reply(f"네, {members[str(message.author.id)]['name']}님! 미팅 내용이나 할 일에 대해 물어보세요 🐧\n"
                            "예: `핑구야 지난주 미팅에서 뭐 정했지?`, `핑구야 이번 주 내 마감 뭐 있어?`", mention_author=False)
        return
    if LOGIN_ASK.search(question) and len(question) <= 30:  # "핑구야 웹 링크 줘"
        try:
            text = await login_link_text(message.author.id)
            if message.guild is None:
                await message.reply(text, mention_author=False, suppress_embeds=True)
            else:
                await dm(message.author.id, content=text, suppress_embeds=True)
                await message.reply("로그인 링크는 DM으로 보냈어요 🐧", mention_author=False)
        except Exception:  # noqa: BLE001
            log.exception("login link failed")
            await message.reply("앗, 링크를 못 만들었어요. 잠시 뒤에 다시 해 주세요 🐧", mention_author=False)
        return
    if USAGE_ASK.search(question) and role_of(message.author.id) == "prof":
        try:
            u = await api("GET", "/api/bot/usage", params={"discord_id": str(message.author.id)})
            if message.guild is None:
                await message.reply(embed=usage_embed(u), mention_author=False)
            else:  # 채널에서 물으면 학생들도 보니까 DM으로
                await dm(message.author.id, embed=usage_embed(u))
                await message.reply("사용량은 DM으로 보냈어요 🐧", mention_author=False)
        except Exception:  # noqa: BLE001
            log.exception("usage failed")
            await message.reply("앗, 사용량을 못 불러왔어요. 잠시 뒤에 다시 해 주세요 🐧", mention_author=False)
        return
    recent = []
    async for m in message.channel.history(limit=6, before=message):
        name = BOT_NAME if m.author == client.user else members.get(str(m.author.id), {}).get("name", m.author.display_name)
        recent.append({"author": name, "text": m.clean_content[:600]})
    recent.reverse()
    try:
        async with message.channel.typing():
            r = await api("POST", "/api/bot/ask", json={"discord_id": str(message.author.id), "question": question,
                                                        "recent_chat": recent})
        text = r["answer"] or "음… 대답을 못 만들었어요. 다시 물어봐 주세요."
    except Exception:  # noqa: BLE001
        log.exception("ask failed")
        text = "앗, 지금은 노트를 못 열어봤어요 🐧 잠시 뒤에 다시 물어봐 주세요."
    chunks = [text[i:i + 1900] for i in range(0, len(text), 1900)]
    for i, chunk in enumerate(chunks):
        send = message.reply if i == 0 else message.channel.send
        kw = {"mention_author": False} if i == 0 else {}
        await send(chunk, allowed_mentions=discord.AllowedMentions.none(), suppress_embeds=True, **kw)


# ---------- request detection ----------

@client.event
async def on_message(message: discord.Message):
    if message.author.bot:
        return
    if addressed_to_me(message):
        await handle_ask(message)
        return
    if not message.guild or len(message.content.strip()) < 6:
        return
    if WATCH_CHANNELS and str(message.channel.id) not in WATCH_CHANNELS:
        return
    if role_of(message.author.id) != "student":
        return
    mentioned = [str(u.id) for u in message.mentions]
    mentions_prof = any(role_of(int(u)) == "prof" for u in mentioned)
    replying_prof = False
    if message.reference and isinstance(message.reference.resolved, discord.Message):
        replying_prof = role_of(message.reference.resolved.author.id) == "prof"
    if not (mentions_prof or REQUEST_HINT.search(message.content)):
        return

    context = []
    async for m in message.channel.history(limit=8, before=message):
        name = members.get(str(m.author.id), {}).get("name", m.author.display_name)
        context.append({"author": name, "text": m.clean_content[:500]})
    context.reverse()
    text = message.clean_content
    if replying_prof:
        text = f"(교수님 메시지에 대한 답장) {text}"
    try:
        r = await api("POST", "/api/bot/detect", json={
            "author_discord_id": str(message.author.id), "text": text[:2000],
            "channel_id": str(message.channel.id), "channel_name": getattr(message.channel, "name", ""),
            "message_id": str(message.id), "message_url": message.jump_url,
            "sent_at": message.created_at.astimezone(KST).strftime("%Y-%m-%d (%a) %H:%M"),
            "context": context, "mentioned_discord_ids": mentioned,
        })
    except Exception:  # noqa: BLE001
        log.exception("detect failed")
        return
    if r.get("created") or r.get("duplicate"):
        try:
            await message.add_reaction(PIN)
        except discord.HTTPException:
            pass
    if r.get("created"):
        await notify_prof_new_request(r["todo"])


# ---------- buttons / selects ----------

@client.event
async def on_interaction(inter: discord.Interaction):
    if inter.type != discord.InteractionType.component:
        return
    cid = (inter.data or {}).get("custom_id", "")
    if not cid.startswith("ixl:"):
        return
    uid = str(inter.user.id)
    try:
        if cid == "ixl:sel":
            ids = inter.data.get("values", [])
            for tid in ids:
                await api("POST", f"/api/bot/todos/{tid}/done", params={"discord_id": uid})
            await inter.response.send_message(f"✅ {len(ids)}개 완료 처리했어요. 웹에도 반영됐어요.", ephemeral=True)
            return
        _, action, tid = cid.split(":")
        if action in ("jok", "jno"):
            r = await api("POST", f"/api/bot/join/{tid}/{'approve' if action == 'jok' else 'reject'}",
                          params={"discord_id": uid})
            label = {"approved": "✅ 등록 승인", "rejected": "거절함"}.get(r["status"], r["status"])
            await inter.response.edit_message(content=f"{label}: {r['name']}", embed=None, view=None)
            await refresh_members()
            return
        if action == "done":
            t = await api("POST", f"/api/bot/todos/{tid}/done", params={"discord_id": uid})
            await inter.response.edit_message(content=f"✅ 완료: {t['task']}", embed=None, view=None)
        elif action == "dismiss":
            t = await api("POST", f"/api/bot/todos/{tid}/dismiss", params={"discord_id": uid})
            await inter.response.edit_message(content=f"🗑 요청 아님으로 지웠어요: {t['task']}", embed=None, view=None)
            await unpin(t)
    except Exception as e:  # noqa: BLE001
        log.exception("interaction failed")
        msg = "처리하지 못했어요. 이미 지워졌거나 권한이 없는 항목이에요." if "404" in str(e) else f"오류: {e}"
        if not inter.response.is_done():
            await inter.response.send_message(msg, ephemeral=True)


async def unpin(t: dict):
    if not (t.get("channel_id") and t.get("message_id")):
        return
    try:
        ch = client.get_channel(int(t["channel_id"])) or await client.fetch_channel(int(t["channel_id"]))
        msg = await ch.fetch_message(int(t["message_id"]))
        await msg.remove_reaction(PIN, client.user)
    except discord.HTTPException:
        pass


# ---------- slash commands ----------


def not_registered_msg(user_id: int) -> str:
    return ("아직 멤버로 등록되지 않았어요 🐧 `/join 내이름` 으로 등록을 요청하면 교수님이 승인해 주세요.\n"
            f"내 디스코드 ID: `{user_id}`")


@tree.command(name="join", description="연구실 멤버 등록 요청 (교수님 승인 후 사용 가능)")
@app_commands.describe(name="실명 (예: 홍길동)")
async def cmd_join(inter: discord.Interaction, name: str):
    name = name.strip()
    if not 2 <= len(name) <= 20:
        await inter.response.send_message("이름은 2~20자로 적어 주세요.", ephemeral=True)
        return
    try:
        text = await request_join(inter.user, name)
    except Exception:  # noqa: BLE001
        log.exception("join failed")
        text = "앗, 등록 요청을 못 보냈어요. 잠시 뒤에 다시 해 주세요 🐧"
    await inter.response.send_message(text, ephemeral=True)


@tree.command(name="login", description="웹 로그인 링크 받기 (나만 보여요)")
async def cmd_login(inter: discord.Interaction):
    try:
        text = await login_link_text(inter.user.id)
    except RuntimeError:
        await inter.response.send_message(not_registered_msg(inter.user.id), ephemeral=True)
        return
    await inter.response.send_message(text, ephemeral=True, suppress_embeds=True)


@tree.command(name="todo", description="내 할 일 보기 (골라서 바로 완료 처리)")
async def cmd_todo(inter: discord.Interaction):
    try:
        todos = await api("GET", "/api/bot/todos", params={"discord_id": str(inter.user.id)})
    except RuntimeError:
        await inter.response.send_message(not_registered_msg(inter.user.id), ephemeral=True)
        return
    if not todos:
        await inter.response.send_message("남은 할 일이 없어요 🎉", ephemeral=True)
        return
    emb = discord.Embed(title=f"내 할 일 {len(todos)}개", description="\n".join(todo_line(t) for t in todos[:25])[:4000], color=0x1F3A5F)
    await inter.response.send_message(embed=emb, view=done_select(todos), ephemeral=True)


@tree.command(name="request", description="교수님께 할 일을 직접 요청해요 (웹 to-do에 등록)")
@app_commands.describe(task="부탁할 일 (예: CHI 초안 3장 피드백)", due="기한 (예: 12/20, 금요일까지)")
async def cmd_request(inter: discord.Interaction, task: str, due: str | None = None):
    try:
        r = await api("POST", "/api/bot/requests", json={"discord_id": str(inter.user.id), "task": task, "due": due,
                                                         "channel_id": str(inter.channel_id)})
    except RuntimeError:
        await inter.response.send_message(not_registered_msg(inter.user.id), ephemeral=True)
        return
    await inter.response.send_message(f"{PIN} 교수님 할 일에 올렸어요: **{task}**{due_label(r['todo'])}")
    await notify_prof_new_request(r["todo"])


@tree.command(name="meeting", description="가장 최근 미팅 요약 보기")
@app_commands.describe(student="(교수용) 학생 이름")
async def cmd_meeting(inter: discord.Interaction, student: str | None = None):
    try:
        m = await api("GET", "/api/bot/meetings/latest", params={"discord_id": str(inter.user.id), "student": student or ""})
    except RuntimeError:
        await inter.response.send_message(not_registered_msg(inter.user.id), ephemeral=True)
        return
    if not m.get("found"):
        await inter.response.send_message("정리된 미팅이 아직 없어요.", ephemeral=True)
        return
    desc = "\n".join(f"• {s}" for s in m["summary"])
    if m["todos"]:
        desc += "\n\n**남은 To-do**\n" + "\n".join(f"• {t['assignee'] or '담당 미정'}: {t['task']}{due_label(t)}" for t in m["todos"])
    if m.get("next_meeting"):
        desc += f"\n\n📅 다음 미팅: {m['next_meeting']}"
    emb = discord.Embed(title=f"📝 {m['title']}", url=m["url"], description=desc[:4000], color=0x1F3A5F)
    emb.set_footer(text=f"{m['date']} · {', '.join(m['participants'])}")
    await inter.response.send_message(embed=emb, ephemeral=True)


@tree.command(name="usage", description="(교수용) Claude API 토큰 사용량·추정 비용")
async def cmd_usage(inter: discord.Interaction):
    try:
        u = await api("GET", "/api/bot/usage", params={"discord_id": str(inter.user.id)})
    except RuntimeError as e:
        msg = "교수님만 볼 수 있어요 🐧" if str(e).startswith("403") else not_registered_msg(inter.user.id)
        await inter.response.send_message(msg, ephemeral=True)
        return
    await inter.response.send_message(embed=usage_embed(u), ephemeral=True)


# ---------- background loops ----------

@tasks.loop(minutes=5)
async def members_loop():
    await refresh_members()


@tasks.loop(seconds=60)
async def completed_loop():
    """교수가 요청을 처리하면 (웹이든 디스코드든) 원래 메시지에 답글. 멤버 등록 결과도 학생에게 DM."""
    try:
        for j in await api("GET", "/api/bot/join/decided"):
            if j["status"] == "approved":
                await dm(j["discord_id"], content=f"🎉 {j['name']}님, 연구실 멤버로 등록됐어요! 🐧\n"
                                                  "`핑구야`로 미팅 내용이나 할 일을 물어보고, `/login`으로 웹에 들어올 수 있어요.")
            else:
                await dm(j["discord_id"], content="멤버 등록 요청이 승인되지 않았어요. 궁금한 건 교수님께 직접 여쭤봐 주세요.")
            await api("POST", f"/api/bot/join_announced/{j['id']}")
        await refresh_members()
    except Exception:  # noqa: BLE001
        log.exception("join announce failed")
    try:
        items = await api("GET", "/api/bot/completed_requests")
    except Exception:  # noqa: BLE001
        log.exception("completed poll failed")
        return
    for t in items:
        if ANNOUNCE_DONE:
            text = f"✅ {t['assignee'] or '교수님'}이 처리했어요: **{t['task']}**"
            if t.get("requester_discord_id"):
                text = f"<@{t['requester_discord_id']}> " + text
            try:
                if t.get("channel_id") and t.get("message_id"):
                    ch = client.get_channel(int(t["channel_id"])) or await client.fetch_channel(int(t["channel_id"]))
                    msg = await ch.fetch_message(int(t["message_id"]))
                    await msg.reply(text, mention_author=False, allowed_mentions=discord.AllowedMentions(users=True))
                elif t.get("channel_id"):
                    ch = client.get_channel(int(t["channel_id"])) or await client.fetch_channel(int(t["channel_id"]))
                    await ch.send(text, allowed_mentions=discord.AllowedMentions(users=True))
                elif t.get("requester_discord_id"):
                    await dm(t["requester_discord_id"], content=text)
            except discord.HTTPException:
                log.warning("could not announce todo %s", t["id"])
        await api("POST", f"/api/bot/todos/{t['id']}/announced")


@tasks.loop(time=REMIND_AT)
async def morning_loop():
    try:
        people = await api("GET", "/api/bot/digest")
    except Exception:  # noqa: BLE001
        log.exception("digest failed")
        return
    monday = datetime.now(KST).weekday() == STUDENT_WEEKDAY
    for p in people:
        todos = p["todos"]
        if not todos:
            continue
        if p["role"] == "prof" and PROF_DAILY:
            reqs = [t for t in todos if t.get("requester")]
            urgent = [t for t in todos if t.get("due_date") and (date.fromisoformat(t["due_date"]) - datetime.now(KST).date()).days <= 1]
            title = f"☀️ 오늘의 할 일 {len(todos)}개" + (f" · 학생 요청 {len(reqs)}개" if reqs else "")
            body = ""
            if urgent:
                body += "**급한 것**\n" + "\n".join(todo_line(t) for t in urgent) + "\n\n"
            body += "\n".join(todo_line(t) for t in todos if t not in urgent)
            await dm(p["discord_id"], embed=discord.Embed(title=title, description=body[:4000], color=0xE8913A),
                     view=done_select(todos))
        elif p["role"] == "student" and monday and STUDENT_WEEKDAY >= 0:
            await dm(p["discord_id"], embed=discord.Embed(
                title=f"이번 주 할 일 {len(todos)}개", color=0x1F3A5F,
                description="\n".join(todo_line(t, with_link=False) for t in todos)[:4000]), view=done_select(todos))


@client.event
async def on_ready():
    await refresh_members()
    for loop in (members_loop, completed_loop, morning_loop):
        if not loop.is_running():
            loop.start()
    if GUILD_ID:
        g = discord.Object(id=int(GUILD_ID))
        tree.copy_global_to(guild=g)
        await tree.sync(guild=g)
    else:
        await tree.sync()
    log.info("logged in as %s · %d members linked", client.user, len(members))


if __name__ == "__main__":
    if not BOT_SECRET:
        raise SystemExit("BOT_SECRET 이 필요해요 (.env, 웹과 같은 값).")
    client.run(os.environ["DISCORD_TOKEN"], log_handler=None)
