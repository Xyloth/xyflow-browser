"""Offline migration fixtures; no production state, process control or browser."""
import copy
from datetime import datetime
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from browser_workstation.core import Controller
from browser_workstation.legacy_gate_migration import (
    MigrationRejected, apply_pending_migrations, inspect_migration_candidate, prepare_migration,
)
from tests.test_core import FakeBackend


class LegacyGateMigrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        core = Controller(FakeBackend(), self.root)
        core._db.execute("INSERT INTO actions(request_id,client_id,operation,page_id,state,created,updated,target_id) "
                         "VALUES('private-action','private-owner','click',1,'unknown',1,2,?)", ("a" * 64,))
        core.close()
        self.connection = sqlite3.connect(self.root / "pool.sqlite", isolation_level=None)
        self.addCleanup(self.connection.close)
        self.connection.executescript("""
            CREATE TABLE lanes(id TEXT PRIMARY KEY,created REAL NOT NULL);
            CREATE TABLE gates(worker TEXT PRIMARY KEY,code TEXT NOT NULL,provenance_json TEXT);
            CREATE TABLE requests(request_id TEXT PRIMARY KEY,actor TEXT,worker TEXT,operation TEXT,state TEXT);
            CREATE TABLE gate_events(id TEXT PRIMARY KEY,worker TEXT,kind TEXT,code TEXT,evidence_json TEXT,created REAL);
            INSERT INTO lanes VALUES('primary',1);
            INSERT INTO gates VALUES('primary','CONSENT_REQUIRED',NULL);
            INSERT INTO requests VALUES('private-action','private-owner','primary','click','unknown');
        """)
        self.now = datetime.fromisoformat("2026-12-02T18:00:00+00:00").timestamp()
        self.proof = {"schema_version": 1, "worker_id": "primary", "old_backend_epoch": "old-backend-1",
            "diagnostic_observed_at": "2026-12-02T17:59:40Z",
            "connection": {"browser_connection": "reconnect_required",
                "connection_gate": {"state": "failed", "fresh": True, "attempt_count": 1,
                    "deferred_for_pending_handler": False, "failure": {"subtype": "endpoint_unavailable",
                        "phase": "connection_attempt", "timestamp": "2026-12-02T17:59:00.500Z",
                        "event_id": "11111111-1111-1111-1111-111111111111"}},
                "read_recovery": {"state": "ready", "pending_read_count": 0, "outstanding_request_count": 0,
                    "active_caller_count": 0, "unsettled_dispatch_count": 0, "pending_approval_possible": False,
                    "late_terminal_notice_pending": False, "last_late_code": None}},
            "helper_exit": {"pid": 100, "parent_pid": 50, "created_at": "2026-12-02T17:00:00Z",
                "command_sha256": "a" * 64, "executable_path_sha256": "b" * 64,
                "before_alive_verified": True, "exit_verified": True, "exit_observed_at": "2026-12-02T17:59:50Z"},
            "chrome_exit": {"authorization": "explicit_user_restart", "pid": 101,
                "created_at": "2026-12-02T17:00:00Z", "exit_verified": True,
                "exit_window_start": "2026-12-02T17:59:00.200Z", "exit_window_end": "2026-12-02T17:59:00.800Z"}}

    def stage(self, proof=None):
        return prepare_migration(self.root, "primary", proof or self.proof, now=self.now)

    def apply(self, now=None):
        return apply_pending_migrations(self.root, self.connection, now=self.now + 1 if now is None else now)

    def actions(self):
        connection = sqlite3.connect(self.root / "actions.sqlite")
        try:
            return list(connection.execute("SELECT * FROM actions ORDER BY request_id"))
        finally:
            connection.close()

    def gate(self):
        return self.connection.execute("SELECT worker,code,provenance_json FROM gates").fetchall()

    def test_valid_receipt_retires_only_marker_with_atomic_audit_and_preserves_unknown(self):
        before = self.actions()
        staged = self.stage()
        self.assertEqual(self.gate(), [("primary", "CONSENT_REQUIRED", None)])
        self.assertEqual(staged["expires_at"], self.now + 600)
        ticket = json.loads(Path(staged["path"]).read_text())
        self.assertNotIn("private-action", json.dumps(ticket))
        self.assertNotIn("private-owner", json.dumps(ticket))
        self.assertEqual(ticket["record_counts"], {"actions": 1, "requests": 1, "connection_repairs": 0})
        result = self.apply()
        self.assertEqual(result["applied"], 1, result)
        self.assertEqual(result["rejected"], [])
        self.assertFalse(result["consent_granted"])
        self.assertFalse(result["browser_started"])
        self.assertEqual(self.gate(), [])
        self.assertEqual(self.actions(), before)
        audit = self.connection.execute("SELECT kind,evidence_json FROM gate_events").fetchone()
        self.assertEqual(audit[0], "legacy_consent_retired")
        self.assertTrue(json.loads(audit[1])["actions_preserved"])
        self.assertFalse(json.loads(audit[1])["connection_authorized"])
        self.assertTrue(Path(staged["path"]).is_file())

    def test_duplicate_consumption_never_clears_a_later_gate(self):
        self.stage()
        self.assertEqual(self.apply()["applied"], 1)
        self.connection.execute("INSERT INTO gates VALUES('primary','CONSENT_REQUIRED',NULL)")
        repeated = self.apply(now=self.now + 1000)
        self.assertEqual(repeated["already_consumed"], 1)
        self.assertEqual(repeated["applied"], 0)
        self.assertEqual(len(self.gate()), 1)

    def test_missing_receipts_are_noop(self):
        self.assertEqual(self.apply()["applied"], 0)
        self.assertEqual(len(self.gate()), 1)

    def test_static_inspection_accepts_unknown_actions_without_staging_or_logical_database_writes(self):
        before = self.actions()
        files_before = set(path.name for path in self.root.iterdir())
        pool_before = list(self.connection.iterdump())
        result = inspect_migration_candidate(self.root, "primary")
        self.assertTrue(result["eligible"])
        self.assertTrue(result["read_only"])
        self.assertEqual(result["record_counts"]["actions"], 1)
        self.assertEqual(len(result["binding_sha256"]), 64)
        self.assertLessEqual(set(path.name for path in self.root.iterdir()) - files_before,
                             {"actions.sqlite-wal", "actions.sqlite-shm", "pool.sqlite-wal", "pool.sqlite-shm"})
        self.assertFalse((self.root / "legacy-gate-migrations").exists())
        self.assertEqual(list(self.connection.iterdump()), pool_before)
        self.assertEqual(self.actions(), before)

    def test_static_inspection_rejects_missing_protected_or_active_candidate(self):
        self.connection.execute("DELETE FROM gates")
        with self.assertRaisesRegex(MigrationRejected, "NOT_LEGACY_CONSENT_GATE"):
            inspect_migration_candidate(self.root, "primary")
        self.connection.execute("INSERT INTO gates VALUES('primary','POLICY_DENIED',NULL)")
        with self.assertRaisesRegex(MigrationRejected, "NOT_LEGACY_CONSENT_GATE"):
            inspect_migration_candidate(self.root, "primary")
        self.connection.execute("UPDATE gates SET code='CONSENT_REQUIRED'")
        self.connection.execute("UPDATE requests SET state='in_flight'")
        with self.assertRaisesRegex(MigrationRejected, "ACTIVE_JOURNAL_RECORD"):
            inspect_migration_candidate(self.root, "primary")
        self.assertFalse((self.root / "legacy-gate-migrations").exists())

    def test_pending_denied_authentication_and_generic_failed_proofs_are_rejected(self):
        changes = [("state", "pending"), ("state", "denied"), ("fresh", False),
                   ("deferred_for_pending_handler", True), ("attempt_count", 0), ("attempt", {"settled": True})]
        for key, value in changes:
            with self.subTest(field=key, value=value):
                proof = copy.deepcopy(self.proof)
                proof["connection"]["connection_gate"][key] = value
                with self.assertRaises(MigrationRejected):
                    self.stage(proof)
        for subtype in ("explicit_denial", "authentication_required", "consent_required", "dialog_open",
                        "connection_failed", "connection_timeout"):
            with self.subTest(subtype=subtype):
                proof = copy.deepcopy(self.proof)
                proof["connection"]["connection_gate"]["failure"]["subtype"] = subtype
                with self.assertRaises(MigrationRejected):
                    self.stage(proof)

    def test_active_or_uncertain_handlers_and_late_protected_notice_reject(self):
        for key in ("pending_read_count", "outstanding_request_count", "active_caller_count", "unsettled_dispatch_count"):
            with self.subTest(counter=key):
                proof = copy.deepcopy(self.proof)
                proof["connection"]["read_recovery"][key] = 1
                with self.assertRaises(MigrationRejected):
                    self.stage(proof)
        for key, value in (("pending_approval_possible", True), ("late_terminal_notice_pending", True),
                           ("last_late_code", "ACCESS_DENIED"), ("state", "fatal")):
            with self.subTest(field=key):
                proof = copy.deepcopy(self.proof)
                proof["connection"]["read_recovery"][key] = value
                with self.assertRaises(MigrationRejected):
                    self.stage(proof)

    def test_freshness_and_exact_failure_exit_correlation_are_required(self):
        changes = [("diagnostic_observed_at", "2026-12-02T17:00:00Z"),
                   ("diagnostic_observed_at", "2026-12-02T18:00:01Z")]
        for key, value in changes:
            proof = copy.deepcopy(self.proof)
            proof[key] = value
            with self.assertRaises(MigrationRejected):
                self.stage(proof)
        for field, value in (("exit_window_end", "2026-12-02T17:59:00.300Z"),
                             ("exit_window_start", "2026-12-02T17:58:00Z"),
                             ("created_at", "2026-12-02T18:00:00Z"),
                             ("authorization", "inferred_restart"), ("exit_verified", False)):
            with self.subTest(field=field):
                proof = copy.deepcopy(self.proof)
                proof["chrome_exit"][field] = value
                with self.assertRaises(MigrationRejected):
                    self.stage(proof)

    def test_exact_helper_exit_and_fingerprint_are_required(self):
        for field, value in (("exit_verified", False), ("before_alive_verified", False),
                             ("pid", 0), ("parent_pid", True), ("command_sha256", "unknown"),
                             ("executable_path_sha256", "C:/private"),
                             ("exit_observed_at", "2026-12-02T17:59:00Z")):
            with self.subTest(field=field):
                proof = copy.deepcopy(self.proof)
                proof["helper_exit"][field] = value
                with self.assertRaises(MigrationRejected):
                    self.stage(proof)

    def test_private_extraneous_proof_fields_are_not_stored(self):
        self.proof["connection"]["private"] = "PRIVATE_URL"
        self.proof["helper_exit"]["command"] = "PRIVATE_COMMAND"
        result = self.stage()
        self.assertNotIn("PRIVATE", Path(result["path"]).read_text())

    def test_expired_future_and_modified_ttl_receipts_do_not_clear(self):
        staged = self.stage()
        self.assertEqual(self.apply(now=self.now + 601)["applied"], 0)
        self.assertEqual(self.apply(now=self.now - 1)["applied"], 0)
        ticket = json.loads(Path(staged["path"]).read_text())
        ticket["expires_at"] += 1
        Path(staged["path"]).write_text(json.dumps(ticket))
        self.assertEqual(self.apply()["applied"], 0)
        self.assertEqual(len(self.gate()), 1)

    def test_changed_action_or_routing_row_rejects_consumption(self):
        self.stage()
        self.connection.execute("UPDATE requests SET actor='different-owner'")
        result = self.apply()
        self.assertEqual(result["rejected"][0]["reason"], "JOURNALS_CHANGED")
        self.connection.execute("UPDATE requests SET actor='private-owner'")
        actions = sqlite3.connect(self.root / "actions.sqlite")
        try:
            actions.execute("UPDATE actions SET reconciliation='new_evidence'")
            actions.commit()
        finally:
            actions.close()
        result = self.apply()
        self.assertEqual(result["rejected"][0]["reason"], "JOURNALS_CHANGED")
        self.assertEqual(len(self.gate()), 1)

    def test_other_stop_codes_and_modern_provenance_cannot_be_migrated(self):
        for code in ("ACCESS_DENIED", "AUTHENTICATION_REQUIRED", "POLICY_DENIED", "DIALOG_OPEN"):
            self.connection.execute("UPDATE gates SET code=?", (code,))
            with self.assertRaises(MigrationRejected):
                self.stage()
        self.connection.execute("UPDATE gates SET code='CONSENT_REQUIRED',provenance_json='{}'")
        with self.assertRaises(MigrationRejected):
            self.stage()

    def test_gate_changed_after_staging_preserves_new_protection(self):
        self.stage()
        self.connection.execute("UPDATE gates SET code='ACCESS_DENIED'")
        self.assertEqual(self.apply()["applied"], 0)
        self.assertEqual(self.gate()[0][1], "ACCESS_DENIED")

    def test_active_action_record_is_not_migrated_through_restart_normalization(self):
        self.connection.execute("UPDATE requests SET state='prepared'")
        with self.assertRaisesRegex(MigrationRejected, "ACTIVE_JOURNAL_RECORD"):
            self.stage()

    def test_audit_failure_rolls_back_gate_deletion_and_consumption(self):
        self.stage()
        self.connection.execute("CREATE TRIGGER reject_audit BEFORE INSERT ON gate_events BEGIN SELECT RAISE(ABORT,'fixture'); END")
        before = self.actions()
        result = self.apply()
        self.assertEqual(result["applied"], 0)
        self.assertEqual(len(self.gate()), 1)
        self.assertEqual(self.connection.execute("SELECT COUNT(*) FROM legacy_gate_migration_receipts").fetchone()[0], 0)
        self.assertEqual(self.actions(), before)
        self.connection.execute("DROP TRIGGER reject_audit")
        self.assertEqual(self.apply()["applied"], 1)

    def test_named_worker_paths_remain_inside_state(self):
        with self.assertRaisesRegex(MigrationRejected, "INVALID_WORKER"):
            prepare_migration(self.root, "../outside", self.proof, now=self.now)

    def test_legacy_two_column_gate_schema_stages_and_new_schema_consumes(self):
        self.connection.executescript("ALTER TABLE gates RENAME TO old_gates; CREATE TABLE gates(worker TEXT PRIMARY KEY,code TEXT); "
                                     "INSERT INTO gates SELECT worker,code FROM old_gates; DROP TABLE old_gates;")
        self.stage()
        self.connection.execute("ALTER TABLE gates ADD COLUMN provenance_json TEXT")
        self.assertEqual(self.apply()["applied"], 1)


if __name__ == "__main__":
    unittest.main()
