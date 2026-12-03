const { profile } = require('../catalog.js');

Page({
  data: {
    profile,
    showManagementDemo: false
  },

  onShow() {
    this.setData({ showManagementDemo: getApp().canUseCampusManagementDemo() });
  }
});
