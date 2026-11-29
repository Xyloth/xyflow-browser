"""Real isolated Chrome demo: lease contention and duplicate-request suppression.

No account, model, public website, installed broker or existing browser profile
is used. Screenshots contain only the synthetic local page below.
"""
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import argparse
import json
import shutil
import sys
import tempfile
import threading
import time

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from browser_workstation.backend import GoogleBackend
from browser_workstation.core import Controller

PAGE='''<!doctype html><html lang="en"><head><meta charset="utf-8"><title>XyFlow reliability demo</title>
<style>body{background:#101a28;color:#edf4ff;font:14px system-ui;margin:0;padding:20px}main{max-width:1020px;margin:auto}.tag{color:#5ce2c2;font-size:12px;letter-spacing:2px}h1{font-size:28px;line-height:1.1;margin:10px 0}p{color:#b7c6d9;line-height:1.4;margin:8px 0}.grid{display:grid;grid-template-columns:repeat(3,1fr);gap:12px;margin:12px 0}.card{background:#18273b;border:1px solid #314561;border-radius:14px;padding:14px}.value{font-size:26px;color:#65e5c4;font-weight:700;display:block;min-height:36px}button{font:inherit;background:#65e5c4;border:0;border-radius:8px;padding:10px 18px;color:#10221f;cursor:pointer}small{display:block;color:#91a5bf;margin-top:10px;font-size:11px}#result{min-height:20px}code{color:#65e5c4}</style></head>
<body><main><div class="tag">XYFLOW BROWSER / CONTROLLED LOCAL DEMO</div>
<h1>Two agents. One recorded submission.</h1>
<div class="grid"><div class="card">Fixture submissions<span class="value" id="count">0</span>Counted by the local HTTP server</div><div class="card">Second agent<span class="value" id="lease">Waiting</span>Result of the competing lease request</div><div class="card">Repeated request<span class="value" id="replay">Waiting</span>Result from the controller's receipt</div></div>
<button id="submit">Submit once</button><p id="result" role="status">Ready</p>
<small>Real isolated Chrome. Synthetic local transaction. No account, real payment or model call.<br>This demonstrates a tested case, not a universal exactly-once guarantee.</small>
<script>document.querySelector('#submit').onclick=async()=>{const r=await fetch('/commit',{method:'POST'});const d=await r.json();document.querySelector('#result').textContent='Submission recorded: '+d.count;};setInterval(async()=>{const d=await(await fetch('/status')).json();for(const k of ['count','lease','replay'])document.getElementById(k).textContent=d[k];},150);</script></main></body></html>'''

def run(screenshot=False):
    state={'count':0,'lease':'Waiting','replay':'Waiting'}
    lock=threading.Lock()
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args): pass
        def send(self,payload,kind):
            self.send_response(200);self.send_header('Content-Type',kind);self.send_header('Content-Length',str(len(payload)));self.end_headers();self.wfile.write(payload)
        def do_GET(self):
            if self.path=='/status':
                with lock: body=json.dumps(state).encode()
                self.send(body,'application/json');return
            self.send(PAGE.encode(),'text/html; charset=utf-8')
        def do_POST(self):
            if self.path!='/commit':self.send_error(404);return
            with lock:
                state['count']+=1;body=json.dumps({'count':state['count']}).encode()
            self.send(body,'application/json')
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
    server.daemon_threads=True
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    checks=[]
    def check(name,ok):
        checks.append({'name':name,'passed':bool(ok)})
        if not ok: raise AssertionError(name)
    try:
        with tempfile.TemporaryDirectory(prefix='xyflow-public-demo-') as directory:
            origin=f'http://127.0.0.1:{server.server_address[1]}'
            backend=GoogleBackend({'mode':'test','project_root':str(ROOT),'state_dir':str(Path(directory)/'browser'),
                'allowed_origins':[origin],'allowed_file_roots':[],'request_timeout':30,'startup_timeout':60})
            controller=Controller(backend,Path(directory)/'ledger')
            try:
                def call(method,params=None,actor='demo-a'):
                    return controller.dispatch(method,params or {},actor)
                status=call('status')
                opened=call('open_page',{'url':origin+'/','expected_epoch':status['epoch'],'request_id':'demo-open'})
                check('isolated_page_opened',opened.get('ok'))
                page=opened['result']['id']
                lease=call('acquire',{'page_id':page,'ttl':120})
                check('first_agent_holds_lease',lease.get('ok'))
                conflict=call('acquire',{'page_id':page,'ttl':120},'demo-b')
                check('second_agent_cannot_override_lease',not conflict.get('ok') and conflict['error']['code']=='LEASE_BUSY')
                state['lease']='Blocked'
                observation=call('observe',{'page_id':page})
                check('fresh_target_observed',observation.get('ok') and observation['page']['url']==origin+'/')
                action={'page_id':page,'lease_token':lease['lease_token'],'expected_epoch':observation['epoch'],
                    'observation_token':observation['observation_token'],'request_id':'demo-submit',
                    'target':{'role':'button','name':'Submit once'},'expect':{'text':'Submission recorded: 1'}}
                first=call('click',action)
                check('submission_postcondition_verified',first.get('ok') and first.get('verification')=='postcondition_passed')
                repeated=call('click',action)
                check('repeat_returns_receipt_without_dispatch',repeated.get('replayed') and repeated.get('dispatched') is False)
                check('local_server_received_only_one_submission',state['count']==1)
                state['replay']='Suppressed'
                for _ in range(15):
                    current=call('observe',{'page_id':page})
                    if 'Suppressed' in current.get('page',{}).get('snapshot',''):break
                    time.sleep(.15)
                check('result_visible_on_page','Suppressed' in current.get('page',{}).get('snapshot',''))
                if screenshot:
                    capture=call('screenshot',{'page_id':page})
                    check('synthetic_screenshot_captured',capture.get('ok'))
                    destination=ROOT/'docs'/'assets'/'reliability-demo.jpg';destination.parent.mkdir(parents=True,exist_ok=True)
                    shutil.copyfile(capture['result']['artifact_path'],destination)
                call('release',{'page_id':page,'lease_token':lease['lease_token']})
            finally:
                controller.close()
    finally:
        server.shutdown();server.server_close();thread.join(5)
    report={'kind':'real_isolated_chrome_demo','checked_at_utc':datetime.now(timezone.utc).isoformat(),
            'model_api_calls':0,'user_profile_used':False,'fixture_submission_count':state['count'],
            'checks':checks,'passed':all(c['passed'] for c in checks)}
    output=ROOT/'test-results'/'reliability-demo.json';output.parent.mkdir(exist_ok=True)
    output.write_text(json.dumps(report,indent=2)+'\n',encoding='utf-8')
    print(json.dumps(report,indent=2))

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--screenshot',action='store_true')
    run(parser.parse_args().screenshot)
