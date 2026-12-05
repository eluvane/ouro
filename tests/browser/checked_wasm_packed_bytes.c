#include "ouro_rt.h"

static const unsigned char sample[64] = {0, 1, 2, 127, 128, 255, 42, [63] = 90};
static ouro_v *packed;
static uint64_t storage_bytes;

static ouro_v *packed_sample(void)
{
    if (packed == 0) {
        ouro_rt_warmup();
        uint64_t before = ouro_heap_total_alloc_bytes();
        ouro_static_begin();
        packed = ouro_packed(sample, sizeof(sample));
        ouro_static_end();
        storage_bytes = ouro_heap_total_alloc_bytes() - before;
    }
    if (packed->tag != OURO_TAG_BYTES || packed->n != sizeof(sample) || packed->u.s == 0)
        __builtin_trap();
    return packed;
}

__attribute__((export_name("packed_size")))
uint32_t packed_size(void)
{
    return (uint32_t)packed_sample()->n;
}

__attribute__((export_name("packed_storage_bytes")))
uint64_t packed_storage_bytes(void)
{
    (void)packed_sample();
    return storage_bytes;
}

__attribute__((export_name("packed_check_prefix")))
uint32_t packed_check_prefix(void)
{
    ouro_v *value = packed_sample();
    ouro_heap_context *context = ouro_heap_context_enter();
    ouro_v *accepted = ouro_apply(ouro_export_value(entry_index()), value);
    if (accepted == 0 || accepted->n != 0 || accepted->tag < 0 || accepted->tag > 1)
        __builtin_trap();
    uint32_t result = accepted->tag == 0;
    ouro_heap_context_leave(context, 0);
    return result;
}

__attribute__((export_name("packed_read_byte")))
uint32_t packed_read_byte(uint32_t index)
{
    ouro_v *value = packed_sample();
    if (index >= (uint32_t)value->n)
        return 256;
    return (unsigned char)value->u.s[index];
}
