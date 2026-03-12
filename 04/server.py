"""
Cortex MCP Server
Persistent conversation memory for Claude with semantic search.

Run: python3 cortex_server.py
Listens on port 8080 (iptables redirects 80 → 8080)
Cloudflared tunnel provides HTTPS endpoint for Claude.ai
Viz available at /viz (or https://cortex.fahrenheitrequited.dev/viz)
"""

import json
import sqlite3
import os
import time
import numpy as np
from datetime import datetime, timezone
from typing import Optional, List
from contextlib import asynccontextmanager

from mcp.server.fastmcp import FastMCP
from pydantic import BaseModel, Field, ConfigDict
from sentence_transformers import SentenceTransformer

# === Config ===

DB_PATH = os.path.expanduser("~/cortex/cortex.db")
PORT = 8080
EMBED_MODEL = "all-MiniLM-L6-v2"
EMBED_DIM = 384
VIZ_HTML_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "cortex_viz_premium.html")

# === Global model reference (set in lifespan) ===

_model = None

# === Database ===

def init_db():
    """Initialize SQLite database with entries table and embeddings column."""
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS entries (
            id TEXT PRIMARY KEY,
            timestamp TEXT NOT NULL,
            content TEXT NOT NULL,
            tags TEXT NOT NULL DEFAULT '[]',
            source TEXT NOT NULL DEFAULT 'unknown'
        )
    """)
    # Add embedding column if it doesn't exist
    cols = [row[1] for row in conn.execute("PRAGMA table_info(entries)").fetchall()]
    if "embedding" not in cols:
        conn.execute("ALTER TABLE entries ADD COLUMN embedding BLOB")

    conn.execute("""
        CREATE VIRTUAL TABLE IF NOT EXISTS entries_fts
        USING fts5(content, tags, source)
    """)
    # Rebuild FTS if empty but entries exist
    count = conn.execute("SELECT COUNT(*) FROM entries").fetchone()[0]
    fts_count = conn.execute("SELECT COUNT(*) FROM entries_fts").fetchone()[0]
    if count > 0 and fts_count == 0:
        _rebuild_fts(conn)
    conn.commit()
    conn.close()

def _rebuild_fts(conn):
    """Rebuild FTS index from entries table."""
    conn.execute("DELETE FROM entries_fts")
    conn.execute("""
        INSERT INTO entries_fts(rowid, content, tags, source)
        SELECT rowid, content, tags, source FROM entries
    """)

def get_db():
    """Get a database connection."""
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def gen_id():
    """Generate a unique ID."""
    import random
    t = int(time.time() * 1000)
    r = random.randint(0, 99999)
    return f"{t:x}-{r:05x}"

# === Embedding helpers ===

def embed_text(text):
    """Encode text to a 384-dim float32 vector, returned as bytes."""
    global _model
    vec = _model.encode(text, normalize_embeddings=True)
    return vec.astype(np.float32).tobytes()

def bytes_to_vec(b):
    """Convert stored bytes back to numpy array."""
    return np.frombuffer(b, dtype=np.float32)

def cosine_sim(a, b):
    """Cosine similarity between two vectors. Pre-normalized so just dot product."""
    return float(np.dot(a, b))

def backfill_embeddings():
    """Embed any entries that don't have embeddings yet."""
    global _model
    conn = get_db()
    rows = conn.execute("SELECT id, content FROM entries WHERE embedding IS NULL").fetchall()
    if not rows:
        conn.close()
        return 0
    count = 0
    for row in rows:
        blob = embed_text(row["content"])
        conn.execute("UPDATE entries SET embedding = ? WHERE id = ?", (blob, row["id"]))
        count += 1
    conn.commit()
    conn.close()
    return count

# === Input Models ===

class StoreInput(BaseModel):
    """Input for storing a new entry."""
    model_config = ConfigDict(str_strip_whitespace=True, extra='forbid')
    content: str = Field(..., description="The text content to store", min_length=1)
    tags: List[str] = Field(default_factory=list, description="Tags for categorization, e.g. ['mcp', 'architecture', 'bugfix']")
    source: str = Field(default="unknown", description="Source thread or context description, e.g. 'Thread: MCP server design'")

class SearchInput(BaseModel):
    """Input for searching entries."""
    model_config = ConfigDict(str_strip_whitespace=True, extra='forbid')
    query: str = Field(..., description="Search query — matches against content, tags, and source", min_length=1)
    limit: int = Field(default=10, description="Max results to return", ge=1, le=100)

class SemanticSearchInput(BaseModel):
    """Input for semantic search."""
    model_config = ConfigDict(str_strip_whitespace=True, extra='forbid')
    query: str = Field(..., description="Natural language query — finds entries by meaning, not just keywords", min_length=1)
    limit: int = Field(default=5, description="Max results to return", ge=1, le=50)
    threshold: float = Field(default=0.3, description="Minimum similarity score (0-1). Lower = more results, higher = stricter matches", ge=0.0, le=1.0)

class ListInput(BaseModel):
    """Input for listing entries."""
    model_config = ConfigDict(extra='forbid')
    limit: int = Field(default=20, description="Max entries to return", ge=1, le=100)
    offset: int = Field(default=0, description="Skip this many entries (for pagination)", ge=0)
    tag: Optional[str] = Field(default=None, description="Filter by tag")

class DeleteInput(BaseModel):
    """Input for deleting an entry."""
    model_config = ConfigDict(str_strip_whitespace=True, extra='forbid')
    entry_id: str = Field(..., description="ID of the entry to delete")

class GetInput(BaseModel):
    """Input for getting a single entry."""
    model_config = ConfigDict(str_strip_whitespace=True, extra='forbid')
    entry_id: str = Field(..., description="ID of the entry to retrieve")

class TagUpdateInput(BaseModel):
    """Input for updating tags on an entry."""
    model_config = ConfigDict(str_strip_whitespace=True, extra='forbid')
    entry_id: str = Field(..., description="ID of the entry to update")
    tags: List[str] = Field(..., description="New tags list (replaces existing)")

# === Server ===

@asynccontextmanager
async def app_lifespan(server):
    """Initialize database and load embedding model on startup."""
    global _model
    print("Loading embedding model...")
    _model = SentenceTransformer(EMBED_MODEL)
    print(f"Model loaded: {EMBED_MODEL} ({EMBED_DIM}d)")

    init_db()

    # Backfill any entries missing embeddings
    n = backfill_embeddings()
    if n > 0:
        print(f"Backfilled embeddings for {n} entries")

    yield {}

mcp = FastMCP(
    "cortex_mcp",
    lifespan=app_lifespan,
)

# === Tools ===

@mcp.tool(
    name="cortex_store",
    annotations={
        "title": "Store Entry",
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": False,
        "openWorldHint": False,
    }
)
async def cortex_store(params: StoreInput) -> str:
    """Store a new entry in Cortex. Use this to save conversation summaries,
    insights, decisions, code snippets, or any information worth remembering.
    Content should be substantive — extract the signal, not the noise.

    Args:
        params: StoreInput with content, tags, and source fields.

    Returns:
        JSON with the created entry's id, timestamp, and confirmation.
    """
    entry_id = gen_id()
    now = datetime.now(timezone.utc).isoformat()
    tags_json = json.dumps([t.lower().strip() for t in params.tags])
    embedding_blob = embed_text(params.content)

    conn = get_db()
    try:
        conn.execute(
            "INSERT INTO entries (id, timestamp, content, tags, source, embedding) VALUES (?, ?, ?, ?, ?, ?)",
            (entry_id, now, params.content, tags_json, params.source, embedding_blob)
        )
        conn.execute(
            "INSERT INTO entries_fts(rowid, content, tags, source) SELECT rowid, content, tags, source FROM entries WHERE id = ?",
            (entry_id,)
        )
        conn.commit()
        preview = params.content[:80].replace("\n", " ")
        print(f"[STORE] {entry_id}  [{', '.join(json.loads(tags_json))}]  {preview}...")
        return json.dumps({
            "status": "stored",
            "id": entry_id,
            "timestamp": now,
            "tags": json.loads(tags_json),
            "content_preview": params.content[:100] + ("..." if len(params.content) > 100 else ""),
            "bytes": len(params.content.encode('utf-8')),
            "embedded": True
        }, indent=2)
    except Exception as e:
        return json.dumps({"error": f"Failed to store: {str(e)}"})
    finally:
        conn.close()


@mcp.tool(
    name="cortex_search",
    annotations={
        "title": "Full-Text Search",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    }
)
async def cortex_search(params: SearchInput) -> str:
    """Full-text keyword search across all Cortex entries. Searches content, tags, and source fields.
    Returns entries ranked by relevance. Use cortex_semantic_search for meaning-based queries.

    Args:
        params: SearchInput with query string and optional limit.

    Returns:
        JSON array of matching entries with id, timestamp, content preview, tags, source.
    """
    conn = get_db()
    try:
        rows = conn.execute("""
            SELECT e.id, e.timestamp, e.content, e.tags, e.source,
                   rank
            FROM entries_fts fts
            JOIN entries e ON e.rowid = fts.rowid
            WHERE entries_fts MATCH ?
            ORDER BY rank
            LIMIT ?
        """, (params.query, params.limit)).fetchall()

        results = []
        for row in rows:
            results.append({
                "id": row["id"],
                "timestamp": row["timestamp"],
                "content": row["content"],
                "tags": json.loads(row["tags"]),
                "source": row["source"],
            })

        print(f"[SEARCH] query='{params.query}' hits={len(results)}")
        return json.dumps({
            "query": params.query,
            "count": len(results),
            "results": results
        }, indent=2)
    except Exception as e:
        print(f"[SEARCH] FAIL query='{params.query}' err={e}")
        return json.dumps({"error": f"Search failed: {str(e)}", "query": params.query})
    finally:
        conn.close()


@mcp.tool(
    name="cortex_semantic_search",
    annotations={
        "title": "Semantic Search",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    }
)
async def cortex_semantic_search(params: SemanticSearchInput) -> str:
    """Search Cortex entries by meaning using vector embeddings.
    Unlike full-text search, this finds conceptually related entries even if
    they don't share keywords. Use for questions like 'what do I know about
    translation quality' or 'anything related to deployment issues'.

    Args:
        params: SemanticSearchInput with natural language query, limit, and similarity threshold.

    Returns:
        JSON array of matching entries ranked by semantic similarity, with scores.
    """
    query_vec = bytes_to_vec(embed_text(params.query))

    conn = get_db()
    try:
        rows = conn.execute(
            "SELECT id, timestamp, content, tags, source, embedding FROM entries WHERE embedding IS NOT NULL"
        ).fetchall()

        scored = []
        for row in rows:
            entry_vec = bytes_to_vec(row["embedding"])
            score = cosine_sim(query_vec, entry_vec)
            if score >= params.threshold:
                scored.append({
                    "id": row["id"],
                    "timestamp": row["timestamp"],
                    "content": row["content"],
                    "tags": json.loads(row["tags"]),
                    "source": row["source"],
                    "similarity": round(score, 4),
                })

        scored.sort(key=lambda x: x["similarity"], reverse=True)
        results = scored[:params.limit]

        top_score = results[0]["similarity"] if results else 0
        print(f"[SEMANTIC] query='{params.query}' hits={len(results)}/{len(rows)} top={top_score:.3f}")

        return json.dumps({
            "query": params.query,
            "count": len(results),
            "total_entries_searched": len(rows),
            "threshold": params.threshold,
            "results": results
        }, indent=2)
    except Exception as e:
        return json.dumps({"error": f"Semantic search failed: {str(e)}", "query": params.query})
    finally:
        conn.close()


@mcp.tool(
    name="cortex_list",
    annotations={
        "title": "List Entries",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    }
)
async def cortex_list(params: ListInput) -> str:
    """List Cortex entries in reverse chronological order. Supports pagination and tag filtering.

    Args:
        params: ListInput with limit, offset, and optional tag filter.

    Returns:
        JSON with entries array, total count, and pagination info.
    """
    conn = get_db()
    try:
        if params.tag:
            rows = conn.execute("""
                SELECT id, timestamp, content, tags, source
                FROM entries
                WHERE tags LIKE ?
                ORDER BY timestamp DESC
                LIMIT ? OFFSET ?
            """, (f'%"{params.tag.lower()}"%', params.limit, params.offset)).fetchall()
            total = conn.execute(
                "SELECT COUNT(*) FROM entries WHERE tags LIKE ?",
                (f'%"{params.tag.lower()}"%',)
            ).fetchone()[0]
        else:
            rows = conn.execute("""
                SELECT id, timestamp, content, tags, source
                FROM entries
                ORDER BY timestamp DESC
                LIMIT ? OFFSET ?
            """, (params.limit, params.offset)).fetchall()
            total = conn.execute("SELECT COUNT(*) FROM entries").fetchone()[0]

        entries = []
        for row in rows:
            entries.append({
                "id": row["id"],
                "timestamp": row["timestamp"],
                "content": row["content"],
                "tags": json.loads(row["tags"]),
                "source": row["source"],
            })

        return json.dumps({
            "total": total,
            "count": len(entries),
            "offset": params.offset,
            "has_more": total > params.offset + len(entries),
            "entries": entries
        }, indent=2)
    except Exception as e:
        return json.dumps({"error": f"List failed: {str(e)}"})
    finally:
        conn.close()


@mcp.tool(
    name="cortex_get",
    annotations={
        "title": "Get Entry",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    }
)
async def cortex_get(params: GetInput) -> str:
    """Retrieve a single entry by ID.

    Args:
        params: GetInput with entry_id.

    Returns:
        JSON with the full entry, or error if not found.
    """
    conn = get_db()
    try:
        row = conn.execute(
            "SELECT id, timestamp, content, tags, source FROM entries WHERE id = ?",
            (params.entry_id,)
        ).fetchone()
        if not row:
            return json.dumps({"error": f"Entry {params.entry_id} not found"})
        return json.dumps({
            "id": row["id"],
            "timestamp": row["timestamp"],
            "content": row["content"],
            "tags": json.loads(row["tags"]),
            "source": row["source"],
        }, indent=2)
    finally:
        conn.close()


@mcp.tool(
    name="cortex_delete",
    annotations={
        "title": "Delete Entry",
        "readOnlyHint": False,
        "destructiveHint": True,
        "idempotentHint": True,
        "openWorldHint": False,
    }
)
async def cortex_delete(params: DeleteInput) -> str:
    """Delete an entry from Cortex by ID. This is permanent.

    Args:
        params: DeleteInput with entry_id.

    Returns:
        JSON confirmation or error if not found.
    """
    conn = get_db()
    try:
        row = conn.execute("SELECT rowid, id FROM entries WHERE id = ?", (params.entry_id,)).fetchone()
        if not row:
            return json.dumps({"error": f"Entry {params.entry_id} not found"})
        conn.execute("DELETE FROM entries_fts WHERE rowid = ?", (row["rowid"],))
        conn.execute("DELETE FROM entries WHERE id = ?", (params.entry_id,))
        conn.commit()
        print(f"[DELETE] {params.entry_id}")
        return json.dumps({"status": "deleted", "id": params.entry_id})
    except Exception as e:
        return json.dumps({"error": f"Delete failed: {str(e)}"})
    finally:
        conn.close()


@mcp.tool(
    name="cortex_update_tags",
    annotations={
        "title": "Update Tags",
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    }
)
async def cortex_update_tags(params: TagUpdateInput) -> str:
    """Update the tags on an existing entry. Replaces all existing tags.

    Args:
        params: TagUpdateInput with entry_id and new tags list.

    Returns:
        JSON confirmation with updated tags.
    """
    conn = get_db()
    try:
        row = conn.execute("SELECT rowid, id FROM entries WHERE id = ?", (params.entry_id,)).fetchone()
        if not row:
            return json.dumps({"error": f"Entry {params.entry_id} not found"})
        tags_json = json.dumps([t.lower().strip() for t in params.tags])
        conn.execute("UPDATE entries SET tags = ? WHERE id = ?", (tags_json, params.entry_id))
        conn.execute("DELETE FROM entries_fts WHERE rowid = ?", (row["rowid"],))
        conn.execute("""
            INSERT INTO entries_fts(rowid, content, tags, source)
            SELECT rowid, content, tags, source FROM entries WHERE id = ?
        """, (params.entry_id,))
        conn.commit()
        return json.dumps({"status": "updated", "id": params.entry_id, "tags": json.loads(tags_json)})
    except Exception as e:
        return json.dumps({"error": f"Update failed: {str(e)}"})
    finally:
        conn.close()


@mcp.tool(
    name="cortex_export",
    annotations={
        "title": "Export All Entries",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    }
)
async def cortex_export() -> str:
    """Export all Cortex entries as JSON. Use for backups or migration.

    Returns:
        JSON with all entries and metadata (count, total bytes).
    """
    conn = get_db()
    try:
        rows = conn.execute(
            "SELECT id, timestamp, content, tags, source FROM entries ORDER BY timestamp DESC"
        ).fetchall()
        entries = []
        total_bytes = 0
        for row in rows:
            entry = {
                "id": row["id"],
                "timestamp": row["timestamp"],
                "content": row["content"],
                "tags": json.loads(row["tags"]),
                "source": row["source"],
            }
            total_bytes += len(row["content"].encode('utf-8'))
            entries.append(entry)

        return json.dumps({
            "exported_at": datetime.now(timezone.utc).isoformat(),
            "count": len(entries),
            "total_bytes": total_bytes,
            "entries": entries
        }, indent=2)
    finally:
        conn.close()


@mcp.tool(
    name="cortex_stats",
    annotations={
        "title": "Storage Stats",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    }
)
async def cortex_stats() -> str:
    """Get Cortex storage statistics: entry count, total size, all tags, date range.

    Returns:
        JSON with storage statistics.
    """
    conn = get_db()
    try:
        total = conn.execute("SELECT COUNT(*) FROM entries").fetchone()[0]
        if total == 0:
            return json.dumps({"count": 0, "message": "Cortex is empty"})

        rows = conn.execute("SELECT content, tags, timestamp FROM entries ORDER BY timestamp").fetchall()
        embedded = conn.execute("SELECT COUNT(*) FROM entries WHERE embedding IS NOT NULL").fetchone()[0]
        total_bytes = sum(len(r["content"].encode('utf-8')) for r in rows)
        all_tags = set()
        for r in rows:
            for t in json.loads(r["tags"]):
                all_tags.add(t)

        oldest = rows[0]["timestamp"]
        newest = rows[-1]["timestamp"]
        db_size = os.path.getsize(DB_PATH) if os.path.exists(DB_PATH) else 0

        return json.dumps({
            "entries": total,
            "embedded": embedded,
            "content_bytes": total_bytes,
            "content_kb": round(total_bytes / 1024, 1),
            "db_file_bytes": db_size,
            "db_file_kb": round(db_size / 1024, 1),
            "tags": sorted(all_tags),
            "tag_count": len(all_tags),
            "oldest_entry": oldest,
            "newest_entry": newest,
            "model": EMBED_MODEL,
            "embedding_dim": EMBED_DIM,
        }, indent=2)
    finally:
        conn.close()


# === ASGI Middleware ===

class HostRewriteMiddleware:
    """Rewrite Host header so FastMCP's transport security accepts proxied requests."""
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] in ("http", "websocket"):
            new_headers = []
            for k, v in scope.get("headers", []):
                if k == b"host":
                    new_headers.append((k, b"localhost:8080"))
                else:
                    new_headers.append((k, v))
            scope["headers"] = new_headers
        await self.app(scope, receive, send)


# === Entry Point ===

if __name__ == "__main__":
    print(f"Starting Cortex MCP server on port {PORT}")
    print(f"Database: {DB_PATH}")
    print(f"Embedding model: {EMBED_MODEL} ({EMBED_DIM}d)")
    print()

    # Load model and init DB directly
    print("Loading embedding model...")
    _model = SentenceTransformer(EMBED_MODEL)
    print(f"Model loaded: {EMBED_MODEL} ({EMBED_DIM}d)")
    init_db()
    n = backfill_embeddings()
    if n > 0:
        print(f"Backfilled embeddings for {n} entries")

    # Check for viz HTML
    if os.path.exists(VIZ_HTML_PATH):
        print(f"Viz HTML: {VIZ_HTML_PATH}")
    else:
        print(f"WARNING: Viz HTML not found at {VIZ_HTML_PATH} — /viz route will return 404")
    print()

    import uvicorn
    from starlette.responses import JSONResponse, HTMLResponse
    from starlette.requests import Request

    # --- REST API handlers ---

    def cors_response(data, status_code=200):
        """JSONResponse with CORS headers."""
        resp = JSONResponse(data, status_code=status_code)
        resp.headers["Access-Control-Allow-Origin"] = "*"
        resp.headers["Access-Control-Allow-Methods"] = "GET, OPTIONS"
        resp.headers["Access-Control-Allow-Headers"] = "*"
        return resp

    async def serve_viz(request: Request):
        """Serve the Cortex premium visualization HTML.
        Rewrites the default server URL so the viz auto-connects to this server."""
        if not os.path.exists(VIZ_HTML_PATH):
            return HTMLResponse(
                "<h1>Viz not found</h1><p>Place <code>cortex_viz_premium.html</code> next to <code>cortex_server.py</code></p>",
                status_code=404
            )
        with open(VIZ_HTML_PATH, "r") as f:
            html = f.read()
        # Rewrite the default server URL so viz auto-connects to same origin
        resp = HTMLResponse(html)
        resp.headers["Cache-Control"] = "no-cache"
        return resp

    async def api_semantic(request: Request):
        if request.method == "OPTIONS":
            return cors_response({})
        q = request.query_params.get("q", "")
        limit = int(request.query_params.get("limit", "10"))
        threshold = float(request.query_params.get("threshold", "0.3"))
        if not q:
            return cors_response({"error": "Missing ?q= parameter"}, 400)

        query_vec = bytes_to_vec(embed_text(q))
        conn = get_db()
        rows = conn.execute(
            "SELECT id, timestamp, content, tags, source, embedding FROM entries WHERE embedding IS NOT NULL"
        ).fetchall()
        conn.close()

        scored = []
        for row in rows:
            entry_vec = bytes_to_vec(row["embedding"])
            score = cosine_sim(query_vec, entry_vec)
            if score >= threshold:
                scored.append({
                    "id": row["id"],
                    "timestamp": row["timestamp"],
                    "content": row["content"],
                    "tags": json.loads(row["tags"]),
                    "source": row["source"],
                    "similarity": round(score, 4),
                })
        scored.sort(key=lambda x: x["similarity"], reverse=True)
        return cors_response({"query": q, "count": len(scored[:limit]), "results": scored[:limit]})

    async def api_search(request: Request):
        q = request.query_params.get("q", "")
        limit = int(request.query_params.get("limit", "10"))
        if not q:
            return cors_response({"error": "Missing ?q= parameter"}, 400)

        conn = get_db()
        try:
            rows = conn.execute("""
                SELECT e.id, e.timestamp, e.content, e.tags, e.source
                FROM entries_fts fts JOIN entries e ON e.rowid = fts.rowid
                WHERE entries_fts MATCH ? ORDER BY rank LIMIT ?
            """, (q, limit)).fetchall()
            results = [{"id": r["id"], "timestamp": r["timestamp"], "content": r["content"],
                        "tags": json.loads(r["tags"]), "source": r["source"]} for r in rows]
            return cors_response({"query": q, "count": len(results), "results": results})
        except Exception as e:
            return cors_response({"error": str(e)}, 500)
        finally:
            conn.close()

    async def api_list(request: Request):
        limit = int(request.query_params.get("limit", "20"))
        offset = int(request.query_params.get("offset", "0"))
        tag = request.query_params.get("tag")

        conn = get_db()
        if tag:
            rows = conn.execute("SELECT id, timestamp, content, tags, source FROM entries WHERE tags LIKE ? ORDER BY timestamp DESC LIMIT ? OFFSET ?",
                                (f'%"{tag.lower()}"%', limit, offset)).fetchall()
            total = conn.execute("SELECT COUNT(*) FROM entries WHERE tags LIKE ?", (f'%"{tag.lower()}"%',)).fetchone()[0]
        else:
            rows = conn.execute("SELECT id, timestamp, content, tags, source FROM entries ORDER BY timestamp DESC LIMIT ? OFFSET ?",
                                (limit, offset)).fetchall()
            total = conn.execute("SELECT COUNT(*) FROM entries").fetchone()[0]
        conn.close()

        entries = [{"id": r["id"], "timestamp": r["timestamp"], "content": r["content"],
                    "tags": json.loads(r["tags"]), "source": r["source"]} for r in rows]
        return cors_response({"total": total, "count": len(entries), "entries": entries})

    async def api_stats(request: Request):
        conn = get_db()
        total = conn.execute("SELECT COUNT(*) FROM entries").fetchone()[0]
        if total == 0:
            conn.close()
            return cors_response({"entries": 0})
        embedded = conn.execute("SELECT COUNT(*) FROM entries WHERE embedding IS NOT NULL").fetchone()[0]
        rows = conn.execute("SELECT content, tags, timestamp FROM entries ORDER BY timestamp").fetchall()
        total_bytes = sum(len(r["content"].encode("utf-8")) for r in rows)
        all_tags = set()
        for r in rows:
            for t in json.loads(r["tags"]):
                all_tags.add(t)
        conn.close()
        db_size = os.path.getsize(DB_PATH) if os.path.exists(DB_PATH) else 0
        return cors_response({"entries": total, "embedded": embedded, "content_bytes": total_bytes,
                             "db_bytes": db_size, "tags": sorted(all_tags), "oldest": rows[0]["timestamp"],
                             "newest": rows[-1]["timestamp"]})

    async def api_export_viz(request: Request):
        """Export entries with PCA-projected 3D coordinates for visualization."""
        conn = get_db()
        rows = conn.execute(
            "SELECT id, timestamp, content, tags, source, embedding FROM entries WHERE embedding IS NOT NULL ORDER BY timestamp"
        ).fetchall()
        conn.close()

        if len(rows) < 2:
            return cors_response({"error": "Need at least 2 embedded entries for projection", "count": len(rows)})

        # Extract embeddings matrix
        ids = []
        entries = []
        vecs = []
        for r in rows:
            ids.append(r["id"])
            entries.append({
                "id": r["id"],
                "timestamp": r["timestamp"],
                "content": r["content"],
                "tags": json.loads(r["tags"]),
                "source": r["source"],
            })
            vecs.append(np.frombuffer(r["embedding"], dtype=np.float32))

        mat = np.stack(vecs)

        # PCA → 3D
        mean = mat.mean(axis=0)
        centered = mat - mean
        _, _, Vt = np.linalg.svd(centered, full_matrices=False)
        projected = centered @ Vt[:3].T

        # Normalize to [-1, 1] range for three.js
        maxval = np.abs(projected).max()
        if maxval > 0:
            projected = projected / maxval

        # Attach coordinates to entries
        for i, entry in enumerate(entries):
            entry["x"] = round(float(projected[i, 0]), 4)
            entry["y"] = round(float(projected[i, 1]), 4)
            entry["z"] = round(float(projected[i, 2]), 4)

        # Collect all unique tags for color mapping
        all_tags = set()
        for e in entries:
            for t in e["tags"]:
                all_tags.add(t)

        return cors_response({
            "count": len(entries),
            "projection": "pca",
            "dimensions": 3,
            "tags": sorted(all_tags),
            "entries": entries,
        })

    # --- Build combined app ---
    # Middleware intercepts /api/* and /viz routes, passes everything else to MCP.

    mcp_app = HostRewriteMiddleware(mcp.streamable_http_app())

    class ApiRouter:
        """Route /api/* and /viz to handlers, everything else to MCP."""
        def __init__(self, mcp_app):
            self.mcp_app = mcp_app
            self.routes = {
                "/api/semantic": api_semantic,
                "/api/search": api_search,
                "/api/list": api_list,
                "/api/stats": api_stats,
                "/api/export-viz": api_export_viz,
                "/viz": serve_viz,
            }

        async def __call__(self, scope, receive, send):
            if scope["type"] == "lifespan":
                await self.mcp_app(scope, receive, send)
                return
            if scope["type"] == "http":
                path = scope.get("path", "")
                # Handle CORS preflight for all /api/ routes
                if path.startswith("/api/"):
                    headers_raw = dict(scope.get("headers", []))
                    method = scope.get("method", "GET")
                    if method == "OPTIONS":
                        response = cors_response({})
                        await response(scope, receive, send)
                        return
                if path in self.routes:
                    request = Request(scope, receive)
                    response = await self.routes[path](request)
                    await response(scope, receive, send)
                    return
            await self.mcp_app(scope, receive, send)

    app = ApiRouter(mcp_app)
    uvicorn.run(app, host="0.0.0.0", port=PORT)
