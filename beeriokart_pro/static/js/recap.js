// Recap page: draw the night as a portrait card image and share or
// download it. Plain canvas, no libraries: the page's own fonts are
// loaded first so the image matches the site.

function _recapData() {
  const el = document.getElementById('recapData');
  return el ? JSON.parse(el.textContent) : null;
}

function _fitText(ctx, text, maxWidth) {
  if (ctx.measureText(text).width <= maxWidth) return text;
  while (text.length > 1 && ctx.measureText(text + '…').width > maxWidth) {
    text = text.slice(0, -1);
  }
  return text + '…';
}

async function drawRecapImage() {
  const d = _recapData();
  if (!d) return null;
  await document.fonts.ready;
  const W = 1080, H = 1350, PAD = 70;
  const canvas = document.createElement('canvas');
  canvas.width = W; canvas.height = H;
  const ctx = canvas.getContext('2d');

  const bg = ctx.createRadialGradient(W / 2, -80, 50, W / 2, 300, 1300);
  bg.addColorStop(0, '#232a55'); bg.addColorStop(0.55, '#131529');
  bg.addColorStop(1, '#0e1020');
  ctx.fillStyle = bg; ctx.fillRect(0, 0, W, H);

  const pixel = "'PS2P', monospace", body = "'Nunito', system-ui, sans-serif";
  ctx.textAlign = 'center';
  let y = 120;
  ctx.fillStyle = '#9aa2c4'; ctx.font = `22px ${pixel}`;
  ctx.fillText(d.kicker, W / 2, y);
  y += 80;
  ctx.fillStyle = '#ffd025'; ctx.font = `44px ${pixel}`;
  ctx.fillText(_fitText(ctx, d.title, W - PAD * 2), W / 2, y);
  y += 55;
  ctx.fillStyle = '#eceef8'; ctx.font = `600 30px ${body}`;
  ctx.fillText(`${d.date ? d.date + ' · ' : ''}${d.races} races`, W / 2, y);

  if (d.champion) {
    y += 70;
    ctx.fillStyle = '#ffd025'; ctx.font = `800 40px ${body}`;
    ctx.fillText(`👑 ${d.champion}`, W / 2, y);
  }

  // Podium blocks: 2nd left, 1st centre, 3rd right.
  y += 130;
  const base = y + 280, colW = 280, gap = 30;
  const slots = [[1, 190], [0, 260], [2, 140]];
  const colours = ['#ffd025', '#c9d1e8', '#e0904a'];
  slots.forEach(([i, h], k) => {
    const p = d.podium[i];
    if (!p) return;
    const x = W / 2 + (k - 1) * (colW + gap);
    ctx.fillStyle = colours[i];
    ctx.fillRect(x - colW / 2, base - h, colW, h);
    ctx.fillStyle = '#05060d'; ctx.font = `64px ${pixel}`;
    ctx.fillText(String(i + 1), x, base - h / 2 + 30);
    ctx.fillStyle = '#eceef8'; ctx.font = `800 38px ${body}`;
    ctx.fillText(_fitText(ctx, p.player, colW), x, base - h - 60);
    ctx.fillStyle = '#9aa2c4'; ctx.font = `600 28px ${body}`;
    const score = d.ranking === 'average' ? `${p.avg_points} avg` : `${p.points} pts`;
    ctx.fillText(score, x, base - h - 22);
  });

  // Awards and records, left aligned.
  y = base + 80;
  ctx.textAlign = 'left';
  // Records are the rarest news, so they go right after the top two
  // awards; six lines fit.
  const awards = d.awards.map(a => [`${a.icon} ${a.title}`, `${a.player} · ${a.detail}`]);
  const records = d.records
    .map(r => ['🚨 COURSE RECORD', `${r.player} · ${r.time} on ${r.track}`])
    .filter(([, detail]) => !awards.some(([, a]) => a === detail))
    .slice(0, 2);
  const lines = [...awards.slice(0, 2), ...records, ...awards.slice(2)].slice(0, 6);
  for (const [title, detail] of lines) {
    ctx.fillStyle = '#ffd025'; ctx.font = `20px ${pixel}`;
    ctx.fillText(title, PAD, y);
    ctx.fillStyle = '#eceef8'; ctx.font = `600 32px ${body}`;
    ctx.fillText(_fitText(ctx, detail, W - PAD * 2), PAD, y + 44);
    y += 88;
  }

  ctx.textAlign = 'center';
  ctx.fillStyle = '#9aa2c4'; ctx.font = `16px ${pixel}`;
  ctx.fillText('BEERIO KART PRO', W / 2, H - 50);
  return canvas;
}

async function shareRecapImage() {
  const canvas = await drawRecapImage();
  if (!canvas) return;
  const d = _recapData();
  const name = `${(d.title || 'recap').replace(/[^\w-]+/g, '_')}_recap.png`;
  const blob = await new Promise(resolve => canvas.toBlob(resolve, 'image/png'));
  const file = new File([blob], name, { type: 'image/png' });
  // Phones get the share sheet (straight into the group chat); desktops
  // get a download.
  if (navigator.canShare && navigator.canShare({ files: [file] })) {
    try {
      await navigator.share({ files: [file], title: d.title });
      return;
    } catch (err) {
      if (err && err.name === 'AbortError') return;
    }
  }
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = name;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}
