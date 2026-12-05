#include "ouro_rt.h"

__attribute__((export_name("diagnostic_alloc_bytes")))
uint64_t diagnostic_alloc_bytes(void)
{
    return ouro_heap_total_alloc_bytes();
}

__attribute__((export_name("diagnostic_live_bytes")))
uint64_t diagnostic_live_bytes(void)
{
    return ouro_heap_live_bytes();
}
