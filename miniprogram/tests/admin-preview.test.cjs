const { test } = require('node:test');
const assert = require('node:assert/strict');
const { loadPage } = require('./wechat-local.cjs');

function installPreviewRuntime(getHost) {
  const calls = [];
  global.getApp = getHost;
  global.wx = {
    stopPullDownRefresh() {},
    ...Object.fromEntries([
      'request', 'login', 'showModal', 'setClipboardData', 'getStorageSync', 'setStorageSync',
      'getAccountInfoSync', 'getDeviceInfo', 'onAppShow', 'getEnterOptionsSync', 'redirectTo'
    ].map(name => [name, () => { calls.push(name); throw new Error('Unexpected native call: ' + name); }]))
  };
  return calls;
}

test('the independent print management preview opens devices, filters orders and ignores stale write actions', async () => {
  let enabled = true;
  const calls = installPreviewRuntime(() => ({ canUseCampusManagementDemo: () => enabled }));
  const page = loadPage('admin');
  page.onLoad({ preview: '1' });
  page.onShow();
  assert.equal(page.data.managementPreview, true);
  assert.equal(page.data.allowed, false);
  assert.equal(page.data.loggedIn, false);
  assert.equal(page.data.pendingFeedback, 1);
  assert.ok(page.data.devices.some(device => device.online && !device.paused));
  assert.ok(page.data.devices.some(device => device.paused));
  assert.ok(page.data.devices.some(device => !device.online));

  await page.showAttentionOrders();
  assert.deepEqual(page.data.list.map(order => order.number), ['DEMO-102']);
  await page.toggleAttention();
  assert.deepEqual(page.data.list.map(order => order.number), ['DEMO-103', 'DEMO-102', 'DEMO-101']);
  page.changeSearch({ detail: { value: 'demo-10' } });
  await page.search();
  assert.equal(page.data.list.length, 3);
  page.changeSearch({ detail: { value: '101' } });
  await page.search();
  assert.equal(page.data.list.length, 1);
  await page.selectOrder({ currentTarget: { dataset: { id: page.data.list[0].id } } });
  assert.equal(page.data.detail.statusLabel, '模拟打印完成');
  assert.equal(page.data.detail.sheets, 1);

  // Stale events from the normal admin view must not reach login, clipboard or writes.
  page.pairingEntry = true;
  page.pairingCode = 'stale-test-code';
  page.setData({
    allowed: true, denied: true, reason: '现场确认',
    detail: { ...page.data.detail, can_confirm_completed: true },
    loginAvailable: true
  });
  await page.openHostLogin();
  await page.checkLogin();
  page.copyPairingCode();
  await page.resolveOrder({ currentTarget: { dataset: { outcome: 'completed' } } });
  await page.toggleDevice({ currentTarget: { dataset: { id: page.data.devices[0].id } } });
  await page.onPullDownRefresh();
  assert.deepEqual(calls, []);

  enabled = false;
  page.onHide();
  page.onShow();
  assert.equal(page.data.managementPreview, false);
  assert.equal(page.data.managementPreviewDenied, true);
  assert.equal(page.data.detail, null);
  assert.deepEqual(page.data.devices, []);
  assert.deepEqual(calls, []);
});

test('malformed or unauthorized preview routes fail closed without entering live print admin', async t => {
  for (const [options, host] of [
    [{ preview: 1 }, { canUseCampusManagementDemo: () => true }],
    [{ preview: '1', pair: '1' }, { canUseCampusManagementDemo: () => true }],
    [{ preview: '1' }, { canUseCampusManagementDemo: () => false }],
    [{ preview: '1' }, { canUseCampusManagementDemo: true }],
    [{ preview: '1' }, {}]
  ]) {
    await t.test(JSON.stringify(options) + ', ' + Boolean(host.canUseCampusManagementDemo), async () => {
      const calls = installPreviewRuntime(() => host);
      const page = loadPage('admin');
      page.onLoad(options);
      page.onShow();
      await page.reload();
      assert.equal(page.data.managementPreview, false);
      assert.equal(page.data.managementPreviewDenied, true);
      assert.deepEqual(page.data.devices, []);
      assert.deepEqual(calls, []);
    });
  }
});
