(() => {
  const { initThemeToggle, esc } = window.LandScan;
  initThemeToggle('themeBtn');

  const COVER_COL = {
    water: '#5D7D8C',
    crops: '#7D8E5D',
    grass: '#9CA66F',
    trees: '#4C7A47',
    bare: '#C2AE87',
    built: '#9A6E53',
    shrub: '#8D9368'
  };

  const SAMPLES = {
    clean: {
      label: 'Clean parcel',
      risk: 10,
      verdict: 'LOW',
      growth: 'moderate',
      coords: '17.4418 N, 78.3489 E',
      tl: [
        ['2017', 'crops', '88%'], ['2018', 'crops', '86%'], ['2019', 'crops', '85%'], ['2020', 'crops', '84%'],
        ['2021', 'crops', '82%'], ['2022', 'crops', '80%'], ['2023', 'crops', '79%'], ['2024', 'crops', '78%']
      ]
    },
    lake: {
      label: 'Lake buffer',
      risk: 75,
      verdict: 'HIGH',
      growth: 'fast',
      coords: '17.4301 N, 78.3895 E',
      tl: [
        ['2017', 'water', '72%'], ['2018', 'crops', '64%'], ['2019', 'crops', '60%'], ['2020', 'bare', '70%'],
        ['2021', 'bare', '65%'], ['2022', 'built', '68%'], ['2023', 'built', '75%'], ['2024', 'built', '82%']
      ]
    },
    flood: {
      label: 'Flood zone',
      risk: 42,
      verdict: 'MEDIUM',
      growth: 'moderate',
      coords: '17.3621 N, 78.5014 E',
      tl: [
        ['2017', 'grass', '74%'], ['2018', 'grass', '70%'], ['2019', 'crops', '66%'], ['2020', 'crops', '62%'],
        ['2021', 'bare', '58%'], ['2022', 'bare', '63%'], ['2023', 'built', '71%'], ['2024', 'built', '77%']
      ]
    }
  };

  let curSample = 'lake';
  let activeYear = 7;

  function renderFilm(key) {
    curSample = key;
    const s = SAMPLES[key];
    document.querySelectorAll('.sample-tabs button').forEach(b => {
      b.classList.toggle('on', b.dataset.sample === key);
    });
    const strip = document.getElementById('filmStrip');
    if (!strip) return;
    strip.innerHTML = s.tl.map(([yr, cov, share], idx) => `
      <button type="button" class="film-cell ${idx === activeYear ? 'active' : ''}" data-idx="${idx}" title="${yr}: ${cov} (${share})">
        <div class="film-swatch" style="background:${COVER_COL[cov] || '#8C887B'}"></div>
        <div class="film-yr">${yr}</div>
        <div class="film-cov">${esc(cov)}</div>
      </button>
    `).join('');

    const [yr, cov, share] = s.tl[activeYear];
    document.getElementById('sampleReadout').textContent =
      `${s.coords}  /  ${s.verdict} RISK ${s.risk}/100  /  ${yr}: ${cov.toUpperCase()} (${share})`;

    strip.querySelectorAll('.film-cell').forEach(btn => {
      btn.addEventListener('mouseenter', () => {
        activeYear = +btn.dataset.idx;
        renderFilm(curSample);
      });
      btn.addEventListener('click', () => {
        activeYear = +btn.dataset.idx;
        renderFilm(curSample);
      });
    });
  }

  document.querySelectorAll('.sample-tabs button').forEach(b => {
    b.addEventListener('click', () => {
      activeYear = 7;
      renderFilm(b.dataset.sample);
    });
  });
  renderFilm('lake');

  fetch('/api/auth/me', { credentials: 'same-origin' }).then(r => {
    if (!r.ok) return;
    const nav = document.getElementById('navAuth');
    const cta = document.getElementById('heroCta');
    if (nav) nav.innerHTML = '<a class="btn btn-primary" href="/app">Open workspace</a>';
    if (cta) cta.innerHTML = '<a class="btn btn-primary" href="/app">Open workspace</a> <a class="text-link" href="#sample">See a sample report</a>';
  }).catch(() => {});
})();
