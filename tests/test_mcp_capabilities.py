"""Published catalog and adapter validation for the November 26/27 capabilities.

These use a recording pipe stand-in; no live browser, account, or worksheet is touched.
The existing test_mcp suite additionally checks emitted schemas over real stdio.
"""
import unittest

from browser_workstation.backend import SUPPORTED_KEYS
from browser_workstation.mcp_server import create_server


class RecordingClient:
    def __init__(self):
        self.calls = []

    def call(self, method, params):
        self.calls.append((method, params))
        return {"ok": True, "method": method}


class CapabilitySchemaTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.client = RecordingClient()
        self.server = create_server(self.client)
        self.tools = {tool.name: tool for tool in await self.server.list_tools()}

    def common(self):
        return dict(page_id=1, lease_token="lease", expected_epoch="epoch",
                    observation_token="observation", request_id="ordering-20261126:1")

    async def test_lease_bounds_visible_in_both_catalog_schemas(self):
        for name in ("browser_acquire", "browser_renew"):
            prop = self.tools[name].inputSchema["properties"]["ttl"]
            self.assertEqual(prop["minimum"], 1)
            self.assertEqual(prop["maximum"], 120)
            self.assertIn("1–120", prop["description"])

    async def test_action_id_restrictions_published_for_every_action(self):
        for name in ("browser_open_page", "browser_navigate", "browser_click", "browser_fill",
                     "browser_upload", "browser_press_key", "browser_drag"):
            prop = self.tools[name].inputSchema["properties"]["request_id"]
            self.assertEqual(prop["pattern"], r"^[A-Za-z0-9_.:-]+$")
            self.assertEqual((prop["minLength"], prop["maxLength"]), (1, 128))

    async def test_keyboard_catalog_lists_actual_backend_supported_keys(self):
        prop = self.tools["browser_press_key"].inputSchema["properties"]["key"]
        self.assertEqual(set(prop["enum"]), set(SUPPORTED_KEYS))
        self.assertTrue({"Space", "ArrowDown", "Control+A", "Shift+Tab"} <= set(prop["enum"]))
        self.assertFalse({"Control+W", "Alt+F4", "Meta+L", "F12", "password"} & set(prop["enum"]))

    async def test_keyboard_forwards_one_key_with_all_fences(self):
        params = dict(self.common(), key="Space", expect={"text": "Picked up"})
        await self.server.call_tool("browser_press_key", params)
        self.assertEqual(self.client.calls, [("press_key", params)])

    async def test_browser_os_or_unbounded_keyboard_input_never_reaches_pipe(self):
        for key in ("Control+W", "Alt+F4", "Meta+L", "F12", "password", "Space\nEnter", "A" * 100):
            with self.subTest(key=key):
                with self.assertRaises(Exception):
                    await self.server.call_tool("browser_press_key", dict(self.common(), key=key))
        self.assertEqual(self.client.calls, [])

    async def test_drag_forwards_two_exact_targets(self):
        params = dict(self.common(), source={"role": "button", "name": "First", "exact": True},
                      target={"role": "button", "name": "Third", "exact": True})
        await self.server.call_tool("browser_drag", params)
        self.assertEqual(self.client.calls, [("drag", params)])

    async def test_drag_rejects_script_or_uid_without_semantics(self):
        for invalid in ({"uid": "1_2"}, {"role": "button", "name": "First", "script": "bad"}):
            with self.assertRaises(Exception):
                await self.server.call_tool("browser_drag", dict(self.common(), source=invalid,
                    target={"role": "button", "name": "Third"}))
        self.assertEqual(self.client.calls, [])

    async def test_observed_uid_is_optional_bounded_and_published_for_all_target_arguments(self):
        for name, fields in (("browser_click", ("target",)), ("browser_fill", ("target",)),
                             ("browser_upload", ("target",)), ("browser_drag", ("source", "target"))):
            schema = self.tools[name].inputSchema
            for field in fields:
                with self.subTest(tool=name, field=field):
                    target = schema["$defs"][schema["properties"][field]["$ref"].split("/")[-1]]
                    self.assertEqual(set(target["required"]), {"role", "name"})
                    self.assertFalse(target["additionalProperties"])
                    uid = next(item for item in target["properties"]["uid"]["anyOf"] if item.get("type") == "string")
                    self.assertEqual((uid["minLength"], uid["maxLength"]), (1, 128))
                    self.assertEqual(uid["pattern"], r"^[A-Za-z0-9_.:-]{1,128}$")
                    self.assertIn("observation_token", uid["description"])

    async def test_observed_uid_forwarded_with_exact_semantics_and_original_fences(self):
        target = {"role": "link", "name": "Clothing partner 1", "exact": True, "uid": "12_34"}
        for method, extra in (("click", {}), ("fill", {"value": "ordinary text"}),
                              ("upload", {"file_path": "C:\\fixture\\authorized.txt"})):
            params = dict(self.common(), target=target, **extra)
            await self.server.call_tool("browser_" + method, params)
            self.assertEqual(self.client.calls[-1], (method, params))

    async def test_drag_can_disambiguate_both_ends_from_one_observation(self):
        params = dict(self.common(), source={"role": "button", "name": "Item", "exact": True, "uid": "1_1"},
                      target={"role": "button", "name": "Item", "exact": True, "uid": "1_2"})
        await self.server.call_tool("browser_drag", params)
        self.assertEqual(self.client.calls, [("drag", params)])

    async def test_legacy_targets_do_not_gain_a_null_uid_in_forwarded_arguments(self):
        target = {"role": "button", "name": "Continue", "exact": True}
        for method, extra in (("click", {}), ("fill", {"value": "ordinary text"}),
                              ("upload", {"file_path": "C:\\fixture\\authorized.txt"}),
                              ("drag", {"source": target})):
            params = dict(self.common(), target=target, **extra)
            await self.server.call_tool("browser_" + method, params)
            self.assertEqual(self.client.calls[-1], (method, params))

    async def test_invalid_uid_or_uid_without_required_semantics_never_reaches_pipe(self):
        invalid_targets = [{"role": "button", "name": "Item", "uid": uid}
                           for uid in ("", "a" * 129, "has space", "quotes\"", "line\nbreak", "nonascii-é", 123)]
        invalid_targets += [{"uid": "1_2"}, {"role": "button", "uid": "1_2"},
                            {"name": "Item", "uid": "1_2"},
                            {"role": "button", "name": "Item", "uid": "1_2", "exact": False}]
        for target in invalid_targets:
            with self.subTest(target=target):
                with self.assertRaises(Exception):
                    await self.server.call_tool("browser_click", dict(self.common(), target=target))
        self.assertEqual(self.client.calls, [])

    async def test_uid_disambiguation_cannot_omit_the_observation_fence(self):
        params = dict(self.common(), target={"role": "button", "name": "Item", "uid": "1_2"})
        del params["observation_token"]
        with self.assertRaises(Exception):
            await self.server.call_tool("browser_click", params)
        self.assertEqual(self.client.calls, [])

    async def test_subtree_schema_and_validation_disallow_unbound_uid(self):
        schema = self.tools["browser_observe"].inputSchema
        ref = next(item["$ref"] for item in schema["properties"]["subtree"]["anyOf"] if "$ref" in item)
        subtree = schema["$defs"][ref.split("/")[-1]]
        self.assertNotIn("uid", subtree["properties"])
        self.assertFalse(subtree["additionalProperties"])
        with self.assertRaises(Exception):
            await self.server.call_tool("browser_observe", dict(page_id=1,
                subtree={"role": "main", "name": "", "uid": "1_2"}))
        self.assertEqual(self.client.calls, [])

    async def test_new_keyboard_and_drag_cannot_omit_fencing(self):
        for name, args in (("browser_press_key", {"page_id": 1, "key": "Space"}),
                           ("browser_drag", {"page_id": 1, "source": {"role": "button", "name": "A"},
                                             "target": {"role": "button", "name": "B"}})):
            with self.assertRaises(Exception):
                await self.server.call_tool(name, args)
        self.assertEqual(self.client.calls, [])

    async def test_invalid_new_action_id_rejected_before_pipe_dispatch(self):
        for request_id in ('button "Submit"', "bad space", "line\nbreak", "", "a" * 129, "réquest"):
            with self.subTest(request_id=request_id):
                with self.assertRaises(Exception):
                    await self.server.call_tool("browser_press_key", dict(self.common(), request_id=request_id, key="Space"))
        self.assertEqual(self.client.calls, [])

    async def test_historical_unicode_receipt_lookup_remains_compatible(self):
        await self.server.call_tool("browser_receipt", {"request_id": "réquest"})
        self.assertEqual(self.client.calls, [("receipt", {"request_id": "réquest"})])

    async def test_renew_forwards_same_actor_fences(self):
        params = {"page_id": 1, "lease_token": "lease", "expected_epoch": "epoch", "ttl": 120}
        await self.server.call_tool("browser_renew", params)
        self.assertEqual(self.client.calls, [("renew", params)])

    async def test_renew_invalid_ttl_never_reaches_pipe(self):
        for ttl in (0, 121, -1, True, 2.5):
            with self.assertRaises(Exception):
                await self.server.call_tool("browser_renew", dict(page_id=1, lease_token="lease", expected_epoch="epoch", ttl=ttl))
        self.assertEqual(self.client.calls, [])

    async def test_compact_observation_forwards_all_selection_controls(self):
        params = dict(page_id=1, output="snapshot", max_chars=1200, offset=10, limit=20,
                      subtree={"role": "main", "name": "", "exact": True}, text_contains="adolescence",
                      context_chars=80)
        await self.server.call_tool("browser_observe", params)
        self.assertEqual(self.client.calls, [("observe", params)])

    async def test_observation_limits_in_catalog(self):
        props = self.tools["browser_observe"].inputSchema["properties"]
        self.assertEqual(props["output"]["enum"], ["both", "elements", "snapshot"])
        self.assertEqual((props["max_chars"]["minimum"], props["max_chars"]["maximum"]), (1, 65536))
        self.assertEqual((props["limit"]["minimum"], props["limit"]["maximum"]), (1, 1000))
        self.assertEqual(props["offset"]["minimum"], 0)
        self.assertEqual(props["offset"]["maximum"], 100000000)
        self.assertEqual((props["context_chars"]["minimum"], props["context_chars"]["maximum"]), (0, 2000))

    async def test_invalid_observation_controls_never_reach_pipe(self):
        for extra in ({"output": "everything"}, {"max_chars": 0}, {"max_chars": 65537}, {"offset": -1},
                      {"limit": 0}, {"limit": 1001}, {"context_chars": 2001}, {"text_contains": ""}, {"offset": 100000001}):
            with self.subTest(extra=extra):
                with self.assertRaises(Exception):
                    await self.server.call_tool("browser_observe", dict(page_id=1, **extra))
        self.assertEqual(self.client.calls, [])

    async def test_expected_tab_close_forwarded(self):
        params = dict(self.common(), target={"role": "button", "name": "Back", "exact": True},
                      expect={"tab_closed": True})
        await self.server.call_tool("browser_click", params)
        self.assertEqual(self.client.calls, [("click", params)])

    async def test_tab_close_expectation_cannot_claim_destination_text(self):
        for expect in ({"tab_closed": True, "text": "20/20"}, {"tab_closed": False}, {}):
            with self.assertRaises(Exception):
                await self.server.call_tool("browser_click", dict(self.common(),
                    target={"role": "button", "name": "Back"}, expect=expect))
        self.assertEqual(self.client.calls, [])

    async def test_closed_target_reconciliation_without_source_page(self):
        params = dict(request_id="close-1", expected_epoch="epoch", target_id="a" * 64)
        await self.server.call_tool("browser_reconcile_closed", params)
        self.assertEqual(self.client.calls, [("reconcile_closed", params)])

    async def test_live_target_reconciliation_cannot_vacuously_verify_tab_closed(self):
        with self.assertRaises(Exception):
            await self.server.call_tool("browser_reconcile", dict(request_id="unknown", observed_outcome="succeeded",
                page_id=1, expected_epoch="epoch", observation_token="obs", expect={"tab_closed": True}))
        self.assertEqual(self.client.calls, [])

    async def test_closed_target_destination_requires_complete_evidence(self):
        base = dict(request_id="close-1", expected_epoch="epoch", target_id="a" * 64)
        for extra in ({"destination_page_id": 2}, {"expect": {"text": "Saved"}},
                      {"destination_page_id": 2, "destination_observation_token": "obs", "expect": {"tab_closed": True}}):
            with self.assertRaises(Exception):
                await self.server.call_tool("browser_reconcile_closed", dict(base, **extra))
        self.assertEqual(self.client.calls, [])

    async def test_closed_target_destination_evidence_forwarded(self):
        params = dict(request_id="close-1", expected_epoch="epoch", target_id="a" * 64,
                      destination_page_id=2, destination_observation_token="obs", expect={"text": "Saved"})
        await self.server.call_tool("browser_reconcile_closed", params)
        self.assertEqual(self.client.calls, [("reconcile_closed", params)])


if __name__ == "__main__":
    unittest.main()
