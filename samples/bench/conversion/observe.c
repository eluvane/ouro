#ifndef _POSIX_C_SOURCE
#define _POSIX_C_SOURCE 200809L
#endif

#include "ouro_rt.h"
#include "trace_store.h"

#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#ifdef _WIN32
#include <windows.h>
#endif

ouro_v *ouro_trace_lookup(const char *name);

enum conversion_engine { ENGINE_OFF, ENGINE_REFERENCE, ENGINE_VERIFY, ENGINE_HYBRID };

/* Use the constructor order and oracle result codes from replay.c. */
enum candidate_verdict {
	DEMAND_EQUAL, DEMAND_UNEQUAL, DEMAND_UNSUPPORTED, DEMAND_EXHAUSTED, DEMAND_COUNT
};
enum {
	OUTCOME_EXHAUSTED = 2,
	OUTCOME_FIRST_FAULT,
	NORMALIZE_FAULT_COUNT = 14,
	OUTCOME_COUNT = OUTCOME_FIRST_FAULT + NORMALIZE_FAULT_COUNT,
	OBSERVATION_FAILURE = 125
};

#define FNV_OFFSET UINT64_C(0xcbf29ce484222325)
#define FNV_PRIME UINT64_C(0x100000001b3)
#define CAPTURE_STATS_ENV "OURO_CONVERSION_CAPTURE_STATS"
#define CAPTURE_START_ENV "OURO_CONVERSION_QUERY_START"
#define CAPTURE_STRIDE_ENV "OURO_CONVERSION_QUERY_STRIDE"
#define CAPTURE_LIMIT_ENV "OURO_CONVERSION_QUERY_LIMIT"

typedef struct {
	uint64_t queries;
	uint64_t outcomes[OUTCOME_COUNT];
	uint64_t digest;
} OutcomeCounts;

static const char *const engine_names[] = {NULL, "reference", "verify", "hybrid"};
static struct {
	enum conversion_engine mode;
	FILE *stats;
	const char *stats_path;
	uint64_t started;
	uint64_t reference_calls;
	uint64_t candidate[DEMAND_COUNT];
	OutcomeCounts results;
	uint64_t reference_ticks;
	uint64_t candidate_ticks;
#ifdef _WIN32
	uint64_t frequency;
#endif
	int timing;
	int candidate_active;
} engine = {.results = {.digest = FNV_OFFSET}};

static struct {
	FILE *stats;
	const char *stats_path;
	uint64_t start;
	uint64_t stride;
	uint64_t limit;
	uint64_t declarations;
	OutcomeCounts population;
	OutcomeCounts recorded;
} capture = {
	.start = 1,
	.stride = 1,
	.population = {.digest = FNV_OFFSET},
	.recorded = {.digest = FNV_OFFSET}
};

static ConversionTraceStore *trace_store;
static const char *trace_path;
static int trace_conversion_active;

static void observation_fail(const char *kind, const char *phase, const char *path, const char *detail)
{
	fprintf(stderr, "conversion %s %s (%s): %s\n", kind, phase, path != NULL ? path : "",
		detail != NULL ? detail : "unknown failure");
	fflush(stderr);
	_Exit(OBSERVATION_FAILURE);
}

static const char *observation_env(const char *name)
{
#ifdef _WIN32
	wchar_t key[64];
	wchar_t *wide;
	DWORD capacity, length;
	int bytes;
	char *text;

	if (MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, name, -1,
	    key, sizeof key / sizeof key[0]) == 0)
		observation_fail("environment", "read", name, "invalid variable name");
	SetLastError(ERROR_SUCCESS);
	capacity = GetEnvironmentVariableW(key, NULL, 0);
	if (capacity == 0) {
		DWORD error = GetLastError();
		if (error == ERROR_ENVVAR_NOT_FOUND)
			return NULL;
		if (error != ERROR_SUCCESS)
			observation_fail("environment", "read", name, "could not read value");
		capacity = 1;
	}
	wide = calloc(capacity, sizeof *wide);
	if (wide == NULL)
		observation_fail("environment", "read", name, "could not allocate value");
	SetLastError(ERROR_SUCCESS);
	length = GetEnvironmentVariableW(key, wide, capacity);
	if (length >= capacity || (length == 0 && GetLastError() != ERROR_SUCCESS))
		observation_fail("environment", "read", name, "could not read complete value");
	bytes = WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, wide, -1, NULL, 0, NULL, NULL);
	if (bytes <= 0)
		observation_fail("environment", "read", name, "invalid UTF-16 value");
	text = malloc((size_t)bytes);
	if (text == NULL)
		observation_fail("environment", "read", name, "could not allocate UTF-8 value");
	if (WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, wide, -1, text, bytes, NULL, NULL) != bytes)
		observation_fail("environment", "read", name, "could not convert value to UTF-8");
	free(wide);
	return text;
#else
	return getenv(name);
#endif
}

static void observation_release_env(const char *value)
{
#ifdef _WIN32
	free((void *)value);
#else
	(void)value;
#endif
}

static void count_outcome(OutcomeCounts *counts, int outcome)
{
	++counts->queries;
	++counts->outcomes[outcome];
	counts->digest = (counts->digest ^ (uint64_t)outcome) * FNV_PRIME;
}

static int write_counts(FILE *file, const uint64_t *counts, size_t count)
{
	if (fputc('[', file) == EOF)
		return 0;
	for (size_t i = 0; i < count; ++i)
		if (fprintf(file, "%s%" PRIu64, i == 0 ? "" : ",", counts[i]) < 0)
			return 0;
	return fputc(']', file) != EOF;
}

static void engine_fail(const char *phase, const char *detail)
{
	observation_fail("engine", phase, engine.stats_path, detail);
}

#define NS_PER_SECOND UINT64_C(1000000000)

static uint64_t engine_clock(void)
{
#ifdef _WIN32
	LARGE_INTEGER ticks;

	if (!QueryPerformanceCounter(&ticks) || ticks.QuadPart < 0)
		engine_fail("timing", "could not read the performance counter");
	return (uint64_t)ticks.QuadPart;
#else
	struct timespec now;

	if (clock_gettime(CLOCK_MONOTONIC, &now) != 0 || now.tv_sec < 0 ||
	    now.tv_nsec < 0 || now.tv_nsec >= (long)NS_PER_SECOND)
		engine_fail("timing", "could not read the monotonic clock");
	if ((uint64_t)now.tv_sec > (UINT64_MAX - (uint64_t)now.tv_nsec) / NS_PER_SECOND)
		engine_fail("timing", "monotonic clock overflow");
	return (uint64_t)now.tv_sec * NS_PER_SECOND + (uint64_t)now.tv_nsec;
#endif
}

static void engine_add_ticks(uint64_t *total, uint64_t start)
{
	uint64_t end = engine_clock();

	if (end < start || end - start > UINT64_MAX - *total)
		engine_fail("timing", "invalid elapsed time");
	*total += end - start;
}

static uint64_t engine_nanoseconds(uint64_t ticks)
{
#ifdef _WIN32
	uint64_t seconds = ticks / engine.frequency;
	uint64_t rem = ticks % engine.frequency;
	uint64_t ns = (uint64_t)((long double)rem * NS_PER_SECOND / engine.frequency);

	if (seconds > (UINT64_MAX - ns) / NS_PER_SECOND)
		engine_fail("timing", "elapsed time overflow");
	return seconds * NS_PER_SECOND + ns;
#else
	return ticks;
#endif
}

static void engine_finish(void)
{
	FILE *file = engine.stats;

	if (engine.started != engine.results.queries || engine.candidate_active)
		engine_fail("finish", "checker call did not return");
	if (fprintf(file, "{\"kind\":\"ouro.conversion-engine-stats.v1\",\"mode\":\"%s\","
		    "\"queries\":%" PRIu64 ",\"reference_calls\":%" PRIu64 ",\"candidate\":",
		    engine_names[engine.mode], engine.results.queries, engine.reference_calls) < 0 ||
	    !write_counts(file, engine.candidate, DEMAND_COUNT) ||
	    fputs(",\"outcomes\":", file) == EOF ||
	    !write_counts(file, engine.results.outcomes, OUTCOME_COUNT) ||
	    fprintf(file, ",\"digest\":\"%016" PRIx64 "\",\"timing_ns\":", engine.results.digest) < 0)
		engine_fail("finish", "could not write statistics");
	if (engine.timing) {
		uint64_t reference_ns = engine_nanoseconds(engine.reference_ticks);
		uint64_t candidate_ns = engine_nanoseconds(engine.candidate_ticks);

		if (fprintf(file, "[%" PRIu64 ",%" PRIu64 "]}\n", reference_ns, candidate_ns) < 0)
			engine_fail("finish", "could not write statistics");
	} else if (fputs("null}\n", file) == EOF) {
		engine_fail("finish", "could not write statistics");
	}
	if (fclose(file) != 0)
		engine_fail("finish", "could not close statistics");
	observation_release_env(engine.stats_path);
}

static int engine_enabled(void)
{
	const char *value;
	enum conversion_engine mode;

	if (engine.mode != ENGINE_OFF)
		return 1;
	value = observation_env("OURO_CONVERSION_ENGINE");
	if (value == NULL)
		return 0;
	engine.stats_path = observation_env("OURO_CONVERSION_STATS");
	for (mode = ENGINE_REFERENCE; mode <= ENGINE_HYBRID; ++mode) {
		if (strcmp(value, engine_names[mode]) == 0)
			break;
	}
	if (mode > ENGINE_HYBRID)
		engine_fail("open", "expected OURO_CONVERSION_ENGINE=reference, verify or hybrid");
	observation_release_env(value);
	if (observation_env("OURO_CONVERSION_TRACE") != NULL)
		engine_fail("open", "OURO_CONVERSION_ENGINE conflicts with OURO_CONVERSION_TRACE");
	if (observation_env(CAPTURE_STATS_ENV) != NULL || observation_env(CAPTURE_START_ENV) != NULL ||
	    observation_env(CAPTURE_STRIDE_ENV) != NULL || observation_env(CAPTURE_LIMIT_ENV) != NULL)
		engine_fail("open", "OURO_CONVERSION_ENGINE conflicts with conversion trace capture");
	value = observation_env("OURO_CONVERSION_TIMING");
	if (value != NULL && strcmp(value, "1") != 0)
		engine_fail("open", "expected OURO_CONVERSION_TIMING=1");
	engine.timing = value != NULL;
	observation_release_env(value);
#ifdef _WIN32
	if (engine.timing) {
		LARGE_INTEGER frequency;

		if (!QueryPerformanceFrequency(&frequency) || frequency.QuadPart <= 0)
			engine_fail("timing", "could not read the performance counter frequency");
		engine.frequency = (uint64_t)frequency.QuadPart;
	}
#endif
	if (engine.stats_path == NULL || engine.stats_path[0] == '\0')
		engine_fail("open", "missing OURO_CONVERSION_STATS path");
	engine.stats = ouro_host_fopen(engine.stats_path, "wbx");
	if (engine.stats == NULL)
		engine_fail("open", "could not create statistics file exclusively");
	engine.mode = mode;
	if (atexit(engine_finish) != 0)
		engine_fail("open", "could not register statistics completion");
	return 1;
}

static void trace_abort(void)
{
	if (trace_store != NULL) {
		trace_store_abort(trace_store);
		trace_store = NULL;
	}
	if (capture.stats != NULL) {
		fclose(capture.stats);
		capture.stats = NULL;
	}
}

static void trace_fail(const char *phase, const char *detail)
{
	trace_abort();
	observation_fail("trace", phase, trace_path, detail);
}

static void capture_fail(const char *phase, const char *detail)
{
	trace_abort();
	observation_fail("capture coverage", phase, capture.stats_path, detail);
}

static void capture_finish(void)
{
	FILE *file = capture.stats;

	if (fprintf(file, "{\"kind\":\"ouro.conversion-capture-coverage.v1\","
		    "\"start\":%" PRIu64 ",\"stride\":%" PRIu64 ",\"limit\":%" PRIu64 ","
		    "\"queries\":%" PRIu64 ",\"recorded\":%" PRIu64 ",\"declarations\":%" PRIu64 ",\"outcomes\":",
		    capture.start, capture.stride, capture.limit, capture.population.queries,
		    capture.recorded.queries, capture.declarations) < 0 ||
	    !write_counts(file, capture.population.outcomes, OUTCOME_COUNT) ||
	    fprintf(file, ",\"digest\":\"%016" PRIx64 "\",\"recorded_outcomes\":", capture.population.digest) < 0 ||
	    !write_counts(file, capture.recorded.outcomes, OUTCOME_COUNT) ||
	    fprintf(file, ",\"recorded_digest\":\"%016" PRIx64 "\"}\n", capture.recorded.digest) < 0)
		capture_fail("finish", "could not write coverage");
	capture.stats = NULL;
	if (fclose(file) != 0)
		capture_fail("finish", "could not close coverage file");
}

static void trace_finish(void)
{
	const char *error = NULL;
	ConversionTraceStore *store = trace_store;

	if (trace_conversion_active)
		trace_fail("finish", "checker call did not return");
	trace_store = NULL;
	if (!trace_store_finish(store, &error))
		trace_fail("finish", error);
	if (capture.stats != NULL)
		capture_finish();
	observation_release_env(capture.stats_path);
	observation_release_env(trace_path);
}

static uint64_t capture_number(const char *value, uint64_t fallback, uint64_t minimum,
	const char *invalid)
{
	const char *digit;
	uint64_t number = 0;

	if (value == NULL)
		return fallback;
	for (digit = value; *digit >= '0' && *digit <= '9'; ++digit) {
		uint64_t part = (uint64_t)(*digit - '0');
		if (number > (UINT64_MAX - part) / 10)
			capture_fail("open", invalid);
		number = number * 10 + part;
	}
	if (digit == value || *digit != '\0' || number < minimum)
		capture_fail("open", invalid);
	observation_release_env(value);
	return number;
}

static int trace_enabled(void)
{
	const char *start, *stride, *limit, *root;
	const char *error = NULL;

	if (trace_store != NULL)
		return 1;
	trace_path = observation_env("OURO_CONVERSION_TRACE");
	capture.stats_path = observation_env(CAPTURE_STATS_ENV);
	start = observation_env(CAPTURE_START_ENV);
	stride = observation_env(CAPTURE_STRIDE_ENV);
	limit = observation_env(CAPTURE_LIMIT_ENV);
	if ((start != NULL || stride != NULL || limit != NULL) && capture.stats_path == NULL)
		capture_fail("open", "query selection requires " CAPTURE_STATS_ENV);
	if (trace_path == NULL) {
		if (capture.stats_path != NULL)
			capture_fail("open", "capture coverage requires OURO_CONVERSION_TRACE");
		return 0;
	}
	if (capture.stats_path != NULL && capture.stats_path[0] == '\0')
		capture_fail("open", "empty " CAPTURE_STATS_ENV " path");
	capture.start = capture_number(start, 1, 1, "expected positive uint64 decimal for " CAPTURE_START_ENV);
	capture.stride = capture_number(stride, 1, 1, "expected positive uint64 decimal for " CAPTURE_STRIDE_ENV);
	capture.limit = capture_number(limit, 0, 0, "expected uint64 decimal for " CAPTURE_LIMIT_ENV);
	root = observation_env("OURO_CONVERSION_TRACE_ROOT");
	trace_store = trace_store_open(trace_path, root, &error);
	observation_release_env(root);
	if (trace_store == NULL)
		trace_fail("open", error);
	if (capture.stats_path != NULL) {
		capture.stats = ouro_host_fopen(capture.stats_path, "wbx");
		if (capture.stats == NULL)
			capture_fail("open", "could not create coverage file exclusively");
	}
	if (atexit(trace_finish) != 0)
		trace_fail("open", "could not register trace completion");
	return 1;
}

void ouro_trace_start(void)
{
	if (!engine_enabled())
		(void)trace_enabled();
}

static int trace_shape(const ouro_v *value, int tag, int fields)
{
	return value != NULL && value->tag == tag && value->n == fields;
}

static int trace_file_item(const ouro_v *item)
{
	/* FileItem constructor arities in compiler/file_check_model.ouro. */
	static const int fields[] = {3, 2, 1, 4, 3, 2};

	return item != NULL && item->tag >= 0 && item->tag < (int)(sizeof fields / sizeof fields[0])
		&& item->n == fields[item->tag];
}

static ouro_v *trace_apply_four(ouro_v *raw, ouro_v *first, ouro_v *second,
				ouro_v *third, ouro_v *fourth)
{
	return ouro_apply(ouro_apply(ouro_apply(ouro_apply(raw, first), second), third), fourth);
}

static void conversion_fail(const char *detail)
{
	if (engine.mode != ENGINE_OFF)
		engine_fail("conversion", detail);
	trace_fail("conversion", detail);
}

static int conversion_outcome(ouro_v *result)
{
	ouro_v *field;
	int limit;

	if (trace_shape(result, 1, 0))
		return OUTCOME_EXHAUSTED;
	if (result == NULL || result->n != 1 || (result->tag != 0 && result->tag != 2))
		conversion_fail("invalid NormalizeResult Bool");
	field = OURO_F(result, 0);
	limit = result->tag == 0 ? OUTCOME_EXHAUSTED : NORMALIZE_FAULT_COUNT;
	if (field == NULL || field->n != 0 || field->tag < 0 || field->tag >= limit)
		conversion_fail("invalid NormalizeResult Bool payload");
	return result->tag == 0 ? field->tag : OUTCOME_FIRST_FAULT + field->tag;
}

static int engine_run_candidate(ouro_v *fuel, ouro_v *sig, ouro_v *left, ouro_v *right)
{
	ouro_heap_context *scratch;
	ouro_v *candidate, *result;
	uint64_t start;
	int code;

	/* Resolve the candidate only after the checker getter has returned. */
	engine.candidate_active = 1;
	candidate = ouro_trace_lookup("trace_candidate");
	if (candidate == NULL || candidate->tag != OURO_TAG_CLOS || candidate->u.c.fn == NULL)
		engine_fail("conversion", "missing candidate closure");
	scratch = ouro_heap_context_enter();
	start = engine.timing ? engine_clock() : 0;
	result = trace_apply_four(candidate, fuel, sig, left, right);
	if (engine.timing)
		engine_add_ticks(&engine.candidate_ticks, start);
	if (result == NULL || result->n != 0 || result->tag < 0 || result->tag >= DEMAND_COUNT)
		engine_fail("conversion", "invalid DemandVerdict");
	code = result->tag;
	/* Only the scalar verdict survives the scratch heap. */
	(void)ouro_heap_context_leave(scratch, NULL);
	engine.candidate_active = 0;
	++engine.candidate[code];
	return code;
}

static ouro_v *engine_conversion(ouro_v *raw, ouro_v *fuel, ouro_v *sig, ouro_v *left, ouro_v *right)
{
	int candidate = DEMAND_UNSUPPORTED;
	int outcome;
	uint64_t query;
	ouro_v *result;

	if (engine.candidate_active)
		engine_fail("conversion", "candidate called the reference worker");
	if (engine.started == UINT64_MAX)
		engine_fail("conversion", "query count overflow");
	query = ++engine.started;
	if (engine.mode != ENGINE_REFERENCE)
		candidate = engine_run_candidate(fuel, sig, left, right);
	if (engine.mode == ENGINE_HYBRID && candidate < DEMAND_UNSUPPORTED) {
		ouro_v *boolean = ouro_ctor(candidate, 0, NULL);

		result = ouro_ctor(0, 1, &boolean);
	} else {
		uint64_t start;

		++engine.reference_calls;
		start = engine.timing ? engine_clock() : 0;
		result = trace_apply_four(raw, fuel, sig, left, right);
		if (engine.timing)
			engine_add_ticks(&engine.reference_ticks, start);
	}
	outcome = conversion_outcome(result);
	if (engine.mode == ENGINE_VERIFY && candidate < DEMAND_UNSUPPORTED && candidate != outcome) {
		char detail[112];

		snprintf(detail, sizeof detail, "query=%" PRIu64 " candidate=%d reference=%d",
			 query, candidate, outcome);
		engine_fail("verify", detail);
	}
	count_outcome(&engine.results, outcome);
	return result;
}

static int capture_count_query(ouro_v *result)
{
	uint64_t query;
	int outcome;

	if (capture.stats == NULL)
		return 1;
	if (capture.population.queries == UINT64_MAX)
		capture_fail("conversion", "query count overflow");
	outcome = conversion_outcome(result);
	count_outcome(&capture.population, outcome);
	query = capture.population.queries;
	if (query < capture.start || (query - capture.start) % capture.stride != 0 ||
	    (capture.limit != 0 && capture.recorded.queries == capture.limit))
		return 0;
	count_outcome(&capture.recorded, outcome);
	return 1;
}

static ouro_v *trace_conversion_right(ouro_env *env, ouro_v *right)
{
	ouro_v *raw = ouro_get(env, 3);
	ouro_v *fuel = ouro_get(env, 2);
	ouro_v *sig = ouro_get(env, 1);
	ouro_v *left = ouro_get(env, 0);
	int was_active = trace_conversion_active;
	ouro_v *result;

	if (fuel == NULL || !trace_shape(sig, 0, 2) || left == NULL || right == NULL)
		conversion_fail("invalid checker arguments");
	if (engine.mode != ENGINE_OFF)
		return engine_conversion(raw, fuel, sig, left, right);
	trace_conversion_active = 1;
	result = trace_apply_four(raw, fuel, sig, left, right);
	/* Serialize borrowed values while the checker heap still owns them. */
	if (capture_count_query(result) && !trace_store_query(trace_store, fuel, sig, left, right, result))
		trace_fail("conversion", trace_store_error(trace_store));
	trace_conversion_active = was_active;
	return result;
}

static ouro_v *trace_conversion_left(ouro_env *env, ouro_v *left)
{
	return ouro_clos(trace_conversion_right, ouro_cons(left, env));
}

static ouro_v *trace_conversion_signature(ouro_env *env, ouro_v *sig)
{
	return ouro_clos(trace_conversion_left, ouro_cons(sig, env));
}

static ouro_v *trace_conversion_fuel(ouro_env *env, ouro_v *fuel)
{
	return ouro_clos(trace_conversion_signature, ouro_cons(fuel, env));
}

ouro_v *ouro_trace_wrap_conversion(ouro_v *raw)
{
	int running_engine = engine_enabled();

	if (!running_engine && !trace_enabled())
		return raw;
	if (raw == NULL || raw->tag != OURO_TAG_CLOS || raw->u.c.fn == NULL)
		conversion_fail("invalid checker closure");
	return ouro_clos(trace_conversion_fuel, ouro_cons(raw, NULL));
}

static ouro_v *trace_declaration_item(ouro_env *env, ouro_v *item)
{
	ouro_v *raw = ouro_get(env, 3);
	ouro_v *mode = ouro_get(env, 2);
	ouro_v *fuel = ouro_get(env, 1);
	ouro_v *sig = ouro_get(env, 0);
	ouro_v *prefix = ouro_get(env, 4);
	ouro_v *environment = sig;
	ouro_v *result;

	if (prefix != NULL && trace_shape(sig, 0, 2))
		environment = OURO_F(sig, 0);
	if ((!trace_shape(mode, 0, 0) && !trace_shape(mode, 1, 0))
	    || fuel == NULL || !trace_shape(sig, 0, 2) || !trace_shape(environment, 0, 2) || !trace_file_item(item))
		trace_fail("declaration", "invalid checker arguments");
	if (!trace_store_enter_declaration(trace_store, mode, item, environment))
		trace_fail("declaration", trace_store_error(trace_store));
	++capture.declarations;
	result = trace_apply_four(raw, mode, fuel, sig, item);
	if (!trace_store_leave_declaration(trace_store))
		trace_fail("declaration", trace_store_error(trace_store));
	if (!trace_shape(result, 0, 1) && !trace_shape(result, 1, 3))
		trace_fail("declaration", "invalid checker result");
	return result;
}

static ouro_v *trace_declaration_signature(ouro_env *env, ouro_v *sig)
{
	return ouro_clos(trace_declaration_item, ouro_cons(sig, env));
}

static ouro_v *trace_declaration_fuel(ouro_env *env, ouro_v *fuel)
{
	return ouro_clos(trace_declaration_signature, ouro_cons(fuel, env));
}

static ouro_v *trace_declaration_mode(ouro_env *env, ouro_v *mode)
{
	return ouro_clos(trace_declaration_fuel, ouro_cons(mode, env));
}

static ouro_v *trace_wrap_declaration(ouro_v *raw, ouro_v *prefix)
{
	if (engine_enabled() || !trace_enabled())
		return raw;
	if (raw == NULL || raw->tag != OURO_TAG_CLOS)
		trace_fail("declaration", "invalid checker closure");
	return ouro_clos(trace_declaration_mode, ouro_cons(raw, ouro_cons(prefix, NULL)));
}

ouro_v *ouro_trace_wrap_declaration(ouro_v *raw)
{
	return trace_wrap_declaration(raw, NULL);
}

ouro_v *ouro_trace_wrap_prefix_declaration(ouro_v *raw)
{
	return trace_wrap_declaration(raw, raw);
}
