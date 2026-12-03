const { test } = require('node:test');
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { inspect } = require('node:util');
const { runInNewContext } = require('node:vm');

let localOrigin;
runInNewContext(readFileSync(require.resolve('../app'), 'utf8'), {
  App({ campusEV }) { localOrigin = campusEV.developmentOrigin; }
});
const schoolOrigin = 'https://charge.school.example/service/charge';

function resumeCredential(subjectNumber, issuance) {
  const claims = {
    subject: subjectNumber.toString(16).padStart(32, '0'),
    exp: 2_000_000_000,
    nonce: issuance.toString(16).padStart(16, '0'),
  };
  return Buffer.from(JSON.stringify(claims)).toString('base64url') + '.' + 'a'.repeat(64);
}

function client(t, overrides = {}, { legacyDemo = false } = {}) {
  const apiPath = require.resolve('../campus-ev/api');
  const previousApp = global.getApp;
  const previousWx = global.wx;
  function reloadApi() {
    delete require.cache[apiPath];
    return require(apiPath);
  }
  t.after(() => {
    global.getApp = previousApp;
    global.wx = previousWx;
    delete require.cache[apiPath];
  });

  const config = { localDemo: true, developmentOrigin: localOrigin, schoolOrigin: '', ...overrides };
  const state = {
    platform: 'devtools',
    envVersion: 'develop',
    appId: 'wx0102030405060708',
    requests: [],
    loginCount: 0,
    storage: new Map(),
    storageAccess: [],
    hideListeners: [],
  };
  const demoSubjects = new Map();
  const app = { campusEV: config, campusPrint: { schoolOrigin: 'https://print.school.example' } };
  global.getApp = () => app;
  global.wx = {
    getAccountInfoSync: () => ({ miniProgram: { appId: state.appId, envVersion: state.envVersion } }),
    getDeviceInfo: () => ({ platform: state.platform }),
    getSystemInfoSync: () => ({ platform: state.platform }),
    onAppHide(callback) { state.hideListeners.push(callback); },
    login(options) {
      state.loginCount++;
      options.success({ code: 'fixture-wechat-code-' + state.loginCount });
    },
    request(options) {
      const url = new URL(options.url);
      const headers = Object.fromEntries(Object.entries(options.header || {}).map(([name, value]) => [name.toLowerCase(), value]));
      const call = { url, method: options.method, body: options.data, headers };
      state.requests.push(call);
      const respond = (data, statusCode = 200) => options.success({ statusCode, data });
      const fail = errMsg => options.fail({ errMsg });
      if (state.intercept?.(call, respond, fail)) return;
      const path = url.pathname.slice(url.pathname.indexOf('/api/'));
      if (path === '/api/mini/demo-session') {
        const persona = call.body.persona;
        const sequence = state.requests.filter(request => request.url.pathname.endsWith('/demo-session')).length;
        const session = { token: `fixture-demo-${persona}-${sequence}`, persona, expiresIn: 900 };
        if (!legacyDemo) {
          const existing = call.body.resumeToken;
          const subject = existing ? demoSubjects.get(existing) : sequence;
          if (!subject) {
            respond({ error: { code: 'invalid_demo_resume', message: '演示身份已失效' } }, 401);
            return;
          }
          session.resumeToken = resumeCredential(subject, sequence);
          demoSubjects.set(session.resumeToken, subject);
        }
        respond(session);
      } else if (path === '/api/mini/wechat-session') {
        respond({ token: `fixture-wechat-session-${state.loginCount}`, persona: 'campus', expiresIn: 900 });
      } else if (path === '/api/stations') {
        respond({ stations: [{ id: 'station-a', name: '演示站', connectors: [{ id: 'gun-a', name: '演示枪', status: 'available' }] }] });
      } else if (path === '/api/quote') {
        respond({ connectorId: url.searchParams.get('connectorId'), persona: 'campus', mode: 'free', payableFen: 0, ruleVersion: 'fixture-free-v1' });
      } else if (path === '/api/orders' && call.method === 'GET') {
        respond({ orders: [] });
      } else if (path === '/api/orders' || path === '/api/orders/order-a' || path === '/api/orders/order-a/stop') {
        respond({ id: 'order-a', connectorId: 'gun-a', status: path.endsWith('/stop') ? 'completed' : 'charging', energyWh: 0, payableFen: 0, ruleVersion: 'fixture-free-v1', createdAt: '2026-12-02T12:00:00+08:00' });
      } else {
        assert.fail(`Unexpected fixture request: ${call.method} ${url.pathname}`);
      }
    },
    getStorageSync(key) {
      state.storageAccess.push(['getStorageSync', key]);
      return state.storage.has(key) ? structuredClone(state.storage.get(key)) : '';
    },
    setStorageSync(key, value) {
      state.storageAccess.push(['setStorageSync', key]);
      state.storage.set(key, structuredClone(value));
    },
    removeStorageSync(key) {
      state.storageAccess.push(['removeStorageSync', key]);
      state.storage.delete(key);
    },
  };
  for (const method of ['getStorage', 'setStorage', 'removeStorage']) {
    global.wx[method] = ({ key }) => state.storageAccess.push([method, key]);
  }
  return { api: reloadApi(), config, state, reloadApi };
}

function deferred() {
  let resolve;
  const promise = new Promise(done => { resolve = done; });
  return { promise, resolve };
}

function pendingRequest(state, pathname) {
  const started = deferred();
  state.intercept = (call, respond) => {
    if (!call.url.pathname.endsWith(pathname)) return false;
    state.intercept = undefined;
    started.resolve(respond);
    return true;
  };
  return started.promise;
}

test('loopback demo is gated by WeChat DevTools and invalid school origins are blocked', async t => {
  const { api, config, state } = client(t);
  assert.equal(api.environment().mode, 'demo');
  state.platform = 'android';
  state.envVersion = 'release';
  assert.equal(api.environment().mode, 'unconfigured');
  await assert.rejects(async () => api.openSession());
  await assert.rejects(async () => api.stations());
  assert.deepEqual(state.requests, []);
  assert.equal(state.loginCount, 0);

  for (const origin of ['http://charge.school.example', 'https://user@charge.school.example', 'https://charge.school.example/base?next=bad', 'https://charge.school.example/base#fragment']) {
    config.schoolOrigin = origin;
    assert.equal(api.environment().mode, 'unconfigured');
  }
  config.schoolOrigin = schoolOrigin;
  assert.equal(api.environment().mode, 'wechat');
  state.platform = 'devtools';
  state.envVersion = 'develop';
  assert.equal(api.environment().mode, 'wechat');
  config.getChargeSession = async () => assert.fail('Incomplete host wiring must never request credentials');
  assert.equal(api.environment().mode, 'unconfigured');
  await assert.rejects(async () => api.openSession());
  delete config.getChargeSession;
  config.schoolOrigin = '';
  config.developmentOrigin = localOrigin.replace('127.0.0.1', '127.0.0.1.example');
  assert.equal(api.environment().mode, 'unconfigured');
  assert.deepEqual(state.requests, []);
});

test('the unconfigured demo address falls back to the host charging origin', async t => {
  const { api, state } = client(t, { developmentOrigin: undefined });
  assert.equal(api.environment().mode, 'demo');
  await api.stations();
  assert.equal(state.requests[0].url.origin, localOrigin);
});

test('a legacy demo server can still switch using its previous unexpired bearer', async t => {
  const { api, state } = client(t, {}, { legacyDemo: true });
  let now = Date.now();
  t.mock.method(Date, 'now', () => now);
  assert.equal(api.accountKey(), '');
  assert.deepEqual(await api.openSession('campus'), { persona: 'campus' });
  const campusAccount = api.accountKey();
  assert.ok(campusAccount);
  assert.ok(!campusAccount.includes('fixture-demo-campus-1'));
  await api.openSession('campus');
  assert.equal(state.requests.length, 1);
  assert.deepEqual(await api.openSession('visitor'), { persona: 'visitor' });
  assert.notEqual(api.accountKey(), campusAccount);
  assert.deepEqual(state.requests.map(call => [call.method, call.url.href, call.body, call.headers.authorization]), [
    ['POST', localOrigin + '/api/mini/demo-session', { persona: 'campus' }, undefined],
    ['POST', localOrigin + '/api/mini/demo-session', { persona: 'visitor' }, 'Bearer fixture-demo-campus-1'],
  ]);
  await api.orders();
  assert.equal(state.requests.at(-1).headers.authorization, 'Bearer fixture-demo-visitor-2');
  now += 901_000;
  await api.openSession('visitor');
  const refreshed = state.requests.filter(call => call.url.pathname === '/api/mini/demo-session').at(-1);
  assert.deepEqual(refreshed.body, { persona: 'visitor' });
  assert.equal(refreshed.headers.authorization, undefined);
  assert.equal(state.requests.filter(call => call.url.pathname === '/api/mini/demo-session').length, 3);
  assert.equal(state.loginCount, 0);
  assert.equal(state.storage.size, 0);
});

test('demo identity resumes after module reload and bearer expiry using only its stored resume credential', async t => {
  const fixture = client(t);
  const { state } = fixture;
  let api = fixture.api;
  let now = Date.now();
  t.mock.method(Date, 'now', () => now);
  assert.equal(api.accountKey(), '');
  assert.deepEqual(await api.openSession('staff'), { persona: 'staff' });
  assert.ok(api.accountKey());
  assert.ok(!api.accountKey().includes(resumeCredential(1, 1)));
  assert.doesNotMatch(api.accountKey(), /fixture-demo-/);
  assert.deepEqual([...state.storage.values()], [{ persona: 'staff', resumeToken: resumeCredential(1, 1) }]);
  await api.openSession('staff');
  assert.equal(state.requests.length, 1);

  api = fixture.reloadApi();
  const resumedAccount = api.accountKey();
  assert.ok(resumedAccount);
  await api.orders();
  assert.equal(api.accountKey(), resumedAccount);
  assert.equal(state.requests.at(-1).headers.authorization, 'Bearer fixture-demo-staff-2');

  now += 901_000;
  assert.equal(api.accountKey(), resumedAccount);
  await api.orders();
  assert.equal(api.accountKey(), resumedAccount);
  assert.equal(state.requests.at(-1).headers.authorization, 'Bearer fixture-demo-staff-3');
  const exchanges = state.requests.filter(call => call.url.pathname === '/api/mini/demo-session');
  assert.deepEqual(exchanges.map(call => call.body), [
    { persona: 'staff' },
    { persona: 'staff', resumeToken: resumeCredential(1, 1) },
    { persona: 'staff', resumeToken: resumeCredential(1, 2) },
  ]);
  assert.ok(exchanges.every(call => call.headers.authorization === undefined));
  assert.deepEqual([...state.storage.values()], [{ persona: 'staff', resumeToken: resumeCredential(1, 3) }]);
});

test('the demo resume store is scoped to both the mini program and its loopback service', async t => {
  const { api, config, state } = client(t);
  const firstAppId = state.appId;
  await api.openSession('staff');

  state.appId = 'wx1112131415161718';
  assert.equal(api.accountKey(), '');
  await api.openSession('visitor');
  assert.deepEqual(state.requests.at(-1).body, { persona: 'visitor' });

  state.appId = firstAppId;
  config.developmentOrigin = 'http://127.0.0.1:9876';
  assert.equal(api.accountKey(), '');
  await api.openSession('campus');
  assert.deepEqual(state.requests.at(-1).body, { persona: 'campus' });
  assert.equal(state.requests.at(-1).url.origin, config.developmentOrigin);

  config.developmentOrigin = localOrigin;
  assert.ok(api.accountKey());
  await api.openSession();
  assert.deepEqual(state.requests.at(-1).body, { persona: 'staff', resumeToken: resumeCredential(1, 1) });
  assert.equal(state.requests.at(-1).url.origin, localOrigin);
  assert.equal(state.storage.size, 3);

  const accessedBeforeSchool = state.storageAccess.length;
  config.schoolOrigin = schoolOrigin;
  await api.openSession();
  await api.orders();
  assert.deepEqual(state.requests.at(-2).body, { code: 'fixture-wechat-code-1' });
  assert.equal(state.requests.at(-1).headers.authorization, 'Bearer fixture-wechat-session-1');
  assert.equal(state.storageAccess.length, accessedBeforeSchool);
  assert.equal(state.storage.size, 3);
});

test('a rejected demo resume clears only its record and waits for an explicit identity selection', async t => {
  const fixture = client(t);
  const { state } = fixture;
  const otherStorage = ['printing-fixture-setting', { paper: 'A4' }];
  state.storage.set(...otherStorage);
  await fixture.api.openSession('staff');
  const api = fixture.reloadApi();
  const oldAccount = api.accountKey();
  assert.ok(oldAccount);
  state.intercept = (call, respond) => {
    assert.deepEqual(call.body, { persona: 'staff', resumeToken: resumeCredential(1, 1) });
    assert.equal(call.headers.authorization, undefined);
    state.intercept = undefined;
    respond({ error: { code: 'invalid_demo_resume', message: '演示身份已失效' } }, 401);
    return true;
  };

  await assert.rejects(api.openSession(), { code: 'DEMO_RESUME_EXPIRED' });
  assert.equal(api.accountKey(), '');
  assert.deepEqual([...state.storage], [otherStorage]);
  assert.match(api.environment().message, /订单/);
  await assert.rejects(api.openSession(), { code: 'DEMO_RESUME_EXPIRED' });
  assert.equal(state.requests.length, 2);

  assert.deepEqual(await api.openSession('staff'), { persona: 'staff' });
  assert.deepEqual(state.requests.at(-1).body, { persona: 'staff' });
  assert.equal(state.requests.at(-1).headers.authorization, undefined);
  assert.notEqual(api.accountKey(), oldAccount);
  assert.equal(api.environment().message, undefined);
  assert.deepEqual([...state.storage.values()], [otherStorage[1], { persona: 'staff', resumeToken: resumeCredential(3, 3) }]);
});

test('a rejected business bearer can be renewed without discarding the demo resume record', async t => {
  const { api, state } = client(t);
  await api.openSession('campus');
  const account = api.accountKey();
  state.intercept = (call, respond) => {
    assert.equal(call.url.pathname, '/api/orders');
    assert.equal(call.headers.authorization, 'Bearer fixture-demo-campus-1');
    state.intercept = undefined;
    respond({ error: { code: 'invalid_mini_session', message: '小程序充电会话已失效' } }, 401);
    return true;
  };
  await assert.rejects(api.orders(), { code: 'invalid_mini_session' });
  assert.equal(api.accountKey(), account);
  assert.deepEqual([...state.storage.values()], [{ persona: 'campus', resumeToken: resumeCredential(1, 1) }]);
  await api.orders();
  assert.deepEqual(state.requests.at(-2).body, { persona: 'campus', resumeToken: resumeCredential(1, 1) });
  assert.equal(state.requests.at(-2).headers.authorization, undefined);
  assert.equal(state.requests.at(-1).headers.authorization, 'Bearer fixture-demo-campus-2');
  assert.equal(api.accountKey(), account);
});

test('demo allows checking the public station list before identity selection', async t => {
  const { api, state } = client(t);
  assert.equal(api.accountKey(), '');
  assert.equal((await api.stations()).stations.length, 1);
  assert.equal(state.requests[0].headers.authorization, undefined);
  await assert.rejects(api.quote('gun-a'), { code: 'SESSION_REQUIRED' });
  await assert.rejects(api.orders(), { code: 'SESSION_REQUIRED' });
  assert.equal(state.requests.length, 1);
});

test('a rejected previous demo bearer is cleared for the next explicit session attempt', async t => {
  const { api, state } = client(t, {}, { legacyDemo: true });
  await api.openSession('campus');
  state.intercept = (call, respond) => {
    assert.equal(call.headers.authorization, 'Bearer fixture-demo-campus-1');
    respond({ error: { code: 'invalid_mini_session', message: '小程序充电会话已失效' } }, 401);
    state.intercept = undefined;
    return true;
  };
  await assert.rejects(api.openSession('visitor'), { code: 'invalid_mini_session' });
  assert.equal(api.accountKey(), '');
  assert.equal(state.requests.length, 2);
  assert.deepEqual(await api.openSession('visitor'), { persona: 'visitor' });
  assert.equal(state.requests.at(-1).headers.authorization, undefined);
});

test('overlapping demo switches keep only the newest persona and share a pending request for the same persona', { timeout: 3000 }, async t => {
  const { api, state } = client(t);
  await api.openSession('campus');
  const pending = pendingRequest(state, '/api/mini/demo-session');
  const firstSwitch = assert.rejects(api.openSession('staff'), error => error.code === 'CONTEXT_CHANGED');
  const respondFirst = await pending;
  const duplicate = assert.rejects(api.openSession('staff'), error => error.code === 'CONTEXT_CHANGED');
  assert.deepEqual(await api.openSession('visitor'), { persona: 'visitor' });
  respondFirst({ token: 'fixture-late-staff', persona: 'staff', expiresIn: 900, resumeToken: resumeCredential(1, 50) });
  await Promise.all([firstSwitch, duplicate]);
  await api.orders();
  const exchanges = state.requests.filter(call => call.url.pathname === '/api/mini/demo-session');
  assert.deepEqual(exchanges.map(call => call.body), [
    { persona: 'campus' },
    { persona: 'staff', resumeToken: resumeCredential(1, 1) },
    { persona: 'visitor', resumeToken: resumeCredential(1, 1) },
  ]);
  assert.ok(exchanges.every(call => call.headers.authorization === undefined));
  assert.equal(state.requests.at(-1).headers.authorization, 'Bearer fixture-demo-visitor-3');
  assert.deepEqual([...state.storage.values()], [{ persona: 'visitor', resumeToken: resumeCredential(1, 3) }]);
});

test('an identity switch cancels a start request while its old demo credential is being renewed', { timeout: 3000 }, async t => {
  const { api, state } = client(t);
  let now = Date.now();
  t.mock.method(Date, 'now', () => now);
  await api.openSession('campus');
  now += 901_000;
  const pending = pendingRequest(state, '/api/mini/demo-session');
  const rejected = assert.rejects(api.start('gun-a', api.newKey()), { code: 'CONTEXT_CHANGED' });
  const respondOld = await pending;
  assert.deepEqual(await api.openSession('staff'), { persona: 'staff' });
  respondOld({ token: 'fixture-late-campus', persona: 'campus', expiresIn: 900, resumeToken: resumeCredential(1, 50) });
  await rejected;
  assert.ok(state.requests.every(call => call.url.pathname === '/api/mini/demo-session'));
  assert.deepEqual([...state.storage.values()], [{ persona: 'staff', resumeToken: resumeCredential(1, 3) }]);
});

test('phone WeChat login exchanges the code on the configured HTTPS prefix, then sends only a bearer to the API', async t => {
  const { api, state } = client(t, { schoolOrigin });
  const diagnostics = [];
  for (const method of ['log', 'info', 'warn', 'error', 'debug']) {
    t.mock.method(console, method, (...values) => diagnostics.push(values));
  }
  state.platform = 'android';
  state.envVersion = 'release';
  await assert.rejects(async () => api.orders(), error => error.code === 'SESSION_REQUIRED');
  assert.deepEqual(state.requests, []);
  assert.equal(state.loginCount, 0);

  assert.deepEqual(await api.openSession(), { persona: 'campus' });
  assert.equal(state.loginCount, 1);
  const [login] = state.requests;
  assert.equal(login.url.href, schoolOrigin + '/api/mini/wechat-session');
  assert.equal(login.method, 'POST');
  assert.deepEqual(login.body, { code: 'fixture-wechat-code-1' });
  assert.equal(login.headers['content-type'], 'application/json');
  assert.equal(login.headers.authorization, undefined);
  await api.stations();
  await api.quote('gun-a');
  await api.orders();
  await api.order('order-a');
  const requests = state.requests.slice(1);
  assert.deepEqual(requests.map(call => [call.method, call.url.href]), [
    ['GET', schoolOrigin + '/api/stations'],
    ['GET', schoolOrigin + '/api/quote?connectorId=gun-a'],
    ['GET', schoolOrigin + '/api/orders'],
    ['GET', schoolOrigin + '/api/orders/order-a'],
  ]);
  assert.ok(requests.every(call => call.headers.authorization === 'Bearer fixture-wechat-session-1'));
  assert.ok(requests.every(call => !JSON.stringify(call.body || {}).includes('fixture-wechat-code-1')));
  assert.deepEqual(state.storageAccess, []);
  assert.doesNotMatch(inspect(diagnostics, { depth: null }), /fixture-wechat-(?:code|session)-1/);
});

test('after the app leaves the foreground, a previous WeChat reply is discarded and login exchanges a fresh code', { timeout: 3000 }, async t => {
  const { api, state } = client(t, { schoolOrigin });
  state.platform = 'android';
  state.envVersion = 'release';
  await api.openSession();
  const previousKey = api.accountKey();
  const pending = pendingRequest(state, '/api/orders');
  const rejected = assert.rejects(api.orders(), error => error.code === 'CONTEXT_CHANGED');
  const respondOld = await pending;
  assert.equal(state.hideListeners.length, 1);
  state.hideListeners[0]();
  respondOld({ orders: [{ id: 'private-previous-session' }] });
  await rejected;
  assert.equal(api.accountKey(), '');
  await assert.rejects(async () => api.orders(), error => error.code === 'SESSION_REQUIRED');
  await api.openSession();
  assert.notEqual(api.accountKey(), previousKey);
  assert.equal(state.hideListeners.length, 1);
  await api.orders();
  assert.equal(state.loginCount, 2);
  assert.equal(state.requests.at(-1).headers.authorization, 'Bearer fixture-wechat-session-2');
});

test('explicit host login calls the host hook and exchanges a credential only after an account is present', async t => {
  let subject = '';
  let hostLoginCalls = 0;
  const exchanged = [];
  const { api, state } = client(t, {
    schoolOrigin,
    getAccountKey: () => subject,
    async getChargeSession(key) {
      exchanged.push(key);
      return { token: 'fixture-host-session', persona: 'staff', expiresIn: 300 };
    },
    async openLogin() {
      if (++hostLoginCalls === 2) subject = 'account-staff';
    },
  });
  await assert.rejects(async () => api.openSession(), error => error.code === 'LOGIN_REQUIRED');
  assert.deepEqual(exchanged, []);
  assert.deepEqual(await api.openSession(), { persona: 'staff' });
  assert.deepEqual(exchanged, ['account-staff']);
  assert.equal(hostLoginCalls, 2);
  assert.equal(state.loginCount, 0);
  assert.deepEqual(state.requests, []);
  await api.orders();
  assert.equal(state.requests.at(-1).headers.authorization, 'Bearer fixture-host-session');
});

test('host mode waits for a school account and drops private responses after an account switch', { timeout: 3000 }, async t => {
  let subject = '';
  const exchanged = [];
  let loginCount = 0;
  const { api, state } = client(t, {
    schoolOrigin,
    getAccountKey: () => subject,
    getChargeSession(key) {
      exchanged.push(key);
      return Promise.resolve({ token: 'fixture-host-' + key, persona: 'staff', expiresIn: 300 });
    },
    openLogin() { loginCount++; },
  });
  state.platform = 'ios';
  state.envVersion = 'release';
  assert.equal(api.environment().mode, 'host');
  await assert.rejects(async () => api.orders());
  assert.deepEqual(state.requests, []);
  assert.deepEqual(exchanged, []);

  subject = 'account-a';
  assert.deepEqual(await api.openSession(), { persona: 'staff' });
  const firstAccount = api.accountKey();
  assert.ok(firstAccount);
  const oldRequest = pendingRequest(state, '/api/orders');
  const oldOrders = api.orders();
  const rejected = assert.rejects(oldOrders, error => error.code === 'CONTEXT_CHANGED');
  const respondOld = await oldRequest;
  assert.equal(state.requests.at(-1).headers.authorization, 'Bearer fixture-host-account-a');

  subject = 'account-b';
  respondOld({ orders: [{ id: 'private-account-a' }] });
  await rejected;
  assert.notEqual(api.accountKey(), firstAccount);
  await api.openSession();
  await api.orders();
  assert.equal(state.requests.at(-1).headers.authorization, 'Bearer fixture-host-account-b');
  assert.deepEqual(exchanged, ['account-a', 'account-b']);
  assert.equal(loginCount, 0);
  assert.equal(state.loginCount, 0);
  assert.deepEqual(state.storageAccess, []);
});

test('a delayed login reply for a previous service origin never becomes a session on the new origin', { timeout: 3000 }, async t => {
  const { api, config, state } = client(t, { localDemo: false, schoolOrigin });
  const oldRequest = pendingRequest(state, '/api/mini/wechat-session');
  const oldLogin = api.openSession();
  const rejected = assert.rejects(oldLogin, error => error.code === 'CONTEXT_CHANGED');
  const respondOld = await oldRequest;
  config.schoolOrigin = 'https://charge-new.school.example/next';
  respondOld({ token: 'fixture-stale-session', persona: 'visitor', expiresIn: 900 });
  await rejected;
  assert.equal(api.accountKey(), '');
  await assert.rejects(async () => api.orders(), error => error.code === 'SESSION_REQUIRED');
  assert.equal(state.requests.length, 1);
  await api.openSession();
  await api.orders();
  assert.equal(state.requests.at(-1).url.href, config.schoolOrigin + '/api/orders');
  assert.equal(state.requests.at(-1).headers.authorization, 'Bearer fixture-wechat-session-2');
});

test('invalid session or a bearer mislabeled as a resume credential cannot authorize requests', async t => {
  const { api, state } = client(t);
  for (const changes of [
    { token: '' },
    { token: 'fixture-token\r\nX-Unrelated: injected' },
    { persona: 'operator' },
    { persona: 'visitor' },
    { expiresIn: 0 },
    { expiresIn: '900' },
    { resumeToken: 'fixture-valid-token' },
  ]) {
    state.intercept = (call, respond) => {
      if (!call.url.pathname.endsWith('/demo-session')) return false;
      respond({ token: 'fixture-valid-token', persona: 'campus', expiresIn: 900, ...changes });
      return true;
    };
    await assert.rejects(async () => api.openSession('campus'), error => error.code === 'INVALID_SESSION');
    assert.equal(api.accountKey(), '');
    await assert.rejects(async () => api.orders(), error => error.code === 'SESSION_REQUIRED');
  }
  assert.ok(state.requests.every(call => call.url.pathname === '/api/mini/demo-session' && !call.headers.authorization));
  assert.equal(state.storage.size, 0);
});

test('start and stop use explicit distinct idempotency keys, and an uncertain response can be retried with the same key', async t => {
  const { api, state } = client(t);
  await api.openSession('campus');
  const before = state.requests.length;
  await assert.rejects(async () => api.start('gun-a'));
  await assert.rejects(async () => api.stop('order-a'));
  assert.equal(state.requests.length, before);

  const startKey = api.newKey();
  const stopKey = api.newKey();
  assert.equal(typeof startKey, 'string');
  assert.ok(startKey.length);
  assert.ok(stopKey.length);
  assert.notEqual(startKey, stopKey);

  let startAttempts = 0;
  state.intercept = (call, respond, fail) => {
    if (call.method !== 'POST' || call.url.pathname !== '/api/orders') return false;
    if (++startAttempts !== 1) return false;
    fail('request:fail timeout');
    return true;
  };
  await assert.rejects(async () => api.start('gun-a', startKey), error => error.code === 'NETWORK_ERROR' && error.retryable);
  assert.equal(state.requests.length, before + 1);
  await api.start('gun-a', startKey);
  await api.stop('order-a', stopKey);
  assert.deepEqual(state.requests.slice(before).map(call => [call.method, call.url.pathname, call.body, call.headers['idempotency-key']]), [
    ['POST', '/api/orders', { connectorId: 'gun-a' }, startKey],
    ['POST', '/api/orders', { connectorId: 'gun-a' }, startKey],
    ['POST', '/api/orders/order-a/stop', {}, stopKey],
  ]);
});

test('server business errors keep their code and rejected operations do not replay', async t => {
  const { api, state } = client(t);
  await api.openSession('campus');
  state.intercept = (call, respond) => {
    if (call.url.pathname !== '/api/orders') return false;
    respond({ error: { code: 'CONNECTOR_BUSY', message: '充电枪正忙' } }, 409);
    return true;
  };
  const before = state.requests.length;
  await assert.rejects(async () => api.start('gun-a', api.newKey()), error => error.code === 'CONNECTOR_BUSY' && !error.message.includes('fixture-demo-campus-1'));
  assert.equal(state.requests.length, before + 1);
});
