"""Isolated adversarial Windows IPC/lifecycle audit; no live browser or enrollment."""
import concurrent.futures
import asyncio
from contextlib import AsyncExitStack
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import uuid
from unittest.mock import patch

from browser_workstation.ipc import PipeClient, PipeServer, IPCError

ROOT=Path(__file__).resolve().parents[1]


class SyntheticBrowser:
    """Only the Windows transport and coordinator are real in these tests."""
    def __init__(self, delay=0):
        self.epoch='synthetic-browser'
        self.count=0
        self.delay=delay
    def observe(self,page_id):
        return {'page_id':1,'url':'http://127.0.0.1/synthetic','title':'Synthetic',
                'document_id':'document','target_id':hashlib.sha256(b'target').hexdigest(),
                'snapshot':f'Count {self.count}',
                'elements':[{'uid':'submit','role':'button','name':'Submit'}]}
    def list_pages(self):
        return [{'id':1,'url':'http://127.0.0.1/synthetic','title':'Synthetic'}]
    def execute(self,operation,page_id,args):
        self.count+=1
        time.sleep(self.delay)
        return {'completed':True}
    def close(self):
        pass


@unittest.skipUnless(os.name == 'nt', 'Windows IPC audit')
class IPCAdversarialTests(unittest.TestCase):
    def setUp(self):
        self.pipe=r'\\.\pipe\xyflow-browser-audit-'+uuid.uuid4().hex
        self.clients=[]
        self.server=None

    def tearDown(self):
        for client in self.clients:
            client.close()
        if self.server:
            self.server.close()

    def client(self, **kwargs):
        client=PipeClient(self.pipe,**kwargs)
        self.clients.append(client)
        return client

    def test_capacity_does_not_stop_broker_with_active_operations(self):
        entered=threading.Event();release=threading.Event()
        def handle(method,params,client):
            entered.set()
            release.wait(3)
            return {'ok':True}
        self.server=PipeServer(handle,self.pipe,max_clients=1,timeout=.2).start()
        first=self.client(timeout=2)
        try:
            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                future=pool.submit(first.call,'click',{'request_id':'owned-test-operation'})
                self.assertTrue(entered.wait(1))
                time.sleep(.4)
                self.assertTrue(self.server.is_alive,self.server.last_error)
                release.set()
                self.assertTrue(future.result(timeout=2)['ok'])
        finally:
            release.set()

    def test_idle_adapter_next_read_recovers_without_manual_retry(self):
        calls=[]
        self.server=PipeServer(lambda method,params,actor:calls.append(method) or {'ok':True},
                               self.pipe,timeout=.15).start()
        client=self.client(timeout=1)
        self.assertTrue(client.call('status')['ok'])
        time.sleep(.8)
        result=client.call('status')
        self.assertTrue(result['ok'],result)
        self.assertEqual(calls,['status','status'])

    def test_capacity_rejects_excess_client_without_dispatch_or_global_stop(self):
        calls=[]
        self.server=PipeServer(lambda method,params,actor:calls.append(actor) or {'ok':True},
                              self.pipe,max_clients=1,timeout=2).start()
        first=self.client(client_id='first',timeout=1)
        self.assertTrue(first.call('status')['ok'])
        result=self.client(client_id='excess',timeout=1).call('click',{'request_id':'never-dispatched'})
        self.assertEqual(result['error']['code'],'broker_busy')
        self.assertTrue(result['error']['retryable'])
        self.assertFalse(result['error']['ambiguous'])
        self.assertEqual(calls,['first'])
        self.assertTrue(self.server.is_alive)
        first.close()
        deadline=time.monotonic()+1
        while self.server._workers and time.monotonic()<deadline:
            time.sleep(.01)
        self.assertTrue(self.client(client_id='after_capacity',timeout=1).call('status')['ok'])

    def test_queued_idle_close_frame_is_discarded_before_new_mutation(self):
        import win32pipe
        calls=[]
        self.server=PipeServer(lambda method,params,actor:calls.append(method) or {'ok':True},
                              self.pipe,timeout=.15).start()
        client=self.client(timeout=1)
        self.assertTrue(client.call('status')['ok'])
        deadline=time.monotonic()+.5
        while time.monotonic()<deadline:
            if win32pipe.PeekNamedPipe(client._handle,0)[1]:
                break
            time.sleep(.01)
        else:
            self.fail('Expected real idle timeout frame')
        result=client.call('click',{'request_id':'after-idle'})
        self.assertTrue(result['ok'],result)
        self.assertEqual(calls,['status','click'])

    def test_call_deadline_is_one_budget_across_handshake_and_operation(self):
        def slow_handler(*args):
            time.sleep(.14)
            return {'ok':True}
        self.server=PipeServer(slow_handler,self.pipe,timeout=2).start()
        original=self.server._bind_identity
        def slow_bind(*args):
            time.sleep(.14)
            return original(*args)
        with patch.object(self.server,'_bind_identity',side_effect=slow_bind):
            started=time.monotonic()
            result=self.client(timeout=.2).call('status')
            elapsed=time.monotonic()-started
        self.assertFalse(result['ok'],result)
        self.assertEqual(result['error']['code'],'timeout')
        self.assertLess(elapsed,.26)

    def test_same_client_queue_wait_is_bounded_without_dispatch(self):
        self.server=PipeServer(lambda *args:{'ok':True},self.pipe).start()
        client=self.client(timeout=.15)
        held=threading.Event();release=threading.Event()
        def hold():
            with client._lock:
                held.set()
                release.wait(2)
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            future=pool.submit(hold)
            self.assertTrue(held.wait(1))
            result=client.call('click',{'request_id':'never-sent'})
            release.set()
            future.result(timeout=1)
        self.assertEqual(result['error']['code'],'client_busy')
        self.assertFalse(result['error']['ambiguous'])

    def test_partial_frame_does_not_block_other_clients(self):
        import struct
        from browser_workstation.ipc import _overlapped
        calls=[]
        self.server=PipeServer(lambda method,params,actor:calls.append(actor) or {'ok':True},
                              self.pipe,timeout=.15).start()
        partial=self.client(client_id='partial',timeout=1)
        partial.connect()
        _overlapped(partial._handle,writing=struct.pack('<I',100)+b'{',deadline=time.monotonic()+1)
        good=self.client(client_id='good',timeout=1)
        self.assertTrue(good.call('status')['ok'])
        time.sleep(.25)
        self.assertTrue(self.server.is_alive)
        self.assertEqual(calls,['good'])

    def test_protocol_response_mismatch_does_not_repeat_mutation(self):
        import browser_workstation.ipc as ipc
        original=ipc._write_frame
        calls=[]
        self.server=PipeServer(lambda method,params,actor:calls.append(method) or {'ok':True},self.pipe).start()
        def corrupt_response(handle,frame,*args):
            if 'result' in frame:
                frame={**frame,'id':'wrong-id'}
            return original(handle,frame,*args)
        with patch.object(ipc,'_write_frame',side_effect=corrupt_response):
            result=self.client(timeout=1).call('click',{'request_id':'once'})
        self.assertEqual(result['error']['code'],'protocol_error')
        self.assertTrue(result['error']['ambiguous'])
        self.assertFalse(result['error']['retryable'])
        self.assertEqual(calls,['click'])

    def test_actual_pipe_mode_rejects_remote_clients_and_keeps_private_dacl(self):
        import win32pipe,win32security
        original=win32pipe.CreateNamedPipe
        flags=[]
        def inspect(*args):
            flags.append(args[2])
            return original(*args)
        with patch('browser_workstation.ipc.win32pipe.CreateNamedPipe',side_effect=inspect):
            self.server=PipeServer(lambda *args:{'ok':True},self.pipe).start()
            client=self.client(timeout=1)
            self.assertTrue(client.call('status')['ok'])
            descriptor=win32security.GetSecurityInfo(client._handle,win32security.SE_KERNEL_OBJECT,
                win32security.DACL_SECURITY_INFORMATION)
            self.assertEqual(descriptor.GetSecurityDescriptorDacl().GetAceCount(),1)
            from browser_workstation.ipc import current_user_sid
            self.assertEqual(win32security.ConvertSidToStringSid(descriptor.GetSecurityDescriptorDacl().GetAce(0)[2]),current_user_sid())
        self.assertTrue(flags)
        self.assertTrue(all(value & 8 for value in flags))

    def test_invalid_rpc_method_type_is_structured_error(self):
        client=self.client(timeout=.1)
        for method in (None,[],{},1):
            self.assertEqual(client.call(method)['error']['code'],'invalid_request')

    def test_deadline_expired_before_io_cannot_dispatch_bytes(self):
        import browser_workstation.ipc as ipc
        with patch.object(ipc.win32file,'WriteFile') as write:
            with self.assertRaises(IPCError):
                ipc._overlapped(None,writing=b'data',deadline=time.monotonic()-1)
        write.assert_not_called()

    def test_simultaneous_identical_requests_execute_synthetic_action_once(self):
        from browser_workstation.core import Controller
        with tempfile.TemporaryDirectory(dir=ROOT/'state') as folder:
            backend=SyntheticBrowser()
            core=Controller(backend,folder)
            self.server=PipeServer(core.dispatch,self.pipe).start()
            try:
                clients=[self.client(client_id='same_actor',timeout=2) for _ in range(8)]
                lease=clients[0].call('acquire',{'page_id':1})
                self.assertTrue(lease.get('ok'),lease)
                observed=clients[0].call('observe',{'page_id':1})
                args={'page_id':1,'lease_token':lease['lease_token'],'expected_epoch':observed['epoch'],
                      'observation_token':observed['observation_token'],'request_id':'concurrent-once',
                      'target':{'role':'button','name':'Submit','exact':True}}
                with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
                    results=list(pool.map(lambda c:c.call('click',args),clients))
                self.assertTrue(all(r.get('ok') for r in results),results)
                self.assertEqual(sum(bool(r.get('replayed')) for r in results),7)
                self.assertEqual(backend.count,1)
            finally:
                for client in self.clients:client.close()
                self.server.close()
                core.close()

    def test_lost_response_receipt_prevents_duplicate_through_real_pipe(self):
        from browser_workstation.core import Controller
        with tempfile.TemporaryDirectory(dir=ROOT/'state') as folder:
            backend=SyntheticBrowser(delay=.25)
            core=Controller(backend,folder)
            self.server=PipeServer(core.dispatch,self.pipe).start()
            try:
                client=self.client(client_id='lost_response_actor',timeout=.1)
                lease=client.call('acquire',{'page_id':1})
                self.assertTrue(lease.get('ok'),lease)
                observed=client.call('observe',{'page_id':1})
                args={'page_id':1,'lease_token':lease['lease_token'],'expected_epoch':observed['epoch'],
                      'observation_token':observed['observation_token'],'request_id':'response-lost-once',
                      'target':{'role':'button','name':'Submit','exact':True}}
                lost=client.call('click',args)
                self.assertTrue(lost['error']['ambiguous'])
                recovery=self.client(client_id='lost_response_actor',timeout=1)
                receipt=recovery.call('receipt',{'request_id':'response-lost-once'})
                self.assertEqual(receipt['receipt']['dispatch_attempts'],1)
                replay=recovery.call('click',args)
                self.assertTrue(replay['replayed'])
                self.assertFalse(replay['dispatched'])
                self.assertEqual(backend.count,1)
            finally:
                for client in self.clients:client.close()
                self.server.close()
                core.close()


@unittest.skipUnless(os.name == 'nt', 'Windows real MCP adapter audit')
class ParallelMCPAudit(unittest.IsolatedAsyncioTestCase):
    async def test_six_actual_stdio_adapters_are_distinct_and_open_no_tcp_listener(self):
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client
        pipe=r'\\.\pipe\xyflow-browser-mcp-audit-'+uuid.uuid4().hex
        server=PipeServer(lambda *args:{'ok':True},pipe).start()
        try:
            async with AsyncExitStack() as stack:
                sessions=[]
                for _ in range(6):
                    params=StdioServerParameters(command=sys.executable,
                        args=[str(ROOT/'run_mcp.py'),'--pipe',pipe],cwd=str(ROOT))
                    read,write=await stack.enter_async_context(stdio_client(params))
                    session=await stack.enter_async_context(ClientSession(read,write))
                    await session.initialize()
                    sessions.append(session)
                results=await asyncio.gather(*(s.call_tool('browser_status',{}) for s in sessions))
                payloads=[r.structuredContent or json.loads(''.join(c.text for c in r.content if c.type=='text')) for r in results]
                self.assertTrue(all(p['ok'] for p in payloads))
                self.assertEqual(len({p['client_id'] for p in payloads}),6)
                with server._lock:
                    actual_pids={server._sessions[p['client_id']][0] for p in payloads}
                self.assertEqual(len(actual_pids),6)
                netstat=await asyncio.to_thread(subprocess.run,['netstat','-ano','-p','TCP'],
                    capture_output=True,text=True,timeout=8,creationflags=subprocess.CREATE_NO_WINDOW)
                self.assertEqual(netstat.returncode,0)
                listeners=[]
                for line in netstat.stdout.splitlines():
                    fields=line.split()
                    if len(fields)>=5 and fields[-1].isdigit() and int(fields[-1]) in actual_pids and fields[-2]=='LISTENING':
                        listeners.append(int(fields[-1]))
                self.assertEqual(listeners,[])
        finally:
            server.close()


if __name__=='__main__':
    unittest.main()
