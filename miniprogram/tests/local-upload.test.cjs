const { test } = require('node:test');
const assert = require('node:assert/strict');
const { loadPage, until } = require('./wechat-local.cjs');

const origin = 'https://print.school.example';
const ticket = 't'.repeat(43);
const sessionToken = 'cp1.' + 'A'.repeat(43);
const original = { id: 'original', name: '原稿.pdf', page_count: 2 };
const replacement = { id: 'returned', name: '新选文件.pdf', page_count: 1 };

function localUploadPage(t) {
  const state = { account: 'student-a', requests: [], navigation: [], quotes: [] };
  const config = {
    schoolOrigin: origin,
    getAccountKey: () => state.account,
    getPrintSession: async () => sessionToken
  };
  global.getApp = () => ({ campusPrint: config });
  global.wx = {
    request(options) {
      state.requests.push(options);
      const path = new URL(options.url).pathname;
      if (path === '/api/mini/local-upload') {
        options.success({ statusCode: 200, data: { ticket } });
      } else if (path === '/api/mini/local-upload/result') {
        assert.equal(typeof state.result, 'function', 'The test must declare a result response.');
        state.result(options);
      } else {
        assert.fail('Unexpected request: ' + options.url);
      }
    },
    navigateTo(options) {
      state.navigation.push(options.url);
      options.success({});
    },
    uploadFile() {
      assert.fail('The native page must never start a file upload.');
    }
  };
  const page = loadPage('print');
  t.after(() => page.onUnload());
  // Seed the already open print form, which obtains its public caps before
  // any student can start this upload flow.
  page.alive = true;
  page.accountKey = 'host:student-a';
  page.accountVersion = 1;
  page.quoteVersion = 1;
  page.setData({
    localUploadAvailable: true, file: original, loggedIn: true, copies: 2,
    point: { id: 'school-point' }, quote: { id: 'original-quote' },
  });
  page.scheduleQuote = immediate => state.quotes.push({ immediate, file: page.data.file });
  return { page, state, config };
}

function returnResult(options, file) {
  options.success({ statusCode: 200, data: { file } });
}

test('returning after cancelling the file selector keeps the existing document and quote', async t => {
  const { page, state } = localUploadPage(t);
  state.result = options => returnResult(options, null);
  await page.openLocalUpload();
  assert.deepEqual(state.navigation, ['/campus-print/pages/local-upload/index?ticket=' + ticket + '&origin=' + encodeURIComponent(origin)]);
  assert.equal(state.requests[0].url, origin + '/api/mini/local-upload');
  assert.equal(state.requests[0].method, 'POST');
  assert.deepEqual(state.requests[0].header, { 'X-Session-Token': sessionToken });

  await page.finishLocalUpload();
  assert.equal(state.requests[1].url, origin + '/api/mini/local-upload/result');
  assert.equal(state.requests[1].method, 'GET');
  assert.deepEqual(state.requests[1].header, {
    'X-Print-Upload-Ticket': ticket, 'X-Session-Token': sessionToken
  });
  assert.equal(page.localUpload, null);
  assert.equal(page.data.localUploadRetry, false);
  assert.equal(page.data.file, original);
  assert.equal(page.data.quote.id, 'original-quote');
  assert.equal(page.data.copies, 2);
  assert.deepEqual(state.quotes, []);
});

test('network failure retries only the result using the original ticket and session', async t => {
  const { page, state } = localUploadPage(t);
  state.result = options => options.fail({ errMsg: 'request:fail timeout' });
  await page.openLocalUpload();
  await page.finishLocalUpload();
  assert.equal(page.data.localUploadRetry, true);
  assert.equal(page.data.file, original);
  assert.equal(page.data.quote.id, 'original-quote');
  assert.equal(page.data.fileBusy, false);
  assert.deepEqual(state.quotes, []);

  state.result = options => returnResult(options, replacement);
  await page.finishLocalUpload();
  assert.deepEqual(state.requests.map(request => request.method), ['POST', 'GET', 'GET']);
  assert.equal(state.navigation.length, 1);
  assert.deepEqual(state.requests[2].header, state.requests[1].header);
  assert.equal(page.localUpload, null);
  assert.equal(page.data.localUploadRetry, false);
  assert.equal(page.data.file, replacement);
  assert.deepEqual(state.quotes, [{ immediate: true, file: replacement }]);
});

test('returning to the print page during conversion leaves the result available for retry', async t => {
  const { page, state } = localUploadPage(t);
  state.result = options => options.success({ statusCode: 425, data: { detail: '文件还在处理，请稍后重新取回。' } });
  await page.openLocalUpload();
  await page.finishLocalUpload();
  assert.equal(page.data.localUploadRetry, true);
  assert.equal(page.data.file, original);
  assert.match(page.data.fileError, /文件还在处理/);
  state.result = options => returnResult(options, replacement);
  await page.finishLocalUpload();
  assert.equal(page.data.file, replacement);
  assert.equal(page.data.localUploadRetry, false);
});

test('late upload results cannot replace drafts after the account or service origin changes', async t => {
  for (const [label, change] of [
    ['account', ({ state }) => { state.account = 'student-b'; }],
    ['origin', ({ config }) => { config.schoolOrigin = 'https://another.school.example'; }]
  ]) {
    await t.test(label, async t => {
      const fixture = localUploadPage(t);
      const { page, state } = fixture;
      let resolveResult;
      state.result = options => { resolveResult = () => returnResult(options, replacement); };
      await page.openLocalUpload();
      const result = page.finishLocalUpload();
      await until(() => resolveResult, 'The result request did not start.');

      change(fixture);
      resolveResult();
      await result;
      assert.notEqual(page.data.file, replacement);
      assert.equal(page.localUpload, null);
      assert.equal(page.data.localUploadRetry, false);
      assert.equal(page.data.fileBusy, false);
      assert.deepEqual(state.quotes, []);
      assert.deepEqual(state.requests.map(request => request.url), [
        origin + '/api/mini/local-upload', origin + '/api/mini/local-upload/result'
      ]);
    });
  }
});

test('a ticket issued for a previous service origin is never sent to the replacement service', async t => {
  const { page, state, config } = localUploadPage(t);
  await page.openLocalUpload();
  config.schoolOrigin = 'https://another.school.example';
  await page.finishLocalUpload();
  assert.deepEqual(state.requests.map(request => request.method), ['POST']);
  assert.equal(page.localUpload, null);
  assert.equal(page.data.localUploadRetry, false);
  assert.equal(page.data.file, original);
  assert.match(page.data.fileError, /地址已变更/);
});

test('the WebView page rejects malformed tickets before creating its URL', () => {
  global.getApp = () => ({ campusPrint: { schoolOrigin: origin } });
  global.wx = {};
  for (const input of [undefined, 'a'.repeat(42), 'a'.repeat(44), '#fragment&token=' + sessionToken]) {
    const page = loadPage('local-upload');
    page.onLoad({ ticket: input, origin });
    assert.equal(page.data.url, '');
    assert.match(page.data.error, /选件入口已失效/);
  }
  const page = loadPage('local-upload');
  page.onLoad({ ticket, origin: encodeURIComponent(origin) });
  assert.equal(page.data.error, '');
  assert.equal(page.data.url, origin + '/mini-local-upload/index.html#' + ticket);
  assert.doesNotMatch(page.data.url, /cp1\./);
  const changed = loadPage('local-upload');
  changed.onLoad({ ticket, origin: 'https://previous.school.example' });
  assert.equal(changed.data.url, '');
  assert.match(changed.data.error, /地址已变更/);
});
