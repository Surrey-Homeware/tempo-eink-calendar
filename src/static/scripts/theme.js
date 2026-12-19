// Colour theme: "light" (default), "dark" or "system" (follows the device/browser setting).
// The choice is kept in this browser's localStorage, so it applies to every page of the web UI.
// Load this in <head> so the theme is applied before the page paints (no flash of the wrong theme).
(function () {
  const KEY = 'tempo-theme';
  const dark = window.matchMedia ? window.matchMedia('(prefers-color-scheme: dark)') : null;

  function choice() {
    try { return localStorage.getItem(KEY) || 'light'; } catch (e) { return 'light'; }
  }

  function apply() {
    const c = choice();
    const useDark = c === 'dark' || (c === 'system' && dark && dark.matches);
    document.documentElement.setAttribute('data-theme', useDark ? 'dark' : 'light');
  }

  window.setTheme = function (value) {
    try { localStorage.setItem(KEY, value); } catch (e) { /* storage blocked: applies until reload */ }
    apply();
  };
  window.getThemeChoice = choice;

  apply();
  if (dark && dark.addEventListener) dark.addEventListener('change', apply);
})();
