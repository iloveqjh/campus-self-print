const { test } = require('node:test');
const assert = require('node:assert/strict');
const apiPath = require.resolve('../campus-print/utils/api');

function client() {
  delete require.cache[apiPath];
  const config = { schoolOrigin: 'https://print.school.example' };
  const state = { account: 'a'.repeat(64), loginCount: 0, calls: [], listeners: [] };
  global.getApp = () => ({ campusPrint: config });
  function transport(method, options) {
    const path = new URL(options.url).pathname;
    state.calls.push({ method, path, options });
    if (path === '/api/mini/wechat/session') {
      const code = options.data.code;
      assert.equal(options.header, undefined);
      const data = {
        token: 'cp1.' + code.padStart(43, 'A'), account_key: state.account, expires_in: 900,
        expires_at: new Date(Date.now() + 900000).toISOString(), ...state.badResponse
      };
      options.success({ statusCode: 200, data });
    } else if (state.respond) {
      state.respond(options);
    } else {
      options.success({ statusCode: 200, data: { orders: [] } });
    }
  }
  global.wx = {
    login(options) {
      state.loginCount++;
      if (state.failLogin) options.fail({ errMsg: 'login:fail timeout' });
      else options.success({ code: String(state.loginCount) });
    },
    onAppHide(callback) { state.listeners.push(callback); },
    request(options) { transport(options.method, options); },
    uploadFile(options) { transport('UPLOAD', options); },
    downloadFile(options) { transport('DOWNLOAD', options); },
    getAccountInfoSync: () => ({ miniProgram: { envVersion: 'develop' } }),
    getDeviceInfo: () => ({ platform: 'devtools' })
  };
  return { api: require(apiPath), config, state };
}

test('first login is explicit, concurrent callers share one code, and the in-memory credential refreshes one minute early', async t => {
  const { api, state } = client();
  let now = Date.now();
  t.mock.method(Date, 'now', () => now);
  await api.resumeWechatSession();
  await assert.rejects(api.getOrders(), /请先登录/);
  assert.equal(state.loginCount, 0);
  await Promise.all([api.openLogin(), api.openLogin()]);
  assert.equal(api.currentAccountKey(), 'wechat:' + state.account);
  now += 839999;
  await api.getOrders();
  assert.equal(state.loginCount, 1);
  now++;
  assert.equal(api.needsWechatValidation(), true);
  await Promise.all([api.resumeWechatSession(), api.getOrders(), api.getQuote({})]);
  assert.equal(state.loginCount, 2);
  assert.equal(state.listeners.length, 1);
  assert.deepEqual(state.calls.filter(c => c.path.endsWith('/session')).map(c => c.options.data.code), ['1', '2']);
  const orders = state.calls.filter(c => c.path === '/api/orders');
  assert.notEqual(orders[0].options.header['X-Session-Token'], orders[1].options.header['X-Session-Token']);
});

test('each payment preparation sends a fresh WeChat login code with the owned session', async () => {
  const { api, state } = client();
  await api.openLogin();
  state.respond = options => options.success({ statusCode: 200, data: { status: 'pending' } });
  await api.prepareWechatPayment('my-order');
  await api.prepareWechatPayment('my-order');
  const requests = state.calls.filter(call => call.path === '/api/mini/payment/my-order');
  assert.deepEqual(requests.map(call => call.options.data), [{ code: '2' }, { code: '3' }]);
  assert.ok(requests.every(call => call.method === 'POST' && call.options.header['X-Session-Token']));
  assert.equal(state.calls.filter(call => call.path.endsWith('/session')).length, 1);
});

test('foreground login failure keeps the actor behind the validation gate until the same account returns', async () => {
  const { api, state } = client();
  await api.openLogin();
  state.listeners[0]();
  state.failLogin = true;
  await assert.rejects(api.resumeWechatSession(), /超时/);
  await assert.rejects(api.getOrders(), /超时/);
  assert.equal(state.calls.length, 1);
  assert.equal(api.currentAccountKey(), 'wechat:' + state.account);
  assert.equal(api.needsWechatValidation(), true);
  state.failLogin = false;
  await api.resumeWechatSession();
  assert.equal(api.needsWechatValidation(), false);
});

test('a foreground account change cancels an old write before transmission and discards an in-flight private read', async () => {
  const { api, state } = client();
  await api.openLogin();
  let finish;
  const started = new Promise(resolve => {
    state.respond = options => {
      finish = () => options.success({ statusCode: 200, data: { orders: ['old-account'] } });
      resolve();
    };
  });
  const oldRead = api.getOrders();
  await started;
  state.listeners[0]();
  state.account = 'b'.repeat(64);
  await assert.rejects(api.getQuote({ file_id: 'old-account' }), /登录状态已变更/);
  assert.equal(api.currentAccountKey(), 'wechat:' + state.account);
  assert.equal(state.calls.some(c => c.path === '/api/quotes'), false);
  finish();
  await assert.rejects(oldRead, /登录状态已变更/);
});

test('private requests, uploads and preview reject 401 without automatically replaying', async () => {
  const { api, state } = client();
  const operations = [
    () => api.getQuote({}),
    () => api.uploadFile({ path: 'wxfile://sample', name: '样本.doc' }),
    () => api.openPreview('/api/files/' + 'a'.repeat(32) + '/content')
  ];
  state.respond = options => options.success({ statusCode: 401, data: { detail: 'expired' } });
  for (const action of operations) {
    await api.openLogin();
    const before = state.calls.length;
    await assert.rejects(action(), error => error.status === 401);
    assert.equal(state.calls.length, before + 1);
    assert.equal(api.currentAccountKey(), '');
  }
  assert.equal(state.loginCount, 3);
});

test('a delayed 401 for an older token cannot invalidate its replacement', async () => {
  const { api, state } = client();
  await api.openLogin();
  let finish;
  const started = new Promise(resolve => {
    state.respond = options => {
      finish = () => options.success({ statusCode: 401, data: {} });
      resolve();
    };
  });
  const oldRead = api.getOrders();
  await started;
  state.listeners[0]();
  await api.resumeWechatSession();
  finish();
  await assert.rejects(oldRead, error => error.status === 401);
  assert.equal(api.currentAccountKey(), 'wechat:' + state.account);
  assert.equal(api.needsWechatValidation(), false);
});

test('logins reject malformed or expired credentials and never reuse them across school domains', async () => {
  const { api, state, config } = client();
  for (const bad of [
    { token: 'school-full-access-token' }, { account_key: 'not-an-account' },
    { expires_at: 'bad' }, { expires_at: new Date(0).toISOString() }
  ]) {
    state.badResponse = bad;
    await assert.rejects(api.openLogin(), /凭据无效/);
    assert.equal(api.currentAccountKey(), '');
  }
  state.badResponse = undefined;
  await api.openLogin();
  config.schoolOrigin = 'https://another.school.example';
  assert.equal(api.currentAccountKey(), '');
  const count = state.calls.length;
  await assert.rejects(api.getOrders());
  assert.equal(state.calls.length, count);
  let release;
  wx.login = options => { release = () => options.success({ code: 'privatecode' }); };
  const pending = api.openLogin();
  config.schoolOrigin = 'https://third.school.example';
  release();
  await assert.rejects(pending, /登录状态已变更/);
  assert.equal(state.calls.length, count);
});

test('existing school login takes precedence and incomplete hooks never downgrade to WeChat or demo', async () => {
  const { api, config, state } = client();
  config.localDemo = true;
  config.developmentOrigin = 'http://127.0.0.1:8010';
  assert.equal(api.loginMode(), 'demo');
  config.getAccountKey = () => 'school-student';
  assert.equal(api.loginMode(), 'unavailable');
  assert.equal(await api.openLogin(), false);
  config.getPrintSession = async () => 'cp1.' + 'C'.repeat(43);
  assert.equal(api.loginMode(), 'host');
  assert.equal(api.canSimulate(), false);
  await api.getOrders();
  assert.equal(state.loginCount, 0);
  assert.equal(state.calls[0].options.url, config.schoolOrigin + '/api/orders?page=1');
  delete config.getAccountKey;
  delete config.getPrintSession;
  config.localDemo = false;
  config.schoolOrigin = 'http://print.school.example';
  assert.equal(api.loginMode(), 'unavailable');
  assert.equal(await api.openLogin(), false);
});

test('a phone or an unavailable simulator identity never selects the local demo', () => {
  const { api, config, state } = client();
  config.localDemo = true;
  config.developmentOrigin = 'http://127.0.0.1:8010';
  wx.getDeviceInfo = () => ({ platform: 'android' });
  wx.getAccountInfoSync = () => { throw new Error('runtime bridge unavailable'); };
  assert.equal(api.loginMode(), 'wechat');

  config.schoolOrigin = '';
  assert.equal(api.loginMode(), 'unavailable');
  wx.getDeviceInfo = () => { throw new Error('runtime bridge unavailable'); };
  assert.equal(api.loginMode(), 'unavailable');
  delete wx.getDeviceInfo;
  wx.getSystemInfoSync = () => ({ platform: 'devtools' });
  assert.equal(api.loginMode(), 'unavailable');
  wx.getAccountInfoSync = () => ({});
  assert.equal(api.loginMode(), 'unavailable');
  wx.getAccountInfoSync = () => ({ miniProgram: { envVersion: 'develop' } });
  assert.equal(api.loginMode(), 'demo');
  assert.deepEqual(state.calls, []);
});
