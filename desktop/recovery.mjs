/** Supported @oai/sky recovery wrapper. No native input implementation or helper protocol.
 * State observations remain ephemeral; the coordination file contains nonsecret receipts.
 * All participants must use the same stateDir for the cooperative desktop lease to work.
 */
import { randomUUID, createHash } from 'node:crypto';
import { mkdirSync, readFileSync, writeFileSync, openSync, closeSync, fsyncSync,
  renameSync, unlinkSync, rmdirSync, appendFileSync } from 'node:fs';
import { join } from 'node:path';

export const VERSION = '0.4.0';
const ID = /^[A-Za-z0-9][A-Za-z0-9._:-]{0,95}$/;
const clone = value => structuredClone(value);
const digest = value => createHash('sha256').update(String(value)).digest('hex');
const initial = () => ({ schema: 1, fence: 0, lease: null, blocker: null, receipts: {} });
const terminalCodes = new Set(['POLICY_STOP', 'ACCESS_DENIED', 'USER_STOPPED', 'DESKTOP_LOCKED']);
const suggestion = {
  STALE_CACHE: 'FRESH_CAPTURE_THEN_ALTERNATE_SELECTOR',
  STALE_WINDOW: 'RELIST_AND_SELECT_CURRENT_WINDOW',
  NON_TARGET_WINDOW: 'ACTIVATE_EXACT_WINDOW_THEN_REOBSERVE',
  TIMEOUT: 'RECONCILE_BEFORE_ANY_REPEAT',
  TRANSPORT_FAILURE: 'REOBSERVE_SUPPORTED_RUNTIME',
};

export class RecoveryError extends Error {
  constructor(code, message = code) { super(message); this.name = 'RecoveryError'; this.code = code; }
}
const fail = (code, message) => { throw new RecoveryError(code, message); };
function checkId(value, label) {
  if (typeof value !== 'string' || !ID.test(value)) fail('INVALID_ID', `Invalid ${label}; use an opaque nonsecret ID.`);
  return value;
}
function finite(value, label) {
  if (!Number.isFinite(value)) fail('INVALID_SELECTOR', `${label} must be finite.`);
  return value;
}
function sameWindow(a, b) { return a?.id === b?.id && a?.app === b?.app; }
function windowIdentity(window) { return digest(`${window.app}\n${window.id}`); }
function ephemeralDiagnostic(error, stage) {
  let truncated = false;
  const bounded = (value, maximum, fallback) => {
    const text = typeof value === 'string' ? value : typeof value === 'number' ? String(value) : fallback;
    if (text.length > maximum) truncated = true;
    return text.slice(0, maximum);
  };
  // Original runtime details are for this caller's immediate inspection only. They
  // are never passed to the durable receipt, incident log, or feedback sink.
  const detail = {
    name: bounded(error?.name, 128, 'Error'),
    code: bounded(error?.code, 128, ''),
    message: bounded(error?.message ?? (typeof error === 'string' ? error : undefined), 2048,
      'Runtime rejected without a string error message.'),
  };
  return { stage, source: 'native_runtime', normalized_code: classifyFailure(error).code,
    error: detail, truncated, persisted: false };
}
function intentDigest(action) {
  const fields = ['kind', 'purpose', 'key', 'element_index', 'screenshotId', 'coordinate_space',
    'x', 'y', 'from_x', 'from_y', 'to_x', 'to_y', 'scrollX', 'scrollY', 'mouse_button'];
  return digest(JSON.stringify(Object.fromEntries(fields.filter(key => action?.[key] !== undefined).map(key => [key, action[key]]))));
}
function actionShape(action) {
  const perKind = {
    click: ['element_index', 'element_evidence', 'screenshotId', 'coordinate_space', 'x', 'y', 'mouse_button'],
    press_key: ['key'], scroll: ['screenshotId', 'coordinate_space', 'x', 'y', 'scrollX', 'scrollY'],
    drag: ['screenshotId', 'coordinate_space', 'from_x', 'from_y', 'to_x', 'to_y'],
  };
  if (!action || typeof action !== 'object' || !Object.hasOwn(perKind, action.kind)) fail('UNSUPPORTED_ACTION');
  const allowed = new Set(['kind', 'purpose', ...perKind[action.kind]]);
  if (Object.keys(action).some(key => !allowed.has(key))) fail('UNKNOWN_ACTION_FIELD');
  if (action.kind === 'click') {
    const element = action.element_index !== undefined;
    if (element && ['screenshotId', 'coordinate_space', 'x', 'y'].some(key => action[key] !== undefined)) fail('MIXED_SELECTORS');
    if (!element && action.element_evidence !== undefined) fail('MIXED_SELECTORS');
  }
}
function observedIndex(line) {
  // Known labelled tree formats only. Unknown formats require screenshot selection;
  // never accept an arbitrary integer merely because an accessibility tree exists.
  const bracketed = line.match(/^\s*(?:[-*]\s*)?\[(\d+)\]/);
  const labelled = line.match(/^\s*(?:[-*]\s*)?(\d+)(?:[:.)]|\s+(?:button|text|edit|pane|checkbox|check box|radio|link|combobox|combo box|list|listitem|list item|tab|menu|menuitem|menu item|tree|treeitem|tree item|window|group|custom|image|slider|scrollbar|scroll bar|document|table|cell|row|hyperlink)\b)/i);
  return bracketed || labelled ? Number((bracketed || labelled)[1]) : null;
}
function supportedKey(key) {
  if (typeof key !== 'string' || key.length < 1 || key.length > 80) return false;
  const parts = key.split('+').map(part => part.trim());
  const modifier = /^(?:Control(?:_[LR])?|Ctrl|Alt(?:_[LR])?|Shift(?:_[LR])?)$/i;
  const ordinary = /^(?:[a-z0-9]|Return|Enter|Escape|Esc|Tab|space|BackSpace|Delete|Insert|Home|End|Prior|Next|Page_Up|Page_Down|PageUp|PageDown|Left|Right|Up|Down|F(?:[1-9]|1[0-9]|2[0-4])|KP_[0-9]|KP_(?:Add|Subtract|Multiply|Divide|Decimal|Enter)|Numpad_[0-9]|Numpad_(?:Add|Subtract|Multiply|Divide|Decimal|Enter)|period|greater|less|comma|slash|question|semicolon|colon|apostrophe|quotedbl|bracketleft|bracketright|minus|equal|backslash|grave)$/i;
  return parts.length <= 4 && parts.filter(part => !modifier.test(part)).length === 1
    && parts.slice(0, -1).every(part => modifier.test(part)) && ordinary.test(parts.at(-1))
    && new Set(parts.map(part => part.toLowerCase())).size === parts.length;
}

/** Classifies tool errors, never page text or screenshot content. Raw errors are not persisted. */
export function classifyFailure(error) {
  const code = String(error?.code ?? '').toUpperCase();
  const text = String(error?.message ?? error ?? '');
  if (/POLICY|SAFETY_STOP|ENFORCED_STOP/.test(code) || /stopped for this turn|enforce policy|policy (?:denial|denied|stop)|safety (?:stop|barrier)/i.test(text))
    return { code: 'POLICY_STOP', terminal: true };
  if (/USER_STOPPED|TURN_ENDED/.test(code) || /user stopped Computer Use|Computer Use.*turn ended/i.test(text))
    return { code: 'USER_STOPPED', terminal: true };
  if (/ACCESS_DENIED|E_ACCESSDENIED|PERMISSION_DENIED/.test(code) || /access (?:is )?denied|permission denied/i.test(text))
    return { code: 'ACCESS_DENIED', terminal: true };
  if (/DESKTOP_LOCKED/.test(code) || /desktop (?:is )?locked/i.test(text))
    return { code: 'DESKTOP_LOCKED', terminal: true };
  if (/cached app state|cached.*screenshot|screenshot.*(?:expired|cache)|element.*not available/i.test(text))
    return { code: 'STALE_CACHE', terminal: false };
  if (/non-target window|point.*other window/i.test(text)) return { code: 'NON_TARGET_WINDOW', terminal: false };
  if (/STALE_WINDOW|WINDOW_MISSING/.test(code) || /stale handle|window.*(?:closed|not found|does not exist)|invalid window/i.test(text))
    return { code: 'STALE_WINDOW', terminal: false };
  if (/TIMEOUT|ETIMEDOUT|DEADLINE/.test(code) || /timed? out|timeout|deadline/i.test(text))
    return { code: 'TIMEOUT', terminal: false };
  if (/TRANSPORT|ECONN|EPIPE/.test(code) || /transport|connection.*(?:closed|lost)|pipe.*broken/i.test(text))
    return { code: 'TRANSPORT_FAILURE', terminal: false };
  return { code: error instanceof RecoveryError ? error.code : 'UNKNOWN_FAILURE', terminal: false };
}

/** Fixture coordination only; use createFileCoordination for independent live clients. */
export function createMemoryCoordination() {
  let state = initial();
  return {
    transact(fn) { const draft = clone(state); const result = fn(draft); state = draft; return clone(result); },
    snapshot() { return clone(state); },
  };
}

/** Short synchronous metadata transactions; never hold a filesystem lock across a sky call.
 * A stranded metadata lock is NOT auto-stolen: inspect its owner after a crash. The durable
 * pending-input fence remains separate from this lock and survives the issuing process.
 */
export function createFileCoordination(stateDir) {
  if (typeof stateDir !== 'string' || !stateDir) fail('INVALID_STATE_DIR');
  mkdirSync(stateDir, { recursive: true });
  const lock = join(stateDir, 'coordination.lock');
  const path = join(stateDir, 'coordination.json');
  const ownerInstance = randomUUID();
  const read = () => {
    try {
      const state = JSON.parse(readFileSync(path, 'utf8'));
      if (state.schema !== 1 || !state.receipts || typeof state.fence !== 'number') fail('STORE_CORRUPT');
      return state;
    } catch (e) { if (e.code === 'ENOENT') return initial(); throw e; }
  };
  return {
    stateDir,
    snapshot: () => clone(read()),
    transact(fn) {
      try { mkdirSync(lock); } catch (e) { if (e.code === 'EEXIST') fail('STORE_BUSY'); throw e; }
      let temporary, primaryError;
      try {
        writeFileSync(join(lock, 'owner.json'), JSON.stringify({ owner_instance: ownerInstance, at: Date.now() }), { flag: 'wx' });
        const state = read();
        const result = fn(state);
        temporary = join(stateDir, `coordination-${randomUUID()}.tmp`);
        const fd = openSync(temporary, 'wx', 0o600);
        try { writeFileSync(fd, JSON.stringify(state)); fsyncSync(fd); } finally { closeSync(fd); }
        renameSync(temporary, path);
        temporary = null;
        return clone(result);
      } catch (e) {
        primaryError = e;
        throw e;
      } finally {
        if (temporary) { try { unlinkSync(temporary); } catch {} }
        // Do not replace a useful write/read exception with cleanup ENOENT. Hosted
        // node_repl intentionally exposes no process/PID dependency here.
        let cleanupError;
        try { unlinkSync(join(lock, 'owner.json')); } catch (e) { if (e.code !== 'ENOENT') cleanupError = e; }
        try { rmdirSync(lock); } catch (e) { cleanupError ??= e; }
        if (!primaryError && cleanupError) throw cleanupError;
      }
    },
  };
}

/** Converts an observed crop point into documented window-relative sky coordinates.
 * The caller must visually identify the full-window screenshot; never infer it from size,
 * z-order, monitor number, or title. Both screenshots must come from the SAME observation.
 */
export function pointFromScreenshot(observation, { screenshotId, windowScreenshotId, x, y }) {
  const crop = observation?.screenshots?.find(s => s.id === screenshotId);
  const frame = observation?.screenshots?.find(s => s.id === windowScreenshotId);
  if (!crop || !frame) fail('SCREENSHOT_MISMATCH');
  for (const shot of [crop, frame]) {
    if (![shot.width, shot.height, shot.originX, shot.originY].every(Number.isFinite) || shot.width <= 0 || shot.height <= 0)
      fail('SCREENSHOT_GEOMETRY_MISSING');
  }
  finite(x, 'x'); finite(y, 'y');
  if (x < 0 || y < 0 || x >= crop.width || y >= crop.height) fail('POINT_OUTSIDE_SCREENSHOT');
  const translated = { x: crop.originX + x - frame.originX, y: crop.originY + y - frame.originY };
  if (translated.x < 0 || translated.y < 0 || translated.x >= frame.width || translated.y >= frame.height)
    fail('POINT_OUTSIDE_TARGET_WINDOW', 'Relist and bind the separate modal window.');
  return { screenshotId: frame.id, coordinate_space: 'window', ...translated };
}

export function createDesktopRecovery({ sky, stateDir, coordination, actor = randomUUID(),
  now = Date.now, observationTtlMs = 15000, actionTimeoutMs = 15000, incidentSink,
  wait = ms => new Promise(resolve => setTimeout(resolve, ms)),
} = {}) {
  if (!sky?.list_windows || !sky?.get_window_state || !sky?.get_window) fail('SKY_REQUIRED');
  checkId(actor, 'actor');
  if (!Number.isInteger(observationTtlMs) || observationTtlMs < 1000 || observationTtlMs > 60000) fail('INVALID_OBSERVATION_TTL');
  if (!Number.isInteger(actionTimeoutMs) || actionTimeoutMs < 1 || actionTimeoutMs > 60000) fail('INVALID_ACTION_TIMEOUT');
  const store = coordination ?? createFileCoordination(stateDir);
  const logPath = stateDir ? join(stateDir, 'incidents.jsonl') : null;
  let latestInventory = [], inventoryAt = 0, latestObservation = null, stopped = null;
  const observations = new Map(), incidents = [], warnings = new Set();
  const ephemeralDiagnostics = new Map();
  const rememberDiagnostic = (request_id, stage, error) => {
    const entries = ephemeralDiagnostics.get(request_id) ?? [];
    entries.push(ephemeralDiagnostic(error, stage));
    ephemeralDiagnostics.set(request_id, entries.slice(-4));
    while (ephemeralDiagnostics.size > 64) ephemeralDiagnostics.delete(ephemeralDiagnostics.keys().next().value);
  };
  const diagnosticsFor = request_id => clone(ephemeralDiagnostics.get(request_id) ?? []);
  const loggedErrors = new WeakSet();
  const trackable = value => value !== null && (typeof value === 'object' || typeof value === 'function');
  const fault = (stage, error, fields = {}) => {
    const classified = classifyFailure(error);
    if (classified.terminal) stopped = classified.code;
    if (!trackable(error) || !loggedErrors.has(error)) incident(stage, classified.code, fields);
    if (trackable(error)) loggedErrors.add(error);
    return classified;
  };
  const incident = (stage, code, { request_id, action, recovery } = {}) => {
    const entry = { schema: 1, event_id: randomUUID(), component: 'desktop', version: VERSION,
      at: new Date(now()).toISOString(), stage, code, evidence_kind: 'observed' };
    if (request_id) entry.request_id = request_id;
    if (action) entry.action = action;
    if (recovery) entry.recovery = recovery;
    if (suggestion[code]) entry.suggestion_code = suggestion[code];
    incidents.push(entry);
    if (incidents.length > 1000) incidents.shift();
    try { if (logPath) appendFileSync(logPath, `${JSON.stringify(entry)}\n`, { mode: 0o600 }); }
    catch { warnings.add('INCIDENT_LOG_UNAVAILABLE'); }
    try { Promise.resolve(incidentSink?.(clone(entry))).catch(() => warnings.add('INCIDENT_SINK_UNAVAILABLE')); }
    catch { warnings.add('INCIDENT_SINK_UNAVAILABLE'); }
  };
  const alive = () => { if (stopped) fail(stopped, 'Supported runtime stopped. No further control calls in this operation.'); };
  const validateLease = (state, lease) => {
    if (!lease || state.lease?.actor !== actor || state.lease?.token !== lease.token || state.lease?.fence !== lease.fence)
      fail('LEASE_FENCED');
    if (state.lease.expires_at <= now()) fail('LEASE_EXPIRED');
  };
  const requireLease = lease => store.transact(state => { validateLease(state, lease); return state.lease; });
  const invalidate = () => { latestObservation = null; observations.clear(); };
  const readReceipt = request_id => { checkId(request_id, 'request_id'); return clone(store.snapshot().receipts[request_id] ?? null); };
  const publicObservation = record => ({ token: record.token, captured_at: record.captured_at,
    expires_at: record.expires_at, window: clone(record.state.window),
    screenshots: record.state.screenshots.map(({ id, width, height, originX, originY, zIndex }) => ({ id, width, height, originX, originY, zIndex })),
    accessibility: clone(record.state.accessibility),
  });
  const capture = async (window, lease, stage = 'observe') => {
    alive(); requireLease(lease); invalidate();
    try {
      const before = store.snapshot();
      const settledBeforeCapture = before.blocker && before.receipts[before.blocker]?.call_settled ? before.blocker : null;
      const state = await sky.get_window_state({ window, include_screenshot: true, include_text: true });
      requireLease(lease);
      if (!sameWindow(window, state?.window)) fail('WINDOW_IDENTITY_CHANGED');
      const record = { token: randomUUID(), captured_at: now(), expires_at: now() + observationTtlMs,
        settled_before_capture: settledBeforeCapture, state };
      latestObservation = record.token; observations.set(record.token, record);
      return publicObservation(record);
    } catch (e) { fault(stage, e); throw e; }
  };
  const consume = (token, lease) => {
    alive(); requireLease(lease);
    const observation = observations.get(token);
    if (!observation || token !== latestObservation) fail('STALE_OBSERVATION');
    if (observation.expires_at <= now()) { invalidate(); fail('OBSERVATION_EXPIRED'); }
    return observation;
  };
  function actionInput(record, action) {
    actionShape(action);
    if (!['ordinary', 'authorized_cancel', 'authorized_browser_allow'].includes(action.purpose)) fail('ACTION_PURPOSE_REQUIRED');
    const input = { window: record.state.window };
    if (action.kind === 'press_key') {
      if (!supportedKey(action.key)) fail('UNSUPPORTED_KEY');
      input.key = action.key;
      return input;
    }
    if (action.kind === 'click' && action.element_index !== undefined) {
      if (!record.state.accessibility || !Number.isInteger(action.element_index) || action.element_index < 0) fail('INVALID_ELEMENT');
      if (typeof action.element_evidence !== 'string' || !record.state.accessibility.tree?.split(/\r?\n/).some(line => line.trim() === action.element_evidence.trim()))
        fail('ELEMENT_NOT_OBSERVED');
      if (observedIndex(action.element_evidence) !== action.element_index) fail('ELEMENT_INDEX_NOT_OBSERVED');
      input.element_index = action.element_index;
    } else {
      const shot = record.state.screenshots?.find(s => s.id === action.screenshotId);
      if (!shot) fail('SCREENSHOT_MISMATCH');
      if (action.coordinate_space !== 'window') fail('COORDINATE_SPACE_REQUIRED');
      const point = (x, y) => {
        finite(x, 'x'); finite(y, 'y');
        if (!(shot.width > 0 && shot.height > 0)) fail('SCREENSHOT_GEOMETRY_MISSING');
        if (x < 0 || y < 0 || x >= shot.width || y >= shot.height) fail('POINT_OUTSIDE_SCREENSHOT');
      };
      input.screenshotId = shot.id;
      if (action.kind === 'drag') {
        point(action.from_x, action.from_y); point(action.to_x, action.to_y);
        Object.assign(input, { from_x: action.from_x, from_y: action.from_y, to_x: action.to_x, to_y: action.to_y });
      } else {
        point(action.x, action.y); Object.assign(input, { x: action.x, y: action.y });
      }
    }
    if (action.kind === 'click') {
      input.click_count = 1;
      if (action.mouse_button !== undefined) {
        if (!['left', 'right', 'middle'].includes(action.mouse_button)) fail('INVALID_BUTTON');
        input.mouse_button = action.mouse_button;
      }
    }
    if (action.kind === 'scroll') {
      input.scrollX = finite(action.scrollX, 'scrollX'); input.scrollY = finite(action.scrollY, 'scrollY');
      if (Math.abs(input.scrollX) > 5000 || Math.abs(input.scrollY) > 5000) fail('SCROLL_TOO_LARGE');
    }
    return input;
  }

  const api = {
    actor,
    status() {
      const shared = store.snapshot();
      return { version: VERSION, stopped, warnings: [...warnings], latest_observation: latestObservation,
        desktop_lease: shared.lease ? { actor: shared.lease.actor, fence: shared.lease.fence, expires_at: shared.lease.expires_at } : null,
        unresolved_request: shared.blocker, cooperative_only: true, native_runtime: '@oai/sky',
        recovery_limit: shared.blocker && !shared.receipts[shared.blocker]?.call_settled ? 'UNPROVEN_NATIVE_SETTLEMENT' : null,
        persistent_coordination: Boolean(store.stateDir) };
    },
    listIncidents() { return clone(incidents); },
    receipt: readReceipt,
    acquire({ ttl_ms = 60000 } = {}) {
      alive();
      if (!Number.isInteger(ttl_ms) || ttl_ms < 1000 || ttl_ms > 120000) fail('INVALID_LEASE_TTL');
      return store.transact(state => {
        if (state.blocker) fail('UNRECONCILED_INPUT');
        if (state.lease && state.lease.expires_at > now()) fail('DESKTOP_BUSY');
        state.lease = { actor, token: randomUUID(), fence: ++state.fence, expires_at: now() + ttl_ms };
        return state.lease;
      });
    },
    renew(lease, { ttl_ms = 60000 } = {}) {
      alive();
      if (!Number.isInteger(ttl_ms) || ttl_ms < 1000 || ttl_ms > 120000) fail('INVALID_LEASE_TTL');
      return store.transact(state => { validateLease(state, lease); state.lease.expires_at = now() + ttl_ms; return state.lease; });
    },
    recoverLease(lease, { ttl_ms = 60000 } = {}) {
      alive();
      if (!Number.isInteger(ttl_ms) || ttl_ms < 1000 || ttl_ms > 120000) fail('INVALID_LEASE_TTL');
      return store.transact(state => {
        if (!lease || state.lease?.actor !== actor || state.lease?.token !== lease.token || state.lease?.fence !== lease.fence)
          fail('LEASE_FENCED');
        if (!state.blocker || state.receipts[state.blocker]?.actor !== actor) fail('NO_OWN_PENDING_RECOVERY');
        // Recovery only extends the same fenced lease for observation/reconciliation.
        // It does not settle, clear, or replay the pending input.
        state.lease.expires_at = now() + ttl_ms;
        return state.lease;
      });
    },
    release(lease) {
      return store.transact(state => {
        validateLease(state, lease);
        if (state.blocker) fail('UNRECONCILED_INPUT');
        state.lease = null; invalidate(); return { released: true };
      });
    },
    async inventory() {
      alive(); invalidate();
      for (let attempt = 0; attempt < 2; attempt++) {
        try {
          latestInventory = await sky.list_windows(); inventoryAt = now();
          if (attempt) incident('inventory', 'RECOVERED', { recovery: 'LIGHTWEIGHT_RETRY' });
          return latestInventory;
        } catch (e) {
          const classification = fault('inventory', e);
          if (classification.code !== 'TIMEOUT' || attempt === 1) throw e;
          if (trackable(e)) loggedErrors.delete(e);
          await wait(2000); alive();
        }
      }
    },
    selectWindow({ id, app } = {}) {
      alive();
      if (now() - inventoryAt > observationTtlMs) fail('INVENTORY_EXPIRED');
      const candidates = latestInventory.filter(w => (id === undefined || w.id === id) && (app === undefined || w.app === app));
      if (candidates.length !== 1) fail('WINDOW_SELECTION_NOT_UNIQUE');
      return candidates[0];
    },
    async observe({ window, lease, activate = false }) {
      alive(); requireLease(lease); invalidate();
      if (!latestInventory.includes(window) || now() - inventoryAt > observationTtlMs) fail('FRESH_RETURNED_WINDOW_REQUIRED');
      try {
        const current = await sky.get_window({ id: window.id, app: window.app });
        if (!sameWindow(current, window)) fail('WINDOW_IDENTITY_CHANGED');
        if (activate) { requireLease(lease); await sky.activate_window({ window: current }); }
        return await capture(current, lease);
      } catch (e) { fault('bind_window', e); throw e; }
    },
    async act({ request_id, observation_token, lease, action }) {
      alive(); checkId(request_id, 'request_id');
      actionShape(action);
      // Duplicate check is deliberately before observation validation. Never replay even
      // after an application restart, another observation, or an alternate selector.
      const prior = readReceipt(request_id);
      if (prior) {
        if (prior.actor !== actor) fail('RECEIPT_OWNER_MISMATCH');
        if (prior.intent_digest !== intentDigest(action)) fail('REQUEST_CONFLICT');
        return { replayed: false, duplicate: true, receipt: prior, diagnostics: diagnosticsFor(request_id) };
      }
      let record, input;
      try { record = consume(observation_token, lease); input = actionInput(record, action); }
      catch (e) { fault('preflight', e, { request_id }); throw e; }
      const actionFingerprint = digest(JSON.stringify({ kind: action.kind, purpose: action.purpose,
        target: windowIdentity(record.state.window), selector: action }));
      store.transact(state => {
        validateLease(state, lease);
        if (state.blocker) fail('UNRECONCILED_INPUT');
        if (state.receipts[request_id]) fail('DUPLICATE_REQUEST');
        state.receipts[request_id] = { request_id, actor, action: action.kind, fingerprint: actionFingerprint,
          intent_digest: intentDigest(action),
          target_digest: windowIdentity(record.state.window), started_at: now(), state: 'dispatching', call_settled: false };
        state.blocker = request_id;
      });
      invalidate();
      let timer;
      const settled = Promise.resolve().then(() => sky[action.kind](input)).then(
        () => ({ ok: true }), error => ({ ok: false, error }),
      );
      const updateSettled = async result => {
        if (!result.ok) {
          rememberDiagnostic(request_id, 'input', result.error);
          fault('input', result.error, { request_id, action: action.kind });
          if (trackable(result.error)) loggedErrors.delete(result.error);
        }
        for (let attempt = 0; attempt < 4; attempt++) {
          try {
            store.transact(state => {
              const receipt = state.receipts[request_id];
              receipt.call_settled = true;
              receipt.state = result.ok ? 'input_acknowledged' : 'unknown';
              receipt.error_code = result.ok ? null : classifyFailure(result.error).code;
              receipt.settled_at = now();
            });
            break;
          } catch (e) {
            if (e.code === 'STORE_BUSY' && attempt < 3) { await wait(10 * 2 ** attempt); continue; }
            warnings.add('RECEIPT_UPDATE_FAILED'); break;
          }
        }
        return result;
      };
      const tracked = settled.then(updateSettled);
      const result = await Promise.race([tracked, new Promise(resolve => {
        timer = setTimeout(() => resolve({ timed_out: true }), actionTimeoutMs);
      })]);
      clearTimeout(timer);
      if (result.timed_out) {
        incident('input', 'TIMEOUT', { request_id, action: action.kind });
        store.transact(state => { const r = state.receipts[request_id]; if (!r.call_settled) { r.state = 'unknown'; r.error_code = 'TIMEOUT'; } });
        return { duplicate: false, receipt: readReceipt(request_id), diagnostics: diagnosticsFor(request_id), verification: 'pending_call_must_settle' };
      }
      if (stopped) return { duplicate: false, receipt: readReceipt(request_id), diagnostics: diagnosticsFor(request_id), terminal: stopped };
      try {
        const observation = await capture(record.state.window, lease, 'post_input_capture');
        return { duplicate: false, receipt: readReceipt(request_id), diagnostics: diagnosticsFor(request_id), observation, verification: 'model_must_inspect' };
      } catch (e) {
        rememberDiagnostic(request_id, 'post_input_capture', e);
        if (trackable(e)) loggedErrors.delete(e);
        return { duplicate: false, receipt: readReceipt(request_id), diagnostics: diagnosticsFor(request_id), verification: 'fresh_capture_required', terminal: stopped };
      }
    },
    /** No semantic-success inference: model must inspect the fresh evidence, then attest.
     * Missing UI alone does not prove a send/payment/submission failed. Use unresolved.
     */
    reconcile({ request_id, observation_token, lease, outcome, evidence_code }) {
      alive(); checkId(request_id, 'request_id');
      const record = consume(observation_token, lease);
      if (!['observed_applied', 'observed_not_applied', 'unresolved'].includes(outcome)) fail('INVALID_OUTCOME');
      if (!['EXPECTED_STATE_PRESENT', 'EXPECTED_STATE_ABSENT', 'EXPLICIT_APP_RECEIPT', 'INCONCLUSIVE'].includes(evidence_code)) fail('INVALID_EVIDENCE');
      const compatible = {
        observed_applied: ['EXPECTED_STATE_PRESENT', 'EXPLICIT_APP_RECEIPT'],
        observed_not_applied: ['EXPECTED_STATE_ABSENT', 'EXPLICIT_APP_RECEIPT'],
        unresolved: ['INCONCLUSIVE'],
      };
      if (!compatible[outcome].includes(evidence_code)) fail(evidence_code === 'INCONCLUSIVE' ? 'INCONCLUSIVE_EVIDENCE' : 'CONTRADICTORY_EVIDENCE');
      const result = store.transact(state => {
        validateLease(state, lease);
        const r = state.receipts[request_id];
        if (!r || r.actor !== actor) fail('RECEIPT_OWNER_MISMATCH');
        if (!r.call_settled) fail('INPUT_STILL_PENDING');
        if (record.settled_before_capture !== request_id) fail('EVIDENCE_PREDATES_SETTLEMENT');
        if (record.captured_at < r.settled_at) fail('EVIDENCE_PREDATES_SETTLEMENT');
        if (windowIdentity(record.state.window) !== r.target_digest) fail('EVIDENCE_TARGET_MISMATCH');
        if (r.state.startsWith('observed_')) fail('ALREADY_RECONCILED');
        if (outcome === 'unresolved') return r;
        if (evidence_code === 'INCONCLUSIVE') fail('INCONCLUSIVE_EVIDENCE');
        r.state = outcome; r.evidence_code = evidence_code; r.verified_at = now();
        r.evidence_digest = digest(record.token);
        if (state.blocker === request_id) state.blocker = null;
        return r;
      });
      incident('reconcile', outcome === 'unresolved' ? 'OUTCOME_UNKNOWN' : 'RECONCILED', { request_id, action: result.action, recovery: outcome });
      return result;
    },
  };
  // Report every public-operation failure, including lease and argument preflight.
  // Internal capture/input errors are already reported; preserve their original exception
  // and avoid double reporting as it unwinds through bind/call layers.
  for (const [name, operation] of Object.entries(api)) {
    if (typeof operation !== 'function' || name === 'listIncidents') continue;
    api[name] = (...args) => {
      const report = error => {
        const candidate = args[0]?.request_id;
        const fields = typeof candidate === 'string' && ID.test(candidate) ? { request_id: candidate } : {};
        fault(name, error, fields);
        if (trackable(error)) loggedErrors.delete(error);
        throw error;
      };
      try {
        const result = operation(...args);
        return result && typeof result.then === 'function' ? result.catch(report) : result;
      } catch (error) { return report(error); }
    };
  }
  return api;
}
