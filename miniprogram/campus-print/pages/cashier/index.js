const api = require('../../utils/api');

function receipt(data) {
  if (!data || typeof data.number !== 'string' || !data.number || !Number.isInteger(data.amount_cents) ||
      data.amount_cents < 0 || !['pending', 'paid', 'review', 'expired'].includes(data.status)) {
    throw new Error('未能读取模拟收银状态，请重新查询。');
  }
  return { number: data.number, amount: (data.amount_cents / 100).toFixed(2), status: data.status };
}

Page({
  data: { enabled: false, loading: true, paying: false, leaving: false, error: '', status: '', number: '', amount: '' },

  onLoad(options) {
    this.version = 0;
    this.token = options && /^MCP1-[A-Za-z0-9_-]{43}$/.test(options.token) ? options.token : '';
    this.orderId = options && /^[0-9a-f]{32}$/.test(options.order) ? options.order : '';
  },

  onShow() {
    this.visible = true;
    const enabled = api.canSimulate();
    this.setData({ enabled: enabled && !!this.token, paying: false, leaving: false });
    if (!enabled || !this.token) {
      this.setData({ loading: false, status: '', number: '', amount: '',
        error: enabled ? '收银链接无效，请返回原订单。' : '模拟收银仅在本地开发工具中开放。' });
      return;
    }
    return this.reload();
  },

  onHide() {
    this.visible = false;
    ++this.version;
  },

  onUnload() {
    this.onHide();
    this.token = '';
  },

  async reload() {
    if (!this.visible || !this.token || !api.canSimulate() || this.data.paying || this.data.leaving) return;
    const version = ++this.version;
    this.setData({ loading: true, error: '', status: '' });
    try {
      const result = receipt(await api.getMockCashier(this.token));
      if (this.visible && this.version === version) {
        this.setData(result);
        if (result.status === 'paid') this.leave();
      }
    } catch (error) {
      if (this.visible && this.version === version) this.setData({ error: error.message || '无法读取模拟收银台。' });
    } finally {
      if (this.visible && this.version === version) this.setData({ loading: false });
    }
  },

  async pay() {
    const { status, loading, paying, leaving } = this.data;
    if (!this.visible || !api.canSimulate() || !this.token || status !== 'pending' || loading || paying || leaving) return;
    const version = ++this.version;
    this.setData({ paying: true, error: '' });
    try {
      const result = receipt(await api.payMockCashier(this.token));
      if (!this.visible || version !== this.version) return;
      this.setData(result);
      if (result.status === 'paid') {
        this.setData({ paying: false });
        return this.leave();
      }
    } catch (error) {
      if (this.visible && version === this.version) {
        this.setData({ status: '', error: error.message || '模拟付款结果待核实，请重新查询。' });
      }
    } finally {
      if (this.visible && version === this.version) this.setData({ paying: false });
    }
  },

  leave() {
    if (!this.visible || this.data.paying || this.data.leaving) return;
    this.setData({ leaving: true });
    const route = 'campus-print/pages/orders/index';
    const openOrder = () => wx.redirectTo({
      url: '/' + route + (this.orderId ? '?id=' + encodeURIComponent(this.orderId) : ''),
      fail: () => {
        if (this.visible) this.setData({ leaving: false, error: '未能返回，请重试或从「我的订单」查看。' });
      }
    });
    if (typeof getCurrentPages === 'function') {
      const stack = getCurrentPages();
      const previous = stack[stack.length - 2];
      if (!previous || previous.route !== route || previous.data.id !== this.orderId) return openOrder();
    }
    wx.navigateBack({ delta: 1, fail: openOrder });
  }
});
