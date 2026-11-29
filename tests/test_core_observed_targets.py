"""Nov 27 exact-node targeting and state presentation; deterministic fixtures only."""
from __future__ import annotations

import copy
import json
import tempfile
import unittest

from browser_workstation.core import Controller
from test_core import Clock, FakeBackend


class ObservedTargetTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.clock = Clock()
        self.backend = FakeBackend()
        self.backend.pages[1]["elements"] = [
            {"uid": "1_1", "role": "main", "name": "Modules", "parent_uid": None},
            {"uid": "1_2", "role": "link", "name": "Clothing partner 1", "parent_uid": "1_1"},
            {"uid": "1_3", "role": "link", "name": "Clothing partner 1", "parent_uid": "1_1"},
            {"uid": "1_4", "role": "textbox", "name": "Answer", "parent_uid": "1_1"},
        ]
        self.core = Controller(self.backend, self.tmp.name, clock=self.clock)

    def tearDown(self):
        self.core.close()
        self.tmp.cleanup()

    def call(self, method, params=None, actor="a"):
        return self.core.dispatch(method, params or {}, actor)

    def context(self, **filters):
        lease = self.call("acquire", {"page_id": 1})
        self.assertTrue(lease["ok"], lease)
        observation = self.call("observe", {"page_id": 1, **filters})
        self.assertTrue(observation["ok"], observation)
        return {"page_id": 1, "lease_token": lease["lease_token"], "expected_epoch": observation["epoch"],
                "observation_token": observation["observation_token"]}

    def target(self, uid="1_3"):
        return {"role": "link", "name": "Clothing partner 1", "exact": True, "uid": uid}

    def click(self, context, target=None, request="choose-1", actor="a"):
        return self.call("click", {**context, "request_id": request,
                                   "target": self.target() if target is None else target}, actor)

    def assert_rejected(self, result, code):
        self.assertFalse(result["ok"], result)
        self.assertEqual(result["error"]["code"], code, result)
        self.assertEqual(self.backend.calls, [])

    def test_unscoped_duplicate_labels_still_refused(self):
        self.assert_rejected(self.click(self.context(), {"role": "link", "name": "Clothing partner 1"}),
                             "AMBIGUOUS_TARGET")

    def test_observed_uid_selects_exact_second_match_once(self):
        ctx = self.context(role="link", name_contains="Clothing")
        result = self.click(ctx)
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.backend.calls[0][2]["uid"], "1_3")
        replay = self.click(ctx)
        self.assertTrue(replay["replayed"], replay)
        self.assertEqual(len(self.backend.calls), 1)
        conflict = self.click(ctx, self.target("1_2"))
        self.assertEqual(conflict["error"]["code"], "REQUEST_CONFLICT")
        foreign = self.click(ctx, actor="b")
        self.assertEqual(foreign["error"]["code"], "REQUEST_OWNER_MISMATCH")

    def test_reorder_does_not_retarget_observed_uid(self):
        ctx = self.context()
        self.backend.pages[1]["elements"].reverse()
        self.assertTrue(self.click(ctx)["ok"])
        self.assertEqual(self.backend.calls[0][2]["uid"], "1_3")

    def test_stable_uid_survives_intervening_snapshot(self):
        ctx = self.context()
        self.assertTrue(self.call("observe", {"page_id": 1}, actor="b")["ok"])
        self.assertTrue(self.click(ctx)["ok"])
        self.assertEqual(self.backend.calls[0][2]["uid"], "1_3")

    def test_replaced_same_label_node_does_not_use_position_or_label(self):
        ctx = self.context()
        self.backend.pages[1]["elements"][2]["uid"] = "8_0"
        self.assert_rejected(self.click(ctx), "TARGET_CHANGED")

    def test_uid_changed_by_backend_never_uses_suffix_as_identity(self):
        ctx = self.context()
        for element in self.backend.pages[1]["elements"]:
            element["uid"] = element["uid"].replace("1_", "2_")
        self.assert_rejected(self.click(ctx), "TARGET_CHANGED")

    def test_removed_target_does_not_pick_remaining_unique_label(self):
        ctx = self.context()
        del self.backend.pages[1]["elements"][2]
        self.assert_rejected(self.click(ctx), "TARGET_CHANGED")

    def test_same_uid_changed_label_is_refused(self):
        ctx = self.context()
        self.backend.pages[1]["elements"][2]["name"] = "Different assignment"
        self.assert_rejected(self.click(ctx), "TARGET_CHANGED")

    def test_same_uid_changed_role_is_refused(self):
        ctx = self.context()
        self.backend.pages[1]["elements"][2]["role"] = "button"
        self.assert_rejected(self.click(ctx), "TARGET_CHANGED")

    def test_disabled_observed_node_is_refused(self):
        ctx = self.context()
        self.backend.pages[1]["elements"][2]["disabled"] = True
        self.assert_rejected(self.click(ctx), "TARGET_UNAVAILABLE")

    def test_duplicate_uid_from_broken_backend_is_refused(self):
        ctx = self.context()
        self.backend.pages[1]["elements"].append(copy.deepcopy(self.backend.pages[1]["elements"][2]))
        self.assert_rejected(self.click(ctx), "TARGET_CHANGED")

    def test_observed_label_cannot_be_changed_in_request(self):
        ctx = self.context()
        target = {**self.target(), "name": "Different assignment"}
        self.backend.pages[1]["elements"][2]["name"] = "Different assignment"
        self.assert_rejected(self.click(ctx, target), "TARGET_NOT_OBSERVED")

    def test_hidden_paginated_uid_is_not_bound(self):
        ctx = self.context(output="elements", role="link", limit=1)
        self.assert_rejected(self.click(ctx), "TARGET_NOT_OBSERVED")

    def test_filtered_out_uid_is_not_bound(self):
        ctx = self.context(role="textbox")
        self.assert_rejected(self.click(ctx), "TARGET_NOT_OBSERVED")

    def test_snapshot_only_does_not_authorize_unreturned_uid(self):
        ctx = self.context(output="snapshot")
        self.assert_rejected(self.click(ctx), "TARGET_NOT_OBSERVED")

    def test_uid_from_different_observation_is_not_authorized(self):
        ctx = self.context()
        narrower = self.call("observe", {"page_id": 1, "role": "textbox"})
        self.assert_rejected(self.click({**ctx, "observation_token": narrower["observation_token"]}), "TARGET_NOT_OBSERVED")

    def test_foreign_actor_observation_cannot_be_used_with_owned_lease(self):
        ctx = self.context()
        foreign = self.call("observe", {"page_id": 1}, actor="b")
        self.assert_rejected(self.click({**ctx, "observation_token": foreign["observation_token"]}), "STALE_OBSERVATION")

    def test_same_uid_after_new_document_is_refused(self):
        ctx = self.context()
        self.backend.pages[1]["document_id"] = "different-document"
        self.assert_rejected(self.click(ctx), "PAGE_CHANGED")

    def test_same_uid_after_recycled_page_is_refused(self):
        ctx = self.context()
        self.backend.pages[1]["target_id"] = "another-target"
        self.assert_rejected(self.click(ctx), "LEASE_TARGET_CHANGED")

    def test_same_uid_after_transport_change_is_refused(self):
        ctx = self.context()
        self.backend.epoch = "different-transport"
        self.assert_rejected(self.click(ctx), "STALE_EPOCH")

    def test_expired_observation_does_not_bind_uid(self):
        ctx = self.context()
        self.core._observations[ctx["observation_token"]]["expires"] = -1
        self.assert_rejected(self.click(ctx), "STALE_OBSERVATION")

    def test_malformed_uid_does_not_dispatch(self):
        ctx = self.context()
        for uid in (None, True, "", "space uid", "quoted\"uid", "x" * 129, "é"):
            with self.subTest(uid=uid):
                self.assert_rejected(self.click(ctx, self.target(uid)), "INVALID_TARGET")

    def test_subtree_uid_requires_context_and_is_not_accepted(self):
        result = self.call("observe", {"page_id": 1, "subtree": {"role": "main", "name": "Modules", "uid": "1_1"}})
        self.assert_rejected(result, "INVALID_TARGET")

    def test_drag_binds_both_duplicate_label_nodes(self):
        ctx = self.context()
        result = self.call("drag", {**ctx, "request_id": "drag-observed", "source": self.target("1_2"),
                                    "target": self.target("1_3")})
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.backend.calls[0][2]["from_uid"], "1_2")
        self.assertEqual(self.backend.calls[0][2]["to_uid"], "1_3")

    def test_fill_observed_uid_and_ephemeral_binding_redaction(self):
        ctx = self.context()
        binding = self.core._observations[ctx["observation_token"]]["targets"]
        self.assertNotIn("Clothing", json.dumps(binding))
        result = self.call("fill", {**ctx, "request_id": "fill-observed", "target": {"role": "textbox", "name": "Answer", "uid": "1_4"}, "value": "typed-private-value"})
        self.assertTrue(result["ok"], result)
        dump = "\n".join(self.core._db.iterdump())
        self.assertNotIn("Answer", dump)
        self.assertNotIn("typed-private-value", dump)
        self.assertNotIn("1_4", dump)


class SnapshotStateTests(unittest.TestCase):
    def page(self):
        elements = [
            {"uid": "1_0", "role": "main", "name": "Grades", "depth": 0, "parent_uid": None},
            {"uid": "1_1", "role": "combobox", "name": "Lesson", "depth": 1, "parent_uid": "1_0", "expanded": False, "value": "TYPED_SECRET"},
            {"uid": "1_2", "role": "option", "name": "Leçon 5B", "depth": 2, "parent_uid": "1_1", "selected": False},
            {"uid": "1_3", "role": "option", "name": "Leçon 6B", "depth": 2, "parent_uid": "1_1", "selected": True},
            {"uid": "1_4", "role": "checkbox", "name": "Completed", "depth": 1, "parent_uid": "1_0", "checked": "mixed", "disabled": True, "required": False},
            {"uid": "1_5", "role": "textbox", "name": "Password", "depth": 1, "parent_uid": "1_0", "value": "PASSWORD_SECRET", "valuetext": "PASSWORD_SECRET"},
            {"uid": "1_6", "role": "slider", "name": "Volume", "depth": 1, "parent_uid": "1_0", "value": 50},
        ]
        raw = "\n".join(f'uid={e["uid"]} {e["role"]} {json.dumps(e["name"])}' for e in elements)
        return {"page_id": 1, "epoch": "epoch", "target_id": "target", "document_id": "document", "url": "http://127.0.0.1/fixture", "title": "Grades", "snapshot": raw, "elements": elements}

    def test_state_annotations_in_full_filtered_and_subtree_snapshots(self):
        for filters in ({"output": "snapshot"}, {"output": "both"}, {"output": "snapshot", "subtree": {"role": "main", "name": "Grades"}}):
            with self.subTest(filters=filters):
                result = Controller._bounded_observation(self.page(), filters)
                snapshot = result["snapshot"]
                for text in ("[selected]", "[selected=false]", "[expanded=false]", "[checked=mixed]", "[disabled]", "[required=false]", '[value="Leçon 6B"]', "[value=50]"):
                    self.assertIn(text, snapshot)
                self.assertNotIn("PASSWORD_SECRET", json.dumps(result))
                self.assertNotIn("TYPED_SECRET", json.dumps(result))
        selected = Controller._bounded_observation(self.page(), {"output": "snapshot", "role": "option", "name_contains": "6B"})
        self.assertIn('[selected]', selected["snapshot"])

    def test_structured_and_textual_values_share_safe_provenance(self):
        result = Controller._bounded_observation(self.page(), {"output": "both"})
        by_uid = {e["uid"]: e for e in result["elements"]}
        self.assertEqual(by_uid["1_1"]["value"], "Leçon 6B")
        self.assertEqual(by_uid["1_1"]["value_source"], "selected_option_labels")
        self.assertEqual(by_uid["1_6"]["value"], 50)
        self.assertEqual(by_uid["1_6"]["value_source"], "numeric_range")
        self.assertNotIn("value", by_uid["1_5"])
        self.assertNotIn("valuetext", by_uid["1_5"])

    def test_multi_selection_value_uses_labels_and_parent_relationships(self):
        page = self.page()
        page["elements"][1]["role"] = "listbox"
        page["elements"][2]["selected"] = True
        page["elements"].append({"uid": "other", "role": "option", "name": "Unrelated", "selected": True, "parent_uid": "1_0"})
        result = Controller._bounded_observation(page, {"output": "elements"})
        self.assertEqual(result["elements"][1]["value"], ["Leçon 5B", "Leçon 6B"])

    def test_unknown_selection_does_not_claim_current_typed_value(self):
        page = self.page()
        page["elements"][3]["selected"] = False
        result = Controller._bounded_observation(page, {"output": "both"})
        self.assertNotIn("value", result["elements"][1])
        self.assertNotIn("TYPED_SECRET", json.dumps(result))

    def test_non_numeric_range_values_and_nonfinite_values_are_omitted(self):
        for value in ("PRIVATE_TEXT", True, float("inf"), float("-inf"), float("nan")):
            page = self.page()
            page["elements"][6]["value"] = value
            result = Controller._bounded_observation(page, {"output": "both"})
            self.assertNotIn("value", result["elements"][6])

    def test_stateful_snapshot_pagination_reassembles_and_state_changes_hash(self):
        page = self.page()
        full = Controller._bounded_observation(page, {"output": "snapshot"})
        chunks, offset = [], 0
        while offset is not None:
            part = Controller._bounded_observation(page, {"output": "snapshot", "max_chars": 39, "offset": offset})
            self.assertEqual(part["content_sha256"], full["content_sha256"])
            chunks.append(part["snapshot"])
            offset = part["next_offset"]
        self.assertEqual("".join(chunks), full["snapshot"])
        self.assertNotIn("uid=", full["snapshot"])
        self.assertEqual(full["snapshot_schema"], "role_name_state_no_transient_uid_v2")
        page["elements"][2]["selected"], page["elements"][3]["selected"] = True, False
        changed = Controller._bounded_observation(page, {"output": "snapshot"})
        self.assertNotEqual(changed["content_sha256"], full["content_sha256"])
        self.assertIn('[value="Leçon 5B"]', changed["snapshot"])

    def test_compact_state_values_do_not_mutate_backend_page(self):
        page = self.page()
        original = copy.deepcopy(page)
        Controller._bounded_observation(page, {"output": "snapshot"})
        self.assertEqual(page, original)

    def test_raw_field_value_annotations_are_replaced_with_redacted_nodes(self):
        page = self.page()
        page["snapshot"] += '\nuid=1_5 textbox "Password" value="PASSWORD_SECRET"'
        result = Controller._bounded_observation(page, {"output": "snapshot"})
        self.assertNotIn("PASSWORD_SECRET", result["snapshot"])


if __name__ == "__main__":
    unittest.main()
