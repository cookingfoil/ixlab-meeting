#!/usr/bin/env bash
# GitHub의 최신 코드로 업데이트하고 다시 띄우기.  사용: ./update.sh   (강제로 다시 빌드: ./update.sh --force)
# .env, config.yaml, data/ 는 git에 없어서 그대로 유지돼요.
set -euo pipefail
cd "$(dirname "$0")"
git fetch --quiet origin main
if [ "$(git rev-parse HEAD)" = "$(git rev-parse origin/main)" ] && [ "${1:-}" != "--force" ]; then
  echo "이미 최신 버전이에요 ($(git log -1 --format='%h %s'))"
  exit 0
fi
git merge --ff-only origin/main
docker compose up -d --build
docker image prune -f >/dev/null
echo "업데이트 완료: $(git log -1 --format='%h %s')"
docker compose ps
