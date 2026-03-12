#!/usr/bin/env python3
"""
cortex_ingest_chatgpt.py — Ingest ChatGPT export into Cortex

Treats the entire export as one document: a long transcript of exchanges
between two entities. Flattens all conversations chronologically, chunks
into overlapping windows, auto-tags, embeds, writes to Cortex.

PROVENANCE CONVENTION (source field):
    external:chatgpt    — imported from ChatGPT conversations
    external:document   — ingested from PDF/doc/text file
    external:molly      — Molly corpus
    claude:auto         — auto-saved during Claude interactions
    claude:manual       — explicitly stored via cortex_store

    Filter: source LIKE 'external:%' vs source LIKE 'claude:%'

Usage:
    python3 cortex_ingest_chatgpt.py conversations.json [--dry-run] [--verbose]
"""

import json
import sqlite3
import os
import sys
import time
import argparse
import numpy as np
from datetime import datetime, timezone


# === Parse ChatGPT export ===

def flatten_messages(mapping):
    """Walk ChatGPT's message tree, return flat list of {role, content, timestamp}."""
    if not mapping:
        return []

    children_of = {}
    for nid, node in mapping.items():
        parent = node.get("parent")
        if parent:
            children_of.setdefault(parent, []).append(nid)

    roots = [nid for nid, node in mapping.items()
             if not node.get("parent") or node["parent"] not in mapping]

    messages = []
    visited = set()

    def walk(node_id):
        if node_id in visited or node_id not in mapping:
            return
        visited.add(node_id)
        node = mapping[node_id]
        msg = node.get("message")
        if msg and msg.get("content") and msg["content"].get("parts"):
            role = msg.get("author", {}).get("role", "unknown")
            text_parts = [p for p in msg["content"]["parts"] if isinstance(p, str)]
            text = "\n".join(text_parts).strip()
            if text and role in ("user", "assistant"):
                messages.append({
                    "role": role,
                    "content": text,
                    "timestamp": msg.get("create_time"),
                })
        for child_id in children_of.get(node_id, []):
            walk(child_id)

    for root in roots:
        walk(root)
    return messages


def extract_all_messages(conversations):
    """Flatten all conversations into one chronological stream."""
    all_msgs = []
    for convo in conversations:
        title = convo.get("title", "Untitled")
        messages = flatten_messages(convo.get("mapping", {}))
        if not messages:
            continue
        # Separator so chunks don't silently blend conversations
        all_msgs.append({
            "role": "separator",
            "content": f"--- {title} ---",
            "timestamp": messages[0].get("timestamp"),
        })
        all_msgs.extend(messages)

    all_msgs.sort(key=lambda m: m.get("timestamp") or 0)
    return all_msgs


def chunk_messages(messages, chunk_size=4, overlap=2, min_content=50):
    """Chunk message stream into overlapping windows."""
    chunks = []
    step = max(1, chunk_size - overlap)

    for i in range(0, len(messages), step):
        window = messages[i:i + chunk_size]
        if not window:
            break

        lines = []
        for msg in window:
            if msg["role"] == "separator":
                lines.append(msg["content"])
            else:
                prefix = "USER" if msg["role"] == "user" else "ASSISTANT"
                lines.append(f"[{prefix}]: {msg['content']}")
        text = "\n\n".join(lines)

        if len(text) < min_content:
            continue
        if len(text) > 4000:
            text = text[:4000] + "\n[...truncated]"

        ts = None
        for msg in window:
            if msg.get("timestamp"):
                ts = datetime.fromtimestamp(msg["timestamp"], tz=timezone.utc).isoformat()
                break
        if not ts:
            ts = datetime.now(timezone.utc).isoformat()

        chunks.append({"content": text, "timestamp": ts})

    return chunks


# === Auto-tagging ===

TAG_RULES = [
    (["shader", "glsl", "webgl", "shadertoy", "raymarching", "sdf"], "graphics"),
    (["python", "pip", "conda", "numpy", "pandas"], "python"),
    (["javascript", "react", "html", "css", "node", "npm"], "web"),
    (["rust", "cargo", "crate"], "rust"),
    (["mcp", "cortex", "fastmcp", "cloudflare"], "infrastructure"),
    (["translation", "mt ", "bleu", "metricx", "sentinel"], "mt-evaluation"),
    (["hugging face", "transformer", "bert", "fine-tun"], "ml"),
    (["prime", "primality", "trichotomy", "ring", "polynomial"], "math"),
    (["centos", "linux", "bash", "ssh", "systemd"], "devops"),
    (["sqlite", "database", "sql", "fts5"], "database"),
    (["consciousness", "awareness", "selfhood", "introspection"], "philosophy"),
    (["docker", "container", "podman"], "containers"),
    (["git", "github", "commit", "branch"], "git"),
    (["api", "rest", "endpoint", "http"], "api"),
]

def auto_tag(content):
    lower = content.lower()
    return sorted({tag for keywords, tag in TAG_RULES if any(kw in lower for kw in keywords)})


# === Database ===

def gen_id():
    import random
    t = int(time.time() * 1000)
    r = random.randint(0, 99999)
    return f"{t:x}-{r:05x}"


def ensure_schema(conn):
    cols = [row[1] for row in conn.execute("PRAGMA table_info(entries)").fetchall()]
    for col, sql in {
        "embedding": "ALTER TABLE entries ADD COLUMN embedding BLOB",
        "session_id": "ALTER TABLE entries ADD COLUMN session_id TEXT",
        "sequence": "ALTER TABLE entries ADD COLUMN sequence INTEGER",
        "doc_id": "ALTER TABLE entries ADD COLUMN doc_id TEXT",
        "chunk_index": "ALTER TABLE entries ADD COLUMN chunk_index INTEGER",
        "access_count": "ALTER TABLE entries ADD COLUMN access_count INTEGER NOT NULL DEFAULT 0",
        "last_accessed": "ALTER TABLE entries ADD COLUMN last_accessed TEXT",
        "model_version": "ALTER TABLE entries ADD COLUMN model_version TEXT",
    }.items():
        if col not in cols:
            try:
                conn.execute(sql)
            except:
                pass
    conn.execute("CREATE VIRTUAL TABLE IF NOT EXISTS entries_fts USING fts5(content, tags, source)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_entries_timestamp ON entries(timestamp)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_entries_doc ON entries(doc_id, chunk_index)")
    conn.commit()


# === Main ===

def main():
    parser = argparse.ArgumentParser(description="Ingest ChatGPT export into Cortex")
    parser.add_argument("input_file", help="Path to conversations.json")
    parser.add_argument("--db", default=os.path.expanduser("~/cortex/cortex.db"))
    parser.add_argument("--chunk-size", type=int, default=4)
    parser.add_argument("--chunk-overlap", type=int, default=2)
    parser.add_argument("--batch-size", type=int, default=32)
    parser.add_argument("--min-content", type=int, default=50)
    parser.add_argument("--tag", default="chatgpt-import")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--max-convos", type=int, default=None)
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()

    # Load
    print(f"Loading {args.input_file}...")
    with open(args.input_file, 'r', encoding='utf-8') as f:
        data = json.load(f)

    if isinstance(data, dict):
        conversations = data.get("conversations", data.get("items", []))
    elif isinstance(data, list):
        conversations = data
    else:
        print("ERROR: unexpected format"); sys.exit(1)

    conversations.sort(key=lambda c: c.get("create_time") or 0)
    print(f"Found {len(conversations)} conversations")

    if args.max_convos:
        conversations = conversations[:args.max_convos]
        print(f"  (limited to {args.max_convos})")

    # Flatten
    print("Flattening into single document...")
    all_messages = extract_all_messages(conversations)
    print(f"  {len(all_messages)} messages")

    # Chunk
    print("Chunking...")
    chunks = chunk_messages(all_messages, args.chunk_size, args.chunk_overlap, args.min_content)
    print(f"  {len(chunks)} chunks")

    # Auto-tag
    for chunk in chunks:
        chunk["tags"] = auto_tag(chunk["content"])
        chunk["tags"].append(args.tag)

    if args.dry_run:
        print(f"\n--- Sample chunks ---")
        for i, chunk in enumerate(chunks[:5]):
            print(f"\n[{i}] tags={chunk['tags']}  ts={chunk['timestamp'][:16]}")
            print(f"    {chunk['content'][:200]}...")
        tag_counts = {}
        for c in chunks:
            for t in c["tags"]:
                tag_counts[t] = tag_counts.get(t, 0) + 1
        print(f"\n--- Tag distribution ---")
        for tag, count in sorted(tag_counts.items(), key=lambda x: -x[1]):
            print(f"  {tag}: {count}")
        print(f"\nDry run. {len(chunks)} chunks would be stored.")
        return

    # Load model
    print("\nLoading embedding model...")
    from sentence_transformers import SentenceTransformer
    model = SentenceTransformer("all-MiniLM-L6-v2")
    print("Model loaded")

    # DB
    conn = sqlite3.connect(args.db, timeout=5)
    conn.execute("PRAGMA journal_mode=WAL")
    ensure_schema(conn)

    doc_id = f"chatgpt-export-{int(time.time())}"
    stored = 0
    errors = 0
    batch_texts = []
    batch_rows = []
    t0 = time.time()

    for idx, chunk in enumerate(chunks):
        entry_id = gen_id()
        tags_json = json.dumps(sorted(set(chunk["tags"])))

        batch_texts.append(chunk["content"])
        batch_rows.append((entry_id, chunk["timestamp"], chunk["content"],
                           tags_json, "external:chatgpt", doc_id, idx))

        if len(batch_texts) >= args.batch_size or idx == len(chunks) - 1:
            try:
                vecs = model.encode(batch_texts, normalize_embeddings=True,
                                    batch_size=args.batch_size)
                for row, vec in zip(batch_rows, vecs):
                    blob = vec.astype(np.float32).tobytes()
                    conn.execute(
                        """INSERT INTO entries (id, timestamp, content, tags, source,
                           doc_id, chunk_index, embedding, model_version, access_count)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'minilm-v2', 0)""",
                        (*row, blob)
                    )
                    conn.execute(
                        "INSERT INTO entries_fts(rowid, content, tags, source) "
                        "SELECT rowid, content, tags, source FROM entries WHERE id = ?",
                        (row[0],)
                    )
                    stored += 1
                    if args.verbose:
                        print(f"  [{stored}] {row[0]} chunk#{row[6]}")
                conn.commit()
            except Exception as e:
                errors += 1
                print(f"  ERROR at batch {idx}: {e}")
                conn.rollback()

            batch_texts = []
            batch_rows = []

            if stored % 200 == 0 and stored > 0:
                elapsed = time.time() - t0
                rate = stored / elapsed
                eta = (len(chunks) - stored) / rate if rate > 0 else 0
                print(f"  {stored}/{len(chunks)} ({rate:.0f}/s, ETA {eta:.0f}s)")

    conn.close()
    elapsed = time.time() - t0

    print(f"\n{'='*50}")
    print(f"Done in {elapsed:.1f}s")
    print(f"  Stored:   {stored}")
    print(f"  Errors:   {errors}")
    print(f"  Rate:     {stored/elapsed:.1f}/s")
    print(f"  doc_id:   {doc_id}")
    print(f"  Source:   external:chatgpt")
    print(f"  DB:       {args.db}")
    print(f"  DB size:  {os.path.getsize(args.db)/1024/1024:.1f} MB")


if __name__ == "__main__":
    main()
