// A visual reconstruction of the log. Only the opening position and tray
// have recorded colors. Later deals use a repeatable illustrative palette.
export function createReplay(trays, pieces, { illustrated = false, colors } = {}) {
  const shapes = new Map(
    pieces.map(({ id, shape }) => {
      const cells = [];
      shape.forEach((row, y) =>
        [...row].forEach((s, x) => {
          if (s === '#') cells.push([x, y]);
        }),
      );
      return [id, { cells, cx: (shape[0].length - 1) / 2, cy: (shape.length - 1) / 2 }];
    }),
  );
  const initial = BigInt(trays[0].board);
  const palette = 'orgpvb';
  const board = illustrated
    ? Array.from({ length: 64 }, (_, i) =>
        initial & (1n << BigInt(i))
          ? colors?.[i] || palette[(Math.floor(i / 16) * 5 + Math.floor((i % 8) / 2)) % 6]
          : null,
      )
    : [
        ...[
          'g.rr..rg',
          'g.rr....',
          '........',
          '.....prp',
          'g...g...',
          '..gpg...',
          '..ggg..r',
          '..pp....',
        ].join(''),
      ].map((c) => (c === '.' ? null : c));
  const frames = [];
  for (const [n, tray] of trays.entries()) {
    const mask = BigInt(tray.board);
    if (board.some((c, i) => !!c !== !!(mask & (1n << BigInt(i))))) throw Error('Replay mismatch');
    const rack = tray.ids.map((id, i) => ({
      ...shapes.get(id),
      slot: i,
      color: illustrated
        ? palette[(Number(mask % 53n) + id + i * 2) % 6]
        : n
          ? 'orgpvb'[(n * 5 + id + i * 3) % 6]
          : 'ggr'[i],
    }));
    for (const [k, [slot, x, y]] of tray.plan.entries()) {
      const piece = rack[slot],
        before = board.slice();
      for (const [u, v] of piece.cells) {
        const i = (y + v) * 8 + x + u;
        if (board[i]) throw Error('Replay overlap');
        board[i] = piece.color;
      }
      const clear = new Set();
      let lines = 0;
      for (let i = 0; i < 8; i++) {
        for (const line of [
          Array.from({ length: 8 }, (_, j) => 8 * i + j),
          Array.from({ length: 8 }, (_, j) => 8 * j + i),
        ]) {
          if (!line.every((j) => board[j])) continue;
          lines++;
          line.forEach((j) => clear.add(j));
        }
      }
      const down = tray.downMs[k],
        drag = tray.dragMs[k];
      if (!(drag > 0 && down >= (frames.at(-1)?.up ?? 0))) throw Error('Invalid gesture timing');
      frames.push({
        down,
        up: down + drag,
        drag,
        before,
        rack: rack.slice(),
        piece,
        x: x + piece.cx,
        y: y + piece.cy,
        lines,
        clear,
        menu: tray.menuBeforeMoves?.includes(k + 1),
      });
      rack[slot] = null;
      clear.forEach((i) => {
        board[i] = null;
      });
    }
  }

  // Original faceted tiles. Draw a small atlas once so a drag only has
  // to composite the board, a moving piece and any clearing squares.
  const atlas = {};
  for (const [key, colors] of Object.entries({
    g: ['#18cb29', '#29e125', '#a9ff9e', '#37f23b', '#11b320', '#078617', '#065820'],
    r: ['#ee3026', '#ff4433', '#ffa89b', '#ff5848', '#d7211d', '#af2019', '#73151d'],
    p: ['#f31881', '#ff3299', '#ff9aca', '#ff509e', '#dc1168', '#ba0c57', '#820d4a'],
    o: ['#ff930c', '#ffb932', '#ffe193', '#ffc247', '#f56b05', '#d55208', '#863506'],
    v: ['#9343e7', '#b96afd', '#e6b7ff', '#cb8bff', '#7c31be', '#5d1fa7', '#441579'],
    b: ['#00b9ef', '#20d5ff', '#aff5ff', '#4aeaff', '#0396d2', '#0075bc', '#004e88'],
  })) {
    const tile = document.createElement('canvas');
    tile.width = tile.height = 128;
    const c = tile.getContext('2d');
    const poly = (fill, ...xy) => {
      c.beginPath();
      for (let i = 0; i < xy.length; i += 2) c.lineTo(xy[i], xy[i + 1]);
      c.closePath();
      c.fillStyle = fill;
      c.fill();
    };
    const [face, light, top, left, right, base, edge] = colors;
    c.fillStyle = edge;
    c.fillRect(0, 0, 128, 128);
    c.fillStyle = base;
    c.fillRect(2, 2, 124, 124);
    poly(left, 2, 2, 24, 20, 23, 105, 2, 126);
    poly(right, 126, 2, 104, 20, 105, 105, 126, 126);
    poly(top, 2, 2, 126, 2, 106, 22, 22, 22);
    const fill = c.createLinearGradient(25, 15, 80, 100);
    fill.addColorStop(0, light);
    fill.addColorStop(1, face);
    c.fillStyle = fill;
    c.fillRect(21, 21, 86, 86);
    poly('#ffffff38', 3, 3, 123, 3, 117, 8, 8, 8);
    poly('#00000018', 21, 107, 107, 107, 112, 112, 16, 112);
    atlas[key] = tile;
  }
  const panel = document.createElement('canvas');
  panel.width = 1080;
  panel.height = 1440;
  const ctx = panel.getContext('2d');
  const fill = ctx.createLinearGradient(0, 0, 0, 1440);
  fill.addColorStop(0, '#347fe8');
  fill.addColorStop(1, '#257bec');
  ctx.fillStyle = fill;
  ctx.fillRect(0, 0, 1080, 1440);
  ctx.beginPath();
  ctx.roundRect(43, 38, 994, 994, 26);
  ctx.fillStyle = '#2060b7';
  ctx.fill();
  ctx.fillStyle = '#102c66';
  ctx.fillRect(60, 55, 960, 960);
  for (let i = 0; i < 64; i++) {
    ctx.fillStyle = '#173777';
    ctx.fillRect(62 + (i % 8) * 120, 57 + (i >> 3) * 120, 116, 116);
  }
  const clamp = (n) => Math.max(0, Math.min(1, n));
  function paint(g, index, ms, still = false) {
    const f = frames[index];
    const flight = still ? 1 : clamp((ms - f.down) / f.drag);
    const age = still ? -1 : ms - f.up;
    const progress = flight * flight * (3 - 2 * flight);
    const next = frames[index + 1];
    const newDeal = next && index % 3 === 2 && ms >= next.down - 180 && !still;
    g.save();
    g.drawImage(panel, 0, 0);
    function block(color, x, y, size) {
      if (size < 1) return;
      g.drawImage(atlas[color], x - size / 2, y - size / 2, size, size);
    }
    function placed(color, x, y) {
      const clear = f.clear.has(y * 8 + x) && age >= 0;
      const a = clear ? clamp((age - 28) / 134) : 0;
      const px = 120 + x * 120,
        py = 115 + y * 120;
      if (clear && a < 1) {
        g.fillStyle = 'rgba(255,244,171,' + 0.85 * (1 - a) + ')';
        g.fillRect(px - 60, py - 60, 120, 120);
      }
      block(color, px, py, 120 * (1 - a * a));
      if (clear && age < 85) {
        g.fillStyle = 'rgba(255,255,228,' + 0.8 * clamp(age / 28) * clamp((85 - age) / 57) + ')';
        g.fillRect(px - 60, py - 60, 120, 120);
      }
    }
    f.before.forEach((color, i) => {
      if (color) placed(color, i % 8, i >> 3);
    });
    function pieceAt(p, x, y, size) {
      for (const [a, b] of p.cells) {
        g.fillStyle = '#0c306055';
        g.fillRect(x + (a - p.cx - 0.5) * size + 9, y + (b - p.cy - 0.5) * size + 10, size, size);
      }
      for (const [a, b] of p.cells) block(p.color, x + (a - p.cx) * size, y + (b - p.cy) * size, size);
    }
    for (const p of newDeal ? next.rack : f.rack) {
      if (!p || p === f.piece) continue;
      pieceAt(p, 224 + p.slot * 316, 1244, 54);
    }
    const p = f.piece;
    if (progress < 1) {
      const sx = 224 + 316 * p.slot;
      pieceAt(
        p,
        sx + (120 + 120 * f.x - sx) * progress,
        1244 + (115 + 120 * f.y - 1244) * progress,
        54 + 66 * clamp(progress * 2.3),
      );
    } else {
      for (const [x, y] of p.cells) {
        const col = f.x + x - p.cx,
          row = f.y + y - p.cy;
        placed(p.color, col, row);
        if (still) {
          g.strokeStyle = '#fff';
          g.lineWidth = 6;
          g.strokeRect(66 + col * 120, 61 + row * 120, 108, 108);
        }
      }
    }
    g.restore();
  }
  return { frames, paint };
}
