<script setup lang="ts">
import { onMounted, ref, watch } from 'vue';
import { ArrowUpRight, Check, LifeBuoy, LoaderCircle, RefreshCw } from '@lucide/vue';
import { api } from './api';
import { dateTime, type Ticket } from './types';
import PaginationBar from './PaginationBar.vue';
const props=defineProps<{ admin?: boolean; orderId?: string; initialStatus?: string }>();
const emit=defineEmits<{ changed: []; inspectOrder: [orderId: string] }>();
const tickets=ref<Ticket[]>([]); const page=ref(1); const pages=ref(1); const total=ref(0); const status=ref(props.initialStatus||''); const query=ref('');
const loading=ref(true);let revision=0;
const category=ref('printing'); const description=ref(''); const busy=ref(''); const error=ref(''); const notice=ref(''); const selected=ref(''); const resolution=ref(''); const nextStatus=ref('in_progress');
const categoryLabels: Record<string,string>={printing:'打印问题',payment:'支付 / 退款',document:'文档问题',other:'其他问题'};
const statusLabels: Record<string,string>={open:'待处理',in_progress:'处理中',resolved:'已解决',closed:'已关闭'};
async function load():Promise<void> {
  const current=++revision;
  loading.value=true;
  error.value='';
  try {
    const result=await api.tickets({
      page:page.value, page_size:10, status:status.value, q:query.value.trim(),
      ...(props.orderId?{order_id:props.orderId}:{})
    },props.admin);
    if(current!==revision)return;
    const lastPage=Math.max(1,result.pages);
    if(page.value>lastPage){
      page.value=lastPage;
      await load();
      return;
    }
    tickets.value=props.orderId?result.tickets.filter(t=>t.order_id===props.orderId):result.tickets;
    pages.value=result.pages;
    total.value=result.total;
  } catch(cause) {
    if(current===revision)error.value=(cause as Error).message;
  } finally {
    if(current===revision)loading.value=false;
  }
}
async function submit() {
  if(!props.orderId||description.value.trim().length<3)return;
  busy.value='create'; error.value='';notice.value='';
  try {await api.createTicket(props.orderId,category.value,description.value.trim());description.value='';notice.value='问题已提交，可在这里查看处理回复。';await load();emit('changed');}
  catch(cause){error.value=(cause as Error).message;} finally{busy.value='';}
}
async function resolve(id:string) {
  if(resolution.value.trim().length<3)return;
  busy.value=id;error.value='';notice.value='';
  try {await api.resolveTicket(id,nextStatus.value,resolution.value.trim());selected.value='';resolution.value='';notice.value='处理状态与说明已记录。';await load();emit('changed');}
  catch(cause){error.value=(cause as Error).message;} finally{busy.value='';}
}
function filter(){page.value=1;void load();}
watch(()=>props.orderId,()=>{page.value=1;void load();});
onMounted(load);
</script>
<template>
  <section class="support-view" :class="{embedded:orderId}">
    <div class="section-heading compact"><h2>{{ orderId ? (admin ? '本单反馈' : '订单问题与回复') : '反馈记录' }}</h2><button class="text-button" @click="load" :disabled="loading"><RefreshCw :size="14" />刷新</button></div>
    <p v-if="!admin" class="form-hint">文件没打印出来、参数有误或需要帮助，可提交问题。请勿在描述中填写恢复码或其他密码。</p>
    <div v-if="error" class="alert error-alert" role="alert">{{ error }}</div><div v-if="notice" class="success-note" role="status"><Check :size="15" />{{ notice }}</div>
    <form v-if="orderId&&!admin" class="ticket-form" @submit.prevent="submit"><label class="form-label">问题类型<select v-model="category"><option v-for="(label,value) in categoryLabels" :key="value" :value="value">{{ label }}</option></select></label><label class="form-label">问题描述<textarea v-model="description" rows="3" maxlength="1000" minlength="3" placeholder="请描述遇到的问题，至少 3 个字" required /></label><button class="secondary-button" :disabled="!!busy||description.trim().length<3"><LoaderCircle v-if="busy==='create'" class="spin" :size="15" /><LifeBuoy v-else :size="15" />提交问题</button></form>
    <form v-if="!orderId" class="ticket-filters" @submit.prevent="filter">
      <input v-model="query" placeholder="搜索工单或订单号" aria-label="搜索工单或订单号" />
      <select v-model="status" aria-label="工单状态" @change="filter">
        <option value="">全部状态</option>
        <option v-if="admin" value="pending">待跟进</option>
        <option v-for="(label,value) in statusLabels" :key="value" :value="value">{{ label }}</option>
      </select>
      <button class="secondary-button">搜索</button>
    </form>
    <div v-if="!tickets.length" class="small-empty"><LifeBuoy :size="24" /><span>{{loading?'正在读取问题反馈…':'暂无问题反馈'}}</span></div>
    <article v-for="ticket in tickets" :key="ticket.id" class="ticket-card">
      <header>
        <span class="subtle-tag">{{ categoryLabels[ticket.category]||ticket.category }}</span>
        <span class="status-pill" :class="['resolved','closed'].includes(ticket.status)?'completed':'held'">{{ statusLabels[ticket.status]||ticket.status }}</span>
        <time>{{ dateTime(ticket.created_at) }}</time>
      </header>
      <button v-if="admin&&!orderId" class="text-button related-order" @click="emit('inspectOrder', ticket.order_id)">
        查看订单 {{ ticket.order_number||ticket.order_id }}<ArrowUpRight :size="14" />
      </button>
      <small v-else-if="!orderId">订单 {{ ticket.order_number||ticket.order_id }}</small>
      <small v-if="admin&&!orderId&&ticket.device_name">{{ [ticket.device_name,ticket.device_location].filter(Boolean).join(' · ') }}</small>
      <p class="ticket-description">{{ ticket.description }}</p>
      <div v-if="ticket.resolution" class="ticket-reply"><strong>{{ admin ? '处理说明' : '处理回复' }}</strong><p>{{ ticket.resolution }}</p></div>
      <template v-if="admin">
        <button v-if="selected!==ticket.id" class="text-button" @click="selected=ticket.id;resolution='';nextStatus=ticket.status==='open'?'in_progress':'resolved'">记录处理结果</button>
        <form v-else class="ticket-resolve" @submit.prevent="resolve(ticket.id)">
          <select v-model="nextStatus" aria-label="处理状态">
            <option value="in_progress">处理中</option><option value="resolved">已解决</option><option value="closed">关闭工单</option>
          </select>
          <textarea v-model="resolution" aria-label="工单处理说明" rows="2" placeholder="处理说明，至少 3 个字" minlength="3" maxlength="1000" required />
          <div><button type="button" class="text-button" @click="selected=''">取消</button><button class="primary-button" :disabled="!!busy||resolution.trim().length<3">保存处理记录</button></div>
        </form>
      </template>
    </article>
    <PaginationBar v-if="!orderId" :page="page" :pages="pages" :total="total" :busy="!!busy||loading" @change="page=$event;load()" />
  </section>
</template>

<style scoped>
.related-order {
  max-width: 100%;
  overflow-wrap: anywhere;
}
.related-order svg {
  flex: 0 0 auto;
}
</style>
