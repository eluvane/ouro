#include "ouro_rt.h"

static const int retained_bank = 1;
static ouro_v *pending;
static uint64_t generation;

static ouro_v *box_bool(uint32_t value)
{
    if (value > 1)
        __builtin_trap();
    return ouro_ctor(value == 1 ? 0 : 1, 0, 0);
}

static ouro_v *capture(uint32_t value)
{
    ouro_v *closure = ouro_apply(ouro_export_value(entry_index()), box_bool(value));
    if (closure == 0 || closure->tag != OURO_TAG_CLOS)
        __builtin_trap();
    return closure;
}

static uint32_t apply_choice(ouro_v *closure, uint32_t event)
{
    ouro_v *result = ouro_apply(closure, box_bool(event));
    if (result == 0 || result->n != 0 || result->tag < 0 || result->tag > 1)
        __builtin_trap();
    return result->tag == 0 ? 2 : 1;
}

static void release_capture(void)
{
    pending = 0;
    ouro_perm_reset_bank(retained_bank);
}

__attribute__((export_name("begin_choice")))
uint64_t begin_choice(uint32_t initial)
{
    if (pending != 0 || generation == UINT64_MAX)
        return 0;
    /* Leaving the child copies its survivor into the selected outer bank. */
    ouro_perm_select(retained_bank);
    ouro_perm_begin();
    ouro_heap_context *scope = ouro_heap_context_enter();
    pending = ouro_heap_context_leave(scope, capture(initial));
    ouro_perm_end();
    ouro_perm_select(0);
    return ++generation;
}

__attribute__((export_name("complete_choice")))
uint32_t complete_choice(uint64_t token, uint32_t event)
{
    if (pending == 0 || token != generation)
        return 0;
    ouro_heap_context *scope = ouro_heap_context_enter();
    uint32_t value = apply_choice(pending, event);
    ouro_heap_context_leave(scope, 0);
    release_capture();
    return value;
}

__attribute__((export_name("cancel_choice")))
uint32_t cancel_choice(uint64_t token)
{
    if (pending == 0 || token != generation)
        return 0;
    release_capture();
    return 1;
}

__attribute__((export_name("reuse_scopes")))
void reuse_scopes(void)
{
    for (uint32_t index = 0; index < 32; ++index) {
        uint32_t initial = index % 2;
        uint32_t event = (index / 2) % 2;
        ouro_heap_context *scope = ouro_heap_context_enter();
        uint32_t result = apply_choice(capture(initial), event);
        ouro_heap_context_leave(scope, 0);
        if (result != (initial ^ event) + 1)
            __builtin_trap();
    }
}

__attribute__((export_name("live_bytes")))
uint64_t live_bytes(void)
{
    return ouro_heap_live_bytes();
}
