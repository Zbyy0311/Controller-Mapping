export type Theme = 'light' | 'dark';

const storageKey = 'controller-mapping:theme:v1';
const listeners = new Set<() => void>();
let currentTheme: Theme = 'light';

function readTheme(): Theme {
  try { return localStorage.getItem(storageKey) === 'dark' ? 'dark' : 'light'; }
  catch { return 'light'; }
}

function applyTheme(theme: Theme) {
  currentTheme = theme;
  document.documentElement.dataset.theme = theme;
  listeners.forEach(listener => listener());
}

// Run before mounting either window so its first rendered screen uses the saved appearance.
export function initializeTheme() {
  applyTheme(readTheme());
  window.addEventListener('storage', event => {
    if (event.key === storageKey || event.key === null) applyTheme(readTheme());
  });
}

export function getTheme() { return currentTheme; }

export function subscribeTheme(listener: () => void) {
  listeners.add(listener);
  return () => { listeners.delete(listener); };
}

export function setTheme(theme: Theme) {
  // Switching still works for this session when persistent storage is unavailable.
  try { localStorage.setItem(storageKey, theme); } catch { /* Keep the in-memory preference. */ }
  applyTheme(theme);
}
