#!/usr/bin/env bash
# 仅部署到远程 /opt/dingtai-project，不触碰其它目录/compose/容器（Dify/GitLab 等）。
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
HOST="${DEPLOY_HOST:-113.90.149.166}"
PORT="${DEPLOY_PORT:-19757}"
USER="${DEPLOY_USER:-gitlabadmin}"
REMOTE_DIR="/opt/dingtai-project"

SSH=(ssh -p "$PORT" -o BatchMode=yes -o ConnectTimeout=20 -o StrictHostKeyChecking=accept-new "${USER}@${HOST}")

if [[ ! -f "${ROOT}/.env.docker" ]]; then
  echo "missing ${ROOT}/.env.docker" >&2
  exit 1
fi

echo "==> [0/5] SSH 连通性"
"${SSH[@]}" 'echo SSH_OK; whoami'

echo "==> [1/5] 远程预检（只看本项目目录/容器/9000）"
"${SSH[@]}" bash -s <<'REMOTE'
set -euo pipefail
mkdir -p /opt/dingtai-project/data
echo "--- dingtai dir ---"
ls -la /opt/dingtai-project | head -30
echo "--- dingtai-api ---"
docker ps -a --filter name=^/dingtai-api$ --format '{{.Names}} {{.Status}} {{.Ports}}' || true
echo "--- port 9000 ---"
(ss -lnt 2>/dev/null || netstat -lnt 2>/dev/null) | grep -E ':9000\b' || echo "9000 not listening (will bind on up)"
# 明确不进入 /opt 其它 compose
test -d /opt/dingtai-project
REMOTE

echo "==> [2/5] 同步代码到 ${REMOTE_DIR}（不含 .env / data / docs）"
RSYNC_SSH="ssh -p ${PORT} -o BatchMode=yes -o ConnectTimeout=20"
# 顶层文件：不 --delete，避免误删远程 data/backups/.env
rsync -avz -e "$RSYNC_SSH" \
  "${ROOT}/Dockerfile" \
  "${ROOT}/docker-compose.yml" \
  "${ROOT}/.dockerignore" \
  "${ROOT}/requirements.txt" \
  "${USER}@${HOST}:${REMOTE_DIR}/"
# 仅对 app/ 做镜像同步（清理已删除的 py），不碰其它目录
rsync -avz --delete \
  --exclude '__pycache__' \
  --exclude '*.pyc' \
  -e "$RSYNC_SSH" \
  "${ROOT}/app/" \
  "${USER}@${HOST}:${REMOTE_DIR}/app/"

echo "==> [3/5] 更新远程 .env（来自本地 .env.docker），确保 data 目录存在"
scp -P "$PORT" -o BatchMode=yes -o ConnectTimeout=20 \
  "${ROOT}/.env.docker" "${USER}@${HOST}:${REMOTE_DIR}/.env"
"${SSH[@]}" "mkdir -p ${REMOTE_DIR}/data && chmod 700 ${REMOTE_DIR}/data || true"

echo "==> [4/5] 仅在 ${REMOTE_DIR} 内 rebuild dingtai-api"
"${SSH[@]}" bash -s <<REMOTE
set -euo pipefail
cd ${REMOTE_DIR}
test -f docker-compose.yml
test -f Dockerfile
test -f .env
# 记录其它关键容器，部署后应仍在
docker ps --format '{{.Names}}' | grep -E '^(docker-api-1|docker-nginx-1|docker-db_postgres-1|gitlab)$' > /tmp/dingtai_other_before.txt || true
if docker compose version >/dev/null 2>&1; then
  docker compose up -d --build
else
  docker-compose up -d --build
fi
docker ps --filter name=^/dingtai-api\$ --format 'table {{.Names}}\t{{.Status}}\t{{.Ports}}'
sleep 2
echo "=== health direct :9000 ==="
curl -sS -m 10 http://127.0.0.1:9000/api/equipment/health || true
echo
echo "=== health via dify path ==="
curl -sS -m 10 http://127.0.0.1:8083/dingtai-api/api/equipment/health || true
echo
echo "=== alarm hook health ==="
curl -sS -m 10 http://127.0.0.1:9000/hooks/mes/alarms/health || true
echo
echo "=== other services still up? ==="
docker ps --format '{{.Names}}' | grep -E '^(docker-api-1|docker-nginx-1|docker-db_postgres-1|gitlab)$' > /tmp/dingtai_other_after.txt || true
if [[ -f /tmp/dingtai_other_before.txt ]]; then
  diff -u /tmp/dingtai_other_before.txt /tmp/dingtai_other_after.txt || echo "WARN: other container name set changed"
fi
REMOTE

echo "==> [5/5] 外网抽检"
curl -sS -m 12 "http://${HOST}:19770/dingtai-api/api/equipment/health" || true
echo
curl -sS -m 12 "http://${HOST}:19770/dingtai-api/hooks/mes/alarms/health" || true
echo
echo "Done. Docs: http://${HOST}:19770/dingtai-api/docs"
echo "Only touched: ${REMOTE_DIR} / container dingtai-api"
