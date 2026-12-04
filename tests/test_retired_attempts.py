"""Offline metadata fixtures only: no Chrome, installation, or process control."""
from __future__ import annotations

import copy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
import uuid
from unittest.mock import patch

from browser_workstation.core import Controller
from browser_workstation.retired_attempts import (
    RetirementRejected, apply_retirement, inspect_retirement_candidate, load_retired_attempt,
    plan_retirement, read_operator_evidence, retired_connection, state_scope_sha256,
)
from tests.test_core import FakeBackend


NOW = datetime(2026, 12, 4, 5, 20, tzinfo=timezone.utc).timestamp()
WORKER = "lane-0123456789abcdef"
HELPER, ATTEMPT = "11111111-1111-4111-8111-111111111111", "22222222-2222-4222-8222-222222222222"


def utc(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat().replace("+00:00", "Z")


class ExitedProcesses:
    """Explicit OS-query fixture. Never used by the module's CLI."""
    def __init__(self):
        self.states = {}
        self.calls = []
        self.hook = None

    def check_exit(self, identity):
        self.calls.append(copy.deepcopy(identity))
        if self.hook:
            self.hook(identity)
        return self.states.get(identity["pid"], "exited")


def make_operator_records(root, worker_id=WORKER, helper_instance=HELPER, attempt_id=ATTEMPT, now=NOW):
    """Reusable public synthetic records matching the actual historical schemas."""
    root = Path(root)
    directory = root / "fixture-operator-evidence"
    directory.mkdir(exist_ok=True)
    cancel = {"action": "explicit_user_cancel_pending_connection_helper", "state": "helper_exit_verified",
        "time_utc": utc(now - 300), "completed_utc": utc(now - 299), "worker": worker_id,
        "pid": 101, "parent_pid": 100, "process_start_utc": utc(now - 900),
        "helper_instance": helper_instance, "attempt_id": attempt_id, "preflight_pending": True,
        "unsettled_requests": 0, "chrome_close_requested": False, "replacement_started": False,
        "consent_granted": False, "broker_marker_cleared": False, "helper_exit_verified": True}
    coordinator = {"schema": 1, "evidence_class": "operator_record_of_observed_tool_result",
        "scope": "process_identity_observed_before_authorized_termination", "recorded_utc": utc(now - 10),
        "observation_interval_start_utc": utc(now - 120), "observation_interval_end_utc": utc(now - 117),
        "state_scope_sha256": state_scope_sha256(root),
        "broker": {"pid": 100, "parent_pid": 90, "creation_time_utc": utc(now - 1000),
            "creation_match_verified_immediately_before_stop": True, "canonical_broker_command_match_verified": True,
            "executable_path": "C:\\fixture\\pythonw.exe", "owner_observed": False},
        "reader_drain_claimed": False, "consent_granted": False, "denial_reclassified": False,
        "historical_action_outcomes_changed": False}
    activation = {"old_broker_pid": 100, "old_processes_exit_verified": True, "updated_utc": utc(now - 117),
                  "state_reset": False, "gate_records_removed": False, "consent_granted": False}
    result = {}
    for key, value in (("cancellation_record", cancel), ("coordinator_record", coordinator), ("activation_record", activation)):
        path = directory / (key + ".json")
        path.write_text(json.dumps(value), encoding="utf-8")
        result[key] = path
    return result


class RetiredAttemptTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.worker_dir = self.root / "pool-workers" / WORKER
        for directory in (self.root, self.worker_dir):
            controller = Controller(FakeBackend(), directory)
            if directory == self.root:
                for number in (1, 2):
                    controller._db.execute("INSERT INTO actions(request_id,client_id,operation,page_id,state,error_code,created,updated) "
                                           "VALUES(?, 'actor-a','click',1,'unknown','TRANSPORT_TIMEOUT',1,2)", (f"unknown-{number}",))
            else:
                controller._db.execute("INSERT INTO actions(request_id,client_id,operation,page_id,state,created,updated) "
                                       "VALUES('completed','actor-b','click',1,'succeeded',1,2)")
            controller.close()
        self.pool = sqlite3.connect(self.root / "pool.sqlite", isolation_level=None, check_same_thread=False)
        self.pool.row_factory = sqlite3.Row
        self.addCleanup(self.pool.close)
        self.pool.executescript("""
            CREATE TABLE lanes(id TEXT PRIMARY KEY,created REAL NOT NULL);
            CREATE TABLE gates(worker TEXT PRIMARY KEY,code TEXT NOT NULL,provenance_json TEXT);
            CREATE TABLE requests(request_id TEXT PRIMARY KEY,actor TEXT,worker TEXT,operation TEXT,state TEXT,reconciliation TEXT,result_json TEXT);
            CREATE TABLE gate_events(id TEXT PRIMARY KEY,worker TEXT,kind TEXT,code TEXT,evidence_json TEXT,created REAL);
            INSERT INTO lanes VALUES('primary',1);
            INSERT INTO gates VALUES('primary','ACCESS_DENIED',NULL);
            INSERT INTO requests VALUES('unknown-1','actor-a','primary','click','unknown',NULL,NULL);
            INSERT INTO requests VALUES('unknown-2','actor-a','primary','click','unknown',NULL,NULL);
        """)
        self.provenance = {"source": "observed_gate", "observed_at": NOW - 600, "backend_epoch": "epoch-old",
                           "helper_instance": HELPER.replace("-", ""), "attempt_id": ATTEMPT.replace("-", "")}
        self.pool.execute("INSERT INTO lanes VALUES(?,1)", (WORKER,))
        self.pool.execute("INSERT INTO gates VALUES(?,'CONSENT_REQUIRED',?)", (WORKER, json.dumps(self.provenance)))
        self.pool.execute("INSERT INTO requests VALUES('completed','actor-b',?,'click','succeeded',NULL,NULL)", (WORKER,))
        self.records = make_operator_records(self.root)
        self.processes = ExitedProcesses()

    def plan(self):
        return plan_retirement(self.root, WORKER, **self.records, now=NOW, process_validator=self.processes)

    def apply(self, plan, request="retirement-one", now=NOW + 1):
        return apply_retirement(self.root, plan["plan_id"], request, expected_plan_sha256=plan["plan_sha256"],
                                now=now, process_validator=self.processes)

    def edit_record(self, key, update):
        record = json.loads(self.records[key].read_text())
        update(record)
        self.records[key].write_text(json.dumps(record))

    def dump(self, path, table):
        db = sqlite3.connect(path)
        try:
            return list(db.execute(f"SELECT * FROM {table} ORDER BY rowid"))
        finally:
            db.close()

    def protected_rows(self):
        return {"requests": self.dump(self.root / "pool.sqlite", "requests"),
                "primary_actions": self.dump(self.root / "actions.sqlite", "actions"),
                "candidate_actions": self.dump(self.worker_dir / "actions.sqlite", "actions")}

    def test_exact_two_gate_incident_preserves_unknowns_and_separate_denial(self):
        original = self.protected_rows()
        inspection = inspect_retirement_candidate(self.root, WORKER)
        self.assertTrue(inspection["read_only"])
        self.assertFalse(inspection["process_exit_verified"])
        self.assertEqual(inspection["remaining_blockers"], [{"worker_id": "primary", "code": "ACCESS_DENIED"}])
        plan = self.plan()
        self.assertEqual(self.pool.execute("SELECT count(*) FROM gates").fetchone()[0], 2)
        receipt = self.apply(plan)
        self.assertEqual(receipt["state"], "retired_obsolete_requester")
        self.assertEqual(self.protected_rows(), original)
        self.assertEqual([tuple(row) for row in self.pool.execute("SELECT * FROM gates")], [("primary", "ACCESS_DENIED", None)])
        self.assertEqual(receipt["remaining_blockers"], inspection["remaining_blockers"])
        for key in ("reader_drain_proven", "late_result_fully_observed", "consent_granted", "historical_actions_reconciled", "replacement_started", "browser_close_requested"):
            self.assertIs(receipt[key], False)
        event = self.pool.execute("SELECT kind,evidence_json FROM gate_events").fetchone()
        self.assertEqual(event["kind"], "retired_obsolete_requester")
        self.assertEqual(json.loads(event["evidence_json"])["original_gate"]["provenance"], self.provenance)
        self.assertEqual(self.pool.execute("PRAGMA integrity_check").fetchone()[0], "ok")

    def test_read_only_inspection_does_not_create_retirement_tables(self):
        before = list(self.pool.iterdump())
        inspect_retirement_candidate(self.root, WORKER)
        self.assertEqual(list(self.pool.iterdump()), before)
        self.assertEqual(self.processes.calls, [])

    def test_original_local_records_are_preserved_and_not_replaced_by_normalized_proof(self):
        originals = {key: path.read_bytes() for key, path in self.records.items()}
        proof = read_operator_evidence(**self.records)
        self.assertFalse(proof["coordinator"]["owner_observed"])
        self.assertNotIn("executable_path", proof["coordinator"])
        self.apply(self.plan())
        self.assertEqual(originals, {key: path.read_bytes() for key, path in self.records.items()})

    def test_replayed_receipt_after_restart_never_removes_later_consent(self):
        plan = self.plan()
        receipt = self.apply(plan)
        self.pool.execute("INSERT INTO gates VALUES(?,'CONSENT_REQUIRED',?)", (WORKER, json.dumps({**self.provenance, "attempt_id": str(uuid.uuid4())})))
        self.processes.states[100] = "alive"
        replay = self.apply(plan, now=NOW + 5000)
        self.assertTrue(replay.pop("replayed_receipt"))
        self.assertEqual(replay, receipt)
        self.assertEqual(self.pool.execute("SELECT count(*) FROM gates").fetchone()[0], 2)
        self.assertEqual(self.pool.execute("SELECT count(*) FROM gate_events").fetchone()[0], 1)

    def test_receipt_is_immutable_and_tombstone_reads_after_connection_reopen(self):
        receipt = self.apply(self.plan())
        for sql in ("DELETE FROM retired_attempt_receipts", "UPDATE retired_attempt_receipts SET receipt_json='{}'"):
            with self.assertRaisesRegex(sqlite3.IntegrityError, "immutable_retirement_record"):
                self.pool.execute(sql)
        db = sqlite3.connect(self.root / "pool.sqlite")
        try:
            loaded = load_retired_attempt(db, WORKER)
            self.assertEqual(loaded, receipt)
            status = retired_connection(loaded)
            self.assertFalse(status["connection_gate"]["attempt"]["settled"])
            self.assertFalse(status["read_recovery"]["automatic_reconnect_allowed"])
            self.assertIsNone(load_retired_attempt(db, "primary"))
        finally:
            db.close()

    def test_conflicting_request_or_second_ticket_cannot_repeat_transition(self):
        plan = self.plan()
        self.apply(plan)
        with self.assertRaisesRegex(RetirementRejected, "RETIREMENT_REQUEST_CONFLICT"):
            self.apply(plan, request="different-request")
        with self.assertRaisesRegex(RetirementRejected, "PLAN_CHANGED"):
            self.apply({**plan, "plan_sha256": "0" * 64})

    def test_wrong_attempt_or_worker_scope_refuses_without_row_changes(self):
        for field, value, code in (("helper_instance", str(uuid.uuid4()), "ATTEMPT_IDENTITY_CHANGED"),
                                    ("attempt_id", str(uuid.uuid4()), "ATTEMPT_IDENTITY_CHANGED"),
                                    ("worker", "primary", "EVIDENCE_SCOPE_MISMATCH")):
            with self.subTest(field=field):
                self.records = make_operator_records(self.root)
                self.edit_record("cancellation_record", lambda row: row.update({field: value}))
                before = list(self.pool.iterdump())
                with self.assertRaisesRegex(RetirementRejected, code):
                    self.plan()
                self.assertEqual(list(self.pool.iterdump()), before)

    def test_changed_gate_or_journal_invalidates_prepared_plan(self):
        plan = self.plan()
        self.pool.execute("UPDATE requests SET result_json='{}' WHERE request_id='unknown-1'")
        with self.assertRaisesRegex(RetirementRejected, "SNAPSHOT_CHANGED"):
            self.apply(plan)
        self.assertEqual(self.pool.execute("SELECT count(*) FROM gates").fetchone()[0], 2)

    def test_backend_epoch_change_invalidates_plan(self):
        plan = self.plan()
        self.pool.execute("UPDATE gates SET provenance_json=? WHERE worker=?", (json.dumps({**self.provenance, "backend_epoch": "new-epoch"}), WORKER))
        with self.assertRaisesRegex(RetirementRejected, "SNAPSHOT_CHANGED"):
            self.apply(plan)

    def test_candidate_unknown_input_blocks_but_other_worker_unknowns_do_not(self):
        self.pool.execute("UPDATE requests SET state='unknown' WHERE worker=?", (WORKER,))
        with self.assertRaisesRegex(RetirementRejected, "CANDIDATE_UNRESOLVED_ACTION"):
            self.plan()
        self.pool.execute("UPDATE requests SET state='succeeded' WHERE worker=?", (WORKER,))
        db = sqlite3.connect(self.worker_dir / "actions.sqlite")
        try:
            db.execute("UPDATE actions SET state='unknown'"); db.commit()
        finally:
            db.close()
        with self.assertRaisesRegex(RetirementRejected, "CANDIDATE_UNRESOLVED_ACTION"):
            self.plan()

    def test_any_active_pool_record_refuses_cold_snapshot(self):
        self.pool.execute("UPDATE requests SET state='in_flight' WHERE request_id='unknown-1'")
        with self.assertRaisesRegex(RetirementRejected, "ACTIVE_JOURNAL_RECORD"):
            inspect_retirement_candidate(self.root, WORKER)

    def test_known_protected_candidate_failure_remains_blocked(self):
        db = sqlite3.connect(self.worker_dir / "actions.sqlite")
        try:
            db.execute("UPDATE actions SET error_code='ACCESS_DENIED'"); db.commit()
        finally:
            db.close()
        with self.assertRaisesRegex(RetirementRejected, "CANDIDATE_PROTECTED_EVIDENCE"):
            self.plan()

    def test_denied_legacy_or_malformed_gate_cannot_be_retired(self):
        for code, provenance in (("ACCESS_DENIED", json.dumps(self.provenance)), ("CONSENT_REQUIRED", None), ("CONSENT_REQUIRED", "{}")):
            with self.subTest(code=code, provenance=provenance):
                self.pool.execute("UPDATE gates SET code=?,provenance_json=? WHERE worker=?", (code, provenance, WORKER))
                with self.assertRaises(RetirementRejected):
                    self.plan()

    def test_original_coordinator_or_helper_live_reused_or_unverifiable_is_not_exit(self):
        for pid in (100, 101):
            for state, code in (("alive", "PROCESS_STILL_RUNNING"), ("identity_changed", "PROCESS_IDENTITY_CHANGED"), ("unknown", "PROCESS_STATE_UNVERIFIED")):
                with self.subTest(pid=pid, state=state):
                    self.processes.states = {pid: state}
                    with self.assertRaisesRegex(RetirementRejected, code):
                        self.plan()
        self.assertEqual(self.pool.execute("SELECT count(*) FROM gates").fetchone()[0], 2)

    def test_process_state_rechecked_at_apply_not_only_at_plan(self):
        plan = self.plan()
        self.processes.states[100] = "alive"
        with self.assertRaisesRegex(RetirementRejected, "PROCESS_STILL_RUNNING"):
            self.apply(plan)
        self.assertEqual(self.pool.execute("SELECT count(*) FROM gates").fetchone()[0], 2)

    def test_actual_controller_lock_blocks_even_if_operator_records_say_exited(self):
        controller = Controller(FakeBackend(), self.root)
        try:
            with self.assertRaisesRegex(RetirementRejected, "STATE_BUSY"):
                self.plan()
        finally:
            controller.close()

    def test_candidate_controller_lock_also_blocks_offline_inspection(self):
        controller = Controller(FakeBackend(), self.worker_dir)
        try:
            with self.assertRaisesRegex(RetirementRejected, "STATE_BUSY"):
                inspect_retirement_candidate(self.root, WORKER)
        finally:
            controller.close()

    def test_expired_or_clock_reversed_plan_cannot_apply(self):
        plan = self.plan()
        for now in (NOW - 1, NOW + 601):
            with self.subTest(now=now):
                with self.assertRaisesRegex(RetirementRejected, "PLAN_EXPIRED"):
                    self.apply(plan, now=now)

    def test_atomic_audit_failure_rolls_back_gate_and_receipt_then_safe_retry(self):
        plan = self.plan()
        before = self.protected_rows()
        self.pool.execute("CREATE TRIGGER reject_retirement BEFORE INSERT ON gate_events BEGIN SELECT RAISE(ABORT,'fixture'); END")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "fixture"):
            self.apply(plan)
        self.assertEqual(self.pool.execute("SELECT count(*) FROM gates").fetchone()[0], 2)
        self.assertEqual(self.pool.execute("SELECT count(*) FROM retired_attempt_receipts").fetchone()[0], 0)
        self.assertEqual(self.protected_rows(), before)
        self.pool.execute("DROP TRIGGER reject_retirement")
        self.assertEqual(self.apply(plan)["state"], "retired_obsolete_requester")

    def test_atomic_receipt_failure_rolls_back_audit_and_gate(self):
        plan = self.plan()
        self.pool.execute("CREATE TRIGGER reject_receipt BEFORE INSERT ON retired_attempt_receipts BEGIN SELECT RAISE(ABORT,'fixture'); END")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "fixture"):
            self.apply(plan)
        self.assertEqual(self.pool.execute("SELECT count(*) FROM gate_events").fetchone()[0], 0)
        self.assertEqual(self.pool.execute("SELECT count(*) FROM gates").fetchone()[0], 2)

    def test_two_concurrent_applies_have_one_commit_and_no_duplicate_effect(self):
        plan = self.plan()
        barrier = threading.Barrier(2)
        outcomes = []
        def run():
            barrier.wait()
            try:
                outcomes.append(self.apply(plan))
            except RetirementRejected as error:
                outcomes.append(error.code)
        threads = [threading.Thread(target=run) for _ in range(2)]
        for thread in threads: thread.start()
        for thread in threads: thread.join(5)
        self.assertFalse(any(thread.is_alive() for thread in threads))
        self.assertEqual(len(outcomes), 2)
        self.assertTrue(any(isinstance(result, dict) and result["ok"] for result in outcomes), outcomes)
        self.assertTrue(all(isinstance(result, dict) or result == "STATE_BUSY" for result in outcomes), outcomes)
        self.assertEqual(self.pool.execute("SELECT count(*) FROM retired_attempt_receipts").fetchone()[0], 1)
        self.assertTrue(self.apply(plan)["replayed_receipt"])

    def test_legacy_source_records_missing_process_binding_return_exact_dependency(self):
        self.edit_record("coordinator_record", lambda row: row.pop("observation_interval_start_utc"))
        with self.assertRaises(RetirementRejected) as caught:
            self.plan()
        self.assertEqual(caught.exception.code, "RETIREMENT_EVIDENCE_REQUIRED")
        self.assertIn("coordinator_observation_interval", caught.exception.missing)

    def test_malformed_exit_approval_booleans_and_claims_fail(self):
        cases = [("cancellation_record", lambda row: row.update(helper_exit_verified=False)),
                 ("cancellation_record", lambda row: row.update(unsettled_requests=True)),
                 ("coordinator_record", lambda row: row["broker"].update(creation_time_utc=utc(NOW))),
                 ("coordinator_record", lambda row: row.update(reader_drain_claimed=True)),
                 ("coordinator_record", lambda row: row.update(state_scope_sha256="0" * 64)),
                 ("activation_record", lambda row: row.update(old_broker_pid=999)),
                 ("activation_record", lambda row: row.update(old_processes_exit_verified=False))]
        for record, update in cases:
            with self.subTest(record=record):
                self.records = make_operator_records(self.root)
                self.edit_record(record, update)
                with self.assertRaises(RetirementRejected): self.plan()
        self.assertEqual(self.pool.execute("SELECT count(*) FROM gates").fetchone()[0], 2)

    def test_bare_remote_approved_json_is_not_operator_evidence(self):
        for path in self.records.values():
            path.write_text('{"approved":true,"pid":101}')
        with self.assertRaisesRegex(RetirementRejected, "RETIREMENT_EVIDENCE_REQUIRED"):
            self.plan()

    def test_receipt_tampering_and_fabricated_reader_drain_fail_loader(self):
        receipt = self.apply(self.plan())
        self.pool.execute("DROP TRIGGER retired_attempt_receipts_no_update")
        changed = {**receipt, "reader_drain_proven": True}
        raw = json.dumps(changed, sort_keys=True, separators=(",", ":"))
        self.pool.execute("UPDATE retired_attempt_receipts SET receipt_json=?,receipt_sha256=?", (raw, hashlib.sha256(raw.encode()).hexdigest()))
        with self.assertRaisesRegex(RetirementRejected, "INVALID_RETIREMENT_RECEIPT"):
            load_retired_attempt(self.pool, WORKER)

    def test_gate_observed_after_recorded_exit_cannot_bind_historical_helper(self):
        self.pool.execute("UPDATE gates SET provenance_json=? WHERE worker=?", (json.dumps({**self.provenance, "observed_at": NOW}), WORKER))
        with self.assertRaisesRegex(RetirementRejected, "GATE_GENERATION_UNPROVEN"):
            self.plan()

    def test_arbitrary_provenance_text_is_rejected_not_copied_to_receipt_or_output(self):
        for extra in ({"url": "https://private.invalid/secret"}, {"password": "fixture-private-value"},
                      {"source": "https://private.invalid/secret"}, {"failure_event_id": "fixture-private-value"}):
            with self.subTest(field=tuple(extra)):
                self.pool.execute("UPDATE gates SET provenance_json=? WHERE worker=?", (json.dumps({**self.provenance, **extra}), WORKER))
                with self.assertRaisesRegex(RetirementRejected, "INVALID_GATE_PROVENANCE") as caught:
                    self.plan()
                self.assertNotIn("private", str(caught.exception))
                self.assertEqual(self.pool.execute("SELECT count(*) FROM gate_events").fetchone()[0], 0)

    def test_seventh_fractional_creation_digit_is_preserved(self):
        from browser_workstation.retired_attempts import _ticks
        self.assertEqual(_ticks("2026-12-02T17:21:48.8172671Z") - _ticks("2026-12-02T17:21:48.8172670Z"), 1)

    def test_new_typed_provenance_is_preserved_but_raw_diagnostics_are_rejected(self):
        current = {**self.provenance, "operation": "list_pages", "incident_id": "a" * 24,
                   "diagnostics": {"phase": "transport", "reason": "response_deadline", "pending_read_count": 1}}
        self.pool.execute("UPDATE gates SET provenance_json=? WHERE worker=?", (json.dumps(current), WORKER))
        receipt = self.apply(self.plan())
        self.assertEqual(receipt["original_gate"]["provenance"], current)
        self.assertEqual(load_retired_attempt(self.pool, WORKER), receipt)
        for extra in ({"diagnostics": {"url": "https://private.invalid/secret"}}, {"incident_id": "raw-private-value"},
                      {"operation": "https://private.invalid/secret"}):
            with self.subTest(field=tuple(extra)):
                self.pool.execute("INSERT OR REPLACE INTO gates VALUES(?,'CONSENT_REQUIRED',?)", (WORKER, json.dumps({**current, **extra})))
                with self.assertRaisesRegex(RetirementRejected, "INVALID_GATE_PROVENANCE"):
                    self.plan()

    def test_plan_commit_failure_does_not_create_metadata_half_state(self):
        from browser_workstation import retired_attempts as module
        original = module._schema
        def fail(pool):
            original(pool)
            raise sqlite3.OperationalError("fixture disk full")
        before = list(self.pool.iterdump())
        with patch.object(module, "_schema", fail):
            with self.assertRaises(sqlite3.OperationalError): self.plan()
        self.assertEqual(list(self.pool.iterdump()), before)

    def test_malformed_persisted_plan_json_returns_bounded_plan_changed(self):
        plan = self.plan()
        before = self.protected_rows()
        self.pool.execute("DROP TRIGGER retired_attempt_plans_no_update")
        self.pool.execute("UPDATE retired_attempt_plans SET plan_json=?", ('{"private":"fixture-secret",',))
        self.processes.calls.clear()
        with self.assertRaisesRegex(RetirementRejected, "^PLAN_CHANGED$") as caught:
            self.apply(plan)
        self.assertNotIn("fixture-secret", str(caught.exception))
        self.assertEqual(self.processes.calls, [])
        self.assertEqual(self.protected_rows(), before)
        self.assertEqual(self.pool.execute("SELECT count(*) FROM gates").fetchone()[0], 2)
        self.assertEqual(self.pool.execute("SELECT count(*) FROM retired_attempt_receipts").fetchone()[0], 0)

    def test_non_object_receipt_json_returns_bounded_invalid_receipt(self):
        self.apply(self.plan())
        self.pool.execute("DROP TRIGGER retired_attempt_receipts_no_update")
        for value in (None, [], "fixture-private", True, 1):
            with self.subTest(value_type=type(value).__name__):
                raw = json.dumps(value, sort_keys=True, separators=(",", ":"))
                self.pool.execute("UPDATE retired_attempt_receipts SET receipt_json=?,receipt_sha256=?",
                                  (raw, hashlib.sha256(raw.encode()).hexdigest()))
                with self.assertRaisesRegex(RetirementRejected, "^INVALID_RETIREMENT_RECEIPT$"):
                    load_retired_attempt(self.pool, WORKER)

    def test_malformed_persisted_plan_shapes_fail_even_with_matching_digest(self):
        plan = self.plan()
        original = json.loads(self.pool.execute("SELECT plan_json FROM retired_attempt_plans").fetchone()[0])
        self.pool.execute("DROP TRIGGER retired_attempt_plans_no_update")
        cases = [None, [], "fixture-private", {**original, "schema_version": True},
                 {key: value for key, value in original.items() if key != "record_counts"},
                 {**original, "record_counts": []}, {**original, "remaining_blockers": [{"code": "ACCESS_DENIED"}]},
                 {**original, "evidence": None}, {**original, "original_gate": []},
                 {**original, "replacement_started": True}, {**original, "extra_raw": "fixture-private"}]
        for number, broken in enumerate(cases):
            with self.subTest(number=number):
                raw = json.dumps(broken, sort_keys=True, separators=(",", ":"))
                digest = hashlib.sha256(raw.encode()).hexdigest()
                self.pool.execute("UPDATE retired_attempt_plans SET plan_json=?,plan_sha256=?", (raw, digest))
                self.processes.calls.clear()
                with self.assertRaisesRegex(RetirementRejected, "^PLAN_CHANGED$"):
                    self.apply({**plan, "plan_sha256": digest})
                self.assertEqual(self.processes.calls, [])
                self.assertEqual(self.pool.execute("SELECT count(*) FROM gates").fetchone()[0], 2)
                self.assertEqual(self.pool.execute("SELECT count(*) FROM gate_events").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
