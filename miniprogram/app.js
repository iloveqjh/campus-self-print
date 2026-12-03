App({
  campusDemoTransactions: [],

  canUseCampusManagementDemo() {
    try {
      const { envVersion } = wx.getAccountInfoSync().miniProgram;
      return envVersion === 'develop' || envVersion === 'trial';
    } catch {
      return false;
    }
  },

  recordCampusDemoTransaction({ service, amountFen }) {
    const name = service === 'print' ? '校园自助打印' : service === 'charging' ? '新能源充电' : '';
    if (!name || !Number.isSafeInteger(amountFen) || amountFen < 0) return;
    this.campusDemoTransactions.unshift({
      id: 'demo-' + (this.campusDemoTransactions.length + 1),
      name,
      amount: '¥' + (amountFen / 100).toFixed(2),
      status: service === 'print' ? '模拟付款成功' : '模拟充电结束',
      time: new Date().toLocaleString('zh-CN', { hour12: false })
    });
  },

  campusPrint: {
    schoolOrigin: '', // 填写校方已配置为小程序合法域名的 HTTPS 打印服务地址。
    localDemo: true,
    developmentOrigin: 'http://127.0.0.1:8010'
  },
  campusEV: {
    offlinePreview: true, // 无学校服务配置时，允许开发版和体验版的手机演示。
    schoolOrigin: '', // 充电服务 HTTPS 地址，可包含独立服务路径前缀。
    localDemo: true,
    developmentOrigin: 'http://127.0.0.1:8767'
  }
});
