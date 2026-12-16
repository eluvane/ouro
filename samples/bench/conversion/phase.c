#ifndef _POSIX_C_SOURCE
#define _POSIX_C_SOURCE 200809L
#endif

#include "ouro_rt.h"

#include <errno.h>
#include <inttypes.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#ifdef _WIN32
#include <windows.h>
#define HOST_TEXT(value) L##value
typedef wchar_t PhaseChar;
#else
#define HOST_TEXT(value) value
typedef char PhaseChar;
#endif

#define NS_PER_SECOND UINT64_C(1000000000)

enum { OBSERVATION_FAILURE = 125 };

#define CONVERSION_PHASES(X) \
	X(module_resolve_units, 5) \
	X(unit_decl_names, 2) \
	X(resolve_imports_with_sources, 2) \
	X(positive_environment_checked, 2) \
	X(positive_functor_checked_indexed, 4) \
	X(module_validate_private, 1) \
	X(resolve_import_paths, 2) \
	X(module_seed_units, 2) \
	X(module_conflict_names, 1) \
	X(module_members, 7) \
	X(module_export_cache, 5) \
	X(module_rewrite_units_with_metadata, 12) \
	X(module_parallel_worker_resolve, 2) \
	X(module_rewrite_unit_cached_pure, 7) \
	X(module_maps_for_cached_pure, 9) \
	X(module_binder_maps, 3) \
	X(module_opens_for, 6) \
	X(module_rewrite_decls_with_opens_pure, 10) \
	X(module_rewrite_decl_pure, 10) \
	X(module_invalid_maps, 3) \
	X(module_scope_maps, 4) \
	X(module_heads, 3) \
	X(module_marker_maps, 14) \
	X(module_bare_ctors, 5) \
	X(module_qualified_ctors, 4) \
	X(module_import_exports, 5) \
	X(module_validate_selected, 3) \
	X(module_owned_exports, 2) \
	X(module_shadow_exports, 2) \
	X(module_unique_exports, 1)

enum PhaseKind {
#define PHASE_KIND(name, arity) PHASE_##name,
	CONVERSION_PHASES(PHASE_KIND)
#undef PHASE_KIND
	PHASE_COUNT
};

typedef struct {
	uint64_t calls;
	uint64_t applications;
	uint64_t nested_applications;
	uint64_t max_depth;
	uint64_t inclusive_ticks;
	uint64_t inclusive_allocated_bytes;
	uint64_t exclusive_ticks;
	uint64_t exclusive_allocated_bytes;
} PhaseTotals;

static const struct {
	const char *name;
	unsigned long arity;
} phase_specs[PHASE_COUNT] = {
#define PHASE_SPEC(name, arity) {#name, arity},
	CONVERSION_PHASES(PHASE_SPEC)
#undef PHASE_SPEC
};

typedef struct PhaseFrame {
	struct PhaseFrame *parent;
	uint64_t child_ticks;
	uint64_t child_allocated_bytes;
} PhaseFrame;

static struct {
	FILE *report;
	PhaseTotals totals[PHASE_COUNT];
	PhaseFrame *active;
	uint64_t depth;
	int initialized;
	int check_profile;
#ifdef _WIN32
	uint64_t frequency;
#endif
} observer;

void ouro_fe_set_check_profile(double (*clock_now)(void));

static void phase_fail(const char *action, const char *problem)
{
	fprintf(stderr, "conversion phase %s: %s\n", action, problem);
	fflush(stderr);
	_Exit(OBSERVATION_FAILURE);
}

static const PhaseChar *phase_environment(const PhaseChar *name)
{
#ifdef _WIN32
	DWORD capacity, length;
	wchar_t *value;

	SetLastError(ERROR_SUCCESS);
	capacity = GetEnvironmentVariableW(name, NULL, 0);
	if (capacity == 0) {
		DWORD error = GetLastError();
		if (error == ERROR_ENVVAR_NOT_FOUND)
			return NULL;
		if (error != ERROR_SUCCESS)
			phase_fail("read environment", "could not read setting");
		capacity = 1;
	}
	value = calloc(capacity, sizeof *value);
	if (value == NULL)
		phase_fail("read environment", "could not allocate setting");
	SetLastError(ERROR_SUCCESS);
	length = GetEnvironmentVariableW(name, value, capacity);
	if (length >= capacity || (length == 0 && GetLastError() != ERROR_SUCCESS))
		phase_fail("read environment", "could not read complete setting");
	return value;
#else
	return getenv(name);
#endif
}

static void phase_release_environment(const PhaseChar *value)
{
#ifdef _WIN32
	free((void *)value);
#else
	(void)value;
#endif
}

static FILE *phase_open_report(void)
{
	const PhaseChar *path = phase_environment(HOST_TEXT("OURO_CONVERSION_PHASES"));
	FILE *file;

	if (path == NULL)
		return NULL;
	if (path[0] == 0)
		phase_fail("open OURO_CONVERSION_PHASES", "expected a report path");
#ifdef _WIN32
	file = _wfopen(path, L"wbx");
#else
	file = ouro_host_fopen(path, "wbx");
#endif
	if (file == NULL)
		phase_fail("create OURO_CONVERSION_PHASES exclusively", strerror(errno));
	phase_release_environment(path);
	return file;
}

static int phase_check_profile_requested(void)
{
	const PhaseChar *value = phase_environment(HOST_TEXT("OURO_CONVERSION_CHECK_PROFILE"));

	if (value == NULL)
		return 0;
	if (value[0] != '1' || value[1] != 0)
		phase_fail("read OURO_CONVERSION_CHECK_PROFILE", "expected 1");
	phase_release_environment(value);
	return 1;
}

static uint64_t phase_clock(void)
{
#ifdef _WIN32
	LARGE_INTEGER ticks;

	if (!QueryPerformanceCounter(&ticks) || ticks.QuadPart < 0)
		phase_fail("read clock", "performance counter unavailable");
	return (uint64_t)ticks.QuadPart;
#else
	struct timespec now;

	if (clock_gettime(CLOCK_MONOTONIC, &now) != 0 || now.tv_sec < 0 ||
	    now.tv_nsec < 0 || now.tv_nsec >= (long)NS_PER_SECOND)
		phase_fail("read clock", "monotonic clock unavailable");
	if ((uint64_t)now.tv_sec > (UINT64_MAX - (uint64_t)now.tv_nsec) / NS_PER_SECOND)
		phase_fail("read clock", "monotonic clock overflow");
	return (uint64_t)now.tv_sec * NS_PER_SECOND + (uint64_t)now.tv_nsec;
#endif
}

static double phase_clock_seconds(void)
{
#ifdef _WIN32
	return (double)phase_clock() / (double)observer.frequency;
#else
	return (double)phase_clock() / (double)NS_PER_SECOND;
#endif
}

static uint64_t phase_nanoseconds(uint64_t ticks)
{
#ifdef _WIN32
	uint64_t seconds = ticks / observer.frequency;
	uint64_t remainder = ticks % observer.frequency;
	uint64_t nanoseconds = (uint64_t)((long double)remainder * NS_PER_SECOND / observer.frequency);

	if (seconds > (UINT64_MAX - nanoseconds) / NS_PER_SECOND)
		phase_fail("convert elapsed time", "nanosecond counter overflow");
	return seconds * NS_PER_SECOND + nanoseconds;
#else
	return ticks;
#endif
}

static int phase_write_report(FILE *file)
{
	int index;

	if (fprintf(file, "{\"kind\":\"ouro.conversion-phase-report.v4\",\"complete\":%s,"
	    "\"nesting\":\"inclusive-exclusive\",\"phases\":{", observer.active == NULL ? "true" : "false") < 0)
		return 0;
	for (index = 0; index < PHASE_COUNT; ++index) {
		const PhaseTotals *totals = &observer.totals[index];
		if (fprintf(file, "%s\"%s\":{\"arity\":%lu,\"calls\":%" PRIu64 ",\"applications\":%" PRIu64
		    ",\"nested_applications\":%" PRIu64 ",\"max_depth\":%" PRIu64 ",\"inclusive_ns\":%" PRIu64
		    ",\"inclusive_allocated_bytes\":%" PRIu64 ",\"exclusive_ns\":%" PRIu64
		    ",\"exclusive_allocated_bytes\":%" PRIu64 "}", index == 0 ? "" : ",",
		    phase_specs[index].name, phase_specs[index].arity, totals->calls, totals->applications,
		    totals->nested_applications, totals->max_depth,
		    phase_nanoseconds(totals->inclusive_ticks), totals->inclusive_allocated_bytes,
		    phase_nanoseconds(totals->exclusive_ticks), totals->exclusive_allocated_bytes) < 0)
			return 0;
	}
	return fputs("}}\n", file) != EOF;
}

static void phase_finish(void)
{
	if (observer.check_profile)
		ouro_fe_set_check_profile(NULL);
	if (observer.report != NULL) {
		int wrote = phase_write_report(observer.report);
		int closed = fclose(observer.report);
		if (!wrote || closed != 0)
			phase_fail("finish OURO_CONVERSION_PHASES", "could not write complete report");
	}
}

void ouro_phase_start(void)
{
	if (observer.initialized)
		return;
	observer.initialized = 1;
	observer.check_profile = phase_check_profile_requested();
	observer.report = phase_open_report();
	if (observer.report == NULL && !observer.check_profile)
		return;
#ifdef _WIN32
	{
		LARGE_INTEGER frequency;
		if (!QueryPerformanceFrequency(&frequency) || frequency.QuadPart <= 0)
			phase_fail("read clock", "performance counter frequency unavailable");
		observer.frequency = (uint64_t)frequency.QuadPart;
	}
#endif
	if (atexit(phase_finish) != 0)
		phase_fail("start", "could not register completion");
	if (observer.check_profile)
		ouro_fe_set_check_profile(phase_clock_seconds);
}

static void phase_add(uint64_t *total, uint64_t amount)
{
	if (amount > UINT64_MAX - *total)
		phase_fail("collect", "counter overflow");
	*total += amount;
}

static ouro_v *phase_curry(ouro_v *raw, unsigned long kind, unsigned long remaining);

static ouro_v *phase_apply(ouro_env *env, ouro_v *arg)
{
	unsigned long kind, remaining;
	uint64_t allocation_before, allocation_after, time_before, time_after;
	uint64_t ticks, allocated;
	PhaseFrame frame = {observer.active, 0, 0};
	PhaseTotals *totals;
	ouro_v *raw = ouro_get(env, 0);
	ouro_v *result;

	if (!ouro_nat_to_ulong(ouro_get(env, 1), &kind) || kind >= PHASE_COUNT ||
	    !ouro_nat_to_ulong(ouro_get(env, 2), &remaining) || remaining == 0 ||
	    remaining > phase_specs[kind].arity)
		phase_fail("apply", "invalid observation closure");
	totals = &observer.totals[kind];
	phase_add(&observer.depth, 1);
	if (observer.depth > totals->max_depth)
		totals->max_depth = observer.depth;
	observer.active = &frame;
	allocation_before = ouro_heap_total_alloc_bytes();
	time_before = phase_clock();
	/* A partial may have several callers. Borrow the raw closure at each step. */
	result = ouro_apply(raw, arg);
	time_after = phase_clock();
	allocation_after = ouro_heap_total_alloc_bytes();
	observer.active = frame.parent;
	--observer.depth;
	if (time_after < time_before || allocation_after < allocation_before)
		phase_fail("collect", "counter moved backwards");
	ticks = time_after - time_before;
	allocated = allocation_after - allocation_before;
	if (frame.child_ticks > ticks || frame.child_allocated_bytes > allocated)
		phase_fail("collect", "nested work exceeds its enclosing application");
	/* A child interval already includes every interval below it. */
	if (frame.parent != NULL) {
		phase_add(&frame.parent->child_ticks, ticks);
		phase_add(&frame.parent->child_allocated_bytes, allocated);
	}
	phase_add(&totals->applications, 1);
	phase_add(&totals->nested_applications, frame.parent != NULL);
	phase_add(&totals->inclusive_ticks, ticks);
	phase_add(&totals->inclusive_allocated_bytes, allocated);
	phase_add(&totals->exclusive_ticks, ticks - frame.child_ticks);
	phase_add(&totals->exclusive_allocated_bytes, allocated - frame.child_allocated_bytes);
	if (remaining > 1)
		return phase_curry(result, kind, remaining - 1);
	phase_add(&totals->calls, 1);
	return result;
}

static ouro_v *phase_curry(ouro_v *raw, unsigned long kind, unsigned long remaining)
{
	if (raw == NULL || raw->tag != OURO_TAG_CLOS || raw->u.c.fn == NULL)
		phase_fail(phase_specs[kind].name, "expected a callable curry stage");
	return ouro_clos(phase_apply,
		ouro_cons(raw, ouro_cons(ouro_nat(kind), ouro_cons(ouro_nat(remaining), NULL))));
}

static ouro_v *phase_wrap(ouro_v *raw, enum PhaseKind kind)
{
	ouro_phase_start();
	return observer.report == NULL ? raw : phase_curry(raw, (unsigned long)kind, phase_specs[kind].arity);
}

#define PHASE_WRAPPER(name, arity) \
	ouro_v *ouro_phase_wrap_##name(ouro_v *raw) \
	{ \
		return phase_wrap(raw, PHASE_##name); \
	}
CONVERSION_PHASES(PHASE_WRAPPER)
#undef PHASE_WRAPPER
#undef CONVERSION_PHASES
