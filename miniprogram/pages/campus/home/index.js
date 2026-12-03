const { profile, facilities } = require('../catalog');

Page({
  data: {
    profile,
    greeting: '',
    headerTop: 20,
    headerHeight: 42,
    services: facilities.map(({ id, name, tab, url }) => ({
      id,
      name,
      icon: '/pages/campus/assets/' + id + '.png',
      url: tab || url || '/pages/campus/service/index?id=' + id,
      openType: tab ? 'switchTab' : 'navigate'
    }))
  },

  onLoad() {
    const { statusBarHeight = 20 } = wx.getWindowInfo();
    const capsule = wx.getMenuButtonBoundingClientRect();
    // Center the title on the native capsule on both phones and desktop WeChat.
    if (capsule.top > 0 && capsule.height > 0) {
      const headerHeight = Math.max(capsule.height, 32);
      this.setData({ headerTop: capsule.top - (headerHeight - capsule.height) / 2, headerHeight });
    } else {
      this.setData({ headerTop: statusBarHeight });
    }
  },

  onShow() {
    const hour = new Date().getHours();
    this.setData({ greeting: hour < 12 ? '上午好' : hour < 18 ? '下午好' : '晚上好' });
  }
});
