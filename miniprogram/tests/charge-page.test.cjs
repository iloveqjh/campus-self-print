const { test } = require('node:test');
const assert = require('node:assert/strict');
const { spawn } = require('node:child_process');
const { createRequire } = require('node:module');
const { mkdtemp, readFile, realpath, rm } = require('node:fs/promises');
const os = require('node:os');
const path = require('node:path');
const { setTimeout: delay } = require('node:timers/promises');
const { chargingTestRoot, evIntegrationOptions } = require('./wechat-local.cjs');

const pageFile = path.join(__dirname, '../campus-ev/pages/charge/index.js');
const requireFromPage = createRequire(pageFile);
const station = {
  id: 'station-a', name: '合成站', connectors: [
    { id: 'A-01', name: '1 号枪', status: 'available' },
    { id: 'A-02', name: '2 号枪', status: 'offline' },
    { id: 'A-03', name: '3 号枪', status: 'available' },
  ],
};
const connected = { deviceConnected: true, canStart: true, canStop: true };
const disconnected = { deviceConnected: false, canStart: false, canStop: false };
const event = (name, value) => ({ currentTarget: { dataset: { [name]: value } } });

async function until(check, description) {
  const deadline = performance.now() + 4000;
  do {
    const result = check();
    if (result) return result;
    await delay(15);
  } while (performance.now() < deadline);
  assert.fail(description);
}

function order(id, changes = {}) {
  return {
    id, connectorId: 'A-01', status: 'completed', energyWh: 2200,
    payableFen: 0, ruleVersion: 'fixture-free-v1', createdAt: '2026-12-02T11:00:00+08:00',
    ...changes,
  };
}

function harness(t, overrides = {}) {
  const state = { modals: [], scans: [], updates: [] };
  const storage = new Map();
  let page;
  const wx = {
    getDeviceInfo: () => ({ platform: 'devtools' }),
    getSystemInfoSync: () => ({ platform: 'devtools' }),
    getAccountInfoSync: () => ({ miniProgram: { appId: 'wx0102030405060708', envVersion: 'develop' } }),
    getStorageSync: key => storage.get(key) ?? '',
    setStorageSync: (key, value) => storage.set(key, structuredClone(value)),
    removeStorageSync: key => storage.delete(key),
    showModal(options) {
      state.modals.push(options);
      if (!state.holdConfirmation) options.success({ confirm: true });
    },
    scanCode(options) {
      assert.notEqual(state.scans.length, 0, '意外打开扫码。');
      const scan = state.scans.shift();
      if (typeof scan === 'function') scan(options);
      else options.success(scan);
    },
    stopPullDownRefresh() {},
    ...overrides,
  };
  const previousWx = global.wx;
  const previousApp = global.getApp;
  global.wx = wx;
  t.after(() => {
    try { page?.onUnload(); }
    finally {
      global.wx = previousWx;
      global.getApp = previousApp;
    }
  });
  return {
    state,
    async load(api) {
      const source = await readFile(pageFile, 'utf8');
      let definition;
      const load = new Function('require', 'Page', 'wx', source);
      load(request => api && request === '../../api' ? api : requireFromPage(request),
        options => { definition = options; }, wx);
      assert(definition, '入口应注册一个微信原生页面。');
      page = { ...definition, data: structuredClone(definition.data) };
      page.setData = (updates, callback) => {
        Object.assign(page.data, updates);
        state.updates.push(structuredClone(page.data));
        callback?.();
      };
      return page;
    },
  };
}

test('手机演示在原生充电页离线扫码、报价、启停和查看本人订单', async t => {
  const unexpected = () => assert.fail('手机演示不能联网、调用支付或读写本机存储。');
  const { state, load } = harness(t, {
    getDeviceInfo: () => ({ platform: 'ios' }),
    getAccountInfoSync: () => ({ miniProgram: { envVersion: 'trial' } }),
    request: unexpected, login: unexpected, requestPayment: unexpected,
    getStorageSync: unexpected, setStorageSync: unexpected, removeStorageSync: unexpected
  });
  const transactions = [];
  global.getApp = () => ({
    campusEV: { offlinePreview: true, schoolOrigin: '', localDemo: true },
    recordCampusDemoTransaction: transaction => transactions.push(transaction)
  });
  const page = await load();
  page.onLoad({ preview: '1' });
  await page.onShow();
  assert.equal(page.data.isOfflinePreview, true);
  assert.equal(page.data.scanAvailable, true);
  assert.equal(page.data.stations[0].name, '演示充电站');
  assert.equal(page.data.canStart, false);

  await page.selectPersona(event('persona', 'campus'));
  const [available, offline] = page.data.stations[0].connectors;
  await page.selectConnector(event('id', offline.id));
  assert.equal(page.data.canStart, false);
  state.scans.push(options => {
    assert.equal(options.onlyFromCamera, false);
    assert.deepEqual(options.scanType, ['qrCode']);
    options.success({ result: 'ev:PREVIEW-01' });
  });
  await page.scan();
  assert.equal(page.data.selected.id, available.id);
  assert.equal(page.data.quoteAmount, '¥0.00');
  assert.equal(page.data.canStart, true);
  for (const rejected of [
    { result: 'ev:A-01' },
    { result: 'ev:PREVIEW-01', path: 'campus-ev/pages/charge/index?connector=PREVIEW-01' },
    { result: 'https://example.test/charging' }
  ]) {
    state.scans.push(rejected);
    await page.scan();
    assert.equal(page.data.selected, null);
    assert.equal(page.data.canStart, false);
    assert.match(page.data.scanIssue, /配套示例码/);
  }
  await page.useExampleCode();
  assert.equal(page.data.selected.id, available.id);
  assert.equal(page.data.scanIssue, '');
  assert.equal(page.data.canStart, true);
  await page.confirmStart();
  const active = page.data.currentOrder;
  assert.equal(active.status, 'charging');
  assert.equal(active.energyText, '—');
  assert.equal(page.data.stations[0].connectors[0].status, 'busy');
  assert.equal(page.data.canStop, true);
  assert.deepEqual(transactions, []);
  page.onHide();
  await page.onShow();
  assert.equal(page.data.currentOrder.id, active.id);

  await page.selectPersona(event('persona', 'visitor'));
  assert.deepEqual(page.data.orders, []);
  assert.equal(page.data.currentOrder, null);
  await page.chooseOrder(event('id', active.id));
  assert.equal(page.data.detail, null);
  await page.selectPersona(event('persona', 'campus'));
  assert.equal(page.data.currentOrder.id, active.id);
  await page.confirmStop();
  assert.equal(page.data.currentOrder.status, 'completed');
  assert.equal(page.data.currentOrder.energyText, '1800 Wh');
  await page.confirmStop();
  assert.deepEqual(transactions, [{ service: 'charging', amountFen: 0 }]);
  await page.chooseOrder(event('id', active.id));
  assert.equal(page.data.detail.id, active.id);
  assert.deepEqual(state.modals.map(modal => modal.title), ['确认模拟启动？', '确认模拟结束？']);

  page.onUnload();
  const reopened = await load();
  reopened.onLoad({ preview: '1' });
  await reopened.onShow();
  await reopened.selectPersona(event('persona', 'campus'));
  assert.deepEqual(reopened.data.orders, []);
});

test('手机演示仅用于主动进入的开发版或体验版，保留正式配置、扫码和开发者工具的行为', async t => {
  const config = { offlinePreview: true, schoolOrigin: '', localDemo: true };
  const preview = { preview: '1' };
  const cases = [
    ['Android 开发版', 'android', 'develop', preview, {}, 'demo', true],
    ['发布版', 'ios', 'release', preview, {}, 'unconfigured', false],
    ['未知版本', 'ios', undefined, preview, {}, 'unconfigured', false],
    ['开发者工具', 'devtools', 'develop', preview, {}, 'demo', false],
    ['桌面微信', 'windows', 'develop', preview, {}, 'unconfigured', false],
    ['普通直达', 'ios', 'develop', {}, {}, 'unconfigured', false],
    ['枪口直达', 'ios', 'develop', { ...preview, connector: 'A-01' }, {}, 'unconfigured', false],
    ['二维码场景', 'ios', 'develop', { ...preview, scene: 'c%3DA-01' }, {}, 'unconfigured', false],
    ['外部扫码路径', 'ios', 'develop', { ...preview, q: 'https://example.test/' }, {}, 'unconfigured', false],
    ['关闭演示', 'ios', 'develop', preview, { offlinePreview: false }, 'unconfigured', false],
    ['校方服务', 'ios', 'develop', preview, { schoolOrigin: 'https://charge.example.test' }, 'wechat', false],
    ['校方地址错误', 'ios', 'develop', preview, { schoolOrigin: 'wrong-host' }, 'unconfigured', false],
    ['校方身份钩子', 'ios', 'develop', preview, { getAccountKey: () => 'campus' }, 'unconfigured', false]
  ];
  for (const [name, platform, envVersion, options, overrides, mode, offline] of cases) {
    await t.test(name, async caseTest => {
      const { load } = harness(caseTest, {
        getDeviceInfo: () => ({ platform }),
        getAccountInfoSync: () => ({ miniProgram: { envVersion } })
      });
      global.getApp = () => ({ campusEV: { ...config, ...overrides } });
      const page = await load();
      page.onLoad(options);
      assert.equal(page.data.mode, mode);
      assert.equal(page.data.isOfflinePreview, offline);
    });
  }
});

function mockApi({ mode = 'demo', account = '', persona = '', capabilities } = {}) {
  const state = { mode, account, persona, auth: [], quotes: [], starts: [], stops: [], rows: [],
    capabilities: capabilities || (mode === 'demo' ? connected : disconnected), stationReads: [], orderReads: [] };
  let keySequence = 0;
  const api = {
    environment: () => ({ mode: state.mode, message: state.environmentMessage || '现场充电设备尚未接入。' }),
    accountKey: () => state.account,
    async openSession(selectedPersona) {
      state.auth.push(selectedPersona);
      if (state.beforeAuth) await state.beforeAuth(selectedPersona);
      if (state.mode === 'demo' && selectedPersona) {
        state.persona = selectedPersona;
        state.account = 'demo:' + selectedPersona;
      }
      assert.ok(state.account, '会话需要先有账号。');
      return { persona: state.persona };
    },
    async stations() {
      state.stationReads.push(state.mode);
      return { stations: state.capabilities.deviceConnected ? [structuredClone(station)] : [],
        capabilities: { ...state.capabilities } };
    },
    async quote(connectorId) {
      state.quotes.push(connectorId);
      const quote = { connectorId, persona: state.persona, mode: 'free', payableFen: 0, ruleVersion: 'fixture-free-v1' };
      return state.readQuote ? state.readQuote(quote) : quote;
    },
    async orders() {
      state.orderReads.push(state.mode);
      return state.readOrders ? state.readOrders(state.account) : { orders: structuredClone(state.rows) };
    },
    async order(id) {
      const detail = state.rows.find(row => row.id === id);
      assert(detail, '订单明细请求必须取当前账号的已有订单。');
      return structuredClone(detail);
    },
    newKey: () => 'test-key-' + ++keySequence,
    async start(id, key) {
      state.starts.push({ id, key });
      if (state.startError) throw state.startError;
      const result = order('new-order', { connectorId: id, status: 'charging', energyWh: null });
      state.rows = [result];
      return structuredClone(result);
    },
    async stop(id, key) {
      state.stops.push({ id, key });
      const result = order(id, { energyWh: 0 });
      state.rows = [result];
      return structuredClone(result);
    },
  };
  return { api, state };
}

function containsOrder(data, id) {
  return [data.currentOrder, data.detail, ...data.orders].some(item => item?.id === id);
}

test('scene、枪口白名单和扫码均使用服务返回的枪口', async t => {
  const { api, state } = mockApi();
  const ui = harness(t);
  const page = await ui.load(api);
  page.onLoad({ scene: 'c%3DA-01' });
  await page.onShow();
  assert.equal(page.data.selected?.id, 'A-01');
  assert.equal(page.data.canStart, false);
  assert.deepEqual(state.quotes, []);
  await page.selectPersona(event('persona', 'staff'));
  assert.equal(page.data.isDemo, true);
  assert.equal(page.data.selected?.id, 'A-01');
  assert.equal(page.data.canStart, true);
  assert.ok(state.auth.includes('staff'));
  assert.equal(state.quotes.at(-1), 'A-01');

  for (const result of ['https://vendor.example/scan?connector=A-01', 'ev:A-99']) {
    ui.state.scans.push({ result });
    await page.scan();
    assert.ok(page.data.scanIssue);
    assert.equal(page.data.selected, null);
    assert.equal(page.data.canStart, false);
    await page.confirmStart();
  }
  assert.deepEqual(state.starts, []);
  assert.ok(!state.quotes.includes('A-99'));

  ui.state.scans.push({ result: 'ev:A-02' });
  await page.scan();
  assert.equal(page.data.selected?.id, 'A-02');
  assert.equal(page.data.selected?.status, 'offline');
  assert.equal(page.data.canStart, false);
});

test('扫码返回与前台刷新同时进行时，新枪口必须重新报价', { timeout: 8000 }, async t => {
  const { api, state } = mockApi({ account: 'demo:staff', persona: 'staff' });
  const ui = harness(t);
  const page = await ui.load(api);
  page.onLoad({ connector: 'A-01' });
  await page.onShow();

  const scan = Promise.withResolvers();
  const previousQuote = Promise.withResolvers();
  const nextQuote = Promise.withResolvers();
  const requestedOldQuote = Promise.withResolvers();
  let requestedNewQuote;
  ui.state.scans.push(options => scan.promise.then(options.success));
  state.readQuote = quote => {
    if (quote.connectorId === 'A-01') {
      requestedOldQuote.resolve(quote);
      return previousQuote.promise;
    }
    requestedNewQuote = quote;
    return nextQuote.promise;
  };
  const scanning = page.scan();
  page.onHide();
  const refreshing = page.onShow();
  const oldQuote = await requestedOldQuote.promise;
  scan.resolve({ result: 'ev:A-03' });
  await until(() => page.data.selected?.id === 'A-03', '扫码结果应选择新枪口。');
  previousQuote.resolve(oldQuote);
  await until(() => requestedNewQuote?.connectorId === 'A-03', '前台旧查询结束后应请求新枪口的报价。');
  assert.equal(page.data.canStart, false);
  assert.equal(page.data.quoteAmount, '—');
  nextQuote.resolve(requestedNewQuote);
  await Promise.all([scanning, refreshing]);
  assert.equal(page.data.canStart, true);
  assert.equal(page.data.quoteAmount, '¥0.00');
});

test('确认防重，超时重试使用原键，有效零电量仍显示数值', async t => {
  const { api, state } = mockApi({ account: 'demo:staff', persona: 'staff' });
  const ui = harness(t);
  const page = await ui.load(api);
  page.onLoad({ connector: 'A-01' });
  await page.onShow();
  assert.equal(page.data.canStart, true);

  ui.state.holdConfirmation = true;
  state.startError = Object.assign(new Error('本机充电服务响应超时。'), { code: 'NETWORK_ERROR', status: 0 });
  const first = page.confirmStart();
  const duplicate = page.confirmStart();
  assert.equal(ui.state.modals.length, 1);
  assert.equal(state.starts.length, 0);
  ui.state.modals[0].success({ confirm: true });
  await Promise.all([first, duplicate]);
  assert.equal(state.starts.length, 1);
  assert.match(page.data.error, /未确认/);

  ui.state.holdConfirmation = false;
  state.startError = null;
  await page.confirmStart();
  assert.equal(state.starts.length, 2);
  assert.equal(state.starts[0].key, state.starts[1].key);
  assert.ok(state.starts[1].key);
  assert.equal(page.data.currentOrder?.status, 'charging');
  assert.match(page.data.currentOrder.energyText, /待回传/);

  await Promise.all([page.confirmStop(), page.confirmStop()]);
  assert.equal(state.stops.length, 1);
  assert.notEqual(state.stops[0].key, state.starts[0].key);
  assert.ok(page.data.orders.some(item => item.status === 'completed'));
  await page.chooseOrder(event('id', 'new-order'));
  assert.equal(page.data.detail?.id, 'new-order');
  assert.match(page.data.detail.energyText, /^0(?:\.0+)?\s*(?:kWh|Wh)?$/i);
});

test('切换或退出宿主账号时不显示旧订单及迟到的响应', async t => {
  const { api, state } = mockApi({ mode: 'host', account: 'account-a', persona: 'staff' });
  const ui = harness(t);
  const page = await ui.load(api);
  state.rows = [order('private-a')];
  page.onLoad({ connector: 'A-01' });
  await page.onShow();
  assert.ok(containsOrder(page.data, 'private-a'));

  const late = Promise.withResolvers();
  const read = Promise.withResolvers();
  state.readOrders = account => {
    if (account !== 'account-a') return { orders: [order('private-b')] };
    read.resolve();
    return late.promise;
  };
  const refresh = page.refresh();
  await read.promise;
  page.onHide();
  assert.ok(!containsOrder(page.data, 'private-a'));
  state.account = 'account-b';
  const resumeIndex = ui.state.updates.length;
  const resume = page.onShow();
  late.resolve({ orders: [order('late-private-a')] });
  await Promise.all([refresh, resume]);
  assert.ok(containsOrder(page.data, 'private-b'));
  assert.ok(ui.state.updates.slice(resumeIndex).every(data => !containsOrder(data, 'private-a')
    && !containsOrder(data, 'late-private-a')));

  page.onHide();
  state.account = '';
  await page.onShow();
  assert.deepEqual(page.data.orders, []);
});

test('真实账号验证完成后仍受未接入设备的能力限制', async t => {
  const { api, state } = mockApi({ mode: 'wechat', account: 'wechat-account', persona: 'campus' });
  const page = await harness(t).load(api);
  page.onLoad({ connector: 'A-01' });
  await page.onShow();
  assert.equal(page.data.mode, 'wechat');
  assert.equal(page.data.isDemo, false);
  assert.equal(page.data.signedIn, true);
  assert.match(page.data.login.verified, /微信.*已验证/);
  assert.equal(page.data.deviceConnected, false);
  assert.deepEqual(page.data.stations, []);
  assert.deepEqual(page.data.orders, []);
  assert.ok(state.stationReads.includes('wechat'));
  assert.ok(state.orderReads.includes('wechat'));

  await page.selectPersona(event('persona', 'visitor'));
  await Promise.all([page.confirmStart(), page.confirmStop()]);
  assert.ok(state.auth.every(persona => persona === undefined));
  assert.equal(page.data.canStart, false);
  assert.equal(page.data.canStop, false);
  assert.deepEqual(state.quotes, []);
  assert.deepEqual(state.starts, []);
  assert.deepEqual(state.stops, []);
});

test('注入现场设备能力后真实账号可免费启停，收费报价不提交', async t => {
  const { api, state } = mockApi({ mode: 'host', account: 'host-account', persona: 'staff', capabilities: connected });
  const ui = harness(t);
  const page = await ui.load(api);
  state.readQuote = quote => ({ ...quote, payableFen: 200 });
  page.onLoad({ connector: 'A-01' });
  await page.onShow();
  assert.equal(page.data.signedIn, true);
  assert.match(page.data.login.verified, /校园账号.*已验证/);
  assert.equal(page.data.deviceConnected, true);
  assert.equal(page.data.selected?.id, 'A-01');
  assert.equal(page.data.canStart, false);
  await page.confirmStart();
  assert.equal(state.starts.length, 0);

  state.readQuote = null;
  await page.refresh();
  assert.equal(page.data.quoteAmount, '¥0.00');
  assert.equal(page.data.canStart, true);
  await page.confirmStart();
  assert.equal(page.data.currentOrder?.status, 'charging');
  assert.equal(page.data.canStop, true);
  await page.confirmStop();
  assert.ok(page.data.orders.some(item => item.status === 'completed'));
  assert.equal(state.starts.length, 1);
  assert.equal(state.stops.length, 1);
  assert.ok(ui.state.modals.every(item => !/模拟/.test(item.title + item.content + item.confirmText)));
});

test('演示身份一旦开始切换，旧账号订单和明细立即清除', async t => {
  const { api, state } = mockApi({ account: 'demo:staff', persona: 'staff' });
  const ui = harness(t);
  const page = await ui.load(api);
  state.rows = [order('private-staff-order')];
  state.readOrders = account => ({
    orders: account === 'demo:staff' ? state.rows : [order('visitor-order')],
  });
  page.onLoad({ connector: 'A-01' });
  await page.onShow();
  await page.chooseOrder(event('id', 'private-staff-order'));
  assert.equal(page.data.detail?.id, 'private-staff-order');

  const session = Promise.withResolvers();
  state.beforeAuth = () => session.promise;
  const switchIdentity = page.selectPersona(event('persona', 'visitor'));
  try {
    assert.equal(page.data.signedIn, false);
    assert.ok(!containsOrder(page.data, 'private-staff-order'));
  } finally {
    session.resolve();
    await switchIdentity;
  }
  assert.ok(containsOrder(page.data, 'visitor-order'));
  assert.equal(page.data.persona, 'visitor');
});

test('同一页演示会话过期后回到前台，重新读取原订单并结束', async t => {
  const { api, state } = mockApi();
  const ui = harness(t);
  const page = await ui.load(api);
  page.onLoad({ connector: 'A-01' });
  await page.onShow();
  await page.selectPersona(event('persona', 'staff'));
  await page.confirmStart();
  const active = page.data.currentOrder;
  assert.equal(active?.status, 'charging');

  page.onHide();
  const marker = state.account;
  const authBeforeResume = state.auth.length;
  const readsBeforeResume = state.orderReads.length;
  let bearerExpired = true;
  state.beforeAuth = persona => {
    assert.equal(persona, undefined);
    assert.equal(state.account, marker);
    bearerExpired = false;
  };
  state.readOrders = () => {
    assert.equal(bearerExpired, false, '请求订单前须恢复仍有效的演示身份。');
    return { orders: structuredClone(state.rows) };
  };
  await page.onShow();
  assert.deepEqual(state.auth.slice(authBeforeResume), [undefined]);
  assert.ok(state.orderReads.length > readsBeforeResume);
  assert.equal(page.data.currentOrder?.id, active.id);
  assert.equal(page.data.persona, 'staff');
  assert.equal(page.data.canStop, true);
  await page.confirmStop();
  assert.equal(state.stops[0].id, active.id);
  assert.ok(page.data.orders.some(item => item.id === active.id && item.status === 'completed'));
});

test('演示恢复凭据失效并丢掉标记后，刷新与回前台都不会自动建立新身份', async t => {
  const { api, state } = mockApi();
  const page = await harness(t).load(api);
  page.onLoad({ connector: 'A-01' });
  await page.onShow();
  await page.selectPersona(event('persona', 'staff'));
  await page.confirmStart();
  assert.equal(page.data.currentOrder?.status, 'charging');

  const authBeforeResume = state.auth.length;
  const readsBeforeResume = state.orderReads.length;
  state.beforeAuth = persona => {
    if (persona !== undefined) return;
    state.account = '';
    state.environmentMessage = '本机演示身份已失效。重新选择会建立新身份，原演示订单无法通过新身份查看或结束。';
    throw Object.assign(new Error(state.environmentMessage), { code: 'DEMO_RESUME_EXPIRED', status: 401 });
  };
  page.onHide();
  await page.onShow();
  await page.refresh();
  page.onHide();
  await page.onShow();

  assert.deepEqual(state.auth.slice(authBeforeResume), [undefined]);
  assert.equal(state.orderReads.length, readsBeforeResume);
  assert.equal(page.data.signedIn, false);
  assert.equal(page.data.persona, '');
  assert.deepEqual(page.data.orders, []);
  assert.equal(page.data.currentOrder, null);
  assert.equal(page.data.canStop, false);
  assert.match(page.data.environmentMessage, /身份已失效.*重新选择/);
});

async function startService(t, { delayed = false } = {}) {
  const serviceRoot = chargingTestRoot();
  const temp = await realpath(os.tmpdir());
  const dir = await mkdtemp(path.join(temp, 'campus-ev-mini-page-'));
  const db = path.join(dir, 'isolated.sqlite');
  const env = { ...process.env, EV_MODE: 'demo' };
  delete env.EV_HOST_BRIDGE_TOKEN;
  delete env.EV_WECHAT_APP_ID;
  delete env.EV_WECHAT_APP_SECRET;
  let stop;
  t.after(async () => {
    await stop?.();
    const resolved = await realpath(dir);
    assert.equal(path.dirname(resolved), temp);
    assert.ok(path.basename(resolved).startsWith('campus-ev-mini-page-'));
    await rm(resolved, { recursive: true, force: true, maxRetries: 5, retryDelay: 100 });
  });

  async function launch(port, clockOffset) {
    // On restart use the same server factory with a later clock to exercise expiry without waiting.
    const clocked = [
      'import sys, time',
      'from server.http import create_server',
      'with create_server(sys.argv[1], int(sys.argv[2]), clock=lambda: time.time() + int(sys.argv[3]), delayed_demo=sys.argv[4] == "delayed") as server:',
      '    print(f"http://127.0.0.1:{server.server_port}", flush=True)',
      '    server.serve_forever()',
    ].join('\n');
    const mode = delayed ? 'delayed' : 'instant';
    const args = clockOffset
      ? ['-c', clocked, db, String(port), String(clockOffset), mode]
      : ['run.py', '--port', String(port), '--db', db, '--demo-device', mode];
    const child = spawn(process.env.EV_TEST_PYTHON || 'python', ['-B', '-X', 'utf8', '-u', ...args], {
      cwd: serviceRoot, env, windowsHide: true,
    });
    let stdout = '';
    let stderr = '';
    let failure;
    const ended = new Promise(resolve => {
      child.once('exit', resolve);
      child.once('error', error => { failure = error; resolve(); });
    });
    stop = async () => {
      if (child.exitCode === null && child.signalCode === null && !failure) child.kill();
      await ended;
    };
    child.stdout.setEncoding('utf8').on('data', chunk => { stdout += chunk; });
    child.stderr.setEncoding('utf8').on('data', chunk => { stderr += chunk; });
    return until(() => {
      if (failure) throw failure;
      if (child.exitCode !== null) assert.fail(stderr);
      return stdout.match(/http:\/\/127\.0\.0\.1:\d+/)?.[0];
    }, '隔离充电服务未启动。');
  }

  const origin = await launch(0, 0);
  return {
    origin,
    async restart(clockOffset) {
      await stop();
      assert.equal(await launch(new URL(origin).port, clockOffset), origin);
    },
  };
}

function livePageHarness(t, origin) {
  const requests = [];
  const ui = harness(t, {
    request(options) {
      const url = new URL(options.url);
      assert.equal(url.origin, origin, '只允许调用隔离充电服务。');
      requests.push({ method: options.method, path: url.pathname, headers: options.header || {}, data: options.data });
      fetch(url, {
        method: options.method,
        headers: { 'Content-Type': 'application/json', ...options.header },
        body: options.method === 'GET' ? undefined : JSON.stringify(options.data),
      }).then(async response => {
        options.success({ statusCode: response.status, header: Object.fromEntries(response.headers), data: await response.json() });
      }).catch(error => options.fail({ errMsg: error.message }));
    },
  });
  global.getApp = () => ({ campusEV: { localDemo: true, developmentOrigin: origin, schoolOrigin: '' } });
  return { ui, requests };
}

test('原生页面通过实际客户端和隔离 HTTP 服务完成报价、启停、恢复和明细', evIntegrationOptions, async t => {
  const { origin } = await startService(t);
  const { ui, requests } = livePageHarness(t, origin);
  const page = await ui.load();
  page.onLoad({ connector: 'A-01' });
  await page.onShow();
  assert.equal(page.data.selected?.id, 'A-01');
  assert.equal(page.data.canStart, false);
  assert.ok(requests.some(row => row.method === 'GET' && row.path === '/api/stations'));
  assert.ok(!requests.some(row => row.path === '/api/quote'));
  await page.selectPersona(event('persona', 'staff'));
  assert.equal(page.data.selected?.id, 'A-01');
  assert.equal(page.data.isDemo, true);
  assert.equal(page.data.canStart, true);
  assert.equal(page.data.quoteAmount, '¥0.00');
  assert.equal(requests.find(row => row.path === '/api/mini/demo-session')?.data?.persona, 'staff');

  await page.confirmStart();
  const active = page.data.currentOrder;
  assert.equal(active?.status, 'charging');
  assert.match(active.energyText, /待回传/);
  assert.equal(page.data.selected?.status, 'busy');
  assert.equal(page.data.canStart, false);
  page.onHide();
  await page.onShow();
  assert.equal(page.data.currentOrder?.id, active.id);

  await page.confirmStop();
  assert.ok(page.data.orders.some(item => item.id === active.id && item.status === 'completed'));
  await page.chooseOrder(event('id', active.id));
  assert.equal(page.data.detail?.id, active.id);
  assert.match(page.data.detail.energyText, /(?:2\.4(?:00)?\s*kWh|2,?400\s*Wh)/i);
  assert.equal(page.data.detail.payableFen, 0);

  for (const route of ['/api/orders', '/api/orders/' + active.id + '/stop']) {
    const mutations = requests.filter(row => row.method === 'POST' && row.path === route);
    assert.equal(mutations.length, 1);
    assert.ok(Object.entries(mutations[0].headers).find(([name, value]) => name.toLowerCase() === 'idempotency-key' && value));
  }
  assert.ok(requests.some(row => row.method === 'GET' && row.path === '/api/orders/' + active.id));
});

test('原生页面可复访停充待出账，回传 0 Wh 后仍等待独立拔枪', evIntegrationOptions, async t => {
  const { origin } = await startService(t, { delayed: true });
  const { ui } = livePageHarness(t, origin);
  const page = await ui.load();
  page.onLoad({ connector: 'A-01' });
  await page.onShow();
  await page.selectPersona(event('persona', 'staff'));
  await page.confirmStart();
  assert.equal(page.data.currentOrder.status, 'starting');
  assert.equal(page.data.canStop, false);
  const id = page.data.currentOrder.id;
  const headers = { 'Content-Type': 'application/json' };
  const session = await fetch(origin + '/api/demo/session', {
    method: 'POST', headers, body: JSON.stringify({ persona: 'operator' }),
  });
  assert.equal(session.status, 200);
  const cookie = session.headers.get('set-cookie')?.split(';')[0];
  assert.ok(cookie);
  await session.arrayBuffer();
  async function replay(deviceEvent, energyWh) {
    const response = await fetch(origin + '/api/admin/demo/device-event', {
      method: 'POST', headers: { ...headers, Cookie: cookie },
      body: JSON.stringify({ orderId: id, event: deviceEvent, energyWh }),
    });
    assert.equal(response.status, 200);
    assert.deepEqual(await response.json(), { applied: true });
    await page.run('poll', job => page.poll(job, id));
  }

  await replay('start_confirmed');
  assert.equal(page.data.currentOrder.status, 'charging');
  await page.confirmStop();
  assert.equal(page.data.currentOrder.status, 'stopping');
  await replay('stop_confirmed');
  assert.equal(page.data.currentOrder.status, 'completed');
  assert.equal(page.data.currentOrder.statusText, '已停充 · 待出账');
  assert.equal(page.data.currentOrder.energyText, '待回传');
  assert.match(page.data.currentOrder.hint, /拔枪/);
  assert.equal(page.data.orders[0].statusText, '已停充 · 待出账');
  assert.equal(page.data.canStop, false);
  assert.equal(page.data.canStart, false);
  assert.equal(page.data.selected.status, 'busy');

  page.onHide();
  await page.onShow();
  assert.equal(page.data.currentOrder.id, id);
  assert.equal(page.data.currentOrder.energyText, '待回传');
  await page.chooseOrder(event('id', id));
  assert.equal(page.data.detail.energyText, '待回传');
  await replay('final_meter', 0);
  assert.equal(page.data.currentOrder.statusText, '已结束');
  assert.equal(page.data.detail.energyText, '0 Wh');
  assert.equal(page.data.selected.status, 'busy');
  assert.equal(page.data.canStart, false);

  await replay('connector_released');
  await page.refresh();
  assert.equal(page.data.selected.status, 'available');
  assert.equal(page.data.canStart, true);
  assert.equal(page.data.canStop, false);
  assert.equal(page.data.currentOrder.hint, '');
});

test('后台及小程序运行时重启且 Bearer 过期后，同一演示身份仍可结束原订单', evIntegrationOptions, async t => {
  const service = await startService(t);
  const { ui, requests } = livePageHarness(t, service.origin);
  const apiPath = requireFromPage.resolve('../../api');
  t.after(() => { delete require.cache[apiPath]; });
  let now = Date.now();
  t.mock.method(Date, 'now', () => now);

  const page = await ui.load();
  page.onLoad({ connector: 'A-01' });
  await page.onShow();
  await page.selectPersona(event('persona', 'staff'));
  await page.confirmStart();
  const active = page.data.currentOrder;
  assert.equal(active?.status, 'charging');
  const previous = requests.filter(call => call.method === 'GET' && call.path === '/api/orders').at(-1);
  const authorization = Object.entries(previous.headers).find(([key]) => key.toLowerCase() === 'authorization')?.[1];
  assert.ok(authorization);

  page.onUnload();
  delete require.cache[apiPath];
  now += 901_000;
  await service.restart(901);
  const expired = await fetch(service.origin + '/api/orders', { headers: { Authorization: authorization } });
  assert.equal(expired.status, 401);
  await expired.arrayBuffer();

  const resumed = await ui.load();
  assert.notEqual(resumed, page);
  assert.ok(requireFromPage('../../api').accountKey(), 'DevTools 存储应提供可恢复身份标记。');
  resumed.onLoad({ connector: 'A-01' });
  const resumeIndex = requests.length;
  await resumed.onShow();
  const resumedSession = requests.slice(resumeIndex).find(call => call.path === '/api/mini/demo-session');
  assert.equal(resumedSession?.data?.persona, 'staff');
  assert.ok(typeof resumedSession.data.resumeToken === 'string');
  assert.equal(resumed.data.persona, 'staff');
  assert.equal(resumed.data.currentOrder?.id, active.id);
  assert.equal(resumed.data.canStop, true);
  await resumed.confirmStop();
  assert.ok(resumed.data.orders.some(item => item.id === active.id && item.status === 'completed'));
  await resumed.chooseOrder(event('id', active.id));
  assert.equal(resumed.data.detail?.payableFen, 0);
  assert.equal(resumed.data.detail?.energyWh, 2400);
});
