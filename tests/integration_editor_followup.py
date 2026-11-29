"""Real MCP acceptance for observed UIDs, control states and editor documents.

Default: an isolated owned headless Chrome and local synthetic pages only.
--enrolled: new loopback fixture tabs in the authorized shared connection only;
never reconnects, kills helpers, reads course pages, or manipulates old tabs.
"""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter
import hashlib
from http.server import BaseHTTPRequestHandler
import json
from pathlib import Path
import sys
import threading
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from browser_workstation.backend import GoogleBackend
from browser_workstation.core import Controller
from browser_workstation.ipc import PipeServer
from diagnose_editor_owned import EditorFixture, FixtureServer
from integration_capabilities import adapter


CHOICES = '''<!doctype html><meta charset="utf-8"><title>Owned editor follow-up choices</title>
<main aria-label="Choice fixture"><h1>Duplicate choice and state fixture</h1>
<section aria-label="First group"><button onclick="picked('first-button')">Duplicate choice</button>
<a href="#first" onclick="event.preventDefault();picked('first-link')">Duplicate link</a></section>
<section aria-label="Second group"><button id="second" onclick="picked('second-button')">Duplicate choice</button>
<a href="#second" onclick="event.preventDefault();picked('second-link')">Duplicate link</a></section>
<label>Lesson filter <select aria-label="Lesson filter"><option>Leçon 6A</option><option selected>Leçon 6B</option></select></label>
<label><input type="checkbox" checked aria-label="Notifications">Notifications</label>
<button disabled>Unavailable action</button>
<input aria-label="Redacted ordinary field" value="SYNTHETIC-TEXT-MUST-STAY-REDACTED" autocomplete="off">
<button onclick="document.querySelector('[aria-label=Notifications]').checked=false">Clear notifications</button>
<p role="status" id="out">Nothing selected</p>
<div id="reading"></div></main>
<script>
function picked(kind){out.textContent='Picked '+kind;fetch('/event',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({kind})});}
for(let i=0;i<35;i++){let p=document.createElement('p');p.textContent='Synthetic reading row '+i+' for state-sensitive pagination.';reading.append(p);}
let replacementGeneration=0;const controlPoll=setInterval(async()=>{try{let response=await fetch('/control');let state=await response.json();
 if(state.generation>replacementGeneration){replacementGeneration=state.generation;second.replaceWith(second.cloneNode(true));out.textContent='Second duplicate replaced';}}
 catch(error){clearInterval(controlPoll);}},100);
</script>'''


class ChoiceFixture:
    def __enter__(self):
        self.counts = Counter()
        self.replacement_generation = 0
        self.lock = threading.Lock()
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_GET(self):
                if self.path == '/control':
                    with owner.lock:
                        body = json.dumps({'generation': owner.replacement_generation}).encode('utf-8')
                    content_type = 'application/json'
                else:
                    body = CHOICES.encode('utf-8')
                    content_type = 'text/html; charset=utf-8'
                self.send_response(200)
                self.send_header('Content-Type', content_type)
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                size = int(self.headers.get('Content-Length', '0'))
                if self.path != '/event' or not 0 < size <= 512:
                    self.send_error(400)
                    return
                data = json.loads(self.rfile.read(size))
                kind = data.get('kind')
                if kind not in {'first-button', 'second-button', 'first-link', 'second-link'}:
                    self.send_error(400)
                    return
                with owner.lock:
                    owner.counts[kind] += 1
                self.send_response(204)
                self.end_headers()

        self.server = FixtureServer(('127.0.0.1', 0), Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.origin = f'http://127.0.0.1:{self.server.server_port}'
        return self

    def __exit__(self, *_):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(3)

    def observed_counts(self):
        with self.lock:
            return dict(self.counts)

    def request_node_replacement(self):
        """Local fixture control, not a browser/production mutation shortcut."""
        with self.lock:
            self.replacement_generation += 1


def safe_result(result):
    """Only classification metadata, never page text, input values or URL lists."""
    return {key: result.get(key) for key in ('ok', 'operation', 'dispatched', 'input_acknowledged', 'failure_stage')
            if key in result} | {'error_code': result.get('error', {}).get('code'),
                                'receipt_state': result.get('receipt', {}).get('state')}


async def run(enrolled=False):
    checks = []
    report = {'kind': 'enrolled_real_mcp_new_loopback_fixtures' if enrolled else 'owned_real_mcp_pipe_chrome',
              'user_profile_used': enrolled, 'existing_browser_restarted': False,
              'helper_restarted': False, 'coursework_accessed': False, 'model_api_calls': 0,
              'fault_injection': False, 'controlled_fixture_dom_replacement': True,
              'started_at': time.time(), 'checks': checks}

    def check(name, condition, detail=None, *, fatal=True):
        entry = {'name': name, 'passed': bool(condition)}
        if detail is not None:
            entry['detail'] = detail
        checks.append(entry)
        print(json.dumps(entry, ensure_ascii=False), flush=True)
        if not condition and fatal:
            raise AssertionError(name)

    state = ROOT / 'state' / ('editor-followup-' + uuid.uuid4().hex)
    pipe = r'\\.\pipe\xyflow-browser-enrolled' if enrolled else r'\\.\pipe\xyflow-browser-editor-followup-' + uuid.uuid4().hex
    backend = controller = server = None
    failure = None
    try:
        with EditorFixture() as editors, ChoiceFixture() as choices:
            origins = {editors.origin, choices.origin}
            if not enrolled:
                backend = GoogleBackend({'project_root': str(ROOT), 'mode': 'test',
                    'state_dir': str(state / 'browser'), 'allowed_origins': sorted(origins),
                    'request_timeout': 30, 'startup_timeout': 45})
                controller = Controller(backend, state / 'ledger')
                server = PipeServer(controller.dispatch, pipe, identity_path=state / 'identities.sqlite',
                                    recovery_handler=controller.recover_client).start()
            async with adapter(pipe) as session:
                async def call(method, args=None):
                    result = await session.call_tool('browser_' + method, args or {})
                    if result.isError:
                        raise AssertionError('MCP schema/transport failure: ' + method)
                    return result.structuredContent or json.loads(''.join(c.text for c in result.content if c.type == 'text'))

                status = await call('status')
                check('broker_reachable_without_reconnect', status.get('ok'))
                before = await call('list_pages')
                check('baseline_inventory_read_only', before.get('ok'))
                baseline_urls = Counter(p['url'] for p in before['pages'])
                baseline_by_id = {p['id']: p['url'] for p in before['pages']}
                tabs = {}
                leases = {}

                async def observe(label, **filters):
                    tab = tabs[label]
                    result = await call('observe', {'page_id': tab['id'], **filters})
                    if not result.get('ok'):
                        check(label + '_observation_succeeded', False, safe_result(result))
                    page = result['page']
                    if page['target_id'] != tab['target_id'] or page['url'] != tab['url']:
                        raise AssertionError('Owned fixture identity changed: ' + label)
                    return result

                async def open_fixture(label, url):
                    current = await call('status')
                    opened = await call('open_page', {'url': url, 'expected_epoch': current['epoch'],
                        'request_id': 'editor-open-' + uuid.uuid4().hex})
                    check(label + '_opened_new_fixture', opened.get('ok'), None if opened.get('ok') else safe_result(opened))
                    pid = opened['result']['id']
                    initial = await call('observe', {'page_id': pid})
                    check(label + '_stable_target_bound', initial.get('ok') and pid not in baseline_by_id
                          and initial.get('page', {}).get('url') == url
                          and bool(initial.get('page', {}).get('target_id')))
                    tabs[label] = {'id': pid, 'target_id': initial['page']['target_id'], 'url': url}
                    lease = await call('acquire', {'page_id': pid, 'ttl': 120})
                    check(label + '_exclusive_fixture_lease', lease.get('ok'))
                    leases[label] = lease
                    return initial

                async def action(label, method, extra, *, obs=None, expect=None):
                    tab, lease = tabs[label], leases[label]
                    renewed = await call('renew', {'page_id': tab['id'], 'lease_token': lease['lease_token'],
                                                  'expected_epoch': lease['epoch'], 'ttl': 120})
                    if not renewed.get('ok'):
                        raise AssertionError('Fixture lease renewal failed: ' + label)
                    obs = obs or await observe(label)
                    args = {'page_id': tab['id'], 'lease_token': lease['lease_token'],
                            'expected_epoch': obs['epoch'], 'observation_token': obs['observation_token'],
                            'request_id': 'editor-' + method + '-' + uuid.uuid4().hex, **extra}
                    if expect:
                        args['expect'] = expect
                    result = await call(method, args)
                    return result, args

                async def successful(label, method, extra, name, **options):
                    result, args = await action(label, method, extra, **options)
                    check(name, result.get('ok'), None if result.get('ok') else safe_result(result))
                    return result, args

                def match_elements(observation, role, name):
                    return [e for e in observation['page'].get('elements', [])
                            if e.get('role') == role and e.get('name') == name]

                def under_group(observation, element, name):
                    by_uid = {e['uid']: e for e in observation['page']['elements']}
                    cursor, seen = element.get('parent_uid'), set()
                    while cursor in by_uid and cursor not in seen:
                        seen.add(cursor)
                        parent = by_uid[cursor]
                        if parent.get('role') == 'region' and parent.get('name') == name:
                            return True
                        cursor = parent.get('parent_uid')
                    return False

                try:
                    inventory = {tool.name: tool.inputSchema for tool in (await session.list_tools()).tools}
                    click_schema = inventory['browser_click']
                    target_schema = click_schema['$defs'][click_schema['properties']['target']['$ref'].split('/')[-1]]
                    check('real_mcp_catalog_uid_disambiguator', len(inventory) == 20 and 'uid' in target_schema['properties']
                          and set(target_schema['required']) == {'role', 'name'})

                    for case in ('write', 'hidden-write', 'blank', 'srcdoc'):
                        initial = await open_fixture(case, editors.origin + '/' + case)
                        document = initial['page']['document_id']
                        for index in range(3):
                            repeated = await observe(case)
                            check(case + '_repeated_observe_' + str(index + 1),
                                  repeated['page']['document_id'] == document and repeated['epoch'] == initial['epoch'])
                        if case == 'write':
                            bodies = match_elements(initial, 'generic', 'Editor body')
                            check('rich_editor_generic_body_observed', len(bodies) == 1)
                            text = 'Synthetic rich editor acceptance text'
                            await successful(case, 'fill', {'target': {'role': 'generic', 'name': 'Editor body', 'uid': bodies[0]['uid']},
                                                            'value': text}, 'rich_editor_fill_acknowledged', obs=initial)
                            readback = await observe(case, output='snapshot')
                            check('rich_editor_text_independently_read_back', text in readback['page']['snapshot'])
                        elif case == 'hidden-write':
                            text = 'Synthetic raw editor acceptance text'
                            await successful(case, 'fill', {'target': {'role': 'textbox', 'name': 'Raw HTML'}, 'value': text},
                                             'hidden_frame_raw_textbox_fill_acknowledged')
                            readback = await observe(case, output='snapshot')
                            check('raw_edit_text_independently_read_back', 'Raw edit: ' + text in readback['page']['snapshot'])

                    original = await open_fixture('choices', choices.origin + '/choices')
                    for role, label, wanted in (('button', 'Duplicate choice', 'second-button'),
                                                ('link', 'Duplicate link', 'second-link')):
                        obs = await observe('choices')
                        matches = match_elements(obs, role, label)
                        check(role + '_two_duplicate_labels_observed', len(matches) == 2)
                        selected = [e for e in matches if under_group(obs, e, 'Second group')]
                        check(role + '_selected_uid_parent_is_second_group', len(selected) == 1)
                        before_counts = choices.observed_counts()
                        refused, _ = await action('choices', 'click', {'target': {'role': role, 'name': label}}, obs=obs)
                        check(role + '_unscoped_duplicate_refused_before_input', not refused.get('ok')
                              and refused.get('error', {}).get('code') == 'AMBIGUOUS_TARGET'
                              and refused.get('dispatched') is False and choices.observed_counts() == before_counts)
                        clicked, args = await successful('choices', 'click', {'target': {'role': role, 'name': label, 'uid': selected[0]['uid']}},
                            role + '_second_duplicate_uid_click', obs=obs, expect={'text': 'Picked ' + wanted})
                        for _ in range(20):
                            if choices.observed_counts().get(wanted, 0) == 1:
                                break
                            await asyncio.sleep(0.05)
                        check(role + '_only_second_target_received_input', choices.observed_counts().get(wanted, 0) == 1
                              and choices.observed_counts().get('first-' + role, 0) == 0)
                        duplicate = await call('click', args)
                        check(role + '_uid_receipt_replay_does_not_repeat_click', duplicate.get('replayed')
                              and duplicate.get('dispatched') is False and duplicate.get('receipt', {}).get('dispatch_attempts') == 1
                              and choices.observed_counts().get(wanted, 0) == 1)

                    stale_obs = await observe('choices')
                    stale_second = next(e for e in match_elements(stale_obs, 'button', 'Duplicate choice')
                                        if under_group(stale_obs, e, 'Second group'))
                    choices.request_node_replacement()
                    for _ in range(20):
                        fresh = await observe('choices')
                        fresh_second = next(e for e in match_elements(fresh, 'button', 'Duplicate choice')
                                            if under_group(fresh, e, 'Second group'))
                        if fresh_second['uid'] != stale_second['uid']:
                            break
                        await asyncio.sleep(0.05)
                    check('replacement_has_distinct_uid_same_document', fresh_second['uid'] != stale_second['uid']
                          and fresh['page']['document_id'] == stale_obs['page']['document_id'])
                    before_counts = choices.observed_counts()
                    stale, _ = await action('choices', 'click', {'target': {'role': 'button', 'name': 'Duplicate choice', 'uid': stale_second['uid']}}, obs=stale_obs)
                    check('removed_uid_rejected_without_label_fallback', not stale.get('ok')
                          and stale.get('error', {}).get('code') == 'TARGET_CHANGED' and stale.get('dispatched') is False
                          and choices.observed_counts() == before_counts, safe_result(stale))
                    missing, _ = await action('choices', 'click', {'target': {'role': 'button', 'name': 'Duplicate choice', 'uid': 'never-returned-uid'}}, obs=fresh)
                    check('unobserved_uid_rejected_without_label_fallback', not missing.get('ok')
                          and missing.get('error', {}).get('code') == 'TARGET_NOT_OBSERVED' and missing.get('dispatched') is False
                          and choices.observed_counts() == before_counts, safe_result(missing))

                    states = await observe('choices')
                    selected = match_elements(states, 'option', 'Leçon 6B')
                    combo = match_elements(states, 'combobox', 'Lesson filter')
                    checkbox = match_elements(states, 'checkbox', 'Notifications')
                    disabled = match_elements(states, 'button', 'Unavailable action')
                    check('structured_selected_checked_disabled_preserved', len(selected) == len(combo) == len(checkbox) == len(disabled) == 1
                          and selected[0].get('selected') is True and checkbox[0].get('checked') is True and disabled[0].get('disabled') is True)
                    check('structured_select_value_derived_from_option_label', combo[0].get('value') == 'Leçon 6B'
                          and combo[0].get('value_source') == 'selected_option_labels')
                    snapshot = await observe('choices', output='snapshot')
                    snap = snapshot['page']['snapshot']
                    check('snapshot_state_annotations_match_structured_elements',
                          any('option "Leçon 6B"' in line and '[selected]' in line for line in snap.splitlines())
                          and any('checkbox "Notifications"' in line and '[checked]' in line for line in snap.splitlines())
                          and any('button "Unavailable action"' in line and '[disabled]' in line for line in snap.splitlines())
                          and any('combobox "Lesson filter"' in line and '[value="Leçon 6B"]' in line for line in snap.splitlines()))
                    check('snapshot_schema_v2_and_no_transient_uid', snapshot['page'].get('snapshot_schema') == 'role_name_state_no_transient_uid_v2'
                          and 'uid=' not in snap)
                    check('editable_values_remain_redacted', 'SYNTHETIC-TEXT-MUST-STAY-REDACTED' not in json.dumps(states, ensure_ascii=False)
                          and 'SYNTHETIC-TEXT-MUST-STAY-REDACTED' not in snap)
                    filtered = await observe('choices', output='snapshot', role='option')
                    check('role_filtered_snapshot_retains_selected_state', '[selected]' in filtered['page']['snapshot']
                          and 'Leçon 6B' in filtered['page']['snapshot'] and 'Duplicate choice' not in filtered['page']['snapshot'])
                    filtered_combo = await observe('choices', output='snapshot', role='combobox')
                    check('role_filtered_combobox_retains_derived_value', '[value="Leçon 6B"]' in filtered_combo['page']['snapshot'])

                    full = await observe('choices', output='snapshot', max_chars=65536)
                    pieces, offset = [], 0
                    for _ in range(100):
                        part = await observe('choices', output='snapshot', max_chars=511, offset=offset)
                        page = part['page']
                        if page['document_id'] != full['page']['document_id'] or page.get('content_sha256') != full['page'].get('content_sha256'):
                            raise AssertionError('Static state snapshot changed during pagination')
                        pieces.append(page['snapshot'])
                        if page.get('next_offset') is None:
                            break
                        if page['next_offset'] != offset + len(page['snapshot']) or page['next_offset'] <= offset:
                            raise AssertionError('Noncontiguous state snapshot pagination')
                        offset = page['next_offset']
                    else:
                        raise AssertionError('State snapshot pagination did not finish')
                    combined = ''.join(pieces)
                    check('snapshot_pagination_reconstructs_exact_stateful_text', len(pieces) > 1 and combined == full['page']['snapshot']
                          and hashlib.sha256(combined.encode('utf-8')).hexdigest() == full['page']['content_sha256'])
                    await successful('choices', 'click', {'target': {'role': 'button', 'name': 'Clear notifications'}},
                                     'fixture_updates_checkbox_state')
                    changed = await observe('choices', output='snapshot')
                    check('state_change_updates_pagination_digest', changed['page']['content_sha256'] != full['page']['content_sha256']
                          and changed['page']['document_id'] == full['page']['document_id']
                          and any('checkbox "Notifications"' in line and '[checked]' not in line for line in changed['page']['snapshot'].splitlines()),
                          {'digest_changed': changed['page']['content_sha256'] != full['page']['content_sha256'],
                           'same_document': changed['page']['document_id'] == full['page']['document_id'],
                           'checked_annotation_removed': any('checkbox "Notifications"' in line and '[checked]' not in line for line in changed['page']['snapshot'].splitlines())})
                    report['fixture_counts'] = choices.observed_counts()
                finally:
                    for label, lease in leases.items():
                        try:
                            released = await call('release', {'page_id': tabs[label]['id'], 'lease_token': lease['lease_token']})
                            check(label + '_lease_released', released.get('ok'), fatal=False)
                        except BaseException as exc:
                            check(label + '_lease_released', False, {'failure_type': type(exc).__name__}, fatal=False)
                    try:
                        after = await call('list_pages')
                        current_urls = Counter(p['url'] for p in after.get('pages', []))
                        current_by_id = {p['id']: p['url'] for p in after.get('pages', [])}
                        check('all_preexisting_url_inventory_preserved', after.get('ok') and all(current_urls[url] >= count for url, count in baseline_urls.items()), fatal=False)
                        check('all_preexisting_tab_ids_urls_preserved', after.get('ok') and all(current_by_id.get(pid) == url for pid, url in baseline_by_id.items()), fatal=False)
                        report['preexisting_tab_count'] = len(baseline_by_id)
                    except BaseException as exc:
                        check('preexisting_inventory_recheck', False, {'failure_type': type(exc).__name__}, fatal=False)
    except BaseException as exc:
        failure = exc
        report['failure_type'] = type(exc).__name__
        if isinstance(getattr(exc, 'code', None), str):
            report['failure_code'] = exc.code
    finally:
        if server:
            server.close()
        if controller:
            controller.close()
        elif backend:
            backend.close()
        report['success'] = failure is None and bool(checks) and all(item['passed'] for item in checks)
        report['check_count'] = len(checks)
        report['passed_count'] = sum(item['passed'] for item in checks)
        report['finished_at'] = time.time()
        output = ROOT / 'evidence' / ('editor-followup-' + ('enrolled-' if enrolled else 'owned-') + time.strftime('%Y%m%d-%H%M%S') + '.json')
        output.parent.mkdir(exist_ok=True)
        output.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding='utf-8')
        print('REPORT ' + str(output), flush=True)
    if not report['success']:
        raise RuntimeError('Editor follow-up acceptance did not pass; see sanitized evidence report.') from None
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--enrolled', action='store_true', help='Use only new loopback fixture tabs in the authorized shared broker.')
    asyncio.run(run(parser.parse_args().enrolled))
