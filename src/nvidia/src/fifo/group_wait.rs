//! Selected GV100 group-preempt wait observations (_nv028059rm, _nv028037rm,
//! _nv028339rm). No command issue, topology discovery, timeout or release.
//! Callers must retain the actual GPU, group and fault-buffer owner.

use nv_rs_abi::NvStatus;

/// Result of the selected PBDMA predicate, including its two assertion sites.
/// A live provider must handle diagnostics, not interpret an invalid sample
/// as a sufficient retirement receipt.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct PbdmaObservation {
    pub busy: bool,
    pub unexpected_current_type: bool,
    pub unexpected_next_type: bool,
}

/// _nv028059rm reads NV_PFIFO_PBDMA_STATUS (0x3080 + 4 * id).
/// Current matching requires type bit 12; next matching requires bits 15/28.
/// The original compares the full group ID to the decoded 12-bit field.
pub fn pbdma_observation(raw: u32, tsg_id: u32) -> PbdmaObservation {
    let active = raw & 0xe000 != 0;
    let current_tsg = raw & 0x1000 != 0;
    let next_valid = raw & 0x8000 != 0;
    let next_tsg = raw & 0x1000_0000 != 0;
    PbdmaObservation {
        busy: active
            && ((current_tsg && raw & 0xfff == tsg_id)
                || (next_valid && next_tsg && (raw >> 16) & 0xfff == tsg_id)),
        unexpected_current_type: active && !current_tsg,
        unexpected_next_type: active && next_valid && !next_tsg,
    }
}

/// _nv028037rm, after successful engine-index lookup and valid channel/group
/// metadata: NV_PFIFO_ENGINE_STATUS (0x2640 + 8 * index).
/// The same type bit 12 selects BOTH IDs; bit 28 is not used by this leaf.
pub fn engine_busy(raw: u32, tsg_id: u32, chid: u32) -> bool {
    let context = (raw >> 13) & 7;
    let id = if raw & 0x1000 != 0 { tsg_id } else { chid };
    (matches!(context, 1 | 6 | 7) && raw & 0xfff == id)
        || (matches!(context, 5 | 7) && (raw >> 16) & 0xfff == id)
}

/// Exact selected fault-buffer type-zero observation services in _nv028339rm.
/// Implementations must resolve the actual HAL and error handling; a cached
/// software counter or a different fault ring is not interchangeable.
pub trait FaultBufferReader {
    fn counter(&mut self) -> Result<u64, NvStatus>;
    fn get(&mut self) -> Result<u32, NvStatus>;
    fn put(&mut self) -> Result<u32, NvStatus>;
}

/// The original samples counter, GET, PUT, GET; only when all three pointers
/// agree does it sample the counter again. This is one observation, not the
/// complete wait: service/yield/timeout and the post-drain callback are separate.
pub fn fault_buffer_idle(reader: &mut impl FaultBufferReader) -> Result<bool, NvStatus> {
    let before = reader.counter()?;
    let first = reader.get()?;
    let put = reader.put()?;
    let last = reader.get()?;
    if first != last || first != put {
        return Ok(false);
    }
    Ok(before == reader.counter()?)
}

#[cfg(test)]
#[path = "group_wait_tests.rs"]
mod tests;
