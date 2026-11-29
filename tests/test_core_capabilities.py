"""Nov 26 regressions: deterministic browser fixtures, never enrolled tabs."""
from __future__ import annotations

import copy
import hashlib
import json
import tempfile
import unittest

from browser_workstation.core import Controller
from browser_workstation.errors import BrowserError
from test_core import Clock, FakeBackend


class CapabilityBackend(FakeBackend):
    def __init__(self):
        super().__init__()
        self.close_on_execute = False
        self.close_error = None
        self.post_errors = []
        self.after_execute = None
        self.inventory_complete = True
        self.change_inventory_epoch = False

    def execute(self, operation, page_id, args):
        result = super().execute(operation, page_id, args)
        self.read_failures = list(self.post_errors)
        if self.after_execute:
            self.after_execute()
        if self.close_on_execute:
            self.pages.pop(page_id)
            if self.close_error:
                raise self.close_error
            if not args.get("expect_tab_closed"):
                error = BrowserError("page_missing", "Closed after input", ambiguous=True)
                error.input_acknowledged = True
                raise error
        return result

    def target_status(self, target_id):
        if self.change_inventory_epoch:
            self.epoch = "changed-during-inventory"
        pages = [{"id": n, "target_id": p["target_id"], "url": p["url"]} for n, p in self.pages.items()]
        return {"target_id": target_id, "closed": all(p["target_id"] != target_id for p in pages),
                "epoch": self.epoch, "inventory_complete": self.inventory_complete,
                "identity_source": "cdp_target_inventory", "pages": pages}


class CapabilitiesTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.clock = Clock()
        self.backend = CapabilityBackend()
        self.core = Controller(self.backend, self.tmp.name, clock=self.clock)

    def tearDown(self):
        self.core.close()
        self.tmp.cleanup()

    def call(self, method, params=None, client="a"):
        return self.core.dispatch(method, params or {}, client)

    def context(self, ttl=60):
        lease = self.call("acquire", {"page_id": 1, "ttl": ttl})
        self.assertTrue(lease["ok"], lease)
        observation = self.call("observe", {"page_id": 1})
        self.assertTrue(observation["ok"], observation)
        return {"page_id": 1, "lease_token": lease["lease_token"], "expected_epoch": observation["epoch"],
                "observation_token": observation["observation_token"]}

    def click(self, context, **extra):
        return self.call("click", {**context, "request_id": "click-1", "target": {"role": "button", "name": "Submit"}, **extra})

    def closed_unknown(self, *, expected=False):
        context = self.context()
        target = self.backend.pages[1]["target_id"]
        self.backend.close_on_execute = True
        if expected:
            self.backend.close_error = BrowserError("timeout", "Response lost", ambiguous=True)
        result = self.click(context, **({"expect": {"tab_closed": True}} if expected else {}))
        self.assertEqual(result["receipt"]["state"], "unknown", result)
        return context, target, result

    def test_key_is_fenced_bound_and_dispatched_once(self):
        ctx = self.context()
        params = {**ctx, "request_id": "key-1", "key": "Space"}
        result = self.call("press_key", params)
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["input_acknowledged"])
        args = self.backend.calls[0][2]
        self.assertEqual(args["key"], "Space")
        self.assertEqual(args["expected_target_id"], self.backend.pages[1]["target_id"])
        self.assertEqual(args["expected_document_id"], "document-1")
        self.assertTrue(self.call("press_key", params)["replayed"])
        self.assertEqual(len(self.backend.calls), 1)
        conflict = self.call("press_key", {**params, "key": "ArrowDown"})
        self.assertEqual(conflict["error"]["code"], "REQUEST_CONFLICT")

    def test_key_rejects_browser_hotkeys_printable_text_and_bad_types(self):
        ctx = self.context()
        for key in ("Control+L", "Alt+F4", "Meta+Q", "Password123", "a", " ", True, "Control+V"):
            with self.subTest(key=key):
                result = self.call("press_key", {**ctx, "request_id": "key-bad", "key": key})
                self.assertEqual(result["error"]["code"], "INVALID_ARGUMENT")
        self.assertEqual(self.backend.calls, [])
        self.assertEqual(self.core._db.execute("SELECT COUNT(*) FROM actions").fetchone()[0], 0)

    def test_key_stale_and_foreign_context_never_dispatch(self):
        ctx = self.context(ttl=2)
        params = {**ctx, "request_id": "key-1", "key": "Space"}
        self.assertEqual(self.call("press_key", params, "b")["error"]["code"], "LEASE_INVALID")
        self.clock.value = 3
        self.assertEqual(self.call("press_key", params)["error"]["code"], "LEASE_INVALID")
        self.assertEqual(self.backend.calls, [])

    def test_key_requires_observation_after_previous_mutation(self):
        ctx = self.context()
        self.assertTrue(self.call("press_key", {**ctx, "request_id": "key-1", "key": "Space"})["ok"])
        result = self.call("press_key", {**ctx, "request_id": "key-2", "key": "ArrowDown"})
        self.assertEqual(result["error"]["code"], "STALE_OBSERVATION")
        self.assertEqual(len(self.backend.calls), 1)

    def test_drag_resolves_both_fresh_unique_targets(self):
        params = {**self.context(), "request_id": "drag-1", "source": {"role": "button", "name": "Submit"},
                  "target": {"role": "button", "name": "Upload"}}
        result = self.call("drag", params)
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.backend.calls[0][2]["from_uid"], "1_1")
        self.assertEqual(self.backend.calls[0][2]["to_uid"], "1_3")
        self.assertTrue(self.call("drag", params)["replayed"])
        self.assertEqual(len(self.backend.calls), 1)

    def test_drag_rejects_ambiguous_or_identical_target(self):
        ctx = self.context()
        source = {"role": "button", "name": "Submit"}
        same = self.call("drag", {**ctx, "request_id": "drag-same", "source": source, "target": source})
        self.assertEqual(same["error"]["code"], "INVALID_ARGUMENT")
        self.backend.pages[1]["elements"].append({"uid": "1_4", "role": "button", "name": "Upload"})
        ambiguous = self.call("drag", {**ctx, "request_id": "drag-many", "source": source,
                                       "target": {"role": "button", "name": "Upload"}})
        self.assertEqual(ambiguous["error"]["code"], "AMBIGUOUS_TARGET")
        self.assertEqual(self.backend.calls, [])

    def test_renew_preserves_token_and_cannot_steal_or_revive(self):
        ctx = self.context(ttl=10)
        params = {k: ctx[k] for k in ("page_id", "lease_token", "expected_epoch")}
        self.clock.value = 5
        self.assertEqual(self.call("renew", params, "b")["error"]["code"], "LEASE_INVALID")
        result = self.call("renew", {**params, "ttl": 120})
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["lease_token"], ctx["lease_token"])
        self.assertEqual(result["expires_in"], 120)
        self.clock.value = 126
        self.assertEqual(self.call("renew", params)["error"]["code"], "LEASE_INVALID")

    def test_renew_rejects_range_token_epoch_and_recycled_page(self):
        ctx = self.context()
        p = {k: ctx[k] for k in ("page_id", "lease_token", "expected_epoch")}
        for ttl in (0, 121, True, 3.5):
            self.assertEqual(self.call("renew", {**p, "ttl": ttl})["error"]["code"], "INVALID_ARGUMENT")
        self.assertEqual(self.call("renew", {**p, "lease_token": "wrong"})["error"]["code"], "LEASE_INVALID")
        self.assertEqual(self.call("renew", {**p, "expected_epoch": "wrong"})["error"]["code"], "STALE_EPOCH")
        self.backend.pages[1]["target_id"] = hashlib.sha256(b"different").hexdigest()
        self.assertEqual(self.call("renew", p)["error"]["code"], "LEASE_TARGET_CHANGED")

    def test_mutation_cannot_use_lease_for_recycled_page_even_with_fresh_observation(self):
        ctx = self.context()
        self.backend.pages[1]["target_id"] = hashlib.sha256(b"replacement").hexdigest()
        observation = self.call("observe", {"page_id": 1})
        result = self.click({**ctx, "observation_token": observation["observation_token"]})
        self.assertEqual(result["error"]["code"], "LEASE_TARGET_CHANGED")
        self.assertEqual(self.backend.calls, [])

    def test_expected_close_proves_only_declared_closure(self):
        ctx = self.context()
        self.backend.close_on_execute = True
        result = self.click(ctx, expect={"tab_closed": True})
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["verification"], "expected_tab_closed")
        self.assertTrue(result["receipt"]["outcome_verified"])
        self.assertTrue(result["receipt"]["expected_tab_close"])
        self.assertEqual(result["business_outcome"], "not_inferred_from_tab_close")
        self.assertTrue(self.click(ctx, expect={"tab_closed": True})["replayed"])
        self.assertEqual(len(self.backend.calls), 1)

    def test_unknown_close_reconciles_without_live_source_and_keeps_business_unknown(self):
        ctx, target, first = self.closed_unknown()
        result = self.call("reconcile_closed", {"request_id": "click-1", "expected_epoch": self.core.epoch, "target_id": target})
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["receipt"]["state"], "unknown")
        self.assertFalse(result["receipt"]["outcome_verified"])
        self.assertEqual(result["receipt"]["reconciliation"], "closed_target_observed")
        replay = self.click(ctx)
        self.assertFalse(replay["ok"])
        self.assertTrue(replay["replayed"])
        self.assertEqual(len(self.backend.calls), 1)

    def test_closed_reconciliation_requires_original_owner_and_stable_target(self):
        _, target, _ = self.closed_unknown()
        p = {"request_id": "click-1", "expected_epoch": self.core.epoch, "target_id": target}
        self.assertEqual(self.call("reconcile_closed", p, "other")["error"]["code"], "REQUEST_OWNER_MISMATCH")
        self.assertEqual(self.call("reconcile_closed", {**p, "target_id": "f" * 64})["error"]["code"], "RECONCILIATION_TARGET_MISMATCH")
        self.assertEqual(self.call("reconcile_closed", {**p, "expected_epoch": "old"})["error"]["code"], "STALE_EPOCH")

    def test_closed_reconciliation_rejects_live_original_and_incomplete_inventory(self):
        original = copy.deepcopy(self.backend.pages[1])
        _, target, _ = self.closed_unknown()
        p = {"request_id": "click-1", "expected_epoch": self.core.epoch, "target_id": target}
        self.backend.pages[8] = original
        self.assertEqual(self.call("reconcile_closed", p)["error"]["code"], "TARGET_STILL_OPEN")
        self.backend.pages.clear()
        self.backend.inventory_complete = False
        self.assertEqual(self.call("reconcile_closed", p)["error"]["code"], "RECONCILIATION_IDENTITY_UNPROVEN")

    def test_closed_reconciliation_handles_numeric_reuse_without_misidentifying_target(self):
        original = copy.deepcopy(self.backend.pages[1])
        _, target, _ = self.closed_unknown()
        self.backend.pages[1] = {**original, "target_id": "a" * 64}
        result = self.call("reconcile_closed", {"request_id": "click-1", "expected_epoch": self.core.epoch, "target_id": target})
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.backend.pages[1]["target_id"], "a" * 64)
        self.assertEqual(len(self.backend.calls), 1)

    def test_close_inventory_epoch_race_never_verifies(self):
        ctx = self.context()
        self.backend.close_on_execute = True
        self.backend.change_inventory_epoch = True
        result = self.click(ctx, expect={"tab_closed": True})
        self.assertEqual(result["error"]["code"], "STALE_EPOCH")
        self.assertEqual(result["receipt"]["state"], "unknown")

    def test_expected_close_can_be_verified_after_response_loss_and_restart(self):
        _, target, _ = self.closed_unknown(expected=True)
        self.core.close()
        self.core = Controller(self.backend, self.tmp.name, clock=self.clock)
        result = self.call("reconcile_closed", {"request_id": "click-1", "expected_epoch": self.core.epoch, "target_id": target})
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["receipt"]["state"], "succeeded")
        self.assertEqual(result["verification"], "expected_tab_closed")
        self.assertFalse(result["receipt"]["input_acknowledged"])
        self.assertEqual(len(self.backend.calls), 1)

    def test_expected_close_does_not_recast_denial_as_success(self):
        ctx = self.context()
        self.backend.execute_error = BrowserError("access_denied", "Denied", ambiguous=False)
        result = self.click(ctx, expect={"tab_closed": True})
        self.assertEqual(result["error"]["code"], "ACCESS_DENIED")
        self.assertEqual(result["receipt"]["state"], "failed")
        self.assertFalse(result["receipt"]["outcome_verified"])

    def test_closed_expectation_excludes_url_text_and_false(self):
        ctx = self.context()
        for expected in ({"tab_closed": False}, {"tab_closed": True, "text": "yes"}, {"tab_closed": 1}):
            result = self.click(ctx, expect=expected)
            self.assertEqual(result["error"]["code"], "INVALID_ARGUMENT")
        self.assertEqual(self.backend.calls, [])

    def test_ordinary_reconcile_cannot_vacuously_verify_tab_closed(self):
        ctx = self.context()
        self.backend.execute_error = BrowserError("timeout", "Lost response", ambiguous=True)
        self.click(ctx)
        observation = self.call("observe", {"page_id": 1})
        result = self.call("reconcile", {"request_id": "click-1", "observed_outcome": "succeeded", "page_id": 1,
                    "expected_epoch": observation["epoch"], "observation_token": observation["observation_token"],
                    "expect": {"tab_closed": True}})
        self.assertEqual(result["error"]["code"], "INVALID_ARGUMENT")
        self.assertEqual(self.call("receipt", {"request_id": "click-1"})["receipt"]["state"], "unknown")

    def test_closed_destination_evidence_is_verified_without_claiming_causality(self):
        original = copy.deepcopy(self.backend.pages[1])
        _, target, _ = self.closed_unknown()
        self.backend.pages[2] = {**original, "page_id": 2, "target_id": "b" * 64, "snapshot": "Destination complete"}
        observation = self.call("observe", {"page_id": 2})
        p = {"request_id": "click-1", "expected_epoch": self.core.epoch, "target_id": target,
             "destination_page_id": 2, "destination_observation_token": observation["observation_token"]}
        self.assertEqual(self.call("reconcile_closed", p)["error"]["code"], "INVALID_ARGUMENT")
        self.assertEqual(self.call("reconcile_closed", {**p, "expect": {"text": "Missing"}})["error"]["code"], "POSTCONDITION_UNCONFIRMED")
        result = self.call("reconcile_closed", {**p, "expect": {"text": "Destination complete"}})
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["destination_evidence"]["postcondition_verified"])
        self.assertFalse(result["destination_evidence"]["causality_verified"])
        self.assertEqual(result["receipt"]["state"], "unknown")

    def test_navigation_snapshot_race_retries_observation_not_input(self):
        ctx = self.context()
        self.backend.post_errors = [BrowserError("stale_snapshot", "Document raced") for _ in range(2)]
        def moved():
            self.backend.pages[1].update(url="http://127.0.0.1/destination", document_id="new-doc", snapshot="Destination ready")
        self.backend.after_execute = moved
        result = self.click(ctx, expect={"text": "Destination ready"})
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["navigation_observed"])
        self.assertEqual(result["destination"]["url"], "http://127.0.0.1/destination")
        self.assertEqual(result["verification"], "postcondition_passed")
        self.assertEqual(len(self.backend.calls), 1)
        self.assertEqual(self.backend.reconnections, 0)

    def test_acknowledged_input_with_unsettled_snapshot_is_not_failed_input(self):
        ctx = self.context()
        self.backend.post_errors = [BrowserError("stale_snapshot", "Document raced") for _ in range(3)]
        result = self.click(ctx)
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["input_acknowledged"])
        self.assertEqual(result["verification"], "tool_returned_only")
        self.assertEqual(result["observation_error"]["next_action"], "observe_only")
        self.assertEqual(len(self.backend.calls), 1)

    def test_postcondition_with_unsettled_snapshot_stays_unknown_after_ack(self):
        ctx = self.context()
        self.backend.post_errors = [BrowserError("stale_snapshot", "Document raced") for _ in range(3)]
        result = self.click(ctx, expect={"text": "Submitted"})
        self.assertFalse(result["ok"])
        self.assertTrue(result["input_acknowledged"])
        self.assertEqual(result["failure_stage"], "post_action_observation")
        self.assertEqual(result["receipt"]["state"], "unknown")
        self.assertEqual(len(self.backend.calls), 1)

    def test_post_action_transport_change_stays_unknown(self):
        ctx = self.context()
        self.backend.after_execute = self.backend.reconnect
        result = self.click(ctx)
        self.assertEqual(result["error"]["code"], "STALE_EPOCH")
        self.assertEqual(result["receipt"]["state"], "unknown")
        self.assertEqual(len(self.backend.calls), 1)

    def test_acknowledgement_always_prevents_false_definite_failure(self):
        ctx = self.context()
        original = self.backend.execute
        def acknowledged_error(*args):
            original(*args)
            error = BrowserError("page_missing", "Closed after an acknowledged action", ambiguous=False)
            error.input_acknowledged = True
            raise error
        self.backend.execute = acknowledged_error
        result = self.click(ctx)
        self.assertFalse(result["ok"])
        self.assertTrue(result["input_acknowledged"])
        self.assertTrue(result["error"]["ambiguous"])
        self.assertEqual(result["receipt"]["state"], "unknown")
        self.assertEqual(len(self.backend.calls), 1)

    def test_request_id_constraints_prevent_dispatch(self):
        ctx = self.context()
        for request in ('label with space', 'quote"', 'a' * 129, 'é'):
            result = self.click(ctx, request_id=request)
            self.assertEqual(result["error"]["code"], "INVALID_ARGUMENT")
        self.assertEqual(self.backend.calls, [])

    def test_snapshot_only_paginates_stable_text_without_duplicate_elements(self):
        p = self.backend.pages[1]
        p["snapshot"] = '\n'.join(f'uid=1_{i} paragraph "Line {i} 漢字"' for i in range(50))
        first = self.call("observe", {"page_id": 1, "output": "snapshot", "max_chars": 120})["page"]
        chunks, offset = [first["snapshot"]], first["next_offset"]
        while offset is not None:
            p["snapshot"] = p["snapshot"].replace("uid=1_", "uid=999999_")
            page = self.call("observe", {"page_id": 1, "output": "snapshot", "max_chars": 120, "offset": offset})["page"]
            self.assertEqual(page["content_sha256"], first["content_sha256"])
            self.assertNotIn("elements", page)
            chunks.append(page["snapshot"])
            offset = page["next_offset"]
        joined = ''.join(chunks)
        expected = '\n'.join(f'paragraph "Line {i} 漢字"' for i in range(50))
        self.assertEqual(joined, expected)
        self.assertEqual(hashlib.sha256(joined.encode()).hexdigest(), first["content_sha256"])

    def test_element_pages_keep_complete_names_and_report_next_offset(self):
        self.backend.pages[1]["elements"] = [{"uid": str(i), "role": "button", "name": f"Item {i}"} for i in range(7)]
        page = self.call("observe", {"page_id": 1, "output": "elements", "offset": 2, "limit": 3})["page"]
        self.assertEqual([e["name"] for e in page["elements"]], ["Item 2", "Item 3", "Item 4"])
        self.assertEqual(page["next_offset"], 5)
        self.assertNotIn("snapshot", page)

    def test_subtree_contains_descendants_only(self):
        self.backend.pages[1]["elements"] = [
            {"uid": "root", "role": "document", "name": "Page", "parent_uid": None},
            {"uid": "nav", "role": "navigation", "name": "Menu", "parent_uid": "root"},
            {"uid": "outside", "role": "link", "name": "Outside", "parent_uid": "nav"},
            {"uid": "main", "role": "main", "name": "Reading", "parent_uid": "root"},
            {"uid": "p", "role": "paragraph", "name": "Inside text", "parent_uid": "main"},
            {"uid": "b", "role": "button", "name": "Inside button", "parent_uid": "main"}]
        page = self.call("observe", {"page_id": 1, "output": "snapshot", "subtree": {"role": "main", "name": "Reading"}})["page"]
        self.assertIn("Inside text", page["snapshot"])
        self.assertNotIn("Outside", page["snapshot"])
        self.assertNotIn("uid=", page["snapshot"])

    def test_text_search_context_and_unicode_content_budget(self):
        self.backend.pages[1]["snapshot"] = "AAAA before Needle after ZZZZ"
        page = self.call("observe", {"page_id": 1, "output": "snapshot", "text_contains": "needle", "context_chars": 7})["page"]
        self.assertIn("before Needle after", page["snapshot"])
        self.assertNotIn("AAAA", page["snapshot"])
        self.assertEqual(page["text_match_count"], 1)
        self.backend.pages[1]["snapshot"] = "漢🚀" * 65536
        page = self.call("observe", {"page_id": 1, "output": "snapshot", "max_chars": 65536})["page"]
        self.assertLess(len(json.dumps(page, ensure_ascii=False).encode()), 180 * 1024)
        self.assertTrue(page["truncated"])
        self.assertGreater(page["next_offset"], 0)

    def test_observe_rejects_bad_options(self):
        for fields in ({"output": "all"}, {"max_chars": 0}, {"max_chars": 65537}, {"offset": -1},
                       {"limit": 0}, {"limit": 1001}, {"context_chars": -1}, {"text_contains": ""},
                       {"offset": True}, {"subtree": {"role": "main"}}):
            with self.subTest(fields=fields):
                self.assertFalse(self.call("observe", {"page_id": 1, **fields})["ok"])

    def test_new_receipt_metadata_never_persists_snapshot_or_target_labels(self):
        secret = "UNIQUE_TEXT_MUST_NOT_ENTER_LEDGER"
        self.backend.pages[1]["snapshot"] = secret
        result = self.click(self.context(), expect={"text": secret})
        self.assertTrue(result["ok"], result)
        dump = '\n'.join(self.core._db.iterdump())
        self.assertNotIn(secret, dump)
        self.assertNotIn(self.backend.pages[1]["url"], dump)


if __name__ == "__main__":
    unittest.main()
