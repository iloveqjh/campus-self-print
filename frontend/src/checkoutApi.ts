import { connectedFetch } from './connectivity';
import type { CheckoutSnapshot, PaymentCapabilities } from './types';

export class CheckoutError extends Error { constructor(message:string,public status:number){super(message);this.name='CheckoutError';} }
export async function checkoutRequest(token:string,idempotencyKey?:string,signal?:AbortSignal):Promise<CheckoutSnapshot>{
  const response=await connectedFetch(idempotencyKey?'/api/checkout/pay-simulated':'/api/checkout',{method:idempotencyKey?'POST':'GET',headers:{Authorization:`Checkout ${token}`,...(idempotencyKey?{'Content-Type':'application/json'}:{})},body:idempotencyKey?JSON.stringify({idempotency_key:idempotencyKey}):undefined,referrerPolicy:'no-referrer',cache:'no-store',signal},15000);
  if(!response.ok){let message=response.status===410?'此付款会话已过期、撤销或不可用，请向发起人获取新链接。':response.status===429?'查询较频繁，请稍候再试。':'暂时无法获取付款结果，请稍候刷新确认。';try{const body=await response.json();if(typeof body.detail==='string'&&response.status!==410)message=body.detail;}catch{}throw new CheckoutError(message,response.status);}
  return await response.json();
}
export async function checkoutCapabilities(signal?:AbortSignal):Promise<PaymentCapabilities>{const response=await connectedFetch('/api/payment-capabilities',{referrerPolicy:'no-referrer',cache:'no-store',signal},10000);if(!response.ok)throw new Error('支付渠道状态暂时无法读取，请刷新后再试。');return await response.json();}
