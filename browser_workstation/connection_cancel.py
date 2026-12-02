"""Explicit cancellation of one pending, owned helper connection attempt.

This module never addresses Chrome or a process by an external PID. A helper
reservation fences its connection attempt; only retained-Popen exit and reader
drain establish cancellation. No new helper, credential, or consent is created.
"""
from copy import deepcopy
import re
import subprocess

from .errors import BrowserError


_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_REQUEST = re.compile(r"[A-Za-z0-9_.:-]{1,128}")
_PROTECTED = {"explicit_denial", "access_denied", "authentication_required", "consent_required", "dialog_open"}
_LATE = {"none", "not_started", "detach_pending", "detached", "detach_failed", "rejected"}
_FAILURES = {"explicit_denial", "authentication_required", "consent_required", "dialog_open",
             "connection_timeout", "endpoint_unavailable", "transport_disconnected", "connection_failed"}


def _error(code, reason, *, ambiguous=False, proof=None):
    error = BrowserError(code, "The exact pending connection was not verified canceled. Inspect current evidence; no replacement was started.", ambiguous=ambiguous)
    error.diagnostics = {"phase": "connection_cancel", "reason": reason}
    if proof is not None:
        error.diagnostics["owned_helper_exit_verified"] = proof is True
    return error


def validate_cancellation_metadata(value):
    """Validate before the backend atomically replaces accepted gate evidence."""
    if (not isinstance(value, dict) or set(value) != {"request_id", "late_outcome", "late_failure_subtype"}
            or not isinstance(value.get("request_id"), str) or not _REQUEST.fullmatch(value["request_id"])
            or not isinstance(value.get("late_outcome"), str) or value["late_outcome"] not in _LATE
            or value.get("late_failure_subtype") is not None and
                (not isinstance(value["late_failure_subtype"], str) or value["late_failure_subtype"] not in _FAILURES)):
        raise _error("protocol_error", "invalid_cancellation_metadata")
    failed = value["late_outcome"] in {"detach_failed", "rejected"}
    if failed != (value["late_failure_subtype"] is not None):
        raise _error("protocol_error", "contradictory_cancellation_metadata")
    return dict(value)


def _quiet_locked(rpc, process, *, allow_exited=False):
    """Call under the RPC lock; exact retained handle and all dispatches matter."""
    if rpc.process is not process or rpc._owned_process is not process or process.pid != rpc._owned_pid:
        raise _error("helper_identity_changed", "owned_helper_identity_changed")
    if rpc._late_terminal_notice is not None or rpc._last_late_code in _PROTECTED:
        code = rpc._late_terminal_notice or rpc._last_late_code
        raise _error(code, "late_stop_preserved")
    if rpc._pending or rpc._unsettled or rpc._active_callers:
        raise _error("connection_cancel_busy", "pending_or_unsettled_dispatch")
    if rpc._retiring or rpc.closed or rpc.tainted:
        raise _error("connection_cancel_unavailable", "helper_not_quiet_and_live")
    if not allow_exited and process.poll() is not None:
        raise _error("connection_cancel_unavailable", "owned_helper_already_exited")


def _check_gate(backend, expected_helper, expected_attempt, *, reserved_request=None):
    attempt = backend._connection_attempt
    if not isinstance(attempt, dict) or attempt["helper_instance"] != expected_helper or attempt["attempt_id"] != expected_attempt:
        raise _error("attempt_identity_changed", "connection_attempt_identity_changed")
    if (backend._connection_failure or {}).get("subtype") in _PROTECTED:
        raise _error("access_denied", "protected_connection_stop")
    if reserved_request is None:
        if backend._connection_state != "awaiting_authorization" or attempt["outcome"] != "pending" or attempt["settled"] is not False:
            raise _error("cancel_not_pending", "connection_attempt_no_longer_pending")
        return
    if backend._connection_state != "cancellation_reserved" or attempt["outcome"] != "cancellation_reserved":
        raise _error("cancel_not_reserved", "connection_reservation_not_verified", ambiguous=True)
    reservation = backend._connection_cancellation
    if not isinstance(reservation, dict) or reservation["request_id"] != reserved_request:
        raise _error("cancel_request_conflict", "connection_reservation_request_changed", ambiguous=True)
    if reservation["late_failure_subtype"] in _PROTECTED:
        raise _error("access_denied", "late_protected_connection_stop", ambiguous=True)


def _validate_ack(value, expected_helper, expected_attempt, request_id):
    keys = {"ok", "code", "helper_instance", "attempt_id", "request_id", "cancellation_reserved",
            "helper_exit_required", "connection_promise_cancelled", "browser_close_requested", "replacement_started"}
    codes = {"CANCELLATION_RESERVED", "ATTEMPT_IDENTITY_CHANGED", "CANCEL_NOT_PENDING",
             "CANCEL_PROTECTED_STOP", "CANCEL_REQUEST_CONFLICT", "NOT_APPLICABLE"}
    if (not isinstance(value, dict) or set(value) != keys or not isinstance(value.get("code"), str)
            or value["code"] not in codes or value.get("request_id") != request_id
            or any(type(value.get(field)) is not bool for field in
                ("ok", "cancellation_reserved", "helper_exit_required", "connection_promise_cancelled", "browser_close_requested", "replacement_started"))
            or any(value[field] for field in ("connection_promise_cancelled", "browser_close_requested", "replacement_started"))
            or any(value.get(field) is not None and (not isinstance(value[field], str) or not _UUID.fullmatch(value[field]))
                for field in ("helper_instance", "attempt_id"))):
        raise _error("protocol_error", "invalid_cancellation_ack", ambiguous=True)
    accepted = value["code"] == "CANCELLATION_RESERVED"
    if any(value[field] != accepted for field in ("ok", "cancellation_reserved", "helper_exit_required")):
        raise _error("protocol_error", "contradictory_cancellation_ack", ambiguous=True)
    if not accepted:
        code = "access_denied" if value["code"] == "CANCEL_PROTECTED_STOP" else value["code"].lower()
        raise _error(code, "helper_" + value["code"].lower())
    if value["helper_instance"] != expected_helper or value["attempt_id"] != expected_attempt:
        raise _error("attempt_identity_changed", "cancellation_ack_identity_changed", ambiguous=True)


def _retire_reserved_helper(rpc, process):
    with rpc._lock:
        _quiet_locked(rpc, process)
        # Mark closed under the same lock as request registration. A queued
        # writer cannot target this helper after the identity/quiet check.
        rpc._retiring = True
        rpc.closed = True
        try:
            process.terminate()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=3)
            exit_code = process.poll()
        except (OSError, subprocess.TimeoutExpired):
            exit_code = process.poll()
        if exit_code is None:
            rpc.tainted = True
            rpc._failure_code = "helper_retirement_unconfirmed"
            raise _error("helper_retirement_unconfirmed", "owned_helper_exit_unconfirmed", ambiguous=True, proof=False)
        rpc._failure_code = "canceled_pending_connection"
    proof = {"owned_helper_exit_verified": True, "helper_exit_code": exit_code,
             "browser_close_requested": False, "replacement_started": False}
    # Reuse the transport's final-drain rule so a reader already holding a
    # protected reply cannot be hidden by helper exit or pipe closure.
    try:
        rpc._finish_retirement(proof)
    except BrowserError as error:
        error.ambiguous = True
        raise
    with rpc._lock:
        if rpc._reader.is_alive() or rpc._pending or rpc._unsettled or rpc._active_callers or rpc.tainted:
            raise _error("helper_drain_unconfirmed", "helper_final_dispatches_not_drained", ambiguous=True, proof=True)
        if rpc._late_terminal_notice not in {None, "connection_lost"} or rpc._last_late_code in _PROTECTED:
            raise _error(rpc._late_terminal_notice or rpc._last_late_code, "late_stop_preserved_after_exit", ambiguous=True, proof=True)
        if rpc.process is not process or rpc._owned_process is not process or process.pid != rpc._owned_pid or process.poll() is None:
            raise _error("helper_identity_changed", "owned_helper_exit_identity_changed", ambiguous=True, proof=True)
    return proof


def cancel_pending_connection(backend, *, expected_helper_instance, expected_attempt_id, request_id):
    """Called under backend._lock. No entry point accepts a PID or starts work."""
    if (not isinstance(expected_helper_instance, str) or not _UUID.fullmatch(expected_helper_instance)
            or not isinstance(expected_attempt_id, str) or not _UUID.fullmatch(expected_attempt_id)
            or not isinstance(request_id, str) or not _REQUEST.fullmatch(request_id)):
        raise _error("invalid_argument", "invalid_connection_cancellation_identity")
    binding = (expected_helper_instance, expected_attempt_id)
    receipts = backend._connection_cancel_receipts
    previous = receipts.get(request_id)
    if previous is not None:
        if previous["binding"] != binding:
            raise _error("request_id_conflict", "cancellation_request_identity_conflict")
        if previous.get("result") is not None:
            return deepcopy(previous["result"])
        error = previous.get("error")
        if error is not None:
            repeated = BrowserError(error["code"], error["message"], ambiguous=error["ambiguous"])
            repeated.diagnostics = dict(error["diagnostics"])
            raise repeated
        raise _error("connection_cancel_pending", "cancellation_result_unconfirmed", ambiguous=True)
    if len(receipts) >= 128:
        raise _error("connection_cancel_capacity", "cancellation_receipt_capacity")
    if backend.mode != "enrolled" or backend._rpc is None:
        raise _error("cancel_not_pending", "no_existing_enrolled_helper")
    rpc, process = backend._rpc, backend._rpc.process
    with rpc._lock:
        _quiet_locked(rpc, process)
    backend._connection_cancel_in_progress = True
    receipt = None
    try:
        # Direct fixed RPC only: _browser_request would ensure a connection and
        # could start consent; cancellation must never do that.
        gate = rpc.request("workstation/connection_status", {"start": False},
                           timeout=min(backend.timeout, 2), preserve_connection_on_timeout=True)
        backend._record_connection_gate(gate)
        _check_gate(backend, *binding)
        with rpc._lock:
            _quiet_locked(rpc, process)
        receipt = {"binding": binding}
        receipts[request_id] = receipt
        ack = rpc.request("workstation/cancel_connection", {
            "expected_helper_instance": expected_helper_instance,
            "expected_attempt_id": expected_attempt_id, "request_id": request_id},
            mutation=True, timeout=min(backend.timeout, 2))
        _validate_ack(ack, *binding, request_id)
        with rpc._lock:
            _quiet_locked(rpc, process)
        gate = rpc.request("workstation/connection_status", {"start": False},
                           timeout=min(backend.timeout, 2), preserve_connection_on_timeout=True)
        backend._record_connection_gate(gate)
        _check_gate(backend, *binding, reserved_request=request_id)
        if backend._rpc is not rpc:
            raise _error("helper_identity_changed", "backend_helper_replaced", ambiguous=True)
        proof = _retire_reserved_helper(rpc, process)
        result = {"ok": True, "state": "canceled", "owned_helper_exit_verified": True,
                  "reader_drained": True, "helper_instance": expected_helper_instance,
                  "attempt_id": expected_attempt_id, "request_id": request_id,
                  "consent_granted": False, "replacement_started": False,
                  "browser_close_requested": False, "connection_promise_cancelled": False,
                  "helper_exit_code": proof["helper_exit_code"]}
        backend._connection_state = "canceled"
        receipt["result"] = deepcopy(result)
        return result
    except BrowserError as error:
        if receipt is not None:
            # No raw backend strings or payloads enter this in-memory receipt.
            diagnostics = {key: value for key, value in getattr(error, "diagnostics", {}).items()
                           if key in {"phase", "reason"} and isinstance(value, str) and re.fullmatch(r"[a-z0-9_:-]{1,96}", value)
                           or key == "owned_helper_exit_verified" and type(value) is bool}
            receipt["error"] = {"code": error.code, "message": "The exact pending connection cancellation did not complete; preserve its evidence.",
                                "ambiguous": bool(error.ambiguous), "diagnostics": diagnostics}
        raise
    finally:
        backend._connection_cancel_in_progress = False
