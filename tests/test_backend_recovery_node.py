"""Actual Node/pinned task-runner tests with controlled promises, never Chrome."""
import json
from pathlib import Path
import shutil
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]
ENTRY = ROOT / "browser_workstation" / "backend-entry.mjs"


@unittest.skipUnless(shutil.which("node"), "Node.js is required")
class NodeQueueRecoveryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        packages = [ROOT / "node_modules" / "chrome-devtools-mcp",
                    ROOT.parents[1] / "node_modules" / "chrome-devtools-mcp"]
        cls.package = next((p for p in packages if p.exists()), None)
        if cls.package is None:
            raise unittest.SkipTest("Pinned upstream package unavailable")
        if json.loads((cls.package / "package.json").read_text())["version"] != "1.13.0":
            raise RuntimeError("Recovery tests require pinned upstream 1.13.0")
        source = ENTRY.read_text(encoding="utf-8")
        cls.queue_code = source.split("// BEGIN STATEFUL_READ_QUEUE", 1)[1].split("// END STATEFUL_READ_QUEUE", 1)[0]
        cls.consent_code = source.split("// BEGIN CONSENT_GATE", 1)[1].split("// END CONSENT_GATE", 1)[0]

    def node(self, body):
        source = "import assert from 'node:assert/strict';\n"
        source += f"import {json.dumps((self.package / 'out/Default/gen/src/utils/polyfill.js').as_uri())};\n"
        source += "import {TaskRunner} from " + json.dumps((self.package / "out/Default/gen/src/utils/TaskRunner.js").as_uri()) + ";\n"
        source += self.queue_code + "\n" + self.consent_code
        source += "\nconst delay = ms => new Promise(resolve => setTimeout(resolve, ms));\n"
        source += body
        result = subprocess.run([shutil.which("node"), "--input-type=module", "-e", source],
                                text=True, capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_identity_parent_queue_waits_for_snapshot_page_handler(self):
        self.node("""
const runner = new TaskRunner();
const context = {taskQueue: runner.createQueue()};
const pageQueue = runner.createQueue(context.taskQueue);
const snapshot = await pageQueue.scheduleTask();
let entered = false;
const identity = queuedStatefulRead(context, async () => {entered=true; return 7;});
await delay(25);
assert.equal(entered,false);
snapshot[Symbol.dispose]();
assert.equal(await identity,7);
const after = await pageQueue.scheduleTask(); after[Symbol.dispose]();
""")

    def test_snapshot_cannot_overlap_identity_after_client_stops_waiting(self):
        self.node("""
const runner = new TaskRunner(); const context = {taskQueue:runner.createQueue()};
const pageQueue = runner.createQueue(context.taskQueue);
let finish;
const slow = new Promise(resolve => finish=resolve);
const identity = queuedStatefulRead(context, () => slow);
assert.equal(await Promise.race([identity,delay(15).then(()=> 'deadline')]),'deadline');
let snapshotStarted=false;
const snapshot = pageQueue.scheduleTask().then(guard => {snapshotStarted=true;guard[Symbol.dispose]();});
await delay(25); assert.equal(snapshotStarted,false);
finish('late-identity'); assert.equal(await identity,'late-identity'); await snapshot;
assert.equal(snapshotStarted,true);
""")

    def test_failed_parallel_proof_drains_siblings_before_queue_release(self):
        self.node("""
const runner = new TaskRunner(); const context={taskQueue:runner.createQueue()};
let finishSibling; let readReturned=false; let nextEntered=false;
const slow = new Promise(resolve => finishSibling=resolve);
const read=queuedStatefulRead(context,()=>settledReadBatch([0,1],i=>i===0 ? Promise.reject(new Error('synthetic')):slow));
const failed=read.then(()=>assert.fail('must fail'),()=>{readReturned=true;});
await delay(15);
const next=queuedStatefulRead(context,async()=>{nextEntered=true;});
await delay(20); assert.equal(readReturned,false); assert.equal(nextEntered,false);
finishSibling('settled'); await failed; await next;
assert.equal(readReturned,true);assert.equal(nextEntered,true);
""")

    def test_synchronous_batch_failure_also_drains_started_siblings(self):
        self.node("""
let finish; let failed=false;
const slow=new Promise(resolve=>finish=resolve);
const result=settledReadBatch([0,1],i=>{if(i===0)throw new Error('synthetic');return slow;});
const consumed=result.catch(()=>{failed=true;});
await delay(15);assert.equal(failed,false);finish();await consumed;assert.equal(failed,true);
""")

    def test_queue_releases_after_error_without_wedging_future_reads(self):
        self.node("""
const runner=new TaskRunner();const context={taskQueue:runner.createQueue()};
await assert.rejects(queuedStatefulRead(context,async()=>{throw new Error('synthetic');}));
assert.equal(await queuedStatefulRead(context,async()=>42),42);
""")

    def test_nonstarting_consent_status_does_not_call_connection_factory(self):
        self.node("""
let starts=0; const gate=new ConsentConnectionGate(async()=>{starts++;throw new Error('should not run');});
for(let i=0;i<100;i++)assert.deepEqual(gate.status(false),{state:'idle',attempt_count:0});
await delay(5);assert.equal(starts,0);
""")

    def test_pending_consent_is_single_flight_and_reused_after_late_resolution(self):
        self.node("""
let starts=0,finish,disconnected;
const gate=new ConsentConnectionGate(()=>{starts++;return new Promise(resolve=>finish=resolve);});
const first=gate.status(true);assert.deepEqual(first,{state:'pending',attempt_count:1});
await delay(1);
for(let i=0;i<100;i++)assert.deepEqual(gate.status(true),first);
await assert.rejects(gate.requireConnected(),/Consent required/);
finish({connected:true,once:(name,cb)=>{disconnected=cb;}});await gate.pending;
assert.equal(starts,1);assert.equal(gate.status().state,'connected');
assert.equal((await gate.requireConnected()).connected,true);
disconnected();await assert.rejects(gate.requireConnected(),/Connection lost/);
gate.status(true);assert.equal(starts,1);
""")

    def test_explicit_consent_denial_remains_terminal_without_second_attempt(self):
        self.node("""
let starts=0;const gate=new ConsentConnectionGate(async()=>{starts++;throw new Error('Access denied');});
gate.status(true);await gate.pending;
assert.equal(gate.status().state,'denied');await assert.rejects(gate.requireConnected(),/Access denied/);
for(let i=0;i<10;i++)gate.status(true);
await delay(1);assert.equal(starts,1);
""")

    def test_failed_connection_is_not_misclassified_as_consent(self):
        self.node("""
const gate=new ConsentConnectionGate(async()=>{throw new Error('socket disconnected');});
gate.status(true);await gate.pending;
assert.equal(gate.status().state,'failed');await assert.rejects(gate.requireConnected(),/Connection lost/);
""")


if __name__ == "__main__":
    unittest.main()
