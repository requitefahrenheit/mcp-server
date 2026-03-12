#!/usr/bin/env python3
import json, time, urllib.request, urllib.error

OM_BASE = 'https://om.fahrenheitrequited.dev'
TOKEN = os.environ.get('RWX_TOKEN', 'emc2ymmv')

def add_node(label, content, node_type='diary'):
    url = f'{OM_BASE}/api/nodes'
    payload = json.dumps({
        'label': label,
        'content': content,
        'node_type': node_type
    }).encode()
    req = urllib.request.Request(
        url,
        data=payload,
        headers={
            'Content-Type': 'application/json',
            'Authorization': f'Bearer {TOKEN}'
        },
        method='POST'
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.loads(r.read()), None
    except urllib.error.HTTPError as e:
        return None, f'HTTP {e.code}: {e.read().decode()[:200]}'
    except Exception as e:
        return None, str(e)

entries = json.load(open('/home/jfischer/claude/mcp-server/matter/nl_entries.json'))

# Already added via MCP
skip = {'4D rotation behavior', '4 leaf clover rarity', 'AA terms in French'}

ok, fail = 0, 0
for i, entry in enumerate(entries):
    title = entry['title']
    if title in skip:
        print(f'  {i:3}. [skip] {title[:55]}')
        continue
    result, err = add_node(title, entry['nl'])
    if err:
        print(f'  {i:3}. [ERR ] {title[:50]} -- {err[:80]}')
        fail += 1
    else:
        node_id = (result or {}).get('id','?')
        print(f'  {i:3}. [ ok ] {title[:55]} ({node_id})')
        ok += 1
    time.sleep(0.2)

print(f'\nDone: {ok} added, {fail} failed')
