#include "trace_store.h"

#include <inttypes.h>
#include <limits.h>
#include <stdarg.h>
#include <stdlib.h>
#include <string.h>

enum {
	TRACE_MAX_NODES = 1048576,
	TRACE_MAX_QUERIES = 1048576,
	TRACE_MAX_DEPTH = 4096,
	TRACE_MAX_FIELDS = 64,
	TRACE_MAX_PAYLOAD = 1048576,
	TRACE_MAX_ROOT = 32768,
	TRACE_MAX_PROBES = 256
};

#define TRACE_MAX_MEMORY (128U * 1024U * 1024U)
#define TRACE_MAX_FILE UINT64_C(268435456)
#define TRACE_MAX_STEPS UINT64_C(100000000)
#define TRACE_MAX_PAYLOAD_WORK UINT64_C(1073741824)
#define TRACE_NULL_STRING UINT32_MAX
#define TRACE_VISITING UINT32_MAX

typedef struct {
	uint64_t hash;
	uint32_t offset;
	uint32_t height;
	int tag;
	int n;
} TraceNode;

typedef struct {
	const ouro_v *value;
	/* Zero marks a known address awaiting capture. */
	uint32_t id;
} TraceVisit;

typedef struct {
	TraceVisit *entries;
	size_t count;
	size_t capacity;
} TraceVisits;

typedef struct {
	const ouro_v *value;
	TraceVisits *visits;
	uint32_t next;
	uint32_t height;
	uint32_t children[TRACE_MAX_FIELDS];
} TraceFrame;

typedef struct {
	TraceVisits visits;
	TraceVisits *stable;
	TraceFrame *frames;
	size_t depth;
	size_t frame_capacity;
} TraceQuery;

typedef struct TraceDeclaration {
	struct TraceDeclaration *previous;
	const ouro_v *mode;
	const ouro_v *item;
	const ouro_v *environment;
	TraceVisits stable;
	uint64_t ordinal;
} TraceDeclaration;

struct ConversionTraceStore {
	FILE *file;
	const char *error;
	TraceDeclaration *declaration;
	TraceNode *nodes;
	uint32_t *index;
	unsigned char *payloads;
	size_t node_capacity;
	size_t index_capacity;
	size_t payload_size;
	size_t payload_capacity;
	size_t memory;
	uint32_t node_count;
	uint32_t query_count;
	uint64_t declaration_count;
	uint64_t file_bytes;
	uint64_t steps;
	uint64_t payload_work;
};

static int trace_error(ConversionTraceStore *store, const char *error)
{
	if (store->error == NULL)
		store->error = error;
	return 0;
}

static void *trace_resize(ConversionTraceStore *store, void *memory, size_t old_size, size_t new_size)
{
	void *resized;

	/* Count both allocations while realloc can hold them. */
	if (new_size > TRACE_MAX_MEMORY - store->memory) {
		trace_error(store, "trace memory limit reached");
		return NULL;
	}
	resized = realloc(memory, new_size);
	if (resized == NULL) {
		trace_error(store, "could not allocate trace memory");
		return NULL;
	}
	store->memory += new_size - old_size;
	return resized;
}

static void trace_free(ConversionTraceStore *store, void *memory, size_t size)
{
	free(memory);
	store->memory -= size;
}

static int trace_write(ConversionTraceStore *store, const char *data, size_t size)
{
	if (size > TRACE_MAX_FILE - store->file_bytes)
		return trace_error(store, "trace file size limit reached");
	if (fwrite(data, 1, size, store->file) != size)
		return trace_error(store, "could not write trace file");
	store->file_bytes += size;
	return 1;
}

static int trace_format(ConversionTraceStore *store, const char *format, ...)
{
	char buffer[192];
	int size;
	va_list arguments;

	va_start(arguments, format);
	size = vsnprintf(buffer, sizeof buffer, format, arguments);
	va_end(arguments);
	if (size < 0 || (size_t)size >= sizeof buffer)
		return trace_error(store, "could not format trace row");
	return trace_write(store, buffer, (size_t)size);
}

static int trace_write_hex(ConversionTraceStore *store, const unsigned char *data, size_t size)
{
	static const char digits[] = "0123456789abcdef";
	char buffer[4096];

	if (!trace_write(store, "\"", 1))
		return 0;
	while (size != 0) {
		size_t chunk = size < sizeof buffer / 2 ? size : sizeof buffer / 2;
		for (size_t i = 0; i < chunk; ++i) {
			buffer[2 * i] = digits[data[i] >> 4];
			buffer[2 * i + 1] = digits[data[i] & 15U];
		}
		if (!trace_write(store, buffer, 2 * chunk))
			return 0;
		data += chunk;
		size -= chunk;
	}
	return trace_write(store, "\"", 1);
}

static int trace_write_words(ConversionTraceStore *store, const uint32_t *words, int count)
{
	if (!trace_write(store, "[", 1))
		return 0;
	for (int i = 0; i < count; ++i)
		if (!trace_format(store, "%s%" PRIu32, i == 0 ? "" : ",", words[i]))
			return 0;
	return trace_write(store, "]", 1);
}

static int trace_write_node(ConversionTraceStore *store, uint32_t id, const TraceNode *node,
	const void *payload)
{
	int written;

	if (!trace_format(store, "[\"node\",%" PRIu32 ",%d,%d,", id, node->tag, node->n))
		return 0;
	if (node->tag == OURO_TAG_NAT || node->offset == TRACE_NULL_STRING)
		written = trace_write(store, "null", 4);
	else if (node->tag == OURO_TAG_BYTES || node->tag == OURO_TAG_STR)
		written = trace_write_hex(store, payload, (size_t)node->n);
	else
		written = trace_write_words(store, payload, node->n);
	return written && trace_write(store, "]\n", 2);
}

static uint64_t trace_mix(uint64_t hash)
{
	hash = (hash ^ (hash >> 30)) * UINT64_C(0xbf58476d1ce4e5b9);
	hash = (hash ^ (hash >> 27)) * UINT64_C(0x94d049bb133111eb);
	return hash ^ (hash >> 31);
}

static uint64_t trace_node_hash(const TraceNode *node, const unsigned char *payload, size_t size)
{
	uint64_t hash = trace_mix(((uint64_t)(uint32_t)node->tag << 32) | (uint32_t)node->n);

	if (node->offset == TRACE_NULL_STRING)
		hash ^= UINT64_C(0x9e3779b97f4a7c15);
	for (size_t i = 0; i < size; ++i)
		hash = (hash ^ payload[i]) * UINT64_C(1099511628211);
	return trace_mix(hash);
}

static size_t trace_payload_size(const TraceNode *node)
{
	if (node->tag == OURO_TAG_NAT)
		return 0;
	if (node->tag == OURO_TAG_BYTES || node->tag == OURO_TAG_STR)
		return (size_t)node->n;
	return (size_t)node->n * sizeof(uint32_t);
}

static int trace_charge_payload(ConversionTraceStore *store, size_t size)
{
	if (size > TRACE_MAX_PAYLOAD_WORK - store->payload_work)
		return trace_error(store, "trace payload work limit reached");
	store->payload_work += size;
	return 1;
}

static uint32_t *trace_node_slot(ConversionTraceStore *store, uint32_t *index, size_t capacity,
	const TraceNode *key, const void *payload, size_t size)
{
	size_t spot = (size_t)key->hash & (capacity - 1);

	for (unsigned probe = 0; probe < TRACE_MAX_PROBES; ++probe) {
		uint32_t *slot = &index[spot];
		const TraceNode *node;
		if (*slot == 0)
			return slot;
		node = &store->nodes[*slot - 1];
		if (node->hash == key->hash && node->tag == key->tag && node->n == key->n &&
		    (node->offset == TRACE_NULL_STRING) == (key->offset == TRACE_NULL_STRING)) {
			if (size == 0)
				return slot;
			if (!trace_charge_payload(store, size))
				return NULL;
			if (memcmp(store->payloads + node->offset, payload, size) == 0)
				return slot;
		}
		spot = (spot + 1) & (capacity - 1);
	}
	trace_error(store, "trace structural index probe limit reached");
	return NULL;
}

static int trace_grow_node_index(ConversionTraceStore *store)
{
	size_t capacity = store->index_capacity == 0 ? 256 : store->index_capacity * 2;
	uint32_t *index = trace_resize(store, NULL, 0, capacity * sizeof *index);

	if (index == NULL)
		return 0;
	memset(index, 0, capacity * sizeof *index);
	for (uint32_t id = 1; id <= store->node_count; ++id) {
		const TraceNode *node = &store->nodes[id - 1];
		size_t size = trace_payload_size(node);
		const void *payload = size == 0 ? NULL : store->payloads + node->offset;
		uint32_t *slot = trace_node_slot(store, index, capacity, node, payload, size);
		if (slot == NULL) {
			trace_free(store, index, capacity * sizeof *index);
			return 0;
		}
		*slot = id;
	}
	trace_free(store, store->index, store->index_capacity * sizeof *index);
	store->index = index;
	store->index_capacity = capacity;
	return 1;
}

static int trace_reserve_node(ConversionTraceStore *store, size_t size)
{
	if (store->node_count == TRACE_MAX_NODES)
		return trace_error(store, "trace node limit reached");
	if (store->node_count == store->node_capacity) {
		size_t capacity = store->node_capacity == 0 ? 256 : store->node_capacity * 2;
		TraceNode *nodes = trace_resize(store, store->nodes, store->node_capacity * sizeof *nodes,
			capacity * sizeof *nodes);
		if (nodes == NULL)
			return 0;
		store->nodes = nodes;
		store->node_capacity = capacity;
	}
	if (size > store->payload_capacity - store->payload_size) {
		size_t capacity = store->payload_capacity == 0 ? 4096 : store->payload_capacity * 2;
		unsigned char *payloads;
		while (capacity < store->payload_size + size)
			capacity *= 2;
		payloads = trace_resize(store, store->payloads, store->payload_capacity, capacity);
		if (payloads == NULL)
			return 0;
		store->payloads = payloads;
		store->payload_capacity = capacity;
	}
	return 1;
}

static int trace_has_fields(const ouro_v *value)
{
	return value->tag >= 0 || value->tag == OURO_TAG_CAT;
}

static uint32_t trace_intern(ConversionTraceStore *store, const TraceFrame *frame)
{
	const ouro_v *value = frame->value;
	TraceNode key = {.height = frame->height, .tag = value->tag, .n = value->n};
	size_t size = trace_payload_size(&key);
	const void *payload = NULL;
	uint32_t *slot;
	uint32_t id;

	if (trace_has_fields(value))
		payload = frame->children;
	else if (value->tag == OURO_TAG_BIG_NAT)
		payload = value + 1;
	else if (value->tag == OURO_TAG_STR || value->tag == OURO_TAG_BYTES) {
		payload = value->u.s;
		if (payload == NULL)
			key.offset = TRACE_NULL_STRING;
	}
	if (!trace_charge_payload(store, size))
		return 0;
	key.hash = trace_node_hash(&key, payload, size);
	if (store->index_capacity == 0 && !trace_grow_node_index(store))
		return 0;
	slot = trace_node_slot(store, store->index, store->index_capacity, &key, payload, size);
	if (slot == NULL || *slot != 0)
		return slot == NULL ? 0 : *slot;
	if (!trace_reserve_node(store, size))
		return 0;
	if (store->node_count == store->index_capacity / 2) {
		if (!trace_grow_node_index(store))
			return 0;
		slot = trace_node_slot(store, store->index, store->index_capacity, &key, payload, size);
		if (slot == NULL)
			return 0;
	}
	if (size != 0) {
		key.offset = (uint32_t)store->payload_size;
		memcpy(store->payloads + store->payload_size, payload, size);
		store->payload_size += size;
	}
	id = store->node_count + 1;
	if (!trace_write_node(store, id, &key, payload))
		return 0;
	store->nodes[store->node_count++] = key;
	*slot = id;
	return id;
}

static TraceVisit *trace_visit_slot(ConversionTraceStore *store, TraceVisit *visits,
	size_t capacity, const ouro_v *value)
{
	size_t spot = (size_t)trace_mix((uint64_t)(uintptr_t)value) & (capacity - 1);

	for (unsigned probe = 0; probe < TRACE_MAX_PROBES; ++probe) {
		TraceVisit *visit = &visits[spot];
		if (visit->value == NULL || visit->value == value)
			return visit;
		spot = (spot + 1) & (capacity - 1);
	}
	trace_error(store, "trace pointer index probe limit reached");
	return NULL;
}

static int trace_grow_visits(ConversionTraceStore *store, TraceVisits *visits)
{
	size_t capacity = visits->capacity == 0 ? 256 : visits->capacity * 2;
	TraceVisit *entries = trace_resize(store, NULL, 0, capacity * sizeof *entries);

	if (entries == NULL)
		return 0;
	memset(entries, 0, capacity * sizeof *entries);
	for (size_t i = 0; i < visits->capacity; ++i) {
		TraceVisit item = visits->entries[i];
		if (item.value != NULL) {
			TraceVisit *slot = trace_visit_slot(store, entries, capacity, item.value);
			if (slot == NULL) {
				trace_free(store, entries, capacity * sizeof *entries);
				return 0;
			}
			*slot = item;
		}
	}
	trace_free(store, visits->entries, visits->capacity * sizeof *entries);
	visits->entries = entries;
	visits->capacity = capacity;
	return 1;
}

static TraceVisit *trace_add_visit(ConversionTraceStore *store, TraceVisits *visits,
	const ouro_v *value, size_t limit)
{
	TraceVisit *slot;

	if (visits->capacity == 0 && !trace_grow_visits(store, visits))
		return NULL;
	slot = trace_visit_slot(store, visits->entries, visits->capacity, value);
	if (slot == NULL || slot->value != NULL)
		return slot;
	if (visits->count == limit) {
		trace_error(store, "trace query node limit reached");
		return NULL;
	}
	if (visits->count == visits->capacity / 2) {
		if (!trace_grow_visits(store, visits))
			return NULL;
		slot = trace_visit_slot(store, visits->entries, visits->capacity, value);
		if (slot == NULL)
			return NULL;
	}
	slot->value = value;
	++visits->count;
	return slot;
}

static int trace_check_visit(ConversionTraceStore *store, const ouro_v *value)
{
	if (++store->steps > TRACE_MAX_STEPS)
		return trace_error(store, "trace value visit limit reached");
	if (value == NULL)
		return trace_error(store, "missing runtime value");
	return 1;
}

static int trace_value_shape(ConversionTraceStore *store, const ouro_v *value)
{
	if (value->n < 0)
		return trace_error(store, "negative runtime value size");
	if (trace_has_fields(value)) {
		if (value->tag == OURO_TAG_CAT && value->n != 2)
			return trace_error(store, "invalid runtime concat arity");
		if (value->n > TRACE_MAX_FIELDS)
			return trace_error(store, "trace constructor arity limit reached");
		return 1;
	}
	if (value->tag == OURO_TAG_NAT)
		return 1;
	if (value->tag == OURO_TAG_STR || value->tag == OURO_TAG_BYTES) {
		if (value->n > TRACE_MAX_PAYLOAD)
			return trace_error(store, "trace byte payload limit reached");
		if (value->u.s == NULL && (value->tag == OURO_TAG_BYTES || value->n != 0))
			return trace_error(store, "missing runtime byte payload");
		return 1;
	}
	if (value->tag == OURO_TAG_BIG_NAT) {
		const uint32_t *limbs = (const uint32_t *)(value + 1);
		if ((size_t)value->n > TRACE_MAX_PAYLOAD / sizeof *limbs)
			return trace_error(store, "trace Nat limb limit reached");
		if (value->n == 0 || limbs[value->n - 1] == 0 || (value->n == 1 && limbs[0] <= INT_MAX))
			return trace_error(store, "invalid runtime packed Nat limbs");
		return 1;
	}
	return trace_error(store, "unsupported runtime value tag");
}

static int trace_push(ConversionTraceStore *store, TraceQuery *query, const ouro_v *value,
	TraceVisits *visits)
{
	TraceFrame *frame;

	if (query->depth == TRACE_MAX_DEPTH)
		return trace_error(store, "trace value depth limit reached");
	if (query->depth == query->frame_capacity) {
		size_t capacity = query->frame_capacity == 0 ? 16 : query->frame_capacity * 2;
		TraceFrame *frames = trace_resize(store, query->frames, query->frame_capacity * sizeof *frames,
			capacity * sizeof *frames);
		if (frames == NULL)
			return 0;
		query->frames = frames;
		query->frame_capacity = capacity;
	}
	frame = &query->frames[query->depth++];
	frame->value = value;
	frame->visits = visits;
	frame->next = 0;
	frame->height = 1;
	return 1;
}

static int trace_mark_value(ConversionTraceStore *store, TraceQuery *query, const ouro_v *value)
{
	TraceVisits *stable = query->stable;
	size_t count = stable->count;

	if (!trace_check_visit(store, value) || trace_add_visit(store, stable, value, TRACE_MAX_NODES) == NULL)
		return 0;
	if (stable->count == count)
		return 1;
	return trace_value_shape(store, value) && trace_push(store, query, value, stable);
}

/* Mark shared subtrees here. The query walk assigns node IDs in first-use order. */
static int trace_mark_stable(ConversionTraceStore *store, TraceQuery *query, const ouro_v *value)
{
	if (!trace_mark_value(store, query, value))
		return 0;
	while (query->depth != 0) {
		TraceFrame *frame = &query->frames[query->depth - 1];
		const ouro_v *current = frame->value;
		if (trace_has_fields(current) && frame->next < (uint32_t)current->n) {
			const ouro_v *child = OURO_F((ouro_v *)current, frame->next++);
			if (!trace_mark_value(store, query, child))
				return 0;
		} else {
			--query->depth;
		}
	}
	return 1;
}

static int trace_reference(ConversionTraceStore *store, TraceQuery *query, const ouro_v *value,
	uint32_t *id)
{
	TraceVisits *visits = &query->visits;
	TraceVisit *slot = NULL;
	size_t limit = TRACE_MAX_NODES;

	if (!trace_check_visit(store, value))
		return 0;
	if (query->stable != NULL) {
		limit -= query->stable->count;
		slot = trace_visit_slot(store, query->stable->entries, query->stable->capacity, value);
		if (slot == NULL)
			return 0;
		if (slot->value != NULL)
			visits = query->stable;
	}
	if (visits == &query->visits)
		slot = trace_add_visit(store, visits, value, limit);
	if (slot == NULL)
		return 0;
	if (slot->id == TRACE_VISITING)
		return trace_error(store, "cyclic runtime value");
	if (slot->id != 0) {
		*id = slot->id;
		return 1;
	}
	if (visits == &query->visits && !trace_value_shape(store, value))
		return 0;
	if (!trace_push(store, query, value, visits))
		return 0;
	slot->id = TRACE_VISITING;
	*id = 0;
	return 1;
}

static uint32_t trace_capture(ConversionTraceStore *store, TraceQuery *query, const ouro_v *value)
{
	uint32_t id;

	if (!trace_reference(store, query, value, &id))
		return 0;
	while (query->depth != 0) {
		TraceFrame *frame = &query->frames[query->depth - 1];
		const ouro_v *current = frame->value;
		if (trace_has_fields(current) && frame->next < (uint32_t)current->n) {
			const ouro_v *child = OURO_F((ouro_v *)current, frame->next);
			uint32_t child_id;
			if (!trace_reference(store, query, child, &child_id))
				return 0;
			if (child_id != 0) {
				uint32_t height = store->nodes[child_id - 1].height + 1;
				if (query->depth - 1 + height > TRACE_MAX_DEPTH) {
					trace_error(store, "trace value depth limit reached");
					return 0;
				}
				frame = &query->frames[query->depth - 1];
				if (frame->height < height)
					frame->height = height;
				frame->children[frame->next++] = child_id;
			}
		} else {
			TraceVisits *visits = frame->visits;
			TraceVisit *slot = trace_visit_slot(store, visits->entries, visits->capacity, current);
			if (slot == NULL)
				return 0;
			id = trace_intern(store, frame);
			if (id == 0)
				return 0;
			slot->id = id;
			--query->depth;
		}
	}
	return id;
}

static void trace_release_declaration(ConversionTraceStore *store)
{
	TraceDeclaration *declaration = store->declaration;

	store->declaration = declaration->previous;
	trace_free(store, declaration->stable.entries,
		declaration->stable.capacity * sizeof *declaration->stable.entries);
	trace_free(store, declaration, sizeof *declaration);
}

static void trace_destroy(ConversionTraceStore *store)
{
	while (store->declaration != NULL)
		trace_release_declaration(store);
	free(store->payloads);
	free(store->index);
	free(store->nodes);
	free(store);
}

ConversionTraceStore *trace_store_open(const char *path, const char *root, const char **error)
{
	static const char header[] = "[\"ouro-conversion-trace\",1,";
	ConversionTraceStore *store;
	size_t root_size = 0;

	if (error != NULL)
		*error = NULL;
	if (path == NULL || path[0] == '\0') {
		if (error != NULL)
			*error = "missing trace file path";
		return NULL;
	}
	if (root != NULL) {
		while (root_size < TRACE_MAX_ROOT && root[root_size] != '\0')
			++root_size;
		if (root[root_size] != '\0') {
			if (error != NULL)
				*error = "trace root path size limit reached";
			return NULL;
		}
	}
	store = calloc(1, sizeof *store);
	if (store == NULL) {
		if (error != NULL)
			*error = "could not allocate trace store";
		return NULL;
	}
	store->memory = sizeof *store;
	store->file = ouro_host_fopen(path, "wbx");
	if (store->file == NULL) {
		if (error != NULL)
			*error = "could not create trace file exclusively";
		trace_destroy(store);
		return NULL;
	}
	if (!trace_write(store, header, sizeof header - 1) ||
	    !(root == NULL ? trace_write(store, "null", 4) :
	      trace_write_hex(store, (const unsigned char *)root, root_size)) ||
	    !trace_write(store, "]\n", 2)) {
		if (error != NULL)
			*error = store->error;
		trace_store_abort(store);
		return NULL;
	}
	return store;
}

int trace_store_enter_declaration(ConversionTraceStore *store, const ouro_v *mode,
	const ouro_v *item, const ouro_v *environment)
{
	TraceDeclaration *declaration;

	if (store == NULL || store->error != NULL)
		return 0;
	if (mode == NULL || item == NULL || environment == NULL)
		return trace_error(store, "inconsistent trace declaration context");
	if (store->declaration_count == UINT64_MAX)
		return trace_error(store, "ordinal overflow");
	declaration = trace_resize(store, NULL, 0, sizeof *declaration);
	if (declaration == NULL)
		return 0;
	*declaration = (TraceDeclaration){
		.previous = store->declaration,
		.mode = mode,
		.item = item,
		.environment = environment,
		.ordinal = ++store->declaration_count
	};
	store->declaration = declaration;
	return 1;
}

int trace_store_leave_declaration(ConversionTraceStore *store)
{
	if (store == NULL || store->error != NULL)
		return 0;
	if (store->declaration == NULL)
		return trace_error(store, "missing trace declaration context");
	trace_release_declaration(store);
	return 1;
}

int trace_store_query(ConversionTraceStore *store, const ouro_v *fuel,
	const ouro_v *environment, const ouro_v *left, const ouro_v *right, const ouro_v *result)
{
	TraceDeclaration *declaration = store == NULL ? NULL : store->declaration;
	const ouro_v *values[] = {declaration == NULL ? NULL : declaration->mode,
		declaration == NULL ? NULL : declaration->item, fuel, environment, left, right, result};
	uint32_t ids[sizeof values / sizeof values[0]];
	TraceQuery query = {.stable = declaration == NULL ? NULL : &declaration->stable};
	size_t next = declaration == NULL ? 2 : 0;
	size_t count = sizeof values / sizeof values[0];

	if (store == NULL || store->error != NULL)
		return 0;
	if (store->query_count == TRACE_MAX_QUERIES)
		return trace_error(store, "trace query limit reached");
	if (declaration != NULL && declaration->stable.count == 0 &&
	    (!trace_mark_stable(store, &query, declaration->mode) ||
	     !trace_mark_stable(store, &query, declaration->item) ||
	     !trace_mark_stable(store, &query, declaration->environment)))
		goto release_query;
	for (; next < count; ++next) {
		ids[next] = trace_capture(store, &query, values[next]);
		if (ids[next] == 0)
			break;
	}
release_query:
	trace_free(store, query.frames, query.frame_capacity * sizeof *query.frames);
	trace_free(store, query.visits.entries,
		query.visits.capacity * sizeof *query.visits.entries);
	if (next != count)
		return trace_error(store, "could not capture trace query");
	if (!trace_format(store, "[\"query\",%" PRIu32 ",", store->query_count + 1))
		return 0;
	if (declaration == NULL) {
		if (!trace_write(store, "null", 4))
			return 0;
	} else if (!trace_format(store, "[%" PRIu64 ",%" PRIu32 ",%" PRIu32 "]",
	    declaration->ordinal, ids[0], ids[1])) {
		return 0;
	}
	if (!trace_format(store, ",%" PRIu32 ",%" PRIu32 ",%" PRIu32 ",%" PRIu32 ",%" PRIu32 "]\n",
	    ids[2], ids[3], ids[4], ids[5], ids[6]))
		return 0;
	++store->query_count;
	return 1;
}

const char *trace_store_error(const ConversionTraceStore *store)
{
	return store == NULL ? "trace store is unavailable" : store->error;
}

int trace_store_finish(ConversionTraceStore *store, const char **error)
{
	const char *failure;

	if (store == NULL) {
		if (error != NULL)
			*error = "trace store is unavailable";
		return 0;
	}
	if (store->declaration != NULL)
		trace_error(store, "checker call did not return");
	if (store->error == NULL)
		trace_format(store, "[\"complete\",%" PRIu32 ",%" PRIu32 "]\n", store->node_count, store->query_count);
	if (fclose(store->file) != 0)
		trace_error(store, "could not close trace file");
	failure = store->error;
	trace_destroy(store);
	if (error != NULL)
		*error = failure;
	return failure == NULL;
}

void trace_store_abort(ConversionTraceStore *store)
{
	if (store != NULL) {
		fclose(store->file);
		trace_destroy(store);
	}
}
