# IXLab Meetings

연구 미팅을 **웹에서 바로 녹음**하면 연구실 서버가 받아쓰고(Whisper), Claude가 요약·결정 사항·to-do로 정리해서 한곳에 쌓아 주는 웹앱이에요. 정리가 끝나면 참석 학생의 디스코드 채널로 알림이 가요.

```
브라우저 녹음 ──10초마다──▶ 연구실 서버 (FastAPI + SQLite)
                              ├ ffmpeg로 정리 → Whisper large-v3 (GPU, 음성은 서버 밖으로 안 나감)
                              ├ Claude API: 요약 / 결정 / to-do / 남은 질문 / 다음 미팅 (전사 텍스트만 전송)
                              └ 디스코드 웹후크 → 학생 채널에 요약 + to-do + 웹 링크
```

여기에 **디스코드 봇**도 같이 돌아요. 학생이 채널에서 교수님께 부탁하면 봇이 알아채서 교수님 할 일에 올리고(📌), 매일 아침 리마인드해요. 봇과 웹은 같은 할 일 목록을 써요.

**권한:** 교수 계정은 전체 미팅, 학생 관리, 노트 편집을 할 수 있어요. 학생은 **자기가 참석한 미팅**만 보고, 자기 to-do를 체크하고 추가할 수 있어요.
**로그인:** 멤버 페이지에 등록된 사람만 들어올 수 있어요. 방법은 셋이에요. ① 디스코드에서 `/login` (디스코드 ID가 등록된 멤버, 제일 쉬움) ② 교수님이 멤버 페이지의 **초대** 버튼으로 만든 3일짜리 링크 ③ 구글 로그인 (구글 클라우드에 테스트 사용자로 등록한 계정만).

## 화면
- **홈:** 학생별 열린 to-do 수, 마지막 미팅 날짜, 학생별 바로 녹음 버튼이 있어요.
- **녹음:** 참석 학생을 고르고 녹음 버튼을 누르면 타이머와 음량이 보여요. 녹음은 10초마다 서버에 저장돼서 창이 닫혀도 거기까지는 남아요. 이미 있는 녹음 파일도 올릴 수 있어요.
- **미팅 노트:** 요약, 결정 사항, to-do(체크·편집·추가), 남은 질문이 있어요. 오른쪽에는 오디오와 전사본이 있고, 문장을 누르면 그 시점부터 재생돼요. 검색도 돼요.
- **To-do:** 학생별로 묶은 열린 할 일 전체 목록이에요.
- **멤버:** 학생 등록, 디스코드 ID와 웹후크 설정을 해요.

---

## 설치 (연구실 서버: Ubuntu + Docker + NVIDIA GPU)

### 0. 준비물
- NVIDIA 드라이버 + Docker + [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html) (`docker run --gpus all nvidia/cuda:12.4.1-base-ubuntu22.04 nvidia-smi`가 되면 OK)
- **도메인 + HTTPS**: 브라우저 녹음과 구글 로그인은 둘 다 https에서만 돼요. 아래 1단계를 먼저 하세요.

### 1. 주소 정하기 (제일 먼저, 학교에 요청이 필요할 수 있어요)
`ixlab.cau.ac.kr`은 학교가 DNS를 관리하니까, 학교 정보통신팀에 이렇게 요청하세요:
> `meetings.ixlab.cau.ac.kr` A 레코드를 연구실 서버 공인 IP(`x.x.x.x`)로 추가하고, 그 IP의 80/443 포트 외부 접근을 열어 주세요.

이게 되면 Caddy가 HTTPS 인증서를 자동으로 받아요. 학교에서 외부 포트를 못 열어주면 Cloudflare Tunnel이나 Tailscale 같은 터널을 쓰는 방법도 있어요. 그때는 `docker-compose.yml`에서 caddy 부분을 빼고 터널이 `app:8000`을 가리키게 하면 돼요.

### 2. 구글 로그인 만들기 (10분)
1. https://console.cloud.google.com → 새 프로젝트 (예: `ixlab-meetings`)
2. **API 및 서비스 → OAuth 동의 화면**
   - 학생들이 개인 gmail을 쓰면 사용자 유형 **외부**로 만들고 **앱 게시**까지 해 주세요. 이메일, 프로필 같은 기본 범위만 써서 구글 검수는 필요 없어요.
   - 모두 연구실 워크스페이스 계정이면 **내부**를 고르면 돼요.
3. **사용자 인증 정보 → OAuth 클라이언트 ID 만들기** → 유형 *웹 애플리케이션*
   - 승인된 리디렉션 URI: `https://meetings.ixlab.cau.ac.kr/auth/callback`
4. 나온 클라이언트 ID와 보안 비밀을 `.env`에 넣어요.

### 3. 설정 파일
```bash
cp .env.example .env
cp config.example.yaml config.yaml
python3 -c "import secrets; print(secrets.token_urlsafe(48))"   # → .env의 SESSION_SECRET
```
`.env`에는 `BASE_URL`, `DOMAIN`, `ADMIN_EMAILS`(교수님 구글 이메일), 구글 키 2개, `SESSION_SECRET`, `ANTHROPIC_API_KEY`를 채워요.

### 4. 실행
```bash
docker compose up -d --build
docker compose logs -f app     # 에러 없이 "Application startup complete" 뜨면 성공
```
`https://meetings.ixlab.cau.ac.kr`에 들어가서 교수님 계정으로 로그인하고, **멤버**에서 학생을 등록하세요. 첫 미팅은 Whisper 모델(약 3GB)을 받느라 몇 분 더 걸려요.

### 5. 미팅 알림 웹후크 (선택)
멤버 페이지 아래 **"디스코드 알림 설정하는 법"**에 순서가 있어요. 학생 채널에서 웹후크 URL을 만들어 그 학생 줄에 붙여넣으면, 미팅 정리가 끝날 때 그 채널에 요약이 올라가요.

### 6. 디스코드 봇

**하는 일**

| | |
|---|---|
| 📌 요청 감지 | 학생이 채널에서 교수님께 부탁하면("초안 봐주실 수 있을까요", "서명 부탁드립니다") 교수님 할 일에 올리고 메시지에 📌를 달아요. 교수님께는 바로 DM이 가요 (✅ 완료 / 🗑 요청 아님 버튼). |
| ✅ 처리 알림 | 교수님이 웹이나 디스코드에서 완료하면, 원래 메시지에 "✅ 처리했어요" 답글과 함께 학생을 멘션해요. |
| ☀️ 아침 요약 | 매일 9시에 교수님께 DM을 보내요. 마감 지났거나 임박한 일이 위에 오고, 메뉴에서 골라 바로 완료할 수 있어요. |
| 📅 주간 리마인드 | 월요일 9시에 학생마다 열린 to-do를 DM으로 보내요. |
| 🐧 핑구와 대화 | "핑구야 지난주 민호 미팅에서 ICC 기준 뭐로 정했지?"처럼 이름을 부르거나, @멘션하거나, DM으로 물어보면 미팅 노트·전사본·할 일을 찾아서 답해요. 학생은 **자기가 참석한 미팅 안에서만** 답을 받아요. |
| `/login` | 웹 로그인 링크를 나만 보이게 받기 (15분). 핑구에게 "웹 링크 줘"라고 해도 DM으로 와요. **구글 설정 없이** 디스코드 ID가 등록된 멤버면 누구나 들어올 수 있어요. |
| `/todo` | 내 할 일 보기, 골라서 완료 처리 |
| `/request` | 교수님께 직접 요청하기 (AI 판단 없이 바로 등록) |
| `/meeting` | 가장 최근 미팅 요약 (교수님은 `student:` 옵션으로 학생 지정) |

**감지 방식:** 학생 메시지 중 교수님을 멘션했거나 부탁하는 말투("봐주실", "부탁", "서명", "추천서" …)가 있는 것만 Claude Haiku가 앞 대화 8개와 함께 보고 판단해요. 같은 일을 또 말하면 중복으로 잡지 않아요. 애매하면 요청이 아닌 쪽으로 판단하도록 해뒀어요. 잘못 잡힌 건 🗑 버튼을 누르면 할 일에서 빠지고 📌도 사라져요.

**만들기**
1. https://discord.com/developers/applications → **New Application** → **Bot** 탭 → **Reset Token** 후 `.env`의 `DISCORD_TOKEN`에 넣기
2. 같은 탭에서 **Message Content Intent** 켜기 (요청 감지에 필요)
3. **OAuth2 → URL Generator**: scopes `bot`, `applications.commands`, 권한은 `View Channels`, `Send Messages`, `Read Message History`, `Add Reactions`, `Embed Links`. 생성된 URL로 연구실 서버에 초대
4. `.env`에 `BOT_SECRET`(랜덤 문자열), `GUILD_ID`(서버 ID) 입력
5. 웹 **멤버** 페이지에 교수님과 학생들의 **디스코드 사용자 ID**를 꼭 넣기. 봇은 이 ID로 누가 학생이고 누가 교수인지 알아요.
6. `docker compose up -d --build` (봇 컨테이너가 같이 떠요). `docker compose logs -f bot`에 `logged in as … N members linked`가 보이면 성공

**핑구 이름·사진 바꾸기**
- 디스코드에 보이는 이름: 개발자 포털 **Bot → Username**에서 바꾸거나, 연구실 서버에서 봇 우클릭 → **Change Nickname**으로 바꿔요.
- 부르는 이름을 바꾸려면 `.env`의 `BOT_NAME`을 고치고 `docker compose up -d`를 다시 실행하세요.
- 채널에서 물어보면 답도 그 채널에 올라가서 거기 있는 사람이 다 봐요. 개인적인 건 핑구에게 DM으로 물어보라고 안내하세요.

**참고**
- 봇은 웹의 내부 API(`/api/bot/*`)만 써요. 이 경로는 Caddy에서 외부 접근을 막아 뒀고, 봇은 도커 내부망으로만 접근해요.
- DM을 받으려면 디스코드 **설정 → 콘텐츠 및 소셜 → 서버 멤버의 다이렉트 메시지 허용**이 켜져 있어야 해요 (기본값 켜짐).
- 학생이 교수님께 보내는 **개인 DM**은 봇이 볼 수 없어요. 서버 채널에서 한 부탁만 잡혀요. DM으로 부탁하는 학생에게는 `/request`를 쓰라고 안내하세요.
- 특정 채널만 보게 하려면 `.env`의 `WATCH_CHANNELS`에 채널 ID를 넣으세요. 리마인드 시각과 요일도 `.env`에서 바꿀 수 있어요.

---

## 운영 메모
- **백업:** `data/` 폴더 하나만 백업하면 돼요 (`meetings.db` + `audio/`). 1시간 녹음은 약 30MB예요.
- **GPU 공유:** 미팅은 한 번에 하나씩 처리하고, large-v3는 VRAM을 약 5GB 써요. 다른 학생의 학습 작업과 GPU가 겹치면 `docker-compose.yml`에 `device_ids: ["1"]`처럼 GPU를 지정하세요.
- **GPU 없이:** `config.yaml`에서 `device: cpu`, `compute_type: int8`, `model: medium`으로 바꾸고 compose의 `deploy:` 블록을 지우면 돼요. 대신 1시간 녹음에 수십 분이 걸려요.
- **휴대폰 녹음:** 화면이 꺼지면 브라우저가 녹음을 멈출 수 있어서, 녹음 중에는 화면을 켜 두는 기능(Wake Lock)을 써요. 회의실에서는 노트북으로 녹음하는 게 제일 안정적이에요.
- **화자 구분:** 녹음 하나에 화자 구분은 없어요. to-do 담당자는 Claude가 이름과 호칭, 맥락으로 정하고, 애매하면 "담당 미정"으로 둬요. 웹에서 고치면 돼요.
- **다시 정리:** 노트가 마음에 안 들면 ⋯ 메뉴의 "다시 정리하기"를 누르세요. 체크하지 않은 to-do만 새로 만든 것으로 바뀌어요.
- **고지:** 음성은 서버에 남고 전사 텍스트는 Claude API로 보내져요. 봇은 부탁 말투가 있는 채널 메시지를 앞 대화와 함께 Claude API로 보내요. 학생들에게 두 가지 다 미리 알려 두세요.
- **로컬 테스트:** `.env`에 `DEV_LOGIN=1`과 `BASE_URL=http://localhost:8000`을 넣으면 구글 없이 이메일로 로그인할 수 있어요. **서버에서는 절대 켜지 마세요.**
