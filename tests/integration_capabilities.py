"""Real MCP/pipe/Chrome acceptance for the November 26 capability additions.

Default uses owned headless Chrome. --enrolled explicitly uses ONLY new local
fixture tabs in the already authorized connection; never reads course content.
"""
from __future__ import annotations
import argparse
import asyncio
from collections import Counter
from contextlib import asynccontextmanager
import json
from pathlib import Path
import sys
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from browser_workstation.backend import GoogleBackend
from browser_workstation.capability_fixtures import CapabilityFixture
from browser_workstation.core import Controller
from browser_workstation.errors import BrowserError
from browser_workstation.ipc import PipeServer


@asynccontextmanager
async def adapter(pipe):
    params = StdioServerParameters(command=sys.executable,
        args=['-m', 'browser_workstation.mcp_server', '--pipe', pipe], cwd=str(ROOT))
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            yield session


async def run(enrolled=False):
    checks = []
    report = {'kind': 'registered_enrolled_local_fixture' if enrolled else 'real_mcp_pipe_owned_chrome_with_labeled_response_loss_injection',
              'user_profile_used': enrolled, 'existing_browser_restarted': False,
              'model_api_calls': 0, 'coursework_accessed': False,
              'started_at': time.time(), 'checks': checks}
    def check(name, condition, detail=None):
        entry = {'name': name, 'passed': bool(condition)}
        if detail is not None:
            entry['detail'] = detail
        checks.append(entry)
        print(json.dumps(entry), flush=True)
        if not condition:
            raise AssertionError(name)

    state = ROOT / 'state' / ('capabilities-' + uuid.uuid4().hex)
    pipe = r'\\.\pipe\xyflow-browser-enrolled' if enrolled else r'\\.\pipe\xyflow-browser-capabilities-' + uuid.uuid4().hex
    controller = server = backend = None
    try:
        with CapabilityFixture() as fixture:
            if not enrolled:
                backend = GoogleBackend({'project_root': str(ROOT), 'mode': 'test',
                    'state_dir': str(state/'browser'), 'allowed_origins': [fixture.origin],
                    'request_timeout': 30, 'startup_timeout': 45})
                controller = Controller(backend, state/'ledger')
                server = PipeServer(controller.dispatch, pipe,
                    identity_path=state/'identities.sqlite', recovery_handler=controller.recover_client).start()
            async with adapter(pipe) as session:
                async def call(name, args=None):
                    result = await session.call_tool('browser_' + name, args or {})
                    if result.isError:
                        raise AssertionError(f'MCP {name}: {result.content}')
                    return result.structuredContent or json.loads(''.join(c.text for c in result.content if c.type == 'text'))
                inventory = await session.list_tools()
                names = {tool.name for tool in inventory.tools}
                check('mcp_catalog_has_20_tools', len(names) == 20)
                check('new_capabilities_discovered', {'browser_press_key', 'browser_drag', 'browser_renew', 'browser_reconcile_closed'} <= names)
                schemas = {tool.name: tool.inputSchema for tool in inventory.tools}
                check('ttl_range_published', schemas['browser_acquire']['properties']['ttl'].get('minimum') == 1 and schemas['browser_acquire']['properties']['ttl'].get('maximum') == 120)
                check('request_id_pattern_published', bool(schemas['browser_click']['properties']['request_id'].get('pattern')) and schemas['browser_click']['properties']['request_id'].get('maxLength') == 128)
                status = await call('status')
                check('broker_reachable', status.get('ok'))
                before = await call('list_pages')
                check('baseline_inventory_read', before.get('ok'))
                baseline = Counter(p['url'] for p in before['pages'])
                old_ids = {p['id'] for p in before['pages']}
                opened = await call('open_page', {'url': fixture.origin+'/exercise', 'expected_epoch': status['epoch'], 'request_id': 'cap-open-'+uuid.uuid4().hex})
                check('new_owned_fixture_opened', opened.get('ok'), opened if not opened.get('ok') else None)
                page_id = opened['result']['id']
                check('new_page_not_preexisting', page_id not in old_ids)
                observation = await call('observe', {'page_id': page_id})
                target_id = observation.get('page', {}).get('target_id')
                check('new_fixture_identity_proven', observation.get('ok') and observation['page']['url'] == fixture.origin+'/exercise' and bool(target_id))
                lease = await call('acquire', {'page_id': page_id, 'ttl': 120})
                check('lease_acquired', lease.get('ok'))

                async def action(method, extra, *, expectation=None, pid=None, stable=None, owner=None):
                    pid = page_id if pid is None else pid
                    stable = target_id if stable is None else stable
                    owner = lease if owner is None else owner
                    renewed = await call('renew', {'page_id': pid, 'lease_token': owner['lease_token'], 'expected_epoch': owner['epoch'], 'ttl': 120})
                    if not renewed.get('ok'):
                        raise AssertionError(renewed)
                    obs = await call('observe', {'page_id': pid, 'output': 'snapshot', 'max_chars': 2048})
                    if not obs.get('ok') or obs['page']['target_id'] != stable or not obs['page']['url'].startswith(fixture.origin+'/'):
                        raise AssertionError('Owned fixture target identity changed')
                    args = {'page_id': pid, 'lease_token': owner['lease_token'], 'expected_epoch': obs['epoch'],
                            'observation_token': obs['observation_token'], 'request_id': 'cap-'+method+'-'+uuid.uuid4().hex, **extra}
                    if expectation is not None:
                        args['expect'] = expectation
                    return await call(method, args), args

                async def good(method, extra, name, expectation=None, **kwargs):
                    result, args = await action(method, extra, expectation=expectation, **kwargs)
                    check(name, result.get('ok'), result if not result.get('ok') else None)
                    return result, args

                await good('click', {'target': {'role': 'button', 'name': 'Beta'}}, 'focus_order_item')
                await good('press_key', {'key': 'Space'}, 'keyboard_pickup', {'text': 'Picked Beta; destination 1'})
                _, arrow_args = await good('press_key', {'key': 'ArrowDown'}, 'keyboard_arrow_once', {'text': 'Picked Beta; destination 2'})
                duplicate = await call('press_key', arrow_args)
                check('duplicate_key_receipt_no_repeat', duplicate.get('replayed') and duplicate.get('dispatched') is False and fixture.counts.get('arrow') == 1)
                await good('press_key', {'key': 'ArrowDown'}, 'keyboard_arrow_twice')
                await good('press_key', {'key': 'ArrowDown'}, 'keyboard_arrow_thrice')
                await good('press_key', {'key': 'Space'}, 'keyboard_drop_correct_order', {'text': 'Order: Alpha, Gamma, Delta, Beta, Epsilon, Zeta'})
                check('order_applied_once', fixture.counts.get('order') == 1 and fixture.counts.get('arrow') == 3)
                await good('click', {'target': {'role': 'button', 'name': 'Match item'}}, 'focus_match_item')
                await good('press_key', {'key': 'Space'}, 'match_pick_starts_first_zone', {'text': 'Matching destination 1'})
                await good('press_key', {'key': 'ArrowDown'}, 'match_move_second')
                await good('press_key', {'key': 'ArrowDown'}, 'match_move_third')
                await good('press_key', {'key': 'Space'}, 'match_drop_third_zone', {'text': 'Matched zone 3'})
                await good('drag', {'source': {'role': 'button', 'name': 'Drag source'}, 'target': {'role': 'region', 'name': 'Drop zone 2'}}, 'native_html_drag_drop', {'text': 'Dropped in zone 2'})
                check('drag_applied_once', fixture.counts.get('drag') == 1)
                await good('fill', {'target': {'role': 'textbox', 'name': 'Edit sample'}, 'value': 'Synthetic edit value'}, 'nonsecret_edit_field')
                await good('press_key', {'key': 'Control+A'}, 'page_edit_chord')
                await good('press_key', {'key': 'Backspace'}, 'page_edit_delete', {'text': 'Edit length: 0'})

                async def child():
                    prior = await call('list_pages')
                    prior_ids = {p['id'] for p in prior['pages']}
                    await good('click', {'target': {'role': 'button', 'name': 'Open child'}}, 'open_script_child')
                    pages = await call('list_pages')
                    matches = [p for p in pages['pages'] if p['id'] not in prior_ids and p['url'] == fixture.origin+'/popup']
                    check('child_unique_new_identity', len(matches) == 1)
                    pid = matches[0]['id']
                    obs = await call('observe', {'page_id': pid})
                    own = await call('acquire', {'page_id': pid, 'ttl': 120})
                    return pid, obs['page']['target_id'], own

                pid, stable, own = await child()
                closed, close_args = await good('click', {'target': {'role': 'button', 'name': 'Back to fixture'}}, 'declared_tab_close_verified', {'tab_closed': True}, pid=pid, stable=stable, owner=own)
                check('close_has_verified_receipt', closed['receipt']['state'] == 'succeeded' and closed['receipt']['outcome_verified'])
                closed_duplicate = await call('click', close_args)
                check('closed_action_never_replayed', closed_duplicate.get('replayed') and closed_duplicate.get('dispatched') is False and fixture.counts.get('close') == 1)
                await call('release', {'page_id': pid, 'lease_token': own['lease_token']})

                pid, stable, own = await child()
                unknown, unknown_args = await action('click', {'target': {'role': 'button', 'name': 'Back to fixture'}}, pid=pid, stable=stable, owner=own)
                check('unexpected_close_remains_unknown', not unknown.get('ok') and unknown['receipt']['state'] == 'unknown')
                reconciled = await call('reconcile_closed', {'request_id': unknown_args['request_id'], 'expected_epoch': own['epoch'], 'target_id': stable})
                check('closed_target_evidence_without_live_source', reconciled.get('ok'), reconciled if not reconciled.get('ok') else None)
                check('unexpected_close_not_business_success', reconciled['receipt']['state'] == 'unknown' and not reconciled['receipt']['outcome_verified'])
                await call('release', {'page_id': pid, 'lease_token': own['lease_token']})

                if not enrolled:
                    pid, stable, own = await child()
                    original = backend.execute
                    def lose_after_close(operation, page, args):
                        result = original(operation, page, args)
                        if operation == 'click' and page == pid:
                            raise BrowserError('timeout', 'Injected response loss after real close', ambiguous=True)
                        return result
                    backend.execute = lose_after_close
                    try:
                        lost, lost_args = await action('click', {'target': {'role': 'button', 'name': 'Back to fixture'}}, expectation={'tab_closed': True}, pid=pid, stable=stable, owner=own)
                    finally:
                        backend.execute = original
                    # Automatic proof may resolve the expected close despite injected lost acknowledgement.
                    if not lost.get('ok'):
                        lost = await call('reconcile_closed', {'request_id': lost_args['request_id'], 'expected_epoch': own['epoch'], 'target_id': stable})
                    check('expected_close_reconciles_after_injected_response_loss', lost.get('ok') and lost['receipt']['outcome_verified'], lost if not lost.get('ok') else None)
                    repeated = await call('click', lost_args)
                    check('lost_close_attempts_remain_one', repeated.get('dispatched') is False and repeated['receipt']['dispatch_attempts'] == 1 and fixture.counts.get('close') == 3)
                    await call('release', {'page_id': pid, 'lease_token': own['lease_token']})

                navigated, nav_args = await good('click', {'target': {'role': 'button', 'name': 'Navigate once'}}, 'fast_navigation_postcondition', {'text': 'Navigation arrived once'})
                check('navigation_receipt_verified', navigated['receipt']['outcome_verified'])
                repeated_nav = await call('click', nav_args)
                check('navigation_not_reclicked', repeated_nav.get('dispatched') is False and fixture.counts.get('navigate') == 1)
                await good('navigate', {'url': fixture.origin+'/reading'}, 'reader_loaded', {'text': 'Bounded reader'})
                part = await call('observe', {'page_id': page_id, 'output': 'snapshot', 'max_chars': 512})
                check('snapshot_only_no_element_duplication', part.get('ok') and not part['page'].get('elements') and len(part['page']['snapshot']) <= 512)
                check('snapshot_pagination_available', part['page'].get('next_offset') is not None)
                next_part = await call('observe', {'page_id': page_id, 'output': 'snapshot', 'max_chars': 512, 'offset': part['page']['next_offset']})
                check('next_snapshot_page_differs', next_part.get('ok') and next_part['page']['snapshot'] != part['page']['snapshot'])
                full_reader = await call('observe', {'page_id': page_id, 'output': 'snapshot', 'max_chars': 65536})
                pieces = []
                offset = 0
                page_count = 0
                while True:
                    segment = await call('observe', {'page_id': page_id, 'output': 'snapshot', 'max_chars': 8192, 'offset': offset})
                    page = segment.get('page', {})
                    if not segment.get('ok') or page.get('content_sha256') != full_reader['page'].get('content_sha256'):
                        raise AssertionError('Static reader content changed between paginated observations')
                    pieces.append(page['snapshot'])
                    page_count += 1
                    if page.get('next_offset') is None:
                        break
                    if page['next_offset'] != offset + len(page['snapshot']) or page['next_offset'] <= offset or page_count > 100:
                        raise AssertionError('Noncontiguous reader pagination')
                    offset = page['next_offset']
                check('snapshot_pagination_reassembles_exact_full_text', ''.join(pieces) == full_reader['page']['snapshot'] and page_count > 1)
                context = await call('observe', {'page_id': page_id, 'output': 'snapshot', 'max_chars': 1024, 'text_contains': 'NEEDLE-140', 'context_chars': 120})
                check('reading_match_surrounding_context', context.get('ok') and 'NEEDLE-140' in context['page']['snapshot'] and len(context['page']['snapshot']) <= 1024)
                main = await call('observe', {'page_id': page_id, 'output': 'snapshot', 'max_chars': 2048, 'subtree': {'role': 'main', 'name': 'Synthetic reader'}})
                check('main_subtree_excludes_navigation_footer', main.get('ok') and 'Bounded reader' in main['page']['snapshot'] and 'Outside reader' not in main['page']['snapshot'], main if not main.get('ok') else None)
                elements = await call('observe', {'page_id': page_id, 'output': 'elements', 'limit': 3, 'max_chars': 2048})
                check('element_page_no_snapshot_duplication', elements.get('ok') and not elements['page'].get('snapshot') and len(elements['page']['elements']) <= 3)
                await call('release', {'page_id': page_id, 'lease_token': lease['lease_token']})
                after = await call('list_pages')
                current = Counter(p['url'] for p in after['pages'])
                check('preexisting_url_inventory_preserved', all(current[url] >= count for url, count in baseline.items()))
                report['fixture_counts'] = dict(fixture.counts)
                report['success'] = True
    except BaseException as exc:
        report['success'] = False
        report['failure_type'] = type(exc).__name__
        raise
    finally:
        if server:
            server.close()
        if controller:
            controller.close()
        elif backend:
            backend.close()
        report['finished_at'] = time.time()
        output = ROOT/'evidence'/('capabilities-'+('enrolled-' if enrolled else 'owned-')+time.strftime('%Y%m%d-%H%M%S')+'.json')
        output.write_text(json.dumps(report, indent=2), encoding='utf-8')
        print('REPORT '+str(output), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--enrolled', action='store_true')
    asyncio.run(run(parser.parse_args().enrolled))
