/* Host-only bridge: real C IRQ adapter, existing DMA/registry PCI lease
 * accessed through opaque pointers. Linux line operations are mock events. */
#define NV_RS_IRQ_HOST_FIXTURE
#define NV_RS_IRQ_OWNER_FIXTURE
#include "irq_mock.h"
#include "../../kernel-open/nvidia/irq_adapter.c"

extern bool fixture_irq_pci_get(void *);
extern void fixture_irq_pci_put(void *);
extern bool fixture_irq_pci_removed(void *);
static struct pci_dev mock_device;
bool nv_rs_pci_get(struct nv_rs_pci *p) { return fixture_irq_pci_get(p); }
void nv_rs_pci_put(struct nv_rs_pci *p) { fixture_irq_pci_put(p); }
bool nv_rs_pci_is_removed(struct nv_rs_pci *p) { return fixture_irq_pci_removed(p); }
struct device *nv_rs_pci_device(struct nv_rs_pci *p)
{ (void)p; return &mock_device.dev; }

static int register_mode(void *pci, void **out, bool legacy)
{
    struct nv_rs_irq *irq = NULL;
    int error;

    assert(!module_refs && !allocated_vectors && !requested_handlers);
    memset(handlers, 0, sizeof(handlers));
    syncs = enables = disables = 0;
    attempt_count = rejected_modes = 0;
    fail_alloc = 0; fail_request = -1; vector_result = legacy ? 1 : 2;
    choose_mode = legacy ? PCI_IRQ_LEGACY : PCI_IRQ_MSIX;
    module_available = 1; sync_hook = NULL;
    error = nv_rs_irq_register_cold_pci(pci, legacy ? 0 : 1,
                                      legacy ? 0 : 2, !legacy, true, &irq);
    *out = irq;
    return error;
}
int fixture_irq_register(void *pci, void **out)
{ return register_mode(pci, out, false); }
int fixture_irq_register_legacy(void *pci, void **out)
{ return register_mode(pci, out, true); }
int fixture_irq_dispatch(bool threaded)
{
    struct handler *h = &handlers[0];
    if (!h->used) return -ENODEV;
    return threaded ? h->thread(100, h->cookie) : h->top(100, h->cookie);
}
unsigned fixture_irq_handlers(void) { return requested_handlers; }
unsigned fixture_irq_module_refs(void) { return module_refs; }
unsigned fixture_irq_syncs(void) { return syncs; }
