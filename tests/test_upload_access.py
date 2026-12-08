"""Owner settings and local path tests; no enrolled browser or live settings."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from browser_workstation import upload_access as access

ROOT = Path(__file__).resolve().parents[1]


class UploadAccessTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        self.policy = self.root / "owner" / "upload-access.json"

    def tearDown(self):
        self.temp.cleanup()

    def assert_code(self, code, fn):
        with self.assertRaises(access.UploadPolicyError) as caught:
            fn()
        self.assertEqual(caught.exception.code, code)
        return caught.exception

    def write_raw(self, raw):
        self.policy.parent.mkdir(parents=True, exist_ok=True)
        self.policy.write_bytes(raw)

    def test_missing_setting_preserves_legacy_policy_without_creating_anything(self):
        before = list(self.root.iterdir())
        result = access.read_policy(self.policy)
        self.assertEqual(result["mode"], "enrolled_roots")
        self.assertFalse(result["owner_reviewed"])
        self.assertEqual(result["revision"], "legacy")
        self.assertEqual(list(self.root.iterdir()), before)

    def test_explicit_approval_required_before_creating_setting_directory(self):
        for approved in (False, None, 1, "yes"):
            self.assert_code("UPLOAD_OWNER_APPROVAL_REQUIRED", lambda: access.set_policy(
                self.policy, "selected_local_files", approved=approved))
        self.assertFalse(self.policy.parent.exists())

    def test_owner_can_choose_any_folder_without_changing_connection_receipt(self):
        self.policy.parent.mkdir()
        receipt = self.policy.parent / "enrollment.json"
        config = self.policy.parent / "broker.json"
        receipt.write_text('{"fixture":"original browser enrollment"}')
        config.write_text(json.dumps({"mode": "enrolled", "enrollment_path": str(receipt), "allowed_file_roots": []}))
        before = {path: path.read_bytes() for path in (receipt, config)}
        result = access.set_policy(self.policy, "selected_local_files", approved=True)
        self.assertTrue(result["changed"])
        self.assertFalse(result["connection_changed"])
        self.assertFalse(result["restart_requested"])
        self.assertEqual(access.read_policy(self.policy)["mode"], "selected_local_files")
        self.assertEqual({path: path.read_bytes() for path in before}, before)

    def test_changes_preserve_previous_bytes_and_both_audit_phases(self):
        first = access.set_policy(self.policy, "selected_local_files", approved=True)
        previous = self.policy.read_bytes()
        second = access.set_policy(self.policy, "disabled", approved=True,
                                   expected_revision=first["policy"]["revision"])
        stem = self.policy.with_name("upload-access.history") / second["policy"]["revision"]
        self.assertEqual(stem.with_suffix(".previous").read_bytes(), previous)
        prepared = json.loads(stem.with_suffix(".prepared.json").read_bytes())
        applied = json.loads(stem.with_suffix(".applied.json").read_bytes())
        self.assertEqual(prepared["previous_sha256"], hashlib.sha256(previous).hexdigest())
        self.assertEqual(prepared["next_sha256"], hashlib.sha256(self.policy.read_bytes()).hexdigest())
        self.assertEqual(applied["policy_sha256"], prepared["next_sha256"])
        self.assertEqual(access.read_policy(self.policy)["mode"], "disabled")

    def test_same_setting_is_idempotent_and_creates_no_extra_audit(self):
        access.set_policy(self.policy, "selected_local_files", approved=True)
        before = {p.relative_to(self.root): p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        result = access.set_policy(self.policy, "selected_local_files", approved=True)
        self.assertFalse(result["changed"])
        self.assertEqual({p.relative_to(self.root): p.read_bytes() for p in self.root.rglob("*") if p.is_file()}, before)

    def test_stale_panel_revision_does_not_overwrite_newer_owner_choice(self):
        first = access.set_policy(self.policy, "selected_local_files", approved=True)
        access.set_policy(self.policy, "disabled", approved=True)
        before = self.policy.read_bytes()
        self.assert_code("UPLOAD_SETTINGS_CHANGED", lambda: access.set_policy(self.policy, "enrolled_roots",
            approved=True, expected_revision=first["policy"]["revision"]))
        self.assertEqual(self.policy.read_bytes(), before)

    def test_atomic_replace_failure_preserves_existing_setting(self):
        access.set_policy(self.policy, "selected_local_files", approved=True)
        before = self.policy.read_bytes()
        with patch.object(access.os, "replace", side_effect=OSError("fixture disk full")):
            self.assert_code("UPLOAD_SETTINGS_SAVE_FAILED", lambda: access.set_policy(self.policy, "disabled", approved=True))
        self.assertEqual(self.policy.read_bytes(), before)
        self.assertEqual(list(self.policy.parent.glob("*.tmp")), [])

    def test_completion_audit_failure_reports_applied_setting_honestly(self):
        original = access._write_new
        def fail_completion(path, raw):
            if path.name.endswith(".applied.json"):
                raise OSError("fixture audit failure")
            return original(path, raw)
        with patch.object(access, "_write_new", side_effect=fail_completion):
            result = access.set_policy(self.policy, "selected_local_files", approved=True)
        self.assertTrue(result["ok"])
        self.assertFalse(result["audit_complete"])
        self.assertEqual(access.read_policy(self.policy)["mode"], "selected_local_files")

    def test_owner_can_repair_bounded_malformed_policy_with_exact_backup(self):
        invalid = b'{"mode":"selected_local_files","extra":"fixture private text"}'
        self.write_raw(invalid)
        self.assert_code("UPLOAD_SETTINGS_INVALID", lambda: access.read_policy(self.policy))
        result = access.set_policy(self.policy, "disabled", approved=True, expected_revision="invalid")
        backup = self.policy.with_name("upload-access.history") / (result["policy"]["revision"] + ".previous")
        self.assertEqual(backup.read_bytes(), invalid)
        self.assertEqual(access.read_policy(self.policy)["mode"], "disabled")

    def test_invalid_policy_shapes_and_duplicates_are_rejected(self):
        valid = {"schema_version": 1, "mode": "selected_local_files", "owner_reviewed": True,
                 "revision": "a" * 32, "updated_at": 123.5}
        candidates = [None, [], True, {**valid, "schema_version": True}, {**valid, "mode": []},
            {**valid, "mode": "anywhere"}, {**valid, "owner_reviewed": 1}, {**valid, "revision": "secret"},
            {**valid, "updated_at": True}, {**valid, "updated_at": float("nan")},
            {**valid, "updated_at": -1}, {**valid, "extra": "fixture"},
            {key: value for key, value in valid.items() if key != "owner_reviewed"}]
        for candidate in candidates:
            with self.subTest(candidate_type=type(candidate).__name__):
                self.write_raw(json.dumps(candidate).encode())
                self.assert_code("UPLOAD_SETTINGS_INVALID", lambda: access.read_policy(self.policy))
        self.write_raw(json.dumps(valid)[:-1].encode() + b',"mode":"disabled"}')
        self.assert_code("UPLOAD_SETTINGS_INVALID", lambda: access.read_policy(self.policy))

    def test_oversize_policy_is_not_read_or_overwritten(self):
        raw = b"x" * (access.MAX_POLICY_BYTES + 1)
        self.write_raw(raw)
        self.assert_code("UPLOAD_SETTINGS_INVALID", lambda: access.read_policy(self.policy))
        self.assert_code("UPLOAD_SETTINGS_INVALID", lambda: access.set_policy(self.policy, "disabled", approved=True))
        self.assertEqual(self.policy.read_bytes(), raw)

    def test_policy_location_is_shared_by_enrolled_workers(self):
        receipt = self.root / "enrollment.json"
        primary = {"mode": "enrolled", "enrollment_path": str(receipt), "state_dir": str(self.root / "primary")}
        worker = {**primary, "state_dir": str(self.root / "pool-workers" / "worker-one")}
        self.assertEqual(access.policy_path(primary), access.policy_path(worker))
        self.assertEqual(access.policy_path(primary), self.root / "upload-access.json")
        self.assertEqual(access.policy_path({**primary, "upload_policy_path": str(self.policy)}), self.policy)

    def test_relative_or_network_policy_locations_are_not_accepted(self):
        for bad in ("relative.json", r"\\server\share\owner.json", "file:///tmp/owner.json", 123, None):
            self.assert_code("UPLOAD_SETTINGS_INVALID", lambda: access.policy_path({"upload_policy_path": bad}))

    def test_normal_files_in_different_folders_and_extensions_are_accepted(self):
        for name, payload in (("first folder/receipt.jpg", b"jpg fixture"), ("second/receipt.pdf", b"pdf fixture"),
                              ("third/Unicode é 水.txt", b""), ("fourth/no-extension", b"fixture")):
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True); path.write_bytes(payload)
            self.assertEqual(access.validate_selected_file(str(path)), path.resolve())
            self.assertEqual(path.read_bytes(), payload)

    def test_directory_and_missing_file_have_different_explanations(self):
        self.assert_code("UPLOAD_PATH_UNSUPPORTED", lambda: access.validate_selected_file(self.root))
        self.assert_code("UPLOAD_FILE_UNAVAILABLE", lambda: access.validate_selected_file(self.root / "missing.jpg"))

    def test_nonlocal_and_ambiguous_paths_rejected_before_filesystem_read(self):
        paths = ["relative.jpg", "https://example.invalid/receipt.jpg", "file:///receipt.jpg", "",
                 r"\\server\share\receipt.jpg", r"\\?\C:\receipt.jpg", r"\\.\pipe\fixture", "C:receipt.jpg", "bad\x00file"]
        if os.name == "nt":
            paths += [r"C:\receipt.jpg:secret", r"C:\NUL", r"C:\COM1.txt", r"C:\folder.\a.jpg", r"C:\bad?\a.jpg"]
        with patch.object(Path, "stat", side_effect=AssertionError("must reject syntax before stat")):
            for path in paths:
                with self.subTest(path_kind=paths.index(path)):
                    self.assert_code("UPLOAD_PATH_UNSUPPORTED", lambda: access.validate_selected_file(path))

    @unittest.skipUnless(os.name == "nt", "Windows local reparse target classification")
    def test_canonical_network_target_cannot_masquerade_as_local_file(self):
        source = self.root / "receipt.jpg"
        source.write_bytes(b"fixture")
        with patch.object(Path, "resolve", return_value=Path(r"\\server\share\receipt.jpg")):
            self.assert_code("UPLOAD_PATH_UNSUPPORTED", lambda: access.validate_selected_file(source))

    def test_cli_requires_explicit_owner_change_and_status_never_changes_enrollment(self):
        config = self.root / "broker.json"
        config.write_text(json.dumps({"mode": "test", "state_dir": str(self.root / "state"),
                                     "upload_policy_path": str(self.policy)}))
        command = [sys.executable, "-m", "browser_workstation.upload_access"]
        denied = subprocess.run(command + ["set", "--config", str(config), "--mode", "selected_local_files"],
                                cwd=ROOT, capture_output=True, text=True, timeout=10)
        self.assertEqual(denied.returncode, 2)
        self.assertEqual(json.loads(denied.stdout)["code"], "UPLOAD_OWNER_APPROVAL_REQUIRED")
        self.assertFalse(self.policy.exists())
        selected = subprocess.run(command + ["set", "--config", str(config), "--mode", "selected_local_files", "--approve-owner-change"],
                                  cwd=ROOT, capture_output=True, text=True, timeout=10)
        self.assertEqual(selected.returncode, 0, selected.stderr)
        before = self.policy.read_bytes()
        status = subprocess.run(command + ["status", "--config", str(config)], cwd=ROOT, capture_output=True, text=True, timeout=10)
        self.assertEqual(status.returncode, 0, status.stderr)
        self.assertEqual(json.loads(status.stdout)["policy"]["mode"], "selected_local_files")
        self.assertEqual(self.policy.read_bytes(), before)

    def test_concurrent_owner_writers_have_one_success_for_same_revision(self):
        code = """import json,sys
from browser_workstation.upload_access import set_policy,UploadPolicyError
try:
 r=set_policy(sys.argv[1],'selected_local_files',approved=True,expected_revision='legacy')
 print(json.dumps({'ok':r['ok'],'changed':r['changed']}))
except UploadPolicyError as e:
 print(json.dumps({'ok':False,'code':e.code}))
"""
        workers = [subprocess.Popen([sys.executable, "-c", code, str(self.policy)], cwd=ROOT,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for _ in range(4)]
        results = []
        try:
            for worker in workers:
                out, err = worker.communicate(timeout=15)
                self.assertEqual(worker.returncode, 0, err)
                results.append(json.loads(out))
        finally:
            for worker in workers:
                if worker.poll() is None:
                    worker.kill(); worker.wait()
        self.assertEqual(sum(r["ok"] for r in results), 1, results)
        self.assertTrue(all(r["ok"] or r["code"] == "UPLOAD_SETTINGS_CHANGED" for r in results))
        history = self.policy.with_name("upload-access.history")
        self.assertEqual(len(list(history.glob("*.applied.json"))), 1)
        self.assertEqual(len(list(history.glob("*.prepared.json"))), 1)


if __name__ == "__main__":
    unittest.main()
