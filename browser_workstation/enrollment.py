"""Prepare or explicitly authorize a local connection plan. Never connects Chrome.

The receipt is configuration, not a credential and not proof of Chrome consent.
Windows/Chrome consent and client registration are separate, visible steps.
"""
from __future__ import annotations
import argparse
import json
import os
from pathlib import Path
import time
import uuid
from urllib.parse import urlsplit
from .backend import origin

ROOT = Path(__file__).resolve().parents[1]

def prepare_plan(origins=(), file_roots=(), *, directory=None, all_web=False):
    directory = Path(directory or ROOT/'state'/'enrollment').resolve()
    for url in origins:
        parts=urlsplit(url)
        if parts.path not in ('','/') or parts.query or parts.fragment:
            raise ValueError('Use website origins, not page paths or query strings')
    approved_origins = sorted({origin(u) for u in origins})
    if not approved_origins and not all_web:
        raise ValueError('At least one explicit HTTP(S) origin is required')
    roots=[]
    for item in file_roots:
        path=Path(item)
        if not path.is_absolute() or not path.is_dir():
            raise ValueError('Upload roots must be existing absolute directories')
        roots.append(str(path.resolve()))
    return {
        'schema_version':1,'enabled':False,'mode':'enrolled',
        'web_scope':'all_http_https' if all_web else 'explicit_origins',
        'backend':'chrome-devtools-mcp','backend_version':'1.13.0',
        'browser_channel':'stable','allowed_origins':approved_origins,
        'allowed_file_roots':sorted(set(roots)),'user_reviewed':False,
        'receipt_path':str(directory/'enrollment.json'),
        'config_path':str(directory/'broker.json'),
        'state_dir':str(directory/'broker-state'),
        'effect':'Allow the local controller to request Chrome consent for these sites. Does not start Chrome, close tabs, copy cookies, or change Windows sign-in.',
    }

def _atomic_json(path, data):
    path=Path(path); path.parent.mkdir(parents=True,exist_ok=True)
    temporary=path.with_name(path.name+'.'+uuid.uuid4().hex+'.tmp')
    try:
        with temporary.open('x',encoding='utf-8') as stream:
            json.dump(data,stream,indent=2); stream.flush(); os.fsync(stream.fileno())
        os.replace(temporary,path)
    finally:
        if temporary.exists(): temporary.unlink()

def authorize_plan(plan, *, approved=False):
    if approved is not True:
        raise ValueError('Explicit approval of the displayed profile-connection scope is required')
    receipt={k:plan[k] for k in ('schema_version','mode','web_scope','backend','backend_version',
             'browser_channel','allowed_origins','allowed_file_roots')}
    receipt.update(enabled=True,user_reviewed=True,authorized_at=time.time(),chrome_consent_verified=False)
    if Path(plan['receipt_path']).exists():
        raise ValueError('Existing enrollment is preserved; review it before changing connection scope')
    config={'mode':'enrolled','web_scope':plan['web_scope'],'enrollment_path':plan['receipt_path'],
            'state_dir':plan['state_dir'],'allowed_origins':plan['allowed_origins'],
            'allowed_file_roots':plan['allowed_file_roots'],
            'request_timeout':30,'startup_timeout':60}
    # Config is harmless without an enabled receipt. Write receipt last.
    _atomic_json(plan['config_path'],config)
    _atomic_json(plan['receipt_path'],receipt)
    return {'config_path':plan['config_path'],'receipt_path':plan['receipt_path'],
            'chrome_connected':False,'codex_registered':False,'startup_installed':False}

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--origin',action='append',default=[])
    parser.add_argument('--all-web',action='store_true',help='Authorize ordinary HTTP(S) pages across the enrolled Chrome profile')
    parser.add_argument('--file-root',action='append',default=[])
    parser.add_argument('--approve-displayed-scope',action='store_true')
    args=parser.parse_args()
    plan=prepare_plan(args.origin,args.file_root,all_web=args.all_web)
    print(json.dumps(plan,indent=2))
    if args.approve_displayed_scope:
        print(json.dumps(authorize_plan(plan,approved=True),indent=2))

if __name__=='__main__':main()
