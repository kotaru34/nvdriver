/* SPDX-License-Identifier: MIT */
#ifndef NV_RS_UVM_CHANNEL_PARAMS_H
#define NV_RS_UVM_CHANNEL_PARAMS_H

#include <linux/types.h>

/* Necessary input checks for Volta+ in original 580.178.04 RM.
 * This does not resolve or implement the requested memory placement. */
static inline bool nv_rs_uvm_channel_params_valid(u32 entries, u32 fifo_loc,
		u32 put_loc)
{
	return entries != 0 && fifo_loc <= 2 && put_loc <= 2;
}

#endif
