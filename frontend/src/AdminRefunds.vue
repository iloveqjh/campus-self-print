<script setup lang="ts">
import { onMounted, ref } from 'vue';
import { RefreshCw, Search } from '@lucide/vue';
import { api } from './api';
import { dateTime, money, type RefundRecord } from './types';
import PaginationBar from './PaginationBar.vue';
const refunds=ref<RefundRecord[]>([]);const page=ref(1);const pages=ref(1);const total=ref(0);const q=ref('');const loading=ref(false);const error=ref('');
async function load(){if(loading.value)return;loading.value=true;error.value='';try{const result=await api.refunds({page:page.value,page_size:10,q:q.value.trim()});refunds.value=result.refunds;pages.value=result.pages;total.value=result.total;}catch(cause){error.value=(cause as Error).message;}finally{loading.value=false;}}
onMounted(load);
</script>
<template><section class="panel configuration-panel refund-history"><div class="section-heading compact"><div><span class="section-kicker">SIMULATED REFUNDS</span><h2>模拟退款记录</h2></div><button class="text-button" :disabled="loading" @click="load"><RefreshCw :size="14" :class="{spin:loading}" />刷新</button></div><div class="policy-note"><p>全部记录均为模拟退款，无真实资金进出。退款与打印结果分别留存；是否允许退款由服务端核实订单状态。</p></div><div v-if="error" class="alert error-alert" role="alert">{{error}}</div><form class="ticket-filters" @submit.prevent="page=1;load()"><label class="search-field"><Search :size="15" /><input v-model="q" aria-label="搜索模拟退款记录" placeholder="搜索订单号或退款原因" /></label><button class="secondary-button" :disabled="loading">查询</button></form><div v-if="!refunds.length" class="small-empty">{{loading?'正在读取退款记录…':'暂无符合条件的模拟退款。'}}</div><article v-for="refund in refunds" :key="refund.id" class="refund-record"><header><strong>{{refund.order_number||refund.order_id}}</strong><span>¥{{money(refund.amount_cents)}}</span></header><p>{{refund.reason}}</p><footer><span class="status-pill simulated">已模拟退款</span><time>{{dateTime(refund.created_at)}}</time></footer></article><PaginationBar :page="page" :pages="pages" :total="total" :busy="loading" @change="page=$event;load()" /></section></template>
