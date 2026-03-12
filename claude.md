# Cortex

Knowledge management system with 3D visualization.

## Key Files
- `server.py` — FastMCP server (Python, uvicorn, port 8080). Starlette-based with custom ApiRouter for REST endpoints.
- `viz.html` — Frontend visualization (Three.js point cloud with recursive drill-down clustering)
- `cortex.db` — SQLite database (entries, enrichments, bookmarks tables)

## Architecture
- Server uses FastMCP for MCP tools + custom ApiRouter class for /api/* and /viz routes
- Viz fetches from /api/export-viz, gets PCA-projected 3D coords + 16D semantic coords (cc field)
- Clustering uses k-means on 16D cc vectors for semantic coherence, display positions for label placement
- Enrichment pipeline uses OpenAI GPT-4o-mini for entity extraction + text-embedding-3-small for embeddings

## Restart
Kill existing server and restart:
```
pkill -f cortex_server; nohup python3 server.py &
```

## Tunnel
Cloudflared tunnel exposes at https://cortex.fahrenheitrequited.dev
