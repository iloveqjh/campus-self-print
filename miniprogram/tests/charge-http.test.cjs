const assert = require('node:assert/strict');
const { spawn } = require('node:child_process');
const { once } = require('node:events');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { test } = require('node:test');

const { chargingTestRoot, evIntegrationOptions } = require('./wechat-local.cjs');

function localAddress(child) {
  return new Promise((resolve, reject) => {
    let output = '';
    child.stdout.setEncoding('utf8').on('data', chunk => {
      output += chunk;
      const address = /http:\/\/127\.0\.0\.1:\d+/.exec(output);
      if (address) resolve(address[0]);
    });
    child.once('error', reject);
    child.once('exit', code => reject(new Error(`Charging service exited (${code}) before listening`)));
  });
}

function storedDemoIdentity(storage, issuedSessions, persona) {
  const savedSessions = [...storage.values()];
  assert.equal(savedSessions.length, 1);
  const [savedSession] = savedSessions;
  assert.deepEqual(Object.keys(savedSession).sort(), ['persona', 'resumeToken']);
  assert.equal(savedSession.persona, persona);
  assert.ok(typeof savedSession.resumeToken === 'string' && savedSession.resumeToken.length > 0);
  assert.ok(savedSession.resumeToken === issuedSessions.at(-1).resumeToken, 'Storage uses the issued demo resume token');
  const serializedStorage = JSON.stringify([...storage]);
  for (const { token } of issuedSessions) {
    assert.ok(!serializedStorage.includes(token), 'The order bearer stays out of application storage');
  }
  return savedSession;
}

test('the live mini-program demo protects private orders, replays requests, and resumes after reload', evIntegrationOptions, async t => {
  const service = chargingTestRoot();
  const temp = fs.realpathSync(os.tmpdir());
  const scratch = fs.mkdtempSync(path.join(temp, 'campus-ev-native-test-'));
  const env = { ...process.env, EV_MODE: 'demo', PYTHONIOENCODING: 'utf-8' };
  delete env.EV_HOST_BRIDGE_TOKEN;
  delete env.EV_WECHAT_APP_ID;
  delete env.EV_WECHAT_APP_SECRET;
  const child = spawn(process.env.EV_TEST_PYTHON || 'python', [
    '-B', '-u', 'run.py', '--port', '0', '--db', path.join(scratch, 'orders.sqlite3')
  ], { cwd: service, env, windowsHide: true, stdio: ['ignore', 'pipe', 'inherit'] });
  t.after(async () => {
    if (child.pid && child.exitCode === null && child.signalCode === null) {
      const exited = once(child, 'exit');
      child.kill();
      await exited;
    }
    const directory = fs.realpathSync(scratch);
    assert.equal(path.dirname(directory), temp);
    assert.match(path.basename(directory), /^campus-ev-native-test-[\w-]+$/);
    fs.rmSync(directory, { recursive: true, force: true, maxRetries: 5 });
  });

  const address = await localAddress(child);
  const appId = 'wx' + '01'.repeat(8);
  const nativeHeaders = {
    Referer: `https://servicewechat.com/${appId}/devtools/page-frame.html`,
    Origin: 'https://servicewechat.com'
  };
  const app = { campusEV: { schoolOrigin: '', localDemo: true, developmentOrigin: address } };
  global.getApp = () => app;
  const storage = new Map();
  const demoSessions = [];
  let loseStartResponse = false;
  global.wx = {
    getAccountInfoSync: () => ({ miniProgram: { appId, envVersion: 'develop' } }),
    getDeviceInfo: () => ({ platform: 'devtools' }),
    getStorageSync: key => storage.has(key) ? structuredClone(storage.get(key)) : '',
    setStorageSync: (key, value) => { storage.set(key, structuredClone(value)); },
    removeStorageSync: key => { storage.delete(key); },
    async request(options) {
      try {
        const route = new URL(options.url).pathname;
        const response = await fetch(options.url, {
          method: options.method,
          headers: { ...options.header, ...nativeHeaders },
          body: options.data === undefined ? undefined : JSON.stringify(options.data),
          signal: AbortSignal.timeout(5000)
        });
        const data = await response.json();
        if (route === '/api/mini/demo-session' && response.ok) demoSessions.push(data);
        if (loseStartResponse && options.method === 'POST' && route === '/api/orders') {
          loseStartResponse = false;
          options.fail({ errMsg: 'simulated lost response after request reached the service' });
        } else {
          options.success({ statusCode: response.status, data });
        }
      } catch (error) {
        options.fail(error);
      }
    }
  };
  t.after(() => {
    delete global.getApp;
    delete global.wx;
  });
  const apiPath = require.resolve('../campus-ev/api');
  const api = require(apiPath);
  assert.deepEqual(api.environment(), { mode: 'demo' });
  const { stations } = await api.stations();
  const connector = stations.flatMap(station => station.connectors).find(item => item.status === 'available');
  assert.ok(connector);
  assert.deepEqual(await api.openSession('staff'), { persona: 'staff' });
  assert.equal((await api.quote(connector.id)).payableFen, 0);

  const startKey = api.newKey();
  loseStartResponse = true;
  await assert.rejects(api.start(connector.id, startKey), { code: 'NETWORK_ERROR' });
  const [persisted] = (await api.orders()).orders;
  assert.ok(persisted);
  assert.equal(persisted.status, 'charging');
  const replayed = await api.start(connector.id, startKey);
  assert.equal(replayed.id, persisted.id);
  assert.equal((await api.orders()).orders.length, 1);

  assert.deepEqual(await api.openSession('visitor'), { persona: 'visitor' });
  assert.deepEqual(await api.orders(), { orders: [] });
  await assert.rejects(api.order(persisted.id), { status: 404 });
  assert.deepEqual(await api.openSession('staff'), { persona: 'staff' });

  const beforeReload = demoSessions.at(-1);
  const savedSession = storedDemoIdentity(storage, demoSessions, 'staff');

  const unscopedRequest = await fetch(address + '/api/orders', {
    headers: { ...nativeHeaders, Authorization: 'Bearer ' + savedSession.resumeToken },
    signal: AbortSignal.timeout(5000)
  });
  assert.equal(unscopedRequest.status, 401, 'The resume token cannot authorize an order request');

  const exchangeCount = demoSessions.length;
  delete require.cache[apiPath];
  const reopened = require(apiPath);
  assert.notEqual(reopened, api);
  assert.deepEqual(await reopened.openSession(), { persona: 'staff' });
  assert.equal(demoSessions.length, exchangeCount + 1);
  assert.ok(demoSessions.at(-1).token !== beforeReload.token, 'Reload exchanges for a fresh order bearer');
  storedDemoIdentity(storage, demoSessions, 'staff');
  assert.equal((await reopened.order(persisted.id)).status, 'charging');
  assert.deepEqual((await reopened.orders()).orders.map(order => order.id), [persisted.id]);
  const endKey = reopened.newKey();
  const completed = await reopened.stop(persisted.id, endKey);
  assert.equal(completed.status, 'completed');
  assert.equal(completed.payableFen, 0);
  assert.ok(Number.isInteger(completed.energyWh) && completed.energyWh >= 0);
  assert.deepEqual(await reopened.stop(persisted.id, endKey), completed);
});
