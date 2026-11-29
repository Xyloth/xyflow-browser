"""Adversarial core audit using fake browsers and owned temporary SQLite stores.

No live IPC, browser, Windows settings, model, or external service is used.
"""
from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
import random
import subprocess
import sys
import tempfile
import threading
import time
import unittest

from browser_workstation.core import Controller
from browser_workstation.errors import BrowserError


class AuditBackend:
    def __init__(self, count=16):
        self.epoch = 'audit-browser-1'
        self.pages = {number: {'page_id': number, 'url': f'http://127.0.0.1:34567/page-{number}',
            'title': 'Owned fixture', 'target_id': hashlib.sha256(f'target-{number}'.encode()).hexdigest(),
            'document_id': f'document-{number}', 'snapshot': 'Ready',
            'elements': [{'uid': f'{number}_1', 'role': 'button', 'name': 'Commit'},
                         {'uid': f'{number}_2', 'role': 'textbox', 'name': 'Input'}]}
            for number in range(1, count + 1)}
        self.calls = []
        self.observed_ids = []
        self.reconnects = 0
        self.observe_failure = None
        self.list_failure = None
        self.screenshot_failure = None
        self.execute_failure = None
        self.execution_result = None
        self.change_epoch_on_read = False
        self.renumber_on_reconnect = False
        self.delay = 0
        self.active = 0
        self.max_active = 0
        self.instrument_lock = threading.Lock()

    def list_pages(self):
        if self.list_failure:
            error, self.list_failure = self.list_failure, None
            raise error
        return [{'id': number, 'url': page['url'], 'title': page['title']} for number, page in self.pages.items()]

    def observe(self, page_id):
        self.observed_ids.append(page_id)
        if self.observe_failure:
            error, self.observe_failure = self.observe_failure, None
            raise error
        result = {**copy.deepcopy(self.pages[page_id]), 'epoch': self.epoch}
        if self.change_epoch_on_read:
            self.change_epoch_on_read = False
            self.reconnect()
        return result

    def execute(self, operation, page_id, args):
        if operation == 'screenshot' and self.screenshot_failure:
            error, self.screenshot_failure = self.screenshot_failure, None
            raise error
        with self.instrument_lock:
            self.active += 1
            self.max_active = max(self.max_active, self.active)
        try:
            if self.delay:
                time.sleep(self.delay)
            self.calls.append((operation, page_id, copy.deepcopy(args)))
            if self.execute_failure and not self.execute_failure.ambiguous:
                raise self.execute_failure
            if operation != 'screenshot':
                self.pages[page_id]['snapshot'] += '\nCommitted'
            if self.execute_failure:
                raise self.execute_failure
            if self.execution_result is not None:
                return copy.deepcopy(self.execution_result)
            return {'ok': True, 'operation': operation, 'page_id': page_id}
        finally:
            with self.instrument_lock:
                self.active -= 1

    def new_page(self, url):
        number = max(self.pages) + 1
        self.pages[number] = {**copy.deepcopy(self.pages[1]), 'page_id': number, 'url': url,
                              'target_id': hashlib.sha256(f'new-target-{number}'.encode()).hexdigest()}
        self.calls.append(('open_page', number, {}))
        return {'id': number, 'url': url, 'title': 'New fixture'}

    def reconnect(self):
        self.reconnects += 1
        self.epoch = f'audit-browser-{self.reconnects + 1}'
        if self.renumber_on_reconnect:
            first, second = self.pages[1], self.pages[2]
            self.pages[1], self.pages[2] = {**second, 'page_id': 1}, {**first, 'page_id': 2}
        return {'ok': True}

    def close(self):
        pass


class CoreAuditTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.backend = AuditBackend()
        self.controller = Controller(self.backend, self.temp.name)

    def tearDown(self):
        self.controller.close()
        self.temp.cleanup()

    def call(self, method, params=None, client='owner'):
        return self.controller.dispatch(method, params or {}, client)

    def context(self, page_id=1, client='owner'):
        lease = self.call('acquire', {'page_id': page_id}, client)
        observed = self.call('observe', {'page_id': page_id}, client)
        self.assertTrue(lease['ok'], lease)
        self.assertTrue(observed['ok'], observed)
        return {'page_id': page_id, 'lease_token': lease['lease_token'],
                'expected_epoch': observed['epoch'], 'observation_token': observed['observation_token']}

    def click(self, context, request_id='action-1', client='owner', **extra):
        return self.call('click', {**context, 'request_id': request_id,
                                   'target': {'role': 'button', 'name': 'Commit'}, **extra}, client)

    def parallel(self, functions):
        barrier = threading.Barrier(len(functions) + 1)
        results, errors = [], []
        output_lock = threading.Lock()
        def execute(function):
            try:
                barrier.wait(timeout=5)
                result = function()
                with output_lock:
                    results.append(result)
            except BaseException as error:
                with output_lock:
                    errors.append(error)
        threads = [threading.Thread(target=execute, args=(function,)) for function in functions]
        for thread in threads:
            thread.start()
        barrier.wait(timeout=5)
        for thread in threads:
            thread.join(timeout=5)
        self.assertFalse(any(thread.is_alive() for thread in threads), 'audit worker deadlocked')
        self.assertEqual(errors, [])
        return results

    def test_targeted_observe_does_not_replay_numeric_id_after_reconnect(self):
        self.backend.renumber_on_reconnect = True
        self.backend.observe_failure = BrowserError('disconnected', 'synthetic transport failure')
        result = self.call('observe', {'page_id': 1})
        self.assertFalse(result['ok'], 'returned a different tab under a reused numeric ID')
        self.assertEqual(result['error']['code'], 'DISCONNECTED')
        self.assertEqual(self.backend.observed_ids, [1])
        self.assertEqual(self.backend.reconnects, 0)
        self.assertEqual(result['recovery']['state'], 'connection_review')

    def test_targeted_screenshot_does_not_capture_reassigned_page_after_reconnect(self):
        self.backend.renumber_on_reconnect = True
        self.backend.screenshot_failure = BrowserError('disconnected', 'synthetic transport failure')
        result = self.call('screenshot', {'page_id': 1})
        self.assertFalse(result['ok'])
        self.assertEqual(result['error']['code'], 'DISCONNECTED')
        self.assertEqual(self.backend.reconnects, 0)
        self.assertEqual(self.backend.calls, [])

    def test_targeted_read_epoch_change_before_success_is_not_silently_accepted(self):
        self.backend.change_epoch_on_read = True
        result = self.call('observe', {'page_id': 1})
        self.assertFalse(result['ok'])
        self.assertEqual(result['error']['code'], 'STALE_EPOCH')
        self.assertEqual(self.controller._observations, {})

    def test_acquire_cannot_bind_reassigned_number_after_transport_failure(self):
        self.backend.renumber_on_reconnect = True
        self.backend.list_failure = BrowserError('disconnected', 'synthetic')
        result = self.call('acquire', {'page_id': 1})
        self.assertEqual(result['error']['code'], 'DISCONNECTED')
        self.assertEqual(self.backend.reconnects, 0)
        self.assertEqual(self.call('status')['leases'], [])

    def test_listing_can_show_remapped_pages_after_explicit_reconnect(self):
        self.backend.renumber_on_reconnect = True
        original = self.backend.pages[2]['url']
        self.backend.list_failure = BrowserError('disconnected', 'synthetic')
        result = self.call('list_pages')
        self.assertFalse(result['ok'])
        self.assertEqual(self.backend.reconnects, 0)
        self.assertTrue(self.call('reconnect')['ok'])
        result = self.call('list_pages')
        self.assertTrue(result['ok'])
        self.assertEqual(result['pages'][0]['url'], original)
        self.assertEqual(self.backend.reconnects, 1)

    def test_stale_snapshot_retry_with_unchanged_epoch_still_works(self):
        self.backend.observe_failure = BrowserError('stale_snapshot', 'synthetic')
        result = self.call('observe', {'page_id': 1})
        self.assertTrue(result['ok'])
        self.assertEqual(self.backend.observed_ids, [1, 1])
        self.assertEqual(self.backend.reconnects, 0)

    def test_same_transport_document_race_never_forces_reconnect_consent(self):
        self.backend.observe_failure = BrowserError('session_changed', 'document raced snapshot, same transport')
        result = self.call('observe', {'page_id': 1})
        self.assertTrue(result['ok'])
        self.assertEqual(self.backend.observed_ids, [1, 1])
        self.assertEqual(self.backend.reconnects, 0)

    def test_already_reconnected_backend_does_not_reconnect_again(self):
        read = self.backend.list_pages
        changed = False
        def changed_transport_once():
            nonlocal changed
            if not changed:
                changed = True
                self.backend.reconnect()
                raise BrowserError('session_changed', 'backend already reconnected')
            return read()
        self.backend.list_pages = changed_transport_once
        result = self.call('list_pages')
        self.assertTrue(result['ok'])
        self.assertEqual(self.backend.reconnects, 1)

    def test_post_action_disconnect_is_unknown_without_reconnecting(self):
        context = self.context()
        execute = self.backend.execute
        def action(*args):
            value = execute(*args)
            self.backend.observe_failure = BrowserError('disconnected', 'synthetic')
            self.backend.renumber_on_reconnect = True
            return value
        self.backend.execute = action
        result = self.click(context, expect={'text': 'Committed'})
        self.assertEqual(result['receipt']['state'], 'unknown')
        self.assertEqual(result['error']['code'], 'DISCONNECTED')
        self.assertEqual(self.backend.reconnects, 0)
        self.assertTrue(result['input_acknowledged'])
        self.assertEqual(len(self.backend.calls), 1)

    def test_explicit_negative_backend_ack_never_records_success(self):
        self.backend.execution_result = {'ok': False, 'error': 'synthetic private backend message'}
        result = self.click(self.context())
        self.assertFalse(result['ok'])
        self.assertEqual(result['receipt']['state'], 'unknown')
        self.assertNotIn('synthetic private backend message', json.dumps(result))
        self.assertEqual(len(self.backend.calls), 1)

    def test_twenty_four_concurrent_identical_requests_dispatch_once(self):
        context = self.context()
        results = self.parallel([lambda: self.click(context) for _ in range(24)])
        self.assertEqual(len(self.backend.calls), 1)
        self.assertTrue(all(result['ok'] for result in results))
        self.assertEqual(sum(bool(result.get('replayed')) for result in results), 23)
        self.assertEqual(self.call('receipt', {'request_id': 'action-1'})['receipt']['dispatch_attempts'], 1)

    def test_concurrent_new_ids_cannot_reuse_consumed_observation(self):
        context = self.context()
        results = self.parallel([lambda index=index: self.click(context, f'action-{index}') for index in range(24)])
        self.assertEqual(sum(result['ok'] for result in results), 1)
        self.assertEqual(len(self.backend.calls), 1)
        self.assertTrue(all(result['ok'] or result['error']['code'] == 'STALE_OBSERVATION' for result in results))

    def test_sixteen_clients_competing_for_one_lease_have_one_winner(self):
        for round_number in range(8):
            actors = [f'actor-{round_number}-{index}' for index in range(16)]
            results = self.parallel([lambda actor=actor: (actor, self.call('acquire', {'page_id': 1}, actor)) for actor in actors])
            winners = [(actor, result) for actor, result in results if result['ok']]
            self.assertEqual(len(winners), 1)
            actor, lease = winners[0]
            self.assertTrue(self.call('release', {'page_id': 1, 'lease_token': lease['lease_token']}, actor)['ok'])

    def test_independent_tab_clients_are_serialized_without_losing_actions(self):
        contexts = [(self.context(page_id, f'actor-{page_id}'), f'actor-{page_id}') for page_id in range(1, 13)]
        self.backend.delay = .003
        results = self.parallel([lambda context=context, actor=actor: self.click(context, f'action-{actor}', actor)
                                 for context, actor in contexts])
        self.assertTrue(all(result['ok'] for result in results), results)
        self.assertEqual(len(self.backend.calls), 12)
        self.assertEqual(self.backend.max_active, 1)

    def test_reconnect_cannot_interleave_with_dispatched_mutation(self):
        context = self.context()
        entered, release, reconnect_started, reconnect_done = (threading.Event() for _ in range(4))
        execute = self.backend.execute
        outputs = {}
        def blocking_action(*args):
            entered.set()
            if not release.wait(5):
                raise AssertionError('test release was not signaled')
            return execute(*args)
        def reconnect():
            reconnect_started.set()
            outputs['reconnect'] = self.call('reconnect')
            reconnect_done.set()
        self.backend.execute = blocking_action
        action_thread = threading.Thread(target=lambda: outputs.update(action=self.click(context)))
        reconnect_thread = threading.Thread(target=reconnect)
        action_thread.start()
        try:
            self.assertTrue(entered.wait(3))
            reconnect_thread.start()
            self.assertTrue(reconnect_started.wait(3))
            self.assertFalse(reconnect_done.wait(.03))
            self.assertEqual(self.backend.reconnects, 0)
        finally:
            release.set()
            action_thread.join(5)
            if reconnect_thread.ident is not None:
                reconnect_thread.join(5)
        self.assertFalse(action_thread.is_alive())
        self.assertFalse(reconnect_thread.is_alive())
        self.assertTrue(outputs['action']['ok'])
        self.assertTrue(outputs['reconnect']['ok'])
        self.assertEqual(len(self.backend.calls), 1)

    def test_fingerprint_cache_is_bounded_and_evicted_requests_are_not_false_success(self):
        self.controller._fingerprint_capacity = 3
        context = self.context()
        original_context = dict(context)
        for index in range(8):
            if index:
                context['observation_token'] = self.call('observe', {'page_id': 1})['observation_token']
            self.assertTrue(self.click(context, f'cache-{index}')['ok'])
        self.assertLessEqual(len(self.controller._fingerprints), 3)
        replay = self.click(original_context, 'cache-0', target={'role': 'button', 'name': 'Different action'})
        self.assertFalse(replay['ok'])
        self.assertTrue(replay['replayed'])
        self.assertFalse(replay['dispatched'])
        self.assertEqual(replay['error']['code'], 'REQUEST_PAYLOAD_UNVERIFIED')
        self.assertEqual(replay['payload_match'], 'not_available_after_cache_eviction')
        self.assertEqual(replay['receipt']['state'], 'succeeded')
        self.assertEqual(len(self.backend.calls), 8)

    def test_cross_actor_request_id_collision_never_discloses_receipt(self):
        contexts = [(self.context(page_id, f'actor-{page_id}'), f'actor-{page_id}') for page_id in range(1, 13)]
        results = self.parallel([lambda context=context, actor=actor: self.click(context, 'shared-id', actor)
                                 for context, actor in contexts])
        self.assertEqual(sum(result['ok'] for result in results), 1)
        rejected = [result for result in results if not result['ok']]
        self.assertTrue(all(result['error']['code'] == 'REQUEST_OWNER_MISMATCH' and 'receipt' not in result for result in rejected))
        self.assertEqual(len(self.backend.calls), 1)

    def test_many_new_ids_cannot_evade_uncertain_action(self):
        context = self.context()
        self.backend.execute_failure = BrowserError('timeout', 'synthetic', ambiguous=True)
        initial = self.click(context)
        self.assertEqual(initial['receipt']['state'], 'unknown')
        observed = self.call('observe', {'page_id': 1})
        fresh = {**context, 'observation_token': observed['observation_token']}
        results = self.parallel([lambda index=index: self.click(fresh, f'new-{index}') for index in range(20)])
        self.assertTrue(all(result['error']['code'] == 'UNRESOLVED_ACTION' for result in results))
        self.assertEqual(len(self.backend.calls), 1)

    def test_randomized_page_renumbering_keeps_all_unknown_barriers(self):
        originals = {}
        self.backend.execute_failure = BrowserError('timeout', 'synthetic', ambiguous=True)
        for page_id in range(1, 13):
            result = self.click(self.context(page_id), f'original-{page_id}')
            originals[self.backend.pages[page_id]['target_id']] = result['receipt']['request_id']
        self.controller.close()
        shuffled = list(self.backend.pages.values())
        random.Random(74031).shuffle(shuffled)
        self.backend.pages = {number: {**page, 'page_id': number} for number, page in enumerate(shuffled, 1)}
        self.backend.execute_failure = None
        self.controller = Controller(self.backend, self.temp.name)
        for number, page in self.backend.pages.items():
            if page['target_id'] in originals:
                result = self.click(self.context(number), f'renumbered-{number}')
                self.assertEqual(result['error']['code'], 'UNRESOLVED_ACTION')
        self.assertEqual(len(self.backend.calls), 12)

    def test_cross_actor_reconciliation_and_status_keep_ownership(self):
        self.backend.execute_failure = BrowserError('timeout', 'synthetic', ambiguous=True)
        self.click(self.context(), 'private-action')
        other_observation = self.call('observe', {'page_id': 1}, 'other')
        result = self.call('reconcile', {'request_id': 'private-action', 'page_id': 1, 'observed_outcome': 'succeeded',
            'expected_epoch': other_observation['epoch'], 'observation_token': other_observation['observation_token'],
            'expect': {'text': 'Committed'}}, 'other')
        self.assertEqual(result['error']['code'], 'REQUEST_OWNER_MISMATCH')
        other_status = self.call('status', client='other')
        self.assertEqual(other_status['unresolved_actions'], 1)
        self.assertEqual(other_status['unresolved_receipts'], [])

    def test_seeded_unicode_observations_stay_within_wire_budget(self):
        rng = random.Random(182947)
        alphabet = ['a', '漢', '🚀', '\\', '"', '\n']
        for iteration in range(12):
            names = [''.join(rng.choices(alphabet, k=rng.randint(100, 4096))) for _ in range(80)]
            self.backend.pages[1]['elements'] = [{'uid': f'1_{i}', 'role': 'button', 'name': name} for i, name in enumerate(names)]
            self.backend.pages[1]['snapshot'] = '\n'.join(names)
            result = self.call('observe', {'page_id': 1})
            self.assertTrue(result['ok'], result)
            encoded = json.dumps(result, ensure_ascii=False, separators=(',', ':')).encode()
            self.assertLess(len(encoded), 180 * 1024, iteration)
            returned = result['page']['elements']
            self.assertEqual([element['name'] for element in returned], names[:len(returned)])

    def test_restart_never_reexecutes_changed_secret_under_same_request_id(self):
        context = self.context()
        params = {**context, 'request_id': 'fill-restart', 'target': {'role': 'textbox', 'name': 'Input'},
                  'value': 'SYNTHETIC-PRIVATE-AUDIT-VALUE'}
        result = self.call('fill', params)
        self.assertTrue(result['ok'])
        self.controller.close()
        self.controller = Controller(self.backend, self.temp.name)
        params['value'] = 'DIFFERENT-SYNTHETIC-PRIVATE-VALUE'
        replay = self.call('fill', params)
        self.assertFalse(replay['ok'], 'old receipt must not claim changed arguments succeeded')
        self.assertEqual(replay['error']['code'], 'REQUEST_PAYLOAD_UNVERIFIED')
        self.assertTrue(replay['replayed'])
        self.assertFalse(replay['dispatched'])
        self.assertEqual(replay['payload_match'], 'not_available_after_restart')
        self.assertEqual(len(self.backend.calls), 1)
        for file in Path(self.temp.name).glob('actions.sqlite*'):
            data = file.read_bytes()
            self.assertNotIn(b'SYNTHETIC-PRIVATE', data)
            self.assertNotIn(b'http://127.0.0.1', data)

    def test_actual_process_exit_after_effect_recovers_durable_unknown(self):
        store = Path(self.temp.name) / 'crash-store'
        script = '''import os,sys
from pathlib import Path
sys.path.insert(0,sys.argv[2])
from test_core_audit import AuditBackend
from browser_workstation.core import Controller
b=AuditBackend()
def crash(operation,page_id,args):
    Path(sys.argv[1],"synthetic-effect").write_text("once",encoding="ascii")
    os._exit(23)
b.execute=crash
c=Controller(b,sys.argv[1])
lease=c.dispatch("acquire",{"page_id":1},"owner")
obs=c.dispatch("observe",{"page_id":1},"owner")
c.dispatch("click",{"page_id":1,"lease_token":lease["lease_token"],"expected_epoch":obs["epoch"],"observation_token":obs["observation_token"],"request_id":"crashed-action","target":{"role":"button","name":"Commit"}},"owner")
'''
        child = subprocess.run([sys.executable, '-c', script, str(store), str(Path(__file__).parent)],
                               capture_output=True, text=True, timeout=10)
        self.assertEqual(child.returncode, 23, child.stderr)
        self.assertEqual((store / 'synthetic-effect').read_text(), 'once')
        backend = AuditBackend()
        with Controller(backend, store) as recovered:
            receipt = recovered.dispatch('receipt', {'request_id': 'crashed-action'}, 'owner')['receipt']
            self.assertEqual(receipt['state'], 'unknown')
            self.assertEqual(receipt['dispatch_attempts'], 1)
            self.assertEqual(receipt['error_code'], 'BROKER_RESTART')
            duplicate = recovered.dispatch('click', {'page_id': 1, 'lease_token': 'old', 'expected_epoch': 'old',
                'observation_token': 'old', 'request_id': 'crashed-action', 'target': {'role': 'button', 'name': 'Commit'}}, 'owner')
            self.assertTrue(duplicate['replayed'])
            self.assertFalse(duplicate['dispatched'])
            self.assertEqual(backend.calls, [])

    def test_actual_other_process_cannot_claim_live_controller_store(self):
        script = '''import sys
sys.path.insert(0,sys.argv[2])
from test_core_audit import AuditBackend
from browser_workstation.core import Controller,CoreError
try:
    c=Controller(AuditBackend(),sys.argv[1])
except CoreError as error:
    sys.exit(0 if error.code=="STATE_BUSY" else 3)
c.close()
sys.exit(2)
'''
        child = subprocess.run([sys.executable, '-c', script, self.temp.name, str(Path(__file__).parent)],
                               capture_output=True, text=True, timeout=10)
        self.assertEqual(child.returncode, 0, child.stderr)
        self.assertTrue(self.call('status')['ok'])


if __name__ == '__main__':
    unittest.main()
