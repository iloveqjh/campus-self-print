const { test } = require('node:test');
const assert = require('node:assert/strict');

function loadPage(t, app) {
  let definition;
  const previousApp = global.getApp;
  const previousPage = global.Page;
  global.getApp = () => app;
  global.Page = page => { definition = page; };
  t.after(() => {
    global.getApp = previousApp;
    global.Page = previousPage;
  });
  const path = require.resolve('../campus-ev/pages/operations/index');
  delete require.cache[path];
  require(path);
  const page = { ...definition, data: structuredClone(definition.data) };
  page.setData = changes => Object.assign(page.data, changes);
  return page;
}

const tap = id => ({ currentTarget: { dataset: { id } } });
const input = value => ({ detail: { value } });

test('充电管理在直接进入、附带其他参数或演示权限失效时隐藏合成数据', t => {
  let access = true;
  const page = loadPage(t, { canUseCampusManagementDemo: () => access });
  page.onLoad({});
  assert.equal(page.data.allowed, false);
  page.onLoad({ preview: '1', connector: 'DEMO-AC-01' });
  assert.equal(page.data.allowed, false);
  page.onLoad({ preview: '1' });
  assert.equal(page.data.allowed, true);
  assert.equal(page.data.rows.length, 5);

  page.selectTab(tap('orders'));
  page.toggleOrder(tap(page.data.rows[0].id));
  access = false;
  page.onShow();
  assert.equal(page.data.allowed, false);
  assert.deepEqual(page.data.rows, []);
  assert.deepEqual(page.data.summary, []);
  assert.equal(page.data.openOrderId, '');
});

test('充电管理可检索示例枪口并筛选和展开充电订单', t => {
  const page = loadPage(t, { canUseCampusManagementDemo: () => true });
  page.onLoad({ preview: '1' });
  page.search(input(' 西区 '));
  page.selectStatus(input('3'));
  assert.deepEqual(page.data.rows.map(row => row.id), ['DEMO-DC-02']);

  page.selectTab(tap('orders'));
  assert.equal(page.data.query, '');
  page.selectStatus(input('2'));
  assert.equal(page.data.rows.length, 1);
  const [order] = page.data.rows;
  assert.equal(order.statusText, '已结束');
  assert.equal(order.model, '示例 DC 60 kW');
  assert.equal(order.energy, '8.40 kWh');
  assert.equal(order.amount, '¥0.00');
  assert.match(order.createdAt, /^2026-12-02 /);
  page.toggleOrder(tap(order.id));
  assert.equal(page.data.openOrderId, order.id);
  page.search(input('未匹配'));
  assert.deepEqual(page.data.rows, []);
  assert.equal(page.data.openOrderId, '');
});
