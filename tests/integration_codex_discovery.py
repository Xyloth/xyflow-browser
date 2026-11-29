"""Fresh installed Codex process discovers the registered MCP server.

Uses the installed app-server JSON-RPC API, without creating a conversation,
starting a model turn, changing config, or interacting with existing apps.
Only sanitized target-server metadata is persisted.
"""
from __future__ import annotations
import json
import os
from pathlib import Path
import queue
import shutil
import subprocess
import threading
import time

ROOT = Path(__file__).resolve().parents[1]


def run():
    executable = shutil.which('codex')
    if not executable:
        raise RuntimeError('Installed Codex executable not found')
    report = {'kind': 'fresh_installed_codex_app_server_mcp_discovery',
              'started_at': time.time(), 'model_turns': 0, 'new_conversations': 0,
              'config_changes': False, 'existing_codex_restarted': False}
    process = subprocess.Popen([executable, 'app-server', '--listen', 'stdio://'],
        cwd=str(ROOT), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, text=True, encoding='utf-8',
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
    messages = queue.Queue()
    def reader():
        for line in process.stdout:
            try:
                messages.put(json.loads(line))
            except (ValueError, TypeError):
                continue
        messages.put(None)
    thread = threading.Thread(target=reader, daemon=True); thread.start()
    def send(value):
        process.stdin.write(json.dumps(value) + '\n'); process.stdin.flush()
    serial = 0
    def request(method, params):
        nonlocal serial
        serial += 1
        request_id = serial
        send({'jsonrpc': '2.0', 'id': request_id, 'method': method, 'params': params})
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            try:
                value = messages.get(timeout=max(.1, deadline-time.monotonic()))
            except queue.Empty:
                break
            if value is None:
                raise RuntimeError('Codex discovery process ended')
            if value.get('id') == request_id and 'method' not in value:
                if 'error' in value:
                    report['protocol_error_code'] = value['error'].get('code')
                    raise RuntimeError('Codex discovery request rejected')
                return value['result']
            if value.get('method') and 'id' in value:
                # A discovery test must never answer an approval or auth request.
                send({'jsonrpc':'2.0','id':value['id'],'error':
                      {'code':-32601,'message':'Discovery test does not perform interactive requests'}})
        raise TimeoutError('Codex discovery deadline exceeded')
    try:
        initialize = request('initialize', {'clientInfo':{'name':'xyflow-browser-discovery-test',
            'version':'0.3.0'}, 'capabilities':{'experimentalApi':True,'explicitGatewayOauth':True}})
        send({'jsonrpc':'2.0','method':'initialized','params':{}})
        result = request('mcpServerStatus/list', {'serverName':'xyflow-browser',
            'detail':'toolsAndAuthOnly','limit':10})
        servers = result.get('data', [])
        selected = [entry for entry in servers if entry.get('name') == 'xyflow-browser']
        report['target_server_discovered'] = len(selected) == 1
        if len(selected) != 1:
            report['response_fields'] = sorted(result)
            raise AssertionError('Registered server was not uniquely discovered')
        server = selected[0]
        names = sorted(server.get('tools', {}))
        report.update(tool_names=names, tool_count=len(names),
            tools_error_present=bool(server.get('toolsError')),
            runtime_status=server.get('runtimeStatus'), server_info=server.get('serverInfo'))
        assert len(names) == 25 and {'browser_status', 'browser_click', 'browser_press_key',
                                  'browser_drag', 'browser_renew', 'browser_reconcile_closed'} <= set(names)
        tool_schemas = {name: data.get('inputSchema', {}) for name, data in server.get('tools', {}).items()}
        report['new_capability_tools_discovered'] = True
        report['acquire_ttl_schema'] = tool_schemas.get('browser_acquire', {}).get('properties', {}).get('ttl')
        report['click_request_id_schema'] = tool_schemas.get('browser_click', {}).get('properties', {}).get('request_id')
        click_schema = tool_schemas['browser_click']
        target_schema = click_schema['properties']['target']
        if '$ref' in target_schema:
            target_schema = click_schema['$defs'][target_schema['$ref'].rsplit('/', 1)[-1]]
        uid_schema = target_schema['properties']['uid']
        report['observed_target_uid_schema'] = uid_schema
        uid_string = next((item for item in uid_schema.get('anyOf', [uid_schema]) if item.get('type') == 'string'), {})
        assert uid_string.get('pattern') == '^[A-Za-z0-9_.:-]{1,128}$'
        assert {'role', 'name'} <= set(target_schema.get('required', []))
        report['observed_target_uid_discovered'] = True
        assert not report['tools_error_present']
        report['success'] = True
    except Exception as exc:
        report.update(success=False, failure_type=type(exc).__name__)
        raise
    finally:
        try:
            process.stdin.close()
            process.wait(timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            process.terminate()
            try: process.wait(timeout=5)
            except subprocess.TimeoutExpired: process.kill(); process.wait(timeout=5)
        thread.join(timeout=2)
        process.stdout.close()
        report['test_process_exited'] = process.poll() is not None
        report['finished_at'] = time.time()
        path = ROOT/'evidence'/('codex-discovery-'+time.strftime('%Y%m%d-%H%M%S')+'.json')
        path.write_text(json.dumps(report,indent=2),encoding='utf-8')
        print(json.dumps(report,indent=2))
        print('REPORT '+str(path))


if __name__ == '__main__': run()
