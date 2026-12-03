const api = require('../../utils/api');
const { markEntry, consumeScan, openScannedPoint } = require('../entry');
const { loginState, checkLogin, openHostLogin, enterPage, markPageHidden, syncChangedLogin } = require('../login');

const statusLabels = require('../order-status');
const feedbackLabels = require('../order-feedback');

const refreshIntervals = {
  awaiting_payment: 5000, leased: 5000, queued: 5000, running: 5000,
  submitted: 15000, needs_confirmation: 15000
};

const feedbackReasons = Object.entries(feedbackLabels).map(([value, label]) => ({ value, label }));
const closedFeedbackForm = { feedbackOpen: false, selectedReason: '', feedbackError: '', sendingFeedback: false };
const statusHints = {
  queued: '请在打印点等候。',
  submitted: '请在打印点查看出纸情况。',
  completed: '请到打印点取走文件。',
  needs_confirmation: '请先在打印点查看是否出纸。'
};

function display(order, cashierStatus, payment) {
  const simulated = order.simulation === true && order.payment_provider === 'simulated';
  const cashier = order.cashier_mode === 'local_mock';
  const wechat = order.payment_provider === 'wechat_mini';
  const awaiting = order.print_status === 'awaiting_payment' && order.payment_status === 'unpaid';
  const miniPayment = wechat && awaiting && payment?.id === order.id ? payment : null;
  const canCheckPayment = miniPayment?.check === true;
  const canClosePayment = miniPayment?.close === true;
  const canPay = awaiting && ((simulated && (!cashier || cashierStatus === 'pending')) || (wechat && !canCheckPayment));
  let status = statusLabels[order.print_status] || '状态待核实';
  let refreshInterval = refreshIntervals[order.print_status] || 0;
  if (simulated && awaiting) status = cashier && !cashierStatus ? '查看付款状态' : '待模拟付款';
  if (cashierStatus === 'confirming') { status = '正在核对模拟付款'; refreshInterval = 1500; }
  if (cashierStatus === 'review') { status = '模拟付款待核实'; refreshInterval = 15000; }
  if (cashierStatus === 'expired' && awaiting) { status = '订单已过期'; refreshInterval = 0; }
  if (cashierStatus === 'paid' && awaiting) status = '模拟付款已核实，正在更新订单';
  if (order.payment_status === 'simulated_refunded') status = '已模拟退款';
  if (canCheckPayment) status = '正在确认付款结果';
  if (wechat && order.payment_status === 'wechat_review') status = '付款待核实';
  if (wechat && order.payment_status === 'wechat_closed' && order.print_status === 'awaiting_payment') status = '付款已关闭';
  const canReport = order.feedback_allowed === true && !order.feedback;
  const needsHelp = ['needs_confirmation', 'failed'].includes(order.print_status);
  const statusHint = (needsHelp && !canReport && !order.feedback) || (wechat && order.payment_status === 'wechat_review')
    ? '请联系现场管理员，并提供订单号。'
    : statusHints[order.print_status] || '';
  return {
    ...order, status, canPay, canCheckPayment, canClosePayment, cashier, wechat,
    amount: ((wechat ? order.charged_amount_cents : order.amount_cents) / 100).toFixed(2),
    simulated, refreshInterval, statusHint, canReport,
    feedbackReason: order.feedback && feedbackLabels[order.feedback.reason] || ''
  };
}

function checkWechatPaymentView(view, order) {
  if (view.order_id !== order.id || view.amount_cents !== order.charged_amount_cents || view.currency !== 'CNY' ||
      !['unstarted', 'creating', 'pending', 'unknown', 'paid', 'closed', 'review'].includes(view.status)) {
    throw new Error('付款信息与订单不一致，请刷新订单。');
  }
}

Page({
  data: {
    id: '', list: [], detail: null, page: 1, pages: 1, loading: true, error: '', paymentError: '',
    paying: false, allowDemo: false, allowWechat: false, loggedIn: false, feedbackReasons, ...closedFeedbackForm, ...loginState
  },

  onLoad(options) {
    markEntry();
    this.version = 0;
    this.alive = true;
    this.firstOrderId = options && options.id || '';
    this.startCashier = !!(this.firstOrderId && options.cashier === '1');
    this.syncAccount();
  },

  onShow() {
    const point = consumeScan();
    if (point) {
      openScannedPoint(point, () => this.setData({ error: '未能打开打印点，请重新扫码。' }));
      return;
    }
    return enterPage(this, this.showOrders);
  },

  showOrders() {
    this.syncAccount();
    this.visible = true;
    if (!this.accountKey) return;
    if (this.returningCashier) {
      this.returningCashier = false;
      this.setData({ detail: null, loading: true, paymentError: '' });
    }
    return this.reload();
  },

  syncAccount() {
    const key = api.currentAccountKey();
    if (key === this.accountKey) return;
    this.accountKey = key;
    ++this.version;
    clearTimeout(this.pollTimer);
    this.capabilities = null;
    this.cashierOffer = null;
    this.wechatPayment = null;
    if (!this.firstOrderId) this.startCashier = false;
    this.setData({
      loggedIn: !!key, id: key ? this.firstOrderId : '', detail: null, list: [], page: 1, pages: 1, loading: !!key,
      allowDemo: false, allowWechat: false, paying: false, error: '', paymentError: '', ...closedFeedbackForm
    });
    if (key) this.firstOrderId = '';
    else this.checkLogin();
  },

  checkLogin, openHostLogin,

  onHide() {
    this.visible = false;
    this.cashierOffer = null;
    this.version++;
    if (this.alive) markPageHidden(this);
    clearTimeout(this.pollTimer);
    if (this.alive && this.data.feedbackOpen) this.setData(closedFeedbackForm);
  },

  onUnload() {
    this.alive = false;
    this.onHide();
  },

  async onPullDownRefresh() {
    try { await this.reload(); } finally { wx.stopPullDownRefresh(); }
  },

  async reload() {
    this.syncAccount();
    if (!this.accountKey || this.data.sendingFeedback || this.data.paying) return;
    clearTimeout(this.pollTimer);
    const version = ++this.version;
    const { id, page } = this.data;
    let openCashier = false;
    const wechatLogin = api.loginMode() === 'wechat';
    this.setData({ loading: true, error: '' });
    try {
      const [result, capabilities] = await Promise.all([
        id ? api.getOrder(id) : api.getOrders(page),
        (!wechatLogin && this.capabilities) || api.getCapabilities()
      ]);
      if (!this.visible || version !== this.version) return;
      this.capabilities = capabilities;
      const allowDemo = api.canSimulate() && capabilities.simulation_available === true;
      const allowWechat = wechatLogin && capabilities.school_payment_available === true;
      if (id) {
        let order = result;
        let checkout;
        this.cashierOffer = null;
        if (order.cashier_mode === 'local_mock' && allowDemo) {
          checkout = await api.getCashierOrder(id);
          if (!this.visible || version !== this.version) return;
          if (checkout.order_id !== id || !['pending', 'confirming', 'paid', 'review', 'expired'].includes(checkout.status) ||
              (checkout.status === 'pending' && !checkout.token)) {
            throw new Error('模拟付款状态无法确认，请刷新。');
          }
          if (checkout.status === 'paid' && order.print_status === 'awaiting_payment') {
            order = await api.getOrder(id);
            if (!this.visible || version !== this.version) return;
          }
          if (checkout.status === 'pending' && checkout.token) this.cashierOffer = checkout;
        }
        const detail = display(order, checkout && checkout.status, this.wechatPayment);
        if (this.wechatPayment?.id === id && order.payment_status !== 'unpaid') this.wechatPayment = null;
        openCashier = !!(this.startCashier && this.cashierOffer && detail.canPay);
        this.startCashier = false;
        this.setData({ detail, allowDemo, allowWechat, paymentError: detail.canPay || detail.canCheckPayment ? this.data.paymentError : '' });
        if (!detail.canReport && this.data.feedbackOpen) this.setData(closedFeedbackForm);
      } else {
        this.setData({ list: result.orders.map(order => display(order, null, this.wechatPayment)),
          page: result.page, pages: result.pages, allowDemo, allowWechat });
      }
    } catch (error) {
      if (this.visible && version === this.version) {
        this.cashierOffer = null;
        this.setData({ error: error.message || '无法读取订单，请重试。' });
      }
    } finally {
      syncChangedLogin(this);
      if (this.visible && version === this.version) {
        this.setData({ loading: false });
        const orders = id ? (this.data.detail ? [this.data.detail] : []) : this.data.list;
        const intervals = orders.map(order => order.refreshInterval).filter(Boolean);
        if (id && this.data.detail?.feedback?.status === 'open') intervals.push(15000);
        if (intervals.length && !this.data.paying) {
          this.pollTimer = setTimeout(() => this.reload(), Math.min(...intervals));
        }
      }
    }
    if (openCashier && this.visible && version === this.version) return this.pay();
  },

  selectOrder(event) {
    this.startCashier = false;
    this.setData({ id: event.currentTarget.dataset.id, detail: null, paymentError: '', ...closedFeedbackForm });
    return this.reload();
  },

  showList() {
    if (this.data.paying || this.data.sendingFeedback) return;
    this.startCashier = false;
    this.setData({ id: '', detail: null, page: 1, paymentError: '', ...closedFeedbackForm });
    return this.reload();
  },

  turnPage(event) {
    const page = this.data.page + Number(event.currentTarget.dataset.step);
    if (!Number.isInteger(page) || page < 1 || page > this.data.pages) return;
    this.setData({ page });
    return this.reload();
  },

  toggleFeedback() {
    if (this.data.sendingFeedback || !this.data.detail?.canReport) return;
    this.setData(this.data.feedbackOpen ? closedFeedbackForm : { feedbackOpen: true });
  },

  selectFeedbackReason(event) {
    const reason = event.detail.value;
    if (this.data.sendingFeedback || !feedbackReasons.some(option => option.value === reason)) return;
    this.setData({ selectedReason: reason, feedbackError: '' });
  },

  async submitFeedback() {
    this.syncAccount();
    const account = this.accountKey;
    const { id, detail, sendingFeedback, selectedReason, feedbackOpen, loading, error } = this.data;
    if (!this.visible || !id || detail?.id !== id || !detail.canReport || !feedbackOpen ||
        sendingFeedback || !selectedReason || loading || error) return;
    clearTimeout(this.pollTimer);
    const version = ++this.version;
    const isCurrent = () => this.visible && this.version === version && this.accountKey === account &&
      api.currentAccountKey() === account;
    this.setData({ sendingFeedback: true, feedbackError: '' });
    try {
      const feedback = await api.createOrderFeedback(id, selectedReason);
      if (isCurrent()) {
        const updated = display({ ...detail, feedback, feedback_allowed: false });
        this.setData({ detail: updated, ...closedFeedbackForm });
      }
    } catch (error) {
      if (isCurrent()) this.setData({ feedbackError: error.message || '反馈未能提交，请重试。' });
    } finally {
      syncChangedLogin(this);
      if (isCurrent()) {
        this.setData({ sendingFeedback: false });
        await this.reload();
      }
    }
  },

  async pay() {
    this.syncAccount();
    const account = this.accountKey;
    const { id, detail, allowDemo, allowWechat, paying } = this.data;
    const demo = detail?.canPay && detail.simulated && allowDemo && api.canSimulate();
    const wechat = detail?.wechat && api.loginMode() === 'wechat' &&
      (detail.canCheckPayment || (detail.canPay && allowWechat));
    if (!this.visible || !id || detail?.id !== id || (!demo && !wechat) ||
        paying || this.data.loading || this.data.error) return;
    const currentOrder = () => this.alive && this.data.id === id && this.accountKey === account &&
      api.currentAccountKey() === account;
    clearTimeout(this.pollTimer);
    ++this.version;
    this.setData({ paying: true, paymentError: '' });
    let navigated = false;
    try {
      if (wechat) {
        let outcome;
        if (!detail.canCheckPayment) {
          const checkout = await api.prepareWechatPayment(id);
          if (!currentOrder() || !this.visible) return;
          checkWechatPaymentView(checkout, detail);
          if (!['pending', 'unknown', 'creating'].includes(checkout.status)) return;
          this.wechatPayment = { id, check: true, close: checkout.can_close === true };
          if (checkout.status === 'pending' && checkout.payment_parameters) {
            outcome = await api.openWechatPayment(checkout.payment_parameters);
          } else if (checkout.status === 'pending') {
            outcome = 'unavailable';
          }
        }
        if (!currentOrder()) return;
        const checked = await api.reconcileWechatPayment(id);
        if (!currentOrder()) return;
        checkWechatPaymentView(checked, detail);
        const retry = checked.status === 'unstarted' || (checked.status === 'pending' && (!outcome || outcome === 'cancelled'));
        this.wechatPayment = { id, check: !retry, close: checked.can_close === true };
        if (outcome === 'cancelled') this.setData({ paymentError: '已取消付款。' });
      } else if (detail.cashier) {
        const offer = this.cashierOffer;
        if (!offer || offer.order_id !== id) throw new Error('请刷新后重新进入模拟收银台。');
        this.returningCashier = true;
        await new Promise((resolve, reject) => wx.navigateTo({
          url: '/campus-print/pages/cashier/index?token=' + encodeURIComponent(offer.token) + '&order=' + encodeURIComponent(id),
          success: resolve, fail: () => reject(new Error('未能打开模拟收银台，请重试。'))
        }));
        navigated = true;
      } else {
        // Existing demo orders predate the independent cashier.
        const paid = await api.payDemoOrder(id);
        if (this.visible && currentOrder()) this.setData({ detail: display(paid) });
      }
    } catch (error) {
      this.returningCashier = false;
      if (this.visible && currentOrder()) this.setData({ paymentError: error.message || '付款状态待核实，请刷新。' });
    } finally {
      syncChangedLogin(this);
      if (currentOrder()) {
        this.setData({ paying: false });
        if (!navigated && this.visible) await this.reload();
      }
    }
  },

  async closePayment() {
    this.syncAccount();
    const account = this.accountKey;
    const { id, detail, paying, loading, error } = this.data;
    if (!this.visible || !id || detail?.id !== id || !detail.canClosePayment || api.loginMode() !== 'wechat' ||
        paying || loading || error) return;
    const currentOrder = () => this.alive && this.data.id === id && this.accountKey === account &&
      api.currentAccountKey() === account;
    clearTimeout(this.pollTimer);
    ++this.version;
    this.setData({ paying: true, paymentError: '' });
    try {
      const confirmed = await new Promise((resolve, reject) => wx.showModal({
        title: '取消这笔订单？',
        content: '系统会先核对付款结果，未付款才会取消。',
        confirmText: '取消订单',
        cancelText: '返回',
        success: result => resolve(result.confirm),
        fail: () => reject(new Error('未能打开确认提示，请重试。'))
      }));
      if (!confirmed || !this.visible || !currentOrder()) return;
      this.wechatPayment = { id, check: true, close: false };
      const checked = await api.closeWechatPayment(id);
      if (!currentOrder()) return;
      checkWechatPaymentView(checked, detail);
      this.wechatPayment = { id, check: true, close: checked.can_close === true };
      if (!['paid', 'closed', 'review'].includes(checked.status)) {
        this.setData({ paymentError: '取消结果待核实，请查询付款结果。' });
      }
    } catch (error) {
      if (this.visible && currentOrder()) this.setData({ paymentError: error.message || '取消结果待核实，请查询付款结果。' });
    } finally {
      syncChangedLogin(this);
      if (currentOrder()) {
        this.setData({ paying: false });
        if (this.visible) await this.reload();
      }
    }
  }
});
