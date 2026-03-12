#!/usr/bin/env python3
"""
patch-server.py — Patch server.py to include new fields in export-viz

Run: python3 patch-server.py server.py
Creates: server.py.bak (backup) and modifies server.py in place

Changes the api_export_viz function to include:
  - convo_id (for thread continuity)
  - metadata (quality, maturity, cross_references, generated_title)
  - raw_excerpt (original conversation text)
"""

import sys
import re
import shutil

def patch(path):
    shutil.copy(path, path + '.bak')
    print(f"Backed up to {path}.bak")

    with open(path, 'r') as f:
        src = f.read()

    # Patch 1: In api_export_viz, change the SELECT to include new columns
    old_select = 'SELECT id, timestamp, content, tags, source, embedding FROM entries WHERE embedding IS NOT NULL ORDER BY timestamp'
    new_select = 'SELECT id, timestamp, content, tags, source, embedding, convo_id, metadata, raw_excerpt FROM entries WHERE embedding IS NOT NULL ORDER BY timestamp'

    if old_select in src:
        src = src.replace(old_select, new_select, 1)  # only first occurrence (in export-viz)
        print("✓ Patched SELECT in api_export_viz")
    else:
        print("⚠ Could not find export-viz SELECT to patch — may already be patched or changed")

    # Patch 2: In the entry dict construction within api_export_viz, add new fields
    # Find the block that builds the entry dict
    old_entry = '''            entry = {
                "id": r["id"],
                "timestamp": r["timestamp"],
                "content": r["content"],
                "tags": json.loads(r["tags"]),
                "source": r["source"],
            }'''

    new_entry = '''            entry = {
                "id": r["id"],
                "timestamp": r["timestamp"],
                "content": r["content"],
                "tags": json.loads(r["tags"]),
                "source": r["source"],
                "convo_id": r["convo_id"] if "convo_id" in r.keys() else None,
                "raw_excerpt": r["raw_excerpt"] if "raw_excerpt" in r.keys() else None,
            }
            # Parse and attach metadata
            raw_meta = r["metadata"] if "metadata" in r.keys() else None
            if raw_meta:
                try:
                    entry["metadata"] = json.loads(raw_meta)
                except (json.JSONDecodeError, TypeError):
                    pass'''

    if old_entry in src:
        src = src.replace(old_entry, new_entry, 1)
        print("✓ Patched entry dict in api_export_viz")
    else:
        # Try with different whitespace
        print("⚠ Could not find entry dict block — try manual patch")
        print("  Add convo_id, raw_excerpt, metadata to entry dict in api_export_viz")

    with open(path, 'w') as f:
        f.write(src)
    print(f"Done. Patched {path}")


if __name__ == '__main__':
    if len(sys.argv) < 2:
        print("Usage: python3 patch-server.py server.py")
        sys.exit(1)
    patch(sys.argv[1])
