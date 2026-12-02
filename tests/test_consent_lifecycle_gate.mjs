import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {createServer} from 'node:net';
import {puppeteer,zod} from '../node_modules/chrome-devtools-mcp/out/Default/gen/src/third_party/index.js';
const source=readFileSync(new URL('../browser_workstation/backend-entry.mjs',import.meta.url),'utf8');
const code=source.split('// BEGIN CONSENT_GATE')[1].split('// END CONSENT_GATE')[0];
const Gate=new Function(`${code}; return ConsentConnectionGate;`)();
const wait=ms=>new Promise(resolve=>setTimeout(resolve,ms));
const status=gate=>gate.status(false,true);
let checks=0;
let complete;let calls=0;
const pending=new Gate(()=>{calls++;return new Promise(resolve=>{complete=resolve;});});
pending.status(true,true);await wait(0);
const first=status(pending);
for(let i=0;i<20;i++){assert.deepEqual(status(pending),first);pending.status(true,true);}
assert.equal(first.attempt.outcome,'pending');assert.equal(first.attempt.settled,false);assert.equal(calls,1);checks++;
let disconnected;
const browser={connected:true,once:(_name,callback)=>{disconnected=callback;}};
complete(browser);await pending.pending;
assert.equal(status(pending).attempt.outcome,'connected');
assert.equal(status(pending).attempt.attempt_id,first.attempt.attempt_id);checks++;
browser.connected=false;disconnected();
assert.equal(status(pending).attempt.outcome,'transport_failed');
assert.equal(status(pending).attempt.terminal_source,'browser_disconnected');
assert.equal(status(pending).attempt.settled,true);pending.status(true,true);assert.equal(calls,1);checks++;

async function rejection(error){const gate=new Gate(async()=>{throw error;});gate.status(true,true);await gate.pending;return status(gate);}
const typed=Object.assign(new Error('secret socket'),{code:'ECONNRESET'});
const failed=await rejection(new Error('Could not connect to Chrome',{cause:{message:'private ErrorEvent',error:typed}}));
assert.equal(failed.attempt.outcome,'transport_failed');assert.equal(failed.attempt.transport_code,'ECONNRESET');
assert.ok(!JSON.stringify(failed).includes('secret'));checks++;
for(const message of ['User rejected','Authentication required','Consent required','Dialog is open','Unexpected server response: 403','Unexpected server response: 401']){
 const denied=await rejection(new Error('Could not connect to Chrome',{cause:{message,error:typed}}));
 assert.equal(denied.attempt.outcome,'protected_stop');assert.equal(denied.attempt.terminal_source,'protected_error');
 assert.equal(denied.attempt.transport_code,null);checks++;
}
const unknown=await rejection(new Error('Could not connect to Chrome'));
assert.equal(unknown.failure.subtype,'endpoint_unavailable');assert.equal(unknown.attempt.outcome,'unknown_failed');
assert.equal(unknown.attempt.terminal_source,'unclassified_error');checks++;

function cancellationArgs(gate,requestId='cancel-test:1') {
 const attempt=status(gate).attempt;
 return {expected_helper_instance:attempt.helper_instance,expected_attempt_id:attempt.attempt_id,request_id:requestId};
}
async function pendingFixture() {
 let resolve,reject,connects=0;
 const gate=new Gate(()=>{connects++;return new Promise((yes,no)=>{resolve=yes;reject=no;});});
 gate.status(true,true);await wait(0);
 return {gate,resolve,reject,calls:()=>connects};
}
function assertReserved(gate,lateOutcome,settled) {
 const value=status(gate);
 assert.equal(value.state,'cancellation_reserved');
 assert.equal(value.attempt.outcome,'cancellation_reserved');
 assert.equal(value.attempt.terminal_source,'explicit_cancel_request');
 assert.equal(value.attempt.transport_code,null);
 assert.equal(value.attempt.settled,settled);
 assert.equal(value.cancellation.late_outcome,lateOutcome);
 assert.equal(gate.browser,undefined);
 return value;
}

// Pending reservation is attempt-bound, synchronous and idempotent. It neither
// cancels an unabortable promise nor selects an approved browser to terminate.
const canceled=await pendingFixture();
const args=cancellationArgs(canceled.gate);
const beforeCancel=status(canceled.gate);
for(const field of ['expected_helper_instance','expected_attempt_id']) {
 const mismatch={...args,[field]:globalThis.crypto.randomUUID()};
 assert.equal(canceled.gate.cancelConnection(mismatch).code,'ATTEMPT_IDENTITY_CHANGED');
 assert.deepEqual(status(canceled.gate),beforeCancel);checks++;
}
for(const invalid of [null,[],{}, {...args,request_id:''},{...args,request_id:'bad request'},
 {...args,request_id:'x'.repeat(129)}, {...args,request_id:1},{...args,extra:true},
 {...args,expected_attempt_id:'not-a-uuid'}]) {
 assert.throws(()=>canceled.gate.cancelConnection(invalid),/Invalid bounded/);
 assert.deepEqual(status(canceled.gate),beforeCancel);checks++;
}
const reserved=canceled.gate.cancelConnection(args);
assert.deepEqual(reserved,{ok:true,code:'CANCELLATION_RESERVED',
 helper_instance:args.expected_helper_instance,attempt_id:args.expected_attempt_id,request_id:args.request_id,
 cancellation_reserved:true,helper_exit_required:true,connection_promise_cancelled:false,
 browser_close_requested:false,replacement_started:false});
assertReserved(canceled.gate,'none',false);
assert.deepEqual(canceled.gate.cancelConnection(args),reserved);
assert.equal(canceled.gate.cancelConnection({...args,request_id:'cancel-test:2'}).code,'CANCEL_REQUEST_CONFLICT');
assert.equal(canceled.gate.cancelConnection({...args,expected_attempt_id:globalThis.crypto.randomUUID()}).code,'ATTEMPT_IDENTITY_CHANGED');
for(let i=0;i<20;i++)canceled.gate.status(true,true);
assert.equal(canceled.calls(),1);assert.equal(status(canceled.gate).attempt_count,1);
await assert.rejects(canceled.gate.requireConnected(),/cancellation reserved/);checks++;

// If connect resolves after reservation, detach only that client. Detachment
// remains separately pending until its actual completion; Chrome is not closed.
let detachDone,disconnects=0,closes=0,listenerRegistrations=0;
const lateBrowser={connected:true,once:()=>{listenerRegistrations++;},
 disconnect:()=>{disconnects++;return new Promise(resolve=>{detachDone=resolve;});},
 close:()=>{closes++;throw new Error('Browser.close must never be called');}};
canceled.resolve(lateBrowser);await wait(0);
assertReserved(canceled.gate,'detach_pending',true);
assert.equal(disconnects,1);assert.equal(closes,0);assert.equal(listenerRegistrations,0);
assert.deepEqual(canceled.gate.cancelConnection(args),reserved);
detachDone();await canceled.gate.pending;
assertReserved(canceled.gate,'detached',true);
assert.equal(status(canceled.gate).cancellation.late_failure_subtype,null);
assert.equal(disconnects,1);assert.equal(closes,0);assert.equal(canceled.calls(),1);
await assert.rejects(canceled.gate.requireConnected(),/cancellation reserved/);checks++;
const snapshot=status(canceled.gate);snapshot.cancellation.late_outcome='none';
assertReserved(canceled.gate,'detached',true);checks++;

// A cancellation reserved before the scheduled connect call suppresses that
// call altogether. The status does not claim an existing promise was aborted.
let neverConnects=0;
const notStarted=new Gate(()=>{neverConnects++;throw new Error('Unexpected connect');});
notStarted.status(true,true);
const earlyReservation=notStarted.cancelConnection(cancellationArgs(notStarted));
assert.equal(earlyReservation.connection_promise_cancelled,false);
await notStarted.pending;
assertReserved(notStarted,'not_started',true);
for(let i=0;i<5;i++)notStarted.status(true,true);
assert.equal(neverConnects,0);assert.equal(status(notStarted).attempt_count,1);checks++;

// A connected result or protected failure that wins the race cannot be canceled.
let approvedDisconnects=0,approvedCloses=0;
const approvedBrowser={connected:true,once:()=>{},disconnect:()=>{approvedDisconnects++;},close:()=>{approvedCloses++;}};
const approved=await pendingFixture();approved.resolve(approvedBrowser);await approved.gate.pending;
const approvedBefore=status(approved.gate);
assert.equal(approved.gate.cancelConnection(cancellationArgs(approved.gate)).code,'CANCEL_NOT_PENDING');
assert.deepEqual(status(approved.gate),approvedBefore);
assert.equal(await approved.gate.requireConnected(),approvedBrowser);
assert.equal(approvedDisconnects,0);assert.equal(approvedCloses,0);
assert.equal(approved.gate.cancelConnection(args).code,'ATTEMPT_IDENTITY_CHANGED');
assert.deepEqual(status(approved.gate),approvedBefore);checks++;
const idle=new Gate(()=>{throw new Error('Must not start');});
assert.equal(idle.cancelConnection({...args,expected_helper_instance:idle.helperInstance}).code,'ATTEMPT_IDENTITY_CHANGED');
assert.equal(status(idle).state,'idle');checks++;
for(const [message,subtype] of [['User rejected','explicit_denial'],['Authentication required','authentication_required'],
 ['Consent required','consent_required'],['Dialog is open','dialog_open'],['Unexpected server response: 403','explicit_denial']]) {
 const stopped=await pendingFixture();
 stopped.reject(new Error(message));await stopped.gate.pending;
 const stoppedBefore=status(stopped.gate);
 assert.equal(stopped.gate.cancelConnection(cancellationArgs(stopped.gate)).code,'CANCEL_PROTECTED_STOP');
 assert.deepEqual(status(stopped.gate),stoppedBefore);
 assert.equal(stoppedBefore.failure.subtype,subtype);
 assert.equal(stopped.calls(),1);checks++;
}
const transportStopped=await pendingFixture();transportStopped.reject(typed);await transportStopped.gate.pending;
const failedBefore=status(transportStopped.gate);
assert.equal(transportStopped.gate.cancelConnection(cancellationArgs(transportStopped.gate)).code,'CANCEL_NOT_PENDING');
assert.deepEqual(status(transportStopped.gate),failedBefore);checks++;

// Late rejection must not revive an attempt or hide a protected stop behind the
// reservation. It is still visible after repeated status and same-ID replay.
for(const [message,subtype] of [['User rejected private text','explicit_denial'],
 ['Authentication required private text','authentication_required'],['Consent required private text','consent_required'],
 ['Dialog is open private text','dialog_open'],['Connection lost private text','endpoint_unavailable']]) {
 const late=await pendingFixture();const lateArgs=cancellationArgs(late.gate);
 late.gate.cancelConnection(lateArgs);
 late.reject(new Error('Could not connect to Chrome',{cause:new Error(message)}));await late.gate.pending;
 const lateStatus=assertReserved(late.gate,'rejected',true);
 assert.equal(lateStatus.cancellation.late_failure_subtype,subtype);
 assert.ok(!JSON.stringify(lateStatus).includes('private text'));
 assert.equal(late.gate.cancelConnection(lateArgs).code,'CANCELLATION_RESERVED');
 late.gate.status(true,true);assert.deepEqual(status(late.gate),lateStatus);
 assert.equal(late.calls(),1);checks++;
}
for(const failure of [new Error('socket closed private text'),new Error('Access denied private text')]) {
 const late=await pendingFixture();late.gate.cancelConnection(cancellationArgs(late.gate));
 let detachCalls=0,closeCalls=0;
 late.resolve({connected:true,disconnect:()=>{detachCalls++;return Promise.reject(failure);},close:()=>{closeCalls++;}});
 await late.gate.pending;
 const lateStatus=assertReserved(late.gate,'detach_failed',true);
 assert.equal(lateStatus.cancellation.late_failure_subtype,failure.message.startsWith('Access')?'explicit_denial':'transport_disconnected');
 assert.ok(!JSON.stringify(lateStatus).includes('private text'));
 assert.equal(detachCalls,1);assert.equal(closeCalls,0);assert.equal(late.calls(),1);checks++;
}

// Exercise the published fixed RPC schemas and registration without starting a
// server or importing the production entrypoint. No generic method is exposed.
const rpcCode=source.split('// BEGIN CONNECTION_GATE_RPC')[1].split('// END CONNECTION_GATE_RPC')[0];
function rpcHandlers(gate) {
 const handlers=new Map();
 const server={server:{server:{setRequestHandler:(name,schema,handler)=>handlers.set(name,{schema,handler})}}};
 new Function('server','zod','consentGate',rpcCode)(server,zod,gate);
 assert.deepEqual([...handlers.keys()],['workstation/connection_status','workstation/cancel_connection']);
 return handlers;
}
const rpcGate=await pendingFixture();const rpc=rpcHandlers(rpcGate.gate);
const cancelRpc=rpc.get('workstation/cancel_connection');const statusRpc=rpc.get('workstation/connection_status');
const rpcArgs=cancellationArgs(rpcGate.gate);
assert.deepEqual(cancelRpc.schema.params.parse(rpcArgs),rpcArgs);
for(const invalid of [{...rpcArgs,request_id:''},{...rpcArgs,request_id:'x'.repeat(129)},
 {...rpcArgs,request_id:'has space'},{...rpcArgs,request_id:'quote"'},
 {...rpcArgs,expected_helper_instance:'bad'},{...rpcArgs,extra:true}]) {
 assert.equal(cancelRpc.schema.params.safeParse(invalid).success,false);checks++;
}
const rpcReply=await cancelRpc.handler(rpcArgs);
assert.deepEqual(cancelRpc.schema.result.parse(rpcReply),rpcReply);
assert.equal(rpcReply.code,'CANCELLATION_RESERVED');
const rpcPending=await statusRpc.handler({start:false});
assert.deepEqual(statusRpc.schema.result.parse(rpcPending),rpcPending);
rpcGate.reject(new Error('User rejected private data'));await rpcGate.gate.pending;
const rpcRejected=await statusRpc.handler({start:false});
assert.deepEqual(statusRpc.schema.result.parse(rpcRejected),rpcRejected);
assert.equal(rpcRejected.cancellation.late_failure_subtype,'explicit_denial');
assert.equal(statusRpc.schema.result.safeParse({...rpcRejected,cancellation:{...rpcRejected.cancellation,late_outcome:'invented'}}).success,false);
assert.equal(cancelRpc.schema.result.safeParse({...rpcReply,browser_close_requested:true}).success,false);
assert.equal(cancelRpc.schema.result.safeParse({...rpcReply,connection_promise_cancelled:true}).success,false);
assert.equal(cancelRpc.schema.result.safeParse({...rpcReply,replacement_started:true}).success,false);checks++;
const noGate=rpcHandlers(undefined).get('workstation/cancel_connection');
const notApplicable=await noGate.handler(rpcArgs);
assert.deepEqual(noGate.schema.result.parse(notApplicable),notApplicable);
assert.equal(notApplicable.code,'NOT_APPLICABLE');assert.equal(notApplicable.ok,false);
assert.equal(notApplicable.helper_instance,null);assert.equal(notApplicable.helper_exit_required,false);checks++;
assert.doesNotMatch(code,/\.close\s*\(/);checks++;

// Actual owned loopback WebSocket handshake: hold the connection while pending,
// then destroy that exact socket. No browser profile or external host is used.
let accepted;const incoming=new Promise(resolve=>{accepted=resolve;});
const server=createServer(socket=>{socket.on('data',()=>{});accepted(socket);});
await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
const endpoint=`ws://127.0.0.1:${server.address().port}/devtools/browser/owned-lifecycle-test`;
const actual=new Gate(()=>puppeteer.connect({browserWSEndpoint:endpoint}));
actual.status(true,true);const socket=await incoming;
assert.equal(status(actual).attempt.outcome,'pending');assert.equal(status(actual).attempt.settled,false);
socket.destroy();await actual.pending;
assert.equal(status(actual).attempt.outcome,'transport_failed');
assert.equal(status(actual).attempt.terminal_source,'node_transport_error');
assert.equal(status(actual).attempt.transport_code,'ECONNRESET');
assert.equal(status(actual).attempt.settled,true);
actual.status(true,true);assert.equal(status(actual).attempt_count,1);
await new Promise(resolve=>server.close(resolve));checks++;
console.log(JSON.stringify({ok:true,checks,real_owned_socket_checks:1}));
