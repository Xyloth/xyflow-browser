"""Independent helper/target coordination, using only owned deterministic fixtures."""
from __future__ import annotations

import copy
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
import unittest
import uuid
from unittest.mock import Mock, patch

from browser_workstation.core import Controller
from browser_workstation.errors import BrowserError
from browser_workstation.pool import PoolSupervisor
from browser_workstation.backend import GoogleBackend
from browser_workstation.fixtures import FixtureServer
from browser_workstation.legacy_gate_migration import prepare_migration
from tests.test_core import Clock, FakeBackend


class SharedBrowser:
    def __init__(self):
        self.pages = FakeBackend().pages
        self.windows = {}
        self.next_window = 100
        self.backends = []
        self.lock = threading.RLock()

    def factory(self, config):
        backend = PoolBackend(self, config)
        self.backends.append(backend)
        return backend


class PoolBackend(FakeBackend):
    def __init__(self, browser, config):
        super().__init__()
        self.browser = browser
        self.pages = browser.pages
        self.config = config
        self.connection = "idle"
        self.gate = "idle"
        self.gate_error = None
        self.entered = threading.Event()
        self.unblock = threading.Event()
        self.block_reads = False
        self.owned = {}
        self.closed_windows = []
        self.window_error = None
        self.window_calls = 0
        self.helper_instance = str(uuid.uuid4())
        self.attempt_id = str(uuid.uuid4())
        self.gate_fresh = True
        self.gate_deferred = False
        self.failure_evidence = None
        self.attempt_override = None
        self.health = {"state": "ready", "pending_read_count": 0, "outstanding_request_count": 0,
                       "active_caller_count": 0, "unsettled_dispatch_count": 0,
                       "pending_approval_possible": False, "late_terminal_notice_pending": False,
                       "last_late_code": None}
        self.status_calls = 0

    def connection_status(self):
        self.status_calls += 1
        attempt = {"helper_instance": self.helper_instance, "attempt_id": self.attempt_id if self.gate != "idle" else None,
                   "settled": self.gate in {"connected", "failed", "denied"},
                   "outcome": {"idle": "idle", "pending": "pending", "connected": "connected", "failed": "unknown_failed", "denied": "protected_stop"}[self.gate],
                   "terminal_source": "connect_promise_resolved" if self.gate == "connected" else "none" if self.gate in {"idle", "pending"} else "unclassified_error",
                   "transport_code": None}
        return {"browser_connection": self.connection, "connection_gate": {"state": self.gate,
                "fresh": self.gate_fresh, "deferred_for_pending_handler": self.gate_deferred,
                "attempt_count": 0 if self.gate == "idle" else 1,
                "attempt": copy.deepcopy(self.attempt_override or attempt),
                **({"failure": self.failure_evidence} if self.failure_evidence else {})},
                "read_recovery": copy.deepcopy(self.health), "transport": "connected"}

    def terminal_transport_failure(self, *, authoritative=True):
        self.connection, self.gate = "reconnect_required", "failed"
        self.failure_evidence = {"subtype": "endpoint_unavailable", "phase": "connection_attempt",
                                 "timestamp": "2026-12-02T15:43:38.118Z", "event_id": str(uuid.uuid4())}
        self.attempt_override = {"helper_instance": self.helper_instance, "attempt_id": self.attempt_id, "settled": True,
            "outcome": "transport_failed" if authoritative else "unknown_failed",
            "terminal_source": "node_transport_error" if authoritative else "unclassified_error",
            "transport_code": "ECONNRESET" if authoritative else None}

    def _connect(self):
        if self.gate_error:
            self.connection, self.gate = "awaiting_authorization", "pending"
            raise BrowserError(self.gate_error, "fixture gate")
        self.connection, self.gate = "connected", "connected"

    def list_pages(self):
        self._connect()
        if self.block_reads:
            self.entered.set()
            self.unblock.wait(10)
        return super().list_pages()

    def observe(self, page_id):
        self._connect()
        return super().observe(page_id)

    def new_page(self, url):
        self._connect()
        with self.browser.lock:
            return super().new_page(url)

    def new_window(self, url="about:blank"):
        self._connect()
        self.window_calls += 1
        if self.window_error:
            raise self.window_error
        with self.browser.lock:
            page = self.new_page(url)
            window = self.browser.next_window
            self.browser.next_window += 1
            targets = [self.pages[page["id"]]["target_id"]]
            self.browser.windows[window] = targets
            self.owned[window] = targets[:]
            return {"ok": True, "owned_created": True, "id": page["id"], "page_id": page["id"],
                    "window_id": window, "target_id": targets[0], "url": url}

    def close_managed_window(self, window_id, expected_target_ids):
        with self.browser.lock:
            if self.owned.get(window_id) != expected_target_ids or self.browser.windows.get(window_id) != expected_target_ids:
                raise BrowserError("managed_window_changed", "fixture ownership changed")
            self.closed_windows.append(window_id)
            del self.browser.windows[window_id]
            self.pages = self.browser.pages = {key: page for key, page in self.browser.pages.items()
                                               if page["target_id"] not in expected_target_ids}
            for backend in self.browser.backends:
                backend.pages = self.browser.pages
            return {"ok": True, "closed": True}

    def restore_managed_ownership(self, window_id, targets):
        self.owned[window_id] = targets[:]
        return {"ok": True, "browser_control_performed": False}


class BrowserPoolTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.browser = SharedBrowser()
        self.clock = Clock()
        self.config = {"state_dir": self.temp.name, "mode": "test", "pool_max_workers": 4, "pool_max_windows": 3}
        self.pool = self.create_pool()

    def create_pool(self):
        return PoolSupervisor(self.config, backend_factory=self.browser.factory, clock=self.clock, wall_clock=self.clock)

    def tearDown(self):
        for backend in self.browser.backends:
            backend.unblock.set()
        self.pool.close()
        self.temp.cleanup()

    def call(self, method, params=None, actor="actor-a"):
        return self.pool.dispatch(method, params or {}, actor)

    def lane(self, actor="actor-a"):
        # Tests requesting an independent worker explicitly allocate it. A
        # read-only status probe must not create durable actor affinity.
        allocated = self.workspace(actor, "fixture-allocate-" + actor)
        self.assertTrue(allocated["ok"], allocated)
        status = self.call("status", actor=actor)
        self.assertTrue(status["ok"], status)
        return self.pool._lanes[status["worker_id"]]

    def context(self, actor="actor-a", page=1):
        lease = self.call("acquire", {"page_id": page}, actor)
        self.assertTrue(lease["ok"], lease)
        observed = self.call("observe", {"page_id": page}, actor)
        self.assertTrue(observed["ok"], observed)
        return {"page_id": page, "lease_token": lease["lease_token"], "expected_epoch": observed["epoch"],
                "observation_token": observed["observation_token"]}

    def click(self, context, actor="actor-a", request="click-one"):
        return self.call("click", {**context, "request_id": request, "target": {"role": "button", "name": "Submit"}}, actor)

    def workspace(self, actor, request, **params):
        if params.get("new_window"):
            params.setdefault("url", "http://127.0.0.1/managed")
        return self.call("workspace", {"request_id": request, **params}, actor)

    def canceled_source_fixture(self):
        """Complete the real pool cancellation route with synthetic exit proof."""
        from browser_workstation.pool_cancel import canceled_connection
        source, approved = self.lane("actor-a"), self.lane("actor-b")
        self.assertTrue(self.call("list_pages", actor="actor-b")["ok"])
        source.backend.connection, source.backend.gate = "awaiting_authorization", "pending"
        self.pool._refresh_connection(source, {})
        cancel_calls = []
        def cancel(**params):
            cancel_calls.append(params)
            proof = {"ok": True, "state": "canceled", "owned_helper_exit_verified": True, "reader_drained": True,
                "helper_instance": params["expected_helper_instance"], "attempt_id": params["expected_attempt_id"],
                "request_id": params["request_id"], "consent_granted": False, "replacement_started": False,
                "browser_close_requested": False}
            source.backend.connection_status = lambda: canceled_connection(proof)
            return proof
        source.backend.cancel_pending_connection = cancel
        canceled = self.call("cancel_connection", {"worker_id": source.id, "expected_epoch": source.snapshot["epoch"],
            "expected_helper_instance": source.backend.helper_instance, "expected_attempt_id": source.backend.attempt_id,
            "request_id": "cancel-source"})
        self.assertTrue(canceled["ok"], canceled)
        self.assertEqual(len(cancel_calls), 1)
        return source, approved

    def retired_source_fixture(self):
        """Use real offline plan/apply with public synthetic operator records."""
        from browser_workstation.retired_attempts import apply_retirement, plan_retirement
        from tests.test_retired_attempts import ExitedProcesses, NOW, make_operator_records
        self.clock.value = NOW - 600
        source, sibling = self.lane("actor-a"), self.lane("actor-b")
        source.backend.gate_error = "consent_required"
        self.assertEqual(self.call("list_pages")["error"]["code"], "CONSENT_REQUIRED")
        worker, other = source.id, sibling.id
        records = make_operator_records(self.temp.name, worker, source.backend.helper_instance, source.backend.attempt_id, NOW)
        self.pool.close()
        processes = ExitedProcesses()
        plan = plan_retirement(self.temp.name, worker, **records, now=NOW, process_validator=processes)
        receipt = apply_retirement(self.temp.name, plan["plan_id"], "retirement-fixture",
                                  expected_plan_sha256=plan["plan_sha256"], now=NOW + 1, process_validator=processes)
        self.clock.value = NOW + 1
        self.pool = self.create_pool()
        return self.pool._lanes[worker], self.pool._lanes[other], receipt

    def test_retired_requester_stays_terminal_after_status_and_restart(self):
        source, sibling, receipt = self.retired_source_fixture()
        for repeat in range(2):
            self.assertEqual(self.call("status")["browser_connection"]["browser_connection"], "retired_obsolete_requester")
            self.assertEqual(self.call("list_pages")["error"]["code"], "CONNECTION_RETIRED")
            self.assertEqual(self.workspace("actor-a", "not-replacement-" + str(repeat))["error"]["code"], "CONNECTION_RETIRED")
            self.assertFalse(source.connection["read_recovery"]["reader_drain_proven"])
            self.assertFalse(source.connection["read_recovery"]["late_result_fully_observed"])
            self.assertEqual(source.backend.gate, "idle")
            self.assertEqual(source.backend.calls, [])
            self.assertTrue(source.unhealthy)
            self.assertEqual(source.retired_receipt, receipt)
            worker = source.id
            self.pool.close()
            self.pool = self.create_pool()
            source = self.pool._lanes[worker]

    def test_retired_explicit_replacement_reuses_approved_sibling_and_preserves_history(self):
        source, approved, receipt = self.retired_source_fixture()
        self.assertTrue(self.call("list_pages", actor="actor-b")["ok"])
        count = len(self.browser.backends)
        chosen = self.workspace("actor-a", "explicit-retired-replacement", replace_unhealthy=True)
        self.assertTrue(chosen["ok"], chosen)
        self.assertEqual(chosen["worker_id"], approved.id)
        self.assertEqual(len(self.browser.backends), count)
        self.assertEqual(source.backend.gate, "idle")
        self.assertEqual(source.retired_receipt, receipt)
        history = {row[0] for row in self.pool._db.execute("SELECT worker FROM history WHERE actor='actor-a'")}
        self.assertEqual(history, {source.id, approved.id})
        self.assertEqual(self.pool._db.execute("SELECT COUNT(*) FROM retired_attempt_receipts").fetchone()[0], 1)

    def test_retired_replacement_waits_for_busy_approved_sibling_without_new_helper(self):
        source, approved, receipt = self.retired_source_fixture()
        self.assertTrue(self.call("list_pages", actor="actor-b")["ok"])
        approved.busy = True
        try:
            count = len(self.browser.backends)
            result = self.workspace("actor-a", "busy-retired-replacement", replace_unhealthy=True)
            self.assertEqual(result["error"]["code"], "WORKER_BUSY")
            self.assertEqual(len(self.browser.backends), count)
            self.assertEqual(self.call("pool_status")["worker_id"], approved.id)
            self.assertEqual(source.backend.gate, "idle")
        finally:
            approved.busy = False
        self.assertTrue(self.call("list_pages")["ok"])

    def test_retirement_does_not_remove_later_protected_stop_or_allow_replacement_escape(self):
        source, approved, receipt = self.retired_source_fixture()
        self.assertTrue(self.call("list_pages", actor="actor-b")["ok"])
        self.pool._apply_connection_evidence(source, source.backend.connection_status(),
            {"error": {"code": "ACCESS_DENIED"}}, source="fixture_late_evidence")
        self.assertEqual(source.connection["browser_connection"], "retired_obsolete_requester")
        self.assertEqual(source.stop_code, "ACCESS_DENIED")
        self.assertEqual(self.workspace("actor-a", "protected-retirement", replace_unhealthy=True)["error"]["code"], "POOL_ACCESS_DENIED")
        worker = source.id
        self.pool.close()
        self.pool = self.create_pool()
        source = self.pool._lanes[worker]
        self.assertEqual(source.connection["browser_connection"], "retired_obsolete_requester")
        self.assertEqual(source.stop_code, "ACCESS_DENIED")
        self.assertEqual(self.call("list_pages", actor="actor-b")["error"]["code"], "POOL_ACCESS_DENIED")
        self.assertEqual(source.retired_receipt, receipt)

    def test_retired_replacement_requires_unchanged_receipt_and_no_unsettled_input(self):
        source, approved, receipt = self.retired_source_fixture()
        self.assertTrue(self.call("list_pages", actor="actor-b")["ok"])
        source.retired_receipt = {**receipt, "request_id": "wrong-retirement"}
        self.assertEqual(self.workspace("actor-a", "changed-retirement", replace_unhealthy=True)["error"]["code"], "RETIRED_SOURCE_UNPROVEN")
        source.retired_receipt = receipt
        self.pool._db.execute("INSERT INTO requests(request_id,actor,worker,operation,kind,state,target_id) VALUES ('late-unknown-input','actor-a',?,'click','action','unknown',?)",
                             (source.id, self.browser.pages[1]["target_id"]))
        self.assertEqual(self.workspace("actor-a", "unsettled-retirement", replace_unhealthy=True)["error"]["code"], "RETIRED_SOURCE_UNPROVEN")
        self.assertEqual(self.pool._db.execute("SELECT state FROM requests WHERE request_id='late-unknown-input'").fetchone()[0], "unknown")
        self.assertEqual(source.backend.gate, "idle")

    def test_status_and_pool_status_do_not_connect(self):
        result = self.call("status")
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["browser_connection"]["browser_connection"], "idle")
        self.assertTrue(self.call("pool_status")["ok"])
        self.assertEqual(self.browser.backends[0].calls, [])
        self.assertEqual(self.browser.backends[0].observe_count, 0)

    def test_new_actor_status_does_not_allocate_or_pin_idle_workers(self):
        for index in range(12):
            self.assertTrue(self.call("status", actor="observer-" + str(index))["ok"])
        self.assertEqual(len(self.pool._lanes), 1)
        self.assertEqual(len(self.browser.backends), 1)
        self.assertEqual(self.pool._db.execute("SELECT COUNT(*) FROM affinity").fetchone()[0], 0)
        self.assertEqual(self.pool._db.execute("SELECT COUNT(*) FROM history").fetchone()[0], 0)
        self.assertEqual(self.browser.backends[0].calls, [])

    def test_new_actor_prefers_connected_worker_without_pending_gate(self):
        first = self.call("list_pages", actor="actor-a")
        self.assertTrue(first["ok"], first)
        self.assertFalse(self.call("pool_status")["approval_pending"])
        self.assertTrue(self.call("status", actor="actor-b")["ok"])
        second = self.call("list_pages", actor="actor-b")
        self.assertTrue(second["ok"], second)
        self.assertEqual(second["worker_id"], first["worker_id"])
        self.assertEqual(len(self.browser.backends), 1)
        self.assertEqual(self.pool._db.execute("SELECT COUNT(*) FROM affinity").fetchone()[0], 2)
        self.assertEqual(self.pool._db.execute("SELECT COUNT(*) FROM gates").fetchone()[0], 0)

    def test_reused_connected_worker_keeps_actor_receipts_and_target_leases_separate(self):
        first = self.call("list_pages", actor="actor-a")
        second = self.call("list_pages", actor="actor-b")
        self.assertEqual(first["worker_id"], second["worker_id"])
        context = self.context("actor-a")
        self.assertEqual(self.call("acquire", {"page_id": 1}, "actor-b")["error"]["code"], "TARGET_LEASE_BUSY")
        result = self.click(context, "actor-a", "a-owned-action")
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.call("receipt", {"request_id": "a-owned-action"}, "actor-b")["error"]["code"], "REQUEST_OWNER_MISMATCH")
        self.assertTrue(self.call("release", {"page_id": 1, "lease_token": context["lease_token"]}, "actor-a")["ok"])
        other = self.context("actor-b")
        self.assertTrue(self.click(other, "actor-b", "b-owned-action")["ok"])
        owners = [tuple(row) for row in self.pool._db.execute("SELECT request_id,actor FROM requests WHERE kind='action' ORDER BY request_id")]
        self.assertEqual(owners, [("a-owned-action", "actor-a"), ("b-owned-action", "actor-b")])

    def test_existing_idle_affinity_is_not_silently_reassigned_to_connected_worker(self):
        first, second = self.lane("actor-a"), self.lane("actor-b")
        self.assertNotEqual(first.id, second.id)
        self.assertTrue(self.call("list_pages", actor="actor-a")["ok"])
        status = self.call("status", actor="actor-b")
        self.assertEqual(status["worker_id"], second.id)
        self.assertEqual(status["browser_connection"]["browser_connection"], "idle")
        self.assertEqual(self.call("list_pages", actor="actor-b")["worker_id"], second.id)

    def test_legacy_status_only_affinity_reuses_approved_connection_on_inventory(self):
        first = self.lane("actor-a")
        # Reproduce an older version's status-only assignment, without a
        # workspace request or any browser/input history.
        with self.pool._lock:
            old, error = self.pool._lane_for("legacy-observer", allocate=True)
        self.assertIsNone(error)
        self.assertNotEqual(first.id, old.id)
        self.assertTrue(self.call("list_pages", actor="actor-a")["ok"])
        self.assertEqual(self.call("status", actor="legacy-observer")["worker_id"], old.id)
        result = self.call("list_pages", actor="legacy-observer")
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["worker_id"], first.id)
        self.assertEqual(old.backend.gate, "idle")
        history = {row[0] for row in self.pool._db.execute("SELECT worker FROM history WHERE actor='legacy-observer'")}
        self.assertEqual(history, {first.id, old.id})

    def test_settled_transport_failure_reuses_approved_connection_and_keeps_receipt_route(self):
        first, failed = self.lane("actor-a"), self.lane("actor-b")
        self.assertTrue(self.call("list_pages", actor="actor-a")["ok"])
        self.assertTrue(self.call("list_pages", actor="actor-b")["ok"])
        context = self.context("actor-b")
        self.assertTrue(self.click(context, "actor-b", "earlier-success")["ok"])
        self.assertTrue(self.call("release", {"page_id": 1, "lease_token": context["lease_token"]}, "actor-b")["ok"])
        failed.backend.terminal_transport_failure()
        self.call("status", actor="actor-b")
        result = self.call("list_pages", actor="actor-b")
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["worker_id"], first.id)
        receipt = self.call("receipt", {"request_id": "earlier-success"}, "actor-b")
        self.assertTrue(receipt["ok"], receipt)
        self.assertEqual(receipt["worker_id"], failed.id)
        self.assertEqual(receipt["receipt"]["state"], "succeeded")
        self.assertEqual(self.call("receipt", {"request_id": "earlier-success"}, "actor-a")["error"]["code"], "REQUEST_OWNER_MISMATCH")
        self.assertEqual(failed.backend.gate, "failed")

    def test_legacy_idle_affinity_does_not_move_past_pending_or_late_protected_evidence(self):
        approved = self.lane("actor-a")
        with self.pool._lock:
            old, error = self.pool._lane_for("legacy-observer", allocate=True)
        self.assertIsNone(error)
        self.assertTrue(self.call("list_pages", actor="actor-a")["ok"])
        self.assertNotEqual(approved.id, old.id)
        self.assertEqual(self.call("status", actor="legacy-observer")["worker_id"], old.id)
        self.assertTrue(self.pool._can_rebind_to_existing(old, "legacy-observer"))
        initial = copy.deepcopy(old.connection)
        for evidence in ({"pending_read_count": 1}, {"pending_approval_possible": True},
                         {"late_terminal_notice_pending": True}, {"last_late_code": "ACCESS_DENIED"}):
            with self.subTest(evidence=evidence):
                old.connection = copy.deepcopy(initial)
                old.connection["read_recovery"].update(evidence)
                with self.pool._lock:
                    selected, error = self.pool._lane_for("legacy-observer", allocate=True, prefer_existing=True)
                self.assertIsNone(error)
                self.assertEqual(selected.id, old.id)
        self.assertEqual(old.backend.gate, "idle")

    def test_explicit_transport_replacement_prefers_existing_connection_without_new_helper(self):
        first, failed = self.lane("actor-a"), self.lane("actor-b")
        self.assertTrue(self.call("list_pages", actor="actor-a")["ok"])
        self.assertTrue(self.call("list_pages", actor="actor-b")["ok"])
        failed.backend.terminal_transport_failure()
        self.call("status", actor="actor-b")
        count = len(self.browser.backends)
        result = self.workspace("actor-b", "prefer-existing-repair", replace_unhealthy=True)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["worker_id"], first.id)
        self.assertEqual(len(self.browser.backends), count)
        self.assertFalse(failed.backend.closed)

    def test_settled_failed_source_with_unknown_receipt_rebinds_without_erasing_target_fence(self):
        approved, failed = self.lane("actor-a"), self.lane("actor-b")
        self.assertTrue(self.call("list_pages", actor="actor-a")["ok"])
        self.assertTrue(self.call("list_pages", actor="actor-b")["ok"])
        context = self.context("actor-b")
        failed.backend.execute_error = BrowserError("transport_error", "fixture lost acknowledgement", ambiguous=True)
        unknown = self.click(context, "actor-b", "retain-original-unknown")
        self.assertEqual(unknown["receipt"]["state"], "unknown")
        self.assertTrue(self.call("release", {"page_id": 1, "lease_token": context["lease_token"]}, "actor-b")["ok"])
        failed.backend.execute_error = None
        failed.backend.terminal_transport_failure()
        self.call("status", actor="actor-b")
        count = len(self.browser.backends)
        inventory = self.call("list_pages", actor="actor-b")
        self.assertTrue(inventory["ok"], inventory)
        self.assertEqual(inventory["worker_id"], approved.id)
        self.assertEqual(len(self.browser.backends), count)
        receipt = self.call("receipt", {"request_id": "retain-original-unknown"}, "actor-b")
        self.assertTrue(receipt["ok"], receipt)
        self.assertEqual(receipt["worker_id"], failed.id)
        self.assertEqual(receipt["receipt"]["state"], "unknown")
        self.assertEqual(self.call("receipt", {"request_id": "retain-original-unknown"}, "actor-a")["error"]["code"],
                         "REQUEST_OWNER_MISMATCH")
        self.assertEqual(self.call("acquire", {"page_id": 1}, "actor-b")["error"]["code"], "TARGET_UNSETTLED")
        replay = self.click(context, "actor-b", "retain-original-unknown")
        self.assertFalse(replay["ok"], replay)
        self.assertTrue(replay["replayed"], replay)
        self.assertEqual(replay["receipt"]["state"], "unknown")
        self.assertEqual(replay["worker_id"], failed.id)
        self.assertEqual([operation for operation, _, _ in failed.backend.calls], ["click"])
        opened = self.call("open_page", {"url": "http://127.0.0.1/independent-after-loss",
            "expected_epoch": inventory["epoch"], "request_id": "open-after-settled-loss"}, "actor-b")
        self.assertTrue(opened["ok"], opened)
        other = self.context("actor-b", 2)
        moved = self.call("navigate", {**other, "url": "http://127.0.0.1/independent-after-loss-next",
            "request_id": "move-after-settled-loss"}, "actor-b")
        self.assertTrue(moved["ok"], moved)
        self.assertFalse(failed.backend.closed)

    def test_protected_actor_cannot_rebind_to_other_connected_worker(self):
        first, protected = self.lane("actor-a"), self.lane("actor-b")
        self.assertTrue(self.call("list_pages", actor="actor-a")["ok"])
        protected.backend.gate_error = "policy_denied"
        self.assertFalse(self.call("list_pages", actor="actor-b")["ok"])
        result = self.call("list_pages", actor="actor-b")
        self.assertFalse(result["ok"], result)
        self.assertEqual(result["error"]["code"], "POOL_ACCESS_DENIED")
        self.assertEqual(self.call("status", actor="actor-b")["worker_id"], protected.id)
        self.assertEqual(protected.stop_code, "POLICY_DENIED")

    def test_actor_with_pending_consent_is_not_reassigned_to_other_connected_worker(self):
        first, second = self.lane("actor-a"), self.lane("actor-b")
        self.assertTrue(self.call("list_pages", actor="actor-a")["ok"])
        second.backend.gate_error = "consent_required"
        self.assertFalse(self.call("list_pages", actor="actor-b")["ok"])
        retry = self.call("list_pages", actor="actor-b")
        self.assertEqual(retry["error"]["code"], "POOL_APPROVAL_PENDING")
        self.assertEqual(self.call("status", actor="actor-b")["worker_id"], second.id)
        self.assertEqual(second.backend.gate, "pending")
        self.assertTrue(self.call("list_pages", actor="actor-a")["ok"])

    def test_connected_worker_with_old_unknown_receipt_reuses_connection_and_fences_target(self):
        first = self.call("list_pages", actor="actor-a")
        target = self.browser.pages[1]["target_id"]
        self.pool._db.execute("INSERT INTO requests(request_id,actor,worker,operation,kind,state,target_id) "
            "VALUES('retained-unknown','actor-a',?,'click','action','unknown',?)", (first["worker_id"], target))
        second = self.call("list_pages", actor="actor-b")
        self.assertTrue(second["ok"], second)
        self.assertEqual(first["worker_id"], second["worker_id"])
        self.assertEqual(len(self.browser.backends), 1)
        self.assertEqual(self.call("acquire", {"page_id": 1}, "actor-b")["error"]["code"], "TARGET_UNSETTLED")
        opened = self.call("open_page", {"url": "http://127.0.0.1/independent", "request_id": "b-new-target",
            "expected_epoch": second["epoch"]}, "actor-b")
        self.assertTrue(opened["ok"], opened)
        context = self.context("actor-b", 2)
        moved = self.call("navigate", {**context, "url": "http://127.0.0.1/independent-next", "request_id": "b-target-action"}, "actor-b")
        self.assertTrue(moved["ok"], moved)
        self.assertEqual(self.pool._db.execute("SELECT actor,state FROM requests WHERE request_id='retained-unknown'").fetchone()[:],
                         ("actor-a", "unknown"))

    def test_connected_worker_with_pending_backend_read_waits_without_new_connection(self):
        first = self.call("list_pages", actor="actor-a")
        lane = self.pool._lanes[first["worker_id"]]
        lane.backend.health["pending_read_count"] = 1
        self.pool._refresh_connection(lane, {})
        second = self.call("list_pages", actor="actor-b")
        self.assertFalse(second["ok"], second)
        self.assertEqual(second["error"]["code"], "WORKER_BUSY")
        self.assertEqual(len(self.browser.backends), 1)
        self.assertEqual(self.call("pool_status", actor="actor-b")["worker_id"], first["worker_id"])
        self.assertEqual(lane.backend.health["pending_read_count"], 1)
        lane.backend.health["pending_read_count"] = 0
        self.call("status", actor="actor-b")
        self.assertTrue(self.call("list_pages", actor="actor-b")["ok"])

    def test_new_actor_reuses_leased_connection_but_only_operates_an_independent_tab(self):
        first = self.call("list_pages", actor="actor-a")
        owned = self.context("actor-a", 1)
        target = self.browser.pages[1]["target_id"]
        second = self.call("list_pages", actor="actor-b")
        self.assertTrue(second["ok"], second)
        self.assertEqual(second["worker_id"], first["worker_id"])
        self.assertEqual(len(self.browser.backends), 1)
        self.assertEqual(self.call("acquire", {"page_id": 1}, "actor-b")["error"]["code"], "TARGET_LEASE_BUSY")
        opened = self.call("open_page", {"url": "http://127.0.0.1/other-tab", "request_id": "b-open-tab",
            "expected_epoch": second["epoch"]}, "actor-b")
        self.assertTrue(opened["ok"], opened)
        other = self.context("actor-b", 2)
        result = self.call("navigate", {**other, "url": "http://127.0.0.1/other-next", "request_id": "b-navigate-tab"}, "actor-b")
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.pool._leases[target]["actor"], "actor-a")
        self.assertEqual(self.pool._leases[target]["token"], owned["lease_token"])
        self.assertTrue(self.click(owned, "actor-a", "a-independent-completion")["ok"])
        self.assertEqual(len(self.browser.backends), 1)

    def test_new_actor_waits_for_busy_approved_connection_without_second_helper(self):
        first = self.call("list_pages", actor="actor-a")
        lane = self.pool._lanes[first["worker_id"]]
        lane.backend.block_reads = True
        completed = []
        thread = threading.Thread(target=lambda: completed.append(self.call("list_pages", actor="actor-a")))
        thread.start()
        try:
            self.assertTrue(lane.backend.entered.wait(2))
            self.assertTrue(self.call("status", actor="actor-b")["worker_busy"])
            waiting = self.call("list_pages", actor="actor-b")
            self.assertEqual(waiting["error"]["code"], "WORKER_BUSY")
            self.assertEqual(len(self.browser.backends), 1)
            self.assertEqual(self.call("pool_status", actor="actor-b")["worker_id"], first["worker_id"])
        finally:
            lane.backend.unblock.set()
            thread.join(2)
        self.assertFalse(thread.is_alive())
        self.assertTrue(completed[0]["ok"])
        self.assertTrue(self.call("list_pages", actor="actor-b")["ok"])
        self.assertEqual(len(self.browser.backends), 1)

    def test_explicit_independent_window_can_allocate_while_connected_worker_busy(self):
        first = self.call("list_pages", actor="actor-a")
        lane = self.pool._lanes[first["worker_id"]]
        lane.backend.block_reads = True
        thread = threading.Thread(target=lambda: self.call("list_pages", actor="actor-a"))
        thread.start()
        try:
            self.assertTrue(lane.backend.entered.wait(2))
            separate = self.workspace("actor-b", "independent-window", new_window=True)
            self.assertTrue(separate["ok"], separate)
            self.assertNotEqual(separate["worker_id"], first["worker_id"])
            self.assertEqual(len(self.browser.backends), 2)
        finally:
            lane.backend.unblock.set()
            thread.join(2)
        self.assertFalse(thread.is_alive())

    def test_explicit_canceled_replacement_prefers_approved_sibling_with_live_tab_lease(self):
        source, approved = self.canceled_source_fixture()
        context = self.context("actor-b")
        count = len(self.browser.backends)
        self.assertEqual(self.call("list_pages")["error"]["code"], "CONNECTION_CANCELED")
        self.assertEqual(self.workspace("actor-a", "not-a-replacement")["worker_id"], source.id)
        chosen = self.workspace("actor-a", "explicit-canceled-replacement", replace_unhealthy=True)
        self.assertTrue(chosen["ok"], chosen)
        self.assertEqual(chosen["worker_id"], approved.id)
        self.assertEqual(len(self.browser.backends), count)
        self.assertTrue(self.call("list_pages")["ok"])
        self.assertEqual(self.call("acquire", {"page_id": 1})["error"]["code"], "TARGET_LEASE_BUSY")
        self.assertTrue(self.click(context, "actor-b", "approved-owner-action")["ok"])
        self.assertEqual(source.connection["browser_connection"], "canceled")
        self.assertEqual(source.backend.calls, [])
        receipt = self.call("receipt", {"request_id": "cancel-source"})
        self.assertTrue(receipt["ok"], receipt)
        self.assertEqual(receipt["worker_id"], source.id)
        self.assertEqual(receipt["result"]["state"], "canceled")

    def test_explicit_canceled_replacement_waits_for_busy_approved_sibling(self):
        source, approved = self.canceled_source_fixture()
        count = len(self.browser.backends)
        approved.backend.block_reads = True
        thread = threading.Thread(target=lambda: self.call("list_pages", actor="actor-b"))
        thread.start()
        try:
            self.assertTrue(approved.backend.entered.wait(2))
            waiting = self.workspace("actor-a", "canceled-wait-for-approved", replace_unhealthy=True)
            self.assertEqual(waiting["error"]["code"], "WORKER_BUSY")
            self.assertEqual(self.call("pool_status")["worker_id"], approved.id)
            self.assertEqual(len(self.browser.backends), count)
            self.assertEqual(self.call("list_pages")["error"]["code"], "WORKER_BUSY")
        finally:
            approved.backend.unblock.set()
            thread.join(2)
        self.assertFalse(thread.is_alive())
        self.assertTrue(self.call("list_pages")["ok"])
        self.assertEqual(source.connection["browser_connection"], "canceled")
        self.assertEqual(source.backend.calls, [])

    def test_explicit_canceled_replacement_can_request_independent_window_while_sibling_busy(self):
        source, approved = self.canceled_source_fixture()
        count = len(self.browser.backends)
        approved.backend.block_reads = True
        thread = threading.Thread(target=lambda: self.call("list_pages", actor="actor-b"))
        thread.start()
        try:
            self.assertTrue(approved.backend.entered.wait(2))
            chosen = self.workspace("actor-a", "canceled-independent-window", replace_unhealthy=True, new_window=True)
            self.assertTrue(chosen["ok"], chosen)
            self.assertNotIn(chosen["worker_id"], (source.id, approved.id))
            self.assertEqual(len(self.browser.backends), count + 1)
            self.assertEqual(source.backend.calls, [])
        finally:
            approved.backend.unblock.set()
            thread.join(2)
        self.assertFalse(thread.is_alive())

    def test_canceled_replacement_requires_matching_durable_exit_proof(self):
        source, _ = self.canceled_source_fixture()
        count = len(self.browser.backends)
        row = self.pool._db.execute("SELECT result_json FROM requests WHERE request_id='cancel-source'").fetchone()[0]
        original = json.loads(row)
        for index, (key, value) in enumerate((("owned_helper_exit_verified", False), ("reader_drained", False),
                ("consent_granted", True), ("helper_instance", str(uuid.uuid4())), ("attempt_id", str(uuid.uuid4())),
                ("worker_id", "other-worker"), ("request_id", "other-request"))):
            with self.subTest(key=key):
                self.pool._db.execute("UPDATE requests SET result_json=? WHERE request_id='cancel-source'",
                    (json.dumps({**original, key: value}),))
                rejected = self.workspace("actor-a", "canceled-bad-proof-" + str(index), replace_unhealthy=True)
                self.assertEqual(rejected["error"]["code"], "CANCELED_SOURCE_UNPROVEN")
                self.assertEqual(len(self.browser.backends), count)
                self.assertEqual(self.call("pool_status")["worker_id"], source.id)
        self.pool._db.execute("UPDATE requests SET result_json=? WHERE request_id='cancel-source'", (row,))

    def test_canceled_replacement_preserves_pending_and_protected_source_fences(self):
        source, _ = self.canceled_source_fixture()
        count = len(self.browser.backends)
        original = copy.deepcopy(source.connection)
        cases = ({"pending_read_count": 1}, {"pending_approval_possible": True},
                 {"late_terminal_notice_pending": True}, {"last_late_code": "ACCESS_DENIED"})
        for index, evidence in enumerate(cases):
            with self.subTest(evidence=evidence):
                source.connection = copy.deepcopy(original)
                source.connection["read_recovery"].update(evidence)
                rejected = self.workspace("actor-a", "canceled-late-evidence-" + str(index), replace_unhealthy=True)
                self.assertEqual(rejected["error"]["code"], "CANCELED_SOURCE_UNPROVEN")
        source.connection = copy.deepcopy(original)
        source.connection["connection_gate"]["cancellation"] = {"late_failure_subtype": "explicit_denial"}
        rejected = self.workspace("actor-a", "canceled-late-denial", replace_unhealthy=True)
        self.assertEqual(rejected["error"]["code"], "CANCELED_SOURCE_UNPROVEN")
        source.connection = copy.deepcopy(original)
        source.stop_code = "ACCESS_DENIED"
        rejected = self.workspace("actor-a", "canceled-protected-source", replace_unhealthy=True)
        self.assertEqual(rejected["error"]["code"], "POOL_ACCESS_DENIED")
        self.assertEqual(source.stop_code, "ACCESS_DENIED")
        self.assertEqual(len(self.browser.backends), count)
        self.assertEqual(self.call("pool_status")["worker_id"], source.id)

    def test_canceled_replacement_preserves_source_lease_and_uncertain_work(self):
        source, _ = self.canceled_source_fixture()
        count = len(self.browser.backends)
        lease = {"actor": "actor-a", "worker": source.id, "page_id": 1, "token": "fixture-lease", "expires": self.clock() + 60}
        self.pool._leases["fixture-target"] = lease
        rejected = self.workspace("actor-a", "canceled-source-lease", replace_unhealthy=True)
        self.assertEqual(rejected["error"]["code"], "CANCELED_SOURCE_UNPROVEN")
        self.assertEqual(self.pool._leases.pop("fixture-target"), lease)
        self.pool._db.execute("INSERT INTO requests(request_id,actor,worker,operation,kind,state,target_id) "
            "VALUES('canceled-old-unknown','actor-a',?,'click','action','unknown','fixture-target')", (source.id,))
        rejected = self.workspace("actor-a", "canceled-source-unknown", replace_unhealthy=True)
        self.assertEqual(rejected["error"]["code"], "CANCELED_SOURCE_UNPROVEN")
        self.assertEqual(self.pool._db.execute("SELECT state FROM requests WHERE request_id='canceled-old-unknown'").fetchone()[0], "unknown")
        self.assertEqual(len(self.browser.backends), count)

    def test_canceled_source_explicit_reuse_and_receipts_survive_coordinator_restart(self):
        source, approved = self.canceled_source_fixture()
        source_id, approved_id = source.id, approved.id
        self.pool.close()
        self.pool = self.create_pool()
        source = self.pool._lanes[source_id]
        count = len(self.browser.backends)
        self.assertTrue(self.call("list_pages", actor="actor-b")["ok"])
        self.assertEqual(self.call("status")["browser_connection"]["browser_connection"], "canceled")
        self.assertEqual(self.call("list_pages")["error"]["code"], "CONNECTION_CANCELED")
        chosen = self.workspace("actor-a", "canceled-reuse-after-restart", replace_unhealthy=True)
        self.assertTrue(chosen["ok"], chosen)
        self.assertEqual(chosen["worker_id"], approved_id)
        self.assertEqual(len(self.browser.backends), count)
        self.assertEqual(source.backend.gate, "idle")
        self.assertEqual(source.backend.calls, [])
        receipt = self.call("receipt", {"request_id": "cancel-source"})
        self.assertTrue(receipt["ok"], receipt)
        self.assertEqual(receipt["worker_id"], source_id)

    def test_affinity_and_journals_survive_restart(self):
        a = self.lane("actor-a").id
        b = self.lane("actor-b").id
        self.assertNotEqual(a, b)
        self.pool.close()
        self.pool = self.create_pool()
        self.assertEqual(self.lane("actor-a").id, a)
        self.assertEqual(self.lane("actor-b").id, b)
        self.assertTrue((Path(self.temp.name) / "actions.sqlite").exists())
        self.assertTrue((Path(self.temp.name) / "pool-workers" / b / "actions.sqlite").exists())

    def test_one_hung_worker_does_not_hold_registry_or_another_worker(self):
        a, b = self.lane("actor-a"), self.lane("actor-b")
        self.call("list_pages", actor="actor-a")
        self.call("list_pages", actor="actor-b")
        a.backend.block_reads = True
        outcome = []
        thread = threading.Thread(target=lambda: outcome.append(self.call("list_pages", actor="actor-a")))
        thread.start()
        self.assertTrue(a.backend.entered.wait(2))
        start = time.monotonic()
        self.assertTrue(self.call("list_pages", actor="actor-b")["ok"])
        status = self.call("status", actor="actor-a")
        self.assertTrue(status["worker_busy"])
        self.assertTrue(self.call("pool_status")["ok"])
        self.assertLess(time.monotonic() - start, 1)
        a.backend.unblock.set()
        thread.join(2)
        self.assertFalse(thread.is_alive())
        self.assertTrue(outcome[0]["ok"])

    def test_target_lease_is_global_even_when_page_numbers_differ(self):
        self.context()
        blocked = self.call("acquire", {"page_id": 1}, "actor-b")
        self.assertEqual(blocked["error"]["code"], "TARGET_LEASE_BUSY")
        self.assertEqual(self.lane("actor-b").backend.calls, [])

    def test_unknown_only_blocks_original_stable_target(self):
        a = self.lane()
        ctx = self.context()
        a.backend.execute_error = BrowserError("transport_error", "lost acknowledgement", ambiguous=True)
        failed = self.click(ctx)
        self.assertFalse(failed["ok"])
        self.assertEqual(failed["receipt"]["state"], "unknown")
        self.clock.value += 121
        blocked = self.call("acquire", {"page_id": 1}, "actor-b")
        self.assertEqual(blocked["error"]["code"], "TARGET_UNSETTLED")
        b = self.lane("actor-b")
        b.backend.new_page("http://127.0.0.1/other")
        independent = self.context("actor-b", 2)
        allowed = self.call("navigate", {**independent, "request_id": "independent", "url": "http://127.0.0.1/next"}, "actor-b")
        self.assertTrue(allowed["ok"], allowed)

    def test_same_request_is_globally_owned_and_never_replayed_after_lane_switch(self):
        first = self.lane()
        ctx = self.context()
        result = self.click(ctx)
        self.assertTrue(result["ok"], result)
        other = self.call("receipt", {"request_id": "click-one"}, "actor-b")
        self.assertEqual(other["error"]["code"], "REQUEST_OWNER_MISMATCH")
        self.call("release", {"page_id": 1, "lease_token": ctx["lease_token"]})
        first.unhealthy = True
        replacement = self.workspace("actor-a", "switch", replace_unhealthy=True)
        self.assertTrue(replacement["ok"], replacement)
        self.assertNotEqual(first.id, replacement["worker_id"])
        repeated = self.click(ctx)
        self.assertTrue(repeated["ok"], repeated)
        self.assertEqual(repeated["worker_id"], first.id)
        self.assertEqual(len([call for call in first.backend.calls if call[0] == "click"]), 1)

    def test_primary_legacy_owner_and_unknown_survive_migration(self):
        self.pool.close()
        legacy = Controller(FakeBackend(), self.temp.name, clock=self.clock)
        lease = legacy.dispatch("acquire", {"page_id": 1}, "legacy-actor")
        observation = legacy.dispatch("observe", {"page_id": 1}, "legacy-actor")
        legacy.backend.execute_error = BrowserError("transport_error", "fixture", ambiguous=True)
        legacy.dispatch("click", {"page_id": 1, "lease_token": lease["lease_token"], "expected_epoch": observation["epoch"],
                                  "observation_token": observation["observation_token"], "request_id": "legacy-request",
                                  "target": {"role": "button", "name": "Submit"}}, "legacy-actor")
        legacy.close()
        self.pool = self.create_pool()
        self.assertEqual(self.lane("legacy-actor").id, "primary")
        receipt = self.call("receipt", {"request_id": "legacy-request"}, "legacy-actor")
        self.assertEqual(receipt["receipt"]["state"], "unknown")
        self.assertEqual(self.call("acquire", {"page_id": 1}, "actor-b")["error"]["code"], "TARGET_UNSETTLED")

    def test_pending_consent_prevents_expansion_but_connected_lane_still_reads(self):
        a, b = self.lane("actor-a"), self.lane("actor-b")
        self.assertTrue(self.call("list_pages", actor="actor-b")["ok"])
        a.backend.gate_error = "consent_required"
        pending = self.call("list_pages", actor="actor-a")
        self.assertFalse(pending["ok"])
        count = len(self.browser.backends)
        blocked = self.workspace("actor-c", "consent-window", new_window=True)
        self.assertEqual(blocked["error"]["code"], "POOL_APPROVAL_PENDING")
        self.assertEqual(len(self.browser.backends), count)
        self.assertTrue(self.call("list_pages", actor="actor-b")["ok"])

    def test_policy_denial_cannot_be_erased_by_connected_status(self):
        lane = self.lane()
        lane.backend.read_failures.append(BrowserError("policy_denied", "fixture"))
        self.assertFalse(self.call("list_pages")["ok"])
        self.call("status")
        self.assertEqual(self.workspace("actor-b", "blocked-new")["error"]["code"], "POOL_ACCESS_DENIED")

    def test_pending_connect_start_is_serialized_broker_wide(self):
        a, b = self.lane("actor-a"), self.lane("actor-b")
        a.backend.block_reads = True
        thread = threading.Thread(target=lambda: self.call("list_pages", actor="actor-a"))
        thread.start()
        self.assertTrue(a.backend.entered.wait(2))
        result = self.call("list_pages", actor="actor-b")
        self.assertEqual(result["error"]["code"], "POOL_APPROVAL_PENDING")
        self.assertEqual(b.backend.connection, "idle")
        a.backend.unblock.set()
        thread.join(2)

    def test_capacity_shares_idle_worker_without_unbounded_growth(self):
        ids = [self.lane("actor-" + str(i)).id for i in range(12)]
        self.assertLessEqual(len(set(ids)), 3)
        self.assertEqual(self.call("pool_status")["worker_count"], 3)

    def test_recovery_reserve_is_used_only_on_explicit_unhealthy_switch(self):
        a, b, c = [self.lane("actor-" + str(i)) for i in range(3)]
        a.unhealthy = True
        switched = self.workspace("actor-0", "recover-lane", replace_unhealthy=True)
        self.assertTrue(switched["ok"], switched)
        self.assertNotIn(switched["worker_id"], {a.id, b.id, c.id})
        self.assertEqual(self.call("pool_status")["worker_count"], 4)

    def test_healthy_worker_cannot_be_replaced_just_to_spawn(self):
        self.lane()
        result = self.workspace("actor-a", "replace", replace_unhealthy=True)
        self.assertEqual(result["error"]["code"], "WORKER_HEALTHY")

    def test_expired_hung_lane_can_switch_without_force_closing_it(self):
        a = self.lane()
        self.call("list_pages")
        a.backend.block_reads = True
        thread = threading.Thread(target=lambda: self.call("list_pages"))
        thread.start()
        self.assertTrue(a.backend.entered.wait(2))
        self.clock.value += 121
        switched = self.workspace("actor-a", "hung-switch", replace_unhealthy=True)
        self.assertTrue(switched["ok"], switched)
        self.assertNotEqual(switched["worker_id"], a.id)
        self.assertFalse(a.backend.closed)
        a.backend.unblock.set()
        thread.join(2)

    def test_workspace_retry_returns_same_window(self):
        first = self.workspace("actor-a", "new-window", new_window=True)
        second = self.workspace("actor-a", "new-window", new_window=True)
        self.assertTrue(first["ok"], first)
        self.assertTrue(second["replayed_receipt"])
        self.assertEqual(first["window_id"], second["window_id"])
        self.assertEqual(sum(item.window_calls for item in self.browser.backends), 1)

    def test_uncertain_window_creation_is_not_retried(self):
        self.lane().backend.window_error = BrowserError("transport_error", "fixture", ambiguous=True)
        first = self.workspace("actor-a", "uncertain-window", new_window=True)
        second = self.workspace("actor-a", "uncertain-window", new_window=True)
        self.assertFalse(first["ok"])
        self.assertTrue(second["replayed_receipt"])
        self.assertEqual(self.browser.backends[0].window_calls, 1)

    def test_window_capacity_evicts_only_oldest_idle_managed_window(self):
        windows = []
        for i in range(3):
            windows.append(self.workspace("actor-" + str(i), "window-" + str(i), new_window=True))
            self.clock.value += 1
        self.browser.windows[999] = ["human-owned"]
        fourth = self.workspace("actor-3", "window-3", new_window=True)
        self.assertTrue(fourth["ok"], fourth)
        self.assertNotIn(windows[0]["window_id"], self.browser.windows)
        self.assertIn(999, self.browser.windows)
        self.assertEqual(self.call("pool_status")["managed_window_count"], 3)

    def test_active_window_and_human_added_tab_are_not_evicted(self):
        self.pool.max_windows = 1
        window = self.workspace("actor-a", "window-a", new_window=True)
        context = self.context("actor-a", window["page_id"])
        blocked = self.workspace("actor-b", "window-b", new_window=True)
        self.assertEqual(blocked["error"]["code"], "WINDOW_CAPACITY")
        self.call("release", {"page_id": window["page_id"], "lease_token": context["lease_token"]})
        self.browser.windows[window["window_id"]].append("human-added-target")
        changed = self.workspace("actor-b", "window-b-again", new_window=True)
        self.assertEqual(changed["error"]["code"], "MANAGED_WINDOW_CHANGED")
        self.assertIn(window["window_id"], self.browser.windows)

    def test_restarted_backend_restores_only_verified_creation_ownership(self):
        self.pool.max_windows = 1
        original = self.workspace("actor-a", "window-a", new_window=True)
        self.pool.close()
        self.pool = self.create_pool()
        self.pool.max_windows = 1
        result = self.workspace("actor-b", "window-b", new_window=True)
        self.assertTrue(result["ok"], result)
        self.assertNotIn(original["window_id"], self.browser.windows)

    def test_resume_original_worker_is_owner_bound_and_allows_fresh_observation(self):
        original = self.lane()
        self.context()
        original.backend.execute_error = BrowserError("transport_error", "fixture", ambiguous=True)
        # Establish an unsettled receipt with a still-live target.
        observed = self.call("observe", {"page_id": 1})
        lease = next(iter(self.pool._leases.values()))
        failed = self.click({"page_id": 1, "lease_token": lease["token"], "expected_epoch": observed["epoch"],
                             "observation_token": observed["observation_token"]})
        self.assertFalse(failed["ok"])
        original.unhealthy = True
        switched = self.workspace("actor-a", "switch-original", replace_unhealthy=True)
        self.assertTrue(switched["ok"], switched)
        denied = self.workspace("actor-b", "steal-original", resume_worker=original.id)
        self.assertEqual(denied["error"]["code"], "WORKSPACE_OWNER_MISMATCH")
        resumed = self.workspace("actor-a", "resume-original", resume_worker=original.id)
        self.assertTrue(resumed["ok"], resumed)
        fresh = self.call("observe", {"page_id": 1})
        reconciled = self.call("reconcile", {"request_id": "click-one", "page_id": 1, "expected_epoch": fresh["epoch"],
                                            "observation_token": fresh["observation_token"], "observed_outcome": "succeeded"})
        self.assertTrue(reconciled["ok"], reconciled)
        self.assertEqual(reconciled["receipt"]["reconciliation"], "succeeded")

    def test_reserved_before_broker_crash_never_dispatches_on_restart(self):
        lane = self.lane()
        self.pool._db.execute("INSERT INTO requests(request_id,actor,worker,operation,kind,state,target_id) VALUES(?,?,?,?,?,'prepared',?)",
                             ("pre-crash", "actor-a", lane.id, "click", "action", self.browser.pages[1]["target_id"]))
        self.pool.close()
        self.pool = self.create_pool()
        result = self.call("click", {"request_id": "pre-crash"})
        self.assertEqual(result["error"]["code"], "REQUEST_OUTCOME_UNKNOWN")
        self.assertEqual(self.lane().backend.calls, [])

    def test_owner_liveness_is_wired_without_impersonation(self):
        resolver = lambda actor: {"state": "exited", "provenance": "test", "observed_at": 1}
        self.pool.set_owner_liveness(resolver)
        self.assertIs(self.lane().controller._owner_liveness, resolver)
        self.assertIs(self.lane("actor-b").controller._owner_liveness, resolver)

    def test_bad_requests_do_not_allocate_or_mutate(self):
        count = len(self.browser.backends)
        for parameters in ({"request_id": "has space"}, {"request_id": "a", "new_window": "yes"},
                           {"request_id": "a", "resume_worker": "primary", "replace_unhealthy": True}):
            self.assertEqual(self.call("workspace", parameters)["error"]["code"], "INVALID_ARGUMENT")
        self.assertEqual(len(self.browser.backends), count)

    def test_workspace_requires_usable_url_and_fingerprints_arguments(self):
        missing = self.call("workspace", {"request_id": "missing-url", "new_window": True})
        self.assertEqual(missing["error"]["code"], "INVALID_ARGUMENT")
        created = self.workspace("actor-a", "usable-window", new_window=True)
        context = self.context("actor-a", created["page_id"])
        self.assertTrue(self.call("navigate", {**context, "request_id": "navigate-created", "url": "http://127.0.0.1/next"})["ok"])
        reused = self.workspace("actor-a", "usable-window", new_window=True, url="http://127.0.0.1/different")
        self.assertEqual(reused["error"]["code"], "REQUEST_ID_REUSED")
        database = (Path(self.temp.name) / "pool.sqlite").read_bytes()
        self.assertNotIn(b"http://127.0.0.1", database)

    def test_historical_request_punctuation_is_supported(self):
        result = self.click(self.context(), request="-.legacy_request:1")
        self.assertTrue(result["ok"], result)
        self.assertTrue(self.call("receipt", {"request_id": "-.legacy_request:1"})["ok"])

    def test_preflight_rejected_request_cannot_skip_later_shared_target_fence(self):
        a, b = self.lane(), self.lane("actor-b")
        context = self.context()
        rejected = self.call("click", {**context, "expected_epoch": "invalid-epoch", "request_id": "rejected",
                                      "target": {"role": "button", "name": "Submit"}})
        self.assertFalse(rejected["ok"])
        self.call("release", {"page_id": 1, "lease_token": context["lease_token"]})
        other_context = self.context("actor-b")
        b.backend.execute_error = BrowserError("transport_error", "fixture", ambiguous=True)
        self.assertFalse(self.click(other_context, "actor-b", "unsettled-other")["ok"])
        result = self.click(context, request="rejected")
        self.assertEqual(result["error"]["code"], "REQUEST_REJECTED")
        self.assertFalse(any(call[0] == "click" for call in a.backend.calls))

    def test_pause_is_global_persistent_and_resume_invalidates_old_leases(self):
        context = self.context()
        paused = self.call("pause", actor="actor-b")
        self.assertEqual(paused["scope"], "shared_pool")
        self.assertEqual(self.workspace("actor-c", "while-paused")["error"]["code"], "PAUSED")
        self.assertEqual(self.click(context)["error"]["code"], "PAUSED")
        self.pool.close()
        self.pool = self.create_pool()
        self.assertTrue(self.call("status")["paused"])
        self.assertTrue(self.call("resume", actor="actor-c")["ok"])
        self.assertTrue(self.call("acquire", {"page_id": 1})["ok"])

    def test_legacy_operator_pause_migrates_to_all_workers(self):
        self.pool.close()
        db = sqlite3.connect(Path(self.temp.name) / "pool.sqlite")
        try:
            db.execute("DELETE FROM settings WHERE key='paused'")
            db.commit()
        finally:
            db.close()
        legacy = Controller(FakeBackend(), self.temp.name)
        legacy.dispatch("pause", {}, "operator")
        legacy.close()
        self.pool = self.create_pool()
        self.assertTrue(self.call("pool_status")["paused"])
        self.assertEqual(self.call("acquire", {"page_id": 1}, "new-actor")["error"]["code"], "PAUSED")

    def test_pause_resume_during_acquire_cannot_overwrite_new_owner(self):
        a = self.lane()
        self.lane("actor-b")
        self.call("list_pages")
        self.call("list_pages", actor="actor-b")
        entered, release = threading.Event(), threading.Event()
        # The first observe is pool preflight; the second is Controller.acquire.
        def block_second():
            if a.backend.observe_count == 2:
                entered.set()
                release.wait(5)
        a.backend.on_observe = block_second
        outcome = []
        thread = threading.Thread(target=lambda: outcome.append(self.call("acquire", {"page_id": 1})))
        thread.start()
        self.assertTrue(entered.wait(2))
        self.assertTrue(self.call("pause")["ok"])
        self.assertTrue(self.call("resume")["ok"])
        replacement = self.call("acquire", {"page_id": 1}, "actor-b")
        self.assertTrue(replacement["ok"], replacement)
        release.set()
        thread.join(2)
        self.assertFalse(thread.is_alive())
        self.assertEqual(outcome[0]["error"]["code"], "LEASE_FENCED")
        target = self.browser.pages[1]["target_id"]
        self.assertEqual(self.pool._leases[target]["actor"], "actor-b")
        self.assertEqual(self.pool._leases[target]["token"], replacement["lease_token"])

    def test_shared_unknown_without_stable_target_is_visible_not_bypassed(self):
        self.lane()
        self.pool._db.execute("INSERT INTO requests(request_id,actor,worker,operation,kind,state) VALUES('legacy-null','legacy','primary','click','action','unknown')")
        result = self.call("acquire", {"page_id": 1}, "actor-b")
        self.assertEqual(result["error"]["code"], "TARGET_UNCERTAINTY_UNSCOPED")
        self.assertTrue(self.call("list_pages", actor="actor-b")["ok"])

    def test_changed_oldest_window_does_not_hide_next_owned_idle_window(self):
        self.pool.max_windows = 2
        first = self.workspace("actor-a", "first", new_window=True)
        self.clock.value += 1
        second = self.workspace("actor-b", "second", new_window=True)
        self.browser.windows[first["window_id"]].append("human-added")
        third = self.workspace("actor-c", "third", new_window=True)
        self.assertTrue(third["ok"], third)
        self.assertIn(first["window_id"], self.browser.windows)
        self.assertNotIn(second["window_id"], self.browser.windows)

    def test_stop_gate_is_not_reset_by_broker_restart(self):
        lane = self.lane()
        lane.backend.read_failures.append(BrowserError("policy_denied", "fixture"))
        self.call("list_pages")
        self.pool.close()
        self.pool = self.create_pool()
        result = self.workspace("actor-b", "must-not-bypass")
        self.assertEqual(result["error"]["code"], "POOL_ACCESS_DENIED")

    def test_new_actor_can_use_existing_healthy_lane_while_other_consent_waits(self):
        a, b = self.lane("actor-a"), self.lane("actor-b")
        self.assertTrue(self.call("list_pages", actor="actor-b")["ok"])
        a.backend.gate_error = "consent_required"
        self.assertFalse(self.call("list_pages", actor="actor-a")["ok"])
        count = len(self.browser.backends)
        read = self.call("list_pages", actor="actor-c")
        self.assertTrue(read["ok"], read)
        self.assertEqual(read["worker_id"], b.id)
        self.assertEqual(len(self.browser.backends), count)

    def test_consent_resolution_requires_fresh_connected_gate_evidence(self):
        lane = self.lane()
        lane.backend.gate_error = "consent_required"
        self.call("list_pages")
        self.assertTrue(self.call("pool_status")["approval_pending"])
        # Simulate the actual Chrome gate being allowed externally, not another
        # connection attempt or a fictional approval click.
        lane.backend.gate_error = None
        lane.backend.connection = lane.backend.gate = "connected"
        self.call("status")
        self.assertFalse(self.call("pool_status")["approval_pending"])
        self.assertTrue(self.workspace("actor-b", "after-consent")["ok"])

    def pending_lane(self, actor="actor-a"):
        lane = self.lane(actor)
        lane.backend.gate_error = "consent_required"
        self.assertFalse(self.call("list_pages", actor=actor)["ok"])
        self.assertEqual(lane.stop_code, "CONSENT_REQUIRED")
        return lane

    def test_foreign_pool_status_refreshes_same_pending_attempt_to_connected(self):
        lane = self.pending_lane()
        identity = dict(lane.gate_provenance)
        lane.backend.gate_error = None
        lane.backend.connection = lane.backend.gate = "connected"
        count = len(self.browser.backends)
        status = self.call("pool_status", actor="foreign-observer")
        self.assertFalse(status["approval_pending"], status)
        self.assertEqual(status["blocking_workers"], [])
        self.assertEqual(len(self.browser.backends), count)
        self.assertEqual(lane.gate_refresh_reason, "same_attempt_connected")
        self.assertEqual(lane.controller._db.execute("SELECT COUNT(*) FROM actions").fetchone()[0], 0)
        self.assertEqual(self.pool._db.execute("SELECT COUNT(*) FROM gates").fetchone()[0], 0)
        event = json.loads(self.pool._db.execute("SELECT evidence_json FROM gate_events WHERE kind='consent_marker_retired'").fetchone()[0])
        self.assertEqual(event["previous"]["attempt_id"], identity["attempt_id"])
        self.assertFalse(event["authorization_granted"])

    def test_foreign_status_retires_proven_failed_attempt_but_preserves_unknown_actions(self):
        lane = self.pending_lane()
        self.pool._db.execute("INSERT INTO requests(request_id,actor,worker,operation,kind,state,target_id) VALUES('earlier-unknown','actor-a',?,'click','action','unknown',?)",
                             (lane.id, self.browser.pages[1]["target_id"]))
        lane.backend.terminal_transport_failure()
        status = self.call("pool_status", actor="foreign-observer")
        self.assertFalse(status["approval_pending"], status)
        self.assertEqual(lane.gate_refresh_reason, "same_attempt_transport_failed")
        self.assertTrue(lane.unhealthy)
        self.assertEqual(self.pool._db.execute("SELECT state FROM requests WHERE request_id='earlier-unknown'").fetchone()[0], "unknown")
        event = json.loads(self.pool._db.execute("SELECT evidence_json FROM gate_events WHERE kind='consent_marker_retired'").fetchone()[0])
        self.assertFalse(event["actions_reconciled"])
        self.assertEqual(event["terminal_source"], "node_transport_error")
        self.assertTrue(self.workspace("actor-b", "new-after-ended-consent")["ok"])
        self.assertEqual(lane.backend.gate, "failed")

    def test_actual_pending_gate_reports_worker_freshness_without_new_connection(self):
        lane = self.pending_lane()
        count = len(self.browser.backends)
        status = self.call("pool_status", actor="foreign-observer")
        self.assertTrue(status["approval_pending"])
        blocker = status["blocking_workers"][0]
        self.assertEqual(blocker["worker_id"], lane.id)
        self.assertTrue(blocker["gate_fresh"])
        self.assertEqual(blocker["refresh_reason"], "approval_still_pending")
        self.assertEqual(blocker["age_seconds"], 0)
        blocked = self.workspace("new-actor", "must-stay-one-attempt", new_window=True)
        self.assertEqual(blocked["error"]["code"], "POOL_APPROVAL_PENDING")
        self.assertEqual(blocked["blocking_workers"][0]["worker_id"], lane.id)
        self.assertEqual(len(self.browser.backends), count)
        self.assertEqual(lane.backend.window_calls, 0)

    def test_cached_connected_idle_missing_and_timeout_do_not_retire_pending(self):
        lane = self.pending_lane()
        lane.backend.connection = lane.backend.gate = "connected"
        lane.backend.gate_fresh = False
        self.assertTrue(self.call("pool_status", actor="foreign")["approval_pending"])
        lane.backend.connection = lane.backend.gate = "idle"
        lane.backend.gate_fresh = True
        self.assertTrue(self.call("pool_status", actor="foreign")["approval_pending"])
        status_fn = lane.backend.connection_status
        lane.backend.connection_status = lambda: None
        self.assertTrue(self.call("pool_status", actor="foreign")["approval_pending"])
        def timeout():
            raise BrowserError("read_timeout", "fixture status timed out")
        lane.backend.connection_status = timeout
        self.assertTrue(self.call("pool_status", actor="foreign")["approval_pending"])
        lane.backend.connection_status = status_fn
        self.assertEqual(lane.stop_code, "CONSENT_REQUIRED")
        self.assertEqual(self.pool._db.execute("SELECT COUNT(*) FROM gate_events WHERE kind='consent_marker_retired'").fetchone()[0], 0)

    def test_generic_connection_failure_is_not_proof_the_consent_attempt_ended(self):
        lane = self.pending_lane()
        lane.backend.terminal_transport_failure(authoritative=False)
        status = self.call("pool_status", actor="foreign")
        self.assertTrue(status["approval_pending"])
        self.assertEqual(status["blocking_workers"][0]["refresh_reason"], "terminal_failure_not_proven_transport")

    def test_terminal_proof_must_match_original_helper_and_attempt(self):
        lane = self.pending_lane()
        lane.backend.terminal_transport_failure()
        actual = dict(lane.backend.attempt_override)
        for field in ("helper_instance", "attempt_id"):
            with self.subTest(field=field):
                lane.backend.attempt_override = {**actual, field: str(uuid.uuid4())}
                status = self.call("pool_status", actor="foreign")
                self.assertTrue(status["approval_pending"])
                self.assertEqual(status["blocking_workers"][0]["refresh_reason"], "attempt_identity_mismatch")
        lane.backend.attempt_override = actual
        self.assertFalse(self.call("pool_status", actor="foreign")["approval_pending"])

    def test_terminal_gate_does_not_retire_while_handlers_or_approval_are_unsettled(self):
        lane = self.pending_lane()
        lane.backend.terminal_transport_failure()
        initial_health = dict(lane.backend.health)
        for field, value in (("pending_read_count", 1), ("outstanding_request_count", 1), ("active_caller_count", 1),
                             ("unsettled_dispatch_count", 1), ("pending_approval_possible", True),
                             ("late_terminal_notice_pending", True), ("pending_read_count", False)):
            with self.subTest(field=field, value=value):
                lane.backend.health = {**initial_health, field: value}
                self.assertTrue(self.call("pool_status", actor="foreign")["approval_pending"])
        lane.backend.health = initial_health
        lane.backend.gate_deferred = True
        self.assertTrue(self.call("pool_status", actor="foreign")["approval_pending"])
        lane.backend.gate_deferred = False
        self.assertFalse(self.call("pool_status", actor="foreign")["approval_pending"])

    def test_auth_and_late_denial_override_consent_and_remain_sticky(self):
        lane = self.pending_lane()
        lane.backend.terminal_transport_failure()
        lane.backend.failure_evidence["subtype"] = "authentication_required"
        status = self.call("pool_status", actor="foreign")
        self.assertEqual(status["blocking_workers"][0]["code"], "AUTH_REQUIRED")
        lane.backend.failure_evidence = None
        lane.backend.attempt_override = None
        lane.backend.connection = lane.backend.gate = "connected"
        lane.backend.health["last_late_code"] = "policy_denied"
        status = self.call("pool_status", actor="foreign")
        self.assertEqual(status["blocking_workers"][0]["code"], "POLICY_DENIED")
        lane.backend.health["last_late_code"] = None
        self.pool._refresh_connection(lane, {"error": {"code": "CONSENT_REQUIRED"}})
        self.assertEqual(lane.stop_code, "POLICY_DENIED")

    def test_global_denial_has_priority_over_an_earlier_pending_worker(self):
        a, b = self.lane(), self.lane("actor-b")
        self.call("list_pages", actor="actor-b")
        a.backend.gate_error = "consent_required"
        self.call("list_pages")
        b.backend.read_failures.append(BrowserError("policy_denied", "fixture"))
        self.call("list_pages", actor="actor-b")
        status = self.call("pool_status", actor="foreign")
        self.assertEqual(status["blocking_workers"][0]["worker_id"], b.id)
        self.assertEqual(status["blocking_workers"][0]["code"], "POLICY_DENIED")
        self.assertEqual(self.pool._gate(), b.id)

    def test_consent_attempt_provenance_survives_restart_without_idle_success_inference(self):
        lane = self.pending_lane()
        original = dict(lane.gate_provenance)
        self.assertIn("helper_instance", original)
        self.assertIn("attempt_id", original)
        self.pool.close()
        self.pool = self.create_pool()
        status = self.call("pool_status", actor="foreign")
        restored = self.pool._lanes[lane.id]
        self.assertTrue(status["approval_pending"])
        self.assertEqual(restored.gate_provenance, original)
        restored.backend.connection = restored.backend.gate = "connected"
        self.assertTrue(self.call("pool_status", actor="foreign")["approval_pending"])
        self.assertEqual(restored.gate_refresh_reason, "attempt_identity_mismatch")

    def test_foreign_diagnostic_skips_busy_worker_and_holds_no_global_mutex(self):
        a, b = self.lane(), self.lane("actor-b")
        self.call("list_pages", actor="actor-b")
        a.backend.gate_error = "consent_required"
        self.call("list_pages")
        original_status = a.backend.connection_status
        entered, release, result = threading.Event(), threading.Event(), []
        def delayed_status():
            entered.set()
            release.wait(5)
            return original_status()
        a.backend.connection_status = delayed_status
        thread = threading.Thread(target=lambda: result.append(self.call("pool_status", actor="foreign")))
        thread.start()
        self.assertTrue(entered.wait(2))
        start = time.monotonic()
        self.assertTrue(self.call("list_pages", actor="actor-b")["ok"])
        cached = self.call("status")
        self.assertTrue(cached["gate_refreshing"])
        self.assertLess(time.monotonic() - start, 1)
        release.set()
        thread.join(2)
        self.assertFalse(thread.is_alive())
        self.assertTrue(result[0]["approval_pending"])

    def test_gate_diagnostic_refresh_budget_is_two_workers_with_round_robin(self):
        self.pool.max_workers = 6
        lanes = [self.lane("actor-" + str(index)) for index in range(4)]
        for lane in lanes:
            lane.backend.connection, lane.backend.gate = "awaiting_authorization", "pending"
            self.pool._refresh_connection(lane, {"error": {"code": "CONSENT_REQUIRED"}})
        before = [lane.backend.status_calls for lane in lanes]
        self.call("pool_status", actor="foreign")
        after = [lane.backend.status_calls for lane in lanes]
        self.assertEqual(sum(after[i] - before[i] for i in range(4)), 2)
        self.call("pool_status", actor="foreign")
        self.assertEqual([lane.backend.status_calls - before[index] for index, lane in enumerate(lanes)], [1, 1, 1, 1])

    def stage_legacy_pool_migration(self):
        self.clock.value = datetime.fromisoformat("2026-12-02T18:00:00+00:00").timestamp()
        lane = self.lane()
        lane.controller._db.execute("INSERT INTO actions(request_id,client_id,operation,page_id,state,created,updated,target_id) "
            "VALUES('preserved-unknown','actor-a','click',1,'unknown',1,2,?)", (self.browser.pages[1]["target_id"],))
        self.pool._synchronize(lane)
        before = [tuple(row) for row in lane.controller._db.execute("SELECT * FROM actions ORDER BY request_id")]
        self.pool.close()
        connection = sqlite3.connect(Path(self.temp.name) / "pool.sqlite")
        try:
            # Model the actual 0.5.0 two-column gate schema, not a modern marker.
            connection.executescript("DROP TABLE gates; CREATE TABLE gates(worker TEXT PRIMARY KEY,code TEXT NOT NULL); "
                "INSERT INTO gates VALUES('primary','CONSENT_REQUIRED');")
            connection.commit()
        finally:
            connection.close()
        proof = {"schema_version": 1, "worker_id": "primary", "old_backend_epoch": "old-backend-1",
            "diagnostic_observed_at": "2026-12-02T17:59:40Z",
            "connection": {"browser_connection": "reconnect_required",
                "connection_gate": {"state": "failed", "fresh": True, "attempt_count": 1,
                    "deferred_for_pending_handler": False, "failure": {"subtype": "endpoint_unavailable",
                        "phase": "connection_attempt", "timestamp": "2026-12-02T17:59:00.500Z",
                        "event_id": "11111111-1111-1111-1111-111111111111"}},
                "read_recovery": {"state": "ready", "pending_read_count": 0, "outstanding_request_count": 0,
                    "active_caller_count": 0, "unsettled_dispatch_count": 0, "pending_approval_possible": False,
                    "late_terminal_notice_pending": False, "last_late_code": None}},
            "helper_exit": {"pid": 100, "parent_pid": 50, "created_at": "2026-12-02T17:00:00Z",
                "command_sha256": "a" * 64, "executable_path_sha256": "b" * 64,
                "before_alive_verified": True, "exit_verified": True, "exit_observed_at": "2026-12-02T17:59:50Z"},
            "chrome_exit": {"authorization": "explicit_user_restart", "pid": 101,
                "created_at": "2026-12-02T17:00:00Z", "exit_verified": True,
                "exit_window_start": "2026-12-02T17:59:00.200Z", "exit_window_end": "2026-12-02T17:59:00.800Z"}}
        staged = prepare_migration(self.temp.name, "primary", proof, now=self.clock.value)
        return before, staged

    def test_actual_pool_startup_consumes_bound_legacy_receipt_before_journal_synchronization(self):
        before, staged = self.stage_legacy_pool_migration()
        self.pool = self.create_pool()
        result = self.call("pool_status", actor="fresh-operator")
        self.assertEqual(result["legacy_gate_migration"]["applied"], 1, result)
        self.assertEqual(result["legacy_gate_migration"]["rejected_count"], 0)
        self.assertFalse(result["approval_pending"])
        self.assertFalse(result["legacy_gate_migration"]["consent_granted"])
        after = [tuple(row) for row in self.pool._lanes["primary"].controller._db.execute("SELECT * FROM actions ORDER BY request_id")]
        self.assertEqual(after, before)
        self.assertEqual(self.pool._db.execute("SELECT state FROM requests WHERE request_id='preserved-unknown'").fetchone()[0], "unknown")
        self.assertTrue(Path(staged["path"]).is_file())
        self.assertTrue(all(backend.calls == [] for backend in self.browser.backends))

    def test_actual_pool_startup_rejects_changed_binding_and_retains_legacy_stop(self):
        before, staged = self.stage_legacy_pool_migration()
        connection = sqlite3.connect(Path(self.temp.name) / "pool.sqlite")
        try:
            connection.execute("UPDATE requests SET state='rejected' WHERE request_id='preserved-unknown'")
            connection.commit()
        finally:
            connection.close()
        self.pool = self.create_pool()
        result = self.call("pool_status", actor="fresh-operator")
        self.assertEqual(result["legacy_gate_migration"]["applied"], 0)
        self.assertEqual(result["legacy_gate_migration"]["rejected_count"], 1)
        self.assertTrue(result["approval_pending"])
        self.assertEqual(result["blocking_workers"][0]["provenance"], "legacy_unattributed")
        after = [tuple(row) for row in self.pool._lanes["primary"].controller._db.execute("SELECT * FROM actions ORDER BY request_id")]
        self.assertEqual(after, before)

    def test_window_retirement_holds_global_target_fence(self):
        self.pool.max_windows = 1
        a = self.lane("actor-a")
        self.lane("actor-c")
        old = self.workspace("actor-a", "old-window", new_window=True)
        self.call("list_pages", actor="actor-c")
        close = a.backend.close_managed_window
        entered, release = threading.Event(), threading.Event()
        def blocked_close(*args):
            entered.set()
            release.wait(5)
            return close(*args)
        a.backend.close_managed_window = blocked_close
        result = []
        thread = threading.Thread(target=lambda: result.append(self.workspace("actor-b", "new-window", new_window=True)))
        thread.start()
        self.assertTrue(entered.wait(2))
        attempted = self.call("acquire", {"page_id": old["page_id"]}, "actor-c")
        self.assertEqual(attempted["error"]["code"], "TARGET_RETIRING")
        release.set()
        thread.join(2)
        self.assertFalse(thread.is_alive())
        self.assertTrue(result[0]["ok"], result)

    def test_pause_preserves_read_and_reconciliation_on_existing_lanes(self):
        lane = self.lane()
        context = self.context()
        lane.backend.execute_error = BrowserError("transport_error", "fixture", ambiguous=True)
        self.assertFalse(self.click(context)["ok"])
        self.call("pause")
        count = len(self.browser.backends)
        self.assertTrue(self.call("list_pages", actor="new-observer")["ok"])
        self.assertEqual(len(self.browser.backends), count)
        fresh = self.call("observe", {"page_id": 1})
        self.assertTrue(fresh["ok"], fresh)
        lane.backend.execute_error = None
        self.assertTrue(self.call("screenshot", {"page_id": 1})["ok"])
        reconciled = self.call("reconcile", {"request_id": "click-one", "page_id": 1, "expected_epoch": fresh["epoch"],
            "observation_token": fresh["observation_token"], "observed_outcome": "succeeded"})
        self.assertTrue(reconciled["ok"], reconciled)
        self.assertEqual(self.call("acquire", {"page_id": 1})["error"]["code"], "PAUSED")

    def start_blocked_input(self):
        lane = self.lane()
        self.lane("actor-b")
        self.call("list_pages", actor="actor-b")
        context = self.context()
        execute = lane.backend.execute
        entered, release, result = threading.Event(), threading.Event(), []
        def blocked(*args):
            entered.set()
            release.wait(5)
            return execute(*args)
        lane.backend.execute = blocked
        thread = threading.Thread(target=lambda: result.append(self.click(context, request="busy-action")))
        thread.start()
        self.assertTrue(entered.wait(2))
        self.addCleanup(lambda: (release.set(), thread.join(2)))
        return lane, release, thread, result

    def test_busy_input_receipt_is_readonly_owner_bound_and_nonblocking(self):
        lane, release, thread, result = self.start_blocked_input()
        receipt = self.call("receipt", {"request_id": "busy-action"})
        self.assertTrue(receipt["ok"], receipt)
        self.assertEqual(receipt["receipt"]["state"], "in_flight")
        self.assertEqual(receipt["status_observation"], "read_only_journal")
        self.assertEqual(self.call("receipt", {"request_id": "busy-action"}, "actor-b")["error"]["code"], "REQUEST_OWNER_MISMATCH")
        self.assertEqual(self.call("receipt", {"request_id": "busy-action", "extra": True})["error"]["code"], "INVALID_ARGUMENT")
        self.assertTrue(self.call("list_pages", actor="actor-b")["ok"])
        release.set()
        thread.join(2)
        self.assertTrue(result[0]["ok"], result)

    def test_busy_receipt_missing_row_is_unknown_and_other_ticket_kinds_are_rejected(self):
        lane, release, thread, result = self.start_blocked_input()
        for request, kind in (("reserved-no-row", "action"), ("repair-ticket", "repair")):
            self.pool._db.execute("INSERT INTO requests(request_id,actor,worker,operation,kind,state) VALUES(?,?,?,?,?,'prepared')",
                                 (request, "actor-a", lane.id, "click" if kind == "action" else "repair_connection", kind))
        missing = self.call("receipt", {"request_id": "reserved-no-row"})
        self.assertEqual(missing["error"]["code"], "REQUEST_OUTCOME_UNKNOWN")
        self.assertTrue(missing["ambiguous"])
        self.assertEqual(self.call("receipt", {"request_id": "repair-ticket"})["error"]["code"], "REQUEST_KIND_MISMATCH")
        release.set()
        thread.join(2)

    def test_busy_receipt_sqlite_unavailable_does_not_poison_unrelated_reads(self):
        lane, release, thread, result = self.start_blocked_input()
        with patch("browser_workstation.pool.sqlite3.connect", side_effect=sqlite3.OperationalError("fixture unavailable")):
            receipt = self.call("receipt", {"request_id": "busy-action"})
            self.assertEqual(receipt["error"]["code"], "RECEIPT_UNAVAILABLE")
            self.assertTrue(receipt["ambiguous"])
            self.assertTrue(self.call("list_pages", actor="actor-b")["ok"])
        self.assertFalse(self.pool._journal_fault)
        release.set()
        thread.join(2)

    def test_busy_receipt_database_read_holds_no_pool_mutex(self):
        lane, release, thread, result = self.start_blocked_input()
        original_connect = sqlite3.connect
        entered, finish, receipts = threading.Event(), threading.Event(), []
        def delayed_connect(*args, **kwargs):
            if kwargs.get("uri"):
                entered.set()
                finish.wait(5)
            return original_connect(*args, **kwargs)
        with patch("browser_workstation.pool.sqlite3.connect", side_effect=delayed_connect):
            reader = threading.Thread(target=lambda: receipts.append(self.call("receipt", {"request_id": "busy-action"})))
            reader.start()
            self.assertTrue(entered.wait(2))
            self.assertTrue(self.call("list_pages", actor="actor-b")["ok"])
            self.assertTrue(self.call("pool_status")["ok"])
            finish.set()
            reader.join(2)
        self.assertTrue(receipts[0]["ok"], receipts)
        release.set()
        thread.join(2)


@unittest.skipUnless(os.environ.get("XYFLOW_AVAILABILITY_OWNED") == "1", "Explicit isolated Chrome pool audit only")
class OwnedChromePoolTests(unittest.TestCase):
    def test_independent_helpers_real_target_fences_repair_and_managed_workspace(self):
        root = Path(__file__).resolve().parents[1]
        state = root / "state"
        state.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="pool-owned-", dir=state, ignore_cleanup_errors=True) as directory, FixtureServer() as fixture:
            self.assertTrue(Path(directory).resolve().is_relative_to(state.resolve()))
            config = {"mode": "test", "state_dir": directory, "project_root": str(root),
                      "allowed_origins": [fixture.origin], "request_timeout": 20, "startup_timeout": 45}
            backends = []
            def factory(settings):
                backend = GoogleBackend(settings)
                if backends:
                    # Allocation is now explicit and can precede the first
                    # helper's launch. Resolve its owned-browser endpoint only
                    # when this independent helper actually connects.
                    def attach_existing():
                        backend._browser_url = backends[0]._browser_url
                        self.assertIsNotNone(backend._browser_url)
                    backend._launch_browser = attach_existing
                backends.append(backend)
                return backend
            pool = PoolSupervisor(config, backend_factory=factory)
            def call(method, params=None, actor="owned-a"):
                return pool.dispatch(method, params or {}, actor)
            try:
                # Allocate two independent workers before either connects. A
                # fresh actor otherwise deliberately reuses a quiet connection.
                self.assertTrue(call("workspace", {"request_id": "owned-a-allocation"})["ok"])
                self.assertTrue(call("workspace", {"request_id": "owned-b-allocation"}, "owned-b")["ok"])
                window = call("workspace", {"request_id": "owned-window", "new_window": True, "url": fixture.origin + "/fixture"})
                self.assertTrue(window["ok"], window)
                first = backends[0]
                browser = first._browser
                browser_pid = browser.pid
                observed = call("observe", {"page_id": window["page_id"]})
                self.assertTrue(observed["ok"], observed)
                self.assertEqual(observed["page"]["target_id"], window["target_id"])
                count = len(backends)
                self.assertTrue(call("status", actor="fresh-observer")["ok"])
                reused = call("list_pages", actor="fresh-observer")
                self.assertTrue(reused["ok"], reused)
                self.assertEqual(reused["worker_id"], window["worker_id"])
                self.assertEqual(len(backends), count)
                self.assertIsNone(backends[1]._rpc)
                call("status", actor="owned-b")
                independent = call("list_pages", actor="owned-b")
                self.assertTrue(independent["ok"], independent)
                lease = call("acquire", {"page_id": window["page_id"]})
                self.assertTrue(lease["ok"], lease)
                sibling_pages = call("list_pages", actor="owned-b")["pages"]
                sibling_page = next(page["id"] for page in sibling_pages if page["url"] == fixture.origin + "/fixture")
                self.assertEqual(call("acquire", {"page_id": sibling_page}, "owned-b")["error"]["code"], "TARGET_LEASE_BUSY")
                # Create a real navigate effect but lose only its acknowledgement.
                original_execute = first.execute
                dispatches = []
                def lost_reply(operation, page_id, args):
                    result = original_execute(operation, page_id, args)
                    dispatches.append(operation)
                    raise BrowserError("transport_error", "Owned fixture dropped response", ambiguous=True)
                first.execute = lost_reply
                unknown = call("navigate", {"request_id": "owned-uncertain", "page_id": window["page_id"],
                    "lease_token": lease["lease_token"], "expected_epoch": observed["epoch"],
                    "observation_token": observed["observation_token"], "url": fixture.origin + "/fixture?after=1"})
                first.execute = original_execute
                self.assertFalse(unknown["ok"], unknown)
                self.assertEqual(unknown["receipt"]["state"], "unknown")
                self.assertTrue(call("release", {"page_id": window["page_id"], "lease_token": lease["lease_token"]})["ok"])
                self.assertEqual(call("acquire", {"page_id": sibling_page}, "owned-b")["error"]["code"], "TARGET_UNSETTLED")
                old_rpc = first._rpc
                old_rpc.process.terminate()
                old_rpc.process.wait(5)
                self.assertTrue(call("list_pages", actor="owned-b")["ok"])
                status = call("status")
                repair = call("repair_connection", {"request_id": "owned-repair", "expected_epoch": status["epoch"]})
                self.assertTrue(repair["ok"], repair)
                self.assertEqual(first._browser.pid, browser_pid)
                self.assertIsNone(browser.poll())
                receipt = call("receipt", {"request_id": "owned-uncertain"})
                self.assertEqual(receipt["receipt"]["state"], "unknown")
                replay = call("navigate", {"request_id": "owned-uncertain", "page_id": window["page_id"],
                    "lease_token": lease["lease_token"], "expected_epoch": observed["epoch"],
                    "observation_token": observed["observation_token"], "url": fixture.origin + "/fixture?after=1"})
                self.assertEqual(replay["receipt"]["state"], "unknown")
                self.assertEqual(dispatches, ["navigate"])
            finally:
                pool.close()


if __name__ == "__main__":
    unittest.main()
