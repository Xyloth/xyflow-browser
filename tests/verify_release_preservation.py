"""Read-only enrolled verification. Persists hashes/counts, never URLs or page text."""
import argparse
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import time
from collections import Counter

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from browser_workstation.ipc import PipeClient


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--after", action="store_true")
    parser.add_argument("--expected-source")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    root = args.root.resolve()
    config = json.loads((root/"state/enrollment/broker.json").read_text(encoding="utf-8-sig"))
    state_dir = Path(config["state_dir"])
    if not state_dir.is_absolute(): state_dir = root/state_dir
    db = sqlite3.connect((state_dir/"actions.sqlite").as_uri()+"?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    try:
        rows = [dict(row) for row in db.execute("SELECT * FROM actions ORDER BY request_id")]
    finally:
        db.close()
    client = PipeClient(pipe_name=r"\\.\pipe\xyflow-browser-enrolled")
    try:
        status = client.call("status", {})
        assert status.get("ok"), "Broker status unavailable"
        assert status.get("browser_connection", {}).get("browser_connection") == "connected", "No connection initiation during preservation verification"
        assert status.get("build", {}).get("source_matches_startup") is True, "Source changed while broker running"
        pages = client.call("list_pages", {})
        assert pages.get("ok"), "Connected page inventory unavailable"
        # list_pages is a read; no page content is requested.
        tabs = {}
        url_counts = Counter()
        for page in pages["pages"]:
            target = page.get("target_id")
            url_hash = hashlib.sha256(page["url"].encode()).hexdigest()
            url_counts[url_hash] += 1
            if target:
                tabs[target] = url_hash
        row_hashes = {hashlib.sha256(row["request_id"].encode()).hexdigest(): digest(row) for row in rows}
        receipt = {"at": time.time(), "broker_pid": status["broker_pid"],
                   "version": status["product"]["running_version"], "source": status["build"]["startup_source_sha256"],
                   "paused": status.get("paused"), "leases": len(status.get("leases", [])),
                   "unresolved_actions": status["unresolved_actions"],
                   "in_flight_rows": sum(row["state"] in ("prepared", "in_flight") for row in rows),
                   "receipt_count": len(rows), "receipt_hashes": row_hashes, "tabs": tabs,
                   "url_counts": dict(url_counts), "tab_count": len(pages["pages"]),
                   "tab_identity_evidence": "URL multiplicities; stable target IDs only where the listing exposes them.",
                   "no_credentials_or_urls_logged": True}
        if args.after:
            before = json.loads(args.baseline.read_text())
            checks = {
                "all_existing_receipt_rows_unchanged": all(row_hashes.get(k) == v for k,v in before["receipt_hashes"].items()),
                "all_existing_url_counts_preserved": all(url_counts.get(k,0) >= v for k,v in before["url_counts"].items()),
                "available_stable_targets_preserved": all(tabs.get(k) == v for k,v in before["tabs"].items()) if before["tabs"] else None,
                "unresolved_count_preserved": receipt["unresolved_actions"] == before["unresolved_actions"],
                "no_in_flight_actions": receipt["in_flight_rows"] == 0,
                "expected_source_running": receipt["source"] == args.expected_source,
                "new_controller_process": receipt["broker_pid"] != before["broker_pid"],
            }
            receipt.update(checks=checks, success=all(v for v in checks.values() if v is not None))
            args.output.write_text(json.dumps(receipt, indent=2))
            print(json.dumps({k:v for k,v in receipt.items() if k not in ("tabs","receipt_hashes","url_counts")}))
            if not receipt["success"]: raise SystemExit(1)
        else:
            args.baseline.write_text(json.dumps(receipt, indent=2))
            args.output.write_text(json.dumps({k:v for k,v in receipt.items() if k not in ("tabs","receipt_hashes","url_counts")}, indent=2))
            print(json.dumps({k:v for k,v in receipt.items() if k not in ("tabs","receipt_hashes","url_counts")}))
    finally:
        client.close()


if __name__ == "__main__":
    main()
