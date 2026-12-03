import { reactive } from 'vue';
import { api } from './api';

const key = 'campus-print-guest-access-v1';
function stored(): { guest_id: string; recovery_code: string } {
  try { return JSON.parse(localStorage.getItem(key) || '{}'); } catch { return {guest_id:'', recovery_code:''}; }
}
export const guestAccess = reactive({ guest_id: stored().guest_id || '', recovery_code: stored().recovery_code || '', ready: false });
let pending: Promise<void> | undefined;
export function saveAccess(guest_id: string, recovery_code: string) {
  guestAccess.guest_id = guest_id;
  guestAccess.recovery_code = recovery_code;
  localStorage.setItem(key, JSON.stringify({guest_id, recovery_code}));
}
export async function ensureGuest() {
  if (guestAccess.ready) return;
  if (pending) return pending;
  pending = (async () => {
    const profile = await api.guestSession();
    saveAccess(profile.guest_id, profile.recovery_code || (guestAccess.guest_id === profile.guest_id ? guestAccess.recovery_code : ''));
    guestAccess.ready = true;
  })();
  try { await pending; } finally { pending = undefined; }
}
