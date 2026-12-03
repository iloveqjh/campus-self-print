export const palettes = {
  campus: '校园紫',
  forest: '森林绿',
  ocean: '海湾蓝',
  midnight: '夜幕紫',
  custom: '自定义',
} as const;

export type Palette = keyof typeof palettes;
type ThemePreference = { palette: Palette; accent: string };

const storageKey = 'campus-print-theme-v1';
const defaultTheme: ThemePreference = { palette: 'campus', accent: '#ca5599' };

export function loadTheme(): ThemePreference {
  try {
    const saved = JSON.parse(localStorage.getItem(storageKey) ?? 'null');
    return {
      palette: typeof saved?.palette === 'string' && Object.prototype.hasOwnProperty.call(palettes, saved.palette)
        ? saved.palette : defaultTheme.palette,
      accent: typeof saved?.accent === 'string' && /^#[0-9a-f]{6}$/i.test(saved.accent)
        ? saved.accent.toLowerCase() : defaultTheme.accent,
    };
  } catch {
    return defaultTheme;
  }
}

function blendColor(accent: string, target: string, weight: number): string {
  const byte = (hex: string, offset: number) => Number.parseInt(hex.slice(offset, offset + 2), 16);
  const channels = [1, 3, 5].map(offset => Math.round(byte(accent, offset) * (1 - weight) + byte(target, offset) * weight));
  return `#${channels.map(value => value.toString(16).padStart(2, '0')).join('')}`;
}

export function applyTheme(preference: ThemePreference, persist = true) {
  const { palette, accent } = preference;
  const root = document.documentElement;
  const light = (weight: number) => blendColor(accent, '#ffffff', weight);
  const deep = (weight: number) => blendColor(accent, '#191724', weight);
  const custom = {
    accent,
    paper: light(.94),
    soft: light(.87),
    hover: light(.82),
    line: light(.77),
    primary: deep(.65),
    pressed: deep(.78),
    hero: deep(.78),
    focus: deep(.59),
    chart: deep(.58),
    emphasis: light(.80),
  };

  for (const [name, value] of Object.entries(custom)) root.style.setProperty(`--custom-${name}`, value);
  root.dataset.theme = palette;
  document.querySelector('meta[name="theme-color"]')?.setAttribute('content', getComputedStyle(root).getPropertyValue('--paper').trim());

  if (persist) {
    try {
      localStorage.setItem(storageKey, JSON.stringify(preference));
    } catch {
      // The selected colors still work for the open page if browser storage is blocked.
    }
  }
}
