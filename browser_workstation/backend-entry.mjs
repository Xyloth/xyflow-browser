/**
 * Additive adapter for chrome-devtools-mcp 1.13.0. Ordinary browser operations
 * retain the upstream handlers and access checks. Fixed private read methods
 * inspect authoritative CDP frame/loader and target identity; no page JavaScript, generic
 * CDP command, credential access, or dialog handling is exposed.
 */
import '../node_modules/chrome-devtools-mcp/out/Default/gen/src/utils/polyfill.js';
import {createHash} from 'node:crypto';
import {BrowserManager} from '../node_modules/chrome-devtools-mcp/out/Default/gen/src/BrowserManager.js';
import {McpServer} from '../node_modules/chrome-devtools-mcp/out/Default/gen/src/index.js';
import {McpContext} from '../node_modules/chrome-devtools-mcp/out/Default/gen/src/McpContext.js';
import {ToolHandler} from '../node_modules/chrome-devtools-mcp/out/Default/gen/src/ToolHandler.js';
import {pressKey, drag} from '../node_modules/chrome-devtools-mcp/out/Default/gen/src/tools/input.js';
import {ConfigParser} from '../node_modules/chrome-devtools-mcp/out/Default/gen/src/config/ConfigParser.js';
import {StdioServerTransport, zod} from '../node_modules/chrome-devtools-mcp/out/Default/gen/src/third_party/index.js';
import {VERSION} from '../node_modules/chrome-devtools-mcp/out/Default/gen/src/version.js';

if (VERSION !== '1.13.0') throw new Error('Pinned backend version mismatch');
const config = new ConfigParser(VERSION).parseConfig();
if (!config.resolved.experimentalStructuredContent || config.resolved.usageStatistics ||
    config.resolved.javascriptEvaluation || config.resolved.performanceCrux) {
  throw new Error('Required bounded backend configuration is missing');
}
const browserManager = new BrowserManager(config);
// BEGIN CONSENT_GATE
class ConsentConnectionGate {
  constructor(connect) {
    this.connect = connect;
    this.state = 'idle';
    this.browser = undefined;
    this.pending = undefined;
    this.attemptCount = 0;
    this.failure = undefined;
  }
  fail(error, phase) {
    // Classification is fixed and intentionally excludes raw messages, URLs,
    // browser titles and credentials. A lifecycle ID is correlation, not auth.
    // Upstream BrowserManager wraps connect errors in a generic message.
    // Inspect bounded causes locally so an explicit denial is never erased
    // by that wrapper; none of the raw strings enter the returned metadata.
    const messages = [];
    const seen = new Set();
    for (let cause = error; cause && messages.length < 8 && !seen.has(cause); cause = cause.cause) {
      seen.add(cause); messages.push(String(cause.message ?? '').slice(0, 8192));
    }
    const message = messages.join(' ').toLowerCase();
    const subtype = /access denied|permission denied|user rejected|consent denied|consent declined|policy denied|blocked by policy/.test(message)
      ? 'explicit_denial' : /authentication|sign.in required/.test(message) ? 'authentication_required'
      : /consent required|approval required/.test(message) ? 'consent_required'
      : /dialog.*open/.test(message) ? 'dialog_open'
      : /timeout|timed out/.test(message) ? 'connection_timeout'
      : /econnrefused|could not connect|cannot connect/.test(message) ? 'endpoint_unavailable'
      : /disconnect|socket|connection closed|connection lost/.test(message) ? 'transport_disconnected'
      : 'connection_failed';
    this.state = subtype === 'explicit_denial' ? 'denied' : 'failed';
    if (!this.failure) this.failure = {subtype, phase,
      timestamp: new Date().toISOString(), event_id: globalThis.crypto.randomUUID()};
  }
  status(start = false) {
    if (this.state === 'connected' && !this.browser?.connected) {
      this.fail(new Error('Connection lost'), 'connected_transport');
    }
    if (start && this.state === 'idle') {
      this.state = 'pending';
      this.attemptCount += 1;
      // Exactly one live attempt, independent of any individual tool deadline.
      // Its resolution is consumed even if the requesting client goes away.
      this.pending = Promise.resolve().then(() => this.connect()).then(browser => {
        this.browser = browser;
        if (browser.connected) this.state = 'connected';
        else this.fail(new Error('Connection lost'), 'connection_attempt');
        browser.once('disconnected', () => { this.fail(new Error('Connection lost'), 'connected_transport'); });
      }, error => {
        // Preserve an explicit denial instead of disguising it as a socket
        // failure. Never forward the raw message (it may contain page data).
        this.fail(error, 'connection_attempt');
      });
    }
    return {state: this.state, attempt_count: this.attemptCount,
      ...(this.failure ? {failure: {...this.failure}} : {})};
  }
  async requireConnected() {
    if (this.status().state !== 'connected') {
      if (this.state === 'denied') throw new Error('Access denied: the browser rejected this connection; no automatic retry.');
      if (this.state === 'pending') throw new Error('Consent required: the existing browser approval request is pending.');
      throw new Error('Connection lost: explicit browser connection or reconnect is required; no automatic retry.');
    }
    return this.browser;
  }
}
// END CONSENT_GATE
const consentGate = config.resolved.autoConnect
  ? new ConsentConnectionGate(browserManager.ensureBrowser.bind(browserManager)) : undefined;
if (consentGate) {
  // An ordinary tool cannot silently start a second native Allow request if
  // the browser disconnects between the Python preflight and the tool call.
  browserManager.ensureBrowser = () => consentGate.requireConnected();
}
// Pinned upstream does not export its server context. Capture only its normal
// factory result during construction, without replacing any context behavior.
let context;
const originalCreate = McpContext.create;
McpContext.create = function (...args) {
  if (context) throw new Error('Unexpected second browser context');
  context = originalCreate.apply(this, args);
  return context;
};
let server;
try {
  server = await McpServer.from(config, {browserManager});
} finally {
  McpContext.create = originalCreate;
}

server.server.server.setRequestHandler('workstation/connection_status', {
  params: zod.object({start: zod.boolean()}).strict(),
  result: zod.object({state: zod.string(), attempt_count: zod.number().int().nonnegative(),
    failure: zod.object({subtype: zod.string(), phase: zod.string(), timestamp: zod.string(), event_id: zod.string()}).strict().optional()}).strict(),
}, async params => consentGate ? consentGate.status(params.start) : {state: 'not_applicable', attempt_count: 0});

// BEGIN STATEFUL_READ_QUEUE
// Snapshot response processing owns an upstream page queue until it completes.
// Fixed identity/inventory reads must join the parent queue: they update page
// inventory and consume reconnect notices and cannot run alongside a snapshot.
// The status handler above deliberately does not acquire this queue or connect.
// No Promise.race/cancellation is used here: a client deadline is not completion.
async function queuedStatefulRead(context, read) {
  const guard = await context.taskQueue.scheduleTask();
  try {
    return await read();
  } finally {
    guard[Symbol.dispose]();
  }
}

async function settledReadBatch(items, read) {
  // Promise.all rejects early and leaves sibling CDP reads running after queue
  // release. Drain every already-started sibling before returning or throwing.
  const replies = await Promise.allSettled(items.map(item => Promise.resolve().then(() => read(item))));
  const failure = replies.find(reply => reply.status === 'rejected');
  if (failure) throw failure.reason;
  return replies.map(reply => reply.value);
}
// END STATEFUL_READ_QUEUE

// BEGIN MANAGED_WINDOWS
// Fixed window lifecycle operations. There is no arbitrary CDP or JavaScript
// API. Creation always starts at about:blank; normal navigation retains the
// upstream URL policy. Python additionally requires its own creation ledger.
async function managedWindowInventory(context) {
  await context.ensureBrowser();
  if (context.consumeReconnectNotice()) throw new Error('Connection lost');
  const browser = context.browser;
  const connection = browser._connection;
  if (!browser.connected || !connection?.send) throw new Error('Connection lost');
  const {targetInfos} = await connection.send('Target.getTargets');
  if (!Array.isArray(targetInfos) || targetInfos.length > 10000 ||
      targetInfos.some(t => !t || typeof t.targetId !== 'string' || !t.targetId || typeof t.type !== 'string') ||
      new Set(targetInfos.map(t => t.targetId)).size !== targetInfos.length) {
    throw new Error('Invalid target inventory');
  }
  const pages = await settledReadBatch(targetInfos.filter(t => t.type === 'page'), async target => {
    const {windowId} = await connection.send('Browser.getWindowForTarget', {targetId: target.targetId});
    if (!Number.isSafeInteger(windowId)) throw new Error('Invalid window identity');
    return {raw: target.targetId, target_id: createHash('sha256').update(target.targetId).digest('hex'), window_id: windowId};
  });
  if (!browser.connected || browser !== context.browser || context.consumeReconnectNotice()) throw new Error('Connection lost');
  return {browser, connection, pages,
    all_target_ids: targetInfos.map(t => createHash('sha256').update(t.targetId).digest('hex'))};
}

async function createManagedWindow(context) {
  const inventory = await managedWindowInventory(context);
  const {targetId} = await inventory.connection.send('Target.createTarget', {url: 'about:blank', newWindow: true, background: true});
  if (typeof targetId !== 'string' || !targetId || inventory.pages.some(p => p.raw === targetId)) throw new Error('Invalid created target');
  // Consume target-created delivery before assigning a helper-local page ID.
  let page;
  for (let i = 0; i < 50; i++) {
    await context.createPagesSnapshot();
    page = context.getPages().find(p => p.targetId === targetId);
    if (page) break;
    await new Promise(resolve => setTimeout(resolve, 20));
  }
  const after = await managedWindowInventory(context);
  const target = after.pages.find(p => p.raw === targetId);
  if (!page || !target || inventory.pages.some(p => p.window_id === target.window_id) ||
      after.pages.filter(p => p.window_id === target.window_id).length !== 1) throw new Error('Created window could not be verified');
  return {ok: true, id: page.id, page_id: page.id, target_id: target.target_id,
    window_id: target.window_id, url: 'about:blank', owned_created: true};
}

async function closeManagedWindow(context, params) {
  const {connection, pages, all_target_ids} = await managedWindowInventory(context);
  const targets = pages.filter(p => p.window_id === params.windowId);
  const expected = new Set(params.expectedTargetIds);
  // Complete authoritative inventory can establish prior closure even if a
  // user already closed the owned window. A recycled window number grants no
  // ownership over its new tabs, and moved owned targets are not "closed".
  if (expected.size === params.expectedTargetIds.length &&
      !all_target_ids.some(id => expected.has(id))) {
    return {ok: true, window_id: params.windowId, closed_target_ids: [...expected],
      already_closed: true, input_started: false,
      remaining_window_target_count: targets.length, browser_preserved: true,
      identity_source: 'cdp_target_inventory'};
  }
  if (!targets.length || expected.size !== params.expectedTargetIds.length ||
      targets.length !== expected.size || targets.some(p => !expected.has(p.target_id))) {
    return {ok: false, error: 'managed_window_changed', input_started: false};
  }
  await context.createPagesSnapshot();
  for (const target of targets) {
    const page = context.getPages().find(p => p.targetId === target.raw);
    if (!page) return {ok: false, error: 'managed_window_changed', input_started: false};
    page.throwIfDialogOpen();
  }
  // Close only the proven owned targets, never Browser.close/window.close.
  // A human-created tab racing the inventory is therefore left open.
  for (const target of targets) {
    const result = await connection.send('Target.closeTarget', {targetId: target.raw});
    if (result.success !== true) throw new Error('Owned target closure unconfirmed');
  }
  const after = await managedWindowInventory(context);
  if (after.pages.some(p => expected.has(p.target_id))) throw new Error('Owned target closure unconfirmed');
  return {ok: true, window_id: params.windowId, closed_target_ids: [...expected],
    remaining_window_target_count: after.pages.filter(p => p.window_id === params.windowId).length,
    browser_preserved: true, identity_source: 'cdp_target_inventory'};
}
// END MANAGED_WINDOWS
server.server.server.setRequestHandler('workstation/new_managed_window', {
  params: zod.object({}).strict(), result: zod.object({ok: zod.boolean()}).passthrough(),
}, async () => queuedStatefulRead(context, () => createManagedWindow(context)));
server.server.server.setRequestHandler('workstation/close_managed_window', {
  params: zod.object({windowId: zod.number().int().nonnegative(),
    expectedTargetIds: zod.array(zod.string().regex(/^[0-9a-f]{64}$/)).min(1).max(100)}).strict(),
  result: zod.object({ok: zod.boolean()}).passthrough(),
}, async params => queuedStatefulRead(context, () => closeManagedWindow(context, params)));

// BEGIN SNAPSHOT_COVERAGE
function snapshotCoverage(page, frames) {
  const snapshot = page.textSnapshot;
  const base = {scope: 'frame_document_roots', authoritative_frame_count: frames.length,
    state: 'unknown', reason: 'snapshot_unavailable', mapped_frame_count: 0,
    missing_frame_count: frames.length, snapshot_node_count: 0, snapshot_uid_count: 0,
    snapshot_document_count: 0, unmapped_node_count: 0, frames: [],
    full_text_guaranteed: false, visibility_guaranteed: false};
  if (!snapshot?.root) return base;
  const stack = [snapshot.root];
  const loaders = new Map();
  while (stack.length) {
    const node = stack.pop();
    if (!node || typeof node !== 'object' || ++base.snapshot_node_count > 10000) {
      return {...base, snapshot_node_count: Math.min(base.snapshot_node_count, 10000),
        state: 'unknown', reason: 'snapshot_coverage_limit', frames: []};
    }
    if (node.id) base.snapshot_uid_count++;
    const document = node.role === 'RootWebArea' || node.role === 'WebArea';
    if (document) base.snapshot_document_count++;
    if (typeof node.loaderId === 'string' && node.loaderId) {
      const counts = loaders.get(node.loaderId) ?? {nodes: 0, documents: 0};
      counts.nodes++; if (document) counts.documents++;
      loaders.set(node.loaderId, counts);
    } else base.unmapped_node_count++;
    if (Array.isArray(node.children)) stack.push(...node.children);
  }
  base.frames = frames.map(frame => {
    const represented = loaders.get(frame.loader_id);
    const hasDocument = Boolean(represented?.documents);
    if (hasDocument) base.mapped_frame_count++;
    return {frame_id: createHash('sha256').update(frame.frame_id).digest('hex'),
      document_present: hasDocument, snapshot_node_count: represented?.nodes ?? 0,
      reason: hasDocument ? 'document_root_present' : 'document_root_not_in_snapshot'};
  });
  base.missing_frame_count = frames.length - base.mapped_frame_count;
  base.state = base.missing_frame_count ? 'partial' : 'complete';
  base.reason = base.missing_frame_count ? 'frame_document_roots_missing' : 'frame_document_roots_represented';
  return base;
}
// END SNAPSHOT_COVERAGE

// Authoritative closed-target evidence. Never infer closure from a filtered
// HTTP page list, a recycled page number, or a failed target query. This fixed
// read-only method exposes no caller-selected CDP command or page expression.
server.server.server.setRequestHandler('workstation/target_status', {
  params: zod.object({targetId: zod.string().regex(/^[0-9a-f]{64}$/)}).strict(),
  result: zod.object({ok: zod.boolean()}).passthrough(),
}, async params => queuedStatefulRead(context, async () => {
  try {
    await context.ensureBrowser();
    if (context.consumeReconnectNotice()) return {ok: false, error: 'session_changed'};
    const browser = context.browser;
    await context.createPagesSnapshot();
    const connection = browser._connection;
    if (!browser.connected || !connection?.send) throw new Error('No live inventory connection');
    // getTargetInfos() intentionally swallows errors into an empty map. Do
    // not use it: an unavailable inventory must never become closure proof.
    const {targetInfos} = await connection.send('Target.getTargets');
    if (!Array.isArray(targetInfos) || targetInfos.length > 10000 || targetInfos.some(info =>
      !info || typeof info.targetId !== 'string' || !info.targetId ||
      typeof info.url !== 'string' || typeof info.type !== 'string')) {
      throw new Error('Invalid inventory');
    }
    if (new Set(targetInfos.map(info => info.targetId)).size !== targetInfos.length) {
      throw new Error('Duplicate inventory identity');
    }
    if (!browser.connected || context.browser !== browser || context.consumeReconnectNotice()) {
      return {ok: false, error: 'session_changed'};
    }
    const hash = value => createHash('sha256').update(value).digest('hex');
    const knownPages = new Map(context.getPages().map(page => [page.targetId, page.id]));
    const pages = targetInfos.filter(info => info.type === 'page').map(info => ({
      id: knownPages.get(info.targetId) ?? null,
      target_id: hash(info.targetId),
      opener_target_id: typeof info.openerId === 'string' ? hash(info.openerId) : null,
      url: info.url,
    }));
    return {ok: true, target_id: params.targetId,
      closed: !targetInfos.some(info => hash(info.targetId) === params.targetId),
      inventory_complete: true, identity_source: 'cdp_target_inventory', pages};
  } catch {
    return {ok: false, error: 'identity_unavailable'};
  }
}));

async function documentIdentity(params, boundPage = undefined) {
  if (!params || Object.keys(params).length !== 1 ||
      !Number.isSafeInteger(params.pageId) || params.pageId < 1) {
    return {ok: false, error: 'invalid_request'};
  }
  const diagnostics = {phase: 'document_identity'};
  try {
    await context.ensureBrowser();
    if (context.consumeReconnectNotice()) return {ok: false, error: 'session_changed'};
    await context.createPagesSnapshot();
    const page = boundPage ?? context.getPageById(params.pageId);
    if (page.id !== params.pageId) return {ok: false, error: 'page_missing'};
    await page.init({emulateFocus: false});
    page.throwIfDialogOpen();
    // A top-target Page.getFrameTree omits out-of-process iframe targets.
    // Pinned Puppeteer exposes each frame's owning CDP client; read every unique
    // client and prove exact coverage before treating a snapshot as complete.
    const knownFrames = page.pptrPage.frames();
    diagnostics.before_frame_count = knownFrames.length;
    if (!knownFrames.length || knownFrames.length > 10000) throw new Error('Invalid frame coverage');
    const known = new Map(knownFrames.map(frame => [frame._id, {
      frame, client: frame.client, parentId: frame.parentFrame()?._id ?? null,
    }]));
    if (known.size !== knownFrames.length || knownFrames.some(frame => !frame._id || !frame.client?.send)) {
      throw new Error('Invalid frame coverage');
    }
    const clients = [...new Set(knownFrames.map(frame => frame.client))];
    const readClient = async client => {
      const session = await client.target().createCDPSession();
      const contexts = new Map();
      session.on('Runtime.executionContextCreated', event => {
        const description = event.context;
        if (description.auxData?.isDefault && description.auxData?.frameId) {
          contexts.set(description.id, {frame_id: description.auxData.frameId,
            security_origin: description.origin, execution_context_id: description.uniqueId});
        }
      });
      session.on('Runtime.executionContextDestroyed', event => contexts.delete(event.executionContextId));
      session.on('Runtime.executionContextsCleared', () => contexts.clear());
      try {
        // Runtime.enable reports existing context metadata. No expression is
        // evaluated. Unlike Page.Frame.securityOrigin, this catches opaque
        // sandbox contexts whose document URL still has an ordinary origin.
        await session.send('Runtime.enable');
        const tree = await session.send('Page.getFrameTree');
        return {tree, contexts: [...contexts.values()]};
      } finally {
        await session.detach().catch(() => {});
      }
    };
    const readProof = async () => {
      const records = new Map();
      const executionContexts = new Map();
      const visit = (tree, depth = 0) => {
        if (depth > 100 || records.size >= 10000 ||
            !tree?.frame?.id || !tree.frame.loaderId) throw new Error('Invalid frame tree');
        const record = {frame_id: tree.frame.id, loader_id: tree.frame.loaderId,
          parent_id: tree.frame.parentId ?? known.get(tree.frame.id)?.parentId ?? null,
          url: tree.frame.url + (tree.frame.urlFragment ?? ''), document_origin: tree.frame.securityOrigin ?? null};
        const previous = records.get(record.frame_id);
        if (previous && JSON.stringify(previous) !== JSON.stringify(record)) {
          diagnostics.reason = 'conflicting_frame_records';
          throw new Error('Frame identity changed while reading');
        }
        records.set(record.frame_id, record);
        for (const child of tree.childFrames ?? []) visit(child, depth + 1);
      };
      for (let offset = 0; offset < clients.length; offset += 8) {
        const replies = await settledReadBatch(clients.slice(offset, offset + 8), readClient);
        for (const {tree, contexts} of replies) {
          visit(tree.frameTree);
          for (const item of contexts) {
            const previous = executionContexts.get(item.frame_id);
            if (typeof item.execution_context_id !== 'string' || !item.execution_context_id ||
                (previous && JSON.stringify(previous) !== JSON.stringify(item))) {
              diagnostics.reason = 'conflicting_execution_contexts';
              throw new Error('Frame identity changed while reading origins');
            }
            executionContexts.set(item.frame_id, item);
          }
        }
      }
      const afterFrames = page.pptrPage.frames();
      diagnostics.after_frame_count = afterFrames.length;
      diagnostics.frame_coverage_count = records.size;
      diagnostics.missing_context_count = afterFrames.filter(frame => !executionContexts.has(frame._id)).length;
      diagnostics.url_mismatch_count = afterFrames.filter(frame => records.has(frame._id) && records.get(frame._id).url !== frame.url()).length;
      if (afterFrames.length !== known.size || records.size !== known.size || afterFrames.some(frame =>
        !known.has(frame._id) || known.get(frame._id).frame !== frame || known.get(frame._id).client !== frame.client ||
        known.get(frame._id).parentId !== (frame.parentFrame()?._id ?? null) ||
        !records.has(frame._id) || records.get(frame._id).parent_id !== known.get(frame._id).parentId ||
        !executionContexts.has(frame._id))) {
        diagnostics.reason = diagnostics.missing_context_count ? 'frame_execution_context_missing' : 'frame_coverage_changed';
        throw new Error('Frame identity changed or coverage is incomplete');
      }
      for (const record of records.values()) {
        record.security_origin = executionContexts.get(record.frame_id).security_origin;
        record.execution_context_id = executionContexts.get(record.frame_id).execution_context_id;
      }
      return new Map([...records.entries()].sort(([a], [b]) => a.localeCompare(b)));
    };
    // document.open/write can update CDP's document URL without updating
    // Puppeteer's cached frame.url(). It is not a navigation race. Compare two
    // complete authoritative proofs instead, including default execution-context
    // identity and effective origin, while retaining exact frame/client coverage.
    const firstRecords = await readProof();
    const records = await readProof();
    if (JSON.stringify([...firstRecords.values()]) !== JSON.stringify([...records.values()])) {
      diagnostics.reason = 'authoritative_frame_identity_changed';
      throw new Error('Frame identity changed between authoritative reads');
    }
    const topFrame = records.get(page.pptrPage.mainFrame()._id);
    if (!topFrame) throw new Error('Main frame identity is unavailable');
    const frames = [...records.values()];
    frames.sort((a, b) => a.frame_id.localeCompare(b.frame_id));
    const documentId = createHash('sha256').update(JSON.stringify([page.targetId, frames])).digest('hex');
    const targetId = createHash('sha256').update(page.targetId).digest('hex');
    page.throwIfDialogOpen();
    return {ok: true, page_id: params.pageId, document_id: documentId, target_id: targetId,
            url: topFrame.url, frames, identity_source: 'cdp_all_frame_sessions_with_coverage_check',
            snapshot_coverage: snapshotCoverage(page, frames)};
  } catch (error) {
    const message = String(error?.message ?? '').toLowerCase();
    const code = message.includes('dialog') ? 'dialog_open' :
      message.includes('access denied') ? 'access_denied' :
      message.includes('consent required') ? 'consent_required' :
      message.includes('frame identity changed') ? 'stale_snapshot' :
      message.includes('page') && message.includes('not found') ? 'page_missing' : 'identity_unavailable';
    return {ok: false, error: code, diagnostics: {...diagnostics, reason: diagnostics.reason ?? code}};
  }
}

server.server.server.setRequestHandler('workstation/document_identity', {
  params: zod.object({pageId: zod.number().int().positive()}).strict(),
  result: zod.object({ok: zod.boolean()}).passthrough(),
}, params => queuedStatefulRead(context, () => documentIdentity(params)));

const webKeys = ['Space', 'Enter', 'Escape', 'Tab', 'ArrowUp', 'ArrowDown', 'ArrowLeft',
  'ArrowRight', 'Home', 'End', 'PageUp', 'PageDown', 'Backspace', 'Delete'];
const controlNav = ['ArrowUp', 'ArrowDown', 'ArrowLeft', 'ArrowRight', 'Home', 'End'];
const supportedKeys = new Set([...webKeys, ...webKeys.map(key => `Shift+${key}`), 'Control+A',
  ...controlNav.map(key => `Control+${key}`), ...controlNav.map(key => `Control+Shift+${key}`)]);
const identitySchema = {
  expectedTargetId: zod.string().regex(/^[0-9a-f]{64}$/),
  expectedDocumentId: zod.string().regex(/^[0-9a-f]{64}$/),
};
// Run the additional fence INSIDE the upstream page queue and after its normal
// enabled/schema/dialog/access checks. Calling server.callTool after an outside
// preflight would leave its queue wait unfenced. No vendor handler is patched.
for (const [operation, factory, input] of [
  ['press_key', pressKey, {key: zod.string().max(64).refine(key => supportedKeys.has(key))}],
  ['drag', drag, {from_uid: zod.string().regex(/^[A-Za-z0-9_.:-]{1,128}$/), to_uid: zod.string().regex(/^[A-Za-z0-9_.:-]{1,128}$/)}],
]) {
  server.server.server.setRequestHandler(`workstation/guarded_${operation}`, {
    params: zod.object({pageId: zod.number().int().positive(), ...input, ...identitySchema}).strict(),
    result: zod.object({result: zod.object({}).passthrough(), guard_rejected: zod.boolean(),
      guard_error: zod.string().nullable(), input_started: zod.boolean()}).strict(),
  }, async params => {
    let guardRejected = false;
    let guardError = null;
    let inputStarted = false;
    const original = factory(config.resolved);
    const verify = async page => {
      const identity = await documentIdentity({pageId: params.pageId}, page);
      if (!identity.ok || identity.target_id !== params.expectedTargetId || identity.document_id !== params.expectedDocumentId) {
        guardRejected = true;
        guardError = identity.ok ? 'stale_snapshot' : identity.error;
        throw new Error('Guarded input stopped before dispatch');
      }
    };
    const guarded = {...original, schema: {...original.schema, ...identitySchema},
      handler: async (request, response, ctx) => {
        await verify(request.page);
        if (operation === 'drag') {
          if (params.from_uid === params.to_uid) throw new Error('Invalid drag endpoints');
          const from = await request.page.getElementByUid(params.from_uid);
          const to = await request.page.getElementByUid(params.to_uid);
          try {
            // Scrolling a destination after mouse-down can cancel native HTML5
            // drag. Prepare both endpoints before any pressed-button input.
            await to.scrollIntoViewIfNeeded();
            await from.scrollIntoViewIfNeeded();
            if (!(await from.isIntersectingViewport({threshold: 1})) ||
                !(await to.isIntersectingViewport({threshold: 1}))) {
              throw new Error('Drag endpoints cannot both be fully visible; use keyboard reordering');
            }
          } finally {
            await from.dispose();
            await to.dispose();
          }
          await verify(request.page);
        }
        inputStarted = true;
        await original.handler(request, response, ctx);
      },
    };
    const handler = new ToolHandler(guarded, config, async () => context,
      () => browserManager.abandonPendingAttempt());
    const result = await handler.handle({...params, includeSnapshot: false});
    return {result, guard_rejected: guardRejected, guard_error: guardError, input_started: inputStarted};
  });
}

let shuttingDown = false;
async function shutdown() {
  if (shuttingDown) return;
  shuttingDown = true;
  setTimeout(() => process.exit(0), 5000).unref();
  await server.close();
  process.exit(0);
}
process.stdin.on('end', () => { void shutdown(); });
process.stdin.on('close', () => { void shutdown(); });
for (const signal of ['SIGINT', 'SIGTERM', 'SIGHUP']) process.on(signal, () => { void shutdown(); });
process.on('unhandledRejection', () => { process.exit(1); });
await server.connect(new StdioServerTransport());
