const { canUseOfflineDemo } = require('../../config');
const { SAMPLE_NAME, samplePages, quoteOffline, takeCheckout, recordOrder, clearSession } = require('../offline-print');

const sampleQuote = quoteOffline({ name: SAMPLE_NAME, totalPages: samplePages.length, range: '', copies: 1, duplex: false });

Page({
  data: { enabled: false, stage: 'quote', quote: sampleQuote, fromPrint: false, expired: false, order: null },

  onLoad(options = {}) {
    if (!options.checkout || !canUseOfflineDemo()) return;
    const quote = takeCheckout(options.checkout);
    this.setData({ quote, fromPrint: true, expired: !quote });
  },

  onShow() {
    const permitted = canUseOfflineDemo();
    if (!permitted) {
      clearSession();
      this.setData({ enabled: false, stage: 'quote', quote: this.data.fromPrint ? null : sampleQuote,
        expired: this.data.fromPrint, order: null });
    } else {
      this.setData({ enabled: true });
    }
  },

  startPayment() { this.changeStage('quote', 'cashier'); },
  cancelPayment() { this.changeStage('cashier', 'quote'); },

  confirmPayment() {
    if (!this.canChangeStage('cashier')) return;
    const { quote } = this.data;
    const order = recordOrder(quote);
    this.setData({ stage: 'completed', order });
    if (typeof getApp === 'function') {
      getApp()?.recordCampusDemoTransaction?.({ service: 'print', amountFen: quote.amountFen });
    }
  },

  restartDemo() {
    if (!this.data.fromPrint && this.canChangeStage('completed')) this.setData({ stage: 'quote', order: null });
  },

  returnToPrint() { wx.navigateBack(); },

  changeStage(current, next) {
    if (this.canChangeStage(current)) this.setData({ stage: next });
  },

  canChangeStage(current) {
    if (!this.data.enabled || !this.data.quote || this.data.stage !== current) return false;
    if (!canUseOfflineDemo()) {
      this.onShow();
      return false;
    }
    return true;
  }
});
