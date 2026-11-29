"""Explicit real MCP -> Windows pipe -> broker -> Google backend -> owned Chrome.

The broker components run in this test process; the MCP adapters, Google backend
and headless Chrome are real child processes. No existing user profile is used.
"""
from __future__ import annotations

import asyncio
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
from browser_workstation.broker import load_config
from browser_workstation.core import Controller
from browser_workstation.fixtures import FixtureServer
from browser_workstation.ipc import PipeServer


@asynccontextmanager
async def adapter(pipe, actor=None, recover=False):
    args = ['-m', 'browser_workstation.mcp_server', '--pipe', pipe]
    if actor is not None:
        args += ['--client-id', actor]
    if recover:
        args += ['--recover-client']
    params = StdioServerParameters(command=sys.executable, args=args, cwd=str(ROOT))
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            yield session


async def call(session, name, args=None):
    result = await session.call_tool('browser_' + name, args or {})
    if result.isError:
        raise AssertionError('MCP tool error: ' + name)
    value = result.structuredContent
    if value is None:
        value = json.loads(''.join(c.text for c in result.content if c.type == 'text'))
    return value


async def run():
    checks = []
    report = {'kind': 'real_stdio_mcp_named_pipe_inprocess_broker_google_backend_owned_headless_chrome',
              'user_profile_used': False, 'user_chrome_restarted': False, 'model_api_calls': 0,
              'adapter_restart': 'actual_subprocess_exit_and_new_subprocess',
              'broker_restart': 'not_performed_in_this_acceptance; covered_by_named_pipe_unit_tests',
              'started_at': time.time(), 'checks': checks}
    def check(name, passed):
        entry = {'name': name, 'passed': bool(passed)}
        checks.append(entry)
        print(json.dumps(entry), flush=True)
        if not passed:
            raise AssertionError(name)
    state = ROOT / 'state' / ('mcp-acceptance-' + uuid.uuid4().hex)
    state.mkdir(parents=True)
    pipe = r'\\.\pipe\xyflow-browser-mcp-acceptance-' + uuid.uuid4().hex
    actor = 'mcp-acceptance-primary'
    controller = backend = server = None
    try:
        with FixtureServer() as fixture:
            config_path = state / 'test-config.json'
            config_path.write_text(json.dumps({'mode': 'test', 'state_dir': str(state / 'broker'),
                'allowed_origins': [fixture.origin], 'allowed_file_roots': [str(ROOT / 'fixtures')],
                'request_timeout': 30, 'startup_timeout': 45}), encoding='utf-8')
            config = load_config(config_path)
            backend = GoogleBackend(config)
            controller = Controller(backend, config['state_dir'])
            server = PipeServer(controller.dispatch, pipe,
                identity_path=Path(config['state_dir'])/'pipe-identities.sqlite',
                recovery_handler=controller.recover_client).start()
            async with adapter(pipe) as second:
                second_status = await call(second, 'status')
                async with adapter(pipe, actor) as first:
                    inventory = await first.list_tools()
                    check('real_mcp_negotiated_16_tools', len(inventory.tools) == 16)
                    status = await call(first, 'status')
                    check('status_exposes_bound_persistent_actor', status.get('ok') and
                          status['client_id'] == actor and status['actor_identity_persistent'])
                    check('two_stdio_clients_have_distinct_actors', second_status['client_id'] != actor)
                    opened = await call(first, 'open_page', {'url': fixture.origin+'/fixture',
                        'expected_epoch': status['epoch'], 'request_id': 'mcp-open-fixture'})
                    check('mcp_opened_real_owned_fixture', opened.get('ok'))
                    pages = await call(first, 'list_pages')
                    page = next(p for p in pages['pages'] if p['url'].startswith(fixture.origin))
                    page_id = page.get('id', page.get('page_id'))
                    lease = await call(first, 'acquire', {'page_id': page_id, 'ttl': 120})
                    check('primary_acquired_real_page', lease.get('ok'))
                    conflict = await call(second, 'acquire', {'page_id': page_id})
                    check('second_mcp_client_cannot_mutate_owned_page', conflict.get('error', {}).get('code') == 'LEASE_BUSY')
                    async def action(session, method, request, extra, current_lease, expect=None):
                        observation = await call(session, 'observe', {'page_id': page_id})
                        check('fresh_observation_'+request, observation.get('ok') and
                              observation['page']['url'].startswith(fixture.origin))
                        args = {'page_id': page_id, 'lease_token': current_lease['lease_token'],
                            'expected_epoch': observation['epoch'], 'observation_token': observation['observation_token'],
                            'request_id': request, **extra}
                        if expect:
                            args['expect'] = expect
                        return await call(session, method, args), args
                    filled, _ = await action(first, 'fill', 'mcp-fill-recipient', {
                        'target': {'role': 'textbox', 'name': 'Recipient', 'exact': True},
                        'value': 'Synthetic MCP acceptance recipient'}, lease)
                    check('mcp_fill_completed', filled.get('ok'))
                    clicked, _ = await action(first, 'click', 'mcp-submit-1', {
                        'target': {'role': 'button', 'name': 'Submit once', 'exact': True}}, lease,
                        {'text': 'Submission recorded: 1'})
                    check('mcp_click_independently_verified', clicked.get('ok') and clicked.get('verification') == 'postcondition_passed')
                    check('first_exact_fixture_count', fixture.count == 1)
                    receipt = await call(first, 'receipt', {'request_id': 'mcp-submit-1'})
                    check('mcp_durable_receipt_exactly_one_dispatch', receipt.get('ok') and receipt['receipt']['dispatch_attempts'] == 1)
                    denied = await call(second, 'receipt', {'request_id': 'mcp-submit-1'})
                    check('other_actor_cannot_claim_receipt', not denied.get('ok'))
                    # The real click succeeds. Deliberately false postcondition creates
                    # an uncertain outcome without disrupting Chrome or connectivity.
                    uncertain, uncertain_args = await action(first, 'click', 'mcp-submit-uncertain', {
                        'target': {'role': 'button', 'name': 'Submit once', 'exact': True}}, lease,
                        {'text': 'THIS_POSTCONDITION_IS_DELIBERATELY_ABSENT'})
                    check('false_postcondition_yields_unknown', not uncertain.get('ok') and uncertain['receipt']['state'] == 'unknown')
                    deadline = time.monotonic()+5
                    while fixture.count < 2 and time.monotonic() < deadline:
                        await asyncio.sleep(.05)
                    check('uncertain_action_did_execute_once', fixture.count == 2)
                    async with adapter(pipe, actor, recover=True) as challenger:
                        refusal = await call(challenger, 'status')
                        check('recovery_refused_while_original_adapter_alive', refusal.get('error', {}).get('code') == 'adapter_still_running')
                # The original stdio child has exited, not merely disconnected.
                async with adapter(pipe, actor) as no_permission:
                    refusal = await call(no_permission, 'status')
                    check('restart_requires_explicit_recovery', refusal.get('error', {}).get('code') == 'session_conflict')
                async with adapter(pipe, actor, recover=True) as recovered:
                    status = await call(recovered, 'status')
                    check('new_adapter_recovers_same_journal_actor', status.get('ok') and status['client_id'] == actor)
                    check('unknown_receipt_visible_after_adapter_restart', any(r['request_id'] == 'mcp-submit-uncertain' for r in status['unresolved_receipts']))
                    receipt = await call(recovered, 'receipt', {'request_id': 'mcp-submit-uncertain'})
                    check('recovered_receipt_retains_one_dispatch', receipt.get('ok') and receipt['receipt']['dispatch_attempts'] == 1)
                    replay = await call(recovered, 'click', uncertain_args)
                    check('adapter_restart_does_not_repeat_uncertain_click', replay.get('replayed') and not replay.get('dispatched') and fixture.count == 2)
                    observed = await call(recovered, 'observe', {'page_id': page_id})
                    reconciliation = await call(recovered, 'reconcile', {'request_id': 'mcp-submit-uncertain',
                        'observed_outcome': 'succeeded', 'page_id': page_id, 'expected_epoch': observed['epoch'],
                        'observation_token': observed['observation_token'], 'expect': {'text': 'Submission recorded: 2'}})
                    check('recovered_adapter_reconciles_real_page_evidence', reconciliation.get('ok'))
                    lease2 = await call(recovered, 'acquire', {'page_id': page_id, 'ttl': 120})
                    check('recovery_fences_old_lease', lease2.get('ok') and lease2['lease_token'] != lease['lease_token'])
                    third, _ = await action(recovered, 'click', 'mcp-submit-3', {
                        'target': {'role': 'button', 'name': 'Submit once', 'exact': True}}, lease2,
                        {'text': 'Submission recorded: 3'})
                    check('new_request_after_reconciliation_succeeds', third.get('ok'))
                    check('final_exact_fixture_count_three', fixture.count == 3)
                    final_status = await call(recovered, 'status')
                    check('final_status_has_no_unresolved_receipts', final_status.get('ok') and not final_status['unresolved_receipts'])
                    second_final = await call(second, 'status')
                    check('second_adapter_survives_primary_recovery', second_final.get('ok') and second_final['client_id'] == second_status['client_id'])
                report['final_fixture_count'] = fixture.count
        report['success'] = True
    except Exception as exc:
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
        evidence = ROOT / 'evidence'
        evidence.mkdir(exist_ok=True)
        path = evidence / ('mcp-owned-browser-'+time.strftime('%Y%m%d-%H%M%S')+'.json')
        path.write_text(json.dumps(report, indent=2), encoding='utf-8')
        print('REPORT '+str(path), flush=True)


if __name__ == '__main__':
    asyncio.run(run())
