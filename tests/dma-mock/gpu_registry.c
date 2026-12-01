#include "ffi.c"
static pthread_mutex_t registry_lock=PTHREAD_MUTEX_INITIALIZER;
unsigned long nv_rs_gpu_registry_lock(void)
{ assert(!pthread_mutex_lock(&registry_lock));return 0; }
void nv_rs_gpu_registry_unlock(unsigned long flags)
{ assert(!flags);assert(!pthread_mutex_unlock(&registry_lock)); }

#ifdef NV_RS_IRQ_OWNER_FIXTURE
bool fixture_irq_pci_get(void *p) { return nv_rs_pci_get(p); }
void fixture_irq_pci_put(void *p) { nv_rs_pci_put(p); }
bool fixture_irq_pci_removed(void *p) { return nv_rs_pci_is_removed(p); }
unsigned fixture_irq_pci_refs(void *p) { return ((struct nv_rs_pci *)p)->refs; }
#endif

#ifdef NV_RS_IRQ_OWNER_FIXTURE
/* Single-threaded model of the existing per-PCI FIFO raw IRQ lock and
 * checked hardirq MMIO transport. No actual Linux concurrency is simulated. */
static struct nv_rs_pci *ingress_pci;
static bool ingress_locked, ingress_ignore_clear, ingress_ignore_set;
static u32 ingress_enabled, ingress_pending;
static unsigned ingress_calls, ingress_fail_at;
void fixture_ingress_config(void *pci, u32 enabled, u32 pending)
{
    assert(!ingress_locked);
    ingress_pci = pci;
    ingress_enabled = enabled;
    ingress_pending = pending;
    ingress_calls = ingress_fail_at = 0;
    ingress_ignore_clear = ingress_ignore_set = false;
}
void fixture_ingress_pending(u32 pending)
{ assert(!ingress_locked); ingress_pending = pending; }
void fixture_ingress_fail(unsigned at)
{ assert(!ingress_locked); ingress_calls = 0; ingress_fail_at = at; }
void fixture_ingress_ignore(bool clear, bool set)
{ assert(!ingress_locked); ingress_ignore_clear = clear; ingress_ignore_set = set; }
u32 fixture_ingress_enabled(void) { return ingress_enabled; }
unsigned fixture_ingress_calls(void) { return ingress_calls; }
bool fixture_ingress_locked(void) { return ingress_locked; }
unsigned long nv_rs_pci_fifo_irq_lock(struct nv_rs_pci *pci)
{
    assert(pci == ingress_pci && !ingress_locked);
    ingress_locked = true;
    return 0x51;
}
void nv_rs_pci_fifo_irq_unlock(struct nv_rs_pci *pci, unsigned long flags)
{
    assert(pci == ingress_pci && ingress_locked && flags == 0x51);
    ingress_locked = false;
}
int nv_rs_pci_read32_irq(struct nv_rs_pci *pci, u64 offset, u32 *value)
{
    assert(ingress_locked && pci == ingress_pci);
    if (pci->removed) return -ENODEV;
    if (++ingress_calls == ingress_fail_at) return -EIO;
    if (offset == 0x100) *value = ingress_pending;
    else if (offset == 0x140) *value = ingress_enabled;
    else return -EINVAL;
    return 0;
}
int nv_rs_pci_write32_irq(struct nv_rs_pci *pci, u64 offset, u32 value)
{
    assert(ingress_locked && pci == ingress_pci && value == 0x100);
    if (pci->removed) return -ENODEV;
    if (++ingress_calls == ingress_fail_at) return -EIO;
    if (offset == 0x180) {
        if (!ingress_ignore_clear) ingress_enabled &= ~value;
    } else if (offset == 0x160) {
        if (!ingress_ignore_set) ingress_enabled |= value;
    } else return -EINVAL;
    return 0;
}
#endif
