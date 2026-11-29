"""Deterministic coordinator simulations; no browser or model calls."""
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from browser_workstation.recovery import RecoveryJournal, classify, digest, plan


class RecoveryJournalTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "recovery.sqlite"
        self.now = 1000.0
        self.db = sqlite3.connect(self.path, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.journal = RecoveryJournal(self.db, clock=lambda: self.now, release="0.4.0-test")

    def tearDown(self):
        self.db.close()
        self.temp.cleanup()

    def failure(self, client="agent-a", page=1, code="STALE_SNAPSHOT", operation="observe", **kwargs):
        return self.journal.failure(client, operation, code, "epoch-one", page, **kwargs)

    def test_repeated_failure_is_one_incident_with_bounded_events(self):
        incident = self.failure()
        for _ in range(30):
            self.now += 1
            repeated = self.failure()
        self.assertEqual(incident["incident_id"], repeated["incident_id"])
        self.assertEqual(repeated["failures"], 31)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM recovery_events").fetchone()[0], 24)

    def test_actor_ownership_is_enforced_for_history_and_ids(self):
        incident = self.failure()
        self.assertIsNone(self.journal.get("agent-b", incident["incident_id"]))
        self.assertEqual(self.journal.recent("agent-b"), [])

    def test_automatic_retry_budget_persists_across_database_reopen(self):
        incident = self.failure()
        for _ in range(4):
            self.assertTrue(self.journal.reserve_retry("agent-a", incident["incident_id"]))
        self.db.close()
        self.db = sqlite3.connect(self.path, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.journal = RecoveryJournal(self.db, clock=lambda: self.now)
        self.assertFalse(self.journal.reserve_retry("agent-a", incident["incident_id"]))
        row = self.journal.get("agent-a", incident["incident_id"])
        self.assertEqual(row["automatic_retries"], 4)
        self.assertEqual(row["state"], "exhausted")

    def test_shared_resource_budget_prevents_independent_actor_allowances(self):
        for client in ("agent-a", "agent-b"):
            incident = self.failure(client)
            for _ in range(4):
                self.assertTrue(self.journal.reserve_retry(client, incident["incident_id"]))
        third = self.failure("agent-c")
        self.assertFalse(self.journal.reserve_retry("agent-c", third["incident_id"]))

    def test_epoch_change_cannot_reset_total_actor_budget(self):
        for number in range(4):
            incident = self.journal.failure("agent-a", "observe", "STALE_SNAPSHOT", f"epoch-{number}", 1)
            for _ in range(2):
                self.assertTrue(self.journal.reserve_retry("agent-a", incident["incident_id"]))
        incident = self.journal.failure("agent-a", "observe", "STALE_SNAPSHOT", "new-epoch", 1)
        self.assertFalse(self.journal.reserve_retry("agent-a", incident["incident_id"]))

    def test_clock_reversal_does_not_reset_retry_budget(self):
        incident = self.failure()
        for _ in range(4):
            self.journal.reserve_retry("agent-a", incident["incident_id"])
        self.now = 900
        self.assertFalse(self.journal.reserve_retry("agent-a", incident["incident_id"]))
        self.now = 1301
        self.assertTrue(self.journal.reserve_retry("agent-a", incident["incident_id"]))
        self.assertEqual(self.journal.get("agent-a", incident["incident_id"])["state"], "open")

    def test_status_and_plan_do_not_consume_budget_or_write(self):
        incident = self.failure()
        before = self.db.total_changes
        for _ in range(20):
            rows = self.journal.recent("agent-a")
            budget = self.journal.budget("agent-a", rows[0]["scope_digest"])
            plan(incident, epoch="epoch-one", fences={}, budget=budget)
        self.assertEqual(before, self.db.total_changes)

    def test_global_and_actor_history_is_bounded_without_orphan_events(self):
        self.journal.MAX_INCIDENTS = 6
        self.journal.MAX_PER_ACTOR = 3
        for number in range(12):
            self.now += 1
            self.failure("agent-a" if number % 2 else "agent-b", number)
        self.assertEqual(len(self.journal.recent("agent-a")), 3)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM recovery_incidents").fetchone()[0], 6)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM recovery_events").fetchone()[0], 6)

    def test_unknown_error_content_never_enters_durable_records(self):
        sensitive = "https://private.example/secret?password=DO_NOT_STORE"
        row = self.journal.failure("agent-a", sensitive, sensitive, sensitive, 1, sensitive, sensitive)
        self.assertEqual(row["error_code"], "BACKEND_ERROR")
        self.assertEqual(row["operation"], "unknown")
        self.assertIsNone(row["target_id"])
        self.assertNotIn("DO_NOT_STORE", "\n".join(self.db.iterdump()))

    def test_fresh_read_does_not_resolve_enforced_denial(self):
        denied = self.failure(code="ACCESS_DENIED")
        race = self.failure()
        self.journal.resolve_reads("agent-a", "observe", "epoch-one", 1)
        self.assertEqual(self.journal.get("agent-a", denied["incident_id"])["state"], "open")
        self.assertEqual(self.journal.get("agent-a", race["incident_id"])["state"], "resolved")

    def test_action_reconciliation_is_request_and_actor_specific(self):
        one = self.failure(code="TIMEOUT", operation="click", request_id="action-one")
        two = self.failure(code="TIMEOUT", operation="click", request_id="action-two")
        self.journal.resolve_action("agent-b", "action-one", verified=True)
        self.assertEqual(self.journal.get("agent-a", one["incident_id"])["state"], "open")
        self.journal.resolve_action("agent-a", "action-one", verified=False)
        self.assertEqual(self.journal.get("agent-a", one["incident_id"])["resolution"], "client_reported_reconciliation")
        self.assertEqual(self.journal.get("agent-a", two["incident_id"])["state"], "open")

    def test_budget_table_capacity_fails_closed(self):
        self.journal.MAX_BUDGET_ROWS = 1
        incident = self.failure()
        self.assertFalse(self.journal.reserve_retry("agent-a", incident["incident_id"]))
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM recovery_budgets").fetchone()[0], 0)
        self.assertEqual(self.journal.get("agent-a", incident["incident_id"])["resolution"], "retry_budget_storage_full")


class RecoveryPlanTests(unittest.TestCase):
    def make_plan(self, code, *, fences=None, epoch="epoch-one", state="open", budget=None):
        return plan({"error_code": code, "page_id": 1, "epoch_digest": digest("epoch-one"), "state": state},
                    epoch=epoch, fences=fences or {}, budget=budget or {"automatic_retries_remaining": 2})

    def test_classification_keeps_consent_auth_dialog_transport_distinct(self):
        codes = ("CONSENT_REQUIRED", "AUTHENTICATION_REQUIRED", "DIALOG_OPEN", "READ_TIMEOUT", "CONNECTION_LOST", "ACCESS_DENIED")
        self.assertEqual(len({classify(code).category for code in codes}), len(codes))

    def test_denial_is_terminal_even_when_receipt_unknown(self):
        result = self.make_plan("ACCESS_DENIED", fences={"own_unresolved": [{"request_id": "uncertain"}]})
        self.assertEqual(result["state"], "stopped_for_operation")
        self.assertFalse(result["automatic_replay_allowed"])

    def test_unknown_action_is_not_converted_to_read_retry(self):
        result = self.make_plan("STALE_SNAPSHOT", fences={"own_unresolved": [{"request_id": "uncertain"}]})
        self.assertEqual(result["next_action"]["tool"], "browser_receipt")
        self.assertEqual(result["next_action"]["params"], {"request_id": "uncertain"})

    def test_foreign_action_identity_is_not_in_plan(self):
        result = self.make_plan("READ_TIMEOUT", fences={"other_unresolved_count": 1})
        self.assertEqual(result["state"], "awaiting_action_owner")
        self.assertNotIn("request_id", json.dumps(result))

    def test_new_epoch_requires_relist_instead_of_reusing_numeric_id(self):
        result = self.make_plan("STALE_SNAPSHOT", epoch="epoch-two")
        self.assertEqual(result["next_action"]["tool"], "browser_list_pages")
        self.assertEqual(result["next_action"]["params"], {})

    def test_closed_target_does_not_trigger_reopen_or_repeat(self):
        result = self.make_plan("TARGET_CLOSED")
        self.assertEqual(result["next_action"]["tool"], "browser_list_pages")
        self.assertFalse(result["automatic_replay_allowed"])

    def test_read_pending_keeps_one_handler_and_connection(self):
        for code in ("READ_TIMEOUT", "READ_PENDING", "READ_STALLED"):
            result = self.make_plan(code)
            self.assertEqual(result["state"], "wait_for_read_drain")
            self.assertFalse(result["automatic_reconnect_allowed"])

    def test_budget_exhaustion_requires_materially_different_diagnosis(self):
        result = self.make_plan("STALE_SNAPSHOT", state="exhausted")
        self.assertEqual(result["state"], "retry_budget_exhausted")
        self.assertEqual(result["next_action"]["tool"], "browser_recovery_status")

    def test_no_plan_can_restart_or_automatically_replay_mutation(self):
        for code in ("TIMEOUT", "AUTHENTICATION_REQUIRED", "ACCESS_DENIED", "DIALOG_OPEN", "CONSENT_REQUIRED", "STALE_SNAPSHOT"):
            result = self.make_plan(code)
            self.assertFalse(result["automatic_restart_allowed"])
            self.assertFalse(result["automatic_replay_allowed"])
            self.assertFalse(result["next_action"]["automatic"])

    def test_unrelated_operator_pause_is_preserved(self):
        result = self.make_plan("STALE_SNAPSHOT", fences={"paused": True})
        self.assertEqual(result["state"], "operator_paused")


if __name__ == "__main__":
    unittest.main()
