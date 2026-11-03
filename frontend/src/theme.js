export function initialTheme() {
  try {
    const saved = localStorage.getItem('encar-theme')
    if (saved === 'light' || saved === 'dark') return saved
  } catch { /* Storage can be disabled by the browser. */ }
  return window.matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark'
}

export function applyTheme(theme) {
  document.documentElement.dataset.theme = theme
  try { localStorage.setItem('encar-theme', theme) } catch { /* Keep the in-memory choice. */ }
}
