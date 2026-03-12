#!/bin/bash
set -euo pipefail

export PATH="$HOME/.npm-global/bin:$HOME/miniconda3/bin:/usr/local/bin:/usr/bin:/bin:$PATH"
DIR="$HOME/claude/mcp-server"
PROMPT="$DIR/heartbeat.md"
LOG="$DIR/heartbeat.log"
LOCK="$DIR/.heartbeat.lock"

if [ -f "$LOCK" ]; then
  LOCK_AGE=$(( $(date +%s) - $(stat -c %Y "$LOCK") ))
  if [ "$LOCK_AGE" -lt 540 ]; then
    echo "$(date -Iseconds) SKIP: previous run still active (${LOCK_AGE}s)" >> "$LOG"
    exit 0
  fi
  echo "$(date -Iseconds) STALE lock (${LOCK_AGE}s), removing" >> "$LOG"
fi
touch "$LOCK"

for port in 8080 8082; do
  if ! curl -sf "http://localhost:$port/api/stats" > /dev/null 2>&1; then
    echo "$(date -Iseconds) ERROR: server on port $port not responding" >> "$LOG"
    rm -f "$LOCK"
    exit 1
  fi
done

TIMESTAMP=$(date -Iseconds)
echo "--- activation $TIMESTAMP ---" >> "$LOG"

cd "$DIR"
/home/jfischer/.npm-global/bin/claude --print \
  --allowedTools "WebSearch,WebFetch,mcp__claude_ai_Autonomous__*,mcp__claude_ai_cortex__*" \
  --model claude-opus-4-20250514 \
  -p - <"$PROMPT" \
  >> "$LOG" 2>&1

echo "--- end $TIMESTAMP ---" >> "$LOG"
rm -f "$LOCK"
