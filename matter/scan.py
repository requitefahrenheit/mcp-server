import json, glob, os

BLOCK = [
    'prime','primality','ohip','quintagon','modular','cyclotomic','pocklington',
    'factoring','zorp','invariant','algebraic','erdos','proof','theorem',
    'conjecture','number theory','rsa','certif','composite','ecpp','lucas',
    'fermat','aks','divisor','polynomial','gcd','arithmetic','integer','qed',
    'edifice','partition number','tao paper',
    'xmt','bleu','wmt','arff','benchmark','langid','tokeniz','regression',
    'classifier','mtqe','language model','training data','fine tun',
    'language pair','corpora','translation','decoder','encoder','nlp',
    'appointments','calendar','portfolio','cash flow','expenses','stock',
    'trade','pharma','broker','holdings','credit card','debit card',
    'identity theft','uber','amazon','att ','freeze','chores','expense',
    'gpu','aws','safari tab','api key','stateful api','ip lawyer',
    'challenge set','tone dataset','field extension','restart protocol',
    'post-mortem','simulating dialog','inventory breakdown',
    'manual ','pachinko','etale','lifting invariant','negative knowledge',
    'theoretical domain','research help request','add to timeline',
    'credit freeze','account security','debit card activation'
]

files = sorted(glob.glob(os.path.expanduser('~/claude/mcp-server/matter/conversations_part_*.json')))

results = []
for f in files:
    try:
        with open(f) as fh:
            convos = json.load(fh)
    except:
        continue
    for c in convos:
        title = c.get('title','').strip()
        tl = title.lower()
        if any(s in tl for s in BLOCK):
            continue
        if len(title) < 4 or tl in ['new chat','untitled']:
            continue
        msgs = []
        for v in c.get('mapping',{}).values():
            m = v.get('message')
            if not m: continue
            if m.get('author',{}).get('role') != 'user': continue
            content = m.get('content',{})
            if isinstance(content, dict):
                parts = content.get('parts',[])
                text = str(parts[0]).strip() if parts else ''
            else:
                text = str(content).strip()
            if 'asset_pointer' in text or len(text) < 20:
                continue
            if text.startswith("{'content_type'"):
                continue
            msgs.append(text)
        if not msgs:
            continue
        results.append((title, msgs[0]))

print(f'Total: {len(results)}')
for t, m in results:
    print(f'### {t}')
    print(m[:180])
    print()
