import { secureUuid } from './secureRandom';
import type { AdminOverview, Device, OrderEvent, OrderPage, PrintOrder, Quote, UploadedFile, Ticket, TicketPage, Policy, Pricing, CheckoutSession, PrintPointEntry, PaymentCapabilities, RefundRecord } from './types';
import type { DeploymentSettings, FilePolicy, NativeCapabilities, NativePayment, PaymentProvider, PhysicalTrial } from './types';
import { connectedFetch } from './connectivity';

export class ApiError extends Error { constructor(message: string, public status: number) { super(message); this.name='ApiError'; } }

const sessionKey = 'campus-print-session-v1';
let sessionToken: string | undefined;
function getSessionToken(): string {
  if (sessionToken) return sessionToken;
  const savedToken = localStorage.getItem(sessionKey);
  if (savedToken) return sessionToken = savedToken;
  const newToken = secureUuid();
  localStorage.setItem(sessionKey, newToken);
  sessionToken = newToken;
  return sessionToken;
}

let adminToken = '';
try { adminToken = sessionStorage.getItem('campus-print-admin') || ''; }
catch { /* A disabled storage area does not prevent the landing page from opening. */ }

export function getAdminToken(): string { return adminToken; }
export function setAdminToken(token: string): void {
  adminToken = token.trim();
  if (adminToken) sessionStorage.setItem('campus-print-admin', adminToken);
  else sessionStorage.removeItem('campus-print-admin');
}

async function request<T>(path: string, options: RequestInit = {}, admin = false): Promise<T> {
  const headers = new Headers(options.headers);
  if (admin) headers.set('Authorization', `Bearer ${adminToken}`);
  else {
    try { headers.set('X-Session-Token', getSessionToken()); }
    catch { throw new Error('当前浏览器无法保存访客身份。请在手机微信内重新扫码；如果仍然失败，请联系现场管理员。'); }
  }
  if (options.body && !(options.body instanceof FormData)) headers.set('Content-Type', 'application/json');
  const response = await connectedFetch(path, { ...options, headers }, options.body instanceof FormData ? 90000 : 25000);
  if (!response.ok) {
    let message = `请求未完成（${response.status}）`;
    try {
      const body = await response.json();
      if (typeof body.detail === 'string') message = body.detail;
      else if (Array.isArray(body.detail)) message = body.detail.map((item: { msg?: string }) => item.msg).join('；');
    } catch { /* Keep the HTTP fallback when the server does not return JSON. */ }
    throw new ApiError(message,response.status);
  }
  if (response.status === 204) return undefined as T;
  return await response.json() as T;
}

function post<T>(path: string, body?: unknown, admin = false): Promise<T> {
  return request(path, { method: 'POST', body: body === undefined ? undefined : JSON.stringify(body) }, admin);
}

export async function documentBytes(url: string, signal?: AbortSignal, admin = false): Promise<Uint8Array> {
  const headers = new Headers();
  if (admin) headers.set('Authorization', `Bearer ${adminToken}`);
  else headers.set('X-Session-Token', getSessionToken());
  const response = await connectedFetch(url, { headers, signal }, 60000);
  if (!response.ok) throw new Error('文档预览加载失败，请稍后重试。');
  return new Uint8Array(await response.arrayBuffer());
}

export function query(path: string, params: Record<string, string | number> = {}): string {
  const search = new URLSearchParams();
  for (const [key,value] of Object.entries(params)) if (value !== '') search.set(key,String(value));
  const encoded = search.toString();
  return encoded ? `${path}?${encoded}` : path;
}

export { request };

export const api = {
  physicalTrial: () => request<PhysicalTrial>('/api/physical-trial'),
  decideTrial: (id: string, decision: 'approve' | 'reject', reason: string) =>
    post<PrintOrder>(`/api/admin/orders/${encodeURIComponent(id)}/trial-decision`, { decision, reason }, true),
  nativeCapabilities: () => request<NativeCapabilities>('/api/payment/wechat-native/capabilities'),
  nativePayment: (id: string) => request<NativePayment>(`/api/orders/${encodeURIComponent(id)}/payment/wechat-native`),
  startNativePayment: (id: string) => post<NativePayment>(`/api/orders/${encodeURIComponent(id)}/payment/wechat-native`),
  reconcileNativePayment: (id: string) => post<NativePayment>(`/api/orders/${encodeURIComponent(id)}/payment/wechat-native/reconcile`),
  closeNativePayment: (id: string) => post<NativePayment>(`/api/orders/${encodeURIComponent(id)}/payment/wechat-native/close`),
  paymentCapabilities: () => request<PaymentCapabilities>('/api/payment-capabilities'),
  deployment: () => request<DeploymentSettings>('/api/admin/deployment', {}, true),
  saveDeployment: (public_base_url: string) => request<DeploymentSettings>('/api/admin/deployment', { method: 'PUT', body: JSON.stringify({ public_base_url }) }, true),
  printPoint: (id:string) => request<PrintPointEntry>(`/api/print-points/${encodeURIComponent(id)}/entry`),
  checkoutSessions: (id:string) => request<{sessions:CheckoutSession[]}>(`/api/orders/${encodeURIComponent(id)}/checkout-sessions`),
  createCheckout: (id:string,ttl_minutes:number) => post<CheckoutSession>(`/api/orders/${encodeURIComponent(id)}/checkout-sessions`,{ttl_minutes}),
  revokeCheckout: (id:string,sessionId:string) => post<unknown>(`/api/orders/${encodeURIComponent(id)}/checkout-sessions/${encodeURIComponent(sessionId)}/revoke`,{}),
  refund: (id:string,reason:string,idempotency_key:string) => post<RefundRecord>(`/api/admin/orders/${encodeURIComponent(id)}/refund-simulated`,{reason,idempotency_key},true),
  refunds: (params:Record<string,string|number>={}) => request<{refunds:RefundRecord[];page:number;pages:number;total:number}>(query('/api/admin/refunds',params),{},true),
  settings: () => request<Policy>('/api/settings'),
  filePolicy: () => request<FilePolicy>('/api/file-policy'),
  adminSettings: () => request<Policy>('/api/admin/settings', {}, true),
  saveSettings: (body: {quote_minutes: number; unpaid_minutes: number; held_hours: number}) => request<Policy>('/api/admin/settings', {method:'PUT', body:JSON.stringify(body)}, true),
  pricing: () => request<Pricing>('/api/pricing'),
  savePricing: (body: {simplex_cents: number; duplex_cents: number}) => request<Pricing>('/api/admin/pricing', {method:'PUT', body:JSON.stringify(body)}, true),
  saveDevice: (id: string, body: {name: string; location: string; paused: boolean}) => request<Device>(`/api/admin/devices/${encodeURIComponent(id)}`, {method:'PUT', body:JSON.stringify(body)}, true),
  tickets: (params: Record<string,string|number> = {}, admin=false) => request<TicketPage>(query(admin?'/api/admin/tickets':'/api/tickets',params), {}, admin),
  createTicket: (id: string, category: string, description: string) => post<Ticket>(`/api/orders/${encodeURIComponent(id)}/tickets`, {category,description}),
  resolveTicket: (id: string, status: string, resolution: string) => post<Ticket>(`/api/admin/tickets/${encodeURIComponent(id)}/resolve`, {status,resolution},true),
  reprint: (id: string, reason: string, idempotency_key: string, device_id?: string) => post<PrintOrder>(`/api/admin/orders/${encodeURIComponent(id)}/reprint`, {reason,idempotency_key,device_id},true),
  file: (id: string) => request<UploadedFile>(`/api/files/${encodeURIComponent(id)}`),
  guestSession: () => post<{guest_id: string; recovery_code: string | null; created: boolean}>('/api/guest/session'),
  guestRecover: (recovery_code: string) => post<{guest_id: string; recovered: boolean}>('/api/guest/recover', {recovery_code}),
  guestRotate: () => post<{guest_id: string; recovery_code: string}>('/api/guest/recovery/rotate'),
  devices: () => request<{ devices: Device[] }>('/api/devices'),
  upload: (file: File) => {
    const form = new FormData();
    form.set('file', file);
    return request<UploadedFile>('/api/files', { method: 'POST', body: form });
  },
  quote: (body: { file_id: string; pages: string; copies: number; duplex: boolean }) => post<Quote>('/api/quotes', body),
  createOrder: (body: { quote_id: string; device_id: string; mode: string; release_mode: string; payment_provider?: PaymentProvider; trial_request?: boolean }) => post<PrintOrder>('/api/orders', body),
  orders: (params: Record<string, string | number> = {}) => request<OrderPage>(query('/api/orders', params)),
  order: (id: string) => request<PrintOrder>(`/api/orders/${encodeURIComponent(id)}`),
  pay: (id: string) => post<PrintOrder>(`/api/orders/${encodeURIComponent(id)}/pay-simulated`),
  release: (id: string) => post<PrintOrder>(`/api/orders/${encodeURIComponent(id)}/release`),
  cancel: (id: string) => post<PrintOrder>(`/api/orders/${encodeURIComponent(id)}/cancel`),
  overview: (params: Record<string,string|number> = {}) => request<AdminOverview>(query('/api/admin/overview',params), {}, true),
  adminOrders: (params: Record<string, string | number> = {}) => request<OrderPage>(query('/api/admin/orders', params), {}, true),
  adminOrder: (id: string) => request<PrintOrder>(`/api/admin/orders/${encodeURIComponent(id)}`, {}, true),
  events: () => request<{ events: OrderEvent[] }>('/api/admin/events', {}, true),
  pauseDevice: (id: string, paused: boolean) => post<Device>(`/api/admin/devices/${encodeURIComponent(id)}/pause`, { paused }, true),
  resolve: (id: string, outcome: 'completed' | 'failed', reason: string) => post<PrintOrder>(`/api/admin/orders/${encodeURIComponent(id)}/resolve`, { outcome, reason }, true),
};

export async function downloadAdmin(path: string, name: string) {
  const response=await connectedFetch(path, {headers:{Authorization:`Bearer ${adminToken}`}},90000);
  if(!response.ok) { let message='下载失败，请稍后重试。'; try { const body=await response.json(); if(typeof body.detail==='string') message=body.detail; } catch {} throw new Error(message); }
  const url=URL.createObjectURL(await response.blob()); const link=document.createElement('a'); link.href=url; link.download=name; link.click(); setTimeout(()=>URL.revokeObjectURL(url),1000);
}
