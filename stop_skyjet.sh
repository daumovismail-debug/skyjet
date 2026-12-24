#!/usr/bin/env bash
set -euo pipefail

DIR="$(cd "$(dirname "$0")" && pwd)"
PID_DIR="$DIR/data"

for f in server.pid tunnel.pid; do
  if [ -f "$PID_DIR/$f" ]; then
    kill "$(cat "$PID_DIR/$f")" 2>/dev/null || true
    rm -f "$PID_DIR/$f"
  fi
done
echo "SkyJet stopped."
