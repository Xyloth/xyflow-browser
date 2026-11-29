/** Deterministic boundary tests of the actual fixed helper; no browser opened. */
import {readFileSync} from 'node:fs';
import {createHash} from 'node:crypto';
import assert from 'node:assert/strict';

const source=readFileSync(new URL('../browser_workstation/backend-entry.mjs',import.meta.url),'utf8');
const start=source.indexOf('async function documentIdentity(');
const end=source.indexOf("\nserver.server.server.setRequestHandler('workstation/document_identity'",start);
assert(start>0 && end>start);
const queueHelpers=source.split('// BEGIN STATEFUL_READ_QUEUE')[1].split('// END STATEFUL_READ_QUEUE')[0];
const coverageHelpers=source.split('// BEGIN SNAPSHOT_COVERAGE')[1].split('// END SNAPSHOT_COVERAGE')[0];

function fixture(change=()=>{}) {
  let reads=0;
  const client={send(){},target(){return {async createCDPSession(){
    const read=++reads;
    const events=new Map();
    return {on(name,fn){events.set(name,fn)},async detach(){},async send(method){
      const data={frames:[
        {id:'outer',loaderId:'outer-loader',url:'https://fixture.test/editor',securityOrigin:'https://fixture.test'},
        {id:'child',loaderId:'child-loader',parentId:'outer',url:'https://fixture.test/editor',securityOrigin:'https://fixture.test'}],
        contexts:[{id:1,uniqueId:'outer-context',origin:'https://fixture.test',auxData:{isDefault:true,frameId:'outer'}},
                  {id:2,uniqueId:'child-context',origin:'https://fixture.test',auxData:{isDefault:true,frameId:'child'}}]};
      change(data,read,method);
      if(method==='Runtime.enable') {
        for(const context of data.contexts) events.get('Runtime.executionContextCreated')?.({context});
        if(data.destroyed) events.get('Runtime.executionContextDestroyed')?.({executionContextId:data.destroyed});
        if(data.cleared) events.get('Runtime.executionContextsCleared')?.({});
        return {};
      }
      assert.equal(method,'Page.getFrameTree');
      return {frameTree:{frame:data.frames[0],childFrames:data.frames.slice(1).map(frame=>({frame}))}};
    }};
  }}}};
  const outer={_id:'outer',client,parentFrame:()=>null,url:()=>'https://fixture.test/editor'};
  // Deliberately stale Puppeteer cache: real document.write reproduces this.
  const child={_id:'child',client,parentFrame:()=>outer,url:()=>'about:blank'};
  const page={id:1,targetId:'owned-target',async init(){},throwIfDialogOpen(){},
    pptrPage:{frames:()=>[outer,child],mainFrame:()=>outer}};
  const context={async ensureBrowser(){},consumeReconnectNotice:()=>false,async createPagesSnapshot(){},getPageById:()=>page};
  const fn=new Function('context','createHash',queueHelpers+coverageHelpers+source.slice(start,end)+'; return documentIdentity;')(context,createHash);
  return {run:()=>fn({pageId:1}),reads:()=>reads};
}

const cases=[];
async function check(name,change,expected,reason) {
  const fake=fixture(change);const result=await fake.run();
  assert.equal(result.ok,expected,name);
  if(reason) assert.equal(result.diagnostics.reason,reason,name);
  if(!expected) {assert.equal(result.error,'stale_snapshot');assert.equal(result.diagnostics.phase,'document_identity');}
  cases.push({name,passed:true});return {result,fake};
}
const stable=await check('stable_written_frame_accepts_authoritative_url',()=>{},true);
assert.equal(stable.fake.reads(),2);
assert.equal(stable.result.frames.find(f=>f.frame_id==='child').security_origin,'https://fixture.test');
await check('loader_change_between_reads_rejected',(d,n)=>{if(n===2)d.frames[1].loaderId='new-loader'},false,'authoritative_frame_identity_changed');
await check('context_change_between_reads_rejected',(d,n)=>{if(n===2)d.contexts[1].uniqueId='new-context'},false,'authoritative_frame_identity_changed');
await check('effective_origin_change_rejected',(d,n)=>{if(n===2)d.contexts[1].origin='https://other.test'},false,'authoritative_frame_identity_changed');
await check('missing_default_context_rejected',d=>d.contexts.pop(),false,'frame_execution_context_missing');
await check('destroyed_default_context_rejected',d=>{d.destroyed=2},false,'frame_execution_context_missing');
await check('cleared_contexts_rejected',d=>{d.cleared=true},false,'frame_execution_context_missing');
await check('incomplete_frame_tree_rejected',d=>d.frames.pop(),false,'frame_coverage_changed');
await check('changed_parent_rejected',d=>{d.frames[1].parentId='unexpected'},false,'frame_coverage_changed');
const opaque=await check('opaque_origin_is_preserved_for_enrollment_check',d=>{d.contexts[1].origin='://'},true);
assert.equal(opaque.result.frames.find(f=>f.frame_id==='child').security_origin,'://');
console.log(JSON.stringify({kind:'simulated_fixed_helper',checks:cases}));
