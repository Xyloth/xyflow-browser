"""Read-only observations of isolated loopback editor fixtures. No user profile."""
import json
from pathlib import Path
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from browser_workstation.backend import GoogleBackend
from browser_workstation.errors import BrowserError

CASES = {
    'blank': '<iframe title="Blank editor"></iframe>',
    'write': '''<iframe id="editor" title="Written editor"></iframe><script>
const d=document.querySelector('#editor').contentDocument;d.open();d.write('<body contenteditable="true" aria-label="Editor body"><p>Written editor content</p></body>');d.close();</script>
<button onclick="document.querySelector('#editor').srcdoc='<body contenteditable=true aria-label=Replacement><p>Replacement editor content</p></body>'">Replace editor document</button>''',
    'srcdoc': '<iframe title="Source editor" srcdoc="<body contenteditable=true aria-label=Editor><p>Source editor content</p></body>"></iframe>',
    'hidden': '<iframe title="Hidden frame" style="display:none"></iframe><textarea aria-label="Raw HTML">Raw editor content</textarea>',
    'hidden-write': '''<iframe id="editor" title="Hidden written frame" style="display:none"></iframe><textarea aria-label="Raw HTML" oninput="document.querySelector('#raw-status').textContent='Raw edit: '+this.value">Raw editor content</textarea><p id="raw-status" role="status">Raw edit ready</p><script>
const d=document.querySelector('#editor').contentDocument;d.open();d.write('<body contenteditable="true">Hidden editor content</body>');d.close();</script>''',
    'opaque': '<iframe title="Opaque child" sandbox srcdoc="<p>Opaque text</p>"></iframe>',
}

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_): pass
    def do_GET(self):
        body = ('<!doctype html><meta charset=utf-8><title>Editor fixture</title><h1>Outer editor page</h1>' + CASES.get(self.path[1:], '')).encode()
        self.send_response(200);self.send_header('Content-Type','text/html');self.send_header('Content-Length',str(len(body)));self.end_headers()
        try:self.wfile.write(body)
        except (BrokenPipeError,ConnectionResetError):pass


class FixtureServer(ThreadingHTTPServer):
    def handle_error(self,request,client_address):
        if not isinstance(sys.exc_info()[1],(ConnectionResetError,BrokenPipeError)):
            super().handle_error(request,client_address)


class EditorFixture:
    """Owned loopback fixture: /write, /hidden-write, /blank, /srcdoc, /opaque."""
    def __enter__(self):
        self.server=FixtureServer(('127.0.0.1',0),Handler)
        self.server.daemon_threads=True
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True);self.thread.start()
        self.origin=f'http://127.0.0.1:{self.server.server_port}'
        return self

    def __exit__(self, *_):
        self.server.shutdown();self.server.server_close();self.thread.join(3)


if __name__ == '__main__':
    with EditorFixture() as fixture, tempfile.TemporaryDirectory(prefix='editor-owned-',dir=ROOT/'state',ignore_cleanup_errors=True) as state:
        backend=GoogleBackend({'project_root':str(ROOT),'mode':'test','state_dir':state,'allowed_origins':[fixture.origin],'request_timeout':30})
        try:
            for name in CASES:
                page=backend.new_page(fixture.origin+'/'+name)['id']
                raw=backend._browser_request('workstation/document_identity',{'pageId':page})
                print(json.dumps({'case':name,'identity':raw}),flush=True)
                try:
                    observed=backend.observe(page)
                    print(json.dumps({'case':name,'observed':True,'snapshot':observed['snapshot']}),flush=True)
                except BrowserError as error:
                    print(json.dumps({'case':name,'observed':False,'error':error.as_dict()}),flush=True)
        finally:
            backend.close()
