const { serviceOrigin } = require('../../config');

Page({
  data: { url: '', error: '' },

  onLoad({ ticket, origin } = {}) {
    if (!/^[A-Za-z0-9_-]{43}$/.test(ticket || '')) {
      this.setData({ error: '选件入口已失效，请返回打印页重新打开。' });
      return;
    }
    try {
      const current = serviceOrigin();
      if (typeof origin !== 'string' || decodeURIComponent(origin) !== current) {
        this.setData({ error: '打印服务地址已变更，请返回后重新选择文件。' });
        return;
      }
      this.setData({ url: current + '/mini-local-upload/index.html#' + ticket });
    } catch (error) {
      this.setData({ error: error.message });
    }
  },

  loadFailed() {
    this.setData({ url: '', error: '无法打开本地文件选择。请返回后重试，或选聊天文件。' });
  },

  backToPrint() {
    wx.navigateBack({ delta: 1 });
  }
});
