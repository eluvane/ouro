#include "trace_store.h"

#include <string.h>

FILE *ouro_host_fopen(const char *path, const char *mode)
{
	return fopen(path, mode);
}

static int matches_expected_trace(const char *path)
{
	static const char expected[] =
		"[\"ouro-conversion-trace\",1,null]\n"
		"[\"node\",1,0,0,[]]\n"
		"[\"node\",2,1,0,[]]\n"
		"[\"node\",3,2,0,[]]\n"
		"[\"node\",4,3,0,[]]\n"
		"[\"node\",5,0,2,[3,4]]\n"
		"[\"query\",1,[1,1,2],1,5,4,3,1]\n"
		"[\"node\",6,4,0,[]]\n"
		"[\"node\",7,0,2,[3,6]]\n"
		"[\"query\",2,[1,1,2],1,7,6,3,1]\n"
		"[\"node\",8,5,0,[]]\n"
		"[\"node\",9,0,2,[3,8]]\n"
		"[\"query\",3,[2,1,8],1,9,8,3,1]\n"
		"[\"node\",10,6,0,[]]\n"
		"[\"node\",11,0,2,[3,10]]\n"
		"[\"query\",4,[3,1,10],1,11,10,3,1]\n"
		"[\"node\",12,7,0,[]]\n"
		"[\"node\",13,0,2,[3,12]]\n"
		"[\"query\",5,[1,1,2],1,13,12,3,1]\n"
		"[\"complete\",13,5]\n";
	char actual[sizeof expected];
	FILE *file = fopen(path, "rb");
	size_t length;
	int matches;

	if (file == NULL)
		return 0;
	length = fread(actual, 1, sizeof actual, file);
	matches = length == sizeof expected - 1 && !ferror(file) &&
		memcmp(actual, expected, length) == 0;
	return fclose(file) == 0 && matches;
}

int main(int argc, char **argv)
{
	ouro_v mode = {.tag = 0};
	ouro_v item = {.tag = 1};
	ouro_v entry = {.tag = 2};
	ouro_v input = {.tag = 0, .n = 2, .u.inl = {&entry, &mode}};
	ouro_v temporary = {0};
	ouro_v environment = {.tag = 0, .n = 2, .u.inl = {&entry, &temporary}};
	ConversionTraceStore *store;
	const char *error = NULL;

	if (argc != 2) {
		fputs("usage: trace_store_test NEW_TRACE_PATH\n", stderr);
		return 1;
	}
	store = trace_store_open(argv[1], NULL, &error);
	if (store == NULL)
		goto fail;
	if (!trace_store_enter_declaration(store, &mode, &item, &input))
		goto abort_trace;
	for (int query = 0; query < 5; ++query) {
		int nested = query == 2 || query == 3;

		/* Reuse the address as a checker heap can after a query or scope ends. */
		temporary.tag = 3 + query;
		if (nested && !trace_store_enter_declaration(store, &mode, &temporary, &environment))
			goto abort_trace;
		if (!trace_store_query(store, &mode, &environment, &temporary, &entry, &mode))
			goto abort_trace;
		if (nested && !trace_store_leave_declaration(store))
			goto abort_trace;
	}
	if (!trace_store_leave_declaration(store))
		goto abort_trace;
	if (!trace_store_finish(store, &error))
		goto fail;
	if (matches_expected_trace(argv[1]))
		return 0;
	error = "wrong trace after value address reuse";
	goto fail;

abort_trace:
	error = trace_store_error(store);
	trace_store_abort(store);
fail:
	fprintf(stderr, "%s: %s\n", argv[1], error != NULL ? error : "could not capture trace");
	return 1;
}
