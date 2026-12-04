"""Local nonsecret failure/idea ledger. Never dispatches browser or desktop input."""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import threading
import time
import uuid
from pathlib import Path

from . import __version__
from .recovery import RECOVERY_CODES, safe_failure_diagnostics

KINDS = ("failure", "limitation", "recovery", "idea")
COMPONENTS = ("browser", "desktop", "connector", "workflow")
EVIDENCE = ("observed", "hypothesis", "suggestion")
STATES = ("open", "acknowledged", "in_progress", "resolved", "deferred")
IDENTIFIER = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
_PRIVATE = (
    (re.compile(r"(?i)\b(?:https?|file|ws|wss)://[^\s<>]+"), "[URL REDACTED]"),
    (re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"), "[EMAIL REDACTED]"),
    (re.compile(r"(?i)\b(?:password|passwd|token|cookie|secret|authorization|api[_ -]?key)\s*[:=]\s*[^\r\n;,]+"), "[SECRET FIELD REDACTED]"),
    (re.compile(r"(?i)\bBearer\s+[A-Za-z0-9_.~+/-]+=*"), "[TOKEN REDACTED]"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]+\b"), "[TOKEN REDACTED]"),
    (re.compile(r"(?i)\b[A-Z]:\\[^\r\n;,]+"), "[LOCAL PATH REDACTED]"),
)


class FeedbackError(ValueError):
    pass


def _identifier(value, field, optional=False):
    if optional and value is None:
        return None
    if not isinstance(value, str) or not IDENTIFIER.fullmatch(value):
        raise FeedbackError("Invalid " + field + "; use 1-128 letters, numbers, underscore, dot, colon or hyphen.")
    return value


def _text(value, field, maximum, optional=False):
    if optional and value is None:
        return None
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= maximum:
        raise FeedbackError("Invalid " + field + " length.")
    if any(ord(c) < 32 and c not in "\n\t" for c in value):
        raise FeedbackError("Control characters are not accepted.")
    for pattern, replacement in _PRIVATE:
        value = pattern.sub(replacement, value)
    return value.strip()


def _enum(value, choices, field):
    if value not in choices:
        raise FeedbackError("Invalid " + field + ".")
    return value


def _opaque(actor):
    return hashlib.sha256(str(actor).encode()).hexdigest()[:24]


class FeedbackService:
    """Independent connection/lock: reporting cannot modify the action journal."""

    def __init__(self, state_dir, *, desktop_incidents=None, source_sha256=None, clock=time.time):
        self.state_dir = Path(state_dir)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.desktop_incidents = Path(desktop_incidents) if desktop_incidents else None
        self.clock = clock
        self.source_sha256 = source_sha256
        self._lock = threading.RLock()
        self.db = sqlite3.connect(self.state_dir / "feedback.sqlite", timeout=.2, isolation_level=None, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.execute("PRAGMA busy_timeout=200")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS reports (
              sequence INTEGER PRIMARY KEY AUTOINCREMENT, event_id TEXT UNIQUE NOT NULL,
              actor TEXT NOT NULL, report_id TEXT NOT NULL, payload_hash TEXT NOT NULL,
              payload TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'open',
              created REAL NOT NULL, updated REAL NOT NULL, occurrences INTEGER NOT NULL DEFAULT 1,
              UNIQUE(actor,report_id)
            );
            CREATE TABLE IF NOT EXISTS updates (
              sequence INTEGER PRIMARY KEY AUTOINCREMENT, event_id TEXT NOT NULL,
              actor TEXT NOT NULL, update_id TEXT NOT NULL, payload_hash TEXT NOT NULL,
              state TEXT NOT NULL, note TEXT NOT NULL, created REAL NOT NULL,
              UNIQUE(actor,update_id)
            );
        """)
        self.logging_failures = 0

    def close(self):
        with self._lock:
            self.db.close()

    def report(self, params, actor):
        fields = {"report_id", "kind", "component", "evidence", "code", "operation",
                  "summary", "suggestion", "task_ref", "related_id"}
        if not isinstance(params, dict) or set(params) - fields:
            raise FeedbackError("Unknown report fields; do not attach raw tool results or page content.")
        report_id = _identifier(params.get("report_id"), "report_id")
        payload = {
            "kind": _enum(params.get("kind"), KINDS, "kind"),
            "component": _enum(params.get("component"), COMPONENTS, "component"),
            "evidence": _enum(params.get("evidence"), EVIDENCE, "evidence"),
            "code": _identifier(params.get("code"), "code"),
            "operation": _identifier(params.get("operation"), "operation", True),
            "summary": _text(params.get("summary"), "summary", 1000),
            "suggestion": _text(params.get("suggestion"), "suggestion", 2000, True),
            "task_ref": _identifier(params.get("task_ref"), "task_ref", True),
            "related_id": _identifier(params.get("related_id"), "related_id", True),
        }
        # Version/build are trusted writer metadata, never caller claims.
        encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        digest = hashlib.sha256(encoded.encode()).hexdigest()
        actor = _opaque(actor)
        with self._lock:
            existing = self.db.execute("SELECT event_id,payload_hash FROM reports WHERE actor=? AND report_id=?", (actor, report_id)).fetchone()
            if existing:
                if existing["payload_hash"] != digest:
                    raise FeedbackError("REPORT_CONFLICT: preserve the original report ID; submit a separate update.")
                return {"ok": True, "event_id": existing["event_id"], "duplicate": True}
            event_id = uuid.uuid4().hex
            payload.update(version=__version__, source_sha256=self.source_sha256)
            now = self.clock()
            try:
                self.db.execute("INSERT INTO reports(event_id,actor,report_id,payload_hash,payload,created,updated) VALUES(?,?,?,?,?,?,?)",
                                (event_id, actor, report_id, digest, json.dumps(payload, sort_keys=True), now, now))
            except sqlite3.IntegrityError:
                # Another connection may have committed the same delivery after
                # our read. Re-read its durable receipt; never invent an outage.
                raced = self.db.execute("SELECT payload_hash,event_id FROM reports WHERE actor=? AND report_id=?", (actor, report_id)).fetchone()
                if raced is None:
                    raise
                if raced["payload_hash"] != digest:
                    raise FeedbackError("REPORT_CONFLICT") from None
                return {"ok": True, "event_id": raced["event_id"], "duplicate": True}
        return {"ok": True, "event_id": event_id, "duplicate": False,
                "privacy": "No page content or credentials permitted; pattern redaction is only a secondary defense."}

    def record_result(self, method, result, actor):
        """Best-effort automatic failure logging; never copies input/results."""
        if not isinstance(result, dict) or method.startswith("feedback_"):
            return
        if result.get("replayed") is True:
            return  # Existing action receipt, not a new failed dispatch.
        recovery = result.get("recovery", {})
        recovered = (result.get("ok") is True and isinstance(recovery, dict) and
                     recovery.get("state") == "fresh_read_succeeded")
        warning = result.get("observation_warning") or result.get("observation_error")
        warning = warning if isinstance(warning, dict) else {}
        if result.get("ok") is not False and not recovered and not warning:
            return
        error = result.get("error")
        error = error if isinstance(error, dict) else {}
        code = warning.get("code") or error.get("code", "UNCLASSIFIED_FAILURE")
        if recovered:
            code = "FRESH_READ_RECOVERED"
        if not isinstance(code, str) or code not in RECOVERY_CODES | {"FRESH_READ_RECOVERED"}:
            code = "UNCLASSIFIED_FAILURE"
        operation = method if isinstance(method, str) and IDENTIFIER.fullmatch(method) else "unknown_operation"
        incident = recovery.get("incident", {}) if isinstance(recovery, dict) else {}
        related = incident.get("incident_id") if isinstance(incident, dict) else None
        related = related if isinstance(related, str) and IDENTIFIER.fullmatch(related) else None
        diagnostics = safe_failure_diagnostics(warning.get("diagnostics") or error.get("diagnostics"))
        provenance = "".join(f" {key}={diagnostics[key]}." for key in ("phase", "reason") if key in diagnostics)
        try:
            # Each failed attempt gets a durable event. Recovery incidence tracks
            # the related series/budget separately, without a second allowance.
            self.report({"report_id": uuid.uuid4().hex,
                         "kind": "recovery" if recovered else "limitation" if warning else "failure", "component": "browser",
                         "evidence": "observed", "code": code, "operation": operation,
                         "related_id": related,
                         "summary": ("Fresh read recovered; prior input outcome was not inferred." if recovered else
                             "Usable result or accepted input had an observation limitation; task outcome still needs verification." if warning else
                             "Browser operation returned a classified failure; consult its actor-owned recovery incident and receipt.") + provenance}, actor)
        except (sqlite3.Error, OSError, FeedbackError):
            self.logging_failures += 1

    def update(self, params, actor):
        if not isinstance(params, dict) or set(params) != {"event_id", "update_id", "state", "note"}:
            raise FeedbackError("Expected event_id, update_id, state and note.")
        event_id = _identifier(params["event_id"], "event_id")
        update_id = _identifier(params["update_id"], "update_id")
        state = _enum(params["state"], STATES, "state")
        note = _text(params["note"], "note", 1000)
        actor = _opaque(actor)
        digest = hashlib.sha256(json.dumps([event_id, state, note]).encode()).hexdigest()
        with self._lock:
            old = self.db.execute("SELECT event_id,payload_hash FROM updates WHERE actor=? AND update_id=?", (actor, update_id)).fetchone()
            if old:
                if old["payload_hash"] != digest:
                    raise FeedbackError("UPDATE_CONFLICT")
                return {"ok": True, "event_id": event_id, "duplicate": True}
            if not self.db.execute("SELECT 1 FROM reports WHERE event_id=?", (event_id,)).fetchone():
                raise FeedbackError("REPORT_NOT_FOUND")
            self.db.execute("BEGIN IMMEDIATE")
            try:
                now = self.clock()
                self.db.execute("INSERT INTO updates(event_id,actor,update_id,payload_hash,state,note,created) VALUES(?,?,?,?,?,?,?)",
                                (event_id, actor, update_id, digest, state, note, now))
                self.db.execute("UPDATE reports SET state=?,updated=? WHERE event_id=?", (state, now, event_id))
                self.db.execute("COMMIT")
            except sqlite3.IntegrityError:
                self.db.execute("ROLLBACK")
                raced = self.db.execute("SELECT payload_hash,event_id FROM updates WHERE actor=? AND update_id=?", (actor, update_id)).fetchone()
                if raced is None:
                    raise
                if raced["payload_hash"] != digest:
                    raise FeedbackError("UPDATE_CONFLICT") from None
                return {"ok": True, "event_id": raced["event_id"], "duplicate": True}
            except BaseException:
                self.db.execute("ROLLBACK")
                raise
        return {"ok": True, "event_id": event_id, "state": state, "duplicate": False}

    def _desktop_tail(self, limit):
        if not self.desktop_incidents:
            return {"state": "not_configured", "events": []}
        allowed = {"schema", "component", "version", "at", "stage", "code", "evidence_kind",
                   "request_id", "action", "recovery", "suggestion_code", "event_id"}
        try:
            with self.desktop_incidents.open("rb") as stream:
                stream.seek(0, 2)
                size = stream.tell()
                stream.seek(max(0, size - 131072))
                raw = stream.read(131072)
            lines = raw.splitlines()
            if size > len(raw) and lines:
                lines = lines[1:]  # Drop a possibly partial first line.
            events = []
            for line in reversed(lines):
                if len(line) > 4096:
                    continue
                try:
                    value = json.loads(line)
                except (ValueError, UnicodeError):
                    continue
                if not isinstance(value, dict):
                    continue
                # Only normalized tokens/numbers cross the component boundary.
                clean = {k: v for k, v in value.items() if k in allowed and
                         (isinstance(v, (int, float)) and not isinstance(v, bool) or
                          isinstance(v, str) and len(v) <= 128 and re.fullmatch(r"[A-Za-z0-9_.:+-]+", v))}
                if clean.get("component") == "desktop" and clean.get("code"):
                    events.append(clean)
                if len(events) >= limit:
                    break
            return {"state": "available", "events": events, "bounded_tail": True,
                    "tail_bytes": min(size, 131072), "not_full_history": size > 131072}
        except FileNotFoundError:
            return {"state": "not_yet_recorded", "events": []}
        except OSError:
            return {"state": "unreadable", "events": []}

    def list(self, params):
        if not isinstance(params, dict) or set(params) - {"after", "limit", "kind", "state"}:
            raise FeedbackError("Unknown listing fields.")
        after, limit = params.get("after", 0), params.get("limit", 20)
        if type(after) is not int or after < 0 or type(limit) is not int or not 1 <= limit <= 100:
            raise FeedbackError("after must be nonnegative; limit must be 1-100.")
        where, args = ["sequence>?"], [after]
        for name, choices in (("kind", KINDS), ("state", STATES)):
            if params.get(name) is not None:
                value = _enum(params[name], choices, name)
                where.append(("json_extract(payload,'$.kind')" if name == "kind" else "state") + "=?")
                args.append(value)
        with self._lock:
            rows = self.db.execute("SELECT * FROM reports WHERE " + " AND ".join(where) +
                                   " ORDER BY sequence LIMIT ?", (*args, limit + 1)).fetchall()
            events = []
            for row in rows[:limit]:
                event = {k: row[k] for k in ("sequence", "event_id", "actor", "state", "created", "updated")}
                event.update(json.loads(row["payload"]))
                event["updates"] = [dict(r) for r in self.db.execute(
                    "SELECT state,note,created FROM updates WHERE event_id=? ORDER BY sequence DESC LIMIT 5", (row["event_id"],))]
                events.append(event)
        return {"ok": True, "reports": events, "next_after": events[-1]["sequence"] if events else after,
                "has_more": len(rows) > limit, "desktop": self._desktop_tail(limit),
                "logging_failures": self.logging_failures, "model_calls": 0,
                "scope": "Shared sanitized reports. Action receipts and recovery plans remain actor-owned.",
                "automatic_fixes": False}

    def dispatch(self, method, params, actor):
        try:
            if method == "feedback_report":
                return self.report(params, actor)
            if method == "feedback_update":
                return self.update(params, actor)
            if method == "feedback_list":
                return self.list(params)
            raise FeedbackError("Unknown feedback method.")
        except FeedbackError as exc:
            return {"ok": False, "error": {"code": "INVALID_FEEDBACK", "message": str(exc)}}
        except (sqlite3.Error, OSError):
            self.logging_failures += 1
            return {"ok": False, "error": {"code": "FEEDBACK_UNAVAILABLE", "message": "Local feedback storage is unavailable; continue independent authorized work."}}


def configured_state_dir(root):
    """Resolve one installed log; never silently create a competing fallback."""
    root = Path(root)
    config_path = root / "state" / "enrollment" / "broker.json"
    with config_path.open(encoding="utf-8-sig") as stream:
        raw = stream.read(16385)
    if len(raw) > 16384:
        raise ValueError("Oversized installed configuration")
    config = json.loads(raw)
    value = config.get("state_dir") if isinstance(config, dict) else None
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Missing installed state directory")
    state_dir = Path(value)
    return state_dir if state_dir.is_absolute() else root / state_dir


def main():
    """Local fallback when a chat's old MCP catalog lacks reporting tools."""
    import argparse
    import sys
    parser = argparse.ArgumentParser(description="XyFlow sanitized local improvement log; no browser control.")
    parser.add_argument("operation", choices=("report", "list", "update"))
    parser.add_argument("--actor", required=True, help="Opaque nonsecret workflow identifier; retain it for idempotent retries.")
    parser.add_argument("--state-dir", type=Path)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    state_dir = args.state_dir
    service = None
    try:
        _identifier(args.actor, "actor")
        if state_dir is None:
            try:
                state_dir = configured_state_dir(root)
            except (OSError, ValueError, TypeError):
                print(json.dumps({"ok": False, "error": {"code": "FEEDBACK_CONFIG_UNAVAILABLE",
                    "message": "Installed log configuration unavailable; no alternate log was created."}}))
                return 1
        raw = sys.stdin.buffer.read(16385)
        if len(raw) > 16384:
            raise FeedbackError("JSON input exceeds 16 KiB.")
        params = json.loads(raw or b"{}")
        service = FeedbackService(state_dir, desktop_incidents=root / "state" / "desktop-recovery" / "incidents.jsonl")
        result = service.dispatch("feedback_" + args.operation, params, args.actor)
    except (FeedbackError, ValueError, UnicodeError):
        result = {"ok": False, "error": {"code": "INVALID_FEEDBACK", "message": "Invalid sanitized feedback input."}}
    except (OSError, sqlite3.Error):
        result = {"ok": False, "error": {"code": "FEEDBACK_UNAVAILABLE", "message": "Local feedback storage unavailable."}}
    finally:
        if service is not None:
            service.close()
    print(json.dumps(result))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
