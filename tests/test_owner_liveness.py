"""Owner diagnostics expose evidence, never process IDs or adoption authority."""
import os
import threading
import unittest
from unittest.mock import patch
from browser_workstation.ipc import IPCError, PipeServer


@unittest.skipUnless(os.name == 'nt', 'Windows process identity contract')
class OwnerLivenessTests(unittest.TestCase):
    def setUp(self):
        self.server = PipeServer(lambda *args: {})
        self.server._sessions['actor'] = (12345, 'creation-proof')

    def test_missing_owner_is_unknown(self):
        with patch('browser_workstation.ipc._identity_exited') as probe:
            result = self.server.owner_liveness('absent')
        self.assertEqual(result['state'], 'unknown')
        probe.assert_not_called()

    def test_verified_live_and_exited(self):
        for exited, state in ((False, 'live'), (True, 'exited')):
            with self.subTest(state=state), patch('browser_workstation.ipc._identity_exited', return_value=exited):
                result = self.server.owner_liveness('actor')
                self.assertEqual(result['state'], state)
                self.assertEqual(result['provenance'], 'verified_process_identity')
                self.assertEqual(set(result), {'state', 'provenance', 'observed_at'})
                self.assertNotIn('creation-proof', str(result))

    def test_access_failure_never_establishes_exit(self):
        with patch('browser_workstation.ipc._identity_exited', side_effect=IPCError('recovery_unproven', 'private diagnostic')):
            result = self.server.owner_liveness('actor')
        self.assertEqual(result['state'], 'unknown')
        self.assertNotIn('private diagnostic', str(result))

    def test_identity_change_during_probe_remains_unknown(self):
        def probe(_):
            self.server._sessions['actor'] = (54321, 'different-proof')
            return True
        with patch('browser_workstation.ipc._identity_exited', side_effect=probe):
            result = self.server.owner_liveness('actor')
        self.assertEqual(result['state'], 'unknown')
        self.assertEqual(result['provenance'], 'process_identity_changed_during_check')

    def test_busy_identity_lock_does_not_wait_behind_recovery(self):
        entered, release, finished = threading.Event(), threading.Event(), threading.Event()
        def hold_identity_lock():
            with self.server._lock:
                entered.set()
                release.wait(3)
        holder = threading.Thread(target=hold_identity_lock)
        holder.start()
        results = []
        try:
            self.assertTrue(entered.wait(1))
            def read_diagnostic():
                results.append(self.server.owner_liveness('actor'))
                finished.set()
            reader = threading.Thread(target=read_diagnostic)
            reader.start()
            self.assertTrue(finished.wait(1), 'Informational owner diagnostics blocked on recovery lock')
            reader.join(1)
            self.assertEqual(results[0]['state'], 'unknown')
            self.assertEqual(results[0]['provenance'], 'identity_query_busy')
        finally:
            release.set()
            holder.join(3)
