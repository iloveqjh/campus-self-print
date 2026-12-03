const api = require('../../utils/api');
const { canUseOfflineDemo } = require('../../config');
const { scanPoint, markEntry, consumeScan, openScannedPoint } = require('../entry');
const { loginState, checkLogin, openHostLogin, enterPage, markPageHidden, syncChangedLogin } = require('../login');
const statusLabels = require('../order-status');
const offlinePrint = require('../offline-print');
const offlineDocumentTypes = new Set(['doc', 'docx', 'xls', 'xlsx', 'ppt', 'pptx', 'pdf']);

function isExpired(quote) {
  const until = quote && Date.parse(quote.expires_at);
  return !Number.isFinite(until) || until <= Date.now();
}

function choose(method, options) {
  return new Promise((resolve, reject) => wx[method]({ ...options, success: resolve, fail: reject }));
}

function chooseSource(photo) {
  return photo
    ? choose('chooseMedia', { count: 1, mediaType: ['image'], sourceType: ['album', 'camera'], sizeType: ['original'] })
    : choose('chooseMessageFile', { count: 1, type: 'file' });
}

function pickerError(error) {
  if (error && /cancel/i.test(error.errMsg || '')) return '';
  if (error && /auth(?:orize)?\s*(?:deny|denied|:fail)/i.test(error.errMsg || '')) return '请在微信设置中允许访问相册或相机，再选照片。';
  return (error && error.message) || '未能读取文件，请重试。';
}

function canReadTemporaryFile(path) {
  return new Promise(resolve => {
    try {
      wx.getFileSystemManager().access({ path, success: () => resolve(true), fail: () => resolve(false) });
    } catch (error) {
      resolve(false);
    }
  });
}

Page({
  data: {
    loading: true, points: [], pointNames: [], point: null, pointIndex: 0,
    fixedPoint: false, location: '', pointStatus: '', setupError: '', demo: false, schoolPay: false, demoTools: false, canManage: false,
    canRefreshPoint: false, refreshingPoint: false, loggedIn: false, previewOnly: false, ...loginState,
    file: null, fileBusy: false, retryName: '', localUploadAvailable: false, localUploadRetry: false,
    pending: false, quoting: false, previewing: false,
    pages: '', copies: 1, duplex: false, quote: null, price: '', fileError: '', quoteError: '',
    previewError: '', orderError: '', createdId: '', extensions: '', showFormats: false, pendingPrint: null,
    servicePending: false, offlinePickerAvailable: false, offlinePickerBusy: false,
    offlinePickerStatus: '', offlinePickerError: '', offlinePreviewAvailable: false,
    offlinePreviewLabel: '', offlinePreviewBusy: false, offlineSampleVisible: false,
    offlineSamplePages: offlinePrint.samplePages, offlineManualPageCount: false,
    offlineTotalPages: '', offlineRange: '', offlineCopies: 1, offlineDuplex: false,
    offlineQuote: null, offlineQuoteError: '', offlineCheckoutBusy: false, offlineOrders: []
  },

  onLoad(options) {
    markEntry();
    this.scanId = scanPoint(options || {});
    this.quoteVersion = 0;
    this.accountVersion = 0;
    this.alive = true;
    this.syncAccount();
    if (this.accountKey) this.setup();
  },

  onShow() {
    const fromCheckout = Boolean(this.checkoutId);
    if (this.checkoutId) {
      offlinePrint.takeCheckout(this.checkoutId);
      this.checkoutId = '';
      this.setData({ offlineCheckoutBusy: false });
    }
    if (this.data.offlinePickerAvailable) {
      if (canUseOfflineDemo()) {
        const orders = offlinePrint.recentOrders();
        const newOrder = fromCheckout && orders.length > 0 && orders[0].number !== this.data.offlineOrders[0]?.number;
        this.setData({ offlineOrders: orders }, () => {
          if (newOrder) wx.pageScrollTo?.({ selector: '#offline-orders', duration: 200 });
        });
      } else this.checkLogin();
    }
    const next = consumeScan();
    if (next && (next !== this.scanId || this.data.createdId)) {
      this.alive = false;
      this.setData({ loading: true, setupError: '' });
      openScannedPoint(next, () => {
        this.alive = true;
        this.setData({ loading: false, setupError: '未能切换打印点，请重新扫码。' });
      });
      return;
    }
    return enterPage(this, this.showPrint);
  },

  async showPrint() {
    const changed = this.syncAccount();
    if (!this.accountKey) return;
    this.checkManagement();
    if (this.data.quote && isExpired(this.data.quote)) this.expireQuote();
    if (changed || this.wasHidden) {
      this.wasHidden = false;
      if (this.localUpload && !this.data.localUploadRetry) await this.finishLocalUpload();
      return this.refreshPoint();
    }
    if (!this.setupPending) return this.refreshPendingPrint();
  },

  onHide() {
    this.wasHidden = true;
    this.managementCheck = (this.managementCheck || 0) + 1;
    this.pendingPrintCheck = (this.pendingPrintCheck || 0) + 1;
    this.setData({ canManage: false, pendingPrint: null });
    markPageHidden(this);
  },

  async checkManagement() {
    if (!this.accountKey || !['wechat', 'demo'].includes(api.loginMode())) return;
    const account = this.accountVersion;
    const attempt = this.managementCheck = (this.managementCheck || 0) + 1;
    let allowed = false;
    try {
      allowed = (await api.getAdminAccess()).allowed === true;
    } catch (error) {
      // A management service outage must not interrupt student printing.
      syncChangedLogin(this);
    }
    if (this.sameAccount(account) && this.managementCheck === attempt) this.setData({ canManage: allowed });
  },

  openManagement() {
    this.syncAccount();
    if (!this.data.canManage) return;
    wx.navigateTo({ url: '/campus-print/pages/admin/index',
      fail: () => wx.showToast({ title: '未能打开打印管理', icon: 'none' }) });
  },

  syncAccount() {
    const key = api.currentAccountKey();
    if (key === this.accountKey) return false;
    this.accountKey = key;
    ++this.accountVersion;
    this.schoolPaymentAvailable = false;
    this.newPrint();
    this.setData({ loggedIn: !!key, previewOnly: false, schoolPay: false, demoTools: false, localUploadAvailable: false,
      canManage: false, pendingPrint: null,
      pending: false, fileBusy: false, previewing: false });
    if (!key) this.checkLogin();
    return true;
  },

  sameAccount(version) {
    return this.alive && version === this.accountVersion && this.accountKey === api.currentAccountKey();
  },

  checkLogin() {
    const servicePending = api.loginMode() === 'unavailable';
    const offlinePickerAvailable = servicePending && canUseOfflineDemo();
    if (!offlinePickerAvailable) {
      offlinePrint.clearSession();
      this.setOfflineSource(null);
      this.setData({ offlineOrders: [] });
    }
    this.setData({ servicePending, offlinePickerAvailable });
    return checkLogin.call(this);
  },
  openHostLogin,

  onUnload() {
    this.alive = false;
    this.retryFile = null;
    this.offlinePreview = null;
    if (this.checkoutId) offlinePrint.takeCheckout(this.checkoutId);
    this.localUpload = null;
    clearTimeout(this.quoteTimer);
    clearTimeout(this.expiryTimer);
  },

  async onPullDownRefresh() {
    try { await Promise.all([this.refreshPoint(), this.checkManagement()]); } finally { wx.stopPullDownRefresh(); }
  },

  refreshPoint() {
    if (this.accountKey && !this.data.pending && !this.data.fileBusy) return this.setup(true);
  },

  async setup(quiet) {
    if (this.setupPending) return;
    this.setupPending = true;
    this.setData({ loading: quiet !== true, refreshingPoint: true, setupError: '' });
    try {
      const [points, policy, caps] = await Promise.all([
        api.getPrintPoints(), api.getFilePolicy(), api.getCapabilities()
      ]);
      if (!this.alive) return;
      this.localDemo = api.canSimulate() && caps.simulation_available === true;
      this.schoolPaymentAvailable = api.loginMode() === 'wechat' && caps.school_payment_available === true;
      const visible = points.filter(point => point.mode !== 'simulator' || this.localDemo);
      const wanted = this.scanId || (this.data.point && this.data.point.id);
      let index = visible.findIndex(point => point.id === wanted);
      if (index < 0 && !this.scanId) index = Math.max(0, visible.findIndex(point => point.online && !point.paused));
      const point = visible[index];
      this.policy = policy;
      this.setData({
        points: visible, pointNames: visible.map(item => item.name),
        demoTools: this.localDemo && caps.demo_workspace_available === true,
        localUploadAvailable: caps.local_upload_available === true,
        fixedPoint: !!this.scanId, extensions: (policy.upload_extensions || [])
          .map(ext => ext.replace(/^\./, '').toUpperCase()).join('、')
      });
      this.setPoint(point, index);
      this.refreshPendingPrint();
    } catch (error) {
      if (this.alive) this.setData({ setupError: error.message || '暂时无法连接打印服务。' });
    } finally {
      this.setupPending = false;
      if (this.alive) this.setData({ loading: false, refreshingPoint: false });
    }
  },

  setPoint(point, index) {
    const demo = !!(this.localDemo && point && point.mode === 'simulator');
    const schoolPay = !!(this.schoolPaymentAvailable && point?.mode === 'windows' && point.mini_payment_available === true &&
      point.online && !point.paused);
    const previewOnly = !point && !this.scanId && this.data.points.length === 0 &&
      !!this.accountKey && !api.canSimulate();
    let pointStatus = '';
    if (previewOnly) pointStatus = '打印点待配置，可先预览';
    else if (!point) pointStatus = this.scanId ? '找不到这个打印点，请重新扫码。' : '暂无打印点';
    else if (point.paused) pointStatus = '打印点已暂停接单，可先预览';
    else if (!point.online) pointStatus = '打印点离线，可先预览';
    else if (!demo && !schoolPay) pointStatus = this.schoolPaymentAvailable
      ? '此打印点暂不支持微信支付，可先预览' : '学校支付待开通，可先预览';
    else if (demo) pointStatus = point.available ? '本地模拟 · 不扣款、不出纸' : '打印点暂不可用，可先预览';
    const location = point && (point.location || '').trim();
    this.setData({
      point: point || null, pointIndex: Math.max(0, index), pointStatus, demo, schoolPay, previewOnly,
      pendingPrint: point && point.id === this.data.point?.id ? this.data.pendingPrint : null,
      canRefreshPoint: !point || point.paused || !point.online || (demo && !point.available) ||
        (!demo && !schoolPay && api.loginMode() === 'wechat'),
      location: location && location !== point.name &&
        !['现场位置待配置', '演示打印点 · 位置待学校确认'].includes(location) ? location : ''
    });
  },

  async refreshPendingPrint() {
    const id = this.data.point?.id;
    if (!id || !this.accountKey || this.wasHidden) return;
    const account = this.accountVersion;
    const attempt = this.pendingPrintCheck = (this.pendingPrintCheck || 0) + 1;
    try {
      const { orders } = await api.getPendingPrints(id);
      if (!this.sameAccount(account) || this.pendingPrintCheck !== attempt || this.data.point?.id !== id) return;
      const order = orders[0];
      this.setData({ pendingPrint: order ? { id: order.id, label: statusLabels[order.print_status] } : null });
    } catch (error) {
      if (this.sameAccount(account) && this.pendingPrintCheck === attempt) this.setData({ pendingPrint: null });
    }
  },

  openPendingPrint() {
    this.syncAccount();
    if (this.data.pendingPrint) this.goToOrders(this.data.pendingPrint.id);
  },

  changePoint(event) {
    if (this.data.fixedPoint || this.data.pending || this.data.createdId) return;
    const index = Number(event.detail.value);
    this.setPoint(this.data.points[index], index);
    this.refreshPendingPrint();
    if (this.data.file) this.scheduleQuote();
  },

  toggleFormats() {
    this.setData({ showFormats: !this.data.showFormats });
  },

  chooseFile() { return this.pick(false); },
  choosePhoto() { return this.pick(true); },

  async openLocalUpload() {
    if (!this.canChooseFile() || !this.data.localUploadAvailable) return;
    const account = this.accountVersion;
    this.localUpload = null;
    this.setData({ fileBusy: true, fileError: '', localUploadRetry: false });
    try {
      const { ticket, origin } = await api.createLocalUpload();
      if (!this.sameAccount(account)) return;
      this.localUpload = { ticket, account, origin };
      await choose('navigateTo', {
        url: '/campus-print/pages/local-upload/index?ticket=' + ticket + '&origin=' + encodeURIComponent(origin)
      });
    } catch (error) {
      if (this.sameAccount(account)) {
        this.localUpload = null;
        this.setData({ fileError: error.message || '未能打开本地文件选择，请重试。' });
      }
    } finally {
      syncChangedLogin(this);
      if (this.sameAccount(account)) this.setData({ fileBusy: false });
    }
  },

  async finishLocalUpload() {
    const pending = this.localUpload;
    if (!pending || this.data.fileBusy || this.data.pending || this.data.createdId || !this.sameAccount(pending.account)) return;
    this.setData({ fileBusy: true, fileError: '', localUploadRetry: false });
    try {
      const { file } = await api.getLocalUpload(pending.ticket, pending.origin);
      if (!this.sameAccount(pending.account) || this.localUpload !== pending) return;
      this.localUpload = null;
      if (file) {
        this.newPrint();
        this.showUploadedFile(file);
      }
    } catch (error) {
      if (this.sameAccount(pending.account) && this.localUpload === pending) {
        const retry = error.retryable === true || [425, 429].includes(error.status) || error.status >= 500;
        if (!retry) this.localUpload = null;
        this.setData({ localUploadRetry: retry, fileError: error.message || '未能取回文件，请重新选择。' });
      }
    } finally {
      syncChangedLogin(this);
      if (this.sameAccount(pending.account)) this.setData({ fileBusy: false });
    }
  },

  openOfflinePaymentDemo() {
    if (!this.alive || !this.data.offlinePickerAvailable || this.data.offlineCheckoutBusy || !canUseOfflineDemo()) return;
    const quote = this.data.offlineQuote;
    if (this.offlinePreview && !quote) return;
    const demoRoute = '/campus-print/pages/payment-demo/index';
    if (quote) {
      this.checkoutId = offlinePrint.prepareCheckout(quote);
      this.setData({ offlineCheckoutBusy: true });
    }
    wx.navigateTo({
      url: this.checkoutId ? demoRoute + '?checkout=' + this.checkoutId : demoRoute,
      fail: () => {
        if (this.checkoutId) {
          offlinePrint.takeCheckout(this.checkoutId);
          this.checkoutId = '';
          this.setData({ offlineCheckoutBusy: false });
        }
        wx.showToast({ title: '未能打开演示，请重试', icon: 'none' });
      }
    });
  },

  testOfflineFile() { return this.testOfflinePicker(false); },
  testOfflinePhoto() { return this.testOfflinePicker(true); },

  useOfflineSample() {
    if (!this.alive || this.data.offlinePickerBusy || this.data.offlinePreviewBusy || !canUseOfflineDemo()) return;
    this.setOfflineSource({
      name: offlinePrint.SAMPLE_NAME, sample: true, totalPages: offlinePrint.samplePages.length
    });
  },

  setOfflineSource(source, fallback = '') {
    this.offlinePreview = source;
    const isKnownPageCount = Boolean(source?.totalPages);
    this.updateOfflineQuote({
      offlinePickerStatus: source ? '已选中 ' + source.name : fallback,
      offlinePickerError: fallback ? '这种格式暂不能在手机上预览。' : '',
      offlinePreviewAvailable: Boolean(source),
      offlinePreviewLabel: source?.sample ? '预览样例' : source?.photo ? '预览照片' : '预览原文件',
      offlineSampleVisible: false,
      offlineManualPageCount: Boolean(source && !isKnownPageCount),
      offlineTotalPages: isKnownPageCount ? String(source.totalPages) : '',
      offlineRange: '', offlineCopies: 1, offlineDuplex: false
    });
  },

  updateOfflineQuote(changes) {
    const settings = { ...this.data, ...changes };
    let offlineQuote = null;
    let offlineQuoteError = '';
    if (this.offlinePreview && settings.offlineTotalPages) {
      try {
        offlineQuote = offlinePrint.quoteOffline({
          name: this.offlinePreview.name, totalPages: settings.offlineTotalPages,
          range: settings.offlineRange, copies: settings.offlineCopies, duplex: settings.offlineDuplex
        });
      } catch (error) {
        offlineQuoteError = error.message;
      }
    }
    this.setData({ ...changes, offlineQuote, offlineQuoteError });
  },

  setOfflinePageCount(event) {
    if (this.data.offlineManualPageCount && canUseOfflineDemo()) {
      this.updateOfflineQuote({ offlineTotalPages: event.detail.value.trim() });
    }
  },

  setOfflineRange(event) {
    if (canUseOfflineDemo()) this.updateOfflineQuote({ offlineRange: event.detail.value });
  },

  setOfflineSides(event) {
    if (canUseOfflineDemo()) this.updateOfflineQuote({ offlineDuplex: event.currentTarget.dataset.sides === 'double' });
  },

  changeOfflineCopies(event) {
    const copies = this.data.offlineCopies + Number(event.currentTarget.dataset.step);
    if (canUseOfflineDemo() && Number.isInteger(copies) && copies >= 1 && copies <= 100) {
      this.updateOfflineQuote({ offlineCopies: copies });
    }
  },

  async testOfflinePicker(photo) {
    if (!this.alive || this.data.offlinePickerBusy || this.data.offlinePreviewBusy || !canUseOfflineDemo()) return;
    this.setData({ offlinePickerBusy: true, offlinePickerError: '' });
    try {
      const { tempFiles } = await chooseSource(photo);
      const chosen = tempFiles?.[0];
      if (!this.alive || !canUseOfflineDemo() || !chosen) return;
      const path = photo ? chosen.tempFilePath : chosen.path;
      if (typeof path !== 'string' || !path) throw new Error('微信未能读取选中的内容，请重试。');
      const name = !photo && typeof chosen.name === 'string' ? chosen.name.trim() : '';
      const fileType = (name || path).match(/\.([a-z0-9]+)$/i)?.[1].toLowerCase();
      const sourceName = name || (photo ? '照片' : '聊天文件');
      if (photo || offlineDocumentTypes.has(fileType)) {
        this.setOfflineSource({ name: sourceName, path, photo, fileType, totalPages: photo ? 1 : 0 });
      } else {
        this.setOfflineSource(null, '已选中 ' + sourceName);
      }
    } catch (error) {
      const message = pickerError(error);
      if (message && this.alive && canUseOfflineDemo()) {
        this.setData({ offlinePickerError: message });
      }
    } finally {
      if (this.alive) this.setData({ offlinePickerBusy: false });
    }
  },

  async previewOffline() {
    if (!this.alive || this.data.offlinePickerBusy || this.data.offlinePreviewBusy || !canUseOfflineDemo()) return;
    if (!this.offlinePreview) return;
    const { path, photo, fileType, sample } = this.offlinePreview;
    if (sample) {
      this.setData({ offlineSampleVisible: !this.data.offlineSampleVisible });
      return;
    }
    this.setData({ offlinePreviewBusy: true, offlinePickerError: '' });
    try {
      if (photo) await choose('previewImage', { current: path, urls: [path] });
      else await choose('openDocument', { filePath: path, fileType, showMenu: false });
    } catch (error) {
      if (this.alive && canUseOfflineDemo()) {
        this.setData({ offlinePickerError: '微信未能打开预览，请重新选择后再试。' });
      }
    } finally {
      if (this.alive) this.setData({ offlinePreviewBusy: false });
    }
  },

  async loadSample() {
    if (!this.canChooseFile() || !this.data.demoTools || this.data.file || this.data.retryName) return;
    const account = this.accountVersion;
    this.setData({ fileBusy: true, fileError: '', orderError: '' });
    try {
      const file = await api.loadDemoSample();
      if (this.sameAccount(account)) this.showUploadedFile(file);
    } catch (error) {
      if (this.sameAccount(account)) this.setData({ fileError: error.message || '无法载入样例，请重试。' });
    } finally {
      syncChangedLogin(this);
      if (this.sameAccount(account)) this.setData({ fileBusy: false });
    }
  },

  canChooseFile() {
    this.syncAccount();
    return this.alive && this.accountKey && (this.data.point || this.data.previewOnly) && !this.data.setupError &&
      !this.data.fileBusy && !this.data.pending && !this.data.createdId;
  },

  async pick(photo) {
    if (!this.canChooseFile()) return;
    const account = this.accountVersion;
    this.setData({ fileBusy: true, orderError: '' });
    try {
      const result = await chooseSource(photo);
      const chosen = result.tempFiles && result.tempFiles[0];
      if (!this.sameAccount(account) || !chosen) return;
      this.newPrint();
      if (this.policy.max_upload_bytes && chosen.size > this.policy.max_upload_bytes) {
        throw new Error('单个文件最大为 ' + Math.floor(this.policy.max_upload_bytes / 1048576) + ' MB。');
      }
      const path = photo ? chosen.tempFilePath : chosen.path;
      if (!path) throw new Error('微信未能读取这份文件，请重新选择。');
      await this.uploadChosen({ path, name: chosen.name, size: chosen.size, photo }, account);
    } catch (error) {
      const message = pickerError(error);
      if (message && this.sameAccount(account)) this.setData({ fileError: message });
    } finally {
      syncChangedLogin(this);
      if (this.sameAccount(account)) this.setData({ fileBusy: false });
    }
  },

  async uploadChosen(source, account) {
    try {
      const file = await api.uploadFile(source);
      if (!this.sameAccount(account)) return;
      this.showUploadedFile(file);
    } catch (error) {
      if (!this.sameAccount(account)) return;
      const temporary = error.retryable === true || error.status === 408 || error.status === 429 || error.status >= 500;
      const readable = temporary && await canReadTemporaryFile(source.path);
      if (!this.sameAccount(account)) return;
      this.retryFile = readable ? { source, account } : null;
      this.setData({
        retryName: readable ? source.name || (source.photo ? '已选照片' : '已选文件') : '',
        fileError: temporary && !readable ? '微信已无法读取这份文件，请重新选择。' : error.message || '上传失败，请重新选择。'
      });
    }
  },

  showUploadedFile(file) {
    this.retryFile = null;
    this.setData({ file, retryName: '', fileError: '' });
    this.scheduleQuote(true);
  },

  async retryUpload() {
    if (!this.canChooseFile()) return;
    const retry = this.retryFile;
    if (!retry || !this.sameAccount(retry.account)) return;
    this.setData({ fileBusy: true, fileError: '' });
    try {
      const readable = await canReadTemporaryFile(retry.source.path);
      if (!this.sameAccount(retry.account)) return;
      if (!readable) {
        this.retryFile = null;
        this.setData({ retryName: '', fileError: '微信已无法读取这份文件，请重新选择。' });
        return;
      }
      await this.uploadChosen(retry.source, retry.account);
    } finally {
      syncChangedLogin(this);
      if (this.sameAccount(retry.account)) this.setData({ fileBusy: false });
    }
  },

  changePages(event) {
    if (this.data.pending || this.data.createdId) return;
    this.setData({ pages: event.detail.value });
    this.scheduleQuote();
  },

  changeCopies(event) {
    if (this.data.pending || this.data.createdId) return;
    const copies = this.data.copies + Number(event.currentTarget.dataset.step);
    if (!Number.isInteger(copies) || copies < 1 || copies > 100) return;
    this.setData({ copies });
    this.scheduleQuote();
  },

  changeDuplex(event) {
    if (this.data.pending || this.data.createdId) return;
    const duplex = event.currentTarget.dataset.value === 'double';
    if (duplex === this.data.duplex) return;
    this.setData({ duplex });
    this.scheduleQuote();
  },

  expireQuote() {
    this.setData({ quote: null, price: '', quoteError: '报价已过期，请重新计算。' });
  },

  scheduleQuote(immediate) {
    clearTimeout(this.quoteTimer);
    clearTimeout(this.expiryTimer);
    const version = ++this.quoteVersion;
    this.setData({ quote: null, price: '', quoteError: '', previewError: '', orderError: '', quoting: true });
    if (immediate) return this.loadQuote(version);
    this.quoteTimer = setTimeout(() => this.loadQuote(version), 450);
  },

  refreshQuote() {
    if (!this.data.file || this.data.pending || this.data.createdId) return;
    return this.scheduleQuote(true);
  },

  async loadQuote(version) {
    const { file, pages, copies, duplex } = this.data;
    const account = this.accountVersion;
    try {
      const quote = await api.getQuote({ file_id: file.id, pages: pages.trim() || 'all', copies, duplex });
      if (!this.sameAccount(account) || version !== this.quoteVersion) return;
      if (isExpired(quote)) { this.expireQuote(); return; }
      this.setData({ quote, price: (quote.amount_cents / 100).toFixed(2) });
      this.expiryTimer = setTimeout(() => {
        if (this.alive && this.data.quote && this.data.quote.id === quote.id) this.expireQuote();
      }, Date.parse(quote.expires_at) - Date.now());
    } catch (error) {
      if (this.alive && version === this.quoteVersion) this.setData({ quoteError: error.message || '报价失败，请重试。' });
    } finally {
      syncChangedLogin(this);
      if (this.alive && version === this.quoteVersion) this.setData({ quoting: false });
    }
  },

  async preview() {
    this.syncAccount();
    const account = this.accountVersion;
    const quote = this.data.quote;
    if (!quote || this.data.previewing || this.data.fileBusy || this.data.pending) return;
    if (isExpired(quote)) { this.expireQuote(); return; }
    this.setData({ previewing: true, previewError: '' });
    try {
      await api.openPreview(quote.preview_url);
    } catch (error) {
      if (this.sameAccount(account) && this.data.quote?.id === quote.id) {
        this.setData({ previewError: error.message || '无法打开预览，请重试。' });
      }
    } finally {
      syncChangedLogin(this);
      if (this.sameAccount(account)) this.setData({ previewing: false });
    }
  },

  async submit() {
    this.syncAccount();
    const account = this.accountVersion;
    if (this.data.createdId) return this.openOrders();
    const { quote, point, demo, schoolPay, pending, fileBusy, previewing } = this.data;
    const demoPay = demo && api.canSimulate() && point?.available;
    const wechatPay = schoolPay && api.loginMode() === 'wechat';
    if (pending || fileBusy || previewing || !this.alive || this.data.loading || this.data.setupError ||
        !point || (!demoPay && !wechatPay) || !quote) return;
    if (isExpired(quote)) { this.expireQuote(); return; }
    this.setData({ pending: true, orderError: '' });
    let refreshAvailability = false;
    try {
      const selection = { quote_id: quote.id, device_id: point.id };
      const order = wechatPay ? await api.createWechatOrder(selection) : await api.createCashierOrder(selection);
      if (!this.sameAccount(account)) return;
      const id = wechatPay ? order.id : order.order_id;
      if (typeof id !== 'string' || !id) throw new Error('暂时无法确认订单，请查看打印记录。');
      this.setData({ createdId: id });
      this.goToOrders(id, !wechatPay && !!order.token);
    } catch (error) {
      if (this.sameAccount(account)) {
        this.setData({ orderError: error.message || '提交失败，请重试。' });
        refreshAvailability = error.status === 409;
      }
    } finally {
      syncChangedLogin(this);
      if (this.sameAccount(account)) this.setData({ pending: false });
    }
    if (refreshAvailability && this.sameAccount(account)) await this.refreshPoint();
  },

  openOrders() {
    this.goToOrders(this.data.createdId);
  },

  openHistory() {
    this.goToOrders('');
  },

  goToOrders(id, openCashier) {
    wx.navigateTo({
      url: '/campus-print/pages/orders/index' + (id ? '?id=' + encodeURIComponent(id) : '') + (openCashier ? '&cashier=1' : ''),
      fail: () => this.setData({ orderError: '未能打开订单，请再点一次。' })
    });
  },

  newPrint() {
    ++this.quoteVersion;
    this.retryFile = null;
    this.localUpload = null;
    clearTimeout(this.quoteTimer);
    clearTimeout(this.expiryTimer);
    this.setData({
      file: null, retryName: '', localUploadRetry: false, pages: '', copies: 1, duplex: false,
      quote: null, price: '', createdId: '',
      orderError: '', fileError: '', quoteError: '', previewError: '', quoting: false
    });
  }
});
