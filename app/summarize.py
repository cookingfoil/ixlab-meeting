"""Meeting summary + to-do extraction with the Claude API (structured outputs: output_config.format)."""
from __future__ import annotations

import json

import anthropic

from .usage import record

NOTES_TOOL = {
    "name": "record_meeting_notes",
    "description": "연구 미팅 전사본에서 정리한 요약과 할 일을 기록한다.",
    "input_schema": {
        "type": "object",
        "properties": {
            "title": {"type": "string", "description": "미팅 주제를 한 줄로 (20자 내외)"},
            "summary": {
                "type": "array",
                "items": {"type": "string"},
                "description": "논의 내용 요약. 주제별 3~7개 bullet, 각 1~2문장.",
            },
            "decisions": {
                "type": "array",
                "items": {"type": "string"},
                "description": "미팅에서 확정된 결정 사항. 없으면 빈 배열.",
            },
            "todos": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "assignee": {
                            "type": "string",
                            "description": "담당자 이름 (참석자 목록의 name 그대로). 불분명하면 '미정'.",
                        },
                        "task": {"type": "string", "description": "구체적인 할 일 한 문장"},
                        "due": {
                            "type": ["string", "null"],
                            "description": "녹음에서 언급된 기한 (예: '다음 미팅 전', '12/17'). 언급 없으면 null.",
                        },
                        "due_date": {
                            "type": ["string", "null"],
                            "description": "기한을 미팅 날짜 기준 YYYY-MM-DD로 확정할 수 있으면 그 날짜 ('다음 미팅 전'은 다음 미팅 일정이 나왔을 때만), 아니면 null.",
                        },
                    },
                    "required": ["assignee", "task", "due", "due_date"],
                    "additionalProperties": False,
                },
            },
            "open_questions": {
                "type": "array",
                "items": {"type": "string"},
                "description": "결론 나지 않고 남은 질문·이슈. 없으면 빈 배열.",
            },
            "next_meeting": {
                "type": ["string", "null"],
                "description": "다음 미팅 일정이 언급됐으면 그대로, 없으면 null.",
            },
        },
        "required": ["title", "summary", "decisions", "todos", "open_questions", "next_meeting"],
        "additionalProperties": False,
    },
}

SYSTEM = """너는 HCI 연구실의 미팅 기록 담당이다. 지도교수와 대학원생의 연구 미팅 녹음 전사본을 받아 정리한다.

원칙:
- 전사본에 실제로 나온 내용만 쓴다. 추측해서 할 일이나 기한을 만들지 않는다.
- 음성인식 오류(동음이의어, 잘린 단어)는 맥락으로 바로잡되, 확실하지 않은 고유명사는 전사본 표기를 따른다.
- to-do는 누가 무엇을 할지 바로 실행할 수 있게 구체적으로 쓴다 ("실험 진행" X → "pilot 참가자 5명 추가 모집하고 VAD 라벨 신뢰도 계산" O).
- 교수가 학생에게 "~해 와", "~봐 줘"라고 한 것은 그 학생의 to-do다. 교수가 "내가 ~할게"라고 한 것은 교수의 to-do다.
- 화자 구분이 없는 전사본이므로, 담당자는 호칭·이름·맥락으로 판단하고 애매하면 '미정'으로 둔다.
- 연구 용어(모델명, 데이터셋, 학회명)는 원어 그대로 둔다."""


def summarize(transcript: str, cfg: dict, *, members: list[dict], meeting_date: str, note: str | None = None) -> dict:
    """members: [{name, role, aliases:[...]}] — 미팅 참석자 + 교수"""
    roster = "\n".join(
        f"- {m['name']}"
        + (f" ({m['role']})" if m.get("role") else "")
        + (f", 다른 호칭: {', '.join(m['aliases'])}" if m.get("aliases") else "")
        for m in members
    )
    user_msg = (
        f"미팅 날짜: {meeting_date}\n"
        f"참석자:\n{roster}\n"
        + (f"녹음한 사람의 메모: {note}\n" if note else "")
        + f"\n정리 언어: {cfg.get('summary_language', '한국어')}\n\n"
        f"<transcript>\n{transcript}\n</transcript>"
    )

    client = anthropic.Anthropic()  # ANTHROPIC_API_KEY 환경변수 사용
    # Sonnet 5.5 rejects forced tool_choice ("tool"/"any"), so use structured outputs instead.
    with client.messages.stream(
        model=cfg.get("claude_model", "claude-sonnet-5-5"),
        max_tokens=32000,
        system=SYSTEM,
        output_config={"format": {"type": "json_schema", "schema": NOTES_TOOL["input_schema"]}},
        messages=[{"role": "user", "content": user_msg}],
    ) as stream:
        resp = stream.get_final_message()
    record(resp, "미팅 요약")
    if resp.stop_reason != "end_turn":
        raise RuntimeError(f"Claude 정리 실패 (stop_reason={resp.stop_reason})")
    text = next((b.text for b in resp.content if b.type == "text"), None)
    if not text:
        raise RuntimeError("Claude 응답에서 정리 결과를 찾지 못했습니다.")
    return json.loads(text)
