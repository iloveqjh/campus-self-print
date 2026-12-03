const samples = [
  {
    id: 'print',
    name: '自助打印',
    amount: '¥2.40',
    status: '支付成功',
    time: '2026-09-01 14:25'
  },
  {
    id: 'charge',
    name: '新能源充电',
    amount: '¥18.60',
    status: '支付成功',
    time: '2026-08-31 17:10'
  },
  {
    id: 'water',
    name: '直饮水',
    amount: '¥1.00',
    status: '支付成功',
    time: '2026-08-31 12:05'
  }
];

Page({
  data: {
    sectionTitle: '示例交易',
    records: samples
  },

  onShow() {
    const transactions = getApp().campusDemoTransactions;
    if (transactions.length > 0) {
      this.setData({ sectionTitle: '本次演示交易', records: transactions });
    }
  }
});
