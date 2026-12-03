<script setup lang="ts">
import { nextTick, onBeforeUnmount, ref, watch } from 'vue';
import { ChevronLeft, ChevronRight, Download, FileText, LoaderCircle, RefreshCw } from '@lucide/vue';
import type { PDFDocumentProxy, RenderTask } from 'pdfjs-dist';
import pdfWorkerUrl from 'pdfjs-dist/legacy/build/pdf.worker.min.mjs?url';
import { documentBytes } from './api';

const props = defineProps<{ url: string; name?: string; final?: boolean; converted?: boolean; admin?: boolean; compact?: boolean }>();
const emit = defineEmits<{ settled: [] }>();
const canvas = ref<HTMLCanvasElement>();
const loading = ref(false);
const error = ref('');
const pageNumber = ref(1);
const pageCount = ref(0);
let document: PDFDocumentProxy | undefined;
let renderTask: RenderTask | undefined;
let controller: AbortController | undefined;
const downloadUrl = ref('');
let revision = 0;
let renderRevision = 0;

async function renderPage() {
  const currentDocument = document;
  if (!currentDocument || !canvas.value) return;
  const ownRender = ++renderRevision;
  try {
    if (renderTask) {
      renderTask.cancel();
      try { await renderTask.promise; } catch { /* A changed page supersedes the previous render. */ }
    }
    const page = await currentDocument.getPage(pageNumber.value);
    if (ownRender !== renderRevision || document !== currentDocument || !canvas.value) return;
    const scale = Math.min(2, window.devicePixelRatio || 1);
    const viewport = page.getViewport({ scale: 0.85 * scale });
    canvas.value.width = viewport.width;
    canvas.value.height = viewport.height;
    renderTask = page.render({ canvas: canvas.value, viewport });
    await renderTask.promise;
    if (ownRender === renderRevision) error.value = '';
  } catch (cause) {
    if (ownRender === renderRevision && (cause as Error).name !== 'RenderingCancelledException') {
      error.value = '这一页暂时无法显示，可重新加载或下载 PDF 查看。';
    }
  }
}

async function load() {
  const ownRevision = ++revision;
  renderRevision++;
  controller?.abort();
  const fetchController = new AbortController();
  controller = fetchController;
  renderTask?.cancel();
  const previousDocument = document;
  document = undefined;
  pageNumber.value = 1;
  pageCount.value = 0;
  error.value = '';
  loading.value = true;
  if (downloadUrl.value) URL.revokeObjectURL(downloadUrl.value);
  downloadUrl.value = '';
  try {
    await previousDocument?.loadingTask.destroy();
    if (revision !== ownRevision) return;
    const bytes = await documentBytes(props.url, fetchController.signal, props.admin);
    if (revision !== ownRevision) return;
    downloadUrl.value = URL.createObjectURL(new Blob([bytes.slice().buffer], { type: 'application/pdf' }));
    const { getDocument, GlobalWorkerOptions } = await import('pdfjs-dist/legacy/build/pdf.mjs');
    if (revision !== ownRevision) return;
    GlobalWorkerOptions.workerSrc = pdfWorkerUrl;
    const loaded = await getDocument({ data: bytes }).promise;
    if (revision !== ownRevision) { await loaded.loadingTask.destroy(); return; }
    document = loaded;
    pageCount.value = loaded.numPages;
    await renderPage();
  } catch (cause) {
    if (revision === ownRevision && !fetchController.signal.aborted) {
      error.value = downloadUrl.value ? '手机暂时无法显示打印预览，可重新加载或下载 PDF 查看。' : '打印预览未加载，请检查网络后重试。';
    }
  } finally {
    if (revision === ownRevision) {
      loading.value = false;
      await nextTick();
      if (revision === ownRevision) emit('settled');
    }
  }
}

function download() {
  if (!downloadUrl.value) return;
  const link = window.document.createElement('a');
  link.href = downloadUrl.value;
  const name = props.name || '打印文件.pdf';
  link.download = name.toLowerCase().endsWith('.pdf') ? name : `${name.replace(/\.[^.]+$/, '')}.pdf`;
  link.click();
}

watch(() => props.url, load, { immediate: true });
watch(pageNumber, renderPage);
watch(canvas, () => { if (document) void renderPage(); });
onBeforeUnmount(() => {
  revision++;
  renderRevision++;
  controller?.abort();
  renderTask?.cancel();
  void document?.loadingTask.destroy();
  if (downloadUrl.value) URL.revokeObjectURL(downloadUrl.value);
});
</script>

<template>
  <div class="pdf-preview">
    <div class="preview-topline">
      <span><FileText :size="15" />{{ final ? '最终打印预览' : converted ? '文件打印预览' : '原始文档预览' }}</span>
      <button class="icon-button" title="下载预览文件" aria-label="下载预览文件" :disabled="!downloadUrl" @click="download"><Download :size="16" /></button>
    </div>
    <div class="paper-stage" :aria-busy="loading">
      <div v-if="loading" class="preview-message" role="status"><LoaderCircle :size="25" class="spin" /><span>正在加载打印预览</span></div>
      <div v-else-if="error" class="preview-message" role="alert"><FileText :size="28" /><span>{{ error }}</span><button class="text-button" @click="load"><RefreshCw :size="14" />重新加载</button><button v-if="downloadUrl" class="text-button" @click="download"><Download :size="14" />下载 PDF</button></div>
      <canvas ref="canvas" v-show="!loading && !error" aria-label="PDF 页面预览" />
    </div>
    <div v-if="pageCount" class="preview-pagination">
      <button class="icon-button" aria-label="上一页" :disabled="pageNumber <= 1 || loading" @click="pageNumber--"><ChevronLeft :size="17" /></button>
      <span>第 {{ pageNumber }} / {{ pageCount || '—' }} 页</span>
      <button class="icon-button" aria-label="下一页" :disabled="pageNumber >= pageCount || loading" @click="pageNumber++"><ChevronRight :size="17" /></button>
    </div>
    <p v-if="final && !compact" class="preview-note">预览、计价和执行使用同一份最终 PDF。</p>
  </div>
</template>
