#!/usr/bin/env bash
# ==============================================================================
# BidGuard-Agent（智标 V1.0）离线一键安装脚本（Debian 12 / Ubuntu / 国产 Linux）
# 流程：导入 4 个离线镜像 -> 生成 .env（随机 AUTH_SECRET / SSO_SECRET）
#       -> docker compose up -d --no-build -> 探针校验 /api/health
# 用法：
#   ./install.sh                  # 默认内网模型档位 prod，Web 端口 80（种子数据仍为演示态）
#   ./install.sh --port 8081      # 自定义宿主机对外端口
#   ./install.sh --prod           # 生产模式（叠加 docker-compose.prod.yml，要求已配置强密钥）
# ==============================================================================
set -euo pipefail
cd "$(dirname "$0")"

PORT="80"
# v1.0.1：已有 .env 时默认沿用其中的 APP_PORT（避免升级/重装时把旧端口悄悄重置为 80）
if [ -f .env ]; then
  _ENV_PORT="$(grep -E '^APP_PORT=' .env | tail -1 | cut -d= -f2- | sed 's/[[:space:]]*#.*$//' | tr -d "\r\"'" | xargs || true)"
  [ -n "${_ENV_PORT:-}" ] && PORT="$_ENV_PORT"
fi
PROD_MODE=0
APP_VERSION="1.0.1"

while [ $# -gt 0 ]; do
  case "$1" in
    --port) PORT="$2"; shift 2 ;;
    --port=*) PORT="${1#--port=}"; shift ;;
    --prod) PROD_MODE=1; shift ;;
    *) echo "[X] 未知参数: $1（支持 --port <端口> / --prod）"; exit 1 ;;
  esac
done

if [ "$PORT" = "80" ]; then
  CORS_ORIGINS="http://localhost,http://127.0.0.1"
else
  CORS_ORIGINS="http://localhost:$PORT,http://127.0.0.1:$PORT"
fi

command -v docker >/dev/null 2>&1 || { echo "[X] 未检测到 docker，请先安装 Docker Engine >= 20.10"; exit 1; }
docker compose version >/dev/null 2>&1 || { echo "[X] 未检测到 docker compose 插件"; exit 1; }

echo "[1/5] 导入离线容器镜像（app 约 400~500MB，请耐心等待）..."
if [ -d images ]; then
  LOADED_ANY=0
  for img in images/*.tar.gz; do
    [ -e "$img" ] || continue
    echo "      -> 正在加载 $img"
    gzip -dc "$img" | docker load
    LOADED_ANY=1
  done
  for img in images/*.tar; do
    [ -e "$img" ] || continue
    echo "      -> 正在加载 $img"
    docker load -i "$img"
    LOADED_ANY=1
  done
  if [ "$LOADED_ANY" -eq 0 ]; then
    echo "[!] images/ 目录下未发现 .tar/.tar.gz 离线镜像，将直接使用本机已有镜像"
  fi
else
  echo "[!] 未检测到 images/ 目录，将直接使用本机已有镜像"
fi

echo "[2/5] 检查并生成 .env ..."
if [ -f .env ]; then
  echo "      检测到已有 .env，跳过生成（如需重置请先备份删除）"
else
  AUTH_SECRET="$(head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n')"
  SSO_SECRET="$(head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n')"
  if [ -f deploy/.env.docker.example ]; then
    cp deploy/.env.docker.example .env
    sed -i "s|^AUTH_SECRET=.*|AUTH_SECRET=$AUTH_SECRET|" .env
    sed -i "s|^SSO_SECRET=.*|SSO_SECRET=$SSO_SECRET|" .env
    sed -i "s|^APP_PORT=.*|APP_PORT=$PORT|" .env
    sed -i "s|^CORS_ORIGINS=.*|CORS_ORIGINS=$CORS_ORIGINS|" .env
  else
    cat > .env <<EOF
POSTGRES_USER=bidguard
POSTGRES_PASSWORD=ChangeMe_2026_Str0ng!
POSTGRES_DB=bidguard
POSTGRES_PORT=15432
TZ=Asia/Shanghai
APP_PORT=$PORT
AUTH_SECRET=$AUTH_SECRET
SSO_SECRET=$SSO_SECRET
ADMIN_INITIAL_PASSWORD=BidGuard2026!
DEFAULT_TENANT_NAME=默认机构
MODEL_ENV=prod
ZHIPU_API_KEY=
PRIVATE_API_KEY=
STRICT_INNER_MODEL_ONLY=0
CORS_ORIGINS=$CORS_ORIGINS
LOG_LEVEL=INFO
DEBUG=1
SEED_DEMO_DATA=1
SHOW_DEMO_LOGIN=1
ENABLE_API_DOCS=0
BIDGUARD_F1_CONCURRENCY=8
BIDGUARD_F4_CONCURRENCY=4
BIDGUARD_OCR_THREADS=4
BIDGUARD_FORCE_ZERO_TOKEN=
EOF
  fi
  echo "      已生成 .env（已自动随机化 AUTH_SECRET/SSO_SECRET，请按需填写模型 Key 与密码）"
fi

mkdir -p data/pgdata data/redis-data data/app-data data/app-output

if [ "$PROD_MODE" -eq 1 ]; then
  [ -f docker-compose.prod.yml ] || { echo "[X] 缺少 docker-compose.prod.yml，无法启用 --prod"; exit 1; }
  echo "[3/5] 以生产安全覆写模式启动四容器（对外端口 $PORT）..."
  APP_PORT="$PORT" docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d --no-build
else
  echo "[3/5] 启动四容器（nginx + app + postgres16 + redis7，对外端口 $PORT）..."
  APP_PORT="$PORT" docker compose up -d --no-build
fi

echo "[4/5] 等待服务就绪（最多 120 秒，经 Nginx 入口探测 /api/health）..."
READY=0
for _ in $(seq 1 60); do
  if curl -fsS "http://127.0.0.1:$PORT/api/health" >/dev/null 2>&1; then
    READY=1
    break
  fi
  sleep 2
done
if [ "$READY" -ne 1 ]; then
  echo "[X] 健康探针超时，请排查：docker compose logs app nginx postgres"
  exit 1
fi

echo "[5/5] 冒烟验证..."
HEALTH_BODY="$(curl -fsS "http://127.0.0.1:$PORT/api/health" || true)"
echo "      /api/health -> $HEALTH_BODY"
case "$HEALTH_BODY" in
  *'"status":"ok"'*'"version":"'"$APP_VERSION"'"'*'"database":"ok"'*|*'"status":"ok"'*'"database":"ok"'*'"version":"'"$APP_VERSION"'"'*)
    echo "[OK] 智标（BidGuard-Agent v$APP_VERSION）部署成功"
    ;;
  *)
    echo "[!] 健康探针或版本校验异常（预期 version=$APP_VERSION），请检查 docker compose logs app"
    exit 1
    ;;
esac

echo ""
echo "======================================================"
echo "  安装完成！浏览器访问:  http://<服务器IP>:$PORT"
echo "  常用运维: ./ctl.sh status | logs | restart | backup"
echo "  数据目录: ./data（pgdata / redis-data / app-data / app-output，绑定挂载随目录迁移）"
echo "  卸载清理: ./uninstall.sh"
echo "======================================================"
