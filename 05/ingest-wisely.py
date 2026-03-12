#!/usr/bin/env python3
"""
ingest-wisely.py — Semantic ChatGPT ingest for Cortex

Instead of sliding-window chunking, this script:
  1. Processes each conversation individually
  2. Sends the full conversation to gpt-4o-mini to identify distinct topics
  3. Gets back semantically meaningful segments with summaries, tags, entities
  4. Stores the LLM-generated summary as the entry (not raw transcript)
  5. Keeps a back-reference to the source conversation

The result: each Cortex entry = one coherent idea, not an arbitrary 4-message window.

Usage:
    # First: delete old chatgpt-import entries
    python3 ingest-wisely.py purge --db ~/cortex/cortex.db

    # Then: re-ingest with semantic chunking
    python3 ingest-wisely.py ingest conversations.json --db ~/cortex/cortex.db

    # Dry run to preview
    python3 ingest-wisely.py ingest conversations.json --dry-run --max-convos 5

    # Resume after interruption (skips already-processed conversations)
    python3 ingest-wisely.py ingest conversations.json --resume

Requires: OPENAI_API_KEY environment variable
"""

import json
import sqlite3
import os
import sys
import time
import argparse
import hashlib
import re
import numpy as np
from datetime import datetime, timezone
from typing import Optional

# ═══════════════════════════════════════
# ChatGPT Export Parsing (from v1, proven)
# ═══════════════════════════════════════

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

    messages.sort(key=lambda m: m.get("timestamp") or 0)
    return messages


def conversation_to_document(convo):
    """Convert a single conversation to a structured document for the LLM."""
    title = convo.get("title") or "Untitled"
    create_time = convo.get("create_time")
    messages = flatten_messages(convo.get("mapping", {}))

    if not messages:
        return None

    # Build transcript with message indices for the LLM to reference
    lines = []
    for i, msg in enumerate(messages):
        prefix = "USER" if msg["role"] == "user" else "ASSISTANT"
        # Truncate very long assistant messages to save tokens
        content = msg["content"]
        if len(content) > 2000:
            content = content[:2000] + "\n[...truncated]"
        lines.append(f"[{i}] [{prefix}]: {content}")

    transcript = "\n\n".join(lines)

    # Cap total size — very long conversations get truncated
    if len(transcript) > 30000:
        transcript = transcript[:30000] + "\n\n[...conversation truncated at 30k chars]"

    ts = None
    if create_time:
        ts = datetime.fromtimestamp(create_time, tz=timezone.utc).isoformat()
    elif messages[0].get("timestamp"):
        ts = datetime.fromtimestamp(messages[0]["timestamp"], tz=timezone.utc).isoformat()

    return {
        "title": title,
        "timestamp": ts or datetime.now(timezone.utc).isoformat(),
        "message_count": len(messages),
        "transcript": transcript,
        "convo_id": convo.get("id", hashlib.md5(title.encode()).hexdigest()[:12]),
    }


# ═══════════════════════════════════════
# LLM Semantic Segmentation
# ═══════════════════════════════════════

SEGMENTATION_PROMPT = """You are analyzing a conversation transcript to extract distinct knowledge entries for a personal knowledge base.

For each distinct topic, idea, decision, or insight discussed in this conversation, produce a JSON entry with:
- "summary": A clear 1-3 sentence summary of the knowledge/insight/decision. Write as a factual statement, NOT as "the user discussed..." or "the user explored..." or "the user engaged in...". Never refer to "the user" — write as if recording knowledge for future reference. BAD: "The user built a raymarcher." GOOD: "A raymarching shader was built that renders infinite cubes with volumetric lighting."
- "tags": 3-7 lowercase tags. Be specific (e.g. "three-js" not "code", "umap" not "math", "primality-testing" not "algorithms"). Include domain, technology, and concept tags.
- "entities": Key named entities mentioned (people, projects, tools, algorithms, specific concepts). List as strings.
- "msg_start": Index of the first message in this segment
- "msg_end": Index of the last message in this segment
- "quality": Integer 1-5 rating of REUSABLE knowledge density. Ask: "Would future-me benefit from finding this entry?"
    5 = Reusable technique, architecture decision, or hard-won insight with lasting value ("Built a raymarching engine with volumetric lighting using signed distance fields")
    4 = Useful finding or working implementation ("Discovered that k-means on display positions gives better visual coherence than re-embedding")
    3 = Moderate — general exploration with some takeaways, or a solved problem that might recur ("Explored different clustering algorithms for visualization")
    2 = Light — entertainment, roleplay, casual conversation, creative fiction, text adventures, or routine task ("Played a text adventure set in a spaceship")
    1 = Minimal — trivial lookup, small talk, no lasting value ("Asked for a regex to match emails")
    IMPORTANT: Creative fiction, roleplay, text adventures, and games are 2 unless they involve actual game engine development or design patterns. Playing a text adventure ≠ building one.
- "maturity": One of "exploratory", "developing", or "mature". This describes the KNOWLEDGE, not whether the activity finished.
    "exploratory" = First encounter with a topic, brainstorming, no concrete output yet
    "developing" = Actively building or iterating, has working code/design but still evolving
    "mature" = Polished technique, firm architectural decision, or well-understood pattern that's been validated
    IMPORTANT: A completed game session is NOT "mature". A validated, documented implementation pattern IS.
- "cross_references": 0-3 short topic phrases this segment likely connects to elsewhere in the user's knowledge (e.g. ["raymarching shaders", "three.js visualization"]). Think about what OTHER topics the user probably has entries about that connect to this one. Try to provide at least one unless the topic is truly isolated.

Also return a top-level wrapper object (not just an array) with:
- "generated_title": A concise, SPECIFIC title for this conversation (5-10 words). Must be unique enough to distinguish from other conversations on similar topics. BAD: "Text Adventure Game Exploration". GOOD: "Exorcist-Themed Text Adventure with Pazuzu". Include distinguishing details like specific technologies, entities, or themes.
- "segments": The array of segment entries described above.

Rules:
- A single topic discussed across 10 messages = ONE entry (don't split it)
- Two unrelated topics in 3 messages = TWO entries
- Skip trivial exchanges ("ok", "thanks", "do that") that contain no knowledge
- Skip greetings and small talk
- If the entire conversation is trivial or contentless, return {"generated_title": "...", "segments": []}
- Each entry should be self-contained — someone reading just the summary should understand the knowledge without needing the original conversation
- Prefer fewer, richer entries over many thin ones
- If the conversation has code, capture WHAT was built and WHY, not the code itself

Return ONLY a JSON object. No markdown, no explanation."""


def segment_conversation(doc, api_key, model="gpt-4o-mini", verbose=False):
    """Send conversation to OpenAI and get semantic segments back."""
    import httpx

    user_content = f"""Conversation title: "{doc['title']}"
Date: {doc['timestamp'][:10]}
Messages: {doc['message_count']}

Transcript:
{doc['transcript']}"""

    # Estimate tokens (rough: 4 chars ≈ 1 token)
    est_input_tokens = len(SEGMENTATION_PROMPT) // 4 + len(user_content) // 4
    est_cost = est_input_tokens * 0.15 / 1_000_000  # gpt-4o-mini input price

    if verbose:
        print(f"    ~{est_input_tokens} input tokens, ~${est_cost:.4f}")

    try:
        resp = httpx.post(
            "https://api.openai.com/v1/chat/completions",
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            json={
                "model": model,
                "temperature": 0.2,
                "max_tokens": 3000,
                "messages": [
                    {"role": "system", "content": SEGMENTATION_PROMPT},
                    {"role": "user", "content": user_content},
                ],
            },
            timeout=60.0,
        )
        resp.raise_for_status()
        data = resp.json()

        text = data["choices"][0]["message"]["content"].strip()
        # Strip markdown fences if present
        if text.startswith("```"):
            text = text.split("\n", 1)[1] if "\n" in text else text[3:]
        if text.endswith("```"):
            text = text[:-3]
        text = text.strip()

        usage = data.get("usage", {})
        tokens_used = usage.get("total_tokens", 0)

        # Try parsing JSON, with repair for invalid escape sequences
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            # Common LLM issue: unescaped backslashes in strings (e.g. \s, \p, \n in code)
            # Fix by escaping lone backslashes that aren't valid JSON escapes
            fixed = re.sub(r'\\(?!["\\/bfnrtu])', r'\\\\', text)
            try:
                parsed = json.loads(fixed)
                if verbose:
                    print(f"    (repaired invalid JSON escapes)")
            except json.JSONDecodeError:
                # Last resort: try extracting just the segments array
                raise

        # Handle both old array format and new wrapper object
        if isinstance(parsed, list):
            segments = parsed
            generated_title = None
        elif isinstance(parsed, dict):
            segments = parsed.get("segments", [])
            generated_title = parsed.get("generated_title")
            if not isinstance(segments, list):
                segments = []
        else:
            segments = []
            generated_title = None

        return segments, tokens_used, generated_title

    except json.JSONDecodeError as e:
        if verbose:
            print(f"    JSON parse error: {e}")
            print(f"    Raw: {text[:200]}")
        return [], 0, None
    except httpx.HTTPStatusError as e:
        if verbose:
            print(f"    HTTP error: {e.response.status_code} {e.response.text[:200]}")
        return [], 0, None
    except Exception as e:
        if verbose:
            print(f"    Error: {e}")
        return [], 0, None


# ═══════════════════════════════════════
# Database
# ═══════════════════════════════════════

def gen_id():
    import random
    t = int(time.time() * 1000)
    r = random.randint(0, 99999)
    return f"{t:x}-{r:05x}"


def ensure_schema(conn):
    """Create table if needed, then ensure all columns exist."""
    # Create base table if fresh DB
    conn.execute("""
        CREATE TABLE IF NOT EXISTS entries (
            id TEXT PRIMARY KEY,
            timestamp TEXT NOT NULL,
            content TEXT NOT NULL,
            tags TEXT NOT NULL DEFAULT '[]',
            source TEXT NOT NULL DEFAULT 'unknown'
        )
    """)

    cols = [row[1] for row in conn.execute("PRAGMA table_info(entries)").fetchall()]
    additions = {
        "embedding": "ALTER TABLE entries ADD COLUMN embedding BLOB",
        "session_id": "ALTER TABLE entries ADD COLUMN session_id TEXT",
        "sequence": "ALTER TABLE entries ADD COLUMN sequence INTEGER",
        "doc_id": "ALTER TABLE entries ADD COLUMN doc_id TEXT",
        "chunk_index": "ALTER TABLE entries ADD COLUMN chunk_index INTEGER",
        "access_count": "ALTER TABLE entries ADD COLUMN access_count INTEGER NOT NULL DEFAULT 0",
        "last_accessed": "ALTER TABLE entries ADD COLUMN last_accessed TEXT",
        "model_version": "ALTER TABLE entries ADD COLUMN model_version TEXT",
        "convo_id": "ALTER TABLE entries ADD COLUMN convo_id TEXT",
        "raw_excerpt": "ALTER TABLE entries ADD COLUMN raw_excerpt TEXT",
        "metadata": "ALTER TABLE entries ADD COLUMN metadata TEXT",
    }
    for col, sql in additions.items():
        if col not in cols:
            try:
                conn.execute(sql)
            except Exception:
                pass

    conn.execute("CREATE VIRTUAL TABLE IF NOT EXISTS entries_fts USING fts5(content, tags, source)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_entries_timestamp ON entries(timestamp)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_entries_doc ON entries(doc_id, chunk_index)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_entries_convo ON entries(convo_id)")
    conn.commit()


def purge_chatgpt_entries(conn, verbose=False):
    """Delete all entries with source='external:chatgpt' or tags containing 'chatgpt-import'."""
    # Count first
    count_ext = conn.execute(
        "SELECT COUNT(*) FROM entries WHERE source = 'external:chatgpt'"
    ).fetchone()[0]
    count_tag = conn.execute(
        "SELECT COUNT(*) FROM entries WHERE tags LIKE '%chatgpt-import%' AND source != 'external:chatgpt'"
    ).fetchone()[0]
    count_v2 = conn.execute(
        "SELECT COUNT(*) FROM entries WHERE source = 'external:chatgpt:v2'"
    ).fetchone()[0]

    total = count_ext + count_tag + count_v2
    if total == 0:
        print("No ChatGPT entries found to purge.")
        return 0

    print(f"Found ChatGPT entries to purge:")
    print(f"  source='external:chatgpt':      {count_ext}")
    print(f"  tags LIKE 'chatgpt-import':      {count_tag}")
    print(f"  source='external:chatgpt:v2':    {count_v2}")
    print(f"  Total:                           {total}")

    # Delete from FTS first
    conn.execute("""
        DELETE FROM entries_fts WHERE rowid IN (
            SELECT rowid FROM entries
            WHERE source IN ('external:chatgpt', 'external:chatgpt:v2')
               OR tags LIKE '%chatgpt-import%'
        )
    """)

    # Delete entries
    conn.execute("""
        DELETE FROM entries
        WHERE source IN ('external:chatgpt', 'external:chatgpt:v2')
           OR tags LIKE '%chatgpt-import%'
    """)

    conn.commit()

    # Verify
    remaining = conn.execute("SELECT COUNT(*) FROM entries").fetchone()[0]
    print(f"Purged {total} entries. {remaining} entries remain.")
    return total


def get_processed_convos(conn):
    """Get set of convo_ids already processed (for --resume)."""
    try:
        rows = conn.execute(
            "SELECT DISTINCT convo_id FROM entries WHERE source = 'external:chatgpt:v2' AND convo_id IS NOT NULL"
        ).fetchall()
        return {r[0] for r in rows}
    except Exception:
        return set()


# ═══════════════════════════════════════
# Progress / State
# ═══════════════════════════════════════

class ProgressTracker:
    def __init__(self):
        self.convos_processed = 0
        self.convos_skipped = 0
        self.convos_empty = 0
        self.convos_error = 0
        self.entries_stored = 0
        self.total_tokens = 0
        self.start_time = time.time()

    def report(self, total_convos):
        elapsed = time.time() - self.start_time
        rate = self.convos_processed / elapsed if elapsed > 0 else 0
        remaining = total_convos - self.convos_processed - self.convos_skipped - self.convos_empty - self.convos_error
        eta = remaining / rate if rate > 0 else 0

        est_cost = self.total_tokens * 0.30 / 1_000_000  # blended in/out price

        print(f"  [{self.convos_processed + self.convos_skipped + self.convos_empty}/{total_convos}] "
              f"{self.entries_stored} entries | "
              f"{self.total_tokens:,} tokens (~${est_cost:.2f}) | "
              f"{rate:.1f} convos/s | "
              f"ETA {eta:.0f}s")

    def summary(self):
        elapsed = time.time() - self.start_time
        est_cost = self.total_tokens * 0.30 / 1_000_000
        print(f"\n{'='*60}")
        print(f"INGEST COMPLETE in {elapsed:.0f}s")
        print(f"  Conversations processed:  {self.convos_processed}")
        print(f"  Conversations skipped:    {self.convos_skipped} (resume)")
        print(f"  Conversations empty:      {self.convos_empty} (no content)")
        print(f"  Conversations errored:    {self.convos_error}")
        print(f"  Entries stored:           {self.entries_stored}")
        print(f"  Total tokens:             {self.total_tokens:,}")
        print(f"  Estimated cost:           ${est_cost:.2f}")
        print(f"{'='*60}")


# ═══════════════════════════════════════
# Main: Ingest
# ═══════════════════════════════════════

def cmd_ingest(args):
    api_key = os.environ.get("OPENAI_API_KEY")
    if not api_key:
        print("ERROR: OPENAI_API_KEY not set")
        sys.exit(1)

    # Load conversations
    print(f"Loading {args.input_file}...")
    with open(args.input_file, 'r', encoding='utf-8') as f:
        data = json.load(f)

    if isinstance(data, dict):
        conversations = data.get("conversations", data.get("items", []))
    elif isinstance(data, list):
        conversations = data
    else:
        print("ERROR: unexpected format")
        sys.exit(1)

    conversations.sort(key=lambda c: c.get("create_time") or 0)
    print(f"Found {len(conversations)} conversations")

    if args.random_sample and args.max_convos:
        import random
        n = min(args.max_convos, len(conversations))
        conversations = random.sample(conversations, n)
        print(f"  (random sample of {n})")
    else:
        if args.offset:
            conversations = conversations[args.offset:]
            print(f"  (offset by {args.offset})")
        if args.max_convos:
            conversations = conversations[:args.max_convos]
            print(f"  (limited to {args.max_convos})")

    # Load embedding model (unless dry run)
    model = None
    if not args.dry_run:
        print("Loading embedding model...")
        from sentence_transformers import SentenceTransformer
        model = SentenceTransformer("all-MiniLM-L6-v2")
        print("Model loaded")

    # DB setup
    conn = None
    processed_convos = set()
    if not args.dry_run:
        conn = sqlite3.connect(args.db, timeout=10)
        conn.execute("PRAGMA journal_mode=WAL")
        ensure_schema(conn)
        if args.resume:
            processed_convos = get_processed_convos(conn)
            if processed_convos:
                print(f"Resume mode: {len(processed_convos)} conversations already processed")

    progress = ProgressTracker()
    doc_id = f"chatgpt-v2-{int(time.time())}"
    all_dry_segments = []  # for dry run output

    for ci, convo in enumerate(conversations):
        doc = conversation_to_document(convo)
        if not doc:
            progress.convos_empty += 1
            continue

        # Skip if already processed (resume mode)
        if doc["convo_id"] in processed_convos:
            progress.convos_skipped += 1
            continue

        # Skip very short conversations (< 2 substantive messages)
        if doc["message_count"] < 2:
            progress.convos_empty += 1
            continue

        if args.verbose:
            print(f"\n  [{ci+1}/{len(conversations)}] \"{doc['title']}\" ({doc['message_count']} msgs)")

        # LLM segmentation
        segments, tokens, generated_title = segment_conversation(
            doc, api_key, model=args.model, verbose=args.verbose
        )
        progress.total_tokens += tokens

        if not segments:
            progress.convos_empty += 1
            if args.verbose:
                print(f"    → 0 segments (empty/trivial)")
            continue

        if args.verbose:
            print(f"    → {len(segments)} segments")

        if args.dry_run:
            for seg in segments:
                all_dry_segments.append({
                    "convo_title": generated_title or doc["title"],
                    "original_title": doc["title"],
                    "summary": seg.get("summary", ""),
                    "tags": seg.get("tags", []),
                    "entities": seg.get("entities", []),
                    "quality": seg.get("quality", 3),
                    "maturity": seg.get("maturity", "developing"),
                    "cross_references": seg.get("cross_references", []),
                })
            progress.convos_processed += 1
            progress.entries_stored += len(segments)
            if (progress.convos_processed % 10) == 0:
                progress.report(len(conversations))
            continue

        # Store segments
        texts_to_embed = []
        rows_to_store = []

        for si, seg in enumerate(segments):
            summary = seg.get("summary", "").strip()
            if not summary or len(summary) < 10:
                continue

            tags = seg.get("tags", [])
            entities = seg.get("entities", [])
            if not isinstance(tags, list):
                tags = []
            if not isinstance(entities, list):
                entities = []

            # Clean tags
            tags = [t.lower().strip() for t in tags if isinstance(t, str) and len(t) < 50]
            tags = list(set(tags))  # dedupe

            entry_id = gen_id()
            tags_json = json.dumps(sorted(tags))

            # New enrichment fields go into metadata JSON
            quality = seg.get("quality", 3)
            maturity = seg.get("maturity", "developing")
            cross_refs = seg.get("cross_references", [])
            if not isinstance(cross_refs, list):
                cross_refs = []

            metadata = {
                "entities": entities,
                "quality": quality,
                "maturity": maturity,
                "cross_references": cross_refs,
                "generated_title": generated_title,
                "msg_start": seg.get("msg_start"),
                "msg_end": seg.get("msg_end"),
            }

            texts_to_embed.append(summary)
            rows_to_store.append({
                "id": entry_id,
                "timestamp": doc["timestamp"],
                "content": summary,
                "tags": tags_json,
                "source": "external:chatgpt:v2",
                "doc_id": doc_id,
                "chunk_index": si,
                "convo_id": doc["convo_id"],
                "metadata_json": json.dumps(metadata),
            })

        if texts_to_embed:
            try:
                vecs = model.encode(texts_to_embed, normalize_embeddings=True)
                for row, vec in zip(rows_to_store, vecs):
                    blob = vec.astype(np.float32).tobytes()
                    conn.execute(
                        """INSERT INTO entries
                           (id, timestamp, content, tags, source, doc_id, chunk_index,
                            convo_id, embedding, model_version, access_count, metadata)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'minilm-v2', 0, ?)""",
                        (row["id"], row["timestamp"], row["content"], row["tags"],
                         row["source"], row["doc_id"], row["chunk_index"],
                         row["convo_id"], blob, row["metadata_json"])
                    )
                    # FTS
                    conn.execute(
                        "INSERT INTO entries_fts(rowid, content, tags, source) "
                        "SELECT rowid, content, tags, source FROM entries WHERE id = ?",
                        (row["id"],)
                    )
                    progress.entries_stored += 1

                conn.commit()
            except Exception as e:
                print(f"    ERROR storing segments: {e}")
                conn.rollback()
                progress.convos_error += 1
                continue

        progress.convos_processed += 1

        # Progress every 20 conversations
        if progress.convos_processed % 20 == 0:
            progress.report(len(conversations))

        # Small delay to be nice to OpenAI
        time.sleep(0.1)

    # Done
    if args.dry_run:
        print(f"\n{'='*60}")
        print(f"DRY RUN RESULTS")
        print(f"{'='*60}")
        print(f"Conversations analyzed: {progress.convos_processed}")
        print(f"Segments extracted:     {progress.entries_stored}")
        print(f"Tokens used:            {progress.total_tokens:,}")
        est_full = (progress.total_tokens / max(1, progress.convos_processed)) * len(conversations)
        est_cost = est_full * 0.30 / 1_000_000
        print(f"Est. full run tokens:   {est_full:,.0f}")
        print(f"Est. full run cost:     ${est_cost:.2f}")

        # Quality distribution
        from collections import Counter
        quality_dist = Counter(seg.get('quality', 3) for seg in all_dry_segments)
        maturity_dist = Counter(seg.get('maturity', '?') for seg in all_dry_segments)
        print(f"\nQuality distribution:")
        for q in sorted(quality_dist.keys()):
            bar = '█' * quality_dist[q]
            print(f"  {q}/5: {bar} ({quality_dist[q]})")
        print(f"Maturity distribution:")
        for m in sorted(maturity_dist.keys()):
            print(f"  {m}: {maturity_dist[m]}")
        print(f"\n--- Sample segments ---")
        for seg in all_dry_segments[:15]:
            q = seg.get('quality', '?')
            m = seg.get('maturity', '?')
            print(f"\n  [{seg['convo_title'][:40]}]")
            if seg.get('original_title') and seg['original_title'] != seg['convo_title']:
                print(f"  Original title: {seg['original_title'][:40]}")
            print(f"  Summary: {seg['summary'][:120]}")
            print(f"  Tags: {seg['tags']}")
            print(f"  Entities: {seg['entities']}")
            print(f"  Quality: {q}/5 | Maturity: {m}")
            if seg.get('cross_references'):
                print(f"  Cross-refs: {seg['cross_references']}")
    else:
        if conn:
            # Report DB stats
            total = conn.execute("SELECT COUNT(*) FROM entries").fetchone()[0]
            v2 = conn.execute("SELECT COUNT(*) FROM entries WHERE source = 'external:chatgpt:v2'").fetchone()[0]
            claude = conn.execute("SELECT COUNT(*) FROM entries WHERE source LIKE 'claude:%'").fetchone()[0]
            print(f"\nDB now contains:")
            print(f"  Total entries:     {total}")
            print(f"  ChatGPT v2:        {v2}")
            print(f"  Claude:            {claude}")
            db_size = os.path.getsize(args.db) / 1024 / 1024
            print(f"  DB size:           {db_size:.1f} MB")
            conn.close()

        progress.summary()


# ═══════════════════════════════════════
# Main: Purge
# ═══════════════════════════════════════

def cmd_purge(args):
    if not os.path.exists(args.db):
        print(f"DB not found: {args.db}")
        sys.exit(1)

    conn = sqlite3.connect(args.db, timeout=10)

    # Show what we have
    total = conn.execute("SELECT COUNT(*) FROM entries").fetchone()[0]
    print(f"DB has {total} total entries")

    sources = conn.execute(
        "SELECT source, COUNT(*) FROM entries GROUP BY source ORDER BY COUNT(*) DESC"
    ).fetchall()
    for source, count in sources:
        print(f"  {source}: {count}")

    if args.dry_run:
        print("\nDry run — nothing deleted.")
        conn.close()
        return

    confirm = input("\nPurge all ChatGPT entries? This keeps Claude entries intact. [y/N] ")
    if confirm.lower() != 'y':
        print("Aborted.")
        conn.close()
        return

    purged = purge_chatgpt_entries(conn, verbose=args.verbose)
    conn.close()
    print(f"\nDone. Purged {purged} entries.")


# ═══════════════════════════════════════
# CLI
# ═══════════════════════════════════════

def main():
    parser = argparse.ArgumentParser(
        description="Cortex ChatGPT Ingest v2 — Semantic chunking via LLM"
    )
    subparsers = parser.add_subparsers(dest="command", help="Command")

    # Ingest
    p_ingest = subparsers.add_parser("ingest", help="Ingest conversations.json")
    p_ingest.add_argument("input_file", help="Path to conversations.json")
    p_ingest.add_argument("--db", default=os.path.expanduser("~/cortex/cortex.db"))
    p_ingest.add_argument("--model", default="gpt-4o-mini", help="OpenAI model for segmentation")
    p_ingest.add_argument("--max-convos", type=int, default=None, help="Process only N conversations")
    p_ingest.add_argument("--offset", type=int, default=None, help="Skip first N conversations (use with --max-convos to sample from middle)")
    p_ingest.add_argument("--random-sample", action="store_true", help="Randomly sample --max-convos conversations instead of taking from start")
    p_ingest.add_argument("--dry-run", action="store_true", help="Analyze but don't store")
    p_ingest.add_argument("--resume", action="store_true", help="Skip already-processed conversations")
    p_ingest.add_argument("--verbose", action="store_true")

    # Purge
    p_purge = subparsers.add_parser("purge", help="Delete old ChatGPT entries")
    p_purge.add_argument("--db", default=os.path.expanduser("~/cortex/cortex.db"))
    p_purge.add_argument("--dry-run", action="store_true")
    p_purge.add_argument("--verbose", action="store_true")

    args = parser.parse_args()

    if args.command == "ingest":
        cmd_ingest(args)
    elif args.command == "purge":
        cmd_purge(args)
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
