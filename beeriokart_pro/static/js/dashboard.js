// Beerio Kart Pro · spectator display
const POLL_MS = 5000;
let _dLastJson = null;
let tournament = null;
const byId = id => document.getElementById(id);
const reduceMotion = matchMedia('(prefers-reduced-motion: reduce)');

function esc(s) {
  return String(s ?? '').replaceAll('&', '&amp;').replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;').replaceAll('"', '&quot;').replaceAll("'", '&#39;');
}

function heats(o) {
  return o.final ? [...o.groups, o.final] : o.groups;
}

function rows(block) {
  const ranked = block.standings.slice();
  const have = new Set(ranked.map(r => r.player.toLowerCase()));
  for (const player of block.players) {
    if (!have.has(player.toLowerCase())) ranked.push({player, points: 0, wins: 0});
  }
  return ranked;
}

function seat(block, name) {
  const n = block.players.indexOf(name) + 1;
  return n ? `<span class="seat seat-${n}">P${n}</span>` : '';
}

function latest(blocks) {
  return blocks.flatMap(b => b.races)
    .reduce((a, b) => !a || b.order_key > a.order_key ? b : a, null);
}

function racePips(block) {
  let pending = block.pending_count;
  let html = '';
  const count = Math.max(block.races_target, block.race_count + pending);
  for (let i = 1; i <= count; i++) {
    const race = block.races.find(r => r.race_num === i);
    if (race) {
      const label = esc(`${race.heat} · Race ${i} · ${race.track}`);
      html += `<button class="pip" data-race="${race.id}" aria-label="${label}" title="${label}">${i}</button>`;
    } else {
      const review = pending > 0;
      if (review) pending--;
      const current = i === block.race_count + block.pending_count + 1;
      html += `<span class="pip ${review ? 'pending' : current ? 'current' : ''}">${i}</span>`;
    }
  }
  return `<div class="pips">${html}</div>`;
}

function raceWinner(race) {
  return race.places.find(p => parseInt(p.place, 10) === 1 && !p.dq);
}

function banner(race, block) {
  if (!race) return '';
  const winner = raceWinner(race);
  const label = race.session_id === block.session_id ? '' : race.heat + ' · ';
  const art = race.has_art ? `<img alt="" src="${esc(race.image_url)}">` : '';
  return `<button class="finish" data-race="${race.id}" aria-haspopup="dialog">
    ${art}<span class="finish-copy"><span class="eyebrow">${esc(label)}Race ${race.race_num} · ${winner ? 'Winner' : 'Result'}</span>
    <strong>${winner ? esc(winner.player) : 'View results'}</strong>
    <span class="course">${esc(race.track)}</span></span></button>`;
}

// Rank, tiebreaks and wildcard selection come from the tournament planner.
// Only confirmed competitors may be inside the cut. Exact ties stay open.
function groupStandings(block, o) {
  const ranked = rows(block);
  const slots = block.advance_slots || 0;
  const cut = ranked[slots - 1];
  const wildcard = slots && o.qualifiers.find(q => q.wildcard);
  const tie = (a, b) => a && b && a.points === b.points && a.wins === b.wins;
  return `<div class="standings" data-session="${block.session_id}">
    <div class="board-head eyebrow"><span>${block.race_count ? 'Standings' : 'Controller order'}</span><span>Pts</span></div>` +
    ranked.map((r, i) => {
      const scored = i < block.standings.length;
      const prev = block.previous_order.indexOf(r.player);
      const delta = prev < 0 ? 0 : prev - i;
      const move = delta ? `<span class="move ${delta > 0 ? 'up' : 'down'}">${delta > 0 ? '▲' : '▼'}${Math.abs(delta)}</span>` : '';
      let note = '', style = '';
      if (scored && slots) {
        if ((block.tie && tie(r, cut)) || (i === 1 && wildcard?.tie && tie(r, wildcard))) {
          note = 'Tie'; style = 'tied';
        } else if (i < slots || (i === slots && wildcard?.player === r.player && wildcard.group === block.label)) {
          note = i >= slots ? 'Wild card' : block.done ? 'Qualified' : 'Advancing';
          style = 'through';
        } else if (i === slots) {
          const gap = cut.points - r.points;
          note = gap ? `${gap} pt${gap === 1 ? '' : 's'} back` : 'Behind on wins';
        }
      }
      return `<div class="standing ${style}" data-player="${esc(r.player)}">
        <span class="rank">${scored ? i + 1 : '–'}</span>${seat(block, r.player)}
        <strong>${esc(r.player)}</strong>${move}
        <span class="note">${note}</span><b>${r.points}</b>
      </div>`;
    }).join('') + '</div>';
}

function laneHeader(card, block, final = false) {
  const played = block.race_count + block.pending_count;
  const status = block.done ? 'Finished' : played >= block.races_target ? 'In review'
    : `Race ${played + 1} of ${block.races_target}`;
  return `<header class="lane-head"><h2>Switch ${card.num}</h2>
    <strong>${final ? 'Grand Final' : 'Group ' + esc(block.label)}</strong>
    <span class="race-count">${status}</span>
    ${racePips(block)}</header>`;
}

function groupLane(o, card, result) {
  const assigned = o.groups.filter(b => b.switch === card.num);
  const active = card.now || card.review?.at(-1);
  const block = assigned.find(b => b.session_id === (active?.session_id ?? result?.session_id));
  if (!block) return `<header class="lane-head"><h2>Switch ${card.num}</h2></header><div class="free">Available</div>`;
  const next = card.next[0];
  const roster = next ? `<div class="up-next"><span class="eyebrow">Up next · ${esc(next.title)}</span>
    <div>${next.players.map(p => `<span>${seat(next,p)}${esc(p)}</span>`).join('')}</div></div>` : '';
  return laneHeader(card, block) + banner(result, block) + groupStandings(block, o) + roster;
}

// Show the host's actual picks in controller order, including any tiebreak overrides.
function startingGrid(o) {
  return `<section class="grid-list"><h2>Starting grid</h2>
    ${o.final.players.map(name => {
      const group = o.groups.find(g => g.players.includes(name));
      const score = group?.standings.find(r => r.player === name);
      return `<div class="starter">${seat(o.final, name)}<strong>${esc(name)}</strong>
        ${group ? `<span>Group ${esc(group.label)}</span>` : ''}
        ${score ? `<b>${score.points} pts · ${winCount(score)}</b>` : ''}</div>`;
    }).join('')}
    <p>Everyone starts the final on zero points.</p></section>`;
}

function winCount(row) {
  return `${row.wins} win${row.wins === 1 ? '' : 's'}`;
}

function raceLog(races, title) {
  if (!races.length) return '';
  return `<section class="race-log"><h2>${title}</h2>
    ${races.map(race => {
      const winner = raceWinner(race);
      const stage = race.heat === 'GRAND FINAL' ? 'Final' : race.heat;
      return `<button class="log-entry" data-race="${race.id}" aria-haspopup="dialog">
        <span class="eyebrow">${esc(stage)} · R${race.race_num}</span>
        <span>${esc(race.track)}</span><strong>${winner ? esc(winner.player) : 'Results'}</strong>
        <span aria-hidden="true">↗</span></button>`;
    }).join('')}</section>`;
}

function finalBoard(block) {
  const [leader, second] = block.standings;
  const sharesLead = row => row && row.points === leader.points && row.wins === leader.wins;
  const tiedLead = sharesLead(second);
  return `<section class="standings" data-session="${block.session_id}">
    <h2>Championship standings</h2>
    <p>${block.race_count} of ${block.races_target} final races scored</p>
    ${rows(block).map((row, i) => {
      const scored = i < block.standings.length;
      const gap = scored ? leader.points - row.points : 0;
      const tied = scored && tiedLead && sharesLead(row);
      const status = !scored ? 'Unscored' : tied ? 'Tied for lead' : !i ? 'Leader'
        : gap ? `${gap} pt${gap === 1 ? '' : 's'} back` : 'Behind on wins';
      const width = leader?.points ? 100 * row.points / leader.points : 0;
      return `<div class="standing ${tied ? 'tied' : scored && !i ? 'through' : ''}" data-player="${esc(row.player)}">
        <span class="rank">${scored ? (tied ? 1 : i+1) : '–'}</span>
        <div class="driver"><strong>${esc(row.player)}</strong>
          <span>${status} · ${winCount(row)}</span></div>
        ${seat(block, row.player)}
        <b>${row.points}<small> pts</small></b>
        <i style="width:${width}%"></i>
      </div>`;
    }).join('')}</section>`;
}

function renderFinal(main, o, previous) {
  const final = o.final;
  const lane = main.firstElementChild;
  lane.dataset.switch = final.switch;
  const side = main.querySelector('aside');
  const result = latest([final]);
  const recent = heats(o).flatMap(b => b.races)
    .sort((a, b) => b.order_key.localeCompare(a.order_key));
  let left, right;
  if (o.status === 'complete') {
    left = podium(o);
    right = raceLog(final.races.slice().reverse(), 'Final race winners');
  } else {
    left = laneHeader(o.run_sheet.switches[0], final, true);
    if (!result) {
      left += startingGrid(o);
      right = raceLog(recent.slice(0, 6), 'Latest heat winners') ||
        `<section class="format"><h2>Grand Final</h2><strong>${final.races_target} races</strong>
          <p>Most points wins the title. Race wins break a points tie.</p></section>`;
    } else {
      left += banner(result, final) +
        raceLog(recent.filter(r => r.id !== result.id).slice(0, 3), 'Previous winners');
      right = finalBoard(final);
    }
  }
  updateLane(lane, left, result, previous);
  updateLane(side, right, result, previous);
}

function resultList(race) {
  return `<ol class="placings">${race.places.map(p => `<li><span>${esc(p.place)}</span>
    <strong>${esc(p.player)}</strong><b>${p.dq ? 'DQ' : '+' + p.points}</b></li>`).join('')}</ol>`;
}

function podium(o) {
  const finalists = rows(o.final);
  const sorted = [...finalists.filter(p => p.player === o.champion),
                  ...finalists.filter(p => p.player !== o.champion)];
  return `<div class="podium">
    <svg class="crown" viewBox="0 0 100 68" aria-hidden="true">
      <path fill="#ffca22" d="M4 14 28 31 50 3 72 31 96 14 85 56H15Z"/>
      <path fill="#ffed94" d="M4 14 28 31 15 56ZM50 3 63 56H37ZM96 14 85 56 72 31Z"/>
      <path fill="#ed9323" d="M15 59H85V67H15Z"/>
      <path fill="#ae483b" d="M50 27 56 36 50 45 44 36Z"/>
    </svg>
    <span class="eyebrow">Tournament champion</span>
    <h2>${esc(o.champion)}</h2>
    <div class="steps">${[1,0,2].map(i => {
      const r = sorted[i];
      return r ? `<div class="step place-${i+1}"><strong>${i ? esc(r.player) : '★'}</strong>
          <span>${r.points} pts</span><b>${i+1}</b></div>` : '';
    }).join('')}</div>
    ${sorted[3] ? `<p>4th · ${esc(sorted[3].player)} · ${sorted[3].points} pts</p>` : ''}
  </div>`;
}

function updateLane(el, html, race, previous) {
  // Keep the other console's in-flight animation and keyboard focus intact.
  if (el._markup === html) return;
  const oldBoard = el.querySelector('.standings');
  const positions = new Map(Array.from(el.querySelectorAll('.standing'),
    row => [row.dataset.player, row.getBoundingClientRect().top]));
  const focus = el.contains(document.activeElement) ? document.activeElement : null;
  el.innerHTML = html;
  el._markup = html;
  if (focus?.dataset.race) {
    el.querySelector(`.${focus.classList[0]}[data-race="${focus.dataset.race}"]`)?.focus({preventScroll: true});
  }
  if (reduceMotion.matches) return;
  const champion = el.querySelector('.podium');
  if (champion) {
    confetti(champion, 100);
    return;
  }
  if (!previous || !race) return;
  const before = heats(previous).find(b => b.session_id === race.session_id);
  if (before?.races.some(r => r.order_key >= race.order_key)) return;
  const board = el.querySelector('.standings');
  if (board && board.dataset.session === oldBoard?.dataset.session) {
    for (const row of board.querySelectorAll('.standing')) {
      const start = positions.get(row.dataset.player);
      const dy = start - row.getBoundingClientRect().top;
      if (dy) row.animate([{transform: `translateY(${dy}px)`}, {transform:'none'}],
                          {duration: 530, easing: 'cubic-bezier(.2,.8,.25,1)'});
    }
  }
  const finish = el.querySelector('.finish');
  if (finish && raceWinner(race)) confetti(finish, 24);
}

function confetti(finish, count) {
  finish.classList.add('celebrate');
  const distance = finish.clientHeight + 20;
  for (let i = 0; i < count; i++) {
    const piece = document.createElement('i');
    finish.appendChild(piece);
    piece.style.left = `${(i * 37) % 100}%`;
    const fall = piece.animate([{transform: 'translateY(-15px)'}, {
      transform: `translate(${(i % 7 - 3) * 22}px, ${distance}px) rotate(600deg)`}],
      {duration: 950 + i * 32, delay: (i * 73) % (count * 20)});
    fall.onfinish = () => piece.remove();
  }
}

function renderMain(o, previous) {
  const main = byId('dashMain');
  // At the break, keep every group's cut visible until the host
  // selects the finalists. A Switch may have finished several groups.
  const recap = o.run_sheet.action === 'advance';
  const cards = recap ? o.groups.map(b => ({num: b.switch, now: b, next: []}))
                      : o.run_sheet.switches;
  const final = o.final;
  const mode = final ? o.status : 'group';
  main.dataset.mode = mode;
  main.dataset.count = final ? 1 : cards.length;
  const layout = `${o.id}-${mode}-${recap}-${cards.map(c => c.num).join('-')}`;
  if (layout !== main.dataset.layout) {
    main.dataset.layout = layout;
    main.innerHTML = final ? '<section class="lane"></section><aside></aside>'
      : cards.map(c => `<section class="lane" data-switch="${c.num}"></section>`).join('');
  }
  if (!final) {
    cards.forEach((card,i) => {
      const last = latest(recap ? [card.now] : o.groups.filter(b => b.switch === card.num));
      const html = recap ? laneHeader(card, card.now) + banner(last, card.now) + groupStandings(card.now, o)
                         : groupLane(o, card, last);
      updateLane(main.children[i], html, last, previous);
    });
    return;
  }
  renderFinal(main, o, previous);
}

function renderWatchers(watchers) {
  const panel = byId('watchers');
  const html = '<span class="eyebrow">Watchers</span>' + watchers.map(w =>
    `<span class="watcher ${w.state}" aria-label="Switch ${w.switch} watcher ${w.state}">
      <span class="wheel">${w.switch}</span>${w.state}</span>`).join('');
  if (panel._markup !== html) {
    panel.innerHTML = html;
    panel._markup = html;
  }
}

function renderFoot(o) {
  renderWatchers(o.watchers);
  const fl = o.fastest_lap;
  const fast = byId('dashFast');
  const changed = fl && tournament?.id === o.id && tournament.fastest_lap &&
    fl.seconds < tournament.fastest_lap.seconds;
  fast.innerHTML = fl ? `<span class="eyebrow">${fl.all_time ? '★ Track record' : 'Fastest lap'}</span>
    <b>${esc(fl.time)}</b><strong>${esc(fl.player)}</strong><span>${esc(fl.track)}</span>` : '';
  if (changed && !reduceMotion.matches) fast.animate([{background:'#61471e'}, {background:'transparent'}], 2200);
  const progress = byId('dashProgress');
  progress.querySelector('span').textContent = `${o.races_done} / ${o.races_total} races`;
  progress.querySelector('i').style.width = `${Math.min(100, o.races_done / o.races_total * 100)}%`;
  byId('history').hidden = !o.last_race;
}

function showRace(id) {
  const block = heats(tournament).find(b => b.races.some(r => r.id === id));
  const dialog = byId('raceDialog');
  if (!block) { dialog.close(); return; }
  const race = block.races.find(r => r.id === id);
  byId('dashRace').innerHTML = heats(tournament).flatMap(b => b.races).map(r =>
    `<option value="${r.id}" ${r.id === id ? 'selected' : ''}>${esc(r.heat)} · R${r.race_num} · ${esc(r.track)}</option>`).join('');
  const detail = byId('raceDetail');
  detail.innerHTML = `<div class="last-result"><h2>${esc(race.track)}</h2>${resultList(race)}</div>`;
  if (!dialog.open) dialog.showModal();
}

function apply(data) {
  const o = data.tournament;
  const previous = tournament?.id === o?.id ? tournament : null;
  const dialog = byId('raceDialog');
  if (!previous) dialog.close();
  byId('dashEmpty').hidden = !!o;
  byId('dashMain').hidden = byId('dashFoot').hidden = !o;
  if (!o) {
    tournament = null;
    document.title = byId('dashName').textContent = 'Beerio Kart Pro';
    byId('dashStage').textContent = '';
    byId('dashEmptyMsg').textContent = data.missing
      ? 'This tournament no longer exists. Open /dashboard to follow the current one.'
      : 'No tournament yet. Start one and it shows up here by itself.';
    return;
  }
  document.title = `${o.name} – Beerio Kart Pro`;
  byId('dashName').textContent = o.name;
  const stage = {group:'Group stage', final:'Grand Final', complete:'Final results'};
  const rules = o.groups.length === 3 ? 'Winners + best runner-up' :
    o.groups.every(g => g.advance_slots === 1) ? 'Group winners advance' :
    o.groups.every(g => g.advance_slots === 2) ? 'Top two advance' : 'Top two · Winner only in pairs';
  const subtitle = o.status === 'group' ? (o.run_sheet.action === 'advance' ? 'Grand Final up next' : rules) : '';
  byId('dashStage').innerHTML = `<strong>${stage[o.status]}</strong>${subtitle ? `<span>${subtitle}</span>` : ''}`;
  renderMain(o, previous);
  renderFoot(o);
  tournament = o;
  if (dialog.open) showRace(Number(byId('dashRace').value));
}

// Two finishes can trigger overlapping live updates. An older response
// arriving late must not roll back either Switch's standings.
let pollNumber = 0;
let lastAppliedPoll = 0;
async function poll() {
  const number = ++pollNumber;
  const pinned = document.body.dataset.pinned;
  const conn = document.getElementById('dashConn');
  try {
    const resp = await fetch('/dashboard/data' + (pinned ? `?t=${pinned}` : ''),
                             { cache: 'no-store' });
    // A lost sign-in comes back as a redirect to the login page.
    if (!resp.ok || resp.redirected) throw new Error(`HTTP ${resp.status}`);
    const text = await resp.text();
    if (number < lastAppliedPoll) return;
    lastAppliedPoll = number;
    if (text !== _dLastJson) {
      apply(JSON.parse(text));
      _dLastJson = text;
    }
    byId('watchers').hidden = false;
    conn.classList.remove('off');
    conn.textContent = 'LIVE';
  } catch (err) {
    if (number < lastAppliedPoll) return;
    console.error(err);
    byId('watchers').hidden = true;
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
  byId('history').addEventListener('click', () => showRace(tournament.last_race.id));
  byId('closeHistory').addEventListener('click', () => byId('raceDialog').close());
  byId('dashRace').addEventListener('change', e => showRace(Number(e.target.value)));
  byId('dashMain').addEventListener('click', e => {
    const button = e.target.closest('[data-race]');
    if (button) showRace(Number(button.dataset.race));
  });
  document.addEventListener('dblclick', e => {
    if (e.target.closest('button, select, dialog')) return;
    if (document.fullscreenElement) document.exitFullscreen?.();
    else document.documentElement.requestFullscreen?.();
  });
});
