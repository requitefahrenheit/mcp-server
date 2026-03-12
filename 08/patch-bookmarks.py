#!/usr/bin/env python3
"""Patch server.py to add bookmarks table + REST API endpoints."""
import sys, re, shutil

def patch(path):
    shutil.copy(path, path+'.bak2')
    src = open(path).read()
    
    # 1. Add bookmarks table creation after existing table creation
    # Find the last CREATE TABLE or cursor.execute that creates a table
    table_hook = "app = Flask(__name__)"
    if table_hook not in src:
        print("ERROR: Can't find Flask app init"); sys.exit(1)
    
    bookmark_table = '''
# Bookmarks table
import sqlite3 as _bk_sqlite
def _init_bookmarks():
    db = _bk_sqlite.connect(DB_PATH)
    db.execute("""CREATE TABLE IF NOT EXISTS bookmarks (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        label TEXT NOT NULL,
        entry_id TEXT,
        search_query TEXT,
        breadcrumb TEXT,
        created_at TEXT DEFAULT (datetime('now'))
    )""")
    db.commit(); db.close()
_init_bookmarks()

'''
    # Insert after app = Flask(__name__) + next newline
    src = src.replace(table_hook, table_hook + "\n" + bookmark_table, 1)
    
    # 2. Add bookmark API endpoints before if __name__
    endpoints = '''
# ═══ Bookmarks API ═══
@app.route('/api/bookmarks', methods=['GET'])
def list_bookmarks():
    db = sqlite3.connect(DB_PATH)
    rows = db.execute("SELECT id, label, entry_id, search_query, breadcrumb, created_at FROM bookmarks ORDER BY created_at DESC").fetchall()
    db.close()
    return jsonify([{"id":r[0],"label":r[1],"entry_id":r[2],"search_query":r[3],"breadcrumb":r[4],"created_at":r[5]} for r in rows])

@app.route('/api/bookmarks', methods=['POST'])
def create_bookmark():
    data = request.json
    db = sqlite3.connect(DB_PATH)
    cur = db.execute("INSERT INTO bookmarks (label, entry_id, search_query, breadcrumb) VALUES (?,?,?,?)",
        (data.get('label','Untitled'), data.get('entry_id'), data.get('search_query'), data.get('breadcrumb')))
    db.commit()
    bid = cur.lastrowid
    db.close()
    return jsonify({"id": bid, "status": "created"})

@app.route('/api/bookmarks/<int:bid>', methods=['DELETE'])
def delete_bookmark(bid):
    db = sqlite3.connect(DB_PATH)
    db.execute("DELETE FROM bookmarks WHERE id=?", (bid,))
    db.commit(); db.close()
    return jsonify({"status": "deleted"})

'''
    
    if "if __name__" in src:
        src = src.replace("if __name__", endpoints + "if __name__", 1)
    else:
        src += endpoints
    
    open(path, 'w').write(src)
    print(f"Patched {path} with bookmarks table + API")
    print(f"Backup at {path}.bak2")

if __name__ == '__main__':
    patch(sys.argv[1] if len(sys.argv) > 1 else 'server.py')
