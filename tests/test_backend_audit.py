"""Independent backend audit. Real Chrome tests require WORKSTATION_OWNED_AUDIT=1.

Every real page, input, file and process belongs to this isolated loopback fixture.
No existing browser, enrollment, scheduled task, credentials or external service
is opened. The optional real suite does not test downloads (no download API exists).
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import Mock

from browser_workstation.backend import GoogleBackend, StdioRPC, classify_failure, origin
from browser_workstation.errors import BrowserError

ROOT = Path(__file__).resolve().parents[1]


class FailureClassificationAudit(unittest.TestCase):
    def test_select_error_containing_policy_is_not_access_denial(self):
        error = classify_failure('Failed to interact with the element with uid 1_2. Could not find option with text "Privacy policy"', True)
        self.assertEqual(error.code, "invalid_control_value")
        self.assertTrue(error.ambiguous)
        self.assertNotIn("Privacy policy", error.message)

    def test_select_error_containing_denial_text_is_still_control_validation(self):
        self.assertEqual(classify_failure('Could not find option with text "Access denied"', True).code, "invalid_control_value")

    def test_actual_pinned_interactivity_error_is_not_stale_uid(self):
        self.assertEqual(classify_failure('Failed to interact with the element with uid 1_2. The element did not become interactive within the configured timeout.', True).code, "interaction_timeout")

    def test_invalid_checkbox_value_is_not_stale_uid(self):
        error = classify_failure('Failed to interact with the element with uid 1_4. Checkboxes, radio boxes and toggles require "true" or "false" value, but maybe was used', True)
        self.assertEqual(error.code, "invalid_control_value")

    def test_actual_detached_uid_and_missing_snapshot_are_classified(self):
        self.assertEqual(classify_failure('Element uid "1_3" not found on page 2.', True).code, "stale_element")
        self.assertEqual(classify_failure('Element with uid 1_3 no longer exists on the page.', True).code, "stale_element")
        self.assertEqual(classify_failure('No snapshot found for page 2. Use take_snapshot to capture one.', False).code, "stale_snapshot")

    def test_unsupported_control_error_is_not_mislabeled_stale(self):
        self.assertEqual(classify_failure('Failed to interact with the element with uid 1_2. Element is not an input element.', True).code, "backend_error")

    def test_explicit_upstream_blocklist_denial_remains_terminal(self):
        self.assertEqual(classify_failure('Blocked by blocklist: https://example.test', True).code, "access_denied")

    def test_dialog_text_does_not_override_dialog_classification(self):
        self.assertEqual(classify_failure('A dialog is open (confirm: Access denied).', True).code, "dialog_open")

    def test_operation_timeout_does_not_require_new_consent(self):
        backend = GoogleBackend()
        backend.mode = "enrolled"  # Pure fake; never create/connect a live helper.
        backend._connection_state = "connected"
        backend._browser_request = Mock(return_value={"isError": True, "content": [{"type": "text", "text": "Operation timed out after 10000 ms"}]})
        with self.assertRaises(BrowserError) as ctx:
            backend._tool("take_snapshot", {"pageId": 1})
        self.assertEqual(ctx.exception.code, "operation_timeout")
        self.assertEqual(backend._connection_state, "connected")

    def test_invalid_structured_content_is_bounded_protocol_failure(self):
        backend = GoogleBackend()
        backend._browser_request = Mock(return_value={"structuredContent": "invalid"})
        with self.assertRaises(BrowserError) as ctx:
            backend._tool("click", {}, mutation=True)
        self.assertEqual(ctx.exception.code, "protocol_error")
        self.assertTrue(ctx.exception.ambiguous)

    def test_same_epoch_document_race_is_stale_snapshot_not_transport_failure(self):
        backend = GoogleBackend({'allowed_origins': ['http://127.0.0.1:1234']})
        backend._page = Mock(return_value={'url': 'http://127.0.0.1:1234/', 'title': 'fixture'})
        backend._document_identity = Mock(side_effect=[
            {'url': 'http://127.0.0.1:1234/', 'document_id': 'a' * 64, 'target_id': 'c' * 64},
            {'url': 'http://127.0.0.1:1234/', 'document_id': 'b' * 64, 'target_id': 'c' * 64}])
        backend._tool = Mock(return_value={'structuredContent': {'snapshot': {'id': '1', 'role': 'RootWebArea'}}})
        with self.assertRaises(BrowserError) as ctx:
            backend.observe(1)
        self.assertEqual(ctx.exception.code, 'stale_snapshot')


class ProtocolEnvelopeAudit(unittest.TestCase):
    def run_invalid(self, response):
        code = "import sys,json\nfor line in sys.stdin:\n r=json.loads(line)\n print(" + repr(json.dumps(response)) + ",flush=True)\n"
        rpc = StdioRPC([sys.executable, "-u", "-c", code], timeout=1)
        try:
            with self.assertRaises(BrowserError) as ctx:
                rpc.request("synthetic_mutation", mutation=True)
            self.assertTrue(ctx.exception.ambiguous)
            self.assertTrue(rpc.tainted)
        finally:
            rpc.close()

    def test_boolean_response_id_cannot_alias_integer_request_id(self):
        self.run_invalid({"jsonrpc": "2.0", "id": True, "result": {"ok": True}})

    def test_unhashable_response_id_cannot_crash_reader_thread(self):
        self.run_invalid({"jsonrpc": "2.0", "id": [], "result": {"ok": True}})

    def test_result_and_error_cannot_coexist(self):
        self.run_invalid({"jsonrpc": "2.0", "id": 1, "result": {}, "error": {"code": -1}})


class AuditFixture:
    def __init__(self):
        owner = self
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_): pass
            def do_GET(self):
                if self.path.startswith('/frame-cross'):
                    body = '<label>Cross field<input aria-label="Cross field" oninput="document.querySelector(\'p\').textContent=\'Cross: \'+this.value"></label><p>Cross ready</p>'
                elif self.path.startswith('/frame-same'):
                    body = '<label>Same field<input aria-label="Same field"></label>'
                elif self.path == '/next':
                    body = '<title>Next audit page</title><h1>Navigation complete</h1>'
                elif self.path == '/popup':
                    body = '<title>Audit popup</title><h1>Owned popup</h1>'
                elif self.path == '/opaque':
                    body = '<title>Opaque fixture</title><h1>Opaque fixture</h1><iframe title="Opaque child" sandbox src="/frame-same"></iframe>'
                else:
                    body = '''<title>Real control audit</title><h1>Owned control audit</h1>
<label>Text entry<input aria-label="Text entry" oninput="document.querySelector('#status').textContent='Text: '+this.value"></label>
<label>Notes<textarea aria-label="Notes"></textarea></label>
<label>Dummy password<input aria-label="Dummy password" type="password" autocomplete="off"></label>
<label>Color<select aria-label="Color" onchange="document.querySelector('#status').textContent='Color: '+this.value"><option value="r">Red</option><option value="b">Blue</option></select></label>
<label><input aria-label="Accept fixture" type="checkbox">Accept fixture</label>
<label><input aria-label="Choice A" type="radio" name="choice">Choice A</label>
<label><input aria-label="Choice B" type="radio" name="choice">Choice B</label>
<div role="textbox" aria-label="Rich notes" contenteditable="true" oninput="document.querySelector('#status').textContent='Rich: '+this.textContent"></div>
<p id="status" role="status">Ready</p>
<button disabled>Disabled action</button>
<button onclick="document.querySelector('#status').textContent=confirm('Owned fixture confirm')?'Accepted':'Dismissed'">Dialog fixture</button>
<a href="/next">Next audit page</a><a href="/popup" target="_blank">Open audit popup</a>
<label>Upload fixture<input type="file" aria-label="Upload fixture" onchange="document.querySelector('#status').textContent='Upload: '+this.files[0].name"></label>
<iframe title="Same child" src="/frame-same"></iframe>
<iframe id="cross" title="Cross child" src="http://localhost:PORT/frame-cross"></iframe>
<button onclick="const f=document.querySelector('#cross');f.src=f.src">Reload cross frame</button>'''.replace('PORT', str(owner.server.server_port))
                encoded = ('<!doctype html><meta charset="utf-8">' + body).encode()
                self.send_response(200)
                self.send_header('Content-Type', 'text/html; charset=utf-8')
                self.send_header('Content-Length', str(len(encoded)))
                self.end_headers()
                try: self.wfile.write(encoded)
                except (BrokenPipeError, ConnectionResetError): pass
        class Server(ThreadingHTTPServer):
            def handle_error(self, request, client_address):
                if not isinstance(sys.exc_info()[1], (ConnectionResetError, BrokenPipeError)):
                    super().handle_error(request, client_address)
        self.server = Server(('127.0.0.1', 0), Handler)
        self.server.daemon_threads = True
        self.origin = f'http://127.0.0.1:{self.server.server_port}'
        self.cross_origin = f'http://localhost:{self.server.server_port}'
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.server.shutdown(); self.server.server_close(); self.thread.join(3)


@unittest.skipUnless(os.environ.get('WORKSTATION_OWNED_AUDIT') == '1', 'Explicit isolated Chrome audit only')
class RealOwnedControlAudit(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        state = ROOT / 'state'
        state.mkdir(exist_ok=True)
        cls.temp = tempfile.TemporaryDirectory(prefix='backend-audit-', dir=state, ignore_cleanup_errors=True)
        cls.owned_root = Path(cls.temp.name).resolve()
        assert cls.owned_root.is_relative_to(state.resolve())
        cls.fixture = AuditFixture()
        cls.backend = GoogleBackend({'state_dir': str(cls.owned_root),
            'allowed_origins': [cls.fixture.origin, cls.fixture.cross_origin],
            'allowed_file_roots': [str(cls.owned_root)], 'request_timeout': 20})

    @classmethod
    def tearDownClass(cls):
        cls.backend.close()
        cls.fixture.close()
        assert cls.owned_root.is_relative_to((ROOT / 'state').resolve())
        cls.temp.cleanup()

    def setUp(self):
        self.page = self.backend.new_page(self.fixture.origin + '/controls')['id']

    def observation(self): return self.backend.observe(self.page)

    def uid(self, role, name):
        matches = [e['uid'] for e in self.observation()['elements'] if e['role'] == role and e['name'] == name]
        self.assertEqual(len(matches), 1, (role, name, matches))
        return matches[0]

    def fill(self, role, name, value):
        return self.backend.execute('fill', self.page, {'uid': self.uid(role, name), 'value': value})

    def test_text_textarea_password_and_contenteditable(self):
        self.fill('textbox', 'Text entry', 'Synthetic text')
        self.assertIn('Text: Synthetic text', self.observation()['snapshot'])
        self.fill('textbox', 'Notes', 'Synthetic notes')
        self.fill('textbox', 'Dummy password', 'Synthetic-password-never-real')
        self.assertNotIn('Synthetic-password-never-real', json.dumps(self.observation()))
        self.fill('textbox', 'Rich notes', 'Synthetic rich text')
        self.assertIn('Rich: Synthetic rich text', self.observation()['snapshot'])

    def test_native_select_checkbox_radio_and_upload(self):
        self.fill('combobox', 'Color', 'Blue')
        self.assertIn('Color: b', self.observation()['snapshot'])
        self.fill('checkbox', 'Accept fixture', 'true')
        self.fill('checkbox', 'Accept fixture', 'true')
        checked = next(e for e in self.observation()['elements'] if e['name'] == 'Accept fixture' and e['role'] == 'checkbox')
        self.assertIn(checked['checked'], (True, 'true'))
        self.fill('radio', 'Choice B', 'true')
        radio = next(e for e in self.observation()['elements'] if e['name'] == 'Choice B' and e['role'] == 'radio')
        self.assertIn(radio['checked'], (True, 'true'))
        upload = self.owned_root / 'owned-fixture.txt'
        upload.write_text('Synthetic local file fixture', encoding='utf-8')
        self.backend.execute('upload', self.page, {'uid': self.uid('button', 'Upload fixture'), 'file_path': str(upload)})
        self.assertIn('Upload: owned-fixture.txt', self.observation()['snapshot'])

    def test_cross_origin_frame_and_link_navigation(self):
        observed = self.observation()
        self.assertGreaterEqual(len(observed['frames']), 3)
        self.assertIn(self.fixture.cross_origin, {f['security_origin'] for f in observed['frames']})
        self.fill('textbox', 'Cross field', 'Synthetic cross-frame input')
        self.assertIn('Cross: Synthetic cross-frame input', self.observation()['snapshot'])
        self.backend.execute('click', self.page, {'uid': self.uid('link', 'Next audit page')})
        self.assertIn('Navigation complete', self.observation()['snapshot'])

    def test_oopif_reload_changes_document_identity_and_scopes_are_checked(self):
        before = self.observation()
        self.backend.execute('click', self.page, {'uid': self.uid('button', 'Reload cross frame')})
        after = self.observation()
        self.assertEqual(before['target_id'], after['target_id'])
        self.assertNotEqual(before['document_id'], after['document_id'])
        self.assertEqual(len(after['frames']), 3)
        raw = self.backend._browser_request('workstation/document_identity', {'pageId': self.page})
        policy = GoogleBackend({'allowed_origins': [self.fixture.origin]})
        policy.mode = 'enrolled'  # Test origin validation against REAL CDP metadata, with no live connection.
        policy._browser_request = Mock(return_value=raw)
        with self.assertRaises(BrowserError) as ctx:
            policy._document_identity(self.page)
        self.assertEqual(ctx.exception.code, 'access_denied')
        policy.allowed_origins.add(origin(self.fixture.cross_origin))
        self.assertEqual(policy._document_identity(self.page)['document_id'], raw['document_id'])

    def test_opaque_sandbox_frame_is_identified_and_enrollment_fails_closed(self):
        self.backend.execute('navigate', self.page, {'url': self.fixture.origin + '/opaque'})
        raw = self.backend._browser_request('workstation/document_identity', {'pageId': self.page})
        self.assertEqual(len(raw['frames']), 2)
        policy = GoogleBackend({'allowed_origins': [self.fixture.origin]})
        policy.mode = 'enrolled'
        policy.web_scope = 'all_http_https'
        policy._browser_request = Mock(return_value=raw)
        with self.assertRaises(BrowserError) as ctx:
            policy._document_identity(self.page)
        self.assertEqual(ctx.exception.code, 'frame_identity_unverified')
        self.assertEqual(ctx.exception.diagnostics, {
            'phase': 'document_identity', 'reason': 'frame_origin_unverified',
            'target_id': raw['target_id'], 'document_id': raw['document_id'],
        })

    def test_new_tab_link_and_stale_uid_after_reload(self):
        before = {p['id'] for p in self.backend.list_pages()}
        self.backend.execute('click', self.page, {'uid': self.uid('link', 'Open audit popup')})
        new = [p for p in self.backend.list_pages() if p['id'] not in before]
        self.assertEqual(len(new), 1)
        self.assertTrue(new[0]['url'].endswith('/popup'))
        old_uid = self.uid('textbox', 'Text entry')
        old = self.observation()
        self.backend._tool('navigate_page', {'pageId': self.page, 'type': 'reload', 'timeout': 15000}, mutation=True)
        with self.assertRaises(BrowserError) as ctx:
            self.backend.execute('fill', self.page, {'uid': old_uid, 'value': 'must-not-write'})
        self.assertEqual(ctx.exception.code, 'stale_element')
        fresh = self.observation()
        self.assertNotEqual(fresh['document_id'], old['document_id'])
        self.assertEqual(fresh['target_id'], old['target_id'])
        self.assertNotIn('must-not-write', fresh['snapshot'])

    def test_js_dialog_stops_action_and_observation_without_auto_accept(self):
        with self.assertRaises(BrowserError) as ctx:
            self.backend.execute('click', self.page, {'uid': self.uid('button', 'Dialog fixture')})
        self.assertEqual(ctx.exception.code, 'dialog_open')
        self.assertTrue(ctx.exception.ambiguous)
        with self.assertRaises(BrowserError) as observe_error:
            self.observation()
        self.assertEqual(observe_error.exception.code, 'dialog_open')
        # Isolated fixture cleanup via upstream tool. This is intentionally not
        # a capability exposed by the product API and handles no OS/auth dialog.
        self.backend._tool('handle_dialog', {'pageId': self.page, 'action': 'dismiss'}, mutation=True)
        self.assertIn('Dismissed', self.observation()['snapshot'])


if __name__ == '__main__':
    unittest.main()
