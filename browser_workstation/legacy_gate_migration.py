"""Offline, operator-evidenced retirement of one obsolete legacy consent marker.

This is deliberately not an MCP/remote API. A trusted local operator stages a
short-lived receipt after observing an authorized Chrome exit, a matching failed
legacy attempt, and exact owned-helper exit. Startup consumes that receipt only
against unchanged journals. It grants no consent and never connects a browser.
Process-exit claims are operator evidence, not a cryptographic attestation.
"""
from __future__ import annotations

from contextlib import closing
from datetime import datetime
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import time
import uuid


_DIRECTORY = "legacy-gate-migrations"
_TTL = 600
_MAX_FILES = 32
_MAX_BYTES = 32768
_MAX_ROWS = 100000
_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_SHA = re.compile(r"[0-9a-f]{64}")
_WORKER = re.compile(r"primary|lane-[0-9a-f]{16}")


class MigrationRejected(ValueError):
    """A bounded, nonsecret reason suitable for operator reporting."""


def _require(condition, reason):
    if not condition:
        raise MigrationRejected(reason)


def _utc(value):
    _require(isinstance(value, str) and len(value) <= 40, "INVALID_TIMESTAMP")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        _require(parsed.tzinfo is not None and parsed.utcoffset().total_seconds() == 0, "INVALID_TIMESTAMP")
        return parsed.timestamp()
    except (ValueError, TypeError, OverflowError):
        raise MigrationRejected("INVALID_TIMESTAMP") from None


def _now(value):
    result = time.time() if value is None else value
    _require(type(result) in (int, float) and math.isfinite(result), "INVALID_NOW")
    return float(result)


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)


def _worker(value):
    _require(isinstance(value, str) and _WORKER.fullmatch(value), "INVALID_WORKER")
    return value


def _readonly(path):
    _require(path.is_file(), "JOURNAL_MISSING")
    connection = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=1)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA query_only=ON")
    return connection


def _proof(proof, worker, staged_at):
    _require(isinstance(proof, dict) and type(proof.get("schema_version")) is int
             and proof["schema_version"] == 1 and proof.get("worker_id") == worker,
             "INVALID_OPERATOR_PROOF")
    epoch = proof.get("old_backend_epoch")
    _require(isinstance(epoch, str) and re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", epoch), "INVALID_BACKEND_IDENTITY")
    observed = _utc(proof.get("diagnostic_observed_at"))
    _require(0 <= staged_at - observed <= 120, "DIAGNOSTIC_NOT_FRESH")
    connection = proof.get("connection")
    _require(isinstance(connection, dict), "INVALID_DIAGNOSTIC")
    gate, health = connection.get("connection_gate"), connection.get("read_recovery")
    _require(isinstance(gate, dict) and isinstance(health, dict), "INVALID_DIAGNOSTIC")
    _require(connection.get("browser_connection") == "reconnect_required" and gate.get("state") == "failed"
             and gate.get("fresh") is True and gate.get("attempt_count") == 1
             and type(gate.get("attempt_count")) is int and gate.get("attempt") is None,
             "NOT_LEGACY_FAILED_ATTEMPT")
    _require(gate.get("deferred_for_pending_handler") is False, "DEFERRED_DIAGNOSTIC")
    failure = gate.get("failure")
    _require(isinstance(failure, dict) and failure.get("subtype") in {"endpoint_unavailable", "transport_disconnected"}
             and failure.get("phase") in {"connection_attempt", "connected_transport"}, "NOT_TRANSPORT_FAILURE")
    _require(isinstance(failure.get("event_id"), str) and _UUID.fullmatch(failure["event_id"]), "INVALID_FAILURE_IDENTITY")
    failed_at = _utc(failure.get("timestamp"))
    _require(health.get("state") == "ready" and health.get("late_terminal_notice_pending") is False
             and health.get("last_late_code") in {None, "", "CONNECTION_LOST", "connection_lost"}
             and health.get("pending_approval_possible") is False, "PENDING_OR_PROTECTED_WORK")
    counters = ("pending_read_count", "outstanding_request_count", "active_caller_count", "unsettled_dispatch_count")
    _require(all(type(health.get(key)) is int and health[key] == 0 for key in counters), "PENDING_OR_UNSETTLED_WORK")
    helper, chrome = proof.get("helper_exit"), proof.get("chrome_exit")
    _require(isinstance(helper, dict) and isinstance(chrome, dict), "MISSING_EXIT_PROOF")
    _require(all(type(helper.get(key)) is int and helper[key] > 0 for key in ("pid", "parent_pid"))
             and type(chrome.get("pid")) is int and chrome["pid"] > 0 and chrome["pid"] != helper["pid"],
             "INVALID_PROCESS_IDENTITY")
    _require(all(isinstance(helper.get(key), str) and _SHA.fullmatch(helper[key])
                 for key in ("command_sha256", "executable_path_sha256")), "INVALID_HELPER_FINGERPRINT")
    _require(helper.get("before_alive_verified") is True and helper.get("exit_verified") is True
             and chrome.get("exit_verified") is True and chrome.get("authorization") == "explicit_user_restart",
             "EXIT_OR_AUTHORIZATION_UNPROVEN")
    helper_created = _utc(helper.get("created_at"))
    helper_exited = _utc(helper.get("exit_observed_at"))
    chrome_created = _utc(chrome.get("created_at"))
    window_start, window_end = _utc(chrome.get("exit_window_start")), _utc(chrome.get("exit_window_end"))
    _require(chrome_created <= window_start <= failed_at <= window_end <= observed
             and window_end - window_start <= 10 and helper_created <= failed_at
             and observed <= helper_exited <= staged_at, "EXIT_TIMELINE_MISMATCH")
    return {"schema_version": 1, "worker_id": worker, "old_backend_epoch": epoch,
            "diagnostic_observed_at": proof["diagnostic_observed_at"],
            "connection": {"browser_connection": "reconnect_required",
                "connection_gate": {"state": "failed", "fresh": True, "attempt_count": 1,
                    "deferred_for_pending_handler": False,
                    "failure": {key: failure[key] for key in ("subtype", "phase", "timestamp", "event_id")}},
                "read_recovery": {"state": "ready", "late_terminal_notice_pending": False,
                    "pending_approval_possible": False, "last_late_code": health.get("last_late_code"),
                    **{key: 0 for key in counters}}},
            "helper_exit": {key: helper[key] for key in ("pid", "created_at", "parent_pid", "command_sha256",
                "executable_path_sha256", "before_alive_verified", "exit_verified", "exit_observed_at")},
            "chrome_exit": {key: chrome[key] for key in ("authorization", "pid", "created_at", "exit_verified",
                "exit_window_start", "exit_window_end")}}


def _binding(state_dir, worker, connection):
    """Hash logical records without copying their contents into a ticket."""
    root = Path(state_dir).resolve()
    columns = {row[1] for row in connection.execute("PRAGMA table_info(gates)")}
    provenance = "provenance_json" if "provenance_json" in columns else "NULL AS provenance_json"
    cursor = connection.execute(f"SELECT worker,code,{provenance} FROM gates WHERE worker=?", (worker,))
    row = cursor.fetchone()
    _require(row is not None and row[1] == "CONSENT_REQUIRED" and row[2] is None, "NOT_LEGACY_CONSENT_GATE")
    lane = connection.execute("SELECT id,created FROM lanes WHERE id=?", (worker,)).fetchone()
    _require(lane is not None, "WORKER_MISSING")
    state = root if worker == "primary" else root / "pool-workers" / worker
    action_path = (state / "actions.sqlite").resolve()
    _require(action_path.is_relative_to(root), "JOURNAL_OUTSIDE_STATE")
    digest = hashlib.sha256()
    digest.update(_json({"state_scope": hashlib.sha256(os.path.normcase(str(root)).encode()).hexdigest(),
                         "gate": list(row), "lane": list(lane)}).encode())
    counts = {}
    def rows(db, name, sql, arguments=()):
        cursor = db.execute(sql, arguments)
        names = [item[0] for item in cursor.description]
        digest.update(_json({"table": name, "columns": names}).encode())
        count = 0
        for row in cursor:
            count += 1
            _require(count <= _MAX_ROWS, "JOURNAL_BOUND_EXCEEDED")
            record = dict(zip(names, row))
            _require(record.get("state") not in {"prepared", "in_flight"}, "ACTIVE_JOURNAL_RECORD")
            digest.update(b"\n" + _json(list(row)).encode())
        counts[name] = count
    rows(connection, "requests", "SELECT * FROM requests WHERE worker=? ORDER BY request_id", (worker,))
    with closing(_readonly(action_path)) as actions:
        actions.execute("BEGIN")
        rows(actions, "actions", "SELECT * FROM actions ORDER BY request_id")
        rows(actions, "connection_repairs", "SELECT * FROM connection_repairs ORDER BY request_id")
        actions.rollback()
    return digest.hexdigest(), counts


def inspect_migration_candidate(state_dir, worker_id):
    """Read-only SQL preflight, with no process-exit claims or staged receipts.

    SQLite may create its normal WAL/SHM coordination sidecars for a read-only
    reader; live WAL contents are included rather than using immutable mode.
    """
    worker = _worker(worker_id)
    root = Path(state_dir).resolve()
    with closing(_readonly(root / "pool.sqlite")) as connection:
        connection.execute("BEGIN")
        binding, counts = _binding(root, worker, connection)
        connection.rollback()
    return {"eligible": True, "read_only": True, "worker_id": worker,
            "binding_sha256": binding, "record_counts": counts}


def prepare_migration(state_dir, worker_id, proof, now=None):
    """Stage only after the operator verifies exact old processes have exited."""
    worker, created = _worker(worker_id), _now(now)
    checked = _proof(proof, worker, created)
    root = Path(state_dir).resolve()
    candidate = inspect_migration_candidate(root, worker)
    binding, counts = candidate["binding_sha256"], candidate["record_counts"]
    ticket_id = str(uuid.uuid4())
    ticket = {"schema_version": 1, "purpose": "retire_legacy_consent_after_authorized_chrome_exit",
              "ticket_id": ticket_id, "worker_id": worker, "created_at": created,
              "expires_at": created + _TTL, "binding_sha256": binding, "record_counts": counts,
              "proof": checked, "consent_granted": False, "action_replayed": False}
    directory = root / _DIRECTORY
    directory.mkdir(exist_ok=True)
    _require(directory.resolve().is_relative_to(root), "RECEIPT_OUTSIDE_STATE")
    path = directory / (ticket_id + ".json")
    temporary = directory / (ticket_id + ".tmp")
    with temporary.open("x", encoding="utf-8") as stream:
        stream.write(_json(ticket) + "\n")
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)
    return {"ticket_id": ticket_id, "path": str(path), "expires_at": ticket["expires_at"],
            "binding_sha256": binding, "record_counts": counts}


def apply_pending_migrations(state_dir, connection, now=None):
    """Atomically retire matching legacy markers and preserve all action rows.

    The caller owns the pool startup lock. Invalid, expired, changed, modern, or
    protected markers remain unchanged. Receipt files remain as local evidence;
    the database records consumption atomically with the one permitted deletion.
    """
    root, current = Path(state_dir).resolve(), _now(now)
    result = {"applied": 0, "already_consumed": 0, "rejected": [], "consent_granted": False,
              "browser_started": False, "action_replayed": False}
    directory = root / _DIRECTORY
    if not directory.exists():
        return result
    _require(directory.resolve().is_relative_to(root), "RECEIPT_OUTSIDE_STATE")
    _require(not connection.in_transaction, "STARTUP_TRANSACTION_ACTIVE")
    paths = sorted(directory.glob("*.json"))
    if len(paths) > _MAX_FILES:
        result["rejected"].append({"reason": "RECEIPT_SCAN_BOUND_EXCEEDED"})
        return result
    connection.execute("""CREATE TABLE IF NOT EXISTS legacy_gate_migration_receipts (
        ticket_id TEXT PRIMARY KEY, worker TEXT NOT NULL, ticket_sha256 TEXT NOT NULL,
        binding_sha256 TEXT NOT NULL, consumed_at REAL NOT NULL)""")
    for path in paths:
        ticket_id = path.stem if _UUID.fullmatch(path.stem) else None
        try:
            _require(ticket_id is not None and path.resolve().is_relative_to(root), "INVALID_RECEIPT_PATH")
            if connection.execute("SELECT 1 FROM legacy_gate_migration_receipts WHERE ticket_id=?", (ticket_id,)).fetchone():
                result["already_consumed"] += 1
                continue
            _require(path.stat().st_size <= _MAX_BYTES, "RECEIPT_TOO_LARGE")
            ticket = json.loads(path.read_text(encoding="utf-8"))
            _require(isinstance(ticket, dict) and set(ticket) == {"schema_version", "purpose", "ticket_id", "worker_id",
                     "created_at", "expires_at", "binding_sha256", "record_counts", "proof", "consent_granted", "action_replayed"}
                     and type(ticket.get("schema_version")) is int and ticket["schema_version"] == 1
                     and ticket.get("ticket_id") == ticket_id
                     and ticket.get("purpose") == "retire_legacy_consent_after_authorized_chrome_exit"
                     and ticket.get("consent_granted") is False and ticket.get("action_replayed") is False,
                     "INVALID_RECEIPT")
            worker = _worker(ticket.get("worker_id"))
            created, expires = _now(ticket.get("created_at")), _now(ticket.get("expires_at"))
            _require(created <= current <= expires and expires - created == _TTL, "RECEIPT_EXPIRED_OR_FUTURE")
            proof = _proof(ticket.get("proof"), worker, created)
            _require(proof == ticket["proof"], "UNSANITIZED_RECEIPT")
            _require(isinstance(ticket.get("binding_sha256"), str) and _SHA.fullmatch(ticket["binding_sha256"]),
                     "INVALID_BINDING")
            connection.execute("BEGIN IMMEDIATE")
            try:
                binding, counts = _binding(root, worker, connection)
                _require(binding == ticket["binding_sha256"] and counts == ticket.get("record_counts"), "JOURNALS_CHANGED")
                changed = connection.execute("DELETE FROM gates WHERE worker=? AND code='CONSENT_REQUIRED' AND provenance_json IS NULL",
                                             (worker,)).rowcount
                _require(changed == 1, "GATE_CHANGED")
                audit = {**ticket, "operator_evidence": True, "connection_authorized": False,
                         "actions_preserved": True, "consumed_at": current}
                connection.execute("INSERT INTO gate_events(id,worker,kind,code,evidence_json,created) VALUES(?,?,?,?,?,?)",
                    (ticket_id, worker, "legacy_consent_retired", "CONSENT_REQUIRED", _json(audit), current))
                connection.execute("INSERT INTO legacy_gate_migration_receipts VALUES(?,?,?,?,?)",
                    (ticket_id, worker, hashlib.sha256(_json(ticket).encode()).hexdigest(), binding, current))
                connection.commit()
            except BaseException:
                connection.rollback()
                raise
            result["applied"] += 1
        except (MigrationRejected, OSError, ValueError, TypeError, KeyError, sqlite3.Error) as error:
            result["rejected"].append({"ticket_id": ticket_id,
                "reason": str(error) if isinstance(error, MigrationRejected) else "RECEIPT_UNAVAILABLE_OR_INVALID"})
    return result
