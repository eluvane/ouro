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

enum { MAX_NODES = 1048576, MAX_QUERIES = 1048576, MAX_PAYLOAD_BYTES = 1048576 };
#define MAX_INPUT_BYTES UINT64_C(268435456)
enum replay_mode { VERIFY, REFERENCE, CANDIDATE, HYBRID_RESULT };

static FILE *input;
static uint64_t bytes_read;
static uint32_t node_count, query_count;
static ouro_v **nodes;
static size_t node_capacity;
static uint32_t verdicts[4];
static ouro_v *reference_fn, *candidate_fn;

static void fail(const char *reason)
{
	fprintf(stderr, "conversion replay: byte=%" PRIu64 " nodes=%" PRIu32
		" queries=%" PRIu32 ": %s\n", bytes_read, node_count, query_count, reason);
	exit(1);
}

static void read_exact(void *out, size_t byte_count)
{
	if (byte_count > MAX_INPUT_BYTES - bytes_read)
		fail("input byte limit exceeded");
	if (byte_count && fread(out, 1, byte_count, input) != byte_count)
		fail(ferror(input) ? "input read failed" : "truncated input");
	bytes_read += byte_count;
}

static unsigned char read_byte(void)
{
	unsigned char value;
	read_exact(&value, 1);
	return value;
}

static uint32_t read_u32_le(void)
{
	unsigned char data[4];
	read_exact(data, sizeof(data));
	return (uint32_t)data[0] | ((uint32_t)data[1] << 8) |
		((uint32_t)data[2] << 16) | ((uint32_t)data[3] << 24);
}

static ouro_v *read_ref(void)
{
	uint32_t id = read_u32_le();
	if (!id || id > node_count)
		fail("invalid node reference");
	return nodes[id - 1];
}

static ouro_v *read_node(void)
{
	uint32_t encoded_tag = read_u32_le();
	uint32_t size_or_nat = read_u32_le();
	int64_t tag = encoded_tag <= INT32_MAX ? (int64_t)encoded_tag :
		(int64_t)encoded_tag - INT64_C(4294967296);
	ouro_v *node;
	uint32_t *limbs, limb_count, i;

	if (size_or_nat > INT_MAX)
		fail("invalid node size");
	if (tag == OURO_TAG_NAT)
		return ouro_nat(size_or_nat);
	if (tag >= 0 || tag == OURO_TAG_CAT) {
		uint32_t field_count = size_or_nat;
		ouro_v **children;

		if ((tag == OURO_TAG_CAT && field_count != 2) ||
		    field_count > MAX_PAYLOAD_BYTES / sizeof(uint32_t))
			fail("invalid constructor field count");
		children = field_count ? malloc((size_t)field_count * sizeof(*children)) : NULL;
		if (field_count && !children)
			fail("constructor allocation failed");
		for (i = 0; i < field_count; ++i)
			children[i] = read_ref();
		node = ouro_ctor((int)tag, (int)field_count, children);
		free(children);
		return node;
	}
	if (tag == OURO_TAG_STR || tag == OURO_TAG_BYTES) {
		uint32_t byte_count = size_or_nat;
		unsigned char *bytes;

		if (byte_count > MAX_PAYLOAD_BYTES)
			fail("byte value too large");
		if (tag == OURO_TAG_STR) {
			unsigned char present = read_byte();
			if (present == 0 && byte_count == 0)
				return ouro_str(NULL);
			if (present != 1)
				fail("invalid string presence flag");
		}
		bytes = malloc((size_t)byte_count + 1);
		if (!bytes)
			fail("byte allocation failed");
		read_exact(bytes, byte_count);
		node = tag == OURO_TAG_STR ? ouro_str_copy_prefix((const char *)bytes, byte_count) :
			ouro_packed(bytes, byte_count);
		free(bytes);
		return node;
	}
	limb_count = size_or_nat;
	if (tag != OURO_TAG_BIG_NAT || !limb_count || limb_count > MAX_PAYLOAD_BYTES / sizeof(uint32_t))
		fail("unsupported runtime value");
	/* Packed Nats wider than 64 bits have no public scalar constructor. */
	node = ouro_alloc((unsigned long)(sizeof(*node) + limb_count * sizeof(*limbs)));
	node->tag = OURO_TAG_BIG_NAT;
	node->n = (int)limb_count;
	node->u.inl[0] = node->u.inl[1] = NULL;
	limbs = (uint32_t *)(node + 1);
	for (i = 0; i < limb_count; ++i)
		limbs[i] = read_u32_le();
	if (!limbs[limb_count - 1] || (limb_count == 1 && limbs[0] <= INT_MAX))
		fail("noncanonical large Nat");
	return node;
}

static void append_node(void)
{
	ouro_v **grown;
	if (node_count >= MAX_NODES)
		fail("node limit exceeded");
	if (node_count == node_capacity) {
		node_capacity = node_capacity ? node_capacity * 2 : 256;
		grown = realloc(nodes, node_capacity * sizeof(*nodes));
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
	while ((kind = read_byte()) != 'E') {
		if (kind == 'N')
			append_node();
		else if (kind == 'Q')
			replay_query(mode);
		else
			fail("unknown replay record");
	}
	final_nodes = read_u32_le();
	final_queries = read_u32_le();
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
