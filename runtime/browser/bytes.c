#include "ouro_rt.h"

#include <string.h>

enum {
    INVALID_OUTPUT = -1,
    OUTPUT_LIMIT = -2,
    INPUT_LIMIT = -3,
};

static unsigned char incoming_window[OURO_BROWSER_BYTES_LIMIT];
static unsigned char outgoing_window[OURO_BROWSER_BYTES_LIMIT];

__attribute__((export_name("input_offset")))
uint32_t input_offset(void)
{
    return (uint32_t)(uintptr_t)incoming_window;
}

__attribute__((export_name("output_offset")))
uint32_t output_offset(void)
{
    return (uint32_t)(uintptr_t)outgoing_window;
}

__attribute__((export_name("buffer_limit")))
uint32_t buffer_limit(void)
{
    return OURO_BROWSER_BYTES_LIMIT;
}

static int checked_byte(ouro_v *value, unsigned char *byte)
{
    unsigned int remaining = UINT8_MAX;
    while (value != 0 && value->tag == 1 && value->n == 1) {
        if (remaining == 0)
            return 0;
        --remaining;
        value = OURO_F(value, 0);
    }
    unsigned long suffix;
    if (!ouro_nat_to_ulong(value, &suffix) || suffix > remaining)
        return 0;
    *byte = (unsigned char)(UINT8_MAX - remaining + suffix);
    return 1;
}

static int snapshot_result(ouro_v *value)
{
    size_t used = 0;
    while (value != 0) {
        if (value->tag == OURO_TAG_BYTES && value->n >= 0 && value->u.s != 0) {
            size_t size = (size_t)value->n;
            if (size > sizeof(outgoing_window) - used)
                return OUTPUT_LIMIT;
            memcpy(outgoing_window + used, value->u.s, size);
            return (int)(used + size);
        }
        if (value->tag == 0 && value->n == 0)
            return (int)used;
        if (value->tag != 1 || value->n != 2)
            return INVALID_OUTPUT;
        if (used == sizeof(outgoing_window))
            return OUTPUT_LIMIT;
        if (!checked_byte(OURO_F(value, 0), outgoing_window + used))
            return INVALID_OUTPUT;
        ++used;
        value = OURO_F(value, 1);
    }
    return INVALID_OUTPUT;
}

__attribute__((export_name("invoke_bytes")))
int32_t invoke_bytes(uint32_t size)
{
    if (size > sizeof(incoming_window))
        return INPUT_LIMIT;
    ouro_rt_warmup();
    ouro_heap_context *scope = ouro_heap_context_enter();
    ouro_v *input = ouro_packed(incoming_window, size);
    memset(incoming_window, 0, size);
    ouro_v *result = ouro_apply(ouro_export_value(named_entry_index(OURO_BROWSER_BYTES_ENTRY)), input);
    int32_t status = snapshot_result(result);
    ouro_heap_context_leave(scope, 0);
    return status;
}
