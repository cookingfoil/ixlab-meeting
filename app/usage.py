"""Claude API 토큰 사용량 기록·집계 (디스코드 /usage, 핑구 "토큰 얼마나 썼어?").

API를 부를 때마다 응답의 usage를 api_usage 테이블에 한 줄씩 남긴다. 비용은 기록 시점 단가로 계산해 같이 저장한다
(단가가 바뀌어도 지난 기록은 그대로). 정확한 청구 금액은 console.anthropic.com 의 Usage/Cost 에서 확인.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta

from . import db

log = logging.getLogger("usage")

# USD / 1M tokens: (input, output, cache read). 캐시 쓰기는 input의 1.25배.
PRICES = {
    "claude-opus-5-5": (4.00, 20.00, 0.20),
    "claude-sonnet-5-5": (2.00, 10.00, 0.10),
    "claude-haiku-5-5": (0.10, 0.50, 0.005),
}
DEFAULT_PRICE = PRICES["claude-sonnet-5-5"]


def _price(model: str) -> tuple[float, float, float]:
    for name, p in PRICES.items():
        if model.startswith(name):
            return p
    return DEFAULT_PRICE


def record(resp, purpose: str, *, user_id: int | None = None) -> None:
    """Messages API 응답 하나의 토큰 사용량을 기록한다. 실패해도 본 기능은 멈추지 않는다."""
    try:
        u = resp.usage
        inp = u.input_tokens or 0
        out = u.output_tokens or 0
        cread = getattr(u, "cache_read_input_tokens", None) or 0
        cwrite = getattr(u, "cache_creation_input_tokens", None) or 0
        pi, po, pc = _price(resp.model)
        cost = (inp * pi + out * po + cread * pc + cwrite * pi * 1.25) / 1_000_000
        with db.tx() as c:
            c.execute(
                "INSERT INTO api_usage(created_at, purpose, model, input_tokens, output_tokens, cache_read_tokens, "
                "cache_write_tokens, cost_usd, user_id) VALUES (?,?,?,?,?,?,?,?,?)",
                (db.now(), purpose, resp.model, inp, out, cread, cwrite, cost, user_id),
            )
    except Exception:  # noqa: BLE001
        log.exception("usage record failed (%s)", purpose)


def _period(since: str | None, label: str) -> dict:
    where, args = ("WHERE created_at >= ?", (since,)) if since else ("", ())
    rows = db.conn().execute(
        "SELECT purpose, COUNT(*) calls, SUM(input_tokens + cache_read_tokens + cache_write_tokens) inp, "
        f"SUM(output_tokens) out, SUM(cost_usd) cost FROM api_usage {where} GROUP BY purpose ORDER BY cost DESC",
        args,
    ).fetchall()
    by = [{"purpose": r["purpose"], "calls": r["calls"], "input": r["inp"] or 0, "output": r["out"] or 0,
           "cost": round(r["cost"] or 0, 4)} for r in rows]
    return {"label": label, "calls": sum(b["calls"] for b in by), "input": sum(b["input"] for b in by),
            "output": sum(b["output"] for b in by), "cost": round(sum(b["cost"] for b in by), 4), "by_purpose": by}


def summary() -> dict:
    now = datetime.now(db.KST)
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    first = db.conn().execute("SELECT MIN(created_at) m FROM api_usage").fetchone()["m"]
    return {
        "periods": [
            _period(today.isoformat(timespec="seconds"), "오늘"),
            _period((today - timedelta(days=6)).isoformat(timespec="seconds"), "최근 7일"),
            _period(today.replace(day=1).isoformat(timespec="seconds"), f"{now.month}월"),
            _period(None, "전체"),
        ],
        "since": (first or "")[:10],
    }
