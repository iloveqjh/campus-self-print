const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { spawnSync } = require('node:child_process');
const { mini, printRoot, printPath, loadPage } = require('./wechat-local.cjs');

const app = JSON.parse(fs.readFileSync(path.join(mini, 'app.json'), 'utf8'));
const project = JSON.parse(fs.readFileSync(path.join(mini, 'project.config.json'), 'utf8'));
const builtIn = path.join(process.env['ProgramFiles(x86)'] || '', 'Tencent', '微信web开发者工具',
  'code', 'package.nw', 'node_modules', 'wcc-exec');
const compilers = process.env.WECHAT_COMPILER_DIR || builtIn;
const binary = name => path.join(compilers, process.platform === 'win32' ? name + '.exe' : name);
const campusHome = 'pages/campus/home/index';
const campusRecords = 'pages/campus/records/index';
const campusProfile = 'pages/campus/profile/index';
const campusService = 'pages/campus/service/index';
const chargingRoute = 'campus-ev/pages/charge/index';
const campusTiles = [
  ['payment', '缴费服务'],
  ['card', '一卡通'],
  ['registration', '注册服务'],
  ['utilities', '水电充值'],
  ['water', '直饮水'],
  ['shower', '洗浴热水'],
  ['records', '交易记录'],
  ['print', '校园自助打印'],
  ['charging', '新能源充电']
];

function loadCampusPage(route) {
  let definition;
  global.Page = page => { definition = page; };
  const target = require.resolve(path.join(mini, route));
  delete require.cache[target];
  require(target);
  const page = { ...definition, data: structuredClone(definition.data) };
  page.setData = updates => Object.assign(page.data, updates);
  return page;
}

function loadCampusApp() {
  let appDefinition;
  global.App = definition => { appDefinition = definition; };
  const target = require.resolve('../app');
  delete require.cache[target];
  require(target);
  return appDefinition;
}

test('the school app opens the campus card home and registers its tab bar and service page', () => {
  assert.equal(app.entryPagePath || app.pages[0], campusHome);
  assert.ok(app.pages.includes(campusService));
  assert.deepEqual(app.tabBar.list.map(tab => tab.pagePath), [campusHome, campusRecords, campusProfile]);
  for (const tab of app.tabBar.list) {
    assert.ok(app.pages.includes(tab.pagePath));
    for (const icon of [tab.iconPath, tab.selectedIconPath]) {
      assert.ok(icon, `${tab.pagePath} is missing a tab icon`);
      assert.ok(fs.existsSync(path.join(mini, icon)), icon);
    }
  }
});

test('the school app keeps its print routes and working template bindings', () => {
  assert.equal(project.appid, 'touristappid');
  for (const name of ['print', 'orders', 'admin', 'cashier', 'local-upload', 'payment-demo']) {
    assert.ok(app.pages.includes(printPath(name)));
    const page = printPath(name);
    const source = fs.readFileSync(path.join(mini, page + '.wxml'), 'utf8');
    const instance = loadPage(name);
    const bindings = [...source.matchAll(/\b(?:bind|catch):?[\w-]*\s*=\s*["']([\w$]+)["']/g)];
    assert.ok(bindings.length, page);
    for (const [, handler] of bindings) assert.equal(typeof instance[handler], 'function', page + ': ' + handler);
  }
});

test('the campus home opens native print and charging pages and keeps the other tiles reachable', () => {
  const home = loadCampusPage(campusHome);
  const template = fs.readFileSync(path.join(mini, campusHome + '.wxml'), 'utf8');
  const navigator = template.match(/<navigator\b[^>]+>/)?.[0];
  assert.ok(navigator, 'The home service grid must include a native navigator');
  assert.match(navigator, /\bwx:for="\{\{services\}\}"/);
  assert.match(navigator, /\burl="\{\{item\.url\}\}"/);
  assert.match(navigator, /\bopen-type="\{\{item\.openType\}\}"/);
  assert.deepEqual(home.data.services.map(({ id, name }) => [id, name]), campusTiles);
  for (const tile of home.data.services) {
    assert.ok(fs.existsSync(path.join(mini, tile.icon)), tile.icon);
    if (tile.id === 'records') {
      assert.equal(tile.openType, 'switchTab');
      assert.equal(tile.url, '/' + campusRecords);
    } else {
      assert.equal(tile.openType, 'navigate');
      if (tile.id === 'print') {
        assert.equal(tile.url, '/' + printPath('print'));
      } else if (tile.id === 'charging') {
        assert.equal(tile.url, '/' + chargingRoute + '?preview=1');
        assert.ok(app.subPackages.some(bundle => bundle.pages.some(page => bundle.root + '/' + page === chargingRoute)));
      } else {
        assert.equal(tile.url, '/' + campusService + '?id=' + tile.id);
      }
    }
  }
});

test('the other campus service demonstrations open and expand without backend access', () => {
  let title;
  global.wx = { setNavigationBarTitle: options => { title = options.title; } };
  for (const [id, name] of campusTiles.slice(0, 6)) {
    const page = loadCampusPage(campusService);
    page.onLoad({ id });
    assert.equal(title, name);
    assert.equal(page.data.service.id, id);

    const { label, detail } = page.data.service.sections[0].items[0];
    const event = { currentTarget: { dataset: { label, detail } } };
    page.selectAction(event);
    assert.equal(page.data.activeAction, label);
    assert.equal(page.data.actionDetail, detail);
    page.selectAction(event);
    assert.equal(page.data.activeAction, '');
  }
  for (const id of ['records', 'print', 'charging', 'unknown']) {
    const page = loadCampusPage(campusService);
    page.onLoad({ id });
    assert.equal(page.data.service, null);
  }
});

test('the transaction tab refreshes with completed print and charging simulations', () => {
  const appDefinition = loadCampusApp();
  global.getApp = () => appDefinition;
  const tab = loadCampusPage(campusRecords);
  tab.onShow();
  assert.equal(tab.data.sectionTitle, '示例交易');
  assert.equal(tab.data.records.length, 3);

  appDefinition.recordCampusDemoTransaction({ service: 'print', amountFen: 40 });
  appDefinition.recordCampusDemoTransaction({ service: 'charging', amountFen: 0 });
  appDefinition.recordCampusDemoTransaction({ service: 'charging', amountFen: -100 });
  tab.onShow();
  assert.equal(tab.data.sectionTitle, '本次演示交易');
  assert.deepEqual(tab.data.records.map(({ name, amount, status }) => [name, amount, status]), [
    ['新能源充电', '¥0.00', '模拟充电结束'],
    ['校园自助打印', '¥0.40', '模拟付款成功']
  ]);
});

test('the profile links to both read-only management previews only in preview builds', () => {
  const appDefinition = loadCampusApp();
  global.getApp = () => appDefinition;
  const tab = loadCampusPage(campusProfile);
  for (const [envVersion, enabled] of [['develop', true], ['trial', true], ['release', false], [undefined, false]]) {
    global.wx = { getAccountInfoSync: () => ({ miniProgram: { envVersion } }) };
    tab.onShow();
    assert.equal(tab.data.showManagementDemo, enabled);
  }
  global.wx = { getAccountInfoSync() { throw new Error('unavailable'); } };
  tab.onShow();
  assert.equal(tab.data.showManagementDemo, false);

  const template = fs.readFileSync(path.join(mini, campusProfile + '.wxml'), 'utf8');
  assert.match(template, /wx:if="\{\{showManagementDemo\}\}"/);
  assert.ok(template.includes('url="/' + printPath('admin') + '?preview=1"'));
  assert.ok(template.includes('url="/campus-ev/pages/operations/index?preview=1"'));
  assert.ok(app.subPackages.some(bundle => bundle.root === 'campus-ev' && bundle.pages.includes('pages/operations/index')));
});

test('WeChat compiles the school app with subpackages and the reusable print module in a separate host', {
  skip: fs.existsSync(binary('wcc')) && fs.existsSync(binary('wcsc')) ? false : 'WeChat developer tools compilers not installed',
}, t => {
  const root = fs.realpathSync(os.tmpdir());
  const host = fs.mkdtempSync(path.join(root, 'campus-print-host-test-'));
  t.after(() => {
    const target = fs.realpathSync(host);
    assert.equal(path.dirname(target), root);
    assert.match(path.basename(target), /^campus-print-host-test-[\w-]+$/);
    fs.rmSync(target, { recursive: true, force: true });
  });
  const hostPages = ['home/main', 'wallet/main'];
  for (const page of hostPages) {
    fs.mkdirSync(path.dirname(path.join(host, page)), { recursive: true });
    fs.writeFileSync(path.join(host, page + '.wxml'), '<view class="existing">' + page + '</view>');
    fs.writeFileSync(path.join(host, page + '.js'), 'Page({});');
    fs.writeFileSync(path.join(host, page + '.wxss'), '.existing { color: #312a59; }');
  }
  const bundle = { root: printRoot, pages: ['pages/print/index', 'pages/orders/index', 'pages/admin/index', 'pages/local-upload/index', 'pages/payment-demo/index'] };
  fs.writeFileSync(path.join(host, 'app.json'), JSON.stringify({ pages: hostPages, subPackages: [bundle] }));
  const hostApp = 'App({ globalData: { service: "school" } });';
  fs.writeFileSync(path.join(host, 'app.js'), hostApp);
  fs.cpSync(path.join(mini, printRoot), path.join(host, printRoot), { recursive: true });
  const manifest = JSON.parse(fs.readFileSync(path.join(host, 'app.json'), 'utf8'));
  const routes = [...manifest.pages, ...manifest.subPackages[0].pages.map(page => printRoot + '/' + page)];
  assert.equal(fs.readFileSync(path.join(host, 'app.js'), 'utf8'), hostApp);
  for (const route of routes) {
    assert.equal(fs.existsSync(path.join(host, route + '.js')), true);
    delete require.cache[require.resolve(path.join(host, route + '.js'))];
    global.Page = () => {};
    require(path.join(host, route + '.js'));
  }
  function compile(cwd, tool, files) {
    const result = spawnSync(binary(tool), files, { cwd, windowsHide: true, maxBuffer: 8 * 1024 * 1024 });
    assert.equal(result.status, 0, result.error?.message || result.stderr.toString());
    assert.ok(result.stdout.length, tool + ' returned no compiled data');
  }
  const schoolSubpackages = app.subPackages || app.subpackages || [];
  const schoolRoutes = [
    ...app.pages,
    ...schoolSubpackages.flatMap(bundle => bundle.pages.map(page => bundle.root + '/' + page))
  ];
  for (const [cwd, pages] of [[mini, schoolRoutes], [host, routes]]) {
    const templates = pages.map(page => './' + page + '.wxml');
    for (const template of templates) assert.ok(fs.existsSync(path.join(cwd, template)), template);
    compile(cwd, 'wcc', templates);
    const styles = pages.map(page => './' + page + '.wxss');
    compile(cwd, 'wcsc', ['-pc', String(styles.length), ...styles, './' + printRoot + '/print.wxss']);
  }
});
