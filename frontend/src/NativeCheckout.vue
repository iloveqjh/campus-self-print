<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue';
import { Check, LoaderCircle, QrCode, RefreshCw, ShieldCheck } from '@lucide/vue';
import { api } from './api';
import { connection } from './connectivity';
import QrImage from './QrImage.vue';
import { dateTime, money, type NativePayment } from './types';

const props = defineProps<{ orderId: string; ready: boolean }>();
const emit = defineEmits<{ refresh: [] }>();
const payment = ref<NativePayment>();
const loading = ref(true);
const operation = ref<'create' | 'reconcile' | 'read' | 'close' | ''>('');
const error = ref('');
const unresolvedRequest = ref<'create' | 'close' | ''>('');
const closingConfirmed = ref(false);
const now = ref(Date.now());
let clock: ReturnType<typeof setInterval>;
let poll: ReturnType<typeof setTimeout>;
let closed = false;

const status = computed(() => payment.value?.status);
const paid = computed(() => status.value === 'paid' && payment.value?.payment_status === 'wechat_paid');
const live = computed(() => props.ready && !!payment.value?.live_enabled);
const mustReconcile = computed(() => !!unresolvedRequest.value || status.value === 'unknown' || status.value === 'review');
const canStart = computed(() => live.value && status.value === 'unstarted' && payment.value?.order_status === 'awaiting_payment' && payment.value.payment_status === 'unpaid' && !mustReconcile.value && connection.state === 'online');
const code = computed(() => {
  const data = payment.value;
  if (!live.value || !data?.code_url || data.status !== 'pending' || mustReconcile.value || closingConfirmed.value || operation.value === 'close') return '';
  if (!data.expires_at || !(Date.parse(data.expires_at) > now.value)) return '';
  try {
    const url = new URL(data.code_url);
    if (url.protocol === 'weixin:' && url.hostname === 'wxpay' && url.pathname === '/bizpayurl' && url.search && !url.username && !url.password && !url.port && !url.hash) return data.code_url;
  } catch { /* Only a valid WeChat payment URL can be rendered as a payment code. */ }
  return '';
});

function schedulePoll(delay = 4000) {
  clearTimeout(poll);
  if (closed || paid.value || status.value === 'closed') return;
  if (!status.value || ['creating', 'pending', 'unknown', 'review'].includes(status.value)) {
    poll = setTimeout(() => {
      if (document.hidden) schedulePoll(8000);
      else void update('read');
    }, delay);
  }
}

async function update(action: 'create' | 'reconcile' | 'read' | 'close') {
  if (closed || operation.value || (action === 'create' && !canStart.value)) return;
  if (action === 'close' && (!closingConfirmed.value || status.value !== 'pending')) return;
  operation.value = action;
  if (action !== 'read') error.value = '';
  let delay = 4000;

  try {
    const result = action === 'create'
      ? await api.startNativePayment(props.orderId)
      : action === 'reconcile'
        ? await api.reconcileNativePayment(props.orderId)
        : action === 'close'
          ? await api.closeNativePayment(props.orderId)
          : await api.nativePayment(props.orderId);
    if (closed) return;
    payment.value = result;
    now.value = Date.now();
    if (action === 'reconcile' || result.status === 'paid' || result.status === 'closed' ||
        (unresolvedRequest.value === 'create' && result.status === 'pending')) unresolvedRequest.value = '';
    if (action === 'close') closingConfirmed.value = false;
    if (!unresolvedRequest.value) error.value = '';
    if (paid.value || result.status === 'closed') emit('refresh');
  } catch (cause) {
    if (closed) return;
    if (action === 'create' || action === 'close') {
      unresolvedRequest.value = action;
      error.value = `${action === 'create' ? '暂未确认微信收银请求的结果' : '暂未确认微信关单结果'}，请先查单。`;
    } else {
      error.value = (cause as Error).message;
    }
    delay = 10000;
  } finally {
    loading.value = false;
    operation.value = '';
    schedulePoll(delay);
  }
}

onMounted(() => {
  clock = setInterval(() => { now.value = Date.now(); }, 1000);
  void update('read');
});

onBeforeUnmount(() => {
  closed = true;
  clearInterval(clock);
  clearTimeout(poll);
});
</script>

<template>
  <section class="remote-checkout-panel native-checkout" aria-labelledby="native-payment-heading">
    <div class="section-heading compact">
      <h2 id="native-payment-heading">微信扫码付款</h2>
      <QrCode :size="21" />
    </div>
    <div v-if="loading" class="small-empty" role="status"><LoaderCircle :size="18" class="spin" />正在核对微信订单…</div>
    <p v-else-if="paid" class="success-note" role="status"><Check :size="17" />微信付款已由服务端确认。请查看订单打印进度。</p>
    <template v-else>
      <p v-if="!live" class="policy-note"><ShieldCheck :size="18" />微信支付暂不可用。已付款时，请先查单确认。</p>
      <div v-if="error" class="alert error-alert" role="alert">{{ error }}</div>
      <p v-if="mustReconcile" class="form-hint" role="status">微信付款结果待确认。请先查单，避免再次付款。</p>
      <p v-else-if="status === 'closed'" class="form-hint" role="status">微信付款会话已关闭。请根据订单状态处理。</p>
      <p v-else-if="status === 'creating'" class="form-hint" role="status">正在向微信建立付款会话，请稍候。</p>
      <p v-else-if="status === 'pending' && !code" class="form-hint">当前二维码无法使用。若已付款，请先查单核对。</p>
      <button v-if="canStart" class="primary-button" :disabled="!!operation" @click="update('create')">
        <LoaderCircle v-if="operation === 'create'" :size="16" class="spin" /><QrCode v-else :size="16" />生成微信付款码 · ¥{{ money(payment?.amount_cents ?? 0) }}
      </button>
      <template v-if="code">
        <p class="form-hint">此订单将扣取 ¥{{ money(payment?.amount_cents ?? 0) }}。请在电脑或另一块屏幕展示二维码，再用手机微信扫描。</p>
        <QrImage :value="code" label="微信真实付款二维码" />
        <p v-if="payment?.expires_at" class="qr-countdown">付款码有效至 {{ dateTime(payment.expires_at) }}</p>
      </template>
      <button v-if="mustReconcile || status === 'pending' || status === 'creating'" class="secondary-button" :disabled="!!operation || connection.state !== 'online'" @click="update('reconcile')">
        <RefreshCw :size="15" :class="{ spin: operation === 'reconcile' }" />查单确认微信付款
      </button>
      <button v-else-if="!payment" class="secondary-button" :disabled="!!operation" @click="update('read')"><RefreshCw :size="15" />刷新订单状态</button>
      <div v-if="status === 'pending' && live && !mustReconcile" class="native-close-actions">
        <button v-if="!closingConfirmed" class="text-button" :disabled="!!operation" @click="closingConfirmed = true">申请关单</button>
        <template v-else>
          <p class="form-hint">服务端将先向微信核对交易，只有确认尚未付款时才会发起关单。</p>
          <button class="secondary-button" :disabled="!!operation" @click="update('close')">确认申请关单</button>
          <button class="text-button" :disabled="!!operation" @click="closingConfirmed = false">返回</button>
        </template>
      </div>
    </template>
  </section>
</template>
