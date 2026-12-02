import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
import subprocess
import sys
from unittest.mock import patch

from browser_workstation.feedback import FeedbackService
from browser_workstation.mcp_server import create_server


class FeedbackTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.log = self.root / "incidents.jsonl"
        self.service = FeedbackService(self.root, desktop_incidents=self.log, source_sha256="a"*64)
        self.addCleanup(self.service.close)

    def params(self, **extra):
        return {"report_id": "case-1", "kind": "limitation", "component": "workflow",
                "evidence": "observed", "code": "COVERAGE_PARTIAL",
                "summary": "Nested document was not represented in the observation.", **extra}

    def test_report_is_durable_and_idempotent_without_replaying_action(self):
        result = self.service.dispatch("feedback_report", self.params(), "actor-a")
        again = self.service.dispatch("feedback_report", self.params(), "actor-a")
        self.assertTrue(result["ok"])
        self.assertEqual(result["event_id"], again["event_id"])
        self.assertTrue(again["duplicate"])
        other = FeedbackService(self.root)
        try:
            self.assertEqual(len(other.list({})["reports"]), 1)
        finally:
            other.close()

    def test_conflicting_retry_cannot_replace_original_evidence(self):
        self.service.report(self.params(), "actor")
        result = self.service.dispatch("feedback_report", self.params(summary="Different"), "actor")
        self.assertFalse(result["ok"])
        self.assertIn("REPORT_CONFLICT", result["error"]["message"])
        self.assertIn("Nested", self.service.list({})["reports"][0]["summary"])

    def test_actor_scoping_and_shared_backlog(self):
        a = self.service.report(self.params(), "a")
        b = self.service.report(self.params(), "b")
        self.assertNotEqual(a["event_id"], b["event_id"])
        reports = self.service.list({})["reports"]
        self.assertEqual(len(reports), 2)
        self.assertTrue(all(len(r["actor"]) == 24 for r in reports))

    def test_patterns_redacted_and_unknown_raw_fields_rejected(self):
        message = "URL https://example.test/path?token=private and user@example.test\npassword=synthetic-secret"
        self.service.report(self.params(summary=message), "actor")
        raw = json.dumps(self.service.list({}))
        for secret in ("example.test", "synthetic-secret", "user@"):
            self.assertNotIn(secret, raw)
        result = self.service.dispatch("feedback_report", self.params(raw_snapshot="private"), "a")
        self.assertFalse(result["ok"])

    def test_automatic_failure_copies_no_raw_error_or_input(self):
        self.service.record_result("click", {"ok": False, "error": {"code": "STALE_ELEMENT",
                                   "message": "PRIVATE_PAGE_TEXT"}, "value": "PRIVATE_INPUT"}, "actor")
        raw = json.dumps(self.service.list({}))
        self.assertNotIn("PRIVATE", raw)
        self.assertIn("STALE_ELEMENT", raw)
        self.assertIn("a"*64, raw)
        self.service.record_result("observe", {"ok": True}, "actor")
        self.assertEqual(len(self.service.list({})["reports"]), 1)

    def test_automatic_logging_outage_is_nonblocking_and_counted(self):
        with patch.object(self.service, "report", side_effect=sqlite3.OperationalError("private details")):
            self.service.record_result("click", {"ok": False, "error": {"code": "TIMEOUT"}}, "actor")
        self.assertEqual(self.service.logging_failures, 1)

    def test_automatic_read_recovery_records_success_without_claiming_input_success(self):
        self.service.record_result("observe", {"ok": True,
            "recovery": {"state": "fresh_read_succeeded", "incident_ids": ["private-reference"]}}, "actor")
        report = self.service.list({})["reports"][0]
        self.assertEqual(report["kind"], "recovery")
        self.assertEqual(report["code"], "FRESH_READ_RECOVERED")
        self.assertIn("not inferred", report["summary"])
        self.assertNotIn("private-reference", json.dumps(report))

    def test_unrecognized_automatic_error_code_cannot_smuggle_content(self):
        self.service.record_result("observe", {"ok": False, "error": {"code": "PRIVATE_TOKEN_VALUE"}}, "actor")
        report = self.service.list({})["reports"][0]
        self.assertEqual(report["code"], "UNCLASSIFIED_FAILURE")
        self.assertNotIn("PRIVATE_TOKEN_VALUE", json.dumps(report))

    def test_resolution_preserves_original_and_updates_are_idempotent(self):
        event = self.service.report(self.params(), "actor")["event_id"]
        change = {"event_id": event, "update_id": "resolution-1", "state": "in_progress",
                  "note": "Fresh observation recovered the task; permanent coverage fix still pending."}
        self.service.update(change, "reviewer")
        self.assertTrue(self.service.update(change, "reviewer")["duplicate"])
        report = self.service.list({})["reports"][0]
        self.assertEqual(report["state"], "in_progress")
        self.assertEqual(len(report["updates"]), 1)
        self.assertEqual(report["summary"], self.params()["summary"])
        conflict = self.service.dispatch("feedback_update", {**change, "state": "resolved"}, "reviewer")
        self.assertFalse(conflict["ok"])

    def test_pagination_and_filters_have_no_hidden_model_or_repairs(self):
        for i in range(5):
            self.service.report(self.params(report_id=f"r-{i}", kind="idea", evidence="suggestion"), "a")
        first = self.service.list({"limit": 2, "kind": "idea"})
        second = self.service.list({"limit": 2, "after": first["next_after"], "kind": "idea"})
        self.assertTrue(first["has_more"])
        self.assertTrue(set(r["event_id"] for r in first["reports"]).isdisjoint(
                        r["event_id"] for r in second["reports"]))
        self.assertEqual(first["model_calls"], 0)
        self.assertFalse(first["automatic_fixes"])

    def test_concurrent_agent_reports_are_retained_once(self):
        def write(i):
            for _ in range(3):
                self.service.report(self.params(report_id=f"r-{i}"), f"actor-{i}")
        threads = [threading.Thread(target=write, args=(i,)) for i in range(10)]
        for t in threads: t.start()
        for t in threads: t.join()
        self.assertEqual(len(self.service.list({})["reports"]), 10)

    def test_desktop_tail_excludes_unknown_fields_and_truncated_json(self):
        event = {"component": "desktop", "code": "STALE_OBSERVATION", "at": "2026-11-28T20:00:00.000Z",
                 "event_id": "abc", "screenshot": "PRIVATE", "window_title": "PRIVATE",
                 "stage": "observe", "request_id": "https://private.test"}
        self.log.write_text(json.dumps(event) + '\n{"partial":', encoding="utf-8")
        result = self.service.list({})
        self.assertEqual(result["desktop"]["state"], "available")
        self.assertEqual(len(result["desktop"]["events"]), 1)
        self.assertNotIn("PRIVATE", json.dumps(result))
        self.assertNotIn("private.test", json.dumps(result))

    def test_validation_prevents_unbounded_or_untyped_backlog_input(self):
        for patch_values in ({"report_id": "id with spaces"}, {"summary": "x"*1001},
                             {"kind": "execute_fix"}, {"component": "windows_password"},
                             {"evidence": "confirmed_by_guess"}, {"summary": "\x00secret"}):
            with self.subTest(patch_values=patch_values):
                self.assertFalse(self.service.dispatch("feedback_report", self.params(**patch_values), "a")["ok"])
        for params in ({"limit": 101}, {"limit": True}, {"after": -1}, {"state": "anything"}):
            self.assertFalse(self.service.dispatch("feedback_list", params, "a")["ok"])


class FeedbackMCPTests(unittest.IsolatedAsyncioTestCase):
    async def test_tool_contract_routes_and_bounds(self):
        class Client:
            def __init__(self): self.calls = []
            def call(self, method, params):
                self.calls.append((method, params))
                return {"ok": True}
        client = Client()
        server = create_server(client)
        tools = {t.name: t for t in await server.list_tools()}
        self.assertEqual(len(tools), 29)
        self.assertTrue(tools["browser_feedback_list"].annotations.readOnlyHint)
        self.assertFalse(tools["browser_report_feedback"].annotations.readOnlyHint)
        self.assertTrue(tools["browser_recovery_plan"].annotations.readOnlyHint)
        params = {"report_id": "r-1", "kind": "idea", "component": "workflow",
                  "evidence": "suggestion", "code": "LESS_DUPLICATION", "summary": "Reduce repeated observations."}
        await server.call_tool("browser_report_feedback", params)
        self.assertEqual(client.calls[-1], ("feedback_report", params))
        with self.assertRaises(Exception):
            await server.call_tool("browser_feedback_list", {"limit": 101})
        await server.call_tool("browser_recovery_plan", {"page_id": 2})
        self.assertEqual(client.calls[-1], ("recovery_plan", {"page_id": 2}))

    async def test_stalled_read_retirement_is_explicit_and_bounded_by_proof_fields(self):
        class Client:
            def __init__(self): self.calls = []
            def call(self, method, params):
                self.calls.append((method, params))
                return {"ok": True}
        client = Client()
        server = create_server(client)
        for bad in ({"retire_stalled_read": True},
                    {"retire_stalled_read": True, "expected_epoch": "epoch"},
                    {"expected_epoch": "epoch", "incident_id": "incident"},
                    {"retire_stalled_read": 1, "expected_epoch": "epoch", "incident_id": "incident"}):
            with self.assertRaises(Exception):
                await server.call_tool("browser_reconnect", bad)
        self.assertEqual(client.calls, [])
        params = {"retire_stalled_read": True, "expected_epoch": "epoch", "incident_id": "incident"}
        await server.call_tool("browser_reconnect", params)
        self.assertEqual(client.calls, [("reconnect", params)])


class FeedbackCLITests(unittest.TestCase):
    def test_installed_configuration_never_silently_forks_the_shared_log(self):
        from browser_workstation.feedback import configured_state_dir
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with self.assertRaises(FileNotFoundError): configured_state_dir(root)
            config = root / "state/enrollment/broker.json"
            config.parent.mkdir(parents=True)
            for raw in ('{broken', '{}', '[]', '{"state_dir":null}', '{"state_dir":""}', ' '*16385):
                config.write_text(raw)
                with self.assertRaises(ValueError): configured_state_dir(root)
            config.write_text('{"state_dir":"state/enrollment/broker-state"}')
            self.assertEqual(configured_state_dir(root), root / "state/enrollment/broker-state")
            self.assertFalse((root / "state/enrolled-broker").exists())

    def test_old_client_fallback_logs_without_browser_or_new_credentials(self):
        with tempfile.TemporaryDirectory() as directory:
            base = [sys.executable, "-m", "browser_workstation.feedback"]
            data = {"report_id": "legacy-1", "kind": "limitation", "component": "workflow",
                    "evidence": "observed", "code": "OLD_CATALOG", "summary": "This client has an older tool schema."}
            args = ["--actor", "legacy-test", "--state-dir", directory]
            first = subprocess.run(base + ["report"] + args, input=json.dumps(data), capture_output=True, text=True, timeout=10)
            self.assertEqual(first.returncode, 0, first.stderr)
            second = subprocess.run(base + ["report"] + args, input=json.dumps(data), capture_output=True, text=True, timeout=10)
            self.assertTrue(json.loads(second.stdout)["duplicate"])
            listed = subprocess.run(base + ["list"] + args, input="{}", capture_output=True, text=True, timeout=10)
            reports = json.loads(listed.stdout)["reports"]
            self.assertEqual(len(reports), 1)
            self.assertEqual(reports[0]["code"], "OLD_CATALOG")
            invalid = subprocess.run(base + ["report"] + args, input="{" + "x"*17000, capture_output=True, text=True, timeout=10)
            self.assertEqual(invalid.returncode, 1)
            self.assertNotIn("x"*100, invalid.stdout)
