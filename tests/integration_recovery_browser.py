"""Owned Chrome/local HTTP acceptance. Never connects to an enrolled profile.

This validates nested/dynamic frame coverage, retained inactive controls and a
reactive controlled composer. The fixture is not React itself; input/state/commit
events are deliberately measured. No model calls or internet traffic are used.
"""
from __future__ import annotations

from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sys
import threading
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from browser_workstation.backend import GoogleBackend
from browser_workstation.core import Controller


class Fixture:
    def __init__(self):
        self.counts = Counter()
        self.lock = threading.Lock()
        fixture = self
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                length = min(int(self.headers.get("Content-Length", "0")), 65536)
                self.rfile.read(length)
                with fixture.lock:
                    fixture.counts[self.path] += 1
                self.send_response(204)
                self.end_headers()

            def do_GET(self):
                if self.path.startswith("/frame/"):
                    number = int(self.path.rsplit("/", 1)[-1])
                    nested = f'<iframe title="Nested frame {number+1}" src="/frame/{number+1}" width="500" height="200"></iframe>' if number < 11 else ''
                    html = f'<!doctype html><title>Frame {number}</title><h2>Frame {number} heading</h2><button>Frame {number} action</button>{nested}'
                else:
                    html = '''<!doctype html><title>Recovery acceptance fixture</title>
<style>body{font:16px sans-serif}textarea{width:600px;height:70px}iframe{display:block}</style>
<h1>Recovery acceptance fixture</h1>
<section hidden><h2>Old hidden slide</h2><button onclick="fetch('/old-hidden',{method:'POST'})">Continue lesson</button></section>
<section inert><h2>Old inert slide</h2><button onclick="fetch('/old-inert',{method:'POST'})">Continue lesson</button></section>
<section><h2>Current slide</h2><button onclick="fetch('/current',{method:'POST'});document.querySelector('#currentState').textContent='Current slide continued'">Continue lesson</button><p id="currentState">Current slide ready</p></section>
<form id="composer"><label for="message">Practice response</label><textarea id="message"></textarea><button id="send" disabled>Send response</button></form>
<p id="composerState">Composer empty</p><p id="receipt">Not submitted</p>
<button id="removeFrame">Remove last nested frame</button><p id="frameState">Nested frames attached</p>
<button id="hideFrame">Hide last nested frame</button>
<iframe id="nested" title="Nested frame 0" src="/frame/0" width="650" height="350"></iframe>
<script>
let model='',submitting=false;
const message=document.querySelector('#message'),send=document.querySelector('#send');
message.addEventListener('input',()=>{model=message.value;send.disabled=!model.trim();document.querySelector('#composerState').textContent='Composer ready '+model.length;fetch('/input',{method:'POST'});});
document.querySelector('#composer').addEventListener('submit',async event=>{event.preventDefault();if(submitting||!model.trim())return;submitting=true;send.disabled=true;await fetch('/submit',{method:'POST',body:model});document.querySelector('#receipt').textContent='Submitted exactly once';});
document.querySelector('#removeFrame').onclick=()=>{let doc=document;let last;while(doc.querySelector('iframe')){last=doc.querySelector('iframe');doc=last.contentDocument;}last.remove();document.querySelector('#frameState').textContent='Last nested frame removed';};
document.querySelector('#hideFrame').onclick=()=>{let doc=document;let last;while(doc.querySelector('iframe')){last=doc.querySelector('iframe');doc=last.contentDocument;}last.hidden=true;document.querySelector('#frameState').textContent='Last nested frame hidden';};
</script>'''
                body = html.encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.origin = f"http://127.0.0.1:{self.server.server_port}"

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)


def run():
    state = ROOT / "state" / ("recovery-owned-" + uuid.uuid4().hex)
    report = {"kind": "real_owned_headless_chrome_local_fixtures", "user_profile_used": False,
              "external_network_used": False, "model_api_calls": 0, "checks": [], "started_at": time.time()}
    def check(name, condition, detail=None):
        entry = {"name": name, "passed": bool(condition)}
        if detail is not None:
            entry["detail"] = detail
        report["checks"].append(entry)
        print(json.dumps(entry), flush=True)
        if not condition:
            raise AssertionError(name)
    fixture = Fixture()
    backend = GoogleBackend({"project_root": str(ROOT), "mode": "test", "state_dir": str(state / "browser"),
                             "allowed_origins": [fixture.origin], "request_timeout": 30, "startup_timeout": 45})
    controller = Controller(backend, state / "ledger")
    actor = "recovery-acceptance"
    try:
        page = backend.new_page(fixture.origin + "/exercise")
        page_id = page["id"]
        check("owned_chrome_fixture_opened", page["url"] == fixture.origin + "/exercise")
        observed = backend.observe(page_id)
        check("nested_thirteen_frame_identity", len(observed["frames"]) == 13, len(observed["frames"]))
        coverage = observed["accessibility_coverage"]
        check("frame_coverage_diagnostic_present", coverage["scope"] == "frame_document_roots", coverage)
        check("all_nested_document_roots_represented", coverage["state"] == "complete" and coverage["mapped_frame_count"] == 13)
        check("no_false_fulltext_or_visibility_guarantee", coverage["full_text_guaranteed"] is False and coverage["visibility_guaranteed"] is False)
        check("deepest_frame_controls_readable", any(e["name"] == "Frame 11 action" for e in observed["elements"]))
        candidates = [e for e in observed["elements"] if e["role"] == "button" and e["name"] == "Continue lesson"]
        check("retained_hidden_and_inert_duplicates_excluded", len(candidates) == 1, len(candidates))
        lease = controller.dispatch("acquire", {"page_id": page_id, "ttl": 120}, actor)
        check("lease_acquired", lease.get("ok"), lease if not lease.get("ok") else None)
        def action(operation, target, extra=None):
            observation = controller.dispatch("observe", {"page_id": page_id}, actor)
            check("fresh_observation_for_" + operation, observation.get("ok"), observation if not observation.get("ok") else None)
            args = {"page_id": page_id, "lease_token": lease["lease_token"], "expected_epoch": observation["epoch"],
                    "observation_token": observation["observation_token"], "request_id": "owned-" + uuid.uuid4().hex,
                    "target": target, **(extra or {})}
            return controller.dispatch(operation, args, actor), args
        result, _ = action("click", {"role": "button", "name": "Continue lesson"})
        check("current_slide_click_acknowledged", result.get("ok"), result if not result.get("ok") else None)
        check("correct_retained_slide_target_only", fixture.counts["/current"] == 1 and not fixture.counts["/old-hidden"] and not fixture.counts["/old-inert"], dict(fixture.counts))
        message = "Synthetic practice response"
        result, _ = action("fill", {"role": "textbox", "name": "Practice response"}, {"value": message})
        check("reactive_composer_fill_acknowledged", result.get("ok"), result if not result.get("ok") else None)
        after_fill = backend.observe(page_id)
        check("reactive_input_event_updated_model", fixture.counts["/input"] > 0 and "Composer ready " + str(len(message)) in after_fill["snapshot"], dict(fixture.counts))
        result, args = action("click", {"role": "button", "name": "Send response"}, {"expect": {"text": "Submitted exactly once"}})
        check("reactive_composer_submission_verified", result.get("ok"), result if not result.get("ok") else None)
        replay = controller.dispatch("click", args, actor)
        check("receipt_duplicate_never_resubmits", replay.get("replayed") and replay.get("dispatched") is False and fixture.counts["/submit"] == 1, dict(fixture.counts))
        result, _ = action("click", {"role": "button", "name": "Remove last nested frame"})
        check("dynamic_nested_frame_removal_acknowledged", result.get("ok"), result if not result.get("ok") else None)
        dynamic = backend.observe(page_id)
        check("dynamic_frame_inventory_refreshed", len(dynamic["frames"]) == 12 and dynamic["document_id"] != observed["document_id"])
        check("dynamic_frame_coverage_refreshed", dynamic["accessibility_coverage"]["mapped_frame_count"] == 12 and dynamic["accessibility_coverage"]["state"] == "complete")
        result, _ = action("click", {"role": "button", "name": "Hide last nested frame"})
        check("hidden_nested_frame_acknowledged", result.get("ok"), result if not result.get("ok") else None)
        partial = backend.observe(page_id)
        check("hidden_frame_still_in_authoritative_inventory", len(partial["frames"]) == 12)
        check("missing_ax_document_reports_partial_not_full_success", partial["accessibility_coverage"]["state"] == "partial" and partial["accessibility_coverage"]["missing_frame_count"] == 1,
              {key: partial["accessibility_coverage"][key] for key in ("state", "reason", "mapped_frame_count", "missing_frame_count")})
        report["passed"] = True
    except Exception as error:
        report["passed"] = False
        report["failure_type"] = type(error).__name__
        raise
    finally:
        report["finished_at"] = time.time()
        controller.close()
        fixture.close()
        destination = ROOT / "evidence" / "recovery-owned-browser.json"
        destination.parent.mkdir(exist_ok=True)
        destination.write_text(json.dumps(report, indent=2), encoding="utf-8")


if __name__ == "__main__":
    run()
