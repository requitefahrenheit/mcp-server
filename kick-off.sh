#!/bin/bash
# Cortex (dual) server kick-off — jeremy (8080) + autonomous (8082)
# NOTE: does NOT touch cloudflared. Use ~/claude/rwx/kick-off.sh for tunnel.
source ~/claude/env.sh

pkill -f dual-server.py 2>/dev/null; sleep 1

nohup /home/jfischer/miniconda3/bin/python3 -u /home/jfischer/claude/mcp-server/dual-server.py \
  >> /home/jfischer/claude/mcp-server/cortex.log 2>&1 &
disown $!
echo "cortex-jeremy launched (PID $!)"

CORTEX_DB=/home/jfischer/cortex/autonomous.db CORTEX_PORT=8082 \
nohup /home/jfischer/miniconda3/bin/python3 -u /home/jfischer/claude/mcp-server/dual-server.py \
  >> /home/jfischer/claude/mcp-server/autonomous.log 2>&1 &
disown $!
echo "cortex-autonomous launched (PID $!)"

sleep 20
ss -tlnp | grep -E '8080|8082' && echo "cortex servers up" || echo "FAILED to start cortex"
