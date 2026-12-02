"""Pending-helper cancellation using controlled process/RPC fixtures only."""
from copy import deepcopy
import subprocess
import sys
import threading
import unittest
from unittest.mock import Mock

from browser_workstation.backend import GoogleBackend, StdioRPC
from browser_workstation.errors import BrowserError


HELPER = "11111111-1111-4111-8111-111111111111"
ATTEMPT = "22222222-2222-4222-8222-222222222222"
OTHER = "33333333-3333-4333-8333-333333333333"
REQUEST = "fixture-cancel-1"


def gate(state="pending", *, late="none", subtype=None):
    reserved = state == "cancellation_reserved"
    result = {"state": state, "attempt_count": 1, "attempt": {
        "helper_instance": HELPER, "attempt_id": ATTEMPT,
        "settled": late != "none" if reserved else state == "connected",
        "outcome": state, "terminal_source": "explicit_cancel_request" if reserved else
            "connect_promise_resolved" if state == "connected" else "none", "transport_code": None}}
    if reserved:
        result["cancellation"] = {"request_id": REQUEST, "late_outcome": late, "late_failure_subtype": subtype}
    return result


def ack(code="CANCELLATION_RESERVED"):
    accepted = code == "CANCELLATION_RESERVED"
    return {"ok": accepted, "code": code, "helper_instance": HELPER, "attempt_id": ATTEMPT,
            "request_id": REQUEST, "cancellation_reserved": accepted, "helper_exit_required": accepted,
            "connection_promise_cancelled": False, "browser_close_requested": False, "replacement_started": False}


class ControlledProcess:
    """No subprocess is launched; mimic only a retained Popen's relevant API."""
    def __init__(self):
        self.pid = 17001
        self.exit_code = None
        self.terminate_count = 0
        self.kill_count = 0
        self.refuse_exit = False
        self.stdin, self.stdout = Mock(), Mock()

    def poll(self):
        return self.exit_code

    def terminate(self):
        self.terminate_count += 1
        if not self.refuse_exit:
            self.exit_code = 0

    def kill(self):
        self.kill_count += 1
        if not self.refuse_exit:
            self.exit_code = 0

    def wait(self, timeout):
        if self.exit_code is None:
            raise subprocess.TimeoutExpired("controlled-helper", timeout)
        return self.exit_code


def fixture():
    backend = GoogleBackend()
    backend.mode = "enrolled"
    backend._read_enrollment = Mock(return_value=({}, None))
    backend._launch_browser = Mock()
    backend._close_owned_browser = Mock()
    backend._record_connection_gate(gate())
    rpc = StdioRPC.__new__(StdioRPC)
    rpc.process = rpc._owned_process = ControlledProcess()
    rpc._owned_pid = rpc.process.pid
    rpc._lock = threading.RLock()
    rpc._pending, rpc._unsettled = {}, {}
    rpc._active_callers = 0
    rpc._retiring = rpc.closed = rpc.tainted = False
    rpc._late_terminal_notice = rpc._last_late_code = rpc._failure_code = None
    rpc._reader = Mock()
    rpc._reader.is_alive.return_value = False
    rpc.request = Mock(side_effect=[gate(), ack(), gate("cancellation_reserved")])
    rpc.health = Mock(return_value={"state": "ready", "pending_read_count": 0,
        "outstanding_request_count": 0, "active_caller_count": 0, "unsettled_dispatch_count": 0,
        "late_terminal_notice_pending": False})
    rpc.close = Mock()
    backend._rpc = rpc
    return backend, rpc, rpc.process


class PendingConnectionCancellationTests(unittest.TestCase):
    def cancel(self, backend, **overrides):
        return backend.cancel_pending_connection(**{
            "expected_helper_instance": HELPER, "expected_attempt_id": ATTEMPT,
            "request_id": REQUEST, **overrides})

    def assert_rejected(self, backend, code, **overrides):
        with self.assertRaises(BrowserError) as caught:
            self.cancel(backend, **overrides)
        self.assertEqual(caught.exception.code, code)
        return caught.exception

    def assert_no_process_action(self, backend, rpc, process):
        self.assertEqual(process.terminate_count, 0)
        self.assertEqual(process.kill_count, 0)
        rpc.close.assert_not_called()
        backend._launch_browser.assert_not_called()
        backend._close_owned_browser.assert_not_called()

    def test_exact_pending_helper_requires_reservation_exit_and_reader_drain(self):
        backend, rpc, process = fixture()
        result = self.cancel(backend)
        self.assertTrue(result["ok"])
        self.assertEqual(result["state"], "canceled")
        self.assertTrue(result["owned_helper_exit_verified"])
        self.assertTrue(result["reader_drained"])
        self.assertEqual((result["helper_instance"], result["attempt_id"], result["request_id"]), (HELPER, ATTEMPT, REQUEST))
        for field in ("consent_granted", "replacement_started", "browser_close_requested", "connection_promise_cancelled"):
            self.assertFalse(result[field])
        self.assertEqual(process.terminate_count, 1)
        self.assertEqual(process.kill_count, 0)
        rpc._reader.join.assert_called_once_with(timeout=3)
        process.stdin.close.assert_called_once()
        process.stdout.close.assert_called_once()
        rpc.close.assert_not_called()
        backend._launch_browser.assert_not_called()
        backend._close_owned_browser.assert_not_called()
        self.assertIs(backend._rpc, rpc)
        self.assertEqual(backend._connection_state, "canceled")
        self.assertEqual([call.args[0] for call in rpc.request.call_args_list],
                         ["workstation/connection_status", "workstation/cancel_connection", "workstation/connection_status"])
        self.assertEqual(rpc.request.call_args_list[0].args[1], {"start": False})
        self.assertEqual(rpc.request.call_args_list[2].args[1], {"start": False})

    def test_identical_request_returns_immutable_proof_without_rpc_or_second_termination(self):
        backend, rpc, process = fixture()
        first = self.cancel(backend)
        expected = deepcopy(first)
        first["state"] = "caller-edited"
        second = self.cancel(backend)
        self.assertEqual(second, expected)
        self.assertEqual(rpc.request.call_count, 3)
        self.assertEqual(process.terminate_count, 1)
        self.assert_rejected(backend, "request_id_conflict", expected_attempt_id=OTHER)
        self.assertEqual(rpc.request.call_count, 3)

    def test_canceled_status_is_not_reclassified_as_failed_transport_or_restarted(self):
        backend, rpc, process = fixture()
        self.cancel(backend)
        status = backend.connection_status()
        self.assertEqual(status["browser_connection"], "canceled")
        self.assertEqual(status["connection_gate"]["state"], "canceled")
        self.assertEqual(rpc.request.call_count, 3)
        with self.assertRaises(BrowserError) as caught:
            backend._start()
        self.assertEqual(caught.exception.code, "connection_canceled")
        backend._launch_browser.assert_not_called()
        self.assertEqual(process.terminate_count, 1)

    def test_invalid_or_missing_identity_rejected_without_rpc(self):
        for fields in ({"request_id": "label with spaces"}, {"expected_helper_instance": "not-a-uuid"},
                       {"expected_attempt_id": None}, {"request_id": "x" * 129}):
            with self.subTest(fields=fields):
                backend, rpc, process = fixture()
                self.assert_rejected(backend, "invalid_argument", **fields)
                rpc.request.assert_not_called()
                self.assert_no_process_action(backend, rpc, process)

    def test_quiet_rpc_required_before_any_status_or_reservation(self):
        scenarios = [("_pending", {1: {}}), ("_unsettled", {2: {}}), ("_active_callers", 1),
                     ("closed", True), ("tainted", True), ("_retiring", True)]
        for field, value in scenarios:
            with self.subTest(field=field):
                backend, rpc, process = fixture()
                setattr(rpc, field, value)
                code = "connection_cancel_busy" if field in {"_pending", "_unsettled", "_active_callers"} else "connection_cancel_unavailable"
                self.assert_rejected(backend, code)
                rpc.request.assert_not_called()
                self.assert_no_process_action(backend, rpc, process)

    def test_late_stops_are_preserved_without_dispatch(self):
        for code in ("access_denied", "authentication_required", "consent_required", "dialog_open", "connection_lost"):
            with self.subTest(code=code):
                backend, rpc, process = fixture()
                rpc._late_terminal_notice = code
                self.assert_rejected(backend, code)
                self.assertEqual(rpc._late_terminal_notice, code)
                rpc.request.assert_not_called()
                self.assert_no_process_action(backend, rpc, process)

    def test_already_observed_protected_late_code_cannot_be_erased(self):
        backend, rpc, process = fixture()
        rpc._last_late_code = "access_denied"
        self.assert_rejected(backend, "access_denied")
        rpc.request.assert_not_called()
        self.assert_no_process_action(backend, rpc, process)

    def test_exact_retained_popen_required_not_only_numeric_pid(self):
        backend, rpc, process = fixture()
        replacement = ControlledProcess()
        self.assertEqual(replacement.pid, process.pid)
        rpc.process = replacement
        self.assert_rejected(backend, "helper_identity_changed")
        self.assertEqual(replacement.terminate_count, 0)
        self.assert_no_process_action(backend, rpc, process)

    def test_changed_fresh_attempt_is_rejected_atomically(self):
        backend, rpc, process = fixture()
        changed = gate()
        changed["attempt"]["attempt_id"] = OTHER
        rpc.request.side_effect = [changed]
        before = deepcopy(backend._connection_attempt)
        self.assert_rejected(backend, "protocol_error")
        self.assertEqual(backend._connection_attempt, before)
        self.assert_no_process_action(backend, rpc, process)

    def test_fresh_connected_state_cannot_be_canceled(self):
        backend, rpc, process = fixture()
        rpc.request.side_effect = [gate("connected")]
        self.assert_rejected(backend, "cancel_not_pending")
        self.assertEqual(rpc.request.call_count, 1)
        self.assertEqual(backend._connection_state, "connected")
        self.assert_no_process_action(backend, rpc, process)

    def test_helper_connected_race_rejects_reservation_without_host_termination(self):
        backend, rpc, process = fixture()
        rpc.request.side_effect = [gate(), ack("CANCEL_NOT_PENDING")]
        self.assert_rejected(backend, "cancel_not_pending")
        self.assertEqual(rpc.request.call_count, 2)
        self.assert_no_process_action(backend, rpc, process)

    def test_helper_protected_race_rejects_reservation_without_host_termination(self):
        backend, rpc, process = fixture()
        rpc.request.side_effect = [gate(), ack("CANCEL_PROTECTED_STOP")]
        self.assert_rejected(backend, "access_denied")
        self.assert_no_process_action(backend, rpc, process)

    def test_reservation_ack_is_not_sufficient_exit_or_cancel_proof(self):
        backend, rpc, process = fixture()
        rpc.request.side_effect = [gate(), ack(), gate()]
        self.assert_rejected(backend, "cancel_not_reserved")
        self.assertNotEqual(backend._connection_state, "canceled")
        self.assert_no_process_action(backend, rpc, process)

    def test_malformed_ack_cannot_authorize_termination(self):
        for field, value in (("helper_instance", OTHER), ("request_id", "other-request"),
                             ("helper_exit_required", False), ("connection_promise_cancelled", True),
                             ("replacement_started", True), ("extra", "private-value")):
            with self.subTest(field=field):
                backend, rpc, process = fixture()
                wrong = ack()
                wrong[field] = value
                rpc.request.side_effect = [gate(), wrong]
                expected = "attempt_identity_changed" if field == "helper_instance" else "protocol_error"
                self.assert_rejected(backend, expected)
                self.assert_no_process_action(backend, rpc, process)

    def test_late_protected_helper_outcome_blocks_without_erasing_reservation(self):
        for subtype in ("explicit_denial", "authentication_required", "consent_required", "dialog_open"):
            with self.subTest(subtype=subtype):
                backend, rpc, process = fixture()
                rpc.request.side_effect = [gate(), ack(), gate("cancellation_reserved", late="rejected", subtype=subtype)]
                self.assert_rejected(backend, "access_denied")
                self.assertEqual(backend._connection_cancellation["late_failure_subtype"], subtype)
                self.assertEqual(backend._connection_state, "cancellation_reserved")
                self.assert_no_process_action(backend, rpc, process)

    def test_late_nonprotected_settlement_still_requires_owned_exit(self):
        for late, subtype in (("not_started", None), ("detach_pending", None), ("detached", None),
                              ("detach_failed", "connection_failed"), ("rejected", "endpoint_unavailable")):
            with self.subTest(late=late):
                backend, rpc, process = fixture()
                rpc.request.side_effect = [gate(), ack(), gate("cancellation_reserved", late=late, subtype=subtype)]
                self.assertEqual(self.cancel(backend)["state"], "canceled")
                self.assertEqual(process.terminate_count, 1)
                self.assertEqual(backend._connection_cancellation["late_outcome"], late)

    def test_dispatch_race_after_final_status_blocks_termination(self):
        backend, rpc, process = fixture()
        responses = iter([gate(), ack(), gate("cancellation_reserved")])
        def reply(*args, **kwargs):
            result = next(responses)
            if result.get("state") == "cancellation_reserved":
                rpc._unsettled[123] = {"kind": None}
            return result
        rpc.request.side_effect = reply
        self.assert_rejected(backend, "connection_cancel_busy")
        self.assertIn(123, rpc._unsettled)
        self.assert_no_process_action(backend, rpc, process)

    def test_helper_exit_failure_preserves_reserved_state_and_duplicate_error(self):
        backend, rpc, process = fixture()
        process.refuse_exit = True
        first = self.assert_rejected(backend, "helper_retirement_unconfirmed")
        self.assertTrue(first.ambiguous)
        self.assertFalse(first.diagnostics["owned_helper_exit_verified"])
        self.assertEqual(backend._connection_state, "cancellation_reserved")
        self.assertEqual((process.terminate_count, process.kill_count), (1, 1))
        self.assert_rejected(backend, "helper_retirement_unconfirmed")
        self.assertEqual((process.terminate_count, process.kill_count), (1, 1))
        self.assertEqual(rpc.request.call_count, 3)

    def test_reader_must_drain_and_stdout_stays_open_when_it_does_not(self):
        backend, rpc, process = fixture()
        rpc._reader.is_alive.return_value = True
        self.assert_rejected(backend, "helper_drain_unconfirmed")
        self.assertEqual(process.poll(), 0)
        self.assertEqual(backend._connection_state, "cancellation_reserved")
        process.stdout.close.assert_not_called()

    def test_final_reader_protected_response_blocks_canceled_result(self):
        backend, rpc, process = fixture()
        def late_stop(**kwargs):
            rpc._late_terminal_notice = "access_denied"
        rpc._reader.join.side_effect = late_stop
        error = self.assert_rejected(backend, "access_denied")
        self.assertTrue(error.ambiguous)
        self.assertTrue(error.diagnostics["owned_helper_exit_verified"])
        self.assertEqual(backend._connection_state, "cancellation_reserved")
        self.assertEqual(rpc._late_terminal_notice, "access_denied")
        process.stdout.close.assert_not_called()

    def test_final_reader_protocol_fault_cannot_be_claimed_clean_drain(self):
        backend, rpc, process = fixture()
        def corrupt(**kwargs):
            rpc.tainted = True
        rpc._reader.join.side_effect = corrupt
        self.assert_rejected(backend, "helper_drain_unconfirmed")
        self.assertEqual(backend._connection_state, "cancellation_reserved")

    def test_atomic_cancellation_metadata_validation_keeps_prior_evidence(self):
        invalid = []
        for field, value in (("request_id", "contains spaces"), ("late_outcome", []),
                             ("late_failure_subtype", "raw-private-error"), ("extra", "raw")):
            item = gate("cancellation_reserved")
            item["cancellation"][field] = value
            invalid.append(item)
        wrong = gate("cancellation_reserved")
        wrong["attempt"]["settled"] = True
        invalid.append(wrong)
        missing = gate("cancellation_reserved")
        missing.pop("attempt")
        invalid.append(missing)
        for item in invalid:
            with self.subTest(item=item):
                backend, rpc, process = fixture()
                before = deepcopy((backend._connection_state, backend._connection_attempt,
                                   backend._connection_failure, backend._connection_cancellation))
                with self.assertRaises(BrowserError) as error:
                    backend._record_connection_gate(item)
                self.assertEqual(error.exception.code, "protocol_error")
                self.assertEqual((backend._connection_state, backend._connection_attempt,
                                 backend._connection_failure, backend._connection_cancellation), before)

    def test_late_protected_cancellation_metadata_cannot_be_erased(self):
        backend, rpc, process = fixture()
        accepted = gate("cancellation_reserved", late="rejected", subtype="explicit_denial")
        backend._record_connection_gate(accepted)
        for fresh in (gate("cancellation_reserved"), gate("connected"), gate("cancellation_reserved", late="detached")):
            with self.subTest(fresh=fresh):
                with self.assertRaises(BrowserError):
                    backend._record_connection_gate(fresh)
                self.assertEqual(backend._connection_cancellation, accepted["cancellation"])

    def test_status_during_cancel_is_nonstarting_and_defers_rpc(self):
        backend, rpc, process = fixture()
        backend._connection_cancel_in_progress = True
        status = backend.connection_status()
        self.assertTrue(status["connection_gate"]["deferred_for_pending_handler"])
        rpc.request.assert_not_called()
        self.assert_no_process_action(backend, rpc, process)

    def test_actual_owned_stdio_helper_exits_and_drains_without_touching_second_helper(self):
        # Two disposable Python JSON-RPC fixtures, not Chrome or autoConnect.
        # This executes StdioRPC's real reader thread and Popen-handle shutdown.
        program = "\n".join([
            "import json,sys",
            "pending=" + repr(gate()),
            "reserved=" + repr(gate("cancellation_reserved")),
            "ack=" + repr(ack()),
            "is_reserved=False",
            "for line in sys.stdin:",
            " request=json.loads(line)",
            " method=request['method']",
            " if method=='workstation/connection_status' and request['params']=={'start':False}:",
            "  result=reserved if is_reserved else pending",
            " elif method=='workstation/cancel_connection' and request['params']==" + repr({
                "expected_helper_instance": HELPER, "expected_attempt_id": ATTEMPT, "request_id": REQUEST}) + ":",
            "  is_reserved=True",
            "  result=ack",
            " else:",
            "  result={'isError':True,'content':[{'type':'text','text':'Unexpected fixture operation'}]}",
            " print(json.dumps({'jsonrpc':'2.0','id':request['id'],'result':result}),flush=True)",
        ])
        spawned = []
        def start_fixture(*args, **kwargs):
            process = subprocess.Popen(*args, **kwargs)
            spawned.append(process)
            return process
        target = StdioRPC([sys.executable, "-u", "-c", program], timeout=2, process_factory=start_fixture)
        unrelated = None
        try:
            unrelated = StdioRPC([sys.executable, "-u", "-c", program], timeout=2, process_factory=start_fixture)
            backend = GoogleBackend()
            backend.mode = "enrolled"
            backend._rpc = target
            backend._launch_browser = Mock()
            backend._record_connection_gate(gate())
            self.assertIsNone(unrelated.process.poll())
            result = self.cancel(backend)
            self.assertEqual(result["state"], "canceled")
            self.assertTrue(result["owned_helper_exit_verified"])
            self.assertTrue(result["reader_drained"])
            self.assertIs(target.process, target._owned_process)
            self.assertIsNotNone(target.process.poll())
            self.assertEqual(result["helper_exit_code"], target.process.returncode)
            self.assertFalse(target._reader.is_alive())
            self.assertTrue(target.process.stdin.closed)
            self.assertTrue(target.process.stdout.closed)
            self.assertEqual(target._pending, {})
            self.assertEqual(target._unsettled, {})
            self.assertEqual(target._active_callers, 0)
            self.assertEqual(len(spawned), 2)
            self.assertIsNone(unrelated.process.poll())
            self.assertEqual(unrelated.request("workstation/connection_status", {"start": False}), gate())
            self.assertEqual(self.cancel(backend), result)
            self.assertEqual(len(spawned), 2)
            backend._launch_browser.assert_not_called()
            self.assertFalse(result["replacement_started"])
            self.assertFalse(result["browser_close_requested"])
        finally:
            target.close()
            if unrelated is not None:
                unrelated.close()


if __name__ == "__main__":
    unittest.main()
