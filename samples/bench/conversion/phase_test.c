#include "ouro_rt.h"

#include <stdlib.h>
#include <string.h>

void ouro_phase_start(void);
ouro_v *ouro_phase_wrap_resolve_imports_with_sources(ouro_v *raw);
ouro_v *ouro_phase_wrap_positive_environment_checked(ouro_v *raw);

static int expected_profile;
static int profile_starts, profile_finishes;
static int outer_steps, inner_steps;

static void fail(const char *problem)
{
	fprintf(stderr, "conversion phase test: %s\n", problem);
	fflush(stderr);
	_Exit(1);
}

void ouro_fe_set_check_profile(double (*clock_now)(void))
{
	if (clock_now == NULL) {
		++profile_finishes;
	} else {
		double first = clock_now();
		double second = clock_now();
		if (first < 0 || second < first)
			fail("invalid profile clock");
		++profile_starts;
	}
}

static void verify_profile_lifecycle(void)
{
	if (profile_starts != expected_profile || profile_finishes != expected_profile)
		fail("incorrect profile start or finish count");
}

static ouro_v *inner_end(ouro_env *env, ouro_v *right)
{
	++inner_steps;
	return ouro_ctor(0, 2, (ouro_v *[]){ouro_get(env, 0), right});
}

static ouro_v *inner_begin(ouro_env *env, ouro_v *left)
{
	++inner_steps;
	return ouro_clos(inner_end, ouro_cons(left, env));
}

static ouro_v *outer_end(ouro_env *env, ouro_v *right)
{
	ouro_v *inner = ouro_get(env, 1);
	++outer_steps;
	return ouro_apply(ouro_apply(inner, ouro_get(env, 0)), right);
}

static ouro_v *outer_begin(ouro_env *env, ouro_v *left)
{
	++outer_steps;
	return ouro_clos(outer_end, ouro_cons(left, env));
}

static void verify_result(ouro_v *result, ouro_v *left, ouro_v *right)
{
	if (result == NULL || result->tag != 0 || result->n != 2 ||
	    OURO_F(result, 0) != left || OURO_F(result, 1) != right)
		fail("raw result or argument identity changed");
}

int main(int argc, char **argv)
{
	int expected_report;
	ouro_v *inner, *outer, *wrapped_inner, *wrapped_outer, *partial;
	ouro_v *left, *first, *second;

	if (argc != 3 || (strcmp(argv[1], "phase") != 0 && strcmp(argv[1], "no-phase") != 0) ||
	    (strcmp(argv[2], "check") != 0 && strcmp(argv[2], "no-check") != 0))
		fail("expected phase|no-phase and check|no-check");
	expected_report = strcmp(argv[1], "phase") == 0;
	expected_profile = strcmp(argv[2], "check") == 0;
	if (atexit(verify_profile_lifecycle) != 0)
		fail("could not register lifecycle test");
	ouro_phase_start();
	inner = ouro_clos(inner_begin, NULL);
	wrapped_inner = ouro_phase_wrap_positive_environment_checked(inner);
	outer = ouro_clos(outer_begin, ouro_cons(wrapped_inner, NULL));
	wrapped_outer = ouro_phase_wrap_resolve_imports_with_sources(outer);
	if ((wrapped_inner != inner) != expected_report || (wrapped_outer != outer) != expected_report)
		fail("incorrect wrapper activation");
	left = ouro_nat(501);
	first = ouro_nat(502);
	second = ouro_nat(503);
	partial = ouro_apply(wrapped_outer, left);
	if (outer_steps != 1 || inner_steps != 0)
		fail("raw first application was delayed or repeated");
	verify_result(ouro_apply(partial, first), left, first);
	verify_result(ouro_apply(partial, second), left, second);
	if (outer_steps != 3 || inner_steps != 4)
		fail("reused partial or nested call ran an incorrect number of steps");
	return 0;
}
