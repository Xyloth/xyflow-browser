"""Independent helper/target coordination, using only owned deterministic fixtures."""
from __future__ import annotations

import copy
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from browser_workstation.core import Controller
from browser_workstation.errors import BrowserError
from browser_workstation.pool import PoolSupervisor
from browser_workstation.backend import GoogleBackend
from browser_workstation.fixtures import FixtureServer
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

    def connection_status(self):
        return {"browser_connection": self.connection, "connection_gate": {"state": self.gate}}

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

    def test_status_and_pool_status_do_not_connect(self):
        result = self.call("status")
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["browser_connection"]["browser_connection"], "idle")
        self.assertTrue(self.call("pool_status")["ok"])
        self.assertEqual(self.browser.backends[0].calls, [])
        self.assertEqual(self.browser.backends[0].observe_count, 0)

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
        self.assertEqual(self.workspace("actor-b", "blocked-new")["error"]["code"], "POOL_APPROVAL_PENDING")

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
        a = self.lane()
        context = self.context()
        rejected = self.call("click", {**context, "expected_epoch": "invalid-epoch", "request_id": "rejected",
                                      "target": {"role": "button", "name": "Submit"}})
        self.assertFalse(rejected["ok"])
        self.call("release", {"page_id": 1, "lease_token": context["lease_token"]})
        b = self.lane("actor-b")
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
        self.assertEqual(result["error"]["code"], "POOL_APPROVAL_PENDING")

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

    def test_window_retirement_holds_global_target_fence(self):
        self.pool.max_windows = 1
        a = self.lane("actor-a")
        old = self.workspace("actor-a", "old-window", new_window=True)
        self.lane("actor-c")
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
                    backend._browser_url = backends[0]._browser_url
                    backend._launch_browser = Mock()
                backends.append(backend)
                return backend
            pool = PoolSupervisor(config, backend_factory=factory)
            def call(method, params=None, actor="owned-a"):
                return pool.dispatch(method, params or {}, actor)
            try:
                window = call("workspace", {"request_id": "owned-window", "new_window": True, "url": fixture.origin + "/fixture"})
                self.assertTrue(window["ok"], window)
                first = backends[0]
                browser = first._browser
                browser_pid = browser.pid
                observed = call("observe", {"page_id": window["page_id"]})
                self.assertTrue(observed["ok"], observed)
                self.assertEqual(observed["page"]["target_id"], window["target_id"])
                call("status", actor="owned-b")
                self.assertTrue(call("list_pages", actor="owned-b")["ok"])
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
