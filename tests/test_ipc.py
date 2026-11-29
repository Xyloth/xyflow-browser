import concurrent.futures
import json
import os
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from browser_workstation.ipc import (
    IPCError, MAX_FRAME, PipeClient, PipeServer, _decode, _encode,
    current_user_sid, security_attributes, validate_pipe_name,
)


class FrameTests(unittest.TestCase):
    def test_unicode_roundtrip(self):
        data = _encode({"test":"hello \u2603"})
        self.assertEqual(struct.unpack("<I",data[:4])[0],len(data)-4)
        self.assertEqual(_decode(data[4:]),{"test":"hello \u2603"})

    def test_oversized_frame_rejected_before_send(self):
        with self.assertRaises(IPCError): _encode({"value":"x"*MAX_FRAME})

    def test_nan_rejected_both_directions(self):
        with self.assertRaises(IPCError): _encode({"value":float("nan")})
        with self.assertRaises(IPCError): _decode(b'{"value":NaN}')

    def test_non_object_and_bad_utf8_rejected(self):
        for body in (b'[]',b'null',b'\xff'):
            with self.assertRaises(IPCError): _decode(body)

    def test_duplicate_keys_and_deep_input_rejected(self):
        for body in (b'{"method":"status","method":"click"}',b'{"a":' + b'['*2000 + b'0' + b']'*2000 + b'}'):
            with self.assertRaises(IPCError): _decode(body)

    def test_remote_pipe_and_bad_names_rejected(self):
        for path in (r'\\remote\pipe\xyflow-browser-a',r'\\.\pipe\arbitrary','http://localhost:1',''):
            with self.assertRaises(IPCError): validate_pipe_name(path)


@unittest.skipUnless(os.name == "nt", "Windows named pipe integration")
class PipeTests(unittest.TestCase):
    def setUp(self):
        self.name = r'\\.\pipe\xyflow-browser-test-' + uuid.uuid4().hex
        self.calls = []
        self.clients = []
        self.server = None

    def tearDown(self):
        for client in self.clients: client.close()
        if self.server: self.server.close()

    def start(self,handler=None,**kwargs):
        def echo(method,params,client):
            self.calls.append((method,params,client))
            return {"ok":True,"method":method,"client":client,"params":params}
        self.server=PipeServer(handler or echo,self.name,timeout=2,**kwargs).start()
        return self.server

    def client(self,**kwargs):
        client=PipeClient(self.name,timeout=2,**kwargs)
        self.clients.append(client)
        return client

    def test_real_roundtrip_and_identity(self):
        self.start()
        client=self.client(client_id="worker1")
        result=client.call("status",{})
        self.assertTrue(result["ok"])
        self.assertEqual(result["client"],"worker1")
        self.assertEqual(len(self.calls),1)

    def test_client_reconnect_keeps_bound_identity(self):
        self.start()
        client=self.client(client_id="worker1")
        first=client.call("status")["client"]
        client.close()
        second=client.call("status")["client"]
        self.assertEqual(first,second)

    def test_concurrent_clients_are_distinct(self):
        self.start()
        clients=[self.client() for _ in range(8)]
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            results=list(pool.map(lambda c:c.call("status"),clients))
        self.assertTrue(all(r["ok"] for r in results),results)
        self.assertEqual(len({r["client"] for r in results}),8)

    def test_second_broker_cannot_take_pipe(self):
        self.start()
        other=PipeServer(lambda *a:{"ok":True},self.name)
        with self.assertRaises(IPCError): other.start()
        other.close()

    def test_absent_broker_is_clear_and_starts_nothing(self):
        result=self.client().call("status")
        self.assertEqual(result["error"]["code"],"broker_unavailable")
        self.assertFalse(result["error"]["ambiguous"])

    def test_unknown_mutation_timeout_is_not_replayed(self):
        completed=threading.Event()
        def slow(method,params,client):
            self.calls.append(method)
            time.sleep(.25)
            completed.set()
            return {"ok":True}
        self.start(slow)
        client=PipeClient(self.name,timeout=.1)
        self.clients.append(client)
        result=client.call("click",{"request_id":"once"})
        self.assertEqual(result["error"]["code"],"timeout")
        self.assertTrue(result["error"]["ambiguous"])
        self.assertFalse(result["error"]["retryable"])
        self.assertTrue(completed.wait(1))
        self.assertEqual(self.calls,["click"])

    def test_unsupported_method_never_reaches_handler(self):
        self.start()
        result=self.client().call("execute_shell",{"command":"anything"})
        self.assertEqual(result["error"]["code"],"invalid_request")
        self.assertFalse(self.calls)

    def test_oversized_request_never_reaches_handler(self):
        self.start()
        result=self.client().call("fill",{"value":"x"*MAX_FRAME})
        self.assertEqual(result["error"]["code"],"frame_too_large")
        self.assertFalse(result["error"]["ambiguous"])
        self.assertFalse(self.calls)

    def test_handler_exception_does_not_leak_secrets(self):
        def fail(*args): raise RuntimeError("super-secret-value")
        self.start(fail)
        result=self.client().call("fill",{})
        self.assertNotIn("super-secret",json.dumps(result))
        self.assertTrue(result["error"]["ambiguous"])

    def test_current_user_only_protected_dacl(self):
        import win32security
        descriptor=security_attributes().SECURITY_DESCRIPTOR
        dacl=descriptor.GetSecurityDescriptorDacl()
        self.assertEqual(dacl.GetAceCount(),1)
        ace=dacl.GetAce(0)
        self.assertEqual(win32security.ConvertSidToStringSid(ace[2]),current_user_sid())
        self.assertTrue(descriptor.GetSecurityDescriptorControl()[0]&win32security.SE_DACL_PROTECTED)

    def test_actual_pipe_security_descriptor_is_private(self):
        import win32security
        self.start()
        client=self.client()
        self.assertTrue(client.call('status')['ok'])
        descriptor=win32security.GetSecurityInfo(client._handle,win32security.SE_KERNEL_OBJECT,win32security.DACL_SECURITY_INFORMATION)
        dacl=descriptor.GetSecurityDescriptorDacl()
        self.assertEqual(dacl.GetAceCount(),1)
        self.assertEqual(win32security.ConvertSidToStringSid(dacl.GetAce(0)[2]),current_user_sid())

    def test_client_identity_cannot_change_per_request(self):
        from browser_workstation.ipc import _write_frame, _read_frame
        self.start()
        client=self.client(client_id='honest')
        self.assertTrue(client.call('status')['ok'])
        _write_frame(client._handle,{'v':1,'id':'bad','method':'status','params':{},'client_id':'another'},time.monotonic()+1)
        response=_read_frame(client._handle,time.monotonic()+1)
        self.assertEqual(response['error']['code'],'invalid_request')
        self.assertEqual(len(self.calls),1)

    def test_different_process_cannot_reuse_session_id(self):
        self.start()
        client=self.client(client_id='bound_session')
        self.assertTrue(client.call('status')['ok'])
        code="from browser_workstation.ipc import PipeClient; import json,sys; print(json.dumps(PipeClient(sys.argv[1],client_id='bound_session',timeout=2).call('status')))"
        result=subprocess.run([sys.executable,'-c',code,self.name],capture_output=True,text=True,timeout=5)
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertEqual(json.loads(result.stdout)['error']['code'],'session_conflict')
        self.assertEqual(len(self.calls),1)

    def test_raw_oversize_header_rejected_without_body_allocation(self):
        from browser_workstation.ipc import _overlapped, _read_frame
        self.start()
        client=self.client()
        self.assertTrue(client.call('status')['ok'])
        _overlapped(client._handle,writing=struct.pack('<I',MAX_FRAME+1),deadline=time.monotonic()+1)
        response=_read_frame(client._handle,time.monotonic()+1)
        self.assertEqual(response['error']['code'],'frame_too_large')
        self.assertEqual(len(self.calls),1)

    def test_large_mutation_result_preserves_uncertainty(self):
        def large(method,params,client): return {'ok':True,'data':'x'*MAX_FRAME}
        self.start(large)
        result=self.client().call('click',{'request_id':'one'})
        self.assertEqual(result['error']['code'],'response_too_large')
        self.assertTrue(result['error']['ambiguous'])

    def test_close_unblocks_idle_connections(self):
        self.start()
        client=self.client()
        self.assertTrue(client.call("status")["ok"])
        begin=time.monotonic()
        self.server.close()
        self.assertLess(time.monotonic()-begin,2)
        self.assertFalse(self.server._thread.is_alive())

    def child_call(self, client_id='stable', recover=False):
        code=("from browser_workstation.ipc import PipeClient; import json,sys; "
              "print(json.dumps(PipeClient(sys.argv[1],client_id=sys.argv[2],timeout=2,"
              "recover_client=sys.argv[3]=='yes').call('status')))")
        result=subprocess.run([sys.executable,'-c',code,self.name,client_id,'yes' if recover else 'no'],
                              capture_output=True,text=True,timeout=5)
        self.assertEqual(result.returncode,0,result.stderr)
        return json.loads(result.stdout)

    def test_explicit_recovery_reuses_dead_actor_and_fences_once(self):
        fenced=[]
        self.start(recovery_handler=lambda actor:fenced.append(actor) or {'ok':True})
        self.assertTrue(self.child_call()['ok'])
        rejected=self.client(client_id='stable').call('status')
        self.assertEqual(rejected['error']['code'],'session_conflict')
        resumed=self.client(client_id='stable',recover_client=True)
        self.assertEqual(resumed.call('status')['client_id'],'stable')
        resumed.close()
        self.assertTrue(resumed.call('status')['ok'])
        self.assertEqual(fenced,['stable'])

    def test_recovery_cannot_take_living_actor(self):
        fenced=[]
        self.start(recovery_handler=lambda actor:fenced.append(actor) or {'ok':True})
        self.assertTrue(self.client(client_id='stable').call('status')['ok'])
        result=self.child_call(recover=True)
        self.assertEqual(result['error']['code'],'adapter_still_running')
        self.assertEqual(fenced,[])

    def test_recovery_without_prior_identity_fails_closed(self):
        self.start(recovery_handler=lambda actor:{'ok':True})
        result=self.client(client_id='missing',recover_client=True).call('status')
        self.assertEqual(result['error']['code'],'recovery_unknown')
        self.assertFalse(self.calls)

    def test_recovery_requires_fence_hook(self):
        self.start()
        self.assertTrue(self.child_call()['ok'])
        result=self.client(client_id='stable',recover_client=True).call('status')
        self.assertEqual(result['error']['code'],'recovery_unavailable')

    def test_recovery_fence_failure_does_not_rebind(self):
        self.start(recovery_handler=lambda actor:{'ok':False})
        self.assertTrue(self.child_call()['ok'])
        before=self.server._sessions['stable']
        result=self.client(client_id='stable',recover_client=True).call('status')
        self.assertEqual(result['error']['code'],'recovery_failed')
        self.assertEqual(self.server._sessions['stable'],before)

    def test_unprovable_process_exit_does_not_rebind(self):
        self.start(recovery_handler=lambda actor:{'ok':True})
        self.assertTrue(self.child_call()['ok'])
        before=self.server._sessions['stable']
        with patch('browser_workstation.ipc._identity_exited',side_effect=IPCError('recovery_unproven','Exit unproven')):
            result=self.client(client_id='stable',recover_client=True).call('status')
        self.assertEqual(result['error']['code'],'recovery_unproven')
        self.assertEqual(self.server._sessions['stable'],before)

    def test_broker_restart_preserves_dead_actor_proof(self):
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)/'identities.sqlite'
            fenced=[]
            self.start(identity_path=path,recovery_handler=lambda actor:fenced.append(actor) or {'ok':True})
            self.assertTrue(self.child_call()['ok'])
            before=self.server._sessions['stable']
            self.server.close()
            self.start(identity_path=path,recovery_handler=lambda actor:fenced.append(actor) or {'ok':True})
            self.assertEqual(self.server._sessions['stable'],before)
            result=self.client(client_id='stable',recover_client=True).call('status')
            self.assertTrue(result['ok'],result)
            self.assertTrue(result['actor_identity_persistent'])
            self.assertEqual(fenced,['stable'])
            self.clients[-1].close()
            self.server.close()

    def test_broker_restart_still_refuses_takeover_of_live_actor(self):
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)/'identities.sqlite'
            self.start(identity_path=path,recovery_handler=lambda actor:{'ok':True})
            client=self.client(client_id='stable')
            self.assertTrue(client.call('status')['ok'])
            client.close()
            self.server.close()
            self.start(identity_path=path,recovery_handler=lambda actor:{'ok':True})
            result=self.child_call(recover=True)
            self.assertEqual(result['error']['code'],'adapter_still_running')
            self.server.close()

    def test_identity_write_failure_dispatches_nothing(self):
        with tempfile.TemporaryDirectory() as temp:
            self.start(identity_path=Path(temp)/'identities.sqlite')
            self.server._identity_db.execute('PRAGMA query_only=ON')
            result=self.client(client_id='must_not_bind').call('status')
            self.assertEqual(result['error']['code'],'identity_registry_unavailable')
            self.assertNotIn('must_not_bind',self.server._sessions)
            self.assertEqual(self.calls,[])
            self.server.close()

    def test_recovery_write_failure_preserves_prior_binding_and_receipts(self):
        with tempfile.TemporaryDirectory() as temp:
            fenced=[]
            self.start(identity_path=Path(temp)/'identities.sqlite',
                       recovery_handler=lambda actor:fenced.append(actor) or {'ok':True})
            self.assertTrue(self.child_call()['ok'])
            original=self.server._sessions['stable']
            self.server._identity_db.execute('PRAGMA query_only=ON')
            result=self.client(client_id='stable',recover_client=True).call('status')
            self.assertEqual(result['error']['code'],'identity_registry_unavailable')
            self.assertEqual(self.server._sessions['stable'],original)
            self.assertEqual(len(self.calls),1)
            self.assertEqual(fenced,['stable'])
            self.server.close()

    def test_close_during_handler_eventually_closes_identity_store(self):
        with tempfile.TemporaryDirectory() as temp:
            entered=threading.Event();release=threading.Event()
            def waiting(*args):
                entered.set()
                release.wait(5)
                return {'ok':True}
            self.start(waiting,identity_path=Path(temp)/'identities.sqlite')
            client=self.client()
            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                pending=pool.submit(client.call,'status')
                self.assertTrue(entered.wait(2))
                self.server.close()
                self.assertIsNotNone(self.server._identity_db)
                release.set()
                pending.result(timeout=3)
            deadline=time.monotonic()+2
            while self.server._identity_db is not None and time.monotonic()<deadline:
                time.sleep(.02)
            self.assertIsNone(self.server._identity_db)

    def test_actual_broker_process_crash_keeps_committed_identity(self):
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)/'identities.sqlite'
            code=("from browser_workstation.ipc import PipeServer; import sys,time; "
                  "s=PipeServer(lambda *a:{'ok':True},sys.argv[1],identity_path=sys.argv[2]).start(); "
                  "print('READY',flush=True); time.sleep(60)")
            broker=subprocess.Popen([sys.executable,'-u','-c',code,self.name,str(path)],
                                    stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
            try:
                with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                    ready=pool.submit(broker.stdout.readline).result(timeout=5)
                self.assertEqual(ready.strip(),'READY')
                self.assertTrue(self.child_call()['ok'])
            finally:
                # Only this test-created broker is terminated to simulate a crash.
                broker.terminate()
                broker.communicate(timeout=5)
            deadline=time.monotonic()+2
            while True:
                try:
                    self.start(identity_path=path,recovery_handler=lambda actor:{'ok':True})
                    break
                except IPCError as exc:
                    # The test-owned process is conclusively terminated above;
                    # Windows may finish releasing its overlapped pipe afterward.
                    if exc.code!='broker_exists' or time.monotonic()>=deadline:
                        raise
                    time.sleep(.025)
            result=self.client(client_id='stable',recover_client=True).call('status')
            self.assertTrue(result['ok'],result)
            self.clients[-1].close()
            self.server.close()

    def test_actual_early_connect_then_close_does_not_kill_listener(self):
        import win32con
        import win32file
        import win32pipe
        original=win32pipe.ConnectNamedPipe
        arrived=threading.Event();release=threading.Event()
        calls=[]
        def delayed_first(handle,ov):
            calls.append(1)
            if len(calls)==1:
                arrived.set()
                release.wait(3)
            return original(handle,ov)
        with patch('browser_workstation.ipc.win32pipe.ConnectNamedPipe',side_effect=delayed_first):
            self.start()
            self.assertTrue(arrived.wait(2))
            # Real Windows client opens and closes before ConnectNamedPipe.
            raw=win32file.CreateFile(self.name,win32con.GENERIC_READ|win32con.GENERIC_WRITE,
                                     0,None,win32con.OPEN_EXISTING,0,None)
            raw.Close()
            release.set()
            result=self.client().call('status')
            self.assertTrue(result['ok'],result)
            self.assertTrue(self.server.is_alive)
            self.assertIsNone(self.server.last_error)
            self.assertFalse(self.server.stopped_event.is_set())

    def test_fatal_accept_failure_is_observable_and_does_not_retry(self):
        import pywintypes
        with patch('browser_workstation.ipc.win32pipe.ConnectNamedPipe',
                   side_effect=pywintypes.error(5,'ConnectNamedPipe','Injected fatal failure')) as accept:
            self.start()
            self.assertTrue(self.server.stopped_event.wait(2))
            self.assertFalse(self.server.is_alive)
            self.assertEqual(self.server.last_error['code'],'accept_failed')
            self.assertEqual(accept.call_count,1)

    def test_repeated_early_aborts_have_finite_recovery_limit(self):
        import pywintypes
        with patch('browser_workstation.ipc.win32pipe.ConnectNamedPipe',
                   side_effect=pywintypes.error(232,'ConnectNamedPipe','Injected disconnect')) as accept:
            self.start()
            self.assertTrue(self.server.stopped_event.wait(2))
            self.assertFalse(self.server.is_alive)
            self.assertEqual(self.server.last_error['code'],'accept_aborts_exhausted')
            self.assertEqual(accept.call_count,17)


if __name__ == '__main__': unittest.main()
