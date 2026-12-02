"""Explicit, attempt-bound cancellation of one pending connection requester.

This operation never approves Chrome, closes Chrome, or starts a replacement.
It is separate from transport repair and does not settle any browser action.
The caller holds the pool registry lock; backend work runs outside that lock.
"""
from __future__ import annotations

import hashlib
import json
import re
import uuid


_ID = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def canceled_connection(receipt):
    return {"browser_connection": "canceled", "transport": "disconnected",
        "connection_gate": {"state": "canceled", "fresh": True, "deferred_for_pending_handler": False,
            "attempt_count": 1, "attempt": {"helper_instance": receipt["helper_instance"],
                "attempt_id": receipt["attempt_id"], "settled": True, "outcome": "canceled",
                "terminal_source": "owned_helper_exit", "transport_code": None}},
        "read_recovery": {"state": "fatal", "pending_read_count": 0, "outstanding_request_count": 0,
            "active_caller_count": 0, "unsettled_dispatch_count": 0, "owned_helper_exit_observed": True,
            "late_terminal_notice_pending": False, "automatic_reconnect_allowed": False}}


def restore_canceled(pool, lane):
    """A broker restart cannot silently restart an explicitly canceled lane."""
    row = pool._db.execute("SELECT result_json FROM requests WHERE worker=? AND kind='cancel' AND state='succeeded' ORDER BY rowid DESC LIMIT 1",
                           (lane.id,)).fetchone()
    if row is None or lane.stop_code not in {None, "CONSENT_REQUIRED"}:
        return
    try:
        receipt = json.loads(row["result_json"])
        valid = (receipt.get("ok") is True and receipt.get("state") == "canceled" and receipt.get("worker_id") == lane.id and
            receipt.get("owned_helper_exit_verified") is True and receipt.get("reader_drained") is True and
            all(isinstance(receipt.get(key), str) and _UUID.fullmatch(receipt[key]) for key in ("helper_instance", "attempt_id")) and
            all(receipt.get(key) is False for key in ("consent_granted", "replacement_started", "browser_close_requested")))
    except (ValueError, TypeError, AttributeError):
        valid = False
    if not valid:
        raise ValueError("Invalid persisted cancellation proof")
    # If a consent marker still exists, the atomic completion transaction did
    # not establish this result. Preserve it rather than interpreting a ticket
    # as a generic marker-deletion permission.
    if lane.stop_code is not None:
        return
    lane.connection = canceled_connection(receipt)
    lane.unhealthy = True
    lane.gate_provenance = {"source": "explicit_cancellation", "request_id": receipt["request_id"]}
    lane.gate_refresh_reason = "persisted_explicit_cancellation"
    lane.gate_is_fresh = True


def cancel_pending(pool, params, actor):
    from .pool import failure

    fields = {"worker_id", "expected_epoch", "expected_helper_instance", "expected_attempt_id", "request_id"}
    if set(params) != fields or any(not isinstance(params[key], str) for key in fields):
        return failure("INVALID_ARGUMENT", "Cancellation requires worker, epoch, helper, attempt and request identity.")
    if any(not _ID.fullmatch(params[key]) for key in ("worker_id", "expected_epoch", "request_id")) or any(
            not _UUID.fullmatch(params[key]) for key in ("expected_helper_instance", "expected_attempt_id")):
        return failure("INVALID_ARGUMENT", "Use the exact bounded identities from current pool status.")
    fingerprint = hashlib.sha256(json.dumps(params, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    request_id = params["request_id"]
    previous = pool._db.execute("SELECT * FROM requests WHERE request_id=?", (request_id,)).fetchone()
    if previous:
        if previous["actor"] != actor:
            return failure("REQUEST_OWNER_MISMATCH", "This cancellation ticket belongs to another actor.")
        if previous["kind"] != "cancel" or previous["fingerprint"] != fingerprint:
            return failure("REQUEST_ID_REUSED", "This request was already used with another operation or identity.")
        if previous["result_json"]:
            return {**json.loads(previous["result_json"]), "replayed_receipt": True}
        return failure("CANCELLATION_OUTCOME_UNKNOWN", "The original cancellation is unresolved; it will not be repeated.", ambiguous=True)
    lane = pool._lanes.get(params["worker_id"])
    if lane is None:
        return failure("WORKER_MISSING", "The selected worker is not present.")
    if pool._journal_fault:
        return failure("POOL_JOURNAL_UNAVAILABLE", "Cancellation requires a durable intent record.")
    if lane.busy or lane.gate_refreshing:
        return failure("WORKER_BUSY", "The selected worker has active work; it was not stopped.")
    if lane.stop_code not in {None, "CONSENT_REQUIRED"}:
        return failure(lane.stop_code, "The selected worker has an access stop; cancellation cannot clear it.")
    gate = lane.connection.get("connection_gate", {})
    identity = pool._attempt_identity(gate)
    expected = {"helper_instance": params["expected_helper_instance"].replace("-", ""),
                "attempt_id": params["expected_attempt_id"].replace("-", "")}
    if (gate.get("state") != "pending" or gate.get("fresh") is not True or
            gate.get("deferred_for_pending_handler") is not False or identity != expected or
            lane.connection.get("browser_connection") != "awaiting_authorization"):
        return failure("CANCEL_NOT_PENDING", "A fresh matching pending attempt is required; no helper was stopped.")
    if lane.snapshot.get("epoch") != params["expected_epoch"]:
        return failure("SESSION_CHANGED", "The worker epoch changed; inspect current state before cancellation.")
    pool._prune()
    if any(lease["worker"] == lane.id for lease in pool._leases.values()):
        return failure("LEASE_BUSY", "The selected worker has a live target lease; it was not stopped.")
    unsettled = pool._db.execute("""SELECT 1 FROM requests WHERE worker=? AND
        state IN ('prepared','in_flight','unknown') AND reconciliation IS NULL LIMIT 1""", (lane.id,)).fetchone()
    if unsettled:
        return failure("UNSETTLED_ACTIONS", "The selected worker retains uncertain work; no process was stopped.")
    pool._db.execute("""INSERT INTO requests
        (request_id,actor,worker,operation,kind,state,fingerprint)
        VALUES (?,?,?,'cancel_connection','cancel','prepared',?)""", (request_id, actor, lane.id, fingerprint))
    lane.busy, lane.busy_since = True, pool.clock()
    pool._lock.release()
    try:
        snapshot = lane.controller.coordination_snapshot()
        if (snapshot.get("busy") or snapshot.get("closed") or snapshot.get("journal_available") is not True or
                snapshot.get("leases") or snapshot.get("unresolved") or snapshot.get("repair_pending")):
            result = failure("CANCEL_WORKER_NOT_QUIET", "The worker is not proven idle; no process was stopped.")
        elif snapshot.get("epoch") != params["expected_epoch"]:
            result = failure("SESSION_CHANGED", "The worker epoch changed before cancellation.")
        else:
            cancel = getattr(lane.backend, "cancel_pending_connection", None)
            if cancel is None:
                result = failure("CANCEL_UNSUPPORTED", "This backend has no exact pending-attempt cancellation support.")
            else:
                proof = cancel(expected_helper_instance=params["expected_helper_instance"],
                    expected_attempt_id=params["expected_attempt_id"], request_id=request_id)
                if (not isinstance(proof, dict) or proof.get("ok") is not True or proof.get("state") != "canceled" or
                        proof.get("owned_helper_exit_verified") is not True or proof.get("reader_drained") is not True or
                        proof.get("helper_instance") != params["expected_helper_instance"] or
                        proof.get("attempt_id") != params["expected_attempt_id"] or proof.get("request_id") != request_id or
                        any(proof.get(key) is not False for key in ("consent_granted", "replacement_started", "browser_close_requested"))):
                    result = failure("CANCELLATION_OUTCOME_UNKNOWN", "Exact helper exit and reader drain were not proven; no replacement started.", ambiguous=True)
                else:
                    # Never persist arbitrary backend output or page data.
                    result = {"ok": True, "state": "canceled", "worker_id": lane.id, "request_id": request_id,
                        "helper_instance": params["expected_helper_instance"], "attempt_id": params["expected_attempt_id"],
                        "owned_helper_exit_verified": True, "reader_drained": True,
                        "consent_granted": False, "replacement_started": False, "browser_close_requested": False,
                        "prompt_visibility_verified": False, "historical_actions_settled": False, "dispatched": False}
    except Exception as error:
        code = str(getattr(error, "code", "CANCELLATION_OUTCOME_UNKNOWN")).upper()
        if not _ID.fullmatch(code):
            code = "CANCELLATION_OUTCOME_UNKNOWN"
        result = failure(code, "Cancellation did not return complete exit proof; inspect the original ticket.",
                         ambiguous=getattr(error, "ambiguous", True))
    finally:
        # Capture a late protected stop in the same worker's durable gate;
        # failure of cancellation is never permission to replace its helper.
        try:
            pool._refresh_connection(lane, result)
        except Exception:
            result = failure("CANCELLATION_OUTCOME_UNKNOWN", "Final cancellation evidence could not be recorded.", ambiguous=True)
        pool._lock.acquire()
        lane.busy = False
        lane.last_used = pool.clock()
    if result.get("ok"):
        # The lane is still reserved throughout backend work. Delete only its
        # consent marker, never an access denial or another worker's marker.
        persisted = pool._db.execute("SELECT code FROM gates WHERE worker=?", (lane.id,)).fetchone()
        if lane.stop_code not in {None, "CONSENT_REQUIRED"} or persisted and persisted["code"] != "CONSENT_REQUIRED":
            result = failure("CANCEL_PROTECTED_STOP", "The helper exited, but a protected stop remains recorded.", ambiguous=True)
        else:
            pool._db.execute("BEGIN IMMEDIATE")
            try:
                pool._db.execute("DELETE FROM gates WHERE worker=? AND code='CONSENT_REQUIRED'", (lane.id,))
                pool._db.execute("INSERT INTO gate_events VALUES (?,?,?,?,?,?)",
                    (uuid.uuid4().hex, lane.id, "explicit_pending_cancellation", "CONSENT_REQUIRED",
                     json.dumps(result, separators=(",", ":")), pool.wall_clock()))
                pool._db.execute("UPDATE requests SET state='succeeded',result_json=? WHERE request_id=?",
                    (json.dumps(result, separators=(",", ":")), request_id))
                pool._db.execute("COMMIT")
            except BaseException:
                pool._db.execute("ROLLBACK")
                raise
            lane.stop_code = None
            lane.gate_provenance = {"source": "explicit_cancellation", "request_id": request_id, **expected}
            lane.unhealthy = True
            lane.connection = canceled_connection(result)
            lane.gate_refresh_reason = "explicitly_canceled_no_replacement"
            lane.gate_is_fresh = True
    if not result.get("ok"):
        pool._db.execute("UPDATE requests SET state=?,result_json=? WHERE request_id=?",
            ("unknown" if result.get("ambiguous") else "rejected", json.dumps(result, separators=(",", ":")), request_id))
    return result
