"""Sign-in links that don't need Google: short ones (디스코드 /login, 서버 명령) and invite links (멤버 페이지)."""
from __future__ import annotations

from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

from .settings import BASE_URL, SESSION_SECRET

KINDS = {
    "login": ("login-link", 15 * 60, "15분"),          # /login, 핑구, 서버 명령
    "invite": ("invite-link", 3 * 24 * 3600, "3일"),  # 교수님이 멤버 페이지에서 만들어 보내는 초대 링크
}


def make_url(user_id: int, kind: str = "login") -> str:
    salt = KINDS[kind][0]
    token = URLSafeTimedSerializer(SESSION_SECRET, salt=salt).dumps(user_id)
    return f"{BASE_URL}/login/token?k={kind}&t={token}"


def valid_for(kind: str) -> str:
    return KINDS[kind][2]


def read(token: str, kind: str) -> int | None:
    if kind not in KINDS:
        return None
    salt, max_age, _ = KINDS[kind]
    try:
        return int(URLSafeTimedSerializer(SESSION_SECRET, salt=salt).loads(token, max_age=max_age))
    except (BadSignature, SignatureExpired, ValueError, TypeError):
        return None
