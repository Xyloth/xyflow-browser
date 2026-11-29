"""Backend contract regressions for keyboard, drag and closed-target evidence.

These are simulated backend boundary tests; real isolated Chrome acceptance is
recorded separately by the owned-browser integration harness.
"""
import tempfile
import unittest
from unittest.mock import Mock

from browser_workstation.backend import GoogleBackend, SUPPORTED_KEYS, classify_failure, snapshot_view, validate_key
from browser_workstation.errors import BrowserError
from browser_workstation.core import Controller


TARGET = "a" * 64
DOCUMENT = "b" * 64
URL = "http://127.0.0.1:1234/fixture"


class PageKeyContractTests(unittest.TestCase):
    def test_all_published_keys_validate_without_rewriting(self):
        self.assertGreater(len(SUPPORTED_KEYS), 30)
        self.assertEqual(len(SUPPORTED_KEYS), len(set(SUPPORTED_KEYS)))
        for key in SUPPORTED_KEYS:
            with self.subTest(key=key):
                self.assertEqual(validate_key(key), key)

    def test_ordinary_reorder_and_selection_keys_supported(self):
        for key in ("Space", "ArrowDown", "Enter", "Shift+Tab", "Control+A", "Control+Shift+ArrowRight"):
            self.assertIn(key, SUPPORTED_KEYS)

    def test_browser_os_clipboard_printable_and_multiple_key_sequences_rejected(self):
        for key in ("Control+L", "Alt+F4", "Meta+L", "F12", "Control+V", "Control+C", "Power",
                    "hello", "a", "Space ArrowDown Space", "ArrowDown\n", "shift+Tab", "", None, True):
            with self.subTest(key=key), self.assertRaises(BrowserError) as error:
                validate_key(key)
            self.assertEqual(error.exception.code, "invalid_request")

    def test_target_close_is_not_transport_disconnection(self):
        self.assertEqual(classify_failure("Protocol error: Target closed", True).code, "target_closed")
        self.assertEqual(classify_failure("Target closed; connection closed", True).code, "connection_lost")

    def test_snapshot_hierarchy_survives_unidentified_intermediate_nodes(self):
        tree = {"id": "0", "role": "RootWebArea", "children": [
            {"id": "1", "role": "main", "children": [
                {"role": "generic", "children": [{"id": "2", "role": "button", "name": "Move"}]}]},
            {"id": "3", "role": "navigation", "children": [{"id": "4", "role": "link", "name": "Elsewhere"}]}]}
        _, elements = snapshot_view(tree)
        by_id = {element["uid"]: element for element in elements}
        self.assertEqual(by_id["2"]["parent_uid"], "1")
        self.assertEqual(by_id["2"]["depth"], 3)
        self.assertEqual(by_id["4"]["parent_uid"], "3")
        self.assertIsNone(by_id["0"]["parent_uid"])


class BackendCapabilityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.backend = GoogleBackend({"state_dir": self.temp.name, "allowed_origins": [URL]})
        self.backend._page = Mock(return_value={"id": 2, "url": URL})
        self.backend._document_identity = Mock(return_value={"target_id": TARGET, "document_id": DOCUMENT, "url": URL})
        self.backend._tool = Mock(return_value={"structuredContent": {}})

    def tearDown(self):
        self.backend.close()
        self.temp.cleanup()

    def args(self, **kwargs):
        return {"expected_target_id": TARGET, "expected_document_id": DOCUMENT, **kwargs}

    def test_press_key_dispatches_once_through_upstream_page_tool(self):
        result = self.backend.execute("press_key", 2, self.args(key="Space"))
        self.backend._tool.assert_called_once_with("guarded_press_key", {"pageId": 2, "key": "Space",
            "expectedTargetId": TARGET, "expectedDocumentId": DOCUMENT}, mutation=True)
        self.assertTrue(result["input_acknowledged"])

    def test_drag_dispatches_both_fresh_identifiers(self):
        result = self.backend.execute("drag", 2, self.args(from_uid="4_1", to_uid="4_8"))
        self.backend._tool.assert_called_once_with("guarded_drag", {"pageId": 2, "from_uid": "4_1", "to_uid": "4_8",
            "expectedTargetId": TARGET, "expectedDocumentId": DOCUMENT}, mutation=True)
        self.assertTrue(result["input_dispatched"])

    def test_keyboard_and_drag_require_both_document_and_target_identity(self):
        for operation, args in (("press_key", {"key": "Space"}), ("drag", {"from_uid": "1", "to_uid": "2"})):
            with self.subTest(operation=operation), self.assertRaises(BrowserError):
                self.backend.execute(operation, 2, args)
        self.backend._tool.assert_not_called()

    def test_same_numeric_page_with_different_target_does_not_receive_key(self):
        self.backend._document_identity.return_value["target_id"] = "c" * 64
        with self.assertRaises(BrowserError) as error:
            self.backend.execute("press_key", 2, self.args(key="ArrowDown"))
        self.assertEqual(error.exception.code, "stale_snapshot")
        self.backend._tool.assert_not_called()

    def test_same_target_new_document_does_not_receive_drag(self):
        self.backend._document_identity.return_value["document_id"] = "c" * 64
        with self.assertRaises(BrowserError):
            self.backend.execute("drag", 2, self.args(from_uid="1", to_uid="2"))
        self.backend._tool.assert_not_called()

    def test_transport_change_during_identity_check_prevents_key(self):
        def identity(_):
            self.backend.epoch = "changed"
            return {"target_id": TARGET, "document_id": DOCUMENT}
        self.backend._document_identity.side_effect = identity
        with self.assertRaises(BrowserError):
            self.backend.execute("press_key", 2, self.args(key="Space"))
        self.backend._tool.assert_not_called()

    def test_denied_frame_identity_prevents_input(self):
        self.backend._document_identity.side_effect = BrowserError("access_denied", "Frame outside scope")
        with self.assertRaises(BrowserError) as error:
            self.backend.execute("press_key", 2, self.args(key="Space"))
        self.assertEqual(error.exception.code, "access_denied")
        self.backend._tool.assert_not_called()

    def test_invalid_key_or_drag_target_rejected_without_input(self):
        for operation, args in (("press_key", {"key": "Alt+F4"}), ("drag", {"from_uid": "1", "to_uid": "1"}),
                                ("drag", {"from_uid": "1", "to_uid": "2\n"})):
            with self.subTest(operation=operation, args=args), self.assertRaises(BrowserError):
                self.backend.execute(operation, 2, self.args(**args))
        self.backend._tool.assert_not_called()

    def test_timeout_does_not_repeat_key(self):
        self.backend._tool.side_effect = BrowserError("operation_timeout", "Deadline", ambiguous=True)
        with self.assertRaises(BrowserError) as error:
            self.backend.execute("press_key", 2, self.args(key="Space"))
        self.assertTrue(error.exception.ambiguous)
        self.backend._tool.assert_called_once()

    def test_expected_close_requires_declared_and_verified_original_identity(self):
        with self.assertRaises(BrowserError):
            self.backend.execute("click", 2, {"uid": "2_1", "expect_tab_closed": True})
        self.backend._tool.assert_not_called()

    def test_expected_close_acknowledged_with_complete_stable_evidence(self):
        evidence = {"target_id": TARGET, "closed": True, "epoch": self.backend.epoch,
                    "inventory_complete": True, "pages": []}
        self.backend.target_status = Mock(return_value=evidence)
        result = self.backend.execute("click", 2, self.args(uid="2_1", expect_tab_closed=True))
        self.assertTrue(result["tab_closed"])
        self.assertTrue(result["input_acknowledged"])
        self.assertEqual(result["closure_evidence"], evidence)
        self.backend._tool.assert_called_once()

    def test_expected_close_after_handler_target_closed_does_not_replay(self):
        self.backend._tool.side_effect = BrowserError("target_closed", "Closed during reply", ambiguous=True)
        self.backend.target_status = Mock(return_value={"closed": True, "epoch": self.backend.epoch})
        result = self.backend.execute("click", 2, self.args(uid="2_1", expect_tab_closed=True))
        self.assertTrue(result["tab_closed"])
        self.assertFalse(result["input_acknowledged"])
        self.backend._tool.assert_called_once()

    def test_unexpected_close_remains_ambiguous_without_inventory_override(self):
        self.backend._page.side_effect = [{"id": 2, "url": URL}, BrowserError("page_missing", "Closed")]
        self.backend.target_status = Mock()
        with self.assertRaises(BrowserError) as error:
            self.backend.execute("click", 2, {"uid": "2_1"})
        self.assertTrue(error.exception.ambiguous)
        self.assertTrue(error.exception.input_acknowledged)
        self.backend.target_status.assert_not_called()
        self.backend._tool.assert_called_once()

    def test_declared_close_does_not_turn_denial_or_transport_error_into_success(self):
        self.backend.target_status = Mock(return_value={"closed": True, "epoch": self.backend.epoch})
        for code in ("access_denied", "authentication_required", "session_changed", "disconnected"):
            self.backend._tool.side_effect = BrowserError(code, "Stopped", ambiguous=True)
            with self.subTest(code=code), self.assertRaises(BrowserError) as error:
                self.backend.execute("click", 2, self.args(uid="2_1", expect_tab_closed=True))
            self.assertEqual(error.exception.code, code)
        self.backend.target_status.assert_not_called()

    def test_expected_close_inventory_failure_preserves_ack_and_uncertainty(self):
        self.backend.target_status = Mock(side_effect=BrowserError("identity_unavailable", "No proof"))
        with self.assertRaises(BrowserError) as error:
            self.backend.execute("click", 2, self.args(uid="2_1", expect_tab_closed=True))
        self.assertTrue(error.exception.ambiguous)
        self.assertTrue(error.exception.input_acknowledged)

    def test_expected_close_inventory_epoch_change_is_not_proof(self):
        self.backend.target_status = Mock(return_value={"closed": True, "epoch": "different"})
        with self.assertRaises(BrowserError) as error:
            self.backend.execute("click", 2, self.args(uid="2_1", expect_tab_closed=True))
        self.assertEqual(error.exception.code, "session_changed")
        self.assertTrue(error.exception.ambiguous)

    def test_expected_close_still_open_returns_ack_without_closure_claim(self):
        self.backend.target_status = Mock(return_value={"closed": False, "epoch": self.backend.epoch})
        result = self.backend.execute("click", 2, self.args(uid="2_1", expect_tab_closed=True))
        self.assertNotIn("tab_closed", result)
        self.assertTrue(result["input_acknowledged"])


class TargetInventoryTests(unittest.TestCase):
    def setUp(self):
        self.backend = GoogleBackend({"allowed_origins": [URL]})
        self.payload = {"ok": True, "target_id": TARGET, "closed": True, "inventory_complete": True,
                        "identity_source": "cdp_target_inventory", "pages": [
                            {"id": 3, "target_id": "c" * 64, "opener_target_id": TARGET, "url": URL}]}
        self.backend._browser_request = Mock(return_value=self.payload)

    def tearDown(self):
        self.backend.close()

    def test_read_only_inventory_preserves_opener_and_stable_identity(self):
        result = self.backend.target_status(TARGET)
        self.backend._browser_request.assert_called_once_with("workstation/target_status", {"targetId": TARGET})
        self.assertTrue(result["closed"])
        self.assertEqual(result["pages"][0]["opener_target_id"], TARGET)
        self.assertEqual(result["epoch"], self.backend.epoch)

    def test_out_of_scope_target_stays_present_even_when_page_metadata_filtered(self):
        self.payload.update(closed=False, pages=[{"id": 3, "target_id": TARGET, "url": "chrome://settings"}])
        result = self.backend.target_status(TARGET)
        self.assertFalse(result["closed"])
        self.assertEqual(result["pages"], [])

    def test_inventory_query_error_does_not_mean_empty_browser(self):
        self.backend._browser_request.side_effect = BrowserError("disconnected", "No transport")
        with self.assertRaises(BrowserError):
            self.backend.target_status(TARGET)

    def test_inventory_must_explicitly_be_complete(self):
        del self.payload["inventory_complete"]
        with self.assertRaises(BrowserError) as error:
            self.backend.target_status(TARGET)
        self.assertEqual(error.exception.code, "protocol_error")

    def test_inventory_cannot_contradict_its_absence_claim(self):
        self.payload["pages"][0]["target_id"] = TARGET
        with self.assertRaises(BrowserError):
            self.backend.target_status(TARGET)

    def test_inventory_rejects_wrong_requested_identity(self):
        self.payload["target_id"] = "d" * 64
        with self.assertRaises(BrowserError):
            self.backend.target_status(TARGET)

    def test_inventory_rejects_duplicate_identity(self):
        self.payload["pages"].append(dict(self.payload["pages"][0]))
        with self.assertRaises(BrowserError):
            self.backend.target_status(TARGET)

    def test_inventory_rejects_boolean_page_id(self):
        self.payload["pages"][0]["id"] = True
        with self.assertRaises(BrowserError):
            self.backend.target_status(TARGET)

    def test_reconnect_notice_changes_epoch_and_provides_no_closure(self):
        epoch = self.backend.epoch
        self.backend._browser_request.return_value = {"ok": False, "error": "session_changed"}
        with self.assertRaises(BrowserError) as error:
            self.backend.target_status(TARGET)
        self.assertEqual(error.exception.code, "session_changed")
        self.assertNotEqual(self.backend.epoch, epoch)

    def test_bounded_hashed_target_identity_required(self):
        for value in ("1", "a" * 65, "A" * 64, None, True):
            with self.subTest(value=value), self.assertRaises(BrowserError):
                self.backend.target_status(value)
        self.backend._browser_request.assert_not_called()


class GuardedToolEnvelopeTests(unittest.TestCase):
    def setUp(self):
        self.backend = GoogleBackend()
        self.payload = {"result": {"structuredContent": {}}, "guard_rejected": False, "guard_error": None, "input_started": True}
        self.backend._browser_request = Mock(return_value=self.payload)

    def tearDown(self):
        self.backend.close()

    def test_key_uses_fixed_guarded_rpc(self):
        args = {"pageId": 2, "key": "Space", "expectedTargetId": TARGET, "expectedDocumentId": DOCUMENT}
        self.backend._tool("guarded_press_key", args, mutation=True)
        self.backend._browser_request.assert_called_once_with("workstation/guarded_press_key", args, mutation=True)

    def test_helper_rejected_document_fence_is_definite_no_input(self):
        self.payload.update(guard_rejected=True, guard_error="stale_snapshot", input_started=False,
                            result={"isError": True, "content": [{"type": "text", "text": "internal detail not returned"}]})
        with self.assertRaises(BrowserError) as error:
            self.backend._tool("guarded_press_key", {}, mutation=True)
        self.assertEqual(error.exception.code, "stale_snapshot")
        self.assertFalse(error.exception.ambiguous)
        self.assertNotIn("internal detail", error.exception.message)

    def test_guard_rejection_cannot_claim_input_started(self):
        self.payload.update(guard_rejected=True, input_started=True, result={"isError": True})
        with self.assertRaises(BrowserError) as error:
            self.backend._tool("guarded_drag", {}, mutation=True)
        self.assertEqual(error.exception.code, "protocol_error")
        self.assertTrue(error.exception.ambiguous)

    def test_guard_rejection_requires_error_result(self):
        self.payload.update(guard_rejected=True, input_started=False)
        with self.assertRaises(BrowserError) as error:
            self.backend._tool("guarded_press_key", {}, mutation=True)
        self.assertEqual(error.exception.code, "protocol_error")

    def test_missing_execution_metadata_is_uncertain(self):
        del self.payload["input_started"]
        with self.assertRaises(BrowserError) as error:
            self.backend._tool("guarded_press_key", {}, mutation=True)
        self.assertTrue(error.exception.ambiguous)

    def test_guard_preserves_authentication_and_denial_classification(self):
        for code in ("authentication_required", "access_denied", "identity_unavailable", "page_missing"):
            self.payload.update(guard_rejected=True, guard_error=code, input_started=False, result={"isError": True})
            with self.subTest(code=code), self.assertRaises(BrowserError) as error:
                self.backend._tool("guarded_press_key", {}, mutation=True)
            self.assertEqual(error.exception.code, code)
            self.assertFalse(error.exception.ambiguous)

    def test_guard_session_change_fences_connection(self):
        before = self.backend.epoch
        self.payload.update(guard_rejected=True, guard_error="session_changed", input_started=False, result={"isError": True})
        with self.assertRaises(BrowserError) as error:
            self.backend._tool("guarded_press_key", {}, mutation=True)
        self.assertEqual(error.exception.code, "session_changed")
        self.assertNotEqual(before, self.backend.epoch)

    def test_guard_unknown_classification_is_uncertain_protocol_error(self):
        self.payload.update(guard_rejected=True, guard_error="made_up", input_started=False, result={"isError": True})
        with self.assertRaises(BrowserError) as error:
            self.backend._tool("guarded_press_key", {}, mutation=True)
        self.assertEqual(error.exception.code, "protocol_error")
        self.assertTrue(error.exception.ambiguous)

    def test_drag_preparation_failure_is_definite_before_input(self):
        self.payload.update(input_started=False, result={"isError": True, "content": [
            {"type": "text", "text": "Drag endpoints cannot both be fully visible; use keyboard reordering"}]})
        with self.assertRaises(BrowserError) as error:
            self.backend._tool("guarded_drag", {}, mutation=True)
        self.assertEqual(error.exception.code, "drag_not_visible")
        self.assertFalse(error.exception.ambiguous)

    def test_same_preparation_text_after_input_started_is_still_ambiguous(self):
        self.payload.update(input_started=True, result={"isError": True, "content": [
            {"type": "text", "text": "Drag endpoints cannot both be fully visible"}]})
        with self.assertRaises(BrowserError) as error:
            self.backend._tool("guarded_drag", {}, mutation=True)
        self.assertEqual(error.exception.code, "drag_not_visible")
        self.assertTrue(error.exception.ambiguous)

    def test_pre_input_denial_keeps_terminal_classification(self):
        self.payload.update(input_started=False, result={"isError": True, "content": [
            {"type": "text", "text": "Blocked by policy"}]})
        with self.assertRaises(BrowserError) as error:
            self.backend._tool("guarded_drag", {}, mutation=True)
        self.assertEqual(error.exception.code, "access_denied")
        self.assertFalse(error.exception.ambiguous)

    def test_no_input_and_success_is_contradictory_not_success(self):
        self.payload["input_started"] = False
        with self.assertRaises(BrowserError) as error:
            self.backend._tool("guarded_drag", {}, mutation=True)
        self.assertEqual(error.exception.code, "protocol_error")
        self.assertTrue(error.exception.ambiguous)

    def test_nonboolean_input_flag_does_not_prove_pre_input_failure(self):
        self.payload.update(input_started="false", result={"isError": True})
        with self.assertRaises(BrowserError) as error:
            self.backend._tool("guarded_drag", {}, mutation=True)
        self.assertTrue(error.exception.ambiguous)

    def test_ordinary_upstream_error_has_no_pre_input_proof(self):
        self.backend._browser_request.return_value = {"isError": True, "content": [
            {"type": "text", "text": "Drag endpoints cannot both be fully visible"}]}
        with self.assertRaises(BrowserError) as error:
            self.backend._tool("drag", {}, mutation=True)
        self.assertTrue(error.exception.ambiguous)


class GuardedFailureLedgerTests(unittest.TestCase):
    def exercise(self, input_started):
        with tempfile.TemporaryDirectory() as directory:
            backend = GoogleBackend({"allowed_origins": [URL]})
            page = {"page_id": 2, "url": URL, "title": "Fixture", "target_id": TARGET,
                    "document_id": DOCUMENT, "snapshot": "Fixture", "elements": [
                        {"uid": "1", "role": "button", "name": "Source"},
                        {"uid": "2", "role": "region", "name": "Destination"}]}
            backend.observe = Mock(return_value=page)
            backend.list_pages = Mock(return_value=[{"id": 2, "url": URL}])
            backend._page = Mock(return_value={"id": 2, "url": URL})
            backend._document_identity = Mock(return_value=page)
            backend._browser_request = Mock(side_effect=[
                {"guard_rejected": False, "guard_error": None, "input_started": input_started,
                 "result": {"isError": True, "content": [{"type": "text",
                    "text": "Drag endpoints cannot both be fully visible; use keyboard reordering"}]}},
                {"guard_rejected": False, "guard_error": None, "input_started": True,
                 "result": {"structuredContent": {}}}])
            with Controller(backend, directory) as controller:
                lease = controller.dispatch("acquire", {"page_id": 2, "ttl": 60}, "fixture")
                def act(method, request_id, extra):
                    observation = controller.dispatch("observe", {"page_id": 2}, "fixture")
                    return controller.dispatch(method, {"page_id": 2, "lease_token": lease["lease_token"],
                        "expected_epoch": observation["epoch"], "observation_token": observation["observation_token"],
                        "request_id": request_id, **extra}, "fixture")
                failed = act("drag", "drag-once", {"source": {"role": "button", "name": "Source"},
                    "target": {"role": "region", "name": "Destination"}})
                next_action = act("press_key", "fresh-key", {"key": "Space"})
                return failed, next_action, backend._browser_request.call_count

    def test_definite_pre_input_failure_permits_fresh_keyboard_fallback(self):
        failed, key, calls = self.exercise(False)
        self.assertEqual(failed["receipt"]["state"], "failed")
        self.assertFalse(failed["error"]["ambiguous"])
        self.assertTrue(key["ok"], key)
        self.assertEqual(key["receipt"]["state"], "succeeded")
        self.assertEqual(calls, 2)

    def test_started_input_failure_remains_unknown_and_blocks_new_key(self):
        failed, key, calls = self.exercise(True)
        self.assertEqual(failed["receipt"]["state"], "unknown")
        self.assertTrue(failed["error"]["ambiguous"])
        self.assertEqual(key["error"]["code"], "UNRESOLVED_ACTION")
        self.assertEqual(calls, 1)


if __name__ == "__main__":
    unittest.main()
