// golden.c -- the fp_add testbench's DPI golden model, after Decomposable_FU
// tb/fu_fp_add_sub_decomp_golden.c: IEEE-754 add/subtract, round to nearest even.
//   fp64: C double; fp32: C float (the host's IEEE hardware, no flush-to-zero).
//   fp16: both operands converted exactly to double, where their sum is exact (a half-precision sum
//         needs at most 41 significant bits), then rounded once to half precision in software
//         (the source used the F16C intrinsics, which need -mf16c; the Critic passes no C flags).
// NaN results are returned as the host makes them; the testbench maps every NaN to the canonical
// quiet NaN the task specifies.
#include <math.h>
#include <stdint.h>
#include <string.h>

#ifdef __cplusplus
extern "C" {
#endif

uint64_t g_fp64_add(uint64_t a, uint64_t b, int sub) {
  double x, y, r;
  uint64_t o;
  memcpy(&x, &a, 8);
  memcpy(&y, &b, 8);
  if (sub) y = -y;
  r = x + y;
  memcpy(&o, &r, 8);
  return o;
}

uint32_t g_fp32_add(uint32_t a, uint32_t b, int sub) {
  float x, y, r;
  uint32_t o;
  memcpy(&x, &a, 4);
  memcpy(&y, &b, 4);
  if (sub) y = -y;
  r = x + y;
  memcpy(&o, &r, 4);
  return o;
}

static double h2d(uint32_t h) {
  int e = (h >> 10) & 0x1F;
  double m = (double)(h & 0x3FF), v;
  if (e == 0x1F) v = (h & 0x3FF) ? NAN : INFINITY;
  else if (e == 0) v = ldexp(m, -24);
  else v = ldexp(m + 1024.0, e - 25);
  return (h & 0x8000) ? -v : v;
}

// Round a double to half precision, nearest even; overflow -> Inf.
static uint32_t d2h(double x) {
  uint32_t sign = signbit(x) ? 0x8000u : 0u;
  double a = fabs(x), r, v;
  int e, k;
  if (isnan(x)) return 0x7E00u;
  if (isinf(a)) return sign | 0x7C00u;
  if (a == 0.0) return sign;
  frexp(a, &e);              // a = f * 2^e, f in [0.5, 1): the leading bit is 2^(e-1)
  k = e - 1 - 10;            // the quantum: 11 significant bits, never below 2^-24
  if (k < -24) k = -24;
  r = nearbyint(ldexp(a, -k));   // the default rounding mode: nearest even
  v = ldexp(r, k);
  if (v >= 65536.0) return sign | 0x7C00u;
  if (v < ldexp(1.0, -14)) return sign | (uint32_t)r;   // subnormal: k = -24
  frexp(v, &e);
  return sign | (uint32_t)(e - 1 + 15) << 10 | ((uint32_t)ldexp(v, 10 - (e - 1)) - 1024u);
}

uint32_t g_fp16_add(uint32_t a, uint32_t b, int sub) {
  double x = h2d(a & 0xFFFFu), y = h2d(b & 0xFFFFu);
  if (sub) y = -y;
  return d2h(x + y);
}

#ifdef __cplusplus
}
#endif
