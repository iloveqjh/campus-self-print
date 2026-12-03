const { test } = require('node:test');
const assert = require('node:assert/strict');
const { loadPage } = require('./wechat-local.cjs');
const api = require('../campus-print/utils/api');

const reasonEvent = value => ({ detail: { value } });

async function openOrder(t, fields) {
  let account = 'host:student-a';
  const order = {
    id: 'sample-order', amount_cents: 40, payment_status: 'paid',
    print_status: 'submitted', device_name: '图书馆打印点', device_location: '一楼东侧',
    feedback: null, feedback_allowed: true, ...fields
  };
  global.wx = {};
  t.mock.method(api, 'currentAccountKey', () => account);
  t.mock.method(api, 'needsWechatValidation', () => false);
  t.mock.method(api, 'loginMode', () => 'host');
  t.mock.method(api, 'canSimulate', () => false);
  t.mock.method(api, 'getCapabilities', async () => ({ simulation_available: false }));
  t.mock.method(api, 'getOrder', async () => ({ ...order }));
  t.mock.method(api, 'getOrders', async () => ({ orders: [], page: 1, pages: 1 }));
  const page = loadPage('orders');
  t.after(() => page.onUnload());
  page.onLoad({ id: order.id });
  await page.onShow();
  assert.equal(page.data.error, '');
  return { page, order, changeAccount: next => { account = next; } };
}

test('only confirmed output uses the completed label, and unpaid orders cannot open feedback', async t => {
  const { page, order } = await openOrder(t, {
    print_status: 'awaiting_payment', payment_status: 'unpaid', feedback_allowed: false
  });
  assert.equal(page.data.detail.status, '待付款');
  page.toggleFeedback();
  assert.equal(page.data.feedbackOpen, false);

  Object.assign(order, { print_status: 'submitted', payment_status: 'paid', feedback_allowed: true });
  await page.reload();
  assert.equal(page.data.detail.status, '已发送到打印机');
  assert.equal(page.data.detail.statusHint, '请在打印点查看出纸情况。');
  assert.equal(page.data.detail.device_location, '一楼东侧');
  assert.equal(page.data.detail.canReport, true);

  order.print_status = 'completed';
  await page.reload();
  assert.equal(page.data.detail.status, '已确认出纸');
});

test('submitted feedback survives a refresh, retries only on demand, and stops accepting duplicates', async t => {
  const { page, order } = await openOrder(t);
  let attempts = 0;
  const send = t.mock.method(api, 'createOrderFeedback', async (id, reason) => {
    assert.equal(id, order.id);
    assert.equal(reason, 'partial');
    if (++attempts === 1) throw new Error('连接超时，请稍后重试。');
    order.feedback = { status: 'open', reason };
    order.feedback_allowed = false;
    return order.feedback;
  });
  page.toggleFeedback();
  await page.submitFeedback();
  assert.equal(send.mock.callCount(), 0, 'A reason must be chosen before submitting feedback');
  page.selectFeedbackReason(reasonEvent('partial'));
  await Promise.all([page.submitFeedback(), page.submitFeedback()]);
  assert.equal(send.mock.callCount(), 1);
  assert.equal(page.data.feedbackOpen, true);
  assert.equal(page.data.selectedReason, 'partial');
  assert.match(page.data.feedbackError, /超时/);

  await Promise.all([page.submitFeedback(), page.submitFeedback()]);
  assert.equal(send.mock.callCount(), 2);
  assert.equal(page.data.feedbackOpen, false);
  assert.equal(page.data.detail.feedback.status, 'open');
  assert.equal(page.data.detail.feedbackReason, '少页或卡纸');
  assert.equal(page.data.detail.canReport, false);

  order.feedback = { ...order.feedback, status: 'resolved' };
  await page.reload();
  assert.equal(page.data.detail.feedback.status, 'resolved');
  assert.equal(page.data.detail.status, '已发送到打印机', 'Closing feedback alone does not confirm printing');
});

test('a response from a previous account cannot restore private order feedback', async t => {
  const { page, changeAccount } = await openOrder(t);
  let finish;
  t.mock.method(api, 'createOrderFeedback', () => new Promise(resolve => { finish = resolve; }));
  page.toggleFeedback();
  page.selectFeedbackReason(reasonEvent('quality'));
  const sending = page.submitFeedback();
  changeAccount('host:student-b');
  await page.onShow();
  finish({ status: 'open', reason: 'quality' });
  await sending;
  assert.equal(page.data.detail, null);
  assert.equal(page.data.feedbackOpen, false);
  assert.equal(page.data.sendingFeedback, false);
});
