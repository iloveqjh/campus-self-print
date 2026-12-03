const { test } = require('node:test');
const assert = require('node:assert/strict');
const { createHash } = require('node:crypto');
const { execFile, execFileSync } = require('node:child_process');
const { promisify } = require('node:util');
const fs = require('node:fs');
const path = require('node:path');
const { startBackend, wechat, loadPage, until, mini, printPath, hostOrigin } = require('./wechat-local.cjs');
const api = require('../campus-print/utils/api');

const event = dataset => ({ currentTarget: { dataset } });
const input = value => ({ detail: { value } });

function navigatedQuery(state, page) {
  const url = new URL(state.navigations.at(-1), 'http://localhost');
  assert.equal(url.pathname, '/' + printPath(page));
  return Object.fromEntries(url.searchParams);
}

async function verifyBackgroundQueue(server, id) {
  // Reading SQLite without calling any API proves that neither a returning
  // student nor a print-agent request was needed to trigger reconciliation.
  await promisify(execFile)(server.python, ['-c', [
    'import pathlib, sqlite3, sys, time',
    'db = sqlite3.connect(pathlib.Path(sys.argv[1]).as_uri() + "?mode=ro", uri=True)',
    'deadline = time.monotonic() + 12',
    'while time.monotonic() < deadline:',
    '    status = db.execute("SELECT payment_status, print_status FROM orders WHERE id=?", (sys.argv[2],)).fetchone()',
    '    if status == ("simulated_paid", "queued"): break',
    '    time.sleep(0.1)',
    'else: raise AssertionError("Cashier confirmation was not reconciled: " + str(status))',
  ].join('\n'), path.join(server.dir, 'print.sqlite3'), id], { timeout: 16000, windowsHide: true });
}

function simulatorJobs(server, dir, id) {
  const result = execFileSync(server.python, ['-c', [
    'import json, pathlib, sqlite3, sys',
    'db = sqlite3.connect(pathlib.Path(sys.argv[1]).as_uri() + "?mode=ro", uri=True)',
    'rows = db.execute("SELECT task_json, phase FROM executions WHERE task_id=?", (sys.argv[2],)).fetchall()',
    'print(json.dumps([{"settings": json.loads(task)["settings"], "phase": phase} for task, phase in rows]))',
  ].join('\n'), path.join(dir, 'agent.sqlite3'), id], { encoding: 'utf8', windowsHide: true });
  return JSON.parse(result);
}

test('a phone can open the scanned page with the optional debug bridge unavailable', async t => {
  const config = { localDemo: true, developmentOrigin: 'http://127.0.0.1:8010', schoolOrigin: '' };
  const bridgeUnavailable = () => { throw new Error('bridge unavailable'); };
  let requests = 0;
  global.getApp = () => ({ campusPrint: config });
  global.wx = {
    getDeviceInfo: bridgeUnavailable, getEnterOptionsSync: bridgeUnavailable, onAppShow: bridgeUnavailable,
    request(options) {
      assert.equal(options.url, config.schoolOrigin + '/api/mini/capabilities');
      requests++;
      if (requests === 1) options.fail({ errMsg: 'request:fail timeout' });
      else options.success({ statusCode: 200, data: { wechat_login_available: true } });
    }
  };
  const page = loadPage('print');
  t.after(() => page.onUnload());
  page.onLoad({ scene: 'd%3Ddevice-test' });
  await page.onShow();
  assert.equal(page.scanId, 'device-test');
  assert.equal(page.data.loginTitle, '学校打印服务待配置');
  assert.equal(requests, 0);

  config.schoolOrigin = 'https://print.school.example';
  await page.checkLogin();
  assert.equal(page.data.loginTitle, '暂时无法连接打印服务');
  assert.equal(page.data.retryLoginCheck, true);
  await page.checkLogin();
  assert.equal(page.data.loginTitle, '登录自助打印');
  assert.equal(page.data.loginAvailable, true);
  assert.equal(page.data.retryLoginCheck, false);
  assert.equal(page.scanId, 'device-test');
});

test('student pages upload, quote, pay locally, and release exactly one matching simulator task', async t => {
  const server = await startBackend(t);
  const { wx, state } = wechat(server.origin, server.dir);
  global.wx = wx;
  let application;
  global.App = definition => { application = definition; };
  require('../app');
  global.getApp = () => application;
  const seededPoint = (await api.getPrintPoints()).find(point => point.mode === 'simulator');
  const sim = { agent_id: 'mini-test-simulator', mode: 'simulator', device_id: seededPoint.id };
  const physical = await server.agent('register', { agent_id: 'mini-test-queue', mode: 'windows', name: '测试实体点' });
  await t.test('refresh restores the scanned offline point and keeps the existing document and quote', async scanTest => {
    const page = loadPage('print');
    scanTest.after(() => page.onUnload());
    const query = { scene: encodeURIComponent('d=' + sim.device_id) };
    state.entry = { path: printPath('print'), query, scene: 1047 };
    page.onLoad(query);
    page.onShow();
    await until(() => !page.data.loading, 'Printer selection did not finish');
    assert.equal(page.data.point?.id, sim.device_id, JSON.stringify(page.data));
    await Promise.all([api.getOrders(), api.getOrders()]);
    assert.equal(state.requests.filter(route => route === '/api/mini/session').length, 1);
    assert.equal(page.data.fixedPoint, true);
    assert.equal(page.data.point.available, false);
    assert.equal(page.data.canRefreshPoint, true);
    assert.match(page.data.pointStatus, /离线/);
    await page.chooseFile();
    const offlineQuote = await until(() => page.data.quote, 'Offline print draft was not priced');
    await page.preview();
    assert.equal(createHash('sha256').update(state.previews.pop()).digest('hex'), offlineQuote.sha256);
    const fileId = page.data.file.id;
    await page.submit();
    assert.equal(page.data.createdId, '');
    assert.equal((await api.getOrders()).orders.length, 0);
    const registered = await server.agent('register', { agent_id: sim.agent_id, mode: sim.mode, name: '测试模拟点' });
    assert.equal(registered.device_id, sim.device_id);
    const template = fs.readFileSync(path.join(mini, printPath('print') + '.wxml'), 'utf8');
    assert.match(template, /bindtap="refreshPoint"/);
    await page.refreshPoint();
    assert.equal(page.data.point.id, sim.device_id);
    assert.equal(page.data.point.available, true);
    assert.equal(page.data.file.id, fileId);
    assert.equal(page.data.quote.id, offlineQuote.id);
  });

  const app = require('../app.json');
  assert.ok(app.pages.includes(printPath('print')));
  state.entry = { path: printPath('print'), query: {}, scene: 1001 };
  const page = loadPage('print');
  t.after(() => page.onUnload());
  page.onLoad({});
  page.onShow();
  await until(() => !page.data.loading, 'The student print page did not load.');
  assert.equal(page.data.fixedPoint, false);
  assert.equal(page.data.demo, true);
  assert.equal(page.data.point?.id, sim.device_id);
  assert.equal(state.redirect, undefined, 'A direct visit to printing must not require a redirect or QR code.');

  await t.test('the demo home loads the bundled sample without a picker and automatically quotes it', async sampleTest => {
    const template = fs.readFileSync(path.join(mini, printPath('print') + '.wxml'), 'utf8');
    assert.match(template, /<button\b[^>]*\bbindtap="loadSample"/);
    assert.equal(page.data.demoTools, true);
    assert.equal(page.data.file, null);
    sampleTest.mock.method(wx, 'chooseMessageFile', () => assert.fail('The demo sample must not open the file picker'));
    const send = wx.request;
    let quotedFile;
    sampleTest.mock.method(wx, 'request', options => {
      if (new URL(options.url).pathname === '/api/quotes') quotedFile = options.data.file_id;
      return send(options);
    });
    const calls = state.requests.length;
    await Promise.all([page.loadSample(), page.loadSample()]);
    const sampleQuote = await until(() => page.data.quote, 'The sample button did not automatically request a quote');
    assert.equal(state.requests.slice(calls).filter(route => route === '/api/mini/demo/sample').length, 1);
    assert.equal(page.data.file.name, '自助打印示例.pdf');
    assert.equal(page.data.file.page_count, 3);
    assert.equal(quotedFile, page.data.file.id);
    assert.equal(sampleQuote.page_count, 3);
    assert.equal(sampleQuote.amount_cents, 60);
    await page.preview();
    assert.equal(createHash('sha256').update(state.previews.pop()).digest('hex'), sampleQuote.sha256);
  });

  await t.test('photo selection without a filename and private preview', async () => {
    await page.choosePhoto();
    assert.equal(page.data.file.name, '照片.png');
    await until(() => page.data.quote, 'Photo quote did not finish');
    await page.preview();
    assert.equal(state.previews.length, 1, page.data.orderError);
  });

  await t.test('cancel keeps the selection; an invalid replacement clears the old printable quote', async () => {
    const previous = page.data.quote.id;
    const saved = state.file;
    state.file = null;
    await page.chooseFile();
    assert.equal(page.data.quote.id, previous);
    const invalid = path.join(server.dir, 'broken.pdf');
    fs.writeFileSync(invalid, 'Incomplete file');
    state.file = { name: '已损坏的文件.pdf', path: invalid, size: fs.statSync(invalid).size };
    try {
      await page.chooseFile();
      assert.equal(page.data.file, null);
      assert.equal(page.data.quote, null);
      assert.ok(page.data.fileError);
      assert.equal(page.data.retryName, '', 'A corrupt PDF must be replaced instead of offered for retry.');
    } finally { state.file = saved; }
  });

  await t.test('a temporary upload failure retries the same file once without reopening the picker or reusing a quote', async uploadTest => {
    const originalUpload = wx.uploadFile;
    const originalSelect = wx.chooseMessageFile;
    uploadTest.after(() => { wx.uploadFile = originalUpload; wx.chooseMessageFile = originalSelect; delete wx.getFileSystemManager; });
    await page.chooseFile();
    const previous = await until(() => page.data.quote, 'Previous draft was not quoted');
    const source = state.file;
    let attempts = 0, selections = 0, readable = true;
    wx.getFileSystemManager = () => ({ access(opts) {
      assert.equal(opts.path, source.path);
      if (readable) opts.success({}); else opts.fail({ errMsg: 'access:fail no such file' });
    } });
    wx.chooseMessageFile = opts => { selections++; return originalSelect(opts); };
    wx.uploadFile = opts => {
      assert.equal(opts.filePath, source.path);
      attempts++;
      if (attempts === 1) return opts.fail({ errMsg: 'uploadFile:fail timeout' });
      return originalUpload(opts);
    };
    await page.chooseFile();
    assert.equal(attempts, 1);
    assert.equal(page.data.retryName, source.name);
    assert.equal(page.data.file, null);
    assert.equal(page.data.quote, null);
    await page.submit();
    assert.equal(page.data.createdId, '');
    const message = page.data.fileError;
    state.file = null;
    try { await page.chooseFile(); } finally { state.file = source; }
    assert.equal(page.data.retryName, source.name);
    assert.equal(page.data.fileError, message);
    await Promise.all([page.retryUpload(), page.retryUpload()]);
    assert.equal(selections, 2, 'Retry must bypass the picker');
    assert.equal(attempts, 2, 'A double tap must make only one retry');
    assert.equal(page.data.retryName, '');
    const fresh = await until(() => page.data.quote, 'Retry did not request a new quote');
    assert.notEqual(fresh.id, previous.id);
    wx.uploadFile = opts => {
      attempts++;
      opts.success({ statusCode: 503, data: { detail: '转换服务暂时繁忙。' } });
    };
    await page.chooseFile();
    assert.equal(page.data.retryName, source.name);
    readable = false;
    await page.retryUpload();
    assert.equal(attempts, 3, 'An inaccessible temporary path must not trigger another transfer');
    assert.equal(page.data.retryName, '');
    assert.match(page.data.fileError, /重新选择/);
    assert.equal(page.data.quote, null);
  });

  for (const format of ['DOC', 'DOCX']) {
    const sample = process.env['PRINT_MINI_TEST_' + format];
    await t.test(format + ' from WeChat chat keeps its original name and converts to a preview PDF', {
      skip: sample ? false : 'Set PRINT_MINI_TEST_' + format + ' to a real fixture and configure PRINT_SOFFICE',
    }, async () => {
      const file = state.file;
      state.file = { name: '课程资料.' + format.toLowerCase(), path: path.resolve(sample), size: fs.statSync(sample).size };
      try {
        await page.chooseFile();
        assert.equal(page.data.file.name, state.file.name, page.data.fileError);
        assert.equal(page.data.file.converted_to_pdf, true);
        await until(() => page.data.quote, 'Word quote did not finish');
        const before = state.previews.length;
        await page.preview();
        assert.equal(state.previews.length, before + 1, page.data.orderError);
      } finally { state.file = file; }
    });
  }

  const target = await server.agent('register', { agent_id: 'scanned-cashier-point', mode: 'simulator', name: '扫码联调点' });
  assert.notEqual(target.device_id, sim.device_id);
  const scan = loadPage('print');
  t.after(() => scan.onUnload());
  state.entry = { path: printPath('print'), query: { scene: 'd%3D' + target.device_id }, scene: 1047 };
  scan.onLoad(state.entry.query);
  await scan.onShow();
  await until(() => scan.data.point?.id === target.device_id, 'Scan must lock the selected queue');
  assert.equal(scan.data.fixedPoint, true);
  assert.equal(scan.data.localUploadAvailable, true);
  await scan.openLocalUpload();
  const picker = loadPage('local-upload');
  picker.onLoad(navigatedQuery(state, 'local-upload'));
  const pickerUrl = new URL(picker.data.url);
  assert.equal(pickerUrl.pathname, '/mini-local-upload/index.html');
  assert.equal(pickerUrl.search, '');
  scan.onHide();
  const form = new FormData();
  form.append('file', new Blob([fs.readFileSync(path.join(mini, '../samples/demo-3-pages.pdf'))]), '手机文件.pdf');
  const upload = await fetch(server.origin + '/api/mini/local-upload/file', {
    method: 'POST', headers: { 'X-Print-Upload-Ticket': pickerUrl.hash.slice(1) }, body: form
  });
  assert.equal(upload.status, 201, await upload.text());
  const beforePickerReturn = state.backCount || 0;
  picker.backToPrint();
  assert.equal(state.backCount, beforePickerReturn + 1);
  await scan.onShow();
  assert.equal(scan.data.file?.name, '手机文件.pdf', scan.data.fileError);
  await until(() => scan.data.quote?.page_count === 3, 'Original PDF was not quoted');
  scan.changePages(input('99'));
  assert.equal(scan.data.quote, null);
  await until(() => scan.data.quoteError, 'Invalid pages were not reported');
  scan.changePages(input('1,3'));
  scan.changeCopies(event({ step: 1 }));
  scan.changeDuplex(event({ value: 'double' }));
  const quote = await until(() => scan.data.quote, 'Changed settings were not quoted');
  assert.deepEqual([quote.pages, quote.copies, quote.duplex, quote.sheets, quote.amount_cents], ['1,3', 2, true, 2, 60]);
  await scan.preview();
  assert.equal(createHash('sha256').update(state.previews.at(-1)).digest('hex'), quote.sha256);
  await Promise.all([scan.submit(), scan.submit()]);
  const id = scan.data.createdId;
  assert.ok(id, scan.data.orderError);
  const orderQuery = navigatedQuery(state, 'orders');
  assert.deepEqual(orderQuery, { id, cashier: '1' });
  scan.onHide();
  assert.equal((await api.getOrders()).orders.length, 1);
  assert.equal((await server.agent('tasks/claim', target)).task, null);

  const orders = loadPage('orders');
  t.after(() => orders.onUnload());
  orders.onLoad(orderQuery);
  await orders.onShow();
  assert.equal(orders.data.detail?.id, id, orders.data.error);
  assert.equal(orders.data.detail.canReport, false);
  const first = navigatedQuery(state, 'cashier');
  assert.equal(first.order, id);
  assert.ok(first.token);
  const repeated = await api.createCashierOrder({ quote_id: quote.id, device_id: target.device_id });
  assert.deepEqual(repeated, { order_id: id, token: first.token });
  orders.onHide();
  const cancelled = loadPage('cashier');
  cancelled.onLoad(first);
  await cancelled.onShow();
  assert.equal(cancelled.data.number, orders.data.detail.number);
  assert.equal(cancelled.data.amount, (quote.amount_cents / 100).toFixed(2));
  assert.equal(cancelled.data.status, 'pending');
  const beforeCashierReturn = state.backCount;
  await cancelled.leave();
  cancelled.onUnload();
  assert.equal(state.backCount, beforeCashierReturn + 1);
  await orders.onShow();
  assert.equal(orders.data.detail.payment_status, 'unpaid');
  assert.equal(orders.data.detail.print_status, 'awaiting_payment');
  assert.equal(orders.data.detail.device_id, target.device_id);
  assert.equal((await server.agent('tasks/claim', target)).task, null);
  await assert.rejects(api.payDemoOrder(id), error => error.status === 409);
  const beforeRetry = state.navigations.length;
  await Promise.all([orders.pay(), orders.pay()]);
  assert.equal(state.navigations.length, beforeRetry + 1);
  const next = navigatedQuery(state, 'cashier');
  assert.deepEqual(next, first, 'Reopening the cashier should keep the same pending order and token');
  orders.onHide();
  const cashier = loadPage('cashier');
  cashier.onLoad(next);
  await cashier.onShow();
  const beforePaidReturn = state.backCount;
  await Promise.all([cashier.pay(), cashier.pay()]);
  assert.equal(state.backCount, beforePaidReturn + 1);
  assert.equal(state.requests.filter(route => route.endsWith('/' + next.token + '/pay')).length, 1);
  cashier.onUnload();
  orders.onUnload();
  const callsAtExit = state.requests.length;
  await verifyBackgroundQueue(server, id);
  assert.equal(state.requests.length, callsAtExit, 'Closed student pages must not be responsible for dispatch');

  const scanAgain = loadPage('print');
  t.after(() => scanAgain.onUnload());
  scanAgain.onLoad({ device: target.device_id });
  await scanAgain.onShow();
  await until(() => scanAgain.data.pendingPrint, 'The scanned point did not offer the in-progress order');
  assert.deepEqual(scanAgain.data.pendingPrint, { id, label: '排队中' });
  scanAgain.openPendingPrint();
  assert.deepEqual(navigatedQuery(state, 'orders'), { id });

  assert.equal((await server.agent('tasks/claim', sim)).task, null, 'Another print point cannot claim this order');
  const simulatorDir = await server.runSimulatorOnce(target.agent_id);
  const receipt = await fetch(server.origin + '/api/mini/cashier/mock/' + next.token + '/pay', { method: 'POST' });
  assert.equal(receipt.status, 200, 'A repeated platform receipt must be idempotent');
  assert.equal((await receipt.json()).status, 'paid');
  await server.runSimulatorOnce(target.agent_id);
  const jobs = simulatorJobs(server, simulatorDir, id);
  assert.equal(jobs.length, 1, 'Cashier and print agent retries must not start a second execution');
  assert.equal(jobs[0].phase, 'completed');
  assert.deepEqual([jobs[0].settings.copies, jobs[0].settings.duplex], [2, true]);
  const printedFiles = fs.readdirSync(simulatorDir).filter(name => name.endsWith('.pdf'));
  assert.equal(printedFiles.length, 1);
  const output = fs.readFileSync(path.join(simulatorDir, printedFiles[0]));
  assert.equal(createHash('sha256').update(output).digest('hex'), quote.sha256);
  const reopened = loadPage('orders');
  t.after(() => reopened.onUnload());
  reopened.onLoad({ id });
  await reopened.onShow();
  assert.equal(reopened.data.detail.print_status, 'simulated');
  assert.equal(reopened.data.detail.payment_status, 'simulated_paid');
  assert.equal(reopened.data.detail.canReport, true);
  reopened.toggleFeedback();
  reopened.selectFeedbackReason(input('no_output'));
  await reopened.submitFeedback();
  assert.deepEqual(reopened.data.detail.feedback, { status: 'open', reason: 'no_output' });
  assert.equal((await api.getOrders()).orders.length, 1);
  await scanAgain.onShow();
  assert.equal(scanAgain.data.pendingPrint, null, 'A finished order no longer takes space on the entry page');

  await t.test('the demo home opens teacher management and shows the exact sample order after printing', async teacherTest => {
    state.entry = { path: printPath('print'), query: {}, scene: 1001 };
    await page.onShow();
    await until(() => page.data.canManage, 'Teacher management did not become available on the demo home');
    page.openManagement();
    assert.deepEqual(navigatedQuery(state, 'admin'), {});
    const management = loadPage('admin');
    teacherTest.after(() => management.onUnload());
    management.onLoad({});
    await management.onShow();
    assert.equal(management.data.allowed, true, management.data.error);
    assert.equal(management.data.demoWorkspace, true);
    assert.equal(management.data.pairAvailable, false);
    assert.ok(management.data.devices.some(device => device.id === target.device_id));
    assert.ok(!management.data.devices.some(device => device.id === physical.device_id));
    await management.selectSection(event({ section: 'orders' }));
    management.changeSearch(input(reopened.data.detail.number));
    await management.search();
    assert.deepEqual(management.data.list.map(order => order.id), [id]);
    await management.selectOrder(event({ id }));
    assert.equal(management.data.detail.number, reopened.data.detail.number);
    assert.equal(management.data.detail.device_id, target.device_id);
    assert.equal(management.data.detail.print_status, 'simulated');
    assert.ok(!('file_name' in management.data.detail));
  });

  assert.equal(state.requests.filter(route => route === '/api/mini/session').length, 1);
  const other = await fetch(server.origin + '/api/mini/session', { method: 'POST' }).then(response => response.json());
  for (const route of ['/api/orders/' + id, '/api/mini/cashier/orders/' + id, quote.preview_url]) {
    const response = await fetch(server.origin + route, { headers: { 'X-Session-Token': other.token } });
    assert.equal(response.status, 404, 'Another guest must not read private orders or their print files.');
  }

  state.entry = { path: printPath('print'), query: { scene: physical.device_id }, scene: 1047 };
  page.onShow();
  assert.equal(state.redirect, '/' + printPath('print') + '?device=' + physical.device_id);

  const physicalPage = loadPage('print');
  t.after(() => physicalPage.onUnload());
  physicalPage.onLoad({ device: physical.device_id });
  await until(() => !physicalPage.data.loading, 'Physical printer selection did not finish');
  assert.equal(physicalPage.data.point?.id, physical.device_id);
  assert.equal(physicalPage.data.createdId, '');
  assert.equal(physicalPage.data.file, null);
  assert.equal(physicalPage.data.demo, false);
  assert.match(physicalPage.data.pointStatus, /支付待开通/);
  await physicalPage.chooseFile();
  const physicalQuote = await until(() => physicalPage.data.quote, 'Physical preview did not finish');
  await physicalPage.submit();
  assert.equal(physicalPage.data.createdId, '');
  await assert.rejects(api.createDemoOrder({ quote_id: physicalQuote.id, device_id: physical.device_id }));
  await assert.rejects(api.createCashierOrder({ quote_id: physicalQuote.id, device_id: physical.device_id }));
  assert.equal((await api.getOrders()).orders.length, 1);

  for (const environment of ['trial', 'release']) {
    state.env = environment;
    assert.equal(api.canSimulate(), false);
    await assert.rejects(api.payDemoOrder(id));
    const blocked = loadPage('cashier');
    blocked.onLoad(next);
    const before = state.requests.length;
    await blocked.onShow();
    await blocked.pay();
    assert.equal(blocked.data.enabled, false);
    assert.equal(state.requests.length, before, 'A trial or release client must not contact the fake cashier');
    blocked.onUnload();
  }
  state.env = 'develop';
  state.platform = 'android';
  assert.equal(api.canSimulate(), false);
  state.platform = 'devtools';

  await t.test('an older simulated order keeps its original payment entry', async legacyTest => {
    const legacyQuote = await api.getQuote({ file_id: scan.data.file.id, pages: '1', copies: 1, duplex: false });
    const old = await api.createDemoOrder({ quote_id: legacyQuote.id, device_id: sim.device_id });
    const history = loadPage('orders');
    legacyTest.after(() => history.onUnload());
    history.onLoad({ id: old.id });
    await history.onShow();
    assert.equal(history.data.detail.canPay, true);
    const before = state.navigations.length;
    await history.pay();
    assert.equal(state.navigations.length, before);
    assert.equal(history.data.detail.payment_status, 'simulated_paid');
    assert.equal(history.data.detail.print_status, 'queued');
  });
});

test('the order page waits for reconciliation after the platform records a payment', async t => {
  let checkoutStatus = 'confirming';
  const order = { id: 'order-test', cashier_mode: 'local_mock', simulation: true, payment_provider: 'simulated',
    amount_cents: 60, payment_status: 'unpaid', print_status: 'awaiting_payment' };
  global.wx = {};
  t.mock.method(api, 'currentAccountKey', () => 'local-demo');
  t.mock.method(api, 'loginMode', () => 'demo');
  t.mock.method(api, 'canSimulate', () => true);
  t.mock.method(api, 'needsWechatValidation', () => false);
  t.mock.method(api, 'getCapabilities', async () => ({ simulation_available: true }));
  t.mock.method(api, 'getOrder', async () => ({ ...order }));
  t.mock.method(api, 'getCashierOrder', async () => ({ order_id: order.id, token: null, status: checkoutStatus }));
  const historicPay = t.mock.method(api, 'payDemoOrder', async () => assert.fail('Must not pay a cashier order directly'));
  const page = loadPage('orders');
  t.after(() => page.onUnload());
  page.onLoad({ id: order.id, cashier: '1' });
  await page.onShow();
  assert.equal(page.data.detail.status, '正在核对模拟付款');
  assert.equal(page.data.detail.canPay, false);
  assert.equal(page.data.detail.print_status, 'awaiting_payment');
  await page.pay();
  assert.equal(historicPay.mock.callCount(), 0);
  checkoutStatus = 'paid';
  Object.assign(order, { payment_status: 'simulated_paid', print_status: 'queued' });
  await page.reload();
  assert.equal(page.data.detail.status, '排队中');
  assert.equal(page.data.detail.canPay, false);
});

test('switching school accounts invalidates a pending upload retry before transmission', async t => {
  const server = await startBackend(t, { hostMode: true });
  const mockPayment = await fetch(server.origin + '/api/mini/cashier/mock/unused-local-ticket/pay', { method: 'POST' });
  assert.equal(mockPayment.status, 409, 'The school backend must reject mock payment even from localhost');
  const token = await server.exchange('student-a');
  const sample = await fetch(server.origin + '/api/mini/demo/sample', {
    method: 'POST', headers: { 'X-Session-Token': token },
  });
  assert.equal(sample.status, 409, 'A real school account must not receive local demo privileges');
  const access = await fetch(server.origin + '/api/mini/admin/access', { headers: { 'X-Session-Token': token } });
  assert.equal(access.status, 403);
  const { wx } = wechat(server.origin, server.dir);
  global.wx = wx;
  let subject = 'student-a';
  global.getApp = () => ({ campusPrint: { schoolOrigin: hostOrigin,
    getAccountKey: () => subject, getPrintSession: key => server.exchange(key) } });
  // A school with no physical queue can still run the preview and upload flow.
  const page = loadPage('print');
  t.after(() => page.onUnload());
  page.onLoad({});
  await page.onShow();
  await until(() => page.data.previewOnly, 'School preview entry did not load');
  assert.equal(page.data.demoTools, false);
  assert.equal(page.data.canManage, false);
  await page.loadSample();
  assert.equal(page.data.file, null);
  let uploads = 0, finish;
  wx.uploadFile = opts => { uploads++; opts.fail({ errMsg: 'uploadFile:fail network interrupted' }); };
  wx.getFileSystemManager = () => ({ access: opts => opts.success({}) });
  await page.choosePhoto();
  assert.equal(page.data.retryName, '已选照片');
  wx.getFileSystemManager = () => ({ access: opts => { finish = opts.success; } });
  const retry = page.retryUpload();
  assert.equal(typeof finish, 'function');
  subject = 'student-b';
  await page.onShow();
  finish({});
  await retry;
  assert.equal(uploads, 1);
  assert.equal(page.data.retryName, '');
  assert.equal(page.data.file, null);
  assert.equal(page.data.quote, null);
  await page.retryUpload();
  assert.equal(uploads, 1);
});
