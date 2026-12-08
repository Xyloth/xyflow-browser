"""Local owner settings for explicitly selected upload files.

This module never connects a browser or changes the connection enrollment. The
calling assistant still chooses an authorized file and destination. An enabled
selected-file policy lets the backend grant that exact file to its normal upload
handler; it is not a filesystem browsing or password-export API.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]
MODES = frozenset({"enrolled_roots", "selected_local_files", "disabled"})
POLICY_FIELDS = frozenset({"schema_version", "mode", "owner_reviewed", "revision", "updated_at"})
MAX_POLICY_BYTES = 4096
_REVISION = re.compile(r"[a-f0-9]{32}")
_RESERVED = re.compile(r"(?i)(?:CON|PRN|AUX|NUL|CLOCK\$|COM[1-9\u00b9\u00b2\u00b3]|LPT[1-9\u00b9\u00b2\u00b3])(?:\..*)?")


class UploadPolicyError(ValueError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code, self.message = code, message


def _error(code, message):
    raise UploadPolicyError(code, message)


def _local_absolute_path(value, *, setting=False):
    code = "UPLOAD_SETTINGS_INVALID" if setting else "UPLOAD_PATH_UNSUPPORTED"
    if not isinstance(value, (str, Path)):
        _error(code, "An explicit absolute local path is required.")
    text = str(value)
    if (not text or len(text) > 32767 or any(ord(c) < 32 for c in text)
            or text.startswith(("\\\\", "//", "\\??\\", "\\Device\\"))
            or re.match(r"(?i)^[a-z][a-z0-9+.-]*://", text)
            or text.lower().startswith("file:")):
        _error(code, "Use a normal absolute local file path, not a URL, network share or device path.")
    candidate = Path(text)
    if not candidate.is_absolute():
        _error(code, "An explicit absolute local path is required.")
    if os.name == "nt":
        if not re.match(r"^[A-Za-z]:[\\/]", text) or ":" in text[2:] or any(c in text for c in '*?<>|"'):
            _error(code, "Device paths, alternate streams and ambiguous Windows paths are unsupported.")
        parts = re.split(r"[\\/]", text[3:])
        if any(part and (part.endswith((".", " ")) or _RESERVED.fullmatch(part)) for part in parts):
            _error(code, "Device names and ambiguous Windows path components are unsupported.")
    return candidate


def policy_path(config):
    """Resolve one owner-controlled policy file, shared by enrolled workers."""
    if not isinstance(config, dict):
        _error("UPLOAD_SETTINGS_INVALID", "Upload settings require a valid local controller configuration.")
    if "upload_policy_path" in config:
        return _local_absolute_path(config["upload_policy_path"], setting=True).resolve()
    if config.get("mode") == "enrolled":
        base = _local_absolute_path(config.get("enrollment_path"), setting=True).resolve().parent
    else:
        base = _local_absolute_path(config.get("state_dir", ROOT / "state"), setting=True).resolve()
    return base / "upload-access.json"


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate key")
        result[key] = value
    return result


def _decode_policy(raw):
    try:
        value = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique_object)
        if (not isinstance(value, dict) or set(value) != POLICY_FIELDS
                or type(value.get("schema_version")) is not int or value["schema_version"] != 1
                or value.get("mode") not in MODES or value.get("owner_reviewed") is not True
                or not isinstance(value.get("revision"), str) or not _REVISION.fullmatch(value["revision"])
                or type(value.get("updated_at")) not in (int, float)
                or not math.isfinite(value["updated_at"]) or value["updated_at"] < 0):
            raise ValueError("Invalid shape")
        return value
    except (ValueError, TypeError, UnicodeError, RecursionError):
        _error("UPLOAD_SETTINGS_INVALID", "The owner upload settings are invalid. Open Upload settings to repair them.")


def _read_bytes(path):
    try:
        with Path(path).open("rb") as stream:
            raw = stream.read(MAX_POLICY_BYTES + 1)
    except FileNotFoundError:
        return None
    except OSError:
        _error("UPLOAD_SETTINGS_INVALID", "The owner upload settings could not be read.")
    if len(raw) > MAX_POLICY_BYTES:
        _error("UPLOAD_SETTINGS_INVALID", "The owner upload settings exceed the supported size.")
    return raw


def read_policy(path):
    """Bounded non-starting read; absence retains the existing folder policy."""
    raw = _read_bytes(_local_absolute_path(path, setting=True))
    if raw is None:
        return {"schema_version": 1, "mode": "enrolled_roots", "owner_reviewed": False,
                "revision": "legacy", "updated_at": None}
    return _decode_policy(raw)


def validate_selected_file(value):
    """Resolve an explicit local regular file without reading its contents."""
    candidate = _local_absolute_path(value)
    try:
        canonical = candidate.resolve(strict=True)
        _local_absolute_path(canonical)
        info = canonical.stat()
    except UploadPolicyError:
        raise
    except FileNotFoundError:
        _error("UPLOAD_FILE_UNAVAILABLE", "The selected upload file does not exist or is no longer available.")
    except (OSError, RuntimeError, ValueError):
        _error("UPLOAD_FILE_UNAVAILABLE", "The selected upload file could not be resolved or read.")
    if not stat.S_ISREG(info.st_mode):
        _error("UPLOAD_PATH_UNSUPPORTED", "Select a regular file, not a folder or special device.")
    return canonical


@contextmanager
def _writer_lock(path, timeout=5.0):
    """OS-released file lock; a crashed writer never leaves a stale lockout."""
    lock_path = path.with_name(path.name + ".lock")
    stream = lock_path.open("a+b")
    acquired = False
    try:
        if stream.seek(0, os.SEEK_END) == 0:
            stream.write(b"\0"); stream.flush()
        deadline = time.monotonic() + timeout
        while True:
            stream.seek(0)
            try:
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired = True
                break
            except OSError:
                if time.monotonic() >= deadline:
                    _error("UPLOAD_SETTINGS_BUSY", "Another owner setting change is in progress. Try again after it finishes.")
                time.sleep(.025)
        yield
    finally:
        if acquired:
            stream.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
        stream.close()


def _encode(value):
    return (json.dumps(value, sort_keys=True, indent=2, allow_nan=False) + "\n").encode("utf-8")


def _write_new(path, raw):
    with path.open("xb") as stream:
        stream.write(raw); stream.flush(); os.fsync(stream.fileno())


def _replace_policy(path, raw):
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        _write_new(temporary, raw)
        os.replace(temporary, path)
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass


def set_policy(path, mode, *, approved=False, expected_revision=None):
    """Apply an explicit owner's setting, preserving prior bytes and audit.

    Only the independent upload policy changes. A prepared audit record precedes
    the atomic replace, and an applied record follows it. A crash between them
    is diagnosed by comparing the current policy hash to the prepared record.
    """
    if approved is not True:
        _error("UPLOAD_OWNER_APPROVAL_REQUIRED", "Changing upload access requires the owner's explicit choice.")
    if not isinstance(mode, str) or mode not in MODES:
        _error("UPLOAD_SETTINGS_INVALID", "Choose selected local files, approved folders, or disabled uploads.")
    path = _local_absolute_path(path, setting=True).resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    with _writer_lock(path):
        previous_raw = _read_bytes(path)
        try:
            previous = read_policy(path)
        except UploadPolicyError:
            # An explicit owner setting can repair a malformed bounded policy;
            # its exact previous bytes are backed up before replacement.
            previous = {"revision": "invalid", "mode": None, "owner_reviewed": False}
        if expected_revision is not None and expected_revision != previous["revision"]:
            _error("UPLOAD_SETTINGS_CHANGED", "Upload settings changed since this panel opened. Refresh before saving.")
        if previous.get("owner_reviewed") is True and previous.get("mode") == mode:
            return {"ok": True, "changed": False, "policy": previous, "policy_path": str(path),
                    "connection_changed": False, "restart_requested": False, "audit_complete": True}
        record = {"schema_version": 1, "mode": mode, "owner_reviewed": True,
                  "revision": uuid.uuid4().hex, "updated_at": time.time()}
        raw = _encode(record)
        history = path.with_name(path.stem + ".history")
        history.mkdir(exist_ok=True)
        stem = history / record["revision"]
        if previous_raw is not None:
            _write_new(stem.with_suffix(".previous"), previous_raw)
        digest = hashlib.sha256(raw).hexdigest()
        event = {"schema_version": 1, "event": "owner_upload_setting_prepared", "revision": record["revision"],
                 "previous_revision": previous["revision"], "previous_mode": previous.get("mode"), "mode": mode,
                 "previous_sha256": hashlib.sha256(previous_raw).hexdigest() if previous_raw is not None else None,
                 "next_sha256": digest, "recorded_at": record["updated_at"],
                 "connection_changed": False, "restart_requested": False}
        _write_new(stem.with_suffix(".prepared.json"), _encode(event))
        try:
            _replace_policy(path, raw)
        except OSError:
            _error("UPLOAD_SETTINGS_SAVE_FAILED", "The upload setting was not replaced; the previous setting remains available.")
        audit_complete = True
        try:
            _write_new(stem.with_suffix(".applied.json"), _encode({
                "schema_version": 1, "event": "owner_upload_setting_applied", "revision": record["revision"],
                "policy_sha256": digest, "recorded_at": time.time()}))
        except OSError:
            audit_complete = False
        return {"ok": True, "changed": True, "policy": record, "policy_path": str(path),
                "connection_changed": False, "restart_requested": False, "audit_complete": audit_complete}


def load_owner_config(path):
    try:
        with Path(path).open("rb") as stream:
            raw = stream.read(16385)
        if len(raw) > 16384:
            raise ValueError()
        value = json.loads(raw, object_pairs_hook=_unique_object)
        if not isinstance(value, dict):
            raise ValueError()
        policy_path(value)
        return value
    except (OSError, ValueError, TypeError, RecursionError):
        _error("UPLOAD_SETTINGS_INVALID", "A readable local controller configuration is required.")


def show_gui(config_path, *, parent=None):
    import tkinter as tk
    from tkinter import ttk
    config = load_owner_config(config_path)
    path = policy_path(config)
    window = tk.Toplevel(parent) if parent is not None else tk.Tk()
    window.title("XyFlow Upload settings")
    window.geometry("670x350")
    window.minsize(560, 320)
    frame = ttk.Frame(window, padding=22); frame.pack(fill="both", expand=True)
    ttk.Label(frame, text="Upload access", font=("Segoe UI", 18, "bold")).pack(anchor="w")
    ttk.Label(frame, text="Choose how XyFlow handles the files you ask it to upload.", wraplength=610).pack(anchor="w", pady=(6, 14))
    selected, message = tk.StringVar(), tk.StringVar()
    current_revision = [None]
    choices = (("selected_local_files", "Files explicitly selected for upload (any local folder)"),
               ("enrolled_roots", "Only folders approved in the connection setup"),
               ("disabled", "Disable uploads"))
    for mode, label in choices:
        ttk.Radiobutton(frame, text=label, value=mode, variable=selected).pack(anchor="w", pady=5)
    ttk.Label(frame, text="A task still selects an exact file and the web upload control. This setting does not submit a form, read passwords, or restart Chrome.", wraplength=610).pack(anchor="w", pady=(12, 8))
    def refresh():
        try:
            record = read_policy(path)
            current_revision[0] = record["revision"]
            selected.set(record["mode"])
            message.set("No separate upload setting yet. Existing approved-folder rules apply." if record["revision"] == "legacy" else "Current owner setting loaded.")
        except UploadPolicyError as error:
            current_revision[0] = "invalid"
            selected.set("enrolled_roots")
            message.set(error.message)
    def save():
        try:
            result = set_policy(path, selected.get(), approved=True, expected_revision=current_revision[0])
            current_revision[0] = result["policy"]["revision"]
            message.set("Saved. The next upload uses this setting; Chrome stays open." if result["audit_complete"] else "Saved. The prepared audit is available; the completion record could not be written.")
        except (UploadPolicyError, OSError) as error:
            message.set(error.message if isinstance(error, UploadPolicyError) else "The setting could not be saved. No browser connection was changed.")
    buttons = ttk.Frame(frame); buttons.pack(anchor="w", pady=(8, 8))
    ttk.Button(buttons, text="Save upload setting", command=save).pack(side="left", padx=(0, 8))
    ttk.Button(buttons, text="Refresh", command=refresh).pack(side="left")
    ttk.Label(frame, textvariable=message, wraplength=610).pack(anchor="w")
    refresh()
    if parent is None:
        window.mainloop()
    return window


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("status", "set", "gui"))
    parser.add_argument("--config", type=Path, default=ROOT / "state" / "enrollment" / "broker.json")
    parser.add_argument("--mode", choices=sorted(MODES))
    parser.add_argument("--approve-owner-change", action="store_true")
    args = parser.parse_args(argv)
    try:
        config = load_owner_config(args.config)
        path = policy_path(config)
        if args.command == "gui":
            show_gui(args.config)
            return 0
        if args.command == "set":
            if args.mode is None:
                parser.error("set requires --mode")
            result = set_policy(path, args.mode, approved=args.approve_owner_change)
        else:
            result = {"ok": True, "policy": read_policy(path), "policy_path": str(path),
                      "connection_changed": False, "restart_requested": False}
        print(json.dumps(result, sort_keys=True))
        return 0
    except (UploadPolicyError, OSError) as error:
        code = error.code if isinstance(error, UploadPolicyError) else "UPLOAD_SETTINGS_SAVE_FAILED"
        print(json.dumps({"ok": False, "code": code, "connection_changed": False, "restart_requested": False}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
