<script setup lang="ts">
import { onMounted, reactive, ref } from 'vue';
import { Check, LoaderCircle, Save } from '@lucide/vue';
import { api } from './api';
import PaymentReadiness from './PaymentReadiness.vue';
const pricing=reactive({simplex:0.20,duplex:0.15});
const policy=reactive({quote_minutes:30,unpaid_minutes:30,held_hours:24});
const busy=ref('');const error=ref('');const notice=ref('');const loaded=ref(false);
async function load(){try{const [prices,rules]=await Promise.all([api.pricing(),api.adminSettings()]);pricing.simplex=prices.simplex_cents/100;pricing.duplex=prices.duplex_cents/100;Object.assign(policy,{quote_minutes:rules.quote_minutes,unpaid_minutes:rules.unpaid_minutes,held_hours:rules.held_hours});loaded.value=true;}catch(cause){error.value=(cause as Error).message;}}
async function save(kind:'prices'|'policy'){
 busy.value=kind;error.value='';notice.value='';
 try{if(kind==='prices'){const simplex_cents=Math.round(pricing.simplex*100);const duplex_cents=Math.round(pricing.duplex*100);if(!Number.isFinite(simplex_cents)||!Number.isFinite(duplex_cents)||simplex_cents<=0||duplex_cents<=0)throw new Error('请输入大于 0 的有效价格。');await api.savePricing({simplex_cents,duplex_cents});}else await api.saveSettings({...policy});notice.value=kind==='prices'?'打印价格已保存。既有报价与订单金额保持不变。':'候选默认规则已保存，后续新建订单按新规则处理。';}
 catch(cause){error.value=(cause as Error).message;}finally{busy.value='';}
}
onMounted(load);
</script>
<template><div class="settings-view"><div v-if="error" class="alert error-alert" role="alert">{{error}}</div><div v-if="notice" class="success-note" role="status"><Check :size="16" />{{notice}}</div><div class="policy-note"><p>请按学校确认的规则设置价格和期限。正式微信收款开通后，新的微信订单将使用此处价格。</p></div><form class="panel configuration-panel" @submit.prevent="save('prices')"><span class="section-kicker">PRINT PRICING</span><h2>打印价格</h2><p class="form-hint">按内容面数计费，双面用纸张数另行计算。修改不会追改已有报价与订单。</p><div class="form-grid"><label class="form-label">单面价格（元 / 面）<input v-model.number="pricing.simplex" type="number" min="0.01" max="100" step="0.01" required /></label><label class="form-label">双面价格（元 / 面）<input v-model.number="pricing.duplex" type="number" min="0.01" max="100" step="0.01" required /></label></div><button class="primary-button" :disabled="!!busy||!loaded"><LoaderCircle v-if="busy==='prices'" class="spin" :size="16" /><Save v-else :size="16" />保存打印价格</button></form><form class="panel configuration-panel" @submit.prevent="save('policy')"><span class="section-kicker">SERVICE RULES</span><h2>报价与订单有效期</h2><p class="form-hint">未付款订单到期关闭；待到场释放的已模拟付款订单到期，记录模拟退款。正在执行或结果待确认的任务不因这个期限自动重印。</p><div class="form-grid"><label class="form-label">报价有效期（分钟）<input v-model.number="policy.quote_minutes" type="number" min="1" max="1440" required /></label><label class="form-label">待付款有效期（分钟）<input v-model.number="policy.unpaid_minutes" type="number" min="1" max="1440" required /></label><label class="form-label">到场释放保留期（小时）<input v-model.number="policy.held_hours" type="number" min="1" max="168" required /></label></div><button class="primary-button" :disabled="!!busy||!loaded"><LoaderCircle v-if="busy==='policy'" class="spin" :size="16" /><Save v-else :size="16" />保存候选默认策略</button></form><PaymentReadiness /></div></template>
