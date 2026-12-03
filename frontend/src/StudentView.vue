<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue';
import { ArrowRight, FileText, History, Image, LoaderCircle, MapPin, Minus, Plus, RefreshCw, Search, Upload, X } from '@lucide/vue';
import PdfPreview from './PdfPreview.vue';
import RemoteCheckout from './RemoteCheckout.vue';
import NativeCheckout from './NativeCheckout.vue';
import GuestAccess from './GuestAccess.vue';
import PaginationBar from './PaginationBar.vue';
import SupportTickets from './SupportTickets.vue';
import { api, ApiError } from './api';
import { connection } from './connectivity';
import { ensureGuest, guestAccess } from './guestAccess';
import { useDialog } from './useDialog';
import { dateTime, isWechatPayment, money, orderPrintLabel, paymentLabel, printLabels, type Device, type FilePolicy, type PaymentProvider, type PhysicalTrial, type PrintOrder, type Quote, type UploadedFile } from './types';

const props = defineProps<{ scanDeviceId: string }>();
const tab = ref<'print' | 'orders' | 'support'>('print');
const devices = ref<Device[]>([]);
const selectedDeviceId = ref(props.scanDeviceId);
const physical = ref<PhysicalTrial>();
const nativeReady = ref(false);
const mode = ref<'onsite' | 'remote'>(props.scanDeviceId ? 'onsite' : 'remote');
const releaseMode = ref<'immediate' | 'on_arrival'>('immediate');
const filePolicy = ref<FilePolicy>();
const policyLoading = ref(true);
const fileInput = ref<HTMLInputElement>();
const photoInput = ref<HTMLInputElement>();
const uploaded = ref<UploadedFile>();
const quote = ref<Quote>();
const pages = ref('');
const copies = ref(1);
const duplex = ref(false);
const dragOver = ref(false);
const busy = ref<'upload' | 'preview' | 'order' | 'order-action' | ''>('');
const notice = ref('');
const pageError = ref('');
const uploadError = ref('');
const jobError = ref('');
const orderError = ref('');
const loading = ref(true);
const previewHeading = ref<HTMLElement>();
const selectedOrder = ref<PrintOrder>();
const orders = ref<PrintOrder[]>([]);
const orderPage = ref(1);
const orderPages = ref(1);
const orderTotal = ref(0);
const orderQuery = ref('');
const orderStatus = ref('');
const now = ref(Date.now());
let restoring = true;
let revealConfirmedPreview = false;
let refreshInProgress = false;
let refreshRequested = false;
let clock: ReturnType<typeof setInterval>;
let poller: ReturnType<typeof setInterval>;
let noticeTimer: ReturnType<typeof setTimeout>;

const images = new Set(['.jpg', '.jpeg', '.png', '.webp', '.bmp', '.tif', '.tiff']);
const formatGroups = [
  { label: 'PDF', extensions: ['.pdf'] },
  { label: 'Word', extensions: ['.doc', '.docx', '.odt'] },
  { label: '图片', extensions: [...images] },
  { label: '表格', extensions: ['.xlsx', '.ods'] },
  { label: '演示文稿', extensions: ['.pptx', '.odp'] },
  { label: '文本', extensions: ['.txt'] },
];
const uploadExtensions = computed(() => filePolicy.value?.upload_extensions ?? []);
const photoAllowed = computed(() => uploadExtensions.value.some(extension => images.has(extension)));
const formatSummary = computed(() => {
  const labels = formatGroups.filter(group => group.extensions.some(extension => uploadExtensions.value.includes(extension)))
    .map(group => group.label);
  return labels.slice(0, 3).join('、') + (labels.length > 3 ? '等' : '');
});
const maxUploadBytes = computed(() => filePolicy.value?.max_upload_bytes ?? 30 * 1024 * 1024);
const maxUploadMb = computed(() => maxUploadBytes.value / (1024 * 1024));
const fileFormats = computed(() => uploadExtensions.value.map(extension => extension.slice(1).toUpperCase()).join('、'));
const siteHasPhysicalService = computed(() => physical.value
  ? !!(physical.value.paid_print_required || physical.value.enabled)
  : devices.value.some(device => device.mode === 'windows'));
const destinations = computed(() => devices.value.filter(device => siteHasPhysicalService.value
  ? device.id === physical.value?.device_id : device.mode === 'simulator'));
const selectedDevice = computed(() => destinations.value.find(device => device.id === selectedDeviceId.value));
const pointLocation = computed(() => {
  const device = selectedDevice.value;
  const location = device?.location?.trim();
  return location && location !== device?.name && location !== '现场位置待配置' ? location : '';
});
const isPhysical = computed(() => selectedDevice.value?.mode === 'windows');
const isDesignatedPoint = computed(() => isPhysical.value && selectedDeviceId.value === physical.value?.device_id);
const freeReady = computed(() => isDesignatedPoint.value && physical.value?.free_print_available === true);
const paidReady = computed(() => isDesignatedPoint.value && !!physical.value?.real_payment_available && nativeReady.value);
const provider = computed<PaymentProvider>(() => !isPhysical.value ? 'simulated' : physical.value?.paid_print_required ? 'wechat_native' : 'trial');
const available = computed(() => {
  const device = selectedDevice.value;
  if (!device || device.paused || !device.online) return false;
  if (isPhysical.value) return freeReady.value || paidReady.value;
  return !siteHasPhysicalService.value;
});
const pointStatus = computed(() => {
  if (!selectedDevice.value) {
    if (loading.value) return '正在读取打印点…';
    if (props.scanDeviceId) return '找不到此打印点，请重新扫描现场二维码。';
    return '当前没有可用打印点。';
  }
  if (selectedDevice.value.paused) return '打印点暂停接单';
  if (!selectedDevice.value.online) return '打印点离线';
  if (!isPhysical.value) return '模拟打印，不会出纸';
  if (available.value) return '可以打印';
  return physical.value?.available && isDesignatedPoint.value ? '支付暂不可用' : '打印点暂不可用';
});
const canPickFile = computed(() => !!filePolicy.value && !policyLoading.value && !!selectedDevice.value && !busy.value);
const quoteExpired = computed(() => !!quote.value && Date.parse(quote.value.expires_at) <= now.value);
const validCopies = computed(() => Number.isInteger(copies.value) && copies.value >= 1 && copies.value <= 100);
const canCreateOrder = computed(() => !!quote.value && !quoteExpired.value && available.value && !busy.value && connection.state === 'online');
const actionLabel = computed(() => provider.value === 'trial' ? '提交打印' : provider.value === 'wechat_native' ? '继续微信支付' : '提交模拟订单');
const readyQuote = computed(() => quoteExpired.value ? undefined : quote.value);

const draftKey = () => 'campus-print-draft-' + guestAccess.guest_id;

function reportNotice(message: string) {
  notice.value = message;
  clearTimeout(noticeTimer);
  noticeTimer = setTimeout(() => { notice.value = ''; }, 4500);
}

function closeOrder() {
  selectedOrder.value = undefined;
  orderError.value = '';
}

useDialog(computed(() => !!selectedOrder.value), closeOrder);
watch([pages, copies, duplex], () => {
  if (!restoring) {
    quote.value = undefined;
    jobError.value = '';
  }
}, { flush: 'sync' });
watch(mode, value => { if (value === 'onsite') releaseMode.value = 'immediate'; });
watch(selectedDeviceId, () => { jobError.value = ''; });
watch([uploaded, quote, pages, copies, duplex, selectedDeviceId, mode, releaseMode], () => {
  if (restoring || !guestAccess.ready) return;
  try {
    localStorage.setItem(draftKey(), JSON.stringify({
      uploaded: uploaded.value, quote: quote.value, pages: pages.value, copies: copies.value, duplex: duplex.value,
      device: selectedDeviceId.value, mode: mode.value, releaseMode: releaseMode.value,
    }));
  } catch {
    reportNotice('无法保存草稿，请保持页面打开。');
  }
});

async function restoreDraft() {
  restoring = true;
  try {
    const raw = localStorage.getItem(draftKey());
    if (!raw) return;
    const draft = JSON.parse(raw);
    if (!props.scanDeviceId && typeof draft.device === 'string') {
      selectedDeviceId.value = draft.device;
      mode.value = draft.mode === 'onsite' ? 'onsite' : 'remote';
      releaseMode.value = draft.releaseMode === 'on_arrival' ? 'on_arrival' : 'immediate';
    }
    if (!draft.uploaded?.id) return;
    uploaded.value = await api.file(draft.uploaded.id);
    pages.value = typeof draft.pages === 'string' ? draft.pages : '';
    copies.value = Number.isInteger(draft.copies) && draft.copies >= 1 && draft.copies <= 100 ? draft.copies : 1;
    duplex.value = !!draft.duplex;
    if (draft.quote && Date.parse(draft.quote.expires_at) > Date.now()) quote.value = draft.quote;
  } catch (cause) {
    if (cause instanceof ApiError && [404, 410].includes(cause.status)) {
      localStorage.removeItem(draftKey());
      reportNotice('上次上传的文件已过期，请重新选择文件。');
    } else {
      reportNotice('暂时无法恢复上次的打印文件。');
    }
  } finally {
    await nextTick();
    restoring = false;
  }
}

async function refresh(silent = false) {
  if (refreshInProgress) {
    refreshRequested = true;
    return;
  }
  refreshInProgress = true;
  if (!silent) {
    loading.value = true;
    pageError.value = '';
  }
  try {
    await ensureGuest();
    const query = { page: orderPage.value, page_size: 10, q: orderQuery.value.trim(), status: orderStatus.value };
    const [pointResult, physicalResult, nativeResult, orderResult] = await Promise.allSettled([
      api.devices(), api.physicalTrial(), api.nativeCapabilities(),
      tab.value === 'orders' ? api.orders(query) : Promise.resolve(undefined),
    ]);
    if (physicalResult.status === 'fulfilled') physical.value = physicalResult.value;
    if (nativeResult.status === 'fulfilled') nativeReady.value = nativeResult.value.available;
    if (pointResult.status === 'fulfilled') {
      devices.value = pointResult.value.devices;
      if (!props.scanDeviceId && !destinations.value.some(device => device.id === selectedDeviceId.value)) {
        selectedDeviceId.value = destinations.value[0]?.id || '';
      }
    } else if (!silent) {
      pageError.value = pointResult.reason.message;
    }
    if (orderResult.status === 'fulfilled' && orderResult.value && query.page === orderPage.value &&
        query.q === orderQuery.value.trim() && query.status === orderStatus.value) {
      orders.value = orderResult.value.orders;
      orderTotal.value = orderResult.value.total;
      orderPages.value = orderResult.value.pages;
    } else if (orderResult.status === 'rejected' && !silent) {
      pageError.value = orderResult.reason.message;
    }
    if (selectedOrder.value && busy.value !== 'order-action') {
      const id = selectedOrder.value.id;
      try {
        const order = await api.order(id);
        if (selectedOrder.value?.id === id) selectedOrder.value = order;
      } catch (cause) {
        if (!silent) orderError.value = (cause as Error).message;
      }
    }
  } catch (cause) {
    if (!silent) pageError.value = (cause as Error).message;
  } finally {
    loading.value = false;
    refreshInProgress = false;
    if (refreshRequested) {
      refreshRequested = false;
      void refresh(true);
    }
  }
}

function goTo(target: typeof tab.value) {
  tab.value = target;
  pageError.value = '';
  if (target === 'orders') void refresh();
}

function filterOrders() {
  orderPage.value = 1;
  void refresh();
}

function resetFile() {
  uploaded.value = undefined;
  quote.value = undefined;
  pages.value = '';
  copies.value = 1;
  duplex.value = false;
  uploadError.value = '';
  jobError.value = '';
}

async function recovered() {
  restoring = true;
  resetFile();
  closeOrder();
  orders.value = [];
  orderPage.value = 1;
  tab.value = 'orders';
  await restoreDraft();
  await refresh();
  reportNotice('已恢复访客订单。');
}

function selectUpload(event: Event) {
  const input = event.currentTarget as HTMLInputElement;
  const file = input.files?.[0];
  input.value = '';
  void upload(file);
}

async function upload(file?: File) {
  if (!file || !canPickFile.value) return;
  uploadError.value = '';
  const extension = file.name.match(/\.[^.]+$/)?.[0].toLowerCase() ?? '';
  if (!uploadExtensions.value.includes(extension)) {
    uploadError.value = filePolicy.value?.office_conversion_available === false && /\.(?:docx?|xlsx|pptx|odt|ods|odp|txt)$/.test(extension)
      ? '打印点暂时无法转换此文件，请先导出为 PDF 再上传。'
      : '此格式暂不支持，请查看可用格式或导出为 PDF。';
    return;
  }
  if (file.size > maxUploadBytes.value) {
    uploadError.value = '单个文件不能超过 ' + maxUploadMb.value + ' MB，请拆分后上传。';
    return;
  }
  busy.value = 'upload';
  try {
    await ensureGuest();
    const result = await api.upload(file);
    resetFile();
    uploaded.value = result;
  } catch (cause) {
    uploadError.value = (cause as Error).message;
  } finally {
    busy.value = '';
  }
}

function drop(event: DragEvent) {
  dragOver.value = false;
  void upload(event.dataTransfer?.files[0]);
}

function changeCopies(delta: number) {
  if (busy.value) return;
  copies.value = Number.isInteger(copies.value) ? Math.min(100, Math.max(1, copies.value + delta)) : 1;
}

async function calculate() {
  if (!uploaded.value || busy.value || !validCopies.value) return;
  busy.value = 'preview';
  jobError.value = '';
  try {
    const result = await api.quote({ file_id: uploaded.value.id, pages: pages.value.trim() || 'all', copies: copies.value, duplex: duplex.value });
    revealConfirmedPreview = true;
    quote.value = result;
    now.value = Date.now();
    await nextTick();
    previewHeading.value?.focus({ preventScroll: true });
  } catch (cause) {
    jobError.value = (cause as Error).message;
  } finally {
    busy.value = '';
  }
}

function showConfirmedPreview() {
  if (!revealConfirmedPreview || !readyQuote.value) return;
  revealConfirmedPreview = false;
  if (window.matchMedia('(max-width: 799px)').matches) previewHeading.value?.scrollIntoView({ block: 'start' });
}

async function submit() {
  now.value = Date.now();
  if (!canCreateOrder.value || !quote.value || !selectedDevice.value) return;
  const paymentProvider = provider.value;
  busy.value = 'order';
  jobError.value = '';
  try {
    const order = await api.createOrder({
      quote_id: quote.value.id, device_id: selectedDevice.value.id, payment_provider: paymentProvider,
      mode: paymentProvider === 'trial' ? 'onsite' : mode.value,
      release_mode: paymentProvider === 'trial' ? 'immediate' : releaseMode.value,
    });
    orderError.value = '';
    selectedOrder.value = order;
    tab.value = 'orders';
    resetFile();
    orderPage.value = 1;
    void refresh(true);
  } catch (cause) {
    jobError.value = (cause as Error).message;
    if (cause instanceof ApiError && cause.status === 409) void refresh(true);
  } finally {
    busy.value = '';
  }
}

async function openOrder(order: PrintOrder) {
  orderError.value = '';
  selectedOrder.value = order;
  try {
    const latest = await api.order(order.id);
    if (selectedOrder.value?.id === order.id) selectedOrder.value = latest;
  } catch (cause) {
    if (selectedOrder.value?.id === order.id) orderError.value = (cause as Error).message;
  }
}

async function orderAction(action: 'pay' | 'release' | 'cancel') {
  if (!selectedOrder.value || busy.value) return;
  const id = selectedOrder.value.id;
  busy.value = 'order-action';
  orderError.value = '';
  try {
    const order = await api[action](id);
    if (selectedOrder.value?.id === id) selectedOrder.value = order;
    void refresh(true);
  } catch (cause) {
    if (selectedOrder.value?.id === id) orderError.value = (cause as Error).message;
  } finally {
    busy.value = '';
  }
}

function orderNote(order: PrintOrder) {
  const notes: Record<string, string> = {
    awaiting_trial_approval: '这是以前提交的申请，仍由管理员处理。',
    submitted: '请到打印机查看是否出纸。',
    needs_confirmation: '请联系现场管理员核实出纸情况。',
    failed: '请联系现场管理员检查打印机。',
    simulated: '模拟打印已完成，没有实际出纸。',
    expired: isWechatPayment(order.payment_provider) ? '订单已过期。如已付款，请联系现场管理员。' : '订单已过期，可重新提交。',
  };
  return notes[order.print_status] || '';
}

async function loadFilePolicy() {
  policyLoading.value = true;
  try {
    filePolicy.value = await api.filePolicy();
  } catch {
    filePolicy.value = undefined;
  } finally {
    policyLoading.value = false;
  }
}

async function reconnect() {
  if (!filePolicy.value) void loadFilePolicy();
  try {
    await ensureGuest();
    if (!uploaded.value) await restoreDraft();
  } catch (cause) {
    pageError.value = (cause as Error).message;
  }
  void refresh();
}

async function initialize() {
  void loadFilePolicy();
  try {
    await ensureGuest();
    await restoreDraft();
  } catch (cause) {
    pageError.value = (cause as Error).message;
    restoring = false;
  }
  await refresh();
}

onMounted(() => {
  poller = setInterval(() => {
    if (!document.hidden && !busy.value) void refresh(true);
  }, 5000);
  clock = setInterval(() => { now.value = Date.now(); }, 1000);
  window.addEventListener('campus-reconnect', reconnect);
  void initialize();
});
onBeforeUnmount(() => {
  clearInterval(poller);
  clearInterval(clock);
  clearTimeout(noticeTimer);
  window.removeEventListener('campus-reconnect', reconnect);
});
</script>

<template>
  <main class="print-page" :class="{ 'document-workspace': tab === 'print' && uploaded }">
    <div class="page-top">
      <h1>{{ tab === 'print' ? '打印文件' : tab === 'orders' ? '我的订单' : '打印帮助' }}</h1>
      <nav aria-label="打印服务">
        <button v-if="tab !== 'print'" type="button" class="text-button" @click="goTo('print')">返回打印</button>
        <button v-if="tab !== 'orders'" type="button" class="orders-link" @click="goTo('orders')"><History :size="16" aria-hidden="true" />我的订单</button>
      </nav>
    </div>

    <p v-if="pageError" class="page-feedback alert error-alert" role="alert">{{ pageError }}</p>
    <p v-if="notice" class="page-feedback" role="status">{{ notice }}</p>

    <section v-if="tab === 'print'" class="print-form" :class="{ 'has-file': uploaded && selectedDevice }" aria-label="打印文件" :aria-busy="!!busy">
      <div class="print-destination">
        <span class="point-icon" aria-hidden="true"><MapPin :size="20" /></span>
        <div v-if="!scanDeviceId && destinations.length > 1" class="print-field destination-field">
          <label for="device">打印点</label>
          <select id="device" v-model="selectedDeviceId" :disabled="!!busy">
            <option v-for="device in destinations" :key="device.id" :value="device.id">{{ device.name }}</option>
          </select>
        </div>
        <div v-else-if="selectedDevice" class="destination-name"><strong>{{ selectedDevice.name }}</strong><small v-if="pointLocation">{{ pointLocation }}</small></div>
        <p class="point-state" :class="{ 'point-ready': available && isPhysical, 'point-blocked': !available && !loading }" role="status"><span class="point-dot" aria-hidden="true" />{{ pointStatus }}</p>
        <button v-if="!available && !loading" type="button" class="text-button" @click="refresh()"><RefreshCw :size="15" />重试</button>
      </div>

      <div v-if="selectedDevice" class="print-editor">
        <div class="file-area" :class="{ 'file-dragging': dragOver, 'file-empty': !uploaded }" @dragover.prevent="dragOver = canPickFile" @dragleave.prevent="dragOver = false" @drop.prevent="drop">
          <!-- Keep the generic file picker separate from the photo picker for Android WeChat. -->
          <input ref="fileInput" type="file" class="visually-hidden" tabindex="-1" aria-label="选择打印文件" @change="selectUpload" />
          <input v-if="photoAllowed" ref="photoInput" type="file" accept="image/*" class="visually-hidden" tabindex="-1" aria-label="选择打印照片" @change="selectUpload" />
          <div v-if="uploaded" class="file-name selected-file">
            <span class="file-mark"><FileText :size="21" aria-hidden="true" /></span>
            <div><strong>{{ uploaded.name }}</strong><span>{{ uploaded.page_count }} 页</span></div>
          </div>
          <span v-else class="upload-mark" aria-hidden="true"><Upload :size="28" :stroke-width="1.6" /></span>
          <div class="file-buttons">
            <button type="button" :class="uploaded ? 'secondary-button' : 'primary-button'" :disabled="!canPickFile" @click="fileInput?.click()">
              <LoaderCircle v-if="busy === 'upload'" :size="18" class="spin" /><FileText v-else :size="18" />
              {{ busy === 'upload' ? '正在处理文件…' : uploaded ? '更换文件' : '选择文件' }}
            </button>
            <button v-if="photoAllowed" type="button" class="secondary-button" :disabled="!canPickFile" @click="photoInput?.click()"><Image :size="18" />选择照片</button>
          </div>
          <p v-if="policyLoading" class="field-hint" role="status">正在读取支持的格式…</p>
          <div v-else-if="!filePolicy" class="form-feedback alert error-alert" role="alert">
            <span>暂时无法读取文件格式。</span><button type="button" class="text-button" @click="loadFilePolicy">重新获取</button>
          </div>
          <details v-else-if="!uploaded || uploadError" class="format-list">
            <summary>{{ formatSummary }} · 最大 {{ maxUploadMb }} MB</summary>
            <p>{{ fileFormats }}</p>
            <p v-if="filePolicy.office_conversion_available === false">Word 等文档请先导出为 PDF。</p>
          </details>
          <p v-if="uploadError" class="form-feedback alert error-alert" role="alert">{{ uploadError }}</p>
        </div>
        <section v-if="uploaded" class="print-settings" aria-labelledby="settings-heading">
          <h2 id="settings-heading">打印设置</h2>
          <div class="print-fields">
            <label class="print-field page-field">页码
              <input id="page-range" v-model="pages" type="text" placeholder="全部页面" aria-describedby="pages-help" :disabled="!!busy" />
              <span id="pages-help" class="field-hint">例如 1-3,5，留空打印全部</span>
            </label>
            <fieldset class="print-field sides-field">
              <legend>单双面</legend>
              <div class="sides-control">
                <label><input v-model="duplex" type="radio" name="print-sides" :value="false" :disabled="!!busy" /><span>单面</span></label>
                <label><input v-model="duplex" type="radio" name="print-sides" :value="true" :disabled="!!busy" /><span>双面</span></label>
              </div>
            </fieldset>
            <div class="print-field copies-field">
              <label for="copies">份数</label>
              <div class="copies-control">
                <button type="button" aria-label="减少份数" :disabled="!!busy || copies <= 1" @click="changeCopies(-1)"><Minus :size="17" /></button>
                <input id="copies" v-model.number="copies" type="number" inputmode="numeric" min="1" max="100" :disabled="!!busy" />
                <button type="button" aria-label="增加份数" :disabled="!!busy || copies >= 100" @click="changeCopies(1)"><Plus :size="17" /></button>
              </div>
            </div>
          </div>
          <p v-if="!validCopies" class="form-feedback alert error-alert" role="alert">份数请输入 1–100 的整数。</p>
          <details v-if="provider !== 'trial' && !scanDeviceId && available" class="print-options">
            <summary>取件方式</summary>
            <label class="print-field">提交方式
              <select v-model="mode" :disabled="!!busy"><option value="onsite">现场</option><option value="remote">远程</option></select>
            </label>
            <label v-if="mode === 'remote'" class="print-field">打印时间
              <select v-model="releaseMode" :disabled="!!busy"><option value="immediate">付款后排队</option><option value="on_arrival">到场后手动释放</option></select>
            </label>
          </details>
        </section>
      </div>

      <template v-if="uploaded && selectedDevice">
        <section ref="previewHeading" class="review-pane" aria-label="打印预览" tabindex="-1">
          <PdfPreview :url="readyQuote?.preview_url || uploaded.preview_url" :name="uploaded.name" :final="!!readyQuote" :converted="uploaded.converted_to_pdf" compact @settled="showConfirmedPreview" />
        </section>
        <div class="print-action">
          <div v-if="readyQuote" class="print-totals">
            <strong>{{ readyQuote.page_count }} 页 × {{ readyQuote.copies }} 份 · {{ readyQuote.sheets }} 张纸</strong>
            <span v-if="provider === 'trial'">免费</span>
            <span v-else-if="available">{{ provider === 'simulated' ? '模拟 ¥' : '应付 ¥' }}{{ money(readyQuote.amount_cents) }}</span>
          </div>
          <p v-if="jobError" class="form-feedback alert error-alert" role="alert">{{ jobError }}</p>
          <p v-else-if="quoteExpired" class="form-feedback" role="status">预览已过期，请重新生成。</p>
          <button v-if="!readyQuote" type="button" class="primary-button full-width" :disabled="!!busy || !validCopies" @click="calculate">
            <LoaderCircle v-if="busy === 'preview'" :size="18" class="spin" />
            {{ busy === 'preview' ? '正在生成预览…' : quoteExpired ? '重新生成打印预览' : '生成打印预览' }}
            <ArrowRight v-if="busy !== 'preview'" :size="18" aria-hidden="true" />
          </button>
          <button v-else type="button" class="primary-button full-width" :disabled="!canCreateOrder" @click="submit">
            <LoaderCircle v-if="busy === 'order'" :size="18" class="spin" />
            {{ busy === 'order' ? '正在提交…' : actionLabel }}
            <ArrowRight v-if="busy !== 'order'" :size="18" aria-hidden="true" />
          </button>
          <p v-if="readyQuote && !available" class="form-feedback" role="status">{{ pointStatus }}。恢复接单后可继续提交。</p>
        </div>
      </template>
    </section>

    <template v-else-if="tab === 'orders'">
      <div class="order-tools">
        <GuestAccess @recovered="recovered" />
        <button type="button" class="text-button" :disabled="loading" @click="refresh()"><RefreshCw :size="15" />刷新</button>
        <button type="button" class="text-button" @click="goTo('support')">问题反馈</button>
      </div>
      <form class="order-search" @submit.prevent="filterOrders">
        <label class="search-field"><Search :size="16" /><input v-model="orderQuery" placeholder="搜索文件名或订单号" aria-label="搜索订单" /></label>
        <select v-model="orderStatus" aria-label="订单状态" @change="filterOrders">
          <option value="">全部状态</option><option v-for="(label, status) in printLabels" :key="status" :value="status">{{ label }}</option>
        </select>
        <button class="secondary-button">搜索</button>
      </form>
      <p v-if="loading" class="page-feedback" role="status">正在读取订单…</p>
      <p v-else-if="!orders.length" class="page-feedback">{{ orderQuery || orderStatus ? '没有符合条件的订单。' : '还没有打印订单。' }}</p>
      <div v-else class="order-list">
        <button v-for="order in orders" :key="order.id" type="button" class="order-card print-order-row" @click="openOrder(order)">
          <div class="order-card-main"><strong>{{ order.file_name }}</strong><span>{{ order.device_name }} · {{ dateTime(order.created_at) }}</span><small>{{ order.page_count }} 页 · {{ order.copies }} 份 · {{ order.duplex ? '双面' : '单面' }}</small></div>
          <span class="status-pill" :class="order.print_status">{{ orderPrintLabel(order) }}</span>
        </button>
      </div>
      <PaginationBar :page="orderPage" :pages="orderPages" :total="orderTotal" @change="orderPage = $event; refresh()" />
    </template>

    <section v-else class="panel student-support-panel"><SupportTickets /></section>

    <Teleport to="body">
      <div v-if="selectedOrder" class="modal-backdrop" @click.self="closeOrder">
        <section class="order-modal" role="dialog" aria-modal="true" aria-labelledby="order-title">
          <header class="modal-header">
            <h2 id="order-title">订单详情</h2>
            <button type="button" class="icon-button" aria-label="关闭订单详情" @click="closeOrder"><X :size="22" /></button>
          </header>
          <div class="modal-body order-body">
            <p v-if="orderError" class="alert error-alert" role="alert">{{ orderError }}</p>
            <div class="job-state" :class="{ 'job-attention': ['failed', 'needs_confirmation'].includes(selectedOrder.print_status) }" role="status">
              <strong>{{ orderPrintLabel(selectedOrder) }}</strong>
              <p v-if="orderNote(selectedOrder)">{{ orderNote(selectedOrder) }}</p>
            </div>
            <div class="file-name"><FileText :size="22" /><div><strong>{{ selectedOrder.file_name }}</strong><span>{{ selectedOrder.number }}</span></div></div>
            <dl class="summary-details">
              <div><dt>打印点</dt><dd>{{ selectedOrder.device_name }}</dd></div>
              <div><dt>参数</dt><dd>{{ selectedOrder.page_count }} 页 × {{ selectedOrder.copies }} 份 · {{ selectedOrder.duplex ? '双面' : '单面' }}</dd></div>
              <div v-if="selectedOrder.payment_provider !== 'trial'"><dt>付款</dt><dd>¥{{ money(selectedOrder.amount_cents) }} · {{ paymentLabel(selectedOrder.payment_status, selectedOrder.payment_provider) }}</dd></div>
              <div v-if="selectedOrder.hold_expires_at && selectedOrder.print_status === 'held'"><dt>到场释放截止</dt><dd>{{ dateTime(selectedOrder.hold_expires_at) }}</dd></div>
            </dl>
            <NativeCheckout v-if="selectedOrder.payment_provider === 'wechat_native'" :key="selectedOrder.id" :order-id="selectedOrder.id" :ready="nativeReady" @refresh="refresh(true)" />
            <RemoteCheckout v-else-if="selectedOrder.payment_provider !== 'trial'" :key="selectedOrder.id" :order-id="selectedOrder.id" :payment-status="selectedOrder.payment_status" :order-status="selectedOrder.print_status" @refresh="refresh(true)" />
            <details v-if="selectedOrder.events?.length" class="order-history">
              <summary>打印记录</summary>
              <div v-for="(event, index) in selectedOrder.events" :key="event.id || index" class="timeline-entry">
                <i /><div><strong>{{ event.message || event.kind || event.type || '状态已更新' }}</strong><time>{{ dateTime(event.created_at) }}</time></div>
              </div>
            </details>
            <details class="order-history">
              <summary>打印遇到问题</summary>
              <SupportTickets :order-id="selectedOrder.id" @changed="refresh(true)" />
            </details>
          </div>
          <footer class="modal-actions">
            <button v-if="['awaiting_payment', 'held', 'awaiting_trial_approval'].includes(selectedOrder.print_status) && !isWechatPayment(selectedOrder.payment_provider)" type="button" class="secondary-button" :disabled="!!busy" @click="orderAction('cancel')">取消订单</button>
            <button v-if="selectedOrder.print_status === 'awaiting_payment' && selectedOrder.payment_provider === 'simulated'" type="button" class="primary-button" :disabled="!!busy" @click="orderAction('pay')">模拟付款</button>
            <button v-else-if="selectedOrder.print_status === 'held'" type="button" class="primary-button" :disabled="!!busy" @click="orderAction('release')">到场释放</button>
            <button v-else type="button" class="secondary-button" :disabled="loading || !!busy" @click="refresh()"><RefreshCw :size="16" />刷新状态</button>
          </footer>
        </section>
      </div>
    </Teleport>
  </main>
</template>

<style scoped>
.print-page {
  max-width: 624px;
  width: calc(100% - 40px);
  margin: clamp(23px, 4vw, 42px) auto 38px;
}
.document-workspace { max-width: 980px; }
.page-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  margin-bottom: 18px;
}
.page-top h1 { font-size: clamp(26px, 3.2vw, 34px); line-height: 1.28; font-weight: 700; letter-spacing: -.025em; }
.page-top nav { display: flex; gap: 8px; }
.orders-link {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  min-height: 44px;
  padding: 0 12px;
  color: var(--primary);
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 9px;
  font-size: 14px;
  white-space: nowrap;
}
.orders-link:hover { background: var(--soft); }
.page-top .text-button, .order-tools .text-button, .print-destination .text-button { min-height: 44px; font-size: 14px; }
.page-feedback { margin: 10px 0; font-size: 14px; }
.print-form { display: grid; gap: 14px; }
.print-destination {
  display: flex;
  flex-wrap: wrap;
  gap: 7px 12px;
  align-items: center;
  min-height: 62px;
  padding: 10px 14px;
  border: 1px solid var(--line);
  border-radius: 12px;
  background: var(--surface);
}
.point-icon { display: grid; place-items: center; width: 36px; height: 36px; border-radius: 8px; background: var(--soft); color: var(--primary); }
.print-destination .destination-field { flex: 1 1 195px; }
.destination-name { flex: 1 1 122px; min-width: 0; overflow-wrap: anywhere; }
.destination-name strong { display: block; font-size: 16px; }
.destination-name small { display: block; margin-top: 3px; color: var(--muted); font-size: 13px; }
.point-state { display: flex; align-items: center; gap: 6px; color: var(--muted); font-size: 13px; }
.point-dot { width: 7px; height: 7px; flex: none; border-radius: 50%; background: currentColor; }
.point-ready { color: var(--positive); }
.point-blocked { color: var(--danger); }
.print-editor, .review-pane { min-width: 0; }
.print-editor { display: grid; align-content: start; gap: 14px; }
.file-area, .print-settings {
  min-width: 0;
  padding: clamp(16px, 3vw, 22px);
  border: 1px solid var(--line);
  border-radius: 14px;
  background: var(--surface);
}
.file-empty {
  display: grid;
  justify-items: center;
  align-content: center;
  min-height: 235px;
  padding-block: clamp(21px, 6vw, 44px);
  border-style: dashed;
  border-color: var(--field-line);
  text-align: center;
}
.upload-mark { display: grid; place-items: center; width: 64px; height: 64px; border-radius: 18px; margin-bottom: 18px; background: var(--soft); color: var(--primary); }
.file-dragging { outline: 2px dashed var(--focus); outline-offset: -5px; background: var(--soft); }
.file-name { display: flex; align-items: center; color: var(--ink); gap: 9px; margin-bottom: 11px; min-width: 0; }
.file-name svg { color: var(--primary); flex-shrink: 0; }
.file-name strong { display: block; font-size: 15px; overflow-wrap: anywhere; }
.file-name span { display: block; margin-top: 3px; color: var(--muted); font-size: 13px; overflow-wrap: anywhere; }
.file-name .file-mark { display: grid; flex: none; place-items: center; width: 43px; height: 43px; margin: 0; border-radius: 9px; background: var(--soft); }
.selected-file { gap: 12px; margin-bottom: 12px; }
.file-buttons { display: flex; flex-wrap: wrap; gap: 8px; }
.file-empty .file-buttons { display: grid; grid-template-columns: repeat(auto-fit, minmax(110px, 1fr)); width: min(100%, 350px); }
.file-buttons button, .print-action button { min-height: 46px; font-size: 15px; }
.format-list { font-size: 13px; color: var(--muted); margin-top: 10px; line-height: 1.55; }
.format-list summary, .order-history summary, .print-options summary { cursor: pointer; }
.format-list summary { padding-block: 6px; }
.format-list p { overflow-wrap: anywhere; margin-top: 4px; }
.print-settings h2 { font-size: 17px; line-height: 1.4; }
.print-fields { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); gap: 13px 12px; margin-top: 13px; }
.page-field { grid-column: 1 / -1; }
.print-field { display: flex; flex-direction: column; align-items: stretch; gap: 6px; min-width: 0; font-size: 14px; font-weight: 600; }
.print-field input, .print-field select { width: 100%; min-height: 44px; padding: 8px 11px; font-size: 16px; font-weight: 400; }
.sides-field { padding: 0; margin: 0; border: 0; }
.sides-field legend { padding: 0; margin-bottom: 6px; }
.sides-control, .copies-control { display: flex; align-items: stretch; min-height: 50px; padding: 2px; border: 1px solid var(--line); border-radius: 9px; background: var(--paper); }
.sides-control label { position: relative; flex: 1; cursor: pointer; }
.sides-control input { position: absolute; inset: 0; margin: 0; opacity: 0; cursor: inherit; }
.sides-control span { display: grid; place-items: center; min-height: 44px; border-radius: 6px; font-weight: 500; }
.sides-control input:checked + span { background: var(--surface); color: var(--primary); box-shadow: 0 1px 4px #1a12201a; font-weight: 700; }
.sides-control input:focus-visible + span { outline: 2px solid var(--focus); }
.sides-control input:disabled + span { opacity: .6; }
.copies-control button { display: grid; place-items: center; flex: 0 0 44px; padding: 0; background: var(--soft); border-radius: 6px; color: var(--primary); }
.copies-control button:hover:not(:disabled) { background: var(--soft-hover); }
.copies-control input {
  min-width: 0;
  min-height: 44px;
  border: 0;
  border-radius: 5px;
  padding: 0 2px;
  text-align: center;
  background: transparent;
  -moz-appearance: textfield;
}
.copies-control input::-webkit-inner-spin-button { appearance: none; margin: 0; }
.field-hint { color: var(--muted); font-size: 12px; font-weight: 400; }
p.field-hint { margin-top: 9px; }
.form-feedback { margin: 10px 0 0; font-size: 14px; line-height: 1.55; }
.form-feedback .text-button { min-height: 44px; font-size: 14px; }
.print-options { margin-top: 10px; font-size: 14px; color: var(--muted); }
.print-options summary, .order-history summary { padding-block: 11px; }
.print-options .print-field { margin-block: 4px 9px; }
.review-pane { scroll-margin-block: 14px 100px; border-radius: 14px; }
.review-pane:focus-visible { outline: 2px solid var(--focus); outline-offset: 3px; }
.review-pane :deep(.pdf-preview) { margin: 0; border-radius: 14px; background: var(--surface); }
.review-pane :deep(.preview-topline) { min-height: 46px; padding: 6px 13px; font-size: 14px; }
.review-pane :deep(.preview-topline > span), .review-pane :deep(.preview-pagination > span) { font-size: 13px; }
.review-pane :deep(.paper-stage) { min-height: 150px; max-height: none; overflow: visible; align-items: center; padding: 18px; }
.review-pane :deep(.paper-stage > canvas) { max-height: 470px; width: auto; height: auto; object-fit: contain; }
.review-pane :deep(.preview-pagination) { min-height: 45px; font-size: 13px; }
.review-pane :deep(.icon-button) { min-width: 44px; min-height: 44px; }
.print-totals { display: flex; flex-wrap: wrap; align-items: baseline; justify-content: space-between; gap: 6px 14px; font-size: 14px; }
.print-totals span { color: var(--primary); font-weight: 700; }
.print-action { display: grid; gap: 9px; padding: 13px; background: var(--surface); border: 1px solid var(--line); border-radius: 12px; }
.print-action > .primary-button { font-weight: 650; min-height: 48px; }
.print-action .form-feedback { margin-top: 0; }
.order-tools { display: flex; flex-wrap: wrap; justify-content: flex-start; align-items: center; gap: 4px 12px; }
.order-tools > :deep(.secondary-button) { min-height: 44px; font-size: 13px; }
.print-order-row { align-items: center; }
.print-order-row .order-card-main { min-width: 0; }
.print-order-row .order-card-main strong { font-size: 14px; overflow-wrap: anywhere; }
.print-order-row .order-card-main span, .print-order-row .order-card-main small, .print-order-row .status-pill { font-size: 12px; }
.order-body .summary-details { margin: 13px 0; }
.order-body .summary-details > div { font-size: 13px; }
.order-history { font-size: 14px; margin-block: 9px; border-top: 1px solid var(--line); }
.job-state { margin-bottom: 14px; padding: 12px; border-radius: 8px; background: var(--soft); font-size: 15px; }
.job-state p { margin-top: 6px; color: var(--muted); font-size: 13px; }
.job-attention { border-inline-start: 3px solid var(--danger); }
@media (min-width: 800px) {
  .has-file { grid-template-columns: .86fr 1.14fr; grid-template-rows: auto auto 1fr; column-gap: 18px; align-items: start; }
  .has-file .print-destination { grid-column: 1 / -1; }
  .review-pane { grid-area: 2 / 2 / 4 / 3; }
  .print-action { grid-area: 3 / 1 / 4 / 2; }
}
@media (max-width: 799px) {
  .print-page { width: calc(100% - 32px); }
  .print-form.has-file { gap: 12px; }
  .print-action {
    position: sticky;
    z-index: 4;
    bottom: 0;
    padding: 10px 12px max(10px, env(safe-area-inset-bottom));
    border-radius: 12px 12px 0 0;
    box-shadow: 0 -5px 18px #17131d12;
  }
  .review-pane :deep(.paper-stage) { min-height: clamp(290px, 48vh, 440px); }
  .review-pane :deep(.paper-stage > canvas) { max-height: min(56vh, 430px); }
}
@media (max-width: 360px) {
  .print-page { width: calc(100% - 24px); }
  .file-buttons button { padding-inline: 9px; gap: 5px; font-size: 14px; }
  .print-fields { column-gap: 8px; }
}
</style>
