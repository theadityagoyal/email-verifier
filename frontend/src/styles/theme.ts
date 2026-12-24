import { useMemo, useSyncExternalStore } from 'react';

export type Theme = {
  background: string;
  surface: string;
  foreground: string;
  primary: string;
  secondary: string;
  accent: string;
  muted: string;
  border: string;
  success: string;
  error: string;
  warning: string;
  info: string;
};

// Reads the actual computed CSS custom properties (defined once in
// index.css) at call time, so JS (recharts/SVG props that can't take a
// `var(--x)` string in every context) always matches the CSS that's
// actually painted — no second hand-written copy to drift out of sync.
const CSS_VAR_KEYS: (keyof Theme)[] = [
  'background', 'surface', 'foreground', 'primary', 'secondary',
  'accent', 'muted', 'border', 'success', 'error', 'warning', 'info',
];

function readThemeFromCSS(): Theme {
  const styles = getComputedStyle(document.documentElement);
  const theme = {} as Theme;
  for (const key of CSS_VAR_KEYS) {
    const value = styles.getPropertyValue(`--${key}`).trim();
    theme[key] = value || '#000000';
  }
  return theme;
}

function isDark() {
  return document.documentElement.classList.contains('dark');
}

function subscribe(listener: () => void) {
  const sync = (event: StorageEvent) => {
    if (event.key === 'theme') {
      document.documentElement.classList.toggle('dark', event.newValue === 'dark');
      listener();
    }
  };
  window.addEventListener('storage', sync);
  window.addEventListener('themechange', listener);
  return () => {
    window.removeEventListener('storage', sync);
    window.removeEventListener('themechange', listener);
  };
}

export function toggleTheme() {
  const dark = document.documentElement.classList.toggle('dark');
  window.dispatchEvent(new Event('themechange'));
  try {
    localStorage.setItem('theme', dark ? 'dark' : 'light');
  } catch {
    // The theme still applies when browser storage is unavailable.
  }
}

export function useTheme() {
  const dark = useSyncExternalStore(subscribe, isDark);
  return useMemo(() => ({ ...readThemeFromCSS(), dark }), [dark]);
}
