"""Local, current-user-only Windows named-pipe RPC. No listener on TCP.

Only operation metadata crosses this protocol. Never log frames: fill requests
can contain secrets. A failed call is never transparently retransmitted.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import struct
import threading
import time
import uuid
from typing import Callable

MAX_FRAME = 256 * 1024
PROTOCOL_VERSION = 1
METHODS = frozenset({"status", "list_pages", "open_page", "observe", "acquire", "release",
                     "navigate", "click", "fill", "upload", "screenshot", "reconcile",
                     "pause", "resume", "reconnect", "receipt", "press_key", "drag",
                     "renew", "reconcile_closed", "recovery_status", "recovery_plan",
                     "feedback_report", "feedback_list", "feedback_update",
                     "repair_connection", "pool_status", "workspace", "cancel_connection"})
MUTATIONS = frozenset({"open_page", "navigate", "click", "fill", "upload", "press_key", "drag",
                       "repair_connection", "workspace", "cancel_connection"})

if os.name == "nt":
    import pywintypes
    import win32api
    import win32con
    import win32event
    import win32file
    import win32pipe
    import win32security


class IPCError(Exception):
    def __init__(self, code: str, message: str, *, ambiguous: bool = False):
        super().__init__(message)
        self.code, self.ambiguous = code, ambiguous


def failure(code: str, message: str, *, ambiguous: bool = False, retryable: bool = False) -> dict:
    return {"ok": False, "error": {"code": code, "message": message,
                                    "retryable": retryable, "ambiguous": ambiguous}}


def current_user_sid() -> str:
    if os.name != "nt":
        raise IPCError("unsupported_platform", "Named-pipe transport requires Windows.")
    token = win32security.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)
    try:
        return win32security.ConvertSidToStringSid(win32security.GetTokenInformation(token, win32security.TokenUser)[0])
    finally:
        token.Close()


def default_pipe_name() -> str:
    return r"\\.\pipe\xyflow-browser-test-" + hashlib.sha256(current_user_sid().encode()).hexdigest()[:16]


def validate_pipe_name(name: str) -> str:
    if not isinstance(name, str) or not re.fullmatch(r"\\\\\.\\pipe\\xyflow-browser-[A-Za-z0-9_.-]{1,100}", name):
        raise IPCError("invalid_pipe", "A local xyflow-browser named pipe is required.")
    return name


def security_attributes():
    attributes = pywintypes.SECURITY_ATTRIBUTES()
    # Protected DACL; no inheritance, Everyone, network, or anonymous grants.
    attributes.SECURITY_DESCRIPTOR = win32security.ConvertStringSecurityDescriptorToSecurityDescriptor(
        "D:P(A;;GA;;;" + current_user_sid() + ")", win32security.SDDL_REVISION_1)
    return attributes


def _encode(value: dict) -> bytes:
    try:
        body = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
    except (ValueError, TypeError, UnicodeError, RecursionError):
        raise IPCError("invalid_frame", "Frame must contain finite JSON values.") from None
    if not body or len(body) > MAX_FRAME:
        raise IPCError("frame_too_large", "Frame exceeds the local transport limit.")
    return struct.pack("<I", len(body)) + body


def _reject_constant(_: str):
    raise ValueError("Non-finite JSON")


def _unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key")
        result[key] = value
    return result


def _decode(body: bytes) -> dict:
    try:
        value = json.loads(body.decode("utf-8"), parse_constant=_reject_constant, object_pairs_hook=_unique_keys)
    except (ValueError, UnicodeError, RecursionError):
        raise IPCError("invalid_frame", "Frame is not valid JSON.") from None
    if not isinstance(value, dict):
        raise IPCError("invalid_frame", "Frame must be a JSON object.")
    pending = [(value, 0)]
    visited = 0
    while pending:
        item, depth = pending.pop()
        visited += 1
        if depth > 32 or visited > 50000:
            raise IPCError("invalid_frame", "Frame structure exceeds the local transport limit.")
        if isinstance(item, dict):
            pending.extend((child, depth+1) for child in item.values())
        elif isinstance(item, list):
            pending.extend((child, depth+1) for child in item)
    return value


def _overlapped(handle, *, reading: int | None = None, writing: bytes | None = None,
                deadline: float, stop: threading.Event | None = None):
    if time.monotonic() >= deadline or (stop is not None and stop.is_set()):
        raise IPCError("timeout", "Local browser operation timed out.")
    ov = pywintypes.OVERLAPPED()
    ov.hEvent = win32event.CreateEvent(None, True, False, None)
    buffer = win32file.AllocateReadBuffer(reading) if reading is not None else writing
    try:
        try:
            if reading is not None:
                win32file.ReadFile(handle, buffer, ov)
            else:
                win32file.WriteFile(handle, buffer, ov)
        except pywintypes.error as exc:
            if exc.winerror != 997:  # ERROR_IO_PENDING
                raise IPCError("disconnected", "Local browser connection closed.") from None
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or (stop and stop.is_set()):
                win32file.CancelIo(handle)
                win32event.WaitForSingleObject(ov.hEvent, 1000)
                raise IPCError("timeout", "Local browser operation timed out.")
            wait = win32event.WaitForSingleObject(ov.hEvent, min(100, max(1, int(remaining * 1000))))
            if wait == win32event.WAIT_OBJECT_0:
                break
        try:
            count = win32file.GetOverlappedResult(handle, ov, False)
        except pywintypes.error:
            raise IPCError("disconnected", "Local browser connection closed.") from None
        if count == 0:
            raise IPCError("disconnected", "Local browser connection closed.")
        return bytes(buffer[:count]) if reading is not None else count
    finally:
        ov.hEvent.Close()


def _read_exact(handle, size: int, deadline: float, stop=None) -> bytes:
    parts = bytearray()
    while len(parts) < size:
        parts.extend(_overlapped(handle, reading=size-len(parts), deadline=deadline, stop=stop))
    return bytes(parts)


def _read_frame(handle, deadline: float, stop=None) -> dict:
    length = struct.unpack("<I", _read_exact(handle, 4, deadline, stop))[0]
    if length < 2 or length > MAX_FRAME:
        raise IPCError("frame_too_large", "Frame exceeds the local transport limit.")
    return _decode(_read_exact(handle, length, deadline, stop))


def _write_frame(handle, frame: dict, deadline: float, stop=None):
    data = _encode(frame)
    position = 0
    while position < len(data):
        position += _overlapped(handle, writing=data[position:], deadline=deadline, stop=stop)


def _process_identity(pid: int) -> tuple[int, str]:
    process = win32api.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION
    try:
        token = win32security.OpenProcessToken(process, win32con.TOKEN_QUERY)
        try:
            sid = win32security.ConvertSidToStringSid(win32security.GetTokenInformation(token, win32security.TokenUser)[0])
        finally:
            token.Close()
        if sid != current_user_sid():
            raise IPCError("wrong_user", "The local connection is not owned by this Windows user.")
        return pid, str(win32process_times(process))
    finally:
        process.Close()


def win32process_times(process):
    import win32process
    return win32process.GetProcessTimes(process)["CreationTime"]


def _identity_exited(identity: tuple[int, str]) -> bool:
    """Prove the exact previous process is gone; access denial is never proof."""
    try:
        process = win32api.OpenProcess(0x1000 | win32con.SYNCHRONIZE, False, identity[0])
    except pywintypes.error as exc:
        if exc.winerror == 87:  # ERROR_INVALID_PARAMETER: PID no longer exists
            return True
        raise IPCError("recovery_unproven", "The former adapter's exit could not be verified.") from None
    try:
        if str(win32process_times(process)) != identity[1]:
            return True  # PID was reused; the original process has exited.
        return win32event.WaitForSingleObject(process, 0) == win32event.WAIT_OBJECT_0
    except pywintypes.error:
        raise IPCError("recovery_unproven", "The former adapter's exit could not be verified.") from None
    finally:
        process.Close()


class PipeServer:
    """Bounded threaded server. handler(method, params, client_id) -> dict."""
    def __init__(self, handler: Callable, pipe_name: str | None = None, *,
                 max_clients: int = 16, timeout: float = 90, identity_path=None,
                 recovery_handler: Callable | None = None):
        self.handler = handler
        self.pipe_name = validate_pipe_name(pipe_name or default_pipe_name())
        self.timeout = min(max(float(timeout), .1), 300)
        self.max_clients = min(max(int(max_clients), 1), 32)
        self._stop = threading.Event()
        self._lock = threading.RLock()
        self._sessions: dict[str, tuple[int, str]] = {}
        self._identity_db = None
        self._identity_path = identity_path
        self._recovery_handler = recovery_handler
        self._handles = set()
        self._workers = set()
        self._thread = None
        self._listener = None
        self.stopped_event = threading.Event()
        self.last_error = None

    @property
    def is_alive(self):
        return not self._stop.is_set() and (
            self._thread.is_alive() if self._thread is not None else self._listener is not None)

    def _open_identities(self):
        if self._identity_path is None or self._identity_db is not None:
            return
        from pathlib import Path
        path = Path(self._identity_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        try:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=FULL")
            db.execute("CREATE TABLE IF NOT EXISTS identities (client_id TEXT PRIMARY KEY, "
                       "pid INTEGER NOT NULL, created TEXT NOT NULL, user_sid TEXT NOT NULL)")
            rows = db.execute("SELECT client_id,pid,created,user_sid FROM identities").fetchall()
            sid = current_user_sid()
            if len(rows) > 4096 or any(not isinstance(row[0], str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", row[0])
                    or type(row[1]) is not int or row[1] <= 0 or not isinstance(row[2], str)
                    or not 1 <= len(row[2]) <= 100 or row[3] != sid for row in rows):
                raise IPCError("identity_registry_invalid", "The local adapter identity registry cannot be trusted.")
            self._sessions = {row[0]: (row[1],row[2]) for row in rows}
            self._identity_db = db
        except Exception:
            db.close()
            raise

    def _bind_identity(self, client_id, identity, recover):
        with self._lock:
            if self._stop.is_set():
                raise IPCError("server_closed", "The local browser broker is shutting down.")
            previous = self._sessions.get(client_id)
            if recover and previous is None:
                raise IPCError("recovery_unknown", "No prior process identity is recorded for this actor.")
            if previous is not None and previous != identity:
                if not recover:
                    raise IPCError("session_conflict", "This actor belongs to another process; explicit recovery is required.")
                if not _identity_exited(previous):
                    raise IPCError("adapter_still_running", "The former adapter is still running; takeover was refused.")
                if self._recovery_handler is None:
                    raise IPCError("recovery_unavailable", "This broker does not provide actor fencing for recovery.")
                result = self._recovery_handler(client_id)
                if not isinstance(result, dict) or result.get("ok") is not True:
                    raise IPCError("recovery_failed", "The broker could not fence the former adapter's state.")
            if previous is None and len(self._sessions) >= 4096:
                raise IPCError("session_limit", "Broker session capacity reached.")
            if self._identity_db is not None:
                try:
                    self._identity_db.execute("INSERT INTO identities VALUES(?,?,?,?) ON CONFLICT(client_id) "
                        "DO UPDATE SET pid=excluded.pid,created=excluded.created,user_sid=excluded.user_sid",
                        (client_id,identity[0],identity[1],current_user_sid()))
                except sqlite3.Error:
                    # Persist before accepting requests. A failed commit never
                    # grants a new actor identity or dispatches its first action.
                    raise IPCError("identity_registry_unavailable", "The broker could not persist this adapter identity.") from None
            self._sessions[client_id] = identity

    def owner_liveness(self, client_id):
        """Read process evidence without exposing identity or granting takeover."""
        result = {"state": "unknown", "provenance": "process_identity_unavailable",
                  "observed_at": time.time()}
        # Informational diagnostics must never invert the identity-recovery
        # lock order (server -> controller). A busy identity check is unknown.
        if not self._lock.acquire(blocking=False):
            return {**result, "provenance": "identity_query_busy"}
        try:
            identity = self._sessions.get(client_id)
        finally:
            self._lock.release()
        if identity is None:
            return result
        try:
            exited = _identity_exited(identity)
        except (IPCError, OSError):
            return result
        if not self._lock.acquire(blocking=False):
            return {**result, "provenance": "identity_query_busy"}
        try:
            if self._sessions.get(client_id) != identity:
                result["provenance"] = "process_identity_changed_during_check"
                return result
        finally:
            self._lock.release()
        result.update(state="exited" if exited else "live", provenance="verified_process_identity")
        return result

    def _create_pipe(self, first: bool):
        access = win32pipe.PIPE_ACCESS_DUPLEX | win32file.FILE_FLAG_OVERLAPPED
        if first:
            access |= 0x00080000  # FILE_FLAG_FIRST_PIPE_INSTANCE; refuse another broker
        return win32pipe.CreateNamedPipe(
            self.pipe_name, access,
            win32pipe.PIPE_TYPE_BYTE | win32pipe.PIPE_READMODE_BYTE | win32pipe.PIPE_WAIT | 8,
            self.max_clients + 1, 65536, 65536, 0, security_attributes())

    def start(self):
        with self._lock:
            if self._thread and self._thread.is_alive():
                return self
            if self._stop.is_set():
                raise IPCError("server_closed", "A closed server cannot restart.")
            try:
                self._listener = self._create_pipe(True)
            except pywintypes.error:
                raise IPCError("broker_exists", "The broker pipe is already owned or unavailable.") from None
            try:
                self._open_identities()
            except Exception:
                self._listener.Close()
                self._listener = None
                raise
            self._thread = threading.Thread(target=self.serve_forever, daemon=True, name="browser-pipe-listener")
            self._thread.start()
        return self

    def _accept_connection(self, listener):
        """False means an early disconnect, not a dead listener or fatal retry."""
        ov = pywintypes.OVERLAPPED()
        ov.hEvent = win32event.CreateEvent(None, True, False, None)
        try:
            try:
                result = win32pipe.ConnectNamedPipe(listener, ov)
                if result in (0, 535):
                    return True
                if result not in (None, 997):
                    raise IPCError("accept_failed", "The local listener returned an unexpected connection result.")
            except pywintypes.error as exc:
                if exc.winerror == 535:
                    return True
                if exc.winerror in (109, 232):
                    return False
                if exc.winerror != 997:
                    raise IPCError("accept_failed", f"The local listener failed to accept a client (Windows error {exc.winerror}).") from None
            while not self._stop.is_set():
                if win32event.WaitForSingleObject(ov.hEvent, 100) == win32event.WAIT_OBJECT_0:
                    try:
                        win32file.GetOverlappedResult(listener, ov, False)
                        return True
                    except pywintypes.error as exc:
                        if exc.winerror in (109, 232) or (exc.winerror == 995 and self._stop.is_set()):
                            return False
                        raise IPCError("accept_failed", f"The local listener connection failed (Windows error {exc.winerror}).") from None
            win32file.CancelIo(listener)
            win32event.WaitForSingleObject(ov.hEvent, 1000)
            return False
        finally:
            ov.hEvent.Close()

    def _next_listener(self):
        deadline = time.monotonic()+self.timeout
        while not self._stop.is_set():
            try:
                return self._create_pipe(False)
            except pywintypes.error as exc:
                with self._lock:
                    at_capacity = len(self._workers) >= self.max_clients
                if exc.winerror != 231 and not (exc.winerror == 5 and at_capacity):
                    raise IPCError("listener_create_failed", f"The local listener could not be recreated (Windows error {exc.winerror}).") from None
                if time.monotonic() >= deadline:
                    raise IPCError("accept_capacity_timeout", "The local listener did not regain capacity within its bounded wait.")
                self._stop.wait(.05)
        return None

    def _reject_busy(self, handle):
        """Reserve a listener even at capacity; reject only the excess client."""
        deadline = time.monotonic()+min(self.timeout, .25)
        try:
            _read_frame(handle, deadline, self._stop)
            _write_frame(handle, {"v": PROTOCOL_VERSION, **failure("broker_busy",
                "The local browser broker has reached its concurrent client limit.", retryable=True)},
                deadline, self._stop)
            try:
                _read_frame(handle, time.monotonic()+.1, self._stop)
            except IPCError:
                pass
        except (IPCError, OSError, pywintypes.error):
            pass
        finally:
            try:
                win32pipe.DisconnectNamedPipe(handle)
            except pywintypes.error:
                pass
            handle.Close()

    def serve_forever(self):
        if self._listener is None:
            self._listener = self._create_pipe(True)
            try:
                self._open_identities()
            except Exception:
                self._listener.Close()
                self._listener = None
                raise
        listener = self._listener
        early_disconnects = 0
        try:
            while not self._stop.is_set():
                connected = self._accept_connection(listener)
                if self._stop.is_set():
                    break
                if connected:
                    early_disconnects = 0
                    with self._lock:
                        at_capacity = len(self._workers) >= self.max_clients
                        if not at_capacity:
                            self._handles.add(listener)
                            worker = threading.Thread(target=self._serve_client, args=(listener,), daemon=True)
                            self._workers.add(worker)
                            worker.start()
                    if at_capacity:
                        self._reject_busy(listener)
                else:
                    listener.Close()
                    early_disconnects += 1
                    if early_disconnects > 16:
                        raise IPCError("accept_aborts_exhausted", "Repeated aborted connections exhausted the listener recovery limit.")
                listener = None
                listener = self._next_listener()
                self._listener = listener
                if listener is None:
                    break
        except IPCError as exc:
            self.last_error = {"code": exc.code, "message": str(exc)}
            self._stop.set()
        except Exception:
            self.last_error = {"code": "accept_loop_failed", "message": "The local listener stopped unexpectedly."}
            self._stop.set()
        finally:
            if listener is not None:
                try:
                    listener.Close()
                except Exception:
                    pass
            self._listener = None
            with self._lock:
                self._close_identities_if_idle()
            self.stopped_event.set()

    def _serve_client(self, handle):
        try:
            identity = _process_identity(win32pipe.GetNamedPipeClientProcessId(handle))
            hello = _read_frame(handle, time.monotonic()+self.timeout, self._stop)
            client_id = hello.get("client_id")
            recover = hello.get("recover_client", False)
            if set(hello) not in ({"v", "kind", "client_id"}, {"v", "kind", "client_id", "recover_client"}) or type(hello["v"]) is not int or hello["v"] != PROTOCOL_VERSION or hello["kind"] != "hello" or type(recover) is not bool or not isinstance(client_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", client_id):
                raise IPCError("invalid_handshake", "Invalid local session handshake.")
            self._bind_identity(client_id, identity, recover)
            _write_frame(handle, {"v": PROTOCOL_VERSION, "ok": True, "client_id": client_id}, time.monotonic()+self.timeout, self._stop)
            while not self._stop.is_set():
                frame = _read_frame(handle, time.monotonic()+self.timeout, self._stop)
                request_id = frame.get("id")
                method, params = frame.get("method"), frame.get("params")
                if set(frame) != {"v", "id", "method", "params"} or type(frame["v"]) is not int or frame["v"] != PROTOCOL_VERSION or not isinstance(request_id,str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}",request_id) or not isinstance(method,str) or method not in METHODS or not isinstance(params,dict):
                    raise IPCError("invalid_request", "Invalid local browser request.")
                try:
                    result = self.handler(method, params, client_id)
                    if not isinstance(result,dict):
                        raise TypeError("handler result")
                    if method == "status" and result.get("ok"):
                        result = {**result,"client_id":client_id,
                                  "actor_recovery_available":self._recovery_handler is not None,
                                  "actor_identity_persistent":self._identity_db is not None}
                except Exception:
                    result = failure("internal_error", "The broker could not complete the operation.", ambiguous=method in MUTATIONS)
                response = {"v": PROTOCOL_VERSION, "id": request_id, "result": result}
                try:
                    _encode(response)
                except IPCError:
                    response["result"] = failure("response_too_large", "Use a smaller observation or a local screenshot artifact.", ambiguous=method in MUTATIONS)
                _write_frame(handle, response, time.monotonic()+self.timeout, self._stop)
        except IPCError as exc:
            try:
                _write_frame(handle, {"v": PROTOCOL_VERSION, **failure(exc.code, str(exc))}, time.monotonic()+1)
                # DisconnectNamedPipe can discard an unread buffered error.
                # Give the peer a bounded chance to consume it and close. No
                # additional request is dispatched on this invalid session.
                try:
                    _read_frame(handle, time.monotonic()+.5, self._stop)
                except IPCError:
                    pass
            except Exception:
                pass
        except (OSError, pywintypes.error):
            pass
        finally:
            with self._lock:
                self._handles.discard(handle)
                self._workers.discard(threading.current_thread())
                self._close_identities_if_idle()
            try:
                win32pipe.DisconnectNamedPipe(handle)
            except Exception:
                pass
            try:
                handle.Close()
            except Exception:
                pass

    def close(self):
        self._stop.set()
        if self._thread and self._thread is not threading.current_thread():
            self._thread.join(2)
        with self._lock:
            workers = list(self._workers)
        for worker in workers:
            worker.join(1)
        with self._lock:
            self._close_identities_if_idle()

    def _close_identities_if_idle(self):
        # A pending handler may outlast close's bounded joins. Its finally block
        # closes the registry when it becomes the last exiting worker.
        if self._stop.is_set() and not self._workers and self._identity_db is not None:
            self._identity_db.close()
            self._identity_db = None

    def __enter__(self):
        return self.start()

    def __exit__(self, *_):
        self.close()


class PipeClient:
    def __init__(self, pipe_name: str | None = None, client_id: str | None = None, *, timeout: float = 90,
                 recover_client: bool = False):
        self.pipe_name = validate_pipe_name(pipe_name or default_pipe_name())
        self.client_id = client_id or uuid.uuid4().hex
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", self.client_id):
            raise IPCError("invalid_client", "Invalid local client identifier.")
        self.timeout = min(max(float(timeout), .1), 300)
        self.recover_client = bool(recover_client)
        self._handle = None
        self._lock = threading.RLock()

    def connect(self, *, deadline=None):
        deadline = deadline if deadline is not None else time.monotonic()+self.timeout
        if self._handle is not None:
            try:
                # Calls on this client are serialized. Pending bytes before a
                # new request can only be an idle-close/error frame, never a
                # legitimate response to a current operation. Discard the old
                # connection before dispatch, not by repeating a sent action.
                _, available, _ = win32pipe.PeekNamedPipe(self._handle, 0)
                if available == 0:
                    return
            except pywintypes.error:
                pass
            self.close()
        connection_deadline = min(deadline, time.monotonic()+2)
        while True:
            if time.monotonic() >= connection_deadline:
                raise IPCError("broker_unavailable", "The local browser broker is not running or is busy.")
            try:
                handle = win32file.CreateFile(self.pipe_name, win32con.GENERIC_READ | win32con.GENERIC_WRITE,
                    0, None, win32con.OPEN_EXISTING,
                    win32file.FILE_FLAG_OVERLAPPED | 0x00100000 | 0x00010000, None)
                # SECURITY_SQOS_PRESENT | SECURITY_IDENTIFICATION: the server
                # may identify this client, not impersonate it to other systems.
                break
            except pywintypes.error as exc:
                remaining = connection_deadline-time.monotonic()
                if exc.winerror not in (2, 231) or remaining <= 0:
                    raise IPCError("broker_unavailable", "The local browser broker is not running or is busy.") from None
                if exc.winerror == 2:
                    # A listener recreated after an aborted connection has a
                    # brief no-instance window. Retry establishment only, never
                    # a sent request, and never launch a broker automatically.
                    time.sleep(min(.025, remaining))
                    continue
                # Several clients may wake for one listening instance. Retry
                # connection establishment only; no request has been sent.
                try:
                    win32pipe.WaitNamedPipe(self.pipe_name, min(100,max(1,int(remaining*1000))))
                except pywintypes.error as wait_error:
                    if wait_error.winerror not in (2,121,231):
                        raise IPCError("broker_unavailable", "The local browser broker is not running or is busy.") from None
        try:
            _process_identity(win32pipe.GetNamedPipeServerProcessId(handle))
            _write_frame(handle, {"v":PROTOCOL_VERSION,"kind":"hello","client_id":self.client_id,
                                  "recover_client":self.recover_client},deadline)
            response = _read_frame(handle,deadline)
            if response.get("ok") is not True or response.get("v") != PROTOCOL_VERSION or response.get("client_id") != self.client_id:
                error = response.get("error",{})
                if isinstance(error,dict) and isinstance(error.get("code"),str) and isinstance(error.get("message"),str):
                    raise IPCError(error["code"], error["message"])
                raise IPCError("handshake_rejected", "The broker rejected this local session.")
            self.recover_client = False
            self._handle = handle
        except Exception:
            handle.Close()
            raise

    def call(self, method: str, params: dict | None = None) -> dict:
        if not isinstance(method,str) or method not in METHODS or (params is not None and not isinstance(params,dict)):
            return failure("invalid_request", "Unsupported local browser operation.")
        deadline = time.monotonic()+self.timeout
        if not self._lock.acquire(timeout=self.timeout):
            return failure("client_busy", "Another operation still owns this adapter connection.", retryable=True)
        try:
            dispatched = False
            try:
                self.connect(deadline=deadline)
                request_id = uuid.uuid4().hex
                frame = {"v":PROTOCOL_VERSION,"id":request_id,"method":method,"params":params or {}}
                _encode(frame)  # validate size before declaring the operation in flight
                if time.monotonic() >= deadline:
                    raise IPCError("timeout", "Local browser operation timed out.")
                dispatched = True
                _write_frame(self._handle,frame,deadline)
                reply = _read_frame(self._handle,deadline)
                if reply.get("v") != PROTOCOL_VERSION or reply.get("id") != request_id or not isinstance(reply.get("result"),dict):
                    raise IPCError("protocol_error", "The broker returned an invalid response.")
                return reply["result"]
            except IPCError as exc:
                self.close()
                ambiguous = dispatched and method in MUTATIONS
                return failure(exc.code, str(exc), ambiguous=ambiguous,
                    retryable=not ambiguous and exc.code in {"broker_unavailable","broker_busy","timeout","disconnected"})
            except (OSError, pywintypes.error):
                self.close()
                return failure("disconnected", "The local browser connection closed.", ambiguous=dispatched and method in MUTATIONS, retryable=not dispatched)
        finally:
            self._lock.release()

    def close(self):
        with self._lock:
            if self._handle is not None:
                try:
                    self._handle.Close()
                except Exception:
                    pass
                self._handle = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()
