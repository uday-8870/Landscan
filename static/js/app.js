(() => {
  const { esc, apiFetch, initThemeToggle, toast, bindModal } = window.LandScan;
  const $ = id => document.getElementById(id);

  initThemeToggle('themeBtn');

  const COL = { lake_bed: '#5D7D8C', encroachment: '#A5402C', unapproved_layout: '#BF8A2A', clean: '#4C7A47', hotspot: '#5F7B57' };
  const COVER_COL = { water: '#5D7D8C', crops: '#7D8E5D', grass: '#9CA66F', trees: '#4C7A47', bare: '#C2AE87', built: '#9A6E53', shrub: '#8D9368' };
  const COVER_LABEL = { flooded_veg: 'flooded', unknown: 'n/a' };
  const fmt = (v, u = '', n = 0) => v == null ? 'n/a' : v.toFixed(n) + u;

  // ---------- Modals & Drawers ----------
  const savedDrawer = bindModal('savedBackdrop');
  const deleteModal = bindModal('delBackdrop');
  const settingsModal = bindModal('settingsBackdrop');
  let pendingDeleteId = null;

  $('openSavedBtn').addEventListener('click', () => {
    savedDrawer.open();
    loadSaved();
  });
  $('closeSavedBtn').addEventListener('click', () => savedDrawer.close());
  $('cancelDelBtn').addEventListener('click', () => {
    pendingDeleteId = null;
    deleteModal.close();
  });
  $('confirmDelBtn').addEventListener('click', async () => {
    if (!pendingDeleteId) return;
    const id = pendingDeleteId;
    pendingDeleteId = null;
    deleteModal.close();
    try {
      await api('/api/saved/' + encodeURIComponent(id), { method: 'DELETE' });
      toast('Saved plot removed');
      loadSaved();
    } catch (err) {
      toast(err.message, 'err');
    }
  });

  // ---------- User session & Settings ----------
  let currentUser = null;
  async function loadMe() {
    try {
      const r = await apiFetch('/api/auth/me');
      if (r.status === 401) { location.href = '/login?next=/app'; return; }
      const d = await r.json();
      currentUser = d.user;
      $('userName').textContent = currentUser.name.split(' ')[0];
      $('menuFull').textContent = currentUser.name;
      $('menuEmail').textContent = currentUser.role === 'guest' ? 'Temporary guest session' : currentUser.email;
      if (currentUser.role === 'admin') $('adminLink').style.display = 'block';
      if (currentUser.role === 'guest') $('guestNote').style.display = 'block';
      syncSettingsUI();
    } catch (e) {}
  }

  function syncSettingsUI() {
    if (!currentUser) return;
    $('setEmail').textContent = currentUser.email;
    $('setVerified').textContent = currentUser.email_verified ? 'Verified' : 'Unverified';
    $('resendVerifyBtn').style.display = (!currentUser.email_verified && currentUser.role !== 'guest') ? 'inline-flex' : 'none';
    $('totpStatus').textContent = currentUser.totp_enabled ? 'Enabled' : 'Off';
    $('totpSetupBtn').style.display = (!currentUser.totp_enabled && currentUser.role !== 'guest') ? 'inline-flex' : 'none';
    $('totpDisableBox').style.display = currentUser.totp_enabled ? 'block' : 'none';
  }

  loadMe();

  $('userBtn').addEventListener('click', e => {
    e.stopPropagation();
    const open = $('userMenu').classList.toggle('open');
    $('userBtn').setAttribute('aria-expanded', open ? 'true' : 'false');
  });
  $('openSettingsBtn').addEventListener('click', () => {
    $('userMenu').classList.remove('open');
    settingsModal.open();
  });
  $('closeSettingsBtn').addEventListener('click', () => settingsModal.close());

  document.addEventListener('click', e => {
    if (!$('userMenu').contains(e.target) && e.target !== $('userBtn')) $('userMenu').classList.remove('open');
    if (!$('search').contains(e.target)) $('sres').style.display = 'none';
    if (!$('radPop').contains(e.target) && !$('toolCircle').contains(e.target)) $('radPop').classList.remove('open');
  });

  $('logoutBtn').addEventListener('click', async () => {
    await apiFetch('/api/auth/logout', { method: 'POST' });
    location.href = '/';
  });

  // Settings actions: Resend verify, Change password, 2FA, Export, Delete account
  $('resendVerifyBtn').addEventListener('click', async () => {
    try {
      const r = await api('/api/auth/verify/request', { method: 'POST' });
      toast(r.sent ? 'Verification link sent' : 'Verification link logged on server', 'ok');
    } catch (e) { toast(e.message, 'err'); }
  });

  $('changePwForm').addEventListener('submit', async e => {
    e.preventDefault();
    try {
      await api('/api/auth/change-password', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          current_password: $('curPw').value,
          new_password: $('newPw').value,
        }),
      });
      $('curPw').value = '';
      $('newPw').value = '';
      toast('Password updated', 'ok');
    } catch (err) { toast(err.message, 'err'); }
  });

  $('totpSetupBtn').addEventListener('click', async () => {
    try {
      const d = await api('/api/auth/2fa/setup', { method: 'POST' });
      $('totpSecretOut').textContent = d.secret;
      $('totpEnableBox').style.display = 'block';
    } catch (err) { toast(err.message, 'err'); }
  });

  $('totpEnableBtn').addEventListener('click', async () => {
    try {
      await api('/api/auth/2fa/enable', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ code: $('totpConfirmInp').value.trim() }),
      });
      $('totpEnableBox').style.display = 'none';
      $('totpConfirmInp').value = '';
      toast('Two factor authentication enabled', 'ok');
      loadMe();
    } catch (err) { toast(err.message, 'err'); }
  });

  $('totpDisableBtn').addEventListener('click', async () => {
    try {
      await api('/api/auth/2fa/disable', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ password: $('totpDisPw').value }),
      });
      $('totpDisPw').value = '';
      toast('Two factor authentication turned off');
      loadMe();
    } catch (err) { toast(err.message, 'err'); }
  });

  $('exportAcctBtn').addEventListener('click', () => {
    window.open('/api/account/export');
  });

  $('deleteAcctBtn').addEventListener('click', async () => {
    try {
      await api('/api/account', {
        method: 'DELETE',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ password: $('delAcctPw').value }),
      });
      location.href = '/';
    } catch (err) { toast(err.message, 'err'); }
  });

  // ---------- Mobile 3-snap draggable bottom sheet ----------
  const sideEl = $('side');
  const snaps = ['snap-low', 'snap-mid', 'snap-high'];
  let snapIdx = 1;
  function applySnap(idx) {
    snapIdx = Math.max(0, Math.min(2, idx));
    sideEl.classList.remove(...snaps);
    sideEl.classList.add(snaps[snapIdx]);
  }
  let dragStartY = null;
  $('sheetHandle').addEventListener('pointerdown', e => {
    dragStartY = e.clientY;
    $('sheetHandle').setPointerCapture(e.pointerId);
  });
  $('sheetHandle').addEventListener('pointerup', e => {
    if (dragStartY == null) return;
    const dy = e.clientY - dragStartY;
    dragStartY = null;
    if (dy < -30) applySnap(snapIdx + 1);
    else if (dy > 30) applySnap(snapIdx - 1);
    else applySnap((snapIdx + 1) % 3);
  });

  // ---------- Map + basemaps + scale bar + coordinate readout ----------
  const map = L.map('map', { zoomControl: true }).setView([17.385, 78.4867], 11);
  const sat = L.tileLayer('https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}', { maxZoom: 19, attribution: 'Imagery Esri' });
  const places = L.tileLayer('https://server.arcgisonline.com/ArcGIS/rest/services/Reference/World_Boundaries_and_Places/MapServer/tile/{z}/{y}/{x}', { maxZoom: 19 });
  const osm = L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', { maxZoom: 19, attribution: '&copy; OpenStreetMap' });
  sat.addTo(map);
  places.addTo(map);
  L.control.layers({ 'Satellite': sat, 'Streets': osm }, { 'Place labels': places }, { position: 'topright' }).addTo(map);
  L.control.scale({ imperial: false, position: 'bottomleft' }).addTo(map);

  map.on('mousemove', e => {
    $('coordReadout').textContent = `${e.latlng.lat.toFixed(5)} N, ${e.latlng.lng.toFixed(5)} E`;
  });

  const polyStyle = { color: '#B8862F', weight: 2, fillColor: '#B8862F', fillOpacity: 0.14 };
  const drawControl = new L.Control.Draw({
    edit: false,
    draw: {
      polygon: { allowIntersection: false, showArea: false, shapeOptions: polyStyle },
      rectangle: false, polyline: false, circle: false, marker: false, circlemarker: false,
    },
  });
  map.addControl(drawControl);

  let polyDrawer = null;
  function setToolActive(id) {
    ['toolPin', 'toolCircle', 'toolPoly'].forEach(k => $(k).classList.toggle('on', k === id));
  }
  function stopPolyDraw() {
    if (polyDrawer) { polyDrawer.disable(); polyDrawer = null; }
  }

  $('toolPin').addEventListener('click', () => {
    stopPolyDraw();
    $('radPop').classList.remove('open');
    setToolActive('toolPin');
  });
  $('toolCircle').addEventListener('click', e => {
    e.stopPropagation();
    stopPolyDraw();
    $('radPop').classList.toggle('open');
    setToolActive('toolCircle');
  });
  $('toolPoly').addEventListener('click', () => {
    $('radPop').classList.remove('open');
    stopPolyDraw();
    setToolActive('toolPoly');
    polyDrawer = new L.Draw.Polygon(map, { allowIntersection: false, showArea: false, shapeOptions: polyStyle });
    polyDrawer.enable();
    toast('Click corners on the map, double click to close');
  });

  // Keyboard shortcuts (P, C, D, U) when not typing in an input
  document.addEventListener('keydown', e => {
    if (e.target && ['INPUT', 'TEXTAREA', 'SELECT'].includes(e.target.tagName)) return;
    if (e.metaKey || e.ctrlKey || e.altKey) return;
    const k = e.key.toLowerCase();
    if (k === 'p') $('toolPin').click();
    else if (k === 'c') $('toolCircle').click();
    else if (k === 'd') $('toolPoly').click();
    else if (k === 'u') $('up').click();
  });

  const dots = L.layerGroup().addTo(map);
  const hydLayer = L.layerGroup().addTo(map);
  const vertexLayer = L.layerGroup().addTo(map);
  let plot = null, shape = null, teachPin = null, radius = 100, seq = 0, activeAbort = null, lastReport = null;
  const inCheck = () => $('p1').style.display !== 'none';

  function updateDossierHeader(title, lat, lon, areaM2) {
    if (title !== null) $('plotNameInput').value = title;
    if (lat != null && lon != null) {
      const areaStr = areaM2 != null ? `  /  ${Math.round(areaM2).toLocaleString()} sq m` : '';
      $('hdrCoords').textContent = `${lat.toFixed(5)} N, ${lon.toFixed(5)} E${areaStr}`;
      $('coordReadout').textContent = `${lat.toFixed(5)} N, ${lon.toFixed(5)} E`;
    } else {
      $('hdrCoords').textContent = 'NO PLOT SELECTED';
    }
  }

  function clearShape() {
    if (shape) { map.removeLayer(shape); shape = null; }
    hydLayer.clearLayers();
    vertexLayer.clearLayers();
  }

  function setCircle(ll) {
    plot = { type: 'circle', lat: ll.lat, lon: ll.lng };
    clearShape();
    shape = L.circle(ll, { radius, ...polyStyle }).addTo(map);
    updateDossierHeader(`Radius plot ${radius} m`, ll.lat, ll.lng, Math.PI * radius * radius);
  }

  function setPoly(ring) {
    plot = { type: 'poly', ring };
    clearShape();
    shape = L.polygon(ring.map(([x, y]) => [y, x]), polyStyle).addTo(map);
    // Render small square survey pins on polygon corners
    const unique = ring.slice(0, ring.length > 1 && ring[0][0] === ring[ring.length - 1][0] && ring[0][1] === ring[ring.length - 1][1] ? -1 : ring.length);
    const vIcon = L.divIcon({ className: 'survey-vertex', iconSize: [8, 8], iconAnchor: [4, 4] });
    unique.forEach(([x, y]) => L.marker([y, x], { icon: vIcon, interactive: false }).addTo(vertexLayer));
    const c = shape.getBounds().getCenter();
    updateDossierHeader('Drawn plot boundary', c.lat, c.lng, null);
  }

  map.on('click', e => {
    if (polyDrawer && polyDrawer.enabled()) return;
    if (inCheck()) { setCircle(e.latlng); run(); }
    else if ($('p2').style.display !== 'none') {
      if (teachPin) teachPin.setLatLng(e.latlng); else teachPin = L.marker(e.latlng).addTo(map);
    }
  });
  map.on(L.Draw.Event.CREATED, e => {
    const ring = e.layer.getLatLngs()[0].map(p => [p.lng, p.lat]);
    stopPolyDraw();
    setToolActive('toolPin');
    tab(1); setPoly(ring); run();
  });

  // ---------- Search ----------
  let st;
  $('q').addEventListener('input', () => { clearTimeout(st); st = setTimeout(doSearch, 450); });
  $('q').addEventListener('keydown', e => { if (e.key === 'Enter') { clearTimeout(st); doSearch(); } });

  function goTo(lat, lon) {
    map.setView([lat, lon], 17);
    $('sres').style.display = 'none';
    if (inCheck()) {
      setCircle(L.latLng(lat, lon));
      run();
    } else {
      const ll = L.latLng(lat, lon);
      if (teachPin) teachPin.setLatLng(ll); else teachPin = L.marker(ll).addTo(map);
    }
  }

  async function doSearch() {
    const q = $('q').value.trim();
    if (q.length < 3) return;
    const m = q.match(/^(-?\d+(?:\.\d+)?)\s*[, ]\s*(-?\d+(?:\.\d+)?)$/);
    if (m && Math.abs(+m[1]) <= 90 && Math.abs(+m[2]) <= 180) return goTo(+m[1], +m[2]);
    const box = $('sres');
    try {
      const r = await fetch('https://nominatim.openstreetmap.org/search?format=jsonv2&limit=6&q=' + encodeURIComponent(q));
      const d = await r.json();
      box.innerHTML = d.length ? '' : '<div class="mut">No matching places found</div>';
      d.forEach(x => {
        const el = document.createElement('div');
        el.textContent = x.display_name;
        el.onclick = () => goTo(+x.lat, +x.lon);
        box.appendChild(el);
      });
    } catch (e) { box.innerHTML = '<div class="mut">Search unavailable right now</div>'; }
    box.style.display = 'block';
  }

  // ---------- Boundary upload (KML, GeoJSON, zipped Shapefile) ----------
  function bufToBase64(buf) {
    const bytes = new Uint8Array(buf);
    let bin = '';
    for (let i = 0; i < bytes.length; i += 0x8000) {
      bin += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000));
    }
    return btoa(bin);
  }

  $('up').onchange = async ev => {
    const f = ev.target.files[0];
    ev.target.value = '';
    if (!f) return;
    if (f.size > 5 * 1024 * 1024) {
      $('out').innerHTML = '<div class="alert-box alert-err">File exceeds the 5 MB upload limit.</div>';
      return;
    }
    showLoadingSkeleton('VERIFYING UPLOADED BOUNDARY');
    try {
      let payload;
      if (f.name.toLowerCase().endsWith('.zip')) {
        const buf = await f.arrayBuffer();
        payload = { filename: f.name, content_b64: bufToBase64(buf) };
      } else {
        payload = { filename: f.name, content: await f.text() };
      }
      const r = await apiFetch('/api/boundary/parse', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      const d = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(typeof d.detail === 'string' ? d.detail : 'Could not read boundary file.');
      setPoly(d.polygon);
      map.fitBounds(shape.getBounds(), { maxZoom: 18 });
      toast('Boundary loaded from file', 'ok');
      run();
    } catch (e) {
      $('out').innerHTML = `<div class="alert-box alert-err">${esc(e.message)}</div>`;
    }
  };

  // ---------- Radius ----------
  let rt;
  function syncRadiusUI(val) {
    radius = val;
    $('rv').textContent = radius;
    $('radBtnTxt').textContent = radius + ' m';
    $('rs').value = radius;
    document.querySelectorAll('.rad-pills button').forEach(b => b.classList.toggle('on', +b.dataset.r === radius));
  }
  document.querySelectorAll('.rad-pills button').forEach(b => {
    b.addEventListener('click', () => {
      syncRadiusUI(+b.dataset.r);
      if (plot && plot.type === 'circle') {
        shape.setRadius(radius);
        updateDossierHeader(null, plot.lat, plot.lon, Math.PI * radius * radius);
        run();
      }
    });
  });
  $('rs').oninput = () => {
    syncRadiusUI(+$('rs').value);
    if (plot && plot.type === 'circle') {
      shape.setRadius(radius);
      updateDossierHeader(null, plot.lat, plot.lon, Math.PI * radius * radius);
      clearTimeout(rt);
      rt = setTimeout(run, 500);
    }
  };

  // ---------- Tabs ----------
  function tab(n) {
    $('p1').style.display = n === 1 ? '' : 'none';
    $('p2').style.display = n === 2 ? '' : 'none';
    $('t1').className = n === 1 ? 'on' : '';
    $('t2').className = n === 2 ? 'on' : '';
    if (n === 2) loadLabels();
    else { dots.clearLayers(); if (teachPin) { map.removeLayer(teachPin); teachPin = null; } }
  }
  $('t1').onclick = () => tab(1);
  $('t2').onclick = () => tab(2);

  // ---------- Header Save + PDF actions ----------
  $('hdrPdfBtn').addEventListener('click', () => {
    if (!lastReport) return;
    const lbl = $('plotNameInput').value.trim();
    window.open(`/api/report.pdf?rid=${encodeURIComponent(lastReport.rid)}&label=${encodeURIComponent(lbl)}`);
    toast('Downloading PDF dossier', 'ok');
  });

  $('hdrSaveBtn').addEventListener('click', async () => {
    if (!lastReport) return;
    if (currentUser && currentUser.role === 'guest') {
      toast('Sign in with a free account to keep saved plots', 'err');
      return;
    }
    const btn = $('hdrSaveBtn');
    const title = $('plotNameInput').value.trim() || `Plot ${lastReport.lat.toFixed(4)}, ${lastReport.lon.toFixed(4)}`;
    btn.disabled = true;
    btn.textContent = 'Saving...';
    try {
      await api('/api/saved', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ title, rid: lastReport.rid }),
      });
      toast('Plot saved to your account', 'ok');
      btn.textContent = 'Saved';
      setTimeout(() => { btn.disabled = false; btn.textContent = 'Save'; }, 1200);
    } catch (err) {
      toast(err.message, 'err');
      btn.disabled = false;
      btn.textContent = 'Save';
    }
  });

  // ---------- Report states ----------
  function renderEmptyState() {
    lastReport = null;
    $('hdrSaveBtn').disabled = true;
    $('hdrPdfBtn').disabled = true;
    updateDossierHeader('Untitled plot', null, null, null);
    $('out').innerHTML = `
      <div class="empty-box survey-frame">
        <span class="reg-tl"></span><span class="reg-tr"></span>
        <span class="reg-bl"></span><span class="reg-br"></span>
        <svg width="88" height="58" viewBox="0 0 88 58" aria-hidden="true">
          <polygon points="10,16 66,8 78,44 18,50" fill="rgba(184,134,47,0.10)" stroke="#B8862F" stroke-width="1.5" stroke-dasharray="4 3"/>
          <rect x="8" y="14" width="4" height="4" fill="#F3EEE2" stroke="#17211C"/>
          <rect x="64" y="6" width="4" height="4" fill="#F3EEE2" stroke="#17211C"/>
          <rect x="76" y="42" width="4" height="4" fill="#F3EEE2" stroke="#17211C"/>
          <rect x="16" y="48" width="4" height="4" fill="#F3EEE2" stroke="#17211C"/>
        </svg>
        <div class="mono-label" style="margin-bottom:6px">No plot selected</div>
        <p class="mut" style="font-size:14px; margin:0">
          Click anywhere on the map for a pin check, press D to trace parcel corners, or press U to upload KML, GeoJSON, or a zipped Shapefile.
        </p>
      </div>`;
  }
  renderEmptyState();

  function showLoadingSkeleton(label = 'READING 2017 TO 2024 SATELLITE LAYERS') {
    $('out').innerHTML = `
      <div style="border-top:1px solid var(--rule); padding-top:14px">
        <div class="mono-label">${esc(label)}</div>
        <div class="skel-lines">
          <div class="skel-line" style="width:100%"></div>
          <div class="skel-line" style="width:86%"></div>
          <div class="skel-line" style="width:94%"></div>
          <div class="skel-line" style="width:72%"></div>
        </div>
      </div>`;
  }

  async function run() {
    if (!plot) return;
    const me = ++seq;
    if (activeAbort) activeAbort.abort();
    activeAbort = new AbortController();
    showLoadingSkeleton();
    const body = plot.type === 'circle' ? { lat: plot.lat, lon: plot.lon, radius } : { polygon: plot.ring };
    try {
      const r = await apiFetch('/api/report', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
        signal: activeAbort.signal,
      });
      if (r.status === 401) { location.href = '/login?next=/app'; return; }
      const d = await r.json().catch(() => ({}));
      if (me !== seq) return;
      if (!r.ok) throw new Error(typeof d.detail === 'string' ? d.detail : 'Could not check this plot.');
      render(d);
    } catch (e) {
      if (e.name === 'AbortError') return;
      if (me === seq) {
        $('out').innerHTML = `
          <div class="alert-box alert-err">
            <div>${esc(e.message)}</div>
            <button type="button" class="btn btn-subtle" id="retryBtn" style="margin-top:10px; min-height:36px; font-size:12px">Retry check</button>
          </div>`;
        $('retryBtn').onclick = () => run();
      }
    }
  }

  function renderHydMap(hyd) {
    hydLayer.clearLayers();
    if (!hyd || !hyd.in_hmda || !hyd.available) return;
    (hyd.lakes || []).forEach(lk => {
      (lk.rings || []).forEach(ring => {
        L.polygon(ring.map(([x, y]) => [y, x]), { color: '#5D7D8C', weight: 1.8, fillColor: '#5D7D8C', fillOpacity: 0.22 })
          .bindPopup(`<b>${esc(lk.name)}</b><br>${lk.area_acres} ac &middot; ${esc(lk.status_2023)}<br>${lk.buffer_m} m buffer rule`)
          .addTo(hydLayer);
      });
    });
    (hyd.disappeared || []).forEach(dis => {
      (dis.rings || []).forEach(ring => {
        L.polygon(ring.map(([x, y]) => [y, x]), { color: '#A5402C', weight: 1.5, dashArray: '4 4', fillColor: '#A5402C', fillOpacity: 0.14 })
          .bindPopup(`<b>Historical disappeared tank</b><br>${dis.area_acres} ac`)
          .addTo(hydLayer);
      });
    });
    (hyd.streams || []).forEach(st => {
      (st.paths || []).forEach(path => {
        L.polyline(path.map(([x, y]) => [y, x]), { color: '#5D7D8C', weight: 1.5, dashArray: '3 3' }).addTo(hydLayer);
      });
    });
  }

  function render(d) {
    lastReport = d;
    $('hdrSaveBtn').disabled = false;
    $('hdrPdfBtn').disabled = false;
    updateDossierHeader(null, d.lat, d.lon, d.area_m2);
    renderHydMap(d.hyderabad);

    const colVar = d.verdict === 'HIGH' ? 'var(--risk-high)' : d.verdict === 'MEDIUM' ? 'var(--risk-med)' : 'var(--risk-low)';
    const flags = d.flags.map((f, idx) =>
      `<div class="finding-row ${esc(f.level)}" style="animation-delay:${idx * 30}ms"><b>${esc(f.title)}</b><span class="mut">${esc(f.detail)}</span></div>`
    ).join('');

    const e = d.evidence || {}, w = e.water || {}, sar = e.sar;
    const waterRows = [
      ['Water on plot', fmt(w.on, '%')],
      ['Within 30 m ring', fmt(w.m30, '%')],
      ['Within 300 m ring', fmt(w.m300, '%')],
      ['Height above drainage', fmt(e.hand, ' m', 1)],
      ['Monsoon vs dry radar', sar ? `${fmt(sar.mon == null ? null : sar.mon * 100, '%')} / ${fmt(sar.dry == null ? null : sar.dry * 100, '%')}` : 'n/a'],
    ].map(([a, b]) => `<tr><td>${a}</td><td>${esc(b)}</td></tr>`).join('');

    const terrainRows = [
      ['Plot area', `${Math.round(d.area_m2).toLocaleString()} sq m, ${d.area_acres.toFixed(2)} ac`],
      ['Ground slope', fmt(e.slope, ' deg', 1)],
      ['Below 1 km ring', e.below_surroundings_m == null ? 'n/a' : `${e.below_surroundings_m.toFixed(1)} m`],
      ['10 m pixels', `${e.pixels ?? 'n/a'}`],
    ].map(([a, b]) => `<tr><td>${a}</td><td>${esc(b)}</td></tr>`).join('');

    const hyd = d.hyderabad;
    let hydHtml = '';
    if (hyd && hyd.in_hmda) {
      if (!hyd.available) {
        hydHtml = `
          <div class="sec-block">
            <div class="mono-label sec-block-title">Hyderabad HMDA water record</div>
            <div class="mut" style="font-size:13px">${esc(hyd.note || 'TGRAC server unavailable.')}</div>
            <button type="button" class="btn btn-subtle" id="retryHydBtn" style="margin-top:8px; min-height:34px; font-size:12px">Retry Hyderabad layer</button>
          </div>`;
      } else {
        const lakes = hyd.lakes || [], dis = hyd.disappeared || [], streams = hyd.streams || [];
        const isLive = String(hyd.source || '').includes('TGRAC HMDA GIS');
        const topLake = lakes.length ? `${esc(lakes[0].name)}, ${lakes[0].dist_m.toFixed(0)} m` : 'None within 350 m';
        const bufRule = lakes.length ? `${lakes[0].buffer_m} m, ${lakes[0].area_ha} ha` : 'n/a';
        const lakeStatus = lakes.length ? esc(lakes[0].status_2023) : 'n/a';
        const disTxt = dis.length ? `${dis[0].dist_m.toFixed(0)} m, ${dis[0].area_acres} ac` : (isLive ? 'None within 150 m' : 'TGRAC offline');
        const strTxt = streams.length ? `${esc(streams[0].category || 'Nala')}, ${streams[0].dist_m.toFixed(0)} m away` : 'None mapped within 120 m';
        const locTxt = [hyd.village, hyd.mandal].filter(Boolean).join(', ') || 'n/a';
        const srcTxt = esc(hyd.source || 'Telangana TGRAC HMDA GIS');
        hydHtml = `
          <div class="sec-block">
            <div class="mono-label sec-block-title">Hyderabad HMDA water record</div>
            <table class="ev">
              <tr><td>Jurisdiction</td><td>${esc(hyd.jurisdiction || 'HMDA')}</td></tr>
              <tr><td>Ward or village</td><td>${esc(locTxt)}</td></tr>
              <tr><td>Nearest water body</td><td>${topLake}</td></tr>
              <tr><td>GO 168 buffer rule</td><td>${bufRule}</td></tr>
              <tr><td>Lake record status</td><td>${lakeStatus}</td></tr>
              <tr><td>Historical disappeared tank</td><td>${disTxt}</td></tr>
              <tr><td>Nearby stream or nala</td><td>${strTxt}</td></tr>
            </table>
            <div style="border-left:3px solid var(--ochre); padding-left:10px; font-size:12px; margin-top:8px" class="mut">
              Source: ${srcTxt}. Confirm FTL pillars on lakes.hmda.gov.in and survey numbers on Bhu Bharathi.
            </div>
          </div>`;
      }
    }

    const look = d.lookalike;
    const patternHtml = look
      ? `<table class="ev">
           <tr><td>Closest group</td><td>${esc(look.best)}</td></tr>
           <tr><td>Similarity</td><td>${Math.round(look.best_sim * 100)}%</td></tr>
           <tr><td>Signal confidence</td><td>${look.strong ? 'Above threshold' : 'Below threshold'}</td></tr>
         </table>`
      : `<div class="mut" style="font-size:13px">Needs at least 2 labeled spots in two groups under Teach AI before matching activates.</div>`;

    const tlHtml = d.timeline.map((t, i) => {
      const s = d.steps[i - 1];
      const cov = String(t.cover || 'unknown');
      const shortCov = COVER_LABEL[cov] || cov;
      return `<button type="button" class="film-cell ${s && s.big ? 'big' : ''} ${i === d.timeline.length - 1 ? 'selected' : ''}" data-yr-idx="${i}">
        <div class="film-swatch" style="background:${COVER_COL[cov] || '#8C887B'}"></div>
        <div class="film-yr">${String(t.year).slice(2)}</div>
        <div class="film-cov">${esc(shortCov)}</div>
      </button>`;
    }).join('');

    $('out').innerHTML = `
      ${d.demo ? '<div class="alert-box">Sample mode. Earth Engine is disconnected here, so readings are simulated.</div>' : ''}
      <div class="res-head">
        <div>
          <div class="mono-label" style="color:${colVar}">${esc(d.verdict)} RISK &middot; GROWTH ${esc(d.growth).toUpperCase()}</div>
          <div class="score-pair" style="margin-top:4px">
            <span class="score-num" style="color:${colVar}">${d.risk}</span>
            <span class="score-den">/100</span>
          </div>
        </div>
        <button type="button" class="btn btn-subtle" id="clearPlot" style="min-height:34px; padding:0 12px; font-size:12px">Clear</button>
      </div>
      <div class="gauge-track"><div class="gauge-fill" id="riskFill" style="background:${colVar}"></div></div>
      <div>${flags}</div>

      <div class="sec-block">
        <div class="mono-label sec-block-title">Water</div>
        <table class="ev">${waterRows}</table>
      </div>

      <div class="sec-block">
        <div class="mono-label sec-block-title">Terrain</div>
        <table class="ev">${terrainRows}</table>
      </div>

      ${hydHtml}

      <div class="sec-block">
        <div class="mono-label sec-block-title">Land use history &middot; 2017 to 2024</div>
        <div class="film-strip" id="appFilm">${tlHtml}</div>
        <div class="year-detail" id="yrDetail"></div>
      </div>

      <div class="sec-block">
        <div class="mono-label sec-block-title">Pattern match</div>
        ${patternHtml}
      </div>`;

    requestAnimationFrame(() => {
      const fill = $('riskFill');
      if (fill) fill.style.width = `${Math.max(4, d.risk)}%`;
    });

    function showYear(idx) {
      const t = d.timeline[idx];
      if (!t) return;
      const stp = d.steps[idx - 1];
      const shiftTxt = stp && stp.change != null ? `  /  SHIFT ${stp.change.toFixed(2)}${stp.big ? ' MAJOR' : ''}` : '';
      $('yrDetail').textContent = `${t.year}: ${String(t.cover || 'unknown').toUpperCase()} (${Math.round((t.share || 0) * 100)}%)${shiftTxt}`;
      document.querySelectorAll('#appFilm .film-cell').forEach(btn => {
        btn.classList.toggle('selected', +btn.dataset.yrIdx === idx);
      });
    }
    showYear(d.timeline.length - 1);
    document.querySelectorAll('#appFilm .film-cell').forEach(btn => {
      btn.addEventListener('click', () => showYear(+btn.dataset.yrIdx));
    });

    if ($('retryHydBtn')) $('retryHydBtn').onclick = () => run();
    $('clearPlot').onclick = () => {
      if (activeAbort) activeAbort.abort();
      plot = null;
      clearShape();
      renderEmptyState();
    };
  }

  // ---------- Saved plots slide-over ----------
  async function loadSaved() {
    const box = $('savedList');
    box.innerHTML = '<div class="skel-lines"><div class="skel-line"></div><div class="skel-line"></div></div>';
    try {
      const d = await api('/api/saved');
      if (!d.items.length) {
        box.innerHTML = '<div class="mut" style="font-size:13px">No saved plots yet. Check a plot and click Save in the header.</div>';
        return;
      }
      box.innerHTML = d.items.map(it => {
        const dt = new Date(it.created_at * 1000).toLocaleDateString();
        return `
          <div class="saved-row">
            <div class="saved-top">
              <b style="font-size:14px">${esc(it.title)}</b>
              <span class="risk-chip ${esc(it.verdict)}">${esc(it.verdict)} ${it.risk}/100</span>
            </div>
            <div class="mut mono" style="font-size:11px; margin-bottom:8px">
              ${it.lat.toFixed(4)} N, ${it.lon.toFixed(4)} E &middot; ${Math.round(it.area_m2).toLocaleString()} sq m &middot; ${dt}
            </div>
            <div style="display:flex; gap:8px">
              <button type="button" class="btn btn-subtle" style="flex:1; min-height:36px; font-size:12px" data-open="${esc(it.id)}">Open on map</button>
              <button type="button" class="btn btn-danger" style="min-height:36px; padding:0 12px; font-size:12px" data-sdel="${esc(it.id)}">Delete</button>
            </div>
          </div>`;
      }).join('');

      box.querySelectorAll('[data-open]').forEach(btn => {
        btn.onclick = () => {
          const it = d.items.find(x => String(x.id) === btn.dataset.open);
          if (!it) return;
          savedDrawer.close();
          tab(1);
          if (it.polygon) {
            setPoly(it.polygon);
            map.fitBounds(shape.getBounds(), { maxZoom: 18 });
          } else {
            syncRadiusUI(Math.round(it.radius || 100));
            setCircle(L.latLng(it.lat, it.lon));
            map.setView([it.lat, it.lon], 17);
          }
          $('plotNameInput').value = it.title;
          run();
        };
      });

      box.querySelectorAll('[data-sdel]').forEach(btn => {
        btn.onclick = () => {
          pendingDeleteId = btn.dataset.sdel;
          deleteModal.open();
        };
      });
    } catch (e) {
      box.innerHTML = `<div class="alert-box alert-err">${esc(e.message)}</div>`;
    }
  }

  // ---------- Teach AI ----------
  let classes = {};
  async function api(path, opts) {
    const r = await apiFetch(path, opts);
    if (r.status === 401) { location.href = '/login?next=/app'; throw new Error('Please sign in.'); }
    const d = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(typeof d.detail === 'string' ? d.detail : 'Request failed');
    return d;
  }

  async function loadLabels() {
    const d = await api('/api/labels');
    classes = d.classes;
    $('lab').innerHTML = Object.entries(classes).map(([k, v]) => `<option value="${esc(k)}">${esc(v)}</option>`).join('');
    $('save').disabled = !d.can_label;
    if (!d.can_label) $('msg').textContent = 'Guest mode is view only for training labels.';
    dots.clearLayers();
    d.points.forEach(p => L.circleMarker([p.lat, p.lon], { radius: 5, color: COL[p.label] || '#17211C', fillOpacity: 0.85, weight: 1.5 }).addTo(dots));
    const opts = sel => Object.entries(classes).map(([k]) => `<option value="${esc(k)}" ${k === sel ? 'selected' : ''}>${esc(k)}</option>`).join('');
    $('list').innerHTML = `<div class="mono-label" style="margin-bottom:8px">Labeled spots &middot; ${d.points.length}</div>` +
      (d.ee ? '' : '<div class="alert-box">Earth Engine is disconnected, so labels use simulated readings.</div>') +
      d.points.slice().reverse().map(p => {
        const controls = p.mine
          ? `<select data-id="${esc(p.id)}">${opts(p.label)}</select><button class="del-btn" data-del="${esc(p.id)}" title="Remove">x</button>`
          : `<span class="mono" style="font-size:11px; color:var(--ink-2)">${esc(p.label)}</span>`;
        return `<div class="lrow"><span class="dot" style="background:${COL[p.label] || '#17211C'}"></span>
          <span class="loc" data-lat="${p.lat}" data-lon="${p.lon}">${p.lat.toFixed(4)}, ${p.lon.toFixed(4)}</span>
          ${controls}</div>`;
      }).join('');
    $('list').querySelectorAll('.loc').forEach(el => el.onclick = () => map.setView([+el.dataset.lat, +el.dataset.lon], 17));
    $('list').querySelectorAll('select').forEach(el => el.onchange = async () => {
      try {
        await api('/api/label/' + encodeURIComponent(el.dataset.id), {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ label: el.value }),
        });
        toast('Label updated', 'ok');
      } catch (e) { $('msg').textContent = e.message; }
      loadLabels();
    });
    $('list').querySelectorAll('[data-del]').forEach(el => el.onclick = async () => {
      try {
        await api('/api/label/' + encodeURIComponent(el.dataset.del), { method: 'DELETE' });
        toast('Label removed');
      } catch (e) { $('msg').textContent = e.message; }
      loadLabels();
    });
    loadMetrics(d.stale, d.is_admin);
  }

  async function loadMetrics(stale, isAdmin) {
    const m = await api('/api/model-metrics');
    const per = Object.entries(m.per_class).map(([k, v]) =>
      `<tr><td>${esc(k)}</td><td>${v.n} spots &middot; ${v.recall == null ? 'n/a' : Math.round(v.recall * 100) + '%'}</td></tr>`
    ).join('');
    $('metrics').innerHTML = `<div class="mono-label" style="margin-bottom:8px">Model accuracy check</div>` + (m.accuracy == null
      ? '<span class="mut" style="font-size:13px">Label at least 6 spots across 2 groups to measure accuracy.</span>'
      : `<div class="score-pair"><span class="score-num ${m.accuracy >= .75 ? 'risk-low' : m.accuracy >= .55 ? 'risk-med' : 'risk-high'}">${Math.round(m.accuracy * 100)}</span><span class="score-den">%</span></div>
         <div class="mut mono" style="font-size:11px; margin:6px 0 8px">${m.evaluated} TESTED &middot; THRESHOLD ${m.thresholds.sim} &middot; ${m.thresholds.calibrated ? 'CALIBRATED' : 'DEFAULT'}</div>
         <table class="ev">${per}</table>`) +
      (stale && isAdmin ? `<div class="alert-box" style="margin-top:10px">${stale} spots use an older recipe.</div><button class="btn btn-primary btn-block" id="rx">Reindex labels</button>` : '');
    if (stale && isAdmin && $('rx')) {
      $('rx').onclick = async () => {
        $('rx').textContent = 'Reindexing...';
        try { await api('/api/reindex', { method: 'POST' }); toast('Labels reindexed', 'ok'); }
        catch (e) { $('msg').textContent = e.message; }
        loadLabels();
      };
    }
  }

  $('save').onclick = async () => {
    if (!teachPin) { $('msg').textContent = 'Click a spot on the map first.'; return; }
    $('msg').textContent = 'Saving...';
    const ll = teachPin.getLatLng();
    try {
      await api('/api/label', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ lat: ll.lat, lon: ll.lng, label: $('lab').value }),
      });
      $('msg').textContent = 'Saved.';
      toast('Training spot saved', 'ok');
    } catch (e) { $('msg').textContent = e.message; }
    loadLabels();
  };
})();
