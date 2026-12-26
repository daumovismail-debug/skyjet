#!/bin/zsh
DIR="$(cd "$(dirname "$0")" && pwd)"
PID_FILE="$DIR/data/mac_agent.pid"
if [ -f "$PID_FILE" ]; then
  kill "$(cat "$PID_FILE")" 2>/dev/null || true
  rm -f "$PID_FILE"
  echo "SkyJet Mac Agent остановлен."
else
  echo "SkyJet Mac Agent не запущен."
fi
