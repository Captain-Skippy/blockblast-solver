// The frame function samples the observed board and history. No invented deals.
async function startFilm({ trays, pieces, games, live, full, moments }) {
  const canvas = document.querySelector('canvas'),
    g = canvas.getContext('2d', { alpha: false });
  const ivory = '#fcf8ed',
    yellow = '#ffca43',
    pale = '#b9bfd7',
    indigo = '#5261ea',
    bg = '#0c0d15';
  await Promise.all([470, 540, 610, 650, 710].map((weight) => document.fonts.load(weight + ' 106px Geist')));
  const mix = (x, y, t) => x + (y - x) * t,
    clamp = (t) => Math.min(1, Math.max(t, 0)),
    ease = (t) => (1 - Math.cos(Math.PI * clamp(t))) / 2;
  const fade = (a, fn) => {
    if (a <= 0) return;
    g.save();
    g.globalAlpha *= Math.min(a, 1);
    fn();
    g.restore();
  };
  function box(x, y, w, h, r, col) {
    g.beginPath();
    g.roundRect(x, y, w, h, r);
    g.fillStyle = col;
    g.fill();
  }
  function grad(y, h, colors) {
    const gr = g.createLinearGradient(0, y, 0, y + h);
    colors.forEach((c, i) => gr.addColorStop(i / (colors.length - 1), c));
    return gr;
  }
  function label(text, x, y, size, weight, color, align = 'center', tracking = -0.035) {
    g.font = weight + ' ' + size + 'px Geist';
    g.letterSpacing = tracking * size + 'px';
    g.textAlign = align;
    g.fillStyle = color;
    g.fillText(text, x, y);
  }
  function line(pts, w, c) {
    g.strokeStyle = c;
    g.lineWidth = w;
    g.beginPath();
    pts.forEach(([x, y], i) => (i ? g.lineTo(x, y) : g.moveTo(x, y)));
    g.stroke();
  }
  const { frames, paint } = createReplay(trays, pieces);
  // All games use the same axes. Only the last one is revealed over time.
  const earlier = games.slice(0, -1),
    last = games.at(-1);
  const previousGame = earlier.at(-1).g;
  const previous = earlier.reduce((a, b) => (a.final_b > b.final_b ? a : b));
  const old = previous.final_b,
    peak = live.score / 1e9;
  const d0 = games[0].t0,
    end = live.updated_unix;
  if (last.pts.at(-1)[0] !== end || Math.abs(last.pts.at(-1)[1] - peak) > 0.001)
    throw Error('Mismatched chart and snapshot');
  const date = new Intl.DateTimeFormat('en-US', {
    month: 'short',
    day: 'numeric',
    timeZone: 'America/New_York',
  });
  const day = (unix) => date.format(new Date(unix * 1000));
  const left = 80,
    right = 998,
    top = 365,
    base = 1104,
    graphX = (t) => mix(left, right, (t - d0) / (end - d0)),
    graphY = (v) => mix(base, top, v / peak),
    pts = last.pts.map(([t, s]) => [graphX(t), graphY(s)]),
    start = graphX(last.t0);
  const chart = document.createElement('canvas');
  chart.width = 1080;
  chart.height = 1350;
  const q = chart.getContext('2d');
  q.beginPath();
  q.moveTo(pts[0][0], base);
  for (const [x, y] of pts) q.lineTo(x, y);
  q.lineTo(right, base);
  q.closePath();
  q.clip();
  q.fillStyle = grad(top, base - top, ['#3646b3', '#171d50']);
  q.fillRect(start, top, right - start, base - top);
  for (let i = 0; i < 23; i++)
    for (let j = 0; j < 30; j++) {
      q.beginPath();
      q.roundRect(right - 24 - 26 * i, base - 24 - 26 * j, 22, 22, 5);
      q.fillStyle = 'hsl(' + (236 - j * 0.16) + ' 71% ' + (43 + j * 0.83) + '%)';
      q.fill();
    }
  function graph(t) {
    const s = ease((t - 5.76) / 0.62),
      p = ease((t - 6.12) / 2.48),
      xx = mix(start, right, p);
    if (!s) return;
    fade(s, () => {
      g.lineJoin = 'round';
      g.lineCap = 'round';
      line(
        [
          [left, base],
          [right, base],
        ],
        3,
        '#626984',
      );
      for (const [x, txt, align] of [
        [left, day(d0), 'left'],
        [start, day(last.t0), 'center'],
        [right, day(end), 'right'],
      ]) {
        line(
          [
            [x, base + 2],
            [x, base + 19],
          ],
          3,
          '#8287a0',
        );
        label(txt, x, base + 75, 46, 540, pale, align);
      }
      for (const game of earlier)
        line(
          game.pts.map(([t, v]) => [graphX(t), graphY(v)]),
          5,
          ivory,
        );
      label('Games 1–' + previousGame, left, 909, 53, 610, ivory, 'left');
      label('Best score   ' + (old / 1000).toFixed(2) + 'T', left, 970, 43, 470, pale, 'left');
      const arrowX = graphX(previous.pts.at(-1)[0]),
        arrowY = graphY(old) - 19;
      line(
        [
          [left + 197, 1006],
          [arrowX, 1006],
          [arrowX, arrowY],
        ],
        3.3,
        pale,
      );
      line(
        [
          [arrowX - 12, arrowY - 14],
          [arrowX, arrowY],
          [arrowX + 12, arrowY - 14],
        ],
        3.3,
        pale,
      );
      const at = pts.findIndex(([x]) => x >= xx);
      const endIdx = at < 0 ? pts.length - 1 : Math.max(1, at);
      const a = pts[endIdx - 1],
        b = pts[endIdx],
        y = mix(a[1], b[1], clamp((xx - a[0]) / (b[0] - a[0])));
      g.save();
      g.beginPath();
      g.rect(0, 240, xx, base - 240);
      g.clip();
      g.drawImage(chart, 0, 0);
      g.restore();
      line([...pts.slice(0, endIdx), [xx, y]], 9, yellow);
      const dot = 17 + 6 * Math.pow(Math.sin(p * Math.PI), 2);
      box(xx - dot - 11, y - dot - 11, 2 * dot + 22, 2 * dot + 22, 10, '#ffcb4535');
      box(xx - dot - 5, y - dot - 5, 2 * dot + 10, 2 * dot + 10, 8, bg);
      box(xx - dot, y - dot, dot * 2, dot * 2, 6, yellow);
      fade(ease((t - 7.45) / 0.52), () => {
        label(
          'Game ' + last.g + '  ·  ' + Math.floor(live.total_days) + ' days',
          left,
          414,
          52,
          540,
          pale,
          'left',
        );
        label('1.2 million', left - 6, 574, 103, 650, ivory, 'left', -0.056);
        label('my best by hand', left, 646, 54, 470, ivory, 'left');
      });
    });
  }
  const cuts = moments.slice(0, 2).map((clip) => createReplay(clip.trays, pieces, { illustrated: true }));
  function opening(t) {
    // Both excerpts use their own original millisecond clock, with a hold around the cut.
    const second = !full && t >= 4.94;
    const clip = full ? { frames, paint } : cuts[Number(second)];
    const ms = (t - (second ? 5.17 : 0.36)) * 1000;
    const index = Math.max(
      0,
      clip.frames.findLastIndex((f) => f.down <= ms),
    );
    const menu = clip.frames[index + 1]?.menu && ms >= clip.frames[index].up + 100;
    box(0, 0, 1080, 1350, 0, grad(169, 1173, ['#347fe8', '#257bec']));
    g.save();
    g.translate(100, 169);
    g.scale(880 / 1080, 880 / 1080);
    clip.paint(g, index, ms);
    g.restore();
    g.save();
    g.shadowColor = '#11377996';
    g.shadowOffsetY = 4;
    label(menu ? 'Reopening Classic' : 'Block Blast', 138, 65, 46, 650, '#ffffff', 'left');
    const suffix = full
      ? '  ·  ' + String(index + 1).padStart(2, '0') + ' / ' + frames.length
      : '  ·  ' + (second ? 'Nov 11' : 'Dec 3');
    label('1× replay' + suffix, 942, 65, 46, 650, '#ffffff', 'right');
    if (full) {
      label('Start', 138, 150, 53, 610, '#ffffff', 'left');
      label(String(live.score), 942, 156, 74, 710, '#ffda46', 'right', -0.018);
    } else {
      label(second ? '13 lines in 3.21 s' : '41 blocks to zero', 138, 153, 76, 710, '#ffda46', 'left');
      const elapsed = Math.max(0, Math.min(ms, clip.frames.at(-1).up));
      label((elapsed / 1000).toFixed(2) + 's', 942, 150, 47, 610, ivory, 'right');
    }
    g.restore();
  }
  window.frame = (t) => {
    g.globalAlpha = 1;
    if (full) {
      opening(t);
      return canvas.toDataURL('image/png').split(',')[1];
    }
    const chartTime = t - 3.2;
    box(0, 0, 1080, 1350, 0, bg);
    if (chartTime < 6.1) fade(1 - ease((chartTime - 5.76) / 0.34), () => opening(t));
    fade(ease((chartTime - 5.89) / 0.35), () => {
      label('Block Blast', 77, 99, 47, 610, ivory, 'left');
      label(day(d0) + ' – ' + day(end), 1002, 99, 45, 540, pale, 'right');
      label(live.score_t.toFixed(2) + ' trillion', 540, 224, 124, 670, yellow, 'center', -0.05);
    });
    graph(chartTime);
    return canvas.toDataURL('image/png').split(',')[1];
  };
}
