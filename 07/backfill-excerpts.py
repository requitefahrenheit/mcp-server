#!/usr/bin/env python3
"""
backfill-excerpts.py — Populate raw_excerpt column for ChatGPT v2 entries.

Reads conversations.json, finds each entry's source conversation via convo_id,
extracts the relevant message range from metadata (msg_start/msg_end),
and stores a readable excerpt in the raw_excerpt column.

No LLM calls, no embeddings — pure string extraction.

Usage:
    python3 backfill-excerpts.py conversations.json --db ~/cortex/cortex.db
    python3 backfill-excerpts.py conversations.json --dry-run   # preview
"""

import json
import sqlite3
import os
import sys
import argparse
from datetime import datetime, timezone


def flatten_messages(mapping):
    """Walk ChatGPT's message tree, return flat list of {role, content}."""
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
    messages.sort(key=lambda m: m.get("timestamp") or 0)
    return messages


def format_excerpt(messages, msg_start, msg_end, max_chars=1500):
    """Format a slice of messages into a readable excerpt."""
    start = max(0, msg_start) if msg_start is not None else 0
    end = min(len(messages) - 1, msg_end) if msg_end is not None else len(messages) - 1

    lines = []
    total = 0
    for i in range(start, end + 1):
        if i >= len(messages):
            break
        msg = messages[i]
        role = "USER" if msg["role"] == "user" else "ASSISTANT"
        content = msg["content"]
        # Truncate individual messages if very long
        if len(content) > 600:
            content = content[:600] + "…"
        line = f"[{role}]: {content}"
        total += len(line)
        if total > max_chars and lines:
            lines.append("[…truncated]")
            break
        lines.append(line)
    return "\n\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description="Backfill raw_excerpt for ChatGPT v2 entries")
    parser.add_argument("input_file", help="Path to conversations.json")
    parser.add_argument("--db", default=os.path.expanduser("~/cortex/cortex.db"))
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()

    # Load conversations and index by ID
    print(f"Loading {args.input_file}...")
    with open(args.input_file, 'r', encoding='utf-8') as f:
        data = json.load(f)
    if isinstance(data, list):
        conversations = data
    else:
        conversations = data.get("conversations", data.get("items", []))

    convo_index = {}
    for convo in conversations:
        cid = convo.get("id")
        if cid:
            convo_index[cid] = convo
    print(f"Indexed {len(convo_index)} conversations")

    # Load entries needing excerpts
    conn = sqlite3.connect(args.db, timeout=10)
    conn.row_factory = sqlite3.Row

    # Ensure raw_excerpt column exists
    cols = [row[1] for row in conn.execute("PRAGMA table_info(entries)").fetchall()]
    if "raw_excerpt" not in cols:
        conn.execute("ALTER TABLE entries ADD COLUMN raw_excerpt TEXT")
        conn.commit()

    rows = conn.execute("""
        SELECT id, convo_id, metadata
        FROM entries
        WHERE source = 'external:chatgpt:v2'
          AND (raw_excerpt IS NULL OR raw_excerpt = '')
          AND convo_id IS NOT NULL
    """).fetchall()

    print(f"Found {len(rows)} entries needing excerpts")

    filled = 0
    skipped = 0
    missing = 0

    for row in rows:
        convo_id = row["convo_id"]
        metadata_str = row["metadata"]

        if convo_id not in convo_index:
            missing += 1
            continue

        # Parse metadata for message range
        msg_start = None
        msg_end = None
        if metadata_str:
            try:
                meta = json.loads(metadata_str)
                msg_start = meta.get("msg_start")
                msg_end = meta.get("msg_end")
            except json.JSONDecodeError:
                pass

        # Get messages from conversation
        convo = convo_index[convo_id]
        messages = flatten_messages(convo.get("mapping", {}))

        if not messages:
            skipped += 1
            continue

        # If no message range in metadata, use full conversation (capped)
        if msg_start is None:
            msg_start = 0
        if msg_end is None:
            msg_end = len(messages) - 1

        excerpt = format_excerpt(messages, msg_start, msg_end)

        if not excerpt:
            skipped += 1
            continue

        if args.dry_run:
            if args.verbose or filled < 5:
                print(f"\n--- {row['id']} (msgs {msg_start}-{msg_end}) ---")
                print(excerpt[:300])
                print("...")
            filled += 1
            continue

        conn.execute(
            "UPDATE entries SET raw_excerpt = ? WHERE id = ?",
            (excerpt, row["id"])
        )
        filled += 1

        if filled % 200 == 0:
            conn.commit()
            print(f"  {filled} excerpts filled...")

    if not args.dry_run:
        conn.commit()

    conn.close()

    print(f"\nDone:")
    print(f"  Excerpts filled: {filled}")
    print(f"  Skipped (no messages): {skipped}")
    print(f"  Missing conversations: {missing}")


if __name__ == "__main__":
    main()
