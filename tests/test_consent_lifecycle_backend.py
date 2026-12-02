"""Nonstarting attempt evidence; loopback owned transport, no live profile."""
from copy import deepcopy
import json
from pathlib import Path
import shutil
import subprocess
import unittest
from unittest.mock import Mock
from browser_workstation.backend import GoogleBackend
from browser_workstation.errors import BrowserError

HELPER='11111111-1111-4111-8111-111111111111'
ATTEMPT='22222222-2222-4222-8222-222222222222'
def gate(state='failed',outcome='transport_failed',source='node_transport_error',code='ECONNRESET',settled=True):
    result={'state':state,'attempt_count':1,
        'attempt':{'helper_instance':HELPER,'attempt_id':ATTEMPT,'settled':settled,
                   'outcome':outcome,'terminal_source':source,'transport_code':code}}
    if state in {'failed','denied'}:result['failure']={'subtype':'endpoint_unavailable','phase':'connection_attempt',
        'timestamp':'2026-12-02T15:43:38.118Z','event_id':'33333333-3333-4333-8333-333333333333'}
    return result

class ConsentLifecycleBackendTests(unittest.TestCase):
    @staticmethod
    def accepted_state(backend):
        return deepcopy((backend._connection_state, backend._connection_attempt_count,
                         backend._connection_failure, backend._connection_attempt))

    def error(self,backend,value):
        before = self.accepted_state(backend)
        with self.assertRaises(BrowserError) as error:backend._record_connection_gate(value)
        self.assertEqual(error.exception.code,'protocol_error')
        self.assertEqual(self.accepted_state(backend),before)

    def test_matching_attempt_pending_to_terminal_keeps_identity(self):
        backend=GoogleBackend()
        backend._record_connection_gate(gate('pending','pending','none',None,False))
        backend._record_connection_gate(gate())
        self.assertEqual(backend._connection_attempt['attempt_id'],ATTEMPT)
        self.assertTrue(backend._connection_attempt['settled'])
        self.assertEqual(backend._connection_state,'reconnect_required')

    def test_old_gate_has_no_invented_terminal_proof(self):
        backend=GoogleBackend();old=gate();old.pop('attempt')
        backend._record_connection_gate(old)
        self.assertIsNone(backend._connection_attempt)

    def test_helper_or_attempt_identity_cannot_change_within_helper(self):
        for key in ['helper_instance','attempt_id']:
            backend=GoogleBackend();backend._record_connection_gate(gate('pending','pending','none',None,False))
            changed=gate();changed['attempt'][key]='44444444-4444-4444-8444-444444444444'
            self.error(backend,changed)

    def test_rejected_connected_evidence_preserves_pending_attempt(self):
        for key in ['helper_instance','attempt_id']:
            with self.subTest(key=key):
                backend=GoogleBackend()
                backend._record_connection_gate(gate('pending','pending','none',None,False))
                changed=gate('connected','connected','connect_promise_resolved',None,True)
                changed['attempt'][key]='44444444-4444-4444-8444-444444444444'
                self.error(backend,changed)
                self.assertEqual(backend._connection_state,'awaiting_authorization')
                self.assertEqual(backend._connection_attempt['outcome'],'pending')

    def test_rejected_failure_evidence_preserves_protected_denial(self):
        rejected=[]
        wrong_helper=gate()
        wrong_helper['attempt']['helper_instance']='44444444-4444-4444-8444-444444444444'
        rejected.append(wrong_helper)
        wrong_outcome=gate();wrong_outcome['attempt']['outcome']='connected'
        rejected.append(wrong_outcome)
        wrong_failure=gate();wrong_failure['failure']['phase']='invalid'
        rejected.append(wrong_failure)
        wrong_state=gate();wrong_state['state']='invalid'
        rejected.append(wrong_state)
        wrong_count=gate();wrong_count['attempt_count']=0
        rejected.append(wrong_count)
        for index,value in enumerate(rejected):
            with self.subTest(index=index):
                backend=GoogleBackend()
                denial=gate('denied','protected_stop','protected_error',None,True)
                denial['failure']['subtype']='explicit_denial'
                backend._record_connection_gate(denial)
                self.error(backend,value)
                self.assertEqual(backend._connection_state,'access_denied')
                self.assertEqual(backend._connection_failure['subtype'],'explicit_denial')

    def test_protected_stop_cannot_claim_network_recovery(self):
        backend=GoogleBackend();value=gate();value['failure']['subtype']='explicit_denial'
        self.error(backend,value)

    def test_invalid_fields_and_contradictory_pending_are_rejected(self):
        for field,value in [('settled',1),('outcome',{}),('terminal_source',{}),('transport_code',{}),('helper_instance','private'),('transport_code','PRIVATE')]:
            backend=GoogleBackend();item=gate();item['attempt'][field]=value;self.error(backend,item)
        self.error(GoogleBackend(),gate('pending','transport_failed','node_transport_error','ECONNRESET',True))

    def test_status_queries_without_starting_and_exposes_fresh_proof(self):
        backend=GoogleBackend();backend.mode='enrolled';backend._read_enrollment=Mock(return_value=({},None))
        rpc=Mock(closed=False,tainted=False);rpc.process.poll.return_value=None
        rpc.health.return_value={'state':'ready','pending_read_count':0,'outstanding_request_count':0,
            'active_caller_count':0,'unsettled_dispatch_count':0,'pending_approval_possible':False,
            'late_terminal_notice_pending':False}
        rpc.request.return_value=gate();backend._rpc=rpc
        result=backend.connection_status()
        self.assertTrue(result['connection_gate']['fresh'])
        self.assertEqual(result['connection_gate']['attempt']['outcome'],'transport_failed')
        rpc.request.assert_called_once_with('workstation/connection_status',{'start':False},timeout=2,preserve_connection_on_timeout=True)

    def test_status_rejects_malformed_refresh_without_losing_denial(self):
        backend=GoogleBackend();backend.mode='enrolled'
        backend._read_enrollment=Mock(return_value=({},None))
        denial=gate('denied','protected_stop','protected_error',None,True)
        denial['failure']['subtype']='explicit_denial'
        backend._record_connection_gate(denial)
        before=self.accepted_state(backend)
        malformed=gate()
        malformed['attempt']['helper_instance']='44444444-4444-4444-8444-444444444444'
        rpc=Mock(closed=False,tainted=False);rpc.process.poll.return_value=None
        rpc.health.return_value={'state':'ready','outstanding_request_count':0}
        rpc.request.return_value=malformed;backend._rpc=rpc
        result=backend.connection_status()
        self.assertFalse(result['connection_gate']['fresh'])
        self.assertEqual(result['browser_connection'],'access_denied')
        self.assertEqual(result['connection_gate']['failure']['subtype'],'explicit_denial')
        self.assertEqual(result['connection_gate']['attempt']['outcome'],'protected_stop')
        self.assertEqual(self.accepted_state(backend),before)

    @unittest.skipUnless(shutil.which('node'),'Node required')
    def test_node_lifecycle_and_real_owned_socket(self):
        result=subprocess.run([shutil.which('node'),str(Path(__file__).with_name('test_consent_lifecycle_gate.mjs'))],capture_output=True,text=True,timeout=20)
        self.assertEqual(result.returncode,0,result.stderr)
        proof=json.loads(result.stdout)
        self.assertGreaterEqual(proof['checks'],12)
        self.assertEqual(proof['real_owned_socket_checks'],1)
