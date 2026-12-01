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
