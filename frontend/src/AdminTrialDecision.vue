<script setup lang="ts">
import { ref } from 'vue';
import { LoaderCircle, Printer } from '@lucide/vue';
import { api } from './api';
import type { PrintOrder } from './types';

const props = defineProps<{ order: PrintOrder }>();
const emit = defineEmits<{ decided: [order: PrintOrder] }>();
const reason = ref('');
const busy = ref<'approve' | 'reject' | ''>('');
const error = ref('');

async function decide(decision: 'approve' | 'reject') {
  const explanation = reason.value.trim();
  if (busy.value || explanation.length < 3 || props.order.print_status !== 'awaiting_trial_approval') return;
  busy.value = decision;
  error.value = '';
  try {
    emit('decided', await api.decideTrial(props.order.id, decision, explanation));
  } catch (cause) {
    error.value = (cause as Error).message;
  } finally {
    busy.value = '';
  }
}
</script>

<template>
  <section class="resolve-panel trial-decision" aria-labelledby="trial-decision-heading">
    <h3 id="trial-decision-heading">审核现场打印申请</h3>
    <p>{{ order.device_name }} · {{ order.page_count }} 页 × {{ order.copies }} 份 · {{ order.duplex ? '双面' : '单面' }} · {{ order.sheets }} 张 · 无需付款</p>
    <details v-if="order.pages" class="trial-pages">
      <summary>查看所选原文档页码</summary>
      <p>{{ order.pages }}</p>
    </details>
    <p>确认已在现场准备好设备与纸张。批准后，打印代理会将本单提交给实体打印机。出纸结果需现场核实。</p>
    <div v-if="error" class="alert error-alert" role="alert">{{ error }}</div>
    <label for="trial-decision-reason">审核说明</label>
    <textarea id="trial-decision-reason" v-model="reason" :disabled="!!busy" rows="2" maxlength="500" placeholder="记录现场检查或拒绝原因，至少 3 个字" />
    <div class="trial-decision-actions">
      <button class="secondary-button" :disabled="!!busy || reason.trim().length < 3" @click="decide('reject')">
        <LoaderCircle v-if="busy === 'reject'" class="spin" :size="15" />拒绝申请
      </button>
      <button class="primary-button" :disabled="!!busy || reason.trim().length < 3" @click="decide('approve')">
        <LoaderCircle v-if="busy === 'approve'" class="spin" :size="15" /><Printer v-else :size="15" />批准并派发打印
      </button>
    </div>
  </section>
</template>

<style scoped>
.trial-pages { overflow-wrap: anywhere; }
</style>
