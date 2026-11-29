"""Opt-in read-helper retirement coordinator tests. Browser/exit are simulated."""
import copy
import tempfile
import unittest

from browser_workstation.core import Controller
from browser_workstation.errors import BrowserError
from tests.test_core import FakeBackend


class RetirementBackend(FakeBackend):
    def __init__(self):
        super().__init__()
        self.health = {"state": "stalled", "pending_read_count": 1, "outstanding_request_count": 1,
                       "read_token": "a" * 64, "retirement_token": "b" * 64,
                       "retirement_eligible": True, "late_terminal_notice_pending": False}
        self.retirement_calls = []
        self.changed_at_dispatch = False
        self.failed_replacement = False
        self.proof = True

    def connection_status(self):
        return {"read_recovery": copy.deepcopy(self.health)}

    def reconnect(self, *, retire_stalled_read=False, expected_read_token=None):
        self.retirement_calls.append((retire_stalled_read, expected_read_token))
        if retire_stalled_read:
            if self.changed_at_dispatch:
                raise BrowserError("read_retirement_changed", "fixture")
            previous = self.health["read_token"]
            self.epoch = "replacement-helper"
            if self.failed_replacement:
                error = BrowserError("connection_lost", "fixture")
                error.diagnostics = {"owned_helper_exit_verified": True, "read_token": previous, "phase": "helper_replacement"}
                raise error
            self.health.update(state="ready", pending_read_count=0, outstanding_request_count=0,
                               retirement_eligible=False, read_token=None, retirement_token=None)
            self.reconnections += 1
            return {"retired_stalled_read": True, "owned_helper_exit_verified": self.proof, "previous_read_token": previous}
        return super().reconnect()


class CoreReadRetirementTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.backend = RetirementBackend()
        self.core = Controller(self.backend, self.temp.name)

    def tearDown(self):
        self.core.close()
        self.temp.cleanup()

    def call(self, method, params=None, actor="agent-a"):
        return self.core.dispatch(method, params or {}, actor)

    def incident(self, code="read_timeout", actor="agent-a"):
        error = BrowserError(code, "fixture")
        error.diagnostics = {"read_token": self.backend.health["read_token"], "pending_read": True}
        self.backend.read_failures = [error]
        result = self.call("observe", {"page_id": 1}, actor)
        return result["recovery"]["incident"]["incident_id"]

    def params(self, incident=None):
        return {"retire_stalled_read": True, "expected_epoch": self.core.epoch,
                "incident_id": incident or self.incident()}

    def test_owned_timeout_can_retire_after_status_proves_same_read_stalled(self):
        identifier = self.incident("read_timeout")
        previous = self.core.epoch
        result = self.call("reconnect", self.params(identifier))
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["owned_helper_exit_verified"])
        self.assertFalse(result["chrome_close_requested"])
        self.assertTrue(result["browser_consent_may_recur"])
        self.assertEqual(self.backend.retirement_calls, [(True, "b" * 64)])
        self.assertNotEqual(previous, result["epoch"])
        self.assertEqual(self.core._recovery.get("agent-a", identifier)["resolution"], "owned_read_helper_exit_verified")

    def test_owned_stalled_incident_also_supported(self):
        self.assertTrue(self.call("reconnect", self.params(self.incident("read_stalled")))["ok"])

    def test_foreign_incident_is_not_a_retirement_authorization(self):
        params = self.params()
        result = self.call("reconnect", params, "agent-b")
        self.assertEqual(result["error"]["code"], "REQUEST_NOT_FOUND")
        self.assertEqual(self.backend.retirement_calls, [])

    def test_retirement_requires_current_epoch_and_opaque_owned_incident(self):
        params = self.params()
        for altered in ({"retire_stalled_read": True}, {**params, "expected_epoch": "stale"},
                        {**params, "retire_stalled_read": "true"}):
            with self.subTest(params=altered):
                self.assertFalse(self.call("reconnect", altered)["ok"])
        self.assertEqual(self.backend.retirement_calls, [])

    def test_another_pending_read_cannot_be_retired_using_old_incident(self):
        params = self.params()
        self.backend.health["read_token"] = "c" * 64
        result = self.call("reconnect", params)
        self.assertEqual(result["error"]["code"], "READ_RETIREMENT_CHANGED")
        self.assertEqual(self.backend.retirement_calls, [])

    def test_backend_token_race_keeps_controller_epoch_unchanged(self):
        params = self.params()
        self.backend.changed_at_dispatch = True
        result = self.call("reconnect", params)
        self.assertEqual(result["error"]["code"], "READ_RETIREMENT_CHANGED")
        self.assertEqual(self.core.epoch, params["expected_epoch"])
        self.assertEqual(self.backend.reconnections, 0)

    def test_read_not_yet_stalled_never_retires_helper(self):
        params = self.params()
        self.backend.health.update(state="draining", retirement_eligible=False)
        result = self.call("reconnect", params)
        self.assertEqual(result["error"]["code"], "READ_RETIREMENT_NOT_PERMITTED")
        self.assertEqual(self.backend.retirement_calls, [])

    def test_refusal_to_prove_pure_read_set_never_retires_helper(self):
        params = self.params()
        self.backend.health["retirement_eligible"] = False
        self.assertEqual(self.call("reconnect", params)["error"]["code"], "READ_RETIREMENT_NOT_PERMITTED")
        self.assertEqual(self.backend.retirement_calls, [])

    def test_active_foreign_lease_fences_opt_in(self):
        params = self.params()
        self.core._leases[9] = {"client": "agent-b", "expires": self.core._clock() + 60}
        self.assertEqual(self.call("reconnect", params)["error"]["code"], "LEASE_BUSY")
        self.assertEqual(self.backend.retirement_calls, [])

    def test_own_unknown_input_also_fences_pure_read_retirement(self):
        params = self.params()
        self.core._db.execute("INSERT INTO actions(request_id,client_id,operation,page_id,state,created,updated) "
                              "VALUES('uncertain','agent-a','click',1,'unknown',0,0)")
        result = self.call("reconnect", params)
        self.assertEqual(result["error"]["code"], "UNRESOLVED_ACTION")
        self.assertEqual(self.backend.retirement_calls, [])
        self.assertIsNone(self.call("receipt", {"request_id": "uncertain"})["receipt"]["reconciliation"])

    def test_every_late_denial_authentication_or_consent_prevents_retirement(self):
        params = self.params()
        for code in ("access_denied", "policy_denied", "authentication_required", "consent_required", "dialog_open"):
            with self.subTest(code=code):
                self.backend.health.update(late_terminal_notice_pending=True, last_late_code=code)
                result = self.call("reconnect", params)
                self.assertEqual(result["error"]["code"], code.upper())
        self.assertEqual(self.backend.retirement_calls, [])

    def test_missing_exit_proof_is_not_reported_as_success(self):
        params = self.params()
        self.backend.proof = False
        result = self.call("reconnect", params)
        self.assertEqual(result["error"]["code"], "HELPER_RETIREMENT_UNCONFIRMED")
        self.assertEqual(self.core._recovery.get("agent-a", params["incident_id"])["state"], "open")

    def test_verified_exit_survives_replacement_start_failure(self):
        params = self.params()
        self.backend.failed_replacement = True
        result = self.call("reconnect", params)
        self.assertEqual(result["error"]["code"], "CONNECTION_LOST")
        self.assertTrue(result["error"]["diagnostics"]["owned_helper_exit_verified"])
        self.assertEqual(self.core._recovery.get("agent-a", params["incident_id"])["state"], "resolved")
        self.assertEqual(self.backend.reconnections, 0)

    def test_quiescent_late_transport_loss_permits_explicit_reconnect_and_preserves_notice(self):
        self.backend.health.update(state="ready", pending_read_count=0, outstanding_request_count=0,
                                  late_terminal_notice_pending=True, last_late_code="connection_lost")
        result = self.call("reconnect")
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["prior_read_notice"], "CONNECTION_LOST")
        self.assertEqual(self.call("recovery_status")["incidents"][0]["error_code"], "CONNECTION_LOST")


if __name__ == "__main__":
    unittest.main()
