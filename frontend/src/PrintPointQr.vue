<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import { Copy, Download, LoaderCircle, QrCode, X } from '@lucide/vue';
import { api, downloadAdmin } from './api';
import QrImage from './QrImage.vue';
import { useDialog } from './useDialog';
import type { PrintPointEntry } from './types';
const props=defineProps<{deviceId:string}>();const open=ref(false);const entry=ref<PrintPointEntry>();const error=ref('');const notice=ref('');const loading=ref(false);const linkInput=ref<HTMLInputElement>();
const qr=ref<InstanceType<typeof QrImage>>();
const miniDownload=ref<'trial' | 'release' | ''>('');
const miniError=ref('');
const link=computed(()=>entry.value?.entry_url||(entry.value?`${window.location.origin}${entry.value.entry_path}`:''));
const localOnly=computed(()=>{try{return['localhost','127.0.0.1','[::1]'].includes(new URL(link.value).hostname);}catch{return false;}});
useDialog(computed(()=>open.value),()=>{open.value=false;});
watch(open,async value=>{if(!value)return;loading.value=true;error.value='';notice.value='';miniError.value='';try{entry.value=await api.printPoint(props.deviceId);}catch(cause){error.value=(cause as Error).message;}finally{loading.value=false;}});
async function copy(){try{if(!navigator.clipboard)throw new Error();await navigator.clipboard.writeText(link.value);notice.value='打印点入口链接已复制。';}catch{linkInput.value?.focus();linkInput.value?.select();notice.value='请选择链接后手动复制。';}}
async function download(){const id=props.deviceId.replace(/[^\p{L}\p{N}_-]/gu,'_').slice(0,70);const saved=await qr.value?.downloadPng(`校园打印-入口-${id}.png`);notice.value=saved?'已下载固定打印点入口二维码 PNG。打印张贴前请核对手机能否访问该地址。':'二维码暂时无法下载，请稍候重试。';}

async function downloadMini(version: 'trial' | 'release') {
  if (miniDownload.value) return;
  miniDownload.value = version;
  miniError.value = '';
  notice.value = '';
  const label = version === 'trial' ? '小程序体验码' : '小程序正式码';
  const id = encodeURIComponent(props.deviceId);
  try {
    await downloadAdmin(`/api/admin/mini-code/${id}?version=${version}`, `校园打印-${label}-${id}.png`);
    notice.value = `已下载${label}。`;
  } catch (cause) {
    miniError.value = (cause as Error).message;
  } finally {
    miniDownload.value = '';
  }
}
</script>
<template>
  <button class="text-button" @click="open = true"><QrCode :size="15" />打印点入口码</button>
  <Teleport to="body">
    <div v-if="open" class="modal-backdrop" @click.self="open = false">
      <section class="order-modal" role="dialog" aria-modal="true" aria-labelledby="point-qr-title">
        <header class="modal-header">
          <h2 id="point-qr-title">打印点入口码</h2>
          <button class="icon-button" aria-label="关闭打印点二维码" @click="open = false"><X :size="21" /></button>
        </header>
        <div class="modal-body">
          <div v-if="loading" class="small-empty"><LoaderCircle class="spin" :size="22" />正在获取入口…</div>
          <div v-if="error" class="alert error-alert">{{ error }}</div>
          <template v-else-if="entry">
            <h3 class="minor-heading">{{ entry.device.name }}</h3>
            <p class="form-hint">{{ entry.device.location }}</p>
            <div v-if="entry.device.capabilities.execution === 'windows'" class="policy-note">
              <div class="qr-actions">
                <button class="secondary-button" :disabled="!!miniDownload" @click="downloadMini('trial')">
                  {{ miniDownload === 'trial' ? '生成中…' : '下载小程序体验码' }}
                </button>
                <button class="secondary-button" :disabled="!!miniDownload" @click="downloadMini('release')">
                  {{ miniDownload === 'release' ? '生成中…' : '下载小程序正式码' }}
                </button>
              </div>
              <p v-if="miniError" class="form-hint amber-text" role="alert">{{ miniError }}</p>
            </div>
            <QrImage ref="qr" :value="link" allow-download label="扫描打开此打印点的学生网页" />
            <p v-if="localOnly" class="form-hint amber-text">此链接为本机地址。手机使用前，请在“价格与规则”配置可访问的服务地址。</p>
            <label class="form-label">学生网页链接<input ref="linkInput" :value="link" readonly aria-label="打印点入口链接" /></label>
            <div class="qr-actions">
              <button class="secondary-button" @click="copy"><Copy :size="14" />复制网页链接</button>
              <button class="secondary-button" @click="download"><Download :size="14" />下载网页入口码</button>
            </div>
            <div v-if="notice" class="success-note" role="status">{{ notice }}</div>
          </template>
        </div>
      </section>
    </div>
  </Teleport>
</template>
