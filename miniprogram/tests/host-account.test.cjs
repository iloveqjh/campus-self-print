const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { execFileSync } = require('node:child_process');
const { createHash, randomUUID } = require('node:crypto');
const { startBackend, wechat, loadPage, until, hostOrigin, mini, printPath } = require('./wechat-local.cjs');
const api = require('../campus-print/utils/api');

test('student order refreshes until physical output is confirmed and stops in the background', async t => {
  let status = 'queued';
  const timers = new Map();
  let nextTimer = 0;
  t.mock.method(global, 'setTimeout', (callback, delay) => {
    timers.set(++nextTimer, { callback, delay });
    return nextTimer;
  });
  t.mock.method(global, 'clearTimeout', id => timers.delete(id));
  t.mock.method(api, 'currentAccountKey', () => 'student');
  t.mock.method(api, 'getCapabilities', async () => ({}));
  t.mock.method(api, 'canSimulate', () => false);
  t.mock.method(api, 'needsWechatValidation', () => false);
  t.mock.method(api, 'loginMode', () => 'wechat');
  t.mock.method(api, 'getOrder', async id => ({ id, print_status: status, amount_cents: 20 }));
  global.wx = {};
  const page = loadPage('orders');

  async function tick(delay) {
    assert.equal(timers.size, 1);
    const [id, scheduled] = timers.entries().next().value;
    assert.equal(scheduled.delay, delay);
    timers.delete(id);
    await scheduled.callback();
  }

  page.onLoad({ id: 'order-test' });
  await page.onShow();
  status = 'submitted';
  await tick(5000);
  assert.equal(page.data.detail.status, '已发送到打印机');
  status = 'needs_confirmation';
  await tick(15000);
  assert.equal(page.data.detail.status, '等待核实');
  page.onHide();
  assert.equal(timers.size, 0);
  await page.onShow();
  status = 'completed';
  await tick(15000);
  assert.equal(page.data.detail.status, '已确认出纸');
  assert.equal(timers.size, 0);
  page.onUnload();
});

test('host menu previews with no physical queues and an unknown scanned point cannot accept a file', async t => {
  const server = await startBackend(t, { hostMode: true });
  const { wx, state } = wechat(server.origin, server.dir);
  state.platform = 'ios';
  state.env = 'release';
  global.wx = wx;
  global.getApp = () => ({ campusPrint: { schoolOrigin: hostOrigin,
    getAccountKey: () => 'student-menu', getPrintSession: subject => server.exchange(subject) } });
  const menu = loadPage('print');
  t.after(() => menu.onUnload());
  menu.onLoad({});
  await menu.onShow();
  await until(() => !menu.data.loading, 'Fresh school print service did not load');
  assert.equal(menu.data.loggedIn, true);
  assert.equal(menu.data.point, null);
  assert.equal(menu.data.previewOnly, true);
  await menu.chooseFile();
  const quote = await until(() => menu.data.quote, 'Missing price for a file uploaded from the menu');
  assert.equal(quote.page_count, 3);
  assert.equal(quote.amount_cents, 60);
  await menu.preview();
  assert.equal(state.previews.length, 1);
  const requestsBeforeSubmit = state.requests.length;
  await menu.submit();
  assert.equal(state.requests.length, requestsBeforeSubmit, 'Preview-only actions cannot request payment or create an order.');
  assert.equal(menu.data.createdId, '');
  assert.equal((await api.getOrders()).orders.length, 0);

  const physical = await server.agent('register', { agent_id: 'menu-preview-test', mode: 'windows', name: '测试打印点' });
  await menu.refreshPoint();
  assert.equal(menu.data.previewOnly, false);
  assert.equal(menu.data.point?.id, physical.device_id);
  assert.equal(menu.data.quote.id, quote.id);
  assert.equal(menu.data.file?.name, state.file.name);
  const invalid = loadPage('print');
  t.after(() => invalid.onUnload());
  invalid.onLoad({ scene: 'd=missing-printer' });
  await invalid.onShow();
  await until(() => !invalid.data.loading, 'Scan validation did not finish');
  assert.equal(invalid.data.fixedPoint, true);
  assert.equal(invalid.data.point, null);
  assert.equal(invalid.data.previewOnly, false);
  assert.match(invalid.data.pointStatus, /重新扫码/);
  const markup = fs.readFileSync(path.join(__dirname, '../campus-print/pages/print/index.wxml'), 'utf8');
  assert.match(markup, /<view wx:if="{{\(point \|\| previewOnly\) && !loading && !setupError && !createdId}}" class="card source-card">/,
    'The upload controls must also be hidden when a scanned point cannot be resolved.');
  const requestsBeforePicking = state.requests.length;
  wx.chooseMessageFile = () => assert.fail('An invalid print-point code must not open the file picker.');
  await invalid.chooseFile();
  assert.equal(invalid.data.fileError, '');
  assert.equal(invalid.data.file, null);
  assert.equal(state.requests.length, requestsBeforePicking);
});

// Hosted checkout is closed until the school supplies its payment contract.
// Represent one historical order so account isolation can be checked end-to-end.
function historicalOrder(server, quote, deviceId) {
  const id = randomUUID().replaceAll('-', '');
  const fixture = [
    'import sqlite3,sys',
    'db, order_id, quote_id, device_id = sys.argv[1:]',
    'with sqlite3.connect(db) as conn:',
    '    conn.execute("""INSERT INTO orders (id,number,owner,quote_id,device_id,mode,release_mode,payment_status,print_status,created_at,updated_at,charged_amount_cents,payment_provider)',
    '        SELECT ?,?,owner,id,?,\'onsite\',\'immediate\',\'closed\',\'cancelled\',created_at,created_at,amount_cents,\'simulated\' FROM quotes WHERE id=?""",',
    '        (order_id, "QA-" + order_id, device_id, quote_id))',
  ].join('\n');
  execFileSync(server.python, ['-c', fixture, path.join(server.dir, 'print.sqlite3'), id, quote.id, deviceId], { windowsHide: true });
  return id;
}

test('a WeChat scan logs in, quotes and opens the final PDF, and stops before charging or dispatch', async t => {
  const server = await startBackend(t, { wechatLogin: true });
  const otherPoint = await server.agent('register', { agent_id: 'wx-floor-one', mode: 'windows', name: '一楼打印点' });
  const target = await server.agent('register', { agent_id: 'wx-floor-two', mode: 'windows', name: '二楼打印点' });
  const prefix = path.join(mini, 'campus-print') + path.sep;
  function device(user, failFirst = false) {
    // Launch a fresh Mini Program runtime on a different device. Only the test
    // server is shared; code, storage and navigation belong to the new client.
    for (const file of Object.keys(require.cache)) {
      if (file.startsWith(prefix)) delete require.cache[file];
    }
    const { wx, state } = wechat(server.origin, server.dir);
    global.wx = wx;
    const app = { campusPrint: { schoolOrigin: hostOrigin } };
    global.getApp = () => app;
    state.env = 'release';
    state.platform = 'android';
    state.loginCalls = 0;
    wx.login = options => {
      state.loginCalls++;
      if ((failFirst && state.loginCalls === 1) || state.failNextLogin) {
        state.failNextLogin = false;
        options.fail({ errMsg: 'login:fail fixture offline' });
      } else {
        options.success({ code: 'qa-' + user + '-' + randomUUID().replaceAll('-', '') });
      }
    };
    return { state, service: require('../campus-print/utils/api') };
  }
  const { state, service } = device('a', true);
  const page = loadPage('print');
  t.after(() => page.onUnload());
  const query = { scene: encodeURIComponent('d=' + target.device_id) };
  state.entry = { path: printPath('print'), query, scene: 1047 };
  page.onLoad(query);
  await page.onShow();
  await until(() => page.data.loginAvailable, 'The scanned page did not offer WeChat login.');
  assert.equal(state.loginCalls, 0, 'Initial login should wait for the student to tap.');
  await page.openHostLogin();
  assert.equal(state.loginCalls, 1);
  assert.equal(page.data.loggedIn, false);
  await page.openHostLogin();
  await until(() => page.data.loggedIn && page.data.point, 'Retry did not resume at the scanned point.');
  assert.equal(page.data.point.id, target.device_id);
  assert.equal(page.data.fixedPoint, true);
  assert.equal(state.requests.includes('/api/mini/session'), false);
  assert.equal(state.requests.includes('/api/mini/wechat/session'), true);
  const selected = process.env.PRINT_MINI_TEST_DOCX;
  if (selected) state.file = { name: '微信扫码课程资料.docx', path: path.resolve(selected), size: fs.statSync(selected).size };
  await page.chooseFile();
  assert.equal(page.data.file?.name, state.file.name, page.data.fileError);
  if (selected) assert.equal(page.data.file.converted_to_pdf, true);
  await until(() => page.data.quote, 'The uploaded file was not priced.');
  page.changePages({ detail: { value: '1' } });
  page.changeCopies({ currentTarget: { dataset: { step: 1 } } });
  page.changeDuplex({ currentTarget: { dataset: { value: 'double' } } });
  const quote = await until(() => page.data.quote, 'The edited settings were not priced.');
  assert.equal(quote.amount_cents, 30);
  assert.equal(quote.sheets, 2);
  await page.preview();
  assert.equal(createHash('sha256').update(state.previews.at(-1)).digest('hex'), quote.sha256);
  page.onHide();
  state.hideApp();
  state.showApp({ path: printPath('print'), query: {}, scene: 1001 });
  state.failNextLogin = true;
  await page.onShow();
  assert.equal(page.data.hidePrivate, true, 'Revalidation failure must not reveal a prior student’s draft.');
  assert.ok(page.data.resumeError, 'A transient error should offer the student a retry.');
  await page.onShow();
  await until(() => !page.data.refreshingPoint, 'Returning from PDF preview did not restore the print point.');
  assert.equal(page.data.point.id, target.device_id);
  assert.equal(page.data.hidePrivate, false);
  assert.equal(page.data.quote?.id, quote.id, 'The PDF viewer must return to the same confirmed settings.');
  assert.match(page.data.pointStatus, /支付.*开通|收款.*开通/);
  const previousRequests = state.requests.length;
  await page.submit();
  assert.equal(state.requests.length, previousRequests);
  assert.equal((await service.getOrders()).orders.length, 0);
  const points = await service.getPrintPoints();
  assert.equal(points.find(point => point.id === target.device_id).queue_count, 0);
  assert.equal((await server.agent('tasks/claim', target)).task, null);
  assert.equal((await server.agent('tasks/claim', otherPoint)).task, null);
  const historical = historicalOrder(server, quote, target.device_id);
  const route = printPath('orders');
  const second = device('b');
  second.state.entry = { path: route, query: { id: historical }, scene: 1001 };
  const privateOrders = loadPage('orders');
  t.after(() => privateOrders.onUnload());
  privateOrders.onLoad({ id: historical });
  await privateOrders.onShow();
  await until(() => privateOrders.data.loginAvailable, 'New device cannot begin WeChat login.');
  await privateOrders.openHostLogin();
  await until(() => privateOrders.data.loggedIn && !privateOrders.data.loading, 'Second device did not finish account lookup.');
  assert.equal(privateOrders.data.detail, null);
  assert.equal((await second.service.getOrders()).orders.length, 0);
  await assert.rejects(second.service.openPreview(quote.preview_url));
  const original = device('a');
  original.state.entry = { path: route, query: { id: historical }, scene: 1001 };
  const myOrders = loadPage('orders');
  t.after(() => myOrders.onUnload());
  myOrders.onLoad({ id: historical });
  await myOrders.onShow();
  await until(() => myOrders.data.loginAvailable, 'Returning student cannot start WeChat login.');
  await myOrders.openHostLogin();
  await until(() => myOrders.data.detail, 'First login dropped the linked order ID.');
  assert.equal(myOrders.data.detail.id, historical);
  assert.equal((await original.service.getOrders()).orders[0].id, historical);

  const scan = { path: printPath('print'), query, scene: 1047 };
  original.state.showApp(scan);
  const scannedPage = loadPage('print');
  t.after(() => scannedPage.onUnload());
  scannedPage.onLoad(query);
  await scannedPage.onShow();
  await until(() => scannedPage.data.point, 'Returning student could not open this print point.');
  const history = loadPage('orders');
  t.after(() => history.onUnload());
  history.onLoad({ id: historical });
  await history.onShow();
  assert.equal(original.state.redirect, undefined, 'Opening order history must keep the current route.');
  history.onHide();
  original.state.hideApp();
  original.state.showApp(scan);
  await history.onShow();
  assert.equal(original.state.redirect, '/' + printPath('print') + '?device=' + target.device_id,
    'Scanning the identical code again from an order should reopen that print point.');
});

test('only a paired WeChat teacher can enter management, inspect orders and pause a device', async t => {
  const prefix = path.join(mini, 'campus-print') + path.sep;
  for (const file of Object.keys(require.cache)) if (file.startsWith(prefix)) delete require.cache[file];
  const server = await startBackend(t, { wechatLogin: true });
  const target = await server.agent('register', { agent_id: 'managed-queue', mode: 'windows', name: '教师验收队列' });
  const { wx, state } = wechat(server.origin, server.dir);
  global.wx = wx;
  global.getApp = () => ({ campusPrint: { schoolOrigin: hostOrigin } });
  state.env = 'release';
  state.platform = 'android';
  let user = 'a';
  wx.login = options => options.success({ code: 'qa-' + user + '-' + randomUUID().replaceAll('-', '') });
  let copied = '';
  wx.setClipboardData = options => { copied = options.data; };

  const admin = loadPage('admin');
  t.after(() => admin.onUnload());
  admin.onLoad({ pair: '1' });
  await admin.onShow();
  await until(() => admin.data.loginAvailable, 'Direct teacher link must support login');
  await admin.openHostLogin();
  assert.equal(admin.data.denied, true);
  assert.equal(admin.data.pairAvailable, true);
  admin.copyPairingCode();
  assert.match(copied, /^[0-9a-f]{64}$/);
  const service = require('../campus-print/utils/api');
  assert.deepEqual(await service.getAdminAccess(), { allowed: false });
  await assert.rejects(service.getAdminOverview(), err => err.status === 403);

  const menu = loadPage('print');
  t.after(() => menu.onUnload());
  menu.onLoad({ device: target.device_id });
  await menu.onShow();
  await menu.checkManagement();
  assert.equal(menu.data.canManage, false);
  await until(() => menu.data.point, 'Student print point should remain accessible');
  await menu.chooseFile();
  const quote = await until(() => menu.data.quote, 'Student print quote did not complete');
  const historical = historicalOrder(server, quote, target.device_id);

  const grants = path.join(server.dir, 'mini-admin-accounts.txt');
  fs.writeFileSync(grants, copied + '\n');
  await menu.onPullDownRefresh();
  assert.equal(menu.data.canManage, true);
  menu.openManagement();
  assert.ok(state.navigations.includes('/' + printPath('admin')));
  await admin.reload();
  assert.equal(admin.data.allowed, true);
  assert.equal(admin.data.pairAvailable, false);
  const queue = () => admin.data.devices.find(item => item.id === target.device_id);
  assert.ok(queue().online);
  const picked = id => ({ currentTarget: { dataset: { id } } });
  wx.showModal = options => options.success({ confirm: false });
  await admin.toggleDevice(picked(target.device_id));
  assert.equal(queue().paused, false);
  wx.showModal = options => options.success({ confirm: true });
  await admin.toggleDevice(picked(target.device_id));
  assert.equal(queue().paused, true);
  await admin.toggleDevice(picked(target.device_id));
  assert.equal(queue().paused, false);
  const section = value => ({ currentTarget: { dataset: { section: value } } });
  await admin.selectSection(section('orders'));
  assert.equal(admin.data.list[0].id, historical);
  await admin.toggleAttention();
  assert.equal(admin.data.list.length, 0, 'Cancelled historical order does not need attention');
  await admin.toggleAttention();
  admin.changeSearch({ detail: { value: 'QA-' + historical } });
  await admin.search();
  await admin.selectOrder(picked(historical));
  assert.equal(admin.data.detail.statusLabel, '已取消');
  assert.equal(admin.data.detail.device_name, '教师验收队列');
  assert.ok(!('file_name' in admin.data.detail));

  // A completed order still needs attention if the student reports a print issue.
  execFileSync(server.python, ['-c', [
    'import sqlite3,sys',
    'with sqlite3.connect(sys.argv[1]) as conn:',
    '    conn.execute("UPDATE orders SET print_status=?, payment_status=? WHERE id=?", ("completed","wechat_paid",sys.argv[2]))'
  ].join('\n'), path.join(server.dir, 'print.sqlite3'), historical], { windowsHide: true });
  await service.createOrderFeedback(historical, 'partial');
  await admin.selectSection(section('devices'));
  assert.equal(admin.data.pendingFeedback, 1);
  await admin.showAttentionOrders();
  assert.equal(admin.data.attention, true);
  assert.deepEqual(admin.data.list.map(order => order.id), [historical]);
  assert.equal(admin.data.list[0].pendingFeedback, true);
  await admin.selectOrder(picked(historical));
  assert.equal(admin.data.detail.feedbackReason, '少页或卡纸');
  assert.equal(admin.data.detail.can_confirm_failed, false, 'Feedback does not change the confirmed print result');

  // Represent an earlier physical job with no confirmed paper output.
  execFileSync(server.python, ['-c', [
    'import sqlite3,sys',
    'with sqlite3.connect(sys.argv[1]) as conn:',
    '    conn.execute("UPDATE orders SET print_status=?, payment_provider=? WHERE id=?", ("needs_confirmation","trial",sys.argv[2]))'
  ].join('\n'), path.join(server.dir, 'print.sqlite3'), historical], { windowsHide: true });
  await admin.reload();
  assert.equal(admin.data.detail.can_confirm_completed, false, 'Physical completion requires printer-side evidence');
  assert.equal(admin.data.detail.can_confirm_failed, true);
  execFileSync(server.python, ['-c', [
    'import sqlite3,sys',
    'with sqlite3.connect(sys.argv[1]) as conn:',
    '    conn.execute("""INSERT INTO executions (id,task_id,device_id,agent_id,lease_token,status,lease_expires_at,created_at,updated_at)',
    '        SELECT ?,id,device_id,?,?,?,updated_at,created_at,updated_at FROM orders WHERE id=?""",',
    '        ("qa-history", "managed-queue", "fixture-lease", "submitted", sys.argv[2]))'
  ].join('\n'), path.join(server.dir, 'print.sqlite3'), historical], { windowsHide: true });
  const stale = loadPage('admin');
  t.after(() => stale.onUnload());
  stale.onLoad({});
  await stale.onShow();
  await stale.selectSection(section('orders'));
  await stale.toggleAttention();
  assert.equal(stale.data.list[0].id, historical);
  await stale.selectOrder(picked(historical));
  assert.equal(stale.data.detail.can_confirm_completed, true);
  const failure = { currentTarget: { dataset: { outcome: 'failed' } } };
  await admin.resolveOrder(failure);
  assert.match(admin.data.actionError, /原因/);
  admin.changeReason({ detail: { value: '现场核对无出纸' } });
  wx.showModal = options => options.success({ confirm: false });
  await admin.resolveOrder(failure);
  assert.equal(admin.data.detail.can_confirm_failed, true);
  wx.showModal = options => options.success({ confirm: true });
  await admin.resolveOrder(failure);
  assert.equal(admin.data.detail.print_status, 'failed');
  assert.equal(admin.data.detail.can_confirm_failed, false);
  stale.changeReason({ detail: { value: '另一位老师同时操作' } });
  await stale.resolveOrder({ currentTarget: { dataset: { outcome: 'completed' } } });
  assert.match(stale.data.actionError, /最新/);
  assert.equal(stale.data.detail.can_confirm_failed, false);

  fs.writeFileSync(grants, '');
  await admin.reload();
  assert.equal(admin.data.allowed, false);
  assert.equal(admin.data.detail, null, 'Revoking access must remove retained private details');
  assert.equal(admin.data.pendingFeedback, 0, 'Revoking access must clear the feedback notice');
  fs.writeFileSync(grants, copied + '\n');
  await admin.reload();
  let closeModal;
  wx.showModal = options => { closeModal = options.success; };
  const pending = admin.toggleDevice(picked(target.device_id));
  assert.equal(typeof closeModal, 'function');
  admin.onHide();
  menu.onHide();
  state.hideApp();
  user = 'b';
  assert.equal(admin.data.devices.length, 0);
  assert.equal(admin.data.pairAvailable, false);
  closeModal({ confirm: true });
  await pending;
  await admin.onShow();
  assert.equal(admin.data.denied, true);
  assert.equal(admin.data.list.length, 0);
  assert.equal(admin.data.allowed, false);
  await menu.onShow();
  await menu.checkManagement();
  assert.equal(menu.data.canManage, false);
  assert.equal((await service.getPrintPoints()).find(point => point.id === target.device_id).paused, false);
});

test('existing host login controls private files and retained student pages across account switches', async t => {
  const server = await startBackend(t, { hostMode: true });
  const { wx, state, storage } = wechat(server.origin, server.dir);
  global.wx = wx;
  state.platform = 'android';
  state.env = 'release';
  state.entry = { path: 'pages/wallet/index', query: { device: 'unrelated-host-value' }, scene: 1001 };
  global.getApp = () => ({ campusPrint: {} });
  for (const name of ['print', 'orders']) {
    const unavailable = loadPage(name);
    unavailable.onLoad({});
    await unavailable.onShow();
    assert.equal(unavailable.data.loggedIn, false);
    assert.equal(unavailable.data.loginAvailable, false);
    const markup = fs.readFileSync(path.join(__dirname, '../campus-print/pages', name, 'index.wxml'), 'utf8');
    assert.match(markup, /<button\b[^>]*wx:if="{{loginAvailable}}"[^>]*bindtap="openHostLogin"/);
    unavailable.onUnload();
  }
  let user = '';
  let openedLogin = false;
  let tokenForA = '';
  const host = { campusPrint: {
    schoolOrigin: hostOrigin,
    getAccountKey: () => user,
    getPrintSession: async subject => {
      assert.equal(subject, user);
      const token = await server.exchange(subject);
      if (user === 'student-a') tokenForA = token;
      return token;
    },
    openLogin: () => { openedLogin = true; },
  } };
  global.getApp = () => host;
  const physical = await server.agent('register', { agent_id: 'host-demo-printer', mode: 'windows', name: '校内打印点' });
  const page = loadPage('print');
  t.after(() => page.onUnload());
  page.onLoad({ device: physical.device_id });
  await page.onShow();
  assert.equal(page.data.loggedIn, false);
  assert.equal(page.data.loginAvailable, true);
  assert.equal(api.canSimulate(), false);
  await page.openHostLogin();
  assert.equal(openedLogin, true);
  await assert.rejects(api.getOrders());
  const guest = await fetch(server.origin + '/api/mini/session', { method: 'POST' });
  assert.equal(guest.ok, false);

  user = 'student-a';
  await page.onShow();
  assert.equal(page.data.point?.id, physical.device_id);
  assert.equal(page.data.loggedIn, true);
  assert.equal(state.redirect, undefined, 'The wallet entry must not redirect the host.');
  state.file.name = '学生甲的文档.pdf';
  await page.chooseFile();
  const quote = await until(() => page.data.quote, 'Host user A could not create a print preview.');
  assert.equal(page.data.file.name, state.file.name);
  await page.preview();
  assert.equal(state.previews.length, 1);
  assert.match(tokenForA, /^cp1\.[\w-]{43}$/);
  const id = historicalOrder(server, quote, physical.device_id);
  const orders = loadPage('orders');
  t.after(() => orders.onUnload());
  orders.onLoad({ id });
  await orders.onShow();
  assert.equal(orders.data.detail?.id, id, orders.data.error);
  assert.equal((await api.getOrders()).orders.length, 1);
  let finishPreview;
  const download = wx.downloadFile;
  wx.downloadFile = options => download({ ...options, success: result => {
    finishPreview = () => options.success(result);
  } });
  const previewForA = page.preview();
  await until(() => finishPreview, 'A’s preview was not ready for delivery.');
  page.onHide();
  orders.onHide();

  user = 'student-b';
  const switched = Promise.all([page.onShow(), orders.onShow()]);
  assert.equal(page.data.file, null, 'A stale file must be cleared before B’s asynchronous requests finish.');
  assert.equal(page.data.quote, null);
  assert.equal(orders.data.detail, null);
  wx.downloadFile = download;
  finishPreview();
  await Promise.all([switched, previewForA]);
  assert.equal(state.previews.length, 1, 'Do not open A’s already-downloaded file after switching to B.');
  assert.deepEqual((await api.getOrders()).orders, []);
  await assert.rejects(api.getOrder(id), error => error.status === 404);
  await assert.rejects(api.openPreview(quote.preview_url));
  assert.equal(state.previews.length, 1);
  assert.equal(state.requests.includes('/api/mini/session'), false, 'The embedded client never creates anonymous sessions.');
  assert.equal(storage.size, 0, 'School print sessions must stay out of guest storage.');

  user = 'student-a';
  await orders.onShow();
  assert.equal((await api.getOrders()).orders[0].id, id, 'A fresh session for the same school account restores its history.');
  user = '';
  await page.onShow();
  await orders.onShow();
  assert.equal(page.data.loggedIn, false);
  assert.equal(orders.data.detail, null);
  assert.deepEqual(orders.data.list, []);
});
