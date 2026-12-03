const demoOrigin = 'http://127.0.0.1:8767';
const driverPersonas = ['campus', 'staff', 'visitor'];
const serviceFields = ['runtime', 'appId', 'version', 'mode', 'origin', 'getAccountKey', 'getChargeSession', 'openLogin'];
const demoResetMessage = '本机演示身份已失效。重新选择会建立新身份，原演示订单无法通过新身份查看或结束。';
let activeContext;
let hideListenerRuntime;
let accountSequence = 0;
let keySequence = 0;

function apiError(code, message, status = 0, retryable = false) {
  return Object.assign(new Error(message), { code, status, retryable });
}

function contextChanged() {
  return apiError('CONTEXT_CHANGED', '充电账户或服务已切换，请刷新后重试。');
}

function validPort(port) {
  return !port || (+port > 0 && +port <= 65535);
}

function localOrigin(origin) {
  const parts = /^http:\/\/(127\.0\.0\.1|localhost|\[::1\])(?::(\d{1,5}))?\/?$/i.exec(origin);
  return parts && validPort(parts[2]) ? origin.replace(/\/$/, '').toLowerCase() : '';
}

function schoolOrigin(origin) {
  const label = '[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?';
  const address = new RegExp('^https://((?:' + label + '\\.)+[a-z][a-z0-9-]*)(?::(\\d{1,5}))?((?:/[a-z0-9._~-]+)*)/?$', 'i');
  const parts = address.exec(origin);
  if (!parts || !validPort(parts[2]) || /(?:^|\/)\.{1,2}(?:\/|$)/.test(parts[3])) return '';
  return 'https://' + parts[1].toLowerCase() + (parts[2] ? ':' + parts[2] : '') + parts[3];
}

function accountInfo(runtime) {
  try {
    const { appId, envVersion } = runtime.getAccountInfoSync().miniProgram;
    return { appId, envVersion };
  } catch {
    return {};
  }
}

function isDevTools(runtime, info) {
  if (info.envVersion !== 'develop') return false;
  try {
    const device = typeof runtime.getDeviceInfo === 'function'
      ? runtime.getDeviceInfo() : runtime.getSystemInfoSync();
    return device?.platform === 'devtools';
  } catch {
    return false;
  }
}

function readContext() {
  const config = typeof getApp === 'function' ? getApp()?.campusEV : null;
  const runtime = typeof wx === 'object' ? wx : null;
  const info = accountInfo(runtime);
  const next = { runtime, appId: info.appId, version: info.envVersion, mode: 'unconfigured' };
  if (!config || !runtime) return next;

  const { getAccountKey, getChargeSession, openLogin } = config;
  const usesHost = [getAccountKey, getChargeSession, openLogin].some(hook => hook !== undefined);
  const address = config.schoolOrigin;
  if (address !== undefined && typeof address !== 'string') return next;
  if (usesHost || address?.trim()) {
    const origin = schoolOrigin(address?.trim() || '');
    if (!origin) return next;
    if (!usesHost) return { ...next, mode: 'wechat', origin };
    if (typeof getAccountKey !== 'function' || typeof getChargeSession !== 'function' ||
        (openLogin !== undefined && typeof openLogin !== 'function')) return next;
    let key;
    try {
      key = getAccountKey.call(config);
    } catch {
      return { ...next, message: '暂时无法读取校园登录，请返回后重试。' };
    }
    return { ...next, mode: 'host', origin, config, getAccountKey, getChargeSession, openLogin,
      hostKey: typeof key === 'string' && key.trim() ? key : '' };
  }

  const developmentAddress = config.developmentOrigin === undefined ? demoOrigin : config.developmentOrigin;
  if (config.localDemo === true && typeof developmentAddress === 'string' && isDevTools(runtime, info)) {
    const origin = localOrigin(developmentAddress.trim());
    if (origin) return { ...next, mode: 'demo', origin };
  }
  return next;
}

function currentContext() {
  const next = readContext();
  if (!activeContext || !sameService(next, activeContext) || next.hostKey !== activeContext.hostKey) {
    if (next.mode === 'demo' && typeof next.appId === 'string' && next.appId) {
      next.demoStorageKey = 'campus-ev.demo-resume.v1:' + next.appId + ':' + next.origin;
      loadDemoIdentity(next);
    }
    activeContext = next;
  } else {
    activeContext.config = next.config;
    activeContext.message = next.message;
  }
  return activeContext;
}

function sameService(first, second) {
  return serviceFields.every(field => first[field] === second[field]);
}

function environment() {
  const context = currentContext();
  const { mode } = context;
  if (mode === 'unconfigured') return { mode, message: context.message || '学校充电服务尚未配置，请联系管理员。' };
  if (mode === 'demo' && context.demoMessage) return { mode, message: context.demoMessage };
  return { mode };
}

function validSession(session) {
  return session && session.expiresAt > Date.now();
}

function accountKey() {
  const { session, demoIdentity } = currentContext();
  // A resumable demo identity is available to the page before an API bearer exists.
  return validSession(session) ? session.accountKey : demoIdentity?.accountKey || '';
}

function nextAccountKey() {
  return 'charge:' + (++accountSequence);
}

function validToken(token) {
  return typeof token === 'string' && token.trim() === token && /^[a-z0-9._~+/-]+=*$/i.test(token);
}

function discardDemoIdentity(context) {
  context.demoIdentity = undefined;
  context.lastDemoSession = undefined;
  context.demoMessage = demoResetMessage;
  context.demoResetRequired = true;
  if (!context.demoStorageKey) return;
  try {
    context.runtime.removeStorageSync(context.demoStorageKey);
  } catch {
    // The in-memory identity is already cleared if WeChat storage is unavailable.
  }
}

function loadDemoIdentity(context) {
  let saved;
  try {
    saved = context.runtime.getStorageSync?.(context.demoStorageKey);
  } catch {
    context.demoMessage = '暂时无法读取本机演示身份，关闭前请结束演示订单。';
    return;
  }
  if (saved === '' || saved === undefined || saved === null) return;
  const { resumeToken, persona } = saved;
  if (!validToken(resumeToken) || !driverPersonas.includes(persona)) {
    discardDemoIdentity(context);
    return;
  }
  context.demoIdentity = { resumeToken, persona, accountKey: nextAccountKey() };
}

function rememberDemoIdentity(context, session, resumeToken) {
  context.demoIdentity = { resumeToken, persona: session.persona, accountKey: session.accountKey };
  context.demoMessage = '';
  context.demoResetRequired = false;
  try {
    if (!context.demoStorageKey) throw new Error('Missing AppID');
    context.runtime.setStorageSync(context.demoStorageKey, { resumeToken, persona: session.persona });
  } catch {
    context.demoMessage = '未能保存本机演示身份，关闭前请结束演示订单。';
  }
}

function assertContext(expected) {
  if (currentContext() !== expected) throw contextChanged();
}

function wxCall(runtime, name, options, error) {
  return new Promise((resolve, reject) => {
    try {
      runtime[name]({ ...options, success: resolve, fail: () => reject(error) });
    } catch {
      reject(error);
    }
  });
}

async function httpRequest(context, method, path, data, token, key) {
  const header = { Accept: 'application/json' };
  if (data !== undefined) header['Content-Type'] = 'application/json';
  if (token) header.Authorization = 'Bearer ' + token;
  if (key) header['Idempotency-Key'] = key;
  const response = await wxCall(context.runtime, 'request', {
    url: context.origin + path, method, header, ...(data === undefined ? {} : { data })
  }, apiError('NETWORK_ERROR', '暂时无法连接充电服务，请检查网络后重试。', 0, true));
  const { statusCode, data: body } = response;
  if (statusCode >= 200 && statusCode < 300 && body && typeof body === 'object' && !Array.isArray(body)) return body;

  const detail = body?.error;
  throw apiError(
    typeof detail?.code === 'string' ? detail.code : 'HTTP_ERROR',
    typeof detail?.message === 'string' ? detail.message : '充电服务响应异常，请稍后重试。',
    statusCode,
    statusCode === 408 || statusCode === 429 || statusCode >= 500
  );
}

function readSession(result, requestedPersona, accountKey) {
  const { token, persona, expiresIn } = result || {};
  const invalid = apiError('INVALID_SESSION', '充电服务返回的会话无效，请重新登录。');
  if (!validToken(token) || !driverPersonas.includes(persona) || (requestedPersona && requestedPersona !== persona) ||
      !Number.isSafeInteger(expiresIn) || expiresIn <= 0) throw invalid;
  const expiresAt = Date.now() + expiresIn * 1000;
  if (!Number.isSafeInteger(expiresAt)) throw invalid;
  return { token, persona, expiresAt, accountKey: accountKey || nextAccountKey() };
}

function observeWechatBackground(runtime) {
  if (hideListenerRuntime === runtime || typeof runtime.onAppHide !== 'function') return;
  runtime.onAppHide(() => {
    if (activeContext?.runtime === runtime && activeContext.mode === 'wechat') activeContext = undefined;
  });
  hideListenerRuntime = runtime;
}

async function obtainSession(context, persona, previousToken, resumeToken) {
  if (context.mode === 'demo') {
    const body = resumeToken ? { persona, resumeToken } : { persona };
    return httpRequest(context, 'POST', '/api/mini/demo-session', body, previousToken);
  }
  if (context.mode === 'host') {
    try {
      return await context.getChargeSession.call(context.config, context.hostKey);
    } catch {
      throw apiError('LOGIN_FAILED', '暂时无法建立校园充电会话，请重试。');
    }
  }

  observeWechatBackground(context.runtime);
  const error = apiError('LOGIN_FAILED', '未能获取微信登录凭据，请重试。');
  const { code } = await wxCall(context.runtime, 'login', {}, error);
  assertContext(context);
  if (typeof code !== 'string' || !code) throw error;
  return httpRequest(context, 'POST', '/api/mini/wechat-session', { code });
}

async function requireHostLogin(context) {
  const required = apiError('LOGIN_REQUIRED', '请先登录校园账户，再打开新能源充电。');
  if (!context.openLogin) throw required;
  if (!context.hostLogin) {
    context.hostLogin = Promise.resolve().then(() => {
      assertContext(context);
      return context.openLogin.call(context.config);
    }).finally(() => { context.hostLogin = undefined; });
  }
  try {
    await context.hostLogin;
  } catch {
    assertContext(context);
    throw required;
  }
  const signedIn = currentContext();
  if (!sameService(signedIn, context)) throw contextChanged();
  if (!signedIn.hostKey) throw required;
  return signedIn;
}

async function openSession(persona) {
  let context = currentContext();
  if (context.mode === 'unconfigured') throw apiError('UNCONFIGURED', environment().message);
  if (context.mode === 'demo') {
    if (persona === undefined && context.demoResetRequired) throw apiError('DEMO_RESUME_EXPIRED', demoResetMessage, 401);
    persona = persona === undefined ? context.demoIdentity?.persona || context.lastDemoSession?.persona || 'campus' : persona;
    if (!driverPersonas.includes(persona)) throw apiError('INVALID_PERSONA', '请选择有效的充电演示身份。');
  } else if (persona !== undefined) {
    throw apiError('INVALID_PERSONA', '校园身份由登录服务核验。');
  }

  if (context.mode === 'host' && !context.hostKey) {
    context = await requireHostLogin(context);
    assertContext(context);
  }

  if (validSession(context.session) && (!persona || context.session.persona === persona)) {
    return { persona: context.session.persona };
  }
  if (context.pending && context.pending.persona === persona) return context.pending.promise;

  const identity = context.demoIdentity;
  const resumeToken = identity?.resumeToken;
  const previous = context.lastDemoSession;
  const previousToken = !resumeToken && validSession(previous) ? previous.token : undefined;
  context.session = undefined;
  const attempt = { persona };
  context.pending = attempt;
  attempt.promise = (async () => {
    try {
      const result = await obtainSession(context, persona, previousToken, resumeToken);
      assertContext(context);
      if (context.pending !== attempt) throw contextChanged();
      const retainedKey = identity && identity.persona === persona ? identity.accountKey : undefined;
      const session = readSession(result, persona, retainedKey);
      if (context.mode === 'demo') {
        const received = result.resumeToken;
        if (resumeToken || received !== undefined) {
          if (!validToken(received) || received === session.token) {
            throw apiError('INVALID_SESSION', '充电服务未返回有效的演示恢复凭据，请刷新后重试。');
          }
          rememberDemoIdentity(context, session, received);
        } else {
          context.demoMessage = '';
          context.demoResetRequired = false;
        }
        context.lastDemoSession = session;
      }
      context.session = session;
      return { persona: context.session.persona };
    } catch (error) {
      assertContext(context);
      if (context.pending !== attempt) throw contextChanged();
      if (resumeToken && error.status === 401) {
        discardDemoIdentity(context);
        throw apiError('DEMO_RESUME_EXPIRED', demoResetMessage, 401);
      }
      if (previousToken && error.status === 401) context.lastDemoSession = undefined;
      throw error;
    } finally {
      if (context.pending === attempt) context.pending = undefined;
    }
  })();
  return attempt.promise;
}

async function authorizedRequest(method, path, data, key, publicDemo = false) {
  const context = currentContext();
  let session = context.session;
  if (context.mode === 'unconfigured') throw apiError('UNCONFIGURED', environment().message);
  if (!publicDemo && !validSession(session) && context.mode === 'demo' && context.demoIdentity) {
    const { persona, accountKey } = context.demoIdentity;
    if (context.pending && context.pending.persona !== persona) throw contextChanged();
    await openSession();
    assertContext(context);
    session = context.session;
    if (session?.accountKey !== accountKey) throw contextChanged();
  }
  const token = validSession(session) ? session.token : undefined;
  if (!token && !(publicDemo && context.mode === 'demo')) throw apiError('SESSION_REQUIRED', '请先建立充电会话。');
  let result;
  let failure;
  try {
    result = await httpRequest(context, method, path, data, token, key);
  } catch (error) {
    failure = error;
  }
  assertContext(context);
  if (context.session !== session) throw contextChanged();
  if (failure) {
    if (token && failure.status === 401) {
      context.session = undefined;
      if (context.lastDemoSession === session) context.lastDemoSession = undefined;
    }
    throw failure;
  }
  return result;
}

function encodedId(id) {
  if (typeof id !== 'string' || !id.trim() || id === '.' || id === '..') {
    throw apiError('INVALID_ID', '请选择有效的充电枪或订单。');
  }
  return encodeURIComponent(id);
}

function requireKey(key) {
  if (typeof key !== 'string' || key.length < 1 || key.length > 128 || /[^!-~]/.test(key)) {
    throw apiError('INVALID_IDEMPOTENCY_KEY', '请使用此操作原有的请求编号，或为新操作生成编号。');
  }
}

function newKey() {
  return 'ev-' + Date.now().toString(36) + '-' + (++keySequence).toString(36) + '-' + Math.random().toString(36).slice(2);
}

async function quote(connectorId) {
  return authorizedRequest('GET', '/api/quote?connectorId=' + encodedId(connectorId));
}

async function order(id) {
  return authorizedRequest('GET', '/api/orders/' + encodedId(id));
}

async function start(connectorId, key) {
  requireKey(key);
  if (typeof connectorId !== 'string' || !connectorId.trim()) throw apiError('INVALID_ID', '请选择有效的充电枪。');
  return authorizedRequest('POST', '/api/orders', { connectorId }, key);
}

async function stop(id, key) {
  requireKey(key);
  return authorizedRequest('POST', '/api/orders/' + encodedId(id) + '/stop', {}, key);
}

module.exports = {
  environment, accountKey, openSession, quote, order, start, stop, newKey,
  stations: () => authorizedRequest('GET', '/api/stations', undefined, undefined, true),
  orders: () => authorizedRequest('GET', '/api/orders')
};
