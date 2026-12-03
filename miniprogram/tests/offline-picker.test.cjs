const { test } = require('node:test');
const assert = require('node:assert/strict');
const { loadPage, until } = require('./wechat-local.cjs');
const { clearSession } = require('../campus-print/pages/offline-print');

async function openPrintPage(t, { platform = 'ios', env = 'develop', config = {}, request, recordCampusDemoTransaction } = {}) {
  clearSession();
  const calls = [];
  const previews = [];
  const state = { document: { name: '班级资料.docx', path: 'wxfile://local-document' }, previewError: '' };
  function finishPreview(options) {
    if (state.previewError) options.fail({ errMsg: state.previewError });
    else options.success({});
  }
  const nativeMethods = {
    chooseMessageFile(options) {
      calls.push('chooseMessageFile');
      assert.equal(options.count, 1);
      assert.equal(options.type, 'file');
      if (state.document) options.success({ tempFiles: [state.document] });
      else options.fail({ errMsg: 'chooseMessageFile:fail cancel' });
    },
    chooseMedia(options) {
      calls.push('chooseMedia');
      assert.equal(options.count, 1);
      assert.deepEqual(options.mediaType, ['image']);
      assert.ok(options.sourceType.includes('album') && options.sourceType.includes('camera'));
      options.success({ tempFiles: [{ tempFilePath: 'wxfile://local-photo' }] });
    },
    openDocument(options) {
      calls.push('openDocument');
      const { filePath, fileType, showMenu } = options;
      previews.push({ filePath, fileType, showMenu });
      finishPreview(options);
    },
    previewImage(options) {
      calls.push('previewImage');
      const { current, urls } = options;
      previews.push({ current, urls });
      finishPreview(options);
    },
    request(options) {
      calls.push('request');
      if (request) return request(options);
      options.fail({ errMsg: 'Unexpected request from the offline picker' });
    },
    getDeviceInfo: () => ({ platform }),
    getAccountInfoSync: () => ({ miniProgram: { envVersion: env } })
  };
  for (const method of ['uploadFile', 'downloadFile', 'login', 'requestPayment', 'navigateTo', 'getStorageSync', 'setStorageSync']) {
    nativeMethods[method] = options => {
      calls.push(method);
      options?.fail?.({ errMsg: 'Unexpected ' + method + ' from the offline picker' });
    };
  }
  global.wx = nativeMethods;
  global.getApp = () => ({
    campusPrint: { localDemo: true, developmentOrigin: 'http://127.0.0.1:8010', schoolOrigin: '', ...config },
    recordCampusDemoTransaction
  });
  const page = loadPage('print');
  t.after(() => page.onUnload());
  page.onLoad({ scene: 'd%3Dschool-queue' });
  await page.onShow();
  return { page, calls, previews, state };
}

test('unconfigured iOS development and Android trial builds test the native pickers locally', async t => {
  for (const [platform, env] of [['ios', 'develop'], ['android', 'trial']]) {
    await t.test(platform + ' ' + env, async t => {
      const { page, calls } = await openPrintPage(t, { platform, env });
      assert.equal(page.scanId, 'school-queue');
      assert.equal(page.data.offlinePickerAvailable, true);

      await page.testOfflineFile();
      assert.match(page.data.offlinePickerStatus, /已选中.*班级资料\.docx/);
      assert.equal(page.data.offlinePickerBusy, false);
      assert.equal(page.data.offlinePickerError, '');

      await page.testOfflinePhoto();
      assert.match(page.data.offlinePickerStatus, /已选中/);
      assert.equal(page.data.offlinePickerBusy, false);
      assert.equal(page.data.offlinePickerError, '');
      assert.deepEqual(calls, ['chooseMessageFile', 'chooseMedia']);
      assert.equal(page.data.loggedIn, false);
      assert.equal(page.data.file, null);
      assert.equal(page.data.quote, null);
      assert.equal(page.data.createdId, '');
      assert.doesNotMatch(JSON.stringify(page.data), /wxfile:\/\/local-/);
    });
  }
});

test('the local document preview opens only on request and never uses the backend', async t => {
  for (const [extension, fileType] of [['PDF', 'pdf'], ['docx', 'docx']]) {
    await t.test(extension, async t => {
      const { page, calls, previews, state } = await openPrintPage(t);
      state.document.name = '班级资料.' + extension;
      assert.equal(page.data.offlinePreviewAvailable, false);
      await page.previewOffline();
      await page.testOfflineFile();
      assert.equal(page.data.offlinePreviewAvailable, true);
      assert.equal(page.data.offlinePreviewLabel, '预览原文件');
      assert.deepEqual(calls, ['chooseMessageFile']);
      assert.doesNotMatch(JSON.stringify(page.data), /wxfile:\/\/local-/);

      await page.previewOffline();
      assert.deepEqual(calls, ['chooseMessageFile', 'openDocument']);
      assert.deepEqual(previews, [{ filePath: state.document.path, fileType, showMenu: false }]);
      assert.equal(page.data.offlinePickerError, '');
      assert.equal(page.data.quote, null);
      assert.equal(page.data.createdId, '');
    });
  }
});

test('an approved phone can play the payment demo without using a network, account or stored order', async t => {
  for (const [platform, env] of [['ios', 'develop'], ['android', 'trial']]) {
    await t.test(platform + ' ' + env, async t => {
      const { page, calls } = await openPrintPage(t, { platform, env });
      const routes = [];
      wx.navigateTo = options => routes.push(options.url);
      page.openOfflinePaymentDemo();
      assert.deepEqual(routes, ['/campus-print/pages/payment-demo/index']);

      const demo = loadPage('payment-demo');
      demo.onShow();
      assert.equal(demo.data.enabled, true);
      assert.equal(demo.data.stage, 'quote');
      assert.equal(demo.data.quote.amount, '0.30');
      demo.confirmPayment();
      assert.equal(demo.data.stage, 'quote');
      demo.startPayment();
      assert.equal(demo.data.stage, 'cashier');
      demo.cancelPayment();
      assert.equal(demo.data.stage, 'quote');
      demo.startPayment();
      demo.confirmPayment();
      demo.confirmPayment();
      assert.equal(demo.data.stage, 'completed');
      demo.restartDemo();
      assert.equal(demo.data.stage, 'quote');
      assert.equal(page.data.createdId, '');
      assert.deepEqual(calls, []);
    });
  }
});

test('direct navigation and stale event handlers cannot enable the offline demo outside its preview scope', async t => {
  const { page, calls } = await openPrintPage(t);
  const demo = loadPage('payment-demo');
  demo.onShow();
  demo.startPayment();
  wx.getAccountInfoSync = () => ({ miniProgram: { envVersion: 'release' } });
  page.openOfflinePaymentDemo();
  demo.confirmPayment();
  assert.notEqual(demo.data.stage, 'completed');
  const direct = loadPage('payment-demo');
  direct.onShow();
  direct.startPayment();
  assert.equal(direct.data.enabled, false);
  assert.equal(direct.data.stage, 'quote');
  assert.deepEqual(calls, []);
});

test('a locally selected photo opens in the native image preview on request', async t => {
  const { page, calls, previews } = await openPrintPage(t, { platform: 'android', env: 'trial' });
  await page.testOfflinePhoto();
  assert.equal(page.data.offlinePreviewAvailable, true);
  assert.equal(page.data.offlinePreviewLabel, '预览照片');
  assert.equal(page.data.offlineManualPageCount, false);
  assert.equal(page.data.offlineQuote.pageCount, 1);
  assert.equal(page.data.offlineQuote.amount, '0.10');
  assert.deepEqual(calls, ['chooseMedia']);
  assert.doesNotMatch(JSON.stringify(page.data), /wxfile:\/\/local-/);

  await page.previewOffline();
  assert.deepEqual(calls, ['chooseMedia', 'previewImage']);
  assert.deepEqual(previews, [{ current: 'wxfile://local-photo', urls: ['wxfile://local-photo'] }]);
  assert.equal(page.data.offlinePickerError, '');
});

test('a phone can preview a chosen document, quote selected pages and see one simulated order', async t => {
  const transactions = [];
  const { page, calls, previews, state } = await openPrintPage(t, {
    recordCampusDemoTransaction: transaction => transactions.push(transaction)
  });
  const links = [];
  wx.navigateTo = options => links.push(options.url);
  await page.testOfflineFile();
  assert.equal(page.data.offlineManualPageCount, true);
  assert.equal(page.data.offlineQuote, null);
  page.openOfflinePaymentDemo();
  assert.deepEqual(links, []);
  await page.previewOffline();
  assert.deepEqual(previews, [{ filePath: state.document.path, fileType: 'docx', showMenu: false }]);

  page.setOfflinePageCount({ detail: { value: '5' } });
  page.setOfflineRange({ detail: { value: '6' } });
  assert.equal(page.data.offlineQuote, null);
  assert.match(page.data.offlineQuoteError, /1 到 5/);
  page.setOfflineRange({ detail: { value: '1，3-4，3' } });
  page.setOfflineSides({ currentTarget: { dataset: { sides: 'double' } } });
  page.changeOfflineCopies({ currentTarget: { dataset: { step: 1 } } });
  assert.deepEqual(page.data.offlineQuote, {
    name: '班级资料.docx', pageCount: 3, faces: 6, sheets: 4, copies: 2,
    sides: '双面', amountFen: 60, amount: '0.60', unitPrice: '0.10'
  });
  page.openOfflinePaymentDemo();
  page.openOfflinePaymentDemo();
  assert.equal(links.length, 1);
  const route = new URL(links[0], 'https://mini.invalid');
  assert.equal(route.pathname, '/campus-print/pages/payment-demo/index');
  assert.doesNotMatch(links[0], /docx|local-document|0\.60/);
  const options = Object.fromEntries(route.searchParams);
  const demo = loadPage('payment-demo');
  demo.onLoad(options);
  demo.onShow();
  assert.deepEqual(demo.data.quote, page.data.offlineQuote);
  demo.startPayment();
  demo.cancelPayment();
  assert.equal(demo.data.stage, 'quote');
  assert.deepEqual(transactions, []);
  demo.startPayment();
  demo.confirmPayment();
  demo.confirmPayment();
  assert.equal(demo.data.stage, 'completed');
  assert.match(demo.data.order.number, /^DEMO-\d+$/);
  assert.deepEqual(transactions, [{ service: 'print', amountFen: 60 }]);
  await page.onShow();
  assert.deepEqual(page.data.offlineOrders, [demo.data.order]);
  assert.equal(page.data.offlineCheckoutBusy, false);

  const stale = loadPage('payment-demo');
  stale.onLoad(options);
  stale.onShow();
  assert.equal(stale.data.expired, true);
  stale.startPayment();
  stale.confirmPayment();
  assert.equal(transactions.length, 1);
  assert.deepEqual(calls, ['chooseMessageFile', 'openDocument']);
});

test('the built-in sample has three preview sheets and a matching default quote without native access', async t => {
  const { page, calls } = await openPrintPage(t);
  page.useOfflineSample();
  assert.equal(page.data.offlineManualPageCount, false);
  assert.equal(page.data.offlineQuote.pageCount, 3);
  assert.equal(page.data.offlineQuote.amount, '0.30');
  assert.equal(page.data.offlineQuote.sheets, 3);
  page.setOfflineSides({ currentTarget: { dataset: { sides: 'double' } } });
  assert.equal(page.data.offlineQuote.amount, '0.30');
  assert.equal(page.data.offlineQuote.sheets, 2);
  assert.equal(page.data.offlineSampleVisible, false);
  await page.previewOffline();
  assert.equal(page.data.offlineSampleVisible, true);
  assert.equal(page.data.offlineSamplePages.length, 3);
  await page.previewOffline();
  assert.equal(page.data.offlineSampleVisible, false);
  assert.deepEqual(calls, []);
});

test('preview failures ask for reselection and never fall back to a network request', async t => {
  const { page, calls, state } = await openPrintPage(t);
  await page.testOfflineFile();
  state.previewError = 'openDocument:fail file not found';
  await page.previewOffline();
  assert.match(page.data.offlinePickerError, /重新选择/);
  assert.equal(page.data.offlinePreviewBusy, false);
  assert.deepEqual(calls, ['chooseMessageFile', 'openDocument']);
});

test('cancelling the picker retains the original preview and replacing it clears unsupported previews', async t => {
  const { page, calls, previews, state } = await openPrintPage(t);
  await page.testOfflineFile();
  const original = state.document;
  state.document = null;
  await page.testOfflineFile();
  assert.equal(page.data.offlinePreviewAvailable, true);
  await page.previewOffline();
  assert.deepEqual(previews, [{ filePath: original.path, fileType: 'docx', showMenu: false }]);

  state.document = { name: '压缩包.zip', path: 'wxfile://local-archive' };
  await page.testOfflineFile();
  assert.equal(page.data.offlinePreviewAvailable, false);
  await page.previewOffline();
  assert.deepEqual(calls, ['chooseMessageFile', 'chooseMessageFile', 'openDocument', 'chooseMessageFile']);
});

test('the offline picker is omitted when the build or configuration does not allow it', async t => {
  for (const [label, settings] of [
    ['release', { env: 'release' }],
    ['unknown version', { env: 'unexpected' }],
    ['local demo disabled', { config: { localDemo: false } }],
    ['school host login integration', { config: { getAccountKey: () => '' } }],
    ['invalid but nonempty school address', { config: { schoolOrigin: 'http://school.invalid' } }]
  ]) {
    await t.test(label, async t => {
      const { page, calls } = await openPrintPage(t, settings);
      assert.equal(page.data.offlinePickerAvailable, false);
      await page.testOfflineFile();
      await page.testOfflinePhoto();
      await page.previewOffline();
      assert.deepEqual(calls, []);
    });
  }
});

test('a configured school HTTPS origin continues to offer real login rather than local picker testing', async t => {
  const schoolOrigin = 'https://print.school.example';
  const { page, calls } = await openPrintPage(t, {
    config: { schoolOrigin },
    request(options) {
      assert.equal(options.url, schoolOrigin + '/api/mini/capabilities');
      options.success({ statusCode: 200, data: { wechat_login_available: true } });
    }
  });
  await until(() => page.data.loginAvailable, 'The configured school did not show its real login action.');
  assert.equal(page.data.offlinePickerAvailable, false);
  assert.equal(page.data.loginButton, '微信登录');
  await page.testOfflineFile();
  await page.previewOffline();
  assert.deepEqual(calls, ['request']);
});
