const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { loadPage, mini, printPath } = require('./wechat-local.cjs');

const printRoute = printPath('print');
const chargeRoot = 'campus-ev';
const chargePage = 'pages/charge/index';
const chargeRoute = chargeRoot + '/' + chargePage;

function loadApp() {
  let definition;
  global.App = app => { definition = app; };
  require('../app');
  return definition;
}

test('the school host keeps the direct print routes and registers charging as a normal subpackage', () => {
  const manifest = require('../app.json');
  assert.ok(manifest.pages.includes(printRoute));
  assert.ok(manifest.pages.includes(printPath('orders')));
  assert.ok(!manifest.pages.includes(chargeRoute));

  const subpackages = manifest.subPackages || manifest.subpackages || [];
  const charge = subpackages.find(bundle => bundle.root === chargeRoot);
  assert.ok(charge?.pages?.includes(chargePage));
  assert.ok(charge.independent === undefined || charge.independent === false);

  const app = loadApp();
  assert.equal(app.campusPrint.localDemo, true);
  assert.equal(app.campusPrint.developmentOrigin, 'http://127.0.0.1:8010');
  assert.equal(app.campusPrint.schoolOrigin, '');
  assert.equal(app.campusEV.offlinePreview, true);
  assert.equal(app.campusEV.localDemo, true);
  assert.equal(app.campusEV.developmentOrigin, 'http://127.0.0.1:8767');
  assert.equal(app.campusEV.schoolOrigin, '');

  for (const extension of ['.js', '.wxml']) {
    assert.ok(fs.existsSync(path.join(mini, chargeRoute + extension)), chargeRoute + extension);
  }
});

test('the print student page has no secondary charging entry', () => {
  const template = fs.readFileSync(path.join(mini, printRoute + '.wxml'), 'utf8');
  assert.doesNotMatch(template, /新能源充电|openCampusEV/);
  assert.equal(loadPage('print').openCampusEV, undefined);
});

test('the print module still handles print-point QR routes in a host with only printing', t => {
  const redirectTo = t.mock.fn();
  let entry = { path: printRoute, query: { scene: 'd%3Dprinter-a' } };
  global.getApp = () => ({ campusPrint: { localDemo: true } });
  global.wx = { getEnterOptionsSync: () => entry, redirectTo };
  const page = loadPage('print');
  page.syncAccount = () => {};
  page.onLoad(entry.query);
  assert.equal(page.scanId, 'printer-a');

  entry = { path: printRoute, query: { scene: 'device%3Dprinter%20b' } };
  page.onShow();
  assert.equal(redirectTo.mock.callCount(), 1);
  assert.equal(redirectTo.mock.calls[0].arguments[0].url, '/' + printRoute + '?device=printer%20b');
});
