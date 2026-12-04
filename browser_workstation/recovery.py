"""Deterministic, privacy-bounded recovery evidence; never a browser actuator.

Plans consume typed failures and current coordination fences. They are advice,
not permission to replay input, approve consent, or replace a connection.
"""
from __future__ import annotations

import hashlib
import json
import re
import secrets
import time
from dataclasses import dataclass


DENIALS = frozenset({"ACCESS_DENIED", "POLICY_DENIED", "DENIED", "PERMISSION_DENIED", "SECURITY_STOP"})
READ_RACES = frozenset({"STALE_ELEMENT", "STALE_SNAPSHOT", "SESSION_CHANGED"})
PENDING_READ = frozenset({"READ_TIMEOUT", "READ_PENDING", "READ_STALLED"})
CONNECTION_ERRORS = frozenset({"DISCONNECTED", "CONNECTION_CLOSED", "CONNECTION_LOST", "BACKEND_UNAVAILABLE",
    "TRANSPORT_ERROR", "TRANSPORT_TIMEOUT", "TRANSPORT_WRITE_FAILED", "TIMEOUT", "NOT_CONNECTED", "PROTOCOL_ERROR"})
RECOVERY_CODES = DENIALS | READ_RACES | PENDING_READ | CONNECTION_ERRORS | frozenset({
    "CONSENT_REQUIRED", "DIALOG_OPEN", "AUTH_REQUIRED", "AUTHENTICATION_REQUIRED", "NOT_ENROLLED",
    "UNSUPPORTED_SCHEME", "PAGE_MISSING", "PAGE_NOT_FOUND", "TARGET_CLOSED", "STALE_EPOCH", "PAGE_CHANGED",
    "LEASE_TARGET_CHANGED", "LEASE_BUSY", "LEASE_INVALID", "STALE_OBSERVATION", "PAUSED", "JOURNAL_UNAVAILABLE",
    "UNRESOLVED_ACTION", "POSTCONDITION_UNCONFIRMED", "UNKNOWN_EXECUTION_OUTCOME", "BROKER_RESTART",
    "POST_ACTION_OBSERVATION_UNAVAILABLE", "INVALID_ARGUMENT", "INVALID_URL", "UNKNOWN_METHOD", "UNSUPPORTED",
    "AMBIGUOUS_TARGET", "NOT_FOUND", "BACKEND_ERROR", "INTERNAL_ERROR", "INTERACTION_TIMEOUT", "OPERATION_TIMEOUT", "PARTIAL_OBSERVATION",
    "REQUEST_NOT_FOUND", "REQUEST_OWNER_MISMATCH", "REQUEST_CONFLICT", "REPLAY_NOT_ALLOWED", "RECOVERY_RETRY_EXHAUSTED",
    "READ_RETIREMENT_NOT_PERMITTED", "READ_RETIREMENT_CHANGED", "HELPER_RETIREMENT_UNCONFIRMED",
    "CONNECTION_REPAIR_NOT_NEEDED", "CONNECTION_REPAIR_CHANGED", "REPAIR_OUTCOME_UNKNOWN",
    "HELPER_IDENTITY_CHANGED", "HELPER_RETIREMENT_CHANGED", "HELPER_DRAIN_UNCONFIRMED", "FRAME_IDENTITY_UNVERIFIED"})
OPERATIONS = frozenset({"status", "list_pages", "observe", "screenshot", "acquire", "renew", "release", "open_page",
    "navigate", "click", "fill", "upload", "press_key", "drag", "receipt", "reconcile", "reconcile_closed",
    "pause", "resume", "reconnect", "repair_connection", "recovery_status", "recovery_plan"})

# Fixed vocabulary, not a character-pattern permission to persist arbitrary text.
# Shared by the backend, initial error response, durable incident and feedback.
FAILURE_PHASES = frozenset({"document_identity", "frame_identity", "observe", "upstream_error",
    "enrollment_scope", "transport", "connection_repair", "helper_final_drain", "read_retirement",
    "late_read_result", "read_drain", "write", "read_wait", "response_wait", "read", "helper_replacement"})
FAILURE_REASONS = frozenset(code.lower() for code in RECOVERY_CODES) | frozenset({
    "frame_origin_unverified", "frame_origin_outside_scope", "destination_origin_outside_scope",
    "helper_identity_access_denied", "upstream_permission_denied", "upstream_authentication_required",
    "upstream_consent_required", "upstream_dialog_open", "document_changed_during_snapshot",
    "conflicting_frame_records", "conflicting_execution_contexts", "frame_execution_context_missing",
    "frame_coverage_changed", "authoritative_frame_identity_changed", "identity_unavailable",
    "invalid_frame_identity_metadata", "frame_url_mismatch", "response_deadline"})


def safe_failure_diagnostics(value):
    """Small typed evidence only; URLs, messages and arbitrary tokens never pass."""
    if not isinstance(value, dict):
        return {}
    result = {}
    for key, vocabulary in (("phase", FAILURE_PHASES), ("reason", FAILURE_REASONS)):
        item = value.get(key)
        if isinstance(item, str) and item in vocabulary:
            result[key] = item
    for key in ("frame_count", "before_frame_count", "after_frame_count", "missing_context_count",
                "url_mismatch_count", "frame_coverage_count", "retry_after_ms", "pending_read_count",
                "oldest_pending_ms", "late_responses_drained"):
        item = value.get(key)
        maximum = 3600000 if key in {"retry_after_ms", "oldest_pending_ms"} else 10000
        if type(item) is int and 0 <= item <= maximum:
            result[key] = item
    for key in ("transport_preserved", "pending_read", "retry_safe", "owned_helper_exit_verified"):
        if type(value.get(key)) is bool:
            result[key] = value[key]
    for key in ("target_id", "document_id", "read_token"):
        item = value.get(key)
        if isinstance(item, str) and re.fullmatch(r"[a-f0-9]{64}", item):
            result[key] = item
    return result


@dataclass(frozen=True)
class FailureClass:
    category: str
    terminal: bool = False
    safe_read_retry: bool = False


def classify(code: str) -> FailureClass:
    if code in DENIALS:
        return FailureClass("enforced_denial", terminal=True)
    if code in {"AUTH_REQUIRED", "AUTHENTICATION_REQUIRED", "NOT_ENROLLED"}:
        return FailureClass("authentication_or_enrollment", terminal=True)
    if code == "CONSENT_REQUIRED":
        return FailureClass("connection_consent")
    if code == "DIALOG_OPEN":
        return FailureClass("page_dialog")
    if code in PENDING_READ:
        return FailureClass("read_pending")
    if code in {"READ_RETIREMENT_NOT_PERMITTED", "READ_RETIREMENT_CHANGED", "HELPER_RETIREMENT_UNCONFIRMED",
                "HELPER_IDENTITY_CHANGED", "HELPER_RETIREMENT_CHANGED", "HELPER_DRAIN_UNCONFIRMED", "REPAIR_OUTCOME_UNKNOWN"}:
        return FailureClass("read_retirement_unproven")
    if code in CONNECTION_ERRORS:
        return FailureClass("connection_failure")
    if code in READ_RACES:
        return FailureClass("observation_race", safe_read_retry=True)
    if code in {"OPERATION_TIMEOUT", "INTERACTION_TIMEOUT"}:
        return FailureClass("operation_deadline")
    if code == "PARTIAL_OBSERVATION":
        return FailureClass("observation_coverage")
    if code == "FRAME_IDENTITY_UNVERIFIED":
        return FailureClass("frame_identity_validation")
    if code in {"PAGE_MISSING", "PAGE_NOT_FOUND", "TARGET_CLOSED"}:
        return FailureClass("target_closed_or_missing")
    if code in {"STALE_EPOCH", "PAGE_CHANGED", "LEASE_TARGET_CHANGED", "STALE_OBSERVATION", "LEASE_INVALID"}:
        return FailureClass("stale_binding")
    if code == "LEASE_BUSY":
        return FailureClass("shared_lease")
    if code in {"UNRESOLVED_ACTION", "POSTCONDITION_UNCONFIRMED", "UNKNOWN_EXECUTION_OUTCOME", "BROKER_RESTART"}:
        return FailureClass("uncertain_action")
    if code == "JOURNAL_UNAVAILABLE":
        return FailureClass("durability_failure", terminal=True)
    if code == "PAUSED":
        return FailureClass("operator_pause", terminal=True)
    if code in {"INVALID_ARGUMENT", "INVALID_URL", "UNKNOWN_METHOD", "REQUEST_CONFLICT"}:
        return FailureClass("invalid_request", terminal=True)
    if code in {"UNSUPPORTED", "UNSUPPORTED_SCHEME"}:
        return FailureClass("unsupported_capability", terminal=True)
    if code == "RECOVERY_RETRY_EXHAUSTED":
        return FailureClass("retry_exhausted")
    return FailureClass("unclassified")


def digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


class RecoveryJournal:
    """Uses the controller's serialized SQLite connection and atomic budgets.

    Reads never update counters. Only an actual automatic retry consumes budget.
    Budget rows survive process restart; a clock reversal does not reset them.
    """
    MAX_INCIDENTS = 512
    MAX_PER_ACTOR = 32
    MAX_EVENTS_PER_INCIDENT = 24
    MAX_BUDGET_ROWS = 2048
    WINDOW_SECONDS = 300
    ACTOR_RETRIES = 4
    RESOURCE_RETRIES = 8
    ACTOR_TOTAL_RETRIES = 8
    BROKER_TOTAL_RETRIES = 32

    def __init__(self, db, *, clock=None, release="unknown"):
        self.db, self.clock = db, clock or time.time
        self.release = release if re.fullmatch(r"[A-Za-z0-9_.+-]{1,64}", release) else "unknown"
        db.executescript("""
          CREATE TABLE IF NOT EXISTS recovery_incidents (
            incident_id TEXT PRIMARY KEY, client_id TEXT NOT NULL, scope_digest TEXT NOT NULL,
            page_id INTEGER, target_id TEXT, epoch_digest TEXT NOT NULL, operation TEXT NOT NULL,
            category TEXT NOT NULL, error_code TEXT NOT NULL, state TEXT NOT NULL,
            created REAL NOT NULL, updated REAL NOT NULL, failures INTEGER NOT NULL DEFAULT 1,
            automatic_retries INTEGER NOT NULL DEFAULT 0, resolution TEXT, release TEXT NOT NULL,
            request_digest TEXT, read_token TEXT);
          CREATE INDEX IF NOT EXISTS recovery_actor_recent ON recovery_incidents(client_id,updated);
          CREATE TABLE IF NOT EXISTS recovery_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT, incident_id TEXT NOT NULL, kind TEXT NOT NULL,
            code TEXT NOT NULL, at REAL NOT NULL);
          CREATE INDEX IF NOT EXISTS recovery_event_incident ON recovery_events(incident_id,id);
          CREATE TABLE IF NOT EXISTS recovery_budgets (
            budget_key TEXT PRIMARY KEY, window_start REAL NOT NULL, count INTEGER NOT NULL);
        """)
        columns = {row[1] for row in db.execute("PRAGMA table_info(recovery_incidents)")}
        for column in ("request_digest", "read_token", "diagnostics_json"):
            if column not in columns:
                db.execute(f"ALTER TABLE recovery_incidents ADD COLUMN {column} TEXT")

    @staticmethod
    def scope(epoch, page_id, target_id=None):
        # Numeric IDs are never treated as stable identity across epochs.
        return digest("target:" + target_id if isinstance(target_id, str) and re.fullmatch(r"[a-f0-9]{64}", target_id)
                      else f"epoch:{digest(str(epoch))}:page:{page_id}")

    def _event(self, incident, kind, code):
        self.db.execute("INSERT INTO recovery_events(incident_id,kind,code,at) VALUES(?,?,?,?)",
                        (incident, kind, code, self.clock()))
        self.db.execute("DELETE FROM recovery_events WHERE incident_id=? AND id NOT IN "
                        "(SELECT id FROM recovery_events WHERE incident_id=? ORDER BY id DESC LIMIT ?)",
                        (incident, incident, self.MAX_EVENTS_PER_INCIDENT))

    def _prune(self, client):
        self.db.execute("DELETE FROM recovery_incidents WHERE client_id=? AND incident_id NOT IN "
                        "(SELECT incident_id FROM recovery_incidents WHERE client_id=? ORDER BY updated DESC, rowid DESC LIMIT ?)",
                        (client, client, self.MAX_PER_ACTOR))
        self.db.execute("DELETE FROM recovery_incidents WHERE incident_id NOT IN "
                        "(SELECT incident_id FROM recovery_incidents ORDER BY updated DESC,rowid DESC LIMIT ?)", (self.MAX_INCIDENTS,))
        self.db.execute("DELETE FROM recovery_events WHERE incident_id NOT IN (SELECT incident_id FROM recovery_incidents)")

    def failure(self, client, operation, code, epoch, page_id=None, target_id=None, request_id=None, read_token=None, diagnostics=None):
        code = code if code in RECOVERY_CODES else "BACKEND_ERROR"
        operation = operation if operation in OPERATIONS else "unknown"
        diagnostics = safe_failure_diagnostics(diagnostics)
        # A failure may establish identity before an observation enters cache.
        target_id = diagnostics.get("target_id", target_id)
        target_id = target_id if isinstance(target_id, str) and re.fullmatch(r"[a-f0-9]{64}", target_id) else None
        encoded = json.dumps(diagnostics, sort_keys=True, separators=(",", ":")) if diagnostics else None
        scope = self.scope(epoch, page_id, target_id)
        now = self.clock()
        category = classify(code).category
        request_digest = digest(request_id) if isinstance(request_id, str) and len(request_id) <= 128 else None
        read_token = read_token if isinstance(read_token, str) and re.fullmatch(r"[a-f0-9]{64}", read_token) else None
        self.db.execute("BEGIN IMMEDIATE")
        try:
            row = self.db.execute("SELECT * FROM recovery_incidents WHERE client_id=? AND scope_digest=? "
                                  "AND operation=? AND category=? AND error_code=? AND diagnostics_json IS ? AND request_digest IS ? AND read_token IS ? AND state IN ('open','exhausted') AND updated>=? "
                                  "ORDER BY updated DESC,rowid DESC LIMIT 1",
                                  (client, scope, operation, category, code, encoded, request_digest, read_token, now - self.WINDOW_SECONDS)).fetchone()
            incident = row["incident_id"] if row else secrets.token_hex(12)
            if row:
                self.db.execute("UPDATE recovery_incidents SET error_code=?,updated=?,failures=failures+1 WHERE incident_id=?",
                                (code, now, incident))
            else:
                self.db.execute("INSERT INTO recovery_incidents(incident_id,client_id,scope_digest,page_id,target_id,epoch_digest,"
                                "operation,category,error_code,state,created,updated,release,request_digest,read_token,diagnostics_json) VALUES(?,?,?,?,?,?,?,?,?,'open',?,?,?,?,?,?)",
                                (incident, client, scope, page_id, target_id, digest(str(epoch)), operation, category, code, now, now, self.release, request_digest, read_token, encoded))
            self._event(incident, "failure", code)
            self._prune(client)
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        return self.get(client, incident)

    def _budget(self, key, maximum):
        row = self.db.execute("SELECT * FROM recovery_budgets WHERE budget_key=?", (key,)).fetchone()
        now = self.clock()
        if not row or now >= row["window_start"] + self.WINDOW_SECONDS:
            return {"used": 0, "remaining": maximum, "retry_after_seconds": 0}
        return {"used": row["count"], "remaining": max(0, maximum - row["count"]),
                "retry_after_seconds": max(0, row["window_start"] + self.WINDOW_SECONDS - now)}

    def budget(self, client, scope):
        own = self._budget(digest(client + ":" + scope), self.ACTOR_RETRIES)
        shared = self._budget("shared:" + scope, self.RESOURCE_RETRIES)
        actor_total = self._budget("actor:" + digest(client), self.ACTOR_TOTAL_RETRIES)
        broker_total = self._budget("broker", self.BROKER_TOTAL_RETRIES)
        return {"actor": own, "resource": shared, "actor_all_targets": actor_total, "broker_all_targets": broker_total,
                "automatic_retries_remaining": min(item["remaining"] for item in (own, shared, actor_total, broker_total)),
                "window_seconds": self.WINDOW_SECONDS}

    def reserve_retry(self, client, incident):
        row = self.get(client, incident)
        if row is None:
            return False
        now = self.clock()
        self.db.execute("BEGIN IMMEDIATE")
        try:
            self.db.execute("DELETE FROM recovery_budgets WHERE window_start+?<=?", (self.WINDOW_SECONDS, now))
            scope = row["scope_digest"]
            keys = ((digest(client + ":" + scope), self.ACTOR_RETRIES), ("shared:" + scope, self.RESOURCE_RETRIES),
                    ("actor:" + digest(client), self.ACTOR_TOTAL_RETRIES), ("broker", self.BROKER_TOTAL_RETRIES))
            if any(self._budget(key, maximum)["remaining"] == 0 for key, maximum in keys):
                self.db.execute("UPDATE recovery_incidents SET state='exhausted',resolution='retry_budget_exhausted' WHERE incident_id=?", (incident,))
                self._event(incident, "budget_exhausted", row["error_code"])
                self.db.execute("COMMIT")
                return False
            existing = self.db.execute("SELECT COUNT(*) FROM recovery_budgets").fetchone()[0]
            new_keys = sum(self.db.execute("SELECT 1 FROM recovery_budgets WHERE budget_key=?", (key,)).fetchone() is None for key, _ in keys)
            if existing + new_keys > self.MAX_BUDGET_ROWS:
                self.db.execute("UPDATE recovery_incidents SET state='exhausted',resolution='retry_budget_storage_full' WHERE incident_id=?", (incident,))
                self._event(incident, "budget_exhausted", row["error_code"])
                self.db.execute("COMMIT")
                return False  # bounded storage never grants a new independent allowance
            for key, _ in keys:
                self.db.execute("INSERT INTO recovery_budgets(budget_key,window_start,count) VALUES(?,?,1) "
                                "ON CONFLICT(budget_key) DO UPDATE SET count=count+1", (key, now))
            self.db.execute("UPDATE recovery_incidents SET automatic_retries=automatic_retries+1,updated=?,state='open',resolution=NULL WHERE incident_id=?", (now, incident))
            self._event(incident, "automatic_read_retry", row["error_code"])
            self.db.execute("COMMIT")
            return True
        except BaseException:
            self.db.execute("ROLLBACK")
            raise

    def resolve_reads(self, client, operation, epoch, page_id=None, target_id=None):
        scope = self.scope(epoch, page_id, target_id)
        rows = self.db.execute("SELECT incident_id FROM recovery_incidents WHERE client_id=? AND scope_digest=? AND operation=? "
                               "AND category IN ('observation_race','connection_failure','read_pending','frame_identity_validation') AND state IN ('open','exhausted')",
                               (client, scope, operation)).fetchall()
        for row in rows:
            self.db.execute("UPDATE recovery_incidents SET state='resolved',resolution='fresh_read_succeeded',updated=? WHERE incident_id=?",
                            (self.clock(), row["incident_id"]))
            self._event(row["incident_id"], "resolved", "FRESH_READ_SUCCEEDED")
        return len(rows)

    def get(self, client, incident):
        row = self.db.execute("SELECT * FROM recovery_incidents WHERE incident_id=? AND client_id=?", (incident, client)).fetchone()
        return dict(row) if row else None

    def resolve_action(self, client, request_id, *, verified=False):
        rows = self.db.execute("SELECT incident_id FROM recovery_incidents WHERE client_id=? AND request_digest=? "
                               "AND state IN ('open','exhausted')", (client, digest(request_id))).fetchall()
        resolution = "action_outcome_verified" if verified else "client_reported_reconciliation"
        for row in rows:
            self.db.execute("UPDATE recovery_incidents SET state='reconciled',resolution=?,updated=? WHERE incident_id=?",
                            (resolution, self.clock(), row["incident_id"]))
            self._event(row["incident_id"], "reconciled", "VERIFIED_OUTCOME" if verified else "CLIENT_REPORTED_OUTCOME")
        return len(rows)

    def resolve_coverage(self, client, epoch, page_id, target_id):
        # A new target reusing a page number is never evidence about the old
        # target. Complete document-root representation is not full-text proof.
        if not isinstance(target_id, str) or not re.fullmatch(r"[a-f0-9]{64}", target_id):
            return 0
        rows = self.db.execute("SELECT incident_id FROM recovery_incidents WHERE client_id=? AND scope_digest=? "
                               "AND category='observation_coverage' AND state IN ('open','exhausted')",
                               (client, self.scope(epoch, page_id, target_id))).fetchall()
        for row in rows:
            self.db.execute("UPDATE recovery_incidents SET state='resolved',resolution='frame_document_coverage_complete',updated=? WHERE incident_id=?",
                            (self.clock(), row["incident_id"]))
            self._event(row["incident_id"], "resolved", "FRAME_DOCUMENT_COVERAGE_COMPLETE")
        return len(rows)

    def resolve_retired_read(self, client, incident_id):
        row = self.get(client, incident_id)
        if row is None or row["category"] != "read_pending":
            return False
        self.db.execute("UPDATE recovery_incidents SET state='resolved',resolution='owned_read_helper_exit_verified',updated=? WHERE incident_id=?",
                        (self.clock(), incident_id))
        self._event(incident_id, "resolved", "OWNED_HELPER_EXIT_VERIFIED")
        return True

    def recent(self, client, page_id=None, limit=10):
        query = "SELECT * FROM recovery_incidents WHERE client_id=?"
        args = [client]
        if page_id is not None:
            query += " AND page_id=?"
            args.append(page_id)
        query += " ORDER BY updated DESC,rowid DESC LIMIT ?"
        return [dict(row) for row in self.db.execute(query, (*args, limit))]

    def public(self, row):
        result = {key: row[key] for key in ("incident_id", "page_id", "target_id", "operation", "category", "error_code",
                                         "state", "created", "updated", "failures", "automatic_retries", "resolution", "release", "read_token")}
        # Old databases have no provenance; do not infer or relabel historical failures.
        raw = row.get("diagnostics_json")
        try:
            diagnostics = safe_failure_diagnostics(json.loads(raw)) if isinstance(raw, str) and len(raw) <= 4096 else {}
        except (ValueError, TypeError):
            diagnostics = {}
        result["diagnostics"] = diagnostics
        return result


def plan(incident, *, epoch, fences, budget, connection=None):
    """Pure planner. Only server-observed incident and coordination state count."""
    code = incident["error_code"] if incident else None
    failure = classify(code)
    result = {"state": "ready", "automatic_replay_allowed": False, "automatic_reconnect_allowed": False,
              "automatic_restart_allowed": False, "model_calls": 0, "fences": fences, "budget": budget,
              "requires_user_action": False}
    def action(name, tool=None, params=None, reason=None):
        return {"action": name, "tool": tool, "params": params or {}, "automatic": False, "reason": reason or name}
    page_id = incident.get("page_id") if incident else None
    params = {"page_id": page_id} if page_id is not None else {}
    observe = action("fresh_observation", "browser_observe" if params else "browser_list_pages", params)
    # Transport repair is a separate availability operation, never action
    # reconciliation. A dead connection cannot supply the evidence that the
    # retained action fences need, so restore observation first when eligible.
    connection = connection if isinstance(connection, dict) else None
    health = connection.get("read_recovery", {}) if connection else {}
    gate = connection.get("connection_gate", {}) if connection else {}
    subtype = gate.get("failure", {}).get("subtype")
    connection_state = connection.get("browser_connection") if connection else None
    unavailable = connection_state == "reconnect_required" or health.get("state") == "fatal"
    dead_reads = health.get("state") == "fatal" and health.get("dead_helper_read_retirement_eligible") is True
    late_stop = health.get("last_late_code") if health.get("late_terminal_notice_pending") else None
    repair_plan = None
    if connection:
        result["connection"] = connection
        result["reads_available"] = connection_state in {"connected", "owned_test"} and not health.get("pending_read_count") and not health.get("late_terminal_notice_pending")
        if fences.get("paused"):
            repair_plan = ("operator_paused", action("preserve_operator_pause"))
        elif not fences.get("journal_available", True):
            repair_plan = ("durability_blocked", action("inspect_local_storage"))
        elif connection_state == "access_denied" or gate.get("state") == "denied" or late_stop in DENIALS or subtype == "explicit_denial":
            repair_plan = ("stopped_for_operation", action("respect_enforced_denial"))
        elif late_stop in {"AUTH_REQUIRED", "AUTHENTICATION_REQUIRED", "NOT_ENROLLED"} or subtype == "authentication_required":
            repair_plan = ("needs_user_action", action("resolve_authentication_or_enrollment"))
        elif connection_state == "awaiting_authorization" or gate.get("state") == "pending" or late_stop == "CONSENT_REQUIRED" or subtype == "consent_required":
            repair_plan = ("consent_pending", action("inspect_connection_status", "browser_status"))
        elif late_stop == "DIALOG_OPEN" or subtype == "dialog_open":
            repair_plan = ("dialog_needs_observation", action("inspect_visible_dialog"))
        elif (health.get("pending_read_count") or health.get("outstanding_request_count") or health.get("state") in {"draining", "stalled"}) and not dead_reads:
            repair_plan = ("wait_for_read_drain", action("inspect_connection_status", "browser_status"))
        elif unavailable:
            if fences.get("active_leases"):
                repair_plan = ("awaiting_lease_owner", action("wait_for_lease_release", "browser_status"))
            elif (health.get("pending_read_count") or health.get("outstanding_request_count") or health.get("state") in {"draining", "stalled"}) and not dead_reads:
                repair_plan = ("wait_for_read_drain", action("inspect_connection_status", "browser_status"))
            elif (type(health.get("pending_read_count")) is int and type(health.get("outstanding_request_count")) is int
                    and health.get("state") in {"ready", "fatal"} and (not health.get("late_terminal_notice_pending") or late_stop == "CONNECTION_LOST")):
                repair_plan = ("connection_repair_available", action("restore_observation_connection", "browser_repair_connection", {"expected_epoch": epoch},
                    "Supply a new repair request_id. Retire only the exact owned failed helper with verified exit; keep every uncertain action receipt and do not replay input."))
            else:
                repair_plan = ("connection_review", action("inspect_connection_status", "browser_status"))
    if failure.category == "enforced_denial":
        result.update(state="stopped_for_operation", next_action=action("respect_enforced_denial", reason="Do not retry this denied operation through another control path."))
    elif failure.category == "authentication_or_enrollment":
        result.update(state="needs_user_action", requires_user_action=True, next_action=action("resolve_authentication_or_enrollment", reason="A sign-in or enrollment requirement is distinct from a transport failure. Honor current authorization, but use only observed supported sign-in controls; this plan neither operates browser-owned password menus nor clears an authentication stop."))
    elif code == "JOURNAL_UNAVAILABLE":
        result.update(state="durability_blocked", next_action=action("inspect_local_storage", reason="Restore durable journaling before any browser mutation."))
    elif repair_plan:
        result.update(state=repair_plan[0], next_action=repair_plan[1], requires_user_action=repair_plan[0] == "needs_user_action",
                      follow_up="After a successful repair, relist and rebind stable targets. Unknown actions remain fenced until their owners reconcile fresh evidence; unrelated healthy targets remain usable.")
    elif fences.get("own_unresolved"):
        receipt = fences["own_unresolved"][0]
        result.update(state="reconciliation_required", next_action=action("inspect_owned_receipt", "browser_receipt", {"request_id": receipt["request_id"]}),
                      follow_up="Relist and bind stable target after an epoch change. Use reconcile_closed for authoritative closed-target evidence; never repeat the original input.")
    elif fences.get("other_unresolved_count", 0):
        reason = ("Another actor has an uncertain action on this target; reads remain available."
                  if connection is None or result.get("reads_available") else
                  "Another actor has an uncertain action on this target. Inspect current connection status before attempting fresh evidence.")
        result.update(state="awaiting_action_owner", next_action=action("await_owner_reconciliation", reason=reason))
    elif fences.get("paused") or code == "PAUSED":
        result.update(state="operator_paused", next_action=action("preserve_operator_pause"))
    elif incident and incident["state"] in {"resolved", "reconciled"}:
        result.update(next_action=action("continue_from_fresh_evidence", reason="Read recovery or reconciliation is recorded; do not replay the original action request."))
    elif failure.category == "connection_consent":
        result.update(state="consent_pending", next_action=action("inspect_connection_status", "browser_status"),
                      follow_up="Keep the existing attempt pending. A supported desktop tool may observe the exact Allow dialog; use only authorized normal consent, never blind clicks or bypass an enforced stop.")
    elif failure.category == "page_dialog":
        result.update(state="dialog_needs_observation", next_action=action("inspect_visible_dialog", reason="Observe the dialog through a supported control path before choosing its authorized response."))
    elif failure.category == "read_pending":
        result.update(state="wait_for_read_drain", next_action=action("inspect_connection_status", "browser_status"),
                      follow_up="Wait for natural read settlement. If status later proves this exact read is stalled and retirement_eligible, an explicit browser_reconnect with retire_stalled_read=true, the current expected_epoch and this actor-owned incident_id can retire only the owned read helper. It rechecks pending identities, forbids uncertain input/foreign leases/late denials and verifies helper exit; Chrome is preserved but consent can recur. Never retry the original input.",
                      explicit_stalled_read_retirement="requires_current_backend_proof_and_opt_in")
    elif failure.category == "read_retirement_unproven":
        result.update(state="read_retirement_unproven", next_action=action("inspect_connection_status", "browser_status"),
                      follow_up="Do not assume the helper exited or repeat a replacement. Preserve receipts and inspect current pending-read identity and exit evidence.")
    elif failure.category == "connection_failure":
        result.update(state="connection_review", next_action=action("inspect_connection_status", "browser_status"),
                      follow_up="Only after the pending-handler state and all shared leases/receipts are resolved may an explicit reconnect be considered. Relist targets and acquire fresh handles afterward.")
    elif incident and incident["epoch_digest"] != digest(str(epoch)):
        result.update(state="identity_rebind", next_action=action("relist_and_rebind_stable_target", "browser_list_pages"),
                      follow_up="Discard old numeric page IDs, observations and leases; match the intended stable target.")
    elif failure.category == "target_closed_or_missing":
        result.update(state="target_inventory_required", next_action=action("inspect_target_inventory", "browser_list_pages"),
                      follow_up="Do not reopen a closed target or repeat an earlier click. Reconcile an uncertain close using its original receipt.")
    elif failure.category == "observation_coverage":
        result.update(state="partial_observation", next_action=action("inspect_missing_frame_with_supported_view", reason="Usable evidence is present but one or more document roots are missing. Inspect bounded coverage and use a supported screenshot or desktop view; do not blindly reload, relaunch or submit."),
                      follow_up="Frame-root coverage does not prove visibility or complete textbook/editor content. Preserve the user's current page and input.")
    elif failure.category == "frame_identity_validation":
        result.update(state="frame_identity_unverified", next_action=action("inspect_frame_identity_evidence", "browser_recovery_status", params,
                      "Local frame identity validation did not establish an allowed origin. No page read or input is permitted until a fresh complete identity check succeeds; do not skip the failing frame."),
                      follow_up="This is not an upstream access denial. Keep the current target and connection; inspect the recorded phase and reason. A newly verified observation may resolve this incident without erasing its evidence.")
    elif failure.category == "shared_lease" or fences.get("other_lease"):
        result.update(state="awaiting_lease_owner", next_action=action("wait_for_lease_release", "browser_status"),
                      follow_up="Do not steal the lease, reconnect, or replace the controller. Independent reads are permitted.")
    elif failure.category == "operation_deadline":
        result.update(state="operation_needs_observation", next_action=observe,
                      follow_up="The upstream operation returned a deadline error; this does not mean the transport failed. Inspect fresh page evidence before considering a separately reasoned action.")
    elif code in {"STALE_EPOCH", "LEASE_TARGET_CHANGED"}:
        result.update(state="identity_rebind", next_action=action("relist_and_rebind_stable_target", "browser_list_pages"))
    elif failure.category in {"invalid_request", "unsupported_capability"}:
        result.update(state="request_revision", next_action=action("consult_tool_catalog", reason="Correct the request or select a supported capability without replaying any dispatched input."))
    elif incident and (incident["state"] == "exhausted" or budget.get("automatic_retries_remaining", 1) == 0):
        result.update(state="retry_budget_exhausted", next_action=action("inspect_failure_evidence", "browser_recovery_status", params),
                      follow_up="Identical automatic read retries are exhausted; diagnose coverage, dialog or transport state and use a materially different supported read path.")
    else:
        result.update(state="fresh_evidence_needed" if incident else "ready", next_action=observe)
    result["unresolved_pending_read_evidence"] = bool(incident and code in PENDING_READ and incident["state"] in {"open", "exhausted"})
    result["shared_connection_change_blocked"] = bool(fences.get("active_leases") or fences.get("global_unresolved_count") or result["unresolved_pending_read_evidence"])
    result["explicit_observation_repair_available"] = result["state"] == "connection_repair_available"
    return result
