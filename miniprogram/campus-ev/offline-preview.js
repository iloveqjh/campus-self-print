const driverPersonas = ['campus', 'staff', 'visitor'];
const availableConnector = 'PREVIEW-01';
const offlineConnector = 'PREVIEW-02';
const ruleVersion = 'offline-preview';
const exampleCode = 'ev:' + availableConnector;

function canOpenOfflinePreview(options, api) {
  const keys = Object.keys(options || {});
  if (keys.length !== 1 || keys[0] !== 'preview' || options.preview !== '1') return false;
  const config = typeof getApp === 'function' ? getApp()?.campusEV : null;
  if (config?.offlinePreview !== true || typeof config.schoolOrigin !== 'string' || config.schoolOrigin.trim()
    || ['getAccountKey', 'getChargeSession', 'openLogin'].some(hook => config[hook] !== undefined)) return false;

  try {
    const { envVersion } = wx.getAccountInfoSync().miniProgram;
    const { platform } = typeof wx.getDeviceInfo === 'function' ? wx.getDeviceInfo() : wx.getSystemInfoSync();
    return (envVersion === 'develop' || envVersion === 'trial') && (platform === 'ios' || platform === 'android')
      && api.environment().mode === 'unconfigured';
  } catch {
    return false;
  }
}

function previewError(status, message) {
  return Object.assign(new Error(message), { status });
}

function createOfflinePreview() {
  const rows = [];
  let persona = '';
  let orderNumber = 0;
  let keyNumber = 0;

  function activeOrder() {
    return rows.find(item => item.status === 'charging');
  }

  function findOrder(id) {
    const order = rows.find(item => item.id === id && item.persona === persona);
    if (!order) throw previewError(404, '未找到该演示身份的订单。');
    return order;
  }

  return {
    environment: () => ({ mode: 'demo', offline: true, message: '使用示例枪口，订单明细只在当前页面保留。' }),
    accountKey: () => persona ? 'preview:' + persona : '',
    async openSession(selected = persona) {
      if (!driverPersonas.includes(selected)) throw previewError(401, '请先选择演示身份。');
      persona = selected;
      return { persona };
    },
    async stations() {
      return {
        stations: [{
          id: 'preview-station',
          name: '演示充电站',
          connectors: [
            { id: availableConnector, name: '示例 1 号枪', status: activeOrder() ? 'busy' : 'available' },
            { id: offlineConnector, name: '示例 2 号枪', status: 'offline' }
          ]
        }],
        capabilities: { deviceConnected: true, canStart: true, canStop: true }
      };
    },
    async quote(connectorId) {
      return { connectorId, persona, ruleVersion, mode: 'free', payableFen: 0 };
    },
    async orders() {
      return { orders: rows.filter(item => item.persona === persona) };
    },
    async order(id) {
      return findOrder(id);
    },
    newKey: () => 'preview-operation-' + ++keyNumber,
    async start(connectorId) {
      if (!persona) throw previewError(401, '请先选择演示身份。');
      if (connectorId !== availableConnector || activeOrder()) throw previewError(409, '这个示例枪口当前不可用。');
      const order = {
        id: 'preview-' + ++orderNumber, persona, connectorId, status: 'charging',
        energyWh: null, payableFen: 0, createdAt: new Date().toISOString(), ruleVersion
      };
      rows.unshift(order);
      return order;
    },
    async stop(id) {
      const order = findOrder(id);
      if (order.status === 'completed') return order;
      const completed = { ...order, status: 'completed', energyWh: 1800 };
      rows[rows.indexOf(order)] = completed;
      if (typeof getApp === 'function') {
        getApp()?.recordCampusDemoTransaction?.({ service: 'charging', amountFen: completed.payableFen });
      }
      return completed;
    }
  };
}

module.exports = { canOpenOfflinePreview, createOfflinePreview, exampleCode };
