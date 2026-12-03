<script setup lang="ts">
import { computed, onMounted, ref } from 'vue';
import { Check, CircleAlert, LoaderCircle, RefreshCw } from '@lucide/vue';
import { api, request } from './api';
import type { DeploymentSettings, NativeCapabilities, PhysicalTrial } from './types';

interface Readiness {
  configuration: { key: string; label: string; configured: boolean }[];
  configuration_message?: string;
}

const readiness = ref<Readiness>();
const native = ref<NativeCapabilities>();
const physicalTrial = ref<PhysicalTrial>();
const error = ref('');
const loading = ref(true);
const busy = ref(false);
const base = ref('');
const effectiveAddress = ref<DeploymentSettings>();
const windowOrigin = window.location.origin;
const notice = ref('');
const nativeReady = computed(() => !!native.value?.available && !!physicalTrial.value?.real_payment_available);
const freeReady = computed(() => !!physicalTrial.value?.free_print_available);
const freeStatus = computed(() => freeReady.value ? '新订单提交后直接排队。' : physicalTrial.value?.available
  ? '目前关闭免费打印。' : physicalTrial.value?.reason || '暂时无法确认打印状态。');

async function load() {
  loading.value = true;
  error.value = '';
  const [status, deployment, nativeResult, trialResult] = await Promise.allSettled([
    request<Readiness>('/api/admin/payment-readiness', {}, true),
    api.deployment(),
    api.nativeCapabilities(),
    api.physicalTrial(),
  ]);
  readiness.value = status.status === 'fulfilled' ? status.value : undefined;
  native.value = nativeResult.status === 'fulfilled' ? nativeResult.value : undefined;
  physicalTrial.value = trialResult.status === 'fulfilled' ? trialResult.value : undefined;
  if (deployment.status === 'fulfilled') {
    base.value = deployment.value.public_base_url || '';
    effectiveAddress.value = deployment.value;
  }
  else error.value = (deployment.reason as Error).message;
  loading.value = false;
}

async function saveBase() {
  busy.value = true;
  error.value = '';
  notice.value = '';
  try {
    const settings = await api.saveDeployment(base.value.trim());
    base.value = settings.public_base_url;
    effectiveAddress.value = settings;
    await load();
    notice.value = '二维码分享地址已保存，请用学校电脑或手机确认能打开。';
  } catch (cause) {
    error.value = (cause as Error).message;
  } finally {
    busy.value = false;
  }
}

onMounted(load);
</script>

<template>
  <section class="panel configuration-panel payment-readiness">
    <div class="section-heading compact">
      <h2>打印与收银</h2>
      <button class="text-button" :disabled="loading || busy" @click="load"><RefreshCw :size="14" />重新检查</button>
    </div>
    <div v-if="loading" class="small-empty" role="status"><LoaderCircle :size="19" class="spin" />正在检查服务是否就绪…</div>
    <div v-else class="channel-list">
      <article>
        <div><strong>现场免费打印</strong><p>{{ freeStatus }}</p></div>
        <span class="status-pill" :class="freeReady ? 'completed' : 'held'">{{ freeReady ? '已开放' : '未开放' }}</span>
      </article>
      <article>
        <div><strong>微信扫码收款</strong><p>{{ nativeReady ? '正式支付站点和指定打印点均已就绪。' : native?.available ? '指定现场打印点尚未就绪。' : native?.reason || '微信收款未开通。' }}</p></div>
        <span class="status-pill" :class="nativeReady ? 'completed' : 'held'">{{ nativeReady ? '已开放' : '未开放' }}</span>
      </article>
      <article>
        <div><strong>模拟付款</strong><p>用于测试订单与打印流程，无真实资金进出。</p></div>
        <span class="status-pill simulated">可演示</span>
      </article>
    </div>
    <details v-if="readiness" class="readiness-details">
      <summary>查看商户准备项目</summary>
      <ul>
        <li v-for="item in readiness.configuration" :key="item.key">
          <Check v-if="item.configured" :size="14" /><CircleAlert v-else :size="14" />
          <span>{{ item.label }}</span><small>{{ item.configured ? '已提供' : '待提供' }}</small>
        </li>
      </ul>
      <p v-if="readiness.configuration_message" class="form-hint">{{ readiness.configuration_message }}</p>
    </details>
    <div class="form-divider" />
    <h3 class="minor-heading">二维码分享地址</h3>
    <p class="form-hint">使用已部署服务的校内地址或正式 HTTPS 地址。localhost 和 127.0.0.1 只能在安装服务的电脑打开。</p>
    <div v-if="effectiveAddress" class="deployment-address-status">
      <strong>当前使用的扫码地址</strong>
      <code>{{ effectiveAddress.effective_base_url || windowOrigin }}</code>
      <p v-if="effectiveAddress.address_source === 'configured'">来源：管理员保存的服务地址</p>
      <p v-else-if="effectiveAddress.address_source === 'lan'">来源：启动时检测到的校内网络地址</p>
      <p v-else>来源：当前浏览器地址。若这台电脑有多个网卡或没有检测到校内地址，请查看启动窗口并手动填写可访问地址。</p>
    </div>
    <form @submit.prevent="saveBase">
      <label class="form-label" for="public-base-url">服务根地址<input id="public-base-url" v-model="base" type="url" placeholder="例如 https://print.example.edu 或校内服务地址" spellcheck="false" /></label>
      <p class="form-hint">留空时优先使用启动时检测到的校内地址。请在张贴二维码前用另一台设备试扫。</p>
      <button class="secondary-button" :disabled="busy || loading"><LoaderCircle v-if="busy" :size="15" class="spin" />保存分享地址</button>
    </form>
    <div v-if="error" class="alert error-alert" role="alert">{{ error }}</div>
    <div v-if="notice" class="success-note" role="status"><Check :size="15" />{{ notice }}</div>
  </section>
</template>
