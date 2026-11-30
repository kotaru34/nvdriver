/* SPDX-License-Identifier: MIT */
#ifndef NV_RS_UVM_CHANNEL_DIAG_H
#define NV_RS_UVM_CHANNEL_DIAG_H

#include <linux/compiler.h>
#include <linux/errno.h>
#include <linux/kernel.h>
#include <linux/types.h>

#define NV_RS_UVM_USERD_GET_OFFSET 0x88
#define NV_RS_UVM_USERD_PUT_OFFSET 0x8c
#define NV_RS_UVM_DIAG_MAX_ROWS 24

struct nv_rs_uvm_diag_identity {
	u64 generation;
	u32 runlist;
	u32 chid;
	bool mmio_doorbell;
};

/* Caller pins the CPU allocation through the bridge lock. No MMIO, no
 * scheduling, no inference of completion; two independent CPU observations. */
static inline int nv_rs_uvm_diag_line(char *buf, size_t size, unsigned int slot,
		const struct nv_rs_uvm_diag_identity *id, const void *userd,
		size_t userd_size, u16 notifier_status)
{
	u32 get, put;
	int n;

	if (!userd || userd_size < NV_RS_UVM_USERD_PUT_OFFSET + sizeof(u32))
		return -EINVAL;
	get = READ_ONCE(*(const u32 *)((const u8 *)userd + NV_RS_UVM_USERD_GET_OFFSET));
	put = READ_ONCE(*(const u32 *)((const u8 *)userd + NV_RS_UVM_USERD_PUT_OFFSET));
	n = snprintf(buf, size,
		     "slot=%u gen=%llu rl=%u chid=%u doorbell=%s get=%u put=%u notifier=0x%04x\n",
		     slot, (unsigned long long)id->generation, id->runlist, id->chid,
		     id->mmio_doorbell ? "mmio" : "shadow", get, put,
		     (unsigned int)notifier_status);
	if (n < 0 || (size_t)n >= size)
		return -ENOSPC;
	return n;
}

#endif
