const deviceLabels = { available: '空闲', busy: '使用中', offline: '离线', fault: '故障' };
const orderLabels = { charging: '充电中', completed: '已结束', failed: '失败' };

const devices = [
  { id: 'DEMO-AC-01', name: '1 号枪', station: '演示东区充电站', model: '示例 AC 7 kW', status: 'available' },
  { id: 'DEMO-AC-02', name: '2 号枪', station: '演示东区充电站', model: '示例 AC 7 kW', status: 'busy' },
  { id: 'DEMO-DC-01', name: '1 号枪', station: '演示西区充电站', model: '示例 DC 60 kW', status: 'available' },
  { id: 'DEMO-DC-02', name: '2 号枪', station: '演示西区充电站', model: '示例 DC 60 kW', status: 'offline' },
  { id: 'DEMO-DC-03', name: '3 号枪', station: '演示西区充电站', model: '示例 DC 60 kW', status: 'fault' }
].map(device => ({
  ...device,
  statusText: deviceLabels[device.status],
  search: [device.id, device.name, device.station, device.model].join(' ').toLowerCase()
}));

const orders = [
  { id: 'DEMO-EV-003', connectorId: 'DEMO-AC-02', status: 'charging', energyWh: null, amountFen: 0, createdAt: '2026-12-02 16:40' },
  { id: 'DEMO-EV-002', connectorId: 'DEMO-DC-01', status: 'completed', energyWh: 8400, amountFen: 0, createdAt: '2026-12-02 14:10' },
  { id: 'DEMO-EV-001', connectorId: 'DEMO-DC-03', status: 'failed', energyWh: 0, amountFen: 0, createdAt: '2026-12-02 11:25' }
].map(order => {
  const device = devices.find(item => item.id === order.connectorId);
  return {
    ...order,
    deviceName: device.name,
    station: device.station,
    model: device.model,
    statusText: orderLabels[order.status],
    energy: order.energyWh === null ? '待回传' : (order.energyWh / 1000).toFixed(2) + ' kWh',
    amount: '¥' + (order.amountFen / 100).toFixed(2),
    search: [order.id, device.search].join(' ').toLowerCase()
  };
});

const summary = [
  { label: '充电枪口', count: devices.length },
  { label: '空闲枪口', count: devices.filter(device => device.status === 'available').length },
  { label: '进行中订单', count: orders.filter(order => order.status === 'charging').length },
  { label: '异常枪口', count: devices.filter(device => ['offline', 'fault'].includes(device.status)).length }
];

const tabs = [
  { id: 'devices', label: '站点与枪口' },
  { id: 'orders', label: '充电订单' }
];

function filtersFor(labels) {
  return [{ id: '', label: '全部状态' }, ...Object.entries(labels).map(([id, label]) => ({ id, label }))];
}

const views = {
  devices: { data: devices, filters: filtersFor(deviceLabels), searchHint: '搜索站点、枪口或型号' },
  orders: { data: orders, filters: filtersFor(orderLabels), searchHint: '搜索订单号、站点或枪口' }
};

function visibleRows(tab, query = '', statusIndex = 0) {
  const { data, filters, searchHint } = views[tab];
  const keyword = query.trim().toLowerCase();
  const { id: status, label: statusLabel } = filters[statusIndex];
  const rows = data.filter(item => (!status || item.status === status) && item.search.includes(keyword));
  return { tab, query, statusIndex, statusLabel, searchHint, filters, rows, openOrderId: '' };
}

Page({
  data: { allowed: false, tabs, summary: [], tab: 'devices', statusIndex: 0, query: '', filters: [], rows: [], openOrderId: '' },

  onLoad(options) {
    const keys = Object.keys(options || {});
    this.previewRequested = keys.length === 1 && keys[0] === 'preview' && options.preview === '1';
    this.syncAccess();
  },

  onShow() {
    this.syncAccess();
  },

  syncAccess() {
    const app = typeof getApp === 'function' ? getApp() : null;
    const allowed = this.previewRequested && app?.canUseCampusManagementDemo?.() === true;
    if (allowed === this.data.allowed) return;
    if (allowed) {
      this.setData({ allowed, summary, ...visibleRows('devices') });
      return;
    }
    this.setData({ allowed: false, summary: [], rows: [], openOrderId: '' });
  },

  selectTab({ currentTarget: { dataset: { id } } }) {
    if (!this.data.allowed || !tabs.some(tab => tab.id === id) || id === this.data.tab) return;
    this.setData(visibleRows(id));
  },

  search({ detail: { value } }) {
    if (!this.data.allowed) return;
    this.setData(visibleRows(this.data.tab, value, this.data.statusIndex));
  },

  selectStatus({ detail: { value } }) {
    const index = Number(value);
    if (!this.data.allowed || !this.data.filters[index]) return;
    this.setData(visibleRows(this.data.tab, this.data.query, index));
  },

  toggleOrder({ currentTarget: { dataset: { id } } }) {
    if (!this.data.allowed || this.data.tab !== 'orders' || !this.data.rows.some(row => row.id === id)) return;
    this.setData({ openOrderId: this.data.openOrderId === id ? '' : id });
  },

  goBack() {
    wx.navigateBack({ fail: () => wx.switchTab({ url: '/pages/campus/profile/index' }) });
  }
});
