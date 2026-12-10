#!/usr/bin/env bash
# 仅部署到远程 /opt/dingtai-project，不触碰其它目录/compose/容器。
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
HOST="${DEPLOY_HOST:-113.90.149.166}"
PORT="${DEPLOY_PORT:-19757}"
USER="${DEPLOY_USER:-gitlabadmin}"
REMOTE_DIR="/opt/dingtai-project"

SSH=(ssh -p "$PORT" -o StrictHostKeyChecking=accept-new "${USER}@${HOST}")
RSYNC=(rsync -avz --delete
  --exclude '.dingtai_env'
  --exclude '.venv'
  --exclude 'venv'
  --exclude '__pycache__'
  --exclude '*.pyc'
  --exclude '.idea'
  --exclude '.git'
  --exclude '*.log'
  --exclude '.DS_Store'
  --exclude 'docs'
  -e "ssh -p ${PORT} -o StrictHostKeyChecking=accept-new"
)

echo "==> [1/4] 远程预检（目录/端口9000/是否已有 dingtai-api）"
"${SSH[@]}" bash -s <<'REMOTE'
set -euo pipefail
whoami
# 只确保本项目目录存在，不改其它 /opt 内容
mkdir -p /opt/dingtai-project
# 端口占用检查：9000 必须空闲，或已被 dingtai-api 占用
if command -v ss >/dev/null 2>&1; then
  ss -lnt | grep -E ':9000\b' || echo "port 9000 free"
else
  netstat -lnt 2>/dev/null | grep -E ':9000\b' || echo "port 9000 free"
fi
docker ps -a --filter name=^/dingtai-api$ --format '{{.Names}} {{.Status}} {{.Ports}}' || true
# 确认不会误入其它 compose 目录
pwd
REMOTE

echo "==> [2/4] 同步代码到 ${REMOTE_DIR}（仅此目录）"
"${RSYNC[@]}" \
  "${ROOT}/Dockerfile" \
  "${ROOT}/docker-compose.yml" \
  "${ROOT}/.dockerignore" \
  "${ROOT}/requirements.txt" \
  "${ROOT}/app" \
  "${USER}@${HOST}:${REMOTE_DIR}/"

# 服务器上的 .env：优先用本地 .env.docker，不覆盖已有则用 scp 强制更新本次部署配置
scp -P "$PORT" -o StrictHostKeyChecking=accept-new \
  "${ROOT}/.env.docker" "${USER}@${HOST}:${REMOTE_DIR}/.env"

echo "==> [3/4] 仅在 ${REMOTE_DIR} 内 build & up"
"${SSH[@]}" bash -s <<REMOTE
set -euo pipefail
cd ${REMOTE_DIR}
# 绝不 cd 到其它目录执行 compose
if [[ ! -f docker-compose.yml ]]; then
  echo "missing docker-compose.yml in ${REMOTE_DIR}" >&2
  exit 1
fi
if docker compose version >/dev/null 2>&1; then
  docker compose up -d --build
else
  docker-compose up -d --build
fi
docker ps --filter name=^/dingtai-api$ --format 'table {{.Names}}\t{{.Status}}\t{{.Ports}}'
REMOTE

echo "==> [4/4] 探活"
"${SSH[@]}" 'curl -sS -m 10 http://127.0.0.1:9000/api/equipment/health || true'
echo
echo "Done. External: http://${HOST}:9000/docs"
