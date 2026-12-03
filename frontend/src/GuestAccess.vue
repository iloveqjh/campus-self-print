<script setup lang="ts">
import { computed, onMounted, ref } from 'vue';
import { Download, KeyRound, LoaderCircle, ShieldCheck, Upload, X } from '@lucide/vue';
import { api } from './api';
import { ensureGuest, guestAccess, saveAccess } from './guestAccess';
import { useDialog } from './useDialog';
const emit = defineEmits<{ recovered: [] }>();
const open = ref(false);
const busy = ref('');
const error = ref('');
const imported = ref('');
const confirmed = ref(false);
const rotateConfirmed = ref(false);
const revealed = ref(false);
const fileInput = ref<HTMLInputElement>();
useDialog(computed(() => open.value), () => { open.value = false; });

function backup() {
  if (!guestAccess.recovery_code) return;
  const data = JSON.stringify({ format: 'campus-print-guest-access', version: 1, recovery_code: guestAccess.recovery_code, created_at: new Date().toISOString() }, null, 2);
  const url = URL.createObjectURL(new Blob([data], { type: 'application/json' }));
  const link = document.createElement('a'); link.href=url; link.download='校园打印-访客恢复凭据.json'; link.click(); setTimeout(()=>URL.revokeObjectURL(url),1000);
}
async function importFile(event: Event) {
  const file = (event.target as HTMLInputElement).files?.[0];
  if (!file) return;
  error.value='';
  if (file.size > 16000) { error.value='请选择本系统导出的恢复凭据文件。'; return; }
  try { const data = JSON.parse(await file.text()); if (data.format !== 'campus-print-guest-access' || typeof data.recovery_code !== 'string') throw new Error(); imported.value=data.recovery_code; }
  catch { error.value='凭据格式不正确，请选择本系统导出的 JSON 文件，或手动粘贴恢复码。'; }
  if (fileInput.value) fileInput.value.value='';
}
async function recover() {
  if (!confirmed.value || busy.value) return;
  busy.value='recover'; error.value='';
  try { const result=await api.guestRecover(imported.value.trim()); saveAccess(result.guest_id, imported.value.trim()); open.value=false; emit('recovered'); }
  catch(cause) { error.value=(cause as Error).message; }
  finally { busy.value=''; }
}
async function rotate() {
  if (!rotateConfirmed.value || busy.value) return;
  busy.value='rotate'; error.value='';
  try { const result=await api.guestRotate(); saveAccess(result.guest_id,result.recovery_code); rotateConfirmed.value=false; revealed.value=true; }
  catch(cause) { error.value=(cause as Error).message; }
  finally { busy.value=''; }
}
onMounted(()=>{ void ensureGuest().catch(()=>{}); });
</script>
<template>
  <button class="secondary-button" @click="open=true; error='' "><KeyRound :size="15" />访客凭据</button>
  <Teleport to="body"><div v-if="open" class="modal-backdrop" @click.self="open=false"><section class="order-modal access-modal" role="dialog" aria-modal="true" aria-labelledby="guest-title"><header class="modal-header"><div><span class="section-kicker">YOUR ACCESS KEY</span><h2 id="guest-title">备份与找回访客订单</h2></div><button class="icon-button" aria-label="关闭访客凭据" @click="open=false"><X :size="21" /></button></header><div class="modal-body"><div v-if="error" class="alert error-alert" role="alert">{{ error }}</div><div class="policy-note"><ShieldCheck :size="19" /><p>恢复凭据可访问你的订单和文件，请像密码一样妥善保存，不要公开或发给他人。仅凭订单号不能找回订单。</p></div><h3 class="minor-heading">备份当前访客</h3><p class="form-hint">清理浏览器、换手机或切换微信浏览器前，请先下载备份。</p><div v-if="guestAccess.recovery_code" class="credential-box"><code>{{ revealed ? guestAccess.recovery_code : 'CPG1-••••••••••••••••••••••••' }}</code><button class="text-button" @click="revealed=!revealed">{{ revealed ? '隐藏' : '显示' }}</button></div><button v-if="guestAccess.recovery_code" class="secondary-button full-width" @click="backup"><Download :size="16" />下载恢复凭据文件</button><p v-else class="form-hint">当前浏览器未保留恢复码。可以在下方重新生成一份；旧凭据将失效。</p><details class="access-rotate"><summary>重新生成恢复码</summary><label class="checkbox-row"><input v-model="rotateConfirmed" type="checkbox" /><span>我知道重新生成后，之前备份的恢复码会立即失效。</span></label><button class="secondary-button" :disabled="!rotateConfirmed || !!busy" @click="rotate"><LoaderCircle v-if="busy==='rotate'" class="spin" :size="15" />生成新恢复码</button></details><div class="form-divider" /><h3 class="minor-heading">恢复其他浏览器的访客订单</h3><input ref="fileInput" class="visually-hidden" type="file" accept=".json,application/json" @change="importFile" /><button class="secondary-button" @click="fileInput?.click()"><Upload :size="15" />选择备份文件</button><label class="form-label" for="recovery-code">或粘贴恢复码</label><textarea id="recovery-code" v-model="imported" rows="2" class="recovery-input" placeholder="CPG1-…" spellcheck="false" autocomplete="off" /><label class="checkbox-row"><input v-model="confirmed" type="checkbox" /><span>我已备份当前访客凭据；恢复成功后将切换身份，并清除当前页面草稿。</span></label><button class="primary-button full-width" :disabled="!confirmed || !imported.trim() || !!busy" @click="recover"><LoaderCircle v-if="busy==='recover'" class="spin" :size="16" />校验凭据并恢复订单</button></div></section></div></Teleport>
</template>
