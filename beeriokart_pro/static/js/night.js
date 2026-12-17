/* ═══════════════════════════════════════════════════════════
   Beerio Kart Pro, night.js
   The casual night page: this round's tables, who sits out, the
   next round as it would be drawn, the leaderboard and the roster,
   with the same 5s live refresh the session page uses.
   Relies on helpers from main.js (showToast, esc, PLAYER_COLORS,
   fillCaptureSelect).
   ═══════════════════════════════════════════════════════════ */

let _night        = null;   // last rendered overview payload
let _nLiveKey     = null;   // /state key of that payload
let _nRefreshing  = false;
let _nPrevRound   = null;   // to announce a new round
let _nPrevStatus  = null;   // to catch the night ending

function ndot(color) {
  if (!color) return '';
  return `<span class="pdot" style="background:${color}; color:${color}"></span>`;
}

// Names with their seat colour: seat order is P1-P4 controller order.
function seatList(players) {
  return players.map((p, i) =>
    `<span class="rs-player">${ndot(PLAYER_COLORS[i])}${esc(p)}</span>`).join('');
}

function fmtAvg(value) {
  return (Math.round(value * 10) / 10).toFixed(1);
}

// ── Run sheet ─────────────────────────────────────────────────
function _nNow(table) {
  const race = Math.min(table.race_count + 1, table.races_target);
  const prog = table.done
    ? `<span class="chip progress-chip done">${table.race_count}/${table.races_target} ✓</span>`
    : `<span class="chip progress-chip">RACE ${race} OF ${table.races_target}</span>`;
  const pend = table.pending_count
    ? `<a class="chip pending-chip admin-only" href="/sessions/${table.session_id}">` +
      `${table.pending_count} TO REVIEW</a>` : '';
  let how;
  if (!table.capture) {
    how = '<span class="rs-how">✍ Enter each race by hand</span>';
  } else if (table.watcher) {
    how = '<span class="watcher-badge">CAPTURE LIVE</span>';
  } else {
    how = `<span class="rs-how warn admin-only">📸 Start the watcher on Switch ${table.switch}</span>`;
  }
  return `<div class="rs-slot now">` +
         `<div class="rs-slot-head"><span class="rs-tag">NOW</span>${prog}${pend}</div>` +
         `<div class="rs-players">${seatList(table.players)}</div>` +
         `<div class="rs-slot-foot">${how}<span style="flex:1;"></span>` +
         `<a class="rs-open admin-only" href="/sessions/${table.session_id}">OPEN →</a></div></div>`;
}

function _nNext(players) {
  return `<div class="rs-slot next">` +
         `<div class="rs-slot-head"><span class="rs-tag">NEXT</span></div>` +
         `<div class="rs-players">${seatList(players)}</div></div>`;
}

function _nSwitchCard(num, table, upcoming, capture) {
  const kind = capture ? '📸 AUTO-CAPTURE' : '✍ MANUAL';
  let body = table ? _nNow(table)
    : '<div class="rs-slot free"><div class="rs-free">FREE</div>' +
      '<div class="rs-players">No table here this round.</div></div>';
  if (upcoming) body += _nNext(upcoming.players);
  return `<div class="rs-card${table ? '' : ' idle'}">` +
         `<div class="rs-card-head"><span>SWITCH ${num}</span>` +
         `<span class="rs-kind">${kind}</span></div>${body}</div>`;
}

function _nBenchCard(o, showNext) {
  const now  = o.bench.length
    ? o.bench.map(p => `<span class="rs-player">${esc(p)}</span>`).join('')
    : '<span class="rs-how">Nobody, everyone is racing.</span>';
  const next = (o.upcoming.bench || []);
  let body = `<div class="rs-slot"><div class="rs-slot-head"><span class="rs-tag">NOW</span></div>` +
             `<div class="rs-players">${now}</div></div>`;
  if (showNext) {
    body += `<div class="rs-slot next"><div class="rs-slot-head"><span class="rs-tag">NEXT</span></div>` +
            `<div class="rs-players">${next.length
              ? next.map(p => `<span class="rs-player">${esc(p)}</span>`).join('')
              : '<span class="rs-how">Nobody.</span>'}</div></div>`;
  }
  return `<div class="rs-card bench"><div class="rs-card-head"><span>SITTING OUT</span>` +
         `<span class="rs-kind">☕ BACK IN SOON</span></div>${body}</div>`;
}

function renderNightSheet(o) {
  const box = document.getElementById('nightSheet');
  if (!box) return;
  const playing = o.status === 'playing';
  const nextNum = o.upcoming.round;

  let cta = '';
  if (playing) {
    const ready = o.action === 'next';
    cta = `<button class="btn ${ready ? 'btn-green' : 'btn-gray'} btn-nav admin-only" ` +
          `onclick="startNextRound()"${o.upcoming.error ? ' disabled' : ''}>` +
          `▶ START ROUND ${nextNum}</button>`;
    if (o.can_undo) {
      cta += '<button class="btn btn-gray btn-nav admin-only" onclick="undoRound()" ' +
             'title="Take this round back (nobody has raced in it yet)">↩ UNDO ROUND</button>';
    }
    cta += '<button class="btn btn-gray btn-nav admin-only" onclick="endNight()">🏁 END NIGHT</button>';
  } else {
    cta = '<button class="btn btn-gray btn-nav admin-only" onclick="resumeNight()">▶ ONE MORE ROUND</button>';
  }
  let html =
    `<div class="rs-headline rs-${o.action === 'next' ? 'advance' : o.action}">` +
    `<span class="rs-what">WHAT'S NEXT</span>` +
    `<span class="rs-line">${esc(spectatorLine(o.headline))}</span>${cta}</div>`;

  if (playing) {
    // One card per Switch that has a table now or gets one next round.
    const nums = new Set(o.tables.map(t => t.switch));
    (o.upcoming.tables || []).forEach(t => nums.add(t.switch));
    const cards = [...nums].sort((a, b) => a - b).map(num =>
      _nSwitchCard(num,
                   o.tables.find(t => t.switch === num),
                   (o.upcoming.tables || []).find(t => t.switch === num),
                   num <= o.capture_switches));
    const hasBench = o.bench.length || (o.upcoming.bench || []).length;
    if (hasBench) cards.push(_nBenchCard(o, !o.upcoming.error));
    html += `<div class="rs-grid">${cards.join('')}</div>`;
    if (o.upcoming.error) {
      html += `<div class="form-hint" style="color:var(--red);">Next round: ${esc(o.upcoming.error)}.</div>`;
    }
  }
  box.innerHTML = html;
}

// ── Leaderboard ───────────────────────────────────────────────
function renderNightBoard(o) {
  const body = document.getElementById('nightBoard');
  if (!body) return;
  const raced = o.leaderboard.some(r => r.races > 0);
  body.innerHTML = o.leaderboard.map(r => {
    const cls = [];
    if (raced && r.races > 0 && !r.provisional && r.rank <= 3) cls.push(`rank-${r.rank}`);
    else cls.push('rank-other');
    if (r.races === 0) cls.push('unraced');
    const medal = (raced && r.races > 0 && !r.provisional && r.rank <= 3)
      ? ` <span>${['🥇', '🥈', '🥉'][r.rank - 1]}</span>` : '';
    const tag = (r.provisional && r.races > 0)
      ? ' <span class="chip few-chip" title="Fewer than half the races of the busiest player">FEW RACES</span>' : '';
    const avg = r.races ? fmtAvg(r.avg_points) : '-';
    return `<tr class="${cls.join(' ')}">` +
           `<td><span class="rank-badge">${r.races ? r.rank : '-'}</span></td>` +
           `<td><a class="player-name board-link" href="/players/${encodeURIComponent(r.player)}">` +
           `${esc(r.player)}</a>${medal}${tag}</td>` +
           `<td class="num${o.ranking === 'average' ? ' points-cell' : ' mut-cell'}">${avg}</td>` +
           `<td class="num${o.ranking === 'total' ? ' points-cell' : ' mut-cell'}">${r.points}</td>` +
           `<td class="num mut-cell">${r.races}</td>` +
           `<td class="num wins-cell">${r.wins}</td></tr>`;
  }).join('');
  document.querySelectorAll('.night-board th[data-col]').forEach(th =>
    th.classList.toggle('sorted', th.dataset.col === o.ranking));
  document.querySelectorAll('#rankingSeg button').forEach(btn =>
    btn.classList.toggle('active', btn.dataset.ranking === o.ranking));
  const hint = document.getElementById('nightBoardHint');
  if (hint) {
    hint.textContent = o.ranking === 'average'
      ? 'Average points per race: sitting out a round costs nothing.'
      : 'Total points: every race you play adds to your score.';
  }
}

// ── Roster ────────────────────────────────────────────────────
function renderNightRoster(o) {
  const box = document.getElementById('nightRoster');
  if (!box) return;
  box.innerHTML = o.roster.map(p => {
    let state;
    if (!p.active) state = '<span class="chip">☕ ON A BREAK</span>';
    else if (p.playing) state = '<span class="chip state-playing">RACING</span>';
    else state = '<span class="chip state-waiting">WAITING</span>';
    const arg = JSON.stringify(p.name).replace(/"/g, '&quot;');
    const toggle = p.active
      ? `<button class="btn btn-gray btn-icon admin-only" title="Take a break (out from the next round)" ` +
        `onclick="setNightActive(${arg}, false)">☕</button>`
      : `<button class="btn btn-green btn-icon admin-only" title="Back in the rotation" ` +
        `onclick="setNightActive(${arg}, true)">▶</button>`;
    return `<div class="roster-row${p.active ? '' : ' away'}">` +
           `<span class="player-name">${esc(p.name)}</span>` +
           `<span class="roster-rounds">${p.rounds} round${p.rounds === 1 ? '' : 's'}</span>` +
           `${state}<span class="roster-actions">${toggle}` +
           `<button class="btn btn-gray btn-icon admin-only" title="Fix the name" ` +
           `onclick="renameNightPlayer(${arg})">✏️</button></span></div>`;
  }).join('');
}

// ── Rounds so far ─────────────────────────────────────────────
function renderNightHistory(o) {
  const box = document.getElementById('nightHistory');
  if (!box) return;
  box.innerHTML = o.history.map(r =>
    `<div class="round-row"><span class="round-num">R${r.round}</span><div class="round-tables">` +
    r.tables.map(t =>
      `<a class="round-table" href="/sessions/${t.session_id}">` +
      `<span class="round-switch">SWITCH ${t.switch}</span>${esc(t.players.join(', '))}</a>`
    ).join('') + '</div></div>').join('') ||
    '<div class="empty-state" style="padding:18px;">No rounds yet.</div>';
}

function renderNightHeader(o) {
  const label = document.getElementById('nightRoundLabel');
  if (label) label.textContent = o.status === 'complete' ? 'NIGHT OVER' : `ROUND ${o.round}`;
  const count = document.getElementById('nightRaceCount');
  if (count) count.textContent = `${o.total_races} RACE${o.total_races === 1 ? '' : 'S'} · ` +
                                 `${o.roster.length} PLAYERS`;
  const h1 = document.querySelector('.marquee h1');
  if (h1) h1.textContent = `🍻 ${o.name}`;
  document.title = `🍻 ${o.name} – Beerio Kart Pro`;

  const banner = document.getElementById('nightWinnerBanner');
  if (!banner) return;
  if (o.status !== 'complete' || !o.winner) {
    banner.style.display = 'none';
    return;
  }
  document.getElementById('nightWinnerName').textContent = o.winner.toUpperCase();
  const row = o.leaderboard.find(r => r.player.toLowerCase() === o.winner.toLowerCase());
  document.getElementById('nightWinnerSub').textContent = row
    ? `${fmtAvg(row.avg_points)} points per race · ${row.points} pts over ${row.races} races · ` +
      `${row.wins} win${row.wins === 1 ? '' : 's'}`
    : '';
  banner.style.display = '';
}

// ── Apply + live refresh ──────────────────────────────────────
function applyNightData(o) {
  if (_nPrevRound !== null && o.round > _nPrevRound && o.status === 'playing') {
    showToast('info', `▶ Round ${o.round}: check your seats`);
  }
  _nPrevRound = o.round;
  const justEnded = _nPrevStatus === 'playing' && o.status === 'complete' && o.winner;
  _nPrevStatus = o.status;

  _night = o;
  renderNightHeader(o);
  renderNightSheet(o);
  renderNightBoard(o);
  renderNightRoster(o);
  renderNightHistory(o);

  if (justEnded && typeof celebrateRecord === 'function') {
    // Borrow the record takeover (confetti, fanfare, click to dismiss).
    const tk = document.getElementById('recordTakeover');
    const kicker = tk && tk.querySelector('.rt-kicker');
    const title  = tk && tk.querySelector('.rt-title');
    if (kicker) kicker.textContent = '★ THAT IS A WRAP ★';
    if (title)  title.innerHTML = 'WINNER OF<br>THE NIGHT';
    celebrateRecord({ player: o.winner, time: '🏁', track: o.name, style: 'takeover' });
  }
}

async function refreshNightData() {
  if (!_night || _nRefreshing) return false;
  _nRefreshing = true;
  try {
    const resp = await fetch(`/nights/${_night.id}/data`);
    if (!resp.ok || !(resp.headers.get('content-type') || '').includes('json')) return false;
    applyNightData(await resp.json());
    return true;
  } catch (err) {
    console.error('night refresh failed', err);
    return false;
  } finally {
    _nRefreshing = false;
  }
}

async function pollNightState() {
  if (!_night || document.visibilityState !== 'visible') return;
  try {
    const resp = await fetch(`/nights/${_night.id}/state`);
    if (!resp.ok || !(resp.headers.get('content-type') || '').includes('json')) return;
    const key = await resp.text();
    if (key !== _nLiveKey && await refreshNightData()) _nLiveKey = key;
  } catch (_) { /* offline blip, try again next tick */ }
}

// ── Actions ───────────────────────────────────────────────────
async function nightCall(path, method, body) {
  try {
    const resp = await fetch(`/nights/${_night.id}${path}`, {
      method,
      headers: { 'Content-Type': 'application/json' },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    const data = await resp.json();
    if (!resp.ok || data.error) {
      showToast('error', data.error || 'That did not work');
      return null;
    }
    return data;
  } catch (err) {
    console.error(err);
    showToast('error', 'Network error');
    return null;
  }
}

async function startNextRound() {
  const o = _night;
  if (!o) return;
  if (o.action !== 'next') {
    const open = o.tables.filter(t => !t.done).map(t => `Switch ${t.switch}`);
    if (open.length && !confirm(
        `${open.join(' and ')} still ${open.length > 1 ? 'have' : 'has'} races left in ` +
        `round ${o.round}. Start round ${o.upcoming.round} anyway?`)) {
      return;
    }
  }
  if (await nightCall('/rounds', 'POST', {})) await refreshNightData();
}

async function undoRound() {
  if (!_night || !confirm(`Take round ${_night.round} back? Nobody has raced in it yet.`)) return;
  if (await nightCall('/rounds/latest', 'DELETE')) {
    showToast('success', `Back to round ${_night.round - 1}`);
    await refreshNightData();
  }
}

async function endNight() {
  const o = _night;
  if (!o) return;
  const top = o.leaderboard.find(r => r.races > 0);
  if (!confirm(top
      ? `End the night? ${top.player} is on top (ranked by ` +
        `${o.ranking === 'average' ? 'average' : 'total'} points).`
      : 'End the night? No races have been confirmed yet.')) {
    return;
  }
  const data = await nightCall('/end', 'POST', {});
  if (data) {
    showToast('success', data.winner ? `🏁 ${data.winner} wins the night!` : 'Night ended');
    await refreshNightData();
  }
}

async function resumeNight() {
  if (await nightCall('/resume', 'POST', {})) {
    showToast('success', 'Back on. Start the next round when ready');
    await refreshNightData();
  }
}

async function setNightRanking(ranking) {
  if (!_night || _night.ranking === ranking) return;
  if (document.body.classList.contains('role-viewer')) return;
  if (await nightCall('', 'PATCH', { ranking })) await refreshNightData();
}

async function addNightPlayer() {
  const input = document.getElementById('nightAddInput');
  const name  = input?.value.trim();
  if (!name) { input?.focus(); return; }
  if (await nightCall('/roster', 'POST', { add: name })) {
    input.value = '';
    showToast('success', `${name} is in from the next round`);
    await refreshNightData();
  }
}

async function setNightActive(name, active) {
  if (await nightCall('/roster', 'POST', { name, active })) {
    showToast('info', active ? `${name} is back in the rotation`
                             : `${name} is taking a break`);
    await refreshNightData();
  }
}

async function renameNightPlayer(name) {
  const to = prompt(`New name for ${name}:`, name);
  if (to === null || !to.trim() || to.trim() === name) return;
  if (await nightCall('/roster', 'POST', { rename: { from: name, to: to.trim() } })) {
    showToast('success', 'Name fixed');
    await refreshNightData();
  }
}

// ── Edit night ────────────────────────────────────────────────
function openEditNightModal() {
  const o = _night;
  if (!o) return;
  document.getElementById('editNightName').value = o.name;
  document.getElementById('editNightRaces').value = String(o.races_per_round);
  document.getElementById('editNightSwitches').value = String(o.switches);
  fillCaptureSelect('editNightCapture', o.switches, o.capture_switches);
  document.getElementById('editNightModal')?.classList.add('active');
}

function closeEditNightModal() {
  document.getElementById('editNightModal')?.classList.remove('active');
}

async function submitEditNight() {
  const name = document.getElementById('editNightName')?.value.trim();
  if (!name) { document.getElementById('editNightName')?.focus(); return; }
  const num = id => parseInt(document.getElementById(id)?.value, 10);
  const btn = document.getElementById('editNightBtn');
  if (btn) btn.disabled = true;
  const ok = await nightCall('', 'PATCH', {
    name,
    races_per_round: num('editNightRaces') || _night.races_per_round,
    switches: num('editNightSwitches') || _night.switches,
    capture_switches: num('editNightCapture') || 0,
  });
  if (btn) btn.disabled = false;
  if (ok) {
    closeEditNightModal();
    showToast('success', 'Night updated');
    await refreshNightData();
  }
}

// ── Init ──────────────────────────────────────────────────────
document.addEventListener('DOMContentLoaded', () => {
  if (!window.NIGHT_SEED) return;
  applyNightData(window.NIGHT_SEED);
  setInterval(pollNightState, 5000);
  window.onLiveChange?.(pollNightState);
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible') pollNightState();
  });
});

window.startNextRound      = startNextRound;
window.undoRound           = undoRound;
window.endNight            = endNight;
window.resumeNight         = resumeNight;
window.setNightRanking     = setNightRanking;
window.addNightPlayer      = addNightPlayer;
window.setNightActive      = setNightActive;
window.renameNightPlayer   = renameNightPlayer;
window.openEditNightModal  = openEditNightModal;
window.closeEditNightModal = closeEditNightModal;
window.submitEditNight     = submitEditNight;
