// Replays the logged moves between two phone screenshots and compares the boards.
// The log is 14 bytes per set of three pieces: a 64-bit board (bit 8*row + col,
// little endian), then a shape id and a square (8*row + col) for each piece.

const SHAPES = {2:[0,8],4:[0,8,16],5:[0,1,2],6:[0,1,8],7:[0,8,16,24],8:[0,8,9,10],9:[0,1,8,9],10:[1,8,9,10],11:[0,1,2,3,4],12:[0,1,2,10,18],13:[0,1,2,8,9,10,16,17,18],14:[1,2,8,9],15:[0,1,9],16:[0,8,9,17],17:[0,1,2,3],18:[0,1,9,10],19:[1,8,9,16],20:[0,8,9,16],21:[0,1,2,8,16],22:[0,8,16,24,32],23:[0,8,16,17,18],24:[2,10,16,17,18],25:[1,8,9,17],26:[0,1,2,9],27:[0,8,9],28:[1,8,9],29:[1,9,16,17],30:[0,1,2,10],31:[0,1,8,16],32:[0,1,9,17],33:[2,8,9,10],34:[0,1,2,8],35:[0,1,2,8,9,10],36:[0,1,8,9,16,17],37:[0,9],38:[1,8],40:[2,9,16],42:[0,8,16,17]};

// Where the 8 × 8 board sits in a 1080 × 2400 screenshot.
const GRID = {x: 62.5, y: 582, side: 954, width: 1080, height: 2400};

// The board recorded with the second screenshot. Only used when this browser
// cannot read the screenshot's pixels.
const END_RECORDED = split(908632087920119245n);

const $ = (id) => document.getElementById(id);
const fmt = (n) => n.toLocaleString('en-US');
const plural = (n, word) => `${fmt(n)} ${word}${n === 1 ? '' : 's'}`;
const calm = matchMedia('(prefers-reduced-motion: reduce)');

function split(big) {
  return {lo: Number(big & 0xffffffffn), hi: Number(big >> 32n)};
}

function bits(v) {
  v -= (v >>> 1) & 0x55555555;
  v = (v & 0x33333333) + ((v >>> 2) & 0x33333333);
  return (((v + (v >>> 4)) & 0x0f0f0f0f) * 0x01010101) >>> 24;
}
const count = (b) => bits(b.lo) + bits(b.hi);
const has = (b, cell) => (cell < 32 ? b.lo >>> cell : b.hi >>> (cell - 32)) & 1;
const same = (a, b) => a.lo === b.lo && a.hi === b.hi;
const xor = (a, b) => ({lo: (a.lo ^ b.lo) >>> 0, hi: (a.hi ^ b.hi) >>> 0});

// A shape placed with its top-left corner on a square, or null if it leaves the board.
function pieceAt(id, square) {
  const shape = SHAPES[id];
  if (!shape) return null;
  let lo = 0, hi = 0;
  for (const off of shape) {
    if ((square & 7) + (off & 7) > 7 || (square >> 3) + (off >> 3) > 7) return null;
    const cell = square + off;
    if (cell < 32) lo |= 1 << cell; else hi |= 1 << (cell - 32);
  }
  return {lo: lo >>> 0, hi: hi >>> 0};
}

// Every full row and column on a board.
function fullLines(lo, hi) {
  let clo = 0, chi = 0, n = 0;
  for (let i = 0; i < 8; i++) {
    const col = (0x01010101 << i) | 0, row = (0xff << (8 * (i & 3))) | 0;   // signed, like the results of &
    if ((lo & col) === col && (hi & col) === col) { clo |= col; chi |= col; n++; }
    if (((i < 4 ? lo : hi) & row) === row) {
      if (i < 4) clo |= row; else chi |= row;
      n++;
    }
  }
  return {lo: clo >>> 0, hi: chi >>> 0, n};
}

// Play the whole log. Stops at the first thing that does not fit.
function run(bytes, end) {
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  const trays = Math.floor(bytes.length / 14);
  const placed = new Uint32Array(trays * 6);
  const sixes = [];
  let lo = view.getUint32(0, true), hi = view.getUint32(4, true);
  let move = 0, lines = 0;
  const start = {lo, hi};
  for (let t = 0; t < trays; t++) {
    const p = t * 14;
    const noted = {lo: view.getUint32(p, true), hi: view.getUint32(p + 4, true)};
    if (noted.lo !== lo || noted.hi !== hi) {
      return {ok: false, kind: 'board', move, board: {lo, hi}, other: noted};
    }
    for (let k = p + 8; k < p + 14; k += 2) {
      const piece = pieceAt(bytes[k], bytes[k + 1]);
      if (!piece) return {ok: false, kind: 'edge', move: move + 1, board: {lo, hi}};
      if ((lo & piece.lo) || (hi & piece.hi)) {
        return {ok: false, kind: 'overlap', move: move + 1, board: {lo, hi}, piece};
      }
      lo = (lo | piece.lo) >>> 0;
      hi = (hi | piece.hi) >>> 0;
      placed[2 * move] = lo;
      placed[2 * move + 1] = hi;
      move++;
      const full = fullLines(lo, hi);
      lines += full.n;
      if (full.n === 6) sixes.push(move);
      lo = (lo & ~full.lo) >>> 0;
      hi = (hi & ~full.hi) >>> 0;
    }
  }
  if (end && !same(end, {lo, hi})) {
    return {ok: false, kind: 'end', move, board: {lo, hi}, other: end};
  }
  return {ok: true, start, final: {lo, hi}, placed, moves: move, trays, lines, sixes};
}

// Some browsers add noise to canvas reads. Only trust the canvas if a flat fill reads back exactly.
function canvasReadsExactly() {
  try {
    const c = document.createElement('canvas');
    c.width = c.height = 4;
    const g = c.getContext('2d', {willReadFrequently: true});
    g.fillStyle = 'rgb(37, 99, 211)';
    g.fillRect(0, 0, 4, 4);
    const d = g.getImageData(0, 0, 4, 4).data;
    for (let i = 0; i < d.length; i += 4) {
      if (d[i] !== 37 || d[i + 1] !== 99 || d[i + 2] !== 211 || d[i + 3] !== 255) return false;
    }
    return true;
  } catch { return false; }
}

// Read which squares are filled straight from a screenshot. Blocks are far brighter
// than empty squares in every colour theme the game uses.
async function readBoard(img) {
  try { await img.decode(); } catch { return null; }
  const scale = img.naturalWidth / GRID.width;
  if (!scale || Math.abs(img.naturalHeight / img.naturalWidth - GRID.height / GRID.width) > 0.01) return null;
  if (!canvasReadsExactly()) return null;
  let data;
  try {
    const c = document.createElement('canvas');
    c.width = c.height = 128;
    const g = c.getContext('2d', {willReadFrequently: true});
    // WebKit can return a transparent first draw even after decode() resolves.
    // Both phone captures are opaque. A blank canvas is never a board.
    for (let attempt = 0; attempt < 3; attempt++) {
      if (attempt) await new Promise(resolve => setTimeout(resolve, 60 * attempt));
      g.drawImage(img, GRID.x * scale, GRID.y * scale, GRID.side * scale, GRID.side * scale, 0, 0, 128, 128);
      data = g.getImageData(0, 0, 128, 128).data;
      if (data[3] && data[data.length - 1]) break;
    }
  } catch { return null; }
  const light = [];
  for (let cell = 0; cell < 64; cell++) {
    const x0 = (cell & 7) * 16 + 4, y0 = (cell >> 3) * 16 + 4;
    let sum = 0;
    for (let y = y0; y < y0 + 8; y++) {
      for (let x = x0; x < x0 + 8; x++) {
        const i = 4 * (128 * y + x);
        sum += Math.max(data[i], data[i + 1], data[i + 2]);
      }
    }
    light.push(sum / 64);
  }
  const sorted = [...light].sort((a, b) => a - b);
  let gap = 0, cut = 0;
  for (let i = 1; i < 64; i++) {
    if (sorted[i] - sorted[i - 1] > gap) {
      gap = sorted[i] - sorted[i - 1];
      cut = (sorted[i] + sorted[i - 1]) / 2;
    }
  }
  if (gap < 36) return null;
  let lo = 0, hi = 0;
  light.forEach((v, cell) => {
    if (v > cut) { if (cell < 32) lo |= 1 << cell; else hi |= 1 << (cell - 32); }
  });
  return {lo: lo >>> 0, hi: hi >>> 0};
}

async function loadLog() {
  const inline = $('checkLog');
  if (inline) return Uint8Array.from(atob(inline.textContent.trim()), (c) => c.charCodeAt(0));
  const response = await fetch('./data/check.bin?v=1');
  if (!response.ok) throw new Error('Log unavailable');
  return new Uint8Array(await response.arrayBuffer());
}

function setupTheme() {
  const root = document.documentElement;
  const button = $('theme');
  const next = () => root.dataset.theme === 'light' ? 'dark' : 'light';
  const label = () => {
    button.title = `Switch to ${next()} mode`;
    button.setAttribute('aria-label', button.title);
  };
  label();
  button.onclick = () => {
    root.dataset.theme = next();
    label();
    try { localStorage.setItem('blockblast-theme', root.dataset.theme); } catch {}
  };
}

const stage = $('stage'), seek = $('seek'), caption = $('caption');
const cells = Array.from({length: 64}, () => $('cells').appendChild(document.createElement('i')));
const shots = {start: $('shotStart'), end: $('shotEnd')};
const S = {
  bytes: null, base: null, i: 0, marks: true,
  read: {start: undefined, end: undefined},   // undefined: still reading, null: unreadable
  seen: {start: true, end: true},             // false when the image itself failed to load
  frame: 0, playing: false, blur: false, stop: null,
};

function setRow(id, state, text) {
  const row = $(id);
  row.dataset.state = state;
  row.querySelector('.how').textContent = text;
}

function paint(classes) {
  for (let cell = 0; cell < 64; cell++) {
    if (cells[cell].className !== classes[cell]) cells[cell].className = classes[cell];
  }
}

function say(parts) {
  caption.replaceChildren(...parts.map((part) => {
    if (typeof part === 'string') return part;
    const swatch = document.createElement('span');
    swatch.className = `sw ${part.sw}`;
    swatch.setAttribute('aria-hidden', 'true');
    return swatch;
  }));
}

// The board before a move's lines clear, the piece that was placed and the lines it filled.
function moveState(i) {
  const lo = S.base.placed[2 * (i - 1)], hi = S.base.placed[2 * (i - 1) + 1];
  const at = Math.floor((i - 1) / 3) * 14 + 8 + 2 * ((i - 1) % 3);
  return {board: {lo, hi}, piece: pieceAt(S.bytes[at], S.bytes[at + 1]), full: fullLines(lo, hi), at};
}

function boardAfter(i) {
  if (!i) return S.base.start;
  const m = moveState(i);
  return {lo: (m.board.lo & ~m.full.lo) >>> 0, hi: (m.board.hi & ~m.full.hi) >>> 0};
}

function countText(word, n) {
  $('countWord').textContent = word;
  $('countNum').textContent = fmt(n);
}

function show(i, quick) {
  const N = S.base.moves;
  i = Math.max(0, Math.min(N, Math.round(i)));
  S.i = i;
  const side = i === 0 ? 'start' : i === N ? 'end' : null;
  const photo = side && S.seen[side];
  const classes = new Array(64).fill('');
  stage.dataset.view = photo ? side : 'mid';
  countText('Move', i);

  if (photo) {
    const board = boardAfter(i), read = S.read[side];
    if (S.marks) {
      for (let cell = 0; cell < 64; cell++) {
        const filled = has(board, cell);
        classes[cell] = (filled ? 'ring' : 'dot') + (read && has(read, cell) !== filled ? ' bad' : '');
      }
    }
    const off = read ? count(xor(read, board)) : 0;
    if (side === 'start') {
      say([off ? `First screenshot. ${plural(off, 'square')} differ from the log’s first board.`
        : `First screenshot. The log starts here: ${count(board)} squares filled, ${64 - count(board)} empty.`]);
    } else {
      say([off ? `Second screenshot. ${plural(off, 'square')} differ after ${fmt(N)} moves.`
        : read ? `Second screenshot. ${fmt(N)} moves later, all 64 squares match.`
        : `Second screenshot. Outlines show where ${fmt(N)} moves leave the board.`]);
    }
  } else if (!i) {
    const board = S.base.start;
    for (let cell = 0; cell < 64; cell++) if (has(board, cell)) classes[cell] = 'on';
    say(['The board the log starts from.']);
  } else {
    const m = moveState(i);
    for (let cell = 0; cell < 64; cell++) {
      if (!has(m.board, cell)) continue;
      const gone = has(m.full, cell), fresh = !quick && has(m.piece, cell);
      classes[cell] = quick ? (gone ? '' : 'on') : (fresh ? 'new' : 'on') + (gone ? ' gone' : '');
    }
    if (quick) {
      if (!S.blur) say(['Replaying, many moves per frame.']);
    } else {
      say(m.full.n
        ? [{sw: 'new'}, 'New piece. ', {sw: 'gone'}, m.full.n === 1 ? '1 line cleared.'
          : m.full.n === 6 ? `6 lines cleared at once (${S.base.sixes.indexOf(i) + 1} of ${S.base.sixes.length}).`
          : `${m.full.n} lines cleared at once.`]
        : [{sw: 'new'}, 'New piece. No lines cleared.']);
    }
  }
  paint(classes);
  S.blur = Boolean(quick);

  seek.value = i;
  if (!quick) {
    seek.setAttribute('aria-valuetext', side === 'start' ? 'Start, first screenshot'
      : side === 'end' ? `Move ${fmt(N)}, second screenshot` : `Move ${fmt(i)} of ${fmt(N)}`);
    $('marks').hidden = !photo;
    $('toStart').setAttribute('aria-current', String(i === 0));
    $('toEnd').setAttribute('aria-current', String(i === N));
    $('prev').disabled = i === 0;
    $('next').disabled = i === N;
    $('playLabel').textContent = S.playing ? 'Pause' : i === N ? 'Replay from the start'
      : i ? 'Keep replaying' : `Replay all ${fmt(N)} moves`;
    $('six').textContent = S.base.sixes.includes(i) ? 'Next six-line clear' : 'Jump to a six-line clear';
    $('marks').textContent = S.marks ? 'Hide outlines' : 'Show outlines';
  }
}

function pause() {
  if (!S.playing) return;
  cancelAnimationFrame(S.frame);
  S.playing = false;
  stage.classList.remove('playing');
  $('play').classList.remove('on');
  show(S.i);
}

function play() {
  const N = S.base.moves;
  const from = S.i >= N ? 0 : S.i;
  if (calm.matches) return show(N);
  if (from !== S.i) show(from);
  const span = N - from, length = 1800 + 5400 * span / N;
  let began = 0, drawn = 0;
  S.playing = true;
  stage.classList.add('playing');
  $('play').classList.add('on');
  $('playLabel').textContent = 'Pause';
  const tick = (now) => {
    began ||= now;
    const t = Math.min(1, (now - began) / length);
    const eased = t < 0.5 ? 4 * t * t * t : 1 - (-2 * t + 2) ** 3 / 2;
    const i = from + Math.round(span * eased);
    if (t >= 1 || i >= N) { S.i = N; return pause(); }
    // Past a few moves per frame, draw occupancy only and at a film-like rate.
    const fast = i - S.i > 3;
    if (i !== S.i && (!fast || now - drawn >= 42)) { show(i, fast); drawn = now; }
    S.frame = requestAnimationFrame(tick);
  };
  S.frame = requestAnimationFrame(tick);
}

function go(i) {
  pause();
  restore(true);
  show(i);
}

// Tampering: put one piece somewhere else it fits, then run the same check again.
function tamper() {
  pause();
  const N = S.base.moves;
  const tried = new Set();
  for (let i = Math.max(1, S.i); i <= N && tried.size < 12; i++) {
    tried.add(i);
    const m = moveState(i), before = boardAfter(i - 1);
    const id = S.bytes[m.at], square = S.bytes[m.at + 1];
    const spots = [];
    for (let s = 0; s < 64; s++) {
      const piece = s !== square && pieceAt(id, s);
      if (piece && !(piece.lo & before.lo) && !(piece.hi & before.hi)) {
        spots.push({s, far: Math.abs((s & 7) - (square & 7)) + Math.abs((s >> 3) - (square >> 3))});
      }
    }
    spots.sort((a, b) => a.far - b.far || a.s - b.s);
    for (const {s, far} of spots) {
      const changed = S.bytes.slice();
      changed[m.at + 1] = s;
      const result = run(changed, S.base.final);
      if (result.ok) continue;
      return stopAt({i, id, piece: pieceAt(id, s), result,
        shift: far === 1 ? 'one square ' + (s === square + 1 ? 'right' : s === square - 1 ? 'left' : s > square ? 'down' : 'up')
          : 'to another spot'});
    }
  }
  $('outcome').textContent = 'The pieces here only fit one way. Pick another move and try again.';
}

function stopAt(stop) {
  const N = S.base.moves, r = stop.result;
  S.stop = stop;
  stage.dataset.view = 'stop';
  $('marks').hidden = true;
  const classes = new Array(64).fill('');
  let why;
  if (r.kind === 'overlap') {
    for (let cell = 0; cell < 64; cell++) {
      const on = has(r.board, cell), wants = has(r.piece, cell);
      classes[cell] = on && wants ? 'bad' : wants ? 'new' : on ? 'on' : '';
    }
    why = `Move ${fmt(r.move)} now lands on a filled square.`;
    countText('Stopped at move', r.move);
  } else {
    const off = xor(r.board, r.other);
    for (let cell = 0; cell < 64; cell++) {
      const on = has(r.board, cell);
      classes[cell] = has(off, cell) ? (on ? 'bad' : 'bad gone') : on ? 'on' : '';
    }
    const n = count(off);
    why = r.kind === 'end' ? `The moves now end ${plural(n, 'square')} off the second screenshot.`
      : `After move ${fmt(r.move)}, ${plural(n, 'square')} ${n === 1 ? 'differs' : 'differ'} from the log.`;
    countText('Stopped after move', r.move);
  }
  paint(classes);
  say([{sw: 'bad'}, why]);
  $('undo').hidden = false;
  seek.value = S.i = Math.min(N, r.move);
  seek.setAttribute('aria-valuetext', `Stopped at move ${fmt(r.move)}`);
  $('prev').disabled = $('next').disabled = false;
  $('playLabel').textContent = 'Replay from here';
  $('six').textContent = 'Jump to a six-line clear';
  $('outcome').textContent = `Moved the piece in move ${fmt(stop.i)} ${stop.shift}. ${why}`;
  $('tamper').textContent = 'Put it back';
  stage.scrollIntoView({block: 'nearest', behavior: calm.matches ? 'auto' : 'smooth'});
  setRow('rowMoves', 'fail', `Stopped at move ${fmt(r.move)} of ${fmt(N)}.`);
  setRow('rowEnd', 'wait', 'Not reached.');
  $('verdict').textContent = 'The changed log fails the check.';
}

function restore(quiet) {
  if (!S.stop) return;
  S.stop = null;
  $('undo').hidden = true;
  $('tamper').textContent = 'Move one piece';
  $('outcome').textContent = quiet ? '' : 'Piece back where the log has it. The checks pass again.';
  report();
}

// Fill in the three rows from what has been computed so far.
function report() {
  const b = S.base, N = b.moves;
  const rows = {start: 'rowStart', end: 'rowEnd'};
  const expected = {start: b.start, end: b.final};
  let passes = 1, byEye = 0, waiting = false;
  setRow('rowMoves', 'pass', `${fmt(N)} pieces, each placed on empty squares. The log notes the board before every set of three, and all ${fmt(b.trays)} match.`);
  for (const side of ['start', 'end']) {
    const read = S.read[side], first = side === 'start';
    if (read === undefined) {
      waiting = true;
      setRow(rows[side], 'wait', 'Reading the board from its pixels…');
    } else if (read) {
      const off = count(xor(read, expected[side]));
      if (off) {
        setRow(rows[side], 'fail', first ? `${plural(off, 'square')} differ from the log’s first board.`
          : `${plural(off, 'square')} differ from where the moves end.`);
      } else {
        passes++;
        setRow(rows[side], 'pass', first
          ? `${count(read)} filled squares, read from its pixels. The log starts from the same board.`
          : `After ${fmt(b.lines)} cleared lines, all 64 squares match its pixels.`);
      }
    } else if (first || same(b.final, END_RECORDED)) {
      byEye++;
      setRow(rows[side], 'eye', first
        ? 'Your browser couldn’t read the pixels. The outlines show the log’s first board, so you can compare by eye.'
        : `After ${fmt(b.lines)} cleared lines, the board matches the one recorded with this screenshot. Your browser couldn’t read the pixels, so compare by eye.`);
    } else {
      setRow(rows[side], 'fail', 'The moves end on a different board than the one recorded with this screenshot.');
    }
  }
  if (!waiting) {
    $('verdict').textContent = passes === 3 ? 'All three checks pass.'
      : passes + byEye === 3 ? 'The moves check out. Your browser couldn’t read the screenshots, so compare those by eye.'
      : 'A check failed. See the list.';
  }
}

async function main() {
  setupTheme();
  try {
    S.bytes = await loadLog();
    if (!S.bytes.length || S.bytes.length % 14) throw new Error('Log incomplete');
  } catch {
    caption.textContent = 'The move log didn’t load. Reload the page to try again.';
    setRow('rowMoves', 'fail', 'The move log didn’t load.');
    setRow('rowStart', 'wait', 'Waiting for the log.');
    setRow('rowEnd', 'wait', 'Waiting for the log.');
    return;
  }
  S.base = run(S.bytes);
  if (!S.base.ok) {
    const r = S.base;
    caption.textContent = `The log stops fitting at move ${fmt(r.move)}.`;
    setRow('rowMoves', 'fail', `The log stops fitting at move ${fmt(r.move)}.`);
    setRow('rowStart', 'wait', 'Not checked.');
    setRow('rowEnd', 'wait', 'Not reached.');
    $('verdict').textContent = 'The check failed.';
    return;
  }
  const N = S.base.moves;
  seek.max = N;
  $('countOf').textContent = `of ${fmt(N)}`;
  for (const move of S.base.sixes) {
    $('ticks').appendChild(document.createElement('i')).style.setProperty('--at', move / N);
  }
  for (const side of ['start', 'end']) {
    shots[side].addEventListener('error', () => { S.seen[side] = false; if (!S.stop) show(S.i); });
  }
  for (const control of [seek, $('play'), $('prev'), $('next'), $('six'), $('tamper')]) control.disabled = false;

  seek.addEventListener('input', () => go(+seek.value));
  $('prev').onclick = () => go(S.i - 1);
  $('next').onclick = () => go(S.i + 1);
  $('toStart').onclick = () => go(0);
  $('toEnd').onclick = () => go(N);
  $('six').onclick = () => go(S.base.sixes.find((move) => move > S.i) ?? S.base.sixes[0]);
  $('marks').onclick = () => {
    S.marks = !S.marks;
    show(S.i);
  };
  $('play').onclick = () => {
    if (S.playing) return pause();
    restore(true);
    play();
  };
  $('tamper').onclick = $('undo').onclick = () => {
    if (!S.stop) return tamper();
    const back = S.stop.i;
    restore();
    show(back);
  };
  for (const button of document.querySelectorAll('#checks button')) {
    button.onclick = () => {
      const to = button.dataset.go;
      if (to === 'replay') { pause(); restore(true); show(0); play(); } else go(to === 'start' ? 0 : N);
      stage.scrollIntoView({block: 'nearest', behavior: calm.matches ? 'auto' : 'smooth'});
    };
  }

  report();
  // The puzzle on the project page is a real position in this trace.
  const at = /^#move-(\d+)$/.exec(location.hash);
  show(at && Number(at[1]) <= N ? Number(at[1]) : 0);
  document.addEventListener('show-puzzle', () => go(8254));
  for (const side of ['start', 'end']) {
    readBoard(shots[side]).then((board) => {
      S.read[side] = board;
      if (!shots[side].naturalWidth) S.seen[side] = false;   // the image never arrived
      if (S.stop) return;
      report();
      show(S.i, S.playing);
    });
  }
}

main();
