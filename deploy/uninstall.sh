#!/usr/bin/env bash
# ==============================================================================
# BidGuard-Agent 卸载脚本（停止并移除四容器与网络；默认保留 ./data 数据目录与 .env）
# ==============================================================================
set -euo pipefail
cd "$(dirname "$0")"

echo "将停止并移除 BidGuard-Agent 四容器与容器网络（./data 数据目录与 .env 默认保留）。"
read -r -p "确认停止并移除容器? [y/N] " ans
case "${ans:-n}" in
  y|Y) docker compose down ;;
  *) echo "已取消"; exit 0 ;;
esac
echo "已卸载容器。如需彻底清除数据库与上传文件，请手动删除 ./data 目录（pgdata / redis-data / app-data / app-output 为全部业务数据）。"
