window.LandScan = (() => {
  const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({
    '&': '&amp;',
    '<': '&lt;',
    '>': '&gt;',
    '"': '&quot;',
  }[c]));

  function getCookie(name) {
    const parts = document.cookie ? document.cookie.split('; ') : [];
    for (const part of parts) {
      const idx = part.indexOf('=');
      if (idx > -1 && part.slice(0, idx) === name) {
        return decodeURIComponent(part.slice(idx + 1));
      }
    }
    return '';
  }

  async function ensureCsrf() {
    let tok = getCookie('landscan_csrf');
    if (tok) return tok;
    const r = await fetch('/api/auth/csrf', { credentials: 'same-origin' });
    const d = await r.json().catch(() => ({}));
    return d.csrf_token || getCookie('landscan_csrf');
  }

  async function apiFetch(url, opts = {}) {
    const method = (opts.method || 'GET').toUpperCase();
    const headers = Object.assign({}, opts.headers || {});
    if (method !== 'GET' && method !== 'HEAD') {
      const tok = await ensureCsrf();
      if (tok) headers['X-CSRF-Token'] = tok;
    }
    return fetch(url, Object.assign({}, opts, { headers, credentials: 'same-origin' }));
  }

  function applyTheme(mode) {
    const root = document.documentElement;
    if (mode === 'dark') root.setAttribute('data-theme', 'dark');
    else if (mode === 'light') root.setAttribute('data-theme', 'light');
    else root.removeAttribute('data-theme');
    if (mode === 'dark' || mode === 'light') localStorage.setItem('landscan_theme', mode);
    else localStorage.removeItem('landscan_theme');
  }

  function initThemeToggle(btnId) {
    const stored = localStorage.getItem('landscan_theme');
    if (stored === 'dark' || stored === 'light') applyTheme(stored);
    const btn = document.getElementById(btnId);
    if (!btn) return;
    const syncLabel = () => {
      const darkMedia = window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches;
      const cur = document.documentElement.getAttribute('data-theme') || (darkMedia ? 'dark' : 'light');
      btn.textContent = cur === 'dark' ? 'Paper mode' : 'Dark mode';
    };
    syncLabel();
    btn.addEventListener('click', () => {
      const darkMedia = window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches;
      const cur = document.documentElement.getAttribute('data-theme') || (darkMedia ? 'dark' : 'light');
      applyTheme(cur === 'dark' ? 'light' : 'dark');
      syncLabel();
    });
  }

  function toast(text, kind = '') {
    const box = document.getElementById('toasts');
    if (!box) return;
    const el = document.createElement('div');
    el.className = 'toast ' + kind;
    el.textContent = text;
    box.appendChild(el);
    setTimeout(() => {
      el.style.opacity = '0';
      el.style.transition = 'opacity 180ms';
      setTimeout(() => el.remove(), 200);
    }, 3200);
  }

  function bindModal(backdropId, onClose) {
    const el = document.getElementById(backdropId);
    if (!el) return { open: () => {}, close: () => {} };
    let prevFocus = null;
    const close = () => {
      el.classList.remove('open');
      if (prevFocus && typeof prevFocus.focus === 'function') prevFocus.focus();
      if (onClose) onClose();
    };
    const open = () => {
      prevFocus = document.activeElement;
      el.classList.add('open');
      const first = el.querySelector('button, input, a, select');
      if (first) first.focus();
    };
    el.addEventListener('click', e => { if (e.target === el) close(); });
    el.addEventListener('keydown', e => {
      if (e.key === 'Escape') { e.preventDefault(); close(); return; }
      if (e.key !== 'Tab') return;
      const focusable = Array.from(el.querySelectorAll('button:not([disabled]), input:not([disabled]), select:not([disabled]), a[href]'));
      if (!focusable.length) return;
      const first = focusable[0], last = focusable[focusable.length - 1];
      if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
      else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
    });
    return { open, close };
  }

  return { esc, apiFetch, ensureCsrf, initThemeToggle, toast, bindModal };
})();
