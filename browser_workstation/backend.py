"""Pinned Google DevTools backend, with a private owned-browser test mode.

Only stdout JSON-RPC protocol is read. No backend/page text is written to logs.
The test browser is a new headless Chrome process with a unique profile. Existing
Chrome processes and profiles are never selected, closed, or modified.
"""
from __future__ import annotations

import ipaddress
import hashlib
import json
import os
from pathlib import Path
import queue
import re
import shutil
import subprocess
import threading
import time
import unicodedata
from urllib.parse import urlsplit, urlunsplit
import uuid

from .errors import BrowserError
from .upload_access import UploadPolicyError, policy_path, read_policy, validate_selected_file


MAX_FRAME = 24 * 1024 * 1024
MAX_SNAPSHOT_NODES = 10000
_EOF = object()
_TRANSPORT_CODES = {"ECONNRESET", "ECONNREFUSED", "ECONNABORTED", "EPIPE", "ETIMEDOUT", "ENOTFOUND",
                    "EHOSTUNREACH", "ENETUNREACH", "ENOENT", "ERR_SOCKET_CLOSED", "ERR_STREAM_DESTROYED", "CDP_CONNECTION_CLOSED"}
_GATE_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def _identity_diagnostics(raw):
    """Accept only bounded codes/counts; never forward frame URLs or raw errors."""
    if not isinstance(raw, dict):
        return {}
    result = {}
    for key in ("phase", "reason"):
        value = raw.get(key)
        if isinstance(value, str) and re.fullmatch(r"[a-z0-9_:-]{1,80}", value):
            result[key] = value
    for key in ("frame_count", "before_frame_count", "after_frame_count", "frame_coverage_count",
                "missing_context_count", "url_mismatch_count"):
        value = raw.get(key)
        if type(value) is int and 0 <= value <= MAX_SNAPSHOT_NODES:
            result[key] = value
    return result


def _provenance_error(code, message, *, phase, reason, ambiguous=False):
    """Attach fixed diagnostic tokens without exposing an upstream message or URL."""
    error = BrowserError(code, message, ambiguous=ambiguous)
    error.diagnostics = {"phase": phase, "reason": reason}
    return error


# Page input only. Text belongs in fill(); browser chrome, OS shortcuts, held
# keys and clipboard/password-manager interaction are not exposed here.
_WEB_KEYS = ("Space", "Enter", "Escape", "Tab", "ArrowUp", "ArrowDown", "ArrowLeft",
             "ArrowRight", "Home", "End", "PageUp", "PageDown", "Backspace", "Delete")
_CONTROL_NAV_KEYS = ("ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight", "Home", "End")
SUPPORTED_KEYS = tuple(sorted(set(_WEB_KEYS) | {"Shift+" + key for key in _WEB_KEYS} |
                              {"Control+A"} | {"Control+" + key for key in _CONTROL_NAV_KEYS} |
                              {"Control+Shift+" + key for key in _CONTROL_NAV_KEYS}))


def validate_key(key):
    """Validate the documented, bounded page-key/chord vocabulary."""
    if not isinstance(key, str) or key not in SUPPORTED_KEYS:
        raise BrowserError("invalid_request", "Use a supported page navigation/edit key or chord; browser and OS shortcuts are unavailable.")
    return key


def safe_url(url: str) -> str:
    """Remove credentials/query/fragment from diagnostic URL representations."""
    try:
        p = urlsplit(url)
        host = p.hostname or ""
        if ":" in host:
            host = f"[{host}]"
        if p.port:
            host += f":{p.port}"
        return urlunsplit((p.scheme, host, p.path, "", ""))
    except (ValueError, TypeError):
        return "[invalid URL]"


def origin(url: str) -> str:
    try:
        if not isinstance(url, str) or any(ord(c) <= 32 or ord(c) == 127 for c in url) or "\\" in url:
            raise ValueError()
        p = urlsplit(url)
        if p.scheme not in ("http", "https") or not p.hostname or p.username is not None or p.password is not None:
            raise ValueError()
        host = unicodedata.normalize("NFC", p.hostname.lower())
        if any(c in host for c in "*?[]{}()%\\/"):
            raise ValueError()
        if ":" in host:
            host = f"[{ipaddress.IPv6Address(host).compressed}]"
        else:
            ascii_host = host.encode("idna").decode("ascii")
            # The built-in IDNA2003 codec folds characters such as sharp-s;
            # reject lossy mappings instead of conflating distinct modern
            # browser origins. Ordinary international labels normalize safely.
            if any(ord(c) > 127 for c in host) and ascii_host.encode("ascii").decode("idna") != host:
                raise ValueError()
            if not re.fullmatch(r"[a-z0-9_-]+(?:\.[a-z0-9_-]+)*\.?", ascii_host) or len(ascii_host) > 253:
                raise ValueError()
            if any(len(label) > 63 for label in ascii_host.rstrip(".").split(".")):
                raise ValueError()
            host = ascii_host
        port = p.port if p.port is not None else (443 if p.scheme == "https" else 80)
        if not 1 <= port <= 65535:
            raise ValueError()
        return f"{p.scheme}://{host}:{port}"
    except (ValueError, TypeError, UnicodeError):
        raise BrowserError("invalid_request", "An HTTP(S) URL without embedded credentials is required.") from None


def _loopback_origin(url: str) -> str:
    p = urlsplit(url)
    host = p.hostname or ""
    try:
        local = host == "localhost" or ipaddress.ip_address(host).is_loopback
    except ValueError:
        local = False
    if not local:
        raise BrowserError("access_denied", "Test mode permits only explicitly configured loopback origins.")
    return origin(url)


def classify_failure(text: str, mutation: bool) -> BrowserError:
    """Classify without returning raw backend text (which may contain secrets)."""
    t = text.lower()
    if any(x in t for x in ("open dialog", "dialog is open", "dialog blocked")):
        return _provenance_error("dialog_open", "A page dialog is open; inspect it through an authorized dialog capability. The connection is retained.",
                                 phase="upstream_error", reason="upstream_dialog_open", ambiguous=mutation)
    if "consent required" in t:
        return _provenance_error("consent_required", "The existing Chrome connection approval is still pending; no additional attempt was started.",
                                 phase="upstream_error", reason="upstream_consent_required", ambiguous=mutation)
    if "authentication required" in t:
        return _provenance_error("authentication_required", "The requested operation requires authentication; the controller will not dismiss or bypass it.",
                                 phase="upstream_error", reason="upstream_authentication_required", ambiguous=mutation)
    if any(x in t for x in ("could not find option with text", 'require "true" or "false"')):
        return BrowserError("invalid_control_value", "The control does not accept this value; inspect its current choices and state.", ambiguous=mutation)
    if any(x in t for x in ("not allowed", "access denied", "cannot be scripted", "permission denied", "user rejected", "consent denied", "consent declined", "policy denied", "policy violation", "blocked by policy", "blocked by security", "blocked by blocklist", "denied by policy")):
        return _provenance_error("access_denied", "The browser denied this operation; no fallback or automatic retry is allowed.",
                                 phase="upstream_error", reason="upstream_permission_denied", ambiguous=mutation)
    if "drag endpoints cannot both be fully visible" in t:
        return BrowserError("drag_not_visible", "Both drag endpoints must fit visibly before drag input; observe again and use keyboard reordering when available.", ambiguous=mutation)
    if "could not connect to chrome" in t:
        return BrowserError("connection_unavailable", "Chrome is unavailable or its explicit connection permission has not been enabled; this controller will not change that setting.", ambiguous=mutation)
    if "no snapshot found" in t:
        return BrowserError("stale_snapshot", "The browser snapshot is unavailable; obtain a new observation.", ambiguous=mutation)
    if "failed to interact with the element" in t and any(x in t for x in ("timeout", "timed out", "did not become interactive")):
        return BrowserError("interaction_timeout", "The element did not become interactive before the deadline; the existing browser connection is retained.", ambiguous=mutation)
    if any(x in t for x in ("element not found", "no node with", "stale", "element is not attached", "was detached", "no longer exists")) or \
            re.search(r'element (?:with )?uid\b.*\bnot found\b', t):
        return BrowserError("stale_element", "The observed element is no longer available; obtain a new observation.", ambiguous=mutation)
    if any(x in t for x in ("no page", "page not found", "page with id", "invalid page")):
        return BrowserError("page_missing", "The selected page no longer exists; re-list pages.", ambiguous=mutation)
    if any(x in t for x in ("timeout", "timed out")):
        return BrowserError("timeout", "The browser operation timed out; inspect the destination before repeating an action.", ambiguous=mutation)
    if "target closed" in t and not any(x in t for x in ("connection closed", "disconnected", "socket")):
        return BrowserError("target_closed", "The action target closed; inspect target identity and receipt before any further action.", ambiguous=mutation)
    if any(x in t for x in ("connection closed", "connection lost", "session closed", "disconnected", "socket")):
        return BrowserError("connection_lost", "The browser connection was lost; reconcile any in-flight action before reconnecting.", ambiguous=mutation)
    return BrowserError("backend_error", "The browser backend rejected or failed this operation; inspect current state.", ambiguous=mutation)


class StdioRPC:
    """Single-flight stateful JSON-RPC with bounded, ID-bound late-read drain.

    A response deadline is not cancellation. Only fixed browser-read methods
    retain their pending entry after a deadline; all subsequent state-sensitive
    work is fenced until the original handler settles. A non-starting gate read
    may run concurrently, with its own single pending slot. No input is replayed.
    Writes, malformed protocol, EOF and ambiguous mutation deadlines are fatal.
    """
    def __init__(self, command, *, env=None, cwd=None, timeout=30, process_factory=subprocess.Popen,
                 read_grace=120):
        self.timeout = timeout
        self._lock = threading.RLock()
        self._write_lock = threading.Lock()
        self._pending = {}
        # Timed-out non-read callers no longer own a waiter, but their helper
        # handlers can still be running. Keep bounded dispatch evidence until
        # an ID-bound reply or exact owned-helper exit; zero pending != settled.
        self._unsettled = {}
        self._active_callers = 0
        self._serial = 0
        self._helper_instance = uuid.uuid4().hex
        self._retiring = False
        self.read_grace = max(.01, min(float(read_grace), 600))
        self._late_responses_drained = 0
        self._last_late_code = None
        self._late_terminal_notice = None
        self._failure_code = None
        self.tainted = False
        self.closed = False
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        self.process = process_factory(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                       stderr=subprocess.DEVNULL, env=env, cwd=cwd, creationflags=flags)
        self._owned_process = self.process
        self._owned_pid = self.process.pid
        self._reader = threading.Thread(target=self._read, daemon=True, name="browser-mcp-reader")
        self._reader.start()

    @staticmethod
    def _read_kind(method, params, mutation):
        if mutation:
            return None
        if method == "workstation/connection_status" and params == {"start": False}:
            return "status"
        if method == "workstation/document_identity" and isinstance(params, dict) and set(params) == {"pageId"}:
            return "read"
        if method == "workstation/target_status" and isinstance(params, dict) and set(params) == {"targetId"}:
            return "read"
        if method == "tools/call" and isinstance(params, dict) and set(params) == {"name", "arguments"} and \
                params.get("name") in {"list_pages", "take_snapshot", "take_screenshot"} and isinstance(params.get("arguments"), dict):
            return "read"
        return None

    def _error(self, code, message, *, ambiguous=False, phase="transport", pending=False):
        error = BrowserError(code, message, ambiguous=ambiguous)
        error.diagnostics = {"phase": phase, "reason": code,
                             "transport_preserved": not (self.tainted or self.closed),
                             "pending_read": pending, "retry_safe": False,
                             "retry_after_ms": 250 if pending else 0}
        if pending:
            with self._lock:
                token = self._read_token_locked()
                if token:
                    error.diagnostics["read_token"] = token
        return error

    def _token_locked(self, entries):
        if not entries:
            return None
        # No method arguments, target names, URLs or browser contents enter a
        # correlation token. The process object's random lifetime binds it.
        parts = [[number, pending["kind"]] for number, pending in entries]
        return hashlib.sha256(json.dumps([self._helper_instance, parts], separators=(",", ":")).encode()).hexdigest()

    def _read_token_locked(self):
        entries = sorted((number, p) for number, p in self._pending.items() if p["kind"] == "read")
        if not entries:
            entries = sorted((number, p) for number, p in self._pending.items() if p["kind"] == "status")
        return self._token_locked(entries)

    def _retirement_locked(self, now):
        entries = sorted(self._pending.items())
        reason = None
        if self.closed or self.tainted or self._retiring or self.process.poll() is not None:
            reason = "transport_not_live"
        elif self._late_terminal_notice is not None:
            reason = "late_notice_pending"
        elif not entries:
            reason = "no_pending_read"
        elif any(p["kind"] not in {"read", "status"} for _, p in entries):
            reason = "non_read_pending"
        elif any(not p["timed_out"] or p["delivered"] for _, p in entries):
            reason = "caller_or_reply_pending"
        elif any(now - p["started"] < self.read_grace for _, p in entries):
            reason = "drain_grace_not_elapsed"
        return {"retirement_eligible": reason is None,
                "retirement_token": self._token_locked(entries) if reason is None else None,
                "retirement_block_reason": reason,
                "retirement_min_age_ms": round(self.read_grace * 1000)}

    def _fatal(self, code):
        with self._lock:
            self.tainted = True
            if self._failure_code is None:
                self._failure_code = code

    def _dead_read_retirement_eligible_locked(self):
        return bool(self._pending) and (self.process is self._owned_process and
            self.process.pid == self._owned_pid and self.process.poll() is not None and
            not self._retiring and self._active_callers == 0 and
            self._late_terminal_notice in {None, "connection_lost"} and
            all(p["kind"] in {"read", "status"} and p["timed_out"] and not p["delivered"]
                for p in self._pending.values()) and
            not any(p.get("approval_possible") for p in [*self._pending.values(), *self._unsettled.values()]))

    def health(self):
        """Pure local state; never writes, starts a helper, or initiates consent."""
        with self._lock:
            now = time.monotonic()
            reads = [p for p in self._pending.values() if p["kind"] and p["timed_out"]]
            oldest = max((now - p["started"] for p in reads), default=0)
            fatal = self.closed or self.tainted or self.process.poll() is not None
            return {"state": "fatal" if fatal else ("stalled" if oldest >= self.read_grace else "draining") if reads else "ready",
                    "pending_read_count": len(reads), "outstanding_request_count": len(self._pending),
                    "active_caller_count": self._active_callers,
                    "unsettled_dispatch_count": len(self._unsettled),
                    "owned_helper_exit_observed": self.process is self._owned_process and self.process.pid == self._owned_pid and self.process.poll() is not None,
                    "dead_helper_read_retirement_eligible": self._dead_read_retirement_eligible_locked(),
                    "pending_approval_possible": any(p.get("approval_possible") for p in [*self._pending.values(), *self._unsettled.values()]),
                    "oldest_pending_ms": round(oldest * 1000), "late_responses_drained": self._late_responses_drained,
                    "failure_code": self._failure_code,
                    "last_late_code": self._last_late_code,
                    "late_terminal_notice_pending": self._late_terminal_notice is not None,
                    "read_token": self._read_token_locked(),
                    "automatic_reconnect_allowed": False,
                    **self._retirement_locked(now)}

    def retire_failed_connection(self):
        """Retire an exact helper, never Chrome, preserving historical unknowns.

        This does not cancel a web effect or settle a caller's receipt. The
        exit proof only establishes that the old helper cannot dispatch more
        input; the replacement is for fresh observation and reconciliation.
        The backend separately proves a current failed gate/transport.
        """
        with self._lock:
            if self.process is not self._owned_process or self.process.pid != self._owned_pid:
                raise self._error("helper_identity_changed", "Owned helper identity changed; no process was stopped.", phase="connection_repair")
            if self._retiring:
                raise self._error("helper_retirement_changed", "This helper already entered retirement; its proof cannot be reused.", phase="connection_repair")
            if self._late_terminal_notice not in {None, "connection_lost"}:
                raise self._error(self._late_terminal_notice, "A late authentication, consent, dialog or access stop prohibits replacement.", phase="connection_repair")
            entries = [*self._pending.values(), *self._unsettled.values()]
            if self._active_callers or any(not p["timed_out"] for p in self._pending.values()):
                raise self._error("read_pending", "An active caller still owns the helper; no replacement occurred.", phase="connection_repair")
            if any(p.get("approval_possible") for p in entries):
                raise self._error("consent_required", "An unsettled connection approval may still be pending; no replacement occurred.", phase="connection_repair")
            if self._pending and not self._dead_read_retirement_eligible_locked():
                raise self._error("read_pending", "Pending reads require the separate proven stalled-read retirement path.", phase="connection_repair")
            historical = len(self._unsettled)
            retired_reads = sum(p["kind"] in {"read", "status"} for p in self._pending.values())
            self._retiring = True
            self.closed = True
            try:
                if self.process.poll() is None:
                    self.process.terminate()
                    try:
                        self.process.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        self.process.kill()
                        self.process.wait(timeout=3)
                exit_code = self.process.poll()
            except (OSError, subprocess.TimeoutExpired):
                exit_code = self.process.poll()
            if exit_code is None:
                self._failure_code = "helper_retirement_unconfirmed"
                self.tainted = True
                error = self._error(self._failure_code, "Exact owned helper exit was not verified; no replacement may start.", phase="connection_repair")
                error.diagnostics["owned_helper_exit_verified"] = False
                raise error
            self._failure_code = "retired_failed_connection"
        proof = {"owned_helper_exit_verified": True, "retired_helper_instance": self._helper_instance,
                "helper_exit_code": exit_code, "historical_unsettled_request_count": historical,
                "retired_pending_read_count": retired_reads,
                "input_replayed": False, "browser_close_requested": False,
                "historical_actions_settled": False}
        self._finish_retirement(proof)
        return proof

    def _finish_retirement(self, proof):
        # Exit is necessary but not enough: the reader may already hold a final
        # denial frame while waiting for the retirement lock. Drain it before
        # approving replacement, and never close stdout beneath a live reader.
        self._reader.join(timeout=3)
        with self._lock:
            code = "helper_drain_unconfirmed" if self._reader.is_alive() else self._late_terminal_notice
            if code not in {None, "connection_lost"}:
                error = self._error(code, "The owned helper exited, but its final response drain requires attention; no replacement was started.", phase="helper_final_drain")
                error.diagnostics.update(proof)
                raise error
        for pipe in (self.process.stdin, self.process.stdout):
            try:
                pipe.close()
            except (OSError, ValueError):
                pass

    def retire_stalled_reads(self, expected_token):
        """Explicitly retire only this owned helper after exact read-set checks.

        This is not handler cancellation and never closes Chrome. The caller
        must already have verified the actor incident, epoch and shared action
        fences. We independently prove the helper lifetime and full pending set
        are unchanged, prohibit further writes, and verify process exit before
        permitting replacement. No old read or browser input is replayed.
        """
        if not isinstance(expected_token, str) or not re.fullmatch(r"[a-f0-9]{64}", expected_token):
            raise BrowserError("invalid_argument", "A current opaque retirement token is required.")
        with self._lock:
            status = self._retirement_locked(time.monotonic())
            if self._late_terminal_notice is not None:
                raise self._error(self._late_terminal_notice, "A late stop must be surfaced before any helper replacement.", phase="read_retirement")
            if not status["retirement_eligible"]:
                raise self._error("read_retirement_not_permitted", "The helper does not contain only settled-caller stalled reads past the drain grace; no replacement occurred.", phase="read_retirement", pending=bool(self._pending))
            if status["retirement_token"] != expected_token:
                raise self._error("read_retirement_changed", "The helper or pending read set changed. No helper was retired; inspect fresh status.", phase="read_retirement", pending=True)
            previous_read_token = self._read_token_locked()
            count = len(self._pending)
            # The same lock guards request registration and reader delivery.
            # Mark closed before terminating so no queued writer can send.
            self._retiring = True
            self.closed = True
            exited = False
            try:
                self.process.terminate()
                try:
                    self.process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    self.process.wait(timeout=3)
                exited = self.process.poll() is not None
            except (OSError, subprocess.TimeoutExpired):
                exited = self.process.poll() is not None
            if not exited:
                self.tainted = True
                self._failure_code = "helper_retirement_unconfirmed"
                error = self._error("helper_retirement_unconfirmed", "Owned helper exit could not be verified. No replacement was started; preserve the pending-read fence.", phase="read_retirement", pending=True)
                error.diagnostics["owned_helper_exit_verified"] = False
                raise error
            self._failure_code = "retired_stalled_reads"
        # The reader can now finish its finally block; no process termination
        # request is sent to the browser or to any unrelated process.
        proof = {"retired_stalled_read": True, "owned_helper_exit_verified": True,
                "previous_read_token": previous_read_token, "retired_read_count": count,
                "input_replayed": False, "browser_close_requested": False}
        self._finish_retirement(proof)
        return proof

    def assert_available(self, *, status=False):
        """Fence dispatch without touching the wire. One operation + one status maximum."""
        with self._lock:
            if self.closed or self.tainted or self.process.poll() is not None:
                raise self._error(self._failure_code or "connection_lost", "The backend transport is unavailable; reconcile before an explicit reconnect.")
            if not status and self._late_terminal_notice is not None:
                # Surface a previously timed-out read's final terminal result
                # before accepting further work. Status is non-consuming. This
                # one-shot notice is not a new attempt at the denied operation.
                code = self._late_terminal_notice
                self._late_terminal_notice = None
                raise self._error(code, "The earlier timed-out read completed with this terminal result. No new operation was dispatched; inspect the failure before choosing another authorized step.", phase="late_read_result")
            blocking = [p for p in self._pending.values() if (p["kind"] == "status") == status]
            if blocking:
                stalled = any(p["timed_out"] and time.monotonic() - p["started"] >= self.read_grace for p in blocking)
                raise self._error("read_stalled" if stalled else "read_pending",
                                  "The earlier handler has not settled. No additional operation was dispatched; inspect transport health and wait for its late response.",
                                  phase="read_drain", pending=True)

    def _read(self):
        try:
            while True:
                line = self.process.stdout.readline(MAX_FRAME + 1)
                if not line:
                    if not self.closed:
                        self._fatal("connection_lost")
                    break
                if len(line) > MAX_FRAME or not line.endswith(b"\n"):
                    self._fatal("protocol_error")
                    break
                try:
                    payload = json.loads(line)
                except (UnicodeDecodeError, json.JSONDecodeError):
                    self._fatal("protocol_error")
                    break
                if not isinstance(payload, dict) or payload.get("jsonrpc") != "2.0":
                    self._fatal("protocol_error")
                    break
                if "method" in payload:
                    if not isinstance(payload["method"], str) or "result" in payload or "error" in payload:
                        self._fatal("protocol_error")
                        break
                    if "id" in payload:
                        # The backend has no authority to enroll permissions or execute host calls.
                        self._send({"jsonrpc": "2.0", "id": payload["id"],
                                    "error": {"code": -32601, "message": "Server-initiated method not supported"}})
                    continue
                if type(payload.get("id")) is not int or payload["id"] < 1 or \
                        ("result" in payload) == ("error" in payload):
                    self._fatal("protocol_error")
                    break
                if "error" in payload and (not isinstance(payload["error"], dict) or
                        type(payload["error"].get("code")) is not int or not isinstance(payload["error"].get("message"), str)):
                    self._fatal("protocol_error")
                    break
                with self._lock:
                    pending = self._pending.get(payload["id"])
                    historical = self._unsettled.pop(payload["id"], None)
                    if pending is None and historical is not None:
                        # Preserve late denials even after a non-read caller's
                        # deadline made the transport fatal. Never store text.
                        code = "completed_dispatch_discarded"
                        if "error" in payload:
                            code = classify_failure(json.dumps(payload["error"]), False).code
                        elif isinstance(payload.get("result"), dict) and payload["result"].get("isError"):
                            code = classify_failure(json.dumps(payload["result"].get("content", [])), False).code
                        self._last_late_code = code
                        if code in {"access_denied", "authentication_required", "consent_required", "dialog_open", "connection_lost"}:
                            self._late_terminal_notice = code
                        self._late_responses_drained += 1
                        continue
                    if not pending or pending["delivered"]:
                        self._fatal("protocol_error")
                        break
                    if pending["timed_out"]:
                        # Consume exactly the late reply for this request ID.
                        # No payload, screenshot, page text or error is retained.
                        self._pending.pop(payload["id"])
                        pending["delivered"] = True
                        self._late_responses_drained += 1
                        self._last_late_code = "completed_read_discarded"
                        if "error" in payload:
                            self._last_late_code = classify_failure(json.dumps(payload["error"]), False).code
                        elif isinstance(payload["result"], dict) and payload["result"].get("isError"):
                            self._last_late_code = classify_failure(json.dumps(payload["result"].get("content", [])), False).code
                        if self._last_late_code in {"access_denied", "authentication_required", "consent_required", "dialog_open", "connection_lost"}:
                            self._late_terminal_notice = self._last_late_code
                        continue
                    pending["delivered"] = True
                    try:
                        pending["waiter"].put_nowait(payload)
                    except queue.Full:
                        self._fatal("protocol_error")
                        break
        except (OSError, ValueError, BrowserError):
            if not self.closed:
                self._fatal("connection_lost")
        finally:
            self.closed = True
            with self._lock:
                waiters = [p["waiter"] for p in self._pending.values()]
            for waiter in waiters:
                try:
                    waiter.put_nowait(_EOF)
                except queue.Full:
                    pass

    def _send(self, payload):
        encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"
        if len(encoded) > MAX_FRAME:
            raise BrowserError("invalid_request", "The browser request exceeds the size limit.")
        with self._lock:
            if self.closed or self.tainted or self.process.poll() is not None:
                raise self._error(self._failure_code or "connection_lost", "The browser backend connection is not usable.")
        finished = threading.Event()
        outcome = {}
        def write_frame():
            try:
                with self._write_lock:
                    if self.closed or self.tainted or self.process.poll() is not None:
                        raise OSError("Transport is no longer available")
                    written = self.process.stdin.write(encoded)
                    self.process.stdin.flush()
                    if written != len(encoded):
                        raise OSError("Incomplete frame write")
            except (BrokenPipeError, OSError, ValueError):
                outcome["failed"] = True
            finally:
                finished.set()
        threading.Thread(target=write_frame, daemon=True, name="browser-mcp-writer").start()
        if not finished.wait(self.timeout):
            self._fatal("transport_write_failed")
            # Terminate only the owned helper process to release a blocked pipe;
            # it is attached to Chrome and does not own the user's browser.
            try:
                self.process.terminate()
            except OSError:
                pass
            raise self._error("transport_write_failed", "The backend stopped consuming input; its transport was stopped without restarting the browser.", ambiguous=True, phase="write")
        if outcome.get("failed"):
            self._fatal("transport_write_failed")
            raise self._error("transport_write_failed", "The browser backend connection closed during transmission.", ambiguous=True, phase="write")

    def notify(self, method, params=None):
        self._send({"jsonrpc": "2.0", "method": method, "params": params or {}})

    def request(self, method, params=None, *, mutation=False, timeout=None, preserve_connection_on_timeout=False):
        params = params or {}
        kind = self._read_kind(method, params, mutation)
        if preserve_connection_on_timeout and not kind:
            raise BrowserError("invalid_request", "Only allowlisted browser reads and non-starting connection status may preserve a timed-out transport.")
        deadline = self.timeout if timeout is None else timeout
        if not isinstance(deadline, (int, float)) or isinstance(deadline, bool) or not 0 < deadline <= 600:
            raise BrowserError("invalid_request", "The request deadline must be positive and at most 600 seconds.")
        waiter = queue.Queue(maxsize=1)
        with self._lock:
            self.assert_available(status=kind == "status")
            self._serial += 1
            request_id = self._serial
            pending = {"waiter": waiter, "kind": kind, "timed_out": False,
                       "delivered": False, "started": time.monotonic(),
                       "approval_possible": method == "workstation/connection_status" and params.get("start") is True}
            self._pending[request_id] = pending
            self._active_callers += 1
        sent = False
        send_attempted = False
        try:
            send_attempted = True
            self._send({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params})
            sent = True
            try:
                reply = waiter.get(timeout=deadline)
            except queue.Empty:
                with self._lock:
                    # Close the timeout/delivery race while the reader uses the
                    # same lock. Never abandon an already-arrived final reply.
                    try:
                        reply = waiter.get_nowait()
                    except queue.Empty:
                        if kind:
                            pending["timed_out"] = True
                            raise self._error("read_timeout", "The read deadline expired. Its original request is draining on the existing connection; no input was replayed.",
                                              phase="read_wait", pending=True) from None
                        self._fatal("transport_timeout")
                        pending["timed_out"] = True
                        raise self._error("transport_timeout", "The operation response deadline expired; its outcome requires reconciliation before an explicit reconnect.",
                                          ambiguous=mutation, phase="response_wait") from None
            if reply is _EOF:
                raise self._error(self._failure_code or "connection_lost", "The backend exited before returning a result.", ambiguous=mutation)
            if "error" in reply:
                raise classify_failure(json.dumps(reply["error"]), mutation)
            if "result" not in reply:
                self._fatal("protocol_error")
                raise BrowserError("protocol_error", "The backend response did not include a result.", ambiguous=mutation)
            return reply["result"]
        except BrowserError as exc:
            if sent and mutation and exc.code in ("disconnected", "connection_lost", "protocol_error", "transport_write_failed"):
                exc.ambiguous = True
            if not mutation:
                exc.ambiguous = False
            raise
        finally:
            with self._lock:
                self._active_callers -= 1
                if not pending["timed_out"] or kind is None:
                    self._pending.pop(request_id, None)
                    if send_attempted and not pending["delivered"]:
                        self._unsettled[request_id] = {"kind": kind, "timed_out": True,
                            "approval_possible": pending["approval_possible"]}

    def close(self):
        self.closed = True
        try:
            self.process.stdin.close()
        except (OSError, ValueError):
            pass
        try:
            self.process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.process.terminate()
            try:
                self.process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=3)
        self._reader.join(timeout=1)
        try:
            self.process.stdout.close()
        except (OSError, ValueError):
            pass


def snapshot_view(tree):
    """Return bounded, value-redacted accessibility data from Google's structure."""
    if not isinstance(tree, dict):
        raise BrowserError("protocol_error", "The backend did not return a structured page snapshot.")
    elements = []
    lines = []
    stack = [(tree, 0, None)]
    seen = set()
    while stack:
        node, depth, parent_uid = stack.pop()
        if not isinstance(node, dict) or depth > 100:
            raise BrowserError("protocol_error", "The page snapshot is malformed or excessively deep.")
        if len(elements) >= MAX_SNAPSHOT_NODES:
            raise BrowserError("protocol_error", "The page snapshot exceeds the node limit.")
        uid = node.get("id")
        role = str(node.get("role", ""))[:100]
        name = str(node.get("name", ""))[:4096]
        if uid:
            if not isinstance(uid, str) or uid in seen:
                raise BrowserError("protocol_error", "The page snapshot has invalid or duplicate element identities.")
            seen.add(uid)
            # Field values are deliberately never included, even for text inputs.
            # An explicitly authored label is preserved so the agent can locate it.
            element = {"uid": uid, "role": role, "name": name,
                       "depth": depth, "parent_uid": parent_uid}
            for key in ("disabled", "checked", "selected", "expanded", "required"):
                if key in node:
                    element[key] = node[key]
            elements.append(element)
            lines.append("  " * depth + f"uid={uid} {role} {json.dumps(name, ensure_ascii=False)}")
        children = node.get("children", [])
        if not isinstance(children, list):
            raise BrowserError("protocol_error", "The page snapshot has invalid children.")
        stack.extend((child, depth + 1, uid or parent_uid) for child in reversed(children))
    return "\n".join(lines), elements


def snapshot_coverage(identity, elements):
    """Bounded frame-root coverage, never a claim of complete visible page text."""
    frame_count = len(identity.get("frames", []))
    raw = identity.get("snapshot_coverage")
    fallback = {"state": "unknown", "scope": "frame_document_roots",
                "reason": "coverage_metadata_unavailable", "authoritative_frame_count": frame_count,
                "snapshot_uid_count": len(elements), "full_text_guaranteed": False,
                "visibility_guaranteed": False, "frames": []}
    if raw is None:
        return fallback
    counts = ("authoritative_frame_count", "mapped_frame_count", "missing_frame_count", "snapshot_node_count",
              "snapshot_uid_count", "snapshot_document_count", "unmapped_node_count")
    if (not isinstance(raw, dict) or raw.get("state") not in {"complete", "partial", "unknown"} or
            raw.get("scope") != "frame_document_roots" or raw.get("full_text_guaranteed") is not False or
            raw.get("visibility_guaranteed") is not False or
            not isinstance(raw.get("reason"), str) or not re.fullmatch(r"[a-z_]{1,80}", raw["reason"]) or
            any(type(raw.get(key)) is not int or not 0 <= raw[key] <= MAX_SNAPSHOT_NODES for key in counts) or
            raw["authoritative_frame_count"] != frame_count or
            raw["mapped_frame_count"] + raw["missing_frame_count"] != frame_count or
            not isinstance(raw.get("frames"), list) or len(raw["frames"]) > frame_count):
        raise BrowserError("protocol_error", "The snapshot frame coverage metadata is invalid.")
    frames = []
    seen = set()
    authoritative_ids = {hashlib.sha256(frame["frame_id"].encode()).hexdigest()
                         for frame in identity.get("frames", [])
                         if isinstance(frame, dict) and isinstance(frame.get("frame_id"), str)}
    for frame in raw["frames"]:
        if (not isinstance(frame, dict) or not isinstance(frame.get("frame_id"), str) or
                not re.fullmatch(r"[0-9a-f]{64}", frame["frame_id"]) or frame["frame_id"] in seen or frame["frame_id"] not in authoritative_ids or
                type(frame.get("document_present")) is not bool or type(frame.get("snapshot_node_count")) is not int or
                not 0 <= frame["snapshot_node_count"] <= MAX_SNAPSHOT_NODES or
                frame.get("reason") not in {"document_root_present", "document_root_not_in_snapshot"} or
                frame["document_present"] != (frame["reason"] == "document_root_present")):
            raise BrowserError("protocol_error", "The snapshot per-frame coverage metadata is invalid.")
        seen.add(frame["frame_id"])
        frames.append({key: frame[key] for key in ("frame_id", "document_present", "snapshot_node_count", "reason")})
    if raw["state"] != "unknown" and (len(frames) != frame_count or
            sum(frame["document_present"] for frame in frames) != raw["mapped_frame_count"] or
            (raw["state"] == "complete") != (raw["missing_frame_count"] == 0)):
        raise BrowserError("protocol_error", "The snapshot coverage state contradicts its frame evidence.")
    if raw["snapshot_uid_count"] != len(elements):
        return {**fallback, "reason": "snapshot_changed_before_coverage"}
    return {key: raw[key] for key in ("state", "scope", "reason", *counts,
                                      "full_text_guaranteed", "visibility_guaranteed")} | {"frames": frames}


class GoogleBackend:
    def __init__(self, config=None):
        self.config = dict(config or {})
        self.root = Path(self.config.get("project_root", Path(__file__).resolve().parents[1])).resolve()
        self.state_dir = Path(self.config.get("state_dir", self.root / "state")).resolve()
        self.mode = self.config.get("mode", "test")
        self._enrollment_digest = None
        self._enrollment_path = None
        self._upload_policy_path = policy_path({**self.config, "state_dir": str(self.state_dir)})
        self.browser_channel = "stable"
        self.web_scope = "explicit_origins"
        if self.mode == "test":
            if self.config.get("web_scope", "explicit_origins") != "explicit_origins":
                raise BrowserError("access_denied", "Isolated test mode cannot expand beyond fixture origins.")
            self.allowed_origins = {_loopback_origin(u) for u in self.config.get("allowed_origins", [])}
            self.allowed_file_roots = [Path(p).resolve() for p in self.config.get("allowed_file_roots", [self.root / "fixtures"])]
        elif self.mode == "enrolled":
            enrollment_path = self.config.get("enrollment_path")
            if not isinstance(enrollment_path, str) or not Path(enrollment_path).is_absolute():
                raise BrowserError("not_enrolled", "A reviewed, enabled enrollment receipt is required before live access.")
            self._enrollment_path = Path(enrollment_path).resolve()
            receipt, self._enrollment_digest = self._read_enrollment()
            self.browser_channel = receipt["browser_channel"]
            enrolled_scope = receipt.get("web_scope", "explicit_origins")
            self.web_scope = self.config.get("web_scope", enrolled_scope)
            if self.web_scope not in ("explicit_origins", "all_http_https") or \
                    (enrolled_scope == "explicit_origins" and self.web_scope != "explicit_origins"):
                raise BrowserError("access_denied", "Configuration cannot expand the reviewed web scope.")
            enrolled_origins = {origin(u) for u in receipt["allowed_origins"]}
            self.allowed_origins = {origin(u) for u in self.config.get("allowed_origins", receipt["allowed_origins"])}
            enrolled_roots = [Path(p).resolve() for p in receipt["allowed_file_roots"]]
            self.allowed_file_roots = [Path(p).resolve() for p in self.config.get("allowed_file_roots", enrolled_roots)]
            if (enrolled_scope == "explicit_origins" and not self.allowed_origins.issubset(enrolled_origins)) or any(
                    not any(p.is_relative_to(root) for root in enrolled_roots) for p in self.allowed_file_roots):
                raise BrowserError("access_denied", "Configuration cannot expand the reviewed enrollment scope.")
            if self.web_scope == "explicit_origins" and not self.allowed_origins:
                raise BrowserError("not_enrolled", "An explicit-origin enrollment requires at least one origin.")
        else:
            raise BrowserError("not_enrolled", "Choose isolated test mode or explicitly reviewed enrolled mode.")
        self.timeout = max(1.0, min(float(self.config.get("request_timeout", 30)), 120))
        self.startup_timeout = max(1.0, min(float(self.config.get("startup_timeout", 30)), 120))
        self.epoch = uuid.uuid4().hex
        self._rpc = None
        self._browser = None
        self._browser_url = None
        self._profile = None
        self._lock = threading.RLock()
        self._connection_state = "idle"
        self._connection_attempt_count = 0
        self._connection_failure = None
        self._connection_attempt = None
        self._connection_cancellation = None
        self._connection_cancel_in_progress = False
        self._connection_cancel_receipts = {}
        self._managed_windows = {}

    def _read_enrollment(self):
        try:
            if self._enrollment_path.stat().st_size > 16384:
                raise ValueError()
            raw = self._enrollment_path.read_bytes()
            receipt = json.loads(raw)
            if not isinstance(receipt, dict) or receipt.get("schema_version") != 1 or \
                    receipt.get("enabled") is not True or receipt.get("user_reviewed") is not True or \
                    receipt.get("mode") != "enrolled" or receipt.get("backend") != "chrome-devtools-mcp" or \
                    receipt.get("backend_version") != "1.13.0" or receipt.get("browser_channel") not in ("stable", "beta", "dev", "canary"):
                raise ValueError()
            urls, roots = receipt.get("allowed_origins"), receipt.get("allowed_file_roots")
            scope = receipt.get("web_scope", "explicit_origins")
            if scope not in ("explicit_origins", "all_http_https") or not isinstance(urls, list) or \
                    len(urls) > 64 or (scope == "explicit_origins" and not urls) or not all(isinstance(u, str) for u in urls) or \
                    not isinstance(roots, list) or len(roots) > 64 or not all(isinstance(p, str) and Path(p).is_absolute() for p in roots):
                raise ValueError()
            for url in urls:
                origin(url)
                if urlsplit(url).path not in ("", "/") or urlsplit(url).query or urlsplit(url).fragment:
                    raise ValueError()
            return receipt, hashlib.sha256(raw).hexdigest()
        except (OSError, ValueError, TypeError, BrowserError):
            raise BrowserError("not_enrolled", "The enrollment receipt is missing, disabled, invalid, or not reviewed.") from None

    def connection_status(self):
        """Read-only status: never starts a process or attempts browser consent."""
        enrollment = "isolated_test"
        if self.mode == "enrolled":
            try:
                _, digest = self._read_enrollment()
                enrollment = "reviewed" if digest == self._enrollment_digest else "changed_requires_reconnect"
            except BrowserError:
                enrollment = "not_enrolled"
        connected = self._rpc is not None and not self._rpc.closed and not self._rpc.tainted and self._rpc.process.poll() is None
        gate_fresh = False
        local_health = self._rpc.health() if self._rpc is not None and hasattr(self._rpc, "health") else {}
        # Status must not manufacture a younger gate handler while an older
        # read drains. Otherwise frequent polling can repeatedly reset the
        # all-pending-set retirement grace and make explicit recovery elusive.
        # Retain cached gate provenance and use pure local health until every
        # earlier handler has settled (or explicit proven retirement occurs).
        gate_deferred = self._connection_cancel_in_progress or isinstance(local_health, dict) and (
            local_health.get("state") in {"draining", "stalled"} or
            type(local_health.get("outstanding_request_count")) is int and local_health["outstanding_request_count"] > 0)
        if self.mode == "enrolled" and connected and not gate_deferred:
            try:
                gate = self._rpc.request("workstation/connection_status", {"start": False},
                                         timeout=min(self.timeout, 2), preserve_connection_on_timeout=True)
                self._record_connection_gate(gate)
                gate_fresh = True
            except BrowserError:
                # Status never starts/reconnects a helper and never retries.
                # Late status responses are bounded and consumed by their ID.
                pass
        connected = self._rpc is not None and not self._rpc.closed and not self._rpc.tainted and self._rpc.process.poll() is None
        browser_state = self._connection_state if self.mode == "enrolled" else "owned_test"
        if self.mode == "enrolled" and self._rpc is not None and not connected and browser_state not in {"canceled", "cancellation_reserved"}:
            browser_state = "reconnect_required"
        return {"mode": self.mode, "web_scope": self.web_scope, "transport": "connected" if connected else ("not_started" if self._rpc is None else "disconnected"),
                "browser_owned": self._browser is not None and self._browser.poll() is None,
                "browser_connection": browser_state,
                "connection_gate": {"state": {"awaiting_authorization": "pending", "reconnect_required": "failed"}.get(browser_state, browser_state),
                                    "attempt_count": self._connection_attempt_count, "fresh": gate_fresh,
                                    "deferred_for_pending_handler": gate_deferred,
                                    **({"failure": self._connection_failure} if self._connection_failure else {}),
                                    **({"attempt": self._connection_attempt} if self._connection_attempt else {}),
                                    **({"cancellation": self._connection_cancellation} if self._connection_cancellation else {})},
                "read_recovery": self._rpc.health() if self._rpc is not None and hasattr(self._rpc, "health") else
                    {"state": "not_started", "pending_read_count": 0, "automatic_reconnect_allowed": False},
                "enrollment": enrollment,
                "upload_access": self._upload_status()}

    def _upload_status(self):
        """Local owner setting only; status cannot grant scope or connect Chrome."""
        try:
            policy = read_policy(self._upload_policy_path)
            return {"mode": policy["mode"], "owner_reviewed": policy["owner_reviewed"],
                    "revision": policy["revision"], "configured_root_count": len(self.allowed_file_roots),
                    "per_folder_approval_required": policy["mode"] == "enrolled_roots",
                    "settings_valid": True}
        except UploadPolicyError as error:
            return {"mode": "unavailable", "settings_valid": False, "error_code": error.code,
                    "configured_root_count": len(self.allowed_file_roots)}

    def _check_url(self, url):
        destination = origin(url)
        if self.web_scope != "all_http_https" and destination not in self.allowed_origins:
            raise _provenance_error("access_denied", "The destination is outside this controller's configured origins.",
                                    phase="enrollment_scope", reason="destination_origin_outside_scope")
        return url

    def _launch_browser(self):
        if self.mode == "enrolled":
            return
        if self._browser is not None and self._browser.poll() is None:
            return
        chrome = Path(self.config.get("chrome_path", r"C:\Program Files\Google\Chrome\Application\chrome.exe"))
        if not chrome.is_file():
            raise BrowserError("backend_unavailable", "The configured Chrome executable is unavailable.")
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self._profile = self.state_dir / ("owned-test-profile-" + uuid.uuid4().hex)
        self._profile.mkdir()
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        command = [str(chrome), "--headless=new", "--no-first-run", "--no-default-browser-check",
                   "--disable-background-networking", "--disable-component-update",
                   "--remote-debugging-address=127.0.0.1", "--remote-debugging-port=0",
                   f"--user-data-dir={self._profile}", "about:blank"]
        self._browser = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                         stderr=subprocess.DEVNULL, creationflags=flags)
        deadline = time.monotonic() + self.startup_timeout
        active_port = self._profile / "DevToolsActivePort"
        while time.monotonic() < deadline:
            if self._browser.poll() is not None:
                raise BrowserError("backend_unavailable", "The owned test browser exited during startup.")
            try:
                port = int(active_port.read_text(encoding="utf-8").splitlines()[0])
                if not 1 <= port <= 65535:
                    raise ValueError()
                self._browser_url = f"http://127.0.0.1:{port}"
                return
            except (OSError, ValueError, IndexError):
                time.sleep(0.05)
        self._close_owned_browser()
        raise BrowserError("timeout", "The owned test browser did not expose its local connection before the startup deadline.")

    def _command(self):
        package = self.root / "node_modules" / "chrome-devtools-mcp"
        try:
            manifest = json.loads((package / "package.json").read_text(encoding="utf-8"))
            if manifest.get("version") != "1.13.0":
                raise ValueError()
            entry = (package / manifest["bin"]["chrome-devtools-mcp"]).resolve()
            if not entry.is_relative_to(package.resolve()) or not entry.is_file():
                raise ValueError()
        except (OSError, ValueError, KeyError, TypeError):
            raise BrowserError("backend_unavailable", "Pinned Chrome DevTools MCP 1.13.0 is not installed correctly.") from None
        node = self.config.get("node_path") or shutil.which("node")
        if not node:
            raise BrowserError("backend_unavailable", "Node.js is unavailable.")
        adapter = self.root / "browser_workstation" / "backend-entry.mjs"
        if not adapter.is_file():
            raise BrowserError("backend_unavailable", "The pinned backend identity adapter is unavailable.")
        connection = ["--auto-connect", f"--channel={self.browser_channel}"] if self.mode == "enrolled" else [f"--browser-url={self._browser_url}"]
        command = [str(node), str(adapter), *connection,
                   "--no-usage-statistics", "--no-performance-crux", "--page-id-routing",
                   "--experimental-structured-content", "--no-javascript-evaluation", "--no-file-navigations"]
        command.append(f"--xyflow-upload-policy={self._upload_policy_path}")
        for file_root in [self.state_dir / "screenshots", *self.allowed_file_roots]:
            command.append(f"--filesystem-root={file_root}")
        # Browser-enforced allowlist protects redirects/subresources as well as
        # our application-side destination checks. Empty enrollment allows no URL.
        if self.web_scope == "all_http_https":
            for scheme in ("http", "https", "ws", "wss"):
                command.append(f"--allowed-url-pattern={scheme}://*:*/*")
        else:
            for allowed in sorted(self.allowed_origins):
                command.append(f"--allowed-url-pattern={allowed}/*")
            if not self.allowed_origins:
                command.append("--allowed-url-pattern=http://127.0.0.1:1/*")
        return command

    def _start(self):
        if self.mode == "enrolled":
            if self._connection_state in {"cancellation_reserved", "canceled"}:
                raise self._connection_required()
            _, digest = self._read_enrollment()
            if digest != self._enrollment_digest:
                raise BrowserError("not_enrolled", "The enrollment receipt changed; construct a new reviewed connection before continuing.")
            if self._connection_state == "reconnect_required":
                raise self._connection_required()
        if self._rpc is not None:
            if self._rpc.closed or self._rpc.tainted or self._rpc.process.poll() is not None:
                if self.mode == "enrolled":
                    self._connection_state = "reconnect_required"
                    raise self._connection_required()
                raise BrowserError("disconnected", "The backend needs an explicit reconnect after reconciling pending actions.")
            return
        self._launch_browser()
        env = os.environ.copy()
        env.pop("NODE_DEBUG", None)
        env["CHROME_DEVTOOLS_MCP_NO_USAGE_STATISTICS"] = "1"
        env["CHROME_DEVTOOLS_MCP_NO_UPDATE_CHECKS"] = "1"
        self._rpc = StdioRPC(self._command(), env=env, cwd=str(self.root), timeout=self.timeout)
        try:
            info = self._rpc.request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                    "clientInfo": {"name": "xyflow-browser-workstation", "version": "0.1.0"}}, timeout=self.startup_timeout)
            if not isinstance(info, dict) or "protocolVersion" not in info:
                raise BrowserError("protocol_error", "The backend initialization response is invalid.")
            self._rpc.notify("notifications/initialized")
        except Exception as error:
            self._rpc.close()
            self._rpc = None
            if self.mode == "enrolled" and isinstance(error, BrowserError) and error.code in ("timeout", "disconnected", "transport_timeout", "transport_write_failed", "connection_lost", "protocol_error"):
                self._connection_state = "reconnect_required"
            raise

    def _connection_required(self, *, ambiguous=False):
        if self._connection_state in {"cancellation_reserved", "canceled"}:
            message = "This exact connection attempt entered explicit cancellation. No replacement or browser input is started automatically."
            code = "connection_canceled" if self._connection_state == "canceled" else "connection_cancel_pending"
        elif self._connection_state == "awaiting_authorization":
            message = "Chrome's existing Allow request is still pending. Approve that request, then read again; this controller will reuse the same connection attempt."
            code = "consent_required"
        elif self._connection_state == "access_denied":
            message = "Chrome explicitly denied the connection. No automatic retry, fallback, or additional approval request is permitted."
            code = "access_denied"
        else:
            message = "The enrolled Chrome connection needs an explicit reconnect. No automatic reconnect or additional Allow request will be started."
            code = "connection_lost"
        return BrowserError(code, message, ambiguous=ambiguous)

    def _ensure_browser_connection(self):
        if self.mode != "enrolled":
            return
        if self._connection_state in {"reconnect_required", "access_denied", "cancellation_reserved", "canceled"}:
            raise self._connection_required()
        try:
            result = self._rpc.request("workstation/connection_status", {"start": self._connection_state == "idle"})
        except BrowserError as error:
            if error.code not in {"read_timeout", "read_pending", "read_stalled"}:
                self._connection_state = "reconnect_required"
            raise
        self._record_connection_gate(result)
        if self._connection_state == "idle":
            self._connection_state = "reconnect_required"
        if self._connection_state != "connected":
            raise self._connection_required()

    def _record_connection_gate(self, result):
        # Validate the complete response before replacing any accepted evidence.
        # In particular, malformed provenance must not erase a prior denial or
        # advertise a connected state paired with an older pending attempt.
        state = result.get("state") if isinstance(result, dict) else None
        count = result.get("attempt_count") if isinstance(result, dict) else None
        if state not in ("idle", "pending", "connected", "failed", "denied", "cancellation_reserved") or type(count) is not int or count not in (0, 1) or \
                (state == "idle" and count != 0) or (state != "idle" and count != 1):
            raise BrowserError("protocol_error", "The connection gate returned an invalid state; no additional connection attempt was started.")
        next_state = {"pending": "awaiting_authorization", "failed": "reconnect_required", "denied": "access_denied"}.get(state, state)
        next_failure = self._connection_failure
        failure = result.get("failure")
        if failure is not None:
            if (not isinstance(failure, dict) or set(failure) != {"subtype", "phase", "timestamp", "event_id"} or
                    failure.get("subtype") not in {"explicit_denial", "authentication_required", "consent_required", "dialog_open", "connection_timeout", "endpoint_unavailable", "transport_disconnected", "connection_failed"} or
                    failure.get("phase") not in {"connection_attempt", "connected_transport"} or
                    not isinstance(failure.get("timestamp"), str) or not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z", failure["timestamp"]) or
                    not isinstance(failure.get("event_id"), str) or not re.fullmatch(r"[0-9a-f-]{36}", failure["event_id"]) or
                    state not in {"failed", "denied"}):
                raise BrowserError("protocol_error", "The connection failure metadata is invalid.")
            next_failure = dict(failure)
        elif state in {"idle", "connected", "pending", "cancellation_reserved"}:
            next_failure = None
        # A reservation is not an exited helper. Its late result must remain
        # explicit, including any denial delivered after the reservation.
        cancellation = result.get("cancellation")
        next_cancellation = None
        if state == "cancellation_reserved":
            from .connection_cancel import validate_cancellation_metadata
            next_cancellation = validate_cancellation_metadata(cancellation)
            if (self._connection_failure or {}).get("subtype") in {"explicit_denial", "authentication_required", "consent_required", "dialog_open"}:
                raise BrowserError("protocol_error", "A cancellation reservation cannot replace an accepted protected stop.")
        elif cancellation is not None:
            raise BrowserError("protocol_error", "Cancellation metadata contradicts the connection state.")
        prior_cancellation = self._connection_cancellation
        if prior_cancellation is not None and (next_cancellation is None or
                prior_cancellation["request_id"] != next_cancellation["request_id"] or
                prior_cancellation["late_failure_subtype"] is not None and prior_cancellation["late_failure_subtype"] != next_cancellation["late_failure_subtype"] or
                prior_cancellation["late_outcome"] != "none" and next_cancellation["late_outcome"] == "none"):
            raise BrowserError("protocol_error", "Accepted cancellation evidence cannot be replaced or erased.")
        attempt = result.get("attempt")
        if attempt is None:
            if state == "cancellation_reserved":
                raise BrowserError("protocol_error", "A cancellation reservation requires exact attempt evidence.")
            # Legacy helpers have no lifecycle proof. Never manufacture an
            # authoritative terminal outcome from a cached message/subtype.
            next_attempt = None
        else:
            keys = {"helper_instance", "attempt_id", "settled", "outcome", "terminal_source", "transport_code"}
            if (not isinstance(attempt, dict) or set(attempt) != keys or
                    not isinstance(attempt.get("helper_instance"), str) or not _GATE_UUID.fullmatch(attempt["helper_instance"]) or
                    type(attempt.get("settled")) is not bool or
                    not isinstance(attempt.get("outcome"), str) or not isinstance(attempt.get("terminal_source"), str) or
                    attempt.get("outcome") not in {"idle", "pending", "connected", "transport_failed", "protected_stop", "unknown_failed", "cancellation_reserved"} or
                    attempt.get("terminal_source") not in {"none", "connect_promise_resolved", "node_transport_error", "browser_disconnected", "protected_error", "unclassified_error", "explicit_cancel_request"} or
                    attempt.get("transport_code") is not None and (not isinstance(attempt["transport_code"], str) or attempt["transport_code"] not in _TRANSPORT_CODES) or
                    state == "idle" and attempt.get("attempt_id") is not None or
                    state != "idle" and (not isinstance(attempt.get("attempt_id"), str) or not _GATE_UUID.fullmatch(attempt["attempt_id"]))):
                raise BrowserError("protocol_error", "The connection attempt provenance is invalid.")
            outcome, source, settled, transport_code = (attempt[key] for key in ("outcome", "terminal_source", "settled", "transport_code"))
            protected = (next_failure or {}).get("subtype") in {"explicit_denial", "authentication_required", "consent_required", "dialog_open"}
            consistent = ((state == "idle" and outcome == "idle" and not settled and source == "none" and transport_code is None) or
                (state == "pending" and outcome == "pending" and not settled and source == "none" and transport_code is None) or
                (state == "connected" and outcome == "connected" and settled and source == "connect_promise_resolved" and transport_code is None) or
                (state == "failed" and outcome == "transport_failed" and settled and not protected and next_failure is not None and
                    ((source == "node_transport_error" and transport_code in _TRANSPORT_CODES) or (source == "browser_disconnected" and transport_code is None))) or
                (state in {"failed", "denied"} and outcome == "protected_stop" and settled and protected and source == "protected_error" and transport_code is None) or
                (state == "failed" and outcome == "unknown_failed" and settled and not protected and source == "unclassified_error" and transport_code is None) or
                (state == "cancellation_reserved" and outcome == "cancellation_reserved" and source == "explicit_cancel_request" and transport_code is None and
                    settled == (next_cancellation["late_outcome"] != "none")))
            previous = self._connection_attempt
            if not consistent or previous and (previous["helper_instance"] != attempt["helper_instance"] or
                    previous["attempt_id"] is not None and previous["attempt_id"] != attempt["attempt_id"]):
                raise BrowserError("protocol_error", "The connection attempt outcome contradicts its lifetime or terminal evidence.")
            next_attempt = dict(attempt)
        (self._connection_state, self._connection_attempt_count, self._connection_failure,
         self._connection_attempt, self._connection_cancellation) = (next_state, count, next_failure, next_attempt, next_cancellation)

    def cancel_pending_connection(self, *, expected_helper_instance, expected_attempt_id, request_id):
        """Cancel one identified pending helper; never restart or close Chrome."""
        from .connection_cancel import cancel_pending_connection
        with self._lock:
            return cancel_pending_connection(self, expected_helper_instance=expected_helper_instance,
                                             expected_attempt_id=expected_attempt_id, request_id=request_id)

    def _browser_request(self, method, params, *, mutation=False):
        self._start()
        if hasattr(self._rpc, "assert_available"):
            self._rpc.assert_available()
        self._ensure_browser_connection()
        try:
            return self._rpc.request(method, params, mutation=mutation)
        except BrowserError as error:
            if self.mode == "enrolled" and error.code in ("timeout", "disconnected", "connection_unavailable", "connection_lost", "transport_timeout", "transport_write_failed", "protocol_error"):
                self._connection_state = "reconnect_required"
            raise

    def _tool(self, name, arguments, *, mutation=False):
        pre_input_failure = False
        if name == "selected_upload":
            wrapped = self._browser_request("workstation/selected_upload", arguments, mutation=mutation)
            if (not isinstance(wrapped, dict) or type(wrapped.get("input_started")) is not bool or
                    type(wrapped.get("scope_restored")) is not bool or not isinstance(wrapped.get("result"), dict)):
                raise BrowserError("protocol_error", "The selected upload result is invalid.", ambiguous=mutation)
            if not wrapped["scope_restored"]:
                # A scope restoration failure ends use of this helper. Its
                # input outcome stays uncertain; no retry is dispatched.
                if self._rpc is not None:
                    self._rpc.tainted = True
                self._connection_state = "reconnect_required"
                raise BrowserError("upload_scope_restore_failed", "The upload helper could not restore its temporary file grant; inspect the original receipt before recovery.",
                                   ambiguous=wrapped["input_started"])
            code = wrapped.get("error_code")
            allowed = {"upload_settings_invalid", "upload_disabled", "upload_mode_changed", "upload_file_changed",
                       "upload_file_unavailable", "upload_path_unsupported", "upload_scope_failed",
                       "stale_snapshot", "session_changed", "operation_canceled", "identity_unavailable", "page_missing", "access_denied",
                       "authentication_required", "consent_required", "dialog_open", "frame_identity_unverified"}
            if code is not None:
                if code not in allowed or wrapped["input_started"] or wrapped["result"].get("isError") is not True:
                    raise BrowserError("protocol_error", "The selected upload failure evidence is invalid.", ambiguous=mutation)
                if code == "session_changed":
                    self.epoch = uuid.uuid4().hex
                raise BrowserError(code, "The selected upload stopped before file input; refresh the file, owner setting or page indicated by this code.")
            result = wrapped["result"]
            if not wrapped["input_started"]:
                if result.get("isError") is not True:
                    raise BrowserError("protocol_error", "The selected upload returned no input or definite failure.", ambiguous=mutation)
                pre_input_failure = True
        elif name in {"guarded_press_key", "guarded_drag"}:
            wrapped = self._browser_request("workstation/" + name, arguments, mutation=mutation)
            if (not isinstance(wrapped, dict) or type(wrapped.get("guard_rejected")) is not bool or
                    type(wrapped.get("input_started")) is not bool or not isinstance(wrapped.get("result"), dict)):
                raise BrowserError("protocol_error", "The guarded input result is invalid.", ambiguous=mutation)
            if wrapped["guard_rejected"]:
                if wrapped["input_started"] or not wrapped["result"].get("isError"):
                    raise BrowserError("protocol_error", "The guarded input evidence is contradictory.", ambiguous=mutation)
                code = wrapped.get("guard_error")
                if code not in {"stale_snapshot", "session_changed", "page_missing", "identity_unavailable", "authentication_required", "consent_required", "dialog_open", "access_denied"}:
                    raise BrowserError("protocol_error", "The guarded input failure classification is invalid.", ambiguous=mutation)
                if code == "session_changed":
                    self.epoch = uuid.uuid4().hex
                raise BrowserError(code, "The queued input identity check stopped this operation; no key or drag input was dispatched.")
            if wrapped.get("guard_error") is not None:
                raise BrowserError("protocol_error", "The guarded input evidence is contradictory.", ambiguous=mutation)
            result = wrapped["result"]
            # The fixed helper reports this only before invoking the upstream
            # input handler. Preparation can scroll, but no key or pressed-
            # button drag was sent. Preserve this proof for a failed receipt
            # so an ordinary fresh keyboard fallback is not locked out.
            if not wrapped["input_started"]:
                if result.get("isError") is not True:
                    raise BrowserError("protocol_error", "The guarded input did not start and returned no definite failure.", ambiguous=mutation)
                pre_input_failure = True
        else:
            result = self._browser_request("tools/call", {"name": name, "arguments": arguments}, mutation=mutation)
        if not isinstance(result, dict):
            raise BrowserError("protocol_error", "The backend tool result is invalid.", ambiguous=mutation)
        if result.get("isError"):
            text = "\n".join(str(c.get("text", "")) for c in result.get("content", []) if isinstance(c, dict))
            error = classify_failure(text, mutation and not pre_input_failure)
            if error.code == "timeout":
                raise BrowserError("operation_timeout", "The browser operation exceeded its deadline; inspect the page before deciding whether another action is needed.", ambiguous=error.ambiguous)
            if self.mode == "enrolled" and error.code in ("disconnected", "connection_unavailable", "connection_lost"):
                self._connection_state = "reconnect_required"
            raise error
        structured = result.get("structuredContent", {})
        if not isinstance(structured, dict):
            raise BrowserError("protocol_error", "The backend returned invalid structured content.", ambiguous=mutation)
        if isinstance(structured, dict) and structured.get("reconnected"):
            self.epoch = uuid.uuid4().hex
            raise BrowserError("session_changed", "The browser reconnected and page identities changed; obtain a new page observation.", ambiguous=mutation)
        if isinstance(structured, dict) and structured.get("dialog"):
            raise BrowserError("dialog_open", "A page dialog is open; no automatic dismissal is performed.", ambiguous=mutation)
        return result

    def list_pages(self):
        with self._lock:
            result = self._tool("list_pages", {})
            pages = result.get("structuredContent", {}).get("pages")
            if not isinstance(pages, list) or len(pages) > 1000:
                raise BrowserError("protocol_error", "The browser page listing is invalid.")
            output = []
            for page in pages:
                if not isinstance(page, dict) or type(page.get("id")) is not int or not isinstance(page.get("url"), str):
                    raise BrowserError("protocol_error", "A browser page identity is invalid.")
                # about:blank is surfaced for diagnostics but is never actionable.
                output.append({"id": page["id"], "url": page["url"], "title": str(page.get("title", "")),
                               "selected": bool(page.get("selected"))})
            if self.mode == "enrolled":
                filtered = []
                for page in output:
                    try:
                        allowed = page["url"] == "about:blank" or (origin(page["url"]) in self.allowed_origins or self.web_scope == "all_http_https")
                    except BrowserError:
                        allowed = False
                    if allowed:
                        filtered.append(page)
                output = filtered
            return output

    def _page(self, page_id):
        if type(page_id) is not int or page_id < 0:
            raise BrowserError("invalid_request", "A valid numeric page ID is required.")
        matches = [p for p in self.list_pages() if p["id"] == page_id]
        if len(matches) != 1:
            raise BrowserError("page_missing", "The selected page is no longer available.")
        self._check_url(matches[0]["url"])
        return matches[0]

    def new_window(self, url="about:blank"):
        """Create a signed-in-profile window; ownership is exact target based."""
        with self._lock:
            if url != "about:blank":
                self._check_url(url)
            result = self._browser_request("workstation/new_managed_window", {}, mutation=True)
            if (not isinstance(result, dict) or result.get("ok") is not True or result.get("owned_created") is not True or
                    type(result.get("page_id")) is not int or result.get("id") != result["page_id"] or
                    type(result.get("window_id")) is not int or result["window_id"] < 0 or
                    not isinstance(result.get("target_id"), str) or not re.fullmatch(r"[0-9a-f]{64}", result["target_id"]) or
                    result.get("url") != "about:blank"):
                raise BrowserError("protocol_error", "The managed window creation was not verified; do not repeat automatically.", ambiguous=True)
            self._managed_windows[result["window_id"]] = {result["target_id"]}
            if url != "about:blank":
                self._tool("navigate_page", {"pageId": result["page_id"], "url": url,
                    "type": "url", "timeout": int(self.timeout * 800)}, mutation=True)
                result["url"] = self._page(result["page_id"])["url"]
            return result

    def restore_managed_ownership(self, window_id, target_ids):
        """Internal pool hook for its durable *verified creation* records.

        This never observes or controls Chrome. Do not expose it as a client
        action or populate it from uncertain receipts. Stable target hashes
        remain necessary at closure: a recycled window number grants nothing.
        """
        with self._lock:
            if (type(window_id) is not int or window_id < 0 or not isinstance(target_ids, list) or
                    not 1 <= len(target_ids) <= 100 or
                    any(not isinstance(t, str) or not re.fullmatch(r"[0-9a-f]{64}", t) for t in target_ids) or
                    len(set(target_ids)) != len(target_ids)):
                raise BrowserError("invalid_argument", "The persisted managed-window creation record is invalid.")
            previous = self._managed_windows.get(window_id)
            if previous is not None and previous != set(target_ids):
                raise BrowserError("managed_window_changed", "The restored creation record conflicts with this backend's existing ownership.")
            self._managed_windows[window_id] = set(target_ids)
            return {"ok": True, "window_id": window_id, "browser_control_performed": False}

    def close_managed_window(self, window_id, expected_target_ids):
        with self._lock:
            if type(window_id) is not int or not isinstance(expected_target_ids, list) or not expected_target_ids or len(expected_target_ids) > 100 or any(
                    not isinstance(t, str) or not re.fullmatch(r"[0-9a-f]{64}", t) for t in expected_target_ids):
                raise BrowserError("invalid_argument", "A managed window and its exact owned target set are required.")
            if (len(set(expected_target_ids)) != len(expected_target_ids) or
                    self._managed_windows.get(window_id) != set(expected_target_ids)):
                raise BrowserError("managed_window_not_owned", "This backend did not create that exact target set; no tab was closed.")
            result = self._browser_request("workstation/close_managed_window", {
                "windowId": window_id, "expectedTargetIds": expected_target_ids}, mutation=True)
            if isinstance(result, dict) and result.get("ok") is False and result.get("error") == "managed_window_changed" and result.get("input_started") is False:
                raise BrowserError("managed_window_changed", "The window target set changed; every tab was preserved.")
            if (not isinstance(result, dict) or result.get("ok") is not True or result.get("browser_preserved") is not True or
                    result.get("window_id") != window_id or set(result.get("closed_target_ids", [])) != set(expected_target_ids)):
                raise BrowserError("protocol_error", "Managed target closure was not verified; do not repeat automatically.", ambiguous=True)
            self._managed_windows.pop(window_id, None)
            return result

    def new_page(self, url):
        with self._lock:
            self._check_url(url)
            before = {p["id"] for p in self.list_pages()}
            self._tool("new_page", {"url": url, "background": True, "timeout": int(self.timeout * 800)}, mutation=True)
            try:
                after = [p for p in self.list_pages() if p["id"] not in before]
                if len(after) != 1:
                    raise BrowserError("navigation_failed", "Could not uniquely verify the new page; do not repeat automatically.", ambiguous=True)
                self._check_url(after[0]["url"])
                return after[0]
            except BrowserError as error:
                raise BrowserError(error.code, error.message, ambiguous=True) from None

    def _document_identity(self, page_id):
        result = self._browser_request("workstation/document_identity", {"pageId": page_id})
        if not isinstance(result, dict) or not result.get("ok"):
            code = result.get("error", "identity_unavailable") if isinstance(result, dict) else "protocol_error"
            if code == "session_changed":
                self.epoch = uuid.uuid4().hex
            error = BrowserError(code, "The exact page document identity could not be verified; obtain a fresh observation.")
            raw = result.get("diagnostics", {}) if isinstance(result, dict) else {}
            error.diagnostics = _identity_diagnostics(raw)
            if code == "access_denied":
                # This refusal came from the fixed helper, not the local frame
                # enrollment check below. Preserve only bounded counts from it.
                error.diagnostics.update(phase="document_identity", reason="helper_identity_access_denied")
            raise error
        identity = result.get("document_id")
        target_identity = result.get("target_id")
        if result.get("page_id") != page_id or not isinstance(identity, str) or not re.fullmatch(r"[0-9a-f]{64}", identity) or \
                not isinstance(target_identity, str) or not re.fullmatch(r"[0-9a-f]{64}", target_identity):
            raise BrowserError("protocol_error", "The backend document identity is invalid.")
        self._check_url(result.get("url"))
        frames = result.get("frames")
        if not isinstance(frames, list) or not 0 < len(frames) <= MAX_SNAPSHOT_NODES:
            raise BrowserError("protocol_error", "The document frame identity metadata is invalid.")
        if self.mode == "enrolled":
            for frame in frames:
                try:
                    frame_origin = origin(frame.get("security_origin"))
                except (BrowserError, AttributeError):
                    raise _provenance_error("frame_identity_unverified", "The frame origin could not be verified.",
                                            phase="document_identity", reason="frame_origin_unverified") from None
                if self.web_scope != "all_http_https" and frame_origin not in self.allowed_origins:
                    raise _provenance_error("access_denied", "A frame origin is outside the reviewed enrollment scope.",
                                            phase="document_identity", reason="frame_origin_outside_scope")
        return result

    def observe(self, page_id):
        with self._lock:
            observation_epoch = self.epoch
            before = self._page(page_id)
            first_identity = self._document_identity(page_id)
            result = self._tool("take_snapshot", {"pageId": page_id, "verbose": False})
            tree = result.get("structuredContent", {}).get("snapshot")
            snapshot, elements = snapshot_view(tree)
            last_identity = self._document_identity(page_id)
            after = self._page(page_id)
            if after["url"] != before["url"] or first_identity["document_id"] != last_identity["document_id"] or \
                    any(item["url"] != after["url"] for item in (first_identity, last_identity)):
                code = "stale_snapshot" if self.epoch == observation_epoch else "session_changed"
                error = BrowserError(code, "The page document changed while observing; obtain another snapshot.")
                error.diagnostics = {"phase": "observe", "reason": "document_changed_during_snapshot",
                    "before_frame_count": len(first_identity.get("frames", [])),
                    "after_frame_count": len(last_identity.get("frames", []))}
                raise error
            return {"page_id": page_id, "url": after["url"], "title": after["title"],
                    "snapshot": snapshot, "elements": elements, "epoch": self.epoch,
                    "document_id": last_identity["document_id"], "target_id": last_identity["target_id"],
                    "frames": last_identity.get("frames", []),
                    "accessibility_coverage": snapshot_coverage(last_identity, elements)}

    def target_status(self, target_id):
        """Read a stable target's presence from complete live CDP inventory.

        The closed bit is based on every target, not only permitted web pages.
        Returned destination metadata is restricted to the enrolled web scope.
        A failed query, protocol change or reconnect is never closure evidence.
        """
        if not isinstance(target_id, str) or not re.fullmatch(r"[0-9a-f]{64}", target_id):
            raise BrowserError("invalid_request", "A stable target identity is required.")
        with self._lock:
            epoch = self.epoch
            result = self._browser_request("workstation/target_status", {"targetId": target_id})
            if not isinstance(result, dict) or result.get("ok") is not True:
                code = result.get("error", "identity_unavailable") if isinstance(result, dict) else "protocol_error"
                if code == "session_changed":
                    self.epoch = uuid.uuid4().hex
                raise BrowserError(code, "The live target inventory could not be verified.")
            if self.epoch != epoch:
                raise BrowserError("session_changed", "The browser connection changed during the target inventory read.")
            pages = result.get("pages")
            if (result.get("target_id") != target_id or type(result.get("closed")) is not bool or
                    result.get("inventory_complete") is not True or result.get("identity_source") != "cdp_target_inventory" or
                    not isinstance(pages, list) or len(pages) > MAX_SNAPSHOT_NODES):
                raise BrowserError("protocol_error", "The target inventory response is incomplete or invalid.")
            output = []
            seen = set()
            for page in pages:
                if (not isinstance(page, dict) or not isinstance(page.get("target_id"), str) or
                        not re.fullmatch(r"[0-9a-f]{64}", page["target_id"]) or page["target_id"] in seen or
                        (page.get("id") is not None and (type(page["id"]) is not int or page["id"] < 1)) or
                        (page.get("opener_target_id") is not None and (not isinstance(page["opener_target_id"], str) or
                          not re.fullmatch(r"[0-9a-f]{64}", page["opener_target_id"])))):
                    raise BrowserError("protocol_error", "The target inventory contains invalid identities.")
                seen.add(page["target_id"])
                try:
                    self._check_url(page.get("url"))
                except BrowserError:
                    continue
                output.append({key: page.get(key) for key in ("id", "target_id", "opener_target_id", "url")})
            if result["closed"] and target_id in seen:
                raise BrowserError("protocol_error", "The target inventory contradicts its closure result.")
            return {"target_id": target_id, "closed": result["closed"], "epoch": self.epoch,
                    "inventory_complete": True, "identity_source": "cdp_target_inventory", "pages": output}

    def execute(self, operation, page_id, args):
        with self._lock:
            self._page(page_id)
            action_epoch = self.epoch
            expect_closed = args.get("expect_tab_closed", False)
            if type(expect_closed) is not bool:
                raise BrowserError("invalid_request", "Expected tab closure must be boolean.")
            expected_target = args.get("expected_target_id")
            expected_document = args.get("expected_document_id")
            if operation in ("press_key", "drag") or expect_closed:
                if (not isinstance(expected_target, str) or not re.fullmatch(r"[0-9a-f]{64}", expected_target) or
                        not isinstance(expected_document, str) or not re.fullmatch(r"[0-9a-f]{64}", expected_document)):
                    raise BrowserError("invalid_request", "Fresh target and document identities are required for this operation.")
                identity = self._document_identity(page_id)
                if self.epoch != action_epoch or identity["target_id"] != expected_target or identity["document_id"] != expected_document:
                    raise BrowserError("stale_snapshot", "The target or document changed before input; obtain a fresh observation.")
            params = {"pageId": page_id}
            if operation == "navigate":
                params.update(url=self._check_url(args.get("url")), type="url", handleBeforeUnload="dismiss",
                              timeout=int(self.timeout * 800))
                name = "navigate_page"
            elif operation in ("click", "fill", "upload"):
                uid = args.get("uid")
                if not isinstance(uid, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", uid):
                    raise BrowserError("invalid_request", "A fresh valid element identity is required.")
                params["uid"] = uid
                params["includeSnapshot"] = False
                if operation == "fill":
                    value = args.get("value")
                    if not isinstance(value, str) or len(value) > 65536:
                        raise BrowserError("invalid_request", "Field input must be a bounded string.")
                    params["value"] = value
                if operation == "upload":
                    try:
                        policy = read_policy(self._upload_policy_path)
                        if policy["mode"] == "disabled":
                            raise BrowserError("upload_disabled", "Uploads are disabled in the owner's upload setting.")
                        path = validate_selected_file(args.get("file_path", ""))
                    except UploadPolicyError as error:
                        raise BrowserError(error.code.lower(), error.message) from None
                    if policy["mode"] == "selected_local_files":
                        identity = self._document_identity(page_id)
                        if self.epoch != action_epoch:
                            raise BrowserError("session_changed", "The browser changed before file input.")
                        for field, actual in (("expected_target_id", identity["target_id"]),
                                              ("expected_document_id", identity["document_id"])):
                            if args.get(field) is not None and args[field] != actual:
                                raise BrowserError("stale_snapshot", "The upload target changed; obtain a fresh observation.")
                        params = {"pageId": page_id, "uid": uid, "filePath": str(path),
                                  "policyRevision": policy["revision"], "expectedTargetId": identity["target_id"],
                                  "expectedDocumentId": identity["document_id"]}
                        name = "selected_upload"
                    else:
                        if not self.allowed_file_roots:
                            raise BrowserError("upload_not_configured", "No upload folders are configured. The owner can select chosen-file uploads in Upload Settings without approving each folder.")
                        if not any(path.is_relative_to(root) for root in self.allowed_file_roots):
                            raise BrowserError("upload_outside_configured_roots", "The selected file is outside the owner's configured upload folders.")
                        params["filePaths"] = [str(path)]
                        name = "upload_file"
                else:
                    name = operation
            elif operation == "press_key":
                params.update(key=validate_key(args.get("key")), expectedTargetId=expected_target,
                              expectedDocumentId=expected_document)
                name = "guarded_press_key"
            elif operation == "drag":
                for field in ("from_uid", "to_uid"):
                    if not isinstance(args.get(field), str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", args[field]):
                        raise BrowserError("invalid_request", "Drag requires two fresh valid element identities.")
                if args["from_uid"] == args["to_uid"]:
                    raise BrowserError("invalid_request", "Drag source and destination must be different elements.")
                params.update(from_uid=args["from_uid"], to_uid=args["to_uid"], expectedTargetId=expected_target,
                              expectedDocumentId=expected_document)
                name = "guarded_drag"
            elif operation == "screenshot":
                name = "take_screenshot"
                screenshot_dir = self.state_dir / "screenshots"
                screenshot_dir.mkdir(parents=True, exist_ok=True)
                screenshot_path = screenshot_dir / (uuid.uuid4().hex + ".jpeg")
                params.update(format="jpeg", quality=70, fullPage=False, filePath=str(screenshot_path))
            else:
                raise BrowserError("invalid_request", "Unsupported browser operation.")
            def closed_result(acknowledged):
                evidence = self.target_status(expected_target)
                if self.epoch != action_epoch or evidence["epoch"] != action_epoch:
                    raise BrowserError("session_changed", "The browser connection changed after input.", ambiguous=True)
                if not evidence["closed"]:
                    return None
                return {"ok": True, "operation": operation, "page_id": page_id, "target_id": expected_target,
                        "epoch": self.epoch, "input_dispatched": True, "input_acknowledged": acknowledged,
                        "tab_closed": True, "closure_evidence": evidence,
                        "verification": "expected_target_closed; application outcome requires independent evidence"}

            try:
                result = self._tool(name, params, mutation=operation != "screenshot")
            except BrowserError as error:
                # A target can close while Google's handler is returning. Only
                # a declared closure with live stable-target proof can turn
                # that into a verified closure outcome. Denials and transport
                # replacement remain terminal/uncertain, without retries.
                if expect_closed and error.code in {"target_closed", "page_missing", "stale_element", "stale_snapshot"}:
                    try:
                        closed = closed_result(False)
                    except BrowserError:
                        closed = None
                    if closed is not None:
                        return closed
                raise
            if operation == "navigate":
                message = result.get("structuredContent", {}).get("message", "")
                if "unable to navigate" in message.lower():
                    raise BrowserError("navigation_failed", "The navigation did not complete; inspect the page before retrying.", ambiguous=True)
            if operation == "screenshot":
                if not screenshot_path.is_file() or not 0 < screenshot_path.stat().st_size <= 50 * 1024 * 1024:
                    raise BrowserError("protocol_error", "The backend did not create a valid bounded screenshot artifact.")
                with screenshot_path.open("rb") as stream:
                    digest = hashlib.file_digest(stream, "sha256").hexdigest()
                return {"ok": True, "artifact_path": str(screenshot_path), "sha256": digest,
                        "bytes": screenshot_path.stat().st_size, "mime_type": "image/jpeg",
                        "page_id": page_id, "epoch": self.epoch}
            # Never return backend echo text, which may contain filled values.
            if expect_closed:
                try:
                    closed = closed_result(True)
                except BrowserError as error:
                    error.ambiguous = True
                    error.input_acknowledged = True
                    raise
                if closed is not None:
                    return closed
            try:
                current = self._page(page_id)
            except BrowserError as error:
                failure = BrowserError(error.code, error.message, ambiguous=True)
                failure.input_acknowledged = True
                raise failure from None
            return {"ok": True, "operation": operation, "page_id": page_id, "url": current["url"], "epoch": self.epoch,
                    "input_dispatched": True, "input_acknowledged": True,
                    "verification": "backend_acknowledged; application outcome requires observation"}

    def repair_connection(self, *, expected_backend_epoch):
        """Explicit observation recovery; historical actions remain unknown."""
        with self._lock:
            if expected_backend_epoch != self.epoch:
                raise BrowserError("session_changed", "The backend lifetime changed; inspect current status before repairing.")
            if self._rpc is None:
                raise BrowserError("connection_repair_not_needed", "There is no old helper to retire; an ordinary authorized read may start the initial connection.")
            if self.mode == "test" and self._browser is not None and self._browser.poll() is not None:
                raise BrowserError("backend_unavailable", "The owned test browser has exited; helper repair cannot preserve or restart it.")
            if self.mode == "enrolled":
                _, digest = self._read_enrollment()
                if digest != self._enrollment_digest:
                    raise BrowserError("not_enrolled", "Enrollment changed; no helper was replaced.")
            rpc = self._rpc
            health = rpc.health()
            exited_read_history = health.get("dead_helper_read_retirement_eligible") is True
            if health.get("active_caller_count") or health.get("outstanding_request_count") and not exited_read_history:
                raise BrowserError("read_pending", "A helper handler still has an active caller or pending read; no replacement occurred.")
            # Refresh the gate even when a previous browser operation marked
            # it failed. Status cannot start an approval or connect a browser.
            fatal = rpc.closed or rpc.tainted or rpc.process.poll() is not None
            if self.mode == "enrolled" and not fatal:
                self._record_connection_gate(rpc.request("workstation/connection_status", {"start": False},
                    timeout=min(self.timeout, 2), preserve_connection_on_timeout=True))
            subtype = (self._connection_failure or {}).get("subtype")
            if self._connection_state == "access_denied" or subtype == "explicit_denial":
                raise BrowserError("access_denied", "The connection was explicitly denied; repair cannot replace it.")
            if self._connection_state == "awaiting_authorization" or subtype == "consent_required":
                raise BrowserError("consent_required", "An existing approval requires resolution; no new connection was attempted.")
            if subtype in {"authentication_required", "dialog_open"}:
                raise BrowserError(subtype, "Resolve the observed stop through its supported path before connection replacement.")
            if not fatal and self._connection_state != "reconnect_required":
                raise BrowserError("connection_repair_not_needed", "The current connection is not failed; it was preserved.")
            old_epoch = self.epoch
            try:
                proof = rpc.retire_failed_connection()
            except BrowserError as error:
                if getattr(error, "diagnostics", {}).get("owned_helper_exit_verified") is True:
                    self.epoch = uuid.uuid4().hex
                    self._connection_state = {"access_denied": "access_denied", "consent_required": "awaiting_authorization"}.get(error.code, "reconnect_required")
                    error.diagnostics.update({"previous_epoch": old_epoch, "epoch": self.epoch,
                        "browser_preserved": True, "replacement_started": False})
                raise
            if proof.get("owned_helper_exit_verified") is not True or rpc.process.poll() is None:
                raise BrowserError("helper_retirement_unconfirmed", "Exact helper exit was not proven; no replacement started.")
            self._rpc = None
            self._connection_state = "idle"
            self._connection_attempt_count = 0
            self._connection_failure = None
            self._connection_attempt = None
            self._connection_cancellation = None
            self.epoch = uuid.uuid4().hex
            try:
                self._start()
            except BrowserError as error:
                error.diagnostics = {**getattr(error, "diagnostics", {}), **proof,
                    "phase": "helper_replacement", "previous_epoch": old_epoch, "epoch": self.epoch,
                    "browser_preserved": True}
                raise
            return {"ok": True, **proof, "previous_epoch": old_epoch, "epoch": self.epoch,
                    "browser_preserved": True, "replacement_for_observation": True}

    def reconnect(self, *, retire_stalled_read=False, expected_read_token=None):
        with self._lock:
            if type(retire_stalled_read) is not bool or (expected_read_token is not None and not retire_stalled_read):
                raise BrowserError("invalid_argument", "Read retirement requires its explicit flag and current token.")
            old_epoch = self.epoch
            browser_preserved = self._browser is not None and self._browser.poll() is None
            retirement = {}
            prior_notice = None
            if retire_stalled_read:
                if self._rpc is None or not hasattr(self._rpc, "retire_stalled_reads"):
                    raise BrowserError("read_retirement_not_permitted", "No owned stalled-read helper is available to retire.")
                # Revalidate under the RPC's dispatch/reader lock, not merely
                # against the earlier public health snapshot.
                try:
                    retirement = self._rpc.retire_stalled_reads(expected_read_token)
                except BrowserError as error:
                    if getattr(error, "diagnostics", {}).get("owned_helper_exit_verified") is True:
                        self.epoch = uuid.uuid4().hex
                        error.diagnostics.update({"previous_epoch": old_epoch, "epoch": self.epoch,
                            "browser_preserved": True, "replacement_started": False})
                    raise
                if retirement.get("owned_helper_exit_verified") is not True or self._rpc.process.poll() is None:
                    raise BrowserError("helper_retirement_unconfirmed", "Owned helper exit was not proven; replacement was not started.")
            if self._rpc:
                if not retire_stalled_read:
                    if hasattr(self._rpc, "health"):
                        health = self._rpc.health()
                        if health.get("late_terminal_notice_pending"):
                            prior_notice = health.get("last_late_code")
                            if prior_notice != "connection_lost":
                                raise BrowserError(prior_notice or "protocol_error", "A late terminal read notice must be addressed without replacing its connection.")
                        if health.get("state") != "fatal" and health.get("outstanding_request_count", 0):
                            raise BrowserError("read_pending", "A pending handler still owns this connection; explicit read retirement requires independent preconditions.")
                    self._rpc.close()
                self._rpc = None
            self._connection_state = "idle"
            self._connection_attempt_count = 0
            self._connection_failure = None
            self._connection_attempt = None
            self._connection_cancellation = None
            self.epoch = uuid.uuid4().hex
            try:
                self._start()
            except BrowserError as error:
                if retirement:
                    error.diagnostics = {**getattr(error, "diagnostics", {}),
                                         "phase": "helper_replacement", "owned_helper_exit_verified": True,
                                         "read_token": retirement["previous_read_token"]}
                raise
            return {"ok": True, "epoch": self.epoch, "previous_epoch": old_epoch,
                    "owned_browser_preserved": browser_preserved, "mode": self.mode,
                    **retirement, **({"prior_read_notice": "CONNECTION_LOST"} if prior_notice else {})}

    def _close_owned_browser(self):
        if self._browser is not None:
            if self._browser.poll() is None:
                self._browser.terminate()
                try:
                    self._browser.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    self._browser.kill()
                    self._browser.wait(timeout=3)
            self._browser = None
            self._browser_url = None

    def close(self):
        with self._lock:
            try:
                if self._rpc:
                    self._rpc.close()
                    self._rpc = None
            finally:
                self._close_owned_browser()
