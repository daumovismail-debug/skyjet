#!/usr/bin/env bash
set -euo pipefail

DIR="$(cd "$(dirname "$0")" && pwd)"
PID_DIR="$DIR/data"
mkdir -p "$PID_DIR"

# Stop old instances if running
if [ -f "$PID_DIR/server.pid" ]; then
  kill "$(cat "$PID_DIR/server.pid")" 2>/dev/null || true
fi
if [ -f "$PID_DIR/tunnel.pid" ]; then
  kill "$(cat "$PID_DIR/tunnel.pid")" 2>/dev/null || true
fi

# Start SkyJet Python server detached
nohup python3 "$DIR/server.py" > "$PID_DIR/server.log" 2>&1 < /dev/null &
echo $! > "$PID_DIR/server.pid"

# Start public HTTPS tunnel detached
nohup ssh -o StrictHostKeyChecking=no -o ServerAliveInterval=30 -o ExitOnForwardFailure=yes \
  -R 80:localhost:8080 nokey@localhost.run > "$PID_DIR/tunnel.log" 2>&1 < /dev/null &
echo $! > "$PID_DIR/tunnel.pid"

# Wait up to 12 seconds for tunnel URL
URL=""
for _ in $(seq 1 24); do
  URL=$(grep -oE 'https://[a-zA-Z0-9.-]+\.lhr\.life' "$PID_DIR/tunnel.log" | tail -n 1 || true)
  if [ -n "$URL" ]; then
    break
  fi
  sleep 0.5
done

echo "LOCAL_URL=http://127.0.0.1:8080"
echo "PUBLIC_URL=$URL"
