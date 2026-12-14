# IXLab Meetings — 작업 메모 (Claude Code용)

연구실 미팅 녹음 → Whisper 전사 → Claude 요약/to-do 웹앱 + 디스코드 봇 "핑구". 연구실 GPU 서버(ixlab5090, RTX 5090)에서 docker compose로 돌아간다.

## 구조
- `app/` FastAPI 웹 (SQLite: `data/meetings.db`). `main.py` 라우트, `db.py` 스키마·쿼리, `worker.py` 전사·요약 큐,
  `bot_api.py` 봇 전용 내부 API(`/api/bot/*`, BOT_SECRET 인증), `detect.py` 디스코드 요청 감지(Haiku), `ask.py` 핑구 Q&A.
- `bot/bot.py` 디스코드 봇 (웹 내부 API만 호출, DB 직접 접근 금지).
- 권한 규칙은 웹(`db.can_view`, `db.can_view_todo`, `visible_meetings`)에만 있다. 학생은 자기가 참석한 미팅만 본다 — 봇·핑구 기능을 추가할 때도 이 함수들을 거쳐야 한다.

## 배포
- 업데이트: `./update.sh` (git pull → `docker compose up -d --build`).
- 로그: `docker compose logs -f app` / `bot`.
- 웹은 `127.0.0.1:8000`에만 열려 있다. 교수님은 ssh 터널로 접속, 로그인 링크: `docker compose exec app python3 -m app.login_link`.
- 로그인 수단: 디스코드 `/login`·핑구(15분 링크), 멤버 페이지 초대 링크(3일), 구글 OAuth(테스트 사용자만). 링크 서명은 `app/links.py`.
- 멤버 셀프 등록: 봇 `/join`·"내 이름은 ○○" → `join_requests` 테이블(교수 승인 대기) → `db.decide_join`. 이메일 없는 멤버는 `discord-<id>@noemail.local` 자리표시.

## 하지 말 것
- `.env`, `config.yaml`, `data/` 는 수정·삭제·커밋 금지 (비밀키와 미팅 기록). `.env` 내용을 화면에 출력하지 말 것.
- sudo가 필요한 명령은 직접 실행하지 말고 사용자에게 명령어로 안내.
- 코드를 바꾸면 커밋하고 `git push`까지 해서 GitHub(cookingfoil/ixlab-meeting)을 원본으로 유지.
