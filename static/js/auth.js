(() => {
  const { apiFetch, initThemeToggle } = window.LandScan;
  initThemeToggle('themeBtn');

  function bindPwToggle(btnId, inputId) {
    const btn = document.getElementById(btnId);
    const inp = document.getElementById(inputId);
    if (!btn || !inp) return;
    btn.addEventListener('click', () => {
      const show = inp.type === 'password';
      inp.type = show ? 'text' : 'password';
      btn.textContent = show ? 'Hide' : 'Show';
    });
  }

  bindPwToggle('togglePw', 'password');
  bindPwToggle('toggleNewPw', 'newPassword');

  function showErr(id, msg) {
    const el = document.getElementById(id);
    if (!el) return;
    el.textContent = msg;
    el.style.display = msg ? 'block' : 'none';
  }

  function setFieldErr(id, msg) {
    const el = document.getElementById(id);
    if (el) el.textContent = msg || '';
  }

  // ---------- Login page ----------
  const loginForm = document.getElementById('loginForm');
  if (loginForm) {
    const params = new URLSearchParams(location.search);
    const nextPath = params.get('next') || '/app';
    let needsTotp = false;

    loginForm.addEventListener('submit', async e => {
      e.preventDefault();
      showErr('errBox', '');
      setFieldErr('emailErr', '');
      setFieldErr('pwErr', '');
      const email = document.getElementById('email').value.trim();
      const password = document.getElementById('password').value;
      const totpInput = document.getElementById('totpCode');
      const totp_code = needsTotp && totpInput ? totpInput.value.trim() : null;

      if (!email) { setFieldErr('emailErr', 'Enter your email address.'); return; }
      if (!password) { setFieldErr('pwErr', 'Enter your password.'); return; }

      const btn = document.getElementById('submitBtn');
      btn.disabled = true;
      btn.textContent = 'Signing in...';
      try {
        const body = { email, password, next: nextPath };
        if (totp_code) body.totp_code = totp_code;
        const r = await apiFetch('/api/auth/login', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(body),
        });
        const d = await r.json().catch(() => ({}));
        if (r.status === 403 && d.totp_required) {
          needsTotp = true;
          const wrap = document.getElementById('totpWrap');
          if (wrap) wrap.style.display = 'block';
          if (totpInput) totpInput.focus();
          btn.disabled = false;
          btn.textContent = 'Verify code and sign in';
          return;
        }
        if (!r.ok) throw new Error(typeof d.detail === 'string' ? d.detail : 'Email or password is incorrect.');
        location.href = d.next || '/app';
      } catch (err) {
        showErr('errBox', err.message);
        btn.disabled = false;
        btn.textContent = needsTotp ? 'Verify code and sign in' : 'Sign in';
      }
    });

    const guestBtn = document.getElementById('guestBtn');
    if (guestBtn) {
      guestBtn.addEventListener('click', async () => {
        showErr('errBox', '');
        guestBtn.disabled = true;
        guestBtn.textContent = 'Opening guest workspace...';
        try {
          const r = await apiFetch('/api/auth/guest', { method: 'POST' });
          const d = await r.json().catch(() => ({}));
          if (!r.ok) throw new Error(typeof d.detail === 'string' ? d.detail : 'Could not open guest workspace.');
          location.href = d.next || '/app';
        } catch (err) {
          showErr('errBox', err.message);
          guestBtn.disabled = false;
          guestBtn.textContent = 'Continue with guest workspace';
        }
      });
    }
  }

  // ---------- Signup page ----------
  const signupForm = document.getElementById('signupForm');
  if (signupForm) {
    const pwInp = document.getElementById('password');
    const pwFill = document.getElementById('pwFill');
    const pwHint = document.getElementById('pwHint');

    function scorePw(v) {
      if (!v) return 0;
      let pts = 1;
      if (v.length >= 10) pts++;
      if (v.length >= 14) pts++;
      if (new Set(v.toLowerCase()).size >= 6 && /\s|[^a-zA-Z0-9]|\d/.test(v)) pts++;
      return pts;
    }

    if (pwInp && pwFill && pwHint) {
      pwInp.addEventListener('input', () => {
        const sc = scorePw(pwInp.value);
        const widths = ['0%', '25%', '55%', '80%', '100%'];
        const cols = ['transparent', 'var(--risk-high)', 'var(--risk-med)', 'var(--moss)', 'var(--risk-low)'];
        const labels = [
          'Use at least 10 characters. Long passphrases work best.',
          'Too short. Use at least 10 characters.',
          'Acceptable length. Adding a few more words makes it stronger.',
          'Strong passphrase.',
          'Very strong passphrase.'
        ];
        pwFill.style.width = widths[sc];
        pwFill.style.backgroundColor = cols[sc];
        pwHint.textContent = labels[sc];
      });
    }

    signupForm.addEventListener('submit', async e => {
      e.preventDefault();
      showErr('errBox', '');
      setFieldErr('nameErr', '');
      setFieldErr('emailErr', '');
      setFieldErr('pwErr', '');
      const name = document.getElementById('name').value.trim();
      const email = document.getElementById('email').value.trim();
      const password = pwInp.value;
      if (name.length < 2) { setFieldErr('nameErr', 'Enter at least 2 characters.'); return; }
      if (!email) { setFieldErr('emailErr', 'Enter your email address.'); return; }
      if (password.length < 10) { setFieldErr('pwErr', 'Use at least 10 characters.'); return; }

      const btn = document.getElementById('submitBtn');
      btn.disabled = true;
      btn.textContent = 'Creating account...';
      try {
        const r = await apiFetch('/api/auth/signup', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ name, email, password }),
        });
        const d = await r.json().catch(() => ({}));
        if (!r.ok) throw new Error(typeof d.detail === 'string' ? d.detail : 'Could not create account.');
        location.href = d.next || '/app';
      } catch (err) {
        showErr('errBox', err.message);
        btn.disabled = false;
        btn.textContent = 'Create account';
      }
    });
  }

  // ---------- Forgot / Reset password screens ----------
  const forgotForm = document.getElementById('forgotForm');
  const resetForm = document.getElementById('resetForm');
  if (forgotForm && resetForm) {
    const params = new URLSearchParams(location.search);
    const token = params.get('token');
    const stepReq = document.getElementById('stepRequest');
    const stepSent = document.getElementById('stepSent');
    const stepReset = document.getElementById('stepReset');
    const stepDone = document.getElementById('stepDone');

    if (token) {
      stepReq.style.display = 'none';
      stepReset.style.display = 'block';
    }

    forgotForm.addEventListener('submit', async e => {
      e.preventDefault();
      showErr('errBox', '');
      const email = document.getElementById('resetEmail').value.trim();
      if (!email) { setFieldErr('resetEmailErr', 'Enter your email address.'); return; }
      const btn = document.getElementById('reqBtn');
      btn.disabled = true;
      try {
        const r = await apiFetch('/api/auth/forgot', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ email }),
        });
        const d = await r.json().catch(() => ({}));
        if (!r.ok) throw new Error(typeof d.detail === 'string' ? d.detail : 'Unable to process request.');
        stepReq.style.display = 'none';
        stepSent.style.display = 'block';
        if (d.dev_reset_url) {
          const preview = document.getElementById('devResetPreview');
          if (preview) {
            preview.style.display = 'block';
            preview.querySelector('a').href = d.dev_reset_url;
          }
        }
      } catch (err) {
        showErr('errBox', err.message);
        btn.disabled = false;
      }
    });

    resetForm.addEventListener('submit', async e => {
      e.preventDefault();
      showErr('errBox', '');
      const password = document.getElementById('newPassword').value;
      if (password.length < 10) { setFieldErr('newPwErr', 'Use at least 10 characters.'); return; }
      const btn = document.getElementById('resetBtn');
      btn.disabled = true;
      try {
        const r = await apiFetch('/api/auth/reset', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ token, password }),
        });
        const d = await r.json().catch(() => ({}));
        if (!r.ok) throw new Error(typeof d.detail === 'string' ? d.detail : 'Reset link is invalid or expired.');
        stepReset.style.display = 'none';
        stepDone.style.display = 'block';
      } catch (err) {
        showErr('errBox', err.message);
        btn.disabled = false;
      }
    });
  }
})();
