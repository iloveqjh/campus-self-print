<script setup lang="ts">
import { secureUuid } from './secureRandom';
import { computed, onBeforeUnmount, onMounted, ref } from 'vue';
import { ArrowRight, Check, Clock3, CreditCard, LoaderCircle, RefreshCw, ShieldCheck } from '@lucide/vue';
import { consumeCheckoutToken } from './checkoutEntry';
import { CheckoutError, checkoutCapabilities, checkoutRequest } from './checkoutApi';
import { dateTime, money, paymentLabel, printLabels, type CheckoutSnapshot, type PaymentCapabilities } from './types';
let token=consumeCheckoutToken();
const snapshot=ref<CheckoutSnapshot>();const capabilities=ref<PaymentCapabilities>();const loading=ref(true);const paying=ref(false);const querying=ref(false);const invalid=ref(!token);const error=ref('');const now=ref(Date.now());const mayHavePaid=ref(false);
const channelError=ref('');const channelLoading=ref(false);
const lifetime=new AbortController();
let poll:ReturnType<typeof setTimeout>;let clock:ReturnType<typeof setInterval>;let disposed=false;let paymentKey=secureUuid();
const remaining=computed(()=>snapshot.value?Math.max(0,Math.floor((Date.parse(snapshot.value.expires_at)-now.value)/1000)):0);
const paid=computed(()=>snapshot.value?.payment_status==='simulated_paid');
const active=computed(()=>!!snapshot.value&&snapshot.value.session_status==='active'&&remaining.value>0&&!invalid.value&&!paid.value);
const simulatedAvailable=computed(()=>capabilities.value?.channels.some(channel=>channel.id==='simulated'&&channel.available)===true);
async function loadCapabilities(){
 if(channelLoading.value||disposed)return;channelLoading.value=true;channelError.value='';
 try{const result=await checkoutCapabilities(lifetime.signal);if(!disposed)capabilities.value=result;}
 catch(cause){if(!disposed)channelError.value=(cause as Error).message;}
 finally{if(!disposed)channelLoading.value=false;}
}
async function refresh(manual=false){
 if(!token||disposed||querying.value||invalid.value)return;querying.value=true;if(manual){error.value='';if(!capabilities.value)void loadCapabilities();}let delay=3000;
 try{const result=await checkoutRequest(token,undefined,lifetime.signal);if(disposed)return;snapshot.value=result;now.value=Date.now();mayHavePaid.value=false;if(snapshot.value.payment_status==='simulated_paid')error.value='';}
 catch(cause){if(disposed)return;const failure=cause as CheckoutError;if(failure.status===410){invalid.value=true;error.value=failure.message;}else{error.value=failure.message;delay=failure.status===429?10000:6000;}}
 finally{querying.value=false;loading.value=false;if(!disposed&&!invalid.value&&!paid.value){clearTimeout(poll);poll=setTimeout(()=>{if(!document.hidden)void refresh();else poll=setTimeout(()=>void refresh(),6000);},delay);}}
}
async function pay(){
 if(!active.value||!simulatedAvailable.value||paying.value||mayHavePaid.value)return;paying.value=true;error.value='';
 try{const result=await checkoutRequest(token,paymentKey,lifetime.signal);if(disposed)return;snapshot.value=result;mayHavePaid.value=false;}
 catch(cause){if(disposed)return;const failure=cause as CheckoutError;if(failure.status===410)invalid.value=true;else mayHavePaid.value=true;error.value=failure.message;}
 finally{paying.value=false;if(!invalid.value)void refresh(true);}
}
onMounted(async()=>{if(!token){loading.value=false;return;}clock=setInterval(()=>{now.value=Date.now();},1000);void loadCapabilities();await refresh();});
onBeforeUnmount(()=>{disposed=true;lifetime.abort();clearTimeout(poll);clearInterval(clock);paymentKey='';token='';snapshot.value=undefined;});
</script>
<template><main class="checkout-main"><div class="checkout-intro"><span class="section-kicker">REMOTE CHECKOUT</span><h1>确认这一次<span>模拟付款</span></h1><p>手机接续操作。金额与付款状态以打印服务确认为准。</p></div><section class="panel checkout-card"><div class="policy-note"><ShieldCheck :size="20" /><p>本链接用于校园打印模拟收银。模拟付款不会实际扣款。</p></div><div v-if="channelError&&!invalid" class="alert error-alert" role="alert"><span>{{channelError}}</span><button class="text-button" :disabled="channelLoading" @click="loadCapabilities">重试通道检查</button></div><div v-if="loading" class="checkout-loading" role="status"><LoaderCircle class="spin" :size="29" /><p>正在核对付款会话…</p></div><div v-else-if="invalid" class="checkout-unavailable"><Clock3 :size="34" /><h2>付款会话不可用</h2><p>{{token?error:'请扫描有效的订单收银二维码。刷新后不会保留访问密钥，需要重新打开原链接。'}}</p><a class="secondary-button" href="/">返回校园打印<ArrowRight :size="15" /></a></div><template v-else-if="snapshot"><div v-if="error" class="alert error-alert" role="alert">{{error}}</div><div v-if="paid" class="checkout-success" role="status"><span><Check :size="29" /></span><h2>模拟付款已确认</h2><p>未发生真实扣款，请返回原订单查看打印进度。</p></div><div class="checkout-amount"><span>{{paid?'已模拟付款金额':'本次模拟付款金额'}}</span><strong><small>¥</small>{{money(snapshot.amount_cents)}}</strong></div><dl class="summary-details"><div><dt>订单编号</dt><dd>{{snapshot.order_number}}</dd></div><div><dt>打印地点</dt><dd>{{snapshot.device_name}}</dd></div><div><dt>付款状态</dt><dd>{{paymentLabel(snapshot.payment_status)}}</dd></div><div><dt>打印状态</dt><dd>{{printLabels[snapshot.order_status]||snapshot.order_status}}</dd></div><div><dt>会话有效期</dt><dd>{{dateTime(snapshot.expires_at)}}</dd></div></dl><div v-if="!paid" class="checkout-expiry" :class="{expired:remaining<=0}"><Clock3 :size="15" /><span>{{remaining>0?`剩余 ${Math.floor(remaining/60)} 分 ${remaining%60} 秒`:'付款会话已过期，请重新获取链接。'}}</span></div><button v-if="!paid" class="primary-button full-width" :disabled="!active||!simulatedAvailable||paying||mayHavePaid" @click="pay"><LoaderCircle v-if="paying" :size="17" class="spin" /><CreditCard v-else :size="17" />{{channelLoading?'正在检查模拟通道…':mayHavePaid?'正在核对付款结果…':'确认模拟支付'}} ¥{{money(snapshot.amount_cents)}}</button><button class="secondary-button full-width checkout-refresh" :disabled="querying||paying" @click="refresh(true)"><RefreshCw :size="15" :class="{spin:querying}" />刷新服务端状态</button><p class="checkout-note">本页不展示文档内容，也不保存付款会话密钥。二维码过期、撤销或刷新页面后，请重新获取有效入口。</p></template><div v-else class="checkout-unavailable"><p>{{error||'暂时无法获取订单信息。'}}</p><button class="secondary-button" @click="refresh(true)"><RefreshCw :size="15" />重新获取</button></div><div class="checkout-real-channels"><h3>本链接支付方式</h3><div v-for="channel in capabilities?.channels.filter(item=>item.id!=='simulated')||[]" :key="channel.id"><span>{{channel.label}}</span><button disabled>此链接不可用</button></div><p>正式微信收款如已开放，请从相应的正式订单进入。</p></div></section></main></template>
