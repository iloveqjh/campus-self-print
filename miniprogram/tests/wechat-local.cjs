const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { execFile, spawn } = require('node:child_process');
const { promisify } = require('node:util');
const { once } = require('node:events');
const { randomBytes } = require('node:crypto');
const { setTimeout: delay } = require('node:timers/promises');

const project = path.resolve(__dirname, '../..');
const mini = path.resolve(__dirname, '..');
const printRoot = 'campus-print';
const printPath = name => printRoot + '/pages/' + name + '/index';
const hostOrigin = 'https://campus-print-qa.invalid';
const evTestRoot = process.env.CAMPUS_EV_TEST_ROOT?.trim();
const evIntegrationOptions = {
  timeout: 15000,
  skip: evTestRoot ? false : 'Set CAMPUS_EV_TEST_ROOT to run charging service integration tests',
};

function chargingTestRoot() {
  const root = path.resolve(evTestRoot);
  assert.ok(fs.existsSync(path.join(root, 'run.py')), 'CAMPUS_EV_TEST_ROOT must point to the campus-ev-charging checkout');
  return root;
}

async function until(read, message, timeout = 12000) {
  const deadline = Date.now() + timeout;
  while (Date.now() < deadline) {
    const value = read();
    if (value) return value;
    await delay(25);
  }
  throw new Error(message);
}

async function startBackend(t, { hostMode = false, wechatLogin = false } = {}) {
  const tempRoot = fs.realpathSync(os.tmpdir());
  const dir = fs.mkdtempSync(path.join(tempRoot, 'campus-print-mini-test-'));
  const token = randomBytes(32).toString('hex');
  const bridgeToken = randomBytes(32).toString('hex');
  const defaultPython = process.platform === 'win32' ? '.venv/Scripts/python.exe' : '.venv/bin/python';
  const python = process.env.PRINT_TEST_PYTHON || path.join(project, defaultPython);
  const args = wechatLogin ? ['-m', 'miniprogram.tests.wechat_upstream_fixture']
    : ['-m', 'uvicorn', 'backend.app.main:app', '--host', '127.0.0.1', '--port', '0', '--no-use-colors'];
  const server = spawn(python, args, {
    cwd: project, windowsHide: true, stdio: ['ignore', 'ignore', 'pipe'],
    env: { ...process.env, PRINT_DATA_DIR: dir, ADMIN_TOKEN: token, AGENT_TOKEN: token,
      CAMPUS_PRINT_MINI_DEMO: '1', PRINT_MINI_HOST_MODE: hostMode || wechatLogin ? '1' : '0',
      PRINT_MINI_WECHAT_ENABLED: '0', PRINT_HOST_BRIDGE_TOKEN: hostMode ? bridgeToken : '',
      PRINT_MINI_WECHAT_APP_ID: wechatLogin ? ('wx' + '01'.repeat(8)) : '',
      PRINT_MINI_WECHAT_APP_SECRET: wechatLogin ? 'local-fixture-secret' : '',
      WECHAT_PAY_LIVE_ENABLED: '0', PRINT_PHYSICAL_TRIAL: '0', PRINT_TRIAL_AGENT_ID: '', PRINT_TRIAL_AGENT_TOKEN: '' },
  });
  let log = '';
  let spawnError;
  server.stderr.setEncoding('utf8').on('data', data => { log += data; });
  server.on('error', error => { spawnError = error; });
  t.after(async () => {
    if (server.pid && server.exitCode === null && server.signalCode === null) {
      const exited = once(server, 'exit');
      server.kill();
      await exited;
    }
    const target = fs.realpathSync(dir);
    assert.equal(path.dirname(target), tempRoot);
    assert.match(path.basename(target), /^campus-print-mini-test-[\w-]+$/);
    fs.rmSync(target, { force: true, recursive: true, maxRetries: 3 });
  });
  const origin = await until(() => {
    if (spawnError) throw spawnError;
    if (server.exitCode !== null) throw new Error(log);
    return log.match(/Uvicorn running on (http:\/\/127\.0\.0\.1:\d+)/)?.[1];
  }, 'Isolated print server failed to start.', 20000).catch(error => { throw new Error(error.message + '\n' + log); });
  async function agent(route, body) {
    const response = await fetch(origin + '/api/agent/' + route, {
      method: 'POST', headers: { Authorization: 'Bearer ' + token, 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    const result = await response.json();
    assert.equal(response.ok, true, JSON.stringify(result));
    return result;
  }
  async function exchange(subject) {
    const response = await fetch(origin + '/api/mini/host/session', { method: 'POST',
      headers: { Authorization: 'Bearer ' + bridgeToken, 'Content-Type': 'application/json' },
      body: JSON.stringify({ subject }) });
    const result = await response.json();
    assert.equal(response.ok, true, JSON.stringify(result));
    assert.equal(result.expires_in, 900);
    return result.token;
  }
  async function runSimulatorOnce(agentId) {
    const stateDir = path.join(dir, 'simulator');
    await promisify(execFile)(python, ['-m', 'agent.main', '--once'], {
      cwd: project, windowsHide: true, timeout: 20000,
      env: { ...process.env, AGENT_TOKEN: token, PRINT_API_URL: origin, PRINT_AGENT_ID: agentId,
        PRINT_AGENT_STATE_DIR: stateDir, PRINT_AGENT_MODE: 'simulator', PRINT_REAL_PRINT_ENABLED: '0',
        PRINT_SIMULATION_SECONDS: '0', PRINT_PDF_RETENTION_HOURS: '24' },
    });
    return stateDir;
  }
  return { origin, dir, agent, exchange, python, runSimulatorOnce };
}

function loadPage(name) {
  let definition;
  global.Page = page => { definition = page; };
  const target = path.join(mini, printPath(name) + '.js');
  delete require.cache[require.resolve(target)];
  require(target);
  const instance = { ...definition, data: structuredClone(definition.data) };
  instance.setData = (updates, callback) => {
    Object.assign(instance.data, updates);
    callback?.();
  };
  return instance;
}

// Replace only the WeChat platform APIs. Every HTTP request still reaches the real
// FastAPI service; the selected test files pass through its regular upload chain.
function wechat(origin, dir) {
  const storage = new Map();
  const state = { env: 'develop', platform: 'devtools', requests: [], navigations: [], previews: [] };
  const showListeners = new Set(), hideListeners = new Set();
  state.showApp = options => {
    state.entry = options;
    showListeners.forEach(callback => callback(options));
  };
  state.hideApp = () => hideListeners.forEach(callback => callback());
  const png = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jS1sAAAAASUVORK5CYII=', 'base64');
  const photo = path.join(dir, 'picture-from-camera');
  fs.writeFileSync(photo, png);
  const localFile = path.join(project, 'samples/demo-3-pages.pdf');
  state.file = { name: '课程资料.pdf', path: localFile, size: fs.statSync(localFile).size };
  function url(input) {
    const target = new URL(input);
    assert.ok(['127.0.0.1', 'localhost'].includes(target.hostname) || target.origin === hostOrigin,
      'Test attempted an unknown host. All approved URLs must be routed to the isolated server.');
    state.requests.push(target.pathname);
    return origin + target.pathname + target.search;
  }
  function handle(opts, operation) {
    Promise.resolve().then(operation).then(opts.success, error => opts.fail?.({ errMsg: error.message }))
      .finally(() => opts.complete?.());
  }
  const wx = {
    onAppShow: callback => showListeners.add(callback),
    onAppHide: callback => hideListeners.add(callback),
    getEnterOptionsSync: () => state.entry || {},
    getAccountInfoSync: () => ({ miniProgram: { envVersion: state.env } }),
    getDeviceInfo: () => ({ platform: state.platform }),
    getSystemInfoSync: () => ({ platform: state.platform }),
    getStorageSync: key => storage.get(key) || '',
    setStorageSync: (key, value) => storage.set(key, value),
    removeStorageSync: key => storage.delete(key),
    chooseMessageFile(opts) {
      if (state.file) opts.success({ tempFiles: [state.file] });
      else opts.fail({ errMsg: 'chooseMessageFile:fail cancel' });
    },
    chooseMedia(opts) { opts.success({ tempFiles: [{ tempFilePath: photo, size: png.length, fileType: 'image' }] }); },
    getImageInfo(opts) { opts.success({ width: 1, height: 1, type: 'png', path: opts.src }); },
    showToast(opts) { state.toast = opts.title; },
    showModal(opts) { opts.success?.({ confirm: true, cancel: false }); },
    navigateTo(opts) { state.navigations.push(opts.url); opts.success?.(); },
    navigateBack(opts) { state.backCount = (state.backCount || 0) + 1; opts.success?.(); },
    redirectTo(opts) { state.redirect = opts.url; opts.success?.(); },
    stopPullDownRefresh() {},
    request(opts) {
      handle(opts, async () => {
        const response = await fetch(url(opts.url), { method: opts.method, headers: { 'Content-Type': 'application/json', ...opts.header },
          body: opts.data && opts.method !== 'GET' ? JSON.stringify(opts.data) : undefined });
        return { statusCode: response.status, data: await response.json() };
      });
    },
    uploadFile(opts) {
      assert.equal(opts.timeout, 120000, 'The print subpackage must supply its own document upload timeout');
      handle(opts, async () => {
        const form = new FormData();
        Object.entries(opts.formData || {}).forEach(([key, value]) => form.append(key, value));
        form.append(opts.name, new Blob([fs.readFileSync(opts.filePath)]), 'wx-temporary-blob');
        const response = await fetch(url(opts.url), { method: 'POST', headers: opts.header, body: form });
        return { statusCode: response.status, data: await response.text() };
      });
      return { onProgressUpdate() {} };
    },
    downloadFile(opts) {
      handle(opts, async () => {
        const response = await fetch(url(opts.url), { headers: opts.header });
        const tempFilePath = path.join(dir, 'wx-preview-' + state.previews.length + '.pdf');
        fs.writeFileSync(tempFilePath, Buffer.from(await response.arrayBuffer()));
        return { statusCode: response.status, tempFilePath };
      });
    },
    openDocument(opts) {
      assert.equal(opts.fileType, 'pdf');
      const bytes = fs.readFileSync(opts.filePath);
      assert.equal(bytes.subarray(0, 5).toString(), '%PDF-');
      state.previews.push(bytes);
      opts.success?.({});
    },
  };
  return { wx, state, storage };
}

module.exports = {
  startBackend, wechat, loadPage, until, mini, printRoot, printPath, hostOrigin,
  chargingTestRoot, evIntegrationOptions,
};
