"""Local synthetic keyboard, drag, navigation and reader acceptance fixtures.

No coursework, accounts, credentials, external resources or saved passwords.
"""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading

EXERCISE = '''<!doctype html><meta charset="utf-8"><title>XyFlow capability fixture</title>
<style>button{padding:14px;margin:5px}.zone{margin:8px;padding:30px;border:2px solid #555;width:180px}</style>
<nav aria-label="Fixture navigation">Navigation outside main</nav>
<main aria-label="Exercise"><h1>Keyboard and drag fixture</h1>
<section aria-label="Ordering"><div id="items"></div><p role="status" id="order">Order: Alpha, Beta, Gamma, Delta, Epsilon, Zeta</p></section>
<section aria-label="Matching"><button id="match">Match item</button><p role="status" id="matching">Unmatched</p></section>
<section aria-label="Drag exercise"><button draggable="true" id="drag">Drag source</button>
<div role="region" aria-label="Drop zone 1" class="zone">First zone</div>
<div role="region" aria-label="Drop zone 2" class="zone" id="drop">Second zone</div>
<p role="status" id="dragresult">Not dropped</p></section>
<label>Edit sample <input aria-label="Edit sample" id="edit" autocomplete="off"></label>
<p role="status" id="editresult">Edit length: 0</p>
<button id="nav">Navigate once</button><button id="popup">Open child</button>
<a href="/reading">Read synthetic chapter</a></main>
<footer>Footer outside main</footer>
<script>
const record=(kind)=>fetch('/event',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({kind})});
edit.oninput=()=>{editresult.textContent='Edit length: '+edit.value.length};
let values=['Alpha','Beta','Gamma','Delta','Epsilon','Zeta'];let chosen=null;let cursor=0;
function render(){items.replaceChildren(...values.map(v=>{let b=document.createElement('button');b.textContent=v;b.onclick=()=>b.focus();return b}));order.textContent='Order: '+values.join(', ')}render();
document.addEventListener('keydown',e=>{
 if(e.target.closest('#items')){
  if(e.code==='Space'){e.preventDefault();if(chosen===null){chosen=e.target.textContent;cursor=0;order.textContent='Picked '+chosen+'; destination 1';}
   else {let moving=chosen;values.splice(values.indexOf(moving),1);values.splice(cursor,0,moving);chosen=null;render();[...items.children].find(b=>b.textContent===moving).focus();record('order');}}
  else if(chosen!==null&&['ArrowDown','ArrowUp'].includes(e.key)){e.preventDefault();cursor=Math.max(0,Math.min(5,cursor+(e.key==='ArrowDown'?1:-1)));order.textContent='Picked '+chosen+'; destination '+(cursor+1);record('arrow');}
 }
 if(e.target.id==='match'){
  if(e.code==='Space'){e.preventDefault();if(e.target.dataset.picked!=='yes'){e.target.dataset.picked='yes';cursor=0;matching.textContent='Matching destination 1';}
   else{e.target.dataset.picked='no';matching.textContent='Matched zone '+(cursor+1);record('match');}}
  else if(e.target.dataset.picked==='yes'&&['ArrowDown','ArrowUp'].includes(e.key)){e.preventDefault();cursor=Math.max(0,Math.min(2,cursor+(e.key==='ArrowDown'?1:-1)));matching.textContent='Matching destination '+(cursor+1);}
 }
});
drag.ondragstart=e=>{e.dataTransfer.setData('text/plain','synthetic-drag');e.dataTransfer.effectAllowed='move'};
drop.ondragover=e=>{e.preventDefault();e.dataTransfer.dropEffect='move'};
drop.ondrop=e=>{e.preventDefault();if(e.dataTransfer.getData('text/plain')==='synthetic-drag'){dragresult.textContent='Dropped in zone 2';record('drag')}};
nav.onclick=async()=>{await record('navigate');location.href='/next'};
popup.onclick=()=>window.open('/popup','_blank');
</script>'''

POPUP = '''<!doctype html><title>Owned child fixture</title><h1>Child fixture</h1>
<button id="close">Back to fixture</button><script>
document.getElementById('close').onclick=async()=>{await fetch('/event',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({kind:'close'})});window.close()};
</script>'''


class CapabilityFixture:
    def __init__(self):
        self.counts = {}
        self.lock = threading.Lock()
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_GET(self):
                if self.path == '/popup':
                    content = POPUP
                elif self.path == '/next':
                    content = '<!doctype html><title>Destination</title><main aria-label="Destination"><h1>Navigation arrived once</h1><a href="/exercise">Exercise</a></main>'
                elif self.path == '/reading':
                    paragraphs = ''.join(f'<p>Paragraph {i:03d}: synthetic reading content with Unicode café and symbols. ' + ('NEEDLE-140 context before and after. ' if i == 140 else '') + 'This text has no course or account content.</p>' for i in range(250))
                    content = '<!doctype html><title>Synthetic reader</title><nav>Outside reader navigation</nav><main aria-label="Synthetic reader"><h1>Bounded reader</h1>' + paragraphs + '</main><footer>Outside reader footer</footer>'
                elif self.path == '/favicon.ico':
                    content = ''
                else:
                    content = EXERCISE
                body = content.encode('utf-8')
                self.send_response(200)
                self.send_header('Content-Type', 'text/html; charset=utf-8')
                self.send_header('Content-Security-Policy', "default-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'")
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                if self.path != '/event':
                    self.send_error(404)
                    return
                try:
                    length = int(self.headers.get('Content-Length', '0'))
                    if not 0 < length <= 256:
                        raise ValueError()
                    payload = json.loads(self.rfile.read(length))
                    kind = payload['kind']
                    if kind not in {'order', 'arrow', 'match', 'drag', 'navigate', 'close'}:
                        raise ValueError()
                except (ValueError, KeyError, TypeError):
                    self.send_error(400)
                    return
                with owner.lock:
                    owner.counts[kind] = owner.counts.get(kind, 0) + 1
                self.send_response(204)
                self.send_header('Content-Length', '0')
                self.end_headers()

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.server.daemon_threads = True
        self.origin = f'http://127.0.0.1:{self.server.server_port}'
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(3)
