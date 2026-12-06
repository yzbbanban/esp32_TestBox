#!/usr/bin/env bash
set -e
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"

ROOT_DIR="$(cd "$(dirname "$0")" && pwd)"
PYTHON_BIN="$ROOT_DIR/.venv/bin/python"

if [ ! -x "$PYTHON_BIN" ]; then
  PYTHON_BIN="python3"
fi

echo "=========================================="
echo "  ESP32 智能温控箱 2.0 一键启动脚本"
echo "=========================================="

cleanup() {
  echo ""
  echo "正在停止所有后台服务..."
  [ -n "$BACKEND_PID" ] && kill "$BACKEND_PID" 2>/dev/null || true
  [ -n "$FRONTEND_PID" ] && kill "$FRONTEND_PID" 2>/dev/null || true
  exit 0
}

trap cleanup INT TERM

echo "[1/2] 启动整合后端服务 (MQTT 1883 / WS 8765 / HTTP 8766)..."
"$PYTHON_BIN" "$ROOT_DIR/mqtt/server.py" &
BACKEND_PID=$!

sleep 1.5

echo "[2/2] 启动 Vue 暗黑科技风监控大屏..."
cd "$ROOT_DIR/dashboard/smart-box-dashboard"
npm run dev &
FRONTEND_PID=$!

echo ""
echo "✅ 服务已全部拉起！按 Ctrl+C 一键关闭。"
wait
