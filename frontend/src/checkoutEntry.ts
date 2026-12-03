// This module is imported before the application and never persists the secret.
let entryToken='';
let revision=0;
const listeners=new Set<()=>void>();
const isCheckout=()=>window.location.pathname.replace(/\/$/,'')==='/checkout';
function captureEntry(){
  if(!isCheckout()){entryToken='';return;}
  const fragment=window.location.hash.slice(1);
  window.history.replaceState(window.history.state,'',window.location.pathname);
  entryToken=/^[A-Za-z0-9_-]{20,200}$/.test(fragment)?fragment:'';
  revision++;
  for(const listener of listeners)listener();
}
window.addEventListener('popstate',captureEntry);
window.addEventListener('hashchange',event=>{
  if(!isCheckout())return;
  // Some browsers emit popstate followed by hashchange for the same traversal.
  // The first handler already removed the secret: do not overwrite it with ''.
  if(!window.location.hash&&new URL(event.newURL).hash)return;
  captureEntry();
});
captureEntry();
export function checkoutEntryRevision(){return revision;}
export function subscribeCheckoutEntry(listener:()=>void){listeners.add(listener);return()=>listeners.delete(listener);}
export function consumeCheckoutToken(){const token=entryToken;entryToken='';return token;}
