from __future__ import annotations

import os
from pathlib import Path

import yaml
from dotenv import load_dotenv

load_dotenv()

ROOT = Path(__file__).resolve().parent.parent
CFG: dict = yaml.safe_load((ROOT / os.getenv("CONFIG_PATH", "config.yaml")).read_text(encoding="utf-8"))

DATA_DIR = Path(os.getenv("DATA_DIR", ROOT / CFG.get("data_dir", "data")))
AUDIO_DIR = DATA_DIR / "audio"
AUDIO_DIR.mkdir(parents=True, exist_ok=True)

BASE_URL = os.getenv("BASE_URL", "http://localhost:8000").rstrip("/")
SESSION_SECRET = os.getenv("SESSION_SECRET", "")
GOOGLE_CLIENT_ID = os.getenv("GOOGLE_CLIENT_ID", "")
GOOGLE_CLIENT_SECRET = os.getenv("GOOGLE_CLIENT_SECRET", "")
ADMIN_EMAILS = [e.strip().lower() for e in os.getenv("ADMIN_EMAILS", "").split(",") if e.strip()]
# 로컬 테스트 전용: 구글 없이 이메일만으로 로그인. 서버에서는 절대 켜지 마세요.
DEV_LOGIN = os.getenv("DEV_LOGIN") == "1"
# 디스코드 봇이 웹 내부 API를 부를 때 쓰는 비밀키 (봇 컨테이너와 같은 값)
BOT_SECRET = os.getenv("BOT_SECRET", "")
