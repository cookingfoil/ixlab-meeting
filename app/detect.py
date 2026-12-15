"""Decide whether a student's Discord message asks the professor to do something (Claude, small model)."""
from __future__ import annotations

import anthropic

from .settings import CFG
from .usage import record

TOOL = {
    "name": "classify_message",
    "description": "학생 메시지가 교수에게 할 일을 요청하는지 판단해 기록한다.",
    "input_schema": {
        "type": "object",
        "properties": {
            "is_request": {"type": "boolean", "description": "교수가 직접 해야 할 일을 요청하는 메시지인가"},
            "task": {"type": ["string", "null"],
                     "description": "교수의 할 일을 한 문장으로, 동사로 끝나게 (예: 'CHI 초안 3장 피드백 주기'). 요청이 아니면 null"},
            "due_text": {"type": ["string", "null"], "description": "메시지에 나온 기한 표현 그대로 (예: '금요일까지'). 없으면 null"},
            "due_date": {"type": ["string", "null"], "description": "기한을 메시지 날짜 기준 YYYY-MM-DD로 확정할 수 있으면 그 날짜, 아니면 null"},
            "duplicate_of": {"type": ["integer", "null"], "description": "이미 열린 요청 목록 중 같은 일이면 그 id, 아니면 null"},
        },
        "required": ["is_request", "task", "due_text", "due_date", "duplicate_of"],
    },
}

SYSTEM = """너는 대학 연구실 디스코드에서 학생이 지도교수에게 부탁한 일을 놓치지 않게 잡아내는 비서다.
대상 메시지 하나를 보고, 교수가 직접 행동해야 하는 요청인지 판단한다.

요청으로 본다: 원고·슬라이드 검토/피드백, 서류 서명·결재·승인, 추천서, 구매·출장 승인, 미팅 일정 잡아주기,
교수만 줄 수 있는 정보나 결정(예: "어느 학회에 낼지 정해 주실 수 있을까요"), 계정·권한 요청.

요청으로 보지 않는다: 단순 진행 보고, 공지, 이미 대화로 답이 끝난 가벼운 질문, 다른 학생에게 한 부탁,
교수가 이미 하겠다/했다고 답한 일에 대한 감사, 잡담, 가정형("혹시 나중에~")처럼 아직 부탁이 아닌 말.
애매하면 요청이 아닌 쪽으로 판단한다 (잘못 잡으면 교수 할 일 목록이 지저분해진다).

task는 교수 입장의 할 일로 짧게 쓰고, 누가 부탁했는지는 쓰지 않는다 (따로 기록됨)."""


def classify(text: str, *, author: str, channel: str, sent_at: str, context: list[dict], open_requests: list[dict]) -> dict:
    ctx = "\n".join(f"{m['author']}: {m['text']}" for m in context[-8:]) or "(없음)"
    opens = "\n".join(f"- id {r['id']}: {r['task']}" for r in open_requests) or "(없음)"
    msg = (
        f"채널: #{channel}\n메시지 날짜: {sent_at}\n\n"
        f"[앞선 대화]\n{ctx}\n\n"
        f"[이 학생이 이미 한 열린 요청]\n{opens}\n\n"
        f"[판단할 메시지] {author}: {text}"
    )
    resp = anthropic.Anthropic().messages.create(
        model=CFG.get("detect_model", "claude-haiku-5-5"),
        max_tokens=400,
        system=SYSTEM,
        tools=[TOOL],
        tool_choice={"type": "tool", "name": TOOL["name"]},
        messages=[{"role": "user", "content": msg}],
    )
    record(resp, "요청 감지")
    for b in resp.content:
        if b.type == "tool_use":
            return b.input
    return {"is_request": False}
