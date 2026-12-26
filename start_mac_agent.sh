#!/bin/zsh
set -e
DIR="$(cd "$(dirname "$0")" && pwd)"
PID_FILE="$DIR/data/mac_agent.pid"
LOG_FILE="$DIR/data/mac_agent.log"
mkdir -p "$DIR/data"

if [ -f "$PID_FILE" ] && kill -0 "$(cat "$PID_FILE")" 2>/dev/null; then
  echo "SkyJet Mac Agent уже работает (PID $(cat "$PID_FILE"))"
  exit 0
fi

nohup python3 "$DIR/mac_agent.py" > "$LOG_FILE" 2>&1 &
echo $! > "$PID_FILE"
echo "SkyJet Mac Agent запущен (PID $(cat "$PID_FILE")). Лог: $LOG_FILE"
