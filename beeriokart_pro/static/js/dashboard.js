// Beerio Kart Pro · spectator display
const POLL_MS = 5000;
let _dLastJson = null;
let tournament = null;
// Switches whose watcher has checked in while this page was open.
const seenWatchers = new Set();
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

function level(a, b) {
  return !!a && !!b && a.points === b.points && a.wins === b.wins;
}

// Players level on points and wins share the higher place.
function rankOf(ranked, i) {
  return ranked.findIndex(r => level(r, ranked[i])) + 1;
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
      html += `<span class="pip scored">${i}</span>`;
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
  const laps = lapTable(race);
  return `<div class="finish${laps ? ' timed' : ''}">
    ${art}<span class="finish-copy"><span class="eyebrow">${esc(label)}Race ${race.race_num} · ${winner ? 'Winner' : 'Result'}</span>
    <strong>${winner ? esc(winner.player) : 'No winner'}</strong>
    <span class="course">${esc(race.track)}</span></span>${laps}</div>`;
}

// Every driver's laps and total for the race on the banner, in finishing
// order. A hand-entered race has no times and keeps the plain banner.
// Courses with more than three laps show each driver's best lap instead.
function lapTable(race) {
  const count = Math.max(0, ...race.places.map(p => p.laps.length));
  if (!count) return '';
  const each = count <= 3;
  const heads = each ? Array.from({length: count}, (_, i) => 'Lap ' + (i + 1)) : ['Best lap'];
  // The column headings already say these are times.
  const secs = time => esc(time.replace(/s$/, ''));
  const cell = lap => lap ? `<td class="${lap.best ? 'best' : ''}">${secs(lap.time)}</td>` : '<td>–</td>';
  return `<table class="laps" aria-label="Lap times">
    <thead><tr><th scope="col">Finish</th>${heads.map(h => `<th scope="col">${h}</th>`).join('')}
      <th scope="col">Total</th></tr></thead>
    <tbody>${race.places.map(p => {
      const place = parseInt(p.place, 10);
      const laps = each ? Array.from({length: count}, (_, i) => p.laps[i])
        : [p.laps[p.fastest ?? 0]];
      return `<tr class="${p.dq ? 'dq' : ''}"><th scope="row"><span class="pos">${place || esc(p.place)}</span> <span class="who">${esc(p.player)}</span></th>
        ${laps.map(cell).join('')}<td class="total">${p.total ? secs(p.total) : '–'}</td></tr>`;
    }).join('')}</tbody>
  </table>`;
}

// Rank, tiebreaks and wildcard selection come from the tournament planner.
// Only confirmed competitors may be inside the cut. Exact ties stay open.
function groupStandings(block, o) {
  const ranked = rows(block);
  const slots = block.advance_slots || 0;
  const cut = ranked[slots - 1];
  const wildcard = slots && o.qualifiers.find(q => q.wildcard);
  return `<div class="standings" data-session="${block.session_id}">
    <div class="board-head eyebrow"><span>${block.race_count ? 'Standings' : 'Controller order'}</span><span>Pts</span></div>` +
    ranked.map((r, i) => {
      const scored = i < block.standings.length;
      const prev = block.previous_order.indexOf(r.player);
      const delta = prev < 0 ? 0 : prev - i;
      const move = delta ? `<span class="move ${delta > 0 ? 'up' : 'down'}">${delta > 0 ? '▲' : '▼'}${Math.abs(delta)}</span>` : '';
      let note = '', style = '';
      if (scored && slots) {
        if ((block.tie && level(r, cut)) || (i === 1 && wildcard?.tie && level(r, wildcard))) {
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
        <span class="rank">${scored ? rankOf(block.standings, i) : '–'}</span>${seat(block, r.player)}
        <strong>${esc(r.player)}</strong>${move}
        <span class="note">${note}</span><b>${r.points}</b>
      </div>`;
    }).join('') + '</div>';
}

function laneHeader(o, card, block) {
  const played = block.race_count + block.pending_count;
  const status = block.done ? 'Finished' : played >= block.races_target ? 'In review'
    : `Race ${played + 1} of ${block.races_target}`;
  // Only a feed that was up and then dropped counts as lost. A Switch
  // still waiting for its watcher shows in the footer alone.
  const watcher = o.watchers.find(w => w.switch === card.num);
  const lost = watcher?.state === 'offline' && seenWatchers.has(card.num) &&
               played < block.races_target;
  return `<header class="lane-head"><h2>Switch ${card.num}</h2>
    <strong>${block === o.final ? 'Grand Final' : 'Group ' + esc(block.label)}</strong>
    <span class="race-count${lost ? ' lost' : ''}">${lost ? 'Capture offline' : status}</span>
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
  return laneHeader(o, card, block) + banner(result, block) + groupStandings(block, o) + roster;
}

// Show the host's actual picks in controller order, including any tiebreak overrides.
function startingGrid(o) {
  const {players, races_target: count} = o.final;
  return `<section class="grid-list"><h2>Starting grid</h2>
    <div class="grid-slots" data-count="${players.length}">${players.map((name, i) => {
      const group = o.groups.find(g => g.players.includes(name));
      const score = group?.standings.find(r => r.player === name);
      return `<div class="starter starter-${i + 1}">${seat(o.final, name)}<strong>${esc(name)}</strong>
        ${group ? `<span class="form">Group ${esc(group.label)}${
          score ? ` · <b>${score.points} pts · ${winCount(score)}</b>` : ''}</span>` : ''}</div>`;
    }).join('')}</div>
    <p><b>${count} races.</b> Everyone starts on zero. Most points wins the title, and race wins break a tie.</p></section>`;
}

function winCount(row) {
  return `${row.wins} win${row.wins === 1 ? '' : 's'}`;
}

// One column per racer keeps every result visible, even for a six-race heat.
// Keep controller order stable as the live standings move around.
function scorecard(block) {
  if (!block.races.length) return '';
  const names = [...new Set([...block.players, ...block.races.flatMap(r => r.places.map(p => p.player))])];
  const label = block.label ? 'Group ' + esc(block.label) : 'Grand Final';
  return `<table class="scorecard" aria-label="${label} results">
    <thead><tr><th scope="col">${label} · Results</th>
      ${names.map(name => `<th scope="col">${esc(name)}</th>`).join('')}
    </tr></thead>
    <tbody>${block.races.map(race => `<tr data-result="${race.id}">
      <th scope="row"><span>R${race.race_num}</span>${esc(race.track)}</th>
      ${names.map(name => {
        const p = race.places.find(p => p.player === name);
        if (!p) return '<td>–</td>';
        const place = parseInt(p.place, 10);
        const style = p.dq ? 'dq' : place === 1 ? 'win' : '';
        const score = p.points > 0 ? '+' + p.points : String(p.points);
        const result = p.dq && !p.deduction ? 'DQ' : score;
        const penalty = p.deduction ? `<small aria-label="Drink penalty">🍺−${p.deduction}</small>` : '';
        return `<td class="${style}">${p.dq && p.deduction ? 'DQ' : place ? '#' + place : esc(p.place)} <b>${result}</b>${penalty}</td>`;
      }).join('')}</tr>`).join('')}</tbody>
  </table>`;
}

function renderHeats(o) {
  const results = byId('heatResults');
  const played = o.groups.filter(g => g.races.length);
  results.hidden = !played.length;
  results.dataset.count = played.length;
  const html = played.map(scorecard).join('');
  if (results._markup !== html) {
    results.innerHTML = html;
    results._markup = html;
  }
}

function finalBoard(block) {
  const [leader, second] = block.standings;
  const tiedLead = level(leader, second);
  return `<section class="standings" data-session="${block.session_id}">
    <h2>Championship standings</h2>
    <p>${block.race_count} of ${block.races_target} final races scored</p>
    ${rows(block).map((row, i) => {
      const scored = i < block.standings.length;
      const gap = scored ? leader.points - row.points : 0;
      const tied = scored && tiedLead && level(leader, row);
      const status = !scored ? 'Unscored' : tied ? 'Tied for lead' : !i ? 'Leader'
        : gap ? `${gap} pt${gap === 1 ? '' : 's'} back` : 'Behind on wins';
      const width = leader?.points > 0 ? 100 * Math.max(0, row.points) / leader.points : 0;
      return `<div class="standing ${tied ? 'tied' : scored && !i ? 'through' : ''}" data-player="${esc(row.player)}">
        <span class="rank">${scored ? rankOf(block.standings, i) : '–'}</span>
        ${seat(block, row.player)}
        <div class="driver"><strong>${esc(row.player)}</strong>
          <span>${status} · ${winCount(row)}</span></div>
        <b>${row.points}<small> pts</small></b>
        <i style="width:${width}%"></i>
      </div>`;
    }).join('')}</section>`;
}

// The spectator screen has no controls. Cycle through larger fields and
// long track lists, while the scrolling phone layout shows every entry.
const phone = matchMedia('(max-width: 760px)');
let recapPage = 0;
let recapTimer;

function renderRecap({tracks, drinks}) {
  const panel = byId('tournamentRecap');
  if (!panel) return;
  const page = (rows, size) => {
    const pages = Math.ceil(rows.length / size);
    if (phone.matches || pages < 2) return {items: rows, counter: ''};
    const index = recapPage % pages;
    return {items: rows.slice(index * size, (index + 1) * size),
            counter: `<span class="page-count">${index + 1} / ${pages}</span>`};
  };
  const maps = page(tracks, drinks.length ? 5 : 7);
  const penalties = page(drinks, tracks.length ? 3 : 9);
  const lap = rec => `<span><strong>${esc(rec.players.join(' / '))}</strong><b>${esc(rec.time)}</b></span>`;
  panel.innerHTML = (tracks.length ? `
    <section class="lap-recap">
      <h2>Lap times by track ${maps.counter}</h2>
      <div class="recap-line eyebrow"><span>Track</span><span>Fastest</span><span>Slowest</span></div>
      ${maps.items.map(r => `<div class="recap-line">
        <strong>${esc(r.track)}</strong>${lap(r.fastest)}${lap(r.slowest)}
      </div>`).join('')}
    </section>` : '') + (drinks.length ? `
    <section class="drink-recap">
      <h2>Unfinished beers ${penalties.counter}</h2>
      <div class="drink-grid">${penalties.items.map(d => `<div>
        <strong>${esc(d.player)}</strong>
        <span>${d.count} ${d.count === 1 ? 'race' : 'races'} · <b>−${d.points} pts</b></span>
      </div>`).join('')}</div>
    </section>` : '');
  panel.hidden = !tracks.length && !drinks.length;
  clearTimeout(recapTimer);
  if (maps.counter || penalties.counter) {
    recapTimer = setTimeout(() => {
      recapPage++;
      renderRecap({tracks, drinks});
      fitLabels();
    }, 10000);
  }
}

phone.addEventListener('change', () => {
  if (tournament?.recap) {
    renderRecap(tournament.recap);
    renderAwards(tournament.awards);
    renderItems(tournament);
    fitLabels();
  }
});

function renderFinal(main, o, previous) {
  const final = o.final;
  const lane = main.firstElementChild;
  lane.dataset.switch = final.switch;
  const side = main.querySelector('aside');
  const result = latest([final]);
  let left, right = '';
  if (o.status === 'complete') {
    left = `<div class="podium-panel">${podium(o)}</div>
      <section id="awardWidget" aria-label="Tournament awards"></section>`;
    right = scorecard(final);
    if (!previous?.recap) recapPage = 0;
    renderRecap(o.recap);
  } else {
    left = laneHeader(o, o.run_sheet.switches[0], final);
    if (!result) {
      left += startingGrid(o);
    } else {
      left += banner(result, final) + scorecard(final);
      right = finalBoard(final);
    }
  }
  // Until a final race is confirmed the finalists have the screen to themselves.
  side.hidden = !right;
  updateLane(lane, left, result, previous);
  updateLane(side, right, result, previous);
  if (o.status === 'complete') renderAwards(o.awards);
}

// Keep a permanent spot under the podium. Only the award changes,
// so rotating the winners never restarts the champion's celebration.
let awardTimer;
function renderAwards(awards, index = 0) {
  clearTimeout(awardTimer);
  const widget = byId('awardWidget');
  if (!widget) return;
  widget.hidden = !awards.length;
  const shown = phone.matches ? awards : awards.slice(index, index + 1);
  widget.innerHTML = shown.map(a => `
    <div class="award-row">
      <span aria-hidden="true">${a.image
        ? `<img class="award-item" src="${esc(a.image)}" alt="">` : a.icon}</span>
      <div><h3>${esc(a.title)}</h3>
        <span>${a.estimate ? 'Est. · ' : ''}${esc(a.detail)}</span></div>
      <div><span class="eyebrow">Awards${phone.matches ? '' : ` · ${index + 1}/${awards.length}`}</span>
        <strong>${esc(a.players.join(' / '))}</strong></div>
    </div>`).join('');
  if (!phone.matches && awards.length > 1) {
    awardTimer = setTimeout(() => {
      renderAwards(awards, (index + 1) % awards.length);
      fitLabels();
    }, 6000);
  }
}

function podium(o) {
  const finalists = rows(o.final);
  const sorted = [...finalists.filter(p => p.player === o.champion),
                  ...finalists.filter(p => p.player !== o.champion)];
  // The host may have settled a tie for the title, so the champion stands alone.
  const places = sorted.map((_, i) => i ? rankOf(sorted.slice(1), i - 1) + 1 : 1);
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
      return r ? `<div class="step place-${places[i]}"><strong>${i ? esc(r.player) : '★'}</strong>
          <span>${r.points} pts</span><b>${places[i]}</b></div>` : '';
    }).join('')}</div>
    ${sorted[3] ? `<p>${['2nd', '3rd', '4th'][places[3] - 2]} · ${esc(sorted[3].player)} · ${sorted[3].points} pts</p>` : ''}
  </div>`;
}

function updateLane(el, html, race, previous) {
  // Keep the other console's in-flight animation intact.
  if (el._markup === html) return;
  const oldBoard = el.querySelector('.standings');
  const positions = new Map(Array.from(el.querySelectorAll('.standing'),
    row => [row.dataset.player, row.getBoundingClientRect().top]));
  el.innerHTML = html;
  el._markup = html;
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
    clearTimeout(recapTimer);
    main.dataset.layout = layout;
    const recapPanel = mode === 'complete' ? '<div id="tournamentRecap"></div>' : '';
    main.innerHTML = final ? `<section class="lane"></section>${recapPanel}<aside></aside>`
      : cards.map(c => `<section class="lane" data-switch="${c.num}"></section>`).join('');
  }
  if (!final) {
    cards.forEach((card,i) => {
      const last = latest(recap ? [card.now] : o.groups.filter(b => b.switch === card.num));
      const html = recap ? laneHeader(o, card, card.now) + banner(last, card.now) + groupStandings(card.now, o)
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

function renderItems(o) {
  const badge = byId('itemStatus');
  const leaders = byId('itemLeaders');
  const items = o.items;
  badge.hidden = !items;
  leaders.hidden = o.status !== 'complete' || !items?.leaders.length;
  byId('dashFast').hidden = !leaders.hidden && !phone.matches;
  if (!items) return;
  const {queued, running, failed, complete} = items.counts;
  const parts = [];
  if (running) parts.push(`Reviewing ${running}`);
  if (queued) parts.push(`${queued} queued`);
  if (!running && !queued && complete) parts.push(`${complete} reviewed`);
  if (failed) parts.push(`${failed} failed · ${Object.keys(items.failures)[0]}`);
  badge.className = failed ? 'issue' : queued || running ? 'busy' : '';
  badge.textContent = 'Items · ' + parts.join(' · ');
  if (leaders.hidden) return;
  leaders.innerHTML = '<span class="eyebrow">Estimates</span>' + items.leaders.map(row =>
    `<div><span>${esc(row.label)}</span><strong>${esc(row.players.join(' / '))}</strong>
      <b>${row.count}</b></div>`).join('');
}

function renderFoot(o) {
  renderItems(o);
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
}

function apply(data) {
  const o = data.tournament;
  clearTimeout(awardTimer);
  showAwards(o, poll);
  const previous = tournament?.id === o?.id ? tournament : null;
  byId('dashEmpty').hidden = !!o;
  byId('dashMain').hidden = byId('dashFoot').hidden = !o;
  if (!o) {
    clearTimeout(recapTimer);
    byId('itemStatus').hidden = true;
    byId('heatResults').hidden = true;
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
  if (!previous) seenWatchers.clear();
  for (const w of o.watchers) {
    if (w.state === 'active' || w.state === 'standby') seenWatchers.add(w.switch);
  }
  renderHeats(o);
  renderMain(o, previous);
  renderFoot(o);
  fitLabels();
  // A replayed awards show ends on the champion again.
  const podium = document.querySelector('.podium');
  if (previous?.ceremony?.replay && !o.ceremony && podium && !reduceMotion.matches) {
    confetti(podium, 100);
  }
  tournament = o;
}

// How far a results-table name must shrink to fit its column, and whether
// it takes two lines. It breaks between words, never inside one, unless
// that would leave it too small to read.
const ruler = document.createElement('canvas').getContext('2d');
function fitName(el, style, room) {
  ruler.font = `${style.fontWeight} ${style.fontSize} ${style.fontFamily}`;
  const words = el.textContent.trim().split(/\s+/);
  const width = part => ruler.measureText(part.join(' ')).width;
  const single = .96 * room / width(words);
  if (single >= .8) return {wrap: false, ratio: Math.min(1, single)};
  const twoLines = Math.min(...words.map((_, i) =>
    Math.max(width(words.slice(0, i)), width(words.slice(i)))));
  const ratio = Math.min(.9, .96 * room / twoLines);
  return {wrap: words.length > 1 || ratio < .5, ratio: Math.max(.5, ratio)};
}

// There is no hover or detail view on the monitor. Shrink only labels
// that would otherwise be cut off, measuring after the display fonts load.
function fitLabels() {
  const labels = document.querySelectorAll(
    '#dashName, .finish-copy > *, .standing strong, .starter strong, .step strong, ' +
    '.podium h2, .up-next div > span, .scorecard th, .scorecard td, #tournamentRecap strong, ' +
    '#awardWidget strong, #itemLeaders strong, #dashFast strong, #dashFast span:last-child');
  for (const el of labels) {
    el.style.fontSize = '';
    el.classList.remove('wrap-name');
  }
  const sizes = [];
  for (const el of labels) {
    if (!el.clientWidth) continue;
    const name = el.matches('thead th:not(:first-child)');
    if (!name && el.scrollWidth <= el.clientWidth) continue;
    const style = getComputedStyle(el);
    const room = el.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight);
    const {wrap, ratio} = name ? fitName(el, style, room)
      : {wrap: false, ratio: .96 * room / (el.scrollWidth - el.clientWidth + room)};
    if (ratio < 1) sizes.push({el, wrap, size: parseFloat(style.fontSize) * ratio});
  }
  for (const {el, wrap, size} of sizes) {
    el.classList.toggle('wrap-name', wrap);
    el.style.fontSize = size + 'px';
  }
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
    // Nothing is left to capture once the champion is crowned.
    byId('watchers').hidden = tournament?.status === 'complete';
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

// The wake lock needs HTTPS and a visible tab.
async function keepAwake() {
  try {
    if ('wakeLock' in navigator && document.visibilityState === 'visible') {
      await navigator.wakeLock.request('screen');
    }
  } catch (_) { /* not supported or not allowed */ }
}

document.addEventListener('DOMContentLoaded', () => {
  new ResizeObserver(fitLabels).observe(byId('dash'));
  document.fonts.addEventListener('loadingdone', fitLabels);
  tick();
  setInterval(tick, 15000);
  poll();
  setInterval(poll, POLL_MS);
  window.onLiveChange?.(poll);
  keepAwake();
  document.addEventListener('visibilitychange', keepAwake);
});
