const api = require('../../api');
const { canOpenOfflinePreview, createOfflinePreview, exampleCode } = require('../../offline-preview');
const { parseEntry, parseScan, parsePreviewScan } = require('./scan');

const roles = [
  { id: 'campus', label: '校内白名单' },
  { id: 'staff', label: '教职工' },
  { id: 'visitor', label: '校外人员' }
];
const connectorLabels = { available: '可用', busy: '使用中', offline: '离线', fault: '故障' };
const orderLabels = {
  starting: '启动中', charging: '充电中', stopping: '结束中',
  completed: '已结束', failed: '失败', uncertain: '待核实'
};
const orderHints = {
  starting: '等待设备确认启动。',
  stopping: '等待设备确认结束。',
  failed: '设备操作失败，可在订单详情查看记录。',
  uncertain: '设备确认结果待核实，请刷新查看最新状态。'
};
const ongoingStatuses = new Set(['starting', 'charging', 'stopping', 'uncertain']);
const unsupportedCode = '无法识别充电码，请扫描本小程序的充电码或从列表选择枪口。';
const unsupportedPreviewCode = '请扫描配套示例码，或点「用示例码」。';
const deviceUnavailable = '现场设备尚未接入，暂不能查看现场枪口或启停充电。';
const unavailableCapabilities = { deviceConnected: false, canStart: false, canStop: false };
const loginLabels = {
  wechat: { title: '微信身份', button: '微信登录', verified: '微信登录已验证' },
  host: { title: '校园账号', button: '登录校园账号', verified: '校园账号已验证' }
};

function deviceCapabilities(value) {
  if (value?.deviceConnected !== true) return unavailableCapabilities;
  return { deviceConnected: true, canStart: value.canStart === true, canStop: value.canStop === true };
}

function isFreeQuote(quote) {
  return quote?.mode === 'free' && quote.payableFen === 0;
}

function money(fen) {
  return Number.isSafeInteger(fen) && fen >= 0 ? '¥' + (fen / 100).toFixed(2) : '—';
}

function orderTime(value) {
  const date = new Date(value || '');
  if (!Number.isFinite(date.getTime())) return '—';
  const pad = number => String(number).padStart(2, '0');
  return date.getFullYear() + '-' + pad(date.getMonth() + 1) + '-' + pad(date.getDate())
    + ' ' + pad(date.getHours()) + ':' + pad(date.getMinutes());
}

function settlementPending(order) {
  return order.status === 'completed' && order.settlementStatus === 'pending';
}

function displayOrder(order, stations, offlinePreview = false) {
  if (!order) return null;
  const connector = stations.flatMap(station => station.connectors).find(item => item.id === order.connectorId);
  const waitingForSettlement = settlementPending(order);
  const awaitingEnergy = order.energyWh === null && ongoingStatuses.has(order.status);
  return {
    ...order,
    connectorName: connector ? connector.name : order.connectorId,
    statusClass: waitingForSettlement ? 'settlement-pending' : order.status,
    statusText: waitingForSettlement ? '已停充 · 待出账' : orderLabels[order.status] || '状态待核实',
    hint: order.connectorReleasePending ? '拔枪后，枪口才会恢复可用。' : orderHints[order.status] || '',
    energyText: awaitingEnergy || waitingForSettlement ? (offlinePreview ? '—' : '待回传')
      : Number.isSafeInteger(order.energyWh) && order.energyWh >= 0 ? String(order.energyWh) + ' Wh' : '—',
    awaitingEnergy,
    payableText: money(order.payableFen),
    createdText: orderTime(order.createdAt)
  };
}

function statusOf(error) {
  return error && (error.statusCode || error.status);
}

function messageOf(error, fallback) {
  return error && error.message || fallback;
}

function confirmation(options) {
  return new Promise((resolve, reject) => wx.showModal({
    ...options, confirmColor: '#54398c', cancelText: '返回',
    success: result => resolve(result.confirm === true), fail: reject
  }));
}

Page({
  data: {
    roles, isDemo: false, mode: 'unconfigured', environmentMessage: '', initialized: false,
    busyAction: '', canStart: false, canStop: false, signedIn: false, persona: '', error: '',
    scanIssue: '', scanBusy: false, stations: [], selected: null,
    currentOrder: null, orders: [], detail: null, ordersChecked: false
  },

  onLoad(options) {
    const entry = parseEntry(options);
    this.client = canOpenOfflinePreview(options, api) ? createOfflinePreview() : api;
    this.model = {
      environment: null, account: '', version: 0, alive: true, visible: false, resume: false,
      wechatResumeAttempted: false,
      candidate: entry.connectorId, invalidScan: entry.invalid, scanning: false,
      stations: [], stationsReady: false, capabilities: unavailableCapabilities,
      initialized: false, error: '', attempts: new Map()
    };
    this.clearPrivate();
    this.syncIdentity();
    this.render();
  },

  onShow() {
    this.model.visible = true;
    this.model.resume = true;
    this.model.wechatResumeAttempted = false;
    this.syncIdentity();
    this.render();
    return this.resume();
  },

  onHide() {
    this.model.visible = false;
    ++this.model.version;
    this.clearPrivate(false);
    this.model.error = '';
    clearTimeout(this.pollTimer);
    this.render();
  },

  onUnload() {
    this.model.alive = false;
    this.onHide();
  },

  async onPullDownRefresh() {
    try { await this.refresh(); } finally { wx.stopPullDownRefresh(); }
  },

  clearPrivate(clearAttempts = true) {
    const m = this.model;
    m.signedIn = false;
    m.persona = '';
    m.quote = null;
    m.quoteIssue = '';
    m.orders = [];
    m.ordersChecked = false;
    m.lastOrder = null;
    m.detail = null;
    if (clearAttempts) m.attempts.clear();
  },

  syncIdentity() {
    const m = this.model;
    const next = this.client.environment();
    const account = next.mode === 'unconfigured' ? '' : this.client.accountKey() || '';
    const modeChanged = !m.environment || m.environment.mode !== next.mode;
    m.environment = next;
    if (!modeChanged && m.account === account) return false;

    m.account = account;
    ++m.version;
    m.error = '';
    this.clearPrivate();
    m.stations = [];
    m.stationsReady = false;
    m.capabilities = unavailableCapabilities;
    m.initialized = false;
    if (modeChanged) {
      m.wechatConnected = false;
      m.wechatResumeAttempted = false;
    }
    clearTimeout(this.pollTimer);
    return true;
  },

  resume() {
    const m = this.model;
    if (!m.visible || !m.resume || this.job) return;
    m.resume = false;
    return this.run('refresh', async job => {
      let loginError = '';
      const resumeWechat = m.environment.mode === 'wechat' && !m.account && m.wechatConnected && !m.wechatResumeAttempted;
      if (resumeWechat) m.wechatResumeAttempted = true;
      if (m.account || resumeWechat) {
        try { await this.connect(job); }
        catch (error) { loginError = messageOf(error, '暂时无法验证充电账号。'); }
      }
      if (this.current(job)) {
        await this.readData(job);
        if (this.current(job) && loginError) m.error = loginError;
      }
    });
  },

  refresh() {
    const m = this.model;
    if (!m.visible || this.job) return;
    m.resume = true;
    m.wechatResumeAttempted = false;
    this.syncIdentity();
    return this.resume();
  },

  current(job) {
    const m = this.model;
    if (!m.alive || !m.visible || this.job !== job || m.version !== job.version) return false;
    if (!this.syncIdentity()) return true;
    m.resume = true;
    this.render();
    return false;
  },

  async run(name, operation) {
    const m = this.model;
    if (!m.alive || !m.visible || this.job) return;
    const changed = this.syncIdentity();
    if (changed && name !== 'refresh' && name !== 'identity') {
      m.resume = true;
      this.render();
      return this.resume();
    }
    clearTimeout(this.pollTimer);
    const job = { name, version: m.version };
    this.job = job;
    if (name !== 'poll') m.error = '';
    this.render();
    try {
      await operation(job);
    } catch (error) {
      if (this.current(job)) m.error = messageOf(error, '充电服务暂时无法响应，请刷新。');
    } finally {
      if (this.job === job) this.job = null;
      this.render();
      if (m.visible && m.resume) return this.resume();
      this.schedulePoll();
    }
  },

  async connect(job, persona) {
    const m = this.model;
    const previousMode = m.environment.mode;
    const previousAccount = m.account;
    const result = await this.client.openSession(persona);
    if (!m.alive || !m.visible || this.job !== job || m.version !== job.version) return;

    const account = this.client.accountKey() || '';
    const mode = this.client.environment().mode;
    // A passive recheck cannot adopt a different host account mid-request.
    if (mode !== previousMode || (!persona && previousAccount && account !== previousAccount)) {
      this.current(job);
      return;
    }
    if (!account) {
      const retry = mode === 'wechat' ? '请重新进行微信登录。'
        : mode === 'host' ? '请重新登录校园账号。' : '暂未建立演示会话，请重试。';
      throw new Error(retry);
    }

    this.syncIdentity();
    job.version = m.version;
    m.signedIn = true;
    if (mode === 'wechat') m.wechatConnected = true;
    m.persona = result && result.persona || '';
  },

  selectPersona(event) {
    const persona = event.currentTarget.dataset.persona;
    if (this.job || this.model.scanning || this.client.environment().mode !== 'demo'
      || !roles.some(role => role.id === persona)) return;
    if (this.model.signedIn && this.model.persona === persona) return;
    this.clearPrivate();
    return this.run('identity', async job => {
      try { await this.connect(job, persona); }
      finally { if (this.current(job)) await this.readData(job); }
    });
  },

  openAccount() {
    if (!['host', 'wechat'].includes(this.client.environment().mode)) return;
    return this.run('identity', async job => {
      await this.connect(job);
      if (this.current(job)) await this.readData(job);
    });
  },

  async readData(job) {
    const m = this.model;
    if (m.environment.mode === 'unconfigured' || (m.environment.mode !== 'demo' && !m.signedIn)) return;
    const [stations, orders] = await Promise.allSettled([
      this.client.stations(),
      m.signedIn ? this.client.orders() : { orders: [] }
    ]);
    if (!this.current(job)) return;
    m.initialized = true;
    m.stationsReady = stations.status === 'fulfilled';
    m.stations = m.stationsReady ? stations.value.stations : [];
    m.capabilities = m.stationsReady ? deviceCapabilities(stations.value.capabilities) : unavailableCapabilities;
    m.ordersChecked = m.signedIn && orders.status === 'fulfilled';
    if (m.ordersChecked) {
      m.orders = orders.value.orders;
      if (m.detail) m.detail = m.orders.find(item => item.id === m.detail.id) || null;
      m.lastOrder = m.orders.find(item => item.id === m.lastOrder?.id) || m.orders.find(settlementPending) || null;
    }

    if (orders.status === 'rejected' && [401, 403].includes(statusOf(orders.reason))) this.clearPrivate(false);
    const failed = [stations, orders].find(result => result.status === 'rejected');
    if (failed) m.error = messageOf(failed.reason, '暂时无法读取充电数据，请刷新。');
    await this.readQuote(job);
    if (this.current(job) && m.ordersChecked) m.wechatResumeAttempted = false;
  },

  selectedConnector() {
    const m = this.model;
    if (!m.stationsReady || m.invalidScan || !m.candidate) return null;
    return m.stations.flatMap(station => station.connectors).find(item => item.id === m.candidate) || null;
  },

  activeOrder() {
    return this.model.orders.find(order => ongoingStatuses.has(order.status)) || null;
  },

  async readQuote(job) {
    const m = this.model;
    const connector = this.selectedConnector();
    m.quote = null;
    m.quoteIssue = '';
    if (!m.signedIn || !connector || !m.capabilities.deviceConnected) return;
    try {
      const quote = await this.client.quote(connector.id);
      if (!this.current(job) || this.selectedConnector()?.id !== connector.id) return;
      if (quote.connectorId !== connector.id || !Number.isSafeInteger(quote.payableFen) || quote.payableFen < 0) {
        m.quoteIssue = '报价无法核对，请刷新。';
        return;
      }
      m.quote = quote;
      if (!isFreeQuote(quote)) m.quoteIssue = '暂未开放付费充电。';
    } catch (error) {
      if (this.current(job) && this.selectedConnector()?.id === connector.id) {
        if ([401, 403].includes(statusOf(error))) this.clearPrivate(false);
        m.quoteIssue = messageOf(error, '暂时无法查询应收，请刷新。');
      }
    }
  },

  selectConnector(event) {
    const id = event.currentTarget.dataset.id;
    if (this.job || this.model.scanning || !this.model.stationsReady
      || !this.model.stations.some(station => station.connectors.some(connector => connector.id === id))) return;
    return this.applyScan({ connectorId: id, invalid: false });
  },

  async scan() {
    const m = this.model;
    if (this.job || m.scanning || !m.capabilities.deviceConnected
      || (m.environment.mode !== 'demo' && !m.signedIn)) return;
    m.scanning = true;
    this.render();
    let result;
    try {
      result = await new Promise((resolve, reject) => wx.scanCode({
        onlyFromCamera: false, scanType: ['qrCode'], success: resolve, fail: reject
      }));
    } catch (error) {
      if (m.alive && !/cancel/i.test(error && error.errMsg || '')) m.error = '扫码未完成，请检查相机权限后重试。';
    } finally {
      m.scanning = false;
      this.render();
    }
    if (!m.alive || !result) return;
    if (m.environment.offline) return this.applyScan(parsePreviewScan(result, exampleCode));
    const selection = m.environment.mode === 'demo' || result.path
      ? parseScan(result) : { connectorId: null, invalid: true };
    return this.applyScan(selection);
  },

  useExampleCode() {
    const m = this.model;
    if (!m.environment.offline || this.job || m.scanning || !m.capabilities.deviceConnected) return;
    return this.applyScan(parsePreviewScan({ result: exampleCode }, exampleCode));
  },

  applyScan(selection) {
    const m = this.model;
    m.candidate = selection.connectorId;
    m.invalidScan = selection.invalid;
    m.quote = null;
    m.quoteIssue = '';
    this.render();
    if (m.visible) {
      m.resume = true;
      return this.resume();
    }
  },

  chooseOrder(event) {
    const id = event.currentTarget.dataset.id;
    if (!this.model.orders.some(order => order.id === id)) return;
    if (this.model.detail && this.model.detail.id === id) {
      this.model.detail = null;
      this.render();
      return;
    }
    return this.run('detail', async job => {
      const detail = await this.client.order(id);
      if (this.current(job)) this.model.detail = detail;
    });
  },

  confirmStart() {
    return this.confirmOrder('start');
  },

  confirmStop() {
    return this.confirmOrder('stop');
  },

  confirmOrder(action) {
    const m = this.model;
    const isStart = action === 'start';
    const selected = this.selectedConnector();
    const active = this.activeOrder();
    if (this.job || m.scanning || (isStart ? !this.canStart(selected, active) : !this.canStop(active))) return;

    return this.run(action, async job => {
      const demo = m.environment.mode === 'demo';
      const target = isStart ? selected.id : active.id;
      const order = isStart ? null : displayOrder(active, m.stations);
      const stopHint = m.environment.offline ? '结束后显示示例电量。' : '设备确认结束后回传电量。';
      const prompt = isStart
        ? { title: demo ? '确认模拟启动？' : '确认启动充电？',
            content: selected.name + '，本次应收 ' + money(m.quote.payableFen) + '。', confirmText: '启动' }
        : { title: demo ? '确认模拟结束？' : '确认结束充电？',
            content: order.connectorName + '，当前应收 ' + order.payableText + '。' + stopHint, confirmText: '结束' };
      if (!await confirmation(prompt) || !this.current(job)) return;
      await this.submit(job, action, target);
    });
  },

  canStart(selected, active) {
    const m = this.model;
    return Boolean(m.visible && m.signedIn && m.capabilities.canStart && m.ordersChecked
      && selected && selected.status === 'available' && m.quote?.connectorId === selected.id
      && isFreeQuote(m.quote) && !active);
  },

  canStop(active) {
    const m = this.model;
    return m.visible && m.signedIn && m.capabilities.canStop && active?.status === 'charging';
  },

  async submit(job, action, target) {
    const m = this.model;
    const marker = action + ':' + target;
    const previous = m.attempts.get(marker);
    const orderIds = action === 'start' ? m.orders.filter(order => order.connectorId === target).map(order => order.id) : [];
    const alreadyObserved = previous && orderIds.some(id => !previous.orderIds.includes(id));
    const attempt = previous && !alreadyObserved ? previous : { key: this.client.newKey(), orderIds };
    m.attempts.set(marker, attempt);
    try {
      const order = action === 'start' ? await this.client.start(target, attempt.key) : await this.client.stop(target, attempt.key);
      if (!this.current(job)) return;
      m.attempts.delete(marker);
      m.orders = [order, ...m.orders.filter(item => item.id !== order.id)];
      m.lastOrder = order;
      if (m.detail && m.detail.id === order.id) m.detail = order;
      this.render();
      await this.readData(job);
    } catch (error) {
      if (!this.current(job)) return;
      const status = statusOf(error);
      const unknown = error.retryable === true || !status || status >= 500 || status === 408;
      if (!unknown) m.attempts.delete(marker);
      await this.readData(job);
      if (this.current(job)) {
        m.error = unknown ? '操作结果暂未确认，请核对订单。重试同一操作会沿用原请求。'
          : messageOf(error, '未能完成操作，请刷新。');
      }
    }
  },

  schedulePoll() {
    const m = this.model;
    const order = this.activeOrder() || m.orders.find(settlementPending);
    if (!m.visible || !m.signedIn || !order || m.environment.offline) return;
    this.pollTimer = setTimeout(() => this.run('poll', job => this.poll(job, order.id)),
      order.status === 'uncertain' ? 12000 : 5000);
  },

  async poll(job, id) {
    const m = this.model;
    const previous = m.orders.find(item => item.id === id);
    const next = await this.client.order(id);
    if (!this.current(job)) return;
    m.orders = m.orders.map(item => item.id === id ? next : item);
    if (m.detail && m.detail.id === id) m.detail = next;
    if (!ongoingStatuses.has(next.status)
      && (previous?.status !== next.status || previous?.settlementStatus !== next.settlementStatus)) {
      m.lastOrder = next;
      await this.readData(job);
    }
  },

  render() {
    const m = this.model;
    if (!m.alive) return;
    const environment = m.environment || { mode: 'unconfigured' };
    const demo = environment.mode === 'demo';
    const offlinePreview = environment.offline === true;
    const signedIn = m.visible && m.signedIn;
    const selected = demo || signedIn ? this.selectedConnector() : null;
    const deviceConnected = (demo || signedIn) && m.capabilities.deviceConnected;
    const { canStart, canStop } = m.capabilities;
    const active = signedIn ? this.activeOrder() : null;
    const currentOrder = signedIn
      ? displayOrder(active || m.lastOrder || m.orders.find(settlementPending), m.stations, offlinePreview) : null;
    const showStations = demo || (signedIn && (deviceConnected || !m.initialized || m.stations.length > 0));
    this.setData({
      mode: environment.mode,
      isDemo: demo,
      isOfflinePreview: offlinePreview,
      environmentMessage: demo ? environment.message || '本机模拟枪口和身份，演示订单免费。'
        : environment.mode === 'unconfigured' ? environment.message || '充电服务尚未配置。'
        : !signedIn ? '登录后查看充电服务状态。' : m.stationsReady && !deviceConnected ? deviceUnavailable : '',
      login: loginLabels[environment.mode] || null,
      deviceConnected,
      scanAvailable: deviceConnected,
      showStations,
      startLabel: demo ? '模拟启动' : '开始充电',
      stopLabel: demo ? '模拟结束' : '结束充电',
      startAvailable: deviceConnected && canStart,
      stopAvailable: deviceConnected && canStop,
      initialized: m.initialized,
      busyAction: this.job && this.job.name !== 'poll' ? this.job.name : '',
      scanBusy: m.scanning,
      error: m.error,
      signedIn,
      persona: demo && signedIn ? m.persona : '',
      ordersChecked: signedIn && m.ordersChecked,
      hasActiveOrder: active !== null,
      scanIssue: deviceConnected && m.invalidScan ? (offlinePreview ? unsupportedPreviewCode : unsupportedCode)
        : deviceConnected && m.candidate && !selected ? '未找到这个枪口，请重新扫码或从列表选择。' : '',
      selected: selected ? { ...selected, statusText: connectorLabels[selected.status] || '未知' } : null,
      stations: showStations ? m.stations.map(station => ({
        ...station,
        connectors: station.connectors.map(connector => ({
          ...connector, statusText: connectorLabels[connector.status] || '未知'
        }))
      })) : [],
      quoteAmount: signedIn && m.quote ? money(m.quote.payableFen) : '—',
      quoteIssue: signedIn ? m.quoteIssue : '',
      canStart: !this.job && !m.scanning && this.canStart(selected, active),
      canStop: !this.job && !m.scanning && this.canStop(active),
      currentOrder,
      orders: signedIn ? m.orders.map(order => displayOrder(order, m.stations, offlinePreview)) : [],
      detail: signedIn ? displayOrder(m.detail, m.stations, offlinePreview) : null
    });
  }
});
