#include <stddef.h>
#include <ntddk.h>

#if !defined(_WIN64) || !(defined(_M_X64) || defined(__x86_64__))
#error This fixture requires Windows x86-64.
#endif

_Static_assert(sizeof(void *) == 8 && sizeof(WCHAR) == 2, "Win64 pointer and UTF-16 widths");

_Static_assert(offsetof(DRIVER_OBJECT, DriverUnload) == 104 &&
               sizeof(((DRIVER_OBJECT *)0)->DriverUnload) == 8, "DriverUnload slot");

_Static_assert(sizeof(UNICODE_STRING) == 16 && _Alignof(UNICODE_STRING) == 8, "UNICODE_STRING layout");
_Static_assert(offsetof(UNICODE_STRING, Length) == 0 && sizeof(((UNICODE_STRING *)0)->Length) == 2, "Length");
_Static_assert(offsetof(UNICODE_STRING, MaximumLength) == 2 && sizeof(((UNICODE_STRING *)0)->MaximumLength) == 2,
               "MaximumLength");
_Static_assert(offsetof(UNICODE_STRING, Buffer) == 8 && sizeof(((UNICODE_STRING *)0)->Buffer) == 8, "Buffer");

_Static_assert(sizeof(LIST_ENTRY) == 16 && _Alignof(LIST_ENTRY) == 8, "LIST_ENTRY layout");
_Static_assert(offsetof(LIST_ENTRY, Flink) == 0 && sizeof(((LIST_ENTRY *)0)->Flink) == 8, "Flink");
_Static_assert(offsetof(LIST_ENTRY, Blink) == 8 && sizeof(((LIST_ENTRY *)0)->Blink) == 8, "Blink");

_Static_assert(sizeof(IO_STATUS_BLOCK) == 16 && _Alignof(IO_STATUS_BLOCK) == 8, "IO_STATUS_BLOCK layout");
_Static_assert(offsetof(IO_STATUS_BLOCK, Status) == 0 && sizeof(((IO_STATUS_BLOCK *)0)->Status) == 4, "Status");
_Static_assert(offsetof(IO_STATUS_BLOCK, Pointer) == 0 && sizeof(((IO_STATUS_BLOCK *)0)->Pointer) == 8, "Pointer");
_Static_assert(offsetof(IO_STATUS_BLOCK, Information) == 8 && sizeof(((IO_STATUS_BLOCK *)0)->Information) == 8,
               "Information");
