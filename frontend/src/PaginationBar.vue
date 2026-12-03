<script setup lang="ts">
import { ChevronLeft, ChevronRight } from '@lucide/vue';
defineProps<{ page: number; pages: number; total: number; busy?: boolean }>();
defineEmits<{ change: [page: number] }>();
</script>
<template><div class="pagination-bar"><span>共 {{ total }} 条 · 第 {{ page }} / {{ Math.max(1,pages) }} 页</span><div><button class="secondary-button" :disabled="page <= 1 || busy" @click="$emit('change',page-1)"><ChevronLeft :size="14" />上一页</button><button class="secondary-button" :disabled="page >= pages || busy" @click="$emit('change',page+1)">下一页<ChevronRight :size="14" /></button></div></div></template>
