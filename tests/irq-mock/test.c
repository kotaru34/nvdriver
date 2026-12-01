#define NV_RS_IRQ_HOST_FIXTURE
#include "irq_mock.h"
#include <stdio.h>
#include "../../kernel-open/nvidia/irq_adapter.c"
bool nv_rs_pci_get(struct nv_rs_pci*p){if(!p||p->refs<=0)return false;p->refs++;return true;}
void nv_rs_pci_put(struct nv_rs_pci*p){p->refs--;assert(p->refs>=1);}
struct device*nv_rs_pci_device(struct nv_rs_pci*p){return &p->pdev.dev;}
bool nv_rs_pci_is_removed(struct nv_rs_pci*p){return !p||p->removed;}
struct ctx {int mask_error,unmask_error,top_result,masks,unmasks,tops,threads;};
static int mask(void*x){struct ctx*c=x;c->masks++;return c->mask_error;}
static int unmask(void*x){struct ctx*c=x;c->unmasks++;assert(requested_handlers>0);return c->unmask_error;}
static unsigned int top(void*x,unsigned int i){struct ctx*c=x;(void)i;c->tops++;return c->top_result;}
static void thread(void*x,unsigned int i){struct ctx*c=x;(void)i;c->threads++;}
static const struct nv_rs_irq_ops ops={mask,unmask,top,thread};
static void reset(void){sync_hook=NULL;assert(module_refs==0&&allocated_vectors==0&&requested_handlers==0);memset(handlers,0,sizeof(handlers));syncs=enables=disables=0;attempt_count=rejected_modes=0;fail_alloc=0;fail_request=-1;vector_result=2;choose_mode=PCI_IRQ_MSIX;module_available=1;}
static unsigned int other_top(void *x, unsigned int i)
{
    (void)x; (void)i;
    assert(!"foreign callback invoked");
    return NV_RS_IRQ_NONE;
}

/* Model a callback trying to enter during the synchronous join. The fixture
 * is single-threaded; this checks ordering, not real Linux IRQ concurrency. */
static void verify_drained(int irq)
{
    struct handler *h = &handlers[irq - 100];
    struct nv_rs_irq_vector *v = h->cookie;
    struct ctx *c = v->owner->context;
    int tops = c->tops, threads = c->threads;

    assert(h->used && !v->owner->armed && !v->owner->lines_enabled);
    assert(h->top(irq, h->cookie) == IRQ_NONE);
    assert(h->thread(irq, h->cookie) == IRQ_NONE);
    assert(c->tops == tops && c->threads == threads);
}

static unsigned int checked_transitions(void)
{
    unsigned int tests = 0;
    struct nv_rs_pci pci = {.refs = 1}, foreign_pci = {.refs = 1};
    struct ctx c = {.top_result = NV_RS_IRQ_WAKE_THREAD}, foreign = {0};
    struct nv_rs_irq *irq = NULL, *saved;
    struct nv_rs_irq_ops same = ops, different = ops;
    struct nv_rs_irq_binding own = {&pci, &ops, &c};
    struct nv_rs_irq_binding same_table = {&pci, &same, &c};
    struct nv_rs_irq_binding wrong_pci = {&foreign_pci, &ops, &c};
    struct nv_rs_irq_binding wrong_context = {&pci, &ops, &foreign};
    struct nv_rs_irq_binding wrong_ops = {&pci, &different, &c};
    int masks, unmasks, joins;

    /* Wrong PCI before binding, exact duplicate, foreign context and ops.
     * Reject every foreign transition without invoking callbacks or draining. */
    reset();
    different.top = other_top;
    assert(!nv_rs_irq_register_cold_pci(&pci, 1, 2, true, true, &irq));
    saved = irq;
    assert(nv_rs_irq_bind_owned(irq, NULL) == -EINVAL);
    assert(nv_rs_irq_bind_owned(irq, &wrong_pci) == -EXDEV);
    assert(nv_rs_irq_arm_owned(irq, &own) == -EOPNOTSUPP);
    assert(nv_rs_irq_quiesce_owned(irq, &own) == -EOPNOTSUPP);
    assert(nv_rs_irq_close_owned(&irq, &own) == -EOPNOTSUPP && irq == saved);
    assert(c.masks == 0 && c.unmasks == 0 && syncs == 0);
    assert(!nv_rs_irq_bind_owned(irq, &own) && c.masks == 1);
    assert(!nv_rs_irq_bind_owned(irq, &same_table) && c.masks == 1);
    assert(nv_rs_irq_bind_owned(irq, &wrong_context) == -EPERM);
    assert(nv_rs_irq_bind_owned(irq, &wrong_ops) == -EPERM);
    assert(!nv_rs_irq_arm_owned(irq, &own));
    masks = c.masks; unmasks = c.unmasks; joins = syncs;
    assert(!nv_rs_irq_bind_owned(irq, &same_table));
    assert(nv_rs_irq_arm_owned(irq, &own) == -EBUSY);
    const struct nv_rs_irq_binding *bad[] = {&wrong_pci, &wrong_context, &wrong_ops, NULL};
    const int errors[] = {-EXDEV, -EPERM, -EPERM, -EINVAL};
    for (unsigned int i = 0; i < sizeof(bad) / sizeof(bad[0]); i++) {
        assert(nv_rs_irq_arm_owned(irq, bad[i]) == errors[i]);
        assert(nv_rs_irq_quiesce_owned(irq, bad[i]) == errors[i]);
        assert(nv_rs_irq_close_owned(&irq, bad[i]) == errors[i] && irq == saved);
    }
    assert(c.masks == masks && c.unmasks == unmasks && syncs == joins);
    assert(!foreign.masks && !foreign.unmasks && !foreign.tops && !foreign.threads);
    assert(foreign_pci.refs == 1 && pci.refs == 2 && module_refs == 1);
    assert(handlers[0].top(100, handlers[0].cookie) == IRQ_WAKE_THREAD);
    sync_hook = verify_drained;
    assert(!nv_rs_irq_close_owned(&irq, &same_table) && !irq);
    assert(pci.refs == 1 && !module_refs && !requested_handlers && !allocated_vectors);
    tests++;

    /* Initial bind mask error: no callback publication. Quiesce and close
     * failure after arm: keep the exact handle and continue admitting IRQs. */
    reset();
    assert(!nv_rs_irq_register_cold_pci(&pci, 1, 2, true, true, &irq));
    saved = irq;
    c.mask_error = -EIO;
    assert(nv_rs_irq_bind_owned(irq, &own) == -EIO);
    assert(!irq->context && !irq->armed);
    assert(nv_rs_irq_arm_owned(irq, &own) == -EOPNOTSUPP);
    c.mask_error = 0;
    assert(!nv_rs_irq_bind_owned(irq, &own));
    assert(!nv_rs_irq_arm_owned(irq, &own));
    c.mask_error = -EIO;
    assert(nv_rs_irq_quiesce_owned(irq, &own) == -EIO);
    assert(nv_rs_irq_close_owned(&irq, &own) == -EIO && irq == saved);
    assert(irq->armed && irq->lines_enabled && syncs == 0 && disables == 0);
    assert(pci.refs == 2 && module_refs == 1 && requested_handlers == 2);
    assert(handlers[0].thread(100, handlers[0].cookie) == IRQ_HANDLED);
    c.mask_error = 0;
    sync_hook = verify_drained;
    assert(!nv_rs_irq_quiesce_owned(irq, &own) && syncs == 2 && disables == 2);
    assert(nv_rs_irq_bind_owned(irq, &wrong_context) == -EPERM);
    assert(!nv_rs_irq_close_owned(&irq, &own) && !irq);
    tests++;

    /* Unmask and rollback mask both fail: do not claim a drain or free.
     * Successful retry joins all vectors before freeing. */
    reset();
    assert(!nv_rs_irq_register_cold_pci(&pci, 1, 2, true, true, &irq));
    saved = irq;
    assert(!nv_rs_irq_bind_owned(irq, &own));
    c.unmask_error = -EIO; c.mask_error = -EBUSY;
    assert(nv_rs_irq_arm_owned(irq, &own) == -EBUSY);
    assert(irq->armed && irq->lines_enabled && enables == 2 && !disables && !syncs);
    assert(nv_rs_irq_close_owned(&irq, &own) == -EBUSY && irq == saved);
    assert(pci.refs == 2 && module_refs == 1 && requested_handlers == 2);
    assert(handlers[1].top(101, handlers[1].cookie) == IRQ_WAKE_THREAD);
    c.unmask_error = c.mask_error = 0;
    sync_hook = verify_drained;
    assert(!nv_rs_irq_close_owned(&irq, &own) && !irq);
    tests++;

    /* Shared INTx cannot be disabled globally. Successful rollback must
     * still join the callback before returning to the owner. */
    reset();
    choose_mode = PCI_IRQ_LEGACY; vector_result = 1;
    assert(!nv_rs_irq_register_cold_pci(&pci, 0, 0, false, true, &irq));
    assert(!nv_rs_irq_bind_owned(irq, &own));
    c.unmask_error = -EIO;
    sync_hook = verify_drained;
    assert(nv_rs_irq_arm_owned(irq, &own) == -EIO);
    assert(!irq->armed && !irq->lines_enabled && syncs == 1 && !enables && !disables);
    c.unmask_error = 0;
    assert(!nv_rs_irq_arm_owned(irq, &own));
    assert(!nv_rs_irq_close_owned(&irq, &own) && !irq && !disables);
    tests++;

    /* Removal rejects new binding/arm; already bound removal cleanup joins
     * without calling a mask callback on inaccessible hardware. */
    reset();
    assert(!nv_rs_irq_register_cold_pci(&pci, 1, 2, true, true, &irq));
    pci.removed = true;
    masks = c.masks;
    assert(nv_rs_irq_bind_owned(irq, &own) == -ENODEV && c.masks == masks);
    pci.removed = false;
    assert(!nv_rs_irq_bind_owned(irq, &own));
    assert(!nv_rs_irq_arm_owned(irq, &own));
    pci.removed = true;
    masks = c.masks;
    assert(nv_rs_irq_bind_owned(irq, &own) == -ENODEV);
    assert(nv_rs_irq_arm_owned(irq, &own) == -EBUSY);
    assert(handlers[0].top(100, handlers[0].cookie) == IRQ_NONE);
    sync_hook = verify_drained;
    assert(!nv_rs_irq_quiesce_owned(irq, &own));
    assert(nv_rs_irq_arm_owned(irq, &own) == -ENODEV);
    assert(!nv_rs_irq_close_owned(&irq, &own) && !irq && c.masks == masks);
    pci.removed = false;
    tests++;

    reset();
    return tests;
}

int main(void){unsigned tests=0;struct nv_rs_pci pci={.refs=1};struct ctx c={.top_result=NV_RS_IRQ_WAKE_THREAD};struct nv_rs_irq*irq=NULL;
 reset();assert(!nv_rs_irq_prepare(&pci,7,4,&ops,&c,&irq));assert(c.masks==1&&pci.refs==2&&module_refs==1);assert(nv_rs_irq_vectors(irq)==2&&nv_rs_irq_mode(irq)==1);assert(handlers[0].top(100,handlers[0].cookie)==IRQ_NONE&&c.tops==0);assert(!nv_rs_irq_arm(irq)&&enables==2);assert(handlers[0].top(100,handlers[0].cookie)==IRQ_WAKE_THREAD);assert(handlers[0].thread(100,handlers[0].cookie)==IRQ_HANDLED&&c.threads==1);assert(nv_rs_irq_arm(irq)==-EBUSY);assert(!nv_rs_irq_close(irq)&&pci.refs==1&&disables==2);tests++;
 reset();fail_alloc=1;assert(nv_rs_irq_prepare(&pci,7,4,&ops,&c,&irq)==-ENOSPC&&!irq&&pci.refs==1);tests++;
 reset();fail_request=1;assert(nv_rs_irq_prepare(&pci,7,4,&ops,&c,&irq)==-EBUSY&&!irq&&requested_handlers==0&&syncs==1&&pci.refs==1);tests++;
 reset();c.mask_error=-EIO;assert(nv_rs_irq_prepare(&pci,7,4,&ops,&c,&irq)==-EIO&&!irq&&pci.refs==1);c.mask_error=0;tests++;
 reset();choose_mode=PCI_IRQ_LEGACY;vector_result=1;assert(!nv_rs_irq_prepare(&pci,7,4,&ops,&c,&irq));assert(handlers[0].flags==IRQF_SHARED);assert(!nv_rs_irq_arm(irq)&&enables==0);assert(!nv_rs_irq_quiesce(irq)&&disables==0);assert(!nv_rs_irq_close(irq));tests++;
 reset();choose_mode=PCI_IRQ_MSI;vector_result=1;assert(!nv_rs_irq_prepare(&pci,7,4,&ops,&c,&irq));assert(nv_rs_irq_mode(irq)==NV_RS_IRQ_MSI);assert(!nv_rs_irq_arm(irq));c.mask_error=-EIO;assert(nv_rs_irq_close(irq)==-EIO&&pci.refs==2&&requested_handlers==1&&module_refs==1);c.mask_error=0;assert(!nv_rs_irq_close(irq));tests++;
 reset();assert(!nv_rs_irq_prepare(&pci,7,4,&ops,&c,&irq));c.unmask_error=-EIO;assert(nv_rs_irq_arm(irq)==-EIO&&enables==2&&disables==2);c.unmask_error=0;assert(!nv_rs_irq_arm(irq)&&enables==4);assert(!nv_rs_irq_close(irq));tests++;
 reset();assert(!nv_rs_irq_prepare(&pci,7,4,&ops,&c,&irq));c.unmask_error=-EIO;c.mask_error=-EBUSY;assert(nv_rs_irq_arm(irq)==-EBUSY&&disables==0&&requested_handlers==2);c.unmask_error=c.mask_error=0;assert(!nv_rs_irq_close(irq));tests++;
 reset();assert(!nv_rs_irq_prepare(&pci,7,4,&ops,&c,&irq));assert(!nv_rs_irq_arm(irq));pci.removed=true;assert(handlers[0].top(100,handlers[0].cookie)==IRQ_NONE);c.mask_error=-EIO;assert(!nv_rs_irq_close(irq));pci.removed=false;c.mask_error=0;tests++;
 reset();module_available=0;assert(nv_rs_irq_prepare(&pci,7,4,&ops,&c,&irq)==-ENODEV&&pci.refs==1);tests++;
 reset();assert(nv_rs_irq_prepare(&pci,0,4,&ops,&c,&irq)==-EINVAL);assert(nv_rs_irq_prepare(&pci,7,9,&ops,&c,&irq)==-EINVAL);assert(nv_rs_irq_prepare(&pci,7,4,&ops,NULL,&irq)==-EINVAL);tests++;
 reset();c.top_result=99;assert(!nv_rs_irq_prepare(&pci,7,4,&ops,&c,&irq));assert(!nv_rs_irq_arm(irq));assert(handlers[0].top(100,handlers[0].cookie)==IRQ_NONE);assert(!nv_rs_irq_close(irq));tests++;
 reset();
 vector_result = 8;
 assert(!nv_rs_irq_prepare_cold_pci(&pci, 1, 32, true, true, &ops, &c, &irq));
 assert(attempt_count == 1 && attempt_flags[0] == PCI_IRQ_MSIX);
 assert(attempt_min[0] == 8 && attempt_max[0] == 8);
 assert(!nv_rs_irq_close(irq));
 tests++;

 reset();
 rejected_modes = PCI_IRQ_MSIX | PCI_IRQ_MSI;
 choose_mode = PCI_IRQ_LEGACY;
 vector_result = 1;
 assert(!nv_rs_irq_prepare_cold_pci(&pci, 1, 4, true, true, &ops, &c, &irq));
 assert(attempt_count == 3);
 assert(attempt_flags[0] == PCI_IRQ_MSIX && attempt_min[0] == 4 && attempt_max[0] == 4);
 assert(attempt_flags[1] == PCI_IRQ_MSI && attempt_min[1] == 1 && attempt_max[1] == 1);
 assert(attempt_flags[2] == PCI_IRQ_LEGACY && attempt_min[2] == 1 && attempt_max[2] == 1);
 assert(!nv_rs_irq_close(irq));
 tests++;

 reset();
 fail_request = 1;
 assert(nv_rs_irq_prepare_cold_pci(&pci, 1, 2, true, true, &ops, &c, &irq) == -EBUSY);
 assert(attempt_count == 1 && !irq && !requested_handlers && !allocated_vectors);
 tests++;

 reset();
 choose_mode = PCI_IRQ_LEGACY;
 vector_result = 1;
 assert(!nv_rs_irq_prepare_cold_pci(&pci, 2, 4, true, true, &ops, &c, &irq));
 assert(attempt_count == 1 && attempt_flags[0] == PCI_IRQ_LEGACY);
 assert(!nv_rs_irq_close(irq));
 tests++;

 reset();
 assert(nv_rs_irq_prepare_cold_pci(&pci, 0, 4, true, false, &ops, &c, &irq) == -EIO);
 assert(attempt_count == 0 && !irq);
 tests++;

 reset();
 assert(!nv_rs_irq_register_cold_pci(&pci, 1, 2, true, true, &irq));
 assert(requested_handlers == 2 && nv_rs_irq_arm(irq) == -EOPNOTSUPP);
 assert(handlers[0].top(100, handlers[0].cookie) == IRQ_NONE);
 assert(handlers[0].thread(100, handlers[0].cookie) == IRQ_NONE);
 assert(enables == 0 && !nv_rs_irq_close(irq));
 assert(pci.refs == 1 && syncs >= 2);
 tests++;

 reset();
 assert(!nv_rs_irq_register_cold_pci(&pci, 1, 2, true, true, &irq));
 c.mask_error = -EIO;
 assert(nv_rs_irq_bind(irq, &ops, &c) == -EIO);
 assert(nv_rs_irq_arm(irq) == -EOPNOTSUPP && enables == 0);
 c.mask_error = 0;
 assert(!nv_rs_irq_bind(irq, &ops, &c));
 assert(nv_rs_irq_bind(irq, &ops, &c) == -EBUSY);
 c.top_result = NV_RS_IRQ_WAKE_THREAD;
 assert(!nv_rs_irq_arm(irq));
 assert(handlers[0].top(100, handlers[0].cookie) == IRQ_WAKE_THREAD);
 assert(handlers[0].thread(100, handlers[0].cookie) == IRQ_HANDLED);
 assert(!nv_rs_irq_close(irq) && pci.refs == 1);
 tests++;

 reset();
 fail_request = 1;
 assert(nv_rs_irq_register_cold_pci(&pci, 1, 2, true, true, &irq) == -EBUSY);
 assert(!irq && !requested_handlers && !allocated_vectors && pci.refs == 1);
 tests++;

 reset();
 unsigned int checked = checked_transitions();
 printf("IRQ adapter: legacy=%u checked=%u total=%u\n", tests, checked, tests + checked);
 return tests == 20 && checked == 5 ? 0 : 1;
}
