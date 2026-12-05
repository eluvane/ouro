#include <limits.h>
#include <stddef.h>
#include <stdint.h>

_Static_assert(CHAR_BIT == 8, "browser bytes have eight bits");
_Static_assert(__BYTE_ORDER__ == __ORDER_LITTLE_ENDIAN__, "browser byte order");
_Static_assert(sizeof(void *) == 4 && _Alignof(void *) == 4, "browser pointer layout");
_Static_assert(sizeof(size_t) == 4 && _Alignof(size_t) == 4, "browser USize layout");
_Static_assert(sizeof(uint8_t) == 1 && _Alignof(uint8_t) == 1, "browser U8 layout");
_Static_assert(sizeof(int32_t) == 4 && _Alignof(int32_t) == 4, "browser I32 layout");
_Static_assert(sizeof(uint32_t) == 4 && _Alignof(uint32_t) == 4, "browser U32 layout");
_Static_assert(sizeof(uint64_t) == 8 && _Alignof(uint64_t) == 8, "browser U64 layout");
