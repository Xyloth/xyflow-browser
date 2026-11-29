"""Read-only local prerequisites. Never starts Chrome, a broker, or model calls."""
from __future__ import annotations
import argparse
import importlib.metadata
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]

def node_supported(version: str) -> bool:
    try:
        major, minor, *_ = [int(x) for x in version.strip().removeprefix('v').split('.')]
        return major == 20 and minor >= 19 or major == 22 and minor >= 12 or major >= 23
    except (ValueError, TypeError):
        return False

def read_version(path: Path):
    try: return json.loads(path.read_text(encoding='utf-8-sig')).get('version')
    except (OSError, ValueError, AttributeError): return None

def inspect(root: Path = ROOT):
    checks = []
    def add(name, passed, detail): checks.append({'check': name, 'passed': bool(passed), 'detail': detail})
    add('windows', os.name == 'nt', 'Windows named-pipe transport')
    add('python', sys.version_info >= (3,12), sys.version.split()[0])
    for package, expected in [('mcp','1.28.1'), ('pywin32','312')]:
        try: actual = importlib.metadata.version(package)
        except importlib.metadata.PackageNotFoundError: actual = None
        add(package, actual == expected, actual or 'not installed')
    node, version = shutil.which('node'), None
    if node:
        try:
            result = subprocess.run([node,'--version'],capture_output=True,text=True,timeout=10)
            if result.returncode == 0: version = result.stdout.strip()
        except (OSError,subprocess.TimeoutExpired): pass
    add('node', bool(version and node_supported(version)), version or 'not available')
    backend_version = read_version(root/'node_modules'/'chrome-devtools-mcp'/'package.json')
    add('chrome_devtools_mcp', backend_version == '1.13.0', backend_version or 'not installed')
    add('adapter_source', (root/'run_mcp.py').is_file(), 'run_mcp.py')
    add('broker_source', (root/'run_broker.py').is_file(), 'run_broker.py')
    chrome_paths = [Path(os.environ[v])/'Google'/'Chrome'/'Application'/'chrome.exe'
                    for v in ('PROGRAMFILES','PROGRAMFILES(X86)','LOCALAPPDATA') if os.environ.get(v)]
    return {'schema_version':1,'dependencies_ready':all(c['passed'] for c in checks), 'checks':checks,
            'chrome_found_in_standard_location':any(path.is_file() for path in chrome_paths),
            'enrollment_file_present':(root/'state'/'enrollment'/'enrollment.json').is_file(),
            'connection_tested':False,'browser_started':False,'settings_changed':False,'model_calls':0,
            'next_step':'Review docs/INSTALL.md for separate enrollment, Chrome consent and client registration.'}

def main():
    parser=argparse.ArgumentParser(description=__doc__); parser.add_argument('--json',action='store_true')
    args=parser.parse_args(); result=inspect()
    if args.json: print(json.dumps(result,indent=2))
    else:
        for item in result['checks']: print(('OK   ' if item['passed'] else 'FAIL ')+item['check']+': '+item['detail'])
        print('Chrome in standard location: '+str(result['chrome_found_in_standard_location']))
        print(result['next_step']); print('No connection, broker, registration, startup task or model request was initiated.')
    raise SystemExit(0 if result['dependencies_ready'] else 1)

if __name__=='__main__': main()
