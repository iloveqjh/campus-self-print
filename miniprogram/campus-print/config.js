function hostConfig() {
  const app = getApp();
  return (app && app.campusPrint) || {};
}

function hasHostHooks(host) {
  return ['getAccountKey', 'getPrintSession', 'openLogin'].some(name => host[name] !== undefined);
}

function canSimulate() {
  const host = hostConfig();
  if (hasHostHooks(host)) return false;
  if (host.localDemo !== true ||
      !/^http:\/\/(?:localhost|127\.0\.0\.1)(?::\d{1,5})?$/.test(host.developmentOrigin)) return false;
  try {
    const device = typeof wx.getDeviceInfo === 'function' ? wx.getDeviceInfo() : wx.getSystemInfoSync();
    if (!device || device.platform !== 'devtools') return false;
    const account = wx.getAccountInfoSync();
    return Boolean(account && account.miniProgram && account.miniProgram.envVersion === 'develop');
  } catch {
    // Only a confirmed simulator may connect to the local demo.
    return false;
  }
}

function hostAccountKey() {
  const host = hostConfig();
  if (typeof host.getAccountKey !== 'function') return '';
  const key = host.getAccountKey();
  return typeof key === 'string' && key.trim() ? 'host:' + key : '';
}

function schoolOrigin(host) {
  const origin = typeof host.schoolOrigin === 'string' ? host.schoolOrigin.trim().replace(/\/$/, '') : '';
  return /^https:\/\/(?:[a-z0-9-]+\.)+[a-z][a-z0-9-]*(?::\d{1,5})?$/i.test(origin) ? origin : '';
}

function canUseOfflineDemo() {
  const host = hostConfig();
  const hasSchoolAddress = typeof host.schoolOrigin === 'string' && host.schoolOrigin.trim() !== '';
  if (host.localDemo !== true || hasHostHooks(host) || hasSchoolAddress || canSimulate()) return false;
  try {
    const version = wx.getAccountInfoSync()?.miniProgram?.envVersion;
    return version === 'develop' || version === 'trial';
  } catch {
    return false;
  }
}

function loginMode() {
  const host = hostConfig();
  if (hasHostHooks(host)) {
    return schoolOrigin(host) && typeof host.getAccountKey === 'function' && typeof host.getPrintSession === 'function'
      ? 'host' : 'unavailable';
  }
  if (canSimulate()) return 'demo';
  return schoolOrigin(host) ? 'wechat' : 'unavailable';
}

function serviceOrigin() {
  const host = hostConfig();
  if (canSimulate()) return host.developmentOrigin;
  const origin = schoolOrigin(host);
  if (!origin) {
    throw new Error('学校打印服务地址尚未配置，请联系管理员。');
  }
  return origin;
}

module.exports = { hostConfig, canSimulate, canUseOfflineDemo, hostAccountKey, loginMode, serviceOrigin };
