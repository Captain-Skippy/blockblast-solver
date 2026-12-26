/*
 * blockblast.c — Block Blast exact tray solver, TD n-tuple board evaluator,
 * and late-game survival-veto lookahead engine.
 *
 * Board representation: 64-bit bitboard, bit (8 * row + col), row 0 at top.
 *
 * Two evaluation modes selected by weight vector length:
 *   1. Friendly mode (r15 n-tuple network): exact enumeration over every legal
 *      placement order and position of the 1-3 tray pieces, maximizing learned
 *      expected combo reward while keeping rows/columns in reserve.
 *   2. Hard mode (C2 n-tuple network + lookahead + 1-deal & 2-deal survival vetoes):
 *      models the hostile late-game dealer across low/mid/high board-weight bands
 *      and vetoes end boards that leave non-zero next-tray or two-tray death risk.
 *
 * Compiles natively with GCC/Clang (+ optional OpenMP) or to WebAssembly via Emscripten.
 * MIT License.
 */

#ifdef _OPENMP
#include <omp.h>
#define BB_OMP_ATOMIC _Pragma("omp atomic")
#define BB_OMP_CRITICAL_HLFM _Pragma("omp critical(hlfm)")
#else
static inline int omp_get_thread_num(void) { return 0; }
static inline int omp_in_parallel(void) { return 0; }
#define BB_OMP_ATOMIC
#define BB_OMP_CRITICAL_HLFM
#endif

#if defined(__EMSCRIPTEN__) || !defined(_OPENMP)
#define BB_TLS
#else
#define BB_TLS __thread
#endif

#define DEALER_CLEAR 1
#define DEALER_GUIDED 2
#define DEALER_QUICK 3

#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <math.h>

#define placeable r15_placeable
#define placeable_rec r15_placeable_rec

#ifndef R15_CORE_H
#define R15_CORE_H
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <math.h>
typedef uint64_t u64;
#define NSMAX 80
static int NSH;
static int SID[NSMAX], SNC[NSMAX], SW_[NSMAX], SH_[NSMAX];
static u64 SM[NSMAX], SPOS[NSMAX];
static double SF[NSMAX], SCUM[NSMAX];
static int NDRAW; static int DRAWIDX[NSMAX]; static double DRAWCUM[NSMAX];
static const u64 ROWM = 0xffULL, COLM = 0x0101010101010101ULL;

static int load_shapes(const char *path){
  FILE *f = fopen(path, "r"); if (!f) return -1;
  if (fscanf(f, "%d", &NSH) != 1) return -1;
  double tot = 0;
  for (int i = 0; i < NSH; i++){
    unsigned long long m; long cnt;
    if (fscanf(f, "%d %d %ld %llu %d %d", &SID[i], &SNC[i], &cnt, &m, &SW_[i], &SH_[i]) != 6) return -1;
    SM[i] = m; SF[i] = cnt; tot += cnt;
    u64 v = 0; for (int y = 0; y + SH_[i] <= 8; y++) for (int x = 0; x + SW_[i] <= 8; x++) v |= 1ULL << (8*y + x);
    SPOS[i] = v;
  }
  fclose(f);
  double c = 0; NDRAW = 0;
  for (int i = 0; i < NSH; i++){ SF[i] /= tot; c += SF[i]; SCUM[i] = c;
    if (SF[i] > 0){ DRAWIDX[NDRAW] = i; DRAWCUM[NDRAW] = c; NDRAW++; } }
  DRAWCUM[NDRAW-1] = 1.0;
  return 0;
}


static inline u64 fitset(u64 e, int s){
  u64 f = SPOS[s], m = SM[s];
  while (m){ int b = __builtin_ctzll(m); m &= m - 1; f &= e >> b; }
  return f;
}

static inline int full_lines(u64 b, u64 *rem){
  u64 r = 0; int n = 0;
  u64 h = b & (b >> 1); h &= h >> 2; h &= h >> 4;
  h &= COLM;
  while (h){ int y = __builtin_ctzll(h) >> 3; h &= h - 1; r |= ROWM << (8*y); n++; }
  u64 v = b & (b >> 8); v &= v >> 16; v &= v >> 32;
  v &= ROWM;
  while (v){ int x = __builtin_ctzll(v); v &= v - 1; r |= COLM << x; n++; }
  *rem = r; return n;
}


typedef struct {
  u64 board; long long score;
  int combo, blanks, R, remembered, pending, waiting, guard, storage, round;
} G;
static inline int Wn(int n){ return n == 0 ? 0 : n == 1 ? 1 : n*(n-1); }

static inline int advance(G *s, u64 pm, int cells, int remaining_after, long long *delta_out, int *added_out){
  u64 rem; u64 filled = s->board | pm;
  int lines = full_lines(filled, &rem);
  u64 after = filled & ~rem;
  int old = s->blanks;
  int b = lines ? 0 : old + 1;
  int C = s->combo;
  int thr = 3 + s->R;
  if (b >= thr) C = 0;
  if (lines) C += 1;
  int base = C;
  int memory = s->remembered, pending = s->pending, waiting = s->waiting, guard = s->guard;
  int pre = old;
  if (!pending && lines) guard = 0;
  int skip = 0;
  if (pending){
    waiting += 1;
    if (lines < 2 || memory < 3 || guard){
      if (waiting >= 1){
        pending = 0; memory = 0; waiting = 0;
        if (lines >= 2 && s->remembered >= 3 && guard) guard = 0;
      }
      skip = 1;
    } else {
      C = memory + 1; b = 0; pre = 0; memory = 0; guard = 1; C -= 1;
    }
  }
  if (!skip){
    if (base == 0 && memory != 0) pending = 1;
    else { pending = 0; if (lines) memory = base; }
  }
  if (pre < 3){ int add = lines - 1; if (add > 0) C += add; }
  long long sc = C ? C : 1;
  long long bonus = 10 * sc * Wn(lines);
  if (sc > 10) bonus *= 2; else if (sc > 5) bonus = (3*bonus + 1) / 2;
  long long delta = cells + bonus + ((after == 0 && s->round > 5) ? 300 : 0);
  if (added_out) *added_out = C - s->combo;
  s->board = after; s->combo = C; s->blanks = b;
  if (lines) s->R = remaining_after;
  s->remembered = memory; s->pending = pending; s->waiting = waiting; s->guard = guard; s->storage = 1;
  s->score += delta;
  if (delta_out) *delta_out = delta;
  return lines;
}

static inline void reopen(G *s){ s->blanks = 0; s->R = 0; s->remembered = 0; }


static inline u64 xs64(u64 *x){ *x ^= *x << 13; *x ^= *x >> 7; *x ^= *x << 17; return *x; }
static inline double urand(u64 *r){ return (xs64(r) >> 11) * (1.0/9007199254740992.0); }
static inline int draw_shape(u64 *r){
  double u = urand(r); int lo = 0, hi = NDRAW - 1;
  while (lo < hi){ int mid = (lo + hi) >> 1; if (u < DRAWCUM[mid]) hi = mid; else lo = mid + 1; }
  return DRAWIDX[lo];
}


static int placeable_rec(u64 board, const int *ids, int used, int n){
  if (used == (1 << n) - 1) return 1;
  for (int k = 0; k < n; k++){
    if (used & (1 << k)) continue;
    int dup = 0; for (int j = 0; j < k; j++) if (!(used & (1 << j)) && ids[j] == ids[k]){ dup = 1; break; }
    if (dup) continue;
    u64 f = fitset(~board, ids[k]);
    if (!f) continue;
    while (f){
      int b = __builtin_ctzll(f); f &= f - 1;
      u64 rem; u64 nb = board | (SM[ids[k]] << b);
      full_lines(nb, &rem); nb &= ~rem;
      if (placeable_rec(nb, ids, used | (1 << k), n)) return 1;
    }
  }
  return 0;
}
static inline int placeable(u64 board, const int *ids, int n){
  return placeable_rec(board, ids, 0, n);
}
#endif

#ifndef R15_NT_H
#define R15_NT_H
#include <stdint.h>
#include <string.h>
typedef uint64_t ntu64;
enum {
  NT_ROW = 0,
  NT_COL = NT_ROW + 8*256,
  NT_RP  = NT_COL + 8*256,
  NT_CP  = NT_RP + 65536,
  NT_SQ  = NT_CP + 65536,
  NT_X   = NT_SQ + 512,
  NT_F   = NT_X + 81,
  NT_B   = NT_F + 65,
  NT_FIT = NT_B + 18,
  NT_NL  = NT_FIT + 512,
  NT_N   = NT_NL + 64
};
#define NT_NFIT 9
static inline unsigned nt_colpat(ntu64 b, int x){ return (unsigned)((((b >> x) & 0x0101010101010101ULL) * 0x0102040810204080ULL) >> 56); }

static inline int nt_features(ntu64 b, int blanks, int R, const int *fitshape, int *idx){
  int n = 0; ntu64 e = ~b;
  unsigned rows[8], cols[8]; int er[8], ec[8];
  for (int y = 0; y < 8; y++){ rows[y] = (unsigned)(b >> (8*y)) & 0xff; er[y] = 8 - __builtin_popcount(rows[y]); idx[n++] = NT_ROW + 256*y + rows[y]; }
  for (int x = 0; x < 8; x++){ cols[x] = nt_colpat(b, x); ec[x] = 8 - __builtin_popcount(cols[x]); idx[n++] = NT_COL + 256*x + cols[x]; }
  for (int y = 0; y < 7; y++) idx[n++] = NT_RP + (rows[y] | rows[y+1] << 8);
  for (int x = 0; x < 7; x++) idx[n++] = NT_CP + (cols[x] | cols[x+1] << 8);
  for (int y = 0; y < 6; y++) for (int x = 0; x < 6; x++){
    unsigned p = ((rows[y] >> x) & 7) | (((rows[y+1] >> x) & 7) << 3) | (((rows[y+2] >> x) & 7) << 6);
    idx[n++] = NT_SQ + p; }

  for (int y = 0; y < 8; y++){ unsigned m = (~rows[y]) & 0xff; while (m){ int x = __builtin_ctz(m); m &= m - 1; idx[n++] = NT_X + 9*er[y] + ec[x]; } }
  int fill = 64 - __builtin_popcountll(e); idx[n++] = NT_F + fill;
  idx[n++] = NT_B + 3*(blanks > 5 ? 5 : blanks) + (R > 2 ? 2 : R);
  unsigned fm = 0; for (int k = 0; k < NT_NFIT; k++) if (fitshape[k] >= 0 && fitset(e, fitshape[k])) fm |= 1u << k;
  idx[n++] = NT_FIT + fm;
  int n1 = 0, n2 = 0; for (int k = 0; k < 8; k++){ n1 += (er[k] == 1) + (ec[k] == 1); n2 += (er[k] == 2) + (ec[k] == 2); }
  idx[n++] = NT_NL + 8*(n1 > 7 ? 7 : n1) + (n2 > 7 ? 7 : n2);
  return n;
}
static inline double nt_sum(const float *w, const int *idx, int n){ double v = 0; for (int i = 0; i < n; i++) v += w[idx[i]]; return v; }
#endif

#ifndef R15_PLAN_H
#define R15_PLAN_H
typedef struct { double alpha, beta, rho, D; int guard_c; } PParams;
typedef struct { u64 board; int blanks, R; float r; int resets; signed char mv[3][2]; int n; int lines, wsum; } PLeaf;
typedef struct { PLeaf *L; int nl, cap; int *slot; u64 *key; unsigned *gen; unsigned g; int hbits; int fi[300]; } PCtx;
static int FITSHAPE[NT_NFIT];
static void pctx_init(PCtx *c, int cap, int hbits){
  c->cap = cap; c->L = malloc(sizeof(PLeaf) * cap); c->hbits = hbits;
  c->slot = malloc(sizeof(int) << hbits); c->key = malloc(sizeof(u64) << hbits); c->gen = calloc(1u << hbits, sizeof(unsigned)); c->g = 0;
}
static void fitshape_init(void){

  static const u64 want[NT_NFIT] = {0x070707ULL, 0x0707ULL, 0x030303ULL, 0x1fULL, 0x0101010101ULL, 0x0fULL, 0x01010101ULL, 0x0303ULL, 0x040407ULL};
  for (int k = 0; k < NT_NFIT; k++){ FITSHAPE[k] = -1; for (int s = 0; s < NSH; s++) if (SM[s] == want[k]){ FITSHAPE[k] = s; break; } }
}
static inline void pleaf_put(PCtx *c, const G *t, float r, int resets, signed char mv[3][2], int n, int lines, int wsum){
  u64 k = t->board ^ ((u64)(t->blanks * 8 + t->R + 1) * 0x9E3779B97F4A7C15ULL);
  unsigned h = (unsigned)((k * 0xD6E8FEB86659FD93ULL) >> (64 - c->hbits)), mask = (1u << c->hbits) - 1;
  for (;;){
    if (c->gen[h] != c->g){
      if (c->nl >= c->cap) return;
      c->gen[h] = c->g; c->key[h] = k; c->slot[h] = c->nl;
      PLeaf *L = &c->L[c->nl++]; L->board = t->board; L->blanks = t->blanks; L->R = t->R; L->r = r; L->resets = resets;
      memcpy(L->mv, mv, 6); L->n = n; L->lines = lines; L->wsum = wsum; return;
    }
    if (c->key[h] == k){ PLeaf *L = &c->L[c->slot[h]];
      if (L->board == t->board && L->blanks == t->blanks && L->R == t->R){
        if (r > L->r){ L->r = r; L->resets = resets; memcpy(L->mv, mv, 6); L->lines = lines; L->wsum = wsum; } return; } }
    h = (h + 1) & mask;
  }
}
static void prec(PCtx *c, const PParams *P, G s, const int *ids, int n, int used, int depth, float r, int resets,
                 signed char mv[3][2], int lines, int wsum){
  if (depth == n){ pleaf_put(c, &s, r, resets, mv, n, lines, wsum); return; }
  if (depth >= 3) return;
  for (int k = 0; k < n; k++){
    if (used & (1 << k)) continue;
    int dup = 0; for (int j = 0; j < k; j++) if (!(used & (1 << j)) && ids[j] == ids[k]){ dup = 1; break; }
    if (dup) continue;
    int sh = ids[k]; u64 f = fitset(~s.board, sh);
    while (f){
      int b = __builtin_ctzll(f); f &= f - 1;
      u64 pm = SM[sh] << b, rem; G t = s; int res = 0;
      int nl = full_lines(t.board | pm, &rem);
      if (!nl && t.combo >= P->guard_c && t.blanks + 1 >= 3 + t.R){ reopen(&t); res = 1; }
      int before = t.combo;
      advance(&t, pm, SNC[sh], n - 1 - depth, NULL, NULL);
      float dr = (float)(P->alpha * (t.combo - before) + P->beta * Wn(nl) - P->rho * res);
      mv[depth][0] = k; mv[depth][1] = b;
      prec(c, P, t, ids, n, used | (1 << k), depth + 1, r + dr, resets + res, mv, lines + nl, wsum + Wn(nl));
    }
  }
}

static int plan_enum(PCtx *c, const PParams *P, const G *s, const int *ids, int n){
  c->nl = 0; c->g++; if (c->g == 0){ memset(c->gen, 0, sizeof(unsigned) << c->hbits); c->g = 1; }
  signed char mv[3][2] = {{0}};
  prec(c, P, *s, ids, n, 0, 0, 0.f, 0, mv, 0, 0);
  return c->nl;
}
static inline void leaf_value(PCtx *c, const float *wr, const float *wh, const PLeaf *L, double D, double *vr, double *vh){
  int nf = nt_features(L->board, L->blanks, L->R, FITSHAPE, c->fi);
  *vr = nt_sum(wr, c->fi, nf); *vh = nt_sum(wh, c->fi, nf);
}
#endif

static void r15_core_init(int n, const int *cells_xy, const int *ncells, const double *freq);
static int r15_load(const double *w, int n);
static int r18_load(const double *w, int n);
static int R18_ON;
static int r18_choose(G s, const int *ids, int n, u64 seed, int *out, double *outv);

#undef placeable
#undef placeable_rec



#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <math.h>

#define MAXS 80
typedef uint64_t u64;

static int NS;
static u64 SMASK[MAXS];
static int SCELLS[MAXS];
static u64 SVALID[MAXS];
static double FREQ[MAXS], CUM[MAXS];
static const u64 ROW0 = 0xffULL, COL0 = 0x0101010101010101ULL;

static void init_log(void);
int bb_init(int n, const int *cells_xy, const int *ncells, const double *freq){
  if (n > MAXS) return -1;
  init_log();
  r15_core_init(n, cells_xy, ncells, freq);
  NS = n; int k = 0; double tot = 0;
  for (int s = 0; s < n; s++){
    u64 m = 0; int w = 0, h = 0;
    for (int i = 0; i < ncells[s]; i++){
      int x = cells_xy[2*(k+i)], y = cells_xy[2*(k+i)+1];
      m |= 1ULL << (8*y + x); if (x+1 > w) w = x+1; if (y+1 > h) h = y+1;
    }
    k += ncells[s];
    SMASK[s] = m; SCELLS[s] = ncells[s];
    u64 v = 0;
    for (int y = 0; y + h <= 8; y++) for (int x = 0; x + w <= 8; x++) v |= 1ULL << (8*y+x);
    SVALID[s] = v; FREQ[s] = freq[s]; tot += freq[s];
  }
  double c = 0;
  for (int s = 0; s < n; s++){ FREQ[s] /= tot; c += FREQ[s]; CUM[s] = c; }
  return 0;
}

static inline u64 fits(u64 empty, int s){
  u64 f = SVALID[s], m = SMASK[s];
  while (m){ int b = __builtin_ctzll(m); m &= m-1; f &= empty >> b; }
  return f;
}

static inline u64 clear_lines(u64 b, int *nl){
  u64 rem = 0; int n = 0;
  for (int r = 0; r < 8; r++){ u64 L = ROW0 << (8*r); if ((b & L) == L){ rem |= L; n++; } }
  for (int c = 0; c < 8; c++){ u64 L = COL0 << c; if ((b & L) == L){ rem |= L; n++; } }
  *nl = n; return b & ~rem;
}

typedef struct {
  u64 board; long score;
  int combo, blanks, remembered, pending, waiting, guard, protect, rem_at_clear, slot, round;

  double reward; int lines_total, resets, clears; double lost;
} St;

static double HL_QF = 0.0; static int HL_LASTC = 0, HL_QF_N = 64;

static int HL_QSMALL = 0, HL_QSMALL_N = 8;

static int HL_HIST = 0, HL_HIST_N = 16;

#define BB18_FM 1
static int HL_FM = 0, HL_FM_SCALE = 0, HL_FMDIAG = 0, HL_FM_INJ = 0;

enum { FMC_V = 0, FMC_V2 = 1, FMC_GD = 2, FMC_HB = 3, FMC_Q = 4 };
enum { FMS_CALL, FMS_HDRAW, FMS_HFAIL, FMS_TDRAW, FMS_TFAIL, FMS_UNK };
enum { FMX_XCAP = 30, FMX_XCAPW, FMX_QCAP, FMX_QCAPW, FMX_Q23W, FMX_QREN, FMX_V2N, FMX_V2DEF, FMX_V2DEFMAX, FMX_V2UNK, FMX_V1UNK,
       FMX_DEC, FMX_HEXTRA, FMX_QEXTRA, FMX_N };
static double HL_FMS[FMX_N];
#define HL_FMON (HL_FMDIAG || HL_FM)
#define HL_FMADD(i, v) do { if (HL_FMON){ double fm_v_ = (v); BB_OMP_ATOMIC HL_FMS[i] += fm_v_; } } while (0)
#define HL_FMC(c, k, v) HL_FMADD(6 * (c) + (k), v)
int bb_hl_fm_stats(double *out, int reset){
  memcpy(out, HL_FMS, sizeof HL_FMS); if (reset) memset(HL_FMS, 0, sizeof HL_FMS); return FMX_N;
}

static inline int hl_fm_n(int base, double mult){
  if (!HL_FM_SCALE || !(mult > 1)) return base;
  double x = base * mult; return x > 512 ? 512 : (int)(x + 0.5);
}
static long HL_ST_IN[11]; static int HL_ST_OK = 0;

static double HL_CW = 0.0, HL_GD_QF = 0.2, HL_GD_HI9 = 0.7; static int HL_GD = 0;

static int HL_SG = 1; static long HL_SGSTAT[6]; static double HL_SGLAST[10];
void bb_hl_steer_stats(long *out, int reset){ memcpy(out, HL_SGSTAT, 3 * sizeof(long)); if (reset) memset(HL_SGSTAT, 0, sizeof HL_SGSTAT); }
void bb_hl_steer_stats6(long *out, int reset){ memcpy(out, HL_SGSTAT, sizeof HL_SGSTAT); if (reset) memset(HL_SGSTAT, 0, sizeof HL_SGSTAT); }
void bb_hl_steer_last(double *out){ memcpy(out, HL_SGLAST, sizeof HL_SGLAST); }

static int HL_SG_X13C = 0, HL_PIN_N = 0; static signed char HL_PIN_MV[3][2];
void bb_hl_sg_pin(const int *plan, int n){
  HL_PIN_N = n < 0 ? 0 : n > 3 ? 3 : n;
  for (int d = 0; d < HL_PIN_N; d++){ HL_PIN_MV[d][0] = (signed char)plan[3*d]; HL_PIN_MV[d][1] = (signed char)(plan[3*d+1] + 8 * plan[3*d+2]); }
}

static int COMBO_MULTIPLE = 0;

static int LOST_CAP = 400;
void bb_set_lost_cap(int c){ LOST_CAP = c; }

static int COMBO_TIME = 1;

static int PERFECT_PROTECT = 1;
void bb_set_perfect_protect(int on){ PERFECT_PROTECT = on; }
void bb_set_combo_time(int on){ COMBO_TIME = on; }
void bb_set_combo_multiple(int m){ COMBO_MULTIPLE = m; }
static inline St step(St s, u64 pm, int cells){
  int lines; u64 b = clear_lines(s.board | pm, &lines);
  St t = s; t.board = b;
  int old_blank = s.blanks;
  int blanks = lines ? 0 : old_blank + 1;
  int c = s.combo;
  if (blanks >= 3 + (COMBO_TIME ? s.rem_at_clear : 0) && !s.protect) c = 0;
  if (lines) c += 1;
  int base_c = c;
  int memory = s.remembered, pending = s.pending, waiting = s.waiting, guard = s.guard;
  int pre_blank = old_blank;
  if (!pending && lines) guard = 0;
  int skip_tail = 0;
  if (pending){
    waiting += 1;
    if (lines < 2 || memory < 3 || guard){
      if (waiting >= 1){ pending = 0; memory = 0; waiting = 0; if (guard) guard = 0; }
      skip_tail = 1;
    } else {
      c = memory + 1; blanks = 0; pre_blank = 0; memory = 0; guard = 1;
      c -= 1;
    }
  }
  if (!skip_tail){
    if (base_c == 0 && memory != 0) pending = 1;
    else { pending = 0; if (lines) memory = base_c; }
  }
  if (pre_blank < 3 && lines){ int add = (COMBO_MULTIPLE > 0 ? lines*COMBO_MULTIPLE : lines) - 1; if (add > 0) c += add; }
  long eff = c ? c : 1;
  long weight = lines == 1 ? 1 : (long)lines*(lines-1);
  long bonus = 10*eff*weight;
  if (eff > 10) bonus *= 2; else if (eff > 5) bonus = (3*bonus + 1)/2;
  long delta = cells + bonus + ((b == 0 && s.round > 5) ? 300 : 0);
  int protect = s.protect;
  if (lines && protect) protect = 0;
  if (b == 0 && PERFECT_PROTECT) protect = 1;
  int slot = (s.slot + 1) % 3;
  t.combo = c; t.blanks = blanks; t.remembered = memory; t.pending = pending;
  t.waiting = waiting; t.guard = guard; t.protect = protect;
  t.score = s.score + delta; t.slot = slot; t.round = s.round + (slot == 0);
  t.rem_at_clear = lines ? 2 - s.slot : s.rem_at_clear;
  if (lines){ t.reward += (double)weight; t.lines_total += lines; t.clears += 1; }
  if (s.combo > 0 && c == 0){ t.resets += 1; t.lost += s.combo < LOST_CAP ? s.combo : LOST_CAP; }
  return t;
}


void bb_step_export(u64 board, const long *in, u64 pm, int cells, u64 *board_out, long *out){
  St s; memset(&s, 0, sizeof s); s.board = board;
  s.score = in[0]; s.combo = in[1]; s.blanks = in[2]; s.remembered = in[3]; s.pending = in[4];
  s.waiting = in[5]; s.guard = in[6]; s.protect = in[7]; s.rem_at_clear = in[8]; s.slot = in[9]; s.round = in[10];
  St t = step(s, pm, cells);
  *board_out = t.board;
  out[0] = t.score; out[1] = t.combo; out[2] = t.blanks; out[3] = t.remembered; out[4] = t.pending;
  out[5] = t.waiting; out[6] = t.guard; out[7] = t.protect; out[8] = t.rem_at_clear; out[9] = t.slot; out[10] = t.round;
}


#define NW 16
static volatile unsigned WVER = 1;
static double W[NW] = {
    1.0,   -8.0,   -1.0,   -1.0,
    60.0,   8.0,   0.5,   0.2,
    50.0,   2.0,   -300.0,   1.0,
    -10.0,   2.0,   -40.0,   0.0 };
void bb_set_weights(const double *w, int n){ if (r18_load(w, n)) return; if (r15_load(w, n)) { R18_ON = 0; return; } R18_ON = 0; for (int i = 0; i < n && i < NW; i++) W[i] = w[i]; WVER++; }

static unsigned char POOL[MAXS];
void bb_set_pool(const int *flags, int n){ for (int i = 0; i < n && i < MAXS; i++) POOL[i] = flags[i] != 0; WVER++; }
int bb_nonfit(u64 board){ int k = 0; for (int s = 0; s < NS; s++) if (POOL[s] && !fits(~board, s)) k++; return k; }

static int CROWD_T = 24;
void bb_set_crowd_threshold(int t){ CROWD_T = t; WVER++; }
static double LOG1P[65];
static void init_log(void){ for (int i = 0; i <= 64; i++) LOG1P[i] = log1p((double)i); }

static double board_value(u64 board){
  u64 e = ~board;
  int empty = __builtin_popcountll(e);
  u64 adj = ((e & ~(COL0<<7)) << 1) | ((e & ~COL0) >> 1) | (e << 8) | (e >> 8);
  int iso = __builtin_popcountll(e & ~adj);
  u64 hb = board ^ (((board << 1) & ~COL0) | COL0);
  u64 vb = board ^ ((board << 8) | ROW0);
  int ht = __builtin_popcountll(hb) + __builtin_popcountll(~board & (COL0<<7));
  int vt = __builtin_popcountll(vb) + __builtin_popcountll(~board & (ROW0<<56));
  double anyfit = 0, logfit = 0, dead = 0;
  for (int s = 0; s < NS; s++){
    if (FREQ[s] <= 0) continue;
    int c = __builtin_popcountll(fits(e, s));
    if (c) anyfit += FREQ[s]; else dead += FREQ[s];
    logfit += FREQ[s] * LOG1P[c];
  }
  int near1 = 0, near2 = 0;
  for (int r = 0; r < 8; r++){ int k = __builtin_popcountll(e & (ROW0 << (8*r))); near1 += k==1; near2 += k==2; }
  for (int c = 0; c < 8; c++){ int k = __builtin_popcountll(e & (COL0 << c)); near1 += k==1; near2 += k==2; }
  double v = W[0]*empty + W[1]*iso + W[2]*ht + W[3]*vt + W[4]*anyfit + W[5]*logfit + W[6]*near1 + W[7]*near2 + W[14]*dead;
  if (W[15] != 0) v += W[15]*bb_nonfit(board);
  { int over = (64 - empty) - CROWD_T; if (over > 0) v += W[13] * over * over; }
  return v;
}


#define CBITS 16
static BB_TLS u64 *ck; static BB_TLS double *cv; static BB_TLS unsigned *cg;
static inline double cached_board_value(u64 b){
  if (!ck){ ck = malloc(sizeof(u64)<<CBITS); cv = malloc(sizeof(double)<<CBITS); cg = calloc(1u<<CBITS, sizeof(unsigned)); }
  unsigned i = (unsigned)((b * 0x9E3779B97F4A7C15ULL) >> (64-CBITS));
  if (cg[i] == WVER && ck[i] == b) return cv[i];
  cg[i] = WVER; ck[i] = b; return cv[i] = board_value(b);
}
static inline void cache_new_generation(void){}

static inline double evaluate(St s){
  double v = cached_board_value(s.board);
  v += W[8] * (s.combo > 0) + W[9]*s.reward + W[10]*s.resets + W[11]*s.lines_total + W[12]*s.lost;
  return v;
}


typedef struct { St st; signed char mv[3][3]; int n; double v; } Leaf;

typedef struct { Leaf best; int found; Leaf *all; int nall, cap; } Enum;

static void rec(Enum *E, St s, const int *ids, int used, int n, Leaf *cur, int depth){
  if (depth == n){
    cur->st = s; cur->n = n; cur->v = evaluate(s);
    if (E->all){ if (E->nall < E->cap) E->all[E->nall++] = *cur; }
    else if (!E->found || cur->v > E->best.v){ E->best = *cur; E->found = 1; }
    return;
  }
  if (depth >= 3) return;
  for (int k = 0; k < n; k++){
    if (used & (1<<k)) continue;
    int dup = 0; for (int j = 0; j < k; j++) if (!(used & (1<<j)) && ids[j] == ids[k]) { dup = 1; break; }
    if (dup) continue;
    int sh = ids[k]; u64 f = fits(~s.board, sh);
    while (f){
      int b = __builtin_ctzll(f); f &= f-1;
      St t = step(s, SMASK[sh] << b, SCELLS[sh]);
      cur->mv[depth][0] = k; cur->mv[depth][1] = b & 7; cur->mv[depth][2] = b >> 3;
      rec(E, t, ids, used | (1<<k), n, cur, depth+1);
    }
  }
}

static inline St fresh_search(St s){ s.reward = 0; s.lines_total = 0; s.resets = 0; s.clears = 0; s.lost = 0; return s; }

static int best_tray(St s, const int *ids, int n, Leaf *out){
  Enum E; memset(&E, 0, sizeof E);
  Leaf cur; memset(&cur, 0, sizeof cur);
  cache_new_generation();
  rec(&E, fresh_search(s), ids, 0, n, &cur, 0);
  if (E.found) *out = E.best;
  return E.found;
}

static int LOOK_BEAM = 6;
void bb_set_look_beam(int b){ LOOK_BEAM = b; }
typedef struct { St st; int used; double v; } Node;
static int beam_tray(St s, const int *ids, int n, int B, Leaf *out){
  Node fr[16], cand[16*3*64]; int nf = 1, nc;
  if (B > 16) B = 16;
  fr[0].st = fresh_search(s); fr[0].used = 0; fr[0].v = 0;
  for (int depth = 0; depth < n; depth++){
    nc = 0;
    for (int a = 0; a < nf; a++){
      for (int k = 0; k < n; k++){
        if (fr[a].used & (1<<k)) continue;
        int dup = 0; for (int j = 0; j < k; j++) if (!(fr[a].used & (1<<j)) && ids[j] == ids[k]) { dup = 1; break; }
        if (dup) continue;
        int sh = ids[k]; u64 f = fits(~fr[a].st.board, sh);
        while (f){
          int b = __builtin_ctzll(f); f &= f-1;
          St t = step(fr[a].st, SMASK[sh] << b, SCELLS[sh]);
          cand[nc].st = t; cand[nc].used = fr[a].used | (1<<k); cand[nc].v = evaluate(t); nc++;
        }
      }
    }
    if (!nc) return 0;
    int keep = nc < B ? nc : B;
    for (int i = 0; i < keep; i++){
      int bi = i; for (int j = i+1; j < nc; j++) if (cand[j].v > cand[bi].v) bi = j;
      Node t = cand[i]; cand[i] = cand[bi]; cand[bi] = t; fr[i] = cand[i];
    }
    nf = keep;
  }
  out->st = fr[0].st; out->v = fr[0].v; out->n = n;
  return 1;
}

static inline u64 xs(u64 *x){ *x ^= *x << 13; *x ^= *x >> 7; *x ^= *x << 17; return *x; }
static inline int draw(u64 *rng){
  double u = (xs(rng) >> 11) * (1.0/9007199254740992.0);
  for (int s = 0; s < NS; s++) if (u < CUM[s]) return s;
  return NS-1;
}


#define LCAP 400000
static BB_TLS Leaf *LB;

static int cmp_leaf(const void *a, const void *b){ double x = ((const Leaf*)a)->v, y = ((const Leaf*)b)->v; return (x < y) - (x > y); }

static int choose_state(St s, const int *ids, int n, int K, int M, double lambda, double death_value, u64 seed, Leaf *res, double *outv){
  if (!LB) LB = malloc(sizeof(Leaf)*LCAP);
  Enum E; memset(&E, 0, sizeof E); E.all = LB; E.cap = LCAP;
  Leaf cur; memset(&cur, 0, sizeof cur);
  cache_new_generation();
  rec(&E, fresh_search(s), ids, 0, n, &cur, 0);
  int nl = E.nall;
  if (nl == 0) return 0;

  qsort(LB, nl, sizeof(Leaf), cmp_leaf);
  int uniq = 0;
  for (int i = 0; i < nl && uniq < K; i++){
    int d = 0;
    for (int j = 0; j < uniq; j++){
      St *a = &LB[j].st, *b = &LB[i].st;
      if (a->board == b->board && a->combo == b->combo && a->blanks == b->blanks && a->rem_at_clear == b->rem_at_clear && a->pending == b->pending){ d = 1; break; }
    }
    if (!d) LB[uniq++] = LB[i];
  }
  int besti = 0; double bestv = LB[0].v;
  if (M > 0 && uniq > 1){
    int trays[M][3]; u64 r = seed | 1;
    for (int m = 0; m < M; m++) for (int j = 0; j < 3; j++) trays[m][j] = draw(&r);
    bestv = -1e300;
    double vals[uniq]; Leaf *lb = LB;

    #pragma omp parallel for schedule(dynamic) if(!omp_in_parallel())
    for (int i = 0; i < uniq; i++){
      double acc = 0;
      for (int m = 0; m < M; m++){
        Leaf L2;
        int ok = LOOK_BEAM ? beam_tray(lb[i].st, trays[m], 3, LOOK_BEAM, &L2) : best_tray(lb[i].st, trays[m], 3, &L2);
        if (ok) acc += L2.v; else acc += death_value;
      }
      vals[i] = lambda*lb[i].v + acc / M;
    }
    for (int i = 0; i < uniq; i++) if (vals[i] > bestv){ bestv = vals[i]; besti = i; }
  }
  *res = LB[besti]; if (outv) *outv = bestv;
  return res->n;
}

static int bb9_choose(u64 board, const long *state, const int *ids, int n, int K, int M,
              double lambda, double death_value, u64 seed, int *out, double *outv){
  St s; memset(&s, 0, sizeof s); s.board = board;
  s.score = state[0]; s.combo = state[1]; s.blanks = state[2]; s.remembered = state[3]; s.pending = state[4];
  s.waiting = state[5]; s.guard = state[6]; s.protect = state[7]; s.rem_at_clear = state[8]; s.slot = state[9]; s.round = state[10];
  Leaf L; int placed = choose_state(s, ids, n, K, M, lambda, death_value, seed, &L, outv);
  for (int d = 0; d < 3; d++) for (int j = 0; j < 3; j++) out[3*d+j] = d < placed ? L.mv[d][j] : -1;
  return placed;
}

static double HELP_P = 0.0; static int HELP_TRIES = 3;
static double DEATH_P[4] = {0, 0, 0, 0};
void bb_set_death_p(double a, double b, double c, double d){ DEATH_P[0]=a; DEATH_P[1]=b; DEATH_P[2]=c; DEATH_P[3]=d; }
void bb_set_help(double p, int tries){ HELP_P = p; HELP_TRIES = tries; }
static int placeable(St s, const int *ids){ Leaf L; return best_tray(s, ids, 3, &L); }


long bb_sim(u64 seed, int cap, int K, int M, double lambda, double death_value, int *moves_out, int *maxcombo_out, int *resets_out){
  St s; memset(&s, 0, sizeof s); s.round = 1;
  u64 r = seed * 2654435761ULL + 88172645463325252ULL; int moves = 0, maxc = 0, resets = 0;
  while (moves < cap){
    int ids[3]; for (int j = 0; j < 3; j++) ids[j] = draw(&r);
    if (HELP_P > 0 && (xs(&r) >> 11) * (1.0/9007199254740992.0) < HELP_P)
      for (int t = 0; t < HELP_TRIES && !placeable(s, ids); t++) for (int j = 0; j < 3; j++) ids[j] = draw(&r);
    { int f = __builtin_popcountll(s.board); int band = f < 24 ? 0 : f < 32 ? 1 : f < 40 ? 2 : 3;
      if ((xs(&r) >> 11) * (1.0/9007199254740992.0) < DEATH_P[band]) break; }
    Leaf L; int n;
    if (M == 0){ n = best_tray(s, ids, 3, &L) ? 3 : 0; }
    else n = choose_state(s, ids, 3, K, M, lambda, death_value, xs(&r), &L, NULL);
    if (n < 3) break;
    for (int d = 0; d < 3; d++){
      int sh = ids[(int)L.mv[d][0]]; u64 pm = SMASK[sh] << (8*L.mv[d][2] + L.mv[d][1]);
      if (pm & s.board) return -1;
      int before = s.combo;
      s = step(s, pm, SCELLS[sh]); moves++;
      if (before > 0 && s.combo == 0) resets++;
      if (s.combo > maxc) maxc = s.combo;
    }
  }
  *moves_out = moves; if (maxcombo_out) *maxcombo_out = maxc; if (resets_out) *resets_out = resets;
  return s.score;
}

void bb_sim_batch(int ngames, u64 seed0, int cap, int K, int M, double lambda, double death_value,
                  long *scores, int *moves, int *maxc, int *resets){
  #pragma omp parallel for schedule(dynamic)
  for (int g = 0; g < ngames; g++) scores[g] = bb_sim(seed0 + 7919ULL*g, cap, K, M, lambda, death_value, &moves[g], &maxc[g], &resets[g]);
}

static int rc_construct(u64 board, u64 *rng, int *tray){
  int nf[MAXS], f[MAXS], nn = 0, nfit = 0;
  for (int s = 0; s < NS; s++){ if (!POOL[s]) continue; if (fits(~board, s)) f[nfit++] = s; else nf[nn++] = s; }
  if (!nn || nfit < 1) return 0;
  for (int i = nn-1; i > 0; i--){ int j = xs(rng) % (i+1); int t = nf[i]; nf[i] = nf[j]; nf[j] = t; }
  for (int i = nfit-1; i > 0; i--){ int j = xs(rng) % (i+1); int t = f[i]; f[i] = f[j]; f[j] = t; }
  St s; memset(&s, 0, sizeof s); s.board = board; s.round = 10;
  for (int a = 0; a < nn; a++) for (int i = 0; i < nfit; i++) for (int j = i+1; j < nfit; j++){
    int ids[3] = {f[i], f[j], nf[a]}; Leaf L;
    if (!best_tray(s, ids, 3, &L)){ tray[0] = ids[0]; tray[1] = ids[1]; tray[2] = ids[2]; return 1; }
  }
  return 0;
}

long bb_sim2(u64 seed, int cap, int deadline_move, int switch_move, const double *w1, const double *w2,
             int K, int M, double lambda, double death_value, int *moves_out, int *post_out, int *starved_out){
  St s; memset(&s, 0, sizeof s); s.round = 1;
  u64 r = seed * 2654435761ULL + 88172645463325252ULL; int moves = 0, starved = 0, phase = 1;
  bb_set_weights(w1, NW);
  while (moves < cap){
    if (phase == 1 && moves >= switch_move){ bb_set_weights(w2, NW); phase = 2; }
    int ids[3];
    if (moves >= deadline_move){
      if (rc_construct(s.board, &r, ids)){ break; }
      starved++;
      for (int j = 0; j < 3; j++) ids[j] = draw(&r);
      for (int t = 0; t < 50 && !placeable(s, ids); t++) for (int j = 0; j < 3; j++) ids[j] = draw(&r);
    } else {
      for (int j = 0; j < 3; j++) ids[j] = draw(&r);
      if (HELP_P > 0 && (xs(&r) >> 11) * (1.0/9007199254740992.0) < HELP_P)
        for (int t = 0; t < HELP_TRIES && !placeable(s, ids); t++) for (int j = 0; j < 3; j++) ids[j] = draw(&r);
    }
    Leaf L; int n;
    if (M == 0) n = best_tray(s, ids, 3, &L) ? 3 : 0;
    else n = choose_state(s, ids, 3, K, M, lambda, death_value, xs(&r), &L, NULL);
    if (n < 3) break;
    for (int d = 0; d < 3; d++){
      int sh = ids[(int)L.mv[d][0]]; u64 pm = SMASK[sh] << (8*L.mv[d][2] + L.mv[d][1]);
      s = step(s, pm, SCELLS[sh]); moves++;
    }
  }
  *moves_out = moves; *post_out = moves > deadline_move ? moves - deadline_move : 0; *starved_out = starved;
  return s.score;
}

#define placeable r15_placeable

static float *R15_WR, *R15_WH; static int R15_ON = 0;
static PParams R15_P = {0.54, 0.44, 6.6, 6.0, 5};
static int R15_LAK = 0, R15_LAM = 0; static double R15_GAMMA = 0.99, R15_HS = 5.2;
static BB_TLS PCtx *R15_C, *R15_C2[64];
static void r15_core_init(int n, const int *cells_xy, const int *ncells, const double *freq){
  NSH = n; int k = 0; double tot = 0;
  for (int s = 0; s < n; s++){
    u64 m = 0; int w = 0, h = 0;
    for (int i = 0; i < ncells[s]; i++){ int x = cells_xy[2*(k+i)], y = cells_xy[2*(k+i)+1]; m |= 1ULL << (8*y + x); if (x+1 > w) w = x+1; if (y+1 > h) h = y+1; }
    k += ncells[s]; SM[s] = m; SNC[s] = ncells[s]; SW_[s] = w; SH_[s] = h; SID[s] = s; SF[s] = freq[s]; tot += freq[s];
    u64 v = 0; for (int y = 0; y + h <= 8; y++) for (int x = 0; x + w <= 8; x++) v |= 1ULL << (8*y + x);
    SPOS[s] = v;
  }
  double c = 0; NDRAW = 0;
  for (int s = 0; s < n; s++){ SF[s] /= tot; c += SF[s]; SCUM[s] = c; if (SF[s] > 0){ DRAWIDX[NDRAW] = s; DRAWCUM[NDRAW] = c; NDRAW++; } }
  if (NDRAW) DRAWCUM[NDRAW-1] = 1.0;
  fitshape_init();
}
#define R15_HDR 34
static int r15_load(const double *w, int n){
  if (n < R15_HDR || (int)w[16] != 15015) return 0;
  if ((int)w[17] != NT_N || n != R15_HDR + 2*NT_N) return -1;
  if (!R15_WR){ R15_WR = malloc(sizeof(float)*NT_N); R15_WH = malloc(sizeof(float)*NT_N); }
  R15_P.alpha = w[18]; R15_P.beta = w[19]; R15_P.rho = w[20]; R15_P.D = w[21]; R15_P.guard_c = (int)w[22];
  R15_LAK = (int)w[23]; R15_LAM = (int)w[24]; R15_GAMMA = w[25]; R15_HS = w[26];
  for (int i = 0; i < NT_N; i++){ R15_WR[i] = (float)w[R15_HDR+i]; R15_WH[i] = (float)w[R15_HDR+NT_N+i]; }
  R15_ON = 1; return 1;
}
static void r18_param(const char *name, double v);
void bb_set_param(const char *name, double v){
  r18_param(name, v);
  if (!strcmp(name, "D")) R15_P.D = v; else if (!strcmp(name, "alpha")) R15_P.alpha = v;
  else if (!strcmp(name, "beta")) R15_P.beta = v; else if (!strcmp(name, "rho")) R15_P.rho = v;
  else if (!strcmp(name, "lak")) R15_LAK = (int)v; else if (!strcmp(name, "lam")) R15_LAM = (int)v;
  else if (!strcmp(name, "r15")) R15_ON = R15_WR && v != 0;
  else if (!strcmp(name, "guard")) R15_P.guard_c = (int)v;
}
int bb_r15_active(void){ return R15_ON; }
static inline double r15_q(PCtx *c, const PLeaf *L){
  double vr, vh; leaf_value(c, R15_WR, R15_WH, L, R15_P.D, &vr, &vh);
  return L->r + vr - R15_P.D * vh;
}

static G r15_replay(G s, const int *ids, const PLeaf *L){
  for (int d = 0; d < L->n; d++){
    int sh = ids[(int)L->mv[d][0]]; u64 pm = SM[sh] << L->mv[d][1], rem;
    int nl = full_lines(s.board | pm, &rem);
    if (!nl && s.combo >= R15_P.guard_c && s.blanks + 1 >= 3 + s.R) reopen(&s);
    advance(&s, pm, SNC[sh], L->n - 1 - d, NULL, NULL);
  }
  return s;
}
typedef struct { int i; double q; } R15Cand;
static int r15_cmp(const void *a, const void *b){ double x = ((const R15Cand*)a)->q, y = ((const R15Cand*)b)->q; return (x < y) - (x > y); }
static int r15_choose(G s, const int *ids, int n, u64 seed, int *out, double *outv){
  if (!R15_C){ R15_C = malloc(sizeof(PCtx)); pctx_init(R15_C, 600000, 20); }
  PCtx *c = R15_C;
  int nl = plan_enum(c, &R15_P, &s, ids, n);
  if (nl == 0) return 0;
  R15Cand *cand = malloc(sizeof(R15Cand) * nl);
  for (int i = 0; i < nl; i++){ cand[i].i = i; cand[i].q = r15_q(c, &c->L[i]); }
  int best = 0; for (int i = 1; i < nl; i++) if (cand[i].q > cand[best].q) best = i;
  double bestv = cand[best].q; int bi = cand[best].i;
  if (R15_LAK > 1 && R15_LAM > 0 && nl > 1){
    qsort(cand, nl, sizeof(R15Cand), r15_cmp);
    int K = nl < R15_LAK ? nl : R15_LAK, M = R15_LAM > 64 ? 64 : R15_LAM; if (K > 64) K = 64;
    int trays[64][3]; u64 r = seed * 0x9E3779B97F4A7C15ULL + 1; for (int i = 0; i < 4; i++) xs64(&r);
    for (int m = 0; m < M; m++) for (int j = 0; j < 3; j++) trays[m][j] = draw_shape(&r);
    double *val = calloc(K * M, sizeof(double)); signed char *okm = calloc(K * M, 1);
    G st[64]; for (int k = 0; k < K; k++) st[k] = r15_replay(s, ids, &c->L[cand[k].i]);
    #pragma omp parallel for schedule(dynamic) collapse(2)
    for (int k = 0; k < K; k++) for (int m = 0; m < M; m++){
      int tn = omp_get_thread_num() & 63;
      if (!R15_C2[tn]){ R15_C2[tn] = malloc(sizeof(PCtx)); pctx_init(R15_C2[tn], 300000, 19); }
      PCtx *c2 = R15_C2[tn];
      int n2 = plan_enum(c2, &R15_P, &st[k], trays[m], 3);
      double b = -1e300; for (int i = 0; i < n2; i++){ double q = r15_q(c2, &c2->L[i]); if (q > b) b = q; }
      if (n2){ val[k*M+m] = b; okm[k*M+m] = 1; }
    }
    double bq = -1e300; int bk = 0;
    for (int k = 0; k < K; k++){
      double acc = 0; int ok = 0;
      for (int m = 0; m < M; m++) if (okm[k*M+m]){ acc += val[k*M+m]; ok++; }
      double frac_dead = (double)(M - ok) / M;
      double q = c->L[cand[k].i].r + (ok ? R15_GAMMA * acc / ok : -1e6) - R15_P.D * R15_HS * frac_dead;
      if (q > bq){ bq = q; bk = k; }
    }
    bi = cand[bk].i; bestv = bq; free(val); free(okm);
  }
  free(cand);
  PLeaf *L = &c->L[bi];
  for (int d = 0; d < 3; d++){
    if (d < L->n){ out[3*d] = L->mv[d][0]; out[3*d+1] = L->mv[d][1] & 7; out[3*d+2] = L->mv[d][1] >> 3; }
    else out[3*d] = out[3*d+1] = out[3*d+2] = -1;
  }
  if (outv) *outv = bestv;
  return L->n;
}
int bb_choose(u64 board, const long *state, const int *ids, int n, int K, int M,
              double lambda, double death_value, u64 seed, int *out, double *outv){
  if (!R15_ON && !R18_ON) return bb9_choose(board, state, ids, n, K, M, lambda, death_value, seed, out, outv);
  if (HL_LASTC || HL_GD){ memcpy(HL_ST_IN, state, sizeof HL_ST_IN); HL_ST_OK = 1; }
  G s; memset(&s, 0, sizeof s); s.board = board;
  s.score = state[0]; s.combo = (int)state[1]; s.blanks = (int)state[2]; s.remembered = (int)state[3]; s.pending = (int)state[4];
  s.waiting = (int)state[5]; s.guard = (int)state[6]; s.R = (int)state[8]; s.round = (int)state[10]; s.storage = 1;
  if (R18_ON) return r18_choose(s, ids, n, seed, out, outv);
  return r15_choose(s, ids, n, seed, out, outv);
}

void bb_set_bay(double v){ (void)v; }
void bb_set_r13_reset_cost(double v){ (void)v; }

#undef placeable

#define placeable r15_placeable

#ifndef R18_D18_H
#define R18_D18_H
#define D18_NB 5
static inline int d18_band(int fill){ return fill < 14 ? 0 : fill < 20 ? 1 : fill < 25 ? 2 : fill < 30 ? 3 : 4; }
enum { P_NF13, P_NFLONG, P_NFOTH, P_C1, P_C2, P_C3, P_AREA, P_SCARCE, T_NCLR0, T_DUP, T_ANY2, T_NFNC, T_NF2, NPB };
#define D18_ID 0
#define D18_UNS NSMAX
#define D18_BAND (NSMAX + 1)
#define D18_DIM (D18_BAND + D18_NB*NPB)
typedef struct { double th[D18_DIM]; double q[NSMAX]; } D18;
typedef struct { int ml[NSMAX]; float sc[NSMAX]; int band; u64 board; int cls[NSMAX]; } D18B;
static int D18_CLS[NSMAX];
static void d18_init_cls(void){
  for (int s = 0; s < NSH; s++){ D18_CLS[s] = SM[s] == 0x070707ULL ? 1 : (SM[s] == 0x1fULL || SM[s] == 0x0101010101ULL) ? 2 : 0; }
}
static void d18_board(u64 board, D18B *bi){
  bi->board = board; bi->band = d18_band(__builtin_popcountll(board));
  for (int s = 0; s < NSH; s++){
    u64 f = fitset(~board, s); int best = -1, n = 0;
    while (f){ int b = __builtin_ctzll(f); f &= f - 1; n++; u64 rem; int k = full_lines(board | (SM[s] << b), &rem); if (k > best) best = k; }
    bi->ml[s] = best; bi->sc[s] = n == 0 ? 0 : n <= 2 ? 1 : n <= 5 ? 0.5f : 0;
  }
}
static inline double d18_piece(const D18 *D, const D18B *bi, int s){
  const double *t = D->th + D18_BAND + bi->band*NPB; int m = bi->ml[s];
  double e = D->th[D18_ID + s] + t[P_AREA]*SNC[s]/10.0;
  if (m < 0) e += D18_CLS[s] == 1 ? t[P_NF13] : D18_CLS[s] == 2 ? t[P_NFLONG] : t[P_NFOTH];
  else e += t[P_C1]*(m >= 1) + t[P_C2]*(m >= 2) + t[P_C3]*(m >= 3) + t[P_SCARCE]*bi->sc[s];
  return e;
}

static inline double d18_tray(const D18 *D, const D18B *bi, const int *t, int need_solv, int *uns){
  const double *th = D->th + D18_BAND + bi->band*NPB;
  int nf = 0, c1 = 0, c2 = 0;
  for (int j = 0; j < 3; j++){ int m = bi->ml[t[j]]; nf += m < 0; c1 += m >= 1; c2 += m >= 2; }
  int dup = (t[0]==t[1]) + (t[0]==t[2]) + (t[1]==t[2]);
  double e = th[T_NCLR0]*(c1 == 0) + th[T_DUP]*dup + th[T_ANY2]*(c2 > 0) + th[T_NFNC]*(nf > 0 && c1 == 0) + th[T_NF2]*(nf >= 2);
  int u = 0; if (need_solv){ u = nf == 3 ? 1 : !placeable(bi->board, t, 3); e += D->th[D18_UNS]*u; }
  if (uns) *uns = u; return e;
}

static int d18_phi(const D18B *bi, const int *t, int *fi, double *fv, int *uns_out){
  int k = 0; for (int j = 0; j < 3; j++){ fi[k] = D18_ID + t[j]; fv[k] = 1; k++; }
  int base = D18_BAND + bi->band*NPB; double v[NPB] = {0};
  int nf = 0, c1 = 0, c2 = 0;
  for (int j = 0; j < 3; j++){ int s = t[j], m = bi->ml[s]; v[P_AREA] += SNC[s]/10.0;
    if (m < 0){ nf++; v[D18_CLS[s] == 1 ? P_NF13 : D18_CLS[s] == 2 ? P_NFLONG : P_NFOTH] += 1; }
    else { v[P_C1] += m >= 1; v[P_C2] += m >= 2; v[P_C3] += m >= 3; v[P_SCARCE] += bi->sc[s]; c1 += m >= 1; c2 += m >= 2; } }
  int dup = (t[0]==t[1]) + (t[0]==t[2]) + (t[1]==t[2]);
  v[T_NCLR0] = c1 == 0; v[T_DUP] = dup; v[T_ANY2] = c2 > 0; v[T_NFNC] = nf > 0 && c1 == 0; v[T_NF2] = nf >= 2;
  for (int f = 0; f < NPB; f++) if (v[f] != 0){ fi[k] = base + f; fv[k] = v[f]; k++; }
  int u = nf == 3 ? 1 : !placeable(bi->board, t, 3); if (u){ fi[k] = D18_UNS; fv[k] = 1; k++; }
  if (uns_out) *uns_out = u; return k;
}
static int d18_load(D18 *D, const char *path){
  FILE *f = fopen(path, "r"); if (!f) return -1; memset(D, 0, sizeof *D); int n, d;
  if (fscanf(f, "%d", &n) != 1) return -1; for (int s = 0; s < n; s++) if (fscanf(f, "%lf", &D->q[s]) != 1) return -1;
  if (fscanf(f, "%d", &d) != 1 || d != D18_DIM) return -1; for (int i = 0; i < D18_DIM; i++) if (fscanf(f, "%lf", &D->th[i]) != 1) return -1;
  fclose(f); return 0;
}
static void d18_save(const D18 *D, const char *path){
  FILE *f = fopen(path, "w"); fprintf(f, "%d\n", NSH); for (int s = 0; s < NSH; s++) fprintf(f, "%.10g\n", D->q[s]);
  fprintf(f, "%d\n", D18_DIM); for (int i = 0; i < D18_DIM; i++) fprintf(f, "%.10g\n", D->th[i]); fclose(f);
}

static void d18_prop(const D18 *D, const D18B *bi, double *pc){
  double c = 0; for (int s = 0; s < NSH; s++){ double p = D->q[s] > 0 ? D->q[s]*exp(d18_piece(D, bi, s)) : 0; c += p; pc[s] = c; }
  for (int s = 0; s < NSH; s++) pc[s] /= c;
}
static inline int d18_pdraw(const double *pc, u64 *r){ double u = urand(r); int lo = 0, hi = NSH - 1;
  while (lo < hi){ int mid = (lo + hi) >> 1; if (u < pc[mid]) hi = mid; else lo = mid + 1; } return lo; }

typedef struct { double c0[NSMAX], c1[NSMAX], z0, z1; } D18P;
static void d18_prop2(const D18 *D, const D18B *bi, D18P *P){
  double nf2 = exp(D->th[D18_BAND + bi->band*NPB + T_NF2]); double a = 0, b = 0;
  for (int s = 0; s < NSH; s++){ double p = D->q[s] > 0 ? D->q[s]*exp(d18_piece(D, bi, s)) : 0; a += p; b += bi->ml[s] < 0 ? p*nf2 : p; P->c0[s] = a; P->c1[s] = b; }
  P->z0 = a; P->z1 = b; for (int s = 0; s < NSH; s++){ P->c0[s] /= a; P->c1[s] /= b; }
}
static inline int d18_cdraw(const double *pc, u64 *r){ double u = urand(r); int lo = 0, hi = NSH - 1;
  while (lo < hi){ int mid = (lo + hi) >> 1; if (u < pc[mid]) hi = mid; else lo = mid + 1; } return lo; }

static double d18_draw(const D18 *D, const D18B *bi, const D18P *P, u64 *r, int *t, int *uns){
  int nf = 0; double lw = 0;
  for (int j = 0; j < 3; j++){
    if (nf == 0){ t[j] = d18_cdraw(P->c0, r); lw += log(P->z0); }
    else if (nf == 1){ t[j] = d18_cdraw(P->c1, r); lw += log(P->z1); }
    else { t[j] = d18_cdraw(P->c0, r); lw += log(P->z0); }
    nf += bi->ml[t[j]] < 0;
  }
  double e = d18_tray(D, bi, t, 1, uns) - (nf >= 2 ? D->th[D18_BAND + bi->band*NPB + T_NF2] : 0);
  return lw + e;
}

static int d18_deal(const D18 *D, const D18B *bi, u64 *r, int NC, int *out){
  D18P P; d18_prop2(D, bi, &P);
  int cand[512][3]; double w[512], mx = -1e300, tot = 0; int un[512]; if (NC > 512) NC = 512;
  for (int c = 0; c < NC; c++){ w[c] = d18_draw(D, bi, &P, r, cand[c], &un[c]); if (w[c] > mx) mx = w[c]; }
  for (int c = 0; c < NC; c++){ w[c] = exp(w[c] - mx); tot += w[c]; }
  double u = urand(r) * tot; int c = 0; for (; c < NC - 1; c++){ u -= w[c]; if (u <= 0) break; }
  memcpy(out, cand[c], 3*sizeof(int)); return !un[c];
}

static double d18_pimp(const D18 *D, const D18B *bi, u64 *r, int NC){
  D18P P; d18_prop2(D, bi, &P); double lw[4096], mx = -1e300; int un[4096]; if (NC > 4096) NC = 4096;
  for (int c = 0; c < NC; c++){ int t[3]; lw[c] = d18_draw(D, bi, &P, r, t, &un[c]); if (lw[c] > mx) mx = lw[c]; }
  double tot = 0, bad = 0; for (int c = 0; c < NC; c++){ double w = exp(lw[c] - mx); tot += w; bad += un[c]*w; }
  return bad / tot;
}
#endif

#ifndef R18_FRAG_H
#define R18_FRAG_H
static double plan_fragility(u64 board, const int *ids, int n, const int *order, const int *pos, double *per_step){
  double tot = 0; u64 b = board;
  for (int k = 0; k < n; k++){
    int s = ids[order[k]], p = pos[k], px = p & 7, py = p >> 3, rest[3], nr = 0;
    for (int j = k + 1; j < n; j++) rest[nr++] = ids[order[j]];
    u64 f = fitset(~b, s); int cand = 0, bad = 0;
    for (int dy = -1; dy <= 1; dy++) for (int dx = -1; dx <= 1; dx++){
      if (!dx && !dy) continue; int x = px + dx, y = py + dy; if (x < 0 || y < 0 || x > 7 || y > 7) continue;
      int q = 8*y + x; if (!(f >> q & 1)) continue;
      cand++; u64 rem; u64 nb = b | (SM[s] << q); full_lines(nb, &rem); nb &= ~rem;
      if (nr && !placeable(nb, rest, nr)) bad++;
    }
    double fr = cand ? (double)bad / cand : 0; if (per_step) per_step[k] = fr; tot += fr;
    u64 rem; b |= SM[s] << p; full_lines(b, &rem); b &= ~rem;
  }
  return tot / n;
}
#endif

static int R18_ON = 0, R18_K = 12, R18_NC = 96; static double R18_DD = 3.0, R18_DE = 3.0, R18_EPS = 0.0022, R18_DB = 0.0;
static D18 R18_D; static float *R18_WR, *R18_WH; static double R18_BIG[64];
#define R18_HDR 40

#define R18_HT_N 120
static int R18_HT_ON = 0; static double R18_HT[R18_HT_N];
static BB_TLS const int *R18_HT_TRAY = NULL;
double bb_hl_weight(u64 board);
double bb_hl_swap_hazard_idx(u64 b, const int *ids);
static inline int hl_valid_diff(u64 b, const int *t);
static int HL_NCAT = 0;
int r18_hist_idx(u64 b, const int *t){
  double w = bb_hl_weight(b); int band = w <= 310 ? 0 : w <= 430 ? 1 : 2;
  int nb = 0; for (int k = 0; k < 3; k++) nb += fitset(~b, t[k]) == 0;
  int hb = fitset(~b, t[2]) == 0;
  int pvb = 0;
  if (HL_NCAT && nb == 1 && band == 1 && hl_valid_diff(b, t) >= 0){
    double hz = bb_hl_swap_hazard_idx(b, t);
    pvb = 1 + (hz >= 0.02) + (hz >= 0.1) + (hz >= 0.3);
  }
  return ((band * 4 + nb) * 2 + hb) * 5 + pvb;
}
static int r18_load(const double *w, int n){
  if (n < R18_HDR || (int)w[16] != 18018) return 0;
  int nt = (int)w[17], nsh = (int)w[32], dim = (int)w[33];
  if (nt != NT_N || nsh != NSH || dim != D18_DIM) return -1;
  int nht = (int)w[29] == R18_HT_N ? R18_HT_N : 0;
  int need = R18_HDR + nsh + dim + 64 + 2*NT_N + nht; if (n != need) return -1;
  R15_P.alpha = w[18]; R15_P.beta = w[19]; R15_P.rho = w[20]; R15_P.D = w[21]; R15_P.guard_c = (int)w[22];
  R18_K = (int)w[23]; R18_NC = (int)w[24]; R18_DD = w[25]; R18_DE = w[26]; R18_EPS = w[27]; R18_DB = w[28];
  int o = R18_HDR;
  memset(&R18_D, 0, sizeof R18_D);
  for (int s = 0; s < nsh; s++) R18_D.q[s] = w[o++];
  for (int i = 0; i < dim; i++) R18_D.th[i] = w[o++];
  for (int i = 0; i < 64; i++) R18_BIG[i] = w[o++];
  if (!R18_WR){ R18_WR = malloc(sizeof(float)*NT_N); R18_WH = malloc(sizeof(float)*NT_N); }
  for (int i = 0; i < NT_N; i++) R18_WR[i] = (float)w[o + i];
  for (int i = 0; i < NT_N; i++) R18_WH[i] = (float)w[o + NT_N + i];
  R18_HT_ON = nht > 0; for (int i = 0; i < R18_HT_N; i++) R18_HT[i] = nht ? w[o + 2*NT_N + i] : 0.0;
  d18_init_cls(); R18_ON = 1; R15_ON = 0; return 1;
}
int bb_r18_active(void){ return R18_ON; }
static int R18_I33 = -2, R18_I15, R18_I51;
static inline int r18_bigidx(u64 board){
  if (R18_I33 == -2){ R18_I33 = R18_I15 = R18_I51 = -1; for (int s = 0; s < NSH; s++){ if (SM[s] == 0x070707ULL) R18_I33 = s; if (SM[s] == 0x1fULL) R18_I15 = s; if (SM[s] == 0x0101010101ULL) R18_I51 = s; } }
  int a = R18_I33 >= 0 ? __builtin_popcountll(fitset(~board, R18_I33)) : 0, b = R18_I15 >= 0 ? __builtin_popcountll(fitset(~board, R18_I15)) : 0, c = R18_I51 >= 0 ? __builtin_popcountll(fitset(~board, R18_I51)) : 0;
  a = a > 3 ? 3 : a; b = b > 3 ? 3 : b; c = c > 3 ? 3 : c; return 16*a + 4*b + c;
}
static inline double r18_q(PCtx *c, const PLeaf *L){
  int nf = nt_features(L->board, L->blanks, L->R, FITSHAPE, c->fi);
  double vr = nt_sum(R18_WR, c->fi, nf), vh = nt_sum(R18_WH, c->fi, nf);
  double ht = R18_HT_ON && R18_HT_TRAY && L->n == 3 ? R18_HT[r18_hist_idx(L->board, R18_HT_TRAY)] : 0.0;
  return L->r + vr - R15_P.D * (vh + R18_DB * R18_BIG[r18_bigidx(L->board)] + ht);
}

typedef struct { int idx, b; } R18Mv;
static int r18_play(u64 board, G st, const int *ids, const R18Mv *o, int n, u64 *bo, G *so){
  for (int k = 0; k < n; k++){ u64 pm = SM[ids[o[k].idx]] << o[k].b; if (pm & board) return 0;
    st.board = board; advance(&st, pm, SNC[ids[o[k].idx]], 0, NULL, NULL); board = st.board; }
  *bo = board; *so = st; return 1;
}
static void r18_robust_order(u64 board, G st, const int *ids, R18Mv *plan){
  static const int P[6][3] = {{0,1,2},{0,2,1},{1,0,2},{1,2,0},{2,0,1},{2,1,0}};
  u64 b0; G s0; st.board = board;
  if (!r18_play(board, st, ids, plan, 3, &b0, &s0)) return;
  R18Mv best[3]; memcpy(best, plan, sizeof best); int have = 0; int bk[4] = {0}; long long bscore = 0;
  for (int p = 0; p < 6; p++){
    R18Mv o[3] = {plan[P[p][0]], plan[P[p][1]], plan[P[p][2]]}; u64 b1; G s1;
    if (!r18_play(board, st, ids, o, 3, &b1, &s1) || b1 != b0 || s1.combo < s0.combo) continue;
    u64 b2; G s2; int safe;
    if (!r18_play(board, st, ids, o + 1, 2, &b2, &s2)) safe = 1; else safe = fitset(~b2, ids[o[0].idx]) != 0;
    int ac = 0; u64 bb = board; G t = st;
    for (int k = 0; k < 3; k++){ u64 pm = SM[ids[o[k].idx]] << o[k].b; u64 filled = bb | pm; t.board = bb;
      advance(&t, pm, SNC[ids[o[k].idx]], 0, NULL, NULL); if (t.board != filled && k < 2) ac++; bb = t.board; }
    int key[4] = {safe, -ac, 0, p == 0}; int better = !have;
    if (have){ if (key[0] != bk[0]) better = key[0] > bk[0]; else if (key[1] != bk[1]) better = key[1] > bk[1];
      else if (s1.score != bscore) better = s1.score > bscore; else better = key[3] > bk[3]; }
    if (better){ have = 1; memcpy(bk, key, sizeof key); bscore = s1.score; memcpy(best, o, sizeof best); }
  }
  memcpy(plan, best, sizeof best);
}
typedef struct { int i; double q; } R18Cand;
static int r18_cmp(const void *a, const void *b){ double x = ((const R18Cand*)a)->q, y = ((const R18Cand*)b)->q; return (x < y) - (x > y); }

#include <time.h>
static int HL_ON = 0, HL_K = 6, HL_M = 12;
static double HL_PREP = 0.0017, HL_PREP_SAME = 0.5, HL_DS = 3.0, HL_MIX = 0.5, HL_DEAD = 3000.0, HL_BUDGET = 0.20, HL_GATE = 0.0;
static int HL_IDX[256];
static int HL_CID[NSMAX];
static double HL_LAST[10];
static const int HL_SDK_POOL[11] = {11, 13, 22, 12, 24, 21, 23, 14, 16, 18, 19};
static const double HL_F_LOW[43] = {0,0,6.10923e-05,0.000101821,0.000135761,0.000115397,0.000108609,0.174419,0.0615132,0.0681112,0.0274169,0.0408843,0.0280685,0.0727134,0.0337026,0.000142549,0.0372595,0.0416446,0.0382031,0.0342864,0.026548,0.024756,0.0423098,0.0269757,0.0256181,0.0262697,0.0251361,7.46684e-05,7.46684e-05,0.0267856,0.0265887,0.0241315,0.00469053,0.00485345,0.00448689,0.0246881,0.022224,0.000115397,0.000149337,0.000128973,0.000183277,0,0.00432398};
static const double HL_F_MID[43] = {0,0,0.00013683,9.12201e-05,7.60167e-05,0,6.08134e-05,0.169821,0.0714709,0.0790726,0.0326112,0.0622881,0.0330977,0.0178183,0.0480882,4.561e-05,0.0448043,0.0487571,0.0490156,0.0396503,0.027959,0.0267275,0.0476321,0.0278677,0.0265602,0.0275637,0.0295705,6.08134e-05,6.08134e-05,0.0283694,0.0316838,0.0274268,0.000121627,0.000106423,0.000167237,0.00031927,0.000334474,0.00013683,6.08134e-05,3.04067e-05,0.000152033,0,0.00018244};
static const double HL_F_HIGH[43] = {0,0.000409249,0.00470636,0.00388787,0.00245549,0.00266012,0.00143237,0.0581134,0.0376509,0.0585226,0.0335584,0.104359,0.0311029,0.00470636,0.0184162,0.00122775,0.0194393,0.0605689,0.0169838,0.0198486,0.0294659,0.0356047,0.0673215,0.0380602,0.0341723,0.0274197,0.0335584,0.000613874,0.00122775,0.0270104,0.0290567,0.0259873,0.0282382,0.0259873,0.0266012,0.0333538,0.0263966,0.00204625,0.00225087,0,0.000409249,0,0.0251688};
static const double HL_F_H[43] = {0,0,0,0,0,0,0,0.00628931,0.00179695,0.000224618,0.000898473,0.108715,0.0240341,0.616801,0.000449236,0,0.00269542,0.000449236,0.00157233,0.00224618,0.00202156,0.0172956,0.122866,0.0132525,0.0141509,0.00134771,0.000449236,0,0,0.000224618,0.00134771,0.00134771,0.000449236,0.000673854,0.000673854,0.0256065,0.0309973,0,0,0,0,0,0.00112309};
static const double HL_F_COMP[43] = {0,0,0.000112372,0.000224744,0,0.000112372,0.000112372,0.0704574,0.0495561,0.0752894,0.0377571,0.0428138,0.013597,0.00393303,0.0339364,0,0.0337117,0.0810203,0.0366333,0.0331498,0.032925,0.0141589,0.0335993,0.0142713,0.0123609,0.0339364,0.0382065,0.000112372,0.000112372,0.0450612,0.0500056,0.0485448,0.0362962,0.0344983,0.0397798,0.00955164,0.00921452,0,0,0.000112372,0,0,0.0348354};

int bb_hl_set_catalog(const int *cat, int n){
  for (int i = 0; i < 256; i++) HL_IDX[i] = -1;
  HL_NCAT = 0;
  if (n != NSH) return -1;
  for (int s = 0; s < n; s++) if (cat[s] >= 0 && cat[s] < 256) HL_IDX[cat[s]] = s;
  for (int cid = 1; cid <= 42; cid++) if (HL_IDX[cid] < 0) return -2;
  for (int i = 0; i < NSMAX; i++) HL_CID[i] = -1;
  for (int cid = 0; cid < 256; cid++) if (HL_IDX[cid] >= 0) HL_CID[HL_IDX[cid]] = cid;
  HL_NCAT = n; return 0;
}

void bb_hl_last(double *out){ memcpy(out, HL_LAST, sizeof HL_LAST); }
static inline double hl_now(void){ struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t); return t.tv_sec + 1e-9 * t.tv_nsec; }


double bb_hl_weight(u64 board){
  u64 e = ~board, h3 = e & (e >> 1) & (e >> 2) & 0x3f3f3f3f3f3f3f3fULL;
  int n = __builtin_popcountll(h3 & (h3 >> 8) & (h3 >> 16));
  int h = __builtin_popcountll(e & (e >> 1) & (e >> 2) & (e >> 3) & (e >> 4) & 0x0f0f0f0f0f0f0f0fULL);
  int v = __builtin_popcountll(e & (e >> 8) & (e >> 16) & (e >> 24) & (e >> 32));
  int a = 0;
  for (int i = 0; i < 8; i++){
    unsigned r = (board >> (8*i)) & 255;
    unsigned c = (((board >> i) & 0x0101010101010101ULL) * 0x0102040810204080ULL) >> 56;
    a += __builtin_popcount(r) * __builtin_popcount((r ^ (r >> 1)) & 127);
    a += __builtin_popcount(c) * __builtin_popcount((c ^ (c >> 1)) & 127);
  }
  int empty = 64 - __builtin_popcountll(board), d = (empty - 32)*(empty - 32);
  double reserve = n >= 3 ? n + 20 : 2*n + 16 + (h + v)/3.0;
  return 246 + (empty >= 32 ? a - reserve - d/5.0 : a - reserve + d/(n ? 5.0 : 2.0));
}

static int hl_pool(u64 b, int excl, int *out){
  int n = 0; u64 e = ~b;
  for (int cid = 2; cid <= 42; cid++){
    int s = HL_IDX[cid]; if (s < 0 || s == excl) continue;
    u64 f = fitset(e, s);
    if (n ? (f & 0xffULL) != 0 : f != 0) out[n++] = s;
  }
  return n;
}
static inline int hl_solv(u64 b, int a, int x, int c){ int t[3] = {a, x, c}; return r15_placeable(b, t, 3); }

static double hl_swap_one(u64 b, int a, int mid, int c){
  int pool[64], np = hl_pool(b, mid, pool), one = HL_IDX[1];
  if (!np) return (one >= 0 && hl_solv(b, a, one, c)) ? 0.0 : 1.0;
  double bad = 0;
  for (int i = 0; i < np; i++){
    int x = pool[i];
    if (a == x && x == c){
      int p2[64], n2 = hl_pool(b, x, p2);
      if (!n2){ bad += (one >= 0 && hl_solv(b, a, one, c)) ? 0.0 : 1.0; continue; }
      int nb = 0; for (int j = 0; j < n2; j++) nb += !hl_solv(b, a, p2[j], c);
      bad += (double)nb / n2;
    } else bad += !hl_solv(b, a, x, c);
  }
  return bad / np;
}

double bb_hl_swap_hazard_idx(u64 b, const int *ids){
  int blk[3], nb = 0;
  for (int j = 0; j < 3; j++){ blk[j] = fitset(~b, ids[j]) == 0; nb += blk[j]; }
  double tot = 0; int cnt = 0;
  for (int k = 0; k < 3; k++){
    if (nb > 0 && nb < 3 && blk[k]) continue;
    int a = ids[(k + 1) % 3], c = ids[(k + 2) % 3];
    tot += hl_swap_one(b, a, ids[k], c); cnt++;
  }
  return cnt ? tot / cnt : 0.0;
}


static int hl_pick(const double *tab, const unsigned char *ok, u64 *r){
  double tot = 0; for (int cid = 1; cid <= 42; cid++) if (ok[cid]) tot += tab[cid];
  if (tot <= 0) return -1;
  double u = urand(r) * tot; int last = -1;
  for (int cid = 1; cid <= 42; cid++) if (ok[cid] && tab[cid] > 0){ last = cid; u -= tab[cid]; if (u <= 0) break; }
  return last < 0 ? -1 : HL_IDX[last];
}

static int hl_frees(u64 b, int m, int h){
  u64 f = fitset(~b, m);
  while (f){ int o = __builtin_ctzll(f); f &= f - 1; u64 rem, nb = b | (SM[m] << o); full_lines(nb, &rem); nb &= ~rem; if (fitset(~nb, h)) return 1; }
  return 0;
}

static int hl_canclear(u64 b, const int *t){
  for (int j = 0; j < 3; j++){
    u64 f = fitset(~b, t[j]);
    while (f){ int o = __builtin_ctzll(f); f &= f - 1; u64 rem; if (full_lines(b | (SM[t[j]] << o), &rem)) return 1; }
  }
  return 0;
}
static int HL_ENT_TRIES = 6;
static inline void hl_shuffle3(int *t, u64 *r){
  for (int i = 2; i > 0; i--){ int j = (int)(urand(r) * (i + 1)); if (j > i) j = i; int x = t[i]; t[i] = t[j]; t[j] = x; }
}

static void hl_fresh(u64 b, u64 *r, int *t, double fatal){
  double w = bb_hl_weight(b); int band = w <= 310 ? 0 : w <= 430 ? 1 : 2;
  unsigned char fit[43] = {0}, nf[43] = {0}; int anypool = 0, anynf = 0;
  for (int cid = 1; cid <= 42; cid++){ int s = HL_IDX[cid]; fit[cid] = s >= 0 && fitset(~b, s) != 0; nf[cid] = s >= 0 && !fit[cid] && HL_F_H[cid] > 0; anynf |= nf[cid]; }
  for (int i = 0; i < 11; i++) anypool |= !fit[HL_SDK_POOL[i]];
  if (band >= 1 && anynf && (band == 1 ? anypool : 1) && urand(r) < (band == 1 ? 0.93 : 0.025)){
    for (int tries = 0; tries < 40; tries++){
      int h = hl_pick(HL_F_H, nf, r), m = hl_pick(HL_F_COMP, fit, r), d = hl_pick(HL_F_COMP, fit, r);
      if (h < 0 || m < 0 || d < 0) break;
      if (hl_frees(b, m, h) || hl_frees(b, d, h)) continue;
      t[0] = h; t[1] = m; t[2] = d;
      if (!r15_placeable(b, t, 3)) continue;
      hl_shuffle3(t, r); return;
    }
  }
  const double *F = band == 0 ? HL_F_LOW : band == 1 ? HL_F_MID : HL_F_HIGH;
  if (band == 1 && fatal > 0 && urand(r) < fatal){
    for (int tries = 0; tries < 200; tries++){
      for (int j = 0; j < 3; j++) t[j] = hl_pick(F, fit, r);
      if (t[0] < 0 || t[1] < 0 || t[2] < 0) break;
      if (!r15_placeable(b, t, 3)) return;
    }
  }


  int entropy = band == 0 ? urand(r) < 0.7 : band == 1;
  for (int tries = 0; tries < 30 + HL_ENT_TRIES; tries++){
    for (int j = 0; j < 3; j++) t[j] = hl_pick(F, fit, r);
    if (t[0] < 0 || t[1] < 0 || t[2] < 0){ int one = HL_IDX[1]; t[0] = t[1] = t[2] = one; return; }
    if (!r15_placeable(b, t, 3)) continue;
    if (entropy && tries < HL_ENT_TRIES && hl_canclear(b, t)) continue;
    return;
  }
}
static inline int hl_same_multiset(const int *a, const int *b){
  int x[3] = {a[0], a[1], a[2]}, y[3] = {b[0], b[1], b[2]};
  for (int i = 0; i < 3; i++) for (int j = i + 1; j < 3; j++){ if (x[j] < x[i]){ int z = x[i]; x[i] = x[j]; x[j] = z; } if (y[j] < y[i]){ int z = y[i]; y[i] = y[j]; y[j] = z; } }
  return x[0] == y[0] && x[1] == y[1] && x[2] == y[2];
}
static inline void hl_replace_middle(u64 b, int *t, u64 *r){
  int pool[64], np = hl_pool(b, t[1], pool);
  if (np){ int i = (int)(urand(r) * np); if (i >= np) i = np - 1; t[1] = pool[i]; } else t[1] = HL_IDX[1];
}

static void hl_final(u64 b, const int *prev, int *t, u64 *r){
  if (prev && hl_same_multiset(prev, t)) hl_replace_middle(b, t, r);
  if (t[0] == t[1] && t[1] == t[2]) hl_replace_middle(b, t, r);
  if (!fitset(~b, t[0]) && !fitset(~b, t[1]) && !fitset(~b, t[2])) hl_replace_middle(b, t, r);
}

static int HL_DEALER = 0;
static double HL_W3[15] = {0, 0, 30, 2, 0.5, 0.0, 0.0015, 0.0, 0.03, 4, 0.82, 0.93, 0.004, 0.55, 0.06};
void bb_hl_w3_params(double *w, int set){ if (set) memcpy(HL_W3, w, sizeof HL_W3); else memcpy(w, HL_W3, sizeof HL_W3); }
static inline int hl_cid(int s){ return s >= 0 && s < NSMAX ? HL_CID[s] : -1; }
static inline u64 hl_put_clear(u64 b, int s, int o){ u64 rem, nb = b | (SM[s] << o); full_lines(nb, &rem); return nb & ~rem; }
#define HL_NS_HS 8192
static void hl_nsol_rec(u64 b, const int *t, int n, u64 *hs, int *cnt){
  if (n == 0){
    u64 h = (b * 0x9E3779B97F4A7C15ULL) >> 51;
    for (;;){ if (hs[h] == b + 1) return; if (!hs[h]){ if (*cnt >= HL_NS_HS * 3 / 4) return; hs[h] = b + 1; (*cnt)++; return; } h = (h + 1) & (HL_NS_HS - 1); }
  }
  for (int k = 0; k < n; k++){
    int dup = 0; for (int j = 0; j < k; j++) dup |= t[j] == t[k]; if (dup) continue;
    int r[2], m = 0; for (int j = 0; j < n; j++) if (j != k) r[m++] = t[j];
    for (u64 f = fitset(~b, t[k]); f; f &= f - 1) hl_nsol_rec(hl_put_clear(b, t[k], __builtin_ctzll(f)), r, n - 1, hs, cnt);
  }
}

int bb_hl_nsol(u64 b, const int *ids){ static BB_TLS u64 hs[HL_NS_HS]; memset(hs, 0, sizeof hs); int cnt = 0; hl_nsol_rec(b, ids, 3, hs, &cnt); return cnt; }
static inline int hl_valid_diff(u64 b, const int *t){
  int hk = -1, nb = 0;
  for (int k = 0; k < 3; k++) if (!fitset(~b, t[k])){ hk = k; nb++; }
  if (nb != 1) return -1;
  int a = t[(hk + 1) % 3], c = t[(hk + 2) % 3], h = t[hk];
  if (hl_frees(b, a, h) || hl_frees(b, c, h)) return -1;
  if (!r15_placeable(b, t, 3)) return -1;
  return hk;
}
static inline void hl_w3_order(int *t, int h, int a, int c, double fsort, u64 *r){
  int lo = a, hi = c;
  if (hl_cid(lo) > hl_cid(hi)){ int z = lo; lo = hi; hi = z; }
  if (urand(r) < fsort){ t[0] = lo; t[1] = hi; } else { t[0] = hi; t[1] = lo; }
  t[2] = h;
}
static int hl_w3_difficulty(u64 b, const int *prev, u64 *r, int *t, const double *W){
  unsigned char fit[43] = {0}, nf[43] = {0}; int anynf = 0, anypool = 0;
  for (int cid = 1; cid <= 42; cid++){ int s = HL_IDX[cid]; fit[cid] = s >= 0 && fitset(~b, s) != 0; nf[cid] = s >= 0 && !fit[cid] && HL_F_H[cid] > 0; anynf |= nf[cid]; }
  for (int i = 0; i < 11; i++) anypool |= !fit[HL_SDK_POOL[i]];
  if (!anynf || !anypool) return 0;
  if (urand(r) >= W[11]) return 0;
  if (prev && prev[0] >= 0){
    int hk = hl_valid_diff(b, prev);
    if (hk >= 0 && urand(r) < W[5]){ hl_w3_order(t, prev[hk], prev[(hk + 1) % 3], prev[(hk + 2) % 3], W[10], r); return 1; }
  }
  int H = -1;
  if (prev && prev[0] >= 0 && !fitset(~b, prev[2]) && hl_cid(prev[2]) > 0 && nf[hl_cid(prev[2])] && urand(r) < W[7]) H = prev[2];
  int nc = (int)W[9]; if (nc < 1) nc = 1;
  int best[3] = {-1, -1, -1}, bestn = 1 << 30, found = 0;
  for (int pass = 0; pass < 2 && !found; pass++){
    int h = H >= 0 && pass == 0 ? H : -1;
    if (h < 0 && W[13] > 0 && urand(r) >= W[14]){
      for (int i = 0; i < 11 && h < 0; i++){ int cid = HL_SDK_POOL[i]; if (!fit[cid] && nf[cid] && urand(r) < W[13]) h = HL_IDX[cid]; }
    }
    if (h < 0) h = hl_pick(HL_F_H, nf, r);
    if (h < 0) return 0;
    int keep0 = prev && prev[0] >= 0 && urand(r) < W[8] ? prev[0] : -1;
    int got = 0;
    for (int tries = 0; tries < 60 && got < nc; tries++){
      int m = keep0 >= 0 && tries < 20 ? keep0 : hl_pick(HL_F_COMP, fit, r), d = hl_pick(HL_F_COMP, fit, r);
      if (m < 0 || d < 0) break;
      if (!fitset(~b, m) || hl_frees(b, m, h) || hl_frees(b, d, h)) continue;
      int tt[3] = {m, d, h};
      int ns = bb_hl_nsol(b, tt); if (!ns) continue;
      got++;
      if (ns < bestn){ bestn = ns; best[0] = m; best[1] = d; best[2] = h; found = 1; }
    }
  }
  if (!found) return 0;
  if (prev && prev[0] >= 0 && (best[0] == prev[0] || best[1] == prev[0])){
    int other = best[0] == prev[0] ? best[1] : best[0];
    if (urand(r) < 0.5 + 0.5 * W[8]){ t[0] = prev[0]; t[1] = other; t[2] = best[2]; return 1; }
  }
  hl_w3_order(t, best[2], best[0], best[1], W[10], r); return 1;
}

void bb_hl_w3_deal(u64 b, const int *prev0, u64 *r, const double *W, int *ids){
  int have_prev = prev0 && prev0[0] >= 0;
  double w = bb_hl_weight(b); int band = w <= 310 ? 0 : w <= 430 ? 1 : 2;
  if (have_prev && urand(r) < W[0]){ ids[0] = prev0[0]; ids[1] = prev0[1]; ids[2] = prev0[2]; hl_shuffle3(ids, r); }
  else if (band == 1 && hl_w3_difficulty(b, have_prev ? prev0 : NULL, r, ids, W)){}
  else if (have_prev && urand(r) < (band == 1 ? W[12] : band == 0 ? W[6] : 0.0)){ ids[0] = prev0[0]; ids[1] = prev0[1]; ids[2] = prev0[2]; hl_shuffle3(ids, r); }
  else if (band == 1){
    const double *F = HL_F_MID; unsigned char fit[43] = {0};
    for (int cid = 1; cid <= 42; cid++){ int s = HL_IDX[cid]; fit[cid] = s >= 0 && fitset(~b, s) != 0; }
    int done = 0;
    if (W[1] > 0 && urand(r) < W[1]){
      for (int tries = 0; tries < 200; tries++){
        for (int j = 0; j < 3; j++) ids[j] = hl_pick(F, fit, r);
        if (ids[0] < 0 || ids[1] < 0 || ids[2] < 0) break;
        if (!r15_placeable(b, ids, 3)){ done = 1; break; }
      }
    }
    if (!done){
      for (int tries = 0; tries < 30 + HL_ENT_TRIES; tries++){
        for (int j = 0; j < 3; j++) ids[j] = hl_pick(F, fit, r);
        if (ids[0] < 0 || ids[1] < 0 || ids[2] < 0){ int one = HL_IDX[1]; ids[0] = ids[1] = ids[2] = one; break; }
        if (!r15_placeable(b, ids, 3)) continue;
        if (tries < HL_ENT_TRIES && hl_canclear(b, ids)) continue;
        break;
      }
    }
  } else hl_fresh(b, r, ids, 0.0);
  hl_final(b, have_prev ? prev0 : NULL, ids, r);
}

static int HL_EXACT = 0; static double HL_X_P5 = 1.0;

static int HL_X_HZ = 0;

static double HL_XMIX = 1.0;
static long HL_XSTAT[8];

void bb_hl_xstats(long *out, int reset){ memcpy(out, HL_XSTAT, sizeof HL_XSTAT); if (reset) memset(HL_XSTAT, 0, sizeof HL_XSTAT); }
static const int HL_X_POOL5[28] = {7,8,9,10,11,12,13,14,16,17,18,19,20,21,22,23,24,25,26,29,30,31,32,33,34,35,36,42};
static const int HL_X_POOL9N[22] = {7,8,9,10,11,12,13,14,16,17,18,19,20,21,22,23,24,25,26,29,30,31};
static inline int hl_x_cross(u64 b){
  u64 h = b & (b >> 1); h &= h >> 2; h &= h >> 4; h &= 0x0101010101010101ULL;
  u64 v = b & (b >> 8); v &= v >> 16; v &= v >> 32; v &= 0xffULL;
  return h != 0 && v != 0;
}
static inline int hl_x_anyfull(u64 b){ u64 rem; return full_lines(b, &rem) > 0; }
static inline u64 hl_x_clear(u64 b){ u64 rem; full_lines(b, &rem); return b & ~rem; }
static int hl_x_canclear1(u64 b, int s){
  for (u64 f = fitset(~b, s); f; f &= f - 1) if (hl_x_anyfull(b | (SM[s] << __builtin_ctzll(f)))) return 1;
  return 0;
}
static int hl_x_m16005(u64 b, int e0, int e1, int e2, double *diff, int *clear){
  if (hl_frees(b, e0, e2) || hl_frees(b, e1, e2)) return 0;
  long n = 0, l = 0; int s = 0;
  int ord[2][2] = {{e0, e1}, {e1, e0}};
  for (int o = 0; o < 2; o++){
    int g0 = ord[o][0], g1 = ord[o][1];
    for (u64 f = fitset(~b, g0); f; f &= f - 1){
      u64 b1 = b | (SM[g0] << __builtin_ctzll(f));
      if (!s && hl_x_cross(b1)) s = 1;
      b1 = hl_x_clear(b1);
      u64 S = fitset(~b1, g1);
      if (S){
        for (; S; S &= S - 1){
          u64 b2 = b1 | (SM[g1] << __builtin_ctzll(S));
          if (!s && hl_x_cross(b2)) s = 1;
          b2 = hl_x_clear(b2);
          int A = __builtin_popcountll(fitset(~b2, e2));
          if (A){ l += A; n += A; } else n += 1;
        }
      } else n += 1;
    }
  }
  if (l <= 0) return 0;
  *diff = 1 - (double)l / (double)n; *clear = s;
  return 1;
}
static int hl_x_16005(u64 b, int *out){
  int put[64], np = 0, clr[64], nc = 0, nop[64], nn = 0;
  for (int i = 0; i < 28; i++){
    int s = HL_IDX[HL_X_POOL5[i]]; if (s < 0) return 0;
    if (hl_x_canclear1(b, s)) clr[nc++] = s;
    else if (fitset(~b, s)) put[np++] = s;
    else nop[nn++] = s;
  }
  if (!nn) return 0;
  int all[64], na = 0;
  for (int i = 0; i < np; i++) all[na++] = put[i];
  for (int i = 0; i < nc; i++) all[na++] = clr[i];
  static BB_TLS unsigned char seen[NSMAX][NSMAX];
  memset(seen, 0, sizeof seen);
  int found = 0; double best = -1;
  for (int a = 0; a < na; a++) for (int c = 0; c < na; c++){
    int y = all[a], T = all[c];
    int lo = y < T ? y : T, hi = y < T ? T : y;
    if (seen[lo][hi]) continue;
    seen[lo][hi] = 1;
    for (int k = 0; k < nn; k++){
      double d; int cl;
      if (!hl_x_m16005(b, y, T, nop[k], &d, &cl) || !cl) continue;
      if (!found || d >= best){ best = d; out[0] = y; out[1] = T; out[2] = nop[k]; found = 1; }
    }
  }
  return found;
}
static int hl_x_16009n(u64 b, int *out){
  int u[64], nu = 0, p[64], npp = 0;
  for (int i = 0; i < 22; i++){
    int s = HL_IDX[HL_X_POOL9N[i]]; if (s < 0) return 0;
    u64 f = fitset(~b, s);
    if (!f){ p[npp++] = s; continue; }
    int cl = 0; for (u64 g = f; g && !cl; g &= g - 1) cl = hl_x_anyfull(b | (SM[s] << __builtin_ctzll(g)));
    if (!cl) u[nu++] = s;
  }
  if (npp <= 0) return 0;
  enum { MAXT = 64 * 65 / 2 };
  static BB_TLS int tg[MAXT], te[MAXT]; static BB_TLS long tlen[MAXT]; static BB_TLS int pstart[MAXT], pcount[MAXT];
  static BB_TLS u64 pages[1 << 17];
  int nt = 0, npg = 0;
  for (int g = 0; g < nu; g++) for (int E = g; E < nu; E++){
    int N = u[g], F = u[E];
    u64 R = fitset(~b, N), X = fitset(~b, F);
    tg[nt] = g; te[nt] = E; tlen[nt] = (long)__builtin_popcountll(R) * __builtin_popcountll(X);
    pstart[nt] = npg; pcount[nt] = 0;
    for (u64 r = R; r; r &= r - 1){
      u64 B1 = b | (SM[N] << __builtin_ctzll(r));
      for (u64 x = X; x; x &= x - 1){
        u64 pm = SM[F] << __builtin_ctzll(x);
        if (pm & B1) continue;
        u64 B2 = B1 | pm;
        if (!hl_x_anyfull(B2)) continue;
        if (npg >= (1 << 17)) return -1;
        pages[npg++] = hl_x_clear(B2); pcount[nt]++;
      }
    }
    nt++;
  }
  int found = 0; double best = 0;
  for (int e = 0; e < npp; e++) for (int t = 0; t < nt; t++){
    long a = tlen[t]; int i = 0;
    for (int k = 0; k < pcount[t]; k++){ a += 1; if (fitset(~pages[pstart[t] + k], p[e])) i++; }
    if (i <= 0) continue;
    double ratio = (double)i / (double)a;
    if (!found || ratio < best){ best = ratio; out[0] = u[tg[t]]; out[1] = u[te[t]]; out[2] = p[e]; found = 1; }
  }
  return found;
}

static void hl_x_shuffle(int *a, int n, u64 *r){
  for (int i = 1; i < n; i++){ int o = (int)(urand(r) * i); if (o >= i) o = i - 1; int z = a[i]; a[i] = a[o]; a[o] = z; }
}
static inline int hl_x_bestpos_xmax(u64 f){
  int best = -1, bx = -1, by = -1;
  for (; f; f &= f - 1){ int o = __builtin_ctzll(f), x = o & 7, y = o >> 3; if (x > bx || (x == bx && y > by)){ bx = x; by = y; best = o; } }
  return best;
}
static inline int hl_x_firstpos_xmin(u64 f){
  int best = -1, bx = 9, by = 9;
  for (; f; f &= f - 1){ int o = __builtin_ctzll(f), x = o & 7, y = o >> 3; if (x < bx || (x == bx && y < by)){ bx = x; by = y; best = o; } }
  return best;
}
static void hl_x_mid(u64 b, u64 *r, int *t){
  int chosen[3], nch = 0; const u64 b0 = b;
  for (int slot = 0; slot < 3; slot++){
    int order[22]; for (int i = 0; i < 22; i++) order[i] = HL_X_POOL9N[i];
    if (slot > 0) hl_x_shuffle(order, 22, r);
    int pick = -1, pos = -1;
    for (int i = 0; i < 22 && pick < 0; i++){
      int s = HL_IDX[order[i]], dup = 0;
      for (int k = 0; k < nch; k++) dup |= chosen[k] == s;
      if (dup) continue;
      u64 f = fitset(~b, s); if (!f) continue;
      int cl = 0; for (u64 g = f; g && !cl; g &= g - 1) cl = hl_x_anyfull(b | (SM[s] << __builtin_ctzll(g)));
      if (cl) continue;
      pick = s; pos = hl_x_bestpos_xmax(f);
    }
    if (pick >= 0){ t[slot] = pick; chosen[nch++] = pick; b |= SM[pick] << pos; continue; }
    hl_x_shuffle(order, 22, r);
    for (int i = 0; i < 22 && pick < 0; i++){
      int s = HL_IDX[order[i]], dup = 0;
      for (int k = 0; k < nch; k++) dup |= chosen[k] == s;
      if (dup) continue;
      u64 f = fitset(~b, s); if (!f) continue;
      pick = s; pos = hl_x_firstpos_xmin(f);
    }
    if (pick >= 0){ t[slot] = pick; b |= SM[pick] << pos; continue; }
    int cand[64], nc = 0; for (int cid = 2; cid <= 42; cid++){ int s = HL_IDX[cid]; if (s >= 0 && fitset(~b0, s)) cand[nc++] = s; }
    t[slot] = nc ? cand[(int)(urand(r) * nc) % nc] : HL_IDX[1];
  }
}

int bb_hl_x_call(u64 b, int algo, int *cid_out){
  int t[3], ok = algo == 16005 ? hl_x_16005(b, t) : algo == 160090 ? hl_x_16009n(b, t) : -2;
  if (ok == 1) for (int j = 0; j < 3; j++) cid_out[j] = hl_cid(t[j]);
  return ok;
}
void bb_hl_x_mid_draws(u64 b, u64 seed, int K, int *cids){
  u64 r = seed * 0x9E3779B97F4A7C15ULL + 0x12001ULL; for (int z = 0; z < 8; z++) xs64(&r);
  for (int k = 0; k < K; k++){ int t[3]; hl_x_mid(b, &r, t); for (int j = 0; j < 3; j++) cids[3*k + j] = hl_cid(t[j]); }
}

typedef struct { int t[3]; double w; } HLXo;
#define HL_XO_CAP 512
static int hl_x_final_enum(u64 b, const int *prev, const int *t, int stage, double w, HLXo *o, int n){
  int u[3] = {t[0], t[1], t[2]};
  if (stage == 0 && !(prev && hl_same_multiset(prev, u))) stage = 1;
  if (stage == 1 && !(u[0] == u[1] && u[1] == u[2])) stage = 2;
  if (stage == 2 && !(!fitset(~b, u[0]) && !fitset(~b, u[1]) && !fitset(~b, u[2]))) stage = 3;
  if (stage == 3){
    for (int i = 0; i < n; i++) if (o[i].t[0] == u[0] && o[i].t[1] == u[1] && o[i].t[2] == u[2]){ o[i].w += w; return n; }
    if (n < HL_XO_CAP){ o[n].t[0] = u[0]; o[n].t[1] = u[1]; o[n].t[2] = u[2]; o[n].w = w; n++; }
    else { HL_FMADD(FMX_XCAP, 1); HL_FMADD(FMX_XCAPW, w); }
    return n;
  }
  int pool[64], np = hl_pool(b, u[1], pool);
  if (!np){ u[1] = HL_IDX[1]; return hl_x_final_enum(b, prev, u, stage + 1, w, o, n); }
  for (int i = 0; i < np; i++){ u[1] = pool[i]; n = hl_x_final_enum(b, prev, u, stage + 1, w / np, o, n); }
  return n;
}

void bb_hl_x_test_final(u64 b, const int *prev, const int *t, double *out){
  static HLXo o[HL_XO_CAP];
  int n = hl_x_final_enum(b, prev, t, 0, 1.0, o, 0); double d = 0, w = 0;
  for (int i = 0; i < n; i++){ int u[3] = {o[i].t[0], o[i].t[1], o[i].t[2]}; w += o[i].w; if (!r15_placeable(b, u, 3)) d += o[i].w; }
  out[0] = d; out[1] = w; out[2] = n; out[3] = hl_swap_one(b, t[0], t[1], t[2]);
}

static double hl_x_eval(G s2, const HLXo *o, int n){
  double acc = 0, wt = 0; int dead = 0;
  #pragma omp parallel for schedule(dynamic) reduction(+:acc, wt, dead) if(n > 1)
  for (int i = 0; i < n; i++){
    int tn = omp_get_thread_num() & 63;
    if (!R15_C2[tn]){ R15_C2[tn] = malloc(sizeof(PCtx)); pctx_init(R15_C2[tn], 300000, 19); }
    PCtx *c2 = R15_C2[tn];
    int t[3] = {o[i].t[0], o[i].t[1], o[i].t[2]};
    G s3 = s2;
    int n2 = plan_enum(c2, &R15_P, &s3, t, 3);
    R18_HT_TRAY = t;
    double best = -HL_DEAD;
    for (int j = 0; j < n2; j++){ double v = r18_q(c2, &c2->L[j]); if (v > best) best = v; }
    if (!n2) dead++;
    acc += o[i].w * best; wt += o[i].w;
  }
  HL_XSTAT[5] += n; HL_XSTAT[6] += dead;
  return wt > 0 ? acc / wt : -HL_DEAD;
}

static double hl_x_eval_mid(G s2, u64 B, const int *ids, u64 seed, int M){
  double acc = 0;
  #pragma omp parallel for schedule(dynamic) reduction(+:acc)
  for (int m = 0; m < M; m++){
    int tn = omp_get_thread_num() & 63;
    if (!R15_C2[tn]){ R15_C2[tn] = malloc(sizeof(PCtx)); pctx_init(R15_C2[tn], 300000, 19); }
    PCtx *c2 = R15_C2[tn];
    u64 r = (seed + 0x51ED27ULL) * 0x9E3779B97F4A7C15ULL ^ (u64)(m + 1) * 0xD6E8FEB86659FD93ULL;
    for (int z = 0; z < 4; z++) xs64(&r);
    int t[3]; hl_x_mid(B, &r, t); hl_final(B, ids, t, &r);
    G s3 = s2;
    int n2 = plan_enum(c2, &R15_P, &s3, t, 3);
    R18_HT_TRAY = t;
    double best = -HL_DEAD;
    for (int j = 0; j < n2; j++){ double v = r18_q(c2, &c2->L[j]); if (v > best) best = v; }
    acc += best;
  }
  return acc / M;
}

static double hl_x_value(G s2, u64 B, const int *ids, u64 seed, int M, int *ok){
  double w = bb_hl_weight(B);
  *ok = 0;
  if (!(w > 310 && w <= 430)) return 0;
  *ok = 1; HL_XSTAT[0]++;
  static HLXo o[HL_XO_CAP];
  int t5[3], t9[3];
  int ok5 = hl_x_16005(B, t5) == 1;
  double v5 = 0, p5 = ok5 ? HL_X_P5 : 0;
  if (ok5){
    HL_XSTAT[1]++; if (hl_same_multiset(ids, t5)) HL_XSTAT[4]++;
    int n = hl_x_final_enum(B, ids, t5, 0, 1.0, o, 0);
    v5 = hl_x_eval(s2, o, n);
    if (p5 >= 1) return v5;
  }
  double vr;
  if (hl_x_16009n(B, t9) == 1){
    HL_XSTAT[2]++; if (hl_same_multiset(ids, t9)) HL_XSTAT[4]++;
    int n = hl_x_final_enum(B, ids, t9, 0, 1.0, o, 0);
    vr = hl_x_eval(s2, o, n);
  } else { HL_XSTAT[3]++; vr = hl_x_eval_mid(s2, B, ids, seed, M < 1 ? 1 : M); }
  return p5 * v5 + (1 - p5) * vr;
}

typedef struct { int w, h, off, sh[5]; } HBShape;
static const HBShape HB_SH[43] = {{0,0,0,{0}},{1,1,0,{1,0,0,0,0}},{1,2,0,{1,1,0,0,0}},{2,1,0,{3,0,0,0,0}},{1,3,0,{1,1,1,0,0}},{3,1,0,{7,0,0,0,0}},{2,2,0,{3,2,0,0,0}},{1,4,0,{1,1,1,1,0}},{3,2,0,{4,7,0,0,0}},{2,2,0,{3,3,0,0,0}},{3,2,1,{2,7,0,0,0}},{5,1,0,{31,0,0,0,0}},{3,3,0,{7,1,1,0,0}},{3,3,0,{7,7,7,0,0}},{3,2,1,{3,6,0,0,0}},{2,2,0,{3,1,0,0,0}},{2,3,0,{2,3,1,0,0}},{4,1,0,{15,0,0,0,0}},{3,2,0,{6,3,0,0,0}},{2,3,1,{1,3,2,0,0}},{2,3,0,{2,3,2,0,0}},{3,3,0,{7,4,4,0,0}},{1,5,0,{1,1,1,1,1}},{3,3,0,{4,4,7,0,0}},{3,3,2,{1,1,7,0,0}},{2,3,1,{1,3,1,0,0}},{3,2,0,{7,2,0,0,0}},{2,2,0,{2,3,0,0,0}},{2,2,1,{1,3,0,0,0}},{2,3,1,{1,1,3,0,0}},{3,2,0,{7,1,0,0,0}},{2,3,0,{3,2,2,0,0}},{2,3,0,{3,1,1,0,0}},{3,2,2,{1,7,0,0,0}},{3,2,0,{7,4,0,0,0}},{3,2,0,{7,7,0,0,0}},{2,3,0,{3,3,3,0,0}},{2,2,0,{2,1,0,0,0}},{2,2,1,{1,2,0,0,0}},{3,3,0,{4,2,1,0,0}},{3,3,2,{1,2,4,0,0}},{3,3,2,{1,2,4,0,0}},{2,3,0,{2,2,3,0,0}}};
static u64 HB_M[43];
static int HB_INIT = 0;
static void hb_init(void){
  if (HB_INIT) return;
  for (int id = 1; id <= 42; id++){
    u64 m = 0; const HBShape *s = &HB_SH[id];
    for (int i = 0; i < s->h; i++) for (int j = 0; j < s->w; j++) if (s->sh[i] & (1 << (s->w - 1 - j))) m |= 1ULL << (8*i + j);
    HB_M[id] = m;
  }
  HB_INIT = 1;
}
static const int HB_POOL28[28] = {42,36,35,34,33,32,31,30,29,26,25,24,23,22,21,20,19,18,17,16,14,13,12,11,10,9,8,7};
static const int HB_TD_CLASS[22] = {7,8,9,10,11,12,13,14,16,17,18,19,20,21,22,23,24,25,26,29,30,31};
static const int HB_BPOOL[10] = {28,27,15,6,3,2,4,5,9,1};
static const int HB_JE_W[13] = {41,40,39,38,37,28,27,15,6,5,4,3,2};
#define HB_SD_CAP 100000


typedef struct { int64_t seed; long n; } HBRng;
static double hb_u(HBRng *r){
  r->seed = 16807 * r->seed % 2147483647; r->n++;
  double t = (double)(r->seed - 1) / 2147483646.0;
  double s = 1e6 * t;
  return floor(s) / 1e6;
}
static int hb_randint0(HBRng *r, int i){
  double u = hb_u(r); double a = u * (double)i; a = 0.0 + a; double s = 1e6 * a; a = floor(s) / 1e6; return (int)floor(a);
}
static void hb_shuffle(int *a, int n, HBRng *r){
  for (int i = 0; i < n; i++){ int o = hb_randint0(r, i); int x = a[i]; a[i] = a[o]; a[o] = x; }
}
static inline int hb_pick(const int *f, int n, HBRng *r){ double u = hb_u(r); return f[(int)floor(u * (double)n)]; }


static inline u64 hb_at(int id, int x, int y){ return HB_M[id] << (8*y + x); }
static inline int hb_fits(u64 b, int id, int x, int y){ return (b & hb_at(id, x, y)) == 0; }

static int hb_poss(u64 b, int id, int *px, int *py){
  const HBShape *s = &HB_SH[id]; int n = 0;
  for (int x = 0; x <= 8 - s->w; x++) for (int y = 0; y <= 8 - s->h; y++) if (hb_fits(b, id, x, y)){ px[n] = x; py[n] = y; n++; }
  return n;
}
static int hb_canput(u64 b, int id){
  const HBShape *s = &HB_SH[id];
  for (int x = 0; x <= 8 - s->w; x++) for (int y = 0; y <= 8 - s->h; y++) if (hb_fits(b, id, x, y)) return 1;
  return 0;
}
static inline u64 hb_clear(u64 b){
  u64 rm = 0;
  for (int r = 0; r < 8; r++) if (((b >> (8*r)) & 0xffULL) == 0xffULL) rm |= 0xffULL << (8*r);
  u64 c = b & (b >> 8); c &= c >> 16; c &= c >> 32; c &= 0xffULL;
  rm |= c * 0x0101010101010101ULL;
  return b & ~rm;
}

static inline int hb_edge(u64 b){
  return __builtin_popcountll((b ^ (b >> 1)) & 0x7f7f7f7f7f7f7f7fULL) + __builtin_popcountll((b ^ (b >> 8)) & 0x00ffffffffffffffULL);
}


typedef struct { int id, x, y, off; u64 nb; } HBEnt;

static int hb_la(u64 b, const int *pool, int np, HBEnt *top){
  int a = hb_edge(b), nt = 0, px[64], py[64];
  for (int k = np - 1; k >= 0; k--){
    int id = pool[k], n = hb_poss(b, id, px, py);
    for (int q = 0; q < n; q++){
      u64 nb = b | hb_at(id, px[q], py[q]); int u = hb_edge(nb);
      if (u >= a) continue;
      HBEnt e = {id, px[q], py[q], a - u, nb};
      int p = 0; while (p < nt && top[p].off >= e.off) p++;
      if (p >= 5) continue;
      for (int j = (nt < 5 ? nt : 4); j > p; j--) top[j] = top[j - 1];
      top[p] = e; if (nt < 5) nt++;
    }
  }
  return nt;
}

static int hb_ymin(u64 b, int id, int *me, u64 *mb, int *mx, int *my){
  int px[64], py[64], n = hb_poss(b, id, px, py), i = 0x7fffffff, found = 0;
  for (int q = 0; q < n; q++){
    u64 nb = hb_clear(b | hb_at(id, px[q], py[q])); int d = hb_edge(nb);
    if (i >= d){ i = d; *mb = nb; *mx = px[q]; *my = py[q]; found = 1; }
  }
  *me = i; return found;
}
typedef struct { int n, ids[3], x[3], y[3], oa; } HB9Core;
static void hb_core_clear(u64 b0, HB9Core *c){
  hb_init();
  memset(c, 0, sizeof *c);
  HBEnt v[5], f[5], g5[5], G[5][3]; int gl[5], ng = 0;
  int nv = hb_la(b0, HB_POOL28, 28, v);
  for (int n = 0; n < nv; n++){
    int nf = hb_la(v[n].nb, HB_POOL28, 28, f);
    G[ng][0] = v[n];
    if (!nf){ gl[ng++] = 1; continue; }
    G[ng][1] = f[0];
    int n3 = hb_la(f[0].nb, HB_POOL28, 28, g5);
    if (!n3){ gl[ng++] = 2; continue; }
    G[ng][2] = g5[0]; gl[ng++] = 3;
  }
  if (!ng) return;
  int any3 = 0; for (int t = 0; t < ng; t++) any3 |= gl[t] >= 3;
  if (ng == 1 || !any3){
    c->n = gl[0]; for (int k = 0; k < gl[0]; k++){ c->ids[k] = G[0][k].id; c->x[k] = G[0][k].x; c->y[k] = G[0][k].y; }
    return;
  }
  int U = hb_edge(b0), best = -1, bu = 0, bx[3], by[3];
  for (int t = 0; t < ng; t++){
    if (gl[t] < 3) continue;
    int T = G[t][0].id, N = G[t][1].id, K = G[t][2].id;
    u64 b1 = hb_clear(b0 | hb_at(T, G[t][0].x, G[t][0].y)); int E = hb_edge(b1);
    int fe, fx, fy, oe, ox, oy; u64 fb, ob;
    if (!hb_ymin(b1, N, &fe, &fb, &fx, &fy)) continue;
    if (!hb_ymin(fb, K, &oe, &ob, &ox, &oy)) continue;
    int L = (U - E) * 4 + (E - fe) * 2 + (fe - oe) * 1;
    if (L <= 0) continue;
    if (best < 0 || L > bu){ best = t; bu = L; bx[0] = G[t][0].x; by[0] = G[t][0].y; bx[1] = fx; by[1] = fy; bx[2] = ox; by[2] = oy; }
  }
  c->oa = 1;
  if (best >= 0){ c->n = 3; for (int k = 0; k < 3; k++){ c->ids[k] = G[best][k].id; c->x[k] = bx[k]; c->y[k] = by[k]; } }
}


static int hb_tdcheck(u64 b, const int *y, int *ox, int *oy){
  int px[64], py[64], qx[64], qy[64], rx[64], ry[64];
  int n0 = hb_poss(b, y[0], px, py);
  for (int a = 0; a < n0; a++){
    u64 b1 = hb_clear(b | hb_at(y[0], px[a], py[a]));
    int n1 = hb_poss(b1, y[1], qx, qy);
    for (int c = 0; c < n1; c++){
      u64 b2 = hb_clear(b1 | hb_at(y[1], qx[c], qy[c]));
      int n2 = hb_poss(b2, y[2], rx, ry);
      if (n2){ ox[0] = px[a]; oy[0] = py[a]; ox[1] = qx[c]; oy[1] = qy[c]; ox[2] = rx[0]; oy[2] = ry[0]; return 1; }
    }
  }
  return 0;
}

static int hb_fallback_deal(u64 b, int mode, HBRng *r, int *ids){
  int f[64], nf = 0, x[3], y[3];
  const int *P = mode ? HB_TD_CLASS : NULL; int np = mode ? 22 : 30;
  for (int k = 0; k < np; k++){ int id = P ? P[k] : 2 + k; if (hb_canput(b, id)) f[nf++] = id; }
  if (!nf) f[nf++] = 1;
  int t[3]; for (int k = 0; k < 3; k++) t[k] = hb_pick(f, nf, r);
  if (hb_tdcheck(b, t, x, y)){ memcpy(ids, t, sizeof t); return 1; }
  nf = 0; for (int id = 2; id <= 31; id++) if (hb_canput(b, id)) f[nf++] = id;
  if (nf){
    for (int it = 0; it < HB_SD_CAP; it++){
      for (int k = 0; k < 3; k++) t[k] = hb_pick(f, nf, r);
      if (hb_tdcheck(b, t, x, y)){ memcpy(ids, t, sizeof t); return 1; }
    }
    return 0;
  }

  int c = hb_edge(b), bid = 0;
  for (int k = 0; k < 10; k++){
    int id = HB_BPOOL[k]; const HBShape *s = &HB_SH[id];
    for (int yy = 0; yy <= 8 - s->h; yy++) for (int xx = 0; xx <= 8 - s->w; xx++){
      if (!hb_fits(b, id, xx, yy)) continue;
      int n = hb_edge(b | hb_at(id, xx, yy)); if (n <= c){ c = n; bid = id; }
    }
  }
  ids[0] = 1; ids[1] = bid > 0 ? bid : 1; ids[2] = 1;
  return 2;
}


static int hb_tail_clear(u64 b0, const HB9Core *c, int mode, HBRng *r, int *out){
  int pool[28]; memcpy(pool, HB_POOL28, sizeof pool);
  int ids[3] = {0, 0, 0}, vx[3] = {0, 0, 0}, vy[3] = {0, 0, 0}, n = c->n;
  for (int k = 0; k < n; k++){ ids[k] = c->ids[k]; vx[k] = c->x[k]; vy[k] = c->y[k]; }
  if (c->oa){
    int f = 3 - n;
    if (f == 2){
      u64 g = hb_clear(b0);
      hb_shuffle(pool, 28, r); hb_shuffle(pool, 28, r);
      int done = 0, px[64], py[64];
      for (int a = 0; a < 28 && !done; a++) for (int q = 0; q < 28 && !done; q++){
        int N = pool[a], P = pool[q]; u64 bb = g; int np = hb_poss(bb, N, px, py);
        for (int k = 0; k < np; k++){ bb = hb_clear(bb | hb_at(N, px[k], py[k])); if (hb_canput(bb, P)){ ids[1] = N; ids[2] = P; n = 3; done = 1; break; } }
      }
    } else if (f == 1){
      u64 g = hb_clear(b0);
      hb_shuffle(pool, 28, r);
      for (int a = 0; a < 28; a++) if (hb_canput(g, pool[a])){ ids[2] = pool[a]; n = 3; break; }
    }
  }

  int h = 0; for (int k = 0; k < 3; k++) h += ids[k] <= 0;
  if (h == 2){
    u64 C = b0; if (ids[0] > 0) C |= hb_at(ids[0], vx[0], vy[0]);
    C = hb_clear(C);
    int arr[28]; memcpy(arr, pool, sizeof arr); hb_shuffle(arr, 28, r); hb_shuffle(arr, 28, r);
    int done = 0, px[64], py[64];
    for (int a = 0; a < 28 && !done; a++) for (int q = 0; q < 28 && !done; q++){
      int R = arr[a], I = arr[q]; u64 bb = C; int np = hb_poss(bb, R, px, py);
      for (int k = 0; k < np; k++){ bb = hb_clear(bb | hb_at(R, px[k], py[k])); if (hb_canput(bb, I)){ ids[1] = R; ids[2] = I; done = 1; break; } }
    }
  } else if (h == 1){
    u64 C = b0;
    if (ids[0] > 0) C |= hb_at(ids[0], vx[0], vy[0]);
    C = hb_clear(C);
    if (ids[1] > 0) C |= hb_at(ids[1], vx[1], vy[1]);
    C = hb_clear(C);
    int arr[28]; memcpy(arr, pool, sizeof arr); hb_shuffle(arr, 28, r);
    for (int a = 0; a < 28; a++) if (hb_canput(C, arr[a])){ ids[2] = arr[a]; break; }
  }
  int z = 0; for (int k = 0; k < 3; k++) z += ids[k] <= 0;
  if (z){
    int A[3]; if (!hb_fallback_deal(b0, mode, r, A)) return 0;
    for (int k = 0; k < 3; k++) if (ids[k] <= 0) ids[k] = A[k];
  }
  memcpy(out, ids, sizeof ids);
  return out[0] > 0 && out[1] > 0 && out[2] > 0;
}


typedef struct { int ids[3]; u64 o; } HB5Core;

static void hb_core_guided_c(u64 b0, HB5Core *c, double cr, double cc){
  hb_init();
  u64 o = b0; int init = hb_edge(o), cur = init;
  for (int s = 0; s < 3; s++){
    int C = cur, gid = 0, gx = 0, gy = 0;
    for (int k = 0; k < 28; k++){
      int A = HB_POOL28[k]; const HBShape *S = &HB_SH[A];
      for (int y = 0; y <= 8 - S->h; y++) for (int x = 0; x <= 8 - S->w; x++){
        if (!hb_fits(o, A, x, y)) continue;
        int e = hb_edge(o | hb_at(A, x, y));
        if (e > C) continue;
        int F = 1;
        if (e == C && gid > 0){
          double nr = y - cr, nc = x + S->off - cc, orr = gy - cr, oc = gx + HB_SH[gid].off - cc;
          if (nr * nr + nc * nc > orr * orr + oc * oc) F = 0;
        }
        if (F){ C = e; gid = A; gx = x; gy = y; }
      }
    }
    c->ids[s] = gid;
    if (gid > 0){ o |= hb_at(gid, gx, gy); cur = hb_edge(o); } else cur = init;
  }
  c->o = o;
}
static void hb_core_guided(u64 b0, HB5Core *c){ hb_core_guided_c(b0, c, 3.5, 6.5); }
static int hb_tail_guided(u64 b0, const HB5Core *c, int mode, HBRng *r, int *out){
  int ids[3] = {c->ids[0], c->ids[1], c->ids[2]};
  for (int s = 0; s < 3; s++) hb_u(r);
  u64 A = c->o;
  for (int s = 0; s < 3; s++){
    if (ids[s] > 0) continue;
    int W[13]; memcpy(W, HB_JE_W, sizeof W); hb_shuffle(W, 13, r);
    for (int k = 0; k < 13; k++){
      int px[64], py[64];
      if (hb_poss(A, W[k], px, py)){ A |= hb_at(W[k], px[0], py[0]); ids[s] = W[k]; break; }
    }
  }
  int z = 0; for (int k = 0; k < 3; k++) z += ids[k] <= 0;
  if (z){
    int R[3]; if (!hb_fallback_deal(b0, mode, r, R)) return 0;
    for (int k = 0; k < 3; k++) if (ids[k] <= 0) ids[k] = R[k];
  }
  memcpy(out, ids, sizeof ids);
  return out[0] > 0 && out[1] > 0 && out[2] > 0;
}

int bb_hb_call(u64 b, int algo, int mode, long long *seed, int *ids, long *ndraws){
  hb_init();
  HBRng r = {*seed, 0}; int ok = 0;
  if (algo == DEALER_CLEAR){ HB9Core c; hb_core_clear(b, &c); ok = hb_tail_clear(b, &c, mode, &r, ids); }
  else if (algo == DEALER_GUIDED){ HB5Core c; hb_core_guided(b, &c); ok = hb_tail_guided(b, &c, mode, &r, ids); }
  else return -1;
  *seed = r.seed; if (ndraws) *ndraws = r.n;
  return ok;
}

static int HB_BORDER[43];
static void hb_qinit(void){
  hb_init();
  if (HB_BORDER[1]) return;
  for (int id = 1; id <= 42; id++){
    u64 m = HB_M[id];
    HB_BORDER[id] = 4 * __builtin_popcountll(m) - 2 * (__builtin_popcountll(m & (m >> 1) & 0x7f7f7f7f7f7f7f7fULL) + __builtin_popcountll(m & (m >> 8)));
  }
}
static inline int hb_cell(u64 b, int r, int c){ return r >= 0 && r < 8 && c >= 0 && c < 8 && ((b >> (8*r + c)) & 1); }

static int hb_near(u64 b, int id, int x, int y){
  const HBShape *S = &HB_SH[id]; int a = 0;
  for (int i = 0; i < S->h; i++){
    int r = y + i; unsigned rm = (unsigned)((HB_M[id] >> (8*i)) & 0xffULL);
    if (r == 0 || r == 7) a += __builtin_popcount(rm);
    for (int j = 0; j < S->w; j++){
      if (!((rm >> j) & 1)) continue;
      int c = x + j;
      if (c == 0 || c == 7) a++;
      a += hb_cell(b, r, c + 1) + hb_cell(b, r, c - 1) + hb_cell(b, r + 1, c) + hb_cell(b, r - 1, c);
    }
  }
  return a;
}
static inline int hb_nfull(u64 b){
  int n = 0;
  for (int r = 0; r < 8; r++) if (((b >> (8*r)) & 0xffULL) == 0xffULL) n++;
  u64 c = b & (b >> 8); c &= c >> 16; c &= c >> 32; c &= 0xffULL;
  return n + __builtin_popcountll(c);
}
static inline double hb_random01(HBRng *r){
  double u = hb_u(r); double a = u * 1.0; a = 0.0 + a; double s = 1e6 * a; return floor(s) / 1e6;
}

enum { HB_QC = 2048 };
static int hb_qties(u64 b, short *L){
  int rows[8] = {0}, cols[8] = {0};
  for (u64 t = b; t; t &= t - 1){ int q = __builtin_ctzll(t); rows[q >> 3]++; cols[q & 7]++; }
  long p = 0; int u = 0, ns = 0; double cS = 0;
  for (int k = 0; k < 28; k++){
    int id = HB_POOL28[k]; const HBShape *S = &HB_SH[id];
    for (int x = 0; x <= 8 - S->w; x++) for (int y = 0; y <= 8 - S->h; y++){
      if (!hb_fits(b, id, x, y)) continue;
      u64 pm = hb_at(id, x, y); long N = 0;
      for (u64 t = pm; t; t &= t - 1){ int q = __builtin_ctzll(t); N += rows[q >> 3] * rows[q >> 3] + cols[q & 7] * cols[q & 7]; }
      if (N < p) continue;
      int kc = hb_nfull(b | pm); short e = (short)(k * 64 + x * 8 + y);
      if (N == p && kc < u) continue;
      double Sv = (double)hb_near(b, id, x, y) / (double)HB_BORDER[id];
      if (N > p){ p = N; u = kc; cS = Sv; ns = 0; L[ns++] = e; }
      else if (N == p){
        if (kc > u){ u = kc; cS = Sv; ns = 0; L[ns++] = e; }
        else if (kc == u){
          double P = floor(1e3 * Sv), A = floor(1e3 * cS);
          if (P > A){ cS = Sv; ns = 0; L[ns++] = e; }
          else if (P == A && ns < HB_QC) L[ns++] = e;
        }
      }
    }
  }
  return ns;
}

static int hb_qslot(u64 b, HBRng *r, int *oid, int *ox, int *oy, int *nties){
  short L[HB_QC]; int ns = hb_qties(b, L);
  *nties = ns;
  if (!ns) return 0;
  double E = hb_random01(r); int e = L[(int)floor(E * (double)ns)];
  *oid = HB_POOL28[e / 64]; *ox = (e / 8) & 7; *oy = e & 7;
  return 1;
}

static int hb_quick_fill(u64 b0, int mode, HBRng *r, int *out, int *exact){
  hb_qinit();
  u64 o = b0; int ids[3] = {0, 0, 0}, ex = 1;
  for (int s = 0; s < 3; s++){
    int id, x, y, nt;
    if (hb_qslot(o, r, &id, &x, &y, &nt)){ ids[s] = id; o |= hb_at(id, x, y); if (nt > 1) ex = 0; }
    else ex = 0;
  }
  *exact = ex;
  memcpy(out, ids, sizeof ids);
  return out[0] > 0 && out[1] > 0 && out[2] > 0;
}

static int hb_small_deal(u64 b, HBRng *r, int *ids, int *px, int *py){
  int pool[30], f[30], nb = 0; u64 w = b;
  for (int k = 0; k < 30; k++) pool[k] = 2 + k;
  hb_shuffle(pool, 30, r);
  for (int s = 0; s < 3; s++){
    int nf = 0, x = 0, y = 0, id;
    for (int k = 0; k < 30; k++) if (hb_canput(w, pool[k])) f[nf++] = pool[k];
    if (nf){
      hb_shuffle(f, nf, r); id = f[0];
      const HBShape *S = &HB_SH[id]; int found = 0;
      for (int xx = 0; xx <= 8 - S->w && !found; xx++) for (int yy = 0; yy <= 8 - S->h; yy++) if (hb_fits(w, id, xx, yy)){ x = xx; y = yy; found = 1; break; }
      w |= hb_at(id, x, y);
    } else { id = hb_pick(pool, 30, r); nb++; }
    ids[s] = id; if (px){ px[s] = x; py[s] = y; }
  }
  return nb;
}

static int hb_qdeal23(u64 b0, int mode, HBRng *r, int *out, int *exact){
  if (hb_quick_fill(b0, mode, r, out, exact)) return 1;
  *exact = 0; hb_small_deal(b0, r, out, NULL, NULL);
  return 1;
}

int bb_hb_small(u64 b, long long *seed, int *ids, int *rows, int *cols, long *ndraws){
  hb_init(); HBRng r = {*seed, 0}; int nb = hb_small_deal(b, &r, ids, cols, rows);
  *seed = r.seed; if (ndraws) *ndraws = r.n; return nb;
}
int bb_hb_qsmall(u64 b, long long *seed, int *ids, long *ndraws){
  hb_qinit(); HBRng r = {*seed, 0}; int ex; hb_qdeal23(b, 1, &r, ids, &ex);
  *seed = r.seed; if (ndraws) *ndraws = r.n; return ex;
}

static int hb_qdeal(u64 b0, int mode, HBRng *r, int *out, int *exact){
  if (HL_QSMALL) return hb_qdeal23(b0, mode, r, out, exact);
  if (hb_quick_fill(b0, mode, r, out, exact)) return 1;
  *exact = 0;
  return hb_fallback_deal(b0, mode, r, out) != 0 && out[0] > 0 && out[1] > 0 && out[2] > 0;
}

void bb_hb_center(int id, int x, int y, double *out){
  hb_init(); u64 m = id >= 1 && id <= 42 ? HB_M[id] : 1;
  int r0 = 8, r1 = -1, c0 = 8, c1 = -1;
  for (u64 t = m; t; t &= t - 1){ int q = __builtin_ctzll(t), r = q >> 3, c = q & 7; if (r < r0) r0 = r; if (r > r1) r1 = r; if (c < c0) c0 = c; if (c > c1) c1 = c; }
  out[0] = y + (r0 + r1) / 2.0; out[1] = x + (c0 + c1) / 2.0;
}

typedef struct { int c[3]; double w; } HBQo;
static inline int64_t hl_hb_seed_q(u64 seed, int m){
  u64 r = (seed + 0x14013ULL) * 0x9E3779B97F4A7C15ULL ^ (u64)(m + 1) * 0xD6E8FEB86659FD93ULL;
  for (int z = 0; z < 4; z++) xs64(&r);
  return 1 + (int64_t)(r % 2147483646ULL);
}
#define HB_QO_CAP 256
static int hb_qadd(HBQo *o, int n, const int *c, double w){
  for (int i = 0; i < n; i++) if (o[i].c[0] == c[0] && o[i].c[1] == c[1] && o[i].c[2] == c[2]){ o[i].w += w; return n; }
  if (n < HB_QO_CAP){ o[n].c[0] = c[0]; o[n].c[1] = c[1]; o[n].c[2] = c[2]; o[n].w = w; n++; }
  else { HL_FMADD(FMX_QCAP, 1); HL_FMADD(FMX_QCAPW, w); }
  return n;
}
static int hb_qenum(u64 b, int s, int *ids, double w, HBQo *o, int n, int *budget, double *wfail){
  if (s == 3) return hb_qadd(o, n, ids, w);
  short L[HB_QC]; int ns = hb_qties(b, L);
  if (!ns){ *wfail += w; return n; }
  if (--*budget < 0) return n;
  for (int i = 0; i < ns && *budget >= 0; i++){
    int e = L[i], id = HB_POOL28[e / 64];
    ids[s] = id; n = hb_qenum(b | hb_at(id, (e / 8) & 7, e & 7), s + 1, ids, w / ns, o, n, budget, wfail);
  }
  ids[s] = 0;
  return n;
}
static int hb_qdist(u64 B, int mode, u64 seed, int S, HBQo *o, int *sampled, double mult){
  hb_qinit();
  int ids[3] = {0, 0, 0}, budget = 192, n; double wf = 0;
  *sampled = 0; HL_FMC(FMC_Q, FMS_CALL, 1);
  n = hb_qenum(B, 0, ids, 1.0, o, 0, &budget, &wf);
  if (budget < 0){
    *sampled = 1; n = 0; int k = 0; if (S < 1) S = 1;
    for (int m = 0; m < S; m++){
      HBRng r = {hl_hb_seed_q(seed, m), 0}; int c[3], ex;
      if (hb_qdeal(B, mode, &r, c, &ex) && !(HL_FM_INJ & 4)){ n = hb_qadd(o, n, c, 1.0); k++; }
    }
    if (k < S) HL_FMC(FMC_Q, FMS_UNK, (double)(S - k) / S);
    if (HL_FM){ for (int i = 0; i < n; i++) o[i].w /= S; return n; }
    if (k < S) HL_FMADD(FMX_QREN, 1);
    for (int i = 0; i < n; i++) o[i].w /= k;
    return n;
  }
  if (wf > 0 && HL_QSMALL){


    *sampled = 1; int N = hl_fm_n(HL_QSMALL_N, mult);
    HL_FMADD(FMX_Q23W, wf); if (N > HL_QSMALL_N) HL_FMADD(FMX_QEXTRA, N - HL_QSMALL_N);
    if (HL_FM_INJ & 4){ HL_FMC(FMC_Q, FMS_UNK, wf); return n; }
    for (int m = 0; m < N; m++){
      HBRng r = {hl_hb_seed_q(seed + 23001ULL, m), 0}; int c[3];
      hb_small_deal(B, &r, c, NULL, NULL); n = hb_qadd(o, n, c, wf / N);
    }
    return n;
  }
  if (wf > 0){
    *sampled = 1; int tt[8][3], k = 0;
    for (int m = 0; m < 8; m++){
      HBRng r = {hl_hb_seed_q(seed + 23001ULL, m), 0}; int c[3];
      if (hb_fallback_deal(B, mode, &r, c) && c[0] > 0 && c[1] > 0 && c[2] > 0 && !(HL_FM_INJ & 4)){ memcpy(tt[k], c, sizeof c); k++; }
    }
    if (k < 8) HL_FMC(FMC_Q, FMS_UNK, wf * (8 - k) / 8);
    if (HL_FM){ for (int m = 0; m < k; m++) n = hb_qadd(o, n, tt[m], wf / 8); return n; }
    for (int m = 0; m < k; m++) n = hb_qadd(o, n, tt[m], wf / k);
    if (!k){ HL_FMADD(FMX_QREN, 1); double t = 1 - wf; for (int i = 0; i < n; i++) o[i].w /= t; }
  }
  return n;
}

int bb_hb_qdist(u64 B, u64 seed, int S, int *cids, double *w, int cap, int *sampled){
  static HBQo o[HB_QO_CAP]; int n = hb_qdist(B, 1, seed, S, o, sampled, 1.0);
  for (int i = 0; i < n && i < cap; i++){ memcpy(cids + 3*i, o[i].c, sizeof o[i].c); w[i] = o[i].w; }
  return n;
}

int bb_hb_call2(u64 b, int algo, int mode, double cr, double cc, long long *seed, int *ids, long *ndraws, int *exact){
  hb_qinit();
  HBRng r = {*seed, 0}; int ok = 0, ex = 0;
  if (algo == DEALER_CLEAR){ HB9Core c; hb_core_clear(b, &c); ex = c.n == 3; ok = hb_tail_clear(b, &c, mode, &r, ids); }
  else if (algo == DEALER_GUIDED){ HB5Core c; hb_core_guided_c(b, &c, cr, cc); ex = c.ids[0] > 0 && c.ids[1] > 0 && c.ids[2] > 0; ok = hb_tail_guided(b, &c, mode, &r, ids); }
  else if (algo == DEALER_QUICK) ok = hb_quick_fill(b, mode, &r, ids, &ex);
  else return -1;
  *seed = r.seed; if (ndraws) *ndraws = r.n; if (exact) *exact = ex;
  return ok;
}

static int HL_HB = 0, HL_HB_N = 8, HL_HB_MODE = 1; static double HL_HB_P9 = 0.7;
static long HL_HBSTAT[8];

void bb_hl_hbstats(long *out, int reset){ memcpy(out, HL_HBSTAT, sizeof HL_HBSTAT); if (reset) memset(HL_HBSTAT, 0, sizeof HL_HBSTAT); }
static int hl_hb_tray(const int *cid, int *t){
  for (int j = 0; j < 3; j++){ if (cid[j] < 1 || cid[j] > 42 || HL_IDX[cid[j]] < 0) return 0; t[j] = HL_IDX[cid[j]]; }
  return 1;
}
static inline int64_t hl_hb_seed(u64 seed, int algo, int m){
  u64 r = (seed + 0x4B1DULL) * 0x9E3779B97F4A7C15ULL ^ (u64)(algo * 64 + m + 1) * 0xD6E8FEB86659FD93ULL;
  for (int z = 0; z < 4; z++) xs64(&r);
  return 1 + (int64_t)(r % 2147483646ULL);
}

static int hb_ov2(const int *a, const int *b){
  if (!a || !b) return 0;
  int used[3] = {0, 0, 0}, k = 0;
  for (int i = 0; i < 3; i++) for (int j = 0; j < 3; j++) if (!used[j] && a[i] == b[j]){ used[j] = 1; k++; break; }
  return k >= 2;
}

static int hl_hist_apply(u64 B, const int *prev, int *t, HBRng *r, int cons){
  if (!HL_HIST || !hb_ov2(t, prev)) return 0;
  int cid[3], u[3];
  HL_FMC(cons, FMS_HDRAW, 1);
  if (!hb_fallback_deal(B, HL_HB_MODE, r, cid) || !hl_hb_tray(cid, u) || (HL_FM_INJ & 1)){ HL_FMC(cons, FMS_HFAIL, 1); return -1; }
  t[0] = u[0]; t[1] = u[1]; t[2] = u[2];
  return 1;
}
static inline int64_t hl_hist_seed(u64 seed, int m){
  u64 r = (seed + 0x17005ULL) * 0x9E3779B97F4A7C15ULL ^ (u64)(m + 1) * 0xD6E8FEB86659FD93ULL;
  for (int z = 0; z < 4; z++) xs64(&r);
  return 1 + (int64_t)(r % 2147483646ULL);
}
static double hl_hb_value(G s2, u64 B, const int *ids, u64 seed, int *ok){
  *ok = 0;
  if (!(bb_hl_weight(B) > 430)) return 0;
  hb_init();
  static HLXo o[HL_XO_CAP]; int n = 0, NT = HL_HB_N < 1 ? 1 : HL_HB_N > 64 ? 64 : HL_HB_N; double fmu = 0;
  HL_FMC(FMC_HB, FMS_CALL, 1);
  for (int a = 0; a < 2; a++){
    double pa = a == 0 ? HL_HB_P9 : 1 - HL_HB_P9; if (pa <= 0) continue;
    int algo = a == 0 ? DEALER_CLEAR : DEALER_GUIDED, exact, cid[3], t[3];
    HB9Core c9; HB5Core c5;
    if (a == 0){ hb_core_clear(B, &c9); exact = c9.n == 3; }
    else { hb_core_guided(B, &c5); exact = c5.ids[0] > 0 && c5.ids[1] > 0 && c5.ids[2] > 0; }
    HL_HBSTAT[a == 0 ? (exact ? 1 : 2) : (exact ? 3 : 4)]++;
    if (exact){
      const int *x = a == 0 ? c9.ids : c5.ids;
      if (hl_hb_tray(x, t)){
        if (a == 0 && HL_HIST && hb_ov2(t, ids)){
          for (int m = 0; m < HL_HIST_N; m++){
            HBRng r = {hl_hist_seed(seed, m), 0}; int u[3] = {t[0], t[1], t[2]};
            if (hl_hist_apply(B, ids, u, &r, FMC_HB) < 0){ HL_HBSTAT[5]++; fmu += pa / HL_HIST_N; continue; }
            n = hl_x_final_enum(B, ids, u, 0, pa / HL_HIST_N, o, n);
          }
        } else n = hl_x_final_enum(B, ids, t, 0, pa, o, n);
      } else fmu += pa;
      continue;
    }
    for (int m = 0; m < NT; m++){
      HBRng r = {hl_hb_seed(seed, algo, m), 0};
      int okt = a == 0 ? hb_tail_clear(B, &c9, HL_HB_MODE, &r, cid) : hb_tail_guided(B, &c5, HL_HB_MODE, &r, cid);
      HL_FMC(FMC_HB, FMS_TDRAW, 1);
      if (!okt || !hl_hb_tray(cid, t) || (HL_FM_INJ & 2)){ HL_HBSTAT[5]++; HL_FMC(FMC_HB, FMS_TFAIL, 1); fmu += pa / NT; continue; }
      if (a == 0 && hl_hist_apply(B, ids, t, &r, FMC_HB) < 0){ HL_HBSTAT[5]++; fmu += pa / NT; continue; }
      n = hl_x_final_enum(B, ids, t, 0, pa / NT, o, n);
    }
  }
  if (fmu > 0) HL_FMC(FMC_HB, FMS_UNK, fmu);
  if (HL_FM && fmu > 0){
    *ok = 1; HL_HBSTAT[0]++; HL_HBSTAT[6] += n;
    if (!n) return -HL_DEAD;
    double sw = 0; for (int i = 0; i < n; i++) sw += o[i].w;
    double v = hl_x_eval(s2, o, n); return (v * sw - HL_DEAD * fmu) / (sw + fmu);
  }
  if (!n) return 0;
  *ok = 1; HL_HBSTAT[0]++; HL_HBSTAT[6] += n;
  return hl_x_eval(s2, o, n);
}
static double hl_cw_cells(double w){
  if (w <= 310){ if (w > 290) return 14.2 - 0.01 * (w - 290); double x = (w - 40) / 250; x = x < 0 ? 0 : x > 1 ? 1 : x; return 13.3 + 0.9 * x; }
  return w <= 430 ? 13.05 : 13.6;
}
static St hl_st_in(u64 board, const long *in);
static St hl_lastc(const St *st, const int *ids, int ntray, const PLeaf *L, double *ctr);

static int hl_gd_deal(u64 B, const int *prev, u64 *r, int *t, const double *ctr){
  double w = bb_hl_weight(B);
  if (w > 310 && w <= 430) return 0;
  if (w <= 310 && urand(r) < 0.7){ hl_x_mid(B, r, t); hl_final(B, prev, t, r); return 1; }
  int use_clear = w <= 310 ? 1 : urand(r) < HL_GD_HI9, cid[3] = {0, 0, 0}, ok = 0, ex, quick = 0;
  HBRng hr = {1 + (int64_t)(urand(r) * 2147483645.0), 0};
  hb_qinit(); HL_FMC(FMC_GD, FMS_CALL, 1);
  if (use_clear){
    if (urand(r) < HL_GD_QF){ quick = 1; ok = hb_qdeal(B, HL_HB_MODE, &hr, cid, &ex) && !(HL_FM_INJ & 4); }
    else { HB9Core c9; hb_core_clear(B, &c9); ok = hb_tail_clear(B, &c9, HL_HB_MODE, &hr, cid) && !(HL_FM_INJ & 2); HL_FMC(FMC_GD, FMS_TDRAW, 1); }
  } else { HB5Core c5; if (ctr) hb_core_guided_c(B, &c5, ctr[0], ctr[1]); else hb_core_guided(B, &c5); ok = hb_tail_guided(B, &c5, HL_HB_MODE, &hr, cid) && !(HL_FM_INJ & 2); HL_FMC(FMC_GD, FMS_TDRAW, 1); }

  if (!ok || !hl_hb_tray(cid, t)){ if (!quick) HL_FMC(FMC_GD, FMS_TFAIL, 1); HL_FMC(FMC_GD, FMS_UNK, 1); return -1; }
  if (use_clear && !quick && hl_hist_apply(B, prev, t, &hr, FMC_GD) < 0){ HL_FMC(FMC_GD, FMS_UNK, 1); return -1; }
  hl_final(B, prev, t, r); return 1;
}
static void hl_rerank(G s, const int *ids, PCtx *c, R18Cand *cand, int lim, int base, u64 seed, int *bi, double *bestv){
  double t0 = hl_now();
  memset(HL_LAST, 0, sizeof HL_LAST);
  if (lim < 1) return;

  { R18Cand x = cand[0]; cand[0] = cand[base]; cand[base] = x; }
  int K = lim < 64 ? lim : 64;
  for (int k = 1; k < K; k++){ int b = k; for (int j = k + 1; j < lim; j++) if (cand[j].q > cand[b].q) b = j; R18Cand x = cand[k]; cand[k] = cand[b]; cand[b] = x; }
  int ke = K < HL_K ? K : HL_K; if (ke < 1) ke = 1;
  int use_ev = HL_M > 0 && HL_MIX != 0 && (HL_GATE <= 0 || __builtin_popcountll(s.board) >= HL_GATE);
  double score[64], hz[64]; int done = 0;

  for (int k = 0; k < K; k++){
    PLeaf *L = &c->L[cand[k].i];
    double p = L->board == s.board ? HL_PREP_SAME : HL_PREP;
    int lid[3]; for (int d = 0; d < 3; d++) lid[d] = ids[d];
    hz[k] = p > 0 ? bb_hl_swap_hazard_idx(L->board, lid) : 0.0;
    score[k] = cand[k].q - HL_DS * 1000.0 * p * hz[k];
    if (HL_CW != 0) score[k] += HL_CW * (hl_cw_cells(bb_hl_weight(L->board)) - 13.8);
  }
  done = K;
  if (use_ev){

    int ord[64]; for (int k = 0; k < K; k++) ord[k] = k;
    for (int k = 1; k < K; k++){ int b = k; for (int j = k + 1; j < K; j++) if (score[ord[j]] > score[ord[b]]) b = j; int x = ord[k]; ord[k] = ord[b]; ord[b] = x; }
    double sc2[64]; int ev_done = 0, sel[64], nx = 0, nh = 0;
    for (int q = 0; q < ke; q++){
      if (q > 0 && hl_now() - t0 > HL_BUDGET) break;
      int k = ord[q]; PLeaf *L = &c->L[cand[k].i];
      G s2 = r15_replay(s, ids, L);
      R18_HT_TRAY = ids; double vleaf = r18_q(c, L) - L->r, acc = 0;
      int xok = 0; double xsc = 0;
      if (HL_EXACT){
        double xv = hl_x_value(s2, L->board, ids, seed, HL_M, &xok);
        R18_HT_TRAY = ids;
        if (xok){
          xsc = (HL_X_HZ ? score[k] : cand[k].q) + HL_MIX * (xv - vleaf); nx++;
          if (HL_XMIX >= 1){ sc2[q] = xsc; sel[q] = k; ev_done++; continue; }
        }
      }
      if (HL_HB && !xok){
        double hv = hl_hb_value(s2, L->board, ids, seed, &xok);
        R18_HT_TRAY = ids;
        if (xok){
          xsc = (HL_X_HZ ? score[k] : cand[k].q) + HL_MIX * (hv - vleaf); nx++; nh++;
          if (HL_XMIX >= 1){ sc2[q] = xsc; sel[q] = k; ev_done++; continue; }
        }
      }
      int M = HL_M > 256 ? 256 : HL_M;
      double gctr[2] = {3.5, 6.5}; const double *gc = NULL;
      if (HL_GD) hb_qinit();
      if (HL_GD && HL_ST_OK){ St st0 = hl_st_in(s.board, HL_ST_IN); hl_lastc(&st0, ids, 3, L, gctr); gc = gctr; }
      #pragma omp parallel for schedule(dynamic) reduction(+:acc)
      for (int m = 0; m < M; m++){
        int tn = omp_get_thread_num() & 63;
        if (!R15_C2[tn]){ R15_C2[tn] = malloc(sizeof(PCtx)); pctx_init(R15_C2[tn], 300000, 19); }
        PCtx *c2 = R15_C2[tn];
        u64 r = (seed + 0x51ED27ULL) * 0x9E3779B97F4A7C15ULL ^ (u64)(m + 1) * 0xD6E8FEB86659FD93ULL;
        for (int z = 0; z < 4; z++) xs64(&r);
        int t[3], g = HL_GD ? hl_gd_deal(L->board, ids, &r, t, gc) : 0;
        if (g > 0) ;
        else if (g < 0 && HL_FM){ acc += -HL_DEAD; continue; }
        else if (HL_DEALER) bb_hl_w3_deal(L->board, ids, &r, HL_W3, t);
        else { hl_fresh(L->board, &r, t, 0.0); hl_final(L->board, ids, t, &r); }
        int n2 = plan_enum(c2, &R15_P, &s2, t, 3);
        R18_HT_TRAY = t;
        double best = -HL_DEAD;
        for (int i = 0; i < n2; i++){ double v = r18_q(c2, &c2->L[i]); if (v > best) best = v; }
        acc += best;
      }
      R18_HT_TRAY = ids;
      sc2[q] = score[k] + HL_MIX * (acc / M - vleaf); sel[q] = k; ev_done++;
      if (xok) sc2[q] = HL_XMIX * xsc + (1 - HL_XMIX) * sc2[q];
    }
    int bq = 0; for (int q = 1; q < ev_done; q++) if (sc2[q] > sc2[bq]) bq = q;
    *bi = cand[sel[bq]].i; *bestv = sc2[bq];
    HL_LAST[0] = ev_done; HL_LAST[2] = sel[bq]; HL_LAST[3] = hz[sel[bq]];
    if (nx){ HL_LAST[9] = nx; HL_XSTAT[7]++; }
    if (nh) HL_HBSTAT[7]++;
  } else {
    int bk = 0; for (int k = 1; k < done; k++) if (score[k] > score[bk]) bk = k;
    *bi = cand[bk].i; *bestv = score[bk];
    HL_LAST[0] = done; HL_LAST[2] = bk; HL_LAST[3] = hz[bk];
  }
  HL_LAST[1] = K; HL_LAST[4] = hz[0]; HL_LAST[5] = 1000.0 * (hl_now() - t0); HL_LAST[6] = use_ev;
  HL_LAST[7] = bb_hl_weight(c->L[*bi].board); HL_LAST[8] = bb_hl_weight(c->L[cand[0].i].board);
}

static int HL_VETO = 0, HL_VETO_N = 1000, HL_VETO_K = 32, HL_VETO_MAX = 0;
static double HL_VETO_LO9 = 0.3, HL_VETO_HI9 = 0.7, HL_VETO_P5 = 1.0;
static double HL_VLAST[24];

void bb_hl_veto_last(double *out){ memcpy(out, HL_VLAST, sizeof HL_VLAST); }

static St hl_st_in(u64 board, const long *in){
  St s; memset(&s, 0, sizeof s); s.board = board;
  s.score = in[0]; s.combo = in[1]; s.blanks = in[2]; s.remembered = in[3]; s.pending = in[4];
  s.waiting = in[5]; s.guard = in[6]; s.protect = in[7]; s.rem_at_clear = in[8]; s.slot = in[9]; s.round = in[10];
  return s;
}

static St hl_exec(const St *st, const int *ids, int ntray, const PLeaf *L, int *ord){
  static const int P3[6][3] = {{0,1,2},{0,2,1},{1,0,2},{1,2,0},{2,0,1},{2,1,0}};
  int n = L->n; St s = *st;
  for (int d = 0; d < 3; d++) ord[d] = d;
  u64 pm[3]; int sh[3];
  for (int d = 0; d < n; d++){ sh[d] = ids[(int)L->mv[d][0]]; pm[d] = SM[sh[d]] << L->mv[d][1]; }
  St base = s; int illegal = 0;
  for (int d = 0; d < n; d++){ if (base.board & pm[d]) illegal = 1; base = step(base, pm[d], SNC[sh[d]]); }
  if (n != 3 || ntray != 3 || illegal) return base;
  int best = -1; long bk_safe = 0, bk_ac = 0, bk_plan = 0; long bk_score = 0;
  for (int p = 0; p < 6; p++){
    const int *o = P3[p]; St t = s; int bad = 0;
    for (int k = 0; k < 3 && !bad; k++){ if (t.board & pm[o[k]]) bad = 1; else t = step(t, pm[o[k]], SNC[sh[o[k]]]); }
    if (bad || t.board != base.board || t.combo < base.combo) continue;
    St r = s; int rbad = 0;
    for (int k = 1; k < 3 && !rbad; k++){ if (r.board & pm[o[k]]) rbad = 1; else r = step(r, pm[o[k]], SNC[sh[o[k]]]); }
    long safe = rbad ? 1 : fitset(~r.board, sh[o[0]]) != 0;
    u64 b = s.board; long ac = 0;
    for (int k = 0; k < 3; k++){ u64 f = b | pm[o[k]]; St q = s; q.board = b; q = step(q, pm[o[k]], SNC[sh[o[k]]]); b = q.board; if (b != f && k < 2) ac++; }
    long isplan = p == 0;
    if (best < 0 || safe > bk_safe || (safe == bk_safe && (-ac > -bk_ac || (-ac == -bk_ac && (t.score > bk_score || (t.score == bk_score && isplan > bk_plan)))))){
      best = p; bk_safe = safe; bk_ac = ac; bk_score = t.score; bk_plan = isplan;
    }
  }
  if (best >= 0) for (int d = 0; d < 3; d++) ord[d] = P3[best][d];
  return base;
}

static St hl_lastc(const St *st, const int *ids, int ntray, const PLeaf *L, double *ctr){
  int ord[3]; St a = hl_exec(st, ids, ntray, L, ord);
  if (L->n < 1){ ctr[0] = 3.5; ctr[1] = 6.5; return a; }
  int d = ord[L->n - 1]; u64 m = SM[ids[(int)L->mv[d][0]]] << L->mv[d][1];
  int r0 = 8, r1 = -1, c0 = 8, c1 = -1;
  for (u64 t = m; t; t &= t - 1){ int q = __builtin_ctzll(t), r = q >> 3, c = q & 7; if (r < r0) r0 = r; if (r > r1) r1 = r; if (c < c0) c0 = c; if (c > c1) c1 = c; }
  ctr[0] = (r0 + r1) / 2.0; ctr[1] = (c0 + c1) / 2.0;
  return a;
}

int bb_hl_exec_order(u64 board, const long *state, const int *ids, int n, const int *plan, int *ord, double *ctr){
  PLeaf L; memset(&L, 0, sizeof L); L.n = n;
  for (int d = 0; d < n; d++){ L.mv[d][0] = (signed char)plan[3*d]; L.mv[d][1] = (signed char)(plan[3*d+1] + 8 * plan[3*d+2]); }
  St s = hl_st_in(board, state); int o[3]; hl_exec(&s, ids, n, &L, o);
  for (int d = 0; d < 3; d++) ord[d] = o[d];
  hl_lastc(&s, ids, n, &L, ctr);
  return 1;
}
static double hl_v_dead(u64 B, const int *ids, const int *t){
  HLXo o[HL_XO_CAP]; int n = hl_x_final_enum(B, ids, t, 0, 1.0, o, 0); double d = 0, w = 0;
  for (int i = 0; i < n; i++){ int u[3] = {o[i].t[0], o[i].t[1], o[i].t[2]}; w += o[i].w; if (!r15_placeable(B, u, 3)) d += o[i].w; }
  return w > 0 ? d / w : 0;
}
static double hl_v_mid(u64 B, const int *ids, u64 seed, int N, long *nd){
  double d = 0;
  for (int m = 0; m < N; m++){
    u64 r = (seed + 0x12001ULL) * 0x9E3779B97F4A7C15ULL ^ (u64)(m + 1) * 0xD6E8FEB86659FD93ULL; for (int z = 0; z < 4; z++) xs64(&r);
    int t[3]; hl_x_mid(B, &r, t); d += hl_v_dead(B, ids, t);
  }
  *nd += N; return d / N;
}

static double hl_v_fill(u64 B, const int *ids, int algo, u64 seed, int N, long *nd, int *sampled, const double *ctr){
  int cid[3], t[3]; HB9Core c9; HB5Core c5; int exact; double mult = (double)N / HL_VETO_N;
  HL_FMC(FMC_V, FMS_CALL, 1);
  if (algo == DEALER_QUICK){
    static BB_TLS HBQo q[HB_QO_CAP]; int smp, n = hb_qdist(B, HL_HB_MODE, seed, HL_QF_N < N ? HL_QF_N : N, q, &smp, mult);
    double d = 0, w = 0;
    for (int i = 0; i < n; i++){ if (!hl_hb_tray(q[i].c, t)) continue; d += q[i].w * hl_v_dead(B, ids, t); w += q[i].w; }
    if (smp){ *sampled = 1; *nd += HL_QF_N < N ? HL_QF_N : N; }
    if (HL_FMON && 1 - w > 1e-12) HL_FMC(FMC_V, FMS_UNK, 1 - w);
    if (HL_FM){ double u = 1 - w > 1e-12 ? 1 - w : 0; HL_FMADD(FMX_V1UNK, u); return d + u; }
    return w > 0 ? d / w : 0;
  }
  if (algo == DEALER_CLEAR){ hb_core_clear(B, &c9); exact = c9.n == 3; }
  else { if (ctr) hb_core_guided_c(B, &c5, ctr[0], ctr[1]); else hb_core_guided(B, &c5); exact = c5.ids[0] > 0 && c5.ids[1] > 0 && c5.ids[2] > 0; }
  if (exact){
    const int *x = algo == DEALER_CLEAR ? c9.ids : c5.ids;
    if (!hl_hb_tray(x, t)){ HL_FMC(FMC_V, FMS_UNK, 1); return 1.0; }
    if (algo == DEALER_CLEAR && HL_HIST && hb_ov2(t, ids)){
      *sampled = 1; double d = 0; int NH = hl_fm_n(HL_HIST_N, mult);
      if (NH > HL_HIST_N) HL_FMADD(FMX_HEXTRA, NH - HL_HIST_N);
      for (int m = 0; m < NH; m++){
        HBRng r = {hl_hist_seed(seed, m), 0}; int u[3] = {t[0], t[1], t[2]};
        if (hl_hist_apply(B, ids, u, &r, FMC_V) < 0){ d += 1.0; HL_FMC(FMC_V, FMS_UNK, 1.0 / NH); }
        else d += hl_v_dead(B, ids, u);
      }
      *nd += NH; return d / NH;
    }
    return hl_v_dead(B, ids, t);
  }
  *sampled = 1; double d = 0; int k = 0;
  for (int m = 0; m < N; m++){
    HBRng r = {hl_hb_seed(seed, algo, m), 0};
    int ok = algo == DEALER_CLEAR ? hb_tail_clear(B, &c9, HL_HB_MODE, &r, cid) : hb_tail_guided(B, &c5, HL_HB_MODE, &r, cid);
    HL_FMC(FMC_V, FMS_TDRAW, 1);
    if (!ok || !hl_hb_tray(cid, t) || (HL_FM_INJ & 2)){
      HL_FMC(FMC_V, FMS_TFAIL, 1); HL_FMC(FMC_V, FMS_UNK, 1.0 / N);
      if (HL_FM){ d += 1.0; k++; HL_FMADD(FMX_V1UNK, 1.0 / N); }
      continue;
    }
    if (algo == DEALER_CLEAR && hl_hist_apply(B, ids, t, &r, FMC_V) < 0){ d += 1.0; k++; HL_FMC(FMC_V, FMS_UNK, 1.0 / N); continue; }
    d += hl_v_dead(B, ids, t); k++;
  }
  *nd += N; return k ? d / k : 0;
}

static double HL_SG_TRC = 0;
static void hl_v_risk2c0(u64 B, const int *ids, u64 seed, int N, int *sampled, long *nd, double *rv, const double *ctr);
static void hl_v_risk2(u64 B, const int *ids, u64 seed, int N, int *sampled, long *nd, double *rv, const double *ctr){
  hl_v_risk2c0(B, ids, seed, N, sampled, nd, rv, ctr);
  if (HL_SG_TRC != 0 && ctr){ rv[0] += HL_SG_TRC * (ctr[0] + 1); rv[1] += HL_SG_TRC * (ctr[0] + 1); }
}
static void hl_v_risk2c0(u64 B, const int *ids, u64 seed, int N, int *sampled, long *nd, double *rv, const double *ctr){
  hb_init();
  double w = bb_hl_weight(B); *sampled = 0;
  if (w <= 310){
    *sampled = 1;
    double r12 = hl_v_mid(B, ids, seed, N, nd), r9 = hl_v_fill(B, ids, DEALER_CLEAR, seed, N, nd, sampled, NULL), r9m = r9;
    if (HL_QF > 0){ double r13 = hl_v_fill(B, ids, DEALER_QUICK, seed, N, nd, sampled, NULL); r9 = (1 - HL_QF) * r9 + HL_QF * r13; if (r13 > r9m) r9m = r13; }
    rv[0] = HL_VETO_LO9 * r9 + (1 - HL_VETO_LO9) * r12; rv[1] = r9m > r12 ? r9m : r12; return;
  }
  if (w <= 430){
    int t5[3], t9[3], ok5 = hl_x_16005(B, t5) == 1; double v5 = ok5 ? hl_v_dead(B, ids, t5) : 0, vr;
    if (hl_x_16009n(B, t9) == 1) vr = hl_v_dead(B, ids, t9);
    else { *sampled = 1; vr = hl_v_mid(B, ids, seed, N, nd); }
    double p5 = ok5 ? HL_VETO_P5 : 0;
    rv[0] = p5 * v5 + (1 - p5) * vr; rv[1] = ok5 ? (v5 > vr ? v5 : vr) : vr; return;
  }
  double r9 = hl_v_fill(B, ids, DEALER_CLEAR, seed, N, nd, sampled, NULL), r5 = hl_v_fill(B, ids, DEALER_GUIDED, seed, N, nd, sampled, ctr), r9m = r9;
  if (HL_QF > 0){ double r13 = hl_v_fill(B, ids, DEALER_QUICK, seed, N, nd, sampled, NULL); r9 = (1 - HL_QF) * r9 + HL_QF * r13; if (r13 > r9m) r9m = r13; }
  rv[0] = HL_VETO_HI9 * r9 + (1 - HL_VETO_HI9) * r5; rv[1] = r9m > r5 ? r9m : r5;
}
typedef struct { int i; double q, r[2]; u64 b; int sampled; double c[2]; St st; } HLVc;
#define HL_VC(v) (HL_LASTC ? (v)->c : NULL)
static double HL_V2LAST[40];
static G HL_V2_S; static const int *HL_V2_IDS; static int HL_V2_BASE_I = -1;
static St HL_V2_ST; static int HL_V2_NT = 3;
static int hl_v_cmp(const void *a, const void *b){ double x = ((const R18Cand*)a)->q, y = ((const R18Cand*)b)->q; int i = ((const R18Cand*)a)->i, j = ((const R18Cand*)b)->i; int c = (x < y) - (x > y); return c ? c : (i > j) - (i < j); }
static void hl_v_recheck(HLVc *v, const int *ids, u64 seed, long *nd){
  int smp; double r2[2]; hl_v_risk2(v->b, ids, seed ^ 0xA5A5A5A5ULL, 4 * HL_VETO_N, &smp, nd, r2, HL_VC(v));
  for (int k = 0; k < 2; k++) v->r[k] = (v->r[k] + 4 * r2[k]) / 5;
  v->sampled = 2;
}

static int hl_v_decide(HLVc *V, int nv, int ib, int k, const int *ids, u64 seed, long *nd){
  if (V[ib].r[k] == 0 && V[ib].sampled == 1) hl_v_recheck(&V[ib], ids, seed, nd);
  if (V[ib].r[k] <= 0) return ib;
  int win = ib;
  for (int round = 0; round < 64; round++){
    win = -1;
    for (int j = 0; j < nv; j++) if (win < 0 || V[j].r[k] < V[win].r[k] || (V[j].r[k] == V[win].r[k] && V[j].q > V[win].q)) win = j;
    if (V[win].sampled != 1) break;
    hl_v_recheck(&V[win], ids, seed, nd);
  }
  if (V[ib].r[k] <= 0) return ib;
  return win;
}

static int HL_VETO2 = 0, HL_VETO2_S = 32, HL_VETO2_K = 32, HL_VETO2_N = 0, HL_VETO2_C = 8, HL_VETO2_BANDS = 6, HL_VETO2_DIAG = 0;

static double HL_VETO2_LO_W = 0;
static double HL_VETO2_EPS = 0.0;

static int HL_VETO2_DEPTH = 2, HL_VETO2_NODES = 64;
static BB_TLS PCtx *HL_V2_CX[8]; static BB_TLS double *HL_V2_QX[8];

void bb_hl_veto2_last(double *out){ memcpy(out, HL_V2LAST, sizeof HL_V2LAST); }
static u64 HL_V2B[4];
void bb_hl_veto2_boards(u64 *out){ memcpy(out, HL_V2B, sizeof HL_V2B); }

static u64 HL_V2_PROBE = 0; static double HL_V2P[8];
void bb_hl_veto2_probe_set(u64 b){ HL_V2_PROBE = b; }
void bb_hl_veto2_probe_get(double *out){ memcpy(out, HL_V2P, sizeof HL_V2P); }
static BB_TLS double *HL_V2_Q;
static inline int hl_v2_band(u64 b){ double w = bb_hl_weight(b); return w <= 310 ? 0 : w <= 430 ? 1 : 2; }
static inline int hl_v2_checked(u64 b){ int band = hl_v2_band(b); return ((HL_VETO2_BANDS >> band) & 1) && (band || HL_VETO2_LO_W <= 0 || bb_hl_weight(b) >= HL_VETO2_LO_W); }
static int hl_v2_mid(u64 B, const int *prev, u64 seed, int S, double w, HLXo *o, int n){
  for (int m = 0; m < S; m++){
    u64 r = (seed + 0x2D12001ULL) * 0x9E3779B97F4A7C15ULL ^ (u64)(m + 1) * 0xD6E8FEB86659FD93ULL; for (int z = 0; z < 4; z++) xs64(&r);
    int t[3]; hl_x_mid(B, &r, t); n = hl_x_final_enum(B, prev, t, 0, w / S, o, n);
  }
  return n;
}
static int hl_v2_fill(u64 B, const int *prev, int algo, u64 seed, int S, double w, HLXo *o, int n, int *sampled, const double *ctr){
  int cid[3], t[3]; HB9Core c9; HB5Core c5; int exact; double mult = S / 32.0;
  HL_FMC(FMC_V2, FMS_CALL, 1);
  if (algo == DEALER_QUICK){
    static BB_TLS HBQo q[HB_QO_CAP]; int smp, nq = hb_qdist(B, HL_HB_MODE, seed + 0x2DULL, HL_QF_N < S ? HL_QF_N : S, q, &smp, mult);
    if (smp) *sampled = 1;
    double wq = 0;
    for (int i = 0; i < nq; i++) if (hl_hb_tray(q[i].c, t)){ n = hl_x_final_enum(B, prev, t, 0, w * q[i].w, o, n); wq += q[i].w; }
    if (1 - wq > 1e-12) HL_FMC(FMC_V2, FMS_UNK, w * (1 - wq));
    return n;
  }
  if (algo == DEALER_CLEAR){ hb_core_clear(B, &c9); exact = c9.n == 3; }
  else { if (ctr) hb_core_guided_c(B, &c5, ctr[0], ctr[1]); else hb_core_guided(B, &c5); exact = c5.ids[0] > 0 && c5.ids[1] > 0 && c5.ids[2] > 0; }
  if (exact){
    const int *x = algo == DEALER_CLEAR ? c9.ids : c5.ids;
    if (!hl_hb_tray(x, t)){ HL_FMC(FMC_V2, FMS_UNK, w); return n; }
    if (algo == DEALER_CLEAR && HL_HIST && hb_ov2(t, prev)){
      *sampled = 1; int NH = hl_fm_n(HL_HIST_N, mult);
      if (NH > HL_HIST_N) HL_FMADD(FMX_HEXTRA, NH - HL_HIST_N);
      for (int m = 0; m < NH; m++){
        HBRng r = {hl_hist_seed(seed + 0x2DULL, m), 0}; int u[3] = {t[0], t[1], t[2]};
        if (hl_hist_apply(B, prev, u, &r, FMC_V2) < 0){ HL_FMC(FMC_V2, FMS_UNK, w / NH); continue; }
        n = hl_x_final_enum(B, prev, u, 0, w / NH, o, n);
      }
      return n;
    }
    return hl_x_final_enum(B, prev, t, 0, w, o, n);
  }
  *sampled = 1; enum { SC = 512 }; int tt[SC][3], k = 0; if (S > SC) S = SC;
  for (int m = 0; m < S; m++){
    HBRng r = {hl_hb_seed(seed + 0x2DULL, algo, m), 0};
    int ok = algo == DEALER_CLEAR ? hb_tail_clear(B, &c9, HL_HB_MODE, &r, cid) : hb_tail_guided(B, &c5, HL_HB_MODE, &r, cid);
    HL_FMC(FMC_V2, FMS_TDRAW, 1);
    if (!ok || !hl_hb_tray(cid, t) || (HL_FM_INJ & 2)){ HL_FMC(FMC_V2, FMS_TFAIL, 1); continue; }
    if (algo == DEALER_CLEAR && hl_hist_apply(B, prev, t, &r, FMC_V2) < 0) continue;
    tt[k][0] = t[0]; tt[k][1] = t[1]; tt[k][2] = t[2]; k++;
  }
  if (k < S) HL_FMC(FMC_V2, FMS_UNK, w * (S - k) / S);
  for (int m = 0; m < k; m++) n = hl_x_final_enum(B, prev, tt[m], 0, HL_FM ? w / S : w / k, o, n);
  return n;
}

static int hl_v2_deals0(u64 B, const int *prev, u64 seed, int S, HLXo *o, int *sampled, int *dealer, const double *ctr);

static int hl_v2_deals(u64 B, const int *prev, u64 seed, int S, HLXo *o, int *sampled, int *dealer, const double *ctr, double *unk){
  int n = hl_v2_deals0(B, prev, seed, S, o, sampled, dealer, ctr);
  if (unk) *unk = 0;


  if (HL_FMON && (S > 0 || !*sampled)){
    double sw = 0; for (int i = 0; i < n; i++) sw += o[i].w;
    double def = 1 - sw; if (def < 1e-12) def = 0;
    HL_FMADD(FMX_V2N, 1); HL_FMADD(FMX_V2DEF, def);
    if (def > HL_FMS[FMX_V2DEFMAX]){
      BB_OMP_CRITICAL_HLFM
      { if (def > HL_FMS[FMX_V2DEFMAX]) HL_FMS[FMX_V2DEFMAX] = def; }
    }
    if (HL_FM && unk) *unk = def;
  }
  return n;
}
static int hl_v2_deals0(u64 B, const int *prev, u64 seed, int S, HLXo *o, int *sampled, int *dealer, const double *ctr){
  hb_init();
  double w = bb_hl_weight(B); int n = 0; *sampled = 0; *dealer = 0;
  if (w > 310 && w <= 430){
    int t5[3], t9[3], ok5 = hl_x_16005(B, t5) == 1; double p5 = ok5 ? HL_VETO_P5 : 0;
    if (p5 > 0){ n = hl_x_final_enum(B, prev, t5, 0, p5, o, n); *dealer = 5; }
    if (p5 < 1){
      if (hl_x_16009n(B, t9) == 1){ n = hl_x_final_enum(B, prev, t9, 0, 1 - p5, o, n); if (!*dealer) *dealer = 9; }
      else { *sampled = 1; n = hl_v2_mid(B, prev, seed, S, 1 - p5, o, n); if (!*dealer) *dealer = 1; }
    }
    return n;
  }
  double p9 = w <= 310 ? HL_VETO_LO9 : HL_VETO_HI9;
  if (p9 > 0){
    if (HL_QF > 0){ n = hl_v2_fill(B, prev, DEALER_CLEAR, seed, S, p9 * (1 - HL_QF), o, n, sampled, NULL); n = hl_v2_fill(B, prev, DEALER_QUICK, seed, S, p9 * HL_QF, o, n, sampled, NULL); }
    else n = hl_v2_fill(B, prev, DEALER_CLEAR, seed, S, p9, o, n, sampled, NULL);
  }
  if (p9 < 1){
    if (w <= 310){ *sampled = 1; n = hl_v2_mid(B, prev, seed, S, 1 - p9, o, n); }
    else n = hl_v2_fill(B, prev, DEALER_GUIDED, seed, S, 1 - p9, o, n, sampled, ctr);
  }
  return n;
}

static double hl_v2_deeper(const G *s2, const St *st2, const int *T, const PLeaf *L, u64 seed, int ku, long *nd, long *nev, int lvl, int dleft, int *nodes);

static double hl_v2_reply(const G *s2, const St *st2, const int *T, u64 seed, int ku, int *nrep, long *nd, long *nev, int lvl, int dleft, int *nodes){
  int tn = omp_get_thread_num() & 63; PCtx *c2; double *q;
  if (lvl == 0){
    if (!R15_C2[tn]){ R15_C2[tn] = malloc(sizeof(PCtx)); pctx_init(R15_C2[tn], 300000, 19); }
    if (!HL_V2_Q) HL_V2_Q = malloc(sizeof(double) * 300000);
    c2 = R15_C2[tn]; q = HL_V2_Q;
  } else {
    if (!HL_V2_CX[lvl]){ HL_V2_CX[lvl] = malloc(sizeof(PCtx)); pctx_init(HL_V2_CX[lvl], 60000, 18); HL_V2_QX[lvl] = malloc(sizeof(double) * 60000); }
    c2 = HL_V2_CX[lvl]; q = HL_V2_QX[lvl];
  }
  G s3 = *s2;
  int n2 = plan_enum(c2, &R15_P, &s3, T, 3);
  *nrep = n2;
  if (!n2) return -1.0;
  const int *save = R18_HT_TRAY; R18_HT_TRAY = T;
  for (int i = 0; i < n2; i++) q[i] = r18_q(c2, &c2->L[i]);
  R18_HT_TRAY = save;
  enum { KC = 128 }; u64 seen[KC]; int ns = 0, K = HL_VETO2_K < 1 ? 1 : HL_VETO2_K > KC ? KC : HL_VETO2_K;
  int N = HL_VETO2_N > 0 ? HL_VETO2_N : HL_VETO_N; double best = 2.0;
  while (ns < K){
    int b = -1; for (int i = 0; i < n2; i++) if (q[i] > -1e300 && (b < 0 || q[i] > q[b])) b = i;
    if (b < 0) break;
    u64 bd = c2->L[b].board; q[b] = -1e301;
    int dup = 0; for (int j = 0; j < ns; j++) if (seen[j] == bd){ dup = 1; break; }
    if (dup) continue;
    seen[ns++] = bd;
    double rv[2], cb[2]; int smp;
    if (st2) hl_lastc(st2, T, 3, &c2->L[b], cb);
    hl_v_risk2(bd, T, seed + 0x2DEA1ULL, N, &smp, nd, rv, st2 ? cb : NULL); (*nev)++;
    double val = rv[ku];
    if (val <= 0 && dleft > 0 && lvl + 1 < 8 && *nodes > 0) val += hl_v2_deeper(s2, st2, T, &c2->L[b], seed, ku, nd, nev, lvl, dleft, nodes);
    if (val < best) best = val;
    if (best <= 0) break;
  }
  return best;
}

static double hl_v2_deeper(const G *s2, const St *st2, const int *T, const PLeaf *L, u64 seed, int ku, long *nd, long *nev, int lvl, int dleft, int *nodes){
  HLXo o[HL_XO_CAP]; int smp, dealer; double cb[2]; St st3;
  if (st2) st3 = hl_lastc(st2, T, 3, L, cb);
  double unk = 0; int n = hl_v2_deals(L->board, T, seed, 0, o, &smp, &dealer, st2 ? cb : NULL, &unk);
  if (smp || n < 1 || n > 48) return 0;
  G s3 = r15_replay(*s2, T, L); double acc = 0;
  for (int i = 0; i < n && *nodes > 0; i++){
    int T2[3] = {o[i].t[0], o[i].t[1], o[i].t[2]}, nr = 0; (*nodes)--;
    double m = hl_v2_reply(&s3, st2 ? &st3 : NULL, T2, seed, ku, &nr, nd, nev, lvl + 1, dleft - 1, nodes);
    acc += o[i].w * (m < 0 ? 1.0 : m);
  }
  if (unk > 0){ HL_FMADD(FMX_V2UNK, unk); acc += unk; }
  return acc;
}
typedef struct { double d2; int sampled, dealer, nout, live, minrep; double unk; } HLV2R;
static void hl_v2_eval(const HLVc *v, const int *prev, PCtx *c, u64 seed, int S, int ku, int depth, HLV2R *R, long *nd, long *nev){
  static HLXo o[HL_XO_CAP]; int smp, dealer; double unk = 0;
  int n = hl_v2_deals(v->b, prev, seed, S, o, &smp, &dealer, HL_VC(v), &unk);
  G s2 = r15_replay(HL_V2_S, HL_V2_IDS, &c->L[v->i]); const St *st2 = HL_LASTC ? &v->st : NULL;
  double acc = 0; long ndl = 0, nevl = 0; int minrep = 1 << 30, live = 0;
  #pragma omp parallel for schedule(dynamic) reduction(+:acc, ndl, nevl, live) reduction(min:minrep) if(n > 1)
  for (int i = 0; i < n; i++){
    int T[3] = {o[i].t[0], o[i].t[1], o[i].t[2]}, nrep = 0; long a = 0, b = 0;
    int nodes = HL_VETO2_NODES;
    double m = hl_v2_reply(&s2, st2, T, seed, ku, &nrep, &a, &b, 0, depth - 2, &nodes);
    ndl += a; nevl += b;
    if (m < 0) continue;
    live++; if (nrep < minrep) minrep = nrep;
    acc += o[i].w * m;
  }
  if (unk > 0){ HL_FMADD(FMX_V2UNK, unk); acc += unk; }
  R->d2 = acc; R->sampled = smp; R->dealer = dealer; R->nout = n; R->live = live; R->minrep = live ? minrep : 0; R->unk = unk;
  *nd += ndl; *nev += nevl;
}

static int hl_veto2(HLVc *V, int nv, int ib, int win, int ku, const int *prev, PCtx *c, u64 seed, long *nd, double qbi){
  double t0 = hl_now(); memset(HL_V2LAST, 0, sizeof HL_V2LAST);
  enum { CAP = 128 }; double d2[CAP]; char ev[CAP], s2[CAP]; HLV2R R; long nev = 0, nout = 0; int neval = 0, capped = 0;
  for (int j = 0; j < nv; j++){ d2[j] = 0; ev[j] = 0; s2[j] = 0; }
  #define HL_V2_EVAL(j) do { \
    if (!hl_v2_checked(V[j].b)){ d2[j] = 0; ev[j] = 2; R.sampled = R.dealer = R.nout = R.live = R.minrep = 0; } \
    else { hl_v2_eval(&V[j], prev, c, seed, HL_VETO2_S, ku, HL_VETO2_DEPTH, &R, nd, &nev); d2[j] = R.d2; ev[j] = 1; s2[j] = R.sampled; nout += R.nout; neval++; } } while (0)
  #define HL_V2_KEY(j) (V[j].r[ku] + d2[j] <= HL_VETO2_EPS ? 0.0 : V[j].r[ku] + d2[j])
  double unkb[CAP]; for (int j = 0; j < nv; j++) unkb[j] = 0;
  HL_V2_EVAL(win); unkb[win] = ev[win] == 1 ? R.unk : 0;
  HL_V2LAST[0] = 1; HL_V2LAST[2] = d2[win]; HL_V2LAST[10] = hl_v2_band(V[win].b); HL_V2LAST[13] = V[win].r[ku] + d2[win];
  HL_V2LAST[15] = R.sampled; HL_V2LAST[16] = ev[win] == 2; HL_V2LAST[17] = R.minrep; HL_V2LAST[19] = R.dealer; HL_V2LAST[27] = R.live;
  int w6 = win;
  if (d2[win] > HL_VETO2_EPS){
    int ord[CAP], no = 0;
    for (int j = 0; j < nv; j++) if (j != win) ord[no++] = j;
    for (int a = 1; a < no; a++){ int x = ord[a], b = a;
      while (b > 0 && (V[ord[b-1]].r[ku] > V[x].r[ku] || (V[ord[b-1]].r[ku] == V[x].r[ku] && V[ord[b-1]].q < V[x].q))){ ord[b] = ord[b-1]; b--; }
      ord[b] = x; }
    double best = HL_V2_KEY(win);
    for (int a = 0; a < no && best > 0; a++){
      int j = ord[a];
      if (V[j].r[ku] >= best) break;
      if (neval >= HL_VETO2_C){ capped = 1; break; }
      HL_V2_EVAL(j); unkb[j] = ev[j] == 1 ? R.unk : 0;
      double k = HL_V2_KEY(j); if (k < best){ best = k; w6 = j; }
    }
    for (int round = 0; round < 8 && w6 != win; round++){
      int again = 0;
      if (V[w6].sampled == 1){ hl_v_recheck(&V[w6], prev, seed, nd); again = 1; }
      if (s2[w6] == 1){
        HLV2R R4; hl_v2_eval(&V[w6], prev, c, seed ^ 0x5A5A5A5AULL, 4 * HL_VETO2_S, ku, HL_VETO2_DEPTH, &R4, nd, &nev);
        d2[w6] = (d2[w6] + 4 * R4.d2) / 5; s2[w6] = 2; nout += R4.nout; again = 1;
      }
      if (!again) break;
      int b = win; double kb = HL_V2_KEY(win);
      for (int a = 0; a < no; a++){ int j = ord[a]; if (!ev[j]) continue; double k = HL_V2_KEY(j); if (k < kb){ kb = k; b = j; } }
      w6 = b;
    }
  }
  int nsafe = 0; for (int j = 0; j < nv; j++) if (ev[j] && HL_V2_KEY(j) <= 0) nsafe++;
  HL_V2LAST[1] = neval; HL_V2LAST[3] = d2[w6]; HL_V2LAST[4] = w6 != win; HL_V2LAST[5] = V[win].q - V[w6].q; HL_V2LAST[6] = nsafe == 0;
  HL_V2LAST[11] = hl_v2_band(V[w6].b); HL_V2LAST[12] = V[w6].r[ku]; HL_V2LAST[14] = V[w6].r[ku] + d2[w6]; HL_V2LAST[18] = capped;
  HL_V2LAST[25] = w6 != ib; HL_V2LAST[26] = bb_hl_weight(V[w6].b); HL_V2LAST[28] = V[win].q; HL_V2LAST[29] = V[w6].q; HL_V2LAST[31] = qbi;
  HL_V2LAST[7] = 1000.0 * (hl_now() - t0);
  if (HL_FM){ HL_V2LAST[34] = unkb[win]; HL_V2LAST[35] = unkb[w6]; }
  HL_V2B[0] = V[ib].b; HL_V2B[1] = HL_V2_BASE_I >= 0 ? c->L[HL_V2_BASE_I].board : 0; HL_V2B[2] = V[win].b; HL_V2B[3] = V[w6].b;

  HL_V2LAST[20] = HL_V2LAST[22] = HL_V2LAST[23] = -1;
  if (HL_V2_BASE_I >= 0){
    u64 b0 = c->L[HL_V2_BASE_I].board; int jb = -1;
    for (int j = 0; j < nv; j++) if (V[j].b == b0){ jb = j; break; }
    HL_V2LAST[21] = b0 != V[ib].b; HL_V2LAST[24] = hl_v2_band(b0);
    if (jb >= 0){ HL_V2LAST[20] = V[jb].r[ku]; HL_V2LAST[30] = V[jb].q; }
    if (HL_VETO2_DIAG){
      HLVc tmp; long nd2 = 0, ne2 = 0; HLV2R Rd;
      if (jb < 0){ tmp.i = HL_V2_BASE_I; tmp.b = b0; tmp.q = 0; if (HL_LASTC) tmp.st = hl_lastc(&HL_V2_ST, HL_V2_IDS, HL_V2_NT, &c->L[HL_V2_BASE_I], tmp.c);
        hl_v_risk2(b0, prev, seed, HL_VETO_N, &tmp.sampled, &nd2, tmp.r, HL_VC(&tmp)); HL_V2LAST[20] = tmp.r[ku]; }
      const HLVc *vb = jb >= 0 ? &V[jb] : &tmp;
      if (jb >= 0 && ev[jb] == 1) HL_V2LAST[22] = d2[jb];
      else if (hl_v2_checked(b0)){ hl_v2_eval(vb, prev, c, seed, HL_VETO2_S, ku, HL_VETO2_DEPTH, &Rd, &nd2, &ne2); HL_V2LAST[22] = Rd.d2; }
      if (ev[ib] == 1) HL_V2LAST[23] = d2[ib];
      else if (jb == ib) HL_V2LAST[23] = HL_V2LAST[22];
      else if (hl_v2_checked(V[ib].b)){ hl_v2_eval(&V[ib], prev, c, seed, HL_VETO2_S, ku, HL_VETO2_DEPTH, &Rd, &nd2, &ne2); HL_V2LAST[23] = Rd.d2; }
      HL_V2LAST[32] = HL_V2LAST[2];
      if (HL_VETO2_DEPTH > 2 && ev[win] == 1){ hl_v2_eval(&V[win], prev, c, seed, HL_VETO2_S, ku, 2, &Rd, &nd2, &ne2); HL_V2LAST[32] = Rd.d2; }
    }
  }
  if (HL_VETO2_DIAG && HL_V2_PROBE){
    memset(HL_V2P, 0, sizeof HL_V2P);
    for (int j = 0; j < nv; j++) if (V[j].b == HL_V2_PROBE){
      HLV2R Rp; long nd2 = 0, ne2 = 0; hl_v2_eval(&V[j], prev, c, seed, HL_VETO2_S, ku, HL_VETO2_DEPTH, &Rp, &nd2, &ne2);
      HL_V2P[0] = 1; HL_V2P[1] = V[j].r[ku]; HL_V2P[2] = Rp.d2; HL_V2P[3] = Rp.sampled; HL_V2P[4] = Rp.live; HL_V2P[5] = Rp.minrep; HL_V2P[6] = V[j].q; HL_V2P[7] = Rp.dealer;
      break;
    }
  }
  #undef HL_V2_EVAL
  #undef HL_V2_KEY
  HL_V2LAST[8] = nout; HL_V2LAST[9] = nev; HL_V2LAST[33] = HL_VETO2_DEPTH; if (!HL_VETO2_DIAG) HL_V2LAST[32] = HL_V2LAST[2];
  return w6;
}

static int hl_veto(const int *prev, int npieces, PCtx *c, const R18Cand *cand, int nl, int bi, u64 seed, double *bestv){
  double t0 = hl_now(); memset(HL_VLAST, 0, sizeof HL_VLAST); HL_VLAST[0] = 1; HL_FMADD(FMX_DEC, 1); HL_VLAST[12] = npieces < 3; HL_VLAST[23] = npieces;
  HL_V2LAST[0] = 0;
  R18Cand *srt = malloc(sizeof(R18Cand) * nl); memcpy(srt, cand, sizeof(R18Cand) * nl);
  qsort(srt, nl, sizeof(R18Cand), hl_v_cmp);
  double qbi = 0; for (int k = 0; k < nl; k++) if (srt[k].i == bi){ qbi = srt[k].q; break; }
  enum { CAP = 128 }; HLVc V[CAP]; int nv = 0;
  int bestfill[65]; for (int f = 0; f <= 64; f++) bestfill[f] = -1;
  int haveclear = 0, top = 0;
  for (int k = 0; k < nl && nv < CAP; k++){
    PLeaf *L = &c->L[srt[k].i]; u64 b = L->board; int dup = 0;
    for (int j = 0; j < nv; j++) if (V[j].b == b){ dup = 1; break; }
    if (dup) continue;
    int f = __builtin_popcountll(b), want = 0;
    if (top < HL_VETO_K){ want = 1; top++; }
    if (bestfill[f] < 0){ want = 1; bestfill[f] = k; }
    if (!haveclear && L->lines > 0){ want = 1; haveclear = 1; }
    if (srt[k].i == bi) want = 1;
    if (!want) continue;
    V[nv].i = srt[k].i; V[nv].q = srt[k].q; V[nv].b = b; nv++;
  }
  int ib = -1; u64 bb = c->L[bi].board;
  for (int j = 0; j < nv; j++) if (V[j].b == bb){ ib = j; break; }
  if (ib < 0 && nv < CAP){ V[nv].i = bi; V[nv].q = qbi; V[nv].b = bb; ib = nv++; }
  free(srt);
  long nd = 0;
  if (HL_LASTC) for (int j = 0; j < nv; j++) V[j].st = hl_lastc(&HL_V2_ST, HL_V2_IDS, HL_V2_NT, &c->L[j == ib ? bi : V[j].i], V[j].c);
  for (int j = 0; j < nv; j++) hl_v_risk2(V[j].b, prev, seed, HL_VETO_N, &V[j].sampled, &nd, V[j].r, HL_VC(&V[j]));
  int ku = HL_VETO_MAX ? 1 : 0, ko = 1 - ku;
  int win = hl_v_decide(V, nv, ib, ku, prev, seed, &nd), wo = hl_v_decide(V, nv, ib, ko, prev, seed, &nd);
  int nz = 0, nzo = 0; double rmin = 1;
  for (int j = 0; j < nv; j++){ nz += V[j].r[ku] == 0; nzo += V[j].r[ko] == 0; if (V[j].r[ku] < rmin) rmin = V[j].r[ku]; }
  HL_VLAST[1] = nv; HL_VLAST[2] = V[ib].r[ku]; HL_VLAST[3] = V[win].r[ku]; HL_VLAST[4] = win != ib; HL_VLAST[5] = win == ib ? 0 : qbi - V[win].q;
  HL_VLAST[6] = nz == 0; HL_VLAST[8] = rmin; HL_VLAST[9] = nz;
  double wb = bb_hl_weight(V[ib].b), ww = bb_hl_weight(V[win].b);
  HL_VLAST[10] = wb <= 310 ? 0 : wb <= 430 ? 1 : 2; HL_VLAST[11] = ww <= 310 ? 0 : ww <= 430 ? 1 : 2; HL_VLAST[13] = nd;
  HL_VLAST[14] = wb; HL_VLAST[15] = ww; HL_VLAST[16] = ku;
  HL_VLAST[17] = V[ib].r[ko]; HL_VLAST[18] = V[wo].r[ko]; HL_VLAST[19] = wo != ib; HL_VLAST[20] = wo == ib ? 0 : qbi - V[wo].q;
  HL_VLAST[21] = nzo == 0; HL_VLAST[22] = wo == win;
  HL_VLAST[7] = 1000.0 * (hl_now() - t0);
  if (HL_VETO2) win = hl_veto2(V, nv, ib, win, ku, prev, c, seed, &nd, qbi);
  if (win == ib) return bi;
  *bestv = V[win].q;
  return V[win].i;
}

double bb_hl_veto_risk(u64 B, const int *ids, u64 seed, int N, int *sampled){ long nd = 0; int smp; double r[2]; hl_v_risk2(B, ids, seed, N, &smp, &nd, r, NULL); if (sampled) *sampled = smp; return r[0]; }
void bb_hl_veto_risk2(u64 B, const int *ids, u64 seed, int N, double *r){ long nd = 0; int smp; hl_v_risk2(B, ids, seed, N, &smp, &nd, r, NULL); }

static int hl_ms_eq(const int *a, const int *b){
  int x[3] = {a[0], a[1], a[2]}, y[3] = {b[0], b[1], b[2]};
  for (int i = 0; i < 3; i++) for (int j = i + 1; j < 3; j++){ if (x[j] < x[i]){ int z = x[i]; x[i] = x[j]; x[j] = z; } if (y[j] < y[i]){ int z = y[i]; y[i] = y[j]; y[j] = z; } }
  return x[0] == y[0] && x[1] == y[1] && x[2] == y[2];
}
void bb_hl_deal_match(u64 B, const int *prev, u64 seed, int S, const double *ctr, const int *t, double *out){
  static HLXo o[HL_XO_CAP]; int smp, dealer, n = hl_v2_deals(B, prev, seed, S, o, &smp, &dealer, ctr, NULL);
  double m = 0, w = 0, d = 0;
  for (int i = 0; i < n; i++){ w += o[i].w; if (hl_ms_eq(o[i].t, t)) m += o[i].w; int u[3] = {o[i].t[0], o[i].t[1], o[i].t[2]}; if (!r15_placeable(B, u, 3)) d += o[i].w; }
  out[0] = w > 0 ? m / w : 0; out[1] = smp; out[2] = n; out[3] = w; out[4] = w > 0 ? d / w : 0;
}

void bb_hl_deal_unk(u64 B, const int *prev, u64 seed, int S, const double *ctr, double *out){
  static HLXo o[HL_XO_CAP]; int smp, dealer; double unk = 0, w = 0; int n = hl_v2_deals(B, prev, seed, S, o, &smp, &dealer, ctr, &unk);
  for (int i = 0; i < n; i++) w += o[i].w;
  out[0] = n; out[1] = w; out[2] = unk; out[3] = smp;
}

int bb_hl_gd_deal_test(u64 B, const int *prev, u64 seed, int *t){
  u64 r = (seed + 0x51ED27ULL) * 0x9E3779B97F4A7C15ULL; for (int z = 0; z < 4; z++) xs64(&r);
  hb_qinit(); return hl_gd_deal(B, prev, &r, t, NULL);
}

void bb_hl_hb_value_test(u64 B, const long *state, const int *ids, u64 seed, double *out){
  G s; memset(&s, 0, sizeof s); s.board = B;
  s.score = state[0]; s.combo = (int)state[1]; s.blanks = (int)state[2]; s.remembered = (int)state[3]; s.pending = (int)state[4];
  s.waiting = (int)state[5]; s.guard = (int)state[6]; s.R = (int)state[8]; s.round = (int)state[10]; s.storage = 1;
  int ok; double v = hl_hb_value(s, B, ids, seed, &ok); out[0] = ok; out[1] = v;
}

void bb_hl_veto_risk2c(u64 B, const int *ids, u64 seed, int N, const double *ctr, double *r){ long nd = 0; int smp; hl_v_risk2(B, ids, seed, N, &smp, &nd, r, ctr); }
static int r18_choose(G s, const int *ids, int n, u64 seed, int *out, double *outv){
  if (!R15_C){ R15_C = malloc(sizeof(PCtx)); pctx_init(R15_C, 600000, 20); }
  PCtx *c = R15_C;
  int nl = plan_enum(c, &R15_P, &s, ids, n);
  if (nl == 0) return 0;
  R18Cand *cand = malloc(sizeof(R18Cand) * nl);
  R18_HT_TRAY = n == 3 ? ids : NULL;
  for (int i = 0; i < nl; i++){ cand[i].i = i; cand[i].q = r18_q(c, &c->L[i]); }
  int K = R18_K < nl ? R18_K : nl;
  if (K > 1 && (R18_DD > 0 || R18_DE > 0)){

    for (int k = 0; k < K; k++){ int b = k; for (int j = k + 1; j < nl; j++) if (cand[j].q > cand[b].q) b = j; R18Cand t = cand[k]; cand[k] = cand[b]; cand[b] = t; }
    for (int k = 0; k < K; k++){
      PLeaf *L = &c->L[cand[k].i]; double pen = 0;
      if (R18_DD > 0 && __builtin_popcountll(L->board) >= 12){
        D18B bi; d18_board(L->board, &bi); u64 r = (seed + 1) * 0x9E3779B97F4A7C15ULL ^ (L->board * 0xD6E8FEB86659FD93ULL); for (int z = 0; z < 3; z++) xs64(&r);
        pen += R18_DD * 1000.0 * d18_pimp(&R18_D, &bi, &r, R18_NC);
      }
      if (R18_DE > 0 && L->n == 3){
        R18Mv pl[3]; for (int d = 0; d < 3; d++){ pl[d].idx = L->mv[d][0]; pl[d].b = L->mv[d][1]; }
        r18_robust_order(s.board, s, ids, pl);
        int ord[3] = {pl[0].idx, pl[1].idx, pl[2].idx}, pos[3] = {pl[0].b, pl[1].b, pl[2].b};
        pen += R18_DE * 1000.0 * R18_EPS * 3 * plan_fragility(s.board, ids, 3, ord, pos, NULL);
      }
      cand[k].q -= pen;
    }
  }
  int rescored = K > 1 && (R18_DD > 0 || R18_DE > 0), lim = rescored ? K : nl;
  int best = 0; for (int k = 1; k < lim; k++) if (cand[k].q > cand[best].q) best = k;
  double bestv = cand[best].q; int bi = cand[best].i;
  HL_V2_BASE_I = bi;
  int steer = (HL_GD || HL_CW != 0 || HL_PIN_N) && HL_SG && HL_ON && HL_NCAT && n == 3 && lim > 1;
  memset(HL_SGLAST, 0, sizeof HL_SGLAST);
  R18Cand *c0 = NULL; int bi0 = bi; double bv0 = bestv;
  if (steer){ HL_SGSTAT[0]++; c0 = malloc(sizeof(R18Cand) * nl); memcpy(c0, cand, sizeof(R18Cand) * nl); }
  if (HL_ON && HL_NCAT && n == 3 && lim > 1) hl_rerank(s, ids, c, cand, lim, best, seed, &bi, &bestv);
  if (HL_PIN_N && HL_ON && HL_NCAT && n == 3) for (int i = 0; i < nl; i++){
    const PLeaf *P = &c->L[i]; if (P->n != HL_PIN_N) continue;
    int eq = 1; for (int d = 0; d < P->n; d++) if (P->mv[d][0] != HL_PIN_MV[d][0] || P->mv[d][1] != HL_PIN_MV[d][1]) eq = 0;
    if (eq){ bi = i; for (int k = 0; k < nl; k++) if (cand[k].i == i){ bestv = cand[k].q; break; } break; }
  }
  if (HL_VETO && HL_ON && HL_NCAT){
    HL_V2_S = s; HL_V2_IDS = ids;
    if (HL_LASTC){ HL_V2_NT = n; if (HL_ST_OK) HL_V2_ST = hl_st_in(s.board, HL_ST_IN); else { memset(&HL_V2_ST, 0, sizeof HL_V2_ST); HL_V2_ST.board = s.board; } }
    bi = hl_veto(n == 3 ? ids : NULL, n, c, cand, nl, bi, seed, &bestv);
    if (steer){
      double rn = HL_V2LAST[0] ? HL_V2LAST[12] : HL_VLAST[3], dn = HL_V2LAST[0] ? HL_V2LAST[3] : 0;
      HL_SGLAST[0] = 1; HL_SGLAST[2] = HL_SGLAST[6] = HL_SGLAST[7] = -1; HL_SGLAST[4] = rn; HL_SGLAST[5] = dn;
      if (HL_SG >= 2 || rn > 0 || dn > 0){
        double ts = hl_now();
        double vl1[24], v21[40]; memcpy(vl1, HL_VLAST, sizeof vl1); memcpy(v21, HL_V2LAST, sizeof v21);
        int gd = HL_GD; double cw = HL_CW; HL_GD = 0; HL_CW = 0;
        hl_rerank(s, ids, c, c0, lim, best, seed, &bi0, &bv0);
        HL_GD = gd; HL_CW = cw;
        int bo = hl_veto(ids, n, c, c0, nl, bi0, seed, &bv0);
        double ro = HL_V2LAST[0] ? HL_V2LAST[12] : HL_VLAST[3], dd = HL_V2LAST[0] ? HL_V2LAST[3] : 0;
        HL_SGSTAT[3]++; HL_SGLAST[1] = 1; HL_SGLAST[6] = ro; HL_SGLAST[7] = dd;
        int same_board = c->L[bi].board == c->L[bo].board, how = 0;
        if (bo != bi){
          how = 3;
          if (same_board){ double cn[2], co[2]; St st0; memset(&st0, 0, sizeof st0); st0.board = s.board; if (HL_ST_OK) st0 = hl_st_in(s.board, HL_ST_IN);
            hl_lastc(&st0, ids, n, &c->L[bi], cn); hl_lastc(&st0, ids, n, &c->L[bo], co); how = cn[0] == co[0] && cn[1] == co[1] ? 1 : 2; }
        }
        HL_SGLAST[2] = how;
        if (HL_SG_X13C ? !same_board : bo != bi){
          HL_SGSTAT[1]++; if (same_board) HL_SGSTAT[4]++;
          if (rn <= ro && dn <= dd){ memcpy(HL_VLAST, vl1, sizeof vl1); memcpy(HL_V2LAST, v21, sizeof v21); }
          else { HL_SGSTAT[2]++; HL_SGLAST[3] = 1; if (same_board){ HL_SGSTAT[5]++; HL_SGLAST[9] = 1; } bi = bo; bestv = bv0; }
        } else { memcpy(HL_VLAST, vl1, sizeof vl1); memcpy(HL_V2LAST, v21, sizeof v21); }
        HL_SGLAST[8] = 1000.0 * (hl_now() - ts);
      }
    }
  }
  free(c0);
  free(cand);
  PLeaf *L = &c->L[bi];
  for (int d = 0; d < 3; d++){
    if (d < L->n){ out[3*d] = L->mv[d][0]; out[3*d+1] = L->mv[d][1] & 7; out[3*d+2] = L->mv[d][1] >> 3; }
    else out[3*d] = out[3*d+1] = out[3*d+2] = -1;
  }
  if (outv) *outv = bestv;
  return L->n;
}
int bb_hl_leaves(u64 board, const long *state, const int *ids, int n, int cap, int *mv, u64 *boards, int *br){
  static PCtx *C = NULL; if (!C){ C = malloc(sizeof(PCtx)); pctx_init(C, 600000, 20); }
  G s; memset(&s, 0, sizeof s); s.board = board;
  s.score = state[0]; s.combo = (int)state[1]; s.blanks = (int)state[2]; s.remembered = (int)state[3]; s.pending = (int)state[4];
  s.waiting = (int)state[5]; s.guard = (int)state[6]; s.R = (int)state[8]; s.round = (int)state[10]; s.storage = 1;
  int nl = plan_enum(C, &R15_P, &s, ids, n), k = nl < cap ? nl : cap;
  for (int i = 0; i < k; i++){
    const PLeaf *L = &C->L[i]; boards[i] = L->board; br[2*i] = L->blanks; br[2*i+1] = L->R;
    for (int d = 0; d < 3; d++){ if (d < L->n){ mv[9*i+3*d] = L->mv[d][0]; mv[9*i+3*d+1] = L->mv[d][1] & 7; mv[9*i+3*d+2] = L->mv[d][1] >> 3; } else mv[9*i+3*d] = mv[9*i+3*d+1] = mv[9*i+3*d+2] = -1; }
  }
  return nl;
}
static void r18_param(const char *name, double v){
  if (!strcmp(name, "r18_dd")) R18_DD = v; else if (!strcmp(name, "r18_de")) R18_DE = v; else if (!strcmp(name, "r18_k")) R18_K = (int)v;
  else if (!strcmp(name, "r18_nc")) R18_NC = (int)v; else if (!strcmp(name, "r18_eps")) R18_EPS = v; else if (!strcmp(name, "r18_db")) R18_DB = v;
  else if (!strcmp(name, "r18")) R18_ON = R18_WR && v != 0;
  else if (!strcmp(name, "hl")) HL_ON = v != 0;
  else if (!strcmp(name, "hl_k")) HL_K = v < 1 ? 1 : v > 64 ? 64 : (int)v;
  else if (!strcmp(name, "hl_m")) HL_M = v < 0 ? 0 : v > 256 ? 256 : (int)v;
  else if (!strcmp(name, "hl_prep")) HL_PREP = v < 0 ? 0 : v > 1 ? 1 : v;
  else if (!strcmp(name, "hl_prep_same")) HL_PREP_SAME = v < 0 ? 0 : v > 1 ? 1 : v;
  else if (!strcmp(name, "hl_ds")) HL_DS = v < 0 ? 0 : v;
  else if (!strcmp(name, "hl_mix")) HL_MIX = v;
  else if (!strcmp(name, "hl_dead")) HL_DEAD = v;
  else if (!strcmp(name, "hl_budget")) HL_BUDGET = v < 0 ? 0 : v;
  else if (!strcmp(name, "hl_gate")) HL_GATE = v;
  else if (!strcmp(name, "hl_ent")) HL_ENT_TRIES = v < 0 ? 0 : v > 64 ? 64 : (int)v;
  else if (!strcmp(name, "hl_dealer")) HL_DEALER = v != 0;
  else if (!strcmp(name, "hl_exact")) HL_EXACT = v != 0;
  else if (!strcmp(name, "hl_x_hz")) HL_X_HZ = v != 0;
  else if (!strcmp(name, "hl_xmix")) HL_XMIX = v < 0 ? 0 : v > 1 ? 1 : v;
  else if (!strcmp(name, "hl_x_p5")) HL_X_P5 = v < 0 ? 0 : v > 1 ? 1 : v;
  else if (!strcmp(name, "hl_hb")) HL_HB = v != 0;
  else if (!strcmp(name, "hl_veto")) HL_VETO = v != 0;
  else if (!strcmp(name, "hl_veto_n")) HL_VETO_N = v < 16 ? 16 : v > 100000 ? 100000 : (int)v;
  else if (!strcmp(name, "hl_veto_k")) HL_VETO_K = v < 1 ? 1 : v > 120 ? 120 : (int)v;
  else if (!strcmp(name, "hl_veto_max")) HL_VETO_MAX = v != 0;
  else if (!strcmp(name, "hl_veto_lo9")) HL_VETO_LO9 = v < 0 ? 0 : v > 1 ? 1 : v;
  else if (!strcmp(name, "hl_veto_hi9")) HL_VETO_HI9 = v < 0 ? 0 : v > 1 ? 1 : v;
  else if (!strcmp(name, "hl_veto_p5")) HL_VETO_P5 = v < 0 ? 0 : v > 1 ? 1 : v;
  else if (!strcmp(name, "hl_veto2")) HL_VETO2 = v != 0;
  else if (!strcmp(name, "hl_veto2_s")) HL_VETO2_S = v < 1 ? 1 : v > 512 ? 512 : (int)v;
  else if (!strcmp(name, "hl_veto2_k")) HL_VETO2_K = v < 1 ? 1 : v > 128 ? 128 : (int)v;
  else if (!strcmp(name, "hl_veto2_n")) HL_VETO2_N = v < 0 ? 0 : v > 100000 ? 100000 : (int)v;
  else if (!strcmp(name, "hl_veto2_c")) HL_VETO2_C = v < 1 ? 1 : v > 128 ? 128 : (int)v;
  else if (!strcmp(name, "hl_veto2_bands")) HL_VETO2_BANDS = (int)v & 7;
  else if (!strcmp(name, "hl_veto2_lo_w")) HL_VETO2_LO_W = v < 0 ? 0 : v;
  else if (!strcmp(name, "hl_veto2_eps")) HL_VETO2_EPS = v < 0 ? 0 : v;
  else if (!strcmp(name, "hl_veto2_diag")) HL_VETO2_DIAG = v != 0;
  else if (!strcmp(name, "hl_veto2_depth")) HL_VETO2_DEPTH = v < 2 ? 2 : v > 8 ? 8 : (int)v;
  else if (!strcmp(name, "hl_veto2_nodes")) HL_VETO2_NODES = v < 1 ? 1 : v > 4096 ? 4096 : (int)v;
  else if (!strcmp(name, "hl_hb_n")) HL_HB_N = v < 1 ? 1 : v > 64 ? 64 : (int)v;
  else if (!strcmp(name, "hl_hb_p9")) HL_HB_P9 = v < 0 ? 0 : v > 1 ? 1 : v;
  else if (!strcmp(name, "hl_hb_mode")) HL_HB_MODE = v != 0;
  else if (!strcmp(name, "hl_qf")) HL_QF = v < 0 ? 0 : v > 1 ? 1 : v;
  else if (!strcmp(name, "hl_qf_n")) HL_QF_N = v < 1 ? 1 : v > 512 ? 512 : (int)v;
  else if (!strcmp(name, "hl_lastc")) HL_LASTC = v != 0;
  else if (!strcmp(name, "hl_cw")) HL_CW = v;
  else if (!strcmp(name, "hl_gd")) HL_GD = v != 0;
  else if (!strcmp(name, "hl_sg")) HL_SG = v < 0 ? 0 : v > 2 ? 2 : (int)v;
  else if (!strcmp(name, "hl_sg_x13c")) HL_SG_X13C = v != 0;
  else if (!strcmp(name, "hl_sg_test_rc")) HL_SG_TRC = v < 0 ? 0 : v;
  else if (!strcmp(name, "hl_gd_qf")) HL_GD_QF = v < 0 ? 0 : v > 1 ? 1 : v;
  else if (!strcmp(name, "hl_gd_hi9")) HL_GD_HI9 = v < 0 ? 0 : v > 1 ? 1 : v;
  else if (!strcmp(name, "hl_qsmall")) HL_QSMALL = v != 0;
  else if (!strcmp(name, "hl_qsmall_n")) HL_QSMALL_N = v < 1 ? 1 : v > 64 ? 64 : (int)v;
  else if (!strcmp(name, "hl_hist")) HL_HIST = v != 0;
  else if (!strcmp(name, "hl_hist_n")) HL_HIST_N = v < 1 ? 1 : v > 64 ? 64 : (int)v;
  else if (!strcmp(name, "hl_fm")) HL_FM = v != 0;
  else if (!strcmp(name, "hl_fm_scale")) HL_FM_SCALE = v != 0;
  else if (!strcmp(name, "hl_fmdiag")) HL_FMDIAG = v != 0;
  else if (!strcmp(name, "hl_fm_inject")) HL_FM_INJ = v < 0 ? 0 : (int)v & 7;
}

#undef placeable

#ifdef __EMSCRIPTEN__
#include <emscripten/emscripten.h>

static int WASM_N = 0;
static int WASM_IDS[NSMAX];

EMSCRIPTEN_KEEPALIVE
int bb_wasm_init(int n, const int *cells_xy, const int *ncells, const double *freq, const int *catalog_ids) {
    WASM_N = n;
    for (int i = 0; i < n && i < NSMAX; i++) WASM_IDS[i] = catalog_ids[i];
    int rc = bb_init(n, cells_xy, ncells, freq);
    if (rc != 0) return rc;
    return bb_hl_set_catalog(catalog_ids, n);
}

EMSCRIPTEN_KEEPALIVE
void bb_wasm_set_weights_f32(const float *wf, int n) {
    double *wd = (double *)malloc((size_t)n * sizeof(double));
    if (!wd) return;
    for (int i = 0; i < n; i++) wd[i] = (double)wf[i];
    bb_set_weights(wd, n);
    free(wd);
}

EMSCRIPTEN_KEEPALIVE
void bb_wasm_set_weights_f64(const double *wd, int n) {
    bb_set_weights(wd, n);
}

EMSCRIPTEN_KEEPALIVE
void bb_wasm_set_param(const char *name, double val) {
    bb_set_param(name, val);
}

EMSCRIPTEN_KEEPALIVE
int bb_wasm_r15_active(void) { return bb_r15_active(); }

EMSCRIPTEN_KEEPALIVE
int bb_wasm_r18_active(void) { return bb_r18_active(); }

EMSCRIPTEN_KEEPALIVE
double bb_wasm_weight(uint32_t lo, uint32_t hi) {
    u64 b = ((u64)hi << 32) | (u64)lo;
    return bb_hl_weight(b);
}

EMSCRIPTEN_KEEPALIVE
void bb_wasm_veto_last(double *out24) {
    bb_hl_veto_last(out24);
}

EMSCRIPTEN_KEEPALIVE
void bb_wasm_veto2_last(double *out) {
    bb_hl_veto2_last(out);
}

EMSCRIPTEN_KEEPALIVE
int bb_wasm_solve(
    uint32_t board_lo, uint32_t board_hi,
    const int32_t *state11,
    const int32_t *shape_indices, int n_pieces,
    uint32_t seed_lo,
    int32_t *moves_out9,
    double *val_out,
    uint32_t *boards_out6,
    int32_t *states_out33
) {
    u64 board = ((u64)board_hi << 32) | (u64)board_lo;
    long st[11];
    for (int i = 0; i < 11; i++) st[i] = (long)state11[i];
    int ids[3] = {0, 0, 0};
    for (int i = 0; i < n_pieces && i < 3; i++) ids[i] = shape_indices[i];
    int out[9] = {0};
    double v = 0.0;
    int placed = bb_choose(board, st, ids, n_pieces, 24, 48, 1.0, -1000.0, (u64)seed_lo, out, &v);
    if (val_out) *val_out = v;
    u64 b = board;
    long cur[11];
    for (int i = 0; i < 11; i++) cur[i] = st[i];
    for (int d = 0; d < placed; d++) {
        int slot = out[3 * d];
        int x = out[3 * d + 1];
        int y = out[3 * d + 2];
        moves_out9[3 * d] = slot;
        moves_out9[3 * d + 1] = x;
        moves_out9[3 * d + 2] = y;
        int si = ids[slot];
        u64 pm = 0;
        int nc = 0;
        if (si >= 0 && si < NS) {
            nc = SCELLS[si];
            pm = SMASK[si] << (8 * y + x);
        }
        u64 nb = 0;
        long nst[11];
        bb_step_export(b, cur, pm, nc, &nb, nst);
        b = nb;
        for (int i = 0; i < 11; i++) {
            cur[i] = nst[i];
            if (states_out33) states_out33[11 * d + i] = (int32_t)nst[i];
        }
        if (boards_out6) {
            boards_out6[2 * d] = (uint32_t)(b & 0xFFFFFFFFu);
            boards_out6[2 * d + 1] = (uint32_t)(b >> 32);
        }
    }
    return placed;
}
#endif
