"""Selected upload contract and actual Node scope/queue tests (no user Chrome)."""
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from browser_workstation.backend import GoogleBackend
from browser_workstation.errors import BrowserError
from browser_workstation.upload_access import set_policy


ROOT = Path(__file__).resolve().parents[1]
TARGET, DOCUMENT = "a" * 64, "b" * 64
URL = "http://127.0.0.1:1234/fixture"


class SelectedUploadBackendTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.file = self.root / "chosen receipt.jpg"
        self.file.write_bytes(b"synthetic-only")
        self.policy = self.root / "owner-policy.json"
        self.backend = GoogleBackend({"state_dir": str(self.root), "upload_policy_path": str(self.policy),
                                      "allowed_origins": [URL], "allowed_file_roots": []})
        self.backend._page = Mock(return_value={"id": 2, "url": URL})
        self.backend._document_identity = Mock(return_value={"target_id": TARGET, "document_id": DOCUMENT, "url": URL})
        self.backend._tool = Mock(return_value={"structuredContent": {}})

    def tearDown(self):
        self.backend._rpc = None
        self.backend.close()
        self.temp.cleanup()

    def policy_mode(self, mode):
        return set_policy(self.policy, mode, approved=True)

    def upload(self, **extra):
        return self.backend.execute("upload", 2, {"uid": "4_1", "file_path": str(self.file), **extra})

    def test_selected_file_outside_all_roots_dispatches_once_and_has_identity(self):
        self.policy_mode("selected_local_files")
        result = self.upload()
        name, params = self.backend._tool.call_args.args
        self.assertEqual(name, "selected_upload")
        self.assertEqual(params["filePath"], str(self.file.resolve()))
        self.assertEqual(params["expectedTargetId"], TARGET)
        self.assertEqual(params["expectedDocumentId"], DOCUMENT)
        self.assertEqual(params["policyRevision"], json.loads(self.policy.read_text())["revision"])
        self.assertEqual(self.backend._tool.call_count, 1)
        self.assertTrue(result["input_acknowledged"])
        self.assertNotIn(str(self.file), json.dumps(result))

    def test_disabled_and_unconfigured_modes_have_upload_specific_errors(self):
        for mode, code in (("enrolled_roots", "upload_not_configured"), ("disabled", "upload_disabled")):
            self.policy_mode(mode)
            with self.subTest(mode=mode), self.assertRaises(BrowserError) as error:
                self.upload()
            self.assertEqual(error.exception.code, code)
            self.assertFalse(error.exception.ambiguous)
        self.backend._tool.assert_not_called()

    def test_hot_policy_change_does_not_restart_helper_or_change_epoch(self):
        epoch = self.backend.epoch
        self.policy_mode("disabled")
        with self.assertRaises(BrowserError):
            self.upload()
        self.policy_mode("selected_local_files")
        self.upload()
        self.assertEqual(epoch, self.backend.epoch)
        self.assertEqual(self.backend._tool.call_count, 1)

    def test_missing_policy_retains_legacy_roots_and_does_not_grant_anything(self):
        with self.assertRaises(BrowserError) as error:
            self.upload()
        self.assertEqual(error.exception.code, "upload_not_configured")
        self.backend._tool.assert_not_called()

    def test_invalid_policy_only_blocks_upload_status_still_available(self):
        self.policy.write_text('{"mode": "selected_local_files"}')
        with self.assertRaises(BrowserError) as error:
            self.upload()
        self.assertEqual(error.exception.code, "upload_settings_invalid")
        status = self.backend.connection_status()
        self.assertFalse(status["upload_access"]["settings_valid"])
        self.assertEqual(status["upload_access"]["error_code"], "UPLOAD_SETTINGS_INVALID")
        self.backend.execute("click", 2, {"uid": "4_1"})
        self.backend._tool.assert_called_once()

    def test_missing_file_is_definite_local_error_before_browser_dispatch(self):
        self.policy_mode("selected_local_files")
        self.file.unlink()
        with self.assertRaises(BrowserError) as error:
            self.upload()
        self.assertEqual(error.exception.code, "upload_file_unavailable")
        self.backend._tool.assert_not_called()

    def test_document_change_before_upload_stops_dispatch(self):
        self.policy_mode("selected_local_files")
        with self.assertRaises(BrowserError) as error:
            self.upload(expected_document_id="c" * 64)
        self.assertEqual(error.exception.code, "stale_snapshot")
        self.backend._tool.assert_not_called()

    def test_legacy_granted_roots_still_use_upstream_upload(self):
        self.backend.allowed_file_roots = [self.root]
        self.upload()
        self.backend._tool.assert_called_once_with("upload_file", {"pageId": 2, "uid": "4_1",
            "includeSnapshot": False, "filePaths": [str(self.file.resolve())]}, mutation=True)

    def test_outside_legacy_root_is_a_local_setting_error(self):
        self.backend.allowed_file_roots = [self.root / "different folder"]
        with self.assertRaises(BrowserError) as error:
            self.upload()
        self.assertEqual(error.exception.code, "upload_outside_configured_roots")
        self.backend._tool.assert_not_called()

    def test_safe_status_does_not_publish_paths_or_start_browser(self):
        self.policy_mode("selected_local_files")
        status = self.backend.connection_status()
        self.assertEqual(status["upload_access"]["mode"], "selected_local_files")
        self.assertEqual(status["upload_access"]["configured_root_count"], 0)
        self.assertNotIn(str(self.root), json.dumps(status))
        self.backend._tool.assert_not_called()

    def test_private_policy_path_is_fixed_by_startup_not_upload_parameters(self):
        command = self.backend._command()
        self.assertIn("--xyflow-upload-policy=" + str(self.policy), command)
        self.assertNotIn("--allow-unrestricted-paths", command)


class SelectedUploadEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.backend = GoogleBackend({"state_dir": self.temp.name, "allowed_origins": [URL]})
        self.backend._browser_request = Mock()

    def tearDown(self):
        self.backend._rpc = None
        self.backend.close()
        self.temp.cleanup()

    def invoke(self, *, started=False, restored=True, code=None, text="synthetic failure", error=True):
        self.backend._browser_request.return_value = {"input_started": started, "scope_restored": restored,
            "error_code": code, "result": {"isError": error, "content": [{"type": "text", "text": text}]}}
        return self.backend._tool("selected_upload", {}, mutation=True)

    def test_queued_file_replacement_has_definite_failure(self):
        with self.assertRaises(BrowserError) as error:
            self.invoke(code="upload_file_changed")
        self.assertEqual(error.exception.code, "upload_file_changed")
        self.assertFalse(error.exception.ambiguous)

    def test_real_upstream_access_denial_is_preserved(self):
        with self.assertRaises(BrowserError) as error:
            self.invoke(text="Access denied")
        self.assertEqual(error.exception.code, "access_denied")
        self.assertFalse(error.exception.ambiguous)

    def test_post_input_failure_is_ambiguous_without_automatic_replay(self):
        with self.assertRaises(BrowserError) as error:
            self.invoke(started=True)
        self.assertTrue(error.exception.ambiguous)
        self.backend._browser_request.assert_called_once()

    def test_scope_restore_failure_taints_helper_and_preserves_input_provenance(self):
        for started in (False, True):
            self.backend._rpc = SimpleNamespace(tainted=False)
            with self.subTest(started=started), self.assertRaises(BrowserError) as error:
                self.invoke(started=started, restored=False)
            self.assertEqual(error.exception.code, "upload_scope_restore_failed")
            self.assertEqual(error.exception.ambiguous, started)
            self.assertTrue(self.backend._rpc.tainted)
            self.assertEqual(self.backend._connection_state, "reconnect_required")

    def test_contradictory_pre_input_error_with_started_input_is_rejected(self):
        with self.assertRaises(BrowserError) as error:
            self.invoke(started=True, code="upload_file_changed")
        self.assertEqual(error.exception.code, "protocol_error")
        self.assertTrue(error.exception.ambiguous)

    def test_no_input_success_is_not_claimed(self):
        with self.assertRaises(BrowserError) as error:
            self.invoke(error=False)
        self.assertEqual(error.exception.code, "protocol_error")

    def test_transport_timeout_propagates_once_without_replay(self):
        self.backend._browser_request.side_effect = BrowserError("timeout", "synthetic timeout", ambiguous=True)
        with self.assertRaises(BrowserError) as error:
            self.backend._tool("selected_upload", {}, mutation=True)
        self.assertEqual(error.exception.code, "timeout")
        self.assertTrue(error.exception.ambiguous)
        self.backend._browser_request.assert_called_once()


@unittest.skipUnless(shutil.which("node"), "Node.js is required")
class SelectedUploadNodeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        source = (ROOT / "browser_workstation" / "backend-entry.mjs").read_text(encoding="utf-8")
        cls.code = source.split("// BEGIN SELECTED_UPLOAD_SCOPE", 1)[1].split("// END SELECTED_UPLOAD_SCOPE", 1)[0]

    def node(self, body):
        prefix = "import assert from 'node:assert/strict'; import fs from 'node:fs/promises'; import path from 'node:path'; import os from 'node:os';\n"
        fixtures = """
const delay = ms => new Promise(resolve=>setTimeout(resolve,ms));
const revision='a'.repeat(32), params={filePath:'selected',policyRevision:revision};
const validPolicy={schema_version:1,mode:'selected_local_files',owner_reviewed:true,revision,updated_at:1};
function fixture(overrides={}) {
  const applied=[];
  const scope=new SelectedUploadCoordinator({policyFile:'fixed-owner-path',readPolicy:async()=>validPolicy,
    inspectFile:async()=>({canonical:'exact-selected-file',identity:'dev:ino:size:mtime:ctime'}),
    makeConfig:file=>({roots:file?[file]:[]}),applyConfig:async config=>{applied.push(config);},...overrides});
  return {scope,applied};
}
const ok={isError:false,content:[]};
"""
        result = subprocess.run([shutil.which("node"), "--input-type=module", "-e", prefix + self.code + fixtures + body],
                                text=True, capture_output=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_exact_file_grant_restored_after_handler_settles(self):
        self.node("""
const {scope,applied}=fixture();
const result=await scope.run(params,async(file,state,verify)=>{
  assert.equal(file,'exact-selected-file');await verify();state.input_started=true;
  assert.deepEqual(applied,[{roots:['exact-selected-file']}]);return ok;
});
assert.deepEqual(applied,[{roots:['exact-selected-file']},{roots:[]}]);
assert.equal(result.input_started,true);assert.equal(result.scope_restored,true);
""")

    def test_two_selected_uploads_do_not_overlap_even_after_caller_timeout(self):
        self.node("""
const {scope,applied}=fixture();let finish,secondStarted=false;
const waiting=new Promise(resolve=>finish=resolve);
const first=scope.run(params,async(file,state)=>{state.input_started=true;await waiting;return ok;});
assert.equal(await Promise.race([first,delay(20).then(()=>'caller-timeout')]),'caller-timeout');
const second=scope.run(params,async(file,state)=>{secondStarted=true;state.input_started=true;return ok;});
await delay(20);assert.equal(secondStarted,false);assert.equal(applied.length,1);
finish();await first;await second;
assert.deepEqual(applied,[{roots:['exact-selected-file']},{roots:[]},{roots:['exact-selected-file']},{roots:[]}]);
""")

    def test_grant_exception_still_attempts_restore_without_dispatch(self):
        self.node("""
const applied=[];const {scope}=fixture({applyConfig:async config=>{applied.push(config);if(applied.length===1)throw Error('partial commit');}});
const result=await scope.run(params,()=>assert.fail('must not dispatch'));
assert.equal(result.error_code,'upload_scope_failed');assert.equal(result.scope_restored,true);
assert.equal(result.input_started,false);assert.equal(applied.length,2);
""")

    def test_restore_failure_is_not_success_and_fences_later_uploads(self):
        self.node("""
let calls=0,dispatches=0;const {scope}=fixture({applyConfig:async()=>{if(++calls===2)throw Error('restore failed');}});
const first=await scope.run(params,async(file,state)=>{dispatches++;state.input_started=true;return ok;});
assert.equal(first.scope_restored,false);assert.equal(first.input_started,true);
const second=await scope.run(params,()=>{dispatches++;return ok;});
assert.equal(second.scope_restored,false);assert.equal(second.input_started,false);
assert.equal(dispatches,1);assert.equal(calls,2);
""")

    def test_owner_revocation_and_revision_change_during_queue_wait_stop_input(self):
        self.node("""
for(const mode of ['disabled','selected_local_files']) {
  let reads=0;
  const {scope,applied}=fixture({readPolicy:async()=>++reads===1?validPolicy:{...validPolicy,mode,revision:'b'.repeat(32)}});
  const result=await scope.run(params,async(file,state,verify)=>{await verify();state.input_started=true;return ok;});
  assert.equal(result.error_code,mode==='disabled'?'upload_disabled':'upload_mode_changed');
  assert.equal(result.input_started,false);assert.equal(result.scope_restored,true);assert.equal(applied.length,2);
}
""")

    def test_file_identity_change_after_grant_stops_input(self):
        self.node("""
let calls=0;const {scope}=fixture({inspectFile:async()=>({canonical:'same-file',identity:String(++calls)})});
const result=await scope.run(params,async(file,state,verify)=>{await verify();state.input_started=true;return ok;});
assert.equal(result.error_code,'upload_file_changed');assert.equal(result.input_started,false);assert.equal(result.scope_restored,true);
""")

    def test_policy_missing_invalid_duplicate_and_oversized_are_closed_only_for_upload(self):
        self.node("""
const directory=await fs.mkdtemp(path.join(os.tmpdir(),'selected-policy-test-'));const file=path.join(directory,'policy.json');
try {
  assert.equal((await readOwnerUploadPolicy(file)).mode,'enrolled_roots');
  await fs.writeFile(file,JSON.stringify(validPolicy));assert.deepEqual(await readOwnerUploadPolicy(file),validPolicy);
  for(const text of ['{', JSON.stringify({...validPolicy,extra:1}),JSON.stringify(validPolicy).replace('"schema_version":1','"schema_version":1,"schema_version":1'),' '.repeat(4097)]) {
    await fs.writeFile(file,text);await assert.rejects(()=>readOwnerUploadPolicy(file),error=>error.code==='upload_settings_invalid');
  }
} finally {await fs.rm(directory,{recursive:true,force:true});}
""")

    def test_real_file_identity_changes_and_directory_rejection(self):
        self.node("""
const directory=await fs.mkdtemp(path.join(os.tmpdir(),'selected-file-test-'));const file=path.join(directory,'receipt with space.jpg');
try {
  await fs.writeFile(file,'synthetic');const first=await inspectSelectedUploadFile(file);
  assert.equal(first.canonical,await fs.realpath(file));
  await fs.writeFile(file,'different synthetic bytes');assert.notEqual((await inspectSelectedUploadFile(file)).identity,first.identity);
  await assert.rejects(()=>inspectSelectedUploadFile(directory),error=>error.code==='upload_path_unsupported');
  await assert.rejects(()=>inspectSelectedUploadFile(path.join(directory,'absent')),error=>error.code==='upload_file_unavailable');
} finally {await fs.rm(directory,{recursive:true,force:true});}
""")

    def test_pinned_upstream_validator_grants_exact_file_and_excludes_sibling(self):
        package = ROOT / "node_modules" / "chrome-devtools-mcp" / "out" / "Default" / "gen" / "src"
        if not package.is_dir():
            self.skipTest("Pinned upstream package unavailable")
        state = ROOT / "state"
        state.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="exact-file-validator-", dir=state) as folder:
            self.node("\n".join([
                "await import(" + json.dumps((package / "utils" / "polyfill.js").as_uri()) + ");",
                "const {McpContext}=await import(" + json.dumps((package / "McpContext.js").as_uri()) + ");",
                "const {TaskRunner}=await import(" + json.dumps((package / "utils" / "TaskRunner.js").as_uri()) + ");",
                "const {pathToFileURL}=await import('node:url');",
                "const directory=" + json.dumps(folder) + ";",
                """
assert.equal(path.relative(os.tmpdir(),directory).startsWith('..') || path.isAbsolute(path.relative(os.tmpdir(),directory)),true);
const chosen=path.join(directory,'chosen.jpg'),sibling=path.join(directory,'sibling.jpg');
await fs.writeFile(chosen,'selected');await fs.writeFile(sibling,'not selected');
const runner=new TaskRunner();
const ctx=McpContext.create(()=>{},{taskRunner:runner,config:{resolved:{allowUnrestrictedPaths:false}}});
ctx.setRoots([]);await assert.rejects(()=>ctx.validatePath(chosen),/Access denied/);
ctx.setRoots([{uri:pathToFileURL(chosen).href,name:'exact file'}]);
assert.equal(await ctx.validatePath(chosen),await fs.realpath(chosen));
await assert.rejects(()=>ctx.validatePath(sibling),/Access denied/);
await assert.rejects(()=>ctx.validatePath(directory),/Access denied/);
ctx.setRoots([]);await assert.rejects(()=>ctx.validatePath(chosen),/Access denied/);
""",
            ]))

    def test_transport_serializes_raw_file_tools_but_passes_status(self):
        self.node("""
const inner={start:async()=>{},close:async()=>{},send:async()=>{}};const {scope}=fixture();
const transport=new UploadScopeTransport(inner,scope);const entered=[];transport.onmessage=message=>entered.push(message.method);
inner.onmessage({id:1,method:'tools/call'});inner.onmessage({id:2,method:'workstation/selected_upload'});
inner.onmessage({id:3,method:'tools/call'});inner.onmessage({id:4,method:'workstation/connection_status'});
assert.deepEqual(entered,['tools/call','workstation/connection_status']);
await transport.send({id:1,result:{}});assert.equal(entered.at(-1),'workstation/selected_upload');
await transport.send({id:2,result:{}});assert.equal(entered.at(-1),'tools/call');
await transport.send({id:3,result:{}});assert.equal(transport.active,null);
""")

    def test_cancel_active_raw_call_drains_after_real_settlement_without_sdk_response(self):
        self.node("""
const inner={send:async()=>assert.fail('SDK emits no cancellation response')};const {scope}=fixture();
let finish,barrierEntered=false;const completed=new Promise(resolve=>finish=resolve);
const transport=new UploadScopeTransport(inner,scope,async()=>{barrierEntered=true;await completed;});
const entered=[];transport.onmessage=message=>entered.push(message.method);
inner.onmessage({id:1,method:'tools/call'});inner.onmessage({id:2,method:'tools/call'});
inner.onmessage({method:'notifications/cancelled',params:{requestId:1}});
await delay(15);assert.equal(barrierEntered,true);
assert.deepEqual(entered,['tools/call','notifications/cancelled']);
finish();await delay(15);assert.deepEqual(entered,['tools/call','notifications/cancelled','tools/call']);
assert.equal(transport.active.message.id,2);
""")

    def test_cancel_queued_upload_never_dispatches_and_does_not_need_sdk_response(self):
        self.node("""
const inner={send:async()=>{}};const {scope}=fixture();const transport=new UploadScopeTransport(inner,scope);
const entered=[];transport.onmessage=message=>entered.push(message.id);
inner.onmessage({id:1,method:'tools/call'});inner.onmessage({id:2,method:'workstation/selected_upload'});
inner.onmessage({id:3,method:'tools/call'});inner.onmessage({method:'notifications/cancelled',params:{requestId:2}});
await transport.send({id:1,result:{}});assert.deepEqual(entered,[1,3]);
""")

    def test_cancel_selected_before_input_restores_grant_without_dispatch(self):
        self.node("""
const abort=new AbortController();let finish,bodyEntered=false;
const pending=new Promise(resolve=>finish=resolve);
const {scope,applied}=fixture();
const operation=scope.run(params,async(file,state,verify)=>{bodyEntered=true;await pending;await verify();state.input_started=true;return ok;},abort.signal);
await delay(10);assert.equal(bodyEntered,true);abort.abort();finish();
const result=await operation;assert.equal(result.error_code,'operation_canceled');
assert.equal(result.input_started,false);assert.equal(result.scope_restored,true);
assert.deepEqual(applied,[{roots:['exact-selected-file']},{roots:[]}]);
""")

    def test_cancel_selected_after_input_waits_actual_handler_and_does_not_release_grant(self):
        self.node("""
const inner={send:async()=>assert.fail('SDK suppresses canceled response')};const {scope,applied}=fixture();
const abort=new AbortController();const transport=new UploadScopeTransport(inner,scope);
let finish,rawStarted=false;transport.onmessage=message=>{
 if(message.method==='notifications/cancelled') {abort.abort();return;}
 if(message.method==='workstation/selected_upload')scope.run(params,async(file,state)=>{state.input_started=true;await new Promise(resolve=>finish=resolve);return ok;},abort.signal);
 else rawStarted=true;
};
inner.onmessage({id:1,method:'workstation/selected_upload'});await delay(10);
inner.onmessage({id:2,method:'tools/call'});inner.onmessage({method:'notifications/cancelled',params:{requestId:1}});
await delay(15);assert.equal(rawStarted,false);assert.equal(applied.length,1);
finish();await delay(15);assert.equal(rawStarted,true);assert.deepEqual(applied.at(-1),{roots:[]});
""")

    def test_transport_early_response_cannot_release_unsettled_selected_grant(self):
        self.node("""
const inner={send:async()=>{}};const {scope}=fixture();const transport=new UploadScopeTransport(inner,scope);
let finish,rawStarted=false,selected;
transport.onmessage=message=>{
 if(message.method==='workstation/selected_upload') selected=scope.run(params,async(file,state)=>{state.input_started=true;await new Promise(resolve=>finish=resolve);return ok;});
 else rawStarted=true;
};
inner.onmessage({id:1,method:'workstation/selected_upload'});await delay(10);
inner.onmessage({id:2,method:'tools/call'});
const early=transport.send({id:1,error:{code:-1}});await delay(15);assert.equal(rawStarted,false);
finish();await selected;await early;assert.equal(rawStarted,true);
""")

    def test_failed_restore_blocks_raw_tools_without_replacing_upstream_handler(self):
        self.node("""
const sent=[];const inner={send:async value=>sent.push(value)};const {scope}=fixture();scope.scopeBroken=true;
const transport=new UploadScopeTransport(inner,scope);transport.onmessage=()=>assert.fail('must not dispatch');
inner.onmessage({id:1,method:'tools/call'});await delay(10);
assert.equal(sent.length,1);assert.equal(sent[0].error.code,-32603);
""")


if __name__ == "__main__":
    unittest.main()
