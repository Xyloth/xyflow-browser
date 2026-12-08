"""Durable coordination for one local browser broker.

The ledger records execution state, never typed values or page content. An
unknown mutation is never dispatched again, even following reconciliation.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import threading
import time
from urllib.parse import urlsplit

from .errors import BrowserError
from . import __version__
from .recovery import RecoveryJournal, RECOVERY_CODES, READ_RACES, digest as recovery_digest, plan as recovery_plan, classify as classify_failure


class CoreError(Exception):
    def __init__(self, code: str, message: str, *, retryable=False, ambiguous=False):
        self.code, self.message = code, message
        self.retryable, self.ambiguous = retryable, ambiguous
        super().__init__(message)


_DENIED = {"ACCESS_DENIED", "POLICY_DENIED", "AUTH_REQUIRED", "AUTHENTICATION_REQUIRED", "UNSUPPORTED_SCHEME",
           "DENIED", "PERMISSION_DENIED", "SECURITY_STOP", "NOT_ENROLLED"}
_RECOVERABLE = {"DISCONNECTED", "CONNECTION_CLOSED", "BACKEND_UNAVAILABLE", "TIMEOUT",
                "STALE_ELEMENT", "STALE_SNAPSHOT", "TARGET_CLOSED", "TRANSPORT_ERROR", "SESSION_CHANGED"}
_MUTATIONS = {"navigate", "click", "fill", "upload", "press_key", "drag"}
_BASE = {"page_id", "lease_token", "expected_epoch", "observation_token", "request_id", "expect"}
_OBSERVATION_BYTES = 180 * 1024


class Controller:
    """Synchronous, thread-safe facade; one process may own each state directory."""

    def __init__(self, backend, state_dir, *, clock=None, observation_ttl=30.0, owner_liveness=None):
        self.backend = backend
        self.state_dir = Path(state_dir)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self._clock = clock or time.monotonic
        self._observation_ttl = min(max(float(observation_ttl), 1), 60)
        self._lock = threading.RLock()
        self._closed = False
        self._journal_fault = False
        self._instance_id = secrets.token_hex(16)  # nonsecret journal generation, not an access token
        self._fingerprint_capacity = 4096
        self._owner_file = None
        self._owner_liveness = owner_liveness
        self._claim_state_directory()
        try:
            self._db = sqlite3.connect(self.state_dir / "actions.sqlite", timeout=5,
                                       isolation_level=None, check_same_thread=False)
            self._db.row_factory = sqlite3.Row
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.execute("PRAGMA synchronous=FULL")
            self._db.execute("PRAGMA busy_timeout=5000")
            self._db.executescript("""
                CREATE TABLE IF NOT EXISTS actions (
                  request_id TEXT PRIMARY KEY, client_id TEXT NOT NULL,
                  operation TEXT NOT NULL, page_id INTEGER, state TEXT NOT NULL,
                  error_code TEXT, verified INTEGER NOT NULL DEFAULT 0,
                  created REAL NOT NULL, updated REAL NOT NULL,
                  reconciliation TEXT, attempts INTEGER NOT NULL DEFAULT 0,
                  target_id TEXT, instance_id TEXT
                );
                CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS connection_repairs (
                  request_id TEXT PRIMARY KEY, client_id TEXT NOT NULL,
                  expected_epoch TEXT NOT NULL, backend_epoch TEXT NOT NULL,
                  state TEXT NOT NULL, result_json TEXT,
                  created REAL NOT NULL, updated REAL NOT NULL
                );
            """)
            columns = {row[1] for row in self._db.execute("PRAGMA table_info(actions)")}
            for column in ("target_id", "instance_id"):
                if column not in columns:
                    self._db.execute(f"ALTER TABLE actions ADD COLUMN {column} TEXT")
            for column, declaration in (("expected_close", "INTEGER NOT NULL DEFAULT 0"),
                                        ("input_acknowledged", "INTEGER NOT NULL DEFAULT 0"),
                                        ("verification_kind", "TEXT")):
                if column not in columns:
                    self._db.execute(f"ALTER TABLE actions ADD COLUMN {column} {declaration}")
            self._db.execute("UPDATE actions SET state='unknown', error_code='BROKER_RESTART', "
                             "updated=? WHERE state IN ('prepared','in_flight')", (time.time(),))
            self._db.execute("UPDATE connection_repairs SET state='unknown', updated=? WHERE state='prepared'", (time.time(),))
            self._paused = self._db.execute("SELECT value FROM settings WHERE key='paused'").fetchone()
            self._paused = bool(self._paused and self._paused[0] == "true")
            self._backend_epoch = str(getattr(backend, "epoch", "unstarted"))
            self._epoch = secrets.token_urlsafe(24)
            self._leases = {}
            self._observations = {}
            self._fingerprints = {}
            self._fingerprint_key = secrets.token_bytes(32)  # never persisted; not an access credential
            self._recovery = RecoveryJournal(self._db, release=__version__)
            self._recovery_fault = False
            self._call_context = None
        except BaseException:
            if hasattr(self, "_db"):
                self._db.close()
            self._release_state_directory()
            raise

    def _claim_state_directory(self):
        self._owner_file = open(self.state_dir / "controller.lock", "a+b")
        self._owner_file.seek(0)
        if os.name == "nt":
            import msvcrt
            try:
                msvcrt.locking(self._owner_file.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                self._owner_file.close()
                self._owner_file = None
                raise CoreError("STATE_BUSY", "Another broker owns this state directory.") from None
        else:
            import fcntl
            try:
                fcntl.flock(self._owner_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                self._owner_file.close()
                self._owner_file = None
                raise CoreError("STATE_BUSY", "Another broker owns this state directory.") from None

    def _release_state_directory(self):
        if self._owner_file:
            try:
                self._owner_file.seek(0)
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(self._owner_file.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(self._owner_file, fcntl.LOCK_UN)
            finally:
                self._owner_file.close()
                self._owner_file = None

    @property
    def epoch(self):
        with self._lock:
            self._sync_epoch()
            return self._epoch

    def recover_client(self, client_id):
        """Fence a departed adapter after IPC proves its process identity exited.

        This is an internal broker hook, deliberately absent from dispatch. It
        does not reconcile, delete, replay, or otherwise alter action receipts.
        """
        with self._lock:
            if self._closed:
                raise CoreError("CLOSED", "The controller is closed.")
            self._identifier(client_id, "client_id")
            leases = len(self._leases)
            observations = len(self._observations)
            self._leases = {k: v for k, v in self._leases.items() if v["client"] != client_id}
            self._observations = {k: v for k, v in self._observations.items() if v["client"] != client_id}
            return {"ok": True, "fenced_leases": leases - len(self._leases),
                    "fenced_observations": observations - len(self._observations)}

    def coordination_snapshot(self, *, blocking=False):
        """Internal supervisor metadata, never a public receipt-discovery API.

        A busy worker must not hold the supervisor waiting on a browser call.
        No page contents, URLs, typed values or browser observations are returned.
        """
        if not self._lock.acquire(blocking=blocking):
            return {"busy": True}
        try:
            if self._closed:
                return {"busy": False, "closed": True}
            self._prune()
            actions = [dict(row) for row in self._db.execute(
                "SELECT request_id,client_id,target_id,page_id,state,operation,reconciliation FROM actions")]
            return {"busy": False, "closed": False, "epoch": self._epoch,
                    "paused": self._paused, "journal_available": not self._journal_fault,
                    "leases": [{key: lease.get(key) for key in ("client", "target_id", "expires")} | {"page_id": page}
                               for page, lease in self._leases.items()],
                    "actions": actions,
                    "unresolved": [row for row in actions if row["state"] in ("prepared", "in_flight", "unknown")
                                   and row["reconciliation"] is None],
                    "repair_pending": self._db.execute(
                        "SELECT 1 FROM connection_repairs WHERE state='prepared' LIMIT 1").fetchone() is not None}
        finally:
            self._lock.release()

    def is_idle(self):
        state = self.coordination_snapshot()
        return not (state.get("busy") or state.get("closed") or state.get("leases") or state.get("repair_pending"))

    def connection_diagnostics(self):
        """Internal non-starting connection evidence without borrowing an actor.

        The pool calls this outside its registry lock. A busy controller is
        never waited on; an available backend's status call has its own bounded
        deadline and cannot start a helper or connection approval. Gate freshness
        is separate from obtaining status: cached or deferred evidence cannot
        clear a pending approval.
        """
        if not self._lock.acquire(blocking=False):
            return {"busy": True, "read_only": True, "connection_observed": False}
        try:
            if self._closed:
                return {"busy": False, "closed": True, "read_only": True, "connection_observed": False}
            connection = self._connection_for_recovery()
            self._sync_epoch()
            self._prune()
            return {"busy": False, "closed": False, "epoch": self._epoch,
                    "backend_epoch": self._backend_epoch, "read_only": True,
                    "connection_observed": bool(connection and connection.get("browser_connection") != "unknown"),
                    "connection": connection or {"browser_connection": "unknown"}}
        finally:
            self._lock.release()

    def _public_owner_summary(self, rows):
        owners = {}
        for row in rows:
            actor = row["client_id"]
            if actor not in owners:
                state = "unknown"
                if self._owner_liveness is not None:
                    try:
                        observed = self._owner_liveness(actor)
                        value = observed.get("state") if isinstance(observed, dict) else observed
                        if value in {"live", "exited", "unknown"}:
                            state = value
                    except Exception:
                        pass  # Permission/query failure is unknown, never proof of exit.
                owners[actor] = {"owner_ref": recovery_digest("owner:" + actor), "liveness": state,
                                 "unresolved_count": 0, "stages": {}}
            owners[actor]["unresolved_count"] += 1
            stages = owners[actor]["stages"]
            stages[row["state"]] = stages.get(row["state"], 0) + 1
        return list(owners.values())[:20]

    def _connection_for_recovery(self):
        """Non-starting, bounded status fields only; old fake backends stay supported."""
        if not hasattr(self.backend, "connection_status"):
            return None
        try:
            source = self.backend.connection_status()
            if not isinstance(source, dict):
                return {"browser_connection": "unknown"}
            gate = source.get("connection_gate", {})
            health = source.get("read_recovery", {})
            state = source.get("browser_connection")
            allowed = {"connected", "owned_test", "idle", "not_started", "awaiting_authorization", "reconnect_required",
                       "access_denied", "unknown", "not_applicable", "cancellation_reserved", "canceled"}
            result = {"browser_connection": state if state in allowed else "unknown"}
            if source.get("transport") in {"connected", "disconnected", "not_started"}:
                result["transport"] = source["transport"]
            if isinstance(gate, dict) and gate.get("state") in {"idle", "pending", "connected", "failed", "denied", "not_applicable", "cancellation_reserved", "canceled"}:
                result["connection_gate"] = {"state": gate["state"]}
                for key in ("fresh", "deferred_for_pending_handler"):
                    if type(gate.get(key)) is bool:
                        result["connection_gate"][key] = gate[key]
                if type(gate.get("attempt_count")) is int and gate["attempt_count"] in {0, 1}:
                    result["connection_gate"]["attempt_count"] = gate["attempt_count"]
                attempt = self._connection_attempt_fields(gate.get("attempt"))
                if attempt is not None:
                    result["connection_gate"]["attempt"] = attempt
                failure = gate.get("failure")
                if isinstance(failure, dict) and failure.get("subtype") in {
                        "explicit_denial", "authentication_required", "consent_required", "dialog_open",
                        "connection_timeout", "endpoint_unavailable", "transport_disconnected", "connection_failed"}:
                    result["connection_gate"]["failure"] = {"subtype": failure["subtype"]}
                    safe_failure = result["connection_gate"]["failure"]
                    if failure.get("phase") in {"connection_attempt", "connected_transport"}:
                        safe_failure["phase"] = failure["phase"]
                    for key, pattern in (("event_id", r"[0-9a-f-]{36}"),
                                         ("timestamp", r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z")):
                        if isinstance(failure.get(key), str) and re.fullmatch(pattern, failure[key]):
                            safe_failure[key] = failure[key]
            if isinstance(health, dict):
                result["read_recovery"] = {key: health[key] for key in ("pending_read_count", "outstanding_request_count",
                                           "active_caller_count", "unsettled_dispatch_count")
                                           if type(health.get(key)) is int and health[key] >= 0}
                if health.get("state") in {"ready", "draining", "stalled", "fatal", "not_started"}:
                    result["read_recovery"]["state"] = health["state"]
                if type(health.get("late_terminal_notice_pending")) is bool:
                    result["read_recovery"]["late_terminal_notice_pending"] = health["late_terminal_notice_pending"]
                if type(health.get("dead_helper_read_retirement_eligible")) is bool:
                    result["read_recovery"]["dead_helper_read_retirement_eligible"] = health["dead_helper_read_retirement_eligible"]
                for key in ("pending_approval_possible", "owned_helper_exit_observed"):
                    if type(health.get(key)) is bool:
                        result["read_recovery"][key] = health[key]
                code = str(health.get("last_late_code", "")).upper()
                if code in _DENIED | {"CONSENT_REQUIRED", "DIALOG_OPEN", "CONNECTION_LOST"}:
                    result["read_recovery"]["last_late_code"] = code
            return result
        except Exception:
            return {"browser_connection": "unknown"}

    @staticmethod
    def _connection_attempt_fields(attempt):
        """Retain complete typed provenance, never infer it from an error label."""
        fields = {"helper_instance", "attempt_id", "settled", "outcome", "terminal_source", "transport_code"}
        if not isinstance(attempt, dict) or not fields <= attempt.keys():
            return None
        uuid_pattern = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
        if not isinstance(attempt["helper_instance"], str) or not re.fullmatch(uuid_pattern, attempt["helper_instance"]):
            return None
        if attempt["attempt_id"] is not None and (not isinstance(attempt["attempt_id"], str) or
                                                   not re.fullmatch(uuid_pattern, attempt["attempt_id"])):
            return None
        if type(attempt["settled"]) is not bool or attempt["outcome"] not in {
                "idle", "pending", "connected", "transport_failed", "protected_stop", "unknown_failed", "cancellation_reserved", "canceled"}:
            return None
        if attempt["terminal_source"] not in {"none", "connect_promise_resolved", "node_transport_error",
                                               "browser_disconnected", "protected_error", "unclassified_error", "explicit_cancel_request", "owned_helper_exit"}:
            return None
        if attempt["transport_code"] is not None and attempt["transport_code"] not in {
                "ECONNRESET", "ECONNREFUSED", "ECONNABORTED", "EPIPE", "ETIMEDOUT", "ENOTFOUND",
                "EHOSTUNREACH", "ENETUNREACH", "ENOENT", "ERR_SOCKET_CLOSED", "ERR_STREAM_DESTROYED",
                "CDP_CONNECTION_CLOSED"}:
            return None
        return {key: attempt[key] for key in fields}

    def _sync_epoch(self, force=False):
        current = str(getattr(self.backend, "epoch", "unstarted"))
        if force or current != self._backend_epoch:
            self._backend_epoch = current
            self._epoch = secrets.token_urlsafe(24)
            self._leases.clear()
            self._observations.clear()

    @staticmethod
    def _identifier(value, label):
        if not isinstance(value, str) or not 1 <= len(value) <= 128:
            raise CoreError("INVALID_ARGUMENT", f"{label} must be a nonempty identifier of at most 128 characters.")
        if any(not (ch.isalnum() or ch in "-_.:") for ch in value):
            raise CoreError("INVALID_ARGUMENT", f"{label} contains unsupported characters.")
        return value

    @staticmethod
    def _page_id(value):
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise CoreError("INVALID_ARGUMENT", "page_id must be a nonnegative integer.")
        return value

    @staticmethod
    def _url(value):
        if not isinstance(value, str) or len(value) > 8192 or any(ord(c) < 32 for c in value):
            raise CoreError("INVALID_URL", "A valid http or https URL is required.")
        try:
            parts = urlsplit(value)
            valid = parts.scheme.lower() in {"http", "https"} and bool(parts.hostname)
            valid = valid and parts.username is None and parts.password is None
            _ = parts.port
        except ValueError:
            valid = False
        if not valid:
            raise CoreError("INVALID_URL", "Only http and https URLs without embedded credentials are supported.")
        return value

    def _schema(self, params, allowed, required=()):
        if set(params) - set(allowed) or set(required) - set(params):
            raise CoreError("INVALID_ARGUMENT", "The request has missing or unsupported fields.")

    def dispatch(self, method, params, client_id):
        with self._lock:
            self._call_context = None
            try:
                if self._closed:
                    raise CoreError("CLOSED", "The controller is closed.")
                self._identifier(client_id, "client_id")
                if not isinstance(params, dict) or not isinstance(method, str):
                    raise CoreError("INVALID_ARGUMENT", "A method name and parameter object are required.")
                self._call_context = {"client": client_id, "method": method, "params": params,
                                      "incidents": [], "automatic_read_retries": 0}
                self._sync_epoch()
                self._prune()
                result = self._dispatch(method, params, client_id)
            except CoreError as exc:
                result = {**self._error(exc.code, exc.message, exc.retryable, exc.ambiguous),
                        **self._failure_context(method, exc)}
            except BrowserError as exc:
                code = self._backend_code(exc)
                message = ("The page observation could not establish stable evidence. Reobserve; this read failure does not describe an earlier action's outcome."
                           if method == "observe" else "The browser operation did not complete. Inspect its error stage and connection status.")
                result = {**self._error(code, message, code in _RECOVERABLE, bool(getattr(exc, "ambiguous", False))),
                          **self._failure_context(method, exc)}
                diagnostics = self._safe_diagnostics(getattr(exc, "diagnostics", None))
                if diagnostics:
                    result["error"]["diagnostics"] = diagnostics
            except (ValueError, TypeError, KeyError, UnicodeError):
                result = self._error("INVALID_ARGUMENT", "The request could not be validated.")
            except Exception:
                result = self._error("INTERNAL_ERROR", "The controller encountered an internal error; no automatic retry was performed.")
            try:
                return self._recovery_result(result)
            finally:
                self._call_context = None

    def _known_target(self, client, page_id):
        lease = self._leases.get(page_id)
        if lease:
            return lease.get("target_id")
        for observation in reversed(tuple(self._observations.values())):
            if observation["client"] == client and observation["page_id"] == page_id and observation["epoch"] == self._epoch:
                return observation.get("target_id")
        return None

    def _record_failure(self, code, *, observed_target=None, read_token=None):
        context = self._call_context
        if not context or self._recovery_fault:
            return None
        page_id = context["params"].get("page_id")
        if type(page_id) is not int or page_id < 0:
            page_id = None
        try:
            incident = self._recovery.failure(context["client"], context["method"], code, self._epoch,
                                              page_id, observed_target or self._known_target(context["client"], page_id), context["params"].get("request_id"), read_token)
            if incident["incident_id"] not in context["incidents"]:
                context["incidents"].append(incident["incident_id"])
            return incident
        except sqlite3.Error:
            self._recovery_fault = True
            return None

    def _recovery_fences(self, client, page_id=None, target_id=None):
        query = "SELECT * FROM actions WHERE state IN ('prepared','in_flight','unknown') AND reconciliation IS NULL"
        all_rows = self._db.execute(query).fetchall()
        rows = [row for row in all_rows if page_id is None or
                (target_id and row["target_id"] == target_id) or (row["target_id"] is None and row["page_id"] == page_id)
                or (not target_id and row["page_id"] == page_id)]
        own = [self._receipt(row) for row in rows if row["client_id"] == client]
        return {"own_unresolved": own[:20], "other_unresolved_count": sum(row["client_id"] != client for row in rows),
                "global_unresolved_count": len(all_rows), "active_leases": len(self._leases),
                "unresolved_owners": self._public_owner_summary([row for row in all_rows if row["client_id"] != client]),
                "unresolved_owner_details_truncated": len({row["client_id"] for row in all_rows if row["client_id"] != client}) > 20,
                "other_lease": any(lease["client"] != client and (page_id is None or number == page_id)
                                    for number, lease in self._leases.items()),
                "paused": self._paused, "journal_available": not self._journal_fault}

    def _incident_plan(self, client, incident=None, page_id=None):
        page_id = incident["page_id"] if incident else page_id
        target = incident["target_id"] if incident else self._known_target(client, page_id)
        scope = incident["scope_digest"] if incident else self._recovery.scope(self._epoch, page_id, target)
        result = recovery_plan(incident, epoch=self._epoch, fences=self._recovery_fences(client, page_id, target),
                               budget=self._recovery.budget(client, scope), connection=self._connection_for_recovery())
        if incident:
            result["incident"] = self._recovery.public(incident)
        return result

    def _recovery_result(self, result):
        """Attach useful evidence without allowing optional diagnostics to mask input outcomes."""
        context = self._call_context
        if not context or self._closed or context["method"] in {"recovery_status", "recovery_plan"}:
            return result
        try:
            if not result.get("ok"):
                code = result.get("error", {}).get("code") or result.get("receipt", {}).get("error_code") or "BACKEND_ERROR"
                incident = self._record_failure(code, read_token=result.get("error", {}).get("diagnostics", {}).get("read_token"))
                if incident:
                    result["recovery"] = self._incident_plan(context["client"], incident)
                    result["recovery"]["automatic_read_retries_this_call"] = context["automatic_read_retries"]
                    if isinstance(result.get("error"), dict):
                        result["error"]["category"] = classify_failure(code).category
                else:
                    result["recovery"] = {"available": False, "durable": False, "automatic_replay_allowed": False}
            elif context["method"] in {"reconcile", "reconcile_closed"}:
                receipt = result.get("receipt", {})
                if receipt.get("request_id"):
                    self._recovery.resolve_action(context["client"], receipt["request_id"], verified=receipt.get("outcome_verified") is True)
            elif context["method"] in {"observe", "screenshot", "list_pages", "acquire", "renew"}:
                page_id = context["params"].get("page_id")
                target = self._known_target(context["client"], page_id)
                # An initially unbound read may have acquired a stable identity;
                # resolve its old scope as well as the now-known stable target.
                resolved = self._recovery.resolve_reads(context["client"], context["method"], self._epoch, page_id)
                if target:
                    resolved += self._recovery.resolve_reads(context["client"], context["method"], self._epoch, page_id, target)
                if context["incidents"] or resolved:
                    result["recovery"] = {"state": "fresh_read_succeeded", "automatic_read_retries_this_call": context["automatic_read_retries"],
                                          "incident_ids": context["incidents"], "resolved_read_incidents": resolved,
                                          "prior_action_outcome": "not_inferred", "automatic_replay_allowed": False}
            elif result.get("observation_error"):
                incident = self._record_failure(result["observation_error"]["code"])
                if incident:
                    result["recovery"] = self._incident_plan(context["client"], incident)
            if result.get("ok") and context["method"] == "observe":
                coverage = result.get("page", {}).get("accessibility_coverage", {})
                if coverage.get("state") == "partial":
                    incident = self._record_failure("PARTIAL_OBSERVATION", observed_target=result["page"].get("target_id"))
                    result["observation_warning"] = {"code": "PARTIAL_OBSERVATION", "usable_evidence": True,
                                                     "complete_page_content": False, "automatic_reload_allowed": False}
                    if incident:
                        result["recovery"] = self._incident_plan(context["client"], incident)
                elif coverage.get("state") == "complete":
                    resolved = self._recovery.resolve_coverage(context["client"], self._epoch,
                        context["params"].get("page_id"), result["page"].get("target_id"))
                    if resolved:
                        result.setdefault("recovery", {"state": "fresh_read_succeeded", "automatic_read_retries_this_call": 0,
                            "prior_action_outcome": "not_inferred", "automatic_replay_allowed": False})["resolved_coverage_incidents"] = resolved
            return result
        except sqlite3.Error:
            self._recovery_fault = True
            result["recovery"] = {"available": False, "durable": False, "automatic_replay_allowed": False}
            return result

    @staticmethod
    def _failure_context(method, error=None):
        # dispatched refers to this call only. A failed observe immediately
        # after a click must never be read as proof that the click did nothing.
        operation = method if isinstance(method, str) and method in _MUTATIONS | {"open_page", "observe", "acquire", "renew", "screenshot", "list_pages", "status", "receipt", "reconcile", "reconcile_closed", "pause", "resume", "release", "reconnect", "repair_connection"} else "unknown"
        if operation in _MUTATIONS | {"open_page"}:
            dispatched = getattr(error, "dispatched", None)
            acknowledged = getattr(error, "input_acknowledged", None)
            if dispatched is True or bool(getattr(error, "ambiguous", False)):
                # Errors can escape a mutation's own handler when recording its
                # failed/uncertain completion also fails. Preserve known dispatch
                # evidence; absence of that evidence is unknown, never preflight.
                return {"operation": operation, "dispatched": True if dispatched is True else None,
                        "input_acknowledged": acknowledged if type(acknowledged) is bool else None,
                        "failure_stage": "journal_after_dispatch" if dispatched is True and getattr(error, "code", None) == "JOURNAL_UNAVAILABLE" else "uncertain",
                        "automatic_replay_allowed": False, "next_action": "inspect_receipt_and_destination"}
            return {"operation": operation, "dispatched": False, "failure_stage": "preflight",
                    "input_acknowledged": False, "automatic_replay_allowed": False}
        return {"operation": operation, "dispatched": False,
                "failure_stage": "observation" if operation == "observe" else "read_or_control",
                "prior_action_outcome": "not_evaluated", "automatic_replay_allowed": False,
                "next_action": "inspect_prior_receipt_and_reobserve" if operation == "observe" else "inspect_error"}

    @staticmethod
    def _safe_diagnostics(value):
        if not isinstance(value, dict):
            return {}
        result = {}
        for key in ("reason", "phase"):
            item = value.get(key)
            if isinstance(item, str) and re.fullmatch(r"[a-z0-9_:-]{1,96}", item):
                result[key] = item
        for key in ("frame_count", "before_frame_count", "after_frame_count", "missing_context_count", "url_mismatch_count", "frame_coverage_count", "retry_after_ms", "pending_read_count", "oldest_pending_ms", "late_responses_drained"):
            item = value.get(key)
            maximum = 3600000 if key in {"retry_after_ms", "oldest_pending_ms"} else 10000
            if type(item) is int and 0 <= item <= maximum:
                result[key] = item
        for key in ("transport_preserved", "pending_read", "retry_safe", "owned_helper_exit_verified"):
            if type(value.get(key)) is bool:
                result[key] = value[key]
        read_token = value.get("read_token")
        if isinstance(read_token, str) and re.fullmatch(r"[a-f0-9]{64}", read_token):
            result["read_token"] = read_token
        return result

    @staticmethod
    def _safe_coverage(value):
        """Forward bounded frame-coverage facts, never invent visibility evidence."""
        if not isinstance(value, dict):
            return None
        state = value.get("state")
        result = {"scope": "frame_document_roots", "state": state if state in {"complete", "partial", "unknown"} else "unknown",
                  "full_text_guaranteed": False, "visibility_guaranteed": False}
        for key in ("authoritative_frame_count", "mapped_frame_count", "missing_frame_count", "snapshot_node_count",
                    "snapshot_uid_count", "snapshot_document_count", "unmapped_node_count"):
            if type(value.get(key)) is int and 0 <= value[key] <= 10000:
                result[key] = value[key]
        reason = value.get("reason")
        if isinstance(reason, str) and re.fullmatch(r"[a-z_]{1,80}", reason):
            result["reason"] = reason
        frames = value.get("frames")
        if isinstance(frames, list):
            result["frames"] = []
            for frame in frames[:64]:
                if not isinstance(frame, dict) or not re.fullmatch(r"[a-f0-9]{64}", str(frame.get("frame_id", ""))):
                    continue
                if type(frame.get("document_present")) is not bool or type(frame.get("snapshot_node_count")) is not int or not 0 <= frame["snapshot_node_count"] <= 10000:
                    continue
                result["frames"].append({"frame_id": frame["frame_id"], "document_present": frame["document_present"],
                                         "snapshot_node_count": frame["snapshot_node_count"],
                                         "reason": "document_root_present" if frame["document_present"] else "document_root_not_in_snapshot"})
            result["frame_details_truncated"] = len(frames) > 64
        return result

    @staticmethod
    def _error(code, message, retryable=False, ambiguous=False):
        return {"ok": False, "error": {"code": code, "message": message,
                                        "retryable": retryable, "ambiguous": ambiguous}}

    @staticmethod
    def _backend_code(exc):
        value = str(getattr(exc, "code", "BACKEND_ERROR")).upper().replace("-", "_")
        known = _DENIED | _RECOVERABLE | RECOVERY_CODES | {"BACKEND_ERROR", "NOT_FOUND", "INVALID_ARGUMENT", "INVALID_URL",
                                        "AMBIGUOUS_TARGET", "UNSUPPORTED", "NOT_CONNECTED", "CANCELLED", "PAGE_MISSING",
                                        "NAVIGATION_FAILED", "INVALID_REQUEST", "PROTOCOL_ERROR"}
        return value if value in known else "BACKEND_ERROR"

    def _prune(self):
        now = self._clock()
        self._leases = {k: v for k, v in self._leases.items() if v["expires"] > now}
        self._observations = {k: v for k, v in self._observations.items() if v["expires"] > now}

    def _dispatch(self, method, p, client):
        if method in {"recovery_status", "recovery_plan"}:
            allowed = {"page_id", "limit"} if method == "recovery_status" else {"page_id", "incident_id"}
            self._schema(p, allowed)
            page_id = self._page_id(p["page_id"]) if "page_id" in p else None
            limit = p.get("limit", 10)
            if type(limit) is not int or not 1 <= limit <= 50:
                raise CoreError("INVALID_ARGUMENT", "Recovery history limit must be between 1 and 50.")
            if method == "recovery_plan":
                if "incident_id" in p:
                    self._identifier(p["incident_id"], "incident_id")
                    incident = self._recovery.get(client, p["incident_id"])
                    if incident is None:
                        raise CoreError("REQUEST_NOT_FOUND", "No recovery incident owned by this actor matches that identifier.")
                    if page_id is not None and incident["page_id"] != page_id:
                        raise CoreError("INVALID_ARGUMENT", "The incident does not belong to the requested page.")
                else:
                    rows = self._recovery.recent(client, page_id, 1)
                    incident = rows[0] if rows else None
                return {"ok": True, "epoch": self._epoch, "read_only": True, "plan": self._incident_plan(client, incident, page_id)}
            rows = self._recovery.recent(client, page_id, limit)
            return {"ok": True, "epoch": self._epoch, "read_only": True, "journal_available": not self._recovery_fault,
                    "model_calls": 0, "incidents": [self._recovery.public(row) for row in rows],
                    "fences": self._recovery_fences(client, page_id, self._known_target(client, page_id)),
                    "limits": {"actor_incidents": self._recovery.MAX_PER_ACTOR, "total_incidents": self._recovery.MAX_INCIDENTS,
                               "events_per_incident": self._recovery.MAX_EVENTS_PER_INCIDENT,
                               "retry_window_seconds": self._recovery.WINDOW_SECONDS,
                               "automatic_retries_per_actor_resource": self._recovery.ACTOR_RETRIES,
                               "automatic_retries_per_shared_resource": self._recovery.RESOURCE_RETRIES}}
        if method == "status":
            self._schema(p, ())
            unresolved = self._db.execute("SELECT COUNT(*) FROM actions WHERE state IN ('prepared','in_flight','unknown') AND reconciliation IS NULL").fetchone()[0]
            own_unresolved = self._db.execute("SELECT * FROM actions WHERE state IN ('prepared','in_flight','unknown') AND client_id=? "
                                              "ORDER BY created DESC LIMIT 50", (client,)).fetchall()
            return {"ok": True, "epoch": self._epoch, "backend_epoch": self._backend_epoch,
                    "paused": self._paused, "journal_available": not self._journal_fault, "unresolved_actions": unresolved,
                    "recovery": {"available": True, "journal_available": not self._recovery_fault,
                                 "methods": ["recovery_status", "recovery_plan"], "automatic_reconnect": False,
                                 "automatic_mutation_replay": False, "model_calls": 0},
                    "fingerprint_cache": {"entries": len(self._fingerprints), "capacity": self._fingerprint_capacity},
                    "unresolved_receipts": [self._receipt(row) for row in own_unresolved],
                    "leases": [{"page_id": k, "client_id": v["client"],
                                "expires_in": max(0, v["expires"] - self._clock())}
                               for k, v in self._leases.items()]}
        if method in {"pause", "resume"}:
            self._schema(p, ())
            paused = method == "pause"
            self._journal_write("INSERT OR REPLACE INTO settings(key,value) VALUES('paused',?)",
                                ("true" if paused else "false",))
            self._paused = paused
            self._leases.clear()
            self._observations.clear()
            return {"ok": True, "paused": self._paused, "epoch": self._epoch}
        if method == "list_pages":
            self._schema(p, ())
            pages = self._read(self.backend.list_pages)
            return {"ok": True, "epoch": self._epoch, "pages": pages}
        if method == "repair_connection":
            return self._repair_connection(p, client)
        if method == "reconnect":
            self._schema(p, {"retire_stalled_read", "expected_epoch", "incident_id"})
            retire = p.get("retire_stalled_read", False)
            if type(retire) is not bool:
                raise CoreError("INVALID_ARGUMENT", "retire_stalled_read must be a boolean.")
            if retire:
                if "expected_epoch" not in p or "incident_id" not in p:
                    raise CoreError("INVALID_ARGUMENT", "Explicit stalled-read retirement requires expected_epoch and an owned incident_id.")
                self._active()
                self._check_epoch(p)
                self._identifier(p["incident_id"], "incident_id")
                incident = self._recovery.get(client, p["incident_id"])
                if incident is None:
                    raise CoreError("REQUEST_NOT_FOUND", "No owned incident matches this stalled-read retirement request.")
                if (incident["error_code"] not in {"READ_TIMEOUT", "READ_STALLED"} or incident["state"] not in {"open", "exhausted"}
                        or incident["epoch_digest"] != recovery_digest(self._epoch) or not incident.get("read_token")):
                    raise CoreError("READ_RETIREMENT_NOT_PERMITTED", "The incident does not prove this actor observed an unresolved read in the current connection.")
            elif "incident_id" in p:
                raise CoreError("INVALID_ARGUMENT", "incident_id is only accepted for explicit stalled-read retirement.")
            elif "expected_epoch" in p:
                self._check_epoch(p)
            if any(lease["client"] != client for lease in self._leases.values()):
                raise CoreError("LEASE_BUSY", "Another actor holds a live lease. Wait for its release before replacing the shared connection.", retryable=True)
            if self._db.execute("SELECT 1 FROM actions WHERE client_id<>? AND state IN ('prepared','in_flight','unknown') "
                                "AND reconciliation IS NULL LIMIT 1", (client,)).fetchone():
                raise CoreError("UNRESOLVED_ACTION", "Another actor has an uncertain action. Coordinate its reconciliation before replacing the shared connection.", ambiguous=True)
            if retire and self._db.execute("SELECT 1 FROM actions WHERE state IN ('prepared','in_flight','unknown') AND reconciliation IS NULL LIMIT 1").fetchone():
                raise CoreError("UNRESOLVED_ACTION", "Read-helper retirement cannot proceed while any actor has uncertain or in-flight browser input.", ambiguous=True)
            health = None
            prior_notice = None
            if hasattr(self.backend, "connection_status"):
                # Reads can outlive the caller's deadline without a page lease or
                # mutation receipt. Never let another actor's reconnect destroy
                # that pending handler or misrepresent its eventual result.
                status = self.backend.connection_status()  # non-starting status only
                health = status.get("read_recovery") if isinstance(status, dict) else None
                if not isinstance(health, dict) or health.get("state") not in {"ready", "draining", "stalled", "fatal", "not_started"}:
                    raise CoreError("PROTOCOL_ERROR", "The pending-read status could not be established before reconnect.")
                pending = health.get("pending_read_count")
                outstanding = health.get("outstanding_request_count", 0 if health.get("state") == "not_started" else None)
                if type(pending) is not int or pending < 0 or type(outstanding) is not int or outstanding < 0:
                    raise CoreError("PROTOCOL_ERROR", "The pending-read status was invalid; reconnect was not attempted.")
                notice = health.get("late_terminal_notice_pending", False)
                if type(notice) is not bool:
                    raise CoreError("PROTOCOL_ERROR", "The late-read notice status was invalid; reconnect was not attempted.")
                if notice:
                    late_code = str(health.get("last_late_code", "")).upper()
                    if late_code not in _DENIED | {"CONSENT_REQUIRED", "DIALOG_OPEN", "CONNECTION_LOST"}:
                        raise CoreError("PROTOCOL_ERROR", "An unresolved late-read notice must be inspected before reconnect.")
                    if late_code != "CONNECTION_LOST" or retire:
                        raise CoreError(late_code, "A late read returned a terminal notice that has not been surfaced. Preserve the current connection and inspect its exact stop; no reconnect was attempted.")
                    prior_notice = late_code  # transport loss is not an access denial
                if not retire and (health.get("state") in {"draining", "stalled"} or pending or (outstanding and health.get("state") != "fatal")):
                    raise CoreError("READ_PENDING", "A shared read handler has not settled. Preserve this connection and inspect status before any replacement.")
            if retire:
                if not health or health.get("retirement_eligible") is not True or health.get("state") != "stalled":
                    raise CoreError("READ_RETIREMENT_NOT_PERMITTED", "The backend has not proved that every pending handler is an eligible stalled pure read.")
                read_token, retirement_token = health.get("read_token"), health.get("retirement_token")
                if (not isinstance(read_token, str) or not isinstance(retirement_token, str)
                        or not re.fullmatch(r"[a-f0-9]{64}", read_token) or not re.fullmatch(r"[a-f0-9]{64}", retirement_token)):
                    raise CoreError("PROTOCOL_ERROR", "The backend did not provide bounded pending-read retirement identity.")
                if not hmac.compare_digest(incident["read_token"], read_token):
                    raise CoreError("READ_RETIREMENT_CHANGED", "The current pending read no longer matches the owned incident; no helper was replaced.")
            else:
                # Legacy explicit reconnect invalidates handles even on failure.
                self._sync_epoch(force=True)
            outcome = None
            try:
                outcome = self.backend.reconnect(retire_stalled_read=True, expected_read_token=retirement_token) if retire else self.backend.reconnect()
            except BrowserError as error:
                evidence = getattr(error, "diagnostics", {})
                if retire and isinstance(evidence, dict) and evidence.get("owned_helper_exit_verified") is True and evidence.get("read_token") == incident["read_token"]:
                    try:
                        self._recovery.resolve_retired_read(client, incident["incident_id"])
                    except sqlite3.Error:
                        self._recovery_fault = True
                    self._sync_epoch(force=True)
                raise
            finally:
                self._sync_epoch(force=not retire)
            response = {"ok": True, "epoch": self._epoch, "reconnected": True}
            if retire:
                if (not isinstance(outcome, dict) or outcome.get("retired_stalled_read") is not True
                        or outcome.get("owned_helper_exit_verified") is not True or outcome.get("previous_read_token") != incident["read_token"]):
                    raise CoreError("HELPER_RETIREMENT_UNCONFIRMED", "The backend did not return verified exit evidence for this exact read helper.")
                self._sync_epoch(force=True)
                response.update(epoch=self._epoch, retired_stalled_read=True, owned_helper_exit_verified=True,
                                prior_read_token=incident["read_token"], chrome_close_requested=False,
                                browser_consent_may_recur=True, automatic=False)
                try:
                    response["recovery_incident_resolution_recorded"] = self._recovery.resolve_retired_read(client, incident["incident_id"])
                except sqlite3.Error:
                    self._recovery_fault = True
                    response["recovery_incident_resolution_recorded"] = False
            if prior_notice:
                response["prior_read_notice"] = prior_notice
                self._record_failure(prior_notice)
            return response
        if method == "observe":
            self._schema(p, {"page_id", "role", "name_contains", "output", "max_chars", "offset", "limit",
                             "subtree", "text_contains", "context_chars"}, {"page_id"})
            for name, limit in (("role", 100), ("name_contains", 1000), ("text_contains", 1000)):
                if name in p and (not isinstance(p[name], str) or not 1 <= len(p[name]) <= limit):
                    raise CoreError("INVALID_ARGUMENT", "Observation filters must be nonempty bounded text.")
            if p.get("output", "both") not in {"both", "elements", "snapshot"}:
                raise CoreError("INVALID_ARGUMENT", "Observation output must be both, elements, or snapshot.")
            for name, low, high in (("max_chars", 1, 65536), ("offset", 0, 100000000),
                                    ("limit", 1, 1000), ("context_chars", 0, 2000)):
                if name in p and (type(p[name]) is not int or not low <= p[name] <= high):
                    raise CoreError("INVALID_ARGUMENT", f"{name} is outside its supported integer range.")
            page_id = self._page_id(p["page_id"])
            page = self._read(lambda: self.backend.observe(page_id), target_bound=True)
            bounded = self._bounded_observation(page, p)
            token = secrets.token_urlsafe(24)
            self._observations[token] = {"client": client, "page_id": page_id, "epoch": self._epoch,
                                         "expires": self._clock() + self._observation_ttl,
                                         "url": page.get("url"), "document_id": page.get("document_id"),
                                         "target_id": page.get("target_id"),
                                         # Only identifiers actually returned to this observer
                                         # may disambiguate input. Retain no readable labels.
                                         "targets": {element["uid"]: self._target_signature(element)
                                                     for element in bounded.get("elements", [])
                                                     if isinstance(element.get("uid"), str)}}
            if len(self._observations) > 256:
                oldest = min(self._observations, key=lambda k: self._observations[k]["expires"])
                del self._observations[oldest]
            return {"ok": True, "epoch": self._epoch, "observation_token": token,
                    "page": bounded}
        if method == "acquire":
            self._schema(p, {"page_id", "ttl"}, {"page_id"})
            self._active()
            page_id = self._page_id(p["page_id"])
            ttl = p.get("ttl", 60)
            if isinstance(ttl, bool) or not isinstance(ttl, (int, float)) or not 1 <= ttl <= 120:
                raise CoreError("INVALID_ARGUMENT", "Lease ttl must be between 1 and 120 seconds.")
            if page_id in self._leases:
                raise CoreError("LEASE_BUSY", "This page already has a live mutation lease.", retryable=True)
            if page_id not in {page.get("id", page.get("page_id")) for page in self._read(self.backend.list_pages, target_bound=True)}:
                raise CoreError("PAGE_NOT_FOUND", "The requested page no longer exists.")
            page_identity = self._read(lambda: self.backend.observe(page_id), target_bound=True)
            if not page_identity.get("target_id"):
                raise CoreError("PAGE_CHANGED", "The page has no verified stable target identity.")
            token = secrets.token_urlsafe(24)
            self._leases[page_id] = {"client": client, "token": token, "epoch": self._epoch,
                                     "expires": self._clock() + ttl, "target_id": page_identity["target_id"]}
            return {"ok": True, "page_id": page_id, "lease_token": token,
                    "epoch": self._epoch, "expires_in": ttl, "target_id": page_identity["target_id"]}
        if method == "renew":
            self._schema(p, {"page_id", "lease_token", "expected_epoch", "ttl"},
                         {"page_id", "lease_token", "expected_epoch"})
            self._active()
            page_id = self._page_id(p["page_id"])
            ttl = p.get("ttl", 60)
            if type(ttl) is not int or not 1 <= ttl <= 120:
                raise CoreError("INVALID_ARGUMENT", "Lease ttl must be an integer between 1 and 120 seconds.")
            self._check_epoch(p)
            self._check_lease(page_id, p, client)
            identity = self._read(lambda: self.backend.observe(page_id), target_bound=True)
            self._check_epoch(p)
            self._check_lease(page_id, p, client)
            if identity.get("target_id") != self._leases[page_id]["target_id"]:
                raise CoreError("LEASE_TARGET_CHANGED", "The page number now refers to a different target; acquire a new lease.")
            self._leases[page_id]["expires"] = self._clock() + ttl
            return {"ok": True, "page_id": page_id, "lease_token": self._leases[page_id]["token"],
                    "epoch": self._epoch, "expires_in": ttl, "renewed": True}
        if method == "release":
            self._schema(p, {"page_id", "lease_token"}, {"page_id", "lease_token"})
            page_id = self._page_id(p["page_id"])
            lease = self._leases.get(page_id)
            if not lease or lease["client"] != client or not hmac.compare_digest(str(p["lease_token"]), lease["token"]):
                raise CoreError("LEASE_INVALID", "The page lease is absent, expired, or belongs to another client.")
            del self._leases[page_id]
            return {"ok": True, "released": True}
        if method == "receipt":
            self._schema(p, {"request_id"}, {"request_id"})
            row = self._owned_receipt(p["request_id"], client)
            return {"ok": True, "receipt": self._receipt(row)}
        if method == "reconcile":
            return self._reconcile(p, client)
        if method == "reconcile_closed":
            return self._reconcile_closed(p, client)
        if method == "open_page":
            self._schema(p, {"url", "request_id", "expected_epoch"}, {"url", "request_id", "expected_epoch"})
            self._url(p["url"])
            replay = self._existing(method, p, client)
            if replay is not None:
                return replay
            self._active()
            self._check_epoch(p)
            self._check_unresolved(None)
            return self._mutate(method, p, client, lambda: self.backend.new_page(p["url"]))
        if method == "screenshot":
            self._schema(p, {"page_id"}, {"page_id"})
            page_id = self._page_id(p["page_id"])
            return {"ok": True, "epoch": self._epoch,
                    "result": self._read(lambda: self.backend.execute("screenshot", page_id, {}), target_bound=True)}
        if method in _MUTATIONS:
            extra = {"navigate": {"url"}, "click": {"target"}, "fill": {"target", "value"},
                     "upload": {"target", "file_path"}, "press_key": {"key"}, "drag": {"source", "target"}}[method]
            self._schema(p, _BASE | extra, (_BASE - {"expect"}) | extra)
            page_id = self._page_id(p["page_id"])
            if method == "navigate":
                self._url(p["url"])
            elif method == "fill":
                if not isinstance(p["value"], str) or len(p["value"]) > 65536:
                    raise CoreError("INVALID_ARGUMENT", "Fill value must be text of at most 65536 characters.")
            elif method == "upload":
                if not isinstance(p["file_path"], str) or not Path(p["file_path"]).is_absolute():
                    raise CoreError("INVALID_ARGUMENT", "Upload requires an explicit absolute file path.")
            elif method == "press_key":
                from .backend import validate_key
                try:
                    validate_key(p["key"])
                except BrowserError:
                    raise CoreError("INVALID_ARGUMENT", "Unsupported web key or chord; use the published canonical key set.") from None
            self._validate_expect(p.get("expect"))
            replay = self._existing(method, p, client)
            if replay is not None:
                return replay
            self._active()
            self._check_epoch(p)
            self._check_lease(page_id, p, client)
            observation = self._check_observation(page_id, p, client)
            self._check_unresolved(page_id, observation.get("target_id"))
            fresh = self._read(lambda: self.backend.observe(page_id), target_bound=True)
            # A browser or document change invalidates the actor's prior intent.
            self._check_epoch(p)
            self._check_lease(page_id, p, client)
            self._check_observation(page_id, p, client)
            if fresh.get("target_id") != self._leases[page_id].get("target_id"):
                raise CoreError("LEASE_TARGET_CHANGED", "The lease belongs to a different stable browser target.")
            if (fresh.get("url") != observation["url"] or fresh.get("document_id") != observation.get("document_id")
                    or fresh.get("target_id") != observation.get("target_id")):
                self._invalidate_page(page_id)
                raise CoreError("PAGE_CHANGED", "The page navigated after observation; observe it again.", retryable=True)
            self._check_unresolved(page_id, fresh.get("target_id"))
            if method == "navigate":
                args = {"url": p["url"]}
            elif method == "press_key":
                args = {"key": p["key"]}
            elif method == "drag":
                args = {"from_uid": self._resolve(fresh, p["source"], observation.get("targets")),
                        "to_uid": self._resolve(fresh, p["target"], observation.get("targets"))}
                if args["from_uid"] == args["to_uid"]:
                    raise CoreError("INVALID_ARGUMENT", "Drag source and destination must be different elements.")
            else:
                args = {"uid": self._resolve(fresh, p["target"], observation.get("targets"))}
            if method in {"press_key", "drag", "upload"} or (p.get("expect") or {}).get("tab_closed"):
                args.update(expected_target_id=fresh.get("target_id"), expected_document_id=fresh.get("document_id"))
            if (p.get("expect") or {}).get("tab_closed"):
                args["expect_tab_closed"] = True
            if method == "fill":
                args["value"] = p["value"]
            if method == "upload":
                args["file_path"] = p["file_path"]
            return self._mutate(method, p, client, lambda: self.backend.execute(method, page_id, args),
                                target_id=fresh.get("target_id"), before=fresh)
        raise CoreError("UNKNOWN_METHOD", "The requested controller method is not supported.")

    def _read(self, fn, *, target_bound=False):
        """Recover same-connection read races, never automatically reconnect.

        Deadlines do not establish a stopped handler. Only synchronous typed
        observation races may be repeated; pending requests and denials return
        precise recovery evidence. Durable actor and shared-resource budgets
        bound retries across calls, actors and broker restarts.
        """
        initial_epoch = self._epoch
        def check_target_epoch():
            if target_bound and self._epoch != initial_epoch:
                raise CoreError("STALE_EPOCH", "The browser connection changed. Relist pages and rebind the intended target before reading or acting.", retryable=True)
        max_attempts = 3 if self._call_context and self._call_context["method"] in {"observe", "list_pages", "screenshot"} else 2
        for attempt in range(max_attempts):
            try:
                value = fn()
                self._sync_epoch()
                check_target_epoch()
                return value
            except BrowserError as exc:
                self._sync_epoch()
                check_target_epoch()
                code = self._backend_code(exc)
                if code not in READ_RACES or attempt >= max_attempts - 1:
                    raise
                if (target_bound and self._epoch != initial_epoch) or not self._reserve_read_retry(code):
                    raise
        raise CoreError("BACKEND_ERROR", "The read could not be completed.")

    def _reserve_read_retry(self, code):
        incident = self._record_failure(code)
        if not incident:
            return False
        try:
            allowed = self._recovery.reserve_retry(self._call_context["client"], incident["incident_id"])
            if allowed:
                self._call_context["automatic_read_retries"] += 1
            return allowed
        except sqlite3.Error:
            self._recovery_fault = True
            return False

    @staticmethod
    def _bounded_observation(page, filters):
        """Produce bounded display-only excerpts, retaining full identity fencing.

        Snapshot pagination counts Unicode characters; element pagination counts
        complete elements. Exact names are never partially returned as targets.
        No excerpt or token replaces full fresh preflight target resolution.
        """
        def encoded(value):
            return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        def size(value):
            return len(encoded(value).encode("utf-8"))
        def bounded_text(value, budget):
            return value.encode("utf-8")[:budget].decode("utf-8", errors="ignore") if isinstance(value, str) else ""
        def annotations(element):
            states = []
            for key in ("selected", "checked", "expanded", "disabled", "required"):
                value = element.get(key)
                if value is True:
                    states.append(f"[{key}]")
                elif value is False:
                    states.append(f"[{key}=false]")
                elif key == "checked" and value == "mixed":
                    states.append("[checked=mixed]")
            if "value" in element:
                states.append(f'[value={json.dumps(element["value"], ensure_ascii=False)}]')
            return " " + " ".join(states) if states else ""
        def line(element):
            depth = element.get("depth", 0)
            depth = depth if type(depth) is int and 0 <= depth <= 100 else 0
            return f'{"  " * depth}uid={element.get("uid", "")} {element.get("role", "")} {json.dumps(element.get("name", ""), ensure_ascii=False)}' + annotations(element)
        def annotate_line(match):
            element = by_uid.get(match[1])
            if element is None:
                return match[0]
            # A raw text excerpt can be independent of the target list (for
            # example a backend diagnostic). Never rewrite a coincidentally
            # matching UID unless its visible role/name also match the node.
            header = re.match(r"\s+([^\s]+)\s+(.*)", match[2])
            if not header or header[1] != element.get("role"):
                return match[0]
            try:
                name, _ = json.JSONDecoder().raw_decode(header[2])
            except ValueError:
                return match[0]
            return line(element) if name == element.get("name") else match[0]

        mode = filters.get("output", "both")
        max_chars = filters.get("max_chars", 65536)
        offset, count = filters.get("offset", 0), filters.get("limit", 200)
        elements = []
        # Displayed values are an allowlist, not arbitrary input contents. This
        # also prevents a future backend field-value expansion leaking typed
        # text/passwords through either structured or compact output.
        for original in page.get("elements", []):
            element = {key: value for key, value in original.items()
                       if key not in {"value", "valuetext", "value_source"}}
            if element.get("role") in {"slider", "progressbar", "meter", "scrollbar"}:
                value = original.get("value")
                if type(value) in (int, float) and float("-inf") < value < float("inf"):
                    element.update(value=value, value_source="numeric_range")
            elements.append(element)
        by_uid = {element.get("uid"): element for element in elements if element.get("uid")}
        selected_options = {}
        for option in elements:
            if option.get("role") != "option" or option.get("selected") is not True:
                continue
            ancestor, seen = option.get("parent_uid"), set()
            while ancestor in by_uid and ancestor not in seen and len(seen) < 100:
                seen.add(ancestor)
                parent = by_uid[ancestor]
                if parent.get("role") in {"combobox", "listbox"}:
                    selected_options.setdefault(ancestor, []).append(option.get("name", ""))
                    break
                ancestor = parent.get("parent_uid")
        for uid, labels in selected_options.items():
            by_uid[uid].update(value=labels[0] if len(labels) == 1 else labels,
                              value_source="selected_option_labels")
        selected = elements
        subtree = filters.get("subtree")
        if subtree is not None:
            root_uid = Controller._resolve(page, subtree)
            included = {root_uid}
            # Parent links, not indentation in arbitrary page text, define scope.
            for _ in range(min(len(elements), 101)):
                added = {element.get("uid") for element in elements if element.get("parent_uid") in included}
                if added <= included:
                    break
                included.update(added)
            selected = [element for element in elements if element.get("uid") in included]
        role = filters.get("role")
        name = filters.get("name_contains", "").casefold()
        matched = [element for element in selected if (role is None or element.get("role") == role)
                   and name in str(element.get("name", "")).casefold()]
        filtered = bool(role is not None or name or subtree is not None or filters.get("text_contains"))
        raw = page.get("snapshot", "") if not (role is not None or name or subtree is not None) else "\n".join(map(line, matched))
        raw = raw if isinstance(raw, str) else ""
        # Use the same sanitized node representation for full and filtered
        # snapshots. Preserve non-node page text (including fake/test backends).
        raw = re.sub(r"(?m)^[ \t]*uid=([A-Za-z0-9_.:-]+)([^\r\n]*)", annotate_line, raw)
        if mode == "snapshot":
            # Upstream element IDs may change on every snapshot. Remove only
            # generated line prefixes so offsets describe stable readable text.
            raw = re.sub(r"(?m)^(\s*)uid=[A-Za-z0-9_.:-]+\s+", r"\1", raw)
        source_kind = "full" if not (role is not None or name or subtree is not None) else "selected_subtree" if subtree else "selected_elements"
        text_match_count = None
        if filters.get("text_contains"):
            needle = filters["text_contains"]
            context = filters.get("context_chars", 200)
            spans = []
            text_match_count = 0
            for match in re.finditer(re.escape(needle), raw, re.IGNORECASE):
                text_match_count += 1
                start, end = max(0, match.start() - context), min(len(raw), match.end() + context)
                if spans and start <= spans[-1][1]:
                    spans[-1] = (spans[-1][0], max(spans[-1][1], end))
                else:
                    spans.append((start, end))
            raw = "\n…\n".join(raw[start:end] for start, end in spans)
            source_kind = "text_context"
            matched = [element for element in matched if re.search(re.escape(needle), str(element.get("name", "")), re.IGNORECASE)]
        result = {key: page.get(key) for key in ("page_id", "epoch", "document_id", "target_id")}
        result.update(url=bounded_text(page.get("url"), 32768), title=bounded_text(page.get("title"), 4096),
                      output=mode, matched_count=len(matched), returned_count=0, filtered=filtered,
                      truncated=False, snapshot_source=source_kind, frame_count=len(page.get("frames", [])),
                      offset=offset, offset_unit="characters" if mode == "snapshot" else "elements", next_offset=None)
        coverage = Controller._safe_coverage(page.get("accessibility_coverage"))
        if coverage is not None:
            result["accessibility_coverage"] = coverage
        if text_match_count is not None:
            result["text_match_count"] = text_match_count
        metadata_truncated = result["url"] != page.get("url", "") or result["title"] != page.get("title", "")
        wire_limit = _OBSERVATION_BYTES - 4096
        if mode == "snapshot":
            result["total_chars"] = len(raw)
            result["content_sha256"] = hashlib.sha256(raw.encode("utf-8")).hexdigest()
            result["snapshot_schema"] = "role_name_state_no_transient_uid_v2"
            excerpt = raw[offset:offset + max_chars]
            # UTF-8 wire budget may be tighter than a requested character budget.
            while size({**result, "snapshot": excerpt}) > wire_limit and excerpt:
                excerpt = excerpt[:max(0, len(excerpt) - max(1, len(excerpt) // 8))]
            result["snapshot"] = excerpt
            result["returned_chars"] = len(excerpt)
            result["next_offset"] = offset + len(excerpt) if excerpt and offset + len(excerpt) < len(raw) else None
            result["truncated"] = metadata_truncated or offset > 0 or offset + len(excerpt) < len(raw)
            return result
        result["elements"] = []
        if mode == "both":
            result["snapshot"] = ""
        used_chars, lines = 0, []
        for element in matched[offset:offset + count]:
            element_chars = len(encoded(element))
            candidate_lines = lines + [line(element)]
            snapshot = "\n".join(candidate_lines)
            candidate = {**result, "elements": result["elements"] + [element]}
            if mode == "both":
                candidate["snapshot"] = snapshot
            content_chars = used_chars + element_chars + (len(snapshot) if mode == "both" else 0)
            if content_chars > max_chars or size(candidate) > wire_limit:
                break
            result["elements"].append(element)
            lines = candidate_lines
            used_chars += element_chars
        result["returned_count"] = len(result["elements"])
        end = offset + result["returned_count"]
        result["next_offset"] = end if result["returned_count"] and end < len(matched) else None
        result["truncated"] = metadata_truncated or offset > 0 or end < len(matched)
        if mode == "both":
            result["snapshot"] = "\n".join(lines)
            result["snapshot_source"] = "selected_elements"
            # Preserve the familiar complete snapshot only when this page of
            # elements is complete and the combined budgets genuinely permit it.
            if offset == 0 and end == len(matched):
                candidate = {**result, "snapshot": raw, "snapshot_source": source_kind}
                if used_chars + len(raw) <= max_chars and size(candidate) <= wire_limit:
                    result = candidate
        if result["returned_count"] == 0 and offset < len(matched):
            result["element_exceeds_budget"] = True
        return result

    def _repair_connection(self, p, client):
        """Retire only a failed owned helper, preserving all uncertain input.

        The durable ticket makes transport replacement idempotent. It is not an
        action receipt and never proves that an earlier website effect finished.
        The backend rechecks its own pending work atomically and proves exact
        process exit; zero outstanding counters alone are never that proof.
        """
        self._schema(p, {"expected_epoch", "request_id"}, {"expected_epoch", "request_id"})
        request_id = self._identifier(p["request_id"], "request_id")
        if not isinstance(p["expected_epoch"], str) or not 1 <= len(p["expected_epoch"]) <= 128:
            raise CoreError("INVALID_ARGUMENT", "expected_epoch must be a bounded current controller identity.")
        prior = self._db.execute("SELECT * FROM connection_repairs WHERE request_id=?", (request_id,)).fetchone()
        if prior:
            if prior["client_id"] != client:
                raise CoreError("REQUEST_OWNER_MISMATCH", "The repair ticket belongs to another actor.")
            if prior["expected_epoch"] != p["expected_epoch"]:
                raise CoreError("REQUEST_CONFLICT", "A repair request ID cannot describe a different connection.")
            response = json.loads(prior["result_json"]) if prior["result_json"] else {
                **self._error("REPAIR_OUTCOME_UNKNOWN", "The earlier repair did not record a terminal result; inspect current connection state before another explicit repair.", ambiguous=True),
                "repair_ticket": {"request_id": request_id, "state": "unknown"},
                "automatic_replay_allowed": False}
            return {**response, "replayed": True, "current_epoch": self._epoch}
        if self._db.execute("SELECT 1 FROM actions WHERE request_id=?", (request_id,)).fetchone():
            raise CoreError("REQUEST_CONFLICT", "This request ID already identifies a browser action.")
        self._active()
        self._check_epoch(p)
        if self._leases:
            raise CoreError("LEASE_BUSY", "Release or let all live leases expire before replacing this shared helper.")
        if not callable(getattr(self.backend, "repair_connection", None)):
            raise CoreError("UNSUPPORTED", "The backend cannot prove exact helper retirement for observation recovery.")
        status = self._connection_for_recovery()
        health = status.get("read_recovery", {}) if isinstance(status, dict) else {}
        gate = status.get("connection_gate", {}) if isinstance(status, dict) else {}
        gate_stop = {"explicit_denial": "ACCESS_DENIED", "authentication_required": "AUTHENTICATION_REQUIRED",
                     "consent_required": "CONSENT_REQUIRED", "dialog_open": "DIALOG_OPEN"}.get(gate.get("failure", {}).get("subtype"))
        if not health or health.get("state") not in {"ready", "draining", "stalled", "fatal", "not_started"}:
            raise CoreError("PROTOCOL_ERROR", "Current handler status is unavailable; no repair was attempted.")
        if health.get("late_terminal_notice_pending"):
            code = health.get("last_late_code")
            if code != "CONNECTION_LOST":
                raise CoreError(code if code in _DENIED | {"CONSENT_REQUIRED", "DIALOG_OPEN"} else "PROTOCOL_ERROR",
                                "A late terminal notice must be respected before replacing the connection.")
        if gate_stop:
            raise CoreError(gate_stop, "The connection reports an explicit stop; repair cannot bypass it.")
        if status.get("browser_connection") == "access_denied" or gate.get("state") == "denied":
            raise CoreError("ACCESS_DENIED", "Connection access was denied; replacement cannot bypass that denial.")
        if status.get("browser_connection") == "awaiting_authorization" or gate.get("state") == "pending":
            raise CoreError("CONSENT_REQUIRED", "Keep the existing consent attempt pending; no replacement was attempted.")
        if health.get("state") == "not_started":
            raise CoreError("CONNECTION_REPAIR_NOT_NEEDED", "No prior helper exists to retire; an ordinary read can establish the initial connection.")
        pending, outstanding = health.get("pending_read_count"), health.get("outstanding_request_count")
        if type(pending) is not int or type(outstanding) is not int:
            raise CoreError("PROTOCOL_ERROR", "Current pending-handler counts are unavailable.")
        dead_reads = health.get("state") == "fatal" and health.get("dead_helper_read_retirement_eligible") is True
        if (pending or outstanding or health.get("state") in {"draining", "stalled"}) and not dead_reads:
            raise CoreError("READ_PENDING", "A handler remains outstanding; repair cannot overlap live or unsettled handler work.")
        if status.get("browser_connection") != "reconnect_required" and health.get("state") != "fatal":
            raise CoreError("CONNECTION_REPAIR_NOT_NEEDED", "No failed connection requiring helper retirement is established.")
        old_backend_epoch = self._backend_epoch
        now = time.time()
        self._journal_write("INSERT INTO connection_repairs(request_id,client_id,expected_epoch,backend_epoch,state,created,updated) VALUES(?,?,?,?,?,?,?)",
                            (request_id, client, self._epoch, old_backend_epoch, "prepared", now, now))
        response = None
        state = "unknown"
        try:
            outcome = self.backend.repair_connection(expected_backend_epoch=old_backend_epoch)
            if (not isinstance(outcome, dict) or outcome.get("owned_helper_exit_verified") is not True
                    or outcome.get("previous_epoch") != old_backend_epoch
                    or outcome.get("epoch") != str(getattr(self.backend, "epoch", ""))
                    or outcome.get("epoch") == old_backend_epoch
                    or outcome.get("browser_preserved") is not True
                    or outcome.get("browser_close_requested") is not False
                    or outcome.get("input_replayed") is not False):
                raise CoreError("HELPER_RETIREMENT_UNCONFIRMED", "Exact helper exit and replacement evidence was not returned; original action receipts remain unresolved.", ambiguous=True)
            self._sync_epoch(force=True)
            proof = {"owned_helper_exit_verified": True, "previous_backend_epoch": old_backend_epoch,
                     "backend_epoch": self._backend_epoch, "browser_preserved": True,
                     "browser_close_requested": False, "input_replayed": False}
            helper = outcome.get("retired_helper_instance")
            if isinstance(helper, str) and re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", helper):
                proof["retired_helper_instance"] = helper
            historical = outcome.get("historical_unsettled_request_count")
            if type(historical) is int and historical >= 0:
                proof["historical_unsettled_request_count"] = historical
            retired_reads = outcome.get("retired_pending_read_count")
            if type(retired_reads) is int and retired_reads >= 0:
                proof["retired_pending_read_count"] = retired_reads
            proof["historical_actions_settled"] = False
            state = "completed"
            response = {"ok": True, "epoch": self._epoch, "source": "owned_helper_replacement",
                        "repair_ticket": {"request_id": request_id, "state": state}, "proof": proof,
                        "unresolved_actions_preserved": self._db.execute("SELECT COUNT(*) FROM actions WHERE state IN ('prepared','in_flight','unknown') AND reconciliation IS NULL").fetchone()[0],
                        "prior_action_outcome": "not_inferred", "automatic_replay_allowed": False,
                        "browser_consent_may_recur": True, "next_action": "relist_and_rebind_stable_targets"}
        except (BrowserError, CoreError) as exc:
            code = self._backend_code(exc) if isinstance(exc, BrowserError) else exc.code
            response = {**self._error(code, "Connection repair did not complete. Preserve action receipts and inspect current connection status; the repair is not automatically repeated.", ambiguous=True),
                        "repair_ticket": {"request_id": request_id, "state": state},
                        "prior_action_outcome": "not_inferred", "automatic_replay_allowed": False}
            evidence = getattr(exc, "diagnostics", {})
            if isinstance(evidence, dict) and evidence.get("owned_helper_exit_verified") is True and evidence.get("previous_epoch") == old_backend_epoch:
                self._sync_epoch(force=True)
                response["proof"] = {"owned_helper_exit_verified": True, "previous_backend_epoch": old_backend_epoch,
                                     "backend_epoch": self._backend_epoch, "replacement_completed": False}
        except Exception:
            response = {**self._error("REPAIR_OUTCOME_UNKNOWN", "Helper replacement returned no usable terminal result; inspect current connection state without replaying input.", ambiguous=True),
                        "repair_ticket": {"request_id": request_id, "state": state}, "automatic_replay_allowed": False}
        finally:
            self._sync_epoch()
        response["epoch"] = self._epoch
        self._journal_write("UPDATE connection_repairs SET state=?,result_json=?,updated=? WHERE request_id=?",
                            (state, json.dumps(response, separators=(",", ":")), time.time(), request_id))
        return response

    def _active(self):
        if self._journal_fault:
            raise CoreError("JOURNAL_UNAVAILABLE", "Action journaling failed. Restore storage and restart the broker before further mutations.")
        if self._paused:
            raise CoreError("PAUSED", "The controller is paused. Reading remains available.")

    def _check_unresolved(self, page_id, target_id=None):
        if page_id is None:
            row = self._db.execute("SELECT 1 FROM actions WHERE page_id IS NULL AND state IN ('prepared','in_flight','unknown') AND reconciliation IS NULL LIMIT 1").fetchone()
        elif target_id:
            row = self._db.execute("SELECT 1 FROM actions WHERE (target_id=? OR (target_id IS NULL AND page_id=?)) "
                                   "AND state IN ('prepared','in_flight','unknown') AND reconciliation IS NULL LIMIT 1",
                                   (target_id, page_id)).fetchone()
        else:
            row = self._db.execute("SELECT 1 FROM actions WHERE page_id=? AND state IN ('prepared','in_flight','unknown') AND reconciliation IS NULL LIMIT 1", (page_id,)).fetchone()
        if row:
            raise CoreError("UNRESOLVED_ACTION", "An earlier action on this target has an unknown outcome. Observe and reconcile it before a new mutation.", ambiguous=True)

    def _check_epoch(self, p):
        if p.get("expected_epoch") != self._epoch:
            raise CoreError("STALE_EPOCH", "The broker or browser connection changed; refresh state and acquire a new lease.", retryable=True)

    def _check_lease(self, page_id, p, client):
        lease = self._leases.get(page_id)
        if not lease or lease["expires"] <= self._clock() or lease["client"] != client or lease["epoch"] != self._epoch:
            raise CoreError("LEASE_INVALID", "The page lease is absent, expired, or belongs to another client.")
        if not isinstance(p.get("lease_token"), str) or not hmac.compare_digest(p["lease_token"], lease["token"]):
            raise CoreError("LEASE_INVALID", "The page lease fencing token does not match.")

    def _check_observation(self, page_id, p, client):
        token = p.get("observation_token")
        observation = self._observations.get(token) if isinstance(token, str) else None
        if not observation or observation["expires"] <= self._clock() or observation["client"] != client or observation["page_id"] != page_id or observation["epoch"] != self._epoch:
            raise CoreError("STALE_OBSERVATION", "A fresh observation for this client and page is required.", retryable=True)
        return observation

    @staticmethod
    def _target_signature(element):
        return hashlib.sha256(json.dumps([element.get("role"), element.get("name")],
                                         ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()

    @staticmethod
    def _resolve(page, target, observed_targets=None):
        if not isinstance(target, dict) or set(target) - {"role", "name", "exact", "uid"} or not isinstance(target.get("role"), str) or not isinstance(target.get("name"), str) or target.get("exact", True) is not True:
            raise CoreError("INVALID_TARGET", "Target requires an exact role and accessible name, optionally disambiguated by an observed UID.")
        uid = target.get("uid")
        if "uid" in target:
            if not isinstance(uid, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", uid):
                raise CoreError("INVALID_TARGET", "Observed UID must match [A-Za-z0-9_.:-]{1,128}.")
            if observed_targets is None:
                raise CoreError("INVALID_TARGET", "UID targeting requires a bound mutation observation; observation subtrees use exact role and name only.")
            signature = Controller._target_signature(target)
            if observed_targets.get(uid) != signature:
                raise CoreError("TARGET_NOT_OBSERVED", "This UID and exact label were not returned by the supplied observation token.", retryable=True)
            # Pinned TextSnapshot preserves IDs by loaderId + backendNodeId.
            # Replacing/removing a node yields a different ID, even if its label
            # and position match. Never fall back to ordinal or label matching.
            matches = [e for e in page.get("elements", []) if e.get("uid") == uid]
            if len(matches) != 1 or Controller._target_signature(matches[0]) != signature:
                raise CoreError("TARGET_CHANGED", "The observed node disappeared or changed identity/label; observe it again.", retryable=True)
        else:
            matches = [e for e in page.get("elements", []) if e.get("role") == target["role"] and e.get("name") == target["name"]]
        if len(matches) != 1:
            code = "TARGET_NOT_FOUND" if not matches else "AMBIGUOUS_TARGET"
            raise CoreError(code, "The target must match exactly one fresh accessible element.", retryable=not matches)
        if matches[0].get("disabled") or not isinstance(matches[0].get("uid"), str):
            raise CoreError("TARGET_UNAVAILABLE", "The target is disabled or has no current input identifier.")
        return matches[0]["uid"]

    def _fingerprint(self, method, p):
        intent = {k: v for k, v in p.items() if k not in {"request_id", "lease_token", "observation_token", "expected_epoch"}}
        data = json.dumps([method, intent], sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        return hmac.new(self._fingerprint_key, data, hashlib.sha256).digest()

    def _existing(self, method, p, client):
        request_id = self._identifier(p.get("request_id"), "request_id")
        if self._db.execute("SELECT 1 FROM connection_repairs WHERE request_id=?", (request_id,)).fetchone():
            raise CoreError("REQUEST_CONFLICT", "This request ID already identifies a connection repair.")
        row = self._db.execute("SELECT * FROM actions WHERE request_id=?", (request_id,)).fetchone()
        if row is None:
            if not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", request_id):
                raise CoreError("INVALID_ARGUMENT", "New request IDs must match [A-Za-z0-9_.:-]{1,128}.")
            return None
        if row["client_id"] != client:
            raise CoreError("REQUEST_OWNER_MISMATCH", "The request identifier belongs to another client.")
        if row["operation"] != method or row["page_id"] != p.get("page_id"):
            raise CoreError("REQUEST_CONFLICT", "The request identifier was already used for a different action.")
        prior = self._fingerprints.get(request_id)
        if prior is not None and not hmac.compare_digest(prior, self._fingerprint(method, p)):
            raise CoreError("REQUEST_CONFLICT", "The request identifier was already used for different arguments.")
        response = {"ok": row["state"] == "succeeded", "replayed": True, "dispatched": False,
                    "payload_match": "verified_in_memory", "receipt": self._receipt(row)}
        if prior is None:
            response.update(self._error("REQUEST_PAYLOAD_UNVERIFIED",
                "The original receipt is returned without executing anything. Its arguments cannot be matched after a restart or fingerprint-cache eviction; inspect the receipt and destination before deciding on a new request."))
            response["payload_match"] = ("not_available_after_cache_eviction" if row["instance_id"] == self._instance_id
                                         else "not_available_after_restart")
        return response

    @staticmethod
    def _validate_expect(expect):
        if expect is None:
            return
        if not isinstance(expect, dict) or not expect or set(expect) - {"url", "text", "tab_closed"}:
            raise CoreError("INVALID_ARGUMENT", "Postcondition supports url/text or tab_closed:true.")
        if "tab_closed" in expect:
            if expect != {"tab_closed": True} or type(expect["tab_closed"]) is not bool:
                raise CoreError("INVALID_ARGUMENT", "tab_closed:true must be the sole postcondition.")
            return
        if any(not isinstance(v, str) or not v or len(v) > 8192 for v in expect.values()):
            raise CoreError("INVALID_ARGUMENT", "Postcondition values must be nonempty bounded text.")

    def _after_action(self, page_id, target_id, initial_epoch):
        """Retry observations only, never the action or browser connection."""
        for attempt in range(3):
            try:
                page = self.backend.observe(page_id)
                self._sync_epoch()
                if self._epoch != initial_epoch:
                    raise CoreError("STALE_EPOCH", "The transport changed after input. Relist targets; do not repeat input.", ambiguous=True)
                if not target_id or page.get("target_id") != target_id:
                    raise BrowserError("protocol_error", "The action destination identity could not be verified.", ambiguous=True)
                return page
            except BrowserError as error:
                self._sync_epoch()
                if self._epoch != initial_epoch:
                    raise CoreError("STALE_EPOCH", "The transport changed after input. Relist targets; do not repeat input.", ambiguous=True) from None
                code = self._backend_code(error)
                if attempt == 2 or code not in READ_RACES or not self._reserve_read_retry(code):
                    raise
        raise CoreError("POST_ACTION_OBSERVATION_UNAVAILABLE", "A stable destination observation is unavailable.", ambiguous=True)

    def _closed_evidence(self, target_id, initial_epoch):
        if not isinstance(target_id, str) or not re.fullmatch(r"[0-9a-f]{64}", target_id):
            raise CoreError("RECONCILIATION_IDENTITY_UNPROVEN", "The original stable target identity is unavailable.", ambiguous=True)
        if not hasattr(self.backend, "target_status"):
            raise CoreError("UNSUPPORTED", "This backend cannot independently verify a closed target.", ambiguous=True)
        evidence = self.backend.target_status(target_id)
        self._sync_epoch()
        if self._epoch != initial_epoch:
            raise CoreError("STALE_EPOCH", "The connection changed while checking target closure.", ambiguous=True)
        if (not isinstance(evidence, dict) or evidence.get("target_id") != target_id or evidence.get("inventory_complete") is not True
                or type(evidence.get("closed")) is not bool or evidence.get("epoch") != self._backend_epoch):
            raise CoreError("RECONCILIATION_IDENTITY_UNPROVEN", "Authoritative target closure evidence is unavailable.", ambiguous=True)
        if not evidence["closed"]:
            raise CoreError("TARGET_STILL_OPEN", "The original target is still open; closure is not verified.", ambiguous=True)
        return evidence

    @staticmethod
    def _condition_matches(page, expect):
        return ("url" not in expect or page.get("url") == expect["url"]) and \
               ("text" not in expect or expect["text"] in page.get("snapshot", ""))

    def _mutate(self, method, p, client, action, *, target_id=None, before=None):
        request_id = p["request_id"]
        fingerprint = self._fingerprint(method, p)
        now = time.time()
        expected = p.get("expect") or {}
        expected_close = expected.get("tab_closed") is True
        initial_epoch = self._epoch
        self._journal_write("INSERT INTO actions(request_id,client_id,operation,page_id,state,created,updated,target_id,instance_id,expected_close) VALUES(?,?,?,?,?,?,?,?,?,?)",
                            (request_id, client, method, p.get("page_id"), "prepared", now, now, target_id, self._instance_id, int(expected_close)))
        self._fingerprints[request_id] = fingerprint
        while len(self._fingerprints) > self._fingerprint_capacity:
            self._fingerprints.pop(next(iter(self._fingerprints)))
        self._journal_write("UPDATE actions SET state='in_flight', attempts=1, updated=? WHERE request_id=?",
                            (time.time(), request_id))
        result = None
        execution_returned = False
        input_acknowledged = False
        after = None
        def finish_failure(state, code):
            try:
                self._finish(request_id, state, code)
            except CoreError as journal_error:
                # A second error while journaling must not erase the first
                # operation's known execution boundary in dispatch's outer catch.
                journal_error.dispatched = True
                journal_error.input_acknowledged = input_acknowledged
                raise
        try:
            try:
                result = action()
                execution_returned = True
            except BrowserError as error:
                input_acknowledged = bool(getattr(error, "input_acknowledged", False))
                if input_acknowledged:
                    self._journal_write("UPDATE actions SET input_acknowledged=1 WHERE request_id=?", (request_id,), ambiguous=True)
                # A declared closure can be verified even when the last browser
                # response was lost. A denial/transport change is never recast.
                if expected_close and self._backend_code(error) in {"PAGE_MISSING", "TARGET_CLOSED", "STALE_SNAPSHOT"} and (input_acknowledged or error.ambiguous):
                    evidence = self._closed_evidence(target_id, initial_epoch)
                    result = {"ok": True, "tab_closed": True, "target_id": target_id,
                              "input_acknowledged": input_acknowledged, "closure_evidence": evidence}
                    execution_returned = True
                elif input_acknowledged and self._backend_code(error) in {"STALE_SNAPSHOT", "STALE_ELEMENT"}:
                    result = {"ok": True, "input_acknowledged": True}
                    execution_returned = True
                else:
                    raise
            if (not isinstance(result, dict) or ('ok' in result and result['ok'] is not True)
                    or ('completed' in result and result['completed'] is not True)):
                raise BrowserError("protocol_error", "The backend returned an invalid mutation receipt.", ambiguous=True)
            input_acknowledged = result.get("input_acknowledged", True) is True
            self._journal_write("UPDATE actions SET input_acknowledged=? WHERE request_id=?", (int(input_acknowledged), request_id), ambiguous=True)
            self._sync_epoch()
            if self._epoch != initial_epoch:
                raise CoreError("STALE_EPOCH", "The connection changed after input. Relist targets; do not repeat input.", ambiguous=True)
            verified = False
            verification = "tool_returned_only"
            response = {"dispatched": True, "input_acknowledged": input_acknowledged, "automatic_replay_allowed": False}
            if expected_close:
                evidence = self._closed_evidence(target_id, initial_epoch)
                verified = True
                verification = "expected_tab_closed"
                response.update(tab_closed=True, closure_evidence=evidence, business_outcome="not_inferred_from_tab_close")
            elif p.get("page_id") is not None:
                try:
                    after = self._after_action(p["page_id"], target_id, initial_epoch)
                except (BrowserError, CoreError) as observation_error:
                    code = self._backend_code(observation_error) if isinstance(observation_error, BrowserError) else observation_error.code
                    # The original input was acknowledged. A racing snapshot is
                    # not a failed input and never warrants clicking again.
                    if not expected and code in {"STALE_SNAPSHOT", "STALE_ELEMENT", "POST_ACTION_OBSERVATION_UNAVAILABLE"}:
                        response["observation_error"] = {"code": code, "next_action": "observe_only"}
                    else:
                        raise
                if after is not None:
                    response["destination"] = self._bounded_observation(after, {"output": "snapshot", "max_chars": 12000})
                    response["navigation_observed"] = bool(before and (before.get("document_id") != after.get("document_id") or before.get("url") != after.get("url")))
            if expected and not expected_close:
                verified = self._condition_matches(after, expected)
                if not verified:
                    self._finish(request_id, "unknown", "POSTCONDITION_UNCONFIRMED")
                    return {**response, "ok": False, "receipt": self._receipt_by_id(request_id),
                            "error": {"code": "POSTCONDITION_UNCONFIRMED", "message": "The input returned, but its requested effect is unconfirmed. Do not resend it.",
                                      "retryable": False, "ambiguous": True}}
                verification = "postcondition_passed"
            self._finish(request_id, "succeeded", None, verified, verification)
            return {**response, "ok": True, "result": result, "receipt": self._receipt_by_id(request_id), "verification": verification}
        except BrowserError as exc:
            code = self._backend_code(exc)
            ambiguous = bool(getattr(exc, "ambiguous", False)) or execution_returned or input_acknowledged
            state = "unknown" if ambiguous else "failed"
            finish_failure(state, code)
            return {**self._error(code, "The mutation was not automatically retried. Inspect its receipt before deciding what to do next.", False, ambiguous),
                    "receipt": self._receipt_by_id(request_id), "dispatched": True,
                    "input_acknowledged": input_acknowledged, "automatic_replay_allowed": False,
                    "failure_stage": "post_action_observation" if input_acknowledged else "dispatch"}
        except CoreError as exc:
            # The browser may already have acted. A failed durable completion
            # must not be converted into a definite failure or another attempt.
            error = self._error(exc.code, exc.message, False, True)
            error.update(dispatched=True, input_acknowledged=input_acknowledged, automatic_replay_allowed=False,
                         failure_stage="post_action_observation" if input_acknowledged else "dispatch")
            if not self._journal_fault:
                finish_failure("unknown", exc.code)
                error['receipt'] = self._receipt_by_id(request_id)
            return error
        except Exception:
            finish_failure("unknown", "UNKNOWN_EXECUTION_OUTCOME")
            return {**self._error("UNKNOWN_EXECUTION_OUTCOME", "The mutation outcome is uncertain. Do not resend it.", False, True),
                    "receipt": self._receipt_by_id(request_id), "dispatched": True,
                    "input_acknowledged": input_acknowledged, "automatic_replay_allowed": False}
        finally:
            if p.get("page_id") is not None:
                self._invalidate_page(p["page_id"])

    def _invalidate_page(self, page_id):
        self._observations = {k: v for k, v in self._observations.items() if v["page_id"] != page_id}

    def _journal_write(self, statement, parameters=(), *, ambiguous=False):
        try:
            return self._db.execute(statement, parameters)
        except sqlite3.Error:
            self._journal_fault = True
            raise CoreError("JOURNAL_UNAVAILABLE", "Action journaling failed. Restore storage and restart the broker before further mutations.",
                            ambiguous=ambiguous) from None

    def _finish(self, request_id, state, code=None, verified=False, verification_kind=None):
        self._journal_write("UPDATE actions SET state=?,error_code=?,verified=?,verification_kind=?,updated=? WHERE request_id=?",
                            (state, code, int(verified), verification_kind, time.time(), request_id), ambiguous=True)

    def _receipt_by_id(self, request_id):
        return self._receipt(self._db.execute("SELECT * FROM actions WHERE request_id=?", (request_id,)).fetchone())

    @staticmethod
    def _receipt(row):
        return {"request_id": row["request_id"], "operation": row["operation"], "page_id": row["page_id"],
                "target_id": row["target_id"],
                "state": row["state"], "error_code": row["error_code"], "outcome_verified": bool(row["verified"]),
                "input_acknowledged": bool(row["input_acknowledged"]), "expected_tab_close": bool(row["expected_close"]),
                "verification_kind": row["verification_kind"],
                "dispatch_attempts": row["attempts"], "created_at": row["created"], "updated_at": row["updated"],
                "reconciliation": row["reconciliation"]}

    def _owned_receipt(self, request_id, client):
        self._identifier(request_id, "request_id")
        row = self._db.execute("SELECT * FROM actions WHERE request_id=?", (request_id,)).fetchone()
        if row is None:
            raise CoreError("REQUEST_NOT_FOUND", "No receipt exists for this request.")
        if row["client_id"] != client:
            raise CoreError("REQUEST_OWNER_MISMATCH", "The request identifier belongs to another client.")
        return row

    def _reconcile(self, p, client):
        self._schema(p, {"request_id", "observed_outcome", "page_id", "expected_epoch", "observation_token", "expect"},
                     {"request_id", "observed_outcome", "page_id", "expected_epoch", "observation_token"})
        row = self._owned_receipt(p["request_id"], client)
        if row["state"] != "unknown":
            raise CoreError("RECONCILIATION_NOT_NEEDED", "Only unknown outcomes accept a reconciliation record.")
        if p["observed_outcome"] not in {"succeeded", "failed", "not_executed"}:
            raise CoreError("INVALID_ARGUMENT", "Observed outcome must be succeeded, failed, or not_executed.")
        page_id = self._page_id(p["page_id"])
        self._check_epoch(p)
        observation = self._check_observation(page_id, p, client)
        if not row["target_id"] or not observation.get("target_id"):
            raise CoreError("RECONCILIATION_IDENTITY_UNPROVEN", "The original stable target identity is unavailable; unrelated page evidence cannot clear this action's uncertainty.", ambiguous=True)
        if row["target_id"] != observation["target_id"]:
            raise CoreError("RECONCILIATION_TARGET_MISMATCH", "The observation belongs to a different stable browser target, even if its numeric page ID matches.", ambiguous=True)
        self._validate_expect(p.get("expect"))
        if (p.get("expect") or {}).get("tab_closed"):
            raise CoreError("INVALID_ARGUMENT", "Use reconcile_closed for target-closure evidence.")
        if row["reconciliation"] and row["reconciliation"] != p["observed_outcome"]:
            raise CoreError("RECONCILIATION_CONFLICT", "The recorded reconciliation cannot be silently changed.")
        # The numeric handle can be recycled even during an observation's TTL.
        # Refresh identity for client-reported outcomes too, before releasing an
        # unknown-action fence; a cached token is not current target evidence.
        fresh = self._read(lambda: self.backend.observe(page_id), target_bound=True)
        self._check_epoch(p)
        self._check_observation(page_id, p, client)
        if fresh.get("target_id") != row["target_id"]:
            raise CoreError("RECONCILIATION_TARGET_MISMATCH", "The current page no longer matches the original stable target.", ambiguous=True)
        if (fresh.get("url") != observation["url"] or fresh.get("document_id") != observation.get("document_id")
                or fresh.get("target_id") != observation.get("target_id")):
            raise CoreError("PAGE_CHANGED", "The reconciliation page changed; observe it again.", retryable=True)
        verified = False
        if p.get("expect"):
            if p["observed_outcome"] != "succeeded":
                raise CoreError("INVALID_ARGUMENT", "Automatic postcondition verification supports only a reported success.")
            expected = p["expect"]
            verified = ("url" not in expected or fresh.get("url") == expected["url"])
            verified = verified and ("text" not in expected or expected["text"] in fresh.get("snapshot", ""))
            if not verified:
                raise CoreError("POSTCONDITION_UNCONFIRMED", "The reconciliation postcondition is not present.", ambiguous=True)
        # Without a supported postcondition this remains explicitly a client's
        # report, not independent proof. The original request is never replayed.
        self._journal_write("UPDATE actions SET reconciliation=?,state=?,error_code=?,verified=?,verification_kind=?,updated=? WHERE request_id=?",
                            (p["observed_outcome"], "succeeded" if verified else row["state"],
                             None if verified else row["error_code"], int(verified),
                             "postcondition_passed" if verified else "client_reported_with_fresh_observation", time.time(), p["request_id"]))
        return {"ok": True, "receipt": self._receipt_by_id(p["request_id"]),
                "verification": "postcondition_passed" if verified else "client_reported_with_fresh_observation", "automatic_replay_allowed": False}

    def _reconcile_closed(self, p, client):
        self._schema(p, {"request_id", "expected_epoch", "target_id", "destination_page_id",
                         "destination_observation_token", "expect"}, {"request_id", "expected_epoch", "target_id"})
        row = self._owned_receipt(p["request_id"], client)
        if row["state"] != "unknown":
            raise CoreError("RECONCILIATION_NOT_NEEDED", "Only unknown outcomes accept a closure reconciliation.")
        if row["reconciliation"] and row["reconciliation"] != "closed_target_observed":
            raise CoreError("RECONCILIATION_CONFLICT", "The recorded reconciliation cannot be silently changed.")
        if not row["target_id"] or row["target_id"] != p["target_id"]:
            raise CoreError("RECONCILIATION_TARGET_MISMATCH", "The supplied stable target does not match the original action.")
        self._check_epoch(p)
        initial_epoch = self._epoch
        destination_fields = {"destination_page_id", "destination_observation_token", "expect"}
        present = destination_fields & set(p)
        if present and present != destination_fields:
            raise CoreError("INVALID_ARGUMENT", "Destination evidence requires page, observation token, and url/text postcondition together.")
        destination = None
        if present:
            self._validate_expect(p["expect"])
            if not p["expect"] or p["expect"].get("tab_closed"):
                raise CoreError("INVALID_ARGUMENT", "Destination evidence requires a url/text postcondition.")
            page_id = self._page_id(p["destination_page_id"])
            observation = self._check_observation(page_id, {"observation_token": p["destination_observation_token"]}, client)
            fresh = self._after_action(page_id, observation.get("target_id"), initial_epoch)
            self._check_observation(page_id, {"observation_token": p["destination_observation_token"]}, client)
            if fresh.get("document_id") != observation.get("document_id") or fresh.get("url") != observation.get("url"):
                raise CoreError("PAGE_CHANGED", "The destination changed after observation; observe it again.", retryable=True)
            if fresh.get("target_id") == row["target_id"]:
                raise CoreError("TARGET_STILL_OPEN", "The original target is still open.", ambiguous=True)
            if not self._condition_matches(fresh, p["expect"]):
                raise CoreError("POSTCONDITION_UNCONFIRMED", "The destination postcondition is not present.", ambiguous=True)
            destination = {"target_id": fresh.get("target_id"), "postcondition_verified": True,
                           "causality_verified": False, "page": self._bounded_observation(fresh, {"output": "snapshot", "max_chars": 12000})}
        evidence = self._closed_evidence(row["target_id"], initial_epoch)
        verified = bool(row["expected_close"])
        verification = "expected_tab_closed" if verified else "closed_target_observed_business_outcome_unknown"
        self._journal_write("UPDATE actions SET reconciliation=?,state=?,error_code=?,verified=?,verification_kind=?,updated=? WHERE request_id=?",
                            ("closed_target_observed", "succeeded" if verified else "unknown",
                             None if verified else row["error_code"], int(verified), verification, time.time(), p["request_id"]))
        return {"ok": True, "receipt": self._receipt_by_id(p["request_id"]), "verification": verification,
                "closure_evidence": evidence, "destination_evidence": destination,
                "business_outcome": "not_inferred_from_tab_close", "automatic_replay_allowed": False,
                "dispatched": False}

    def close(self):
        with self._lock:
            if self._closed:
                return
            self._closed = True
            try:
                self.backend.close()
            finally:
                self._db.close()
                self._release_state_directory()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()
