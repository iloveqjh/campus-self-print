import { reactive } from 'vue';

export const connection = reactive({ state: navigator.onLine ? 'checking' : 'offline', lastSuccess: 0, retrying: false });
window.addEventListener('offline', () => { connection.state = 'offline'; });
window.addEventListener('online', () => { connection.state = 'checking'; window.dispatchEvent(new Event('campus-reconnect')); });

export async function connectedFetch(path: string, options: RequestInit = {}, timeoutMs = 25000): Promise<Response> {
  if (!navigator.onLine) { connection.state = 'offline'; throw new Error('网络已断开。已保留当前设置，重新联网后可继续。'); }
  const controller = new AbortController();
  const abort = () => controller.abort(options.signal?.reason);
  options.signal?.addEventListener('abort', abort, { once: true });
  const timeout = setTimeout(() => controller.abort('timeout'), timeoutMs);
  try {
    const response = await fetch(path, { ...options, signal: controller.signal });
    connection.state = 'online';
    connection.lastSuccess = Date.now();
    return response;
  } catch (cause) {
    if (controller.signal.reason === 'timeout') { connection.state = 'unavailable'; throw new Error('服务响应超时。设置已保留；若刚提交付款或打印操作，请先刷新订单核对结果再重试。'); }
    if (options.signal?.aborted) throw cause;
    connection.state = navigator.onLine ? 'unavailable' : 'offline';
    throw new Error('暂时无法连接打印服务。当前数据可能不是最新，请恢复连接后刷新订单。');
  } finally { clearTimeout(timeout); options.signal?.removeEventListener('abort', abort); }
}

export async function checkConnection() {
  if (connection.retrying) return;
  connection.retrying = true;
  try { await connectedFetch('/api/health', {}, 8000); }
  catch { /* The shared connection state drives the visible reconnect banner. */ }
  finally { connection.retrying = false; }
}
