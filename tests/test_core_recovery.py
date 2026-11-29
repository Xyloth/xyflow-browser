"""Recovery integration against deterministic fake browser and real SQLite."""
import json
import sqlite3
import tempfile
import threading
import unittest

from browser_workstation.core import Controller
from browser_workstation.errors import BrowserError
from tests.test_core import FakeBackend, Clock


class CoreRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.clock = Clock()
        self.backend = FakeBackend()
        self.core = Controller(self.backend, self.temp.name, clock=self.clock)

    def tearDown(self):
        self.core.close()
        self.temp.cleanup()

    def call(self, method, params=None, client="agent-a"):
        return self.core.dispatch(method, params or {}, client)

    def context(self, client="agent-a"):
        lease = self.call("acquire", {"page_id": 1}, client)
        observed = self.call("observe", {"page_id": 1}, client)
        self.assertTrue(lease["ok"], lease)
        self.assertTrue(observed["ok"], observed)
        return {"page_id": 1, "lease_token": lease["lease_token"], "expected_epoch": observed["epoch"],
                "observation_token": observed["observation_token"]}

    def click(self, context, request="action-one", client="agent-a"):
        return self.call("click", {**context, "request_id": request, "target": {"role": "button", "name": "Submit"}}, client)

    def test_stale_observation_recovers_automatically_without_reconnect(self):
        self.backend.read_failures = [BrowserError("stale_snapshot", "private text") for _ in range(2)]
        result = self.call("observe", {"page_id": 1})
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.backend.observe_count, 3)
        self.assertEqual(self.backend.reconnections, 0)
        self.assertEqual(result["recovery"]["automatic_read_retries_this_call"], 2)
        history = self.call("recovery_status")["incidents"]
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]["state"], "resolved")

    def test_read_retry_budget_exhausts_across_calls(self):
        self.backend.read_failures = [BrowserError("stale_snapshot", "private text") for _ in range(20)]
        first = self.call("observe", {"page_id": 1})
        second = self.call("observe", {"page_id": 1})
        self.assertEqual(first["recovery"]["automatic_read_retries_this_call"], 2)
        self.assertEqual(second["recovery"]["automatic_read_retries_this_call"], 2)
        count = self.backend.observe_count
        third = self.call("observe", {"page_id": 1})
        self.assertEqual(self.backend.observe_count, count + 1)
        self.assertEqual(third["recovery"]["state"], "retry_budget_exhausted")

    def test_denial_never_retries_or_reconnects_and_is_durable(self):
        self.backend.read_failures = [BrowserError("policy_denied", "DO_NOT_RECORD")]
        result = self.call("observe", {"page_id": 1})
        self.assertEqual(result["error"]["category"], "enforced_denial")
        self.assertEqual(result["recovery"]["state"], "stopped_for_operation")
        self.assertEqual(self.backend.observe_count, 1)
        self.assertEqual(self.backend.reconnections, 0)
        self.assertNotIn("DO_NOT_RECORD", "\n".join(self.core._db.iterdump()))

    def test_pending_read_has_distinct_non_authentication_plan(self):
        failure = BrowserError("read_timeout", "private timeout details")
        failure.diagnostics = {"phase": "read", "reason": "response_deadline", "pending_read": True,
                               "transport_preserved": True, "retry_safe": False, "retry_after_ms": 1000,
                               "full_url": "https://private.example/secret"}
        self.backend.read_failures = [failure]
        result = self.call("observe", {"page_id": 1})
        self.assertEqual(result["error"]["code"], "READ_TIMEOUT")
        self.assertEqual(result["recovery"]["state"], "wait_for_read_drain")
        self.assertTrue(result["error"]["diagnostics"]["pending_read"])
        self.assertNotIn("private.example", json.dumps(result))
        self.assertEqual(self.backend.observe_count, 1)

    def test_unknown_mutation_is_never_retried_by_read_recovery(self):
        context = self.context()
        self.backend.execute_error = BrowserError("transport_timeout", "fixture", ambiguous=True)
        result = self.click(context)
        self.assertEqual(result["receipt"]["state"], "unknown")
        self.backend.read_failures = [BrowserError("stale_snapshot", "fixture")]
        read = self.call("observe", {"page_id": 1})
        self.assertTrue(read["ok"])
        proposed = self.call("recovery_plan", {"page_id": 1})["plan"]
        self.assertEqual(proposed["state"], "reconciliation_required")
        self.assertEqual(proposed["next_action"]["tool"], "browser_receipt")
        self.assertEqual(len(self.backend.calls), 1)
        replay = self.click(context)
        self.assertTrue(replay["replayed"])
        self.assertEqual(len(self.backend.calls), 1)

    def test_foreign_reconnect_cannot_steal_live_lease(self):
        self.context()
        result = self.call("reconnect", client="agent-b")
        self.assertEqual(result["error"]["code"], "LEASE_BUSY")
        self.assertEqual(self.backend.reconnections, 0)
        self.assertEqual(result["recovery"]["state"], "awaiting_lease_owner")

    def test_foreign_reconnect_cannot_discard_unknown_action(self):
        context = self.context()
        self.backend.execute_error = BrowserError("timeout", "fixture", True)
        self.click(context)
        self.call("release", {"page_id": 1, "lease_token": context["lease_token"]})
        result = self.call("reconnect", client="agent-b")
        self.assertEqual(result["error"]["code"], "UNRESOLVED_ACTION")
        self.assertEqual(self.backend.reconnections, 0)
        self.assertEqual(result["recovery"]["fences"]["own_unresolved"], [])
        self.assertNotIn("action-one", json.dumps(result))

    def test_plan_and_status_do_not_touch_backend_or_database(self):
        self.backend.read_failures = [BrowserError("connection_lost", "fixture")]
        self.call("observe", {"page_id": 1})
        before = self.core._db.total_changes
        observed = self.backend.observe_count
        for _ in range(5):
            self.assertTrue(self.call("recovery_status")["ok"])
            self.assertTrue(self.call("recovery_plan")["ok"])
        self.assertEqual(before, self.core._db.total_changes)
        self.assertEqual(observed, self.backend.observe_count)
        self.assertEqual(self.backend.reconnections, 0)

    def test_incident_owner_is_checked_without_disclosing_foreign_evidence(self):
        self.backend.read_failures = [BrowserError("stale_snapshot", "fixture") for _ in range(3)]
        failure = self.call("observe", {"page_id": 1})
        incident = failure["recovery"]["incident"]["incident_id"]
        self.assertEqual(self.call("recovery_status", client="agent-b")["incidents"], [])
        result = self.call("recovery_plan", {"incident_id": incident}, "agent-b")
        self.assertEqual(result["error"]["code"], "REQUEST_NOT_FOUND")

    def test_incident_survives_broker_restart_and_rebinds_numeric_page(self):
        self.backend.read_failures = [BrowserError("stale_snapshot", "fixture") for _ in range(3)]
        failure = self.call("observe", {"page_id": 1})
        incident = failure["recovery"]["incident"]["incident_id"]
        self.core.close()
        self.backend = FakeBackend()
        self.core = Controller(self.backend, self.temp.name, clock=self.clock)
        result = self.call("recovery_plan", {"incident_id": incident})
        self.assertEqual(result["plan"]["state"], "identity_rebind")
        self.assertEqual(result["plan"]["next_action"]["params"], {})

    def test_closed_target_after_unknown_click_keeps_receipt_path(self):
        context = self.context()
        self.backend.execute_error = BrowserError("target_closed", "fixture", True)
        failure = self.click(context)
        self.backend.pages.pop(1)
        observed = self.call("observe", {"page_id": 1})
        self.assertEqual(observed["error"]["code"], "PAGE_MISSING")
        self.assertEqual(observed["recovery"]["state"], "reconciliation_required")
        self.assertIn("reconcile_closed", observed["recovery"]["follow_up"])
        self.assertEqual(len(self.backend.calls), 1)

    def test_verified_reconciliation_updates_incident_resolution(self):
        context = self.context()
        self.backend.execute_error = BrowserError("timeout", "fixture", True)
        failure = self.click(context)
        incident = failure["recovery"]["incident"]["incident_id"]
        observed = self.call("observe", {"page_id": 1})
        response = self.call("reconcile", {"request_id": "action-one", "observed_outcome": "succeeded", "page_id": 1,
                            "expected_epoch": observed["epoch"], "observation_token": observed["observation_token"],
                            "expect": {"text": "Submitted exactly once"}})
        self.assertTrue(response["ok"], response)
        row = self.core._recovery.get("agent-a", incident)
        self.assertEqual(row["resolution"], "action_outcome_verified")
        self.assertEqual(self.call("recovery_plan", {"incident_id": incident})["plan"]["state"], "ready")

    def test_stale_epoch_during_race_cannot_reuse_page_number(self):
        original = self.backend.observe
        def change_then_fail(page):
            self.backend.epoch = "new-epoch"
            raise BrowserError("stale_snapshot", "fixture")
        self.backend.observe = change_then_fail
        result = self.call("observe", {"page_id": 1})
        self.assertEqual(result["error"]["code"], "STALE_EPOCH")
        self.assertEqual(result["recovery"]["next_action"]["tool"], "browser_list_pages")

    def test_journal_diagnostic_failure_never_hides_original_failure(self):
        def fail(*args, **kwargs):
            raise sqlite3.OperationalError("simulated disk full")
        self.core._recovery.failure = fail
        self.backend.read_failures = [BrowserError("access_denied", "fixture")]
        result = self.call("observe", {"page_id": 1})
        self.assertEqual(result["error"]["code"], "ACCESS_DENIED")
        self.assertFalse(result["recovery"]["durable"])
        self.assertEqual(self.backend.reconnections, 0)

    def test_schema_bounds_are_validated(self):
        for params in ({"limit": 0}, {"limit": 51}, {"limit": True}, {"page_id": -1}, {"raw_error": "do not store"}):
            result = self.call("recovery_status", params)
            self.assertEqual(result["error"]["code"], "INVALID_ARGUMENT")

    def test_partial_frame_evidence_is_usable_but_not_claimed_complete(self):
        self.backend.pages[1]["accessibility_coverage"] = {
            "state": "partial", "authoritative_frame_count": 3, "mapped_frame_count": 1,
            "missing_frame_count": 2, "reason": "missing_document_roots", "private_url": "https://private.example/secret",
            "full_text_guaranteed": True, "visibility_guaranteed": True,
            "frames": [{"frame_id": "f" * 64, "document_present": False, "snapshot_node_count": 0}]}
        result = self.call("observe", {"page_id": 1})
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["page"]["accessibility_coverage"]["state"], "partial")
        self.assertFalse(result["page"]["accessibility_coverage"]["visibility_guaranteed"])
        self.assertTrue(result["observation_warning"]["usable_evidence"])
        self.assertFalse(result["observation_warning"]["automatic_reload_allowed"])
        self.assertEqual(result["recovery"]["state"], "partial_observation")
        self.assertNotIn("private.example", json.dumps(result))
        self.assertEqual(self.backend.observe_count, 1)

    def test_unknown_frame_coverage_is_not_upgraded_to_complete(self):
        self.backend.pages[1]["accessibility_coverage"] = {"state": "unknown", "reason": "loader_metadata_missing"}
        result = self.call("observe", {"page_id": 1, "output": "snapshot"})
        self.assertEqual(result["page"]["accessibility_coverage"]["state"], "unknown")
        self.assertFalse(result["page"]["accessibility_coverage"]["full_text_guaranteed"])

    def test_frame_metadata_is_bounded_independently_of_text(self):
        self.backend.pages[1]["accessibility_coverage"] = {"state": "partial", "frames": [
            {"frame_id": f"{number:064x}", "document_present": False, "snapshot_node_count": 0}
            for number in range(1000)]}
        result = self.call("observe", {"page_id": 1, "max_chars": 1})
        coverage = result["page"]["accessibility_coverage"]
        self.assertEqual(len(coverage["frames"]), 64)
        self.assertTrue(coverage["frame_details_truncated"])
        self.assertLess(len(json.dumps(result)), 30000)

    def test_parallel_agents_share_one_resource_retry_ceiling(self):
        self.backend.read_failures = [BrowserError("stale_snapshot", "fixture") for _ in range(100)]
        barrier = threading.Barrier(7)
        results = []
        def invoke(number):
            barrier.wait()
            results.append(self.call("observe", {"page_id": 1}, f"agent-{number}"))
        threads = [threading.Thread(target=invoke, args=(number,)) for number in range(6)]
        for thread in threads:
            thread.start()
        barrier.wait()
        for thread in threads:
            thread.join(timeout=5)
            self.assertFalse(thread.is_alive())
        self.assertEqual(len(results), 6)
        self.assertEqual(sum(result["recovery"]["automatic_read_retries_this_call"] for result in results), 8)
        self.assertEqual(self.backend.observe_count, 6 + 8)
        self.assertEqual(self.backend.reconnections, 0)

    def test_recovered_actor_cannot_discard_incidents_or_unknown_mutation(self):
        context = self.context()
        self.backend.execute_error = BrowserError("timeout", "fixture", True)
        failure = self.click(context)
        incident = failure["recovery"]["incident"]["incident_id"]
        self.core.recover_client("agent-a")
        plan = self.call("recovery_plan", {"incident_id": incident})["plan"]
        self.assertEqual(plan["state"], "reconciliation_required")
        self.assertEqual(plan["fences"]["active_leases"], 0)
        self.assertEqual(plan["fences"]["global_unresolved_count"], 1)
        self.assertEqual(len(self.backend.calls), 1)

    def test_complete_coverage_on_recycled_target_does_not_resolve_old_partial(self):
        self.call("acquire", {"page_id": 1})
        self.backend.pages[1]["accessibility_coverage"] = {"state": "partial"}
        partial = self.call("observe", {"page_id": 1})
        incident = partial["recovery"]["incident"]["incident_id"]
        self.backend.pages[1]["target_id"] = "b" * 64
        self.backend.pages[1]["accessibility_coverage"] = {"state": "complete"}
        self.call("observe", {"page_id": 1})
        self.assertEqual(self.core._recovery.get("agent-a", incident)["state"], "open")

    def test_client_report_rechecks_target_even_before_observation_token_expires(self):
        context = self.context()
        self.backend.execute_error = BrowserError("timeout", "fixture", True)
        self.click(context)
        observed = self.call("observe", {"page_id": 1})
        self.backend.pages[1]["target_id"] = "c" * 64
        result = self.call("reconcile", {"request_id": "action-one", "page_id": 1, "observed_outcome": "not_executed",
            "expected_epoch": observed["epoch"], "observation_token": observed["observation_token"]})
        self.assertEqual(result["error"]["code"], "RECONCILIATION_TARGET_MISMATCH")
        self.assertIsNone(self.call("receipt", {"request_id": "action-one"})["receipt"]["reconciliation"])

    def test_malformed_pending_count_never_permits_reconnect(self):
        for health in ({"state": "ready"}, {"state": "ready", "pending_read_count": False, "outstanding_request_count": 0},
                       {"state": "ready", "pending_read_count": 0},
                       {"state": "ready", "pending_read_count": 0, "outstanding_request_count": 0,
                        "late_terminal_notice_pending": "false"}):
            with self.subTest(health=health):
                self.backend.connection_status = lambda: {"read_recovery": health}
                result = self.call("reconnect")
                self.assertEqual(result["error"]["code"], "PROTOCOL_ERROR")
                self.assertEqual(self.backend.reconnections, 0)

    def test_explicit_reconnect_accepts_valid_never_started_health(self):
        self.backend.connection_status = lambda: {"read_recovery": {"state": "not_started", "pending_read_count": 0}}
        self.assertTrue(self.call("reconnect")["ok"])
        self.assertEqual(self.backend.reconnections, 1)

    def test_stalled_handler_plan_requires_opt_in_and_backend_proof(self):
        self.backend.read_failures = [BrowserError("read_stalled", "fixture")]
        result = self.call("observe", {"page_id": 1})
        self.assertTrue(result["recovery"]["shared_connection_change_blocked"])
        self.assertEqual(result["recovery"]["explicit_stalled_read_retirement"], "requires_current_backend_proof_and_opt_in")
        self.assertIn("retire_stalled_read=true", result["recovery"]["follow_up"])
        self.assertFalse(result["recovery"]["automatic_reconnect_allowed"])


if __name__ == "__main__":
    unittest.main()
