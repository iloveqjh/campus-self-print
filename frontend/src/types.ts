export interface Device {
  id: string;
  name: string;
  location: string;
  printer_name: string;
  mode: 'simulator' | 'windows';
  status: string;
  paused: boolean;
  online: boolean;
  last_seen?: string;
  queue_count?: number;
  opening_hours?: string;
  contact?: string;
  note?: string;
}

export interface UploadedFile {
  id: string;
  name: string;
  page_count: number;
  size_bytes: number;
  sha256: string;
  preview_url: string;
  converted_to_pdf?: boolean;
  expires_at?: string;
}

export interface FilePolicy {
  unattached_hours: number;
  terminal_days: number;
  upload_extensions?: string[];
  office_conversion_available?: boolean;
  max_upload_bytes?: number;
}

export interface Quote {
  id: string;
  final_file_id: string;
  preview_url: string;
  page_count: number;
  source_page_count: number;
  faces: number;
  sheets: number;
  amount_cents: number;
  unit_face_cents: number;
  sha256: string;
  copies: number;
  duplex: boolean;
  pages: string;
  expires_at: string;
  pricing_mode: 'demo';
}

export interface OrderEvent {
  id?: string | number;
  order_id?: string;
  kind?: string;
  type?: string;
  message?: string;
  detail?: unknown;
  created_at: string;
}

export interface PrintOrder {
  id: string;
  number: string;
  file_name: string;
  pages?: string;
  page_count: number;
  copies: number;
  duplex: boolean;
  faces: number;
  sheets: number;
  amount_cents: number;
  mode: 'onsite' | 'remote';
  release_mode: 'immediate' | 'on_arrival';
  payment_status: string;
  payment_provider?: PaymentProvider;
  print_status: string;
  device_id: string;
  device_name: string;
  created_at: string;
  preview_url: string;
  simulation: boolean;
  events?: OrderEvent[];
  expires_at?: string;
  payment_expires_at?: string;
  hold_expires_at?: string;
  pickup_code?: string;
  reprint_of?: string;
  tasks?: PrintTask[];
  tickets?: Ticket[];
  refunds?: RefundRecord[];
  parent_order_id?: string;
  reprint_reason?: string;
  charged_amount_cents?: number;
  nominal_amount_cents?: number;
}

export type PaymentProvider = 'simulated' | 'trial' | 'wechat_native' | 'wechat_mini';

export interface PhysicalTrial {
  enabled: boolean;
  available: boolean;
  free_print_available?: boolean;
  paid_print_required?: boolean;
  approval_required?: boolean;
  wechat_only?: boolean;
  browser_allowed?: boolean;
  browser_block_reason?: string | null;
  daily_limit_used?: boolean;
  daily_limit?: 1;
  max_auto_sheets?: 1;
  device_id: string | null;
  device_name: string | null;
  reason: string | null;
  online?: boolean;
  paused?: boolean;
  physical_ready?: boolean;
  reason_code?: string;
  real_payment_available?: boolean;
  max_pages: number;
  max_copies: number;
  amount_cents: 0;
}

export interface DeploymentSettings {
  public_base_url: string;
  effective_base_url: string;
  address_source: 'configured' | 'lan' | 'none';
}

export interface PrintTask { id: string; status: string; created_at: string; reason?: string; attempt?: number; kind?: string; }
export interface OrderPage { orders: PrintOrder[]; page: number; page_size: number; total: number; pages: number; stats?: Record<string, number>; }
export interface Ticket {
  id: string;
  order_id: string;
  order_number?: string;
  file_name?: string;
  device_name?: string;
  device_location?: string;
  category: string;
  description: string;
  status: string;
  created_at: string;
  updated_at?: string;
  resolution?: string;
  events?: OrderEvent[];
}
export interface TicketPage { tickets: Ticket[]; total: number; page: number; page_size: number; pages: number; }
export interface Policy { unpaid_minutes: number; held_hours: number; file_retention_days: number; quote_minutes: number; contact: string; service_hours: string; [key: string]: string | number | boolean; }
export interface Pricing { simplex_cents: number; duplex_cents: number; mode: string; basis: string; }
export interface CheckoutSession { session_id: string; id?: string; status?: string; session_status?: string; created_at?: string; expires_at: string; payment_mode?: string; token?: string; checkout_path?: string; checkout_url?: string | null; }
export interface CheckoutSnapshot { order_number: string; device_name: string; amount_cents: number; currency: string; payment_status: string; order_status: string; session_status: string; expires_at: string; simulation: boolean; real_payment_available: boolean; }
export interface PrintPointEntry { device: {id:string;name:string;location:string;online:boolean;paused:boolean;accepting:boolean;capabilities:Record<string,unknown>;physical_trial_available?:boolean;physical_trial_enabled?:boolean;real_payment_available?:boolean};entry_path:string;entry_url:string|null;available:boolean;unavailable_reason:string|null; }
export interface PaymentCapabilities {mode:string;real_money_enabled:boolean;channels:{id:string;label:string;available:boolean;stage:string;reason?:string}[];}
export interface NativeCapabilities {
  available: boolean;
  reason?: string;
}

export interface NativePayment {
  order_id: string;
  status: 'unstarted' | 'creating' | 'pending' | 'unknown' | 'paid' | 'closed' | 'review';
  amount_cents: number;
  currency: 'CNY';
  code_url: string | null;
  expires_at: string | null;
  updated_at: string | null;
  order_status: string;
  payment_status: string;
  live_enabled: boolean;
}
export interface RefundRecord {id:string;order_id:string;order_number?:string;amount_cents:number;status:string;reason:string;source:string;created_at:string;}

export interface AdminOverview {
  stats: Record<string, number | string>;
  devices: Device[];
  recent_orders: PrintOrder[];
}

export const printLabels: Record<string, string> = {
  awaiting_payment: '待付款',
  awaiting_trial_approval: '等待现场审核',
  held: '等待到场释放',
  queued: '排队中',
  leased: '设备已领取',
  running: '设备处理中',
  submitted: '已提交打印机 · 待确认',
  simulated: '模拟执行完成',
  failed: '执行异常',
  needs_confirmation: '需要人工确认',
  completed: '已确认完成',
  cancelled: '已取消',
  expired: '已过期',
};

export function money(cents: number): string {
  return ((cents || 0) / 100).toFixed(2);
}

export function dateTime(value: string | undefined): string {
  if (!value) return '—';
  const date = new Date(value.endsWith('Z') || /[+-]\d\d:\d\d$/.test(value) ? value : `${value}Z`);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString('zh-CN', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false });
}

export function isTerminal(status: string): boolean {
  return ['simulated', 'completed', 'failed', 'cancelled', 'expired'].includes(status);
}

export function isWechatPayment(provider?: PaymentProvider): boolean {
  return provider === 'wechat_native' || provider === 'wechat_mini';
}

export function paymentLabel(status: string, provider?: PaymentProvider): string {
  if (status === 'unpaid') return isWechatPayment(provider) ? '等待微信付款' : '未模拟付款';
  return ({ not_required: '无需付款', closed: '付款已关闭', simulated_paid: '已模拟付款 · 无真实扣款', simulated_refunded: '已模拟退款 · 无真实资金', wechat_paid: '微信付款已确认', wechat_review: '微信交易待核对', wechat_closed: '微信关单已确认', wechat_refunded: '微信已退款' } as Record<string, string>)[status] || status;
}

export function orderPrintLabel(order: Pick<PrintOrder, 'print_status' | 'payment_provider'>): string {
  if (order.print_status === 'awaiting_payment' && !isWechatPayment(order.payment_provider)) return '待模拟付款';
  if (order.print_status === 'submitted' && order.payment_provider === 'trial') return '已提交打印机';
  return printLabels[order.print_status] || order.print_status;
}
