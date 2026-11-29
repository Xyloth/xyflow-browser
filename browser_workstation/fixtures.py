"""Owned loopback-only acceptance pages. No real credentials or external services."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading

PAGE = b'''<!doctype html><html><head><title>Workstation acceptance fixture</title></head>
<body><h1>Browser control acceptance</h1>
<label>Recipient <input aria-label="Recipient" id="recipient" autocomplete="off"></label>
<label>Dummy password <input aria-label="Dummy password" id="password" type="password" autocomplete="off"></label>
<button id="submit">Submit once</button><a href="/next">Next page</a>
<label>Attach fixture <input type="file" aria-label="Attach fixture" id="attachment"></label>
<p id="result" role="status">Ready</p>
<button id="delayed" hidden>Delayed action</button>
<script>
document.getElementById('submit').onclick=async()=>{
 const r=await fetch('/commit',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({recipient:document.getElementById('recipient').value})});
 const v=await r.json();document.getElementById('result').textContent='Submission recorded: '+v.count;
};
document.getElementById('attachment').onchange=()=>{document.getElementById('result').textContent='File selected';};
setTimeout(()=>{document.getElementById('delayed').hidden=false;},500);
document.getElementById('delayed').onclick=()=>{document.getElementById('result').textContent='Delayed action completed';};
</script></body></html>'''

class FixtureServer:
    def __init__(self):
        self.count = 0
        self.lock = threading.Lock()
        owner = self
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_): pass
            def do_GET(self):
                if self.path == '/next':
                    body = b'<!doctype html><title>Next fixture page</title><h1>Navigation verified</h1>'
                elif self.path == '/complete':
                    body = b'<!doctype html><title>XyFlow Browser Controller - Ready</title><h1>Browser controller test completed</h1><p>This is a local test page. See the acceptance report for verified results.</p>'
                elif self.path == '/favicon.ico':
                    body = b''
                else:
                    body = PAGE
                self.send_response(200)
                self.send_header('Content-Type', 'text/html; charset=utf-8')
                self.send_header('Content-Security-Policy', "default-src 'self'; script-src 'unsafe-inline'; connect-src 'self'")
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            def do_POST(self):
                if self.path != '/commit':
                    self.send_error(404); return
                length = int(self.headers.get('Content-Length', '0'))
                if length > 8192:
                    self.send_error(413); return
                self.rfile.read(length)  # Dummy fixture data is deliberately not retained.
                with owner.lock:
                    owner.count += 1
                    count = owner.count
                body = json.dumps({'count': count}).encode()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers(); self.wfile.write(body)
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.server.daemon_threads = True
        self.origin = f'http://127.0.0.1:{self.server.server_port}'
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
    def start(self):
        self.thread.start(); return self
    def close(self):
        self.server.shutdown(); self.server.server_close(); self.thread.join(3)
    def __enter__(self): return self.start()
    def __exit__(self, *_): self.close()
