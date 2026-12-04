"""Offline, evidence-bound retirement of an obsolete modern consent requester.

This local maintenance module is not a browser/remote RPC and cannot stop a
process, approve Chrome, replay an action, or resolve an access denial. It
combines pre-existing operator observations with a fresh read-only OS lifetime
check. Operator records are locally trusted evidence, not attestations against a
malicious administrator. A bare PID absence, timeout, or caller boolean is not
accepted as evidence of a previous connection's identity.

Only pool metadata changes. Existing controller locks exclude cooperating live
writers, while SQLite reservations hold the relevant journals stable. The gate
transition, immutable receipt and audit event share one pool transaction; no
cross-database atomic write is claimed. Controller/action journals are read only.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager, ExitStack
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import time
import uuid


_WORKER = re.compile(r"primary|lane-[a-f0-9]{16}")
_ID = re.compile(r"[A-Za-z0-9_.:-]{1,128}")
_SHA = re.compile(r"[a-f0-9]{64}")
_UTC = re.compile(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.(\d{1,7}))?(?:Z|\+00:00)")
_MAX_BYTES, _MAX_ROWS, _TTL = 65536, 100000, 600
_PROTECTED = {"ACCESS_DENIED", "POLICY_DENIED", "DENIED", "PERMISSION_DENIED", "SECURITY_STOP",
              "AUTH_REQUIRED", "AUTHENTICATION_REQUIRED", "DIALOG_OPEN", "NOT_ENROLLED"}
_FALSE_FIELDS = ("reader_drain_proven", "late_result_fully_observed", "consent_granted",
                 "historical_actions_reconciled", "replacement_started", "browser_close_requested")


class RetirementRejected(ValueError):
    """A bounded reason and explicit missing inputs, without private raw data."""
    def __init__(self, code, *missing):
        super().__init__(code)
        self.code, self.missing = code, tuple(missing)


def _require(ok, code, *missing):
    if not ok:
        raise RetirementRejected(code, *missing)


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)


def _digest(value):
    return hashlib.sha256(_json(value).encode()).hexdigest()


def state_scope_sha256(state_dir):
    return hashlib.sha256(os.path.normcase(str(Path(state_dir).resolve())).encode()).hexdigest()


def _now(value):
    value = time.time() if value is None else value
    _require(type(value) in (int, float) and math.isfinite(value), "INVALID_TIME")
    return float(value)


def _ticks(value):
    """UTC Windows FILETIME ticks, preserving the seventh fractional digit."""
    _require(isinstance(value, str) and _UTC.fullmatch(value), "INVALID_PROCESS_TIMESTAMP")
    matched = _UTC.fullmatch(value)
    try:
        delta = datetime.strptime(matched[1], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc) - datetime(1601, 1, 1, tzinfo=timezone.utc)
        return (delta.days * 86400 + delta.seconds) * 10000000 + int((matched[2] or "").ljust(7, "0"))
    except (ValueError, OverflowError):
        raise RetirementRejected("INVALID_PROCESS_TIMESTAMP") from None


def _unix(value):
    return (_ticks(value) - 116444736000000000) / 10000000


def _identifier(value, code="INVALID_IDENTITY"):
    _require(isinstance(value, str) and _ID.fullmatch(value), code)
    return value


def _uuid(value):
    _require(isinstance(value, str) and len(value) in {32, 36}, "INVALID_ATTEMPT_IDENTITY")
    try:
        parsed = uuid.UUID(value)
    except ValueError:
        raise RetirementRejected("INVALID_ATTEMPT_IDENTITY") from None
    _require(value.lower() in {parsed.hex, str(parsed)}, "INVALID_ATTEMPT_IDENTITY")
    return str(parsed)


def _worker(value):
    _require(isinstance(value, str) and _WORKER.fullmatch(value), "INVALID_WORKER")
    return value


def _read_record(path):
    path = Path(path)
    _require(path.is_file() and path.stat().st_size <= _MAX_BYTES, "RETIREMENT_EVIDENCE_REQUIRED", "bounded_local_operator_record")
    try:
        raw = path.read_bytes()
        record = json.loads(raw)
        _require(isinstance(record, dict), "INVALID_OPERATOR_RECORD")
        return record, hashlib.sha256(raw).hexdigest()
    except (OSError, UnicodeError, ValueError):
        raise RetirementRejected("INVALID_OPERATOR_RECORD") from None


def read_operator_evidence(cancellation_record, coordinator_record, activation_record):
    """Read three local records; no accepted/approved flag or remote JSON API.

    The schemas support the historical 0.5.1 operator cancellation plus a later
    identity-checked coordinator exit. A retrospective observation may cite a
    bounded actual observation interval; its recording date is not substituted
    for the observation time. Missing fields remain missing, never inferred.
    """
    cancel, cancel_hash = _read_record(cancellation_record)
    observed, observed_hash = _read_record(coordinator_record)
    exit_record, exit_hash = _read_record(activation_record)
    required = {"worker", "pid", "parent_pid", "process_start_utc", "helper_instance", "attempt_id", "time_utc", "completed_utc"}
    _require(required <= cancel.keys(), "RETIREMENT_EVIDENCE_REQUIRED", "original_helper_identity_and_exit")
    _require(cancel.get("action") == "explicit_user_cancel_pending_connection_helper" and
             cancel.get("state") == "helper_exit_verified" and cancel.get("preflight_pending") is True and
             cancel.get("helper_exit_verified") is True and type(cancel.get("unsettled_requests")) is int and
             cancel["unsettled_requests"] == 0 and all(cancel.get(key) is False for key in
             ("chrome_close_requested", "replacement_started", "consent_granted", "broker_marker_cleared")), "INVALID_OPERATOR_CANCELLATION")
    broker = observed.get("broker")
    _require(observed.get("schema") == 1 and type(observed.get("schema")) is int and
             observed.get("evidence_class") == "operator_record_of_observed_tool_result" and
             observed.get("scope") == "process_identity_observed_before_authorized_termination" and isinstance(broker, dict),
             "RETIREMENT_EVIDENCE_REQUIRED", "original_coordinator_observation")
    _require(all(key in observed for key in ("observation_interval_start_utc", "observation_interval_end_utc", "state_scope_sha256")),
             "RETIREMENT_EVIDENCE_REQUIRED", "coordinator_observation_interval", "state_scope_sha256")
    _require(broker.get("creation_match_verified_immediately_before_stop") is True and
             broker.get("canonical_broker_command_match_verified") is True and
             isinstance(broker.get("executable_path"), str) and 1 <= len(broker["executable_path"]) <= 1024,
             "RETIREMENT_EVIDENCE_REQUIRED", "coordinator_creation_and_command_binding")
    _require(all(type(value) is int and value > 0 for value in (cancel["pid"], cancel["parent_pid"], broker.get("pid"), broker.get("parent_pid"))) and
             cancel["pid"] != cancel["parent_pid"] == broker["pid"], "PROCESS_PARENT_MISMATCH")
    _require(exit_record.get("old_broker_pid") == broker["pid"] and exit_record.get("old_processes_exit_verified") is True and
             exit_record.get("state_reset") is False and exit_record.get("gate_records_removed") is False and
             exit_record.get("consent_granted") is False, "COORDINATOR_EXIT_UNPROVEN")
    _require(all(observed.get(key) is False for key in ("reader_drain_claimed", "consent_granted", "denial_reclassified", "historical_action_outcomes_changed")),
             "INVALID_OPERATOR_CLAIMS")
    start, end = observed["observation_interval_start_utc"], observed["observation_interval_end_utc"]
    _require(_ticks(broker.get("creation_time_utc")) <= _ticks(cancel["process_start_utc"]) <= _ticks(cancel["time_utc"]) <=
             _ticks(cancel["completed_utc"]) <= _ticks(start) <= _ticks(end) <= _ticks(exit_record.get("updated_utc")) and
             0 <= _unix(end) - _unix(start) <= 120 and _ticks(end) <= _ticks(observed.get("recorded_utc")), "PROCESS_TIMELINE_MISMATCH")
    _require(isinstance(observed["state_scope_sha256"], str) and _SHA.fullmatch(observed["state_scope_sha256"]), "INVALID_STATE_SCOPE")
    return {"schema_version": 1, "evidence_class": "operator_observed_process_lifetime_end",
            "worker_id": _worker(cancel["worker"]), "state_scope_sha256": observed["state_scope_sha256"],
            "helper_instance": _uuid(cancel["helper_instance"]), "attempt_id": _uuid(cancel["attempt_id"]),
            "helper": {"pid": cancel["pid"], "parent_pid": cancel["parent_pid"], "created_at": cancel["process_start_utc"],
                       "exit_observed_at": cancel["completed_utc"]},
            "coordinator": {"pid": broker["pid"], "parent_pid": broker["parent_pid"], "created_at": broker["creation_time_utc"],
                            "executable_path_sha256": hashlib.sha256(os.path.normcase(broker["executable_path"]).encode()).hexdigest(),
                            "canonical_command_verified": True, "owner_observed": broker.get("owner_observed") is True,
                            "exit_observed_at": exit_record["updated_utc"]},
            "observation_interval": {"start": start, "end": end},
            "source_sha256": {"cancellation": cancel_hash, "coordinator_observation": observed_hash, "activation": exit_hash}}


class WindowsProcessValidator:
    """Query the exact process generation, without starting or stopping one."""
    def check_exit(self, identity):
        if os.name != "nt":
            raise RetirementRejected("RETIREMENT_EVIDENCE_REQUIRED", "windows_process_lifetime_query")
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.GetProcessTimes.argtypes = (wintypes.HANDLE, *([ctypes.POINTER(wintypes.FILETIME)] * 4))
        kernel.GetProcessTimes.restype = wintypes.BOOL
        kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
        kernel.WaitForSingleObject.restype = wintypes.DWORD
        kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
        handle = kernel.OpenProcess(0x1000 | 0x100000, False, identity["pid"])
        if not handle:
            if ctypes.get_last_error() == 87:
                return "exited"  # Bound to a prior observed generation, never a bare PID.
            raise RetirementRejected("PROCESS_STATE_UNVERIFIED")
        try:
            fields = [wintypes.FILETIME() for _ in range(4)]
            if not kernel.GetProcessTimes(handle, *(ctypes.byref(item) for item in fields)):
                raise RetirementRejected("PROCESS_STATE_UNVERIFIED")
            created = (fields[0].dwHighDateTime << 32) | fields[0].dwLowDateTime
            if created != _ticks(identity["created_at"]):
                return "identity_changed"
            result = kernel.WaitForSingleObject(handle, 0)
            if result == 0:
                return "exited"
            if result == 258:
                return "alive"
            raise RetirementRejected("PROCESS_STATE_UNVERIFIED")
        finally:
            kernel.CloseHandle(handle)


def _validate_evidence_structure(proof, root, worker, current):
    _require(isinstance(proof, dict) and proof.get("schema_version") == 1 and
             proof.get("evidence_class") == "operator_observed_process_lifetime_end", "RETIREMENT_EVIDENCE_REQUIRED", "local_operator_records")
    _require(proof.get("worker_id") == worker and proof.get("state_scope_sha256") == state_scope_sha256(root), "EVIDENCE_SCOPE_MISMATCH")
    _uuid(proof.get("helper_instance")); _uuid(proof.get("attempt_id"))
    _require(isinstance(proof.get("source_sha256"), dict) and set(proof["source_sha256"]) == {"cancellation", "coordinator_observation", "activation"} and
             all(isinstance(value, str) and _SHA.fullmatch(value) for value in proof["source_sha256"].values()), "INVALID_EVIDENCE_DIGEST")
    helper, broker = proof.get("helper"), proof.get("coordinator")
    _require(isinstance(helper, dict) and isinstance(broker, dict), "RETIREMENT_EVIDENCE_REQUIRED", "process_generations")
    for process in (helper, broker):
        _require(type(process.get("pid")) is int and process["pid"] > 0 and type(process.get("parent_pid")) is int and process["parent_pid"] > 0,
                 "INVALID_PROCESS_IDENTITY")
        _require(_ticks(process.get("created_at")) < _ticks(process.get("exit_observed_at")) and _unix(process["exit_observed_at"]) <= current,
                 "PROCESS_TIMELINE_MISMATCH")
    _require(helper["parent_pid"] == broker["pid"] and helper["pid"] != broker["pid"] and
             _ticks(broker["created_at"]) <= _ticks(helper["created_at"]) and broker.get("canonical_command_verified") is True,
             "PROCESS_PARENT_MISMATCH")
    _require(isinstance(broker.get("executable_path_sha256"), str) and _SHA.fullmatch(broker["executable_path_sha256"]), "INVALID_PROCESS_IDENTITY")


def _validate_evidence(proof, root, worker, current, validator):
    _validate_evidence_structure(proof, root, worker, current)
    helper, broker = proof["helper"], proof["coordinator"]
    for role, process in (("helper", helper), ("coordinator", broker)):
        state = validator.check_exit(process)
        _require(state == "exited", "PROCESS_STILL_RUNNING" if state == "alive" else
                 "PROCESS_IDENTITY_CHANGED" if state == "identity_changed" else "PROCESS_STATE_UNVERIFIED", role)


@contextmanager
def _controller_lock(path):
    _require(path.is_file(), "RETIREMENT_EVIDENCE_REQUIRED", "existing_controller_lock")
    stream = path.open("r+b")
    acquired = False
    try:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        acquired = True
        yield
    except OSError:
        raise RetirementRejected("STATE_BUSY") from None
    finally:
        if acquired:
            stream.seek(0)
            if os.name == "nt":
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(stream, fcntl.LOCK_UN)
        stream.close()


def _db(path, *, writable=False):
    _require(path.is_file(), "RETIREMENT_EVIDENCE_REQUIRED", "existing_journal")
    db = sqlite3.connect(path.as_uri() + ("?mode=rw" if writable else "?mode=ro"), uri=True,
                         isolation_level=None, timeout=.2)
    db.row_factory = sqlite3.Row
    if not writable:
        db.execute("PRAGMA query_only=ON")
    return db


@contextmanager
def _offline(state_dir, worker, *, writable=False):
    root = Path(state_dir).resolve()
    candidate = root if worker == "primary" else root / "pool-workers" / worker
    _require(candidate.resolve().is_relative_to(root), "STATE_SCOPE_MISMATCH")
    with ExitStack() as stack:
        stack.enter_context(_controller_lock(root / "controller.lock"))
        if candidate != root:
            stack.enter_context(_controller_lock(candidate / "controller.lock"))
        # mode=rw opens existing journals only. A write reservation prevents a
        # concurrent writer from changing the read snapshot, without row writes.
        actions = _db(candidate.resolve() / "actions.sqlite", writable=writable)
        stack.callback(actions.close)
        actions.execute("BEGIN IMMEDIATE" if writable else "BEGIN")
        stack.callback(actions.rollback)
        pool = _db(root / "pool.sqlite", writable=writable)
        stack.callback(pool.close)
        pool.execute("BEGIN IMMEDIATE" if writable else "BEGIN")
        stack.callback(pool.rollback)
        yield root, pool, actions


def _tables(db):
    return {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def _gate_provenance(value):
    """Accept only the established modern machine-evidence vocabulary.

    The logical CAS separately hashes every original journal record. Unknown
    fields are rejected, not copied into public receipts, logs or status.
    """
    from .recovery import OPERATIONS, safe_failure_diagnostics
    required = {"source", "observed_at", "backend_epoch", "helper_instance", "attempt_id"}
    _require(isinstance(value, dict) and required <= value.keys() and
             set(value) <= required | {"failure_event_id", "operation", "incident_id", "diagnostics"} and
             value.get("source") in {"operation_result", "observed_gate"}, "INVALID_GATE_PROVENANCE")
    _require(type(value.get("observed_at")) in (int, float) and math.isfinite(value["observed_at"]), "INVALID_GATE_PROVENANCE")
    _identifier(value.get("backend_epoch"))
    _uuid(value.get("helper_instance")); _uuid(value.get("attempt_id"))
    if "failure_event_id" in value:
        _uuid(value["failure_event_id"])
    if "operation" in value:
        _require(value["operation"] in OPERATIONS | {"workspace"}, "INVALID_GATE_PROVENANCE")
    if "incident_id" in value:
        _require(isinstance(value["incident_id"], str) and re.fullmatch(r"[a-f0-9]{24}", value["incident_id"]), "INVALID_GATE_PROVENANCE")
    if "diagnostics" in value:
        _require(isinstance(value["diagnostics"], dict) and safe_failure_diagnostics(value["diagnostics"]) == value["diagnostics"],
                 "INVALID_GATE_PROVENANCE")
    return dict(value)


def _snapshot(root, worker, pool, actions):
    row = pool.execute("SELECT worker,code,provenance_json FROM gates WHERE worker=?", (worker,)).fetchone()
    _require(row is not None and row["code"] == "CONSENT_REQUIRED" and row["provenance_json"] is not None, "NOT_MODERN_CONSENT_GATE")
    try:
        _require(isinstance(row["provenance_json"], str) and len(row["provenance_json"]) <= 4096, "INVALID_GATE_PROVENANCE")
        provenance = _gate_provenance(json.loads(row["provenance_json"]))
        helper, attempt = _uuid(provenance.get("helper_instance")), _uuid(provenance.get("attempt_id"))
        epoch = _identifier(provenance.get("backend_epoch"))
    except (TypeError, ValueError):
        raise RetirementRejected("INVALID_GATE_PROVENANCE") from None
    _require(pool.execute("SELECT 1 FROM lanes WHERE id=?", (worker,)).fetchone() is not None, "WORKER_MISSING")
    original = {"worker": row["worker"], "code": row["code"], "provenance": provenance}
    digest = hashlib.sha256(_json({"state_scope": state_scope_sha256(root), "gate": original}).encode())
    counts = {}
    def scan(db, table, sql, parameters=(), *, selected=False):
        count = 0
        for item in db.execute(sql, parameters):
            count += 1
            _require(count <= _MAX_ROWS, "JOURNAL_BOUND_EXCEEDED")
            record = dict(item)
            _require(record.get("state") not in {"prepared", "in_flight"}, "ACTIVE_JOURNAL_RECORD")
            belongs = selected or record.get("worker") == worker
            if belongs:
                _require(not(record.get("state") == "unknown" and record.get("reconciliation") is None), "CANDIDATE_UNRESOLVED_ACTION")
                _require(record.get("error_code") not in _PROTECTED, "CANDIDATE_PROTECTED_EVIDENCE")
            digest.update(_json({"table": table, "record": record}).encode())
        counts[table] = count
    scan(pool, "lanes", "SELECT * FROM lanes ORDER BY id")
    scan(pool, "gates", "SELECT * FROM gates ORDER BY worker")
    scan(pool, "requests", "SELECT * FROM requests ORDER BY request_id")
    scan(pool, "gate_events", "SELECT * FROM gate_events ORDER BY id")
    scan(actions, "actions", "SELECT * FROM actions ORDER BY request_id", selected=True)
    scan(actions, "connection_repairs", "SELECT * FROM connection_repairs ORDER BY request_id", selected=True)
    if "recovery_incidents" in _tables(actions):
        for item in actions.execute("SELECT error_code,state FROM recovery_incidents"):
            _require(not(item["error_code"] in _PROTECTED and item["state"] != "resolved"), "CANDIDATE_PROTECTED_EVIDENCE")
        scan(actions, "recovery_incidents", "SELECT * FROM recovery_incidents ORDER BY rowid")
    remaining = []
    for item in pool.execute("SELECT worker,code FROM gates WHERE worker != ? ORDER BY worker", (worker,)):
        _worker(item["worker"])
        _require(item["code"] in _PROTECTED | {"CONSENT_REQUIRED"} and len(remaining) < 32, "INVALID_REMAINING_GATE")
        remaining.append({"worker_id": item["worker"], "code": item["code"]})
    return {"worker_id": worker, "binding_sha256": digest.hexdigest(), "original_gate_sha256": _digest(original),
            "original_gate": original, "helper_instance": helper, "attempt_id": attempt, "backend_epoch": epoch,
            "record_counts": counts,
            "remaining_blockers": remaining}


def _matched(snapshot, evidence):
    _require(snapshot["helper_instance"] == evidence["helper_instance"] and snapshot["attempt_id"] == evidence["attempt_id"], "ATTEMPT_IDENTITY_CHANGED")
    observed = snapshot["original_gate"]["provenance"].get("observed_at")
    _require(type(observed) in (int, float) and math.isfinite(observed) and
             _unix(evidence["helper"]["created_at"]) <= observed <= _unix(evidence["helper"]["exit_observed_at"]), "GATE_GENERATION_UNPROVEN")


def inspect_retirement_candidate(state_dir, worker_id):
    """Non-starting local preflight; no schema/row creation or exit inference."""
    worker = _worker(worker_id)
    with _offline(state_dir, worker) as (root, pool, actions):
        snapshot = _snapshot(root, worker, pool, actions)
    return {key: value for key, value in snapshot.items() if key != "original_gate"} | {
        "read_only": True, "metadata_candidate": True, "process_exit_verified": False,
        "evidence_required": ["original_pending_helper_cancellation", "coordinator_preexit_observation", "coordinator_exit", "fresh_os_lifetime_check"]}


def _schema(pool):
    pool.execute("""CREATE TABLE IF NOT EXISTS retired_attempt_plans (
        plan_id TEXT PRIMARY KEY, worker TEXT NOT NULL, plan_sha256 TEXT NOT NULL,
        plan_json TEXT NOT NULL, created REAL NOT NULL)""")
    pool.execute("""CREATE TABLE IF NOT EXISTS retired_attempt_receipts (
        request_id TEXT PRIMARY KEY, plan_id TEXT NOT NULL UNIQUE, worker TEXT NOT NULL,
        receipt_sha256 TEXT NOT NULL, receipt_json TEXT NOT NULL, created REAL NOT NULL)""")
    for table in ("retired_attempt_plans", "retired_attempt_receipts"):
        for verb in ("UPDATE", "DELETE"):
            pool.execute(f"CREATE TRIGGER IF NOT EXISTS {table}_no_{verb.lower()} BEFORE {verb} ON {table} "
                         "BEGIN SELECT RAISE(ABORT,'immutable_retirement_record'); END")


def plan_retirement(state_dir, worker_id, *, cancellation_record, coordinator_record, activation_record, now=None, process_validator=None):
    """Persist a ten-minute metadata-only plan against exact logical journals."""
    worker, current = _worker(worker_id), _now(now)
    evidence = read_operator_evidence(cancellation_record, coordinator_record, activation_record)
    validator = process_validator or WindowsProcessValidator()
    with _offline(state_dir, worker, writable=True) as (root, pool, actions):
        _validate_evidence(evidence, root, worker, current, validator)
        snapshot = _snapshot(root, worker, pool, actions)
        _matched(snapshot, evidence)
        plan = {"schema_version": 1, "plan_id": str(uuid.uuid4()), "operation": "retire_obsolete_consent_requester",
                "created_at": current, "expires_at": current + _TTL, **snapshot,
                "evidence": evidence, "evidence_sha256": _digest(evidence),
                "consent_granted": False, "replacement_started": False, "action_replayed": False}
        _schema(pool)
        pool.execute("INSERT INTO retired_attempt_plans VALUES(?,?,?,?,?)", (plan["plan_id"], worker, _digest(plan), _json(plan), current))
        pool.commit()
    return {key: value for key, value in plan.items() if key not in {"evidence", "original_gate"}} | {"plan_sha256": _digest(plan)}


def _validated_receipt(row):
    try:
        receipt = json.loads(row["receipt_json"])
        _require(isinstance(receipt, dict) and _digest(receipt) == row["receipt_sha256"] and receipt.get("schema_version") == 1 and
                 receipt.get("ok") is True and receipt.get("state") == "retired_obsolete_requester" and
                 receipt.get("evidence_class") == "operator_observed_process_lifetime_end" and
                 receipt.get("worker_id") == row["worker"] and receipt.get("request_id") == row["request_id"] and
                 receipt.get("plan_id") == row["plan_id"] and all(receipt.get(key) is False for key in _FALSE_FIELDS),
                 "INVALID_RETIREMENT_RECEIPT")
        _uuid(receipt.get("helper_instance")); _uuid(receipt.get("attempt_id")); _uuid(receipt.get("plan_id"))
        _identifier(receipt.get("backend_epoch")); _identifier(receipt.get("request_id")); _worker(receipt.get("worker_id"))
        _require(all(isinstance(receipt.get(key), str) and _SHA.fullmatch(receipt[key]) for key in
                     ("plan_sha256", "original_gate_sha256", "binding_sha256", "evidence_sha256")), "INVALID_RETIREMENT_RECEIPT")
        _require(_digest(receipt.get("original_gate")) == receipt["original_gate_sha256"], "INVALID_RETIREMENT_RECEIPT")
        original = receipt["original_gate"]
        _require(isinstance(original, dict) and set(original) == {"worker", "code", "provenance"} and
                 original["worker"] == receipt["worker_id"] and original["code"] == "CONSENT_REQUIRED" and
                 receipt.get("process_exit_revalidated") is True, "INVALID_RETIREMENT_RECEIPT")
        provenance = _gate_provenance(original["provenance"])
        _require(_uuid(provenance["helper_instance"]) == receipt["helper_instance"] and
                 _uuid(provenance["attempt_id"]) == receipt["attempt_id"] and provenance["backend_epoch"] == receipt["backend_epoch"],
                 "INVALID_RETIREMENT_RECEIPT")
        _require(type(receipt.get("retired_at")) in (int, float) and math.isfinite(receipt["retired_at"]), "INVALID_RETIREMENT_RECEIPT")
        return receipt
    except (TypeError, ValueError, KeyError):
        raise RetirementRejected("INVALID_RETIREMENT_RECEIPT") from None


def load_retired_attempt(connection, worker_id):
    """Read-only startup tombstone lookup; does not clear any extant gate."""
    worker = _worker(worker_id)
    if "retired_attempt_receipts" not in _tables(connection):
        return None
    cursor = connection.execute("SELECT * FROM retired_attempt_receipts WHERE worker=? ORDER BY created DESC,request_id DESC LIMIT 1", (worker,))
    row = cursor.fetchone()
    if row is None:
        return None
    return _validated_receipt(dict(zip((field[0] for field in cursor.description), row)))


def retired_connection(receipt):
    """A terminal requester tombstone, explicitly not a drained input receipt."""
    checked = _validated_receipt({"receipt_json": _json(receipt), "receipt_sha256": _digest(receipt),
        **{key: receipt[key] for key in ("request_id", "plan_id")}, "worker": receipt["worker_id"]})
    return {"browser_connection": "retired_obsolete_requester", "transport": "disconnected",
        "connection_gate": {"state": "retired_obsolete_requester", "fresh": False, "attempt_count": 1,
            "deferred_for_pending_handler": False, "attempt": {"helper_instance": checked["helper_instance"],
                "attempt_id": checked["attempt_id"], "settled": False, "outcome": "retired_obsolete_requester",
                "terminal_source": "operator_observed_process_lifetime_end"}},
        "read_recovery": {"state": "retired", "automatic_reconnect_allowed": False, "owned_helper_exit_observed": True,
            "reader_drain_proven": False, "late_result_fully_observed": False}}


def _validated_plan(row, expected_hash, plan_id, worker, root):
    """Corrupt persisted JSON or shapes are one bounded pre-effect failure."""
    required = {"schema_version", "plan_id", "operation", "created_at", "expires_at", "worker_id",
                "binding_sha256", "original_gate_sha256", "original_gate", "helper_instance", "attempt_id",
                "backend_epoch", "record_counts", "remaining_blockers", "evidence", "evidence_sha256",
                "consent_granted", "replacement_started", "action_replayed"}
    try:
        _require(row is not None and isinstance(row["plan_json"], str) and len(row["plan_json"]) <= _MAX_BYTES, "PLAN_CHANGED")
        plan = json.loads(row["plan_json"])
        _require(isinstance(plan, dict) and set(plan) == required and _digest(plan) == row["plan_sha256"] == expected_hash and
                 type(plan["schema_version"]) is int and plan["schema_version"] == 1 and plan["plan_id"] == plan_id and
                 plan["worker_id"] == worker and plan["operation"] == "retire_obsolete_consent_requester" and
                 all(plan[key] is False for key in ("consent_granted", "replacement_started", "action_replayed")), "PLAN_CHANGED")
        _require(all(type(plan[key]) in (int, float) and math.isfinite(plan[key]) for key in ("created_at", "expires_at")) and
                 plan["expires_at"] == plan["created_at"] + _TTL, "PLAN_CHANGED")
        _require(all(isinstance(plan[key], str) and _SHA.fullmatch(plan[key]) for key in
                     ("binding_sha256", "original_gate_sha256", "evidence_sha256")), "PLAN_CHANGED")
        _uuid(plan["helper_instance"]); _uuid(plan["attempt_id"]); _identifier(plan["backend_epoch"])
        gate = plan["original_gate"]
        _require(isinstance(gate, dict) and set(gate) == {"worker", "code", "provenance"} and
                 gate["worker"] == worker and gate["code"] == "CONSENT_REQUIRED" and
                 _digest(gate) == plan["original_gate_sha256"], "PLAN_CHANGED")
        provenance = _gate_provenance(gate["provenance"])
        _require(_uuid(provenance["helper_instance"]) == plan["helper_instance"] and
                 _uuid(provenance["attempt_id"]) == plan["attempt_id"] and provenance["backend_epoch"] == plan["backend_epoch"], "PLAN_CHANGED")
        counts = plan["record_counts"]
        tables = {"lanes", "gates", "requests", "gate_events", "actions", "connection_repairs"}
        _require(isinstance(counts, dict) and tables <= counts.keys() and set(counts) <= tables | {"recovery_incidents"} and
                 all(type(value) is int and 0 <= value <= _MAX_ROWS for value in counts.values()), "PLAN_CHANGED")
        remaining = plan["remaining_blockers"]
        _require(isinstance(remaining, list) and len(remaining) <= 32, "PLAN_CHANGED")
        for blocker in remaining:
            _require(isinstance(blocker, dict) and set(blocker) == {"worker_id", "code"} and
                     blocker["code"] in _PROTECTED | {"CONSENT_REQUIRED"}, "PLAN_CHANGED")
            _worker(blocker["worker_id"])
        _require(_digest(plan["evidence"]) == plan["evidence_sha256"], "PLAN_CHANGED")
        _validate_evidence_structure(plan["evidence"], root, worker, plan["created_at"])
        _matched(plan, plan["evidence"])
        return plan
    except (ValueError, TypeError, KeyError, IndexError, OverflowError, RecursionError):
        raise RetirementRejected("PLAN_CHANGED") from None


def apply_retirement(state_dir, plan_id, request_id, *, expected_plan_sha256, now=None, process_validator=None):
    """CAS one obsolete consent projection, with immutable idempotent receipt."""
    plan_id, request_id = _uuid(plan_id), _identifier(request_id)
    _require(isinstance(expected_plan_sha256, str) and _SHA.fullmatch(expected_plan_sha256), "INVALID_PLAN_HASH")
    root, current = Path(state_dir).resolve(), _now(now)
    # Read only enough routing metadata to acquire the existing controller locks.
    routing = _db(root / "pool.sqlite")
    try:
        _require("retired_attempt_plans" in _tables(routing), "PLAN_NOT_FOUND")
        row = routing.execute("SELECT worker FROM retired_attempt_plans WHERE plan_id=?", (plan_id,)).fetchone()
        _require(row is not None, "PLAN_NOT_FOUND")
        worker = _worker(row["worker"])
    finally:
        routing.close()
    validator = process_validator or WindowsProcessValidator()
    with _offline(root, worker, writable=True) as (root, pool, actions):
        previous = pool.execute("SELECT * FROM retired_attempt_receipts WHERE request_id=? OR plan_id=?", (request_id, plan_id)).fetchone()
        if previous:
            _require(previous["request_id"] == request_id and previous["plan_id"] == plan_id, "RETIREMENT_REQUEST_CONFLICT")
            receipt = _validated_receipt(previous)
            _require(receipt["plan_sha256"] == expected_plan_sha256, "PLAN_CHANGED")
            return {**receipt, "replayed_receipt": True}
        row = pool.execute("SELECT * FROM retired_attempt_plans WHERE plan_id=?", (plan_id,)).fetchone()
        plan = _validated_plan(row, expected_plan_sha256, plan_id, worker, root)
        _require(plan["created_at"] <= current <= plan["expires_at"], "PLAN_EXPIRED")
        _validate_evidence(plan["evidence"], root, worker, current, validator)
        snapshot = _snapshot(root, worker, pool, actions)
        _matched(snapshot, plan["evidence"])
        _require(snapshot["binding_sha256"] == plan.get("binding_sha256") and
                 snapshot["original_gate_sha256"] == plan.get("original_gate_sha256"), "SNAPSHOT_CHANGED")
        receipt = {"schema_version": 1, "ok": True, "state": "retired_obsolete_requester", "worker_id": worker,
                   "request_id": request_id, "plan_id": plan_id, "plan_sha256": expected_plan_sha256,
                   **{key: plan[key] for key in ("helper_instance", "attempt_id", "backend_epoch", "original_gate_sha256", "original_gate",
                                                "binding_sha256", "evidence_sha256", "record_counts", "remaining_blockers")},
                   "retired_at": current, "evidence_class": "operator_observed_process_lifetime_end",
                   "source_sha256": plan["evidence"]["source_sha256"], "process_lifetimes": {
                       role: {key: plan["evidence"][role][key] for key in ("pid", "created_at", "exit_observed_at")}
                       for role in ("helper", "coordinator")},
                   "process_exit_revalidated": True, **{key: False for key in _FALSE_FIELDS}}
        changed = pool.execute("DELETE FROM gates WHERE worker=? AND code='CONSENT_REQUIRED' AND provenance_json=?",
                               (worker, pool.execute("SELECT provenance_json FROM gates WHERE worker=?", (worker,)).fetchone()[0])).rowcount
        _require(changed == 1, "SNAPSHOT_CHANGED")
        pool.execute("INSERT INTO gate_events VALUES (?,?,?,?,?,?)", (uuid.uuid4().hex, worker, "retired_obsolete_requester",
                     "CONSENT_REQUIRED", _json(receipt), current))
        pool.execute("INSERT INTO retired_attempt_receipts VALUES (?,?,?,?,?,?)", (request_id, plan_id, worker, _digest(receipt), _json(receipt), current))
        pool.commit()
        return receipt


def main(argv=None):
    parser = argparse.ArgumentParser(description="Local offline obsolete-requester metadata maintenance; never browser control.")
    parser.add_argument("--state-dir", required=True)
    commands = parser.add_subparsers(dest="operation", required=True)
    inspect = commands.add_parser("inspect"); inspect.add_argument("--worker", required=True)
    plan = commands.add_parser("plan"); plan.add_argument("--worker", required=True)
    for field in ("cancellation-record", "coordinator-record", "activation-record"):
        plan.add_argument("--" + field, required=True)
    apply = commands.add_parser("apply")
    for field in ("plan-id", "request-id", "expected-plan-sha256"):
        apply.add_argument("--" + field, required=True)
    args = parser.parse_args(argv)
    try:
        if args.operation == "inspect":
            result = inspect_retirement_candidate(args.state_dir, args.worker)
        elif args.operation == "plan":
            result = plan_retirement(args.state_dir, args.worker, cancellation_record=args.cancellation_record,
                                     coordinator_record=args.coordinator_record, activation_record=args.activation_record)
        else:
            result = apply_retirement(args.state_dir, args.plan_id, args.request_id, expected_plan_sha256=args.expected_plan_sha256)
        print(_json(result))
        return 0
    except (RetirementRejected, sqlite3.Error, OSError) as error:
        code = error.code if isinstance(error, RetirementRejected) else "JOURNAL_UNAVAILABLE"
        print(_json({"ok": False, "code": code, "missing_inputs": list(getattr(error, "missing", ())),
                     "consent_granted": False, "replacement_started": False}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
