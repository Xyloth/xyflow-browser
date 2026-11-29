/** Deterministic supported-sky fixtures. No Windows input, browser, credentials, or model calls. */
import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, rmSync, readFileSync, readdirSync, mkdirSync, unlinkSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { createDesktopRecovery, createMemoryCoordination, createFileCoordination,
  classifyFailure, pointFromScreenshot } from '../desktop/recovery.mjs';

function fakeSky({ input, capture, inventory, bind } = {}) {
  const windows = [{ id: 7, app: 'fixture.exe', title: 'Fixture' }, { id: 8, app: 'fixture.exe', title: 'Modal' }];
  const calls = [];
  let generation = 0;
  const sky = {
    async list_windows() { calls.push(['list_windows']); return inventory ? inventory(windows) : windows; },
    async get_window(arg) { calls.push(['get_window', arg]); return bind ? bind(arg) : windows.find(w => w.id === arg.id); },
    async activate_window(arg) { calls.push(['activate_window', arg]); },
    async get_window_state(arg) {
      calls.push(['get_window_state', arg]); generation++;
      if (capture) return capture(arg, generation);
      return { window: arg.window, accessibility: { tree: '1 button Continue', focused_element: '1 button Continue' },
        screenshots: [{ id: `full-${generation}`, width: 1200, height: 900, originX: -1920, originY: -200, zIndex: 0, url: 'data:image/png;base64,fixture' },
          { id: `modal-${generation}`, width: 300, height: 200, originX: -1520, originY: 100, zIndex: 3, url: 'data:image/png;base64,fixture' }] };
    },
  };
  for (const method of ['click', 'press_key', 'drag', 'scroll']) {
    sky[method] = async arg => { calls.push([method, arg]); return input?.(method, arg); };
  }
  return { sky, calls, windows };
}
function harness(options = {}) {
  let clock = 1700000000000;
  const fake = fakeSky(options);
  const store = options.coordination ?? createMemoryCoordination();
  const api = createDesktopRecovery({ sky: fake.sky, coordination: store, actor: options.actor ?? 'fixture-actor',
    now: () => clock, actionTimeoutMs: options.actionTimeoutMs ?? 1000,
    incidentSink: options.incidentSink, wait: async ms => { clock += ms; }, ...options.options });
  const ready = async () => {
    const lease = api.acquire();
    await api.inventory();
    const window = api.selectWindow({ id: 7 });
    const observation = await api.observe({ window, lease });
    return { lease, window, observation };
  };
  return { ...fake, api, store, ready, tick: ms => { clock += ms; } };
}
const click = { kind: 'click', purpose: 'ordinary', element_index: 1, element_evidence: '1 button Continue' };
const sent = (h, state, request_id = 'r1', action = click) => h.api.act({ request_id, lease: state.lease,
  observation_token: state.observation.token, action });
const inputs = h => h.calls.filter(([method]) => ['click', 'press_key', 'drag', 'scroll'].includes(method));

test('model-separated observation; one input; fresh capture; explicit semantic verification', async () => {
  const h = harness(); const s = await h.ready();
  assert.equal(inputs(h).length, 0);
  const result = await sent(h, s);
  assert.equal(inputs(h).length, 1);
  assert.equal(result.receipt.state, 'input_acknowledged');
  assert.equal(result.verification, 'model_must_inspect');
  assert.notEqual(result.observation.token, s.observation.token);
  const receipt = h.api.reconcile({ request_id: 'r1', lease: s.lease, observation_token: result.observation.token,
    outcome: 'observed_applied', evidence_code: 'EXPECTED_STATE_PRESENT' });
  assert.equal(receipt.state, 'observed_applied');
  assert.equal(h.api.release(s.lease).released, true);
});

test('exact returned window binding; fake, ambiguous, or old inventory cannot act', async () => {
  const h = harness(); const lease = h.api.acquire(); await h.api.inventory();
  assert.throws(() => h.api.selectWindow({ app: 'fixture.exe' }), { code: 'WINDOW_SELECTION_NOT_UNIQUE' });
  await assert.rejects(h.api.observe({ window: { id: 7, app: 'fixture.exe' }, lease }), { code: 'FRESH_RETURNED_WINDOW_REQUIRED' });
  h.tick(15001);
  assert.throws(() => h.api.selectWindow({ id: 7 }), { code: 'INVENTORY_EXPIRED' });
  assert.equal(inputs(h).length, 0);
});

test('window identity mismatch is rejected before capture or input', async () => {
  const h = harness({ bind: () => ({ id: 9, app: 'other.exe' }) });
  await assert.rejects(h.ready(), { code: 'WINDOW_IDENTITY_CHANGED' });
  assert.equal(inputs(h).length, 0);
});

test('captured identity mismatch invalidates observation', async () => {
  const h = harness({ capture: () => ({ window: { id: 9, app: 'other.exe' }, screenshots: [], accessibility: null }) });
  await assert.rejects(h.ready(), { code: 'WINDOW_IDENTITY_CHANGED' });
  assert.equal(h.api.status().latest_observation, null);
});

test('observation expires and stale token cannot click', async () => {
  const h = harness(); const s = await h.ready(); h.tick(15001);
  await assert.rejects(sent(h, s), { code: 'OBSERVATION_EXPIRED' });
  assert.equal(inputs(h).length, 0);
});

test('inventory invalidates previous screenshot and element observations', async () => {
  const h = harness(); const s = await h.ready(); await h.api.inventory();
  await assert.rejects(sent(h, s), { code: 'STALE_OBSERVATION' });
  assert.equal(inputs(h).length, 0);
});

test('multi-monitor origins: observed crop translated to window coordinates exactly once', async () => {
  const h = harness(); const s = await h.ready();
  const point = pointFromScreenshot(s.observation, { screenshotId: 'modal-1', windowScreenshotId: 'full-1', x: 60, y: 80 });
  assert.deepEqual(point, { screenshotId: 'full-1', coordinate_space: 'window', x: 460, y: 380 });
  await sent(h, s, 'r1', { kind: 'click', purpose: 'ordinary', ...point });
  assert.equal(inputs(h)[0][1].x, 460);
  assert.equal(inputs(h)[0][1].y, 380);
  assert.equal(inputs(h)[0][1].screenshotId, 'full-1');
});

test('same-origin full screenshot has no screen-origin offset injection', async () => {
  const h = harness(); const s = await h.ready();
  const point = pointFromScreenshot(s.observation, { screenshotId: 'full-1', windowScreenshotId: 'full-1', x: 50, y: 40 });
  assert.equal(point.x, 50); assert.equal(point.y, 40);
});

test('crop outside target requires separate returned modal binding', async () => {
  const h = harness(); const s = await h.ready();
  s.observation.screenshots[1].originX = 4000;
  assert.throws(() => pointFromScreenshot(s.observation, { screenshotId: 'modal-1', windowScreenshotId: 'full-1', x: 10, y: 10 }),
    { code: 'POINT_OUTSIDE_TARGET_WINDOW' });
});

test('missing geometry, wrong screenshot IDs, invalid coordinates fail without input', async () => {
  const h = harness(); const s = await h.ready();
  await assert.rejects(sent(h, s, 'bad-shot', { kind: 'click', purpose: 'ordinary', screenshotId: 'guessed', coordinate_space: 'window', x: 10, y: 10 }), { code: 'SCREENSHOT_MISMATCH' });
  await assert.rejects(sent(h, s, 'bad-coordinate', { kind: 'click', purpose: 'ordinary', screenshotId: 'full-1', coordinate_space: 'window', x: -1, y: 10 }), { code: 'POINT_OUTSIDE_SCREENSHOT' });
  delete s.observation.screenshots[1].originX;
  assert.throws(() => pointFromScreenshot(s.observation, { screenshotId: 'modal-1', windowScreenshotId: 'full-1', x: 10, y: 10 }), { code: 'SCREENSHOT_GEOMETRY_MISSING' });
  assert.equal(inputs(h).length, 0);
});

test('cached element error is logged, recaptured, and never silently repeated', async () => {
  const h = harness({ input: () => { throw new Error('element 1 is not available in cached app state for fixture.exe'); } });
  const s = await h.ready(); const result = await sent(h, s);
  assert.equal(result.receipt.state, 'unknown'); assert.equal(result.receipt.error_code, 'STALE_CACHE');
  assert.ok(result.observation);
  const duplicate = await sent(h, s);
  assert.equal(duplicate.duplicate, true); assert.equal(inputs(h).length, 1);
  assert.equal(h.api.listIncidents().find(e => e.code === 'STALE_CACHE').suggestion_code, 'FRESH_CAPTURE_THEN_ALTERNATE_SELECTOR');
});

test('different request after unknown input is blocked until explicit reconciliation', async () => {
  const h = harness({ input: () => { throw new Error('connection lost'); } });
  const s = await h.ready(); const first = await sent(h, s);
  await assert.rejects(sent(h, { ...s, observation: first.observation }, 'new-id'), { code: 'UNRECONCILED_INPUT' });
  assert.equal(inputs(h).length, 1);
});

test('same request with different intent is conflict, no new input', async () => {
  const h = harness(); const s = await h.ready(); await sent(h, s);
  await assert.rejects(sent(h, s, 'r1', { ...click, element_index: 9 }), { code: 'REQUEST_CONFLICT' });
  assert.equal(inputs(h).length, 1);
});

test('timeout does not cancel native input or permit parallel mutation or premature capture', async () => {
  let resolveInput;
  const h = harness({ actionTimeoutMs: 5, input: () => new Promise(resolve => { resolveInput = resolve; }) });
  const s = await h.ready(); const result = await sent(h, s);
  assert.equal(result.receipt.state, 'unknown'); assert.equal(result.receipt.call_settled, false);
  assert.equal(h.api.status().recovery_limit, 'UNPROVEN_NATIVE_SETTLEMENT');
  assert.equal(h.calls.filter(([n]) => n === 'get_window_state').length, 1);
  assert.throws(() => h.api.release(s.lease), { code: 'UNRECONCILED_INPUT' });
  const duplicate = await sent(h, s); assert.equal(duplicate.duplicate, true);
  resolveInput(); await new Promise(resolve => setImmediate(resolve));
  assert.equal(h.api.receipt('r1').state, 'input_acknowledged');
  assert.equal(inputs(h).length, 1);
  await h.api.inventory(); const fresh = await h.api.observe({ window: h.api.selectWindow({ id: 7 }), lease: s.lease });
  h.api.reconcile({ request_id: 'r1', observation_token: fresh.token, lease: s.lease, outcome: 'observed_applied', evidence_code: 'EXPLICIT_APP_RECEIPT' });
  h.api.release(s.lease);
});

test('expired owned pending lease has explicit observation-only recovery path', async () => {
  const h = harness(); const s = await h.ready(); await sent(h, s); h.tick(61000);
  assert.throws(() => h.api.renew(s.lease), { code: 'LEASE_EXPIRED' });
  const recovered = h.api.recoverLease(s.lease);
  await h.api.inventory(); const observation = await h.api.observe({ window: h.api.selectWindow({ id: 7 }), lease: recovered });
  h.api.reconcile({ request_id: 'r1', observation_token: observation.token, lease: recovered, outcome: 'observed_applied', evidence_code: 'EXPECTED_STATE_PRESENT' });
  assert.equal(h.api.release(recovered).released, true);
});

for (const [name, error, code] of [
  ['policy stop', new Error('Computer Use has been stopped for this turn because it could not determine the current browser URL on Windows with enough confidence to enforce policy.'), 'POLICY_STOP'],
  ['access denial', Object.assign(new Error('denied'), { code: 'E_ACCESSDENIED' }), 'ACCESS_DENIED'],
  ['user stop', new Error('The user stopped Computer Use'), 'USER_STOPPED'],
  ['locked desktop', new Error('Windows desktop is locked'), 'DESKTOP_LOCKED'],
]) {
  test(`${name} during input is terminal with no capture, retry, or alternate route`, async () => {
    const h = harness({ input: () => { throw error; } }); const s = await h.ready();
    const result = await sent(h, s);
    assert.equal(result.terminal, code); assert.equal(h.api.status().stopped, code);
    const before = h.calls.length;
    await assert.rejects(h.api.inventory(), { code });
    await assert.rejects(sent(h, s), { code });
    assert.equal(h.calls.length, before);
    assert.equal(h.calls.filter(([n]) => n === 'get_window_state').length, 1);
  });
}

test('terminal failure in initial observation never gets downgraded or retried', async () => {
  const h = harness({ capture: () => { throw new Error('Computer Use has been stopped for this turn'); } });
  await assert.rejects(h.ready());
  assert.equal(h.api.status().stopped, 'POLICY_STOP');
  assert.equal(inputs(h).length, 0);
});

test('lightweight inventory timeout gets one bounded retry; policy stop gets none', async () => {
  let calls = 0;
  const h = harness({ inventory: windows => { if (++calls === 1) throw new Error('timeout'); return windows; } });
  await h.api.inventory(); assert.equal(calls, 2);
  assert.ok(h.api.listIncidents().some(e => e.code === 'RECOVERED'));
  const stopped = harness({ inventory: () => { throw new Error('permission denied'); } });
  await assert.rejects(stopped.api.inventory());
  assert.equal(stopped.calls.length, 1);
});

test('shared desktop lease prevents two cooperative clients and fences expired tokens', async () => {
  const coordination = createMemoryCoordination();
  const a = harness({ coordination, actor: 'a' }), b = harness({ coordination, actor: 'b' });
  const lease = a.api.acquire({ ttl_ms: 1000 });
  assert.throws(() => b.api.acquire(), { code: 'DESKTOP_BUSY' });
  b.tick(1001); const next = b.api.acquire();
  assert.ok(next.fence > lease.fence);
  assert.throws(() => a.api.renew(lease), { code: 'LEASE_FENCED' });
});

test('unknown pending call remains fenced across expiry and a new client', async () => {
  const coordination = createMemoryCoordination();
  let settle;
  const a = harness({ coordination, actor: 'a', actionTimeoutMs: 2, input: () => new Promise(resolve => { settle = resolve; }) });
  const s = await a.ready(); await sent(a, s);
  const b = harness({ coordination, actor: 'b' }); b.tick(999999);
  assert.throws(() => b.api.acquire(), { code: 'UNRECONCILED_INPUT' });
  settle(); await new Promise(resolve => setImmediate(resolve));
});

test('receipt reconciliation needs target, owner, settled call and fresh evidence', async () => {
  const h = harness(); const s = await h.ready(); await sent(h, s);
  await h.api.inventory(); const other = await h.api.observe({ window: h.api.selectWindow({ id: 8 }), lease: s.lease });
  assert.throws(() => h.api.reconcile({ request_id: 'r1', observation_token: other.token, lease: s.lease,
    outcome: 'observed_applied', evidence_code: 'EXPECTED_STATE_PRESENT' }), { code: 'EVIDENCE_TARGET_MISMATCH' });
});

test('inconclusive evidence cannot clear unresolved action', async () => {
  const h = harness(); const s = await h.ready(); const result = await sent(h, s);
  assert.throws(() => h.api.reconcile({ request_id: 'r1', observation_token: result.observation.token, lease: s.lease,
    outcome: 'observed_applied', evidence_code: 'INCONCLUSIVE' }), { code: 'INCONCLUSIVE_EVIDENCE' });
  h.api.reconcile({ request_id: 'r1', observation_token: result.observation.token, lease: s.lease,
    outcome: 'unresolved', evidence_code: 'INCONCLUSIVE' });
  assert.throws(() => h.api.release(s.lease), { code: 'UNRECONCILED_INPUT' });
});

test('contradictory observed outcome and evidence cannot clear an input fence', async () => {
  const h = harness(); const s = await h.ready(); const result = await sent(h, s);
  for (const [outcome, evidence_code] of [['observed_applied', 'EXPECTED_STATE_ABSENT'], ['observed_not_applied', 'EXPECTED_STATE_PRESENT'], ['unresolved', 'EXPLICIT_APP_RECEIPT']]) {
    assert.throws(() => h.api.reconcile({ request_id: 'r1', observation_token: result.observation.token, lease: s.lease,
      outcome, evidence_code }), { code: 'CONTRADICTORY_EVIDENCE' });
  }
  assert.equal(h.store.snapshot().blocker, 'r1');
});

test('capture started before input settlement is invalid even with identical millisecond timestamps', async () => {
  let settleInput;
  const h = harness({ actionTimeoutMs: 2, input: () => new Promise(resolve => { settleInput = resolve; }) });
  const s = await h.ready(); await sent(h, s);
  await h.api.inventory();
  const early = await h.api.observe({ window: h.api.selectWindow({ id: 7 }), lease: s.lease });
  settleInput(); await new Promise(resolve => setImmediate(resolve));
  assert.equal(early.captured_at, h.api.receipt('r1').settled_at);
  assert.throws(() => h.api.reconcile({ request_id: 'r1', observation_token: early.token, lease: s.lease,
    outcome: 'observed_applied', evidence_code: 'EXPECTED_STATE_PRESENT' }), { code: 'EVIDENCE_PREDATES_SETTLEMENT' });
});

test('only indexes actually present in the current tree are accepted', async () => {
  const h = harness(); const s = await h.ready();
  await assert.rejects(sent(h, s, 'guessed-index', { ...click, element_index: 12 }), { code: 'ELEMENT_INDEX_NOT_OBSERVED' });
  await assert.rejects(sent(h, s, 'guessed-line', { ...click, element_evidence: '1 button Allow' }), { code: 'ELEMENT_NOT_OBSERVED' });
  await assert.rejects(sent(h, s, 'missing-line', { kind: 'click', purpose: 'ordinary', element_index: 1 }), { code: 'ELEMENT_NOT_OBSERVED' });
  assert.equal(inputs(h).length, 0);
});

test('action schemas reject unspecified fields and mixed selectors', async () => {
  const h = harness(); const s = await h.ready();
  await assert.rejects(sent(h, s, 'extra', { ...click, click_count: 100 }), { code: 'UNKNOWN_ACTION_FIELD' });
  await assert.rejects(sent(h, s, 'mixed', { ...click, screenshotId: 'full-1', coordinate_space: 'window', x: 10, y: 10 }), { code: 'MIXED_SELECTORS' });
  await assert.rejects(sent(h, s, 'not-key', { kind: 'press_key', purpose: 'ordinary', key: 'arbitrary-password-text' }), { code: 'UNSUPPORTED_KEY' });
  assert.equal(inputs(h).length, 0);
});

test('supported key, scroll, drag mapping; unsupported typing and Windows shortcuts rejected', async () => {
  for (const action of [
    { kind: 'press_key', purpose: 'ordinary', key: 'space' },
    { kind: 'scroll', purpose: 'ordinary', screenshotId: 'full-1', coordinate_space: 'window', x: 200, y: 200, scrollX: 0, scrollY: 500 },
    { kind: 'drag', purpose: 'ordinary', screenshotId: 'full-1', coordinate_space: 'window', from_x: 20, from_y: 20, to_x: 200, to_y: 200 },
  ]) {
    const h = harness(); const s = await h.ready(); await sent(h, s, 'r1', action);
    assert.equal(inputs(h)[0][0], action.kind);
  }
  const h = harness(); const s = await h.ready();
  await assert.rejects(sent(h, s, 'typing', { kind: 'type_text', purpose: 'ordinary', text: 'secret' }), { code: 'UNSUPPORTED_ACTION' });
  await assert.rejects(sent(h, s, 'key', { kind: 'press_key', purpose: 'ordinary', key: 'Win+r' }), { code: 'UNSUPPORTED_KEY' });
});

test('durable receipts survive module recreation and never replay; logs omit raw evidence', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'xyflow-desktop-fixture-'));
  try {
    const fake = fakeSky({ input: () => { throw new Error('timeout https://private.example/?token=secret-value'); } });
    const create = () => createDesktopRecovery({ sky: fake.sky, stateDir: dir, actor: 'durable-fixture' });
    const a = create(), lease = a.acquire(); await a.inventory();
    const observation = await a.observe({ window: a.selectWindow({ id: 7 }), lease });
    await a.act({ request_id: 'opaque-1', observation_token: observation.token, lease, action: click });
    const b = create();
    const duplicate = await b.act({ request_id: 'opaque-1', observation_token: 'old', lease, action: click });
    assert.equal(duplicate.duplicate, true);
    assert.equal(fake.calls.filter(([name]) => name === 'click').length, 1);
    const durable = readdirSync(dir).filter(name => name.endsWith('.json') || name.endsWith('.jsonl'))
      .map(name => readFileSync(join(dir, name), 'utf8')).join('\n');
    for (const value of ['private.example', 'secret-value', 'Fixture', 'data:image', 'Continue']) assert.ok(!durable.includes(value));
    const incident = JSON.parse(readFileSync(join(dir, 'incidents.jsonl'), 'utf8').trim().split('\n')[0]);
    assert.equal(incident.component, 'desktop'); assert.equal(incident.evidence_kind, 'observed'); assert.ok(incident.event_id);
  } finally { rmSync(dir, { recursive: true, force: true }); }
});

test('metadata lock contention never steals a lock', () => {
  const dir = mkdtempSync(join(tmpdir(), 'xyflow-desktop-lock-'));
  try {
    const store = createFileCoordination(dir); mkdirSync(join(dir, 'coordination.lock'));
    assert.throws(() => store.transact(() => null), { code: 'STORE_BUSY' });
  } finally { rmSync(dir, { recursive: true, force: true }); }
});

test('file coordination works when hosted runtime has no global process', () => {
  const dir = mkdtempSync(join(tmpdir(), 'xyflow-desktop-no-global-process-'));
  const descriptor = Object.getOwnPropertyDescriptor(globalThis, 'process');
  try {
    delete globalThis.process;
    const store = createFileCoordination(dir);
    assert.equal(store.transact(state => { state.fence++; return state.fence; }), 1);
  } finally {
    Object.defineProperty(globalThis, 'process', descriptor);
    rmSync(dir, { recursive: true, force: true });
  }
});

test('missing lock-owner cleanup does not mask original metadata failure', () => {
  const dir = mkdtempSync(join(tmpdir(), 'xyflow-desktop-cleanup-evidence-'));
  const original = Object.assign(new Error('original fixture failure'), { code: 'ORIGINAL_METADATA_FAILURE' });
  try {
    const store = createFileCoordination(dir);
    assert.throws(() => store.transact(() => {
      unlinkSync(join(dir, 'coordination.lock', 'owner.json'));
      throw original;
    }), error => error === original);
    assert.equal(store.transact(state => state.fence), 0);
  } finally { rmSync(dir, { recursive: true, force: true }); }
});

test('diagnostic sink failure is reported once, does not prevent recovery', async () => {
  const h = harness({ incidentSink: () => { throw new Error('sink unavailable'); }, input: () => { throw new Error('cached screenshot missing'); } });
  const s = await h.ready(); const result = await sent(h, s);
  assert.ok(result.observation);
  assert.deepEqual(h.api.status().warnings, ['INCIDENT_SINK_UNAVAILABLE']);
});

test('public lease and argument failures are recorded once without masking original errors', async () => {
  const h = harness(); const s = await h.ready();
  assert.throws(() => h.api.acquire(), { code: 'DESKTOP_BUSY' });
  assert.throws(() => h.api.selectWindow({ id: 9999 }), { code: 'WINDOW_SELECTION_NOT_UNIQUE' });
  await assert.rejects(h.api.observe({ window: { id: 7, app: 'fixture.exe' }, lease: s.lease }), { code: 'FRESH_RETURNED_WINDOW_REQUIRED' });
  await assert.rejects(sent(h, s, 'invalid-shape', { ...click, extra: true }), { code: 'UNKNOWN_ACTION_FIELD' });
  for (const code of ['DESKTOP_BUSY', 'WINDOW_SELECTION_NOT_UNIQUE', 'FRESH_RETURNED_WINDOW_REQUIRED', 'UNKNOWN_ACTION_FIELD']) {
    assert.equal(h.api.listIncidents().filter(event => event.code === code).length, 1, code);
  }
});

test('internal capture errors do not duplicate on public exception propagation', async () => {
  const h = harness({ capture: () => { throw new Error('window closed'); } });
  await assert.rejects(h.ready());
  assert.equal(h.api.listIncidents().filter(event => event.code === 'STALE_WINDOW').length, 1);
});

test('classifier keeps stale cache distinct from enforced URL verification policy stop', () => {
  assert.equal(classifyFailure(new Error('screenshot expired in cache')).terminal, false);
  assert.equal(classifyFailure(new Error('could not determine current browser URL to enforce policy')).terminal, true);
});

test('unclassified input error preserves bounded ephemeral runtime detail without durable leakage', async () => {
  const native = Object.assign(new Error('Native selector focus failed: private-marker-7751'), { name: 'NativeInputError', code: 'NATIVE_FOCUS_77' });
  const h = harness({ input: () => { throw native; } }); const s = await h.ready(); const result = await sent(h, s);
  assert.equal(result.receipt.error_code, 'UNKNOWN_FAILURE');
  assert.equal(result.diagnostics[0].stage, 'input');
  assert.deepEqual(result.diagnostics[0].error, { name: native.name, code: native.code, message: native.message });
  assert.equal(result.diagnostics[0].persisted, false);
  assert.ok(result.observation);
  assert.ok(!JSON.stringify(h.store.snapshot()).includes('private-marker-7751'));
  assert.ok(!JSON.stringify(h.api.listIncidents()).includes('private-marker-7751'));
  const duplicate = await sent(h, s);
  assert.deepEqual(duplicate.diagnostics, result.diagnostics);
  assert.equal(inputs(h).length, 1);
});

test('verification capture error remains inspectable after acknowledged input', async () => {
  const native = Object.assign(new Error('Native capture could not bind fixture surface'), { name: 'NativeCaptureError', code: 'CAPTURE_BIND_77' });
  const h = harness({ capture: (arg, generation) => {
    if (generation > 1) throw native;
    return { window: arg.window, screenshots: [], accessibility: { tree: '1 button Continue' } };
  } });
  const s = await h.ready(); const result = await sent(h, s);
  assert.equal(result.receipt.state, 'input_acknowledged');
  assert.equal(result.verification, 'fresh_capture_required');
  assert.equal(result.diagnostics[0].stage, 'post_input_capture');
  assert.equal(result.diagnostics[0].error.message, native.message);
  assert.equal(inputs(h).length, 1);
});

test('ephemeral diagnostics are bounded and do not soften a mandatory runtime stop', async () => {
  const h = harness({ input: () => { throw Object.assign(new Error('policy stop ' + 'x'.repeat(5000)), { code: 'POLICY_STOP' }); } });
  const s = await h.ready(); const result = await sent(h, s);
  assert.equal(result.terminal, 'POLICY_STOP');
  assert.equal(result.diagnostics[0].error.message.length, 2048);
  assert.equal(result.diagnostics[0].truncated, true);
  const count = h.calls.length;
  await assert.rejects(h.api.inventory(), { code: 'POLICY_STOP' });
  assert.equal(h.calls.length, count);
});

test('late failed input retains ephemeral diagnostics on duplicate receipt response without replay', async () => {
  let rejectInput;
  const h = harness({ actionTimeoutMs: 2, input: () => new Promise((resolve, reject) => { rejectInput = reject; }) });
  const s = await h.ready(); const first = await sent(h, s);
  assert.deepEqual(first.diagnostics, []);
  rejectInput(Object.assign(new Error('Late native focus error'), { code: 'UNCLASSIFIED_NATIVE_88' }));
  await new Promise(resolve => setImmediate(resolve));
  const duplicate = await sent(h, s);
  assert.equal(duplicate.duplicate, true);
  assert.equal(duplicate.diagnostics[0].error.message, 'Late native focus error');
  assert.equal(inputs(h).length, 1);
});

test('actual filesystem receipts and incident JSONL never retain ephemeral raw diagnostics', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'xyflow-desktop-ephemeral-diagnostic-'));
  try {
    const fake = fakeSky({ input: () => { throw new Error('private-ephemeral-marker-9914'); } });
    const api = createDesktopRecovery({ sky: fake.sky, stateDir: dir, actor: 'diagnostic-fixture' });
    const lease = api.acquire(); await api.inventory();
    const observation = await api.observe({ window: api.selectWindow({ id: 7 }), lease });
    const result = await api.act({ request_id: 'diagnostic-1', lease, observation_token: observation.token, action: click });
    assert.equal(result.diagnostics[0].error.message, 'private-ephemeral-marker-9914');
    for (const name of readdirSync(dir)) {
      assert.ok(!readFileSync(join(dir, name), 'utf8').includes('private-ephemeral-marker-9914'));
    }
  } finally { rmSync(dir, { recursive: true, force: true }); }
});
