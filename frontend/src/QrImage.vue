<script setup lang="ts">
import { nextTick, ref, watch } from 'vue';
import QRCode from 'qrcode';
const props=withDefaults(defineProps<{value:string;label?:string;size?:number;allowDownload?:boolean}>(),{label:'使用手机扫描二维码',size:232,allowDownload:false});
const canvas=ref<HTMLCanvasElement>();const failed=ref(false);const loading=ref(true);let revision=0;
async function draw(){const current=++revision;failed.value=false;loading.value=true;await nextTick();if(!canvas.value||!props.value){loading.value=false;canvas.value?.getContext('2d')?.clearRect(0,0,canvas.value.width,canvas.value.height);return;}try{await QRCode.toCanvas(canvas.value,props.value,{width:props.size,margin:4,errorCorrectionLevel:'M',color:{dark:'#39205f',light:'#ffffff'}});}catch{if(current===revision)failed.value=true;}finally{if(current===revision)loading.value=false;}}
async function downloadPng(filename:string):Promise<boolean>{
  if(!props.allowDownload||!canvas.value||!props.value||failed.value||loading.value)return false;
  const exportCanvas=document.createElement('canvas');
  try{
    await QRCode.toCanvas(exportCanvas,props.value,{width:1024,margin:4,errorCorrectionLevel:'M',color:{dark:'#39205f',light:'#ffffff'}});
    const blob=await new Promise<Blob|null>(resolve=>exportCanvas.toBlob(resolve,'image/png'));
    if(!blob)return false;
    const url=URL.createObjectURL(blob);const link=document.createElement('a');link.href=url;link.download=filename;link.click();setTimeout(()=>URL.revokeObjectURL(url),1000);return true;
  }catch{return false;}finally{exportCanvas.width=0;exportCanvas.height=0;}
}
defineExpose({downloadPng});
watch(()=>props.value,draw,{immediate:true});watch(canvas,draw);
</script>
<template><div class="local-qr" :aria-busy="loading"><canvas v-show="!failed" ref="canvas" role="img" :aria-label="label" /><p v-if="failed" role="status">二维码暂时无法生成，请复制链接。</p><small>二维码在本机生成，无需第三方服务。</small></div></template>
