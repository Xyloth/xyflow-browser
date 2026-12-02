"""Bounded, independent browser lanes with one durable coordination ledger.

The registry never holds its mutex while invoking a browser. Each lane keeps its
own Controller and original action journal. A failed lane can therefore stop its
own work without hiding another actor's receipts or stopping unrelated reads.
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

from .backend import GoogleBackend
from .core import Controller, CoreError


_INPUT = {"click", "fill", "navigate", "upload", "press_key", "drag"}
_REQUEST = _INPUT | {"open_page", "repair_connection"}
_LOCAL = {"status", "receipt", "recovery_status", "recovery_plan", "pause", "resume", "release"}
_PAUSED_ALLOWED = _LOCAL | {"list_pages", "observe", "screenshot", "reconcile", "reconcile_closed"}
_STOP = {"ACCESS_DENIED", "POLICY_DENIED", "AUTH_REQUIRED", "AUTHENTICATION_REQUIRED", "CONSENT_REQUIRED",
         "PERMISSION_DENIED", "SECURITY_STOP", "NOT_ENROLLED", "DENIED"}
_UNSETTLED = {"prepared", "in_flight", "unknown"}
_IDENTIFIER = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")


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
            for row in self._db.execute("SELECT id FROM lanes WHERE id != 'primary'").fetchall():
                worker = row["id"]
                if not re.fullmatch(r"lane-[a-f0-9]{16}", worker):
                    raise ValueError("Invalid persisted worker identifier")
                self._lanes[worker] = self._construct(worker, self.state_dir / "pool-workers" / worker)
            # All journals are indexed before accepting any new target mutation.
            for lane in self._lanes.values():
                self._synchronize(lane)
                stop = self._db.execute("SELECT code FROM gates WHERE worker=?", (lane.id,)).fetchone()
                if stop:
                    lane.stop_code = stop["code"]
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
        for lane in self._lanes.values():
            state = lane.connection.get("browser_connection")
            gate = lane.connection.get("connection_gate", {}).get("state")
            if lane.stop_code or state in {"awaiting_authorization", "access_denied", "auth_required"} or gate in {
                    "pending", "denied", "awaiting_authorization", "auth_required"}:
                return lane.id
        return self._starting

    @staticmethod
    def _connected(lane):
        return lane.connection.get("browser_connection") in {"connected", "owned_test"}

    def _lane_for(self, actor, *, allocate=False, replace=False):
        row = self._db.execute("SELECT worker FROM affinity WHERE actor=?", (actor,)).fetchone()
        old = self._lanes[row["worker"]] if row else None
        if old and not replace:
            return old, None
        if not allocate:
            return old or self._lanes["primary"], None
        if self._paused:
            return None, failure("PAUSED", "The operator paused the shared browser pool. Resume explicitly before allocation or input.")
        if self._gate():
            # A pending approval is a connection-creation gate, not a reason to
            # deny a new observer access to an already-connected healthy lane.
            ready = [lane for lane in self._lanes.values() if lane is not old and not lane.busy
                     and not lane.unhealthy and not lane.stop_code and self._connected(lane)
                     and lane.controller.is_idle()]
            if ready and not replace:
                lane = min(ready, key=lambda item: item.last_used)
                self._db.execute("INSERT OR REPLACE INTO affinity VALUES (?,?,?)", (actor, lane.id, self.wall_clock()))
                self._db.execute("INSERT OR IGNORE INTO history VALUES (?,?)", (actor, lane.id))
                return lane, None
            return None, failure("POOL_APPROVAL_PENDING", "A connection approval or access stop is already pending. Do not create another connection.")
        if replace and old:
            stalled = old.busy and self.clock() - old.busy_since >= self.stalled_after
            if not (old.unhealthy or stalled):
                return None, failure("WORKER_HEALTHY", "This worker has no observed connection failure or expired in-flight deadline.")
            if old.stop_code:
                return None, failure("POOL_APPROVAL_PENDING", "An access stop cannot be bypassed by worker replacement.")
        assigned = {r["worker"] for r in self._db.execute("SELECT worker FROM affinity")}
        available = [lane for lane in self._lanes.values()
                     if lane is not old and lane.id not in assigned and not lane.busy and not lane.unhealthy]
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
            available = [item for item in self._lanes.values() if item is not old and not item.busy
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
        return {"ok": True, "worker_id": row["worker"] if row else "primary", "max_workers": self.max_workers,
                "recovery_reserve": 1, "workers": [{"worker_id": lane.id, "busy": lane.busy,
                    "busy_seconds": round(max(0, self.clock() - lane.busy_since), 3) if lane.busy else 0,
                    "connection": lane.connection.get("browser_connection", "idle"), "unhealthy": lane.unhealthy}
                    for lane in self._lanes.values()], "worker_count": len(self._lanes),
                "managed_window_count": self._db.execute("SELECT COUNT(*) FROM windows WHERE state!='closed'").fetchone()[0],
                "max_managed_windows": self.max_windows, "approval_pending": bool(self._gate()),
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

    def _refresh_connection(self, lane, result):
        connection = getattr(lane.backend, "connection_status", None)
        if connection:
            try:
                lane.connection = connection()
            except Exception:
                lane.connection = {"browser_connection": "unknown"}
        else:
            lane.connection = {"browser_connection": "connected"}
        code = str(result.get("error", {}).get("code", "")).upper()
        if code in _STOP:
            lane.stop_code = code
        # A successful nonstarting status observation can prove a pending gate cleared.
        if lane.stop_code == "CONSENT_REQUIRED" and self._connected(lane) and lane.connection.get("connection_gate", {}).get("state") in {"connected", "owned_test"}:
            lane.stop_code = None
        with self._lock:
            if lane.stop_code:
                self._db.execute("INSERT OR REPLACE INTO gates VALUES (?,?)", (lane.id, lane.stop_code))
            else:
                self._db.execute("DELETE FROM gates WHERE worker=?", (lane.id,))
        lane.unhealthy = lane.connection.get("browser_connection") in {"reconnect_required", "failed", "unknown"} or code in {
            "CONNECTION_CLOSED", "DISCONNECTED", "BACKEND_UNAVAILABLE", "TRANSPORT_ERROR", "READ_STALLED", "READ_TIMEOUT"}

    def dispatch(self, method, params, actor):
        if not isinstance(actor, str) or not _IDENTIFIER.fullmatch(actor):
            return failure("INVALID_ARGUMENT", "An authenticated bounded client identifier is required.")
        if not isinstance(params, dict):
            return failure("INVALID_ARGUMENT", "Arguments must be an object.")
        try:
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
            request_id = params.get("request_id")
            request = None
            if request_id is not None:
                if not isinstance(request_id, str) or not _IDENTIFIER.fullmatch(request_id):
                    return failure("INVALID_ARGUMENT", "request_id must use 1-128 letters, numbers, dots, colons, underscores or hyphens.")
                request = self._db.execute("SELECT * FROM requests WHERE request_id=?", (request_id,)).fetchone()
                if request and request["actor"] != actor:
                    return failure("REQUEST_OWNER_MISMATCH", "This request belongs to another authenticated actor.")
                if request and request["kind"] == "workspace":
                    return failure("REQUEST_ID_REUSED", "This identifier belongs to a workspace ticket.")
                if request and method in _REQUEST and request["operation"] != method:
                    return failure("REQUEST_ID_REUSED", "This identifier belongs to a different operation.")
            if request:
                lane = self._lanes[request["worker"]]
            else:
                lane, error = self._lane_for(actor, allocate=method not in {"receipt", "recovery_status", "recovery_plan"}
                                             and not self._paused and not (method == "status" and self._gate()))
                if error:
                    return error
            busy_receipt = False
            if lane.busy:
                if method == "status":
                    return {"ok": True, "epoch": lane.snapshot.get("epoch"), "worker_busy": True,
                            "paused": self._paused, "journal_available": not self._journal_fault,
                            "worker_id": lane.id, "browser_connection": lane.connection, "pool": self._pool_status(actor),
                            "status_observation": "cached_nonstarting"}
                if method == "receipt":
                    if set(params) != {"request_id"}:
                        return failure("INVALID_ARGUMENT", "Receipt lookup requires only request_id.")
                    busy_receipt = True
                else:
                    return failure("WORKER_BUSY", "This worker is processing an earlier call. Independent workers remain available.", ambiguous=bool(request))
            if not busy_receipt and method not in _LOCAL and not self._connected(lane):
                gate = self._gate()
                if gate and gate != lane.id:
                    return failure("POOL_APPROVAL_PENDING", "One connection approval or access stop is pending. No second connection will be started.")
                if gate == lane.id and method not in {"recovery_status", "recovery_plan"}:
                    return failure("POOL_APPROVAL_PENDING", "Inspect this connection's existing approval or access stop before new browser work.")
                self._starting = lane.id
            if not busy_receipt:
                lane.busy, lane.busy_since = True, self.clock()
        # Do not hold the registry mutex over a Controller/backend operation.
        if busy_receipt:
            return self._busy_receipt(lane, params["request_id"], actor, request)
        try:
            result = self._execute(lane, method, params, actor, request)
            self._refresh_connection(lane, result)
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
        if resume:
            if not self._db.execute("SELECT 1 FROM history WHERE actor=? AND worker=?", (actor, resume)).fetchone():
                return failure("WORKSPACE_OWNER_MISMATCH", "This actor has no recorded ownership history for that worker.")
            lane, error = self._lanes[resume], None
            self._db.execute("INSERT OR REPLACE INTO affinity VALUES (?,?,?)", (actor, lane.id, self.wall_clock()))
        else:
            lane, error = self._lane_for(actor, allocate=True, replace=params.get("replace_unhealthy", False))
        if error:
            return error
        if lane.busy:
            return failure("WORKER_BUSY", "This worker has an earlier call in progress.")
        if params.get("new_window") and self._gate():
            return failure("POOL_APPROVAL_PENDING", "Resolve the existing connection gate before creating a managed window.")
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
            self._refresh_connection(lane, result)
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
                return failure(str(getattr(error, "code", "WORKSPACE_OUTCOME_UNKNOWN")).upper(),
                               "The managed window creation did not return a verified outcome.", ambiguous=ambiguous)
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
                count = self._db.execute("SELECT COUNT(*) FROM windows WHERE state!='closed'").fetchone()[0]
                if count < self.max_windows:
                    return None
                candidate = None
                for window in self._db.execute("SELECT * FROM windows WHERE state='open' ORDER BY last_used,id").fetchall():
                    if window["id"] in attempted:
                        continue
                    lane = self._lanes[window["worker"]]
                    if (lane.busy and lane is not requesting_lane) or not lane.controller.is_idle():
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
            if any(lane.busy for lane in lanes):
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
