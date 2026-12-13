// fma_golden.c -- the fp_fma testbench's golden model (DPI-C): IEEE-754 binary32 fused multiply-add,
// round to nearest even, by the C library's fmaf (one rounding, subnormals kept). Any NaN result is
// returned as the canonical quiet NaN 0x7FC00000.
#include <math.h>
#include <stdint.h>
#include <string.h>

#ifdef __cplusplus
extern "C" {
#endif

uint32_t fma_golden(uint32_t a, uint32_t b, uint32_t c) {
  float fa, fb, fc, fd;
  uint32_t d;
  memcpy(&fa, &a, 4);
  memcpy(&fb, &b, 4);
  memcpy(&fc, &c, 4);
  fd = fmaf(fa, fb, fc);
  memcpy(&d, &fd, 4);
  return isnan(fd) ? 0x7FC00000u : d;
}

#ifdef __cplusplus
}
#endif
