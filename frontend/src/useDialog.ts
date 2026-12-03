import { nextTick, onBeforeUnmount, watch, type Ref } from 'vue';

export function useDialog(open: Readonly<Ref<boolean>>, close: () => void) {
  let previous: HTMLElement | null = null;
  let overflow = '';
  const keydown = (event: KeyboardEvent) => {
    if (!open.value) return;
    const dialogs = document.querySelectorAll<HTMLElement>('[role="dialog"]');
    const dialog = dialogs[dialogs.length - 1];
    if (!dialog) return;
    if (event.key === 'Escape') { event.preventDefault(); close(); }
    if (event.key !== 'Tab') return;
    const controls = [...dialog.querySelectorAll<HTMLElement>('button:not(:disabled), input:not(:disabled), textarea:not(:disabled), select:not(:disabled), a[href], [tabindex="0"]')].filter(element => element.offsetParent !== null);
    const first = controls[0]; const last = controls[controls.length - 1];
    if (!first) { event.preventDefault(); dialog.focus(); return; }
    if (event.shiftKey && (document.activeElement === first || !dialog.contains(document.activeElement))) { event.preventDefault(); last?.focus(); }
    else if (!event.shiftKey && (document.activeElement === last || !dialog.contains(document.activeElement))) { event.preventDefault(); first.focus(); }
  };
  watch(open, async value => {
    if (value) { previous = document.activeElement as HTMLElement; overflow = document.body.style.overflow; document.body.style.overflow = 'hidden'; await nextTick(); document.querySelector<HTMLElement>('[role="dialog"] button')?.focus(); }
    else { document.body.style.overflow = overflow; previous?.focus(); }
  });
  window.addEventListener('keydown', keydown);
  onBeforeUnmount(() => { window.removeEventListener('keydown', keydown); if (open.value) document.body.style.overflow = overflow; });
}
