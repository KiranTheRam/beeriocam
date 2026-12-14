/* ═══════════════════════════════════════════════════════════
   Beerio Kart Pro, dashboard.js
   The tournament dashboard: a single, non-scrolling screen for a
   monitor that sits idle while everyone plays. Polls /dashboard/data
   and redraws only when something changed. No controls; it is meant
   to be looked at, not touched.
   ═══════════════════════════════════════════════════════════ */

const POLL_MS = 5000;
let _dLastJson = null;
// Newest LAST RACE order key shown for this tournament. Only a newer
// race flashes, so a deleted race revealing an older one does not look
// like a new result. null = nothing painted yet (no flash on load).
let _dLastKey = null;
let _dTournamentId = null;

function esc(s) {
  return String(s ?? '')
    .replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;').replaceAll("'", '&#39;');
}

function pdot(color) {
  return color
    ? `<span class="pdot" style="background:${color}; color:${color}"></span>` : '';
}

// Standings only list players who have raced; pad with the rest of the
// roster at 0 so every seat shows from the first race.
function rows(block) {
  const out = (block.standings || []).slice();
  const have = new Set(out.map(r => r.player.toLowerCase()));
  (block.players || []).forEach(p => {
    if (!have.has(p.toLowerCase())) out.push({ player: p, points: 0, wins: 0 });
  });
  return out;
}

// Race k of N as pips: filled = confirmed, dashed = waiting for review.
function pips(block) {
  let html = '';
  for (let i = 0; i < block.races_target; i++) {
    const cls = i < block.race_count ? ' done'
      : i < block.race_count + (block.pending_count || 0) ? ' pending' : '';
    html += `<span class="dash-pip${cls}"></span>`;
  }
  return `<span class="dash-pips">${html}</span>`;
}

// ── Top bar ───────────────────────────────────────────────────
function renderTop(o) {
  document.getElementById('dashName').textContent = `🏆 ${o.name}`;
  document.title = `📺 ${o.name} – Beerio Kart Pro`;
  const order = { group: 0, final: 1, complete: 2 };
  const labels = { group: 'GROUP STAGE', final: 'GRAND FINAL', complete: 'CHAMPION' };
  const cur = order[o.status] ?? 0;
  const strip = document.getElementById('dashStrip');
  strip.classList.toggle('final-only', !o.groups.length);
  strip.querySelectorAll('.status-step').forEach(el => {
    if (el.dataset.step === 'group') el.style.display = o.groups.length ? '' : 'none';
    const idx = order[el.dataset.step];
    el.classList.toggle('active', idx === cur);
    el.classList.toggle('done', idx < cur);
    el.textContent = labels[el.dataset.step] + (idx < cur ? ' ✓' : '');
  });

  const head = document.getElementById('dashHeadline');
  const rs = o.run_sheet || {};
  head.className = `dash-headline rs-headline rs-${rs.action || 'play'}`;
  document.getElementById('dashHeadlineText').textContent = rs.headline || '';
  head.querySelector('.rs-what').textContent =
    o.status === 'complete' ? 'FINAL RESULT' : "WHAT'S NEXT";
}

// ── Left: what is on each Switch ──────────────────────────────
function heatPlayers(heat) {
  return heat.players.map(p =>
    `<span class="dash-player">${pdot(heat.player_colors[p])}${esc(p)}</span>`).join('');
}

function switchCard(card) {
  const kind = card.capture ? '📸 AUTO' : '✍ MANUAL';
  let body;
  if (card.now) {
    const h = card.now;
    const race = Math.min(h.race_count + 1, h.races_target);
    const status = h.done ? 'DONE ✓'
      : h.pending_count && h.race_count + h.pending_count >= h.races_target
        ? 'WAITING ON REVIEW' : `RACE ${race} OF ${h.races_target}`;
    const live = card.capture && h.watcher
      ? '<span class="watcher-badge">CAPTURE LIVE</span>' : '';
    body = `<div class="dash-now">` +
           `<div class="dash-now-head"><span class="dash-tag">NOW</span>` +
           `<span class="dash-heat">${esc(h.title)}</span></div>` +
           `<div class="dash-players">${heatPlayers(h)}</div>` +
           `<div class="dash-now-foot">${pips(h)}<span class="dash-race">${status}</span>` +
           `<span style="flex:1"></span>${live}</div></div>`;
    if (card.next.length) {
      const n = card.next[0];
      const more = card.next.length > 1 ? ` <span class="dash-more">+${card.next.length - 1} MORE</span>` : '';
      body += `<div class="dash-next"><span class="dash-tag">NEXT</span>` +
              `<span class="dash-heat">${esc(n.title)}</span>${more}` +
              `<div class="dash-players small">${heatPlayers(n)}</div></div>`;
    }
  } else {
    const msg = card.suggest ? `FREE · ${esc(card.suggest.title)} could play here` : 'ALL DONE';
    body = `<div class="dash-free">${msg}</div>`;
  }
  return `<div class="dash-card dash-switch${card.now ? '' : ' idle'}">` +
         `<div class="dash-card-head"><span>SWITCH ${card.num}</span>` +
         `<span class="dash-kind">${kind}</span></div>${body}</div>`;
}

function renderSwitches(o) {
  const el = document.getElementById('dashSwitches');
  const cards = (o.run_sheet && o.run_sheet.switches) || [];
  el.innerHTML = cards.length
    ? `<h2 class="dash-section">🎮 ON THE SWITCHES</h2>` +
      `<div class="dash-switch-list">${cards.map(switchCard).join('')}</div>`
    : '';
}

// ── Centre: the standings that matter right now ───────────────
function standingsTable(block, opts) {
  const slots = opts.advance && block.race_count ? (block.advance_slots || 0) : 0;
  // With 3 groups the best runner-up also reaches the final.
  const wc = opts.advance && block.race_count && opts.wildcard &&
             opts.wildcard.group === block.label ? opts.wildcard : null;
  const body = rows(block).map((r, i) => {
    const isWc = wc && i === slots && r.player === wc.player;
    const cls = [];
    if (i < slots || isWc) cls.push('adv');
    if (!opts.advance && i === 0 && r.points > 0) cls.push('lead');
    let tag = '';
    if (opts.advance && block.tie && (i === slots - 1 || i === slots)) tag = '<span class="dash-tie">⚠ TIE</span>';
    else if (isWc && wc.tie) tag = '<span class="dash-tie">⚠ TIE</span>';
    else if (i < slots || isWc) tag = '<span class="dash-adv">▲</span>';
    return `<tr class="${cls.join(' ')}"><td class="dash-rank">${i + 1}</td>` +
           `<td class="dash-name">${pdot(block.player_colors[r.player])}${esc(r.player)}</td>` +
           `<td class="dash-pts">${r.points}</td><td class="dash-wins">${r.wins}🏆</td>` +
           `<td class="dash-tagcell">${tag}</td></tr>`;
  }).join('');
  return `<table class="dash-table"><tbody>${body}</tbody></table>`;
}

function groupCard(g, wildcard) {
  const prog = g.done
    ? `<span class="dash-done">${g.race_count}/${g.races_target} ✓</span>`
    : `<span class="dash-kind">${g.race_count}/${g.races_target} RACES</span>`;
  return `<div class="dash-card dash-group${g.done ? ' done' : ''}">` +
         `<div class="dash-card-head"><span>GROUP ${esc(g.label)}</span>${prog}</div>` +
         standingsTable(g, { advance: true, wildcard }) + '</div>';
}

function renderCenter(o) {
  const el = document.getElementById('dashCenter');
  if (o.status === 'complete') {
    const f = o.final;
    const st = f && rows(f).find(r => r.player.toLowerCase() === (o.champion || '').toLowerCase());
    el.innerHTML =
      `<div class="champion-banner dash-champ">` +
      `<span class="crown">👑</span><div class="champ-label">YOUR CHAMPION</div>` +
      `<div class="champ-name">${esc((o.champion || '').toUpperCase())}</div>` +
      (st ? `<div class="champ-sub">Grand Final · ${st.points} pts · ${st.wins} win${st.wins === 1 ? '' : 's'}</div>` : '') +
      `</div>` +
      (f ? `<div class="dash-card dash-final"><div class="dash-card-head"><span>👑 GRAND FINAL</span>` +
           `<span class="dash-done">FINAL STANDINGS</span></div>${standingsTable(f, { advance: false })}</div>` : '');
    return;
  }
  if (o.status === 'final' && o.final) {
    const f = o.final;
    el.innerHTML =
      `<h2 class="dash-section">👑 GRAND FINAL</h2>` +
      `<div class="dash-card dash-final big"><div class="dash-card-head"><span>STANDINGS</span>` +
      `${pips(f)}</div>${standingsTable(f, { advance: false })}</div>`;
    return;
  }
  const n = o.groups.length;
  el.innerHTML =
    `<h2 class="dash-section">📊 GROUP STANDINGS` +
    `<span class="dash-section-note">▲ goes to the Grand Final</span></h2>` +
    `<div class="dash-groups g${n}">${o.groups.map(g => groupCard(g, (o.qualifiers || []).find(q => q.wildcard))).join('')}</div>`;
}

// ── Right: last race, fastest lap, progress ───────────────────
function renderSide(o) {
  const el = document.getElementById('dashSide');
  const lr = o.last_race;
  const medals = ['🥇', '🥈', '🥉', '4'];
  if (o.id !== _dTournamentId) { _dTournamentId = o.id; _dLastKey = null; }
  const fresh = !!lr && _dLastKey !== null && lr.order_key > _dLastKey;
  if (lr && (_dLastKey === null || lr.order_key > _dLastKey)) _dLastKey = lr.order_key;
  else if (!lr && _dLastKey === null) _dLastKey = '';
  const last = lr
    ? `<div class="dash-card dash-last${fresh ? ' fresh' : ''}">` +
      `<div class="dash-card-head"><span>🏁 LAST RACE</span>` +
      `<span class="dash-kind">${esc(lr.heat)} · R${lr.race_num}</span></div>` +
      `<div class="dash-track"><img src="${esc(lr.image_url)}" alt="">` +
      `<span>${esc(lr.track)}</span></div>` +
      `<ol class="dash-podium">${lr.places.map((p, i) =>
        `<li><span class="dash-medal">${medals[i] || i + 1}</span>` +
        `<span class="dash-name">${pdot(p.color)}${esc(p.player)}</span>` +
        (p.dq ? `<span class="dash-pts dash-dq">DQ</span></li>`
              : `<span class="dash-pts">+${p.points}</span></li>`)).join('')}</ol></div>`
    : `<div class="dash-card dash-last"><div class="dash-card-head"><span>🏁 LAST RACE</span></div>` +
      `<div class="dash-free">No races yet. Lights out soon.</div></div>`;

  const fl = o.fastest_lap;
  const fast = fl
    ? `<div class="dash-card dash-fast"><div class="dash-card-head"><span>⏱ FASTEST LAP</span>` +
      (fl.all_time ? '<span class="dash-done">★ ALL-TIME RECORD</span>' : '') + `</div>` +
      `<div class="dash-fast-time">${esc(fl.time)}</div>` +
      `<div class="dash-fast-who">${esc(fl.player)}</div>` +
      `<div class="dash-fast-track">${esc(fl.track)}</div></div>`
    : '';

  const pct = o.races_total ? Math.min(100, Math.round(100 * o.races_done / o.races_total)) : 0;
  const prog =
    `<div class="dash-card dash-progress"><div class="dash-card-head"><span>📈 TOURNAMENT</span>` +
    `<span class="dash-kind">${o.races_done}/${o.races_total} RACES</span></div>` +
    `<div class="dash-bar"><span style="width:${pct}%"></span></div></div>`;

  el.innerHTML = last + fast + prog;
}

// ── Apply + poll ──────────────────────────────────────────────
function apply(data) {
  const o = data.tournament;
  document.getElementById('dashEmpty').hidden = !!o;
  document.getElementById('dashMain').hidden = !o;
  document.getElementById('dashHeadline').hidden = !o;
  document.getElementById('dashStrip').hidden = !o;
  if (!o) {
    document.getElementById('dashName').textContent = 'BEERIO KART PRO';
    document.getElementById('dashEmptyMsg').textContent = data.missing
      ? 'This tournament no longer exists. Open /dashboard to follow the current one.'
      : 'No tournament yet. Start one and it shows up here by itself.';
    return;
  }
  const main = document.getElementById('dashMain');
  main.dataset.status = o.status;
  renderTop(o);
  renderSwitches(o);
  renderCenter(o);
  renderSide(o);
}

async function poll() {
  const pinned = document.body.dataset.pinned;
  const conn = document.getElementById('dashConn');
  try {
    const resp = await fetch('/dashboard/data' + (pinned ? `?t=${pinned}` : ''),
                             { cache: 'no-store' });
    // A lost sign-in comes back as a redirect to the login page.
    if (!resp.ok || resp.redirected) throw new Error(`HTTP ${resp.status}`);
    const text = await resp.text();
    if (text !== _dLastJson) {
      _dLastJson = text;
      apply(JSON.parse(text));
    }
    conn.classList.remove('off');
    conn.textContent = 'LIVE';
  } catch (err) {
    console.error(err);
    conn.classList.add('off');
    conn.textContent = 'OFFLINE';
  }
}

function tick() {
  const now = new Date();
  document.getElementById('dashClock').textContent =
    now.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
}

// Keep the monitor awake and the cursor out of the way. Both best
// effort: the wake lock needs HTTPS and a visible tab.
async function keepAwake() {
  try {
    if ('wakeLock' in navigator && document.visibilityState === 'visible') {
      await navigator.wakeLock.request('screen');
    }
  } catch (_) { /* not supported or not allowed */ }
}

let _cursorTimer = null;
function wakeCursor() {
  document.body.classList.remove('dash-hide-cursor');
  clearTimeout(_cursorTimer);
  _cursorTimer = setTimeout(() => document.body.classList.add('dash-hide-cursor'), 3000);
}

document.addEventListener('DOMContentLoaded', () => {
  tick();
  setInterval(tick, 15000);
  poll();
  setInterval(poll, POLL_MS);
  window.onLiveChange?.(poll);
  keepAwake();
  document.addEventListener('visibilitychange', keepAwake);
  document.addEventListener('mousemove', wakeCursor);
  wakeCursor();
  // Double-click anywhere toggles fullscreen.
  document.addEventListener('dblclick', () => {
    if (document.fullscreenElement) document.exitFullscreen?.();
    else document.documentElement.requestFullscreen?.();
  });
});
