/* SPDX-License-Identifier: GPL-2.0 */
#ifndef NV_RS_CLOCK_ADAPTER_H
#define NV_RS_CLOCK_ADAPTER_H
#include <linux/types.h>
/* Match original 580 timeout clock: coarse jiffies, not raw/high-res time. */
u64 nv_rs_clock_monotonic_ns(void);
/* Original high-resolution source for IRQ timing, not timeout deadlines. */
u64 nv_rs_clock_monotonic_raw_ns(void);
u64 nv_rs_clock_tick_resolution_ns(void);
void nv_rs_clock_system_time(u32 *seconds, u32 *microseconds);
#endif
