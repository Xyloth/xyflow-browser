"""Exhaustive finite-state checks of the deterministic recovery planner.

This is model checking of synthetic state, NOT a browser/desktop acceptance run.
46 failures x 4 incident states x 3 remaining budgets x 2**5 coordination /
identity flags = 17,664 combinations. Each case checks invariant outcomes and
the high-priority refusal/reconciliation rules independently of retry execution.
"""
import copy
import itertools
import unittest

from browser_workstation.recovery import digest, plan


FAILURES = (
    "ACCESS_DENIED", "POLICY_DENIED", "DENIED", "PERMISSION_DENIED", "SECURITY_STOP",
    "AUTH_REQUIRED", "AUTHENTICATION_REQUIRED", "NOT_ENROLLED", "JOURNAL_UNAVAILABLE",
    "CONSENT_REQUIRED", "DIALOG_OPEN", "READ_TIMEOUT", "READ_PENDING", "READ_STALLED",
    "DISCONNECTED", "CONNECTION_CLOSED", "CONNECTION_LOST", "BACKEND_UNAVAILABLE",
    "TRANSPORT_ERROR", "TRANSPORT_TIMEOUT", "TRANSPORT_WRITE_FAILED", "TIMEOUT", "PROTOCOL_ERROR",
    "STALE_ELEMENT", "STALE_SNAPSHOT", "SESSION_CHANGED", "PARTIAL_OBSERVATION",
    "PAGE_MISSING", "TARGET_CLOSED", "STALE_EPOCH", "PAGE_CHANGED", "LEASE_TARGET_CHANGED",
    "LEASE_BUSY", "LEASE_INVALID", "PAUSED", "UNRESOLVED_ACTION", "POSTCONDITION_UNCONFIRMED",
    "INVALID_ARGUMENT", "UNSUPPORTED", "BACKEND_ERROR", "UNRECOGNIZED_FIXTURE_CODE", "OPERATION_TIMEOUT", "INTERACTION_TIMEOUT",
    "READ_RETIREMENT_NOT_PERMITTED", "READ_RETIREMENT_CHANGED", "HELPER_RETIREMENT_UNCONFIRMED",
)
INCIDENT_STATES = ("open", "exhausted", "resolved", "reconciled")
BUDGETS = (0, 1, 4)
STATE_COUNT = len(FAILURES) * len(INCIDENT_STATES) * len(BUDGETS) * 2 ** 5
DENIALS = {"ACCESS_DENIED", "POLICY_DENIED", "DENIED", "PERMISSION_DENIED", "SECURITY_STOP"}
AUTHENTICATION = {"AUTH_REQUIRED", "AUTHENTICATION_REQUIRED", "NOT_ENROLLED"}
READ_ONLY_TOOLS = {None, "browser_status", "browser_observe", "browser_list_pages",
                   "browser_receipt", "browser_recovery_status"}


class RecoveryPlannerModelTests(unittest.TestCase):
    def test_documented_state_count(self):
        self.assertEqual(STATE_COUNT, 17664)

    def test_all_failure_state_budget_fence_and_epoch_combinations(self):
        checked = 0
        for code, state, remaining, paused, own_unknown, foreign_unknown, foreign_lease, same_epoch in itertools.product(
                FAILURES, INCIDENT_STATES, BUDGETS, (False, True), (False, True), (False, True), (False, True), (False, True)):
            key = (code, state, remaining, paused, own_unknown, foreign_unknown, foreign_lease, same_epoch)
            incident = {"error_code": code, "page_id": 7, "state": state, "epoch_digest": digest("prior-epoch")}
            budget = {"automatic_retries_remaining": remaining, "window_seconds": 300}
            fences = {"paused": paused, "journal_available": code != "JOURNAL_UNAVAILABLE",
                      "own_unresolved": [{"request_id": "own-uncertain", "state": "unknown"}] if own_unknown else [],
                      "other_unresolved_count": int(foreign_unknown),
                      "global_unresolved_count": int(own_unknown) + int(foreign_unknown),
                      "active_leases": int(foreign_lease), "other_lease": foreign_lease}
            original = copy.deepcopy((incident, budget, fences))
            result = plan(incident, epoch="prior-epoch" if same_epoch else "new-epoch", fences=fences, budget=budget)
            with self.subTest(state=key):
                # Plans themselves cannot change input, ownership, budgets or action state.
                self.assertEqual((incident, budget, fences), original)
                self.assertEqual(result["fences"], fences)
                self.assertEqual(result["budget"], budget)
                self.assertFalse(result["automatic_replay_allowed"])
                self.assertFalse(result["automatic_reconnect_allowed"])
                self.assertFalse(result["automatic_restart_allowed"])
                self.assertEqual(result["model_calls"], 0)
                step = result["next_action"]
                self.assertFalse(step["automatic"])
                self.assertIn(step["tool"], READ_ONLY_TOOLS)
                pending_read = code in {"READ_TIMEOUT", "READ_PENDING", "READ_STALLED"} and state in {"open", "exhausted"}
                self.assertEqual(result["unresolved_pending_read_evidence"], pending_read)
                self.assertEqual(result["shared_connection_change_blocked"], own_unknown or foreign_unknown or foreign_lease or pending_read)
                self.assertNotIn("password", step["params"])
                self.assertNotIn("lease_token", step["params"])
                self.assertNotIn("observation_token", step["params"])

                # Terminal tool/access stops always outrank recovery convenience,
                # recorded successes, budgets and operator/coordination state.
                if code in DENIALS:
                    self.assertEqual(result["state"], "stopped_for_operation")
                    self.assertEqual(step["action"], "respect_enforced_denial")
                    self.assertIsNone(step["tool"])
                elif code in AUTHENTICATION:
                    self.assertEqual(result["state"], "needs_user_action")
                    self.assertTrue(result["requires_user_action"])
                    self.assertIsNone(step["tool"])
                elif code == "JOURNAL_UNAVAILABLE":
                    self.assertEqual(result["state"], "durability_blocked")
                    self.assertIsNone(step["tool"])
                # An old timeout never becomes a fresh input attempt, even when
                # all budgets are available or an unrelated read has recovered.
                elif own_unknown:
                    self.assertEqual(result["state"], "reconciliation_required")
                    self.assertEqual(step["tool"], "browser_receipt")
                    self.assertEqual(step["params"], {"request_id": "own-uncertain"})
                elif foreign_unknown:
                    self.assertEqual(result["state"], "awaiting_action_owner")
                    self.assertNotIn("request_id", step["params"])
                    self.assertIsNone(step["tool"])
                elif paused or code == "PAUSED":
                    self.assertEqual(result["state"], "operator_paused")
                    self.assertEqual(step["action"], "preserve_operator_pause")
                elif state in {"resolved", "reconciled"}:
                    self.assertEqual(result["state"], "ready")
                    self.assertEqual(step["action"], "continue_from_fresh_evidence")
                elif code in {"READ_TIMEOUT", "READ_PENDING", "READ_STALLED"}:
                    self.assertEqual(result["state"], "wait_for_read_drain")
                    self.assertEqual(step["tool"], "browser_status")
                elif code == "CONSENT_REQUIRED":
                    self.assertEqual(result["state"], "consent_pending")
                    self.assertEqual(step["tool"], "browser_status")
                elif code == "DIALOG_OPEN":
                    self.assertEqual(result["state"], "dialog_needs_observation")
                    self.assertIsNone(step["tool"])

                # No page-bound operation may reuse stale numeric identity.
                if not same_epoch:
                    self.assertNotEqual(step["tool"], "browser_observe")
                if step["tool"] == "browser_observe":
                    self.assertEqual(step["params"], {"page_id": 7})
                    self.assertFalse(own_unknown or foreign_unknown or foreign_lease or paused)
                if step["tool"] == "browser_receipt":
                    self.assertTrue(own_unknown)
                    self.assertEqual(step["params"]["request_id"], "own-uncertain")
            checked += 1
        self.assertEqual(checked, STATE_COUNT)

    def test_no_incident_does_not_remove_existing_coordination_fences(self):
        for paused, own_unknown, foreign_unknown, foreign_lease in itertools.product((False, True), repeat=4):
            fences = {"paused": paused, "own_unresolved": [{"request_id": "own-pending"}] if own_unknown else [],
                      "other_unresolved_count": int(foreign_unknown), "global_unresolved_count": int(own_unknown) + int(foreign_unknown),
                      "active_leases": int(foreign_lease), "other_lease": foreign_lease}
            result = plan(None, epoch="fresh", fences=fences, budget={"automatic_retries_remaining": 4})
            self.assertFalse(result["automatic_replay_allowed"])
            self.assertFalse(result["automatic_reconnect_allowed"])
            self.assertFalse(result["automatic_restart_allowed"])
            self.assertEqual(result["shared_connection_change_blocked"], own_unknown or foreign_unknown or foreign_lease)
            if own_unknown:
                self.assertEqual(result["next_action"]["tool"], "browser_receipt")
            elif foreign_unknown:
                self.assertEqual(result["state"], "awaiting_action_owner")
            elif paused:
                self.assertEqual(result["state"], "operator_paused")
            elif foreign_lease:
                self.assertEqual(result["state"], "awaiting_lease_owner")
            else:
                self.assertEqual(result["next_action"]["tool"], "browser_list_pages")


if __name__ == "__main__":
    unittest.main()
