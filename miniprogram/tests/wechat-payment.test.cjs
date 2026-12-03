const { test } = require('node:test');
const assert = require('node:assert/strict');
const { loadPage } = require('./wechat-local.cjs');
const api = require('../campus-print/utils/api');

const parameters = {
  timeStamp: '1780000000', nonceStr: 'fixture-nonce', package: 'prepay_id=fixture-id',
  signType: 'RSA', paySign: 'fixture-signature'
};
const checkout = (order, status, payment_parameters = null) => ({
  order_id: order.id, amount_cents: order.charged_amount_cents, currency: 'CNY', status, payment_parameters
});

function mockWechatLogin(t) {
  let account = 'wechat:first';
  t.mock.method(api, 'currentAccountKey', () => account);
  t.mock.method(api, 'needsWechatValidation', () => false);
  t.mock.method(api, 'loginMode', () => 'wechat');
  t.mock.method(api, 'canSimulate', () => false);
  const capabilities = { simulation_available: false, school_payment_available: true };
  t.mock.method(api, 'getCapabilities', async () => capabilities);
  return { capabilities, changeAccount: next => { account = next; } };
}

async function openOrder(t) {
  const login = mockWechatLogin(t);
  const order = {
    id: 'school-order', payment_provider: 'wechat_mini', amount_cents: 60, charged_amount_cents: 60, payment_status: 'unpaid',
    print_status: 'awaiting_payment', file_name: '单页.pdf', device_name: '图书馆'
  };
  t.mock.method(api, 'getOrder', async id => {
    assert.equal(id, order.id);
    return { ...order };
  });
  t.mock.method(api, 'getOrders', async () => ({ orders: [], page: 1, pages: 1 }));
  const page = loadPage('orders');
  t.after(() => page.onUnload());
  page.onLoad({ id: order.id });
  await page.onShow();
  return { page, order, ...login };
}

test('a ready school point creates one real order, opens the owned order page, and leaves simulation closed', async t => {
  const { capabilities } = mockWechatLogin(t);
  const point = { id: 'school-hp', name: '图书馆', mode: 'windows', online: true, paused: false,
    available: false, real_payment_available: true, mini_payment_available: true };
  t.mock.method(api, 'getPrintPoints', async () => [point]);
  t.mock.method(api, 'getFilePolicy', async () => ({ upload_extensions: ['.pdf'] }));
  t.mock.method(api, 'getAdminAccess', async () => ({ allowed: false }));
  t.mock.method(api, 'getPendingPrints', async () => ({ orders: [] }));
  const create = t.mock.method(api, 'createWechatOrder', async data => {
    assert.deepEqual(data, { quote_id: 'quoted-document', device_id: point.id });
    return { id: 'school-order' };
  });
  const routes = [];
  global.wx = { navigateTo({ url }) { routes.push(url); } };
  const page = loadPage('print');
  t.after(() => page.onUnload());
  page.onLoad({});
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(page.data.schoolPay, true);
  assert.equal(page.data.demo, false);
  assert.equal(page.data.pointStatus, '');
  const quote = { id: 'quoted-document', expires_at: new Date(Date.now() + 60000).toISOString() };
  page.setData({ quote });
  await Promise.all([page.submit(), page.submit()]);
  assert.equal(create.mock.callCount(), 1);
  assert.deepEqual(routes, ['/campus-print/pages/orders/index?id=school-order']);
  point.mini_payment_available = false;
  await page.refreshPoint();
  assert.equal(page.data.schoolPay, false);
  assert.match(page.data.pointStatus, /可先预览/);
  point.mini_payment_available = true;
  capabilities.school_payment_available = false;
  await page.refreshPoint();
  assert.equal(page.data.schoolPay, false);
});

test('WeChat success calls reconciliation but only the verified server order changes to printing', async t => {
  let cashierCalls = 0;
  global.wx = {
    requestPayment({ success, fail, ...provided }) {
      cashierCalls++;
      assert.deepEqual(provided, parameters);
      success({ errMsg: 'requestPayment:ok' });
    }
  };
  const { page, order } = await openOrder(t);
  const prepare = t.mock.method(api, 'prepareWechatPayment', async id => {
    assert.equal(id, order.id);
    return checkout(order, 'pending', { ...parameters, appId: 'not-forwarded' });
  });
  const reconcile = t.mock.method(api, 'reconcileWechatPayment', async id => {
    assert.equal(id, order.id);
    return checkout(order, order.payment_status === 'unpaid' ? 'pending' : 'paid');
  });
  await Promise.all([page.pay(), page.pay()]);
  assert.equal(cashierCalls, 1);
  assert.equal(prepare.mock.callCount(), 1);
  assert.equal(reconcile.mock.callCount(), 1);
  assert.equal(page.data.detail.payment_status, 'unpaid');
  assert.equal(page.data.detail.canCheckPayment, true);
  assert.equal(page.data.detail.canPay, false);
  await page.reload();
  assert.equal(cashierCalls, 1);
  Object.assign(order, { payment_status: 'wechat_paid', print_status: 'queued' });
  await page.pay();
  assert.equal(reconcile.mock.callCount(), 2);
  assert.equal(cashierCalls, 1);
  assert.equal(page.data.detail.status, '排队中');
  assert.equal(page.data.detail.canCheckPayment, false);
});

test('cancellation reconciles the same order and offers a manual retry only if still pending', async t => {
  global.wx = { requestPayment({ fail }) { fail({ errMsg: 'requestPayment:fail cancel' }); } };
  const { page, order } = await openOrder(t);
  const prepare = t.mock.method(api, 'prepareWechatPayment', async id => {
    assert.equal(id, order.id);
    return checkout(order, 'pending', parameters);
  });
  const reconcile = t.mock.method(api, 'reconcileWechatPayment', async id => {
    assert.equal(id, order.id);
    return checkout(order, 'pending');
  });
  await page.pay();
  assert.equal(page.data.detail.canPay, true);
  assert.equal(page.data.paymentError, '已取消付款。');
  assert.equal(reconcile.mock.callCount(), 1);
  assert.equal(prepare.mock.callCount(), 1);
  await page.reload();
  assert.equal(prepare.mock.callCount(), 1);
  Object.assign(order, { payment_status: 'wechat_review' });
  await page.reload();
  assert.equal(page.data.detail.status, '付款待核实');
  assert.equal(page.data.detail.canPay, false);
});

test('an unknown prepay never opens the cashier, and an old account cannot resume a late prepay', async t => {
  const cashier = t.mock.fn();
  global.wx = { requestPayment: cashier };
  const { page, order, changeAccount } = await openOrder(t);
  let late;
  t.mock.method(api, 'prepareWechatPayment', async () => {
    if (!late) return checkout(order, 'unknown');
    return late;
  });
  const reconcile = t.mock.method(api, 'reconcileWechatPayment', async id => {
    assert.equal(id, order.id);
    return checkout(order, 'pending');
  });
  await page.pay();
  assert.equal(cashier.mock.callCount(), 0);
  assert.equal(reconcile.mock.callCount(), 1);
  let finish;
  late = new Promise(resolve => { finish = resolve; });
  const paying = page.pay();
  changeAccount('wechat:other');
  await page.onShow();
  finish(checkout(order, 'pending', parameters));
  await paying;
  assert.equal(cashier.mock.callCount(), 0);
  assert.equal(reconcile.mock.callCount(), 1);
  assert.equal(page.data.detail, null);
  assert.equal(page.data.paying, false);
});

test('a cashier response with a different amount is never passed to the WeChat sheet', async t => {
  const cashier = t.mock.fn();
  global.wx = { requestPayment: cashier };
  const { page, order } = await openOrder(t);
  t.mock.method(api, 'prepareWechatPayment', async () => ({
    ...checkout(order, 'pending', parameters), amount_cents: order.charged_amount_cents + 1
  }));
  await page.pay();
  assert.equal(cashier.mock.callCount(), 0);
  assert.match(page.data.paymentError, /与订单不一致/);
  assert.equal(page.data.detail.payment_status, 'unpaid');
});

test('a saved intent with no cashier can be closed on the original order after confirmation', async t => {
  const cashier = t.mock.fn();
  let confirm = false;
  global.wx = {
    requestPayment: cashier,
    showModal({ success }) { success({ confirm }); }
  };
  const { page, order } = await openOrder(t);
  t.mock.method(api, 'prepareWechatPayment', async () => ({ ...checkout(order, 'pending'), can_close: true }));
  t.mock.method(api, 'reconcileWechatPayment', async () => ({ ...checkout(order, 'pending'), can_close: true }));
  const close = t.mock.method(api, 'closeWechatPayment', async id => {
    assert.equal(id, order.id);
    Object.assign(order, { payment_status: 'wechat_closed', print_status: 'cancelled' });
    return { ...checkout(order, 'closed'), can_close: false };
  });
  await page.closePayment();
  assert.equal(close.mock.callCount(), 0);
  await page.pay();
  assert.equal(page.data.detail.canCheckPayment, true);
  assert.equal(page.data.detail.canClosePayment, true);
  await page.closePayment();
  assert.equal(close.mock.callCount(), 0);
  confirm = true;
  await Promise.all([page.closePayment(), page.closePayment()]);
  assert.equal(close.mock.callCount(), 1);
  assert.equal(cashier.mock.callCount(), 0);
  assert.equal(page.data.detail.status, '已取消');
  assert.equal(page.data.detail.canClosePayment, false);
});
