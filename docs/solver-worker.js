// Web Worker running the compiled Game 51 C solver (WebAssembly).
import createModule from './wasm/blockblast.mjs';

const RECORD_LOOKAHEAD = {
  m: 12, k: 6, mix: 0.5, ds: 3, dealer: 1, exact: 1, xmix: 0.5,
  veto: 1, veto_hi9: 0.9, veto2: 1, veto2_depth: 6, veto2_s: 128,
  qf: 0.2, lastc: 1, gd: 1, qsmall: 1, hist: 1, fm: 1, veto_max: 1,
};

let M = null;
let pieces = [];
let idxOf = new Map();
let activeMode = null;
const weightCache = new Map();
let ptrs = null;

async function readWeights(response) {
  // Some static hosts set Content-Encoding: gzip and the browser has already decoded it.
  const bytes = new Uint8Array(await response.arrayBuffer());
  if (bytes[0] !== 0x1f || bytes[1] !== 0x8b) return bytes.buffer;
  const stream = new Blob([bytes]).stream().pipeThrough(new DecompressionStream('gzip'));
  return new Response(stream).arrayBuffer();
}

function setParam(name, val) {
  const s = M.stringToNewUTF8(name);
  M._bb_wasm_set_param(s, val);
  M._free(s);
}

async function ensureInit(reqId) {
  if (M) return;
  postMessage({ type: 'status', reqId, text: 'Initializing solver engine…' });
  const [mod, piecesRes] = await Promise.all([
    createModule(),
    fetch('./data/pieces.json').then((r) => r.json()),
  ]);
  M = mod;
  pieces = piecesRes.pieces.slice().sort((a, b) => a.id - b.id);
  const n = pieces.length;
  const flat = [];
  const counts = [];
  const freq = [];
  const cat = [];
  pieces.forEach((p, i) => {
    idxOf.set(p.id, i);
    const cells = [];
    p.shape.forEach((row, y) => {
      for (let x = 0; x < row.length; x++) {
        if (row[x] === '#') cells.push([x, y]);
      }
    });
    counts.push(cells.length);
    freq.push(p.seen);
    cat.push(p.id);
    for (const [x, y] of cells) flat.push(x, y);
  });

  const pFlat = M._malloc(flat.length * 4);
  const pCounts = M._malloc(n * 4);
  const pFreq = M._malloc(n * 8);
  const pCat = M._malloc(n * 4);
  M.HEAP32.set(flat, pFlat >> 2);
  M.HEAP32.set(counts, pCounts >> 2);
  M.HEAPF64.set(freq, pFreq >> 3);
  M.HEAP32.set(cat, pCat >> 2);
  const rc = M._bb_wasm_init(n, pFlat, pCounts, pFreq, pCat);
  M._free(pFlat);
  M._free(pCounts);
  M._free(pFreq);
  M._free(pCat);
  if (rc !== 0) throw new Error(`Engine init failed (${rc})`);

  ptrs = {
    st: M._malloc(11 * 4),
    idx: M._malloc(3 * 4),
    out: M._malloc(9 * 4),
    val: M._malloc(8),
    boards: M._malloc(6 * 4),
    states: M._malloc(33 * 4),
    veto: M._malloc(24 * 8),
  };
}

async function ensureMode(mode, reentry, reqId) {
  await ensureInit(reqId);
  const key = `${mode}:${reentry ? 1 : 0}`;
  if (!weightCache.has(mode)) {
    postMessage({ type: 'status', reqId, text: `Loading ${mode === 'hard' ? 'C2 hard-mode' : 'friendly'} weights (~1 MB)…` });
    const res = await fetch(`./data/${mode}.f32.gz`);
    if (!res.ok) throw new Error(`Could not load ${mode} weights (${res.status})`);
    const buf = await readWeights(res);
    weightCache.set(mode, new Float32Array(buf));
  }
  if (activeMode !== key) {
    const f32 = weightCache.get(mode);
    const ptr = M._malloc(f32.byteLength);
    M.HEAPF32.set(f32, ptr >> 2);
    M._bb_wasm_set_weights_f32(ptr, f32.length);
    M._free(ptr);
    const accepted = mode === 'hard' ? M._bb_wasm_r18_active() : M._bb_wasm_r15_active();
    if (!accepted) {
      activeMode = null;
      weightCache.delete(mode);
      throw new Error('Could not read the solver weights. Reload and try again.');
    }

    setParam('guard', reentry ? 5.0 : 1e9);
    for (const [k, v] of Object.entries(RECORD_LOOKAHEAD)) {
      setParam(`hl_${k}`, v);
    }
    setParam('hl', mode === 'hard' ? 1.0 : 0.0);
    activeMode = key;
  }
}

// The module, input buffers and weights are shared by all requests.
let queue = Promise.resolve();
self.onmessage = (ev) => { queue = queue.then(() => handle(ev)); };

async function handle(ev) {
  const msg = ev.data;
  try {
    if (msg.type === 'solve') {
      const { reqId, boardLo, boardHi, pieceIds, mode, combo, blanks, reentry } = msg;
      await ensureMode(mode, !!reentry, reqId);
      const n = pieceIds.length;
      if (n < 1 || n > 3) throw new Error('Select 1 to 3 pieces.');
      const sidx = pieceIds.map((id) => {
        const i = idxOf.get(id);
        if (i === undefined) throw new Error(`Unknown piece id ${id}`);
        return i;
      });
      while (sidx.length < 3) sidx.push(0);

      const st = [0, combo | 0, blanks | 0, 0, 0, 0, 0, 0, 0, 0, 1];
      M.HEAP32.set(st, ptrs.st >> 2);
      M.HEAP32.set(sidx, ptrs.idx >> 2);

      const t0 = performance.now();
      const placed = M._bb_wasm_solve(
        boardLo >>> 0, boardHi >>> 0,
        ptrs.st, ptrs.idx, n, 1,
        ptrs.out, ptrs.val, ptrs.boards, ptrs.states
      );
      const ms = performance.now() - t0;

      const moves = [];
      const boards = [];
      const combos = [];
      for (let d = 0; d < placed; d++) {
        const slot = M.HEAP32[(ptrs.out >> 2) + 3 * d];
        const x = M.HEAP32[(ptrs.out >> 2) + 3 * d + 1];
        const y = M.HEAP32[(ptrs.out >> 2) + 3 * d + 2];
        moves.push({ slot, piece: pieceIds[slot], x, y });
        const bLo = M.HEAPU32[(ptrs.boards >> 2) + 2 * d] >>> 0;
        const bHi = M.HEAPU32[(ptrs.boards >> 2) + 2 * d + 1] >>> 0;
        boards.push([bLo, bHi]);
        combos.push(M.HEAP32[(ptrs.states >> 2) + 11 * d + 1]);
      }

      const endBoard = boards.length ? boards[boards.length - 1] : [boardLo >>> 0, boardHi >>> 0];
      const weightBefore = M._bb_wasm_weight(boardLo >>> 0, boardHi >>> 0);
      const weightAfter = M._bb_wasm_weight(endBoard[0], endBoard[1]);
      const value = M.HEAPF64[ptrs.val >> 3];

      let veto = null;
      if (mode === 'hard') {
        M._bb_wasm_veto_last(ptrs.veto);
        const v = M.HEAPF64.subarray(ptrs.veto >> 3, (ptrs.veto >> 3) + 24);
        veto = {
          ran: v[0] > 0.5,
          candidates: Math.round(v[1]),
          riskPlanner: v[2],
          riskFinal: v[3],
          changed: v[4] > 0.5,
          minRisk: v[8],
          safeBoards: Math.round(v[9]),
          bandFinal: Math.round(v[11]),
          weightFinal: v[15],
        };
      }

      postMessage({
        type: 'result',
        reqId,
        mode,
        ms,
        placed,
        allPlaced: placed === n,
        moves,
        boards,
        combos,
        value,
        weightBefore,
        weightAfter,
        veto,
      });
    }
  } catch (err) {
    postMessage({ type: 'error', reqId: msg.reqId, message: err.message || String(err) });
  }
}
