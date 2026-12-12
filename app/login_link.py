"""Print a 15-minute login link (works without Google login).

    docker compose exec app python3 -m app.login_link [이메일]
"""
import sys

from . import db
from .links import make_url
from .settings import ADMIN_EMAILS

email = (sys.argv[1] if len(sys.argv) > 1 else (ADMIN_EMAILS or [""])[0]).lower()
db.init(ADMIN_EMAILS)
u = db.user_by_email(email)
if not u:
    sys.exit(f"{email} 은(는) 등록된 멤버가 아니에요. ADMIN_EMAILS 또는 멤버 페이지를 확인하세요.")
print(make_url(u["id"]))
