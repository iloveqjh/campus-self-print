const profile = {
  initial: '示',
  name: '演示同学',
  studentId: 'DEMO0001',
  role: '学生',
  department: '示例院系'
};

const facilities = [
  {
    id: 'payment', name: '缴费服务',
    sections: [
      { id: 'fees', title: '学宿费', items: [{ label: '学费', detail: '暂无待缴费用' }, { label: '住宿费', detail: '暂无待缴费用' }] },
      { id: 'network', title: '校园网', items: [{ label: '校园网', detail: '校园网缴费将在服务接入后开放。' }] }
    ]
  },
  {
    id: 'card', name: '一卡通',
    facts: [{ label: '账户余额', value: '¥ 0.00' }, { label: '卡状态', value: '展示卡' }],
    sections: [
      { id: 'actions', items: [{ label: '账户充值', detail: '接入校园卡账户后可选择充值金额。' }, { label: '消费记录', detail: '暂无一卡通消费记录' }] }
    ]
  },
  {
    id: 'registration', name: '注册服务',
    sections: [{ id: 'actions', items: [{ label: '注册状态', detail: '接入学籍系统后可查询注册状态。' }] }]
  },
  {
    id: 'utilities', name: '水电充值',
    facts: [{ label: '绑定房间', value: '暂无绑定' }, { label: '电表余额', value: '—' }, { label: '水表余额', value: '—' }],
    sections: [
      { id: 'actions', items: [
        { label: '绑定房间', detail: '接入后可选择宿舍楼和房间。' },
        { label: '水电充值', detail: '绑定房间后，选择水费或电费和充值金额。' },
        { label: '历史账单', detail: '暂无水电账单' }
      ] }
    ]
  },
  {
    id: 'water', name: '直饮水',
    facts: [{ label: '账户余额', value: '¥ 0.00' }, { label: '今日免费剩余', value: '— ml' }],
    sections: [
      { id: 'actions', items: [{ label: '扫码使用', detail: '接入后可扫描直饮水设备上的二维码。' }, { label: '使用记录', detail: '暂无直饮水记录' }] }
    ]
  },
  {
    id: 'shower', name: '洗浴热水',
    facts: [{ label: '账户余额', value: '¥ 0.00' }, { label: '绑定表号', value: '暂无绑定' }],
    sections: [
      { id: 'actions', items: [
        { label: '使用热水', detail: '接入后可通过设备二维码使用热水。' },
        { label: '使用记录', detail: '暂无热水使用记录' },
        { label: '账户充值', detail: '接入热水账户后可选择充值金额。' },
        { label: '绑定水表', detail: '接入后可扫描宿舍水表上的二维码。' }
      ] }
    ]
  },
  { id: 'records', name: '交易记录', tab: '/pages/campus/records/index' },
  { id: 'print', name: '校园自助打印', url: '/campus-print/pages/print/index' },
  { id: 'charging', name: '新能源充电', url: '/campus-ev/pages/charge/index?preview=1' }
];

module.exports = { profile, facilities };
