#!/usr/bin/env bash
# ==============================================================================
# BidGuard-Agent 日常运维脚本
# 用法：./ctl.sh {status|logs [服务名]|restart|up|down|backup}
# ==============================================================================
set -euo pipefail
cd "$(dirname "$0")"

if [ -f .env ]; then
  set -a
  # shellcheck disable=SC1091
  . ./.env
  set +a
fi

CMD="${1:-status}"
case "$CMD" in
  status)
    docker compose ps
    ;;
  logs)
    docker compose logs -f --tail=100 "${2:-app}"
    ;;
  restart)
    docker compose restart "${2:-app}"
    ;;
  up)
    # v1.0.1：.env 为生产模式（DEBUG=0）时自动叠加 docker-compose.prod.yml，防误用普通模式拉起
    if [ -f docker-compose.prod.yml ] && grep -qE '^DEBUG=0($|[[:space:]])' .env 2>/dev/null; then
      docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d --no-build
    else
      docker compose up -d --no-build
    fi
    ;;
  down)
    docker compose down
    ;;
  backup)
    PG_USER="${POSTGRES_USER:-bidguard}"
    PG_DB="${POSTGRES_DB:-bidguard}"
    BK="backup_bidguard_$(date +%Y%m%d_%H%M%S).sql"
    docker compose exec -T postgres pg_dump -U "$PG_USER" "$PG_DB" > "$BK"
    echo "备份完成: $BK"
    echo "恢复命令: docker compose exec -T postgres psql -U $PG_USER $PG_DB < $BK"
    ;;
  *)
    echo "用法: ./ctl.sh {status|logs [app|nginx|postgres|redis]|restart [服务名]|up|down|backup}"
    exit 1
    ;;
esac
