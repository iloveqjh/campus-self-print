const api = require('../../utils/api');
const { markEntry, consumeScan, openScannedPoint } = require('../entry');
const { loginState, checkLogin, openHostLogin, enterPage, markPageHidden } = require('../login');
const labels = require('../order-status');
const feedbackReasons = require('../order-feedback');
const preview = require('./demo-fixtures');

const attentionStatuses = new Set(['failed', 'needs_confirmation', 'submitted']);

function emptyView() {
  return {
    allowed: false, denied: false, pairAvailable: false, section: 'devices', devices: [], list: [],
    detail: null, selectedId: '', searchInput: '', query: '', attention: false, page: 1, pages: 1,
    pendingFeedback: 0, loading: false, busy: false, error: '', reason: '', actionError: ''
  };
}

function displayOrder(order) {
  const feedback = order.feedback;
  return Object.assign({}, order, {
    statusLabel: labels[order.print_status] || '状态待核实',
    feedbackReason: feedback ? feedbackReasons[feedback.reason] || '' : '',
    pendingFeedback: !!feedback && feedback.status === 'open'
  });
}

function confirmAction(title, content, confirmText) {
  return new Promise((resolve, reject) => wx.showModal({
    title, content, confirmText, success: answer => resolve(answer.confirm), fail: reject
  }));
}

Page({
  data: Object.assign({
    loggedIn: false, supportsAdmin: true, demoWorkspace: false,
    managementPreview: false, managementPreviewDenied: false
  }, loginState, emptyView()),

  onLoad(options) {
    this.alive = true;
    this.version = 0;
    const query = options || {};
    this.previewRequested = Object.prototype.hasOwnProperty.call(query, 'preview');
    if (this.previewRequested) {
      this.validPreviewEntry = query.preview === '1' && Object.keys(query).length === 1;
      return;
    }
    markEntry();
    this.pairingEntry = query.pair === '1';
    this.syncAccount();
  },

  onShow() {
    this.visible = true;
    if (this.previewRequested) return this.reloadPreview();
    const point = consumeScan();
    if (point) {
      openScannedPoint(point, () => this.setData({ error: '未能打开打印点，请重新扫码。' }));
      return;
    }
    return enterPage(this, this.showAdmin);
  },

  showAdmin() {
    this.syncAccount();
    if (this.accountKey && this.data.supportsAdmin) return this.reload();
  },

  checkLogin() {
    if (!this.previewRequested) return checkLogin.call(this);
  },

  openHostLogin() {
    if (!this.previewRequested) return openHostLogin.call(this);
  },

  clearPrivate() {
    ++this.version;
    this.pairingCode = '';
    this.setData(emptyView());
  },

  syncAccount() {
    if (this.previewRequested) return;
    const key = api.currentAccountKey();
    if (this.accountKey === key) return;
    this.accountKey = key;
    this.clearPrivate();
    const mode = api.loginMode();
    const supportsAdmin = mode === 'wechat' || mode === 'demo';
    this.setData({ loggedIn: !!key, supportsAdmin, demoWorkspace: mode === 'demo' });
    if (!key && supportsAdmin) this.checkLogin();
  },

  onHide() {
    this.visible = false;
    if (this.previewRequested) return;
    markPageHidden(this);
    this.clearPrivate();
  },

  onUnload() {
    this.visible = false;
    this.alive = false;
    this.pairingCode = '';
    ++this.version;
  },

  current(version) {
    if (this.previewRequested || !this.visible || !this.alive || version !== this.version) return false;
    if (this.accountKey === api.currentAccountKey()) return true;
    this.syncAccount();
    return false;
  },

  fail(error) {
    if (error.status === 401 || error.status === 403) {
      this.clearPrivate();
      this.setData({ denied: true });
    } else {
      this.setData({ error: error.message || '无法获取最新状态，请刷新。' });
    }
  },

  async reload() {
    if (this.previewRequested) return this.reloadPreview();
    this.syncAccount();
    if (!this.visible || !this.accountKey || !this.data.supportsAdmin || this.data.busy) return;
    const version = ++this.version;
    this.setData({ loading: true, error: '' });
    try {
      if (!this.data.allowed) {
        const access = await api.getAdminAccess(this.pairingEntry);
        if (!this.current(version)) return;
        if (access.allowed !== true) {
          this.pairingCode = this.pairingEntry && access.pairing_code || '';
          this.setData({ denied: true, pairAvailable: !!this.pairingCode });
          return;
        }
        this.pairingCode = '';
        this.setData({ allowed: true, denied: false, pairAvailable: false });
      }
      const { selectedId, section, page, attention, query } = this.data;
      if (selectedId) {
        const result = await api.getAdminOrder(selectedId);
        if (this.current(version)) this.setData({ detail: displayOrder(result) });
      } else if (section === 'devices') {
        const result = await api.getAdminOverview();
        if (this.current(version)) {
          this.setData({ devices: result.devices, pendingFeedback: result.pending_feedback_count || 0 });
        }
      } else {
        const result = await api.getAdminOrders(page, attention, query);
        if (this.current(version)) this.setData({ list: result.orders.map(displayOrder), page: result.page, pages: result.pages });
      }
    } catch (error) {
      if (this.current(version)) this.fail(error);
    } finally {
      if (this.current(version)) this.setData({ loading: false });
    }
  },

  reloadPreview() {
    if (!this.previewRequested || !this.visible || !this.alive) return;
    const app = this.validPreviewEntry && typeof getApp === 'function' ? getApp() : null;
    const enabled = typeof app?.canUseCampusManagementDemo === 'function' && app.canUseCampusManagementDemo() === true;
    if (!enabled) {
      this.setData({ ...emptyView(), managementPreview: false, managementPreviewDenied: true });
      return;
    }
    const { selectedId, query, attention } = this.data;
    const orders = preview.orders.map(displayOrder);
    const detail = selectedId ? orders.find(order => order.id === selectedId) : null;
    const search = query.toLowerCase();
    const list = orders.filter(order => order.number.toLowerCase().includes(search) &&
      (!attention || order.pendingFeedback || attentionStatuses.has(order.print_status)));
    this.setData({
      managementPreview: true, managementPreviewDenied: false,
      devices: preview.devices, pendingFeedback: orders.filter(order => order.pendingFeedback).length,
      list, detail: detail || null, selectedId: detail ? detail.id : '', page: 1, pages: 1
    });
  },

  async onPullDownRefresh() {
    try { await this.reload(); } finally { wx.stopPullDownRefresh(); }
  },

  copyPairingCode() {
    if (this.previewRequested) return;
    this.syncAccount();
    if (this.visible && this.pairingEntry && this.data.denied && this.pairingCode) {
      wx.setClipboardData({ data: this.pairingCode, fail: () => wx.showToast({ title: '未能复制，请重试', icon: 'none' }) });
    }
  },

  selectSection(event) {
    const section = event.currentTarget.dataset.section;
    if (this.data.busy || this.data.section === section) return;
    this.setData({ section, selectedId: '', detail: null });
    return this.reload();
  },

  changeSearch(event) { this.setData({ searchInput: event.detail.value }); },

  search() {
    this.setData({ query: this.data.searchInput.trim(), page: 1, list: [] });
    return this.reload();
  },

  showAttentionOrders() {
    if (this.data.busy) return;
    this.setData({ section: 'orders', attention: true, query: '', searchInput: '', page: 1, list: [] });
    return this.reload();
  },

  toggleAttention() {
    this.setData({ attention: !this.data.attention, page: 1, list: [] });
    return this.reload();
  },

  turnPage(event) {
    const page = this.data.page + Number(event.currentTarget.dataset.step);
    if (page < 1 || page > this.data.pages) return;
    this.setData({ page, list: [] });
    return this.reload();
  },

  selectOrder(event) {
    this.setData({ selectedId: event.currentTarget.dataset.id, detail: null, reason: '', actionError: '' });
    return this.reload();
  },

  backToOrders() {
    if (this.data.busy) return;
    this.setData({ selectedId: '', detail: null, reason: '', actionError: '' });
    return this.reload();
  },

  changeReason(event) {
    if (!this.previewRequested) this.setData({ reason: event.detail.value, actionError: '' });
  },

  async resolveOrder(event) {
    if (this.previewRequested) return;
    this.syncAccount();
    const { detail, allowed, busy, loading } = this.data;
    const outcome = event.currentTarget.dataset.outcome;
    if (!detail || !allowed || busy || loading) return;
    const complete = outcome === 'completed';
    if (!(complete ? detail.can_confirm_completed === true : outcome === 'failed' && detail.can_confirm_failed === true)) return;
    const reason = this.data.reason.trim();
    if (reason.length < 3 || reason.length > 500) {
      this.setData({ actionError: '请填写 3 至 500 字的现场核实原因。' });
      return;
    }
    const action = complete ? (detail.simulation ? '确认模拟完成' : '确认已出纸') : '标记打印失败';
    const version = this.version;
    this.setData({ busy: true, actionError: '' });
    let refreshMessage = '';
    try {
      const confirmed = await confirmAction(action + '？', '订单 ' + detail.number + '\n' + reason, '确认');
      if (!confirmed || !this.current(version)) return;
      const result = await api.resolveAdminOrder(detail.id, outcome, reason);
      if (this.current(version)) this.setData({ detail: displayOrder(result), reason: '' });
    } catch (error) {
      if (!this.current(version)) return;
      if (error.status === 401 || error.status === 403) this.fail(error);
      else if (error.status === 409 || !error.status) {
        refreshMessage = error.status === 409 ? '订单状态已更新，请核对最新结果。' : '提交结果待核实，请查看最新订单状态。';
        this.setData({ detail: null });
      } else this.setData({ actionError: error.message || '核实结果提交失败，请重试。' });
    } finally {
      if (this.current(version)) {
        this.setData({ busy: false });
        if (refreshMessage) {
          await this.reload();
          if (this.visible && this.data.detail && this.data.detail.id === detail.id) this.setData({ actionError: refreshMessage });
        }
      }
    }
  },

  async toggleDevice(event) {
    if (this.previewRequested) return;
    this.syncAccount();
    if (!this.data.allowed || this.data.busy || this.data.loading) return;
    const device = this.data.devices.find(item => item.id === event.currentTarget.dataset.id);
    if (!device) return;
    const version = this.version;
    const pause = !device.paused;
    this.setData({ busy: true, error: '' });
    let changed = false;
    try {
      const confirmed = await confirmAction(pause ? '暂停接单？' : '恢复接单？',
        device.name + (pause ? '将暂停接受新订单。' : '将恢复接受新订单。'), pause ? '暂停' : '恢复');
      if (!confirmed || !this.current(version)) return;
      await api.setAdminDevicePaused(device.id, pause);
      changed = true;
    } catch (error) {
      if (this.current(version)) this.fail(error);
    } finally {
      if (this.current(version)) {
        this.setData({ busy: false });
        if (changed) await this.reload();
      }
    }
  }
});
