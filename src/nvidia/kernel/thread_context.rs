//! Selected ordinary-task, key-1 context slot lifecycle.
//! Original _nv016376rm/_nv016377rm, C061 evidence. The separate original
//! global thread/ISR maps are not replaced by this restricted owner.
//! No raw slot address is published; no live caller yet.
use super::{Entry, INVALID_STATE, NO_MEMORY, nv_rs_thread_storage_alloc,
    nv_rs_thread_storage_free};
use core::{mem::{align_of, size_of}, ptr::{self, NonNull},
    sync::atomic::{AtomicU64, Ordering}};
use nv_rs_abi::NvStatus;

// Rust capability, independent of original context pointer or thread sequence.
static NEXT_TOKEN: AtomicU64 = AtomicU64::new(1);

#[derive(Clone, Copy)]
pub struct Config {
    pub enabled: u32,
    pub max_key: u64,
}

struct Record<'c, T> {
    count: u32,
    current: Option<&'c T>,
    top: u64,
}
struct Parent<'c, T> {
    record: Option<NonNull<Record<'c, T>>>,
}

/// Private fields prevent manufacturing a restore identity. The real context
/// object is borrowed, not reconstructed from a PID, numeric GPU ID or raw
/// pointer. A duplicate token is rejected after its original use.
pub struct Saved<'c, T> {
    id: u64,
    previous_top: u64,
    previous: Option<&'c T>,
}
impl<T> Copy for Saved<'_, T> {}
impl<T> Clone for Saved<'_, T> {
    fn clone(&self) -> Self { *self }
}

fn allocate<T>(value: T) -> Result<NonNull<T>, NvStatus> {
    if align_of::<T>() > 8 { return Err(NvStatus::NOT_SUPPORTED); }
    let pointer = NonNull::new(unsafe { nv_rs_thread_storage_alloc(size_of::<T>()) })
        .ok_or(NO_MEMORY)?.cast::<T>();
    unsafe { ptr::write(pointer.as_ptr(), value); }
    Ok(pointer)
}
unsafe fn free<T>(pointer: NonNull<T>) {
    ptr::drop_in_place(pointer.as_ptr());
    nv_rs_thread_storage_free(pointer.as_ptr().cast());
}

/// Restricted actual process-context provider on an already published Entry.
/// Caller must serialize the supplied real slot configuration, and ensure the
/// selected scope is the sole owner of key 1 (no existing external slot map).
/// Supports an initially absent key and nested null exchanges. Non-null
/// replacement into a non-null context is rejected: child flag propagation
/// requires actual context graph. No ISR, other keys, external map interop,
/// or fault-context getter is claimed. Configuration is distinct from the
/// timeout database. All returned references remain tied to the input owner.
pub struct Slots<'e, 'r, 'c, T> {
    entry: &'e mut Entry<'r>,
    parent: Option<NonNull<Parent<'c, T>>>,
    closed: bool,
}
impl<'e, 'r, 'c, T> Slots<'e, 'r, 'c, T> {
    pub fn new(entry: &'e mut Entry<'r>, config: Config) -> Result<Self, NvStatus> {
        entry.ensure_current()?;
        if config.enabled == 0 || config.max_key < 1 || entry.context_open {
            return Err(INVALID_STATE);
        }
        entry.context_open = true;
        Ok(Self { entry, parent: None, closed: false })
    }
    fn check(&self) -> Result<(), NvStatus> {
        if self.closed { return Err(INVALID_STATE); }
        self.entry.ensure_current()
    }
    fn record(&self) -> Option<NonNull<Record<'c, T>>> {
        self.parent.and_then(|p| unsafe { p.as_ref().record })
    }
    pub fn current(&self) -> Result<Option<&'c T>, NvStatus> {
        self.check()?;
        Ok(self.record().and_then(|r| unsafe { r.as_ref().current }))
    }
    pub fn references(&self) -> Result<u32, NvStatus> {
        self.check()?;
        Ok(self.record().map_or(0, |r| unsafe { r.as_ref().count }))
    }
    /// _nv054076rm selected path. Parent creation and key creation are
    /// separate allocations; a failed key allocation retains the empty parent
    /// just as the original fallback does. Checked overflow differs from raw
    /// original wrapping arithmetic; never grant a false lifetime receipt.
    pub fn exchange(&mut self, replacement: Option<&'c T>) -> Result<Saved<'c, T>, NvStatus> {
        self.check()?;
        if let Some(record) = self.record() {
            let state = unsafe { record.as_ref() };
            if state.current.is_some() && replacement.is_some() {
                return Err(NvStatus::NOT_SUPPORTED);
            }
            if state.count == u32::MAX { return Err(INVALID_STATE); }
        }
        let id = NEXT_TOKEN.try_update(Ordering::Relaxed, Ordering::Relaxed, |id| id.checked_add(1))
            .map_err(|_| INVALID_STATE)?;
        if self.parent.is_none() {
            self.parent = Some(allocate(Parent { record: None })?);
        }
        let mut parent = self.parent.unwrap();
        let mut record = match self.record() {
            Some(record) => record,
            None => {
                let record = allocate(Record { count: 0, current: None, top: 0 })?;
                unsafe { parent.as_mut().record = Some(record); }
                record
            }
        };
        let state = unsafe { record.as_mut() };
        state.count += 1;
        let saved = Saved { id, previous_top: state.top, previous: state.current };
        state.current = replacement;
        state.top = id;
        Ok(saved)
    }
    /// _nv054075rm selected path. Reacquire same key, restore saved pointer,
    /// release twice. Validate task, exact LIFO identity and overflow before
    /// any mutation. Existing allocator/free primitives have no failure
    /// return on free. No external callbacks between these transitions.
    /// A failed restoration leaves all state unchanged for caller retry.
    pub fn restore(&mut self, saved: Saved<'c, T>) -> Result<(), NvStatus> {
        self.check()?;
        let mut record = self.record().ok_or(INVALID_STATE)?;
        let state = unsafe { record.as_mut() };
        if state.top != saved.id || state.count == 0 || state.count == u32::MAX {
            return Err(INVALID_STATE);
        }
        state.count += 1;
        state.current = saved.previous;
        state.top = saved.previous_top;
        state.count -= 1;
        state.count -= 1;
        if state.count == 0 {
            let mut parent = self.parent.take().unwrap();
            unsafe {
                parent.as_mut().record = None;
                free(record);
                free(parent);
            }
        }
        Ok(())
    }
    /// Explicit shutdown of an idle scope, including a retained empty parent
    /// after a failed key allocation. Never force release a live context.
    pub fn close(&mut self) -> Result<(), NvStatus> {
        self.check()?;
        if self.record().is_some() { return Err(INVALID_STATE); }
        if let Some(parent) = self.parent.take() { unsafe { free(parent); } }
        self.closed = true;
        self.entry.context_open = false;
        Ok(())
    }
}
impl<T> Drop for Slots<'_, '_, '_, T> {
    fn drop(&mut self) {
        if !self.closed {
            // Idle normal cleanup only. Abandoning a live scope intentionally
            // leaks private allocations and permanently blocks another scope
            // on this Entry. No raw address is published and no external
            // operation is certified complete. Real provider must retain
            // this owner and explicit saved token on error, not abandon it.
            let _ = self.close();
        }
    }
}
