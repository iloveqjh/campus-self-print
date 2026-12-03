const api = require('../utils/api');

const loginState = {
  loginTitle: '正在连接打印服务…', loginButton: '', loginAvailable: false,
  loginBusy: false, loginError: '', retryLoginCheck: false, hidePrivate: false, resumeError: ''
};

async function checkLogin() {
  const mode = api.loginMode();
  if (mode === 'host') {
    this.setData({ loginTitle: '请先登录学校小程序', loginButton: '去登录',
      loginAvailable: true, loginError: '', retryLoginCheck: false });
    return;
  }
  const wechat = mode === 'wechat';
  this.setData({ loginTitle: wechat ? '正在连接打印服务…' : '学校打印服务待配置',
    loginButton: '微信登录', loginAvailable: false, loginError: '', retryLoginCheck: false });
  if (!wechat) return;
  const attempt = this.loginCheckId = (this.loginCheckId || 0) + 1;
  try {
    const caps = await api.getCapabilities();
    if (!this.alive || this.accountKey || attempt !== this.loginCheckId) return;
    const available = caps.wechat_login_available === true;
    this.setData({ loginTitle: available ? '登录自助打印' : '微信登录尚未开通', loginAvailable: available });
  } catch (error) {
    if (this.alive && !this.accountKey && attempt === this.loginCheckId) {
      this.setData({ loginTitle: '暂时无法连接打印服务', loginError: error.message, retryLoginCheck: true });
    }
  }
}

async function openHostLogin() {
  if (!this.data.loginAvailable || this.data.loginBusy) return;
  this.setData({ loginBusy: true, loginError: '' });
  try {
    const opened = await api.openLogin();
    if (!this.alive) return;
    if (api.currentAccountKey()) {
      await this.onShow();
    } else if (!opened) {
      this.setData({ loginError: '请从学校小程序登录后，再打开自助打印。' });
    }
  } catch (error) {
    if (this.alive) this.setData({ loginError: error.message || '登录失败，请重试。' });
  } finally {
    if (this.alive) this.setData({ loginBusy: false });
  }
}

function markPageHidden(page) {
  page.showVersion = (page.showVersion || 0) + 1;
  if (page.accountKey && api.loginMode() === 'wechat') page.setData({ hidePrivate: true, resumeError: '' });
}

function syncChangedLogin(page) {
  if (!page.alive || page.accountKey === api.currentAccountKey()) return;
  page.syncAccount();
  if (!page.accountKey) page.setData({ loginError: '登录已过期，请重新登录。' });
}

function enterPage(page, ready) {
  const version = page.showVersion = (page.showVersion || 0) + 1;
  const show = () => {
    const work = ready.call(page);
    page.setData({ hidePrivate: false, resumeError: '' });
    return work;
  };
  if (!api.needsWechatValidation()) return show();
  page.setData({ hidePrivate: true, resumeError: '' });
  return api.resumeWechatSession().then(() => {
    if (page.alive && page.showVersion === version) return show();
  }, error => {
    if (!page.alive || page.showVersion !== version) return;
    const message = error.message || '登录验证失败，请重试。';
    if (api.currentAccountKey()) page.setData({ resumeError: message });
    else {
      page.syncAccount();
      page.setData({ hidePrivate: false, loginError: message });
    }
  });
}

module.exports = { loginState, checkLogin, openHostLogin, markPageHidden, enterPage, syncChangedLogin };
