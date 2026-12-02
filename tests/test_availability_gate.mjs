import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {createHash} from 'node:crypto';
const source = readFileSync(new URL('../browser_workstation/backend-entry.mjs', import.meta.url), 'utf8');
const block = name => source.split(`// BEGIN ${name}`)[1].split(`// END ${name}`)[0];
const Gate = new Function(`${block('CONSENT_GATE')}; return ConsentConnectionGate;`)();
let checks = 0;
for (const [text, subtype, state] of [
  ['Access denied private secret https://secret.invalid', 'explicit_denial', 'denied'],
  ['Socket disconnected token=secret', 'transport_disconnected', 'failed'],
  ['Timed out private', 'connection_timeout', 'failed'],
  ['ECONNREFUSED private', 'endpoint_unavailable', 'failed'],
  ['Authentication required private', 'authentication_required', 'failed'],
  ['Consent required private', 'consent_required', 'failed'],
  ['Dialog open private', 'dialog_open', 'failed'],
  ['Unexpected private', 'connection_failed', 'failed'],
]) {
  let calls = 0;
  const gate = new Gate(async () => { calls++; throw new Error(text); });
  assert.deepEqual(gate.status(), {state:'idle',attempt_count:0});
  gate.status(true); await gate.pending;
  const first = gate.status();
  assert.equal(first.state, state);
  assert.equal(first.failure.subtype, subtype);
  assert.equal(first.failure.phase, 'connection_attempt');
  assert.match(first.failure.timestamp, /^\d{4}-\d\d-\d\dT/);
  assert.match(first.failure.event_id, /^[0-9a-f-]{36}$/);
  assert.ok(!JSON.stringify(first).includes('private'));
  assert.deepEqual(gate.status(true), first);
  assert.equal(calls, 1);
  checks++;
}
let disconnected;
const wrapped = new Gate(async () => { throw new Error('Could not connect to Chrome', {
  cause: new Error('Could not find endpoint', {cause: new Error('User rejected secret')})}); });
wrapped.status(true); await wrapped.pending;
assert.equal(wrapped.status().state,'denied');
assert.equal(wrapped.status().failure.subtype,'explicit_denial');
assert.ok(!JSON.stringify(wrapped.status()).includes('secret'));checks++;
const browser = {connected:true,once:(_event,callback)=>{disconnected=callback;}};
const gate = new Gate(async () => browser);
gate.status(true); await gate.pending;
assert.equal(gate.status().state,'connected');
browser.connected=false; disconnected();
assert.equal(gate.status().failure.phase,'connected_transport'); checks++;

const {closeManagedWindow, createManagedWindow} = new Function('createHash', `${block('STATEFUL_READ_QUEUE')}\n${block('MANAGED_WINDOWS')}; return {closeManagedWindow,createManagedWindow};`)(createHash);
const hash = text => createHash('sha256').update(text).digest('hex');
function fixture(extra=false) {
  const targets=[{targetId:'owned',type:'page',url:'about:blank'}, ...(extra?[{targetId:'human',type:'page',url:'about:blank'}]:[])];
  const closed=[]; let calls=0;
  const context={ensureBrowser:async()=>{},consumeReconnectNotice:()=>false,
    createPagesSnapshot:async()=>{},getPages:()=>targets.map((t,i)=>({id:i+1,targetId:t.targetId,throwIfDialogOpen:()=>{}}))};
  context.browser={connected:true,_connection:{send:async(method,params)=>{
    if(method==='Target.getTargets')return{targetInfos:[...targets]};
    if(method==='Browser.getWindowForTarget')return{windowId:12};
    if(method==='Target.closeTarget'){
      calls++; closed.push(params.targetId); targets.splice(targets.findIndex(t=>t.targetId===params.targetId),1);
      return{success:true};
    }
    throw new Error('Unexpected method');
  }}};
  return {context,targets,closed,get calls(){return calls;}};
}
const foreign=fixture(true);
const refused=await closeManagedWindow(foreign.context,{windowId:12,expectedTargetIds:[hash('owned')]});
assert.equal(refused.error,'managed_window_changed');assert.equal(foreign.calls,0);checks++;
const owned=fixture();
const result=await closeManagedWindow(owned.context,{windowId:12,expectedTargetIds:[hash('owned')]});
assert.equal(result.ok,true);assert.deepEqual(owned.closed,['owned']);checks++;
const dialog=fixture();dialog.context.getPages=()=>[{targetId:'owned',throwIfDialogOpen:()=>{throw new Error('Dialog open');}}];
await assert.rejects(()=>closeManagedWindow(dialog.context,{windowId:12,expectedTargetIds:[hash('owned')]}),/Dialog open/);
assert.equal(dialog.calls,0);checks++;
const race=fixture();const send=race.context.browser._connection.send;
race.context.browser._connection.send=async(method,params)=>{
  if(method==='Target.closeTarget')race.targets.push({targetId:'human',type:'page',url:'about:blank'});
  return send(method,params);
};
const raced=await closeManagedWindow(race.context,{windowId:12,expectedTargetIds:[hash('owned')]});
assert.equal(raced.remaining_window_target_count,1);assert.deepEqual(race.closed,['owned']);checks++;
const already=fixture();already.targets.splice(0,1);
const absent=await closeManagedWindow(already.context,{windowId:12,expectedTargetIds:[hash('owned')]});
assert.equal(absent.already_closed,true);assert.equal(absent.input_started,false);assert.equal(already.calls,0);checks++;
const recycled=fixture();recycled.targets[0].targetId='human';
const preserved=await closeManagedWindow(recycled.context,{windowId:12,expectedTargetIds:[hash('owned')]});
assert.equal(preserved.already_closed,true);assert.equal(preserved.remaining_window_target_count,1);assert.equal(recycled.calls,0);checks++;
const moved=fixture();const movedSend=moved.context.browser._connection.send;
moved.context.browser._connection.send=async(method,params)=>method==='Browser.getWindowForTarget'?{windowId:22}:movedSend(method,params);
const movedResult=await closeManagedWindow(moved.context,{windowId:12,expectedTargetIds:[hash('owned')]});
assert.equal(movedResult.error,'managed_window_changed');assert.equal(moved.calls,0);checks++;
const changedType=fixture();changedType.targets[0].type='other';
const changedTypeResult=await closeManagedWindow(changedType.context,{windowId:12,expectedTargetIds:[hash('owned')]});
assert.equal(changedTypeResult.error,'managed_window_changed');assert.equal(changedType.calls,0);checks++;
console.log(JSON.stringify({ok:true,checks}));
