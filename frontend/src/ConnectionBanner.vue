<script setup lang="ts">
import { onBeforeUnmount, onMounted } from 'vue';
import { RefreshCw, WifiOff } from '@lucide/vue';
import { checkConnection, connection } from './connectivity';
let timer: ReturnType<typeof setInterval>;
onMounted(() => { void checkConnection(); window.addEventListener('campus-reconnect', checkConnection); timer = setInterval(() => { if (connection.state !== 'online' && !document.hidden) void checkConnection(); }, 10000); });
onBeforeUnmount(() => { clearInterval(timer); window.removeEventListener('campus-reconnect', checkConnection); });
</script>
<template>
  <div v-if="connection.state !== 'online'" class="connection-banner" role="status" aria-live="polite"><WifiOff :size="17" /><span>{{ connection.state === 'offline' ? '网络已断开，已保留设置。订单状态将在恢复连接后更新。' : connection.state === 'checking' ? '正在连接打印服务…' : '打印服务暂时无法连接，当前订单状态可能已过期。' }}</span><button class="text-button" :disabled="connection.retrying" @click="checkConnection"><RefreshCw :size="14" :class="{ spin: connection.retrying }" />重新连接</button></div>
</template>
