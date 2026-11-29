"""Controller tests use only a deterministic fake browser, never real accounts."""
from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest

from browser_workstation.core import Controller, CoreError
from browser_workstation.errors import BrowserError


class Clock:
    def __init__(self):
        self.value = 0.0

    def __call__(self):
        return self.value


class FaultingConnection:
    """Inject storage-write failure without altering real SQLite read state."""
    def __init__(self, connection, predicate):
        self.connection, self.predicate = connection, predicate

    def execute(self, statement, parameters=()):
        if self.predicate(statement):
            raise sqlite3.OperationalError("synthetic disk full")
        return self.connection.execute(statement, parameters)

    def __getattr__(self, name):
        return getattr(self.connection, name)


class FakeBackend:
    def __init__(self):
        self.epoch = "browser-1"
        self.pages = {1: {"page_id": 1, "url": "http://127.0.0.1/example", "title": "Fixture", "document_id": "document-1",
                          "target_id": hashlib.sha256(b"target-1").hexdigest(),
                          "snapshot": 'button "Submit"\ntextbox "Name"',
                          "elements": [{"uid": "1_1", "role": "button", "name": "Submit"},
                                       {"uid": "1_2", "role": "textbox", "name": "Name"},
                                       {"uid": "1_3", "role": "button", "name": "Upload"}]}}
        self.calls = []
        self.read_failures = []
        self.execute_error = None
        self.reconnections = 0
        self.observe_count = 0
        self.closed = False
        self.on_observe = None

    def list_pages(self):
        if self.read_failures:
            raise self.read_failures.pop(0)
        return [{"id": n, "url": p["url"], "title": p["title"]} for n, p in self.pages.items()]

    def new_page(self, url):
        self.calls.append(("open_page", None, {"url": url}))
        if self.execute_error and not self.execute_error.ambiguous:
            raise self.execute_error
        number = max(self.pages) + 1
        self.pages[number] = {"page_id": number, "url": url, "title": "New", "snapshot": "", "elements": [],
                              "document_id": f"document-{number}", "target_id": hashlib.sha256(f"target-{number}".encode()).hexdigest()}
        if self.execute_error:
            raise self.execute_error
        return {"id": number, "url": url, "title": "New"}

    def observe(self, page_id):
        self.observe_count += 1
        if self.read_failures:
            raise self.read_failures.pop(0)
        if self.on_observe:
            self.on_observe()
        if page_id not in self.pages:
            raise BrowserError("page_missing", "fixture")
        return {**copy.deepcopy(self.pages[page_id]), "epoch": self.epoch}

    def execute(self, operation, page_id, args):
        self.calls.append((operation, page_id, args))
        if self.execute_error and not self.execute_error.ambiguous:
            raise self.execute_error
        if operation == "screenshot":
            return {"image": "dummy"}
        if operation == "navigate":
            self.pages[page_id]["url"] = args["url"]
            self.pages[page_id]["document_id"] = "navigated-document"
        if operation == "click":
            self.pages[page_id]["snapshot"] += "\nSubmitted exactly once"
        if self.execute_error:
            raise self.execute_error
        return {"completed": True}

    def reconnect(self):
        self.reconnections += 1
        self.epoch = f"browser-{self.reconnections + 1}"
        return {"connected": True}

    def close(self):
        self.closed = True


class ControllerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.clock = Clock()
        self.backend = FakeBackend()
        self.core = Controller(self.backend, self.temp.name, clock=self.clock)

    def tearDown(self):
        self.core.close()
        self.temp.cleanup()

    def call(self, method, params=None, client="agent-a"):
        return self.core.dispatch(method, params or {}, client)

    def context(self, client="agent-a", ttl=60, page_id=1):
        lease = self.call("acquire", {"page_id": page_id, "ttl": ttl}, client)
        self.assertTrue(lease["ok"], lease)
        observed = self.call("observe", {"page_id": page_id}, client)
        self.assertTrue(observed["ok"], observed)
        return {"page_id": page_id, "lease_token": lease["lease_token"], "expected_epoch": observed["epoch"],
                "observation_token": observed["observation_token"]}

    def click(self, context, request="click-1", **kwargs):
        return self.call("click", {**context, "request_id": request, "target": {"role": "button", "name": "Submit"}, **kwargs})

    def test_status_has_no_mutation(self):
        result = self.call("status")
        self.assertTrue(result["ok"])
        self.assertFalse(result["paused"])
        self.assertEqual(self.backend.calls, [])

    def test_large_unicode_observation_is_bounded_without_truncating_names(self):
        name = "漢🚀" * 1600
        self.backend.pages[1]["elements"] = [{"uid": f"1_{i}", "role": "button", "name": name} for i in range(200)]
        self.backend.pages[1]["snapshot"] = (name + "\n") * 200
        result = self.call("observe", {"page_id": 1})
        self.assertTrue(result["ok"], result)
        wire = json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self.assertLess(len(wire), 180 * 1024)
        page = result["page"]
        self.assertTrue(page["truncated"])
        self.assertEqual(page["matched_count"], 200)
        self.assertGreater(page["returned_count"], 0)
        self.assertLess(page["returned_count"], 200)
        self.assertTrue(all(element["name"] == name for element in page["elements"]))
        self.assertNotIn("page", self.core._observations[result["observation_token"]])

    def test_filter_finds_late_target_in_large_page_and_can_act(self):
        name = "漢🚀" * 1600
        elements = [{"uid": f"1_{i}", "role": "button", "name": name} for i in range(200)]
        elements += [{"uid": "1_final", "role": "button", "name": "Needle target"},
                     {"uid": "1_other_role", "role": "heading", "name": "Needle target"}]
        self.backend.pages[1]["elements"] = elements
        self.backend.pages[1]["snapshot"] = (name + "\n") * 200
        lease = self.call("acquire", {"page_id": 1})
        result = self.call("observe", {"page_id": 1, "role": "button", "name_contains": "nEEdLe"})
        self.assertTrue(result["ok"])
        self.assertEqual(result["page"]["matched_count"], 1)
        self.assertEqual(result["page"]["returned_count"], 1)
        self.assertTrue(result["page"]["filtered"])
        self.assertFalse(result["page"]["truncated"])
        self.assertEqual(result["page"]["elements"][0]["name"], "Needle target")
        context = {"page_id": 1, "lease_token": lease["lease_token"], "expected_epoch": result["epoch"],
                   "observation_token": result["observation_token"]}
        outcome = self.click(context, target={"role": "button", "name": "Needle target"})
        self.assertTrue(outcome["ok"], outcome)
        self.assertEqual(self.backend.calls[0][2]["uid"], "1_final")

    def test_bounded_excerpt_cannot_hide_ambiguous_target_from_preflight(self):
        name = "漢🚀" * 1600
        self.backend.pages[1]["elements"] = [{"uid": f"1_{i}", "role": "button", "name": name} for i in range(200)]
        context = self.context()
        self.assertEqual(self.click(context, target={"role": "button", "name": name})["error"]["code"], "AMBIGUOUS_TARGET")
        self.assertEqual(self.backend.calls, [])

    def test_observation_filters_reject_wrong_types_and_oversized_values(self):
        for fields in ({"role": ""}, {"role": "x" * 101}, {"name_contains": True}, {"name_contains": "x" * 1001}):
            with self.subTest(fields=fields):
                self.assertEqual(self.call("observe", {"page_id": 1, **fields})["error"]["code"], "INVALID_ARGUMENT")

    def test_single_state_directory_owner(self):
        with self.assertRaises(CoreError) as caught:
            Controller(FakeBackend(), self.temp.name)
        self.assertEqual(caught.exception.code, "STATE_BUSY")

    def test_one_client_lease_fences_other(self):
        self.context()
        result = self.call("acquire", {"page_id": 1}, "agent-b")
        self.assertEqual(result["error"]["code"], "LEASE_BUSY")

    def test_parallel_lease_requests_have_single_winner(self):
        barrier = threading.Barrier(3)
        results = []
        def acquire(client):
            barrier.wait()
            results.append(self.call("acquire", {"page_id": 1}, client))
        threads = [threading.Thread(target=acquire, args=(c,)) for c in ["agent-a", "agent-b"]]
        for thread in threads:
            thread.start()
        barrier.wait()
        for thread in threads:
            thread.join()
        self.assertEqual(sum(r["ok"] for r in results), 1)

    def test_release_requires_owner_and_token(self):
        context = self.context()
        result = self.call("release", {"page_id": 1, "lease_token": context["lease_token"]}, "agent-b")
        self.assertEqual(result["error"]["code"], "LEASE_INVALID")
        self.assertTrue(self.call("release", {"page_id": 1, "lease_token": context["lease_token"]})["ok"])

    def test_expired_lease_cannot_mutate(self):
        context = self.context(ttl=2)
        self.clock.value = 3
        self.assertEqual(self.click(context)["error"]["code"], "LEASE_INVALID")
        self.assertEqual(self.backend.calls, [])

    def test_lease_fencing_changes_after_expiry(self):
        old = self.context(ttl=2)
        self.clock.value = 3
        new = self.context()
        self.assertNotEqual(old["lease_token"], new["lease_token"])
        old["observation_token"] = new["observation_token"]
        self.assertEqual(self.click(old)["error"]["code"], "LEASE_INVALID")

    def test_observation_expires(self):
        context = self.context()
        self.clock.value = 31
        self.assertEqual(self.click(context)["error"]["code"], "STALE_OBSERVATION")

    def test_other_client_observation_rejected(self):
        context = self.context()
        observed = self.call("observe", {"page_id": 1}, "agent-b")
        context["observation_token"] = observed["observation_token"]
        self.assertEqual(self.click(context)["error"]["code"], "STALE_OBSERVATION")

    def test_fresh_locator_replaces_stale_uid(self):
        context = self.context()
        self.backend.pages[1]["elements"][0]["uid"] = "99_3"
        result = self.click(context, expect={"text": "Submitted exactly once"})
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.backend.calls[0][2]["uid"], "99_3")
        self.assertTrue(result["receipt"]["outcome_verified"])

    def test_ambiguous_locator_never_clicks(self):
        context = self.context()
        self.backend.pages[1]["elements"].append({"uid": "1_4", "role": "button", "name": "Submit"})
        result = self.click(context)
        self.assertEqual(result["error"]["code"], "AMBIGUOUS_TARGET")
        self.assertEqual(self.backend.calls, [])

    def test_missing_locator_never_clicks(self):
        context = self.context()
        self.backend.pages[1]["elements"][0]["name"] = "Different"
        self.assertEqual(self.click(context)["error"]["code"], "TARGET_NOT_FOUND")

    def test_disabled_locator_never_clicks(self):
        context = self.context()
        self.backend.pages[1]["elements"][0]["disabled"] = True
        self.assertEqual(self.click(context)["error"]["code"], "TARGET_UNAVAILABLE")

    def test_raw_uid_is_not_accepted(self):
        context = self.context()
        self.assertEqual(self.click(context, target={"uid": "1_1"})["error"]["code"], "INVALID_TARGET")

    def test_navigation_since_observation_invalidates_intent(self):
        context = self.context()
        self.backend.pages[1]["url"] = "https://other.example/"
        self.assertEqual(self.click(context)["error"]["code"], "PAGE_CHANGED")
        self.assertEqual(self.backend.calls, [])

    def test_same_url_document_replacement_invalidates_intent(self):
        context = self.context()
        self.backend.pages[1]["document_id"] = "replacement-document"
        self.assertEqual(self.click(context)["error"]["code"], "PAGE_CHANGED")
        self.assertEqual(self.backend.calls, [])

    def test_child_frame_origin_change_invalidates_top_level_intent(self):
        # Backend document_id hashes the CDP target plus every frame's ID,
        # loader ID and URL. The main document need not navigate for a child
        # origin switch to invalidate the observation's entire frame identity.
        frames = [["main-frame", "main-loader", self.backend.pages[1]["url"]],
                  ["child-frame", "child-loader", "https://form.example.test/input"]]
        def identity():
            return hashlib.sha256(json.dumps(["target-1", frames]).encode()).hexdigest()
        self.backend.pages[1]["document_id"] = identity()
        context = self.context()
        frames[1][2] = "https://different.example.test/input"
        self.backend.pages[1]["document_id"] = identity()
        self.assertEqual(self.click(context)["error"]["code"], "PAGE_CHANGED")
        self.assertEqual(self.backend.calls, [])

    def test_backend_frame_origin_denial_during_preflight_is_terminal(self):
        context = self.context()
        def deny_frame():
            raise BrowserError("access_denied", "Cross-origin frame interaction is not enrolled.")
        self.backend.on_observe = deny_frame
        result = self.click(context)
        self.assertEqual(result["error"]["code"], "ACCESS_DENIED")
        self.assertFalse(result["error"]["retryable"])
        self.assertEqual(self.backend.reconnections, 0)
        self.assertEqual(self.backend.calls, [])
        self.assertEqual(self.call("receipt", {"request_id": "click-1"})["error"]["code"], "REQUEST_NOT_FOUND")

    def test_document_identity_disappearing_invalidates_intent(self):
        context = self.context()
        del self.backend.pages[1]["document_id"]
        self.assertEqual(self.click(context)["error"]["code"], "PAGE_CHANGED")
        self.assertEqual(self.backend.calls, [])

    def test_lease_expiry_during_preflight_prevents_action(self):
        context = self.context(ttl=2)
        self.backend.on_observe = lambda: setattr(self.clock, "value", 3)
        self.assertEqual(self.click(context)["error"]["code"], "LEASE_INVALID")
        self.assertEqual(self.backend.calls, [])

    def test_observation_expiry_during_preflight_prevents_action(self):
        context = self.context(ttl=60)
        self.backend.on_observe = lambda: setattr(self.clock, "value", 31)
        self.assertEqual(self.click(context)["error"]["code"], "STALE_OBSERVATION")
        self.assertEqual(self.backend.calls, [])

    def test_client_recovery_fences_only_departed_actor(self):
        departed = self.context()
        self.backend.pages[2] = {**copy.deepcopy(self.backend.pages[1]), "page_id": 2}
        surviving = self.context(client="agent-b", page_id=2)
        result = self.core.recover_client("agent-a")
        self.assertEqual(result, {"ok": True, "fenced_leases": 1, "fenced_observations": 1})
        self.assertEqual(self.click(departed)["error"]["code"], "LEASE_INVALID")
        self.assertTrue(self.call("click", {**surviving, "request_id": "surviving-1",
                                           "target": {"role": "button", "name": "Submit"}}, "agent-b")["ok"])
        recovered = self.context()
        self.assertNotEqual(recovered["lease_token"], departed["lease_token"])

    def test_client_recovery_preserves_unknown_receipts_and_barrier(self):
        context = self.context()
        self.backend.execute_error = BrowserError("timeout", "fixture", ambiguous=True)
        self.click(context)
        self.core.recover_client("agent-a")
        recovered = self.context()
        self.assertEqual(self.call("receipt", {"request_id": "click-1"})["receipt"]["state"], "unknown")
        self.assertEqual(self.click(recovered, request="click-2")["error"]["code"], "UNRESOLVED_ACTION")
        self.assertTrue(self.click(context)["replayed"])
        self.assertEqual(len(self.backend.calls), 1)

    def test_client_recovery_is_not_a_public_method(self):
        self.assertEqual(self.call("recover_client", {"client_id": "agent-a"})["error"]["code"], "UNKNOWN_METHOD")

    def test_backend_epoch_change_invalidates_existing_lease(self):
        context = self.context()
        self.backend.epoch = "new-browser"
        self.assertEqual(self.click(context)["error"]["code"], "STALE_EPOCH")
        self.assertEqual(self.backend.calls, [])

    def test_reconnect_invalidates_every_token(self):
        context = self.context()
        result = self.call("reconnect")
        self.assertTrue(result["ok"])
        self.assertNotEqual(result["epoch"], context["expected_epoch"])
        self.assertEqual(self.click(context)["error"]["code"], "STALE_EPOCH")

    def test_read_disconnection_requires_explicit_connection_review(self):
        self.backend.read_failures = [BrowserError("disconnected", "fixture")]
        result = self.call("list_pages")
        self.assertFalse(result["ok"], result)
        self.assertEqual(result["recovery"]["state"], "connection_review")
        self.assertEqual(self.backend.reconnections, 0)

    def test_read_retries_are_bounded(self):
        self.backend.read_failures = [BrowserError("timeout", "fixture") for _ in range(3)]
        result = self.call("list_pages")
        self.assertFalse(result["ok"])
        self.assertEqual(self.backend.reconnections, 0)
        self.assertEqual(len(self.backend.read_failures), 2)

    def test_denial_read_is_never_retried(self):
        self.backend.read_failures = [BrowserError("access_denied", "fixture")]
        result = self.call("list_pages")
        self.assertEqual(result["error"]["code"], "ACCESS_DENIED")
        self.assertEqual(self.backend.reconnections, 0)

    def test_unauthenticated_read_is_never_retried(self):
        self.backend.read_failures = [BrowserError("authentication_required", "fixture")]
        result = self.call("list_pages")
        self.assertEqual(result["error"]["code"], "AUTHENTICATION_REQUIRED")
        self.assertEqual(self.backend.reconnections, 0)

    def test_mutation_timeout_after_effect_becomes_unknown_no_retry(self):
        context = self.context()
        self.backend.execute_error = BrowserError("timeout", "dummy-private-text", ambiguous=True)
        result = self.click(context)
        self.assertEqual(result["receipt"]["state"], "unknown")
        self.assertEqual(len(self.backend.calls), 1)
        self.assertEqual(self.backend.pages[1]["snapshot"].count("Submitted exactly once"), 1)
        replay = self.click(context)
        self.assertTrue(replay["replayed"])
        self.assertFalse(replay["dispatched"])
        self.assertEqual(len(self.backend.calls), 1)
        self.assertNotIn("dummy-private-text", json.dumps(result))

    def test_known_rejection_records_failure_without_retry(self):
        context = self.context()
        self.backend.execute_error = BrowserError("access_denied", "fixture", ambiguous=False)
        result = self.click(context)
        self.assertEqual(result["receipt"]["state"], "failed")
        self.assertEqual(len(self.backend.calls), 1)
        self.assertNotIn("Submitted exactly once", self.backend.pages[1]["snapshot"])

    def test_post_dispatch_denial_is_terminal_and_keeps_unknown_barrier(self):
        context = self.context()
        self.backend.execute_error = BrowserError("access_denied", "fixture", ambiguous=True)
        result = self.click(context)
        self.assertEqual(result["receipt"]["state"], "unknown")
        self.assertEqual(result["error"]["code"], "ACCESS_DENIED")
        self.assertFalse(result["error"]["retryable"])
        self.assertEqual(self.backend.reconnections, 0)
        observed = self.call("observe", {"page_id": 1})
        fresh = {**context, "observation_token": observed["observation_token"]}
        self.assertEqual(self.click(fresh, request="click-2")["error"]["code"], "UNRESOLVED_ACTION")
        self.assertEqual(len(self.backend.calls), 1)

    def test_duplicate_success_is_not_reexecuted(self):
        context = self.context()
        first = self.click(context)
        second = self.click(context)
        self.assertTrue(first["ok"])
        self.assertTrue(second["replayed"])
        self.assertEqual(len(self.backend.calls), 1)

    def test_conflicting_duplicate_reaches_ownership_check(self):
        context = self.context()
        self.click(context)
        second = self.click(context, target={"role": "button", "name": "Upload"})
        self.assertEqual(second["error"]["code"], "REQUEST_CONFLICT")

    def test_cross_client_duplicate_rejected_with_otherwise_valid_body(self):
        context = self.context()
        self.click(context)
        second = self.call("click", {**context, "request_id": "click-1", "target": {"role": "button", "name": "Submit"}}, "agent-b")
        self.assertEqual(second["error"]["code"], "REQUEST_OWNER_MISMATCH")

    def test_completed_input_requires_new_observation_for_next_action(self):
        context = self.context()
        self.click(context)
        self.assertEqual(self.click(context, request="click-2")["error"]["code"], "STALE_OBSERVATION")

    def test_missing_postcondition_is_not_claimed_verified(self):
        result = self.click(self.context())
        self.assertTrue(result["ok"])
        self.assertFalse(result["receipt"]["outcome_verified"])
        self.assertEqual(result["verification"], "tool_returned_only")

    def test_postcondition_navigation_allows_new_document_on_same_target(self):
        context = self.context()
        result = self.call("navigate", {**context, "request_id": "navigate-1", "url": "http://127.0.0.1/next",
                                         "expect": {"url": "http://127.0.0.1/next"}})
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["receipt"]["outcome_verified"])
        self.assertEqual(result["receipt"]["target_id"], self.backend.pages[1]["target_id"])

    def test_postcondition_reused_page_id_cannot_verify_other_target(self):
        original = self.backend.execute
        def execute(*args):
            result = original(*args)
            self.backend.pages[1]["target_id"] = hashlib.sha256(b"replacement-target").hexdigest()
            return result
        self.backend.execute = execute
        result = self.click(self.context(), expect={"text": "Submitted exactly once"})
        self.assertEqual(result["receipt"]["state"], "unknown")
        self.assertFalse(result["receipt"]["outcome_verified"])

    def test_failed_postcondition_never_retries_mutation(self):
        result = self.click(self.context(), expect={"text": "Never appears"})
        self.assertEqual(result["receipt"]["state"], "unknown")
        self.assertEqual(result["error"]["code"], "POSTCONDITION_UNCONFIRMED")
        self.assertEqual(len(self.backend.calls), 1)

    def test_postcondition_read_failure_remains_unknown(self):
        original = self.backend.execute
        def execute(*args):
            result = original(*args)
            self.backend.read_failures = [BrowserError("access_denied", "fixture")]
            return result
        self.backend.execute = execute
        result = self.click(self.context(), expect={"text": "Submitted"})
        self.assertEqual(result["receipt"]["state"], "unknown")
        self.assertEqual(len(self.backend.calls), 1)

    def test_malformed_backend_success_remains_unknown(self):
        original = self.backend.execute
        def execute(*args):
            original(*args)
            return None
        self.backend.execute = execute
        result = self.click(self.context())
        self.assertFalse(result["ok"])
        self.assertEqual(result["receipt"]["state"], "unknown")
        self.assertEqual(len(self.backend.calls), 1)

    def test_journal_insert_failure_never_dispatches(self):
        context = self.context()
        self.core._db = FaultingConnection(self.core._db, lambda sql: sql.startswith("INSERT INTO actions"))
        result = self.click(context)
        self.assertEqual(result["error"]["code"], "JOURNAL_UNAVAILABLE")
        self.assertFalse(result["error"]["ambiguous"])
        self.assertEqual(self.backend.calls, [])
        self.assertFalse(self.call("status")["journal_available"])
        self.assertEqual(self.click(context, request="click-2")["error"]["code"], "JOURNAL_UNAVAILABLE")

    def test_journal_inflight_failure_never_dispatches_and_preserves_prepared(self):
        context = self.context()
        self.core._db = FaultingConnection(self.core._db, lambda sql: sql.startswith("UPDATE actions SET state='in_flight'"))
        result = self.click(context)
        self.assertEqual(result["error"]["code"], "JOURNAL_UNAVAILABLE")
        self.assertEqual(self.backend.calls, [])
        self.assertEqual(self.call("receipt", {"request_id": "click-1"})["receipt"]["state"], "prepared")
        self.assertEqual(self.call("status")["unresolved_actions"], 1)

    def test_journal_completion_failure_blocks_new_ids_and_recovers_unknown(self):
        context = self.context()
        self.core._db = FaultingConnection(self.core._db, lambda sql: sql.startswith("UPDATE actions SET state=?"))
        result = self.click(context)
        self.assertEqual(result["error"]["code"], "JOURNAL_UNAVAILABLE")
        self.assertTrue(result["error"]["ambiguous"])
        self.assertEqual(len(self.backend.calls), 1)
        self.assertEqual(self.call("receipt", {"request_id": "click-1"})["receipt"]["state"], "in_flight")
        self.assertEqual(self.click(context, request="click-2")["error"]["code"], "JOURNAL_UNAVAILABLE")
        self.assertTrue(self.click(context)["replayed"])
        self.core.close()
        self.core = Controller(self.backend, self.temp.name, clock=self.clock)
        recovered = self.context()
        self.assertEqual(self.call("receipt", {"request_id": "click-1"})["receipt"]["state"], "unknown")
        self.assertEqual(self.click(recovered, request="click-3")["error"]["code"], "UNRESOLVED_ACTION")
        self.assertEqual(len(self.backend.calls), 1)

    def test_durable_pending_action_blocks_new_id_without_restart(self):
        context = self.context()
        self.core._db.execute("INSERT INTO actions(request_id,client_id,operation,page_id,state,created,updated) VALUES(?,?,?,?,?,?,?)",
                              ("pending-1", "agent-a", "click", 1, "in_flight", 1.0, 1.0))
        self.assertEqual(self.click(context)["error"]["code"], "UNRESOLVED_ACTION")
        self.assertEqual(self.backend.calls, [])

    def test_fill_secret_and_url_not_in_database(self):
        secret = "SYNTHETIC_PASSWORD_FOR_LEAK_TEST_12345"
        context = self.context()
        result = self.call("fill", {**context, "request_id": "fill-1", "target": {"role": "textbox", "name": "Name"}, "value": secret})
        self.assertTrue(result["ok"])
        for path in Path(self.temp.name).glob("actions.sqlite*"):
            content = path.read_bytes()
            self.assertNotIn(secret.encode(), content)
            self.assertNotIn(b"127.0.0.1/example", content)

    def test_fill_duplicate_detects_different_secret_without_persisting_hash(self):
        context = self.context()
        params = {**context, "request_id": "fill-1", "target": {"role": "textbox", "name": "Name"}, "value": "dummy-one"}
        self.assertTrue(self.call("fill", params)["ok"])
        params["value"] = "dummy-two"
        self.assertEqual(self.call("fill", params)["error"]["code"], "REQUEST_CONFLICT")

    def test_invalid_unicode_cannot_strand_prepared_action(self):
        context = self.context()
        params = {**context, "request_id": "fill-unicode", "target": {"role": "textbox", "name": "Name"}, "value": "\ud800"}
        self.assertEqual(self.call("fill", params)["error"]["code"], "INVALID_ARGUMENT")
        self.assertEqual(self.call("receipt", {"request_id": "fill-unicode"})["error"]["code"], "REQUEST_NOT_FOUND")
        self.assertEqual(self.backend.calls, [])

    def test_pause_blocks_mutations_but_not_read(self):
        context = self.context()
        self.assertTrue(self.call("pause")["paused"])
        self.assertEqual(self.click(context)["error"]["code"], "PAUSED")
        self.assertTrue(self.call("observe", {"page_id": 1})["ok"])
        self.assertTrue(self.call("resume")["ok"])
        self.assertEqual(self.click(context)["error"]["code"], "LEASE_INVALID")

    def test_pause_survives_restart(self):
        self.call("pause")
        self.core.close()
        self.core = Controller(self.backend, self.temp.name, clock=self.clock)
        self.assertTrue(self.call("status")["paused"])

    def test_prepared_and_inflight_recovered_as_unknown(self):
        db = sqlite3.connect(Path(self.temp.name) / "actions.sqlite")
        try:
            for i, state in enumerate(["prepared", "in_flight"]):
                db.execute("INSERT INTO actions(request_id,client_id,operation,page_id,state,created,updated) VALUES(?,?,?,?,?,?,?)",
                           (f"orphan-{i}", "agent-a", "click", 1, state, 1.0, 1.0))
            db.commit()
        finally:
            db.close()
        old_epoch = self.core.epoch
        self.core.close()
        self.core = Controller(FakeBackend(), self.temp.name, clock=self.clock)
        self.assertNotEqual(old_epoch, self.core.epoch)
        for i in range(2):
            result = self.call("receipt", {"request_id": f"orphan-{i}"})
            self.assertEqual(result["receipt"]["state"], "unknown")
            self.assertEqual(result["receipt"]["error_code"], "BROKER_RESTART")
        self.assertEqual(len(self.call("status")["unresolved_receipts"]), 2)

    def test_completed_duplicate_after_restart_never_replays(self):
        context = self.context()
        self.click(context)
        self.core.close()
        self.backend = FakeBackend()
        self.core = Controller(self.backend, self.temp.name, clock=self.clock)
        replay = self.click(context)
        self.assertTrue(replay["replayed"])
        self.assertEqual(replay["payload_match"], "not_available_after_restart")
        self.assertEqual(self.backend.calls, [])

    def test_reconcile_requires_fresh_same_client_observation(self):
        context = self.context()
        self.backend.execute_error = BrowserError("timeout", "fixture", True)
        self.click(context)
        result = self.call("reconcile", {"request_id": "click-1", "observed_outcome": "succeeded", "page_id": 1,
                                         "expected_epoch": context["expected_epoch"], "observation_token": context["observation_token"]})
        self.assertEqual(result["error"]["code"], "STALE_OBSERVATION")

    def test_reconcile_client_report_does_not_enable_replay(self):
        context = self.context()
        self.backend.execute_error = BrowserError("timeout", "fixture", True)
        self.click(context)
        observed = self.call("observe", {"page_id": 1})
        result = self.call("reconcile", {"request_id": "click-1", "observed_outcome": "not_executed", "page_id": 1,
                                         "expected_epoch": observed["epoch"], "observation_token": observed["observation_token"]})
        self.assertTrue(result["ok"])
        self.assertFalse(result["automatic_replay_allowed"])
        self.assertEqual(result["receipt"]["reconciliation"], "not_executed")
        self.assertTrue(self.click(context)["replayed"])
        self.assertEqual(len(self.backend.calls), 1)

    def test_unknown_action_blocks_new_id_until_reconciliation(self):
        context = self.context()
        self.backend.execute_error = BrowserError("timeout", "fixture", True)
        self.click(context)
        observed = self.call("observe", {"page_id": 1})
        fresh_context = {**context, "observation_token": observed["observation_token"]}
        self.assertEqual(self.click(fresh_context, request="click-2")["error"]["code"], "UNRESOLVED_ACTION")
        self.assertEqual(len(self.backend.calls), 1)
        reconciled = self.call("reconcile", {"request_id": "click-1", "observed_outcome": "succeeded", "page_id": 1,
                                             "expected_epoch": observed["epoch"], "observation_token": observed["observation_token"],
                                             "expect": {"text": "Submitted exactly once"}})
        self.assertTrue(reconciled["ok"], reconciled)
        self.assertTrue(reconciled["receipt"]["outcome_verified"])
        self.assertEqual(self.call("status")["unresolved_actions"], 0)
        self.assertEqual(len(self.backend.calls), 1)

    def test_reconciliation_postcondition_failure_does_not_clear_barrier(self):
        context = self.context()
        self.backend.execute_error = BrowserError("timeout", "fixture", True)
        self.click(context)
        observed = self.call("observe", {"page_id": 1})
        result = self.call("reconcile", {"request_id": "click-1", "observed_outcome": "succeeded", "page_id": 1,
                                         "expected_epoch": observed["epoch"], "observation_token": observed["observation_token"],
                                         "expect": {"text": "Unobserved result"}})
        self.assertEqual(result["error"]["code"], "POSTCONDITION_UNCONFIRMED")
        self.assertEqual(self.call("status")["unresolved_actions"], 1)

    def test_reconciliation_expired_during_read_preserves_unknown(self):
        context = self.context()
        self.backend.execute_error = BrowserError("timeout", "fixture", True)
        self.click(context)
        observed = self.call("observe", {"page_id": 1})
        self.backend.on_observe = lambda: setattr(self.clock, "value", 31)
        result = self.call("reconcile", {"request_id": "click-1", "observed_outcome": "succeeded", "page_id": 1,
                                         "expected_epoch": observed["epoch"], "observation_token": observed["observation_token"],
                                         "expect": {"text": "Submitted exactly once"}})
        self.assertEqual(result["error"]["code"], "STALE_OBSERVATION")
        self.assertEqual(self.call("status")["unresolved_actions"], 1)

    def test_reconciliation_write_failure_does_not_partially_release_barrier(self):
        context = self.context()
        self.backend.execute_error = BrowserError("timeout", "fixture", True)
        self.click(context)
        observed = self.call("observe", {"page_id": 1})
        self.core._db = FaultingConnection(self.core._db, lambda sql: sql.startswith("UPDATE actions SET reconciliation="))
        result = self.call("reconcile", {"request_id": "click-1", "observed_outcome": "succeeded", "page_id": 1,
                                         "expected_epoch": observed["epoch"], "observation_token": observed["observation_token"],
                                         "expect": {"text": "Submitted exactly once"}})
        self.assertEqual(result["error"]["code"], "JOURNAL_UNAVAILABLE")
        receipt = self.call("receipt", {"request_id": "click-1"})["receipt"]
        self.assertEqual(receipt["state"], "unknown")
        self.assertIsNone(receipt["reconciliation"])
        self.assertEqual(self.call("status")["unresolved_actions"], 1)

    def test_reused_page_id_after_restart_cannot_clear_original_target_unknown(self):
        self.backend.execute_error = BrowserError("timeout", "fixture", True)
        original = self.click(self.context())["receipt"]
        self.core.close()
        self.backend = FakeBackend()
        self.backend.pages[1]["target_id"] = hashlib.sha256(b"unrelated-target").hexdigest()
        self.backend.pages[1]["snapshot"] = "Submitted exactly once"
        self.core = Controller(self.backend, self.temp.name, clock=self.clock)
        observed = self.call("observe", {"page_id": 1})
        params = {"request_id": "click-1", "observed_outcome": "succeeded", "page_id": 1,
                  "expected_epoch": observed["epoch"], "observation_token": observed["observation_token"]}
        denied = self.call("reconcile", {**params, "expect": {"text": "Submitted exactly once"}})
        self.assertEqual(denied["error"]["code"], "RECONCILIATION_TARGET_MISMATCH")
        self.assertEqual(self.call("receipt", {"request_id": "click-1"})["receipt"]["target_id"], original["target_id"])
        self.assertEqual(self.call("status")["unresolved_actions"], 1)
        reported = self.call("reconcile", params)
        self.assertFalse(reported["ok"])
        self.assertEqual(reported["error"]["code"], "RECONCILIATION_TARGET_MISMATCH")
        self.assertIsNone(self.call("receipt", {"request_id": "click-1"})["receipt"]["reconciliation"])

    def test_same_target_after_restart_can_verify_changed_document(self):
        self.backend.execute_error = BrowserError("timeout", "fixture", True)
        self.click(self.context())
        self.core.close()
        self.backend.pages[1]["document_id"] = "new-document-same-target"
        self.backend.pages[1]["url"] = "http://127.0.0.1/receipt"
        self.core = Controller(self.backend, self.temp.name, clock=self.clock)
        observed = self.call("observe", {"page_id": 1})
        result = self.call("reconcile", {"request_id": "click-1", "observed_outcome": "succeeded", "page_id": 1,
                                         "expected_epoch": observed["epoch"], "observation_token": observed["observation_token"],
                                         "expect": {"text": "Submitted exactly once"}})
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["receipt"]["outcome_verified"])

    def test_same_target_renumbered_after_restart_retains_unknown_barrier(self):
        self.backend.execute_error = BrowserError("timeout", "fixture", True)
        self.click(self.context())
        self.core.close()
        self.backend.pages[7] = {**self.backend.pages.pop(1), "page_id": 7}
        self.backend.execute_error = None
        self.core = Controller(self.backend, self.temp.name, clock=self.clock)
        context = self.context(page_id=7)
        self.assertEqual(self.click(context, request="click-2")["error"]["code"], "UNRESOLVED_ACTION")
        result = self.call("reconcile", {"request_id": "click-1", "observed_outcome": "succeeded", "page_id": 7,
                                         "expected_epoch": context["expected_epoch"], "observation_token": context["observation_token"],
                                         "expect": {"text": "Submitted exactly once"}})
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["receipt"]["outcome_verified"])
        self.assertEqual(len(self.backend.calls), 1)

    def test_different_target_reusing_old_number_does_not_inherit_barrier(self):
        self.backend.execute_error = BrowserError("timeout", "fixture", True)
        self.click(self.context())
        self.core.close()
        self.backend = FakeBackend()
        self.backend.pages[1]["target_id"] = hashlib.sha256(b"different-new-target").hexdigest()
        self.core = Controller(self.backend, self.temp.name, clock=self.clock)
        result = self.click(self.context(), request="new-target-action")
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.call("receipt", {"request_id": "click-1"})["receipt"]["state"], "unknown")
        self.assertEqual(len(self.backend.calls), 1)

    def test_legacy_database_migration_keeps_targetless_unknown_unverified(self):
        self.core.close()
        db = sqlite3.connect(Path(self.temp.name) / "actions.sqlite")
        try:
            db.execute("DROP TABLE actions")
            db.execute("CREATE TABLE actions (request_id TEXT PRIMARY KEY, client_id TEXT NOT NULL, operation TEXT NOT NULL, "
                       "page_id INTEGER, state TEXT NOT NULL, error_code TEXT, verified INTEGER NOT NULL DEFAULT 0, "
                       "created REAL NOT NULL, updated REAL NOT NULL, reconciliation TEXT, attempts INTEGER NOT NULL DEFAULT 0)")
            db.execute("INSERT INTO actions(request_id,client_id,operation,page_id,state,created,updated) VALUES(?,?,?,?,?,?,?)",
                       ("legacy-1", "agent-a", "click", 1, "in_flight", 1.0, 1.0))
            db.commit()
        finally:
            db.close()
        self.core = Controller(self.backend, self.temp.name, clock=self.clock)
        observed = self.call("observe", {"page_id": 1})
        result = self.call("reconcile", {"request_id": "legacy-1", "observed_outcome": "succeeded", "page_id": 1,
                                         "expected_epoch": observed["epoch"], "observation_token": observed["observation_token"],
                                         "expect": {"text": "Submit"}})
        self.assertEqual(result["error"]["code"], "RECONCILIATION_IDENTITY_UNPROVEN")
        receipt = self.call("receipt", {"request_id": "legacy-1"})["receipt"]
        self.assertIsNone(receipt["target_id"])
        self.assertEqual(receipt["state"], "unknown")
        self.assertFalse(receipt["outcome_verified"])

    def test_unknown_open_blocks_another_new_page_attempt(self):
        self.backend.execute_error = BrowserError("timeout", "fixture", True)
        params = {"request_id": "open-1", "expected_epoch": self.core.epoch, "url": "http://127.0.0.1/new"}
        self.assertEqual(self.call("open_page", params)["receipt"]["state"], "unknown")
        params["request_id"] = "open-2"
        self.assertEqual(self.call("open_page", params)["error"]["code"], "UNRESOLVED_ACTION")
        self.assertEqual(len(self.backend.calls), 1)
        self.assertEqual(len(self.backend.pages), 2)

    def test_cross_client_receipt_is_not_disclosed(self):
        self.click(self.context())
        self.assertEqual(self.call("receipt", {"request_id": "click-1"}, "agent-b")["error"]["code"], "REQUEST_OWNER_MISMATCH")

    def test_open_page_idempotence(self):
        params = {"request_id": "open-1", "expected_epoch": self.core.epoch, "url": "http://127.0.0.1/new"}
        self.assertTrue(self.call("open_page", params)["ok"])
        self.assertTrue(self.call("open_page", params)["replayed"])
        self.assertEqual(len(self.backend.calls), 1)

    def test_chrome_settings_scheme_is_not_silently_supported(self):
        result = self.call("open_page", {"request_id": "open-1", "expected_epoch": self.core.epoch, "url": "chrome://password-manager/settings"})
        self.assertEqual(result["error"]["code"], "INVALID_URL")
        self.assertEqual(self.backend.calls, [])

    def test_url_embedded_credentials_rejected(self):
        result = self.call("open_page", {"request_id": "open-1", "expected_epoch": self.core.epoch, "url": "https://dummy:secret@example.test"})
        self.assertEqual(result["error"]["code"], "INVALID_URL")

    def test_invalid_parameter_variants(self):
        cases = [("acquire", {"page_id": True}), ("acquire", {"page_id": -1}),
                 ("acquire", {"page_id": 1, "ttl": float("nan")}),
                 ("acquire", {"page_id": 1, "ttl": 121}), ("status", {"unexpected": 1}),
                 ("open_page", {"url": "javascript:alert(1)", "request_id": "r", "expected_epoch": self.core.epoch})]
        for method, params in cases:
            with self.subTest(method=method, params=params):
                self.assertFalse(self.call(method, params)["ok"])
        self.assertEqual(self.backend.calls, [])

    def test_close_is_idempotent_and_closes_database_before_temp_cleanup(self):
        self.core.close()
        self.core.close()
        self.assertTrue(self.backend.closed)
        self.assertEqual(self.call("status")["error"]["code"], "CLOSED")


if __name__ == "__main__":
    unittest.main()
