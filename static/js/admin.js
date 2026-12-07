(() => {
  const { esc, apiFetch, initThemeToggle } = window.LandScan;
  initThemeToggle('themeBtn');
  const $ = id => document.getElementById(id);

  async function load() {
    const r = await apiFetch('/api/admin/overview');
    if (r.status === 401 || r.status === 403) { location.href = '/app'; return; }
    const d = await r.json();
    $('stats').innerHTML = `
      <div class="stat"><div class="mono-label">Registered users</div><div class="num mono">${d.users}</div></div>
      <div class="stat"><div class="mono-label">Guest visitors</div><div class="num mono">${d.guests}</div></div>
      <div class="stat"><div class="mono-label">Saved plots</div><div class="num mono">${d.saved_reports}</div></div>
      <div class="stat"><div class="mono-label">Training labels</div><div class="num mono">${d.labels}</div></div>
    `;
    $('usersBody').innerHTML = d.recent_users.map(u => `
      <tr><td>${esc(u.name)}</td><td class="mut mono" style="font-size:12px">${esc(u.email)}</td><td><span class="role-tag">${esc(u.role)}</span></td></tr>
    `).join('') || '<tr><td colspan="3" class="mut">No accounts yet.</td></tr>';
    $('logsBody').innerHTML = d.recent_logs.map(l => `
      <tr><td class="mono" style="font-size:12px"><b>${esc(l.action)}</b></td><td class="mut">${esc(l.detail)}</td><td class="mut mono" style="font-size:12px">${esc(l.ip)}</td></tr>
    `).join('') || '<tr><td colspan="3" class="mut">No activity recorded yet.</td></tr>';
  }

  $('reindexBtn').addEventListener('click', async () => {
    const btn = $('reindexBtn');
    btn.disabled = true;
    btn.textContent = 'Reindexing...';
    const box = $('msgBox');
    try {
      const r = await apiFetch('/api/reindex', { method: 'POST' });
      const d = await r.json();
      if (!r.ok) throw new Error(d.detail || 'Could not reindex labels.');
      box.className = 'alert-box alert-ok';
      box.textContent = `Reindexed ${d.reindexed} labels.`;
      box.style.display = 'block';
      load();
    } catch (e) {
      box.className = 'alert-box alert-err';
      box.textContent = e.message;
      box.style.display = 'block';
    } finally {
      btn.disabled = false;
      btn.textContent = 'Reindex stale labels';
    }
  });

  load();
})();
