"""Public recovery controls preserve explicit intent across the MCP boundary."""
import unittest
from browser_workstation.mcp_server import create_server


class Client:
    def __init__(self): self.calls = []
    def call(self, method, params):
        self.calls.append((method, params))
        return {"ok": True, "method": method}


class AvailabilityAdapterTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.client = Client()
        self.server = create_server(self.client)

    async def test_pool_status_is_nonstarting_read(self):
        await self.server.call_tool('browser_pool_status', {})
        self.assertEqual(self.client.calls, [('pool_status', {})])
        tool = next(t for t in await self.server.list_tools() if t.name == 'browser_pool_status')
        self.assertTrue(tool.annotations.readOnlyHint)

    async def test_cancel_requires_exact_pending_connection_identity(self):
        params = {'worker_id': 'lane-0123456789abcdef', 'expected_epoch': 'epoch-1',
                  'expected_helper_instance': '11111111-1111-4111-8111-111111111111',
                  'expected_attempt_id': '22222222-2222-4222-8222-222222222222', 'request_id': 'cancel-1'}
        await self.server.call_tool('browser_cancel_connection', params)
        self.assertEqual(self.client.calls, [('cancel_connection', params)])
        tool = next(t for t in await self.server.list_tools() if t.name == 'browser_cancel_connection')
        self.assertEqual(set(tool.inputSchema['required']), set(params))
        self.assertFalse(tool.annotations.readOnlyHint)
        self.assertTrue(tool.annotations.destructiveHint)
        self.assertEqual(tool.inputSchema['properties']['expected_attempt_id']['maxLength'], 36)

    async def test_cancel_invalid_identity_rejected_before_dispatch(self):
        params = {'worker_id': 'primary', 'expected_epoch': 'epoch', 'request_id': 'cancel-test',
                  'expected_helper_instance': '11111111-1111-4111-8111-111111111111',
                  'expected_attempt_id': '22222222-2222-4222-8222-222222222222'}
        for change in ({'request_id': 'contains spaces'}, {'expected_attempt_id': 'guessed'},
                       {'expected_helper_instance': 'not-a-helper'}, {'worker_id': ''}):
            with self.assertRaises(Exception):
                await self.server.call_tool('browser_cancel_connection', {**params, **change})
        self.assertFalse(self.client.calls)

    async def test_repair_keeps_original_epoch_and_request(self):
        await self.server.call_tool('browser_repair_connection', {'expected_epoch': 'current-epoch', 'request_id': 'repair-1'})
        self.assertEqual(self.client.calls, [('repair_connection', {'expected_epoch': 'current-epoch', 'request_id': 'repair-1'})])

    async def test_workspace_default_does_not_request_new_window(self):
        await self.server.call_tool('browser_workspace', {'request_id': 'workspace-1'})
        self.assertEqual(self.client.calls, [('workspace', {'request_id': 'workspace-1', 'new_window': False, 'replace_unhealthy': False})])

    async def test_invalid_repair_identity_is_rejected_before_dispatch(self):
        for request in ('', 'contains spaces', 'quoted"value', 'a' * 129):
            with self.subTest(request=request):
                try:
                    await self.server.call_tool('browser_repair_connection', {'expected_epoch': 'epoch', 'request_id': request})
                except Exception:
                    pass
        self.assertFalse(self.client.calls)

    async def test_workspace_flags_are_strict_booleans(self):
        for flag in ('new_window', 'replace_unhealthy'):
            try:
                await self.server.call_tool('browser_workspace', {'request_id': 'workspace-2', flag: 'true'})
            except Exception:
                pass
        self.assertFalse(self.client.calls)

    async def test_catalog_contains_explicit_new_controls(self):
        tools = {tool.name: tool for tool in await self.server.list_tools()}
        self.assertEqual(len(tools), 29)
        self.assertFalse(tools['browser_repair_connection'].annotations.readOnlyHint)
        self.assertFalse(tools['browser_workspace'].annotations.readOnlyHint)
        self.assertTrue(tools['browser_workspace'].annotations.destructiveHint)
        schema = tools['browser_repair_connection'].inputSchema
        self.assertEqual(set(schema['required']), {'expected_epoch', 'request_id'})
        self.assertEqual(schema['properties']['request_id']['maxLength'], 128)

    async def test_resume_worker_routes_explicit_identity(self):
        await self.server.call_tool('browser_workspace', {'request_id': 'resume-1', 'resume_worker': 'primary'})
        self.assertEqual(self.client.calls, [('workspace', {'request_id': 'resume-1', 'new_window': False,
                            'replace_unhealthy': False, 'resume_worker': 'primary'})])

    async def test_resume_cannot_allocate_or_replace_in_same_request(self):
        for flag in ('new_window', 'replace_unhealthy'):
            with self.assertRaises(Exception):
                await self.server.call_tool('browser_workspace', {'request_id': 'resume-2',
                                     'resume_worker': 'primary', flag: True})
        self.assertFalse(self.client.calls)

    async def test_new_window_requires_an_explicit_destination(self):
        with self.assertRaises(Exception):
            await self.server.call_tool('browser_workspace', {'request_id': 'new-empty', 'new_window': True})
        with self.assertRaises(Exception):
            await self.server.call_tool('browser_workspace', {'request_id': 'unexpected-url', 'url': 'https://example.test/'})
        self.assertFalse(self.client.calls)
        await self.server.call_tool('browser_workspace', {'request_id': 'new-1', 'new_window': True, 'url': 'https://example.test/'})
        self.assertEqual(self.client.calls, [('workspace', {'request_id': 'new-1', 'new_window': True,
                              'replace_unhealthy': False, 'url': 'https://example.test/'})])
