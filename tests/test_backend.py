import io
import json
import shutil
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from browser_workstation.backend import (GoogleBackend, StdioRPC, classify_failure,
                                         origin, safe_url, snapshot_view)
from browser_workstation.errors import BrowserError


class MetadataTests(unittest.TestCase):
    def test_origin_canonicalizes_default_port(self):
        self.assertEqual(origin("https://EXAMPLE.COM/a?q=1"), "https://example.com:443")

    def test_url_credentials_rejected(self):
        with self.assertRaises(BrowserError):
            origin("http://user:secret@127.0.0.1:8/a")

    def test_empty_username_is_still_embedded_credentials(self):
        with self.assertRaises(BrowserError):
            origin("https://@example.com/")

    def test_exact_origin_rejects_pattern_syntax(self):
        for url in ("https://*.example.com", "https://{a,b}.example.com", "https://(foo).example.com",
                    "https://%2a.example.com", "https://exa\\mple.com"):
            with self.subTest(url=url), self.assertRaises(BrowserError):
                origin(url)

    def test_idna_and_ipv6_are_canonical(self):
        self.assertEqual(origin("https://b\u00fccher.example/"), "https://xn--bcher-kva.example:443")
        self.assertEqual(origin("http://[0:0:0:0:0:0:0:1]:8080/"), "http://[::1]:8080")

    def test_lossy_idna_and_zero_port_rejected(self):
        for url in ("https://fa\u00df.example/", "http://127.0.0.1:0/"):
            with self.subTest(url=url), self.assertRaises(BrowserError):
                origin(url)

    def test_url_control_characters_rejected(self):
        for url in (" https://example.com", "https://exam\nple.com", "https://example.com/\t"):
            with self.subTest(url=url), self.assertRaises(BrowserError):
                origin(url)

    def test_non_web_scheme_rejected(self):
        for url in ("file:///tmp/a", "chrome://settings", "javascript:alert(1)"):
            with self.subTest(url=url), self.assertRaises(BrowserError):
                origin(url)

    def test_diagnostic_url_redacts_credentials_and_query(self):
        self.assertEqual(safe_url("https://u:p@example.com/a?token=abc#secret"), "https://example.com/a")

    def test_test_config_rejects_external_origin(self):
        with self.assertRaises(BrowserError) as ctx:
            GoogleBackend({"allowed_origins": ["https://example.com"]})
        self.assertEqual(ctx.exception.code, "access_denied")

    def test_live_mode_not_silently_activated(self):
        with self.assertRaises(BrowserError) as ctx:
            GoogleBackend({"mode": "live", "autoConnect": True})
        self.assertEqual(ctx.exception.code, "not_enrolled")

    def test_constructor_is_lazy(self):
        backend = GoogleBackend({"allowed_origins": ["http://127.0.0.1:1234"]})
        self.assertIsNone(backend._rpc)
        self.assertIsNone(backend._browser)
        backend.close()

    def test_exact_port_is_required(self):
        backend = GoogleBackend({"allowed_origins": ["http://127.0.0.1:1234"]})
        self.assertEqual(backend._check_url("http://127.0.0.1:1234/a"), "http://127.0.0.1:1234/a")
        with self.assertRaises(BrowserError):
            backend._check_url("http://127.0.0.1:1235/a")

    def test_snapshot_field_values_excluded(self):
        tree = {"id": "1_0", "role": "RootWebArea", "name": "Fixture", "children": [
            {"id": "1_1", "role": "textbox", "name": "Password", "value": "do-not-leak"},
            {"id": "1_2", "role": "button", "name": "Save", "disabled": True},
        ]}
        text, elements = snapshot_view(tree)
        self.assertNotIn("do-not-leak", text)
        self.assertNotIn("do-not-leak", json.dumps(elements))
        self.assertTrue(elements[2]["disabled"])

    def test_snapshot_duplicate_id_rejected(self):
        with self.assertRaises(BrowserError):
            snapshot_view({"id": "1", "children": [{"id": "1"}]})

    def test_snapshot_depth_bounded(self):
        tree = {"id": "1"}
        cursor = tree
        for i in range(102):
            child = {"id": str(i + 2)}
            cursor["children"] = [child]
            cursor = child
        with self.assertRaises(BrowserError):
            snapshot_view(tree)

    def test_denial_does_not_echo_sensitive_text(self):
        error = classify_failure("policy denied secret=abcdef", True)
        self.assertEqual(error.code, "access_denied")
        self.assertNotIn("abcdef", error.message)
        self.assertTrue(error.ambiguous)
        self.assertFalse(classify_failure("policy denied", False).ambiguous)

    def test_mutation_timeout_is_ambiguous(self):
        self.assertTrue(classify_failure("timeout", True).ambiguous)
        self.assertFalse(classify_failure("timeout", False).ambiguous)

    def test_dialog_is_not_dismissed(self):
        self.assertEqual(classify_failure("Open dialog: confirm", False).code, "dialog_open")


class BackendContractTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.backend = GoogleBackend({"state_dir": self.root, "allowed_origins": ["http://127.0.0.1:1234"],
                                      "allowed_file_roots": [self.root / "allowed"]})

    def tearDown(self):
        self.backend.close()
        self.temp.cleanup()

    def test_structured_page_list(self):
        self.backend._tool = Mock(return_value={"structuredContent": {"pages": [
            {"id": 2, "url": "http://127.0.0.1:1234/", "title": "Fixture", "selected": True}]}})
        self.assertEqual(self.backend.list_pages()[0]["id"], 2)

    def test_missing_structured_page_list_rejected(self):
        self.backend._tool = Mock(return_value={"content": [{"type": "text", "text": "## Pages"}]})
        with self.assertRaises(BrowserError) as ctx:
            self.backend.list_pages()
        self.assertEqual(ctx.exception.code, "protocol_error")

    def test_bool_page_id_rejected(self):
        with self.assertRaises(BrowserError):
            self.backend._page(True)

    def test_missing_page_not_rebound_by_position(self):
        self.backend.list_pages = Mock(return_value=[{"id": 3, "url": "http://127.0.0.1:1234/"}])
        with self.assertRaises(BrowserError) as ctx:
            self.backend._page(2)
        self.assertEqual(ctx.exception.code, "page_missing")

    def test_execute_fill_does_not_echo_backend_text(self):
        self.backend._page = Mock(return_value={"id": 2, "url": "http://127.0.0.1:1234/"})
        self.backend._tool = Mock(return_value={"content": [{"type": "text", "text": "Filled secret123"}]})
        result = self.backend.execute("fill", 2, {"uid": "1_1", "value": "secret123"})
        self.assertNotIn("secret123", json.dumps(result))
        self.assertEqual(self.backend._tool.call_count, 1)

    def test_failed_mutation_is_not_retried(self):
        self.backend._page = Mock(return_value={"id": 2, "url": "http://127.0.0.1:1234/"})
        self.backend._tool = Mock(side_effect=BrowserError("timeout", "timeout", ambiguous=True))
        with self.assertRaises(BrowserError):
            self.backend.execute("click", 2, {"uid": "1_1"})
        self.assertEqual(self.backend._tool.call_count, 1)

    def test_post_click_observation_failure_remains_ambiguous(self):
        self.backend._page = Mock(side_effect=[{"id": 2, "url": "http://127.0.0.1:1234/"},
                                              BrowserError("page_missing", "gone")])
        self.backend._tool = Mock(return_value={"structuredContent": {}})
        with self.assertRaises(BrowserError) as ctx:
            self.backend.execute("click", 2, {"uid": "1_1"})
        self.assertEqual(ctx.exception.code, "page_missing")
        self.assertTrue(ctx.exception.ambiguous)
        self.assertEqual(self.backend._tool.call_count, 1)

    def test_post_new_page_denial_preserves_uncertain_dispatch(self):
        self.backend.list_pages = Mock(side_effect=[[], [{"id": 2, "url": "https://example.com/"}]])
        self.backend._tool = Mock(return_value={"structuredContent": {}})
        with self.assertRaises(BrowserError) as ctx:
            self.backend.new_page("http://127.0.0.1:1234/")
        self.assertEqual(ctx.exception.code, "access_denied")
        self.assertTrue(ctx.exception.ambiguous)
        self.assertEqual(self.backend._tool.call_count, 1)

    def test_upload_outside_allowed_root_rejected(self):
        self.backend._page = Mock(return_value={"id": 2, "url": "http://127.0.0.1:1234/"})
        path = self.root / "secret.txt"
        path.write_text("data")
        self.backend._tool = Mock()
        with self.assertRaises(BrowserError):
            self.backend.execute("upload", 2, {"uid": "1_1", "file_path": str(path)})
        self.backend._tool.assert_not_called()

    def test_observation_navigation_race_rejected(self):
        self.backend._page = Mock(side_effect=[{"url": "http://127.0.0.1:1234/a"}, {"url": "http://127.0.0.1:1234/b"}])
        self.backend._document_identity = Mock(return_value={"document_id": "a" * 64, "target_id": "c" * 64, "url": "http://127.0.0.1:1234/a"})
        self.backend._tool = Mock(return_value={"structuredContent": {"snapshot": {"id": "1", "role": "RootWebArea"}}})
        with self.assertRaises(BrowserError) as ctx:
            self.backend.observe(1)
        self.assertEqual(ctx.exception.code, "stale_snapshot")

    def test_same_url_reload_during_snapshot_rejected(self):
        url = "http://127.0.0.1:1234/a"
        self.backend._page = Mock(return_value={"url": url, "title": "fixture"})
        self.backend._document_identity = Mock(side_effect=[
            {"document_id": "a" * 64, "target_id": "c" * 64, "url": url}, {"document_id": "b" * 64, "target_id": "c" * 64, "url": url}])
        self.backend._tool = Mock(return_value={"structuredContent": {"snapshot": {"id": "1", "role": "RootWebArea"}}})
        with self.assertRaises(BrowserError) as ctx:
            self.backend.observe(1)
        self.assertEqual(ctx.exception.code, "stale_snapshot")

    def test_stable_snapshot_carries_authoritative_document_identity(self):
        url = "http://127.0.0.1:1234/a"
        self.backend._page = Mock(return_value={"url": url, "title": "fixture"})
        self.backend._document_identity = Mock(return_value={"document_id": "a" * 64, "target_id": "c" * 64, "url": url})
        self.backend._tool = Mock(return_value={"structuredContent": {"snapshot": {"id": "1", "role": "RootWebArea"}}})
        result = self.backend.observe(1)
        self.assertEqual(result["document_id"], "a" * 64)
        self.assertEqual(self.backend._document_identity.call_count, 2)

    def test_document_identity_refuses_wrong_page(self):
        self.backend._start = Mock()
        self.backend._rpc = Mock()
        self.backend._rpc.request.return_value = {"ok": True, "page_id": 3, "document_id": "a" * 64, "target_id": "c" * 64, "url": "http://127.0.0.1:1234/a"}
        with self.assertRaises(BrowserError) as ctx:
            self.backend._document_identity(2)
        self.assertEqual(ctx.exception.code, "protocol_error")

    def test_command_enables_pinned_structure_and_restricts_paths(self):
        command = self.backend._command()
        self.assertIn("--experimental-structured-content", command)
        self.assertIn("--no-javascript-evaluation", command)
        # Windows runners can expose TEMP through an 8.3 alias. The backend
        # deliberately passes canonical roots, not the caller's path spelling.
        self.assertIn(f"--filesystem-root={(self.root / 'allowed').resolve()}", command)
        self.assertNotIn("--allow-unrestricted-paths", command)

    def test_reconnect_preserves_owned_browser(self):
        owned = Mock()
        owned.poll.return_value = None
        self.backend._browser = owned
        rpc = Mock()
        rpc.health.return_value = {"state": "ready", "outstanding_request_count": 0,
                                   "late_terminal_notice_pending": False}
        self.backend._rpc = rpc
        self.backend._start = Mock()
        old = self.backend.epoch
        result = self.backend.reconnect()
        self.assertTrue(result["owned_browser_preserved"])
        self.assertNotEqual(old, self.backend.epoch)
        owned.terminate.assert_not_called()
        self.backend._browser = None

    def test_screenshot_returns_artifact_not_inline_payload(self):
        self.backend._page = Mock(return_value={"id": 1, "url": "http://127.0.0.1:1234/"})
        def tool(name, params, **kw):
            self.assertEqual(name, "take_screenshot")
            Path(params["filePath"]).write_bytes(b"jpeg-fixture")
            return {"content": []}
        self.backend._tool = tool
        result = self.backend.execute("screenshot", 1, {})
        self.assertIn("artifact_path", result)
        self.assertEqual(result["bytes"], 12)
        self.assertNotIn("images", result)


class EnrollmentTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "enrollment.json"
        self.receipt = {"schema_version": 1, "enabled": True, "user_reviewed": True,
                        "mode": "enrolled", "backend": "chrome-devtools-mcp", "backend_version": "1.13.0",
                        "browser_channel": "stable", "allowed_origins": ["https://example.com"],
                        "allowed_file_roots": []}
        self.write_receipt()
        self.backend = None

    def write_receipt(self):
        self.path.write_text(json.dumps(self.receipt), encoding="utf-8")

    def create(self, **config):
        self.backend = GoogleBackend({"mode": "enrolled", "enrollment_path": str(self.path), **config})
        return self.backend

    def tearDown(self):
        if self.backend:
            self.backend.close()
        self.temp.cleanup()

    def test_enrollment_constructor_and_status_do_not_connect(self):
        b = self.create()
        with patch("subprocess.Popen") as popen:
            state = b.connection_status()
            self.assertEqual(state["transport"], "not_started")
            self.assertEqual(state["enrollment"], "reviewed")
            self.assertFalse(state["browser_owned"])
            popen.assert_not_called()

    def test_reviewed_receipt_cannot_expand_origin_scope(self):
        with self.assertRaises(BrowserError) as ctx:
            self.create(allowed_origins=["https://unauthorized.example"])
        self.assertEqual(ctx.exception.code, "access_denied")

    def test_reviewed_receipt_cannot_expand_file_scope(self):
        with self.assertRaises(BrowserError):
            self.create(allowed_file_roots=[self.temp.name])

    def test_explicit_scope_cannot_upgrade_to_all_web(self):
        with self.assertRaises(BrowserError) as ctx:
            self.create(web_scope="all_http_https")
        self.assertEqual(ctx.exception.code, "access_denied")

    def test_reviewed_all_web_allows_http_but_not_privileged_schemes(self):
        self.receipt.update(web_scope="all_http_https", allowed_origins=[])
        self.write_receipt()
        b = self.create()
        self.assertEqual(b._check_url("https://ordinary.example/a"), "https://ordinary.example/a")
        for url in ("chrome://settings", "file:///c:/private", "data:text/html,test", "javascript:void(0)", "https://user:pw@example.com/"):
            with self.subTest(url=url), self.assertRaises(BrowserError):
                b._check_url(url)
        self.assertIn("--allowed-url-pattern=https://*:*/*", b._command())

    def test_reviewed_all_web_can_be_downgraded_to_exact_origins(self):
        self.receipt.update(web_scope="all_http_https", allowed_origins=[])
        self.write_receipt()
        b = self.create(web_scope="explicit_origins", allowed_origins=["https://narrow.example"])
        b._check_url("https://narrow.example/")
        with self.assertRaises(BrowserError):
            b._check_url("https://other.example/")

    def test_test_mode_cannot_upgrade_to_all_web(self):
        with self.assertRaises(BrowserError):
            GoogleBackend({"web_scope": "all_http_https"})

    def test_disabled_receipt_cannot_connect(self):
        self.receipt["enabled"] = False
        self.write_receipt()
        with self.assertRaises(BrowserError) as ctx:
            self.create()
        self.assertEqual(ctx.exception.code, "not_enrolled")

    def test_enrolled_command_uses_browser_consent_path_only(self):
        b = self.create()
        cmd = b._command()
        self.assertIn("--auto-connect", cmd)
        self.assertIn("--channel=stable", cmd)
        self.assertFalse(any("browser-url" in arg or "user-data-dir" in arg or "remote-debugging-port" in arg for arg in cmd))

    def test_revoked_enrollment_checked_before_any_new_operation(self):
        b = self.create()
        self.receipt["enabled"] = False
        self.write_receipt()
        with patch("subprocess.Popen") as popen, self.assertRaises(BrowserError):
            b._start()
        popen.assert_not_called()
        self.assertEqual(b.connection_status()["enrollment"], "not_enrolled")

    def test_changed_receipt_needs_reconstruction(self):
        b = self.create()
        self.receipt["allowed_origins"].append("https://other.example")
        self.write_receipt()
        self.assertEqual(b.connection_status()["enrollment"], "changed_requires_reconnect")
        with self.assertRaises(BrowserError):
            b._start()

    def test_unenrolled_tabs_are_not_exposed(self):
        b = self.create()
        b._tool = Mock(return_value={"structuredContent": {"pages": [
            {"id": 1, "url": "https://example.com/a", "title": "allowed"},
            {"id": 2, "url": "https://private.example/a", "title": "private"}]}})
        self.assertEqual([p["id"] for p in b.list_pages()], [1])

    def test_live_cross_origin_frame_rejected(self):
        b = self.create()
        b._start = Mock()
        b._ensure_browser_connection = Mock()
        b._rpc = Mock()
        b._rpc.request.return_value = {"ok": True, "page_id": 1, "document_id": "a" * 64, "target_id": "c" * 64,
            "url": "https://example.com/a", "frames": [{"security_origin": "https://other.example"}]}
        with self.assertRaises(BrowserError) as ctx:
            b._document_identity(1)
        self.assertEqual(ctx.exception.code, "access_denied")

    def test_live_matching_frame_origin_is_verified(self):
        b = self.create()
        b._start = Mock()
        b._ensure_browser_connection = Mock()
        b._rpc = Mock()
        b._rpc.request.return_value = {"ok": True, "page_id": 1, "document_id": "a" * 64, "target_id": "c" * 64,
            "url": "https://example.com/a", "frames": [{"security_origin": "https://example.com"}]}
        self.assertEqual(b._document_identity(1)["document_id"], "a" * 64)

    def test_reviewed_all_web_accepts_verified_cross_origin_frames(self):
        self.receipt.update(web_scope="all_http_https", allowed_origins=[])
        self.write_receipt()
        b = self.create()
        b._start = Mock()
        b._ensure_browser_connection = Mock()
        b._rpc = Mock()
        b._rpc.request.return_value = {"ok": True, "page_id": 1, "document_id": "a" * 64, "target_id": "c" * 64,
            "url": "https://example.com/a", "frames": [{"security_origin": "https://other.example"}]}
        self.assertEqual(b._document_identity(1)["document_id"], "a" * 64)

    def test_all_web_still_rejects_unverified_opaque_frame(self):
        self.receipt.update(web_scope="all_http_https", allowed_origins=[])
        self.write_receipt()
        b = self.create()
        b._start = Mock()
        b._ensure_browser_connection = Mock()
        b._rpc = Mock()
        b._rpc.request.return_value = {"ok": True, "page_id": 1, "document_id": "a" * 64, "target_id": "c" * 64,
            "url": "https://example.com/a", "frames": [{"security_origin": "://"}]}
        with self.assertRaises(BrowserError):
            b._document_identity(1)

    def fake_connection(self, b):
        b._start = Mock()
        b._rpc = Mock()
        b._rpc.closed = False
        b._rpc.tainted = False
        b._rpc.process.poll.return_value = None
        return b._rpc

    def test_repeated_pending_reads_do_not_restart_helper_or_repeat_attempt(self):
        b = self.create()
        rpc = self.fake_connection(b)
        rpc.request.return_value = {"state": "pending", "attempt_count": 1}
        b.reconnect = Mock()
        from browser_workstation.core import Controller
        c = Controller(b, Path(self.temp.name) / "ledger")
        try:
            for _ in range(3):
                result = c.dispatch("list_pages", {}, "consent-test")
                self.assertEqual(result["error"]["code"], "CONSENT_REQUIRED")
                self.assertFalse(result["error"]["retryable"])
            b.reconnect.assert_not_called()
            calls = [entry for entry in rpc.request.call_args_list if entry.args[0] == "workstation/connection_status"]
            self.assertEqual(sum(call.args[1]["start"] for call in calls), 1)
            self.assertFalse(any(call.args[0] == "tools/call" for call in rpc.request.call_args_list))
        finally:
            c.close()

    def test_status_polls_pending_then_connected_without_starting(self):
        b = self.create()
        rpc = self.fake_connection(b)
        b._connection_state = "awaiting_authorization"
        rpc.request.side_effect = [{"state": "pending", "attempt_count": 1}, {"state": "connected", "attempt_count": 1}]
        self.assertEqual(b.connection_status()["connection_gate"], {"state": "pending", "attempt_count": 1, "fresh": True,
                                                                  "deferred_for_pending_handler": False})
        self.assertEqual(b.connection_status()["connection_gate"]["state"], "connected")
        for call in rpc.request.call_args_list:
            self.assertEqual(call.args[:2], ("workstation/connection_status", {"start": False}))
            self.assertTrue(call.kwargs["preserve_connection_on_timeout"])
        b._start.assert_not_called()

    def test_late_approval_continues_same_helper(self):
        b = self.create()
        rpc = self.fake_connection(b)
        rpc.request.side_effect = [{"state": "pending", "attempt_count": 1},
            {"state": "connected", "attempt_count": 1},
            {"structuredContent": {"pages": [{"id": 1, "url": "https://example.com/", "title": "fixture"}]}}]
        with self.assertRaises(BrowserError) as ctx:
            b.list_pages()
        self.assertEqual(ctx.exception.code, "consent_required")
        self.assertEqual(b.list_pages()[0]["id"], 1)
        self.assertIs(b._rpc, rpc)
        self.assertEqual(rpc.request.call_args_list[1].args[1], {"start": False})
        rpc.close.assert_not_called()

    def test_preconfirmation_transport_timeout_latches_no_retries(self):
        b = self.create()
        rpc = self.fake_connection(b)
        rpc.request.side_effect = BrowserError("transport_timeout", "synthetic starting-status timeout")
        for index in range(3):
            with self.assertRaises(BrowserError) as ctx:
                b.list_pages()
            self.assertEqual(ctx.exception.code, "transport_timeout" if index == 0 else "connection_lost")
        self.assertEqual(rpc.request.call_count, 1)

    def test_postdispatch_disconnect_latches_and_preserves_ambiguity(self):
        b = self.create()
        rpc = self.fake_connection(b)
        rpc.request.side_effect = [{"state": "connected", "attempt_count": 1},
                                  BrowserError("connection_lost", "synthetic", ambiguous=True)]
        with self.assertRaises(BrowserError) as ctx:
            b._tool("click", {"pageId": 1, "uid": "1_1"}, mutation=True)
        self.assertEqual(ctx.exception.code, "connection_lost")
        self.assertTrue(ctx.exception.ambiguous)
        self.assertEqual(b._connection_state, "reconnect_required")

    def test_explicit_reconnect_resets_single_attempt_latch(self):
        b = self.create()
        old_rpc = self.fake_connection(b)
        old_rpc.health.return_value = {"state": "ready", "outstanding_request_count": 0,
                                       "late_terminal_notice_pending": False}
        b._connection_state = "reconnect_required"
        b._connection_attempt_count = 1
        b.reconnect()
        old_rpc.close.assert_called_once()
        self.assertEqual(b._connection_state, "idle")
        self.assertEqual(b._connection_attempt_count, 0)


class ConsentGateJavascriptTests(unittest.TestCase):
    def test_actual_helper_gate_with_fake_browser_manager_is_single_flight(self):
        path = Path(__file__).resolve().parents[1] / "browser_workstation" / "backend-entry.mjs"
        source = path.read_text().split("// BEGIN CONSENT_GATE", 1)[1].split("// END CONSENT_GATE", 1)[0]
        test = r'''
const assert = require('node:assert/strict');
(async () => {
  let calls = 0, approve;
  const fakeBrowserManager = {ensureBrowser() { calls++; return new Promise(resolve => { approve = resolve; }); }};
  const gate = new ConsentConnectionGate(fakeBrowserManager.ensureBrowser.bind(fakeBrowserManager));
  assert.deepEqual(gate.status(), {state:'idle', attempt_count:0});
  assert.equal(calls, 0);
  assert.equal(gate.status(true).state, 'pending');
  await Promise.resolve();
  for (let i=0;i<100;i++) { assert.equal(gate.status(i%2===0).state, 'pending'); }
  assert.equal(calls,1);
  await assert.rejects(gate.requireConnected(), /Consent required/);
  let onDisconnect;
  const browser = {connected:true, once(event, fn) { onDisconnect=fn; }};
  approve(browser); await gate.pending;
  assert.equal(await gate.requireConnected(),browser);
  assert.deepEqual(gate.status(),{state:'connected',attempt_count:1});
  browser.connected=false; onDisconnect();
  for (let i=0;i<100;i++) assert.equal(gate.status(true).state,'failed');
  assert.equal(calls,1);
  await assert.rejects(gate.requireConnected(), /Connection lost/);
  let deniedCalls=0;
  const denied=new ConsentConnectionGate(async()=>{deniedCalls++;throw Error('denied');});
  denied.status(true);await denied.pending;
  for(let i=0;i<100;i++) assert.equal(denied.status(true).state,'failed');
  assert.equal(deniedCalls,1);
  console.log('single-flight consent gate passed');
})().catch(error=>{console.error(error);process.exit(1);});
'''
        result = subprocess.run([shutil.which("node"), "-e", source + test], capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("single-flight consent gate passed", result.stdout)


class ProtocolTests(unittest.TestCase):
    # These launch tiny Python protocol fixtures, not Chrome or a real model.
    def make_rpc(self, behavior, timeout=1):
        source = "import sys,json,time\nfor line in sys.stdin:\n r=json.loads(line)\n " + behavior.replace("\n", "\n ")
        return StdioRPC([sys.executable, "-u", "-c", source], timeout=timeout)

    def test_round_trip(self):
        rpc = self.make_rpc("print(json.dumps({'jsonrpc':'2.0','id':r['id'],'result':{'ok':True}}),flush=True)")
        try:
            self.assertEqual(rpc.request("ping"), {"ok": True})
        finally:
            rpc.close()

    def test_timeout_taints_transport_and_never_replays(self):
        rpc = self.make_rpc("time.sleep(2)", timeout=.05)
        try:
            with self.assertRaises(BrowserError) as ctx:
                rpc.request("mutate", mutation=True)
            self.assertEqual(ctx.exception.code, "transport_timeout")
            self.assertTrue(ctx.exception.ambiguous)
            with self.assertRaises(BrowserError) as retry:
                rpc.request("read")
            self.assertEqual(retry.exception.code, "transport_timeout")
        finally:
            rpc.close()

    def test_non_reading_helper_cannot_block_stdin_indefinitely(self):
        rpc = StdioRPC([sys.executable, "-u", "-c", "import time; time.sleep(30)"], timeout=.1)
        started = time.monotonic()
        try:
            with self.assertRaises(BrowserError) as ctx:
                rpc.request("mutate", {"synthetic": "x" * (2 * 1024 * 1024)}, mutation=True)
            self.assertEqual(ctx.exception.code, "transport_write_failed")
            self.assertTrue(ctx.exception.ambiguous)
            self.assertTrue(rpc.tainted)
            self.assertLess(time.monotonic() - started, 3)
        finally:
            rpc.close()

    def test_pure_status_timeout_retains_connection_and_discards_late_reply(self):
        rpc = self.make_rpc("time.sleep(.15)\nprint(json.dumps({'jsonrpc':'2.0','id':r['id'],'result':{'state':'pending','attempt_count':1}}),flush=True)", timeout=1)
        try:
            with self.assertRaises(BrowserError):
                rpc.request("workstation/connection_status", {"start": False}, timeout=.02, preserve_connection_on_timeout=True)
            self.assertFalse(rpc.tainted)
            time.sleep(.2)
            result = rpc.request("workstation/connection_status", {"start": False}, preserve_connection_on_timeout=True)
            self.assertEqual(result["state"], "pending")
        finally:
            rpc.close()

    def test_starting_status_cannot_opt_out_of_transport_taint(self):
        rpc = self.make_rpc("print(json.dumps({'jsonrpc':'2.0','id':r['id'],'result':{}}),flush=True)")
        try:
            with self.assertRaises(BrowserError) as ctx:
                rpc.request("workstation/connection_status", {"start": True}, preserve_connection_on_timeout=True)
            self.assertEqual(ctx.exception.code, "invalid_request")
        finally:
            rpc.close()

    def test_eof_after_mutation_is_unknown(self):
        rpc = self.make_rpc("sys.exit(0)")
        try:
            with self.assertRaises(BrowserError) as ctx:
                rpc.request("mutate", mutation=True)
            self.assertTrue(ctx.exception.ambiguous)
        finally:
            rpc.close()

    def test_malformed_protocol_not_forwarded(self):
        rpc = self.make_rpc("print('not-json',flush=True)")
        try:
            with self.assertRaises(BrowserError):
                rpc.request("read")
            self.assertTrue(rpc.tainted)
        finally:
            rpc.close()


if __name__ == "__main__":
    unittest.main()
