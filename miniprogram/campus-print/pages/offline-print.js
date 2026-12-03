const MAX_PAGES = 500;
const FEN_PER_FACE = 10;
const SAMPLE_NAME = '三页打印样例';
const samplePages = [
  { title: '校园自助打印', lines: ['这是一份三页的打印演示文件。', '你可以在设置中指定需要打印的页码。'] },
  { title: '打印设置', lines: ['每份文档都从新的一张纸开始。', '试试双面打印，比较用纸数量。'] },
  { title: '订单进度', lines: ['确认模拟付款后可查看打印进度。', '手机演示不会派发打印任务。'] }
];
let pendingCheckout;
let checkoutSequence = 0;
let orderSequence = 0;
let orders = [];

function countSelectedPages(range, total) {
  const normalized = range.trim().toLowerCase().replace(/，/g, ',').replace(/[－–]/g, '-');
  if (!normalized || normalized === 'all' || normalized === '全部') return total;
  const pages = new Set();
  for (const segment of normalized.split(',')) {
    const match = /^([1-9]\d*)(?:\s*-\s*([1-9]\d*))?$/.exec(segment.trim());
    if (!match) throw new Error('请输入页码，例如 1、1-3 或 1,3。');
    const start = Number(match[1]);
    const end = Number(match[2] || match[1]);
    if (start > end || end > total) throw new Error('页码必须在 1 到 ' + total + ' 之间，范围从小到大填写。');
    for (let page = start; page <= end; page += 1) pages.add(page);
  }
  return pages.size;
}

function quoteOffline({ name, totalPages, range, copies, duplex }) {
  if (!/^\d+$/.test(String(totalPages)) || Number(totalPages) < 1 || Number(totalPages) > MAX_PAGES) {
    throw new Error('请填写 1 到 ' + MAX_PAGES + ' 之间的实际页数。');
  }
  const count = countSelectedPages(range, Number(totalPages));
  const faces = count * copies;
  const sheets = (duplex ? Math.ceil(count / 2) : count) * copies;
  const amountFen = faces * FEN_PER_FACE;
  return {
    name, pageCount: count, faces, sheets, copies,
    sides: duplex ? '双面' : '单面',
    amountFen, amount: (amountFen / 100).toFixed(2), unitPrice: (FEN_PER_FACE / 100).toFixed(2)
  };
}

function prepareCheckout(quote) {
  const id = String(++checkoutSequence);
  pendingCheckout = { id, quote };
  return id;
}

function takeCheckout(id) {
  if (pendingCheckout?.id !== id) return null;
  const checkout = pendingCheckout;
  pendingCheckout = undefined;
  return checkout.quote;
}

function recordOrder(quote) {
  const order = {
    number: 'DEMO-' + String(++orderSequence).padStart(3, '0'),
    pageCount: quote.pageCount,
    sheets: quote.sheets,
    copies: quote.copies,
    sides: quote.sides,
    amount: quote.amount
  };
  orders = [order, ...orders].slice(0, 10);
  return order;
}

function clearSession() {
  pendingCheckout = undefined;
  orders = [];
}

module.exports = {
  MAX_PAGES, SAMPLE_NAME, samplePages, quoteOffline, prepareCheckout, takeCheckout, recordOrder, clearSession,
  recentOrders: () => orders
};
