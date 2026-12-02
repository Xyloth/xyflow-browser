"""Owned protocol subprocesses and isolated fixtures; no enrolled browser."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from browser_workstation.backend import GoogleBackend, StdioRPC
from browser_workstation.errors import BrowserError
from browser_workstation.fixtures import FixtureServer
from tests.test_transport_recovery import SERVER


class AvailabilityBackendTests(unittest.TestCase):
    def rpc(self, source=None):
        rpc = StdioRPC([sys.executable, '-u', '-c', source or SERVER.replace('STATUS_DELAY', '0')], timeout=1)
        self.addCleanup(rpc.close)
        rpc.request('ping')
        return rpc

    def failure(self, code, fn):
        with self.assertRaises(BrowserError) as caught:
            fn()
        self.assertEqual(caught.exception.code, code)
        return caught.exception

    def timeout_mutation(self, rpc, **arguments):
        return self.failure('transport_timeout', lambda: rpc.request('tools/call',
            {'name':'click','arguments':{'delay':.3, **arguments}}, mutation=True, timeout=.02))

    def backend(self, rpc):
        backend = GoogleBackend()
        backend._rpc = rpc
        backend._connection_state = 'reconnect_required'
        backend._start = Mock()
        return backend

    def test_mutation_timeout_retains_dispatch_beyond_pending_count(self):
        rpc = self.rpc()
        self.assertTrue(self.timeout_mutation(rpc).ambiguous)
        self.assertEqual(rpc.health()['outstanding_request_count'], 0)
        self.assertEqual(rpc.health()['unsettled_dispatch_count'], 1)
        proof = rpc.retire_failed_connection()
        self.assertTrue(proof['owned_helper_exit_verified'])
        self.assertEqual(proof['historical_unsettled_request_count'], 1)
        self.assertFalse(proof['historical_actions_settled'])
        self.assertFalse(proof['browser_close_requested'])
        self.assertIsNotNone(rpc.process.poll())
        self.failure('helper_retirement_changed', rpc.retire_failed_connection)

    def test_late_mutation_denial_cannot_be_replaced(self):
        rpc = self.rpc(); self.timeout_mutation(rpc, deny=True)
        until=time.monotonic()+2
        while rpc.health()['unsettled_dispatch_count'] and time.monotonic()<until: time.sleep(.01)
        self.assertEqual(rpc.health()['last_late_code'],'access_denied')
        self.failure('access_denied',rpc.retire_failed_connection)
        self.assertIsNone(rpc.process.poll())

    def test_dead_helper_retained_read_can_be_repaired_without_erasing_history(self):
        rpc=self.rpc()
        self.failure('read_timeout',lambda:rpc.request('tools/call',{'name':'take_snapshot','arguments':{'delay':30}},timeout=.02))
        self.assertEqual(rpc.health()['pending_read_count'],1)
        rpc.process.terminate();rpc.process.wait(5);rpc._reader.join(1)
        self.assertTrue(rpc.health()['owned_helper_exit_observed'])
        self.assertTrue(rpc.health()['dead_helper_read_retirement_eligible'])
        backend=self.backend(rpc)
        proof=backend.repair_connection(expected_backend_epoch=backend.epoch)
        self.assertTrue(proof['owned_helper_exit_verified'])
        self.assertEqual(proof['retired_pending_read_count'],1)
        self.assertEqual(rpc.health()['pending_read_count'],1)
        self.assertFalse(proof['historical_actions_settled'])

    def test_active_caller_blocks_retirement(self):
        rpc=self.rpc(); outcomes=[]
        def call():
            try: outcomes.append(rpc.request('tools/call',{'name':'click','arguments':{'delay':.2}},mutation=True))
            except BrowserError as error: outcomes.append(error.code)
        thread=threading.Thread(target=call);thread.start()
        until=time.monotonic()+1
        while not rpc.health()['active_caller_count'] and time.monotonic()<until: time.sleep(.005)
        self.failure('read_pending',rpc.retire_failed_connection)
        thread.join(2);self.assertEqual(len(outcomes),1)
        self.assertIsNone(rpc.process.poll())

    def test_pending_connection_approval_cannot_be_retired(self):
        rpc=self.rpc(SERVER.replace('STATUS_DELAY','.3'))
        self.failure('transport_timeout',lambda:rpc.request('workstation/connection_status',{'start':True},timeout=.02))
        self.assertTrue(rpc.health()['pending_approval_possible'])
        self.failure('consent_required',rpc.retire_failed_connection)

    def test_popen_identity_mismatch_never_signals_other_process(self):
        rpc=self.rpc();original=rpc.process;fake=Mock(pid=original.pid)
        rpc.process=fake
        try:self.failure('helper_identity_changed',rpc.retire_failed_connection)
        finally:rpc.process=original
        fake.terminate.assert_not_called()

    def test_unverified_exit_never_starts_replacement(self):
        rpc=self.rpc();self.timeout_mutation(rpc)
        backend=self.backend(rpc)
        with patch.object(rpc.process,'terminate'), patch.object(rpc.process,'kill'), patch.object(
                rpc.process,'wait',side_effect=subprocess.TimeoutExpired('owned-helper',3)):
            error=self.failure('helper_retirement_unconfirmed',lambda:backend.repair_connection(expected_backend_epoch=backend.epoch))
        self.assertFalse(error.diagnostics['owned_helper_exit_verified'])
        backend._start.assert_not_called();self.assertIsNone(rpc.process.poll())

    def test_late_auth_consent_and_dialog_each_prohibit_retirement(self):
        for message,code in [('Authentication required','authentication_required'),('Consent required','consent_required'),('Dialog is open','dialog_open')]:
            with self.subTest(code=code):
                rpc=self.rpc(SERVER.replace('STATUS_DELAY','0').replace('Access denied: secret-marker https://private.invalid/?token=secret',message))
                self.timeout_mutation(rpc,deny=True)
                until=time.monotonic()+2
                while rpc.health()['unsettled_dispatch_count'] and time.monotonic()<until:time.sleep(.01)
                self.failure(code,rpc.retire_failed_connection)
                self.assertIsNone(rpc.process.poll())

    def test_reader_denial_waiting_on_retirement_lock_blocks_replacement(self):
        for message,code in [('Access denied','access_denied'),('Authentication required','authentication_required'),
                             ('Consent required','consent_required'),('Dialog is open','dialog_open')]:
            with self.subTest(code=code):
                rpc=self.rpc(SERVER.replace('STATUS_DELAY','0').replace('Access denied: secret-marker https://private.invalid/?token=secret',message))
                self.timeout_mutation(rpc,deny=True)
                reader_waiting=threading.Event();inner=threading.RLock()
                class ReaderBarrierLock:
                    def __enter__(self):
                        if threading.current_thread() is rpc._reader:reader_waiting.set()
                        inner.acquire();return self
                    def __exit__(self,*unused):inner.release()
                rpc._lock=ReaderBarrierLock()
                terminate=rpc.process.terminate
                def terminate_after_reader_has_frame():
                    if not reader_waiting.wait(2):raise AssertionError('Reader did not reach final frame lock')
                    terminate()
                backend=self.backend(rpc);old=backend.epoch
                with patch.object(rpc.process,'terminate',side_effect=terminate_after_reader_has_frame):
                    error=self.failure(code,lambda:backend.repair_connection(expected_backend_epoch=old))
                self.assertTrue(error.diagnostics['owned_helper_exit_verified'])
                self.assertEqual(error.diagnostics['previous_epoch'],old)
                self.assertNotEqual(backend.epoch,old)
                self.assertFalse(error.diagnostics['replacement_started'])
                self.assertFalse(rpc._reader.is_alive())
                self.assertEqual(rpc.health()['last_late_code'],code)
                backend._start.assert_not_called()

    def test_reader_must_finish_before_any_replacement(self):
        rpc=self.rpc();self.timeout_mutation(rpc)
        backend=self.backend(rpc);old=backend.epoch
        with patch.object(rpc._reader,'join'),patch.object(rpc._reader,'is_alive',return_value=True):
            error=self.failure('helper_drain_unconfirmed',lambda:backend.repair_connection(expected_backend_epoch=old))
        self.assertTrue(error.diagnostics['owned_helper_exit_verified'])
        self.assertEqual(error.diagnostics['previous_epoch'],old)
        backend._start.assert_not_called()

    def test_failed_connection_repair_returns_exact_exit_epoch_proof(self):
        rpc=self.rpc();self.timeout_mutation(rpc)
        backend=self.backend(rpc);old=backend.epoch;browser=Mock();browser.poll.return_value=None;backend._browser=browser
        proof=backend.repair_connection(expected_backend_epoch=old)
        self.assertTrue(proof['ok']);self.assertTrue(proof['browser_preserved'])
        self.assertEqual(proof['previous_epoch'],old);self.assertNotEqual(proof['epoch'],old)
        self.assertIsNotNone(rpc.process.poll());browser.terminate.assert_not_called()
        backend._start.assert_called_once()

    def test_replacement_failure_keeps_retirement_proof(self):
        rpc=self.rpc();self.timeout_mutation(rpc)
        backend=self.backend(rpc);old=backend.epoch
        backend._start=Mock(side_effect=BrowserError('backend_unavailable','Unavailable'))
        error=self.failure('backend_unavailable',lambda:backend.repair_connection(expected_backend_epoch=old))
        self.assertTrue(error.diagnostics['owned_helper_exit_verified'])
        self.assertEqual(error.diagnostics['previous_epoch'],old)
        self.assertEqual(error.diagnostics['epoch'],backend.epoch)

    def test_stale_epoch_and_no_old_helper_do_not_create_helper(self):
        backend=GoogleBackend();backend._start=Mock()
        self.failure('session_changed',lambda:backend.repair_connection(expected_backend_epoch='old'))
        self.failure('connection_repair_not_needed',lambda:backend.repair_connection(expected_backend_epoch=backend.epoch))
        backend._start.assert_not_called()

    def test_gate_is_refreshed_and_pending_approval_prevents_replacement(self):
        source=SERVER.replace('STATUS_DELAY','0').replace("'state':'connected'","'state':'pending'")
        rpc=self.rpc(source);backend=self.backend(rpc);backend.mode='enrolled'
        backend._read_enrollment=Mock(return_value=({},None))
        self.failure('consent_required',lambda:backend.repair_connection(expected_backend_epoch=backend.epoch))
        self.assertIsNone(rpc.process.poll());backend._start.assert_not_called()

    def test_live_healthy_gate_not_replaced_even_if_cached_failed(self):
        rpc=self.rpc();backend=self.backend(rpc);backend.mode='enrolled'
        backend._read_enrollment=Mock(return_value=({},None))
        self.failure('connection_repair_not_needed',lambda:backend.repair_connection(expected_backend_epoch=backend.epoch))
        self.assertIsNone(rpc.process.poll())

    def test_live_failed_gate_retirement_requires_current_gate_evidence(self):
        rpc=self.rpc(SERVER.replace('STATUS_DELAY','0').replace("'state':'connected'","'state':'failed'"))
        backend=self.backend(rpc);backend.mode='enrolled'
        backend._read_enrollment=Mock(return_value=({},None))
        proof=backend.repair_connection(expected_backend_epoch=backend.epoch)
        self.assertTrue(proof['owned_helper_exit_verified']);self.assertIsNotNone(rpc.process.poll())

    def test_explicit_denial_from_fresh_gate_blocks_retirement(self):
        rpc=self.rpc(SERVER.replace('STATUS_DELAY','0').replace("'state':'connected'","'state':'denied'"))
        backend=self.backend(rpc);backend.mode='enrolled'
        backend._read_enrollment=Mock(return_value=({},None))
        self.failure('access_denied',lambda:backend.repair_connection(expected_backend_epoch=backend.epoch))
        self.assertIsNone(rpc.process.poll())

    def test_gate_failure_metadata_rejects_unbounded_or_raw_data(self):
        backend=GoogleBackend()
        self.failure('protocol_error',lambda:backend._record_connection_gate({'state':'failed','attempt_count':1,
            'failure':{'subtype':'secret url','phase':'connection_attempt','timestamp':'now','event_id':'bad'}}))

    def test_window_close_requires_python_creation_ledger(self):
        backend=GoogleBackend();backend._browser_request=Mock()
        self.failure('managed_window_not_owned',lambda:backend.close_managed_window(3,['a'*64]))
        backend._browser_request.assert_not_called()

    def test_window_changed_is_definite_non_dispatch(self):
        backend=GoogleBackend();backend._managed_windows[3]={'a'*64}
        backend._browser_request=Mock(return_value={'ok':False,'error':'managed_window_changed','input_started':False})
        error=self.failure('managed_window_changed',lambda:backend.close_managed_window(3,['a'*64]))
        self.assertFalse(error.ambiguous);self.assertIn(3,backend._managed_windows)

    def test_restored_ownership_is_local_and_still_requires_fresh_window_proof(self):
        backend=GoogleBackend();backend._browser_request=Mock()
        result=backend.restore_managed_ownership(3,['a'*64])
        self.assertFalse(result['browser_control_performed']);backend._browser_request.assert_not_called()
        self.failure('managed_window_changed',lambda:backend.restore_managed_ownership(3,['b'*64]))
        backend._browser_request=Mock(return_value={'ok':False,'error':'managed_window_changed','input_started':False})
        self.failure('managed_window_changed',lambda:backend.close_managed_window(3,['a'*64]))
        self.assertIn(3,backend._managed_windows)

    def test_restored_ownership_rejects_unbounded_or_invalid_record(self):
        backend=GoogleBackend()
        for window,targets in [(True,['a'*64]),(-1,['a'*64]),(3,[]),(3,['a'*64,'a'*64]),(3,['private']),(3,[{}])]:
            self.failure('invalid_argument',lambda:backend.restore_managed_ownership(window,targets))

    @unittest.skipUnless(shutil.which('node'),'Node required')
    def test_node_gate_and_window_contracts(self):
        result=subprocess.run([shutil.which('node'),str(Path(__file__).with_name('test_availability_gate.mjs'))],capture_output=True,text=True,timeout=20)
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertGreaterEqual(json.loads(result.stdout)['checks'],13)


@unittest.skipUnless(os.environ.get('XYFLOW_AVAILABILITY_OWNED') == '1', 'Explicit isolated Chrome availability audit only')
class OwnedChromeAvailabilityTests(unittest.TestCase):
    def test_managed_windows_survive_exact_helper_replacement(self):
        root=Path(__file__).resolve().parents[1]
        state=root/'state';state.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='availability-owned-',dir=state,ignore_cleanup_errors=True) as directory, FixtureServer() as fixture:
            self.assertTrue(Path(directory).resolve().is_relative_to(state.resolve()))
            backend=GoogleBackend({'project_root':str(root),'state_dir':directory,'allowed_origins':[fixture.origin],
                'request_timeout':20,'startup_timeout':45})
            try:
                window=backend.new_window(fixture.origin+'/fixture')
                browser=backend._browser;browser_pid=browser.pid;old_rpc=backend._rpc;old_pid=old_rpc.process.pid
                observed=backend.observe(window['page_id'])
                self.assertEqual(observed['target_id'],window['target_id'])
                # Second independent helper attached only to this test's
                # private browser. It must report the same authoritative ID.
                sibling=GoogleBackend({'project_root':str(root),'state_dir':str(Path(directory)/'sibling'),
                    'allowed_origins':[fixture.origin],'request_timeout':20})
                sibling._browser_url=backend._browser_url;sibling._launch_browser=Mock()
                try:
                    shared=sibling.target_status(window['target_id'])
                    self.assertFalse(shared['closed'])
                    self.assertIn(window['target_id'],[p['target_id'] for p in shared['pages']])
                    with self.assertRaises(BrowserError) as refused:
                        sibling.close_managed_window(window['window_id'],[window['target_id']])
                    self.assertEqual(refused.exception.code,'managed_window_not_owned')
                finally:sibling.close()
                # Controlled fault of this test's helper only. Browser remains.
                old_rpc.process.terminate();old_rpc.process.wait(5)
                proof=backend.repair_connection(expected_backend_epoch=backend.epoch)
                self.assertTrue(proof['owned_helper_exit_verified'])
                self.assertEqual(backend._browser.pid,browser_pid);self.assertIsNone(browser.poll())
                self.assertNotEqual(backend._rpc.process.pid,old_pid)
                identity=backend.target_status(window['target_id'])
                self.assertFalse(identity['closed'])
                closed=backend.close_managed_window(window['window_id'],[window['target_id']])
                self.assertTrue(closed['ok']);self.assertIsNone(browser.poll())
                self.assertTrue(backend.target_status(window['target_id'])['closed'])
                restored_window=backend.new_window(fixture.origin+'/fixture')
                restored=GoogleBackend({'project_root':str(root),'state_dir':str(Path(directory)/'restored'),
                    'allowed_origins':[fixture.origin],'request_timeout':20})
                restored._browser_url=backend._browser_url;restored._launch_browser=Mock()
                try:
                    restored.restore_managed_ownership(restored_window['window_id'],[restored_window['target_id']])
                    self.assertTrue(restored.close_managed_window(restored_window['window_id'],[restored_window['target_id']])['ok'])
                    self.assertIsNone(browser.poll())
                finally:restored.close()
                # The creator's old receipt survives a manual/other-helper
                # closure and must retire without touching any other target.
                absent=backend.close_managed_window(restored_window['window_id'],[restored_window['target_id']])
                self.assertTrue(absent['already_closed']);self.assertFalse(absent['input_started'])
                self.assertIsNone(browser.poll())
            finally:backend.close()


if __name__=='__main__':unittest.main()
