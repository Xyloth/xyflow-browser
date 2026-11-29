"""Read-only live MCP/version adoption check; never connects or acts on Chrome."""
import argparse
import asyncio
import json
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from browser_workstation import __version__
from integration_capabilities import adapter


async def run(require_latest):
    report = {'kind': 'fresh_adapter_live_broker_readonly_status', 'model_calls': 0,
              'browser_actions': 0, 'required_latest': require_latest, 'checks': []}
    def check(name, condition):
        report['checks'].append({'name': name, 'passed': bool(condition)})
        if not condition:
            raise AssertionError(name)
    try:
        async with adapter(r'\\.\pipe\xyflow-browser-enrolled') as session:
            inventory = await session.list_tools()
            tools = {tool.name: tool for tool in inventory.tools}
            result = await session.call_tool('browser_status', {})
            status = result.structuredContent or json.loads(''.join(c.text for c in result.content if c.type == 'text'))
            check('broker_status_ok', status.get('ok'))
            check('fresh_adapter_current_version', status.get('adapter', {}).get('version') == __version__)
            check('shared_broker_current_version', status.get('product', {}).get('running_version') == __version__)
            check('running_source_matches_current', status.get('build', {}).get('source_matches_startup') is True)
            check('complete_catalog_matches_advertisement', set(tools) == set(status['product']['tool_names']) and len(tools) == 20)
            schema = tools['browser_click'].inputSchema
            target = schema['$defs'][schema['properties']['target']['$ref'].rsplit('/', 1)[-1]]
            check('observed_uid_schema_present', 'uid' in target['properties'])
            check('notes_path_available', Path(status['product']['notes_path']).is_file())
            check('adapter_and_broker_notes_agree', status['adapter']['notes_path'] == status['product']['notes_path'])
            check('no_false_chat_refresh_claim', status['adapter']['existing_chat_catalog_refreshed'] == 'not_proven_by_status')
            if require_latest:
                check('latest_verified_release_confirmed', status['product']['release']['latest_verified'] is True)
            report.update(broker_pid=status['broker_pid'], running_version=status['product']['running_version'],
                          adapter_version=status['adapter']['version'],
                          source_sha256=status['build']['startup_source_sha256'],
                          latest_verified=status['product']['release']['latest_verified'])
            report['success'] = True
    except Exception as error:
        report.update(success=False, failure_type=type(error).__name__)
        raise
    finally:
        path = ROOT/'evidence'/('adoption-fresh-adapter-' + time.strftime('%Y%m%d-%H%M%S') + '.json')
        path.write_text(json.dumps(report, indent=2), encoding='utf-8')
        print(json.dumps(report, indent=2))
        print('REPORT '+str(path))


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--enrolled', action='store_true', required=True, help='Explicit read-only installed broker check.')
    parser.add_argument('--require-latest', action='store_true')
    asyncio.run(run(parser.parse_args().require_latest))
