#include "ouro_rt.h"

#include <inttypes.h>
#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#ifdef _WIN32
#include <fcntl.h>
#include <io.h>
#endif

ouro_v *ouro_trace_lookup(const char *name);

enum { MAX_NODES = 1048576, MAX_QUERIES = 1048576, MAX_PAYLOAD = 1048576 };
enum replay_mode { VERIFY, REFERENCE, CANDIDATE, HYBRID_RESULT };

static FILE *input;
static uint64_t bytes_read;
static uint32_t node_count, query_count;
static ouro_v **nodes;
static size_t capacity;
static uint32_t verdicts[4];
static ouro_v *reference_fn, *candidate_fn;

static void fail(const char *reason)
{
	fprintf(stderr, "conversion replay: byte=%" PRIu64 " nodes=%" PRIu32
		" queries=%" PRIu32 ": %s\n", bytes_read, node_count, query_count, reason);
	exit(1);
}

static void read_exact(void *out, size_t length)
{
	if (length > UINT64_C(268435456) - bytes_read)
		fail("input byte limit exceeded");
	if (length && fread(out, 1, length, input) != length)
		fail(ferror(input) ? "input read failed" : "truncated input");
	bytes_read += length;
}

static unsigned char byte(void)
{
	unsigned char value;
	read_exact(&value, 1);
	return value;
}

static uint32_t word(void)
{
	unsigned char data[4];
	read_exact(data, sizeof(data));
	return (uint32_t)data[0] | ((uint32_t)data[1] << 8) |
		((uint32_t)data[2] << 16) | ((uint32_t)data[3] << 24);
}

static ouro_v *read_ref(void)
{
	uint32_t id = word();
	if (!id || id > node_count)
		fail("invalid node reference");
	return nodes[id - 1];
}

static ouro_v *read_node(void)
{
	uint32_t encoded = word(), n = word();
	int64_t tag = encoded <= INT32_MAX ? (int64_t)encoded : (int64_t)encoded - INT64_C(4294967296);
	ouro_v *v, **children;
	unsigned char *bytes;
	uint32_t *limbs, i;
	if (n > INT_MAX)
		fail("invalid node size");
	if (tag == OURO_TAG_NAT)
		return ouro_nat(n);
	if (tag >= 0 || tag == OURO_TAG_CAT) {
		if ((tag == OURO_TAG_CAT && n != 2) || n > MAX_PAYLOAD / sizeof(uint32_t))
			fail("invalid constructor field count");
		children = n ? malloc((size_t)n * sizeof(*children)) : NULL;
		if (n && !children)
			fail("constructor allocation failed");
		for (i = 0; i < n; ++i)
			children[i] = read_ref();
		v = ouro_ctor((int)tag, (int)n, children);
		free(children);
		return v;
	}
	if (tag == OURO_TAG_STR || tag == OURO_TAG_BYTES) {
		if (n > MAX_PAYLOAD)
			fail("byte value too large");
		if (tag == OURO_TAG_STR) {
			unsigned char present = byte();
			if (present == 0 && n == 0)
				return ouro_str(NULL);
			if (present != 1)
				fail("invalid string presence flag");
		}
		bytes = malloc((size_t)n + 1);
		if (!bytes)
			fail("byte allocation failed");
		read_exact(bytes, n);
		v = tag == OURO_TAG_STR ? ouro_str_copy_prefix((const char *)bytes, n) : ouro_packed(bytes, n);
		free(bytes);
		return v;
	}
	if (tag != OURO_TAG_BIG_NAT || !n || n > MAX_PAYLOAD / sizeof(uint32_t))
		fail("unsupported runtime value");
	/* Packed Nats wider than 64 bits have no public scalar constructor. */
	v = ouro_alloc((unsigned long)(sizeof(*v) + n * sizeof(*limbs)));
	v->tag = OURO_TAG_BIG_NAT;
	v->n = (int)n;
	v->u.inl[0] = v->u.inl[1] = NULL;
	limbs = (uint32_t *)(v + 1);
	for (i = 0; i < n; ++i)
		limbs[i] = word();
	if (!limbs[n - 1] || (n == 1 && limbs[0] <= INT_MAX))
		fail("noncanonical large Nat");
	return v;
}

static void append_node(void)
{
	ouro_v **grown;
	if (node_count >= MAX_NODES)
		fail("node limit exceeded");
	if (node_count == capacity) {
		capacity = capacity ? capacity * 2 : 256;
		grown = realloc(nodes, capacity * sizeof(*nodes));
		if (!grown)
			fail("node table allocation failed");
		nodes = grown;
	}
	nodes[node_count] = read_node();
	++node_count;
}

static int reference_code(ouro_v *value)
{
	ouro_v *field;
	if (value && value->tag == 1 && value->n == 0)
		return 2;
	if (value && (value->tag == 0 || value->tag == 2) && value->n == 1) {
		field = OURO_F(value, 0);
		if (field && field->n == 0 && field->tag >= 0) {
			if (value->tag == 0 && field->tag <= 1)
				return field->tag;
			if (value->tag == 2 && field->tag <= 13)
				return 3 + field->tag;
		}
	}
	fail("invalid NormalizeResult Bool");
	return 0;
}

static int run_call(ouro_v *fn, ouro_v **args, int candidate)
{
	/* The corpus belongs to the outer heap. Discard each call's scratch. */
	ouro_heap_context *context = ouro_heap_context_enter();
	ouro_v *result = fn;
	int i, code;
	for (i = 0; i < 4; ++i)
		result = ouro_apply(result, args[i]);
	if (candidate) {
		if (!result || result->n != 0 || result->tag < 0 || result->tag > 3)
			fail("invalid DemandVerdict");
		code = result->tag;
	} else {
		code = reference_code(result);
	}
	(void)ouro_heap_context_leave(context, NULL);
	return code;
}

static void replay_query(enum replay_mode mode)
{
	ouro_v *args[4];
	int expected, actual, candidate, i;
	if (query_count == MAX_QUERIES)
		fail("query limit exceeded");
	++query_count;
	for (i = 0; i < 4; ++i)
		args[i] = read_ref();
	expected = reference_code(read_ref());
	if (mode != CANDIDATE) {
		actual = run_call(reference_fn, args, 0);
		if (actual != expected) {
			const char *worker = mode == HYBRID_RESULT ? "hybrid" : "reference";
			fprintf(stderr, "conversion replay: captured=%d %s=%d\n", expected, worker, actual);
			fail(mode == HYBRID_RESULT ? "hybrid result changed" : "reference result changed");
		}
		if (mode == HYBRID_RESULT) {
			printf("H %" PRIu32 " %d\n", query_count, actual);
			return;
		}
	}
	if (mode != REFERENCE) {
		candidate = run_call(candidate_fn, args, 1);
		if (mode == VERIFY)
			printf("Q %" PRIu32 " %d %d\n", query_count, expected, candidate);
		if (candidate < 2 && candidate != expected) {
			fprintf(stderr, "conversion replay: captured=%d candidate=%d\n", expected, candidate);
			fail("candidate disagrees with reference");
		}
		++verdicts[candidate];
	}
}

int main(int argc, char **argv)
{
	enum replay_mode mode;
	unsigned char magic[8], kind;
	uint32_t final_nodes, final_queries;
	const char *engine, *stats;
	if (!ouro_host_utf8_argv(&argc, &argv) || (argc != 2 && argc != 3)) {
		fputs("usage: replay (verify|reference|candidate|hybrid-result) [INPUT]\n", stderr);
		return 2;
	}
	if (strcmp(argv[1], "verify") == 0)
		mode = VERIFY;
	else if (strcmp(argv[1], "reference") == 0)
		mode = REFERENCE;
	else if (strcmp(argv[1], "candidate") == 0)
		mode = CANDIDATE;
	else if (strcmp(argv[1], "hybrid-result") == 0)
		mode = HYBRID_RESULT;
	else {
		fputs("conversion replay: unknown mode\n", stderr);
		return 2;
	}
	engine = getenv("OURO_CONVERSION_ENGINE");
	if (mode == HYBRID_RESULT) {
		stats = getenv("OURO_CONVERSION_STATS");
		if (getenv("OURO_CONVERSION_TRACE"))
			fail("hybrid-result replay requires conversion tracing disabled");
		if (!engine || strcmp(engine, "hybrid") != 0 || !stats || !stats[0])
			fail("hybrid-result replay requires OURO_CONVERSION_ENGINE=hybrid and OURO_CONVERSION_STATS");
	} else if (getenv("OURO_CONVERSION_TRACE") || engine) {
		fail("replay needs the canonical reference worker");
	}
	input = argc == 3 ? ouro_host_fopen(argv[2], "rb") : stdin;
	if (!input)
		fail("could not open replay input");
#ifdef _WIN32
	if (input == stdin && _setmode(_fileno(stdin), _O_BINARY) == -1)
		fail("could not select binary input");
#endif
	read_exact(magic, sizeof(magic));
	if (memcmp(magic, "OUROCV1\n", sizeof(magic)) != 0)
		fail("unrecognized replay format");
	reference_fn = ouro_trace_lookup("trace_reference");
	candidate_fn = ouro_trace_lookup("trace_candidate");
	if (!reference_fn || !candidate_fn)
		fail("missing conversion export");
	while ((kind = byte()) != 'E') {
		if (kind == 'N')
			append_node();
		else if (kind == 'Q')
			replay_query(mode);
		else
			fail("unknown replay record");
	}
	final_nodes = word();
	final_queries = word();
	if (final_nodes != node_count || final_queries != query_count)
		fail("trailer count mismatch");
	if (fgetc(input) != EOF || ferror(input))
		fail("invalid end of stream");
	if (argc == 3 && fclose(input) != 0)
		fail("closing input failed");
	free(nodes);
	if (mode == HYBRID_RESULT) {
		if (!query_count)
			fail("hybrid-result replay requires a conversion query");
		printf("HYBRID_DONE %" PRIu32 " %" PRIu32 "\n", node_count, query_count);
	} else {
		printf("DONE %" PRIu32 " %" PRIu32 " %" PRIu32 " %" PRIu32 " %" PRIu32 " %" PRIu32 "\n",
			node_count, query_count, verdicts[0], verdicts[1], verdicts[2], verdicts[3]);
	}
	return fflush(stdout) == 0 ? 0 : 1;
}
