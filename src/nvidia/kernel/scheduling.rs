//! Real Linux primitives composed with the original delay/scheduling policy.
use crate::clock::LinuxClock;
use nv_rs_abi::NvStatus;
use nv_rs_core::gpu::{
    host_time,
    thread_timeout::{self, Node},
};
extern "C" {
    fn nv_rs_os_context() -> u32;
    fn nv_rs_os_busy_ms(ms: u32);
    fn nv_rs_os_busy_us(us: u32);
    fn nv_rs_os_schedule_tick();
    fn nv_rs_os_illegal_yield();
}
pub struct LinuxScheduling;
impl host_time::Io for LinuxScheduling {
    fn context(&mut self) -> Result<u32, NvStatus> {
        Ok(unsafe { nv_rs_os_context() })
    }
    fn busy_ms(&mut self, ms: u32) -> Result<(), NvStatus> {
        unsafe { nv_rs_os_busy_ms(ms) };
        Ok(())
    }
    fn busy_us(&mut self, us: u32) -> Result<(), NvStatus> {
        unsafe { nv_rs_os_busy_us(us) };
        Ok(())
    }
    fn schedule_tick(&mut self) -> Result<(), NvStatus> {
        unsafe { nv_rs_os_schedule_tick() };
        Ok(())
    }
    fn illegal_yield_diagnostic(&mut self) -> Result<(), NvStatus> {
        unsafe { nv_rs_os_illegal_yield() };
        Ok(())
    }
}
impl LinuxScheduling {
    pub fn delay_us(&mut self, us: u32) -> Result<NvStatus, NvStatus> {
        host_time::delay_us(self, us)
    }
    pub fn delay_ns_wrapper(&mut self, ns: u32) -> Result<NvStatus, NvStatus> {
        host_time::delay_ns_wrapper(self, ns)
    }
    pub fn schedule_cpu(&mut self) -> Result<NvStatus, NvStatus> {
        host_time::schedule(self)
    }
}
/// Diagnostics and original configured assertion behavior must come from the
/// actual RM owner. No success/no-log defaults stand in for an absent service.
pub trait Diagnostics {
    fn print_node(&mut self, node: &Node) -> Result<(), NvStatus>;
    fn configured_timeout(&mut self, ms: u64) -> Result<(), NvStatus>;
    fn assert_timeout(&mut self) -> Result<(), NvStatus>;
    fn log_yield(&mut self) -> Result<(), NvStatus>;
}
pub struct ThreadServices<D: Diagnostics> {
    pub diagnostics: D,
    clock: LinuxClock,
    scheduler: LinuxScheduling,
}
impl<D: Diagnostics> ThreadServices<D> {
    pub fn new(diagnostics: D) -> Self {
        Self {
            diagnostics,
            clock: LinuxClock,
            scheduler: LinuxScheduling,
        }
    }
}
impl<D: Diagnostics> thread_timeout::Services for ThreadServices<D> {
    fn monotonic_ns(&mut self) -> Result<u64, NvStatus> {
        Ok(self.clock.monotonic_ns())
    }
    fn delay_us(&mut self, us: u32) -> Result<(), NvStatus> {
        // Original node-check ignores the executed OS delay return status.
        // Unavailable primitives remain outer errors and are never execution.
        let _executed_status = self.scheduler.delay_us(us)?;
        Ok(())
    }
    fn print_node(&mut self, node: &Node) -> Result<(), NvStatus> {
        self.diagnostics.print_node(node)
    }
    fn log_configured_timeout(&mut self, ms: u64) -> Result<(), NvStatus> {
        self.diagnostics.configured_timeout(ms)
    }
    fn assert_timeout(&mut self) -> Result<(), NvStatus> {
        self.diagnostics.assert_timeout()
    }
    fn schedule_cpu(&mut self) -> Result<NvStatus, NvStatus> {
        self.scheduler.schedule_cpu()
    }
    fn log_yield(&mut self) -> Result<(), NvStatus> {
        self.diagnostics.log_yield()
    }
}

use nv_rs_core::gpu::timeout::{self, GpuId, GpuState, TimerCandidates};
use crate::thread_state::Entry;

/// Live GPU state and timeout diagnostics must come from the retained GPU
/// owner, under its operation/removal serialization. No default flags.
pub trait TimeoutGpu {
    fn state(&mut self, gpu: GpuId) -> Result<GpuState, NvStatus>;
    fn thread_gpu(&mut self, gpu: GpuId) -> Result<thread_timeout::Gpu, NvStatus>;
    fn journal(&mut self, gpu: GpuId, source_line: u32) -> Result<(), NvStatus>;
}

/// Selected ordinary process-context OS timeout adapter. Borrows the actual
/// existing RM thread entry, Linux scheduling services and GPU state provider.
/// No node creation, reset, deadline substitution, or GPU timer emulation.
/// Caller retains GPU generation, power and locks throughout; GPU numeric
/// identity is an additional check, not a physical lease.
pub struct ThreadTimeoutIo<'a, 'r, D: Diagnostics, G: TimeoutGpu> {
    entry: &'a mut Entry<'r>,
    services: &'a mut ThreadServices<D>,
    gpu: GpuId,
    provider: &'a mut G,
}

impl<'a, 'r, D: Diagnostics, G: TimeoutGpu> ThreadTimeoutIo<'a, 'r, D, G> {
    pub fn new(
        entry: &'a mut Entry<'r>,
        services: &'a mut ThreadServices<D>,
        gpu: GpuId,
        provider: &'a mut G,
    ) -> Result<Self, NvStatus> {
        entry.snapshot()?;
        Ok(Self { entry, services, gpu, provider })
    }

    fn current(&self) -> Result<(), NvStatus> {
        self.entry.snapshot().map(|_| ())
    }

    fn check_gpu(&self, gpu: Option<GpuId>) -> Result<(), NvStatus> {
        self.current()?;
        if gpu != Some(self.gpu) {
            return Err(timeout::INVALID_STATE);
        }
        Ok(())
    }

    /// The original explicit wait-loop yield is distinct from the optional
    /// timeoutCheck thread-state yield. Context rejection is not success.
    pub fn explicit_yield(&mut self) -> Result<(), NvStatus> {
        self.current()?;
        let status = self.services.scheduler.schedule_cpu()?;
        if status != NvStatus::OK {
            return Err(status);
        }
        Ok(())
    }
}

impl<D: Diagnostics, G: TimeoutGpu> timeout::Io for ThreadTimeoutIo<'_, '_, D, G> {
    fn monotonic_ns(&mut self) -> Result<u64, NvStatus> {
        self.current()?;
        Ok(self.services.clock.monotonic_ns())
    }
    fn tick_resolution_ns(&mut self) -> Result<u64, NvStatus> {
        self.current()?;
        Ok(self.services.clock.tick_resolution_ns())
    }
    fn gpu_state(&mut self, gpu: GpuId) -> Result<GpuState, NvStatus> {
        self.check_gpu(Some(gpu))?;
        self.provider.state(gpu)
    }
    fn timer_candidates(&mut self, _: GpuId) -> Result<TimerCandidates, NvStatus> {
        Err(NvStatus::NOT_SUPPORTED)
    }
    fn gpu_time_ns(&mut self, _: GpuId) -> Result<u64, NvStatus> {
        Err(NvStatus::NOT_SUPPORTED)
    }
    fn gpu_delay_ns(&mut self, _: GpuId, _: u64) -> Result<(), NvStatus> {
        Err(NvStatus::NOT_SUPPORTED)
    }
    fn os_delay_us(&mut self, duration: u32) -> Result<(), NvStatus> {
        self.current()?;
        let status = self.services.scheduler.delay_us(duration)?;
        if status != NvStatus::OK {
            return Err(status);
        }
        Ok(())
    }
    fn yield_cpu(&mut self, gpu: Option<GpuId>, bypass_journal: bool) -> Result<(), NvStatus> {
        self.check_gpu(gpu)?;
        self.entry.yield_cpu(self.services, bypass_journal)
    }
    fn thread_timeout(&mut self, gpu: Option<GpuId>) -> Result<NvStatus, NvStatus> {
        self.check_gpu(gpu)?;
        let state = self.provider.thread_gpu(self.gpu)?;
        if state.id != self.gpu || state.instance >= 32 {
            return Err(timeout::INVALID_STATE);
        }
        self.entry.check_timeout(self.services, Some(state), None)
    }
    fn journal_timeout(&mut self, gpu: Option<GpuId>, source_line: u32) -> Result<(), NvStatus> {
        self.check_gpu(gpu)?;
        self.provider.journal(self.gpu, source_line)
    }
    fn log_gpu_deadline(&mut self, _: u64, _: u64) -> Result<(), NvStatus> {
        Err(NvStatus::NOT_SUPPORTED)
    }
}
