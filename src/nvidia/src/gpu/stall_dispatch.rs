//! Selected original 580.178.04 interrupt dispatch algorithms.
//! No live caller, HAL selection, IRQ acknowledgement or release receipt.
//! Evidence: C055/C056 private listings and C056 wrapper/source oracle.
use super::{
    bringup::ExecutedStatus,
    gv100::stall_routes::{Engine, Engines},
    intr_table::Diagnostics,
};
use nv_rs_abi::NvStatus;

pub const SOURCE_COUNT: usize = 0xb3;
pub const MODULE: u32 = 0x0ea4_0399;
pub const SAMPLE_MODULE: u32 = 0x0e24_b5b2;
pub const SLOW_LIMIT: u64 = 1_000_000;
pub const REPORT_INTERVAL: u64 = 10_000_000_000;

/// _nv017882rm and _nv017885rm, selected equal-width valid Engine masks.
/// Engines represents only valid indices; invalid raw tail bits and the
/// general pointer/length-error ABI of the original helpers are out of scope.
pub fn select(pending: Engines, scope: Option<&Engines>) -> Engines {
    match scope {
        Some(scope) => pending.intersection(scope),
        None => {
            let mut selected = pending;
            // The checked constructor cannot fail for this constant.
            selected.remove(Engine::new(0x25).expect("fixed MC engine"));
            selected
        }
    }
}

pub trait PendingOwner: Diagnostics {
    /// Actual GPU+0x69e4, sampled before the first HAL callback.
    fn mode(&mut self) -> Result<u32, NvStatus>;
    /// Actual Intr+0x3b0, selected wrapper passes null fourth argument.
    fn sample_3b0(&mut self, pending: &mut Engines) -> Result<ExecutedStatus, NvStatus>;
    /// Actual GPU+0x915 and low byte of +0x918, AFTER primary sample.
    fn connection(&mut self) -> Result<(u8, u32), NvStatus>;
    /// Actual Intr+0x3a8(GPU, Intr, pending, 1, 0, NULL).
    fn augment_3a8(&mut self, pending: &mut Engines) -> Result<ExecutedStatus, NvStatus>;
}

/// _nv037630rm, selected nonnull output and null optional context.
/// Zero output first; preserve any partial callback writes on executed error.
/// Executed augment status is ignored; unavailable transport is not success.
pub fn sample_pending(
    owner: &mut impl PendingOwner,
    pending: &mut Engines,
) -> Result<ExecutedStatus, NvStatus> {
    *pending = Engines::default();
    if owner.mode()? == 3 {
        return Ok(ExecutedStatus::completed(NvStatus(0x11)));
    }
    let status = owner.sample_3b0(pending)?.status();
    if status != NvStatus::OK {
        owner.print(SAMPLE_MODULE, 0x44, Some(status.0));
        owner.assert_status(status, 0x44);
        return Ok(ExecutedStatus::completed(status));
    }
    let (attached, reset) = owner.connection()?;
    if attached == 0 || reset as u8 != 0 {
        return Ok(ExecutedStatus::completed(NvStatus(0xf)));
    }
    let _executed = owner.augment_3a8(pending)?;
    Ok(ExecutedStatus::completed(NvStatus::OK))
}

/// One source's timing row at Intr+0x16d8+24*engine (semantic fields,
/// not an ABI layout; original padding is not represented).
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct SourceStats {
    pub count: u32,
    pub maximum: u64,
    pub last_report: u64,
}

pub trait SourceOwner: Diagnostics {
    type Handler: Copy;
    /// Actual Intr+0x450+24*engine registration. None means confirmed
    /// absent; unavailable graph or stale identity is an outer error.
    fn handler(&mut self, engine: Engine) -> Result<Option<Self::Handler>, NvStatus>;
    /// Actual service vtable+0x20, including its raw admission byte.
    fn admit(&mut self, handler: Self::Handler, engine: &mut u16) -> Result<u8, NvStatus>;
    /// Actual service vtable+0x28, with a separate copy of the source ID.
    fn service(&mut self, handler: Self::Handler, engine: &mut u16) -> Result<ExecutedStatus, NvStatus>;
    /// Same original clock domain across dispatch and expiry, not a local
    /// substitute clock or inference of the unit from the threshold alone.
    fn clock(&mut self) -> Result<u64, NvStatus>;
}

/// _nv037731rm, valid engine domain, actual retained source and timing row.
/// Caller serializes the whole table/handler lifetime and supplies the
/// selected row. Outer errors do not certify work completion.
pub fn dispatch_source(
    owner: &mut impl SourceOwner,
    engine: Engine,
    stats: &mut SourceStats,
    mut executed: Option<&mut u8>,
) -> Result<ExecutedStatus, NvStatus> {
    let Some(handler) = owner.handler(engine)? else {
        owner.print(MODULE, 0x48e, Some(u32::from(engine.index())));
        owner.print(MODULE, 0x48f, None);
        owner.assert_failed(0x48f);
        if let Some(out) = executed { *out = 0; }
        return Ok(ExecutedStatus::completed(NvStatus::OK));
    };
    let mut admission_id = engine.index();
    let mut service_id = engine.index();
    let admitted = owner.admit(handler, &mut admission_id)?;
    if let Some(out) = executed.as_mut() { **out = admitted; }
    if admitted == 0 {
        return Ok(ExecutedStatus::completed(NvStatus::OK));
    }
    let start = owner.clock()?;
    let status = owner.service(handler, &mut service_id)?;
    let elapsed = owner.clock()?.wrapping_sub(start);
    if elapsed > SLOW_LIMIT {
        stats.count = stats.count.wrapping_add(1);
        stats.maximum = stats.maximum.max(elapsed);
    }
    Ok(status)
}

pub trait TimingOwner {
    fn clock(&mut self) -> Result<u64, NvStatus>;
    /// _nv047868rm(module, 0x5dc1212, 0, count, 1000000, index, max).
    /// Failure leaves the current row intact for retry.
    fn report_slow(&mut self, engine: Engine, count: u32, limit: u64, max: u64)
        -> Result<(), NvStatus>;
}

/// _nv013841rm. One clock sample for all 179 rows, strict unsigned
/// wrapping age comparison, ordered reporting and reset. The caller owns
/// the retained array (no stack allocation or new timing registry here).
pub fn expire_sources(
    owner: &mut impl TimingOwner,
    rows: &mut [SourceStats; SOURCE_COUNT],
) -> Result<(), NvStatus> {
    let now = owner.clock()?;
    for (index, row) in rows.iter_mut().enumerate() {
        if row.count != 0 && now.wrapping_sub(row.last_report) > REPORT_INTERVAL {
            owner.report_slow(Engine::new(index as u16)?, row.count, SLOW_LIMIT, row.maximum)?;
            row.count = 0;
            row.maximum = 0;
            row.last_report = now;
        }
    }
    Ok(())
}

pub trait PassOwner: Diagnostics {
    type Context: Copy;
    /// _nv013843rm. Actual executed admission failure must leave no active
    /// context. Outer error requires owner recovery of any partial entry.
    fn enter(&mut self) -> Result<Result<Self::Context, NvStatus>, NvStatus>;
    /// _nv037630rm, use the actual pending owner from this same controller.
    fn pending(&mut self, out: &mut Engines) -> Result<ExecutedStatus, NvStatus>;
    /// Actual _nv013844rm ordered traversal; AL returned by original is
    /// retained in the report but not used to repeat the selected pass.
    fn traverse(&mut self, selected: &Engines) -> Result<u8, NvStatus>;
    /// Actual _nv013841rm using the same controller's timing rows.
    fn expire(&mut self) -> Result<(), NvStatus>;
    /// Actual _nv054075rm; owner retains restoration identity on failure.
    fn restore(&mut self, context: Self::Context) -> Result<ExecutedStatus, NvStatus>;
}

/// Original void wrapper reports executed statuses diagnostically. Preserve
/// them separately, not as permission for later checked retirement.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct PassReport {
    pub entry: NvStatus,
    pub sample: Option<NvStatus>,
    pub traversal: Option<u8>,
    pub restore: Option<NvStatus>,
}

fn log_status(owner: &mut impl Diagnostics, line: u32, status: NvStatus) {
    if status != NvStatus::OK {
        owner.print(MODULE, line, Some(status.0));
        owner.assert_status(status, line);
    }
}

/// _nv037739rm with fourth low byte zero (group-wait direct call).
/// Executed sample failure still traverses, as original. Outer provider
/// failure stops dispatch, but still attempts expiry and restoration after
/// successful entry. This extra error policy is conservative, not ABI parity.
/// Provider owns any unrecovered context or incomplete work across errors.
pub fn one_pass(
    owner: &mut impl PassOwner,
    scope: Option<&Engines>,
) -> Result<PassReport, NvStatus> {
    let context = match owner.enter()? {
        Ok(context) => context,
        Err(status) => {
            log_status(owner, 0x6f0, status);
            return Ok(PassReport { entry: status, sample: None, traversal: None, restore: None });
        }
    };
    let mut pending = Engines::default();
    let body = (|| {
        let status = owner.pending(&mut pending)?.status();
        log_status(owner, 0x6f4, status);
        let traversal = owner.traverse(&select(pending, scope))?;
        Ok::<_, NvStatus>((status, traversal))
    })();
    let expiry = owner.expire();
    let restored = owner.restore(context).map(|executed| {
        let status = executed.status();
        log_status(owner, 0x6cd, status);
        status
    });
    let (sample, traversal) = body?;
    expiry?;
    Ok(PassReport { entry: NvStatus::OK, sample: Some(sample), traversal: Some(traversal), restore: Some(restored?) })
}

#[cfg(test)]
#[path = "stall_dispatch_tests.rs"]
mod tests;
