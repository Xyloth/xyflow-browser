"""Real Python validator/controller/pool integration with synthetic RPC replies.

No Chrome connection, native input, installed state or external site is used.
"""
import tempfile
import unittest
from unittest.mock import Mock

from browser_workstation.pool import PoolSupervisor
from tests.test_denial_provenance import fixture_backend, identity, ORIGIN


class RecoveryCandidateIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.backends = []
        self.bad_origin = "null"
        self.pool = None
        self.start()

    def tearDown(self):
        if self.pool:
            self.pool.close()
        self.temp.cleanup()

    def factory(self, config):
        backend = fixture_backend()
        def page(number):
            return {"id": number, "url": ORIGIN + "/page-" + str(number), "title": "Fixture"}
        def document(method, params):
            self.assertEqual(method, "workstation/document_identity")
            number = params["pageId"]
            result = identity()
            result.update(page_id=number, url=page(number)["url"], target_id=str(number) * 64)
            if number == 1:
                result["frames"].append({"security_origin": self.bad_origin})
            return result
        backend._page = Mock(side_effect=page)
        backend.list_pages = Mock(return_value=[page(1), page(2)])
        backend._browser_request = Mock(side_effect=document)
        self.backends.append(backend)
        return backend

    def start(self):
        if self.pool:
            self.pool.close()
        self.pool = PoolSupervisor({"state_dir": self.temp.name, "mode": "test"}, backend_factory=self.factory)

    def observe(self, number):
        return self.pool.dispatch("observe", {"page_id": number}, "integration-actor")

    def test_opaque_frame_validation_does_not_poison_allowed_neighbor_after_restart(self):
        bad = self.observe(1)
        self.assertEqual(bad["error"]["code"], "FRAME_IDENTITY_UNVERIFIED")
        self.assertFalse(bad["dispatched"])
        self.assertEqual(bad["error"]["diagnostics"]["target_id"], "1" * 64)
        self.assertEqual(sum(b._tool.call_count for b in self.backends), 0)
        good = self.observe(2)
        self.assertTrue(good["ok"], good)
        self.assertEqual(self.pool._db.execute("SELECT count(*) FROM gates").fetchone()[0], 0)
        self.start()
        self.assertTrue(self.observe(2)["ok"])
        self.assertEqual(self.observe(1)["error"]["code"], "FRAME_IDENTITY_UNVERIFIED")
        history = self.pool.dispatch("recovery_status", {}, "integration-actor")
        self.assertTrue(history["ok"], history)
        self.assertTrue(any(i.get("diagnostics", {}).get("reason") == "frame_origin_unverified"
                            for i in history.get("incidents", [])))

    def test_actual_local_enrollment_refusal_preserves_denial_without_global_poison(self):
        self.bad_origin = "https://outside.invalid"
        bad = self.observe(1)
        self.assertEqual(bad["error"]["code"], "ACCESS_DENIED")
        self.assertEqual(bad["error"]["diagnostics"]["reason"], "frame_origin_outside_scope")
        self.assertEqual(sum(b._tool.call_count for b in self.backends), 0)
        self.assertTrue(self.observe(2)["ok"])
        self.assertEqual(self.observe(1)["error"]["code"], "ACCESS_DENIED")
        self.assertEqual(self.pool._db.execute("SELECT count(*) FROM gates").fetchone()[0], 0)
        self.assertGreater(self.pool._db.execute(
            "SELECT count(*) FROM gate_events WHERE kind='operation_restriction_recorded'").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
