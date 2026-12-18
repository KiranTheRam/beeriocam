// The host and the TV use elapsed server time, so polling, refreshing or
// joining late never restarts the show. No player browser chooses the winner.
const showAwards = (() => {
  let stage, timer, current;
  function close() {
    clearTimeout(timer);
    stage?.close();
    stage?.remove();
    stage = current = null;
  }
  return (tournament, refresh, skip) => {
    const show = tournament?.ceremony;
    if (!show) return close();
    clearTimeout(timer);
    const {started, elapsed, intro, duration, awards} = show;
    const start = performance.now() - elapsed;
    if (!stage) {
      stage = document.createElement('dialog');
      stage.className = 'awards-stage';
      stage.setAttribute('aria-label', 'Tournament awards');
      stage.addEventListener('cancel', e => e.preventDefault());
      stage.innerHTML = `
        <div class="award-rays" aria-hidden="true"></div>
        <header><span>★ Tournament awards</span><b></b></header>
        <article aria-live="polite" aria-atomic="true"></article>
        <footer>
          <span></span>
          ${skip ? '<button class="admin-only">Skip to champion →</button>' : ''}
          <div class="award-progress"></div>
        </footer>`;
      document.body.appendChild(stage);
      stage.showModal();
    }
    if (skip) stage.querySelector('button').onclick = () => skip(started);

    function advance() {
      const now = performance.now() - start;
      const index = now < intro ? -1 : Math.floor((now - intro) / duration);
      if (index >= awards.length) {
        // Keep the last card up until we have the official result.
        timer = setTimeout(refresh, 100);
        return;
      }
      const remaining = intro + (index + 1) * duration - now;
      const key = `${tournament.id}-${started}-${index}`;
      if (current !== key) {
        current = key;
        const award = awards[index];
        const num = n => String(n).padStart(2, '0');
        stage.querySelector('header b').textContent = award
          ? `${num(index+1)} / ${num(awards.length)}` : 'Grand Final';
        stage.querySelector('footer span').textContent = index + 1 === awards.length
          ? 'Up next · Champion reveal' : 'Grand Final · Awards';
        const winners = award?.players.join('  /  ') || 'Awards';
        stage.querySelector('article').innerHTML = `
          <div class="award-medal" aria-hidden="true">${award?.icon || '🏆'}</div>
          <h2>${esc(award?.title || tournament.name)}</h2>
          <strong style="--letters:${Math.max(10, winners.length)}">${esc(winners)}</strong>
          <p>${award?.estimate ? '<small>Estimate</small>' : ''}
            ${esc(award?.detail || 'Before we crown the champion…')}</p>`;
        stage.querySelector('.award-progress').innerHTML = awards.map((_, i) =>
          `<i class="${i < index ? 'past' : i === index ? 'playing' : ''}"></i>`).join('');
        stage.style.setProperty('--remaining', remaining + 'ms');
      }
      timer = setTimeout(advance, remaining + 15);
    }
    advance();
  };
})();
