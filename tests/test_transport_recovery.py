"""Real owned protocol subprocess tests; no Chrome, profiles or model calls."""
import json
import subprocess
import sys
import threading
import time
import unittest
from unittest.mock import Mock

from browser_workstation.backend import GoogleBackend, StdioRPC, classify_failure
from browser_workstation.errors import BrowserError


SERVER = r'''
import json,sys,threading,time
lock=threading.Lock()
seen=[]
def handle(r):
 p=r.get('params',{})
 args=p.get('arguments',{})
 delay=args.get('delay',0) if isinstance(args,dict) else 0
 if r['method']=='workstation/connection_status': delay=STATUS_DELAY
 if delay: time.sleep(delay)
 result={'request':r['id'],'seen':list(seen)}
 if r['method']=='workstation/connection_status': result={'state':'connected','attempt_count':1}
 if args.get('deny'): result={'isError':True,'content':[{'type':'text','text':'Access denied: secret-marker https://private.invalid/?token=secret'}]}
 if args.get('lost'): result={'isError':True,'content':[{'type':'text','text':'Connection lost'}]}
 response={'jsonrpc':'2.0','id':r['id'],'result':result}
 with lock:
  print(json.dumps(response),flush=True)
for line in sys.stdin:
 r=json.loads(line)
 if 'id' not in r: continue
 seen.append(r['method']+':'+r.get('params',{}).get('name',''))
 threading.Thread(target=handle,args=(r,),daemon=True).start()
'''


class RealProcessRecoveryTests(unittest.TestCase):
    def rpc(self, *, status_delay=0, read_grace=2, source=None, timeout=1):
        code = source or SERVER.replace("STATUS_DELAY", repr(status_delay))
        rpc = StdioRPC([sys.executable, "-u", "-c", code], timeout=timeout, read_grace=read_grace)
        self.addCleanup(rpc.close)
        if source is None:
            rpc.request("ping")  # Keep process startup outside short read deadlines.
        return rpc

    def read(self, rpc, *, delay=.15, name="take_screenshot", timeout=.02, **arguments):
        return rpc.request("tools/call", {"name": name, "arguments": {"delay": delay, **arguments}}, timeout=timeout)

    def error(self, code, fn):
        with self.assertRaises(BrowserError) as caught:
            fn()
        self.assertEqual(caught.exception.code, code)
        return caught.exception

    def wait_ready(self, rpc):
        until = time.monotonic() + 2
        while rpc.health()["state"] not in {"ready", "fatal"} and time.monotonic() < until:
            time.sleep(.01)
        self.assertEqual(rpc.health()["state"], "ready")

    def test_late_screenshot_response_retains_process_and_allows_fresh_read(self):
        rpc = self.rpc()
        pid = rpc.process.pid
        error = self.error("read_timeout", lambda: self.read(rpc))
        self.assertFalse(error.ambiguous)
        self.assertTrue(error.diagnostics["transport_preserved"])
        self.assertTrue(error.diagnostics["pending_read"])
        self.assertFalse(error.diagnostics["retry_safe"])
        self.assertEqual(rpc.health()["state"], "draining")
        self.assertFalse(rpc.tainted)
        self.wait_ready(rpc)
        result = self.read(rpc, delay=0, name="list_pages", timeout=1)
        self.assertEqual(result["seen"].count("tools/call:take_screenshot"), 1)
        self.assertEqual(result["seen"].count("tools/call:list_pages"), 1)
        self.assertEqual(rpc.health()["late_responses_drained"], 1)
        self.assertEqual(rpc.process.pid, pid)

    def test_pending_snapshot_fences_new_read_identity_and_mutation(self):
        rpc = self.rpc()
        self.error("read_timeout", lambda: self.read(rpc, name="take_snapshot", delay=.25))
        for method, params, mutation in [
            ("tools/call", {"name": "list_pages", "arguments": {}}, False),
            ("workstation/document_identity", {"pageId": 1}, False),
            ("tools/call", {"name": "click", "arguments": {"uid": "1"}}, True),
        ]:
            error = self.error("read_pending", lambda: rpc.request(method, params, mutation=mutation))
            self.assertFalse(error.ambiguous)  # Refused before dispatch, even for mutation.
        self.wait_ready(rpc)
        result = self.read(rpc, delay=0, name="list_pages", timeout=1)
        self.assertNotIn("tools/call:click", result["seen"])
        self.assertNotIn("workstation/document_identity:", result["seen"])

    def test_nonstarting_status_remains_available_while_snapshot_pending(self):
        rpc = self.rpc()
        self.error("read_timeout", lambda: self.read(rpc, delay=.25))
        result = rpc.request("workstation/connection_status", {"start": False}, timeout=.5)
        self.assertEqual(result, {"state": "connected", "attempt_count": 1})
        self.assertEqual(rpc.health()["pending_read_count"], 1)
        self.assertFalse(rpc.tainted)

    def test_hung_read_and_status_bound_retained_entries_and_return_stalled(self):
        rpc = self.rpc(status_delay=30, read_grace=.05)
        self.error("read_timeout", lambda: self.read(rpc, delay=30))
        self.error("read_timeout", lambda: rpc.request("workstation/connection_status", {"start": False}, timeout=.01))
        time.sleep(.06)
        for _ in range(25):
            self.error("read_stalled", lambda: self.read(rpc))
            self.error("read_stalled", lambda: rpc.request("workstation/connection_status", {"start": False}))
        health = rpc.health()
        self.assertEqual(health["state"], "stalled")
        self.assertEqual(health["outstanding_request_count"], 2)
        self.assertEqual(health["pending_read_count"], 2)
        self.assertFalse(rpc.tainted)
        self.assertFalse(health["automatic_reconnect_allowed"])

    def test_stalled_read_can_eventually_drain_without_forced_restart(self):
        rpc = self.rpc(read_grace=.04)
        self.error("read_timeout", lambda: self.read(rpc, delay=.2))
        time.sleep(.05)
        self.assertEqual(rpc.health()["state"], "stalled")
        self.wait_ready(rpc)
        self.assertEqual(rpc.health()["late_responses_drained"], 1)

    def test_optin_retirement_requires_elapsed_grace_and_exact_helper_token(self):
        rpc = self.rpc(read_grace=.08)
        error = self.error("read_timeout", lambda: self.read(rpc, delay=30))
        initial = rpc.health()
        self.assertEqual(error.diagnostics["read_token"], initial["read_token"])
        self.assertFalse(initial["retirement_eligible"])
        self.assertIsNone(initial["retirement_token"])
        self.error("read_retirement_not_permitted", lambda: rpc.retire_stalled_reads("a" * 64))
        self.assertIsNone(rpc.process.poll())
        time.sleep(.09)
        ready = rpc.health()
        self.assertTrue(ready["retirement_eligible"])
        self.assertEqual(ready["read_token"], initial["read_token"])
        self.error("read_retirement_changed", lambda: rpc.retire_stalled_reads("a" * 64))
        self.assertIsNone(rpc.process.poll())
        result = rpc.retire_stalled_reads(ready["retirement_token"])
        self.assertTrue(result["retired_stalled_read"])
        self.assertTrue(result["owned_helper_exit_verified"])
        self.assertEqual(result["previous_read_token"], initial["read_token"])
        self.assertFalse(result["input_replayed"])
        self.assertFalse(result["browser_close_requested"])
        self.assertIsNotNone(rpc.process.poll())

    def test_status_poll_keeps_read_correlation_but_pending_status_changes_retirement_set(self):
        rpc = self.rpc(status_delay=30, read_grace=.04)
        self.error("read_timeout", lambda: self.read(rpc, delay=30))
        time.sleep(.05)
        first = rpc.health()
        self.error("read_timeout", lambda: rpc.request("workstation/connection_status", {"start": False}, timeout=.01))
        self.assertEqual(rpc.health()["read_token"], first["read_token"])
        self.assertFalse(rpc.health()["retirement_eligible"])
        time.sleep(.05)
        second = rpc.health()
        self.assertTrue(second["retirement_eligible"])
        self.assertNotEqual(first["retirement_token"], second["retirement_token"])
        self.error("read_retirement_changed", lambda: rpc.retire_stalled_reads(first["retirement_token"]))
        self.assertIsNone(rpc.process.poll())
        result = rpc.retire_stalled_reads(second["retirement_token"])
        self.assertEqual(result["retired_read_count"], 2)

    def test_retirement_token_cannot_cross_owned_helper_lifetimes(self):
        first, second = self.rpc(read_grace=.03), self.rpc(read_grace=.03)
        for rpc in (first, second):
            self.error("read_timeout", lambda: self.read(rpc, delay=30))
        time.sleep(.04)
        first_token = first.health()["retirement_token"]
        self.assertNotEqual(first_token, second.health()["retirement_token"])
        self.error("read_retirement_changed", lambda: second.retire_stalled_reads(first_token))
        self.assertIsNone(first.process.poll())
        self.assertIsNone(second.process.poll())

    def test_late_completion_or_denial_invalidates_observed_retirement(self):
        for denied in (False, True):
            with self.subTest(denied=denied):
                rpc = self.rpc(read_grace=.03)
                self.error("read_timeout", lambda: self.read(rpc, delay=.15, deny=denied))
                time.sleep(.04)
                token = rpc.health()["retirement_token"]
                self.assertIsNotNone(token)
                self.wait_ready(rpc)
                self.error("access_denied" if denied else "read_retirement_not_permitted",
                           lambda: rpc.retire_stalled_reads(token))
                self.assertIsNone(rpc.process.poll())
                if denied:
                    self.assertTrue(rpc.health()["late_terminal_notice_pending"])

    def test_mutation_or_unknown_pending_method_is_never_retirable(self):
        for mutation, name in ((True, "click"), (False, "unreviewed_read")):
            with self.subTest(mutation=mutation):
                rpc = self.rpc(read_grace=.03)
                self.error("transport_timeout", lambda: rpc.request("tools/call", {
                    "name": name, "arguments": {"delay": 30}}, mutation=mutation, timeout=.02))
                time.sleep(.04)
                self.assertFalse(rpc.health()["retirement_eligible"])
                self.error("read_retirement_not_permitted", lambda: rpc.retire_stalled_reads("a" * 64))
                self.assertIsNone(rpc.process.poll())

    def test_explicit_backend_retirement_starts_replacement_only_after_helper_exit(self):
        rpc = self.rpc(read_grace=.03)
        self.error("read_timeout", lambda: self.read(rpc, delay=30))
        time.sleep(.04)
        status = rpc.health()
        backend = GoogleBackend()
        backend._rpc = rpc
        browser = Mock()
        browser.poll.return_value = None
        backend._browser = browser
        replacements = []
        def start():
            self.assertIsNotNone(rpc.process.poll())
            replacement = self.rpc()
            replacements.append(replacement)
            backend._rpc = replacement
        backend._start = start
        old_epoch = backend.epoch
        result = backend.reconnect(retire_stalled_read=True, expected_read_token=status["retirement_token"])
        self.assertEqual(len(replacements), 1)
        self.assertNotEqual(backend.epoch, old_epoch)
        self.assertTrue(result["owned_helper_exit_verified"])
        self.assertTrue(result["owned_browser_preserved"])
        browser.terminate.assert_not_called()
        browser.kill.assert_not_called()
        fresh = self.read(replacements[0], delay=0, name="list_pages", timeout=1)
        self.assertNotIn("tools/call:take_screenshot", fresh["seen"])

    def test_helper_exit_failure_never_starts_a_replacement(self):
        rpc = self.rpc(read_grace=.03)
        self.error("read_timeout", lambda: self.read(rpc, delay=30))
        time.sleep(.04)
        token = rpc.health()["retirement_token"]
        backend = GoogleBackend()
        backend._rpc = rpc
        backend._start = Mock(side_effect=AssertionError("No replacement without exit proof"))
        terminate = rpc.process.terminate
        rpc.process.terminate = Mock(side_effect=OSError("fixture refusal"))
        try:
            error = self.error("helper_retirement_unconfirmed", lambda: backend.reconnect(
                retire_stalled_read=True, expected_read_token=token))
            self.assertFalse(error.diagnostics["owned_helper_exit_verified"])
            self.assertIsNone(rpc.process.poll())
            self.assertIs(backend._rpc, rpc)
            backend._start.assert_not_called()
            self.assertTrue(rpc.tainted)
        finally:
            rpc.process.terminate = terminate

    def test_replacement_start_failure_retains_verified_retirement_evidence(self):
        rpc = self.rpc(read_grace=.03)
        self.error("read_timeout", lambda: self.read(rpc, delay=30))
        time.sleep(.04)
        status = rpc.health()
        backend = GoogleBackend()
        backend._rpc = rpc
        backend._start = Mock(side_effect=BrowserError("consent_required", "fixture"))
        error = self.error("consent_required", lambda: backend.reconnect(
            retire_stalled_read=True, expected_read_token=status["retirement_token"]))
        self.assertTrue(error.diagnostics["owned_helper_exit_verified"])
        self.assertEqual(error.diagnostics["read_token"], status["read_token"])
        self.assertIsNotNone(rpc.process.poll())
        backend._start.assert_called_once_with()

    def test_ordinary_reconnect_cannot_discard_a_pending_read_or_late_denial(self):
        rpc = self.rpc()
        backend = GoogleBackend()
        backend._rpc = rpc
        backend._start = Mock()
        self.error("read_timeout", lambda: self.read(rpc, delay=.15, deny=True))
        self.error("read_pending", backend.reconnect)
        self.wait_ready(rpc)
        self.error("access_denied", backend.reconnect)
        backend._start.assert_not_called()
        self.assertIsNone(rpc.process.poll())
        self.assertTrue(rpc.health()["late_terminal_notice_pending"])

    def test_quiescent_connection_loss_notice_allows_explicit_reconnect_with_evidence(self):
        rpc = self.rpc()
        self.error("read_timeout", lambda: self.read(rpc, delay=.15, lost=True))
        self.wait_ready(rpc)
        backend = GoogleBackend()
        backend._rpc = rpc
        backend._start = Mock()
        result = backend.reconnect()
        self.assertEqual(result["prior_read_notice"], "CONNECTION_LOST")
        self.assertIsNotNone(rpc.process.poll())
        backend._start.assert_called_once_with()

    def test_late_reply_cannot_be_mistaken_for_concurrent_status_reply(self):
        rpc = self.rpc(status_delay=.3)
        self.error("read_timeout", lambda: self.read(rpc, delay=.1))
        result = rpc.request("workstation/connection_status", {"start": False}, timeout=1)
        self.assertEqual(result["state"], "connected")
        self.assertNotIn("seen", result)
        self.assertEqual(rpc.health()["late_responses_drained"], 1)

    def test_late_denial_exposed_as_code_without_sensitive_content(self):
        rpc = self.rpc()
        self.error("read_timeout", lambda: self.read(rpc, deny=True))
        self.wait_ready(rpc)
        health = rpc.health()
        self.assertEqual(health["last_late_code"], "access_denied")
        self.assertNotIn("secret", json.dumps(health))
        self.assertNotIn("private.invalid", json.dumps(health))
        self.assertTrue(health["late_terminal_notice_pending"])
        rpc.request("workstation/connection_status", {"start": False})
        self.assertTrue(rpc.health()["late_terminal_notice_pending"])
        serial = rpc._serial
        error = self.error("access_denied", lambda: self.read(rpc, delay=0))
        self.assertEqual(error.diagnostics["phase"], "late_read_result")
        self.assertEqual(rpc._serial, serial)
        self.assertFalse(rpc.health()["late_terminal_notice_pending"])

    def test_safe_read_allowlist_is_not_inferred_from_mutation_flag(self):
        for method, params in [
            ("tools/call", {"name": "click", "arguments": {"delay": .2}}),
            ("workstation/connection_status", {"start": True}),
            ("arbitrary/read", {}),
        ]:
            with self.subTest(method=method, params=params):
                rpc = self.rpc(status_delay=.2)
                self.error("invalid_request", lambda: rpc.request(method, params, preserve_connection_on_timeout=True))
                self.assertFalse(rpc.tainted)

    def test_mutation_timeout_taints_and_never_replays(self):
        rpc = self.rpc()
        error = self.error("transport_timeout", lambda: rpc.request("tools/call", {
            "name": "click", "arguments": {"delay": .25}}, mutation=True, timeout=.02))
        self.assertTrue(error.ambiguous)
        self.assertTrue(rpc.tainted)
        self.error("transport_timeout", lambda: self.read(rpc, delay=0))
        self.assertEqual(rpc.health()["failure_code"], "transport_timeout")
        self.assertEqual(rpc._serial, 2)

    def test_unknown_method_read_timeout_is_fatal(self):
        rpc = self.rpc()
        self.error("transport_timeout", lambda: rpc.request("tools/call", {
            "name": "unreviewed_read", "arguments": {"delay": .25}}, timeout=.02))
        self.assertTrue(rpc.tainted)

    def test_eof_during_mutation_is_unknown_not_authentication(self):
        rpc = self.rpc(source="import sys,json\nr=json.loads(input())\nsys.exit(0)")
        error = self.error("connection_lost", lambda: rpc.request("mutate", mutation=True))
        self.assertTrue(error.ambiguous)
        self.assertTrue(rpc.tainted)

    def test_eof_after_timed_out_read_is_fatal(self):
        rpc = self.rpc(source="import sys,json,time\nr=json.loads(input())\ntime.sleep(.2)\nsys.exit(0)")
        self.error("read_timeout", lambda: self.read(rpc))
        until = time.monotonic() + 2
        while not rpc.closed and time.monotonic() < until:
            time.sleep(.01)
        self.assertEqual(rpc.health()["state"], "fatal")
        self.assertEqual(rpc.health()["failure_code"], "connection_lost")

    def test_bad_frames_and_unknown_ids_are_fatal(self):
        cases = ["not-json", '{"jsonrpc":"1.0","id":1,"result":{}}',
                 '{"jsonrpc":"2.0","id":900,"result":{}}',
                 '{"jsonrpc":"2.0","id":1,"error":"bad"}',
                 '{"jsonrpc":"2.0","id":1,"result":{},"error":{"code":1,"message":"bad"}}']
        for frame in cases:
            with self.subTest(frame=frame):
                rpc = self.rpc(source="import sys\ninput()\nprint(" + repr(frame) + ",flush=True)")
                self.error("protocol_error", lambda: rpc.request("read"))
                self.assertTrue(rpc.tainted)

    def test_duplicate_final_reply_is_fatal(self):
        source = "import json,time\nr=json.loads(input())\ns=json.dumps({'jsonrpc':'2.0','id':r['id'],'result':{}})\nprint(s,flush=True)\ntime.sleep(.1)\nprint(s,flush=True)\ntime.sleep(.2)"
        rpc = self.rpc(source=source)
        rpc.request("ping")
        time.sleep(.2)
        self.assertEqual(rpc.health()["failure_code"], "protocol_error")

    def test_blocked_write_is_fatal_and_bounded(self):
        rpc = self.rpc(source="import time;time.sleep(30)", timeout=.1)
        before = time.monotonic()
        error = self.error("transport_write_failed", lambda: rpc.request("mutate", {"body": "x" * (2 * 1024 * 1024)}, mutation=True))
        self.assertLess(time.monotonic() - before, 3)
        self.assertTrue(error.ambiguous)
        self.assertTrue(rpc.tainted)
        self.assertEqual(error.diagnostics["phase"], "write")

    def test_status_timeout_does_not_accumulate_an_unbounded_request_ledger(self):
        rpc = self.rpc(status_delay=30)
        self.error("read_timeout", lambda: rpc.request("workstation/connection_status", {"start": False}, timeout=.01))
        for _ in range(100):
            self.error("read_pending", lambda: rpc.request("workstation/connection_status", {"start": False}, timeout=.01))
        self.assertEqual(rpc.health()["outstanding_request_count"], 1)
        self.assertEqual(rpc._serial, 2)

    def test_health_never_sends_a_request(self):
        rpc = self.rpc()
        for _ in range(100):
            self.assertEqual(rpc.health()["state"], "ready")
        self.assertEqual(rpc._serial, 1)

    def test_enrolled_backend_read_deadline_preserves_gate_helper_and_epoch(self):
        # Real protocol subprocess; simulated enrollment, no Chrome or profile.
        rpc = self.rpc()
        rpc.timeout = .03
        backend = GoogleBackend()
        backend.mode = "enrolled"
        backend._rpc = rpc
        backend._connection_state = "connected"
        backend._connection_attempt_count = 1
        backend._read_enrollment = Mock(return_value=({}, backend._enrollment_digest))
        backend._launch_browser = Mock(side_effect=AssertionError("Must never launch Chrome"))
        epoch, pid = backend.epoch, rpc.process.pid
        self.error("read_timeout", lambda: backend._tool("take_screenshot", {"delay": .15}))
        status = backend.connection_status()
        self.assertEqual(status["transport"], "connected")
        self.assertEqual(status["browser_connection"], "connected")
        self.assertEqual(status["read_recovery"]["state"], "draining")
        self.assertEqual(backend.epoch, epoch)
        self.wait_ready(rpc)
        result = backend._tool("list_pages", {})
        self.assertEqual(result["seen"].count("tools/call:take_screenshot"), 1)
        self.assertEqual(rpc.process.pid, pid)
        backend._launch_browser.assert_not_called()

    def test_repeated_backend_status_does_not_manufacture_young_gate_handlers(self):
        # Real subprocess: its first enrollment gate responds, then screenshot
        # hangs while subsequent gate polls would return just after deadline.
        # Repeated new polls used to keep adding younger pending status calls.
        source = SERVER.replace("delay=STATUS_DELAY", "delay=.04 if any('take_screenshot' in item for item in seen) else 0")
        rpc = self.rpc(source=source, read_grace=.08)
        rpc.request("ping")
        rpc.timeout = .02
        backend = GoogleBackend()
        backend.timeout = .02
        backend.mode = "enrolled"
        backend._rpc = rpc
        backend._connection_state = "connected"
        backend._connection_attempt_count = 1
        backend._read_enrollment = Mock(return_value=({}, backend._enrollment_digest))
        backend._launch_browser = Mock(side_effect=AssertionError("Must not launch Chrome"))
        failure = self.error("read_timeout", lambda: backend._tool("take_screenshot", {"delay": 30}))
        serial, epoch, pid = rpc._serial, backend.epoch, rpc.process.pid
        snapshots = []
        for _ in range(7):
            current = backend.connection_status()
            snapshots.append(current)
            self.assertFalse(current["connection_gate"]["fresh"])
            self.assertTrue(current["connection_gate"]["deferred_for_pending_handler"])
            self.assertEqual(current["read_recovery"]["outstanding_request_count"], 1)
            self.assertEqual(current["read_recovery"]["read_token"], failure.diagnostics["read_token"])
            self.assertEqual(rpc._serial, serial)
            time.sleep(.025)
        final = snapshots[-1]["read_recovery"]
        self.assertEqual(final["state"], "stalled")
        self.assertTrue(final["retirement_eligible"])
        self.assertIsNotNone(final["retirement_token"])
        self.assertEqual(backend.epoch, epoch)
        self.assertEqual(rpc.process.pid, pid)
        backend._launch_browser.assert_not_called()
        backend._start = Mock()
        retired = backend.reconnect(retire_stalled_read=True, expected_read_token=final["retirement_token"])
        self.assertTrue(retired["owned_helper_exit_verified"])
        self.assertIsNotNone(rpc.process.poll())

    def test_request_wait_race_is_serialized_with_reader(self):
        rpc = self.rpc()
        for _ in range(30):
            try:
                self.read(rpc, delay=.004, timeout=.004)
            except BrowserError as error:
                self.assertEqual(error.code, "read_timeout")
                self.wait_ready(rpc)
            self.assertFalse(rpc.tainted)
        self.assertEqual(rpc.health()["state"], "ready")


class ErrorClassificationTests(unittest.TestCase):
    def test_connection_consent_dialog_and_authentication_are_distinct(self):
        cases = {"Open dialog: confirm": "dialog_open", "Consent required": "consent_required",
                 "Connection lost": "connection_lost", "Authentication required": "authentication_required",
                 "Access denied": "access_denied"}
        for text, code in cases.items():
            with self.subTest(text=text):
                self.assertEqual(classify_failure(text, False).code, code)

    def test_page_dialog_content_cannot_masquerade_as_transport_denial(self):
        self.assertEqual(classify_failure("A dialog is open (confirm: Access denied)", True).code, "dialog_open")


if __name__ == "__main__":
    unittest.main()
