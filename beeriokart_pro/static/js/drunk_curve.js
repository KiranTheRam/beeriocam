// ── Drunk curve ───────────────────────────────────────────────
// Average lap time per race, one 2px line per player, inline SVG.
// Line colours are darkened steps of the players' results-screen hues
// (yellow/blue/red/green), tuned for contrast and colourblind
// separation on the card surface; the legend and tooltip carry
// identity, so the on-screen pdot colours stay the bright originals.
const CURVE_COLORS = ['#b78812', '#2b6bf3', '#e8442a', '#219a5c'];

// unit: true adds "s" to sub-minute times (tooltips, tables); axis
// labels stay bare, the card header names the unit.
function fmtLapSecs(s, unit = false) {
  if (s < 60) return s.toFixed(1) + (unit ? 's' : '');
  const m = Math.floor(s / 60);
  return `${m}:${(s - m * 60).toFixed(1).padStart(4, '0')}`;
}

function renderDrunkCurve(curve, order, compact = false) {
  const box    = document.getElementById('drunkCurveBox');
  const chart  = document.getElementById('drunkCurveChart');
  const legend = document.getElementById('drunkCurveLegend');
  if (!box || !chart || !legend) return;

  const series = (curve || []).filter(s => (s.points || []).length);
  // A curve needs at least one player with two timed races.
  if (!series.some(s => new Set(s.points.map(p => p.race)).size >= 2)) {
    box.hidden = true;
    return;
  }
  box.hidden = false;

  // Colour follows the player's roster slot, so it never changes as
  // races come in.
  series.sort((a, b) => order.indexOf(a.player) - order.indexOf(b.player));
  const colorOf = name => {
    const i = order.indexOf(name);
    return i >= 0 && i < CURVE_COLORS.length ? CURVE_COLORS[i] : '#8b90a8';
  };

  // ── scales ──
  // The monitor has less vertical space. Use the legend instead of
  // end labels to give the plot the full width of the card.
  const W = compact ? 330 : 400, H = compact ? 126 : 230;
  const padL = 52, padR = compact ? 16 : 86, padT = 12, padB = 30;
  const plotW = W - padL - padR, plotH = H - padT - padB;
  const all  = series.flatMap(s => s.points);
  const xmin = Math.min(...all.map(p => p.race));
  const xmax = Math.max(...all.map(p => p.race));
  let lo = Math.min(...all.map(p => p.avg));
  let hi = Math.max(...all.map(p => p.avg));
  if (hi - lo < 0.5) { lo -= 1; hi += 1; }
  const step = [0.5, 1, 2, 5, 10, 15, 30, 60, 120]
    .find(s => s >= (hi - lo) / 3) || 300;
  lo = Math.floor(lo / step) * step;
  hi = Math.ceil(hi / step) * step;
  const X = r => padL + (r - xmin) / (xmax - xmin) * plotW;
  const Y = v => padT + (1 - (v - lo) / (hi - lo)) * plotH;

  // ── grid + axes (hairline, recessive) ──
  const parts = [];
  for (let v = lo; v <= hi + 1e-9; v += step) {
    parts.push(`<line x1="${padL}" y1="${Y(v)}" x2="${W - padR}" y2="${Y(v)}"
      stroke="var(--line)" stroke-width="1"/>`);
    parts.push(`<text x="${padL - 7}" y="${Y(v) + 4.5}" text-anchor="end"
      font-size="13" fill="var(--mut)">${fmtLapSecs(v)}</text>`);
  }
  const xstep = Math.max(1, Math.ceil((xmax - xmin) / 7));
  for (let r = xmin; r <= xmax; r += xstep) {
    parts.push(`<text x="${X(r)}" y="${H - 8}" text-anchor="middle"
      font-size="13" fill="var(--mut)">R${r}</text>`);
  }

  // ── lines, markers, end labels ──
  const placedLabels = [];
  series.forEach(s => {
    const color = colorOf(s.player);
    const pts = [...s.points].sort((a, b) => a.race - b.race);
    if (pts.length >= 2) {
      parts.push(`<polyline fill="none" stroke="${color}" stroke-width="2"
        stroke-linejoin="round" stroke-linecap="round"
        points="${pts.map(p => `${X(p.race)},${Y(p.avg)}`).join(' ')}"/>`);
    }
    pts.forEach(p => {
      parts.push(`<circle cx="${X(p.race)}" cy="${Y(p.avg)}" r="4"
        fill="${color}" stroke="var(--card)" stroke-width="2"/>`);
    });
    // Direct label at the line end, skipped on collision (the legend
    // always carries identity).
    const last = pts[pts.length - 1];
    const ly = Y(last.avg) + 3.5;
    if (!compact && !placedLabels.some(prev => Math.abs(prev - ly) < 12)) {
      placedLabels.push(ly);
      const short = s.player.length > 8 ? s.player.slice(0, 7) + '…' : s.player;
      parts.push(`<text x="${X(last.race) + 9}" y="${ly}" font-size="13"
        font-weight="800" fill="var(--mut)">${esc(short)}</text>`);
    }
  });

  parts.push(`<line class="dc-hair" x1="0" y1="${padT}" x2="0" y2="${H - padB}"
    stroke="var(--mut)" stroke-width="1" style="display:none"/>`);

  chart.innerHTML = `<svg viewBox="0 0 ${W} ${H}" role="img"
    aria-label="Average lap time per race, one line per player"
    font-family="var(--body-font)">${parts.join('')}</svg>`;

  // ── legend (always, for 2+ series) ──
  legend.innerHTML = compact || series.length >= 2
    ? series.map(s =>
        `<span class="dc-key"><i style="background:${colorOf(s.player)}"></i>${esc(s.player)}</span>`
      ).join('')
    : '';

  // ── screen-reader / no-hover table twin ──
  const races  = [...new Set(all.map(p => p.race))].sort((a, b) => a - b);
  const byRace = {};
  series.forEach(s => s.points.forEach(p => {
    (byRace[p.race] = byRace[p.race] || { track: p.track, rows: [] })
      .rows.push({ player: s.player, avg: p.avg });
  }));
  chart.insertAdjacentHTML('beforeend',
    '<div class="visually-hidden"><table><caption>Average lap time per race (seconds)</caption>'
    + '<thead><tr><th>Race</th>'
    + series.map(s => `<th>${esc(s.player)}</th>`).join('') + '</tr></thead><tbody>'
    + races.map(r => `<tr><td>R${r} ${esc(byRace[r].track)}</td>`
        + series.map(s => {
            const p = s.points.find(p => p.race === r);
            return `<td>${p ? fmtLapSecs(p.avg, true) : '-'}</td>`;
          }).join('') + '</tr>').join('')
    + '</tbody></table></div>');

  // ── hover: nearest race column + tooltip ──
  const svg  = chart.querySelector('svg');
  const hair = chart.querySelector('.dc-hair');
  const tip  = document.createElement('div');
  tip.className = 'dc-tip';
  chart.appendChild(tip);

  svg.addEventListener('mousemove', e => {
    const rect = svg.getBoundingClientRect();
    // The dashboard fits the SVG into the available height, with side margins.
    const matrix = svg.getScreenCTM();
    if (!matrix) return;
    const vx = (e.clientX - matrix.e) / matrix.a;
    let near = races[0];
    races.forEach(r => {
      if (Math.abs(X(r) - vx) < Math.abs(X(near) - vx)) near = r;
    });
    const info = byRace[near];
    hair.setAttribute('x1', X(near));
    hair.setAttribute('x2', X(near));
    hair.style.display = '';
    tip.innerHTML = `<div class="dc-tip-h">R${near} · ${esc(info.track)}</div>`
      + info.rows.map(row =>
          `<div class="dc-tip-row"><i style="background:${colorOf(row.player)}"></i>`
          + `${esc(row.player)}<b>${fmtLapSecs(row.avg, true)}</b></div>`).join('');
    tip.style.display = 'block';
    const px = X(near) * matrix.a + matrix.e - rect.left;
    tip.style.left = Math.min(Math.max(px, 70), rect.width - 70) + 'px';
    tip.style.top  = '8px';
  });
  svg.addEventListener('mouseleave', () => {
    hair.style.display = 'none';
    tip.style.display = 'none';
  });
}
