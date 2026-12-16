#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <windows.h>

#if !defined(_WIN64) || !(defined(__x86_64__) || defined(_M_X64))
#error This fixture requires Windows x86-64.
#endif

typedef BOOL (WINAPI *FileAttributesEx)(LPCWSTR, GET_FILEEX_INFO_LEVELS, LPVOID);
_Static_assert(_Generic(&GetFileAttributesExW, FileAttributesEx: 1, default: 0), "GetFileAttributesExW signature");
_Static_assert(GetFileExInfoStandard == 0, "standard information class");
_Static_assert(sizeof(void *) == 8 && sizeof(WCHAR) == 2 && sizeof(BOOL) == 4, "Win64 scalar widths");
_Static_assert(sizeof(GET_FILEEX_INFO_LEVELS) == 4 && sizeof(DWORD) == 4, "information class and word width");
_Static_assert(sizeof(FILETIME) == 8 && _Alignof(FILETIME) == 4, "FILETIME layout");
_Static_assert(offsetof(FILETIME, dwLowDateTime) == 0 && offsetof(FILETIME, dwHighDateTime) == 4, "FILETIME words");
_Static_assert(sizeof(WIN32_FILE_ATTRIBUTE_DATA) == 36 && _Alignof(WIN32_FILE_ATTRIBUTE_DATA) == 4, "record layout");
_Static_assert(offsetof(WIN32_FILE_ATTRIBUTE_DATA, dwFileAttributes) == 0, "attributes");
_Static_assert(offsetof(WIN32_FILE_ATTRIBUTE_DATA, ftCreationTime) == 4, "creation time");
_Static_assert(offsetof(WIN32_FILE_ATTRIBUTE_DATA, ftLastAccessTime) == 12, "last access time");
_Static_assert(offsetof(WIN32_FILE_ATTRIBUTE_DATA, ftLastWriteTime) == 20, "last write time");
_Static_assert(offsetof(WIN32_FILE_ATTRIBUTE_DATA, nFileSizeHigh) == 28, "size high word");
_Static_assert(offsetof(WIN32_FILE_ATTRIBUTE_DATA, nFileSizeLow) == 32, "size low word");

struct layout_sample {
    uint8_t tag;
    FILETIME stamp;
    void *owner;
    double coefficients[2];
    uint16_t flags;
};

_Static_assert(sizeof(struct layout_sample) == 48 && _Alignof(struct layout_sample) == 8, "sample layout");
_Static_assert(offsetof(struct layout_sample, tag) == 0, "sample tag");
_Static_assert(offsetof(struct layout_sample, stamp) == 4, "nested record alignment");
_Static_assert(offsetof(struct layout_sample, owner) == 16, "pointer alignment");
_Static_assert(offsetof(struct layout_sample, coefficients) == 24, "array alignment");
_Static_assert(offsetof(struct layout_sample, flags) == 40, "flags offset");

int main(void)
{
    WIN32_FILE_ATTRIBUTE_DATA metadata;
    if (!GetFileAttributesExW(L"f", GetFileExInfoStandard, &metadata))
        return (int)GetLastError();

    const DWORD words[] = {
        metadata.dwFileAttributes,
        metadata.ftCreationTime.dwLowDateTime, metadata.ftCreationTime.dwHighDateTime,
        metadata.ftLastAccessTime.dwLowDateTime, metadata.ftLastAccessTime.dwHighDateTime,
        metadata.ftLastWriteTime.dwLowDateTime, metadata.ftLastWriteTime.dwHighDateTime,
        metadata.nFileSizeHigh, metadata.nFileSizeLow
    };
    for (size_t index = 0; index < sizeof(words) / sizeof(words[0]); ++index)
        if (printf("%lu\n", (unsigned long)words[index]) < 0)
            return 70;
    return fflush(stdout) == 0 ? 0 : 70;
}
