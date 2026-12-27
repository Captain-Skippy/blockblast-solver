import { mirrorPhone } from './mirror.js';
import { createReplay } from './replay.js';
import { readScreenshotFile } from './vision.js';

// ---------- Bitboard helpers (64-bit split into [lo, hi] uint32) ----------
function bitGet(lo, hi, idx) {
  return idx < 32 ? ((lo >>> idx) & 1) !== 0 : ((hi >>> (idx - 32)) & 1) !== 0;
}
function bitSet(lo, hi, idx, on) {
  if (idx < 32) {
    lo = on ? (lo | (1 << idx)) >>> 0 : (lo & ~(1 << idx)) >>> 0;
  } else {
    hi = on ? (hi | (1 << (idx - 32))) >>> 0 : (hi & ~(1 << (idx - 32))) >>> 0;
  }
  return [lo, hi];
}
function bigIntToSplit(str) {
  const v = BigInt(str);
  return [Number(v & 0xffffffffn) >>> 0, Number((v >> 32n) & 0xffffffffn) >>> 0];
}
function rowsToSplit(rows) {
  let lo = 0, hi = 0;
  rows.forEach((r, y) => {
    for (let x = 0; x < 8; x++) {
      if (r[x] === '#') [lo, hi] = bitSet(lo, hi, 8 * y + x, true);
    }
  });
  return [lo, hi];
}
function cellsToMask(cells, x, y) {
  let lo = 0, hi = 0;
  for (const [cx, cy] of cells) {
    const idx = 8 * (y + cy) + (x + cx);
    [lo, hi] = bitSet(lo, hi, idx, true);
  }
  return [lo, hi];
}
function linesClearedMask(lo, hi, pLo, pHi) {
  // Bitwise operators return signed values. Compare unsigned halves for bits 31 and 63.
  const fLo = (lo | pLo) >>> 0;
  const fHi = (hi | pHi) >>> 0;
  let cLo = 0, cHi = 0, count = 0;
  for (let r = 0; r < 8; r++) {
    if (r < 4) {
      const m = (0xff << (8 * r)) >>> 0;
      if (((fLo & m) >>> 0) === m) { cLo = (cLo | m) >>> 0; count++; }
    } else {
      const m = (0xff << (8 * (r - 4))) >>> 0;
      if (((fHi & m) >>> 0) === m) { cHi = (cHi | m) >>> 0; count++; }
    }
  }
  for (let c = 0; c < 8; c++) {
    const col32 = (0x01010101 << c) >>> 0;
    if (((fLo & col32) >>> 0) === col32 && ((fHi & col32) >>> 0) === col32) {
      cLo = (cLo | col32) >>> 0;
      cHi = (cHi | col32) >>> 0;
      count++;
    }
  }
  return { count, cLo, cHi, nextLo: (fLo & ~cLo) >>> 0, nextHi: (fHi & ~cHi) >>> 0 };
}

function renderMiniShape(cells, sqSize = 10) {
  const maxX = Math.max(...cells.map(([x]) => x));
  const maxY = Math.max(...cells.map(([, y]) => y));
  const set = new Set(cells.map(([x, y]) => `${x},${y}`));
  const wrap = document.createElement('div');
  wrap.className = 'mini-shape';
  wrap.style.gridTemplateColumns = `repeat(${maxX + 1}, ${sqSize}px)`;
  for (let y = 0; y <= maxY; y++) {
    for (let x = 0; x <= maxX; x++) {
      const sq = document.createElement('span');
      sq.className = set.has(`${x},${y}`) ? 'mini-sq' : 'mini-sq empty';
      sq.style.width = `${sqSize}px`;
      sq.style.height = `${sqSize}px`;
      wrap.appendChild(sq);
    }
  }
  return wrap;
}

// ---------- Interactive WASM Browser Solver ----------
function catalog(pieces) {
  const pieceById = new Map();
  const uniquePieces = [];
  const seenKeys = new Set();
  for (const p of pieces) {
    const cells = [];
    p.shape.forEach((row, y) => {
      for (let x = 0; x < row.length; x++) if (row[x] === '#') cells.push([x, y]);
    });
    cells.sort((a, b) => a[0] - b[0] || a[1] - b[1]);
    pieceById.set(p.id, cells);
    const key = cells.map(([x, y]) => `${x},${y}`).join(';');
    if (!seenKeys.has(key) && p.id <= 42) {
      seenKeys.add(key);
      uniquePieces.push({ id: p.id, cells, n: cells.length });
    }
  }
  uniquePieces.sort((a, b) => a.n - b.n || a.id - b.id);

  return {pieceById, uniquePieces};
}

function initSolver(pieces, replayData, game50Doc, {pieceById, uniquePieces}, initialTray) {
  const PRESETS = {
    example: {
      rows: [
        '###.....',
        '###.....',
        '###.....',
        '....#...',
        '...#####',
        '...##...',
        '........',
        '........',
      ],
      tray: [13, 9, 7],
    },
    hard: {
      rows: Array.isArray(game50Doc?.start) && game50Doc.start.length === 8
        ? game50Doc.start
        : [
            '.######.',
            '.#######',
            '.##.####',
            '....#...',
            '....####',
            '.....###',
            '###...##',
            '........',
          ],
      tray: Array.isArray(game50Doc?.tray) && game50Doc.tray.length
        ? game50Doc.tray
        : [9, 14, 21],
    },
  };

  let [boardLo, boardHi] = rowsToSplit(PRESETS.example.rows);
  let tray = [...PRESETS.example.tray];
  let activeSlot = 0;
  let mode = 'friendly';
  let combo = 0;
  let viewStep = 'start';
  let lastResult = null;
  let reqCounter = 0;
  let g51PresetIdx = 0;

  const boardEl = document.getElementById('solverBoard');
  const trayRowEl = document.getElementById('trayRow');
  const pickerEl = document.getElementById('piecePicker');
  const statusEl = document.getElementById('solverStatus');
  const solveAgain = document.getElementById('solveAgain');
  const answerTitle = document.getElementById('answerTitle');
  const movesEl = document.getElementById('solverMoves');
  const metaEl = document.getElementById('solverMeta');
  const stepBarEl = document.getElementById('stepBar');
  const comboInput = document.getElementById('comboInput');
  const demoNoteEl = document.getElementById('solverDemoNote');
  const dropzone = document.getElementById('dropzone');
  const fileInput = document.getElementById('shotInput');
  const pieceDrawer = document.getElementById('pieceDrawer');
  const shotThumb = document.getElementById('shotThumb');
  const shotMsg = document.getElementById('shotMsg');
  const shotPrompt = shotMsg.textContent;

  function resetPhoto() {
    if (shotThumb.src) URL.revokeObjectURL(shotThumb.src);
    shotThumb.removeAttribute('src');
    shotThumb.hidden = true;
    delete dropzone.dataset.shot;
    shotMsg.textContent = shotPrompt;
  }

  // Logged moves work without downloading the engine or its model weights.
  let worker;
  function engine() {
    if (worker) return worker;
    worker = new Worker('./solver-worker.js', { type: 'module' });
    worker.onerror = (err) => {
      worker.terminate();
      worker = null;
      if (!lastResult?.recorded) statusEl.textContent = 'Solver unavailable. Reload and try again.';
      console.error('Solver worker error:', err);
    };
    worker.onmessage = ({data: msg}) => {
      if (msg.reqId !== reqCounter) return;
      if (msg.type === 'status') {
        statusEl.textContent = msg.text;
      } else if (msg.type === 'result') {
        lastResult = msg;
        viewStep = msg.moves.length ? 0 : 'start';
        renderResult();
        renderBoard();
      } else if (msg.type === 'error') {
        statusEl.textContent = msg.message;
      }
    };
    return worker;
  }

  function requestSolve() {
    if (dropzone.dataset.shot === 'reading') resetPhoto();
    if (lastResult?.recorded && demoNoteEl.firstChild?.nodeType === Node.TEXT_NODE) {
      demoNoteEl.firstChild.textContent = demoNoteEl.firstChild.textContent.replace('Game 51 replay', 'Game 51 board');
    }
    const reqId = ++reqCounter;
    lastResult = null;
    viewStep = 'start';
    delete statusEl.dataset.tone;
    renderBoard();
    renderResult();
    const activePieces = tray.filter((p) => p !== null);
    if (!activePieces.length) {
      lastResult = null;
      statusEl.textContent = 'Pick 1 to 3 pieces to solve.';
      movesEl.innerHTML = '';
      metaEl.innerHTML = '';
      renderStepBar();
      renderBoard();
      return;
    }
    statusEl.textContent = mode === 'hard' ? 'Testing possible deals…' : 'Solving…';
    engine().postMessage({
      type: 'solve',
      reqId,
      boardLo,
      boardHi,
      pieceIds: activePieces,
      mode,
      combo,
      blanks: 0,
      reentry: false,
    });
  }

  // Resolve the stroke geometrically: touch events stay on the captured pointer.
  let stroke = null;
  const cellEls = [];
  function paint(i, on) {
    [boardLo, boardHi] = bitSet(boardLo, boardHi, i, on);
  }
  function beginStroke(i) {
    ++reqCounter;
    lastResult = null;
    viewStep = 'start';
    renderResult();
    delete statusEl.dataset.tone;
    statusEl.textContent = 'Editing…';
    demoNoteEl.textContent = 'Edited board. Tap a square to fill or clear it.';
    const on = !bitGet(boardLo, boardHi, i);
    paint(i, on);
    renderBoard();
    return on;
  }
  for (let i = 0; i < 64; i++) {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'cell';
    btn.dataset.idx = String(i);
    btn.setAttribute('aria-label', `Row ${Math.floor(i / 8) + 1}, Column ${i % 8 + 1}`);
    btn.addEventListener('click', e => {
      if (!e.detail) { beginStroke(i); requestSolve(); }
    });
    btn.addEventListener('pointerdown', e => {
      if (stroke || e.button !== 0) return;
      e.preventDefault();
      boardEl.setPointerCapture(e.pointerId);
      // A finger may be starting a scroll. Paint on release, or once it reaches another square.
      stroke = e.pointerType === 'touch'
        ? { id: e.pointerId, i, pending: true, x0: e.clientX, y0: e.clientY }
        : { id: e.pointerId, i, on: beginStroke(i) };
    });
    btn.tabIndex = i ? -1 : 0;
    boardEl.appendChild(btn);
    cellEls.push(btn);
  }
  boardEl.addEventListener('pointermove', e => {
    if (!stroke || e.pointerId !== stroke.id) return;
    const r = boardEl.getBoundingClientRect();
    const x = Math.floor((e.clientX-r.left)*8/r.width);
    const y = Math.floor((e.clientY-r.top)*8/r.height);
    if (x<0 || x>7 || y<0 || y>7 || y*8+x===stroke.i) return;
    if (stroke.pending) {
      // Mostly vertical so far: leave it to the browser, which scrolls and cancels the pointer.
      if (Math.abs(e.clientX - stroke.x0) <= Math.abs(e.clientY - stroke.y0)) return;
      stroke.pending = false;
      stroke.on = beginStroke(stroke.i);
    }
    const sx = stroke.i % 8, sy = Math.floor(stroke.i / 8);
    const steps = Math.max(Math.abs(x-sx), Math.abs(y-sy));
    for (let j = 1; j <= steps; j++) {
      paint(Math.round(sy+(y-sy)*j/steps)*8 + Math.round(sx+(x-sx)*j/steps), stroke.on);
    }
    stroke.i = y*8+x;
    renderBoard();
  });
  for (const name of ['pointerup','pointercancel','lostpointercapture']) {
    boardEl.addEventListener(name, e => {
      if (stroke?.id !== e.pointerId) return;
      const ended = stroke;
      stroke = null;
      if (ended.pending) {
        // Only a tap paints. A scroll or a stray swipe changes nothing.
        if (name !== 'pointerup' || Math.hypot(e.clientX - ended.x0, e.clientY - ended.y0) > 12) return;
        beginStroke(ended.i);
      }
      requestSolve();
    });
  }
  // Keyboard: the board is one tab stop. Arrow keys move, Space or Enter toggles.
  boardEl.setAttribute('aria-label', 'Board, 8 by 8. Arrow keys move. Space fills or clears a square.');
  boardEl.addEventListener('keydown', e => {
    const step = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }[e.key];
    const i = cellEls.indexOf(document.activeElement);
    if (!step || i < 0) return;
    e.preventDefault();
    const x = i % 8 + step[0], y = Math.floor(i / 8) + step[1];
    if (x < 0 || x > 7 || y < 0 || y > 7) return;
    cellEls[i].tabIndex = -1;
    cellEls[y * 8 + x].tabIndex = 0;
    cellEls[y * 8 + x].focus();
  });

  function renderBoard() {
    let baseLo = boardLo, baseHi = boardHi;
    const overlay = new Map();
    let clearLo = 0, clearHi = 0;

    if (lastResult && lastResult.moves.length && viewStep !== 'start') {
      if (viewStep === 'after') {
        [baseLo, baseHi] = lastResult.boards[lastResult.boards.length - 1];
      } else if (typeof viewStep === 'number' && viewStep < lastResult.moves.length) {
        if (viewStep > 0) [baseLo, baseHi] = lastResult.boards[viewStep - 1];
        const m = lastResult.moves[viewStep];
        const cells = pieceById.get(m.piece);
        const [pLo, pHi] = cellsToMask(cells, m.x, m.y);
        for (const [cx, cy] of cells) {
          overlay.set(8 * (m.y + cy) + (m.x + cx), { step: viewStep + 1, label: String(viewStep + 1) });
        }
        const res = linesClearedMask(baseLo, baseHi, pLo, pHi);
        clearLo = res.cLo;
        clearHi = res.cHi;
      }
    }

    for (let i = 0; i < 64; i++) {
      const el = cellEls[i];
      const ov = overlay.get(i);
      const isFilled = bitGet(baseLo, baseHi, i);
      const isCleared = bitGet(clearLo, clearHi, i);
      let cls = 'cell';
      if (ov) cls += ` step-${ov.step}`;
      else if (isFilled) cls += ' filled';
      if (isCleared) cls += ' cleared';
      el.className = cls;
      el.setAttribute('aria-pressed', String(!!isFilled));
      el.textContent = ov ? ov.label : '';
    }
  }

  function renderTray() {
    trayRowEl.innerHTML = '';
    const labels = ['Slot A', 'Slot B', 'Slot C'];
    tray.forEach((pid, s) => {
      const card = document.createElement('div');
      card.className = 'tray-card' + (s === activeSlot ? ' selected' : '');

      const head = document.createElement('div');
      head.className = 'tray-card-head';
      head.innerHTML = `<span class="num">${labels[s]}</span>`;
      if (pid !== null) {
        const clr = document.createElement('button');
        clr.type = 'button';
        clr.className = 'tray-clear';
        clr.textContent = '×';
        clr.title = 'Clear ' + labels[s];
        clr.setAttribute('aria-label', clr.title);
        clr.addEventListener('click', (e) => {
          e.stopPropagation();
          demoNoteEl.textContent = 'Edited tray. Choose another shape or leave this slot empty.';
          tray[s] = null;
          activeSlot = s;
          renderTray();
          requestSolve();
        });
        head.appendChild(clr);
      }
      card.appendChild(head);

      const body = document.createElement('button');
      body.className = 'slotSelect';
      body.setAttribute('aria-label', labels[s] + (pid == null ? ', empty' : ', piece ' + pid));
      body.setAttribute('aria-pressed', String(activeSlot === s));
      body.addEventListener('click', () => {
        activeSlot = s;
        renderTray();
        if (lastResult) renderResult();
        if (pieceDrawer) pieceDrawer.open = true;
        trayRowEl.querySelectorAll('.slotSelect')[s].focus({preventScroll:true});
      });
      body.style.flex = '1';
      body.style.display = 'grid';
      body.style.placeItems = 'center';
      if (pid !== null && pieceById.has(pid)) {
        body.appendChild(renderMiniShape(pieceById.get(pid), 10));
      } else {
        body.innerHTML = '<span style="font-size:12px;color:var(--ink-3)">Pick below</span>';
      }
      card.appendChild(body);
      trayRowEl.appendChild(card);
    });
  }

  function renderPicker() {
    pickerEl.innerHTML = '';
    for (const p of uniquePieces) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'piece-btn';
      btn.title = `Piece #${p.id} (${p.n} cells)`;
      btn.appendChild(renderMiniShape(p.cells, 7));
      btn.addEventListener('click', () => {
        demoNoteEl.textContent = 'Edited tray. Select a slot to change its piece.';
        tray[activeSlot] = p.id;
        const nextEmpty = tray.findIndex((v) => v === null);
        activeSlot = nextEmpty !== -1 ? nextEmpty : (activeSlot + 1) % 3;
        renderTray();
        requestSolve();
      });
      pickerEl.appendChild(btn);
    }
  }

  function renderStepBar() {
    stepBarEl.innerHTML = '';
    if (!lastResult || !lastResult.moves.length) return;
    const opts = [['start', 'Start']];
    lastResult.moves.forEach((_, i) => opts.push([i, `Move ${i + 1}`]));
    opts.push(['after', 'After']);
    const seg = document.createElement('div');
    seg.className = 'seg';
    for (const [val, label] of opts) {
      const b = document.createElement('button');
      b.type = 'button';
      b.textContent = label;
      b.setAttribute('aria-pressed', String(viewStep === val));
      b.addEventListener('click', () => {
        viewStep = val;
        renderResult();
        renderBoard();
        stepBarEl.querySelector('[aria-pressed="true"]')?.focus({ preventScroll: true });
      });
      seg.appendChild(b);
    }
    stepBarEl.appendChild(seg);
  }

  function renderResult() {
    renderStepBar();
    movesEl.innerHTML = '';
    metaEl.innerHTML = '';
    const recorded = !!lastResult?.recorded;
    answerTitle.textContent = recorded ? 'Recorded moves' : 'Your moves';
    statusEl.hidden = recorded;
    solveAgain.hidden = !recorded;
    for (const card of trayRowEl.children) delete card.dataset.order;
    if (!lastResult) return;

    const r = lastResult;
    if (recorded) {
      statusEl.textContent = 'From the game log';
      metaEl.textContent = r.moves.some(m => m.menu)
        ? `The phone reopened Classic during this tray to keep the combo at ${combo.toLocaleString('en-US')}. A fresh solve only plans placements.`
        : 'The phone played these moves on December 24. A fresh search has a time limit and may choose differently.';
    } else {
      const band = r.weightAfter <= 310 ? 'Low' : r.weightAfter <= 430 ? 'Mid' : 'High';
      statusEl.dataset.tone = r.allPlaced ? 'ok' : r.moves.length ? 'warn' : 'bad';
      statusEl.textContent = r.allPlaced
        ? `Solved in ${r.ms.toFixed(1)} ms`
        : r.moves.length
          ? `Only ${r.moves.length} of ${tray.filter((x) => x !== null).length} pieces fit`
          : 'No piece fits on this board.';

      const pills = [
        `<span class="pill">${r.mode === 'hard' ? 'C2 + survival veto' : 'r15 friendly'}</span>`,
        `<span class="pill">Board W ${r.weightAfter.toFixed(0)} (${band} band)</span>`,
      ];
      if (r.veto && r.veto.ran) {
        const rp = (r.veto.riskPlanner * 100).toFixed(2);
        const rf = (r.veto.riskFinal * 100).toFixed(2);
        if (r.veto.changed) {
          pills.push(`<span class="pill warn">Estimated risk ${rp}% → ${rf}%</span>`);
        } else if (r.veto.riskFinal <= 1e-6) {
          pills.push(`<span class="pill ok">0.00% model next-deal risk (${r.veto.safeBoards} low-risk boards)</span>`);
        } else {
          pills.push(`<span class="pill bad">Lowest estimated risk ${rf}%</span>`);
        }
      }
      metaEl.innerHTML = pills.join('');
    }

    let bLo = boardLo, bHi = boardHi;
    const letters = ['A', 'B', 'C'];
    const activeSlots = [];
    tray.forEach((p, idx) => { if (p !== null) activeSlots.push(idx); });

    r.moves.forEach((m, k) => {
      const cells = pieceById.get(m.piece);
      const [pLo, pHi] = cellsToMask(cells, m.x, m.y);
      const clr = linesClearedMask(bLo, bHi, pLo, pHi);
      const origSlot = activeSlots[m.slot] ?? m.slot;
      if (trayRowEl.children[origSlot]) trayRowEl.children[origSlot].dataset.order = String(k + 1);
      const item = document.createElement('button');
      item.type = 'button';
      item.className = 'move-item' + (viewStep === k ? ' active' : '');
      item.setAttribute('aria-pressed', String(viewStep === k));
      item.innerHTML = `
        <span class="move-badge s${k + 1}">${k + 1}</span>
        <span class="move-piece s${k + 1}" aria-hidden="true"></span>
        <div class="move-desc">
          <strong>Piece ${letters[origSlot]} → Row ${m.y + 1}, Col ${m.x + 1}</strong>
          <span>${m.menu ? 'Reopened Classic first · ' : ''}${clr.count ? `Clears ${clr.count} line${clr.count > 1 ? 's' : ''}` : 'No lines cleared'}${r.combos[k] ? ` · combo ${r.combos[k].toLocaleString('en-US')}` : ''}</span>
        </div>
      `;
      item.querySelector('.move-piece').appendChild(renderMiniShape(cells, 7));
      item.addEventListener('click', () => {
        viewStep = k;
        renderResult();
        renderBoard();
        movesEl.children[k]?.focus({ preventScroll: true });
      });
      movesEl.appendChild(item);
      bLo = r.boards[k][0];
      bHi = r.boards[k][1];
    });
  }

  function setMode(nextMode) {
    mode = nextMode;
    document.querySelectorAll('[data-solver-mode]').forEach((x) => {
      x.setAttribute('aria-pressed', String(x.dataset.solverMode === nextMode));
    });
  }

  function setFreshCombo() {
    combo = 0;
    if (comboInput) comboInput.value = '0';
  }

  function loadTray4541Demo() {
    resetPhoto();
    [boardLo, boardHi] = rowsToSplit(PRESETS.hard.rows);
    tray = [...PRESETS.hard.tray];
    setFreshCombo();
    setMode('hard');
    if (demoNoteEl) {
      demoNoteEl.textContent = 'Game 50, one tray before the loss. This demo starts with a zero combo.';
    }
    renderTray();
    requestSolve();
  }

  document.querySelectorAll('[data-solver-mode]').forEach((b) => {
    b.addEventListener('click', () => {
      setMode(b.dataset.solverMode);
      requestSolve();
    });
  });

  comboInput.addEventListener('change', () => {
    combo = Math.max(0, parseInt(comboInput.value || '0', 10) || 0);
    requestSolve();
  });

  document.getElementById('presetExample').addEventListener('click', () => {
    resetPhoto();
    setMode('friendly');
    [boardLo, boardHi] = rowsToSplit(PRESETS.example.rows);
    tray = [...PRESETS.example.tray];
    setFreshCombo();
    if (demoNoteEl) {
      demoNoteEl.textContent = 'Example board. Tap or drag squares to paint your own.';
    }
    renderTray();
    requestSolve();
    showStage();
  });

  document.getElementById('presetHard').addEventListener('click', () => { loadTray4541Demo(); showStage(); });

  solveAgain.addEventListener('click', () => {
    requestSolve();
    answerTitle.focus({preventScroll: true});
  });

  function loadGame51(index = 0) {
    const tr = replayData[index];
    if (!tr) return;
    resetPhoto();
    ++reqCounter; // A previous solve or screenshot read must not replace this replay.
    g51PresetIdx = (index + 1) % replayData.length;
    [boardLo, boardHi] = bigIntToSplit(tr.board);
    tray = [...tr.ids];
    combo = tr.combo0;
    comboInput.value = String(combo);
    setMode(tr.friendly ? 'friendly' : 'hard');
    if (tr.highlight) {
      demoNoteEl.textContent = tr.highlight;
    } else if (index === 0) {
      const proof = document.createElement('a');
      proof.href = '#score';
      proof.textContent = 'Screenshot';
      demoNoteEl.replaceChildren('Game 51 replay · ', proof);
    } else {
      demoNoteEl.textContent = `Game 51 replay · Tray ${index + 1} of ${replayData.filter(t => !t.highlight).length}`;
    }
    // The solver draws its own step views from the recorded grid coordinates.
    let lo = boardLo, hi = boardHi;
    const logged = tr.plan.map(([slot, x, y], i) => {
      const [a, b] = cellsToMask(pieceById.get(tray[slot]), x, y);
      if ((lo & a) || (hi & b)) throw Error('Invalid logged placement');
      const { nextLo, nextHi } = linesClearedMask(lo, hi, a, b);
      lo = nextLo;
      hi = nextHi;
      return {slot, x, y, menu: tr.menuBeforeMoves?.includes(i + 1), nextLo, nextHi};
    });
    lastResult = {
      recorded: true,
      moves: logged.map(({slot, x, y, menu}) => ({slot, piece: tray[slot], x, y, menu})),
      boards: logged.map(({nextLo, nextHi}) => [nextLo, nextHi]),
      combos: [], // Only the start and end combos are included in the log.
    };
    viewStep = 0;
    renderTray();
    renderBoard();
    renderResult();
  }
  document.getElementById('presetGame51').addEventListener('click', () => {
    loadGame51(g51PresetIdx);
    showStage();
  });
  document.getElementById('presetClear').addEventListener('click', () => {
    resetPhoto();
    boardLo = 0; boardHi = 0;
    if (demoNoteEl) demoNoteEl.textContent = 'Blank board. Paint your squares, then pick your pieces.';
    setFreshCombo();
    renderBoard();
    requestSolve();
  });

  // Screenshot upload (100% client-side)
  function showStage() {
    const stage = boardEl.closest('.solve-stage');
    if (stage && (stage.getBoundingClientRect().top < 0 || stepBarEl.getBoundingClientRect().bottom > window.innerHeight)) stage.scrollIntoView({ block: 'start' });
  }
  function shotState(state, text) {
    dropzone.dataset.shot = state;
    if (shotMsg) shotMsg.textContent = text;
  }
  async function handleFile(file) {
    if (!file) return;
    const reading = ++reqCounter;
    const previous = { lastResult, viewStep };
    shotState('reading', 'Reading on this device…');
    lastResult = null;
    renderBoard();
    renderResult();
    statusEl.textContent = 'Reading screenshot locally…';
    if (shotThumb) {
      // An object URL: the preview never leaves this page.
      if (shotThumb.src) URL.revokeObjectURL(shotThumb.src);
      shotThumb.src = URL.createObjectURL(file);
      shotThumb.hidden = false;
    }
    try {
      const res = await readScreenshotFile(file, pieces);
      if (reading !== reqCounter) return;
      shotState('ok', 'Read on this device. Choose another any time.');
      setFreshCombo();
      boardLo = res.boardLo;
      boardHi = res.boardHi;
      tray = [res.pieceIds[0] ?? null, res.pieceIds[1] ?? null, res.pieceIds[2] ?? null];
      const read = tray.filter((p) => p !== null).length;
      demoNoteEl.textContent = read === 3
        ? 'From your screenshot. Tap a square or a piece to fix anything misread.'
        : `From your screenshot, with ${read} of 3 pieces read. Tap an empty slot to add one.`;
      if (!read && pieceDrawer) pieceDrawer.open = true;
      renderTray();
      renderBoard();
      requestSolve();
      showStage();
    } catch (err) {
      if (reading !== reqCounter) return;
      shotState('failed', `${err.message} Use a still, portrait screenshot.`);
      if (previous.lastResult) {
        ({lastResult, viewStep} = previous);
        renderBoard();
        renderResult();
      } else requestSolve();
    }
  }
  dropzone.tabIndex = 0;
  dropzone.addEventListener('keydown', e => {
    if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); fileInput.click(); }
  });
  fileInput.addEventListener('change', () => { if (fileInput.files?.[0]) handleFile(fileInput.files[0]); fileInput.value = ''; });
  const dropArea = dropzone.closest('section') || dropzone;
  dropArea.addEventListener('dragover', (e) => { e.preventDefault(); dropzone.classList.add('dragover'); });
  dropArea.addEventListener('dragleave', (e) => { if (!dropArea.contains(e.relatedTarget)) dropzone.classList.remove('dragover'); });
  dropArea.addEventListener('drop', (e) => {
    e.preventDefault();
    dropzone.classList.remove('dragover');
    if (!dropArea.classList.contains('from-replay') && e.dataTransfer?.files?.[0]) handleFile(e.dataTransfer.files[0]);
  });
  document.addEventListener('paste', (e) => {
    const image = [...(e.clipboardData?.files || [])].find((f) => f.type.startsWith('image/'));
    if (!image || dropArea.hidden || dropArea.classList.contains('from-replay')) return;
    e.preventDefault();
    handleFile(image);
  });

  renderTray();
  renderPicker();
  if (initialTray !== undefined) loadGame51(initialTray);
  else requestSolve();

  return { pieceById, loadTray4541Demo, loadGame51 };
}

// Drive the renderer from the same relative input timestamps as the film.
// Pausing or leaving the page freezes the clock, including between gestures.
function mountReplay(shows, catalog) {
  const root = document.querySelector('#home .kinetic');
  const home = document.getElementById('home');
  const canvas = document.getElementById('matrix');
  const g = canvas.getContext('2d', { alpha: false });
  const play = document.getElementById('play');
  const slow = document.getElementById('slow');
  const slider = document.getElementById('scrub');
  const note = document.getElementById('replayNote');
  const readout = document.getElementById('moveReadout');
  const solveTray = document.getElementById('solveTray');
  const motion = matchMedia('(prefers-reduced-motion: reduce)');
  const select = document.getElementById('clip');
  const follow = document.getElementById('follow');
  const photo = document.getElementById('photo');
  const proof = document.getElementById('game51Proof');
  let openingStill = false;
  const canMirror = !!canvas.dataset.feed && location.protocol === 'https:';
  follow.hidden = !canMirror;
  const mirror = mirrorPhone(canvas, (trays, colors) =>
    createReplay(trays, catalog, { illustrated: true, colors }),
  );
  for (const show of shows) select.add(new Option(show.title, show.id));
  let show, frames, paint, total, end, caption;
  let live = false;
  function choose(item) {
    show = item;
    openingStill = false;
    select.value = item.id;
    ({ frames, paint } = show.replay ??= createReplay(item.trays, catalog, {
      illustrated: item.id !== 'replay',
    }));
    slider.max = total = frames.length;
    end = frames.at(-1).up + (item.id === 'replay' ? 600 : 1050);
    caption = item.caption;
    index = 0;
    lastIndex = -1;
    time = -350;
    selected = false;
    lastImage = null;
  }
  let playing = !motion.matches;
  let index = 0,
    lastIndex = -1,
    rate = 1,
    time = -350;
  let prevTick,
    raf,
    selected = false;
  let lastImage;

  function draw() {
    const f = frames[index],
      next = frames[index + 1];
    // No redraws during the intervals when the phone was waiting.
    const moving = time >= f.down && time < f.up + (f.lines ? 175 : 0);
    const deal = next && index % 3 === 2 && time >= next.down - 180;
    const still = selected ? 'step' : time < f.down ? 'start' : deal ? 'deal' : 'end';
    if (openingStill && time < 0 && !motion.matches) {
      // Align the original grid (63,582; 119.45px cells) with the
      // replay grid (60,55; 120px cells) before the first gesture.
      const scale = 119.45 / 120;
      paint(g, 0, time);
      g.save();
      g.globalAlpha = Math.min(1, -time / 450);
      g.drawImage(proof, 63 - 60 * scale, 582 - 55 * scale,
        canvas.width * scale, canvas.height * scale, 0, 0, canvas.width, canvas.height);
      g.restore();
      lastImage = null;
    } else {
      openingStill = false;
      const image = moving && !selected ? time : index + still;
      if (image !== lastImage) paint(g, index, time, selected);
      lastImage = image;
    }
    const menu = (selected && f.menu) || (!selected && next?.menu && time >= f.up + 100);
    let message = caption;
    if (menu) {
      message = selected
        ? 'Reopened Classic first'
        : 'Reopening Classic · ' + ((next.down - time) / 1000).toFixed(1) + 's';
    }
    if (note.textContent !== message) {
      note.textContent = message;
      note.classList.toggle('menu-event', !!menu);
    }
    if (lastIndex === index) return;
    lastIndex = index;
    const current = index + 1,
      tray = Math.floor(index / 3) + 1;
    slider.value = current;
    const desc = `Move ${current} of ${total}${f.menu ? ', reopened Classic first to protect the combo' : ''}${f.lines ? ', clears ' + f.lines + (f.lines === 1 ? ' line' : ' lines') : ''}`;
    slider.setAttribute('aria-valuetext', desc);
    readout.textContent = String(current).padStart(2, '0') + ' / ' + total;
    solveTray.hash = 'position/' + (show.offset + tray);
    solveTray.setAttribute('aria-label', `Step through tray ${tray} of ${total / 3} in the replay`);
  }

  function tick(now) {
    if (prevTick != null) time += (now - prevTick) * rate;
    prevTick = now;
    if (time >= end) {
      const next = shows[(shows.indexOf(show) + 1) % (shows.length - 1)];
      if (show.id !== 'replay' && !location.hash.match(/^#moment-/)) choose(next);
      else choose(show);
    }
    while (frames[index + 1]?.down <= time) index++;
    draw();
    raf = requestAnimationFrame(tick);
  }

  function sync() {
    cancelAnimationFrame(raf);
    prevTick = null;
    mirror(live && !home.hidden && !photo.open);
    if (live) return;
    const running = playing && !document.hidden && !home.hidden && !photo.open;
    root.classList.toggle('playing', running);
    play.setAttribute('aria-label', playing ? 'Pause replay' : 'Play replay');
    draw();
    if (running) raf = requestAnimationFrame(tick);
  }

  function seek(i) {
    playing = false;
    selected = true;
    index = (i + total) % total;
    time = frames[index].down;
    sync();
  }
  const freeze = document.querySelector('#sixLead .freeze');
  for (const button of freeze.querySelectorAll('button')) {
    button.onclick = () => seek(Number(button.dataset.move) - 1);
  }
  function source(id, fromScreen) {
    const wasLive = live;
    live = canMirror && id === 'live';
    const choice = shows.find((s) => s.id === id);
    if (choice && (choice !== show || wasLive || fromScreen)) {
      choose(choice);
      if (id === 'moment-double' && motion.matches) {
        index = 2;
        time = frames[index].down;
        selected = true;
      }
    }
    if (fromScreen) {
      // Explicit play always begins at the screen position and recorded speed.
      setSpeed(1);
      openingStill = proof.naturalWidth === 1080 && proof.naturalHeight === 2400;
      time = -850;
      playing = true;
    }
    if (!show) choose(shows[0]);
    if (wasLive && !live) lastImage = null;
    follow.setAttribute('aria-pressed', String(live));
    follow.textContent = live ? 'Replay' : 'Live';
    document.getElementById('datedLead').hidden = live;
    document.getElementById('phoneLead').hidden = !live;
    root.querySelector('.transport').hidden = live;
    root.querySelector('.mirrorRow').hidden = !live;
    root.classList.toggle('watching', live);
    sync();
    // Only swap out the static board after a successful synchronous paint.
    home.classList.add('replay-ready');
    freeze.hidden = false;
  }
  select.onchange = () => {
    location.hash = select.value;
  };
  follow.onclick = () => {
    location.hash = live ? 'home' : 'live';
  };
  choose(shows[0]);
  slider.oninput = () => seek(Number(slider.value) - 1);
  document.getElementById('prev').onclick = () => seek(index - 1);
  document.getElementById('step').onclick = () => seek(index + 1);
  play.onclick = () => {
    playing = !playing;
    selected = false;
    sync();
  };
  function setSpeed(speed) {
    rate = speed;
    slow.setAttribute('aria-pressed', String(rate === 0.2));
    slow.textContent = rate + '×';
    slow.title = rate === 1 ? 'Switch to slow motion (0.2×)' : 'Return to recorded speed (1×)';
  }
  slow.onclick = () => setSpeed(rate === 1 ? 0.2 : 1);
  motion.onchange = () => {
    if (motion.matches) {
      playing = false;
      sync();
    }
  };
  document.addEventListener('visibilitychange', sync);
  return { source, sync };
}

async function readData(name) {
  const response = await fetch('./data/' + name + '.json');
  if (!response.ok) throw Error('Failed to read ' + name);
  return response.json();
}

function setupTheme() {
  const root = document.documentElement;
  const button = document.getElementById('theme');
  const next = () => root.dataset.theme === 'light' ? 'dark' : 'light';
  function label() {
    button.title = `Switch to ${next()} mode`;
    button.setAttribute('aria-label', button.title);
  }
  label();
  button.onclick = () => {
    root.dataset.theme = next();
    label();
    try { localStorage.setItem('blockblast-theme', root.dataset.theme); } catch {}
  };
  let restore;
  window.addEventListener('beforeprint', () => {
    restore = root.dataset.theme;
    root.dataset.theme = 'light';
    window.dispatchEvent(new Event('resize'));
  });
  window.addEventListener('afterprint', () => {
    if (restore) root.dataset.theme = restore;
    restore = null;
  });
}

function fmtScoreB(b) {
  if (b >= 1000) return `${(b / 1000).toFixed(2)}T`;
  if (b >= 1) return `${b.toFixed(b >= 100 ? 0 : 1)}B`;
  if (b >= 0.001) return `${(b * 1000).toFixed(1)}M`;
  return `${Math.round(b * 1e9).toLocaleString()}`;
}

// Use the nearest logged sample for each milestone. Only the last value
// is the exact screenshot reading. The line between samples is visual.
function drawRise(games) {
  const pts = games.find(g => g.g === 51).pts;
  const start = pts[0][0];
  const end = pts.at(-1)[0];
  const peak = pts.at(-1)[1];
  const x = t => (t - start) / (end - start);
  const y = b => 224 - 208 * b / peak;
  const path = 'M' + pts.map(([t,b]) =>
    (600 * x(t)).toFixed(2) + ',' + y(b).toFixed(2)).join('L');
  document.getElementById('riseLine').setAttribute('d', path);
  document.getElementById('riseArea').setAttribute('d', path + 'L600,224Z');

  const seek = document.getElementById('riseSeek');
  const plot = seek.closest('.plot');
  const read = document.getElementById('riseRead');
  const note = document.getElementById('riseNote');
  const fmt = new Intl.DateTimeFormat('en-US', { timeZone:'America/New_York', month:'short', day:'numeric' });
  const closest = time => pts.reduce((a, p) => Math.abs(time - p[0]) < Math.abs(time - a[0]) ? p : a);
  const events = [...document.querySelectorAll('.axis button')].map(button => {
    const sample = closest(Date.parse(button.dataset.at) / 1000);
    const dot = document.createElement('span');
    dot.className = 'stop-dot';
    dot.style.left = x(sample[0]) * 100 + '%';
    dot.style.top = y(sample[1]) / 2.4 + '%';
    plot.insertBefore(dot, read.parentNode);
    button.style.setProperty('--at', dot.style.left);
    button.setAttribute('aria-controls', 'riseRead riseNote');
    button.addEventListener('click', () => select(sample));
    return {button, sample};
  });
  let current;
  function select(sample) {
    current = sample;
    const [t, b] = sample;
    plot.style.setProperty('--at', x(t) * 100 + '%');
    plot.style.setProperty('--score', y(b) / 2.4 + '%');
    seek.value = Math.round(x(t) * seek.max);
    const score = (t === end || t === start ? '' : '≈') + fmtScoreB(b);
    read.textContent = fmt.format(t * 1000) + ' · ' + score;
    const event = events.find(e => e.sample === sample);
    note.textContent = event ? event.button.dataset.note : 'Pick a date below for milestones.';
    for (const e of events) e.button.setAttribute('aria-pressed', String(e === event));
    seek.setAttribute('aria-valuetext', read.textContent + (event ? '. ' + note.textContent : ''));
  }
  seek.addEventListener('input', () => {
    const fraction = Number(seek.value) / seek.max;
    const hit = events.find(e => Math.abs(x(e.sample[0]) - fraction) * seek.clientWidth < 8);
    if (fraction === 0) select(pts[0]);
    else select(hit?.sample || closest(start + fraction * (end - start)));
  });
  // A one-pixel nudge can land on the same sparse sample indefinitely.
  seek.addEventListener('keydown', event => {
    const step = { ArrowLeft: -1, ArrowDown: -1, ArrowRight: 1, ArrowUp: 1 }[event.key];
    if (!step) return;
    event.preventDefault();
    const i = pts.indexOf(current);
    select(pts[Math.max(0, Math.min(pts.length - 1, i + step))]);
  });
  select(events.find(e => e.button.getAttribute('aria-pressed') === 'true')?.sample || pts.at(-1));
}

async function main() {
  setupTheme();
  if ('IntersectionObserver' in window) {
    const observer = new IntersectionObserver(([entry]) => {
      entry.target.classList.toggle('in-view', entry.isIntersecting);
    }, { threshold: 0.12 });
    observer.observe(document.querySelector('.relay-map'));
  }
  for (const button of document.querySelectorAll('[data-copy]')) {
    let reset;
    button.addEventListener('click', async () => {
      const source = document.getElementById(button.dataset.copy);
      try {
        await navigator.clipboard.writeText(source.textContent);
        button.textContent = 'Copied';
      } catch {
        const range = document.createRange();
        range.selectNodeContents(source);
        const selection = window.getSelection();
        selection.removeAllRanges();
        selection.addRange(range);
        button.textContent = 'Selected';
      }
      clearTimeout(reset);
      reset = setTimeout(() => { button.textContent = 'Copy'; }, 2200);
    });
  }
  // The optional solver preset already has a local fallback in initSolver.
  let game50;
  readData('game50').then(data => { game50 = data; }).catch(() => {});
  const [pieces, replay, moments] = await Promise.all(
    ['pieces', 'replay', 'moments'].map(readData),
  );
  const shapes = catalog(pieces.pieces);
  const snapshot = {
    id: 'replay',
    title: 'After the screenshot',
    caption: 'Dec 24 · 54 moves',
    trays: replay.slice(),
    offset: 0,
  };
  for (const moment of moments) {
    moment.offset = replay.length;
    replay.push(...moment.trays.map((tr, i) => ({ ...tr, highlight: moment.title + ' · Tray ' + (i + 1) })));
  }
  const player = mountReplay([...moments, snapshot], pieces.pieces);

  readData('games').then(data => {
    drawRise(data.games);
  }).catch(() => {
    document.querySelector('.rise').hidden = true;
  });
  let solver;
  function getSolver(trayIndex) {
    if (!solver) solver = initSolver(pieces.pieces, replay, game50, shapes, trayIndex);
    else if (trayIndex !== undefined) solver.loadGame51(trayIndex);
    return solver;
  }
  const pages = [...document.querySelectorAll('[data-page]')];
  function route(fromScreen = false) {
    let id = location.hash.slice(1);
    // Keep bookmarks from the previous site working.
    if (['report', 'story', 'game50', 'history', 'telemetry'].includes(id)) {
      id = 'home';
      history.replaceState(null, '', '#home');
    }
    const position = /^position(?:\/(\d+))?$/.exec(id);
    const trayIndex = Number(position?.[1] || 1) - 1;
    const name = position ? 'solver' : id === 'local-code' ? 'code' : id;
    const current = pages.find(p=>p.id===name) || pages[0];
    const keepPlayerInPlace = current.id === 'home' && !current.hidden &&
      (id === 'live' || id === 'replay' || id.startsWith('moment-') || (id === 'home' && document.activeElement?.id === 'follow'));
    for (const page of pages) page.hidden = page !== current;
    const activeNav = current.id === 'code' ? '#code' : '#home';
    document.querySelectorAll('.mast nav a').forEach(a=>{
      if (a.hash === activeNav) a.setAttribute('aria-current','page');
      else a.removeAttribute('aria-current');
    });
    player.source(id, fromScreen);
    const panel = document.getElementById('solver');
    panel.classList.toggle('from-replay', !!position);
    for (const el of panel.querySelectorAll('#solverBoard, #trayRow')) el.inert = !!position;
    if (position) getSolver(replay[trayIndex] ? trayIndex : 0);
    else if (name==='solver') getSolver();
    if (fromScreen) {
      document.getElementById('play').focus({ preventScroll: true });
      const reel = document.querySelector('.kinetic');
      const target = reel.offsetHeight <= innerHeight ? reel : reel.querySelector('canvas');
      target.scrollIntoView({ block: 'center', behavior: 'instant' });
      return;
    }
    if (current.hidden || keepPlayerInPlace) return;
    current.tabIndex = -1;
    current.focus({preventScroll:true});
    window.scrollTo(0, 0);
    if (id === 'score' || id === 'clear') openPhoto(id);
  }
  const photo = document.getElementById('photo');
  const zoom = document.getElementById('zoom');
  const watch = document.getElementById('watchAfter');
  watch.onclick = event => {
    if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    photo.close();
    if (location.hash !== '#replay') history.pushState(null, '', '#replay');
    route(true);
  };
  function openPhoto(id) {
    const isClear = id === 'clear';
    const source = document.getElementById('game51Proof');
    const full = zoom.querySelector('img');
    full.src = isClear ? photo.dataset.clearSrc : source.src;
    full.alt = isClear ? 'December 9 on the Pixel. A clear worth 935,378,282 points.' : source.alt;
    document.getElementById('photoDate').textContent = isClear ? 'Dec 9 · 935M clear' : 'Dec 24 · 3:26 AM ET';
    const save = document.getElementById('saveProof');
    save.href = full.src;
    save.download = isClear ? 'Game-51-Dec-9.png' : 'Game-51-Pixel.png';
    watch.hidden = isClear;
    photo.showModal();
    player.sync();
    photo.scrollTop = 0;
  }
  zoom.onclick = () => {
    zoom.setAttribute('aria-pressed', String(zoom.getAttribute('aria-pressed') !== 'true'));
    photo.scrollTop = 0;
  };
  document.getElementById('closePhoto').onclick = () => photo.close();
  photo.onclick = e => { if (e.target === photo) photo.close(); };
  photo.onclose = () => {
    zoom.setAttribute('aria-pressed', 'false');
    if (photo.open) return;
    if (['#score', '#clear'].includes(location.hash)) history.replaceState(null, '', '#home');
    player.sync();
  };
  // Keep the current view in place behind the photo.
  document.addEventListener('click', e => {
    const link = e.target.closest('a[href="#score"]');
    if (!link || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return;
    e.preventDefault();
    openPhoto(link.hash.slice(1));
  });
  window.addEventListener('hashchange', () => { photo.close(); route(); });
  route();
}

main().catch(err => {
  console.error(err);
  document.querySelector('.retry').hidden = false;
});
