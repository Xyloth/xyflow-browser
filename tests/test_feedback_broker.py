"""Actual owned pythonw broker/pipe/MCP contract. No user profile or Chrome."""
import json
import os
import unittest

from browser_workstation.mcp_server import create_server
import test_broker_launch as broker_fixtures


@unittest.skipUnless(os.name == "nt", "Windows named-pipe acceptance")
class FeedbackBrokerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.fixture = broker_fixtures.PythonwLaunchTests(methodName="test_actual_pythonw_status_from_foreign_directory_without_browser")
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.fixture.launch()
        self.status = self.fixture.connect_status()
        self.client = self.fixture.PipeClient(pipe_name=self.fixture.pipe)
        self.fixture.clients.append(self.client)
        self.server = create_server(self.client)

    async def call(self, name, params):
        reply = await self.server.call_tool(name, params)
        content, structured = reply if isinstance(reply, tuple) else (reply, None)
        return structured or json.loads("".join(c.text for c in content if c.type == "text"))

    async def test_new_catalog_feedback_recovery_and_automatic_report_through_actual_broker(self):
        tools = await self.server.list_tools()
        self.assertEqual(len(tools), 29)
        self.assertEqual(self.status["browser_connection"]["transport"], "not_started")
        self.assertEqual(self.status["feedback"]["state"], "available")
        params = {"report_id": "owned-idea-1", "kind": "idea", "component": "workflow",
                  "evidence": "suggestion", "code": "LESS_DUPLICATION",
                  "summary": "Reduce repeated reading while preserving fresh outcome evidence."}
        first = await self.call("browser_report_feedback", params)
        second = await self.call("browser_report_feedback", params)
        self.assertTrue(first["ok"])
        self.assertTrue(second["duplicate"])
        self.assertEqual(first["event_id"], second["event_id"])
        updated = await self.call("browser_feedback_update", {
            "event_id": first["event_id"], "update_id": "triage-1",
            "state": "acknowledged", "note": "Controlled acceptance fixture only."})
        self.assertTrue(updated["ok"])
        # Invalid preflight reaches the broker but cannot start a browser.
        bad = self.client.call("acquire", {"page_id": -1})
        self.assertFalse(bad["ok"])
        listed = await self.call("browser_feedback_list", {"limit": 100})
        self.assertEqual(len(listed["reports"]), 2)
        self.assertEqual({r["kind"] for r in listed["reports"]}, {"idea", "failure"})
        incidents = await self.call("browser_recovery_status", {})
        self.assertTrue(incidents["ok"])
        self.assertTrue(incidents["incidents"])
        plan = await self.call("browser_recovery_plan", {})
        self.assertTrue(plan["ok"])
        status = await self.call("browser_status", {})
        self.assertEqual(status["product"]["tool_count"], 29)
        self.assertEqual(status["browser_connection"]["transport"], "not_started")
        self.assertEqual(status["browser_connection"]["connection_gate"]["attempt_count"], 0)
        self.assertEqual(status["model_calls"], 0)
        self.assertEqual(status["unresolved_actions"], 0)
