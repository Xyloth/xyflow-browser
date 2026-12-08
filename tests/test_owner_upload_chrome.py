"""Owned-Chrome upload acceptance: synthetic bytes sent only to loopback.

These tests do not attach to an enrolled browser or read a user's receipt.
"""
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest

from browser_workstation.backend import GoogleBackend
from browser_workstation.errors import BrowserError

ROOT = Path(__file__).resolve().parents[1]
PAGE = b'''<!doctype html><html><head><title>Selected upload acceptance</title></head>
<body><h1>Selected upload acceptance</h1>
<input type="file" id="direct" aria-label="Attach receipt">
<button id="proxy" onclick="document.getElementById('hidden').click()">Choose receipt</button>
<input type="file" id="hidden" hidden><p role="status" id="result">Ready</p>
<script>
for (const id of ['direct','hidden']) document.getElementById(id).onchange=async(event)=>{
  const file=event.target.files[0];
  if (!file) return;
  const response=await fetch('/receipt/'+id,{method:'POST',body:await file.arrayBuffer()});
  const result=await response.json();
  document.getElementById('result').textContent='Received '+result.size+' bytes: '+result.sha256;
};
</script></body></html>'''


class UploadSink:
    def __init__(self):
        self.records = []
        self.lock = threading.Lock()
        sink = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def do_GET(self):
                self.send_response(200)
                self.send_header('Content-Type', 'text/html; charset=utf-8')
                self.send_header('Content-Length', str(len(PAGE)))
                self.end_headers()
                self.wfile.write(PAGE)

            def do_POST(self):
                length = int(self.headers.get('Content-Length', '-1'))
                if self.path not in ('/receipt/direct', '/receipt/hidden') or not 0 <= length <= 1024 * 1024:
                    self.send_error(400)
                    return
                body = self.rfile.read(length)
                record = {'size': len(body), 'sha256': sha256(body).hexdigest(), 'route': self.path}
                with sink.lock:
                    sink.records.append(record)
                payload = json.dumps(record).encode()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.origin = 'http://127.0.0.1:' + str(self.server.server_port)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def count(self):
        with self.lock:
            return len(self.records)

    def wait_record(self, count):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            with self.lock:
                if len(self.records) > count:
                    return dict(self.records[count])
            time.sleep(.03)
        raise AssertionError('Loopback sink did not receive selected file bytes')

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(3)


@unittest.skipUnless(os.environ.get('WORKSTATION_OWNED_AUDIT') == '1', 'Explicit isolated Chrome upload audit only')
class OwnerUploadChromeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        (ROOT / 'state').mkdir(exist_ok=True)
        cls.temp = tempfile.TemporaryDirectory(prefix='selected-upload-', dir=ROOT / 'state', ignore_cleanup_errors=True)
        cls.root = Path(cls.temp.name).resolve()
        cls.policy = cls.root / 'upload-access.json'
        cls.sink = UploadSink()
        cls.backend = GoogleBackend({'project_root': str(ROOT), 'state_dir': str(cls.root / 'worker'),
            'allowed_origins': [cls.sink.origin], 'allowed_file_roots': [],
            'upload_policy_path': str(cls.policy), 'request_timeout': 20})

    @classmethod
    def tearDownClass(cls):
        cls.backend.close()
        cls.sink.close()
        cls.temp.cleanup()

    def set_mode(self, mode):
        from browser_workstation.upload_access import set_policy
        return set_policy(self.policy, mode, approved=True)

    def setUp(self):
        self.set_mode('selected_local_files')
        self.page = self.backend.new_page(self.sink.origin + '/')['id']

    def uid(self, name):
        matches = [e['uid'] for e in self.backend.observe(self.page)['elements'] if e['name'] == name]
        self.assertEqual(len(matches), 1, name)
        return matches[0]

    def file(self, relative, body):
        path = self.root / 'chosen files' / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
        return path.resolve()

    def select(self, name, path, expected, route):
        count = self.sink.count()
        result = self.backend.execute('upload', self.page, {'uid': self.uid(name), 'file_path': str(path)})
        self.assertTrue(result['ok'], result)
        record = self.sink.wait_record(count)
        self.assertEqual(record, {'size': len(expected), 'sha256': sha256(expected).hexdigest(), 'route': route})
        time.sleep(.05)
        self.assertEqual(self.sink.count(), count + 1)
        return result

    def test_jpg_and_pdf_in_different_folders_with_no_approved_roots(self):
        self.assertEqual(self.backend.allowed_file_roots, [])
        for relative, body in [('folder one/receipt.jpg', b'\xff\xd8synthetic-receipt\xff\xd9'),
                               ('folder two/receipt.pdf', b'%PDF-1.4\nSynthetic receipt only\n%%EOF')]:
            with self.subTest(extension=Path(relative).suffix):
                self.select('Attach receipt', self.file(relative, body), body, '/receipt/direct')

    def test_proxy_file_chooser_and_unicode_filename(self):
        body = b'Synthetic proxy upload fixture'
        self.select('Choose receipt', self.file('unicode/receipt caf\u00e9 \u03b4.jpg', body), body, '/receipt/hidden')

    def test_zero_byte_file_is_an_explicit_valid_selection(self):
        self.select('Attach receipt', self.file('zero/empty.txt', b''), b'', '/receipt/direct')

    def test_owner_mode_changes_without_replacing_helper_or_browser(self):
        body = b'Synthetic policy reload fixture'
        path = self.file('reload/receipt.jpg', body)
        self.backend.observe(self.page)
        process = self.backend._rpc.process
        epoch = self.backend.epoch
        self.set_mode('disabled')
        count = self.sink.count()
        with self.assertRaises(BrowserError) as blocked:
            self.backend.execute('upload', self.page, {'uid': self.uid('Attach receipt'), 'file_path': str(path)})
        self.assertEqual(blocked.exception.code, 'upload_disabled')
        self.assertIn('Selected upload acceptance', self.backend.observe(self.page)['snapshot'])
        self.assertEqual(self.sink.count(), count)
        self.set_mode('selected_local_files')
        self.select('Attach receipt', path, body, '/receipt/direct')
        self.assertIs(self.backend._rpc.process, process)
        self.assertEqual(self.backend.epoch, epoch)

    def test_unconfigured_folder_mode_then_owner_grant_without_reconnect(self):
        body = b'Synthetic first-owner-setting fixture'
        path = self.file('first/receipt.pdf', body)
        self.set_mode('enrolled_roots')
        process = self.backend._rpc.process
        count = self.sink.count()
        with self.assertRaises(BrowserError) as blocked:
            self.backend.execute('upload', self.page, {'uid': self.uid('Attach receipt'), 'file_path': str(path)})
        self.assertEqual(blocked.exception.code, 'upload_not_configured')
        self.assertEqual(self.sink.count(), count)
        self.set_mode('selected_local_files')
        self.select('Attach receipt', path, body, '/receipt/direct')
        self.assertIs(self.backend._rpc.process, process)

    def test_missing_file_is_not_dispatched_and_other_browsing_works(self):
        count = self.sink.count()
        with self.assertRaises(BrowserError) as blocked:
            self.backend.execute('upload', self.page, {'uid': self.uid('Attach receipt'),
                'file_path': str(self.root / 'does-not-exist.jpg')})
        self.assertEqual(blocked.exception.code, 'upload_file_unavailable')
        self.assertEqual(self.sink.count(), count)
        self.assertIn('Selected upload acceptance', self.backend.observe(self.page)['snapshot'])

    def test_sdk_canceled_read_does_not_leave_upload_queue_stuck(self):
        # Exercise the real SDK cancellation path, which suppresses its reply.
        # Raw frames here address only this disposable fixture helper.
        rpc = self.backend._rpc
        rpc._send({'jsonrpc': '2.0', 'id': 'fixture-canceled-read', 'method': 'tools/call',
                   'params': {'name': 'wait_for', 'arguments': {'pageId': self.page,
                              'text': ['fixture text that never appears'], 'timeout': 800}}})
        time.sleep(.1)
        rpc.notify('notifications/cancelled', {'requestId': 'fixture-canceled-read'})
        pages = rpc.request('tools/call', {'name': 'list_pages', 'arguments': {}}, timeout=5)
        self.assertIsNot(pages.get('isError'), True, pages)
        body = b'Synthetic upload after SDK cancellation'
        self.select('Attach receipt', self.file('cancel/after.jpg', body), body, '/receipt/direct')

    def test_sdk_canceled_queued_upload_never_reaches_file_input(self):
        from browser_workstation.upload_access import read_policy
        body = b'Synthetic upload that must not be sent'
        path = self.file('cancel/unsent.jpg', body)
        uid = self.uid('Attach receipt')
        identity = self.backend._document_identity(self.page)
        rpc = self.backend._rpc
        count = self.sink.count()
        rpc._send({'jsonrpc': '2.0', 'id': 'fixture-queue-holder', 'method': 'tools/call',
                   'params': {'name': 'wait_for', 'arguments': {'pageId': self.page,
                              'text': ['fixture text that never appears'], 'timeout': 800}}})
        time.sleep(.1)
        rpc._send({'jsonrpc': '2.0', 'id': 'fixture-canceled-upload', 'method': 'workstation/selected_upload',
                   'params': {'pageId': self.page, 'uid': uid, 'filePath': str(path),
                              'policyRevision': read_policy(self.policy)['revision'],
                              'expectedTargetId': identity['target_id'],
                              'expectedDocumentId': identity['document_id']}})
        rpc.notify('notifications/cancelled', {'requestId': 'fixture-canceled-upload'})
        rpc.notify('notifications/cancelled', {'requestId': 'fixture-queue-holder'})
        pages = rpc.request('tools/call', {'name': 'list_pages', 'arguments': {}}, timeout=5)
        self.assertIsNot(pages.get('isError'), True, pages)
        time.sleep(.1)
        self.assertEqual(self.sink.count(), count)


if __name__ == '__main__':
    unittest.main()
