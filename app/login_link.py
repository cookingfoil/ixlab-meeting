"""Print a 10-minute login link (for use before Google login is set up).

    docker compose exec app python3 -m app.login_link 이메일
"""
import sys

from itsdangerous import URLSafeTimedSerializer

from . import db
from .settings import ADMIN_EMAILS, BASE_URL, SESSION_SECRET

email = (sys.argv[1] if len(sys.argv) > 1 else (ADMIN_EMAILS or [""])[0]).lower()
db.init(ADMIN_EMAILS)
if not db.user_by_email(email):
    sys.exit(f"{email} 은(는) 등록된 멤버가 아니에요. ADMIN_EMAILS 또는 멤버 페이지를 확인하세요.")
token = URLSafeTimedSerializer(SESSION_SECRET, salt="login-link").dumps(email)
print(f"{BASE_URL}/login/token?t={token}")
