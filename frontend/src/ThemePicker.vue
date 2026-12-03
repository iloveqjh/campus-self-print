<script setup lang="ts">
import { ref, onMounted, onBeforeUnmount } from 'vue';
import { Palette as PaletteIcon } from '@lucide/vue';
import { applyTheme, loadTheme, palettes, type Palette } from './theme';

const preference = ref(loadTheme());
const picker = ref<HTMLDetailsElement>();
const trigger = ref<HTMLElement>();
applyTheme(preference.value, false);

function selectPalette(palette: Palette) {
  preference.value = { ...preference.value, palette };
  applyTheme(preference.value);
}

function pickAccent(event: Event) {
  const accent = (event.target as HTMLInputElement).value;
  if (!/^#[0-9a-f]{6}$/i.test(accent)) return;
  preference.value = { palette: 'custom', accent };
  applyTheme(preference.value);
}

function closePicker(event: PointerEvent) {
  if (picker.value?.open && event.target instanceof Node && !picker.value.contains(event.target)) {
    picker.value.open = false;
  }
}

function closeFromKeyboard() {
  if (!picker.value?.open) return;
  picker.value.open = false;
  trigger.value?.focus();
}

onMounted(() => document.addEventListener('pointerdown', closePicker));
onBeforeUnmount(() => document.removeEventListener('pointerdown', closePicker));
</script>

<template>
  <details ref="picker" class="theme-picker" @keydown.escape.stop.prevent="closeFromKeyboard">
    <summary ref="trigger" class="theme-trigger"><PaletteIcon :size="16" />配色</summary>
    <div class="theme-panel">
      <fieldset>
        <legend>配色主题</legend>
        <div class="theme-choices">
          <label v-for="(name, palette) in palettes" :key="palette" class="theme-choice" :class="{ selected: preference.palette === palette }">
            <input type="radio" name="campus-print-theme" :value="palette" :checked="preference.palette === palette" @change="selectPalette(palette)" />
            <span class="theme-swatches" :data-palette="palette" aria-hidden="true"><i></i><i></i><i></i></span>
            {{ name }}
          </label>
        </div>
      </fieldset>
      <div class="custom-accent">
        <label for="theme-accent">自定义主题色</label>
        <span>
          <input id="theme-accent" type="color" :value="preference.accent" aria-describedby="theme-hex" @input="pickAccent" />
          <code id="theme-hex">{{ preference.accent.toUpperCase() }}</code>
        </span>
      </div>
    </div>
  </details>
</template>
