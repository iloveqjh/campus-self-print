const { facilities } = require('../catalog');

Page({
  data: {
    service: null,
    icon: '',
    activeAction: '',
    actionDetail: ''
  },

  onLoad({ id } = {}) {
    const service = facilities.find(item => item.id === id && item.sections);
    if (!service) return;
    wx.setNavigationBarTitle({ title: service.name });
    this.setData({ service, icon: '/pages/campus/assets/' + service.id + '.png' });
  },

  selectAction({ currentTarget: { dataset: { label, detail } } }) {
    if (this.data.activeAction === label) {
      this.setData({ activeAction: '', actionDetail: '' });
      return;
    }
    this.setData({ activeAction: label, actionDetail: detail });
  }
});
