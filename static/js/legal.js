(() => {
  const { initThemeToggle } = window.LandScan;
  initThemeToggle('themeBtn');
  if (location.pathname === '/terms') {
    const el = document.getElementById('terms');
    if (el) el.scrollIntoView({ behavior: 'smooth' });
  }
})();
