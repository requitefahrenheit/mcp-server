source ~/claude/env.sh
pkill -f cloudflared 2>/dev/null
pkill -f server.py 2>/dev/null
sleep 2
~/miniconda3/bin/python3 ~/claude/mcp-server/server.py > cortex.log 2>&1 &
sleep 15
~/cloudflared tunnel run cortex > tunnel.log 2>&1 &
sleep 5
curl -s https://cortex.fahrenheitrequited.dev/api/stats | python3 -m json.tool | head

