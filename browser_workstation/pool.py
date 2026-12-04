"""Bounded, independent browser lanes with one durable coordination ledger.

The registry never holds its mutex while invoking a browser. Each lane keeps its
own Controller and original action journal. Ordinary failures preserve unrelated
work; unclassified or upstream access stops remain shared restrictions.
The primary lane deliberately retains the pre-pool state directory.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
from pathlib import Path
import re
import secrets
import sqlite3
import threading
import time
import uuid

from .backend import GoogleBackend
from .core import Controller, CoreError
from .legacy_gate_migration import apply_pending_migrations
from .pool_cancel import cancel_pending, restore_canceled
from .recovery import OPERATIONS, safe_failure_diagnostics
from .retired_attempts import RetirementRejected, load_retired_attempt, retired_connection


_INPUT = {"click", "fill", "navigate", "upload", "press_key", "drag"}
_REQUEST = _INPUT | {"open_page", "repair_connection"}
_LOCAL = {"status", "receipt", "recovery_status", "recovery_plan", "pause", "resume", "release"}
_PAUSED_ALLOWED = _LOCAL | {"list_pages", "observe", "screenshot", "reconcile", "reconcile_closed"}
_STOP = {"ACCESS_DENIED", "POLICY_DENIED", "AUTH_REQUIRED", "AUTHENTICATION_REQUIRED", "CONSENT_REQUIRED",
         "PERMISSION_DENIED", "SECURITY_STOP", "NOT_ENROLLED", "DENIED", "DIALOG_OPEN"}
_UNSETTLED = {"prepared", "in_flight", "unknown"}
_IDENTIFIER = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
_LOCAL_SCOPE_CHECKS = {("enrollment_scope", "destination_origin_outside_scope"),
                       ("document_identity", "frame_origin_outside_scope")}


def failure(code, message, *, ambiguous=False):
    return {"ok": False, "error": {"code": code, "message": message,
                                    "ambiguous": ambiguous}, "ambiguous": ambiguous, "dispatched": False}


@dataclass
class Lane:
    id: str
    controller: Controller
    backend: object
    busy: bool = False
    busy_since: float = 0.0
    last_used: float = 0.0
    connection: dict = field(default_factory=lambda: {"browser_connection": "idle"})
    snapshot: dict = field(default_factory=dict)
    stop_code: str | None = None
    unhealthy: bool = False
    control_generation: int = 0
    gate_provenance: dict = field(default_factory=dict)
    gate_refreshing: bool = False
    gate_checked_at: float | None = None
    gate_checked_clock: float | None = None
    gate_refresh_reason: str = "not_observed_since_startup"
    gate_is_fresh: bool = False
    retired_receipt: dict = field(default_factory=dict)


class PoolSupervisor:
    """Authenticated actor affinity, shared target fencing, bounded helpers.

    There is no lease stealing, profile cloning, automatic action replay, or
    browser/OS restart here. One extra lane is reserved for explicit recovery.
    Window eviction is limited to backend-proven XyFlow-created targets.
    """

    def __init__(self, config, *, backend_factory=GoogleBackend, controller_factory=Controller,
                 clock=None, wall_clock=None):
        self.config = dict(config)
        self.state_dir = Path(config["state_dir"])
        self.clock = clock or time.monotonic
        self.wall_clock = wall_clock or time.time
        self.max_workers = config.get("pool_max_workers", 8)
        self.max_windows = config.get("pool_max_windows", 8)
        if type(self.max_workers) is not int or not 2 <= self.max_workers <= 32:
            raise ValueError("pool_max_workers must be an integer between 2 and 32")
        if type(self.max_windows) is not int or not 1 <= self.max_windows <= 32:
            raise ValueError("pool_max_windows must be an integer between 1 and 32")
        self.stalled_after = max(30, float(config.get("pool_stalled_after_seconds", 120)))
        self._backend_factory = backend_factory
        self._controller_factory = controller_factory
        self._lock = threading.RLock()
        self._lanes = {}
        self._leases = {}
        self._retiring_targets = set()
        self._owner_liveness = None
        self._starting = None
        self._closed = False
        self._journal_fault = False
        self._paused = False
        self._control_generation = 0
        self._gate_refresh_cursor = 0
        # Claim the legacy controller lock first, before touching shared registry.
        primary = self._construct("primary", self.state_dir)
        self._lanes["primary"] = primary
        try:
            self._db = sqlite3.connect(self.state_dir / "pool.sqlite", timeout=5,
                                       isolation_level=None, check_same_thread=False)
            self._db.row_factory = sqlite3.Row
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.execute("PRAGMA synchronous=FULL")
            self._db.executescript("""
                CREATE TABLE IF NOT EXISTS lanes (id TEXT PRIMARY KEY, created REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS affinity (actor TEXT PRIMARY KEY, worker TEXT NOT NULL, updated REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS history (actor TEXT NOT NULL, worker TEXT NOT NULL, PRIMARY KEY(actor,worker));
                CREATE TABLE IF NOT EXISTS gates (worker TEXT PRIMARY KEY, code TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS gate_events (
                  id TEXT PRIMARY KEY, worker TEXT NOT NULL, kind TEXT NOT NULL,
                  code TEXT NOT NULL, evidence_json TEXT NOT NULL, created REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS requests (
                  request_id TEXT PRIMARY KEY, actor TEXT NOT NULL, worker TEXT NOT NULL,
                  operation TEXT NOT NULL, kind TEXT NOT NULL, state TEXT NOT NULL,
                  target_id TEXT, reconciliation TEXT, result_json TEXT);
                CREATE TABLE IF NOT EXISTS windows (
                  id TEXT PRIMARY KEY, worker TEXT NOT NULL, window_id INTEGER,
                  targets_json TEXT NOT NULL, last_used REAL NOT NULL, state TEXT NOT NULL);
            """)
            self._db.execute("INSERT OR IGNORE INTO lanes VALUES ('primary',?)", (self.wall_clock(),))
            self._db.execute("UPDATE requests SET state='unknown' WHERE state IN ('prepared','in_flight')")
            self._db.execute("INSERT OR IGNORE INTO history SELECT actor,worker FROM affinity")
            columns = {row[1] for row in self._db.execute("PRAGMA table_info(requests)")}
            if "fingerprint" not in columns:
                self._db.execute("ALTER TABLE requests ADD COLUMN fingerprint TEXT")
            gate_columns = {row[1] for row in self._db.execute("PRAGMA table_info(gates)")}
            if "provenance_json" not in gate_columns:
                self._db.execute("ALTER TABLE gates ADD COLUMN provenance_json TEXT")
            # This consumes only a short-lived operator-staged legacy receipt.
            # It runs before journal synchronization can add routing rows, and
            # never interprets an idle/missing helper as a canceled approval.
            self._legacy_gate_migration = apply_pending_migrations(self.state_dir, self._db, now=self.wall_clock())
            for row in self._db.execute("SELECT id FROM lanes WHERE id != 'primary'").fetchall():
                worker = row["id"]
                if not re.fullmatch(r"lane-[a-f0-9]{16}", worker):
                    raise ValueError("Invalid persisted worker identifier")
                self._lanes[worker] = self._construct(worker, self.state_dir / "pool-workers" / worker)
            # All journals are indexed before accepting any new target mutation.
            for lane in self._lanes.values():
                self._synchronize(lane)
                stop = self._db.execute("SELECT code,provenance_json FROM gates WHERE worker=?", (lane.id,)).fetchone()
                if stop:
                    lane.stop_code = stop["code"]
                    try:
                        provenance = json.loads(stop["provenance_json"]) if stop["provenance_json"] else None
                    except (TypeError, ValueError):
                        provenance = None
                    lane.gate_provenance = provenance if isinstance(provenance, dict) else {"source": "legacy_unattributed"}
                restore_canceled(self, lane)
                retired = load_retired_attempt(self._db, lane.id)
                if retired:
                    # Offline retirement ends only this obsolete requester.
                    # It cannot grant consent, settle inputs, or clear a gate.
                    lane.retired_receipt = retired
                    lane.connection = retired_connection(retired)
                    lane.unhealthy = True
                    lane.gate_refresh_reason = "persisted_obsolete_requester_retirement"
                    lane.gate_is_fresh = False
            paused = self._db.execute("SELECT value FROM settings WHERE key='paused'").fetchone()
            self._paused = paused["value"] == "true" if paused else any(lane.snapshot.get("paused") for lane in self._lanes.values())
            self._db.execute("INSERT OR REPLACE INTO settings VALUES ('paused',?)", ("true" if self._paused else "false",))
            for window in self._db.execute("SELECT * FROM windows WHERE state='open' ORDER BY last_used DESC,id DESC").fetchall():
                restore = getattr(self._lanes[window["worker"]].backend, "restore_managed_ownership", None)
                if restore:
                    try:
                        restore(window["window_id"], json.loads(window["targets_json"]))
                    except Exception as error:
                        if getattr(error, "code", None) != "managed_window_changed":
                            raise
                        # Chrome can reuse a numeric window ID after a browser
                        # restart. Conflicting old ownership is not a reason to
                        # disable every healthy lane or close a new human tab.
                        # Retain the bounded record; retirement still needs proof.
        except BaseException:
            for lane in self._lanes.values():
                lane.controller.close()
            if hasattr(self, "_db"):
                self._db.close()
            raise

    def _construct(self, worker, state_dir):
        config = {**self.config, "state_dir": str(state_dir)}
        backend = self._backend_factory(config)
        try:
            controller = self._controller_factory(backend, state_dir, clock=self.clock,
                                                   owner_liveness=self._owner_liveness)
        except BaseException:
            backend.close()
            raise
        return Lane(worker, controller, backend, last_used=self.clock())

    def set_owner_liveness(self, resolver):
        with self._lock:
            self._owner_liveness = resolver
            for lane in self._lanes.values():
                lane.controller._owner_liveness = resolver

    def _synchronize(self, lane):
        snapshot = lane.controller.coordination_snapshot()
        if snapshot.get("busy"):
            return
        lane.snapshot = snapshot
        if not snapshot.get("journal_available", True):
            self._journal_fault = True
        for action in snapshot.get("actions", []):
            original = self._db.execute("SELECT actor,worker,operation FROM requests WHERE request_id=?",
                                        (action["request_id"],)).fetchone()
            identity = (action["client_id"], lane.id, action["operation"])
            if original and tuple(original) != identity:
                raise ValueError("Conflicting durable request ownership across worker journals")
            self._db.execute("INSERT OR IGNORE INTO affinity VALUES (?,?,?)", (action["client_id"], lane.id, self.wall_clock()))
            self._db.execute("INSERT OR IGNORE INTO history VALUES (?,?)", (action["client_id"], lane.id))
            self._db.execute("""INSERT INTO requests
                (request_id,actor,worker,operation,kind,state,target_id,reconciliation)
                VALUES (?,?,?,?, 'action',?,?,?)
                ON CONFLICT(request_id) DO UPDATE SET state=excluded.state,
                  target_id=excluded.target_id,reconciliation=excluded.reconciliation""",
                (action["request_id"], action["client_id"], lane.id, action["operation"], action["state"],
                 action.get("target_id"), action.get("reconciliation")))

    def _prune(self):
        now = self.clock()
        self._leases = {target: lease for target, lease in self._leases.items() if lease["expires"] > now}

    def _gate(self):
        blockers = self._blocking_workers()
        return blockers[0]["worker_id"] if blockers else None

    def _gate_failure(self, message):
        blockers = self._blocking_workers()
        code = blockers[0]["code"] if blockers else "CONNECTION_STARTING"
        if self._stop_priority(code) >= 100:
            public_code = "POOL_ACCESS_DENIED"
            message = "An enforced access stop remains unresolved. Changing actors or workers cannot resolve it."
        elif code in {"AUTH_REQUIRED", "AUTHENTICATION_REQUIRED"}:
            public_code = "POOL_AUTH_REQUIRED"
            message = "An authentication requirement remains unresolved; a new connection is not a remedy."
        elif code == "DIALOG_OPEN":
            public_code = "POOL_DIALOG_OPEN"
            message = "An observed dialog stop remains unresolved. Inspect its supported resolution."
        else:
            public_code = "POOL_APPROVAL_PENDING"
        result = failure(public_code, message)
        result["blocking_workers"] = blockers
        result["next_step"] = (blockers[0]["next_step"] if blockers else
                               "browser_pool_status_refreshes_existing_gate_evidence_without_starting_connections")
        return result

    def _protected_failure(self):
        # A connected transport does not revoke an operation denial. Until its
        # controlling scope is established, every actor/worker observes the
        # same restriction; selecting a healthy sibling is not authorization.
        if any(item["code"] not in {"CONSENT_REQUIRED", "CONNECTION_STARTING"}
               for item in self._blocking_workers()):
            return self._gate_failure("An access stop remains unresolved.")
        return None

    @staticmethod
    def _stop_priority(code):
        if code in {"ACCESS_DENIED", "POLICY_DENIED", "PERMISSION_DENIED", "SECURITY_STOP", "NOT_ENROLLED", "DENIED"}:
            return 100
        if code in {"AUTH_REQUIRED", "AUTHENTICATION_REQUIRED"}:
            return 90
        if code == "DIALOG_OPEN":
            return 80
        return 10 if code == "CONSENT_REQUIRED" else 0

    def _blocking_workers(self):
        blockers = []
        for lane in self._lanes.values():
            gate = lane.connection.get("connection_gate", {})
            state = lane.connection.get("browser_connection")
            code = lane.stop_code
            if not code and (state in {"access_denied", "auth_required"} or gate.get("state") in {"denied", "auth_required"}):
                code = "AUTH_REQUIRED" if "auth_required" in {state, gate.get("state")} else "ACCESS_DENIED"
            if not code and (state == "awaiting_authorization" or gate.get("state") in {"pending", "awaiting_authorization"}):
                code = "CONSENT_REQUIRED"
            if code or self._starting == lane.id:
                reason = "protected_stop" if code and code != "CONSENT_REQUIRED" else "existing_consent_attempt" if code else "connection_start_in_progress"
                diagnostics = safe_failure_diagnostics(lane.gate_provenance.get("diagnostics"))
                denial = self._stop_priority(code) >= 100
                attributed = bool(diagnostics.get("phase") and diagnostics.get("reason"))
                next_step = ("authoritative_denial_resolution_required" if attributed else "legacy_denial_evidence_required") if denial else (
                    "resolve_observed_access_stop" if code and code != "CONSENT_REQUIRED" else
                    "inspect_existing_approval_or_refresh_evidence")
                blockers.append({"worker_id": lane.id, "code": code or "CONNECTION_STARTING", "reason": reason,
                    "refreshing": lane.gate_refreshing, "busy": lane.busy,
                    "gate_fresh": lane.gate_is_fresh,
                    "checked_at": lane.gate_checked_at,
                    "age_seconds": max(0, self.clock() - lane.gate_checked_clock) if lane.gate_checked_clock is not None else None,
                    "refresh_reason": lane.gate_refresh_reason, "provenance": lane.gate_provenance.get("source", "unattributed"),
                    "diagnostics": diagnostics,
                    "restriction_scope": "unclassified" if denial else "connection_gate",
                    "evidence_completeness": "operation_diagnostics_available_scope_unproven" if denial and attributed else
                                             "denial_origin_and_scope_unproven" if denial else "connection_lifecycle",
                    "next_step": next_step, "priority": self._stop_priority(code)})
        blockers.sort(key=lambda item: (-item["priority"], item["worker_id"]))
        for item in blockers:
            item.pop("priority")
        return blockers

    @staticmethod
    def _attempt_identity(gate):
        attempt = gate.get("attempt")
        if not isinstance(attempt, dict) or type(gate.get("attempt_count")) is not int or gate["attempt_count"] != 1:
            return None
        try:
            helper = uuid.UUID(attempt["helper_instance"]).hex
            attempt_id = uuid.UUID(attempt["attempt_id"]).hex
        except (ValueError, TypeError, KeyError, AttributeError):
            return None
        return {"helper_instance": helper, "attempt_id": attempt_id}

    @staticmethod
    def _settled_health(connection):
        health = connection.get("read_recovery", {})
        return (isinstance(health, dict) and health.get("state") == "ready"
                and all(type(health.get(key)) is int and health[key] == 0 for key in
                        ("pending_read_count", "outstanding_request_count", "active_caller_count", "unsettled_dispatch_count"))
                and health.get("pending_approval_possible") is False
                and health.get("late_terminal_notice_pending") is False
                and str(health.get("last_late_code", "")).upper() not in _STOP)

    def _refresh_blocking_gates(self):
        """Observe at most two blocked lanes, without starting any connection.

        Each controller diagnostic has a bounded existing-helper status request.
        Two calls cap the per-check work at four seconds; round-robin selection
        prevents one stale worker hiding another. A busy lane is never waited on.
        """
        with self._lock:
            if self._closed:
                return
            candidates = [self._lanes[item["worker_id"]] for item in self._blocking_workers()]
            if not candidates:
                return
            offset = self._gate_refresh_cursor % len(candidates)
            candidates = candidates[offset:] + candidates[:offset]
            self._gate_refresh_cursor += min(2, len(candidates))
            selected = []
            for lane in candidates:
                if lane.busy or lane.gate_refreshing:
                    lane.gate_refresh_reason = "worker_busy" if lane.busy else "refresh_in_progress"
                    lane.gate_is_fresh = False
                    continue
                lane.gate_refreshing = True
                selected.append(lane)
                if len(selected) == 2:
                    break
        for lane in selected:
            try:
                diagnose = getattr(lane.controller, "connection_diagnostics", None)
                evidence = diagnose() if diagnose else {"connection_observed": False}
                with self._lock:
                    if evidence.get("connection_observed") is True and isinstance(evidence.get("connection"), dict):
                        self._apply_connection_evidence(lane, evidence["connection"], {}, source="nonstarting_diagnostic")
                    else:
                        lane.gate_refresh_reason = "controller_busy" if evidence.get("busy") else "evidence_unavailable"
                        lane.gate_is_fresh = False
            except sqlite3.Error:
                with self._lock:
                    self._journal_fault = True
                    lane.gate_refresh_reason = "journal_unavailable"
                    lane.gate_is_fresh = False
            except Exception:
                with self._lock:
                    lane.gate_refresh_reason = "evidence_unavailable"
                    lane.gate_is_fresh = False
            finally:
                with self._lock:
                    lane.gate_refreshing = False

    @staticmethod
    def _connected(lane):
        return lane.connection.get("browser_connection") in {"connected", "owned_test"}

    @staticmethod
    def _pending_backend_work(lane):
        health = lane.connection.get("read_recovery", {})
        return isinstance(health, dict) and any(type(health.get(key)) is int and health[key] > 0 for key in
            ("pending_read_count", "outstanding_request_count", "active_caller_count", "unsettled_dispatch_count"))

    def _connected_reuse_state(self, lane):
        """Choose a connection, not ownership of any target or prior action.

        Leases and old uncertain receipts retain their per-target fences. They
        do not prevent an independent actor from reading inventory or operating
        an unrelated target. A busy approved connection is a wait candidate,
        never authority to send overlapping calls or start another approval.
        """
        if lane.unhealthy or lane.stop_code or not self._connected(lane):
            return None
        health = lane.connection.get("read_recovery", {})
        gate = lane.connection.get("connection_gate", {})
        if (not isinstance(health, dict) or not isinstance(gate, dict)
                or gate.get("state") in {"pending", "awaiting_authorization", "denied", "auth_required"}
                or health.get("pending_approval_possible") is True
                or health.get("late_terminal_notice_pending") is True
                or str(health.get("last_late_code", "")).upper() in _STOP):
            return None
        if lane.busy or lane.gate_refreshing or self._pending_backend_work(lane):
            return "busy"
        if not self._settled_health(lane.connection):
            return None
        state = lane.controller.coordination_snapshot()
        if state.get("busy"):
            return "busy"
        if (state.get("closed") or state.get("paused") or state.get("journal_available") is not True
                or state.get("repair_pending")):
            return None
        return "ready"

    def _preferred_connected(self, *, exclude=None, allow_busy=False):
        candidates = [(self._connected_reuse_state(lane), lane) for lane in self._lanes.values() if lane is not exclude]
        ready = [lane for state, lane in candidates if state == "ready"]
        waiting = [lane for state, lane in candidates if state == "busy"] if allow_busy else []
        return min(ready or waiting, key=lambda item: item.last_used) if ready or waiting else None

    def _can_rebind_to_existing(self, lane, actor):
        """An unused/settled failed lane can yield affinity, never its work.

        This is consulted only for a new inventory read or explicit workspace
        selection. Existing requests still route to their original worker.
        """
        if lane.busy or lane.gate_refreshing or lane.stop_code:
            return False
        state = lane.controller.coordination_snapshot()
        if (state.get("busy") or state.get("closed") or state.get("paused")
                or state.get("journal_available") is not True or state.get("leases")
                or state.get("repair_pending")):
            return False
        if self._db.execute("SELECT 1 FROM requests WHERE worker=? "
            "AND state IN ('prepared','in_flight') AND reconciliation IS NULL LIMIT 1",
            (lane.id,)).fetchone():
            return False
        connection = lane.connection
        gate = connection.get("connection_gate", {})
        health = connection.get("read_recovery", {})
        if not isinstance(gate, dict) or not isinstance(health, dict):
            return False
        if (self._pending_backend_work(lane) or health.get("pending_approval_possible") is True
                or health.get("late_terminal_notice_pending") is True
                or str(health.get("last_late_code", "")).upper() in _STOP):
            return False
        if (connection.get("browser_connection") == "idle" and gate.get("state") == "idle"
                and gate.get("attempt_count") == 0):
            # Legacy versions allocated affinity during status. That incidental
            # choice is movable, but an explicit workspace or recorded request
            # is deliberate actor history and stays pinned until recovery.
            has_work = self._db.execute("SELECT 1 FROM requests WHERE worker=? AND actor=? LIMIT 1",
                                        (lane.id, actor)).fetchone() is not None
            return not has_work and (health.get("state") == "not_started" or self._settled_health(connection))
        attempt = gate.get("attempt", {})
        failure_evidence = gate.get("failure", {})
        return (connection.get("browser_connection") in {"reconnect_required", "failed"}
                and gate.get("state") == "failed" and gate.get("fresh") is True
                and gate.get("deferred_for_pending_handler") is False
                and isinstance(attempt, dict) and attempt.get("settled") is True
                and attempt.get("outcome") == "transport_failed"
                and attempt.get("terminal_source") in {"node_transport_error", "browser_disconnected"}
                and isinstance(failure_evidence, dict) and failure_evidence.get("subtype") in {
                    "connection_timeout", "endpoint_unavailable", "transport_disconnected", "connection_failed"}
                and self._settled_health(connection))

    def _can_explicitly_leave_canceled(self, lane):
        """Prove a canceled source may yield to an explicit workspace choice.

        This never revives its helper. Inventory cannot use this exception:
        only an explicit replacement may select an already-approved sibling.
        """
        if (lane.busy or lane.gate_refreshing or lane.stop_code or not lane.unhealthy
                or lane.connection.get("browser_connection") != "canceled"
                or lane.gate_provenance.get("source") != "explicit_cancellation"):
            return False
        request_id = lane.gate_provenance.get("request_id")
        if not isinstance(request_id, str) or not _IDENTIFIER.fullmatch(request_id):
            return False
        gate = lane.connection.get("connection_gate", {})
        health = lane.connection.get("read_recovery", {})
        if not isinstance(gate, dict) or not isinstance(health, dict):
            return False
        identity, attempt = self._attempt_identity(gate), gate.get("attempt", {})
        if (identity is None or gate.get("state") != "canceled" or gate.get("fresh") is not True
                or gate.get("deferred_for_pending_handler") is not False or attempt.get("settled") is not True
                or attempt.get("outcome") != "canceled" or attempt.get("terminal_source") != "owned_helper_exit"
                or gate.get("failure") or gate.get("cancellation")
                or health.get("owned_helper_exit_observed") is not True
                or health.get("state") != "fatal" or health.get("late_terminal_notice_pending") is not False
                or health.get("pending_approval_possible") is True or str(health.get("last_late_code", "")).upper() in _STOP
                or any(type(health.get(key)) is not int or health[key] != 0 for key in
                    ("pending_read_count", "outstanding_request_count", "active_caller_count", "unsettled_dispatch_count"))):
            return False
        state = lane.controller.coordination_snapshot()
        self._prune()
        if (state.get("busy") or state.get("closed") or state.get("paused")
                or state.get("journal_available") is not True or state.get("leases")
                or state.get("unresolved") or state.get("repair_pending")
                or any(lease["worker"] == lane.id for lease in self._leases.values())):
            return False
        if self._db.execute("SELECT 1 FROM requests WHERE worker=? "
            "AND state IN ('prepared','in_flight','unknown') AND reconciliation IS NULL LIMIT 1", (lane.id,)).fetchone():
            return False
        row = self._db.execute("SELECT result_json FROM requests WHERE request_id=? AND worker=? "
            "AND kind='cancel' AND state='succeeded'", (request_id, lane.id)).fetchone()
        try:
            receipt = json.loads(row["result_json"]) if row else None
            return (isinstance(receipt, dict) and receipt.get("ok") is True and receipt.get("state") == "canceled"
                and receipt.get("worker_id") == lane.id and receipt.get("request_id") == request_id
                and receipt.get("owned_helper_exit_verified") is True and receipt.get("reader_drained") is True
                and all(receipt.get(key) is False for key in ("consent_granted", "replacement_started", "browser_close_requested"))
                and all(isinstance(receipt.get(key), str) and uuid.UUID(receipt[key]).hex == identity[key]
                        for key in ("helper_instance", "attempt_id")))
        except (ValueError, TypeError, AttributeError):
            return False

    def _can_explicitly_leave_retired(self, lane):
        """Select another worker only from validated, quiet offline retirement.

        This is not proof of reader drain and never resumes the retired helper.
        Original action journals, actor history and any access stops survive.
        """
        if (lane.busy or lane.gate_refreshing or lane.stop_code or not lane.unhealthy
                or lane.connection.get("browser_connection") != "retired_obsolete_requester"):
            return False
        try:
            receipt = load_retired_attempt(self._db, lane.id)
        except RetirementRejected:
            return False
        if (not receipt or receipt != lane.retired_receipt
                or lane.connection != retired_connection(receipt)):
            return False
        state = lane.controller.coordination_snapshot()
        self._prune()
        if (state.get("busy") or state.get("closed") or state.get("paused")
                or state.get("journal_available") is not True or state.get("leases")
                or state.get("unresolved") or state.get("repair_pending")
                or any(lease["worker"] == lane.id for lease in self._leases.values())):
            return False
        return self._db.execute("SELECT 1 FROM requests WHERE worker=? "
            "AND state IN ('prepared','in_flight','unknown') AND reconciliation IS NULL LIMIT 1", (lane.id,)).fetchone() is None

    def _lane_for(self, actor, *, allocate=False, replace=False, prefer_existing=False, independent=False):
        row = self._db.execute("SELECT worker FROM affinity WHERE actor=?", (actor,)).fetchone()
        old = self._lanes[row["worker"]] if row else None
        if old and not replace:
            if allocate and prefer_existing and not self._gate() and self._can_rebind_to_existing(old, actor):
                lane = self._preferred_connected(exclude=old, allow_busy=not independent)
                if lane:
                    self._db.execute("INSERT OR REPLACE INTO affinity VALUES (?,?,?)", (actor, lane.id, self.wall_clock()))
                    self._db.execute("INSERT OR IGNORE INTO history VALUES (?,?)", (actor, lane.id))
                    return lane, None
            return old, None
        if not allocate:
            return old or self._lanes["primary"], None
        protected = self._protected_failure()
        if protected:
            return None, protected
        if self._paused:
            return None, failure("PAUSED", "The operator paused the shared browser pool. Resume explicitly before allocation or input.")
        if self._gate():
            # A pending approval is a connection-creation gate, not a reason to
            # deny a new observer access to an already-connected healthy lane.
            lane = self._preferred_connected(exclude=old, allow_busy=not independent)
            if lane and not replace:
                self._db.execute("INSERT OR REPLACE INTO affinity VALUES (?,?,?)", (actor, lane.id, self.wall_clock()))
                self._db.execute("INSERT OR IGNORE INTO history VALUES (?,?)", (actor, lane.id))
                return lane, None
            return None, self._gate_failure("A connection approval or access stop is already pending. Do not create another connection.")
        explicit_canceled = False
        explicit_retired = False
        if replace and old:
            stalled = old.busy and self.clock() - old.busy_since >= self.stalled_after
            if not (old.unhealthy or stalled):
                return None, failure("WORKER_HEALTHY", "This worker has no observed connection failure or expired in-flight deadline.")
            if old.stop_code:
                return None, self._gate_failure("An access stop cannot be bypassed by worker replacement.")
            if old.connection.get("browser_connection") == "canceled":
                explicit_canceled = self._can_explicitly_leave_canceled(old)
                if not explicit_canceled:
                    return None, failure("CANCELED_SOURCE_UNPROVEN", "The canceled worker lacks quiet, durable exit proof. No replacement connection was selected or started.")
            if old.connection.get("browser_connection") == "retired_obsolete_requester":
                explicit_retired = self._can_explicitly_leave_retired(old)
                if not explicit_retired:
                    return None, failure("RETIRED_SOURCE_UNPROVEN", "The retired requester lacks quiet, validated durable retirement evidence. No replacement was selected or started.")
        if (old is None and not replace) or (replace and old is not None and
                (explicit_canceled or explicit_retired or self._can_rebind_to_existing(old, actor))):
            # A new observer should not trigger another Chrome consent attempt
            # merely because the pool has room for a second helper. Ordinary
            # callers wait for an approved busy lane; an explicit independent
            # workspace/recovery request can still allocate a separate helper.
            lane = self._preferred_connected(exclude=old, allow_busy=not independent and (not replace or explicit_canceled or explicit_retired))
            if lane:
                self._db.execute("INSERT OR REPLACE INTO affinity VALUES (?,?,?)", (actor, lane.id, self.wall_clock()))
                self._db.execute("INSERT OR IGNORE INTO history VALUES (?,?)", (actor, lane.id))
                return lane, None
        assigned = {r["worker"] for r in self._db.execute("SELECT worker FROM affinity")}
        available = [lane for lane in self._lanes.values()
                     if lane is not old and lane.id not in assigned and not lane.busy and not lane.gate_refreshing and not lane.unhealthy]
        lane = min(available, key=lambda item: item.last_used) if available else None
        capacity = self.max_workers if replace else self.max_workers - 1
        if lane is None and len(self._lanes) < capacity:
            worker = "lane-" + secrets.token_hex(8)
            lane = self._construct(worker, self.state_dir / "pool-workers" / worker)
            self._db.execute("INSERT INTO lanes VALUES (?,?)", (worker, self.wall_clock()))
            self._lanes[worker] = lane
            self._synchronize(lane)
        if lane is None:
            # Reuse an idle healthy lane, never retire another actor's active work.
            available = [item for item in self._lanes.values() if item is not old and not item.busy and not item.gate_refreshing
                         and not item.unhealthy and item.controller.is_idle()]
            lane = min(available, key=lambda item: item.last_used) if available else None
        if lane is None:
            return None, failure("POOL_CAPACITY", "All bounded workers are busy or unavailable. Existing independent workers remain usable.")
        self._db.execute("INSERT OR REPLACE INTO affinity VALUES (?,?,?)", (actor, lane.id, self.wall_clock()))
        self._db.execute("INSERT OR IGNORE INTO history VALUES (?,?)", (actor, lane.id))
        return lane, None

    def _pool_status(self, actor):
        self._prune()
        row = self._db.execute("SELECT worker FROM affinity WHERE actor=?", (actor,)).fetchone()
        blockers = self._blocking_workers()
        return {"ok": True, "worker_id": row["worker"] if row else "primary", "max_workers": self.max_workers,
                "recovery_reserve": 1, "workers": [{"worker_id": lane.id, "busy": lane.busy,
                    "busy_seconds": round(max(0, self.clock() - lane.busy_since), 3) if lane.busy else 0,
                    "connection": lane.connection.get("browser_connection", "idle"), "unhealthy": lane.unhealthy,
                    "gate_refreshing": lane.gate_refreshing, "gate_refresh_reason": lane.gate_refresh_reason,
                    "gate_checked_at": lane.gate_checked_at, "epoch": lane.snapshot.get("epoch"),
                    "connection_attempt": Controller._connection_attempt_fields(lane.connection.get("connection_gate", {}).get("attempt"))}
                    for lane in self._lanes.values()], "worker_count": len(self._lanes),
                "managed_window_count": self._db.execute("SELECT COUNT(*) FROM windows WHERE state!='closed'").fetchone()[0],
                "max_managed_windows": self.max_windows,
                "approval_pending": any(item["code"] in {"CONSENT_REQUIRED", "CONNECTION_STARTING"} for item in blockers),
                "access_restricted": any(item["code"] not in {"CONSENT_REQUIRED", "CONNECTION_STARTING"} for item in blockers),
                "blocking_workers": blockers,
                "gate_refresh": {"nonstarting": True, "maximum_workers_per_check": 2,
                                 "maximum_backend_wait_seconds": 4, "busy_workers_skipped": True},
                "legacy_gate_migration": {"applied": self._legacy_gate_migration["applied"],
                    "already_consumed": self._legacy_gate_migration["already_consumed"],
                    "rejected_count": len(self._legacy_gate_migration["rejected"]), "consent_granted": False},
                "paused": self._paused,
                "journal_available": not self._journal_fault,
                "receipt_routing": "original_authenticated_actor_and_worker", "automatic_action_replay": False,
                "managed_window_affinity": "explicit_workspace_windows_only", "model_calls": 0}

    def _unsettled_target(self, target):
        return self._db.execute("SELECT 1 FROM requests WHERE target_id=? AND state IN ('prepared','in_flight','unknown') "
                                "AND reconciliation IS NULL LIMIT 1", (target,)).fetchone() is not None

    def _target_allowed(self, target, *, actor=None, worker=None):
        self._prune()
        if self._journal_fault:
            return failure("POOL_JOURNAL_UNAVAILABLE", "Shared target ownership cannot be verified; independent reads remain available.")
        if not target:
            return failure("TARGET_IDENTITY_UNPROVEN", "A fresh stable target identity is required before shared input.")
        if target in self._retiring_targets:
            return failure("TARGET_RETIRING", "This managed target is being retired. Obtain a fresh page list before continuing.")
        if self._db.execute("SELECT 1 FROM requests WHERE target_id IS NULL AND operation IN ('click','fill','navigate','upload','press_key','drag') "
                            "AND state IN ('prepared','in_flight','unknown') AND reconciliation IS NULL LIMIT 1").fetchone():
            return failure("TARGET_UNCERTAINTY_UNSCOPED", "A legacy unsettled input lacks stable target identity. Reads remain available; its scope must be resolved before new target input.", ambiguous=True)
        lease = self._leases.get(target)
        if lease and (lease["actor"], lease["worker"]) != (actor, worker):
            return failure("TARGET_LEASE_BUSY", "Another worker holds this stable target. Use an independent target or wait for its lease.")
        if self._unsettled_target(target):
            return failure("TARGET_UNSETTLED", "This target has an unsettled action. Its original receipt is preserved; unrelated targets remain available.", ambiguous=True)
        return None

    def _refresh_connection(self, lane, result, *, operation=None):
        if lane.connection.get("browser_connection") in {"canceled", "retired_obsolete_requester"}:
            # Persisted explicit cancellation is not reset by a reconstructed,
            # never-started backend's idle status after coordinator restart.
            return
        connection = getattr(lane.backend, "connection_status", None)
        if connection:
            try:
                observed = connection()
            except Exception:
                observed = None
        else:
            observed = {"browser_connection": "connected"}
        with self._lock:
            self._apply_connection_evidence(lane, observed, result, source="operation_status", operation=operation)

    def _apply_connection_evidence(self, lane, observed, result, *, source, operation=None):
        """Apply fresh attempt proof without converting failure into permission.

        The caller holds only the short registry lock; no browser calls occur.
        A consent marker belongs to one helper/attempt. Idle, missing helper,
        deferred status, caller timeout, or a different attempt cannot clear it.
        """
        code = str(result.get("error", {}).get("code", "")).upper()
        retired = lane.connection.get("browser_connection") == "retired_obsolete_requester"
        diagnostics = safe_failure_diagnostics(result.get("error", {}).get("diagnostics"))
        # These two tokens originate only in the backend's local, per-call
        # enrollment checks. Upstream/helper refusals receive different fixed
        # provenance. A scoped refusal is still denied on every read/input;
        # it does not imply the transport or an unrelated target is denied.
        # Never apply this classification to a persisted/late unclassified gate.
        local_scope_check = (code == "ACCESS_DENIED" and
                             (diagnostics.get("phase"), diagnostics.get("reason")) in _LOCAL_SCOPE_CHECKS)
        connection = observed if isinstance(observed, dict) else lane.connection
        gate = connection.get("connection_gate", {})
        gate = gate if isinstance(gate, dict) else {}
        health = connection.get("read_recovery", {})
        health = health if isinstance(health, dict) else {}
        failure_evidence = gate.get("failure", {})
        failure_evidence = failure_evidence if isinstance(failure_evidence, dict) else {}
        candidates = [code] if code in _STOP and not local_scope_check else []
        subtype_code = {"explicit_denial": "ACCESS_DENIED", "authentication_required": "AUTH_REQUIRED",
                        "consent_required": "CONSENT_REQUIRED", "dialog_open": "DIALOG_OPEN"}.get(failure_evidence.get("subtype"))
        if subtype_code:
            candidates.append(subtype_code)
        cancellation = gate.get("cancellation", {})
        if isinstance(cancellation, dict):
            late_cancel_stop = {"explicit_denial": "ACCESS_DENIED", "authentication_required": "AUTH_REQUIRED",
                               "consent_required": "CONSENT_REQUIRED", "dialog_open": "DIALOG_OPEN"}.get(cancellation.get("late_failure_subtype"))
            if late_cancel_stop:
                candidates.append(late_cancel_stop)
        if gate.get("state") == "denied" or connection.get("browser_connection") == "access_denied":
            candidates.append("ACCESS_DENIED")
        if gate.get("state") == "pending" or connection.get("browser_connection") == "awaiting_authorization":
            candidates.append("CONSENT_REQUIRED")
        late_code = str(health.get("last_late_code", "")).upper()
        if late_code in _STOP:
            candidates.append(late_code)
        new_code = lane.stop_code
        provenance = dict(lane.gate_provenance)
        candidate = max(candidates, key=self._stop_priority) if candidates else None
        identity = self._attempt_identity(gate)
        if candidate and (new_code is None or self._stop_priority(candidate) > self._stop_priority(new_code)):
            new_code = candidate
            operation_candidate = code == candidate and not local_scope_check
            provenance = {"source": "operation_result" if operation_candidate else "observed_gate",
                          "observed_at": self.wall_clock(), "backend_epoch": str(getattr(lane.backend, "epoch", "")),
                          **(identity or {})}
            if isinstance(failure_evidence.get("event_id"), str):
                provenance["failure_event_id"] = failure_evidence["event_id"]
            if operation_candidate:
                incident = result.get("recovery", {}).get("incident", {})
                incident = incident if isinstance(incident, dict) else {}
                diagnostics = safe_failure_diagnostics({"target_id": incident.get("target_id")})
                diagnostics.update(safe_failure_diagnostics(incident.get("diagnostics")))
                diagnostics.update(safe_failure_diagnostics(result.get("error", {}).get("diagnostics")))
                if diagnostics:
                    provenance["diagnostics"] = diagnostics
                observed_operation = operation or incident.get("operation")
                if observed_operation in OPERATIONS or observed_operation == "workspace":
                    provenance["operation"] = observed_operation
                incident_id = incident.get("incident_id")
                if isinstance(incident_id, str) and re.fullmatch(r"[a-f0-9]{24}", incident_id):
                    provenance["incident_id"] = incident_id
        attempt = gate.get("attempt", {})
        attempt = attempt if isinstance(attempt, dict) else {}
        same_attempt = (identity is not None and identity["helper_instance"] == provenance.get("helper_instance")
                        and identity["attempt_id"] == provenance.get("attempt_id"))
        retirement = None
        fresh_settled = (gate.get("fresh") is True and gate.get("deferred_for_pending_handler") is False
                         and attempt.get("settled") is True and same_attempt and self._settled_health(connection))
        if new_code == "CONSENT_REQUIRED" and fresh_settled and not any(item != "CONSENT_REQUIRED" for item in candidates):
            if (gate.get("state") == "connected" and connection.get("browser_connection") in {"connected", "owned_test"}
                    and attempt.get("outcome") == "connected" and attempt.get("terminal_source") == "connect_promise_resolved"):
                retirement = "same_attempt_connected"
            elif (gate.get("state") == "failed" and attempt.get("outcome") == "transport_failed"
                  and attempt.get("terminal_source") in {"node_transport_error", "browser_disconnected"}
                  and failure_evidence.get("subtype") in {"connection_timeout", "endpoint_unavailable", "transport_disconnected", "connection_failed"}):
                retirement = "same_attempt_transport_failed"
        if retirement:
            evidence = {"reason": retirement, "source": source, "previous": provenance,
                        "helper_instance": identity["helper_instance"], "attempt_id": identity["attempt_id"],
                        "outcome": attempt["outcome"], "terminal_source": attempt["terminal_source"],
                        "failure_event_id": failure_evidence.get("event_id"),
                        "authorization_granted": False, "actions_reconciled": False}
            self._db.execute("BEGIN IMMEDIATE")
            try:
                self._db.execute("DELETE FROM gates WHERE worker=? AND code='CONSENT_REQUIRED'", (lane.id,))
                self._db.execute("INSERT INTO gate_events VALUES (?,?,?,?,?,?)",
                                 (uuid.uuid4().hex, lane.id, "consent_marker_retired", "CONSENT_REQUIRED",
                                  json.dumps(evidence, separators=(",", ":")), self.wall_clock()))
                self._db.execute("COMMIT")
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
            new_code = None
            provenance = {"source": "retired", "reason": retirement}
        elif new_code:
            durable = self._db.execute("SELECT code FROM gates WHERE worker=?", (lane.id,)).fetchone()
            changed = (new_code != lane.stop_code or provenance != lane.gate_provenance
                       or durable is None or durable["code"] != new_code)
            # Enforce immediately even if persistence fails. The gate and its
            # original provenance are committed together; polling does not
            # replace old unclassified evidence with a new inferred origin.
            lane.stop_code, lane.gate_provenance = new_code, provenance
            self._db.execute("BEGIN IMMEDIATE")
            try:
                self._db.execute("INSERT OR REPLACE INTO gates(worker,code,provenance_json) VALUES (?,?,?)",
                                 (lane.id, new_code, json.dumps(provenance, separators=(",", ":"))))
                if changed:
                    self._db.execute("INSERT INTO gate_events VALUES (?,?,?,?,?,?)",
                                     (uuid.uuid4().hex, lane.id, "gate_stop_recorded", new_code,
                                      json.dumps(provenance, separators=(",", ":")), self.wall_clock()))
                self._db.execute("COMMIT")
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
        if local_scope_check:
            evidence = {"source": "operation_result", "classification": "local_scope_restriction",
                        "observed_at": self.wall_clock(), "diagnostics": diagnostics,
                        "scope": "current_operation_validated_by_backend", "authorization_granted": False}
            if operation in OPERATIONS or operation == "workspace":
                evidence["operation"] = operation
            self._db.execute("INSERT INTO gate_events VALUES (?,?,?,?,?,?)",
                             (uuid.uuid4().hex, lane.id, "operation_restriction_recorded", code,
                              json.dumps(evidence, separators=(",", ":")), self.wall_clock()))
        lane.stop_code, lane.gate_provenance = new_code, provenance
        if isinstance(observed, dict) and not retired:
            lane.connection = observed
            lane.gate_checked_at = self.wall_clock()
            lane.gate_checked_clock = self.clock()
            lane.gate_refresh_reason = "observed" if gate.get("fresh") is True else "deferred_or_cached"
            lane.gate_is_fresh = gate.get("fresh") is True
        elif not retired:
            lane.gate_refresh_reason = "evidence_unavailable"
            lane.gate_is_fresh = False
        if retirement:
            lane.gate_refresh_reason = retirement
        elif new_code and new_code != "CONSENT_REQUIRED":
            lane.gate_refresh_reason = "protected_stop"
        elif new_code == "CONSENT_REQUIRED" and gate.get("fresh") is True:
            if gate.get("state") == "pending":
                lane.gate_refresh_reason = "approval_still_pending"
            elif not same_attempt:
                lane.gate_refresh_reason = "legacy_marker_requires_verified_migration" if provenance.get("source") == "legacy_unattributed" else "attempt_identity_mismatch"
            elif not self._settled_health(connection):
                lane.gate_refresh_reason = "unsettled_handler_or_protected_late_result"
            else:
                lane.gate_refresh_reason = "terminal_failure_not_proven_transport"
        lane.unhealthy = retired or connection.get("browser_connection") in {"reconnect_required", "failed", "unknown"} or code in {
            "CONNECTION_CLOSED", "DISCONNECTED", "BACKEND_UNAVAILABLE", "TRANSPORT_ERROR", "READ_STALLED", "READ_TIMEOUT"}

    def dispatch(self, method, params, actor):
        if not isinstance(actor, str) or not _IDENTIFIER.fullmatch(actor):
            return failure("INVALID_ARGUMENT", "An authenticated bounded client identifier is required.")
        if not isinstance(params, dict):
            return failure("INVALID_ARGUMENT", "Arguments must be an object.")
        try:
            if method not in {"receipt", "pause", "resume"}:
                self._refresh_blocking_gates()
            return self._dispatch(method, params, actor)
        except (sqlite3.Error, OSError):
            self._journal_fault = True
            return failure("POOL_JOURNAL_UNAVAILABLE", "Shared durable coordination is unavailable. No new input is permitted.", ambiguous=True)

    def _dispatch(self, method, params, actor):
        with self._lock:
            if self._closed:
                return failure("CLOSED", "The browser pool is closed.")
            if method == "pool_status":
                if params:
                    return failure("INVALID_ARGUMENT", "Pool status has no arguments.")
                return self._pool_status(actor)
            if method == "cancel_connection":
                return cancel_pending(self, params, actor)
            if method in {"pause", "resume"}:
                if params:
                    return failure("INVALID_ARGUMENT", "Pause and resume have no arguments.")
                self._paused = method == "pause"
                self._db.execute("INSERT OR REPLACE INTO settings VALUES ('paused',?)", ("true" if self._paused else "false",))
                # Existing dispatch cannot be recalled; its receipt remains authoritative.
                # All new inputs and allocations are fenced immediately.
                self._leases.clear()
                self._control_generation += 1
                return {"ok": True, "paused": self._paused, "scope": "shared_pool", "in_flight_input_recalled": False}
            if method == "workspace":
                if self._paused:
                    return failure("PAUSED", "The shared browser pool is paused.")
                return self._workspace_prepare(params, actor)
            if self._paused and method not in _PAUSED_ALLOWED:
                return failure("PAUSED", "The shared browser pool is paused; existing receipts and status remain available.")
            if method not in _LOCAL:
                protected = self._protected_failure()
                if protected:
                    return protected
            request_id = params.get("request_id")
            request = None
            if request_id is not None:
                if not isinstance(request_id, str) or not _IDENTIFIER.fullmatch(request_id):
                    return failure("INVALID_ARGUMENT", "request_id must use 1-128 letters, numbers, dots, colons, underscores or hyphens.")
                request = self._db.execute("SELECT * FROM requests WHERE request_id=?", (request_id,)).fetchone()
                if request and request["actor"] != actor:
                    return failure("REQUEST_OWNER_MISMATCH", "This request belongs to another authenticated actor.")
                if request and request["kind"] == "cancel":
                    if method != "receipt":
                        return failure("REQUEST_ID_REUSED", "This identifier belongs to a cancellation ticket.")
                    if set(params) != {"request_id"}:
                        return failure("INVALID_ARGUMENT", "Receipt lookup requires only request_id.")
                    if request["result_json"]:
                        return {"ok": True, "kind": "connection_cancellation", "state": request["state"],
                                "worker_id": request["worker"], "result": json.loads(request["result_json"])}
                    return failure("CANCELLATION_OUTCOME_UNKNOWN", "The cancellation ticket is unresolved; no replay was dispatched.", ambiguous=True)
                if request and request["kind"] == "workspace":
                    return failure("REQUEST_ID_REUSED", "This identifier belongs to a workspace ticket.")
                if request and method in _REQUEST and request["operation"] != method:
                    return failure("REQUEST_ID_REUSED", "This identifier belongs to a different operation.")
            if request:
                lane = self._lanes[request["worker"]]
            else:
                # Status is inspection, not an allocation request. In
                # particular it must not pin a new client to an idle helper
                # before that client's first real read can reuse a connection.
                lane, error = self._lane_for(actor, allocate=method not in {"status", "receipt", "recovery_status", "recovery_plan"}
                                             and not self._paused, prefer_existing=method == "list_pages")
                if error:
                    return error
            if lane.connection.get("browser_connection") == "canceled" and method not in _LOCAL:
                return failure("CONNECTION_CANCELED", "This connection was explicitly canceled. Select a workspace explicitly; no new helper was started.")
            if lane.connection.get("browser_connection") == "retired_obsolete_requester" and method not in _LOCAL:
                return failure("CONNECTION_RETIRED", "This obsolete requester was retired without granting consent or proving reader drain. Request explicit workspace replacement; no helper was started.")
            busy_receipt = False
            if lane.busy or lane.gate_refreshing:
                if method == "status":
                    return {"ok": True, "epoch": lane.snapshot.get("epoch"), "worker_busy": True,
                            "paused": self._paused, "journal_available": not self._journal_fault,
                            "worker_id": lane.id, "browser_connection": lane.connection, "pool": self._pool_status(actor),
                            "status_observation": "cached_nonstarting", "gate_refreshing": lane.gate_refreshing}
                if method == "receipt":
                    if set(params) != {"request_id"}:
                        return failure("INVALID_ARGUMENT", "Receipt lookup requires only request_id.")
                    busy_receipt = True
                else:
                    return failure("WORKER_BUSY", "This worker is processing an earlier call. Independent workers remain available.", ambiguous=bool(request))
            if method not in _LOCAL and self._connected(lane) and self._pending_backend_work(lane):
                return failure("WORKER_BUSY", "This approved connection still has pending backend work. Check non-starting status before another read; no new connection was started.")
            if not busy_receipt and method not in _LOCAL and not self._connected(lane):
                gate = self._gate()
                if gate and gate != lane.id:
                    return self._gate_failure("One connection approval or access stop is pending. No second connection will be started.")
                if gate == lane.id and method not in {"recovery_status", "recovery_plan"}:
                    return self._gate_failure("Inspect this connection's existing approval or access stop before new browser work.")
                self._starting = lane.id
            if not busy_receipt:
                lane.busy, lane.busy_since = True, self.clock()
        # Do not hold the registry mutex over a Controller/backend operation.
        if busy_receipt:
            return self._busy_receipt(lane, params["request_id"], actor, request)
        try:
            result = self._execute(lane, method, params, actor, request)
            self._refresh_connection(lane, result, operation=method)
            if method == "status":
                result["browser_connection"] = lane.connection
            return result
        finally:
            with self._lock:
                try:
                    self._synchronize(lane)
                finally:
                    lane.busy = False
                    lane.last_used = self.clock()
                    if self._starting == lane.id:
                        self._starting = None

    def _busy_receipt(self, lane, request_id, actor, request):
        """Read exact original action evidence without waiting on its helper.

        This never repairs or creates a database, and a missing row is never
        interpreted as proof that a previously reserved action was not executed.
        """
        if request is None:
            return failure("REQUEST_NOT_FOUND", "No durable request routing record exists for this identifier.")
        if request["kind"] != "action":
            return failure("REQUEST_KIND_MISMATCH", "This identifier is not an action receipt; inspect its original operation ticket.")
        connection = None
        try:
            path = lane.controller.state_dir / "actions.sqlite"
            connection = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=.05)
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA query_only=ON")
            connection.execute("PRAGMA busy_timeout=50")
            row = connection.execute("SELECT * FROM actions WHERE request_id=?", (request_id,)).fetchone()
            if row is None:
                return failure("REQUEST_OUTCOME_UNKNOWN", "The reserved action has no readable dispatch row yet; do not repeat it.", ambiguous=True)
            if row["client_id"] != actor:
                return failure("REQUEST_OWNER_MISMATCH", "This action belongs to another authenticated actor.")
            return {"ok": True, "receipt": Controller._receipt(row), "worker_id": lane.id,
                    "status_observation": "read_only_journal", "worker_busy": True, "dispatched": False}
        except (sqlite3.Error, OSError):
            return failure("RECEIPT_UNAVAILABLE", "The original action journal could not be read now. Its outcome remains unresolved; no retry was dispatched.", ambiguous=True)
        finally:
            if connection is not None:
                connection.close()

    def _execute(self, lane, method, params, actor, request):
        with self._lock:
            if method not in _LOCAL:
                protected = self._protected_failure()
                if protected:
                    return protected
            generation, paused = self._control_generation, self._paused
        if lane.control_generation != generation or (lane.snapshot.get("paused", False) != paused):
            refreshed = lane.controller.dispatch("pause" if paused else "resume", {}, actor)
            if not refreshed.get("ok"):
                return refreshed
            lane.control_generation = generation
        reserved_target = None
        reservation = None
        if method == "acquire":
            # Resolve page numbers through this lane, then reserve the Chrome-wide target.
            observed = lane.controller.dispatch("observe", {"page_id": params.get("page_id")}, actor)
            if not observed.get("ok"):
                return observed
            reserved_target = observed["page"].get("target_id")
            with self._lock:
                protected = self._protected_failure()
                if protected:
                    return protected
                error = self._target_allowed(reserved_target, actor=actor, worker=lane.id)
                if error:
                    return error
                existing = self._leases.get(reserved_target)
                if existing:
                    return failure("TARGET_LEASE_BUSY", "The stable target already has a live mutation lease.")
                reservation = {"actor": actor, "worker": lane.id, "page_id": params.get("page_id"),
                               "token": None, "expires": float("inf")}
                self._leases[reserved_target] = reservation
        if method in _REQUEST and not request:
            if not params.get("request_id"):
                return failure("INVALID_ARGUMENT", "A request identifier is required.")
            with self._lock:
                raced = self._db.execute("SELECT actor FROM requests WHERE request_id=?", (params["request_id"],)).fetchone()
                if raced:
                    return failure("REQUEST_OWNER_MISMATCH" if raced["actor"] != actor else "REQUEST_IN_FLIGHT",
                                   "This request was reserved concurrently; inspect its original receipt before continuing.")
                target = None
                if method in _INPUT:
                    self._prune()
                    leases = [(target_id, lease) for target_id, lease in self._leases.items()
                              if lease["actor"] == actor and lease["worker"] == lane.id
                              and lease["page_id"] == params.get("page_id") and lease["token"] == params.get("lease_token")]
                    if not leases:
                        return failure("LEASE_INVALID", "Acquire a current shared target lease before input.")
                    target = leases[0][0]
                    error = self._target_allowed(target, actor=actor, worker=lane.id)
                    if error:
                        return error
                elif self._journal_fault:
                    return failure("POOL_JOURNAL_UNAVAILABLE", "Shared durable request ownership is unavailable.")
                self._db.execute("INSERT INTO requests (request_id,actor,worker,operation,kind,state,target_id) VALUES (?,?,?,?,?,'prepared',?)",
                    (params["request_id"], actor, lane.id, method, "repair" if method == "repair_connection" else "action", target))
        if request and request["kind"] == "action":
            evidence = lane.controller.dispatch("receipt", {"request_id": request["request_id"]}, actor)
            if not evidence.get("ok") and evidence.get("error", {}).get("code") == "REQUEST_NOT_FOUND":
                return failure("REQUEST_REJECTED" if request["state"] == "rejected" else "REQUEST_OUTCOME_UNKNOWN",
                               "This reserved request has no dispatch receipt. It will not be dispatched again; use a new ID only after a definite rejection.",
                               ambiguous=request["state"] != "rejected")
        result = lane.controller.dispatch(method, params, actor)
        discard_acquire = False
        if method == "acquire":
            with self._lock:
                control_changed = generation != self._control_generation or self._paused
                owns_reservation = self._leases.get(reserved_target) is reservation
                if result.get("ok") and owns_reservation and result.get("target_id") == reserved_target and not control_changed:
                    reservation.update(token=result["lease_token"], expires=self.clock() + result["expires_in"])
                else:
                    if owns_reservation:
                        self._leases.pop(reserved_target, None)
                    discard_acquire = result.get("ok", False)
        if discard_acquire:
            # Controller cleanup may inspect recovery status. It must be outside
            # the registry mutex just like every other Controller boundary.
            lane.controller.dispatch("release", {"page_id": params["page_id"], "lease_token": result["lease_token"]}, actor)
            return failure("LEASE_FENCED" if control_changed else "TARGET_CHANGED", "Target or operator state changed while acquiring its shared lease.")
        with self._lock:
            if result.get("ok") and method in {"release", "pause", "resume", "reconnect", "repair_connection"}:
                self._leases = {target: lease for target, lease in self._leases.items()
                                if not (lease["worker"] == lane.id and (method != "release" or lease["page_id"] == params.get("page_id")))}
            if method == "renew" and result.get("ok"):
                for lease in self._leases.values():
                    if (lease["actor"], lease["worker"], lease["token"]) == (actor, lane.id, params.get("lease_token")):
                        lease["expires"] = self.clock() + result["expires_in"]
            if method in _REQUEST and not request:
                receipt = result.get("receipt", {})
                state = receipt.get("state", "unknown" if result.get("ambiguous") or result.get("error", {}).get("ambiguous") else "succeeded" if result.get("ok") else "rejected")
                self._db.execute("UPDATE requests SET state=?,reconciliation=? WHERE request_id=?",
                                 (state, receipt.get("reconciliation"), params["request_id"]))
            if result.get("ok") and method not in _LOCAL:
                self._db.execute("UPDATE windows SET last_used=? WHERE worker=? AND state='open'", (self.wall_clock(), lane.id))
            result["worker_id"] = lane.id
            if method == "status":
                result["paused"] = self._paused
                result["pool"] = self._pool_status(actor)
                result["browser_connection"] = lane.connection
        return result

    def _workspace_prepare(self, params, actor):
        allowed = {"request_id", "new_window", "replace_unhealthy", "resume_worker", "url"}
        request_id = params.get("request_id")
        if set(params) - allowed or not isinstance(request_id, str) or not _IDENTIFIER.fullmatch(request_id):
            return failure("INVALID_ARGUMENT", "Workspace requires a bounded request_id and optional new_window/replace_unhealthy booleans.")
        if any(type(params.get(key, False)) is not bool for key in ("new_window", "replace_unhealthy")):
            return failure("INVALID_ARGUMENT", "Workspace flags must be booleans.")
        resume = params.get("resume_worker")
        if resume is not None and (not isinstance(resume, str) or not _IDENTIFIER.fullmatch(resume)
                                   or params.get("new_window") or params.get("replace_unhealthy")):
            return failure("INVALID_ARGUMENT", "resume_worker is a bounded identifier and cannot be combined with new_window or replacement.")
        if bool(params.get("new_window")) != (params.get("url") is not None):
            return failure("INVALID_ARGUMENT", "new_window requires an explicit HTTP(S) URL; url is only valid with new_window.")
        if params.get("new_window"):
            try:
                Controller._url(params["url"])
            except CoreError:
                return failure("INVALID_ARGUMENT", "Managed windows require a valid HTTP(S) URL without credentials.")
        fingerprint = hashlib.sha256(json.dumps({key: params.get(key) for key in ("new_window", "replace_unhealthy", "resume_worker", "url")},
                                               sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        original = self._db.execute("SELECT * FROM requests WHERE request_id=?", (request_id,)).fetchone()
        if original:
            if original["actor"] != actor:
                return failure("REQUEST_OWNER_MISMATCH", "This request belongs to another authenticated actor.")
            if original["kind"] != "workspace":
                return failure("REQUEST_ID_REUSED", "This request identifier belongs to a browser operation.")
            if original["fingerprint"] != fingerprint:
                return failure("REQUEST_ID_REUSED", "The workspace request identifier was already used with different arguments.")
            if original["result_json"]:
                return {**json.loads(original["result_json"]), "replayed_receipt": True}
            return failure("WORKSPACE_OUTCOME_UNKNOWN", "The workspace request is unsettled. No second window will be created.", ambiguous=True)
        if self._journal_fault:
            return failure("POOL_JOURNAL_UNAVAILABLE", "Workspace allocation requires a healthy durable journal.")
        protected = self._protected_failure()
        if protected:
            return protected
        if resume:
            if not self._db.execute("SELECT 1 FROM history WHERE actor=? AND worker=?", (actor, resume)).fetchone():
                return failure("WORKSPACE_OWNER_MISMATCH", "This actor has no recorded ownership history for that worker.")
            lane, error = self._lanes[resume], None
            self._db.execute("INSERT OR REPLACE INTO affinity VALUES (?,?,?)", (actor, lane.id, self.wall_clock()))
        else:
            lane, error = self._lane_for(actor, allocate=True, replace=params.get("replace_unhealthy", False),
                                         prefer_existing=True, independent=params.get("new_window", False))
        if error:
            return error
        if lane.connection.get("browser_connection") == "retired_obsolete_requester":
            return failure("CONNECTION_RETIRED", "This requester remains retired. Only explicit workspace replacement may select another worker; no helper was started.")
        if lane.busy or lane.gate_refreshing or (self._connected(lane) and self._pending_backend_work(lane)):
            return failure("WORKER_BUSY", "This worker has an earlier call in progress.")
        if params.get("new_window") and self._gate():
            return self._gate_failure("Resolve the existing connection gate before creating a managed window.")
        self._db.execute("INSERT INTO requests (request_id,actor,worker,operation,kind,state,fingerprint) VALUES (?,?,?,'workspace','workspace','prepared',?)",
                         (request_id, actor, lane.id, fingerprint))
        lane.busy, lane.busy_since = True, self.clock()
        if params.get("new_window") and not self._connected(lane):
            self._starting = lane.id
        # _dispatch entered this method with exactly one registry lock level.
        # Release it explicitly for the external backend boundary, reacquire for
        # the surrounding context manager. No browser work holds the registry.
        self._lock.release()
        try:
            result = self._workspace_execute(lane, request_id, params, actor)
            self._refresh_connection(lane, result, operation="workspace")
        except Exception:
            result = failure("WORKSPACE_OUTCOME_UNKNOWN", "Window outcome was not proven. Inspect the existing ticket; it will not be replayed.", ambiguous=True)
        finally:
            self._lock.acquire()
            lane.busy = False
            lane.last_used = self.clock()
            if self._starting == lane.id:
                self._starting = None
        self._synchronize(lane)
        self._db.execute("UPDATE requests SET state=?,result_json=? WHERE request_id=?",
                         ("succeeded" if result.get("ok") else "unknown" if result.get("ambiguous") else "rejected",
                          json.dumps(result, separators=(",", ":")), request_id))
        return result

    def _workspace_execute(self, lane, request_id, params, actor):
        with self._lock:
            protected = self._protected_failure()
            if protected:
                return protected
        result = {"ok": True, "worker_id": lane.id, "request_id": request_id, "sticky_actor_affinity": True,
                  "new_window": False, "profile_copied": False, "automatic_action_replay": False}
        if params.get("new_window"):
            error = self._make_window_room(lane)
            if error:
                return error
            window_key = "window-" + secrets.token_hex(8)
            with self._lock:
                if self._paused:
                    return failure("PAUSED", "The operator paused the shared pool before window creation.")
                protected = self._protected_failure()
                if protected:
                    return protected
                count = self._db.execute("SELECT COUNT(*) FROM windows WHERE state!='closed'").fetchone()[0]
                if count >= self.max_windows:
                    return failure("WINDOW_CAPACITY", "The managed window cap was reached by another allocation.")
                self._db.execute("INSERT INTO windows VALUES (?,?,NULL,'[]',?,'prepared')", (window_key, lane.id, self.wall_clock()))
            create = getattr(lane.backend, "new_window", None)
            if create is None:
                with self._lock:
                    self._db.execute("UPDATE windows SET state='closed' WHERE id=?", (window_key,))
                return failure("MANAGED_WINDOW_UNSUPPORTED", "This backend does not expose verified managed windows.")
            try:
                opened = create(params["url"])
            except Exception as error:
                ambiguous = getattr(error, "ambiguous", True)
                with self._lock:
                    self._db.execute("UPDATE windows SET state=? WHERE id=?", ("unknown" if ambiguous else "closed", window_key))
                result = failure(str(getattr(error, "code", "WORKSPACE_OUTCOME_UNKNOWN")).upper(),
                                 "The managed window creation did not return a verified outcome.", ambiguous=ambiguous)
                diagnostics = safe_failure_diagnostics(getattr(error, "diagnostics", None))
                if diagnostics:
                    result["error"]["diagnostics"] = diagnostics
                return result
            if not isinstance(opened, dict) or not opened.get("owned_created") or not opened.get("target_id") or type(opened.get("window_id")) is not int:
                return failure("WORKSPACE_OUTCOME_UNKNOWN", "Managed window ownership was not proven. No automatic retry is permitted.", ambiguous=True)
            with self._lock:
                self._db.execute("UPDATE windows SET window_id=?,targets_json=?,state='open' WHERE id=?",
                                 (opened["window_id"], json.dumps([opened["target_id"]]), window_key))
            result.update(new_window=True, page_id=opened.get("page_id", opened.get("id")),
                          window_id=opened["window_id"], target_id=opened["target_id"],
                          managed_window_id=window_key)
        state = lane.controller.dispatch("status", {}, actor)
        result["epoch"] = state.get("epoch")
        return result

    def _make_window_room(self, requesting_lane):
        attempted, last_error = set(), None
        while True:
            with self._lock:
                if self._paused:
                    return failure("PAUSED", "The shared browser pool is paused.")
                protected = self._protected_failure()
                if protected:
                    return protected
                count = self._db.execute("SELECT COUNT(*) FROM windows WHERE state!='closed'").fetchone()[0]
                if count < self.max_windows:
                    return None
                candidate = None
                for window in self._db.execute("SELECT * FROM windows WHERE state='open' ORDER BY last_used,id").fetchall():
                    if window["id"] in attempted:
                        continue
                    lane = self._lanes[window["worker"]]
                    if (lane.gate_refreshing or (lane.busy and lane is not requesting_lane) or not lane.controller.is_idle()
                            or lane.connection.get("browser_connection") in {"canceled", "retired_obsolete_requester"}):
                        continue
                    targets = json.loads(window["targets_json"])
                    self._prune()
                    if any(target in self._leases or self._unsettled_target(target) for target in targets):
                        continue
                    candidate = window, lane, targets
                    self._retiring_targets.update(targets)
                    if lane is not requesting_lane:
                        lane.busy, lane.busy_since = True, self.clock()
                    break
                if candidate is None:
                    return last_error or failure("WINDOW_CAPACITY", "All managed windows are busy, unsettled, or unverified. No user-owned window will be closed.")
            window, lane, targets = candidate
            attempted.add(window["id"])
            try:
                close = getattr(lane.backend, "close_managed_window", None)
                if close is None:
                    return failure("MANAGED_WINDOW_UNSUPPORTED", "Verified managed-window retirement is unavailable.")
                closed = close(window["window_id"], targets)
                if not isinstance(closed, dict) or not closed.get("ok"):
                    return failure("WINDOW_RETIREMENT_UNPROVEN", "Window retirement was not verified; no replacement window was created.", ambiguous=True)
                with self._lock:
                    self._db.execute("UPDATE windows SET state='closed' WHERE id=?", (window["id"],))
                return None
            except Exception as error:
                code = str(getattr(error, "code", "WINDOW_RETIREMENT_UNPROVEN")).upper()
                last_error = failure(code, "Window membership or ownership changed. Existing tabs were preserved.",
                                     ambiguous=getattr(error, "ambiguous", False))
                diagnostics = safe_failure_diagnostics(getattr(error, "diagnostics", None))
                if diagnostics:
                    last_error["error"]["diagnostics"] = diagnostics
                if code not in {"MANAGED_WINDOW_CHANGED", "MANAGED_WINDOW_NOT_OWNED"} or last_error["ambiguous"]:
                    return last_error
                # A definite no-input ownership refusal does not hide another
                # idle, fully owned window. Each candidate is attempted once.
            finally:
                with self._lock:
                    self._retiring_targets.difference_update(targets)
                    if lane is not requesting_lane:
                        lane.busy = False

    def recover_client(self, actor):
        with self._lock:
            lanes = [lane for lane in self._lanes.values() if any(lease["actor"] == actor and lease["worker"] == lane.id
                       for lease in self._leases.values()) or self._db.execute("SELECT 1 FROM affinity WHERE actor=? AND worker=?", (actor, lane.id)).fetchone()]
            if any(lane.busy or lane.gate_refreshing for lane in lanes):
                return failure("WORKER_BUSY", "The original actor's worker is still processing an operation.")
            for lane in lanes:
                lane.busy, lane.busy_since = True, self.clock()
        try:
            fenced = [lane.controller.recover_client(actor) for lane in lanes]
            with self._lock:
                self._leases = {target: lease for target, lease in self._leases.items() if lease["actor"] != actor}
            return {"ok": True, "fenced_leases": sum(item.get("fenced_leases", 0) for item in fenced),
                    "fenced_observations": sum(item.get("fenced_observations", 0) for item in fenced)}
        finally:
            with self._lock:
                for lane in lanes:
                    lane.busy = False

    def close(self):
        with self._lock:
            if self._closed:
                return
            self._closed = True
            lanes = list(self._lanes.values())
        for lane in lanes:
            lane.controller.close()
        with self._lock:
            self._db.close()
