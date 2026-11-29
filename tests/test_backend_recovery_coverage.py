"""Snapshot coverage evidence is bounded, identity-bound, and never visibility."""
import copy
import hashlib
import unittest

from browser_workstation.backend import snapshot_coverage
from browser_workstation.errors import BrowserError


def identity(state="complete"):
    mapped = 2 if state == "complete" else 1
    return {"frames": [{"frame_id": "outer"}, {"frame_id": "child"}], "snapshot_coverage": {
        "state": state, "scope": "frame_document_roots", "reason": "frame_document_roots_represented",
        "authoritative_frame_count": 2, "mapped_frame_count": mapped, "missing_frame_count": 2-mapped,
        "snapshot_node_count": 2, "snapshot_uid_count": 2, "snapshot_document_count": mapped,
        "unmapped_node_count": 0, "full_text_guaranteed": False, "visibility_guaranteed": False,
        "frames": [{"frame_id": hashlib.sha256(name.encode()).hexdigest(), "document_present": index < mapped,
                    "snapshot_node_count": 1 if index < mapped else 0,
                    "reason": "document_root_present" if index < mapped else "document_root_not_in_snapshot"}
                   for index, name in enumerate(("outer", "child"))]}}


class CoverageContractTests(unittest.TestCase):
    def test_missing_old_backend_metadata_is_unknown(self):
        result = snapshot_coverage({"frames": [{}, {}]}, [{}, {}])
        self.assertEqual(result["state"], "unknown")
        self.assertFalse(result["visibility_guaranteed"])
        self.assertFalse(result["full_text_guaranteed"])

    def test_complete_only_means_frame_document_roots(self):
        result = snapshot_coverage(identity(), [{}, {}])
        self.assertEqual(result["state"], "complete")
        self.assertEqual(result["scope"], "frame_document_roots")
        self.assertFalse(result["full_text_guaranteed"])
        self.assertFalse(result["visibility_guaranteed"])

    def test_missing_frame_remains_partial_and_identifies_missing_root(self):
        result = snapshot_coverage(identity("partial"), [{}, {}])
        self.assertEqual(result["missing_frame_count"], 1)
        self.assertFalse(result["frames"][1]["document_present"])
        self.assertEqual(result["state"], "partial")

    def test_snapshot_changed_before_coverage_returns_unknown(self):
        result = snapshot_coverage(identity(), [{}])
        self.assertEqual(result["state"], "unknown")
        self.assertEqual(result["reason"], "snapshot_changed_before_coverage")

    def test_invalid_overclaim_or_unbound_frame_rejected(self):
        cases = [
            lambda c: c.update(visibility_guaranteed=True),
            lambda c: c.update(full_text_guaranteed=True),
            lambda c: c.update(authoritative_frame_count=12),
            lambda c: c.update(missing_frame_count=1),
            lambda c: c.update(snapshot_node_count=10001),
            lambda c: c.update(reason="https://private.invalid/?secret=secret"),
            lambda c: c["frames"][1].update(frame_id="a" * 64),
            lambda c: c["frames"][1].update(frame_id=c["frames"][0]["frame_id"]),
            lambda c: c["frames"][1].update(document_present=False),
            lambda c: c.update(state="partial"),
        ]
        for mutate in cases:
            with self.subTest(mutate=mutate):
                data = identity()
                mutate(data["snapshot_coverage"])
                with self.assertRaises(BrowserError) as error:
                    snapshot_coverage(data, [{}, {}])
                self.assertEqual(error.exception.code, "protocol_error")

    def test_extra_metadata_is_not_forwarded(self):
        data = identity()
        data["snapshot_coverage"]["secret"] = "sensitive"
        data["snapshot_coverage"]["frames"][0]["url"] = "sensitive"
        before = copy.deepcopy(data)
        result = snapshot_coverage(data, [{}, {}])
        self.assertNotIn("secret", result)
        self.assertNotIn("url", result["frames"][0])
        self.assertEqual(data, before)


if __name__ == "__main__":
    unittest.main()
