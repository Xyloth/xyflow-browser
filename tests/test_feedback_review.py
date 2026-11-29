"""Adversarial review of the shared failure/idea ledger, local fixtures only."""
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest

from browser_workstation.feedback import FeedbackService


class SelectBarrierConnection:
    """Expose a reproducible cross-connection idempotency race without sleeps."""
    def __init__(self, connection, barrier, table):
        self.connection, self.barrier, self.table = connection, barrier, table

    def execute(self, statement, params=()):
        cursor = self.connection.execute(statement, params)
        if statement.startswith(f"SELECT event_id,payload_hash FROM {self.table} "):
            row = cursor.fetchone()
            self.barrier.wait(timeout=5)
            class Result:
                def fetchone(self):
                    return row
            return Result()
        return cursor

    def __getattr__(self, name):
        return getattr(self.connection, name)


class FeedbackReviewTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.service = FeedbackService(self.temp.name)
        self.addCleanup(self.service.close)

    def params(self, **patch):
        return {"report_id": "opaque-report", "kind": "limitation", "component": "browser", "evidence": "observed",
                "code": "READ_LIMITATION", "summary": "A supported read omitted controls.", **patch}

    def reports(self):
        return self.service.list({"limit": 100})["reports"]

    def test_partial_success_is_logged_as_observed_limitation(self):
        self.service.record_result("observe", {"ok": True,
            "observation_warning": {"code": "PARTIAL_OBSERVATION", "usable_evidence": True, "complete_page_content": False},
            "recovery": {"state": "partial_observation", "incident": {"incident_id": "coverage-1"}}}, "actor-a")
        reports = self.reports()
        self.assertEqual(len(reports), 1, "Partial observation was omitted from the shared log")
        self.assertEqual(reports[0]["code"], "PARTIAL_OBSERVATION")
        self.assertEqual(reports[0]["evidence"], "observed")

    def test_acknowledged_action_with_failed_followup_is_logged(self):
        self.service.record_result("click", {"ok": True, "input_acknowledged": True,
            "receipt": {"request_id": "acknowledged-once", "state": "succeeded", "outcome_verified": False},
            "observation_error": {"code": "STALE_SNAPSHOT", "next_action": "observe_only"},
            "recovery": {"state": "fresh_evidence_needed", "incident": {"incident_id": "race-1"}}}, "actor-a")
        reports = self.reports()
        self.assertEqual(len(reports), 1, "Accepted input with failed observation must remain in the learning log")
        self.assertEqual(reports[0]["code"], "STALE_SNAPSHOT")

    def test_retrieving_same_uncertain_receipt_does_not_invent_new_failures(self):
        receipt = {"request_id": "unknown-action", "state": "unknown", "error_code": "TRANSPORT_TIMEOUT", "dispatch_attempts": 1}
        first = {"ok": False, "dispatched": True, "receipt": receipt, "error": {"code": "TRANSPORT_TIMEOUT"},
                 "recovery": {"incident": {"incident_id": "unknown-1"}}}
        self.service.record_result("click", first, "actor-a")
        for _ in range(3):
            self.service.record_result("click", {"ok": False, "replayed": True, "receipt": receipt,
                "recovery": {"incident": {"incident_id": "unknown-1"}}}, "actor-a")
        self.assertEqual(len(self.reports()), 1, "Receipt lookups are not new input failures")

    def test_shared_cross_actor_reports_do_not_overwrite_and_remain_traceable(self):
        first = self.service.report(self.params(), "actor-a")
        second = self.service.report(self.params(), "actor-b")
        self.assertNotEqual(first["event_id"], second["event_id"])
        self.assertEqual(len(self.reports()), 2)
        self.assertNotEqual(self.reports()[0]["actor"], self.reports()[1]["actor"])

    def test_list_is_read_only_even_with_missing_desktop_log(self):
        self.service.desktop_incidents = Path(self.temp.name) / "does-not-exist" / "incidents.jsonl"
        self.service.report(self.params(), "actor-a")
        before = self.service.db.total_changes
        for _ in range(5):
            response = self.service.list({})
            self.assertEqual(response["desktop"]["state"], "not_yet_recorded")
        self.assertEqual(self.service.db.total_changes, before)
        self.assertFalse(self.service.desktop_incidents.parent.exists())

    def test_reopen_preserves_delivery_receipt(self):
        first = self.service.report(self.params(), "actor-a")
        reopened = FeedbackService(self.temp.name)
        try:
            repeated = reopened.report(self.params(), "actor-a")
            self.assertTrue(repeated["duplicate"])
            self.assertEqual(first["event_id"], repeated["event_id"])
        finally:
            reopened.close()

    def test_update_failure_rolls_back_note_and_state_together(self):
        event = self.service.report(self.params(), "actor-a")["event_id"]
        self.service.db.execute("CREATE TRIGGER fail_update BEFORE UPDATE ON reports BEGIN SELECT RAISE(FAIL, 'synthetic'); END")
        response = self.service.dispatch("feedback_update", {"event_id": event, "update_id": "u-1", "state": "resolved",
                                                             "note": "Controlled fixture result."}, "reviewer")
        self.assertFalse(response["ok"])
        self.assertEqual(self.reports()[0]["state"], "open")
        self.assertEqual(self.reports()[0]["updates"], [])

    def test_automatic_recording_excludes_every_untrusted_content_field(self):
        self.service.record_result("observe", {"ok": False, "error": {"code": "STALE_SNAPSHOT", "message": "PRIVATE_ERROR"},
            "page": {"snapshot": "PRIVATE_PAGE", "url": "https://private.example/?session=PRIVATE_TOKEN"},
            "recovery": {"next_action": {"reason": "PRIVATE_REASON", "params": {"password": "PRIVATE_PASSWORD"}},
                         "incident": {"incident_id": "opaque-1", "raw_error": "PRIVATE_RAW"}}}, "actor-a")
        self.assertNotIn("PRIVATE", json.dumps(self.service.list({})))
        self.assertNotIn("PRIVATE", "\n".join(self.service.db.iterdump()))

    def race(self, method, params, table):
        second = FeedbackService(self.temp.name)
        barrier = threading.Barrier(2)
        original = self.service.db
        self.service.db = SelectBarrierConnection(original, barrier, table)
        second.db = SelectBarrierConnection(second.db, barrier, table)
        results, errors = [], []
        def invoke(service):
            try:
                results.append(service.dispatch(method, params, "same-actor"))
            except BaseException as error:
                errors.append(error)
        threads = [threading.Thread(target=invoke, args=(service,)) for service in (self.service, second)]
        try:
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=8)
                self.assertFalse(thread.is_alive(), "cross-connection writer deadlocked")
        finally:
            self.service.db = original
            second.close()
        self.assertEqual(errors, [])
        self.assertEqual(len(results), 2)
        self.assertTrue(all(result["ok"] for result in results), results)
        self.assertEqual(results[0]["event_id"], results[1]["event_id"])

    def test_cross_connection_duplicate_report_returns_existing_receipt(self):
        self.race("feedback_report", self.params(), "reports")
        self.assertEqual(len(self.reports()), 1)

    def test_cross_connection_duplicate_update_returns_existing_receipt(self):
        event = self.service.report(self.params(), "actor-a")["event_id"]
        self.race("feedback_update", {"event_id": event, "update_id": "concurrent-update", "state": "acknowledged",
                                      "note": "Reviewed by the same actor."}, "updates")
        self.assertEqual(len(self.reports()[0]["updates"]), 1)


if __name__ == "__main__":
    unittest.main()
