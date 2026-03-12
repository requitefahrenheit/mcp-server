#!/usr/bin/env python3
"""
Extract interesting conversations from ChatGPT export.
Criteria: real curiosity, actual voice, not logistics/math/work.
Dumps one .txt file per conversation into ./good/
"""

import json, glob, os, re
from pathlib import Path

OUTDIR = Path(os.path.expanduser('~/claude/mcp-server/matter/good'))
OUTDIR.mkdir(exist_ok=True)

# Hard block - anything matching these in title gets dropped
BLOCK_TITLE = [
    'prime','primality','ohip','quintagon','modular','cyclotomic','pocklington',
    'zorp','invariant','algebraic','proof','theorem','conjecture','number theory',
    'rsa','certif','composite','ecpp','lucas','fermat','aks','divisor','polynomial',
    'gcd','arithmetic','integer','qed','edifice','partition number','tao paper',
    'xmt','bleu','wmt','arff','benchmark','langid','tokeniz','regression',
    'classifier','mtqe','language model','training data','fine tun','language pair',
    'corpora','decoder','encoder','sentinel model','tone dataset','challenge set',
    # logistics
    'appointments','portfolio','cash flow','expenses','stock ','trade ',
    'pharma','broker','holdings','credit card','debit card',
    'identity theft','uber ','amazon','att ','freeze','chores','expense',
    'aws','safari tab','api key','ip lawyer','ip smoke',
    'add to timeline','credit freeze','account security','debit card activation',
    'expense entry','account holdings','broker contacts','uber eats',
    'retirement withdraw',  # keep but maybe ok
    # meta/noise
    'restart protocol','post-mortem of','simulating dialog','inventory breakdown',
    'manual ','etale','lifting invariant','negative knowledge ledger',
    'theoretical domain hunt','research help request','project restart',
    'worthwhile findings','automation','field extensions in',
    # pure math
    'pachinko','factor oracle','factor 2','ohip','zorp','nine\n','_eleven',
    'seven\n','five\n','four\n','pell','cyclotomic','cunningham',
    'modular divergence','spectral','edifice','lifting','audit algebra',
    'primitive-divisor','pocklington','ohip','ohip','ohip',
]

# Soft score - titles matching these get bonus
GOOD_SIGNALS = [
    'story','novel','fiction','idea','question','debate','explain','why ',
    'what is','what are','how do','how does','meaning','origin','history',
    'curiosity','strange','weird','interesting','surprising','unknown',
    'consciousness','mind','brain','perception','reality','simulation',
    'universe','cosmic','space','time','physics','biology','evolution',
    'language','word','etymology','phrase','philosophy','ethics','logic',
    'film','movie','series','book','show','character','art','image','music',
    'food','cook','recipe','health','medical','body','symptom','drug',
    'politics','trump','election','democracy','law','rights',
    'humor','joke','sarcasm','expression','tone','style','voice',
    'memory','inference','personality','relationship','emotion',
    'technology','ai','gpt','claude','model','intelligence',
]

def score_title(title):
    tl = title.lower()
    score = 0
    for g in GOOD_SIGNALS:
        if g in tl:
            score += 1
    return score

def clean_text(content):
    """Extract text from a message content object."""
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, dict):
        parts = content.get('parts', [])
        if parts:
            p = parts[0]
            if isinstance(p, str):
                return p.strip()
            if isinstance(p, dict):
                # audio transcription
                if p.get('content_type') == 'audio_transcription':
                    return p.get('text', '').strip()
    return ''

def get_messages(convo):
    """Return list of (role, text) in approximate order — iterative."""
    mapping = convo.get('mapping', {})
    
    # Just iterate values directly, sorted by create_time if available
    items = []
    for k, v in mapping.items():
        m = v.get('message')
        if not m:
            continue
        role = m.get('author', {}).get('role', '')
        if role not in ('user', 'assistant'):
            continue
        t = m.get('create_time') or 0
        content = m.get('content', {})
        text = clean_text(content)
        if not text or len(text) < 10:
            continue
        if 'asset_pointer' in text or 'file-service://' in text:
            continue
        items.append((t, role, text))
    
    items.sort(key=lambda x: x[0])
    return [(role, text) for _, role, text in items]

def has_real_exchange(msgs):
    """True if there's actual back-and-forth with substance."""
    user_msgs = [t for r, t in msgs if r == 'user']
    if len(user_msgs) < 2:
        return False
    # Need at least one user message with real content (not just a URL or one word)
    substantive = [t for t in user_msgs if len(t) > 30 and not t.startswith('http')]
    return len(substantive) >= 1

def format_convo(title, msgs, max_exchanges=12):
    lines = [f"=== {title} ===", ""]
    count = 0
    for role, text in msgs:
        if count >= max_exchanges * 2:
            break
        label = 'J:' if role == 'user' else 'AI:'
        # Trim very long AI responses
        if role == 'assistant' and len(text) > 800:
            text = text[:800] + '...'
        lines.append(f"{label} {text}")
        lines.append("")
        count += 1
    return '\n'.join(lines)

# Main loop
files = sorted(glob.glob(os.path.expanduser('~/claude/mcp-server/matter/conversations_part_*.json')))

kept = 0
skipped_block = 0
skipped_shallow = 0

for f in files:
    try:
        with open(f) as fh:
            convos = json.load(fh)
    except Exception as e:
        print(f"Skip {f}: {e}")
        continue
    
    for c in convos:
        title = c.get('title', '').strip()
        if not title or len(title) < 3:
            continue
        
        tl = title.lower()
        
        # Hard block
        if any(b in tl for b in BLOCK_TITLE):
            skipped_block += 1
            continue
        
        # Skip generic
        if tl in ['new chat', 'untitled', 'new chat\n']:
            continue
        
        msgs = get_messages(c)
        
        if not has_real_exchange(msgs):
            skipped_shallow += 1
            continue
        
        # Write it
        safe_title = re.sub(r'[^a-zA-Z0-9_-]', '_', title)[:60]
        outpath = OUTDIR / f"{safe_title}.txt"
        
        # Don't overwrite - append index if collision
        if outpath.exists():
            i = 1
            while outpath.exists():
                outpath = OUTDIR / f"{safe_title}_{i}.txt"
                i += 1
        
        content = format_convo(title, msgs)
        outpath.write_text(content)
        kept += 1

print(f"Done. Kept: {kept}, blocked: {skipped_block}, too shallow: {skipped_shallow}")
print(f"Files in {OUTDIR}: {len(list(OUTDIR.glob('*.txt')))}")
