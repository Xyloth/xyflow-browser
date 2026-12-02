import asyncio
import json
import os
import sys
import tempfile
import unittest
import uuid
from pathlib import Path

from browser_workstation.mcp_server import create_server


class FakeClient:
    def __init__(self): self.calls=[]
    def call(self,method,params):
        self.calls.append((method,params))
        return {"ok":True,"method":method}


class MCPContractTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.client=FakeClient()
        self.server=create_server(self.client)

    async def test_tool_inventory_is_explicit(self):
        tools=await self.server.list_tools()
        names={t.name for t in tools}
        self.assertEqual(names,{"browser_status","browser_list_pages","browser_observe","browser_receipt","browser_acquire","browser_release",
            "browser_open_page","browser_navigate","browser_click","browser_fill","browser_upload","browser_screenshot",
            "browser_reconcile","browser_pause","browser_resume","browser_reconnect","browser_press_key","browser_drag",
            "browser_renew","browser_reconcile_closed","browser_recovery_status","browser_recovery_plan",
            "browser_report_feedback","browser_feedback_list","browser_feedback_update",
            "browser_pool_status","browser_workspace","browser_repair_connection","browser_cancel_connection"})
        self.assertFalse(any(s in name for name in names for s in ('shell','eval','password','credential','native')))

    async def test_read_only_status_metadata(self):
        tools={t.name:t for t in await self.server.list_tools()}
        self.assertTrue(tools['browser_status'].annotations.readOnlyHint)
        self.assertFalse(tools['browser_click'].annotations.readOnlyHint)

    async def test_status_forwarding(self):
        await self.server.call_tool('browser_status',{})
        self.assertEqual(self.client.calls,[('status',{})])

    async def test_bounded_observation_literal_filters_forwarded(self):
        params={'page_id':1,'role':'button','name_contains':'Submit'}
        await self.server.call_tool('browser_observe',params)
        self.assertEqual(self.client.calls,[('observe',params)])

    async def test_click_contract_has_identity_and_fencing(self):
        params={"page_id":1,"target":{"role":"button","name":"Submit","exact":True},
            "lease_token":"lease","expected_epoch":"epoch","observation_token":"observation","request_id":"request"}
        await self.server.call_tool('browser_click',params)
        self.assertEqual(self.client.calls,[('click',params)])

    async def test_invalid_target_cannot_smuggle_script(self):
        params={"page_id":1,"target":{"role":"button","name":"Submit","script":"bad"},
            "lease_token":"lease","expected_epoch":"epoch","observation_token":"observation","request_id":"request"}
        with self.assertRaises(Exception): await self.server.call_tool('browser_click',params)
        self.assertFalse(self.client.calls)

    async def test_missing_mutation_identity_rejected(self):
        with self.assertRaises(Exception): await self.server.call_tool('browser_click',{"page_id":1,"target":{"role":"button","name":"Submit"}})
        self.assertFalse(self.client.calls)

    async def test_postcondition_forwarding(self):
        params={"page_id":1,"target":{"role":"button","name":"Submit","exact":True},
            "lease_token":"lease","expected_epoch":"epoch","observation_token":"observation","request_id":"request",
            "expect":{"text":"Submission received"}}
        await self.server.call_tool('browser_click',params)
        self.assertEqual(self.client.calls,[('click',params)])

    async def test_reconcile_requires_fresh_identity(self):
        params={"request_id":"r","observed_outcome":"succeeded","page_id":1,"expected_epoch":"epoch","observation_token":"obs"}
        await self.server.call_tool('browser_reconcile',params)
        self.assertEqual(self.client.calls,[('reconcile',params)])

    async def test_receipt_is_read_only(self):
        tools={t.name:t for t in await self.server.list_tools()}
        self.assertTrue(tools['browser_receipt'].annotations.readOnlyHint)
        await self.server.call_tool('browser_receipt',{'request_id':'r'})
        self.assertEqual(self.client.calls,[('receipt',{'request_id':'r'})])

    async def test_invalid_lease_ttl_rejected(self):
        with self.assertRaises(Exception): await self.server.call_tool('browser_acquire',{"page_id":1,"ttl":121})
        self.assertFalse(self.client.calls)

    async def test_invalid_reconciliation_outcome_rejected(self):
        with self.assertRaises(Exception): await self.server.call_tool('browser_reconcile',{"request_id":"r","observed_outcome":"assume_success", "page_id":1,"expected_epoch":"epoch","observation_token":"obs"})
        self.assertFalse(self.client.calls)


@unittest.skipUnless(os.name=='nt','Windows MCP/pipe integration')
class StdioIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_absolute_wrapper_from_foreign_working_directory(self):
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client
        from browser_workstation.ipc import PipeServer
        name=r'\\.\pipe\xyflow-browser-mcp-'+uuid.uuid4().hex
        server=PipeServer(lambda *args:{'ok':True,'foreign_cwd_test':True},name).start()
        try:
            with tempfile.TemporaryDirectory() as foreign:
                wrapper=Path(__file__).resolve().parents[1]/'run_mcp.py'
                params=StdioServerParameters(command=sys.executable,
                    args=[str(wrapper),'--pipe',name],cwd=foreign)
                async with stdio_client(params) as (read,write):
                    async with ClientSession(read,write) as session:
                        await session.initialize()
                        listed = {t.name:t for t in (await session.list_tools()).tools}
                        self.assertEqual(len(listed),29)
                        self.assertEqual(listed['browser_acquire'].inputSchema['properties']['ttl']['maximum'],120)
                        self.assertEqual(listed['browser_press_key'].inputSchema['properties']['request_id']['pattern'],r'^[A-Za-z0-9_.:-]+$')
                        click_schema = listed['browser_click'].inputSchema
                        target_ref = click_schema['properties']['target']['$ref'].split('/')[-1]
                        target_schema = click_schema['$defs'][target_ref]
                        uid_schema = next(part for part in target_schema['properties']['uid']['anyOf'] if part.get('type') == 'string')
                        self.assertEqual(uid_schema['pattern'],r'^[A-Za-z0-9_.:-]{1,128}$')
                        self.assertEqual(set(target_schema['required']),{'role','name'})
                        result=await session.call_tool('browser_status',{})
                        self.assertFalse(result.isError)
                        payload=result.structuredContent or json.loads(''.join(c.text for c in result.content if c.type=='text'))
                        self.assertTrue(payload['foreign_cwd_test'])
        finally:
            server.close()

    async def test_real_stdio_negotiation_and_pipe_call(self):
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client
        from browser_workstation.ipc import PipeServer
        name=r'\\.\pipe\xyflow-browser-mcp-'+uuid.uuid4().hex
        calls=[]
        def handler(method,params,client):
            calls.append((method,client))
            return {"ok":True,"mode":"test-fixture","method":method}
        server=PipeServer(handler,name).start()
        try:
            params=StdioServerParameters(command=sys.executable,args=['-m','browser_workstation.mcp_server','--pipe',name],cwd=os.path.dirname(os.path.dirname(__file__)))
            async with stdio_client(params) as (read,write):
                async with ClientSession(read,write) as session:
                    await session.initialize()
                    tools=await session.list_tools()
                    self.assertEqual(len(tools.tools),29)
                    result=await session.call_tool('browser_status',{})
                    self.assertFalse(result.isError)
                    text=''.join(c.text for c in result.content if c.type=='text')
                    self.assertIn('test-fixture',text)
            self.assertEqual(len(calls),1)
            self.assertEqual(calls[0][0],'status')
        finally:
            server.close()


if __name__=='__main__': unittest.main()
