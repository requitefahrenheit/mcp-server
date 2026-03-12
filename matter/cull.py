#!/usr/bin/env python3
"""
Read all .txt files in ./good/, score them, keep top 100, move to ./best/

Scoring criteria:
- Real back-and-forth (multiple exchanges)
- Jeremy asking something genuinely curious, not logistical
- Unexpected turns, tangents, pushback
- Personal voice visible
- Not just Q&A lookup (one question, one answer, done)
"""

import os, re, shutil
from pathlib import Path

GOOD = Path(os.path.expanduser('~/claude/mcp-server/matter/good'))
BEST = Path(os.path.expanduser('~/claude/mcp-server/matter/best'))
BEST.mkdir(exist_ok=True)

# Patterns that lower score
DULL = [
    'how do i','how to','what is the','look up','search for','find me',
    'remind me','add to','memorize','create a list','give me a link',
    'what time','what date','what number','phone number','address',
    'subscription','password','settings','install','update ',
    'iphone','safari','siri','imovie','grok video','slow mo',
    'can you do','is there a way','how can i',
]

# Patterns that raise score  
RICH = [
    # intellectual curiosity
    'i\'ve never understood','i\'ve been thinking','i wonder','what does it mean',
    'i had a thought','i have an idea','i have a theory','that\'s interesting',
    'i noticed','i\'ve noticed','why does','why is it','how come',
    'what would happen','what if','is it possible','could it be',
    # pushback / engagement
    'no,','not those','not quite','that\'s not','you do that a lot',
    'wait,','actually,','hmm','i\'m not sure','i disagree',
    # story / creative
    'i have an idea for a story','i want to write','story','novel','character',
    'scene','narrative','fiction','screenplay',
    # personal reflection  
    'i have something','i want to hash','i\'ve been','it\'s about','confession',
    'worried about','i feel','makes me','something i',
    # surprise / delight
    'really?','wow','awww','oh wow','that\'s wild','fascinating',
    'i didn\'t know','i had no idea','never thought',
    # tangents
    'speaking of','that reminds me','while we\'re at it','also',
    # testing the AI
    'based on our conversations','what have you inferred','do you remember',
    'what do you think of me','how do you feel',
]

def score(filepath):
    text = filepath.read_text(lower=False)
    tl = text.lower()
    lines = text.strip().split('\n')
    
    # Count exchanges
    j_lines = [l for l in lines if l.startswith('J:')]
    ai_lines = [l for l in lines if l.startswith('AI:')]
    n_exchanges = min(len(j_lines), len(ai_lines))
    
    score = 0
    
    # Exchange depth
    score += min(n_exchanges * 3, 24)  # up to 8 exchanges = 24 pts
    
    # Dull signals
    for d in DULL:
        if d in tl[:500]:  # only in first message
            score -= 3
    
    # Rich signals
    for r in RICH:
        if r in tl:
            score += 4
    
    # Length of Jeremy's messages (longer = more engaged)
    j_total = sum(len(l) for l in j_lines)
    score += min(j_total // 100, 10)
    
    # Penalize very short convos
    if n_exchanges < 2:
        score -= 20
    
    # Penalize if first J message is just a URL
    if j_lines and j_lines[0].strip().startswith('J: http'):
        score -= 15
    
    # Penalize pure lookup titles
    title_match = re.match(r'=== (.+) ===', lines[0]) if lines else None
    title = title_match.group(1).lower() if title_match else ''
    lookup_titles = ['tips','fix','help','setup','error','install','how to',
                     'guide','method','technique','information','overview',
                     'explained','explanation','update','pricing','comparison']
    if any(t in title for t in lookup_titles):
        score -= 8
    
    return score

# Score all files
files = list(GOOD.glob('*.txt'))
scored = []
for f in files:
    try:
        s = score(f)
        scored.append((s, f))
    except Exception as e:
        pass

scored.sort(key=lambda x: -x[0])

# Copy top 100
for i, (s, f) in enumerate(scored[:100]):
    dest = BEST / f.name
    shutil.copy2(f, dest)
    print(f"{i+1:3}. [{s:4}] {f.stem}")

print(f"\nDone. {len(scored)} scored, top 100 in {BEST}")
