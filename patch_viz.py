#!/usr/bin/env python3
"""
Patch viz.html to add server switching between Cortex databases.
Usage: python3 patch_viz.py viz.html > viz_dual.html
"""
import sys

if len(sys.argv) < 2:
    print("Usage: python3 patch_viz.py viz.html > viz_dual.html", file=sys.stderr)
    sys.exit(1)

with open(sys.argv[1], 'r') as f:
    src = f.read()

errors = []

# ─── PATCH 1: CSS for server switcher ───
# Insert before the #btn-theme rule
CSS_ANCHOR = '#btn-theme{position:fixed;'
CSS_INSERT = """#server-switch{position:fixed;top:14px;right:calc(40% + 90px);z-index:91;background:none;border:1px solid #222;border-radius:3px;padding:2px 6px;font-size:9px;cursor:pointer;font-family:inherit;letter-spacing:.04em;color:#555;transition:all .2s;-webkit-appearance:none;appearance:none;outline:none;max-width:100px}
#server-switch:hover{border-color:#444;color:#999}
#server-switch:focus{border-color:#555;color:#aaa}
#server-switch option{background:#111;color:#ccc}
body.day #server-switch{border-color:#ccc;color:#aaa}
body.day #server-switch option{background:#fff;color:#333}
body.cloudy #server-switch{border-color:#444;color:#888}
body.cloudy #server-switch option{background:#2a2a2e;color:#ccc}
@media(max-width:900px){#server-switch{right:calc(45% + 90px)}}
@media(max-width:600px){#server-switch{right:calc(50% + 90px)}}
"""

if CSS_ANCHOR in src:
    src = src.replace(CSS_ANCHOR, CSS_INSERT + CSS_ANCHOR, 1)
else:
    errors.append("CSS anchor not found")

# ─── PATCH 2: HTML — replace hidden input with select ───
OLD_HTML = '<input type="hidden" id="server-url" value="https://cortex.fahrenheitrequited.dev" />'
NEW_HTML = '<select id="server-switch" title="Switch Cortex database"></select>'

if OLD_HTML in src:
    src = src.replace(OLD_HTML, NEW_HTML, 1)
else:
    errors.append("Hidden input not found")

# ─── PATCH 3: JS — mutable SERVER + switcher init ───
OLD_JS = "const SERVER=document.getElementById('server-url').value;"
NEW_JS = r"""// ═══ Server switching ═══
const SERVERS=[
  {label:'jeremy',url:'https://cortex.fahrenheitrequited.dev'},
  {label:'local',url:'http://localhost:8080'},
  {label:'autonomous',url:'http://localhost:8082'}
];
let SERVER=SERVERS[0].url;
(function initServerSwitch(){
  const sel=document.getElementById('server-switch');
  if(!sel)return;
  const saved=localStorage.getItem('cortex-server');
  SERVERS.forEach(s=>{
    const opt=document.createElement('option');
    opt.value=s.url;opt.textContent=s.label;
    if(saved===s.url)opt.selected=true;
    sel.appendChild(opt);
  });
  if(saved&&SERVERS.some(s=>s.url===saved))SERVER=saved;
  sel.addEventListener('change',()=>{
    SERVER=sel.value;
    localStorage.setItem('cortex-server',SERVER);
    switchServer();
  });
})();
function switchServer(){
  // Reset all state
  selectedIndex=-1;hoveredIndex=-1;hoveredCluster=-1;
  searchScores=null;timeFilter=null;
  viewStack=[];
  document.getElementById('search').value='';
  document.getElementById('search-clear').style.display='none';
  showPanelEmpty();
  // Show loader and reconnect
  const loader=document.getElementById('loader');
  loader.classList.remove('gone');
  // Kill existing websocket if any
  if(window._vizWs){try{window._vizWs.close();}catch(e){}}
  connect().then(()=>{
    // Reconnect websocket to new server
    try{
      const ws=new WebSocket(SERVER.replace('http','ws')+'/ws/viz');
      ws.onmessage=e=>{try{loadData(JSON.parse(e.data),true);}catch(er){}};
      ws.onerror=()=>{};
      window._vizWs=ws;
    }catch(e){}
  });
}"""

if OLD_JS in src:
    src = src.replace(OLD_JS, NEW_JS, 1)
else:
    errors.append("SERVER const not found")

# ─── PATCH 4: Make connect() async/awaitable ───
# Change connect from fire-and-forget to returning a promise
OLD_CONNECT = "async function connect(){"
NEW_CONNECT = "async function connect(){" # same signature, but need to check it returns

# ─── PATCH 5: Store websocket reference ───
OLD_WS = "try{const ws=new WebSocket(SERVER.replace('http','ws')+'/ws/viz');"
NEW_WS = "try{window._vizWs=new WebSocket(SERVER.replace('http','ws')+'/ws/viz');const ws=window._vizWs;"

if OLD_WS in src:
    src = src.replace(OLD_WS, NEW_WS, 1)
else:
    errors.append("WebSocket init not found (non-critical)")

# ─── PATCH 6: Update enrich-status to show which server ───
OLD_STATUS = "statusEl.textContent=parts.join(' · ');"
NEW_STATUS = """const sel=document.getElementById('server-switch');
    const srvLabel=sel?sel.options[sel.selectedIndex]?.textContent:'';
    if(srvLabel)parts.unshift(srvLabel);
    statusEl.textContent=parts.join(' · ');"""

if OLD_STATUS in src:
    src = src.replace(OLD_STATUS, NEW_STATUS, 1)
else:
    errors.append("Status line not found (non-critical)")

# ─── PATCH 7: Reset timeline state on switch ───
# Already handled in switchServer() above via timeFilter=null
# But also need to reset tlPct handles
# This is handled — switchServer sets timeFilter=null and tlPct isn't referenced
# because initTimeline() is called inside rebuildFromEntries()

# Report
if errors:
    print(f"Warnings: {'; '.join(errors)}", file=sys.stderr)

sys.stdout.write(src)
print(f"\nPatched successfully ({len(errors)} warnings)", file=sys.stderr)
