#include <emscripten/heap.h>
#include <stdio.h>
#include <stdlib.h>

/* The scalar module has no host streams. */
FILE *const stdout = NULL;
FILE *const stderr = NULL;

int fprintf(FILE *stream, const char *format, ...)
{
	(void)stream;
	(void)format;
	__builtin_trap();
}

int fputs(const char *text, FILE *stream)
{
	(void)text;
	(void)stream;
	__builtin_trap();
}

void exit(int status)
{
	(void)status;
	__builtin_trap();
}

bool emscripten_resize_heap(size_t size)
{
	size_t required = size / WASM_PAGE_SIZE + (size % WASM_PAGE_SIZE != 0);
	size_t current = __builtin_wasm_memory_size(0);
	if (required <= current)
		return true;
	return __builtin_wasm_memory_grow(0, required - current) != (size_t)-1;
}
