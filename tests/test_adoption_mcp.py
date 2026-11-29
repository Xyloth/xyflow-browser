"""Read-only adapter metadata and guidance; no Chrome or model calls."""
import json
import unittest
from browser_workstation import __version__
from browser_workstation.mcp_server import create_server, NOTES_PATH


class Client:
    def __init__(self, reply):
        self.reply = reply
        self.calls = []
    def call(self, method, params):
        self.calls.append((method, params))
        return self.reply


class AdoptionAdapterTests(unittest.IsolatedAsyncioTestCase):
    async def result(self, client):
        server = create_server(client)
        reply = await server.call_tool('browser_status', {})
        content, structured = reply if isinstance(reply, tuple) else (reply, None)
        return server, structured or json.loads(''.join(item.text for item in content if item.type == 'text'))

    async def test_loaded_adapter_identity_is_distinct_from_broker(self):
        original = {'ok': True, 'product': {'running_version': '0.2.0'}}
        client = Client(original)
        _, result = await self.result(client)
        self.assertEqual(result['product']['running_version'], '0.2.0')
        self.assertEqual(result['adapter']['version'], __version__)
        self.assertEqual(result['adapter']['catalog_revision'], '0.3')
        self.assertEqual(result['adapter']['tool_count'], 20)
        self.assertNotIn('adapter', original)
        self.assertEqual(client.calls, [('status', {})])

    async def test_disconnected_broker_still_exposes_notes_without_reconnect(self):
        client = Client({'ok': False, 'error': {'code': 'BROKER_UNAVAILABLE'}})
        _, result = await self.result(client)
        self.assertFalse(result['ok'])
        self.assertEqual(result['error']['code'], 'BROKER_UNAVAILABLE')
        self.assertEqual(result['adapter']['notes_path'], NOTES_PATH)
        self.assertEqual(result['adapter']['existing_chat_catalog_refreshed'], 'not_proven_by_status')
        self.assertEqual(client.calls, [('status', {})])

    async def test_instructions_and_status_explain_version_and_notes(self):
        server = create_server(Client({'ok': True}))
        self.assertIn(__version__, server.instructions)
        self.assertIn(NOTES_PATH, server.instructions)
        self.assertIn('cached catalog', server.instructions)
        tool = next(tool for tool in await server.list_tools() if tool.name == 'browser_status')
        self.assertTrue(tool.annotations.readOnlyHint)
        self.assertIn('latest release', tool.description)

