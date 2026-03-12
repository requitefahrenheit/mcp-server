#!/usr/bin/env python3
"""
Ingest final100 conversations into OpenMind as diary-style notes.
Each file becomes one node of type 'note', with:
  - label: conversation title
  - content: diary-entry framing with the real exchange preserved
  - tags derived from topic cluster
Uses the OpenMind MCP via HTTP directly.
"""

import json, os, re, time
from pathlib import Path
import urllib.request

FINAL = Path(os.path.expanduser('~/claude/mcp-server/matter/final100'))
OM_URL = 'https://om.fahrenheitrequited.dev/mcp?token=' + os.environ.get('RWX_TOKEN', 'emc2ymmv') + ''

# Topic tags by filename pattern
TAG_MAP = [
    (['cosmic','expansion','black_hole','fermi','4d','rotation','local_realism','techno_sig','proxima'], ['cosmology','physics','reality']),
    (['simulation','alien','gnostic','ancient_perspect','tree_of_cog'], ['consciousness','reality','story']),
    (['word_for','fig_tree','revelation','genesis','ethics_qua','chromo','effect_of_impact','odd_swimming','boomerang'], ['language','philosophy','ideas']),
    (['brain_vs_gpt','ai_native','agi_secrecy','ai_and_life','ai_math','ai_video','calendar_infer','living_diary','openai_assist','about_the_assist','interaction_optim','unused_assistant','advanced_voice','bicameral'], ['ai','technology','self-awareness']),
    (['artemis','cult_deprog','asian_cube','best_asian','apple_tv','european_sf','starfleet','frank_lloyd','eddington','batman','weapon_in_grav','top_movies','first_rock','bad_bad_hats'], ['culture','film','tv','books']),
    (['copd','anti_aging','alzheimer','shingles','hemophilia','flonase','maxillary','toothache','burning_sens','antidepressant','benefits_of_quit','recreational_ket','drunk_after','surface_tension','sinus_vol','aspirin','albuterol','4_leaf'], ['health','body','medicine']),
    (['la_trump','trump_greenland','backsliding','ai_failure','longevity'], ['politics','world']),
    (['julian','body_language','toddler','role_playing','bank_account','car_idle','cat_scratch','helen_keller','seahorse','aa_terms','french_cit'], ['personal','social']),
    (['story_writing','scp_to_veo','sentiment_about','cost_breakdown','reply_style','image_for_us','no_response_req','anubis'], ['creative','generative']),
    (['unexpected_1975','adjectives_for','hey_jeremy','behavior_pref','birthday_inq','manual','ai_and_consciousness','ai_models_behav','ai_in_2030','blue_lights','blonde_woman','article_summary'], ['meta','self','memory']),
]

def get_tags(filename):
    fl = filename.lower()
    tags = ['diary', 'chatgpt-conversation']
    for patterns, topic_tags in TAG_MAP:
        if any(p in fl for p in patterns):
            tags.extend(topic_tags)
            break
    return list(set(tags))

def make_diary_content(title, raw_text):
    """Convert raw conversation into a diary-entry style note."""
    lines = raw_text.strip().split('\n')
    # Strip the === title === header
    body_lines = [l for l in lines if not l.startswith('===')]
    body = '\n'.join(body_lines).strip()
    
    # Trim to reasonable length (~2000 chars) but keep the real voice
    if len(body) > 2500:
        body = body[:2500] + '\n[...continued]'
    
    return f"""[Diary — from ChatGPT conversation: "{title}"]

{body}"""

def add_to_openmind(label, content, tags, node_type='note'):
    """Call OpenMind add_node via MCP HTTP."""
    payload = {
        "jsonrpc": "2.0",
        "method": "tools/call",
        "id": 1,
        "params": {
            "name": "add_node",
            "arguments": {
                "label": label,
                "content": content,
                "node_type": node_type
            }
        }
    }
    data = json.dumps(payload).encode()
    req = urllib.request.Request(
        OM_URL,
        data=data,
        headers={'Content-Type': 'application/json'},
        method='POST'
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            result = json.loads(resp.read())
            return result
    except Exception as e:
        return {'error': str(e)}

files = sorted(FINAL.glob('*.txt'))
print(f'Ingesting {len(files)} files into OpenMind...')

results = []
for i, f in enumerate(files):
    raw = f.read_text()
    # Get title from first line
    m = re.match(r'=== (.+) ===', raw.split('\n')[0])
    title = m.group(1).strip() if m else f.stem.replace('_', ' ')
    
    content = make_diary_content(title, raw)
    tags = get_tags(f.stem)
    
    result = add_to_openmind(title, content, tags)
    status = 'ok' if 'error' not in str(result) else 'ERR'
    print(f'  {i+1:3}. [{status}] {title[:55]}')
    results.append((title, status))
    time.sleep(0.3)  # be polite

ok = sum(1 for _, s in results if s == 'ok')
print(f'\nDone: {ok}/{len(files)} added to OpenMind')
