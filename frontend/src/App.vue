<script setup lang="ts">
import { computed, defineAsyncComponent, onBeforeUnmount, ref } from 'vue';
import { ArrowUpRight, Printer } from '@lucide/vue';
import CheckoutView from './CheckoutView.vue';
import ConnectionBanner from './ConnectionBanner.vue';
import ThemePicker from './ThemePicker.vue';
import { checkoutEntryRevision, subscribeCheckoutEntry } from './checkoutEntry';

const StudentView=defineAsyncComponent(()=>import('./StudentView.vue'));
const AdminView=defineAsyncComponent(()=>import('./AdminView.vue'));
const path=ref(window.location.pathname);
const search = ref(window.location.search);
const checkoutRevision=ref(checkoutEntryRevision());
const unsubscribeCheckout=subscribeCheckoutEntry(()=>{routeChanged();checkoutRevision.value=checkoutEntryRevision();});
const admin=computed(()=>path.value.startsWith('/admin'));
const checkout=computed(()=>path.value.replace(/\/$/,'')==='/checkout');
const student = computed(() => !admin.value && !checkout.value);
const scanDeviceId = computed(() => {
  const params = new URLSearchParams(search.value);
  return !admin.value && !checkout.value ? params.get('device') || params.get('point') || '' : '';
});
function openStudentPage() {
  window.history.pushState({}, '', '/');
  routeChanged();
  window.scrollTo({ top: 0 });
}
function routeChanged(){path.value=window.location.pathname;search.value=window.location.search;}
window.addEventListener('popstate',routeChanged);
onBeforeUnmount(()=>{window.removeEventListener('popstate',routeChanged);unsubscribeCheckout();});
</script>

<template>
  <div class="app-shell">
    <header class="site-header" :class="{ 'student-header': student }">
      <component :is="scanDeviceId ? 'span' : 'a'" class="brand" :href="scanDeviceId ? undefined : '/'" @click.prevent="!scanDeviceId && openStudentPage()">
        <span class="brand-symbol"><Printer :size="23" :stroke-width="1.65" /></span>
        <span class="brand-text"><strong>{{ admin ? '校园打印管理' : '校园打印' }}</strong></span>
      </component>
      <div class="header-right">
        <span v-if="checkout" class="demo-badge"><i />模拟收银</span>
        <ThemePicker />
        <a v-if="admin || checkout" href="/" class="header-link" @click.prevent="openStudentPage">返回学生端<ArrowUpRight :size="15" /></a>
      </div>
    </header>
    <ConnectionBanner />
    <CheckoutView v-if="checkout" :key="checkoutRevision" />
    <AdminView v-else-if="admin" />
    <StudentView v-else :key="scanDeviceId" :scan-device-id="scanDeviceId" />
  </div>
</template>

<style scoped>
.student-header {
  max-width: 1020px;
  padding: 0 20px;
  height: 62px;
  margin-inline: auto;
}
.student-header .brand { gap: 9px; }
.student-header .brand-symbol { width: 34px; height: 34px; border-radius: 9px; box-shadow: none; }
.student-header .brand-symbol svg { width: 19px; height: 19px; }
.student-header .brand-text strong { font-size: 16px; letter-spacing: 0; }
@media (max-width: 799px) {
  .student-header { padding: 0 16px; }
}
</style>
