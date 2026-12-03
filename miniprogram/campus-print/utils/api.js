const { canSimulate, hostAccountKey, hostConfig, loginMode, serviceOrigin } = require('../config');

function wxCall(method, options, failure) {
  return new Promise((resolve, reject) => {
    wx[method](Object.assign({}, options, {
      success: resolve,
      fail(result) {
        const detail = result && result.errMsg || '';
        const message = /timeout/i.test(detail) ? '连接超时，请稍后重试。' : failure;
        const error = new Error(message);
        error.retryable = method === 'request' || method === 'uploadFile';
        reject(error);
      }
    }));
  });
}

function responseBody(response) {
  let body = response.data;
  if (typeof body === 'string') {
    try { body = JSON.parse(body); }
    catch { body = null; }
  }
  if (response.statusCode < 200 || response.statusCode >= 300) {
    const message = body && typeof body.detail === 'string' ? body.detail : '打印服务暂时无法处理请求，请重试。';
    const error = new Error(message);
    error.status = response.statusCode;
    throw error;
  }
  if (!body || typeof body !== 'object') throw new Error('未收到有效的打印服务响应，请重试。');
  return body;
}

const PRINT_TOKEN = /^cp1\.[A-Za-z0-9_-]{43}$/;
let wechatSession = null;
let pendingLogin = null;
let foregroundGeneration = 0;
let watchingForeground = false;

function activeWechatSession() {
  return wechatSession && loginMode() === 'wechat' && wechatSession.origin === serviceOrigin() ? wechatSession : null;
}

function currentAccountKey() {
  const mode = loginMode();
  if (mode === 'demo') return 'local-demo';
  if (mode === 'host') return hostAccountKey();
  const session = activeWechatSession();
  return session ? session.key : '';
}

function hasSchoolLogin() {
  const mode = loginMode();
  return mode === 'host' || mode === 'wechat';
}

function needsWechatValidation() {
  const session = activeWechatSession();
  return Boolean(session && (session.generation !== foregroundGeneration || Date.now() >= session.refreshAt));
}

function checkLoginContext(origin, generation) {
  if (loginMode() !== 'wechat' || origin !== serviceOrigin() || generation !== foregroundGeneration) {
    throw new Error('登录状态已变更，请重试。');
  }
}

async function exchangeWechatCode(origin, generation) {
  const login = await wxCall('login', { timeout: 10000 }, '微信登录失败，请重试。');
  checkLoginContext(origin, generation);
  if (!login || typeof login.code !== 'string' || !login.code.trim()) throw new Error('微信登录失败，请重试。');
  const response = await wxCall('request', {
    url: origin + '/api/mini/wechat/session', method: 'POST', timeout: 15000, data: { code: login.code }
  }, '未能连接学校打印服务，请重试。');
  const data = responseBody(response);
  const now = Date.now();
  const expiry = Math.min(Date.parse(data.expires_at), now + Math.min(data.expires_in, 900) * 1000);
  if (typeof data.token !== 'string' || !PRINT_TOKEN.test(data.token) ||
      typeof data.account_key !== 'string' || !/^[a-f0-9]{64}$/.test(data.account_key) ||
      !Number.isInteger(data.expires_in) || !Number.isFinite(expiry) || expiry <= now) {
    throw new Error('学校打印服务返回的登录凭据无效，请重新登录。');
  }
  return {
    origin, generation, token: data.token, key: 'wechat:' + data.account_key,
    refreshAt: expiry - Math.min(60000, Math.floor((expiry - now) / 10))
  };
}

function getWechatSession() {
  if (!watchingForeground && typeof wx.onAppHide === 'function') {
    wx.onAppHide(() => { foregroundGeneration++; });
    watchingForeground = true;
  }
  const origin = serviceOrigin();
  const current = activeWechatSession();
  if (current && !needsWechatValidation()) return Promise.resolve(current);
  const generation = foregroundGeneration;
  if (pendingLogin && pendingLogin.origin === origin && pendingLogin.generation === generation) return pendingLogin.promise;
  const attempt = { origin, generation };
  pendingLogin = attempt;
  attempt.promise = exchangeWechatCode(origin, generation).then(session => {
    checkLoginContext(origin, generation);
    if (pendingLogin !== attempt) throw new Error('登录状态已变更，请重试。');
    wechatSession = session;
    return session;
  }).catch(error => {
    if (pendingLogin === attempt && current && (error.status === 401 || error.status === 403)) {
      wechatSession = null;
    }
    throw error;
  }).finally(() => {
    if (pendingLogin === attempt) pendingLogin = null;
  });
  return attempt.promise;
}

async function resumeWechatSession() {
  if (needsWechatValidation()) await getWechatSession();
}

async function openLogin() {
  const mode = loginMode();
  if (mode === 'wechat') {
    await getWechatSession();
    return true;
  }
  const host = hostConfig();
  if (mode === 'host' && typeof host.openLogin === 'function') {
    await host.openLogin();
    return true;
  }
  return false;
}

let localSession = null;
let openingSession = null;
async function demoSession(origin) {
  if (localSession && localSession.origin === origin) return localSession.token;
  const key = 'campus-print-session:' + origin;
  const valid = value => typeof value === 'string' && /^[A-Za-z0-9_-]{16,200}$/.test(value);
  if (!openingSession || openingSession.origin !== origin) {
    const saved = wx.getStorageSync(key);
    const current = { origin };
    openingSession = current;
    current.result = wxCall('request', {
      url: origin + '/api/mini/session',
      method: 'POST',
      header: valid(saved) ? { 'X-Session-Token': saved } : {}
    }, '未能连接打印服务，请检查网络后重试。').then(response => {
      const token = responseBody(response).token;
      if (!valid(token)) throw new Error('未能建立打印会话，请重试。');
      try { wx.setStorageSync(key, token); }
      catch { throw new Error('无法保存打印会话，请检查微信存储空间后重试。'); }
      if (openingSession === current) localSession = { origin, token };
      return token;
    }).finally(() => {
      if (openingSession === current) openingSession = null;
    });
  }
  return openingSession.result;
}

function checkAccount(session) {
  if (currentAccountKey() !== session.key || serviceOrigin() !== session.origin ||
      (session.key.startsWith('wechat:') && activeWechatSession().generation !== foregroundGeneration)) {
    throw new Error('登录状态已变更，请返回后重试。');
  }
}

function verifyPrivateResponse(session, response) {
  checkAccount(session);
  if (response.statusCode === 401 && session.key.startsWith('wechat:')) {
    if (wechatSession && wechatSession.token === session.token) wechatSession = null;
    const error = new Error('登录已过期，请重新登录。');
    error.status = 401;
    throw error;
  }
}

async function requestSession(origin) {
  const key = currentAccountKey();
  if (!key) throw new Error('请先登录学校小程序。');
  let token;
  if (key === 'local-demo') {
    token = await demoSession(origin);
  } else if (key.startsWith('wechat:')) {
    token = (await getWechatSession()).token;
  } else {
    const host = hostConfig();
    if (typeof host.getPrintSession !== 'function') throw new Error('学校打印服务尚未接入登录。');
    token = await host.getPrintSession(key.slice(5));
    if (typeof token !== 'string' || !PRINT_TOKEN.test(token)) {
      throw new Error('打印会话无效，请重新登录学校小程序。');
    }
  }
  const session = { origin, key, token };
  checkAccount(session);
  return session;
}

async function request(path, method = 'GET', data, privateRequest = true, headers = {}) {
  const origin = serviceOrigin();
  const session = privateRequest ? await requestSession(origin) : null;
  const header = session ? { ...headers, 'X-Session-Token': session.token } : headers;
  const response = await wxCall('request', { url: origin + path, method, data, header },
    '未能连接打印服务，请检查网络后重试。');
  if (session) verifyPrivateResponse(session, response);
  return responseBody(response);
}

async function getPrintPoints() {
  const result = await request('/api/print-points', 'GET', undefined, false);
  return result.devices.map(point => Object.assign({}, point, { mode: point.capabilities.execution }));
}

function getCapabilities() {
  return request('/api/mini/capabilities', 'GET', undefined, false);
}

function getFilePolicy() {
  return request('/api/file-policy', 'GET', undefined, false);
}

async function createLocalUpload() {
  const origin = serviceOrigin();
  const { ticket } = await request('/api/mini/local-upload', 'POST');
  if (typeof ticket !== 'string' || !/^[A-Za-z0-9_-]{43}$/.test(ticket)) {
    throw new Error('未取得有效的选件入口，请重试。');
  }
  return { ticket, origin };
}

function getLocalUpload(ticket, origin) {
  if (serviceOrigin() !== origin) throw new Error('打印服务地址已变更，请重新选择文件。');
  return request('/api/mini/local-upload/result', 'GET', undefined, true, { 'X-Print-Upload-Ticket': ticket });
}

async function uploadName(file) {
  if (file.name && !file.photo) return file.name;
  const pathName = file.path.split(/[\\/]/).pop().split('?')[0];
  if (!file.photo) {
    if (!/\.[a-z0-9]{1,6}$/i.test(pathName)) throw new Error('无法读取文件名，请重新选择文件。');
    return pathName;
  }
  const name = file.name || pathName;
  if (/\.(?:jpe?g|png|webp|bmp|tiff?)$/i.test(name)) return name;
  const info = await wxCall('getImageInfo', { src: file.path }, '无法识别这张照片，请选择 JPG 或 PNG 图片。');
  const types = { jpg: 'jpg', jpeg: 'jpg', png: 'png', webp: 'webp', bmp: 'bmp', tiff: 'tiff', tif: 'tif' };
  const suffix = types[String(info.type || '').toLowerCase()];
  if (!suffix) throw new Error('暂不支持这种照片格式，请选择 JPG 或 PNG 图片。');
  return '照片.' + suffix;
}

async function uploadFile(file) {
  const origin = serviceOrigin();
  const session = await requestSession(origin);
  const name = await uploadName(file);
  checkAccount(session);
  const response = await wxCall('uploadFile', {
    url: origin + '/api/files',
    timeout: 120000,
    name: 'file',
    filePath: file.path,
    formData: { original_name: name },
    header: { 'X-Session-Token': session.token }
  }, '上传失败，请检查网络后重试。');
  verifyPrivateResponse(session, response);
  return responseBody(response);
}

function loadDemoSample() {
  if (!canSimulate()) return Promise.reject(new Error('样例仅在本地开发工具中可用。'));
  return request('/api/mini/demo/sample', 'POST');
}

function getQuote(settings) {
  return request('/api/quotes', 'POST', settings);
}

async function openPreview(path) {
  if (typeof path !== 'string' || !/^\/api\/files\/[a-f0-9]{32}\/content$/.test(path)) {
    throw new Error('预览地址无效，请重新生成。');
  }
  const origin = serviceOrigin();
  const session = await requestSession(origin);
  const result = await wxCall('downloadFile', {
    url: origin + path, header: { 'X-Session-Token': session.token }
  }, '预览下载失败，请检查网络后重试。');
  verifyPrivateResponse(session, result);
  if (result.statusCode !== 200 || !result.tempFilePath) throw new Error('预览文件不可用，请重新上传。');
  await wxCall('openDocument', { filePath: result.tempFilePath, fileType: 'pdf', showMenu: false },
    '此设备未能打开 PDF 预览，请重试。');
}

async function createDemoOrder({ quote_id, device_id }) {
  if (!canSimulate()) throw new Error('校方支付暂未开通。');
  return request('/api/mini/orders', 'POST', { quote_id, device_id });
}

async function payDemoOrder(id) {
  if (!canSimulate()) throw new Error('校方支付暂未开通。');
  return request('/api/mini/orders/' + encodeURIComponent(id) + '/pay-demo', 'POST');
}

function localCashierRequest(path, method, data, privateRequest) {
  if (!canSimulate()) return Promise.reject(new Error('模拟收银仅在本地开发工具中开放。'));
  return request('/api/mini/cashier/' + path, method, data, privateRequest);
}

function createCashierOrder({ quote_id, device_id }) {
  return localCashierRequest('orders', 'POST', { quote_id, device_id }, true);
}

function getCashierOrder(id) {
  return localCashierRequest('orders/' + encodeURIComponent(id), 'GET', undefined, true);
}

function createWechatOrder({ quote_id, device_id }) {
  return request('/api/orders', 'POST', { quote_id, device_id, payment_provider: 'wechat_mini' });
}

async function prepareWechatPayment(id) {
  const session = await requestSession(serviceOrigin());
  if (!session.key.startsWith('wechat:')) throw new Error('请先用微信登录。');
  const login = await wxCall('login', { timeout: 10000 }, '未能验证微信账号，请重试。');
  checkAccount(session);
  if (typeof login?.code !== 'string' || !login.code.trim()) throw new Error('未能验证微信账号，请重试。');
  return request('/api/mini/payment/' + encodeURIComponent(id), 'POST', { code: login.code });
}

function reconcileWechatPayment(id) {
  return request('/api/mini/payment/' + encodeURIComponent(id) + '/reconcile', 'POST');
}

function closeWechatPayment(id) {
  return request('/api/mini/payment/' + encodeURIComponent(id) + '/close', 'POST');
}

function openWechatPayment(parameters) {
  const { timeStamp, nonceStr, package: prepayPackage, signType, paySign } = parameters || {};
  if (typeof timeStamp !== 'string' || !/^\d{10,13}$/.test(timeStamp) ||
      typeof nonceStr !== 'string' || !nonceStr || typeof prepayPackage !== 'string' ||
      !/^prepay_id=[A-Za-z0-9_-]{1,128}$/.test(prepayPackage) || signType !== 'RSA' ||
      typeof paySign !== 'string' || !paySign) {
    throw new Error('支付参数无法识别，请刷新订单。');
  }
  if (typeof wx.requestPayment !== 'function') throw new Error('当前微信无法打开收银台，请更新微信。');
  return new Promise(resolve => wx.requestPayment({
    timeStamp, nonceStr, package: prepayPackage, signType, paySign,
    success: () => resolve('returned'),
    fail: error => resolve(/cancel/i.test(error?.errMsg || '') ? 'cancelled' : 'unknown')
  }));
}

function getMockCashier(token) {
  return localCashierRequest('mock/' + encodeURIComponent(token), 'GET', undefined, false);
}

function payMockCashier(token) {
  return localCashierRequest('mock/' + encodeURIComponent(token) + '/pay', 'POST', undefined, false);
}

function getOrders(page = 1) {
  return request('/api/orders?page=' + encodeURIComponent(page));
}

function getOrder(id) {
  return request('/api/orders/' + encodeURIComponent(id));
}

function getPendingPrints(deviceId) {
  return request('/api/orders?page_size=1&status=queued,leased,running,submitted,needs_confirmation&device_id=' + encodeURIComponent(deviceId));
}

function createOrderFeedback(id, reason) {
  return request('/api/mini/orders/' + encodeURIComponent(id) + '/feedback', 'POST', { reason });
}

function getAdminAccess(pairing) {
  return request('/api/mini/admin/access' + (pairing ? '?pair=1' : ''));
}

function getAdminOverview() {
  return request('/api/mini/admin/overview');
}

function getAdminOrders(page, attention, query) {
  const params = ['page=' + encodeURIComponent(page), 'page_size=20'];
  if (attention) params.push('status=attention');
  if (query) params.push('q=' + encodeURIComponent(query));
  return request('/api/mini/admin/orders?' + params.join('&'));
}

function getAdminOrder(id) {
  return request('/api/mini/admin/orders/' + encodeURIComponent(id));
}

function setAdminDevicePaused(id, paused) {
  return request('/api/mini/admin/devices/' + encodeURIComponent(id) + '/pause', 'POST', { paused });
}

function resolveAdminOrder(id, outcome, reason) {
  return request('/api/mini/admin/orders/' + encodeURIComponent(id) + '/resolve', 'POST', { outcome, reason });
}

module.exports = {
  canSimulate, currentAccountKey, hasSchoolLogin, loginMode, openLogin,
  needsWechatValidation, resumeWechatSession, getCapabilities, getPrintPoints, getFilePolicy, uploadFile, loadDemoSample, getQuote,
  createLocalUpload, getLocalUpload,
  openPreview, createDemoOrder, payDemoOrder, getOrders, getOrder, getPendingPrints, createOrderFeedback,
  createCashierOrder, getCashierOrder, getMockCashier, payMockCashier,
  createWechatOrder, prepareWechatPayment, reconcileWechatPayment, closeWechatPayment, openWechatPayment,
  getAdminAccess, getAdminOverview, getAdminOrders, getAdminOrder, setAdminDevicePaused, resolveAdminOrder
};
