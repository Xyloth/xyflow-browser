"""Actual local pipe deadline behavior for newly exposed browser inputs."""
import os
import threading
import time
import unittest
import uuid

from browser_workstation.ipc import PipeClient, PipeServer


@unittest.skipUnless(os.name == 'nt', 'Windows named pipes')
class CapabilityTransportTests(unittest.TestCase):
    def test_new_inputs_keep_ambiguous_timeout_and_dispatch_once(self):
        for method in ('press_key', 'drag'):
            with self.subTest(method=method):
                received = []
                entered = threading.Event()
                release = threading.Event()
                def handle(name, params, actor):
                    received.append(name)
                    entered.set()
                    release.wait(2)
                    return {'ok': True}
                pipe = r'\\.\pipe\xyflow-browser-capability-timeout-' + uuid.uuid4().hex
                server = PipeServer(handle, pipe).start()
                client = PipeClient(pipe, timeout=.3)
                try:
                    result = client.call(method, {'request_id': 'transport-fixture'})
                    self.assertTrue(entered.is_set())
                    self.assertFalse(result['ok'])
                    self.assertTrue(result['error']['ambiguous'])
                    self.assertFalse(result['error']['retryable'])
                    self.assertEqual(received, [method])
                finally:
                    release.set()
                    client.close()
                    server.close()

    def test_new_lease_and_closure_methods_round_trip_with_actor_identity(self):
        received = []
        def handle(method, params, actor):
            received.append((method, actor))
            return {'ok': True, 'method': method}
        pipe = r'\\.\pipe\xyflow-browser-capability-routing-' + uuid.uuid4().hex
        server = PipeServer(handle, pipe).start()
        client = PipeClient(pipe)
        try:
            for method in ('renew', 'reconcile_closed'):
                self.assertEqual(client.call(method)['method'], method)
            self.assertEqual([entry[0] for entry in received], ['renew', 'reconcile_closed'])
            self.assertEqual(len({entry[1] for entry in received}), 1)
            self.assertTrue(received[0][1])
        finally:
            client.close()
            server.close()
