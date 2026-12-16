/* Exercise C host writes, private scratch files, JSON string decoding and
   isolated process capture. */
#ifndef _WIN32
#define _DEFAULT_SOURCE 1
#ifdef __APPLE__
#define _DARWIN_C_SOURCE 1
#endif
#endif
#include "ouro_io.h"
#include "ouro_rt.h"

#include <errno.h>
#include <limits.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>

#ifdef _WIN32
#include <direct.h>
#include <fcntl.h>
#include <io.h>
#include <process.h>
#include <wchar.h>
#include <windows.h>
#define ouro_test_getpid _getpid
#else
#include <sys/mman.h>
#include <unistd.h>
#define ouro_test_getpid getpid
#endif

static int fail(const char *m)
{
	fprintf(stderr, "OURO_IO_SELFTEST: FAIL %s\n", m);
	return 1;
}

static int host_bytes_eq(ouro_v *v, const char *s, size_t n)
{
	if (v == 0 || v->u.s == 0 || v->n != (int)n)
		return 0;
	if (v->tag != OURO_TAG_STR && v->tag != OURO_TAG_BYTES)
		return 0;
	return memcmp(v->u.s, s, n) == 0;
}

static int write_text(const char *path, const char *text)
{
	FILE *f = fopen(path, "wb");
	if (f == 0)
		return 0;
	if (fputs(text, f) < 0) {
		fclose(f);
		return 0;
	}
	return fclose(f) == 0;
}

static int file_text_eq(const char *path, const char *want)
{
	char buf[128];
	FILE *f = fopen(path, "rb");
	if (f == 0)
		return 0;
	if (fgets(buf, (int)sizeof buf, f) == 0) {
		fclose(f);
		return 0;
	}
	fclose(f);
	return strcmp(buf, want) == 0;
}

/* ouro-structural: {"rule":"STRUCT_DUPLICATE_IMPLEMENTATION","category":"independent-oracle","related":["runtime/ouro_io.c#host_temp_dir"],"reason":"Compute the expected host scratch directory independently when validating runtime temporary-file behavior."} */
static const char *test_temp_dir(void)
{
	const char *tmp = getenv("TMPDIR");
#ifdef _WIN32
	if (tmp == 0 || tmp[0] == 0 || tmp[0] == '/')
		tmp = getenv("TMP");
	if (tmp == 0 || tmp[0] == 0 || tmp[0] == '/')
		tmp = getenv("TEMP");
	if (tmp == 0 || tmp[0] == 0 || tmp[0] == '/')
		tmp = ".";
#else
	if (tmp == 0 || tmp[0] == 0)
		tmp = getenv("TMP");
	if (tmp == 0 || tmp[0] == 0)
		tmp = getenv("TEMP");
	if (tmp == 0 || tmp[0] == 0)
		tmp = "/tmp";
#endif
	return tmp;
}

static ouro_v *string_list_one(const char *text)
{
	ouro_v *fields[2];
	fields[0] = ouro_str(text);
	fields[1] = ouro_ctor(0, 0, 0);
	return ouro_ctor(1, 2, fields);
}

static unsigned int loop_tests;
static unsigned int loop_steps;

static ouro_v *loop_condition_run(ouro_env *env, ouro_v *unit)
{
	(void)unit;
	loop_tests++;
	return ouro_nat(env->v->n > 0 ? 1 : 0);
}

static ouro_v *loop_condition(ouro_env *env, ouro_v *state)
{
	(void)env;
	return ouro_clos(loop_condition_run, ouro_cons(state, 0));
}

static ouro_v *loop_step_run(ouro_env *env, ouro_v *unit)
{
	(void)unit;
	loop_steps++;
	return ouro_nat((unsigned long)env->v->n - 1UL);
}

static ouro_v *loop_step(ouro_env *env, ouro_v *state)
{
	(void)env;
	return ouro_clos(loop_step_run, ouro_cons(state, 0));
}

static ouro_v *loop_action(unsigned long initial)
{
	ouro_v *action = ouro_apply(ouro_io_prim_req("ouro.runtime.loop"), ouro_nat(initial));
	action = ouro_apply(action, ouro_clos(loop_condition, 0));
	return ouro_apply(action, ouro_clos(loop_step, 0));
}

static ouro_v *runtime_bound_next(ouro_env *env, ouro_v *value)
{
	(void)env;
	return ouro_apply(ouro_io_prim_req("ouro.runtime.pure"), ouro_nat((unsigned long)value->n + 1UL));
}

static ouro_v *invalid_loop_condition(ouro_env *env, ouro_v *state)
{
	(void)env;
	(void)state;
	return ouro_apply(ouro_io_prim_req("ouro.runtime.pure"), ouro_nat(256));
}

enum scalar_expectation { SCALAR_BITS, SCALAR_TRUE, SCALAR_FALSE, SCALAR_JUST, SCALAR_NOTHING };

static int scalar_result_matches(ouro_v *result, enum scalar_expectation shape, uint64_t expected)
{
	uint64_t actual;
	if (result == NULL)
		return 0;
	if (shape == SCALAR_TRUE || shape == SCALAR_FALSE)
		return result->n == 0 && result->tag == (shape == SCALAR_FALSE);
	if (shape == SCALAR_NOTHING)
		return result->tag == 0 && result->n == 0;
	if (shape == SCALAR_JUST) {
		if (result->tag != 1 || result->n != 1)
			return 0;
		result = OURO_F(result, 0);
	}
	return ouro_nat_to_u64(result, &actual) && actual == expected;
}

static int integer_conversions_check(void)
{
	static const struct {
		const char *key;
		unsigned width;
		int is_signed, checked;
	} words[] = {
		{"u8", 8, 0, 1}, {"i8", 8, 1, 0}, {"u16", 16, 0, 0}, {"i16", 16, 1, 0},
		{"u32", 32, 0, 1}, {"i32", 32, 1, 1}, {"u64", 64, 0, 1}, {"i64", 64, 1, 0},
		{"usize", 64, 0, 1}
	};
	size_t i, j, b;
	char key[64];
	for (i = 0; i < sizeof words / sizeof words[0]; i++) {
		uint64_t input_mask = UINT64_MAX >> (64 - words[i].width);
		uint64_t top = (input_mask >> 1) + 1;
		for (j = 0; j < sizeof words / sizeof words[0]; j++) {
			uint64_t output_mask = UINT64_MAX >> (64 - words[j].width);
			uint64_t maximum = words[j].is_signed ? output_mask >> 1 : output_mask;
			uint64_t inputs[] = {0, 4, top - 1, top, input_mask, maximum & input_mask,
			                    (maximum + 1) & input_mask};
			const char *mode = words[i].width > words[j].width ? "narrow.wrap" :
			                   words[i].width == words[j].width ? "reinterpret" :
			                   words[i].is_signed ? "sext" : "zext";
			ouro_v *cast, *checked;
			snprintf(key, sizeof key, "ouro.convert.%s.%s.%s", words[i].key, words[j].key, mode);
			cast = ouro_io_prim(key);
			if (cast == NULL)
				return fail(key);
			for (b = 0; b < sizeof inputs / sizeof inputs[0]; b++) {
				uint64_t bits = inputs[b];
				if (words[i].is_signed && (bits & top))
					bits |= ~input_mask;
				if (!scalar_result_matches(ouro_apply(cast, ouro_nat_u64(inputs[b])), SCALAR_BITS, bits & output_mask))
					return fail(key);
			}
			snprintf(key, sizeof key, "ouro.convert.%s.%s.checked", words[i].key, words[j].key);
			checked = ouro_io_prim(key);
			if ((checked != NULL) != (i != j && words[i].checked && words[j].checked))
				return fail(key);
			for (b = 0; checked && b < sizeof inputs / sizeof inputs[0]; b++) {
				uint64_t bits = inputs[b];
				int fits = !(words[i].is_signed && (bits & top)) && bits <= maximum;
				if (!scalar_result_matches(ouro_apply(checked, ouro_nat_u64(bits)), fits ? SCALAR_JUST : SCALAR_NOTHING, bits))
					return fail(key);
			}
		}
	}
	return 0;
}

static int scalar_operations_check(void)
{
	static const struct {
		const char *key;
		uint64_t left, right;
		enum scalar_expectation shape;
		uint64_t expected;
	} binary[] = {
		{"ouro.u8.add.wrap", UINT8_MAX, 1, SCALAR_BITS, 0},
		{"ouro.u8.mul.wrap", 17, 16, SCALAR_BITS, 16},
		{"ouro.u8.lt", 0x80, 0x7f, SCALAR_FALSE, 0},
		{"ouro.u32.mul.wrap", UINT32_MAX, UINT32_MAX, SCALAR_BITS, 1},
		{"ouro.i32.add.wrap", INT32_MAX, 1, SCALAR_BITS, UINT32_C(0x80000000)},
		{"ouro.i32.div.checked", UINT32_C(0x80000000), UINT32_MAX, SCALAR_NOTHING, 0},
		{"ouro.i32.rem.checked", UINT32_C(0x80000000), UINT32_MAX, SCALAR_NOTHING, 0},
		{"ouro.u64.lt", UINT64_C(1) << 63, UINT64_MAX, SCALAR_TRUE, 0},
		{"ouro.usize.add.wrap", UINT64_MAX, 1, SCALAR_BITS, 0},
		{"ouro.usize.sub.wrap", 0, 1, SCALAR_BITS, UINT64_MAX},
		{"ouro.usize.mul.wrap", UINT64_MAX, UINT64_MAX, SCALAR_BITS, 1},
		{"ouro.usize.div.checked", UINT64_MAX, 2, SCALAR_JUST, UINT64_MAX / 2},
		{"ouro.usize.rem.checked", UINT64_MAX, 2, SCALAR_JUST, 1},
		{"ouro.usize.div.checked", 1, 0, SCALAR_NOTHING, 0},
		{"ouro.usize.rem.checked", 1, 0, SCALAR_NOTHING, 0},
		{"ouro.usize.eq", UINT64_MAX, UINT64_MAX, SCALAR_TRUE, 0},
		{"ouro.usize.lt", UINT64_MAX, 0, SCALAR_FALSE, 0},
		{"ouro.i8.add.wrap", 127, 1, SCALAR_BITS, 128},
		{"ouro.i8.mul.wrap", 128, 2, SCALAR_BITS, 0},
		{"ouro.i8.shr", 0x80, 9, SCALAR_BITS, 0xc0},
		{"ouro.i8.shl", 1, 16, SCALAR_BITS, 1},
		{"ouro.i8.lt", 128, 127, SCALAR_TRUE, 0},
		{"ouro.i8.add.checked", 127, 1, SCALAR_NOTHING, 0},
		{"ouro.i8.sub.checked", 128, 1, SCALAR_NOTHING, 0},
		{"ouro.i8.mul.checked", 192, 2, SCALAR_JUST, 128},
		{"ouro.i16.div.checked", 0xfff9, 3, SCALAR_JUST, 0xfffe},
		{"ouro.i16.rem.checked", 0xfff9, 3, SCALAR_JUST, 0xffff},
		{"ouro.i16.rem.checked", 7, 0xfffd, SCALAR_JUST, 1},
		{"ouro.i16.xor", 0x5500, 0x5050, SCALAR_BITS, 0x0550},
		{"ouro.u16.shr", 0x8000, 17, SCALAR_BITS, 0x4000},
		{"ouro.u16.lt", UINT16_MAX, 0, SCALAR_FALSE, 0},
		{"ouro.u16.eq", UINT16_MAX, UINT16_MAX, SCALAR_TRUE, 0},
		{"ouro.u16.add.checked", UINT16_MAX, 1, SCALAR_NOTHING, 0},
		{"ouro.u16.sub.checked", 0, 1, SCALAR_NOTHING, 0},
		{"ouro.u16.mul.checked", 256, 256, SCALAR_NOTHING, 0},
		{"ouro.u16.div.checked", UINT16_MAX, 0, SCALAR_NOTHING, 0},
		{"ouro.i64.and", UINT64_MAX, UINT64_C(1) << 63, SCALAR_BITS, UINT64_C(1) << 63},
		{"ouro.i64.or", UINT64_C(1) << 63, 1, SCALAR_BITS, (UINT64_C(1) << 63) + 1},
		{"ouro.i64.sub.wrap", 0, 1, SCALAR_BITS, UINT64_MAX},
		{"ouro.i64.shr", UINT64_C(1) << 63, 63, SCALAR_BITS, UINT64_MAX},
		{"ouro.i64.mul.checked", UINT64_C(1) << 63, UINT64_MAX, SCALAR_NOTHING, 0},
		{"ouro.i64.div.checked", UINT64_C(1) << 63, UINT64_MAX, SCALAR_NOTHING, 0},
		{"ouro.i64.rem.checked", UINT64_C(1) << 63, UINT64_MAX, SCALAR_NOTHING, 0},
		{"ouro.i64.div.checked", UINT64_C(1) << 63, 2, SCALAR_JUST, UINT64_C(3) << 62},
		{"ouro.f32.add", 0x3f800000, 0x33800000, SCALAR_BITS, 0x3f800000},
		{"ouro.f32.sub", 0x40800000, 0x3fc00000, SCALAR_BITS, 0x40200000},
		{"ouro.f32.mul", 0xbf800000, 0, SCALAR_BITS, 0x80000000},
		{"ouro.f32.div", 0x3fc00000, 0x40000000, SCALAR_BITS, 0x3f400000},
		{"ouro.f32.div", 0x3f800000, 0x80000000, SCALAR_BITS, 0xff800000},
		{"ouro.f32.eq", 0x7fc00001, 0x7fc00001, SCALAR_FALSE, 0},
		{"ouro.f32.lt", 0xbf800000, 0x80000000, SCALAR_TRUE, 0},
		{"ouro.f64.add", UINT64_C(0x3ff0000000000000), UINT64_C(0x3cb0000000000000),
		 SCALAR_BITS, UINT64_C(0x3ff0000000000001)},
		{"ouro.f64.div", UINT64_C(0x4008000000000000), UINT64_C(0x4000000000000000),
		 SCALAR_BITS, UINT64_C(0x3ff8000000000000)},
		{"ouro.f64.div", UINT64_C(0xbff0000000000000), 0, SCALAR_BITS, UINT64_C(0xfff0000000000000)},
		{"ouro.f64.eq", 0, UINT64_C(0x8000000000000000), SCALAR_TRUE, 0},
		{"ouro.f64.lt", 0, UINT64_C(0x7ff8000012345678), SCALAR_FALSE, 0}
	};
	static const struct {
		const char *key;
		uint64_t bits;
		enum scalar_expectation shape;
		uint64_t expected;
	} unary[] = {
		{"ouro.u8.literal", UINT64_C(0x1234), SCALAR_BITS, 0x34},
		{"ouro.i8.literal", 0x1ff, SCALAR_BITS, 0xff},
		{"ouro.u16.literal", UINT64_C(0x10000), SCALAR_BITS, 0},
		{"ouro.i16.literal", UINT16_MAX, SCALAR_BITS, UINT16_MAX},
		{"ouro.u32.literal", UINT64_C(0x100000001), SCALAR_BITS, 1},
		{"ouro.i32.literal", UINT64_MAX, SCALAR_BITS, UINT32_MAX},
		{"ouro.usize.literal", UINT64_MAX, SCALAR_BITS, UINT64_MAX},
		{"ouro.u64.literal", UINT64_MAX, SCALAR_BITS, UINT64_MAX},
		{"ouro.i64.literal", UINT64_C(1) << 63, SCALAR_BITS, UINT64_C(1) << 63},
		{"ouro.i8.from_nat.checked", 127, SCALAR_JUST, 127},
		{"ouro.i8.from_nat.checked", 128, SCALAR_NOTHING, 0},
		{"ouro.i16.from_nat.checked", 32768, SCALAR_NOTHING, 0},
		{"ouro.u16.from_nat.checked", UINT16_MAX, SCALAR_JUST, UINT16_MAX},
		{"ouro.i32.from_nat.checked", INT32_MAX, SCALAR_JUST, INT32_MAX},
		{"ouro.i64.from_nat.checked", INT64_MAX, SCALAR_JUST, INT64_MAX},
		{"ouro.i64.from_nat.checked", UINT64_C(1) << 63, SCALAR_NOTHING, 0},
		{"ouro.i64.to_nat.bits", UINT64_MAX, SCALAR_BITS, UINT64_MAX},
		{"ouro.convert.i8.i32.sext", 0x80, SCALAR_BITS, UINT32_C(0xffffff80)},
		{"ouro.convert.i16.i32.sext", 0xffff, SCALAR_BITS, UINT32_MAX},
		{"ouro.convert.i32.i64.sext", 0x80000000, SCALAR_BITS, UINT64_C(0xffffffff80000000)},
		{"ouro.convert.u16.u32.zext", UINT16_MAX, SCALAR_BITS, UINT16_MAX},
		{"ouro.convert.u32.f32.reinterpret", 0x80000000, SCALAR_BITS, 0x80000000},
		{"ouro.convert.f32.u32.reinterpret", 0x7fa00007, SCALAR_BITS, 0x7fa00007},
		{"ouro.convert.u64.f64.reinterpret", UINT64_C(0x7ff0000000000001),
		 SCALAR_BITS, UINT64_C(0x7ff0000000000001)},
		{"ouro.convert.f64.u64.reinterpret", UINT64_C(0x8000000000000000),
		 SCALAR_BITS, UINT64_C(0x8000000000000000)},
		{"ouro.convert.i32.f32.float", 16777217, SCALAR_BITS, 0x4b800000},
		{"ouro.convert.i32.f64.float", 0xfffffffe, SCALAR_BITS, UINT64_C(0xc000000000000000)}
	};
	size_t i;
	for (i = 0; i < sizeof binary / sizeof binary[0]; i++) {
		ouro_v *partial = ouro_apply(ouro_io_prim_req(binary[i].key), ouro_nat_u64(binary[i].left));
		ouro_v *result = ouro_apply(partial, ouro_nat_u64(binary[i].right));
		if (!scalar_result_matches(result, binary[i].shape, binary[i].expected))
			return fail(binary[i].key);
	}
	for (i = 0; i < sizeof unary / sizeof unary[0]; i++) {
		ouro_v *result = ouro_apply(ouro_io_prim_req(unary[i].key), ouro_nat_u64(unary[i].bits));
		if (!scalar_result_matches(result, unary[i].shape, unary[i].expected))
			return fail(unary[i].key);
	}
	if (ouro_io_prim("ouro.f32.add.wrap") || ouro_io_prim("ouro.f64.to_nat.bits") ||
	    ouro_io_prim("ouro.f32.literal") || ouro_io_prim("ouro.f64.literal") ||
	    ouro_io_prim("ouro.i64.div") || ouro_io_prim("ouro.convert.f32.i32.float") ||
	    ouro_io_prim("ouro.convert.i8.u16.zext") || ouro_io_prim("ouro.convert.u32.u64.sext") ||
	    ouro_io_prim("ouro.convert.i8.i32.narrow.wrap") || ouro_io_prim("ouro.convert.u64.i32.reinterpret") ||
	    ouro_io_prim("ouro.convert.i32.f32.reinterpret") || ouro_io_prim("ouro.convert.f32.f64.zext"))
		return fail("invalid numeric operation accepted");
	return integer_conversions_check();
}

static int runtime_operations_check(void)
{
	ouro_v *action;
	ouro_v *result;
	ouro_v *value;
	ouro_v *successor;
	unsigned long n;
	unsigned long converted;
	uint64_t wide;
	for (n = 0; n <= 257; n++) {
		result = ouro_apply(ouro_io_prim_req("ouro.u8.from_nat.checked"), ouro_nat(n));
		if (result->tag != (n <= 255 ? 1 : 0) || result->n != (n <= 255 ? 1 : 0))
			return fail("checked U8 conversion boundary");
		if (n <= 255 && (OURO_F(result, 0)->tag != OURO_TAG_NAT || OURO_F(result, 0)->n != (int)n))
			return fail("checked U8 conversion value");
	}
	value = ouro_nat(INT_MAX);
	successor = ouro_ctor(1, 1, &value);
	result = ouro_apply(ouro_io_prim_req("ouro.u32.from_nat.checked"), successor);
	if (result->tag != 1 || result->n != 1 ||
	    !ouro_nat_to_ulong(OURO_F(result, 0), &converted) || converted != (unsigned long)INT_MAX + 1UL)
		return fail("checked U32 conversion across signed host boundary");
	value = ouro_nat(UINT32_MAX);
	result = ouro_apply(ouro_io_prim_req("ouro.u32.from_nat.checked"), value);
	if (result->tag != 1 || result->n != 1 ||
	    !ouro_nat_to_ulong(OURO_F(result, 0), &converted) || converted != UINT32_MAX)
		return fail("checked U32 maximum");
	successor = ouro_ctor(1, 1, &value);
	result = ouro_apply(ouro_io_prim_req("ouro.u32.from_nat.checked"), successor);
	if (result->tag != 0 || result->n != 0)
		return fail("checked U32 overflow accepted");
	result = ouro_apply(ouro_io_prim_req("prim_string_of_nat"), successor);
	if (!host_bytes_eq(result, "4294967296", 10))
		return fail("wide Nat string formatting");
	result = ouro_apply(ouro_io_prim_req("ouro.u32.from_nat.checked"), ouro_str("invalid Nat"));
	if (result->tag != 0 || result->n != 0)
		return fail("malformed checked word conversion accepted");
	value = ouro_nat_u64(UINT64_MAX - 1);
	successor = ouro_ctor(1, 1, &value);
	result = ouro_apply(ouro_io_prim_req("ouro.u64.from_nat.checked"), successor);
	if (result->tag != 1 || result->n != 1 ||
	    !ouro_nat_to_u64(OURO_F(result, 0), &wide) || wide != UINT64_MAX)
		return fail("checked U64 maximum");
	value = ouro_nat_u64(UINT64_MAX);
	successor = ouro_ctor(1, 1, &value);
	result = ouro_apply(ouro_io_prim_req("ouro.u64.from_nat.checked"), successor);
	if (result->tag != 0 || result->n != 0)
		return fail("checked U64 overflow accepted");
	result = ouro_apply(ouro_io_prim_req("ouro.u64.literal"), successor);
	if (!ouro_nat_to_u64(result, &wide) || wide != 0)
		return fail("U64 literal did not wrap a Peano successor of UINT64_MAX");
	result = ouro_apply(ouro_apply(ouro_fast("add"), value), ouro_nat_u64(UINT32_MAX));
	result = ouro_apply(ouro_io_prim_req("ouro.i64.literal"), result);
	if (!ouro_nat_to_u64(result, &wide) || wide != UINT32_MAX - 1)
		return fail("I64 literal did not keep the low bits of a large Nat");
	result = ouro_apply(ouro_io_prim_req("ouro.u64.from_nat.checked"), ouro_str("invalid Nat"));
	if (result->tag != 0 || result->n != 0)
		return fail("malformed checked U64 conversion accepted");
	result = ouro_apply(ouro_io_prim_req("ouro.usize.from_nat.checked"), value);
	if (result->tag != 1 || result->n != 1 ||
	    !ouro_nat_to_u64(OURO_F(result, 0), &wide) || wide != UINT64_MAX)
		return fail("checked USize maximum");
	result = ouro_apply(ouro_io_prim_req("ouro.usize.from_nat.checked"), successor);
	if (result->tag != 0 || result->n != 0)
		return fail("checked USize overflow accepted");
	result = ouro_apply(ouro_apply(ouro_io_prim_req("ouro.u8.sub.wrap"), ouro_nat(0)), ouro_nat(1));
	if (result->tag != OURO_TAG_NAT || result->n != 255)
		return fail("U8 subtraction must wrap");
	value = ouro_nat_u64(UINT32_MAX);
	result = ouro_apply(ouro_apply(ouro_io_prim_req("ouro.u32.add.wrap"), value), ouro_nat(1));
	if (!ouro_nat_to_u64(result, &wide) || wide != 0)
		return fail("U32 addition must wrap at the word limit");
	result = ouro_apply(ouro_apply(ouro_io_prim_req("ouro.u32.add.wrap"), ouro_nat(INT32_MAX)), ouro_nat(1));
	if (!ouro_nat_to_u64(result, &wide) || wide != UINT64_C(2147483648))
		return fail("U32 addition must preserve the high bit");
	result = ouro_apply(ouro_apply(ouro_io_prim_req("ouro.u32.sub.wrap"), ouro_nat(0)), ouro_nat(1));
	if (!ouro_nat_to_u64(result, &wide) || wide != UINT32_MAX)
		return fail("U32 subtraction must wrap at zero");
	result = ouro_apply(ouro_io_prim_req("ouro.u32.to_nat.bits"), value);
	if (!ouro_nat_to_u64(result, &wide) || wide != UINT32_MAX)
		return fail("U32 to Nat conversion lost the high bit");
	if (scalar_operations_check() != 0)
		return 1;
	loop_tests = 0;
	loop_steps = 0;
	action = loop_action(3);
	if (loop_tests != 0 || loop_steps != 0)
		return fail("Runtime loop executed during construction");
	for (n = 1; n <= 2; n++) {
		result = ouro_apply(action, ouro_ctor(0, 0, 0));
		if (result->tag != OURO_TAG_NAT || result->n != 0 || loop_tests != 4 * n || loop_steps != 3 * n)
			return fail("Runtime loop must recheck, thread state, stop and remain reusable");
	}
	action = loop_action(0);
	result = ouro_apply(action, ouro_ctor(0, 0, 0));
	if (result->n != 0 || loop_tests != 9 || loop_steps != 6)
		return fail("zero Runtime loop executed its body");
	action = ouro_apply(ouro_io_prim_req("ouro.runtime.pure"), ouro_nat(7));
	action = ouro_apply(ouro_io_prim_req("ouro.runtime.bind"), action);
	action = ouro_apply(action, ouro_clos(runtime_bound_next, 0));
	result = ouro_apply(action, ouro_ctor(0, 0, 0));
	if (result->tag != OURO_TAG_NAT || result->n != 8)
		return fail("raw Runtime pure/bind result");
	return 0;
}

static int json_string_primitive_check(void)
{
	const size_t body_len = 600000U;
	char *json = (char *)malloc(body_len + 3U);
	ouro_v *parsed;
	ouro_v *maybe;
	ouro_v *decoded;
	ouro_v *invalid;
	if (json == 0)
		return fail("large JSON allocation");
	json[0] = '"';
	memset(json + 1, 'a', body_len);
	json[body_len + 1U] = '"';
	json[body_len + 2U] = 0;
	parsed = ouro_io_prim("prim_json_string_parse");
	parsed = ouro_apply(parsed, ouro_str(json));
	parsed = ouro_apply(parsed, ouro_nat(0));
	free(json);
	if (parsed == 0 || parsed->tag != 0 || parsed->n != 2)
		return fail("JSON primitive pair");
	maybe = OURO_F(parsed, 0);
	if (maybe == 0 || maybe->tag != 1 || maybe->n != 1)
		return fail("large JSON string rejected");
	decoded = OURO_F(maybe, 0);
	if (decoded == 0 || decoded->tag != OURO_TAG_STR || decoded->u.s == 0 ||
	    decoded->n != (int)body_len)
		return fail("large JSON string decode");
	invalid = ouro_io_prim("prim_json_string_parse");
	invalid = ouro_apply(invalid, ouro_str("\"\\u0041\""));
	invalid = ouro_apply(invalid, ouro_nat(0));
	if (invalid == 0 || invalid->tag != 0 || invalid->n != 2 ||
	    OURO_F(invalid, 0) == 0 || OURO_F(invalid, 0)->tag != 0)
		return fail("unsupported JSON escape accepted");
	return 0;
}

/* prim_string_to_char_codes returns a packed chunk. Appending two chunks
   creates a concat node. Host reverse must traverse both representations
   with the same list semantics as ouro_case. */
static int packed_codes_reverse_check(void)
{
	ouro_v *codes = ouro_apply(ouro_io_prim("prim_string_to_char_codes"),
				 ouro_str("abc"));
	ouro_v *more = ouro_apply(ouro_io_prim("prim_string_to_char_codes"),
				ouro_str("de"));
	ouro_v *reversed;
	ouro_v *text;
	if (codes == 0 || codes->tag != OURO_TAG_BYTES || codes->n != 3)
		return fail("char codes are not a packed chunk");
	reversed = ouro_apply(ouro_fast("reverse"), codes);
	text = ouro_apply(ouro_io_prim("prim_string_of_char_codes"), reversed);
	if (!host_bytes_eq(text, "cba", 3))
		return fail("reverse of packed char codes");
	reversed = ouro_apply(ouro_apply(ouro_fast("append"), codes), more);
	reversed = ouro_apply(ouro_fast("reverse"), reversed);
	text = ouro_apply(ouro_io_prim("prim_string_of_char_codes"), reversed);
	if (!host_bytes_eq(text, "edcba", 5))
		return fail("reverse of appended packed char codes");
	reversed = ouro_apply(ouro_fast("reverse"), reversed);
	text = ouro_apply(ouro_io_prim("prim_string_of_char_codes"), reversed);
	if (!host_bytes_eq(text, "abcde", 5))
		return fail("reverse of a cons list");
	return 0;
}

static int deep_codes_concat_check(void)
{
	unsigned char expected[640];
	ouro_v *append = ouro_fast("append");
	ouro_v *codes = ouro_ctor(0, 0, 0);
	ouro_v *text;
	size_t i;
	for (i = 0; i < sizeof expected; i += 2U) {
		expected[i] = (unsigned char)i;
		expected[i + 1U] = (unsigned char)(255U - expected[i]);
		codes = ouro_apply(ouro_apply(append, codes), ouro_bytes(expected + i, 2));
	}
	text = ouro_apply(ouro_io_prim("prim_string_of_char_codes"), codes);
	if (!host_bytes_eq(text, (const char *)expected, sizeof expected))
		return fail("of_char_codes preserves deep concat bytes");
	return 0;
}

static int binary_file_roundtrip_check(void)
{
	char path[256];
	unsigned char payload[] = { 0, 255, 128, 65, 13, 10, 0 };
	unsigned char got[sizeof payload];
	ouro_v *codes;
	ouro_v *text;
	ouro_v *read;
	ouro_v *write;
	FILE *f;
	size_t n;

	if (snprintf(path, sizeof path, "_build/c/io_selftest_bin_%d.bin",
		     ouro_test_getpid()) < 0)
		return fail("binary path");
	codes = ouro_bytes(payload, (unsigned long)sizeof payload);
	text = ouro_apply(ouro_io_prim("prim_string_of_char_codes"), codes);
	if (!host_bytes_eq(text, (const char *)payload, sizeof payload))
		return fail("of_char_codes keeps NULs");
	write = ouro_io_prim("prim_fs_write_file");
	write = ouro_apply(write, ouro_str(path));
	write = ouro_apply(write, text);
	(void)ouro_apply(write, ouro_ctor(0, 0, 0));
	f = fopen(path, "rb");
	if (f == 0)
		return fail("binary write did not create file");
	n = fread(got, 1, sizeof got, f);
	fclose(f);
	if (n != sizeof payload || memcmp(got, payload, sizeof payload) != 0)
		return fail("binary write dropped bytes");
	read = ouro_io_prim("prim_fs_read_file");
	read = ouro_apply(read, ouro_str(path));
	read = ouro_apply(read, ouro_ctor(0, 0, 0));
	if (!host_bytes_eq(read, (const char *)payload, sizeof payload))
		return fail("binary read dropped bytes");
	read = ouro_apply(ouro_io_prim_req("prim_fs_read_file_status"), ouro_str(path));
	read = ouro_apply(read, ouro_ctor(0, 0, 0));
	if (read == 0 || read->tag != 0 || read->n != 2 || OURO_F(read, 0)->tag != OURO_TAG_NAT ||
	    OURO_F(read, 0)->n != 0 || !host_bytes_eq(OURO_F(read, 1), (const char *)payload, sizeof payload))
		return fail("status read dropped binary bytes");
	remove(path);
	read = ouro_apply(ouro_apply(ouro_io_prim_req("prim_fs_read_file_status"), ouro_str(path)), ouro_ctor(0, 0, 0));
	if (read == 0 || read->tag != 0 || read->n != 2 || OURO_F(read, 0)->tag != OURO_TAG_NAT ||
	    OURO_F(read, 0)->n == 0 || !host_bytes_eq(OURO_F(read, 1), "", 0))
		return fail("status read accepted a removed file or exposed partial bytes");
	return 0;
}

#ifndef _WIN32
static int file_write_refusal_check(const char *executable, const char *path)
{
	static const char expected_error[] = "ouro run: fs_write_file: open failed\n";
	ouro_v *arguments[2] = {ouro_str("--write-symlink"), string_list_one(path)};
	ouro_v *action;
	ouro_v *result;
	ouro_v *streams;

	action = ouro_apply(ouro_io_prim_req("ouro.process.capture"), ouro_str(executable));
	action = ouro_apply(action, ouro_ctor(1, 2, arguments));
	result = ouro_apply(action, ouro_ctor(0, 0, 0));
	if (result == 0 || result->tag != 0 || result->n != 2 ||
	    OURO_F(result, 0) == 0 || OURO_F(result, 0)->tag != OURO_TAG_NAT ||
	    OURO_F(result, 0)->n != 73)
		return fail("symlink write refusal status");
	streams = OURO_F(result, 1);
	if (streams == 0 || streams->tag != 0 || streams->n != 2 ||
	    !host_bytes_eq(OURO_F(streams, 0), "", 0) ||
	    !host_bytes_eq(OURO_F(streams, 1), expected_error, sizeof expected_error - 1U))
		return fail("symlink write refusal streams");
	return 0;
}
#endif

static int binary_string_equality_check(void)
{
	const unsigned char first[] = { 77, 90, 0, 1 };
	const unsigned char second[] = { 77, 90, 0, 2 };
	ouro_v *left = ouro_packed(first, sizeof first);
	ouro_v *different = ouro_packed(second, sizeof second);
	ouro_v *shorter = ouro_packed(first, sizeof first - 1U);
	ouro_v *equal = ouro_apply(ouro_io_prim("prim_string_of_char_codes"),
		ouro_bytes(first, sizeof first));
	ouro_v *compare = ouro_apply(ouro_io_prim("prim_string_eq"), left);
	ouro_v *result = ouro_apply(compare, different);
	ouro_v *chunks[2];
	if (result == 0 || result->tag != 1 || result->n != 0)
		return fail("binary string equality ignored bytes after NUL");
	result = ouro_apply(compare, shorter);
	if (result == 0 || result->tag != 1 || result->n != 0)
		return fail("binary string equality ignored length after NUL");
	result = ouro_apply(compare, equal);
	if (result == 0 || result->tag != 0 || result->n != 0)
		return fail("binary string equality rejected equal bytes");
	result = ouro_apply(compare, ouro_bytes(first, sizeof first));
	if (result == 0 || result->tag != 0 || result->n != 0)
		return fail("binary string equality rejected byte-list representation");
	chunks[0] = ouro_packed(first, 2);
	chunks[1] = ouro_packed(first + 2, 2);
	result = ouro_apply(compare, ouro_ctor(OURO_TAG_CAT, 2, chunks));
	if (result == 0 || result->tag != 0 || result->n != 0)
		return fail("binary string equality rejected concat representation");
	return 0;
}

static int binary_string_order_check(void)
{
	/* The bytes after the view prefix are in lexicographic order. */
	const struct {
		unsigned char prefixed[5];
		unsigned long length;
	} samples[] = {
		{ { '!' }, 0 },
		{ { '!', 'a', 0, 'a' }, 3 },
		{ { '!', 'a', 0, 'a', 255 }, 4 },
		{ { '!', 'a', 0, 'b' }, 3 },
		{ { '!', 'a', 0, 255 }, 3 },
		{ { '!', 'a', 'a' }, 2 },
		{ { '!', 'a', 'b' }, 2 },
		{ { '!', 'a', 'b', 0, 255 }, 4 },
	};
	ouro_v *values[sizeof samples / sizeof samples[0]][5];
	ouro_v *le = ouro_io_prim_req("prim_string_le");
	ouro_v *eq = ouro_io_prim_req("prim_string_eq");
	size_t i, j, left, right;
	for (i = 0; i < sizeof samples / sizeof samples[0]; i++) {
		const unsigned char *bytes = samples[i].prefixed + 1;
		unsigned long length = samples[i].length;
		unsigned long split = length < 2 ? length : 2;
		ouro_v *chunks[] = {
			ouro_str_copy_prefix((const char *)bytes, split),
			ouro_bytes(bytes + split, length - split),
		};
		values[i][0] = ouro_str_copy_prefix((const char *)bytes, length);
		values[i][1] = ouro_packed(bytes, length);
		values[i][2] = ouro_bytes(bytes, length);
		values[i][3] = ouro_ctor(OURO_TAG_CAT, 2, chunks);
		values[i][4] = ouro_packed_suffix(ouro_packed(samples[i].prefixed, length + 1), 1);
	}
	for (i = 0; i < sizeof values / sizeof values[0]; i++) {
		for (left = 0; left < sizeof values[0] / sizeof values[0][0]; left++) {
			ouro_v *less_equal = ouro_apply(le, values[i][left]);
			ouro_v *equals = ouro_apply(eq, values[i][left]);
			for (j = 0; j < sizeof values / sizeof values[0]; j++) {
				for (right = 0; right < sizeof values[0] / sizeof values[0][0]; right++) {
					ouro_v *ordered = ouro_apply(less_equal, values[j][right]);
					ouro_v *equal = ouro_apply(equals, values[j][right]);
					if (ordered == 0 || ordered->tag != (i <= j ? 0 : 1) || ordered->n != 0)
						return fail("binary string byte order");
					if (equal == 0 || equal->tag != (i == j ? 0 : 1) || equal->n != 0)
						return fail("binary string equality across representations");
				}
			}
		}
	}
	{
		ouro_v *invalid_codes = ouro_ctor(1, 2, (ouro_v *[]){ouro_nat(256), values[0][2]});
		ouro_v *invalid = ouro_ctor(OURO_TAG_CAT, 2, (ouro_v *[]){values[1][0], invalid_codes});
		ouro_v *invalid_right = ouro_apply(ouro_apply(le, values[0][0]), invalid);
		ouro_v *invalid_left = ouro_apply(ouro_apply(le, invalid), values[7][0]);
		ouro_v *equal = ouro_apply(ouro_apply(eq, invalid), invalid);
		if (invalid_right == 0 || invalid_right->tag != 1 || invalid_right->n != 0 ||
		    invalid_left == 0 || invalid_left->tag != 1 || invalid_left->n != 0 ||
		    equal == 0 || equal->tag != 1 || equal->n != 0)
			return fail("string comparison accepted a non-byte code");
	}
	return 0;
}

static int binary_string_concat_check(void)
{
	const unsigned char first[] = { 0, 255, 13 };
	const unsigned char second[] = { 10, 254, 0 };
	const unsigned char expected[] = { 0, 255, 13, 10, 254, 0 };
	ouro_v *left[3];
	ouro_v *right[3];
	ouro_v *chunks[2];
	ouro_v *result;
	int i;
	int j;
	if (ouro_packed_concat("", (unsigned long)INT_MAX + 1UL, "", 0) != 0 ||
	    ouro_packed_concat("x", 1, "", (unsigned long)INT_MAX) != 0)
		return fail("concatenation accepted an unrepresentable length");
	left[0] = ouro_packed(first, sizeof first);
	left[1] = ouro_bytes(first, sizeof first);
	chunks[0] = ouro_packed(first, 1);
	chunks[1] = ouro_packed(first + 1, 2);
	left[2] = ouro_ctor(OURO_TAG_CAT, 2, chunks);
	right[0] = ouro_packed(second, sizeof second);
	right[1] = ouro_bytes(second, sizeof second);
	chunks[0] = ouro_packed(second, 2);
	chunks[1] = ouro_packed(second + 2, 1);
	right[2] = ouro_ctor(OURO_TAG_CAT, 2, chunks);
	for (i = 0; i < 3; i++) {
		for (j = 0; j < 3; j++) {
			result = ouro_apply(ouro_apply(ouro_io_prim("prim_string_concat"),
				left[i]), right[j]);
			if (!host_bytes_eq(result, (const char *)expected, sizeof expected))
				return fail("binary string concatenation dropped bytes");
		}
		result = ouro_apply(ouro_apply(ouro_io_prim("prim_string_concat"),
			ouro_str("")), left[i]);
		if (!host_bytes_eq(result, (const char *)first, sizeof first))
			return fail("empty left string concatenation dropped bytes");
		result = ouro_apply(ouro_apply(ouro_io_prim("prim_string_concat"),
			right[i]), ouro_str(""));
		if (!host_bytes_eq(result, (const char *)second, sizeof second))
			return fail("empty right string concatenation dropped bytes");
	}
	result = ouro_apply(ouro_apply(ouro_io_prim("prim_string_concat"),
		ouro_str("hello")), ouro_str(" world"));
	if (!host_bytes_eq(result, "hello world", 11))
		return fail("text string concatenation");
	{
		unsigned char repeated[1024];
		ouro_v *shared;
		ouro_v *suffix;
		for (i = 0; i < 512; i++)
			repeated[i] = repeated[i + 512] = (unsigned char)i;
		shared = ouro_packed(repeated, 512);
		result = ouro_apply(ouro_apply(ouro_io_prim("prim_string_concat"), shared), shared);
		if (!host_bytes_eq(result, (const char *)repeated, sizeof repeated)
		    || !host_bytes_eq(shared, (const char *)repeated, 512))
			return fail("concatenation changed shared packed bytes");
		suffix = ouro_packed_suffix(shared, 1);
		result = ouro_apply(ouro_apply(ouro_io_prim("prim_string_concat"), suffix), shared);
		if (result == 0 || result->tag != OURO_TAG_BYTES ||
		    result->u.s == suffix->u.s || result->u.s == shared->u.s ||
		    !host_bytes_eq(result, (const char *)repeated + 1, sizeof repeated - 1U) ||
		    result->u.s[sizeof repeated - 1U] != 0 ||
		    !host_bytes_eq(shared, (const char *)repeated, 512))
			return fail("concatenation of overlapping packed bytes");
	}
	return 0;
}

static ouro_v *string_slice(ouro_v *text, unsigned long start, unsigned long count)
{
	ouro_v *slice = ouro_apply(ouro_io_prim_req("prim_string_slice"), text);
	return ouro_apply(ouro_apply(slice, ouro_nat(start)), ouro_nat(count));
}

static int string_sum_u32_boundary_cases(ouro_v *sum, unsigned char *end)
{
	const uint32_t words[] = {
		UINT32_C(0x12345678), UINT32_MAX, UINT32_C(0x80000000), 1U,
		UINT32_C(0x30201000), UINT32_C(0x99775533), 0U, UINT32_C(0xABCDEF01),
		UINT32_C(0xFFFFFFFE), UINT32_C(0x01000000)
	};
	size_t word_count = sizeof words / sizeof words[0];
	size_t trailing;

	for (trailing = 0; trailing < 4U; trailing++) {
		size_t length = word_count * 4U + trailing;
		unsigned char *bytes = end - length;
		ouro_v source = { .tag = OURO_TAG_BYTES, .n = (int)length, .u.s = (const char *)bytes };
		ouro_v *sum_source = ouro_apply(sum, &source);
		uint32_t expected = 0;
		size_t count;
		size_t i;

		for (i = 0; i < word_count; i++) {
			unsigned int byte;
			for (byte = 0; byte < 4U; byte++)
				bytes[i * 4U + byte] = (unsigned char)(words[i] >> (byte * 8U));
		}
		memset(end - trailing, 0xA7, trailing);
		for (count = 0; count <= word_count; count++) {
			size_t first = word_count - count;
			ouro_v *worker = ouro_apply(sum_source, ouro_nat((unsigned long)(first * 4U)));
			ouro_v *result = ouro_apply(worker, ouro_nat((unsigned long)count));
			uint64_t actual;

			if (count != 0)
				expected += words[first];
			if (result->tag != 1 || result->n != 1 ||
			    !ouro_nat_to_u64(OURO_F(result, 0), &actual) || actual != expected)
				return fail("String sum at a guard page");
			result = ouro_apply(worker, ouro_nat((unsigned long)(count + 1U)));
			if (result->tag != 0 || result->n != 0)
				return fail("String sum accepted an extent into a guard page");
		}
	}
	return 0;
}

static int string_sum_u32_guarded_check(ouro_v *sum)
{
	unsigned char *pages;
	size_t page_size;
	int result;
#ifdef _WIN32
	SYSTEM_INFO info;
	GetSystemInfo(&info);
	page_size = info.dwPageSize;
	pages = VirtualAlloc(0, 2U * page_size, MEM_RESERVE, PAGE_NOACCESS);
	if (pages == 0)
		return fail("reserve String sum guard page");
	if (VirtualAlloc(pages, page_size, MEM_COMMIT, PAGE_READWRITE) == 0)
		result = fail("commit String sum data page");
	else
		result = string_sum_u32_boundary_cases(sum, pages + page_size);
	if (!VirtualFree(pages, 0, MEM_RELEASE))
		return fail("release String sum guard page");
#else
	long system_page_size = sysconf(_SC_PAGESIZE);
	if (system_page_size <= 0)
		return fail("read page size for String sum guard page");
	page_size = (size_t)system_page_size;
	pages = mmap(0, 2U * page_size, PROT_NONE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
	if (pages == MAP_FAILED)
		return fail("map String sum guard page");
	if (mprotect(pages, page_size, PROT_READ | PROT_WRITE) != 0)
		result = fail("protect String sum data page");
	else
		result = string_sum_u32_boundary_cases(sum, pages + page_size);
	if (munmap(pages, 2U * page_size) != 0)
		return fail("unmap String sum guard page");
#endif
	return result;
}

static int string_sum_u32_check(void)
{
	const unsigned char bytes[] = {
		90, 0, 0, 0, 0, 1, 0, 0, 0, 255, 255, 255, 255,
		120, 86, 52, 18, 0, 0, 0, 128, 90
	};
	const struct {
		uint64_t start;
		uint64_t count;
		int tag;
		uint32_t sum;
	} cases[] = {
		{ 0, 0, 1, 0 }, { 0, 1, 1, 0 }, { 0, 2, 1, 1 },
		{ 0, 3, 1, 0 }, { 0, 4, 1, UINT32_C(0x12345678) },
		{ 0, 5, 1, UINT32_C(0x92345678) }, { 8, 1, 1, UINT32_MAX },
		{ 16, 1, 1, UINT32_C(0x80000000) }, { 21, 0, 1, 0 },
		{ 1, 0, 1, 0 }, { 1, 1, 0, 0 }, { 20, 1, 0, 0 },
		{ 22, 0, 0, 0 }, { 0, 6, 0, 0 },
		{ UINT64_MAX, 0, 0, 0 }, { 0, UINT64_MAX / 4U + 1U, 0, 0 },
	};
	ouro_v *sum = ouro_io_prim_req("ouro.string.sum_u32_le");
	ouro_v *sources[] = { ouro_packed_suffix(ouro_packed(bytes, sizeof bytes), 1),
			      ouro_bytes(bytes + 1, sizeof bytes - 1U), 0 };
	ouro_v *chunks[] = { ouro_packed(bytes + 1, 14), ouro_packed(bytes + 15, sizeof bytes - 15U) };
	ouro_v *max = ouro_nat_u64(UINT64_MAX);
	ouro_v *too_large = ouro_ctor(1, 1, &max);
	ouro_v *result;
	uint64_t actual;
	size_t i;
	size_t j;
	unsigned long long before;
	unsigned long long result_bytes;
	ouro_v *count;
	ouro_v *large;
	unsigned char many[4096];

	sources[2] = ouro_ctor(OURO_TAG_CAT, 2, chunks);
	for (i = 0; i < sizeof sources / sizeof sources[0]; i++) {
		ouro_v *sum_source = ouro_apply(sum, sources[i]);
		for (j = 0; j < sizeof cases / sizeof cases[0]; j++) {
			result = ouro_apply(ouro_apply(sum_source, ouro_nat_u64(cases[j].start)),
					    ouro_nat_u64(cases[j].count));
			if (result->tag != cases[j].tag || result->n != cases[j].tag ||
			    (result->tag == 1 && (!ouro_nat_to_u64(OURO_F(result, 0), &actual) ||
						 actual != cases[j].sum)))
				return fail("checked little-endian String sum");
		}
		result = ouro_apply(ouro_apply(sum_source, too_large), ouro_nat(0));
		if (result->tag != 0 || result->n != 0)
			return fail("String sum accepted an unrepresentable start");
		result = ouro_apply(ouro_apply(sum_source, ouro_nat(0)), too_large);
		if (result->tag != 0 || result->n != 0)
			return fail("String sum accepted an unrepresentable count");
	}
	result = ouro_apply(ouro_apply(ouro_apply(sum, ouro_nat(0)), ouro_nat(0)), ouro_nat(0));
	if (result->tag != 0 || result->n != 0)
		return fail("String sum accepted a malformed source");
	result = ouro_apply(ouro_apply(ouro_apply(sum, sources[0]), ouro_nat(0)), ouro_str("1"));
	if (result->tag != 0 || result->n != 0)
		return fail("String sum accepted a malformed count");
	chunks[1] = ouro_nat(1);
	result = ouro_apply(ouro_apply(ouro_apply(sum, ouro_ctor(OURO_TAG_CAT, 2, chunks)), ouro_nat(0)),
			    ouro_nat(1));
	if (result->tag != 0 || result->n != 0)
		return fail("String sum accepted part of a malformed concat");
	result = ouro_apply(ouro_apply(ouro_apply(sum, ouro_str("ABCD")), ouro_nat(0)), ouro_nat(1));
	if (result->tag != 1 || result->n != 1 ||
	    !ouro_nat_to_u64(OURO_F(result, 0), &actual) || actual != UINT32_C(0x44434241))
		return fail("String sum of native text");
	if (!host_bytes_eq(sources[0], (const char *)bytes + 1, sizeof bytes - 1U))
		return fail("String sum changed the input bytes");

	memset(many, 255, sizeof many);
	large = ouro_apply(ouro_apply(sum, ouro_packed(many, sizeof many)), ouro_nat(0));
	count = ouro_nat(1);
	before = ouro_heap_total_alloc_bytes();
	result = ouro_apply(large, count);
	result_bytes = ouro_heap_total_alloc_bytes() - before;
	if (result->tag != 1 || result->n != 1 ||
	    !ouro_nat_to_u64(OURO_F(result, 0), &actual) || actual != UINT32_MAX)
		return fail("String sum of one maximum word");
	count = ouro_nat(sizeof many / 4U);
	before = ouro_heap_total_alloc_bytes();
	result = ouro_apply(large, count);
	if (result->tag != 1 || result->n != 1 ||
	    !ouro_nat_to_u64(OURO_F(result, 0), &actual) || actual != UINT32_MAX - sizeof many / 4U + 1U)
		return fail("String sum of repeated maximum words");
	if (ouro_heap_total_alloc_bytes() - before != result_bytes)
		return fail("String sum allocations increased with word count");
	return string_sum_u32_guarded_check(sum);
}

static ouro_v *slice_tail(ouro_env *env, ouro_v *tail)
{
	(void)env;
	return tail;
}

static ouro_v *slice_skip_head(ouro_env *env, ouro_v *head)
{
	(void)env;
	(void)head;
	return ouro_clos(slice_tail, 0);
}

static int packed_string_conversion_check(void)
{
	const unsigned char payload[] = { 33, 0, 255, 13, 10, 195, 169 };
	ouro_v *to_codes = ouro_io_prim_req("prim_string_to_char_codes");
	ouro_v *from_codes = ouro_io_prim_req("prim_string_of_char_codes");
	ouro_heap_context *temporary = ouro_heap_context_enter();
	ouro_v *source = ouro_packed(payload, sizeof payload);
	ouro_v *codes = ouro_apply(to_codes, source);
	ouro_v *text = ouro_apply(from_codes, codes);
	ouro_v *branches[2] = {ouro_ctor(0, 0, 0), ouro_clos(slice_skip_head, 0)};
	ouro_v *tail = ouro_case(codes, 2, branches);
	ouro_v *suffix = ouro_apply(from_codes, tail);
	ouro_v *view = string_slice(text, 1, sizeof payload);
	ouro_v *nested = string_slice(view, 1, sizeof payload - 2U);
	ouro_v *survivors[] = { suffix, nested };
	int reused = codes == source && text == source && suffix == tail &&
		string_slice(text, 0, sizeof payload) == source &&
		string_slice(text, 0, sizeof payload + 1U) == source;
	int shared = view->u.s == source->u.s + 1 && nested->u.s == source->u.s + 2;
	ouro_v *retained = ouro_heap_context_leave(temporary, ouro_ctor(0, 2, survivors));

	if (!reused || !host_bytes_eq(OURO_F(retained, 0), (const char *)payload + 1, sizeof payload - 1U))
		return fail("packed string conversion copied bytes or lost the retained suffix");
	nested = OURO_F(retained, 1);
	if (!shared || !host_bytes_eq(nested, (const char *)payload + 2, sizeof payload - 2U) ||
	    nested->u.s[sizeof payload - 2U] != 0)
		return fail("packed suffix slice copied bytes or lost the retained suffix");
	codes = ouro_apply(to_codes, ouro_str("ok"));
	if (!host_bytes_eq(codes, "ok", 2) || codes->tag != OURO_TAG_BYTES)
		return fail("text conversion did not produce packed codes");
	text = ouro_apply(from_codes, ouro_bytes(payload, sizeof payload));
	if (!host_bytes_eq(text, (const char *)payload, sizeof payload) || text->tag != OURO_TAG_BYTES)
		return fail("ordinary code list conversion changed bytes");
	return 0;
}

static int binary_string_operations_check(void)
{
	const unsigned char payload[] = { 77, 90, 0, 255, 66, 0 };
	const unsigned char needle[] = { 0, 255 };
	const unsigned char missing[] = { 0, 128 };
	const unsigned char overlapping[] = { 0, 255, 0, 255, 0, 255, 66 };
	ouro_v *text = ouro_packed(payload, sizeof payload);
	ouro_v *contains = ouro_io_prim_req("prim_string_contains");
	ouro_v *concat = ouro_io_prim_req("prim_string_concat");
	ouro_v *length = ouro_io_prim_req("prim_string_length");
	ouro_v *byte_at = ouro_io_prim_req("prim_string_byte_at");
	ouro_v *to_codes = ouro_io_prim_req("prim_string_to_char_codes");
	ouro_v *empty = ouro_str("");
	ouro_v *text_needle = ouro_str_copy_prefix((const char *)needle, sizeof needle);
	ouro_v *text_missing = ouro_str_copy_prefix((const char *)missing, sizeof missing);
	ouro_v *inputs[5];
	ouro_v *chunks[2];
	ouro_v *branches[2];
	ouro_v *tail;
	size_t i;
	ouro_v *result = ouro_apply(ouro_apply(contains, ouro_str("C:\\bin\\coil.exe")),
		ouro_packed(payload + 2, 1));
	if (result == 0 || result->tag != 1 || result->n != 0)
		return fail("string search confused NUL with an empty pattern");
	result = ouro_apply(ouro_apply(contains, text), ouro_packed(needle, sizeof needle));
	if (result == 0 || result->tag != 0 || result->n != 0)
		return fail("binary string search missed bytes after NUL");
	result = ouro_apply(ouro_apply(contains, text), ouro_packed(missing, sizeof missing));
	if (result == 0 || result->tag != 1 || result->n != 0)
		return fail("binary string search ignored bytes after NUL");
	result = ouro_apply(ouro_apply(contains, text), empty);
	if (result == 0 || result->tag != 0 || result->n != 0)
		return fail("empty string search pattern");
	result = ouro_apply(ouro_apply(contains,
		ouro_packed(overlapping, sizeof overlapping)), ouro_packed(overlapping + 3, 4));
	if (result == 0 || result->tag != 0 || result->n != 0)
		return fail("binary string search missed an overlapping match at the end");
	inputs[0] = text;
	inputs[1] = ouro_bytes(payload, sizeof payload);
	chunks[0] = ouro_packed(payload, 3);
	chunks[1] = ouro_bytes(payload + 3, sizeof payload - 3);
	inputs[2] = ouro_ctor(OURO_TAG_CAT, 2, chunks);
	inputs[3] = ouro_str_copy_prefix((const char *)payload, sizeof payload);
	chunks[0] = ouro_str_copy_prefix((const char *)payload, 4);
	chunks[1] = ouro_bytes(payload + 4, sizeof payload - 4);
	inputs[4] = ouro_ctor(OURO_TAG_CAT, 2, chunks);
	for (i = 0; i < sizeof inputs / sizeof inputs[0]; i++) {
		unsigned long number;
		ouro_v *search = ouro_apply(contains, inputs[i]);
		result = ouro_apply(search, text_needle);
		if (result == 0 || result->tag != 0 || result->n != 0)
			return fail("binary text needle did not match");
		result = ouro_apply(search, text_missing);
		if (result == 0 || result->tag != 1 || result->n != 0)
			return fail("binary text needle ignored bytes after NUL");
		result = ouro_apply(length, inputs[i]);
		if (!ouro_nat_to_ulong(result, &number) || number != sizeof payload)
			return fail("binary string length stopped at NUL");
		result = ouro_apply(ouro_apply(byte_at, inputs[i]), ouro_nat(3));
		if (!ouro_nat_to_ulong(result, &number) || number != 255UL)
			return fail("binary string byte lookup missed a byte after NUL");
		result = ouro_apply(ouro_apply(concat, inputs[i]), empty);
		if (!host_bytes_eq(result, (const char *)payload, sizeof payload))
			return fail("binary string concatenation lost bytes");
		result = ouro_apply(to_codes, inputs[i]);
		if (!host_bytes_eq(result, (const char *)payload, sizeof payload) || result->tag != OURO_TAG_BYTES)
			return fail("binary string conversion lost bytes");
		result = string_slice(inputs[i], 2, 3);
		if (!host_bytes_eq(result, (const char *)payload + 2, 3) || result->tag != OURO_TAG_BYTES)
			return fail("binary string slice dropped bytes");
	}
	result = string_slice(text, 2, 2);
	if (!host_bytes_eq(result, (const char *)payload + 2, 2) || result->u.s[2] != 0)
		return fail("interior string slice is not terminated");
	branches[0] = ouro_ctor(0, 0, 0);
	branches[1] = ouro_clos(slice_skip_head, 0);
	tail = ouro_case(text, 2, branches);
	if (!host_bytes_eq(string_slice(tail, 1, 3), (const char *)payload + 2, 3))
		return fail("slice of packed tail lost bytes");
	if (!host_bytes_eq(string_slice(ouro_str("hello"), 1, 3), "ell", 3))
		return fail("text string slice");
	result = string_slice(text, 3, 99);
	if (!host_bytes_eq(result, (const char *)payload + 3, 3))
		return fail("binary string slice did not clamp length");
	result = string_slice(text, sizeof payload, 1);
	if (!host_bytes_eq(result, "", 0))
		return fail("out-of-range string slice");
	result = string_slice(text, 2, 0);
	if (!host_bytes_eq(result, "", 0) || result->tag != OURO_TAG_BYTES)
		return fail("zero-length string slice");
	return 0;
}

static int string_search_matches(ouro_v *input, ouro_v *pattern, int expected)
{
	ouro_v *index = ouro_apply(ouro_apply(ouro_io_prim_req("prim_string_index"), input), pattern);
	ouro_v *contains = ouro_apply(ouro_apply(ouro_io_prim_req("prim_string_contains"), input), pattern);
	unsigned long offset;
	int present = expected >= 0;
	if (contains == 0 || contains->tag != !present || contains->n != 0 ||
	    index == 0 || index->tag != present || index->n != present)
		return 0;
	return !present || (ouro_nat_to_ulong(OURO_F(index, 0), &offset) &&
			    offset == (unsigned long)expected);
}

static size_t string_search_sample(unsigned int code, unsigned char *bytes)
{
	static const unsigned char alphabet[] = { 0, 'a', 255 };
	size_t length = 0;
	while (code != 0) {
		code--;
		bytes[length++] = alphabet[code % 3];
		code /= 3;
	}
	return length;
}

static int string_search_corpus(void)
{
	unsigned char bytes[4];
	unsigned char pattern[3];
	unsigned int i;
	unsigned int j;
	for (i = 0; i < 121; i++) {
		size_t size = string_search_sample(i, bytes);
		ouro_v *input = ouro_packed(bytes, (unsigned long)size);
		for (j = 0; j < 40; j++) {
			size_t width = string_search_sample(j, pattern);
			size_t offset;
			int expected = -1;
			for (offset = 0; offset + width <= size; offset++) {
				if (memcmp(bytes + offset, pattern, width) == 0) {
					expected = (int)offset;
					break;
				}
			}
			if (!string_search_matches(input, ouro_bytes(pattern, (unsigned long)width), expected)) {
				fprintf(stderr, "search input %u, pattern %u, expected index %d\n", i, j, expected);
				return fail("byte search corpus");
			}
		}
	}
	return 0;
}

static int string_text_search_check(void)
{
	const unsigned char payload[] = { '!', 'a', 'b', 0, 255 };
	const struct {
		const char *primitive;
		const char *pattern;
		int tag;
	} cases[] = {
		{ "prim_string_starts", "ab", 0 },
		{ "prim_string_starts", "abc", 1 },
		{ "prim_string_starts", "", 0 },
		{ "prim_string_ends", "", 0 },
	};
	ouro_v *inputs[5];
	ouro_v *chunks[2];
	ouro_v *branches[2];
	size_t i;
	size_t j;

	inputs[0] = ouro_str("ab");
	inputs[1] = ouro_packed(payload + 1, sizeof payload - 1U);
	inputs[2] = ouro_bytes(payload + 1, sizeof payload - 1U);
	chunks[0] = ouro_str("a");
	chunks[1] = ouro_packed(payload + 2, sizeof payload - 2U);
	inputs[3] = ouro_ctor(OURO_TAG_CAT, 2, chunks);
	branches[0] = ouro_ctor(0, 0, 0);
	branches[1] = ouro_clos(slice_skip_head, 0);
	inputs[4] = ouro_case(ouro_packed(payload, sizeof payload), 2, branches);

	for (i = 0; i < sizeof inputs / sizeof inputs[0]; i++) {
		ouro_v *suffix = ouro_apply(ouro_io_prim_req("prim_string_ends"), inputs[i]);
		ouro_v *prefix = ouro_apply(ouro_io_prim_req("prim_string_starts"), inputs[i]);
		for (j = 0; j < sizeof cases / sizeof cases[0]; j++) {
			ouro_v *result = ouro_apply(ouro_apply(ouro_io_prim_req(cases[j].primitive),
				inputs[i]), ouro_str(cases[j].pattern));
			if (result == 0 || result->tag != cases[j].tag || result->n != 0)
				return fail(cases[j].primitive);
		}
		if (!string_search_matches(inputs[i], ouro_str("b"), 1) ||
		    !string_search_matches(inputs[i], ouro_str(""), 0) ||
		    !string_search_matches(inputs[i], ouro_packed(payload + 4, 1), i == 0 ? -1 : 3) ||
		    !string_search_matches(inputs[i], ouro_packed(payload + 3, 2), i == 0 ? -1 : 2))
			return fail("string search changed byte offsets across representations");
		if (ouro_apply(suffix, ouro_str("b"))->tag != (i != 0) ||
		    ouro_apply(suffix, ouro_str("\xff"))->tag != (i == 0) ||
		    ouro_apply(suffix, ouro_packed(payload + 3, 2))->tag != (i == 0) ||
		    ouro_apply(prefix, ouro_packed(payload + 1, 3))->tag != (i == 0))
			return fail("string prefix or suffix lost an embedded NUL");
	}
	return string_search_corpus();
}

struct expected_string {
	const char *bytes;
	size_t length;
};

#define EXPECTED_STRING(literal) { "" literal "", sizeof(literal) - 1U }

static int string_segments_equal(ouro_v *list, const struct expected_string *items, size_t count)
{
	size_t i;
	for (i = 0; i < count; i++) {
		if (list == 0 || list->tag != 1 || list->n != 2 ||
		    !host_bytes_eq(OURO_F(list, 0), items[i].bytes, items[i].length) ||
		    OURO_F(list, 0)->tag != OURO_TAG_STR)
			return 0;
		list = OURO_F(list, 1);
	}
	return list != 0 && list->tag == 0 && list->n == 0;
}

static int string_segments_check(void)
{
	static const unsigned char text[] = "\nalpha\n\nbeta\r\n\0suffix\n";
	const struct expected_string prefix_lines[] = {
		EXPECTED_STRING(""), EXPECTED_STRING("alpha"), EXPECTED_STRING(""), EXPECTED_STRING("beta\r"),
		EXPECTED_STRING("")
	};
	const struct expected_string full_lines[] = {
		EXPECTED_STRING(""), EXPECTED_STRING("alpha"), EXPECTED_STRING(""), EXPECTED_STRING("beta\r"),
		EXPECTED_STRING("\0suffix"), EXPECTED_STRING("")
	};
	const struct expected_string words[] = {
		EXPECTED_STRING("alpha"), EXPECTED_STRING("beta"), EXPECTED_STRING("\0suffix")
	};
	const struct expected_string nul_fields[] = {
		EXPECTED_STRING("\nalpha\n\nbeta\r\n"), EXPECTED_STRING("suffix\n")
	};
	const struct expected_string full[] = { { (const char *)text, sizeof text - 1U } };
	const struct expected_string empty[] = { EXPECTED_STRING("") };
	char borrowed_text[] = "alpha\nbeta";
	ouro_v *chunks[] = { ouro_str("\nalpha\n\nbeta\r\n"), OURO_STR_LITERAL("\0suffix\n") };
	ouro_v *inputs[] = {
		ouro_str((const char *)text),
		ouro_packed(text, sizeof text - 1U),
		ouro_bytes(text, sizeof text - 1U),
		ouro_str_literal((const char *)text, sizeof text - 1U),
		ouro_ctor(OURO_TAG_CAT, 2, chunks)
	};
	ouro_v *max_nat = ouro_nat_u64(UINT64_MAX);
	ouro_v *huge_sep = ouro_ctor(1, 1, &max_nat);
	ouro_v *borrowed_split;
	size_t i;
	for (i = 0; i < sizeof inputs / sizeof inputs[0]; i++) {
		ouro_v *split = ouro_apply(ouro_io_prim_req("prim_string_split"), inputs[i]);
		const struct expected_string *whole = i == 0 ? nul_fields : full;
		size_t line_count = i == 0 ? sizeof prefix_lines / sizeof prefix_lines[0] :
			sizeof full_lines / sizeof full_lines[0];
		if (!string_segments_equal(ouro_apply(split, ouro_nat('\n')),
		    i == 0 ? prefix_lines : full_lines, line_count))
			return fail("string split changed empty fields or bytes after NUL");
		if (!string_segments_equal(ouro_apply(split, ouro_nat(0)), nul_fields, i == 0 ? 1U : 2U))
			return fail("string split at a NUL separator");
		if (!string_segments_equal(ouro_apply(split, ouro_nat(256)), whole, 1) ||
		    !string_segments_equal(ouro_apply(split, huge_sep), whole, 1))
			return fail("string split changed an absent separator");
		if (!string_segments_equal(ouro_apply(ouro_io_prim_req("prim_string_tokens"),
		    inputs[i]), words, i == 0 ? 2U : 3U))
			return fail("string tokens changed whitespace or bytes after NUL");
	}
	if (!string_segments_equal(ouro_apply(ouro_apply(ouro_io_prim_req("prim_string_split"), ouro_str("")),
	    ouro_nat(0)), empty, 1) ||
	    !string_segments_equal(ouro_apply(ouro_io_prim_req("prim_string_tokens"), ouro_str("")), empty, 0))
		return fail("empty string returned the wrong number of segments");
	if (!host_bytes_eq(inputs[1], (const char *)text, sizeof text - 1U))
		return fail("string segmentation changed the packed input");
	borrowed_split = ouro_apply(ouro_apply(ouro_io_prim_req("prim_string_split"),
		ouro_str(borrowed_text)), ouro_nat('\n'));
	borrowed_text[0] = 'z';
	if (!string_segments_equal(borrowed_split, words, 2))
		return fail("string split did not own its result bytes");
	return 0;
}

static int string_replace_check(void)
{
	const unsigned char text[] = { 'a', 'a', 'a', 'a', 'b', 0, 'a' };
	const unsigned char pattern[] = { 'a', 'a', 0, 'b' };
	const unsigned char replacement[] = { 'x', 0, 'y' };
	const struct {
		ouro_v *pattern;
		ouro_v *replacement;
		struct expected_string prefix;
		struct expected_string full;
	} cases[] = {
		{ ouro_str("aa"), ouro_str("XYZ"), EXPECTED_STRING("XYZXYZb"), EXPECTED_STRING("XYZXYZb\0a") },
		{ ouro_str("aaa"), ouro_str("x"), EXPECTED_STRING("xab"), EXPECTED_STRING("xab\0a") },
		{ ouro_str("aa"), ouro_str(""), EXPECTED_STRING("b"), EXPECTED_STRING("b\0a") },
		{ ouro_str("z"), ouro_str("x"), EXPECTED_STRING("aaaab"), EXPECTED_STRING("aaaab\0a") },
		{ ouro_str(""), ouro_str("x"), EXPECTED_STRING("aaaab"), EXPECTED_STRING("aaaab\0a") },
		{ ouro_packed(pattern, sizeof pattern), ouro_bytes(replacement, sizeof replacement),
		  EXPECTED_STRING("aaaab"), EXPECTED_STRING("aaaab\0a") },
		{ OURO_STR_LITERAL("b\0a"), ouro_bytes(replacement, sizeof replacement),
		  EXPECTED_STRING("aaaab"), EXPECTED_STRING("aaaax\0y") },
		{ OURO_STR_LITERAL("\0"), OURO_STR_LITERAL("\xff"),
		  EXPECTED_STRING("aaaab"), EXPECTED_STRING("aaaab\xff" "a") }
	};
	ouro_v *chunks[] = { ouro_str("aaaab"), OURO_STR_LITERAL("\0a") };
	ouro_v *inputs[] = {
		ouro_str("aaaab"),
		ouro_packed(text, sizeof text),
		ouro_bytes(text, sizeof text),
		OURO_STR_LITERAL("aaaab\0a"),
		ouro_ctor(OURO_TAG_CAT, 2, chunks)
	};
	size_t i;
	size_t j;
	for (i = 0; i < sizeof inputs / sizeof inputs[0]; i++) {
		for (j = 0; j < sizeof cases / sizeof cases[0]; j++) {
			ouro_v *replace = ouro_apply(ouro_io_prim_req("prim_string_replace"), inputs[i]);
			ouro_v *result = ouro_apply(ouro_apply(replace, cases[j].pattern), cases[j].replacement);
			const struct expected_string *expected = i == 0 ? &cases[j].prefix : &cases[j].full;
			if (!host_bytes_eq(result, expected->bytes, expected->length) ||
			    result->tag != OURO_TAG_STR)
				return fail("text replacement changed bytes or representation");
		}
	}
	if (!host_bytes_eq(inputs[1], (const char *)text, sizeof text))
		return fail("text replacement changed the packed input");
	return 0;
}

#undef EXPECTED_STRING

static int private_temp_check(void)
{
	ouro_v *unit = ouro_ctor(0, 0, 0);
	ouro_v *a = ouro_io_prim("prim_fs_temp_file_in");
	ouro_v *b = ouro_io_prim("prim_fs_temp_file_in");
	struct stat st;
	a = ouro_apply(a, ouro_str("_build/c"));
	a = ouro_apply(a, unit);
	b = ouro_apply(b, ouro_str("_build/c"));
	b = ouro_apply(b, unit);
	if (a == 0 || b == 0 || a->tag != OURO_TAG_STR || b->tag != OURO_TAG_STR ||
	    a->u.s == 0 || b->u.s == 0 || a->u.s[0] == 0 || b->u.s[0] == 0)
		return fail("private temp creation");
	if (strcmp(a->u.s, b->u.s) == 0)
		return fail("private temp collision");
	if (stat(a->u.s, &st) != 0 || stat(b->u.s, &st) != 0)
		return fail("private temp missing");
#ifndef _WIN32
	if ((st.st_mode & 077) != 0)
		return fail("private temp permissions");
#endif
	remove(a->u.s);
	remove(b->u.s);
	return 0;
}

static int rename_result_status(ouro_v *action)
{
	ouro_v *result = ouro_apply(action, ouro_ctor(0, 0, 0));
	if (result == 0 || result->tag != OURO_TAG_NAT || result->n < 0)
		return -1;
	return result->n;
}

static ouro_v *rename_action(ouro_v *source, ouro_v *target)
{
	ouro_v *action = ouro_apply(ouro_io_prim_req("prim_fs_rename"), source);
	return ouro_apply(action, target);
}

static ouro_v *replace_action(ouro_v *source, ouro_v *stage, ouro_v *backup)
{
	ouro_v *action = ouro_apply(ouro_io_prim_req("prim_fs_replace_file"), source);
	action = ouro_apply(action, stage);
	return ouro_apply(action, backup);
}

static int file_replace_check(void)
{
	char source[256], stage[256], backup[256];
	ouro_v *action;
	struct stat info;
	const char *error = NULL;
	int status;
	snprintf(source, sizeof source, "_build/c/io_replace_%d.src", ouro_test_getpid());
	snprintf(stage, sizeof stage, "_build/c/io_replace_%d.stage", ouro_test_getpid());
	snprintf(backup, sizeof backup, "_build/c/io_replace_%d.backup", ouro_test_getpid());
	if (!write_text(source, "original\n") || !write_text(stage, "candidate\n") || !write_text(backup, "")) {
		error = "replace setup";
		goto done;
	}
	status = rename_result_status(replace_action(ouro_str(source), ouro_str(source), ouro_str(backup)));
	if (status <= 0 || !file_text_eq(source, "original\n") || !file_text_eq(stage, "candidate\n")) {
		error = "replace accepted alias or modified original";
		goto done;
	}
	if (!write_text(backup, "reserved elsewhere\n")) {
		error = "replace occupied backup setup";
		goto done;
	}
	status = rename_result_status(replace_action(ouro_str(source), ouro_str(stage), ouro_str(backup)));
	if (status <= 0 || !file_text_eq(source, "original\n") || !file_text_eq(backup, "reserved elsewhere\n")) {
		error = "replace accepted occupied recovery file";
		goto done;
	}
	if (!write_text(backup, "")) {
		error = "replace reserve empty backup";
		goto done;
	}
	action = replace_action(ouro_str(source), ouro_str(stage), ouro_str(backup));
	if (!file_text_eq(source, "original\n") || !file_text_eq(stage, "candidate\n")) {
		error = "replace action was not deferred";
		goto done;
	}
	if (rename_result_status(action) != 0 || !file_text_eq(source, "candidate\n") ||
	    !file_text_eq(backup, "original\n") || stat(stage, &info) == 0) {
		error = "replace publication/recovery contents";
		goto done;
	}
	if (rename_result_status(action) <= 0 || !file_text_eq(source, "candidate\n") ||
	    !file_text_eq(backup, "original\n"))
		error = "replace reused action changed files or returned success";
done:
	if (remove(source) != 0 && errno != ENOENT && error == NULL)
		error = "replace source cleanup";
	if (remove(stage) != 0 && errno != ENOENT && error == NULL)
		error = "replace stage cleanup";
	if (remove(backup) != 0 && errno != ENOENT && error == NULL)
		error = "replace backup cleanup";
	return error == NULL ? 0 : fail(error);
}

static int file_rename_check(void)
{
	char source[256];
	char target[256];
	char directory[256];
	char malformed[260];
	ouro_v *action;
	ouro_v *chunks[2];
	struct stat info;
	const char *error = 0;
	int status;
	int missing_status;
#ifdef _WIN32
	HANDLE lock;
	char unicode_path[256];
	wchar_t wide_path[256];
	missing_status = ERROR_FILE_NOT_FOUND;
#else
	missing_status = ENOENT;
#endif
	snprintf(source, sizeof source, "_build/c/io_rename_%d.src", ouro_test_getpid());
	snprintf(target, sizeof target, "_build/c/io_rename_%d.dst", ouro_test_getpid());
	snprintf(directory, sizeof directory, "_build/c/io_rename_%d.dir", ouro_test_getpid());
#ifdef _WIN32
	snprintf(unicode_path, sizeof unicode_path, "_build/c/io_rename_%d_\xD0\x96.dst", ouro_test_getpid());
	swprintf(wide_path, sizeof wide_path / sizeof wide_path[0], L"_build/c/io_rename_%d_\x0416.dst", ouro_test_getpid());
	if (_mkdir(directory) != 0)
#else
	if (mkdir(directory, 0700) != 0)
#endif
		return fail("rename directory setup");
	if (!write_text(source, "new\n") || !write_text(target, "old\n")) {
		error = "rename file setup";
		goto done;
	}
	action = rename_action(ouro_str(source),
		ouro_packed((const unsigned char *)target, (unsigned long)strlen(target)));
	if (!file_text_eq(source, "new\n") || !file_text_eq(target, "old\n")) {
		error = "rename ran before action execution";
		goto done;
	}
	if (rename_result_status(action) != 0 || stat(source, &info) == 0 ||
	    !file_text_eq(target, "new\n")) {
		error = "rename existing replacement";
		goto done;
	}
	if (rename_result_status(action) != missing_status || !file_text_eq(target, "new\n")) {
		error = "reused rename did not report missing source or changed destination";
		goto done;
	}
	if (!write_text(source, "staging\n")) {
		error = "rename staging setup";
		goto done;
	}
	status = rename_result_status(rename_action(ouro_str(source), ouro_str(directory)));
	if (status <= 0 || !file_text_eq(source, "staging\n") ||
	    stat(directory, &info) != 0 || !S_ISDIR(info.st_mode)) {
		error = "rename directory refusal did not preserve staging and directory";
		goto done;
	}
#ifdef _WIN32
	lock = CreateFileA(target, GENERIC_READ, FILE_SHARE_READ, NULL, OPEN_EXISTING,
		FILE_ATTRIBUTE_NORMAL, NULL);
	if (lock == INVALID_HANDLE_VALUE) {
		error = "rename locked output setup";
		goto done;
	}
	status = rename_result_status(action);
	if (!CloseHandle(lock)) {
		error = "rename locked output cleanup";
		goto done;
	}
	if (status <= 0 || !file_text_eq(source, "staging\n") || !file_text_eq(target, "new\n")) {
		error = "rename locked output did not preserve both files";
		goto done;
	}
#endif
	memcpy(malformed, source, strlen(source) + 1U);
	memcpy(malformed + strlen(source) + 1U, "bad", 3);
	status = rename_result_status(rename_action(
		ouro_packed((const unsigned char *)malformed, (unsigned long)strlen(source) + 4UL),
		ouro_str(target)));
	if (status <= 0 || !file_text_eq(source, "staging\n") || !file_text_eq(target, "new\n")) {
		error = "rename accepted embedded source NUL";
		goto done;
	}
	chunks[0] = ouro_str(target);
	chunks[1] = ouro_packed((const unsigned char *)"\0bad", 4);
	status = rename_result_status(rename_action(ouro_str(source), ouro_ctor(OURO_TAG_CAT, 2, chunks)));
	if (status <= 0 || !file_text_eq(source, "staging\n") || !file_text_eq(target, "new\n")) {
		error = "rename accepted embedded target NUL in concat";
		goto done;
	}
	if (rename_result_status(rename_action(ouro_str(""), ouro_str(target))) <= 0 ||
	    rename_result_status(rename_action(ouro_str(source), ouro_str(""))) <= 0 ||
	    !file_text_eq(source, "staging\n") || !file_text_eq(target, "new\n")) {
		error = "rename accepted empty path";
		goto done;
	}
#ifdef _WIN32
	status = rename_result_status(rename_action(ouro_str(source), ouro_str("\xC0\xAF")));
	if (status != ERROR_NO_UNICODE_TRANSLATION || !file_text_eq(source, "staging\n")) {
		error = "rename accepted malformed UTF-8";
		goto done;
	}
	status = rename_result_status(rename_action(ouro_str(source), ouro_str(unicode_path)));
	if (status != 0 || GetFileAttributesW(wide_path) == INVALID_FILE_ATTRIBUTES ||
	    rename_result_status(rename_action(ouro_str(unicode_path), ouro_str(source))) != 0 ||
	    !file_text_eq(source, "staging\n")) {
		error = "rename Unicode path roundtrip";
		goto done;
	}
#endif
	chunks[0] = ouro_str("_build/c/");
	chunks[1] = ouro_str(target + sizeof "_build/c/" - 1U);
	status = rename_result_status(rename_action(
		ouro_bytes((const unsigned char *)source, (unsigned long)strlen(source)),
		ouro_ctor(OURO_TAG_CAT, 2, chunks)));
	if (status != 0 || !file_text_eq(target, "staging\n") || stat(source, &info) == 0)
		error = "rename byte-list source and concat target";
done:
#ifdef _WIN32
	if (!DeleteFileW(wide_path) && GetLastError() != ERROR_FILE_NOT_FOUND && error == 0)
		error = "rename Unicode path cleanup";
#endif
	if (remove(source) != 0 && errno != ENOENT && error == 0)
		error = "rename source cleanup";
	if (remove(target) != 0 && errno != ENOENT && error == 0)
		error = "rename target cleanup";
#ifdef _WIN32
	if (_rmdir(directory) != 0 && error == 0)
#else
	if (rmdir(directory) != 0 && error == 0)
#endif
		error = "rename directory cleanup";
	return error == 0 ? 0 : fail(error);
}

static int private_process_capture_check(void)
{
	char old_out[4096];
	char old_err[4096];
	const char *tmp = test_temp_dir();
	ouro_v *run;
	ouro_v *result;
	int written_out = snprintf(old_out, sizeof old_out,
		"%s/ouro_exec_%ld_0.out", tmp, (long)ouro_test_getpid());
	int written_err = snprintf(old_err, sizeof old_err,
		"%s/ouro_exec_%ld_0.err", tmp, (long)ouro_test_getpid());
	if (written_out < 0 || written_err < 0 ||
	    (size_t)written_out >= sizeof old_out ||
	    (size_t)written_err >= sizeof old_err)
		return fail("predictable capture path setup");
	if (!write_text(old_out, "out-sentinel\n") ||
	    !write_text(old_err, "err-sentinel\n"))
		return fail("predictable capture sentinel setup");
	run = ouro_io_prim("prim_proc_exec");
	run = ouro_apply(run, ouro_str("printf"));
	run = ouro_apply(run, string_list_one("proc-secure"));
	result = ouro_apply(run, ouro_ctor(0, 0, 0));
	if (result == 0 || result->tag != 0 || result->n != 3 ||
	    OURO_F(result, 1) == 0 || OURO_F(result, 1)->tag != OURO_TAG_STR ||
	    OURO_F(result, 1)->u.s == 0 || strcmp(OURO_F(result, 1)->u.s, "proc-secure") != 0) {
		remove(old_out);
		remove(old_err);
		return fail("private process capture result");
	}
	if (!file_text_eq(old_out, "out-sentinel\n") ||
	    !file_text_eq(old_err, "err-sentinel\n")) {
		remove(old_out);
		remove(old_err);
		return fail("predictable process capture path touched");
	}
	remove(old_out);
	remove(old_err);
	return 0;
}

static int process_capture_pair_check(const char *executable)
{
	ouro_v *capture = ouro_io_prim("ouro.process.capture");
	ouro_v *action;
	ouro_v *result;
	ouro_v *streams;
	int iteration;
	if (capture == 0)
		return fail("missing checked process capture primitive");
	action = ouro_apply(capture, ouro_str(executable));
	action = ouro_apply(action, string_list_one("--capture-child"));
	for (iteration = 0; iteration < 2; iteration++) {
		result = ouro_apply(action, ouro_ctor(0, 0, 0));
		if (result == 0 || result->tag != 0 || result->n != 2 ||
		    OURO_F(result, 0) == 0 || OURO_F(result, 0)->tag != OURO_TAG_NAT ||
		    OURO_F(result, 0)->n != 7) {
			if (result != 0 && result->n == 2 && OURO_F(result, 0) != 0)
				fprintf(stderr, "capture status: tag=%d n=%d\n",
					OURO_F(result, 0)->tag, OURO_F(result, 0)->n);
			if (result != 0 && result->n == 2 && OURO_F(result, 1) != 0) {
				streams = OURO_F(result, 1);
				if (streams->n == 2 && OURO_F(streams, 1) != 0 &&
				    OURO_F(streams, 1)->tag == OURO_TAG_STR)
					fprintf(stderr, "capture stderr: %s\n", OURO_F(streams, 1)->u.s);
			}
			return fail("checked process capture status pair");
		}
		streams = OURO_F(result, 1);
		if (streams == 0 || streams->tag != 0 || streams->n != 2 ||
		    !host_bytes_eq(OURO_F(streams, 0), "capture-out", 11) ||
		    !host_bytes_eq(OURO_F(streams, 1), "capture-err", 11))
			return fail("checked process capture stream pair");
	}
	action = ouro_apply(capture, ouro_str(""));
	action = ouro_apply(action, ouro_ctor(0, 0, 0));
	result = ouro_apply(action, ouro_ctor(0, 0, 0));
	if (result == 0 || result->tag != 0 || result->n != 2 ||
	    OURO_F(result, 0) == 0 || OURO_F(result, 0)->tag != OURO_TAG_NAT ||
	    OURO_F(result, 0)->n != 127)
		return fail("checked process capture launch failure");
	streams = OURO_F(result, 1);
	if (streams == 0 || streams->tag != 0 || streams->n != 2 ||
	    !host_bytes_eq(OURO_F(streams, 0), "", 0) ||
	    !host_bytes_eq(OURO_F(streams, 1), "", 0))
		return fail("checked process capture failed-launch streams");
	return 0;
}

static int process_arguments_check(void)
{
	const char *names[2] = {"prim_proc_exec", "ouro.process.capture"};
	const char *words[4] = {"%s|%s|%s", "", "arg with spaces", "$()'\";|"};
	const char *expected = "|arg with spaces|$()'\";|";
	ouro_v *arguments = ouro_ctor(0, 0, 0);
	int index;
	for (index = 3; index >= 0; index--) {
		ouro_v *parts[2] = {string_list_one(words[index]), arguments};
		arguments = ouro_ctor(OURO_TAG_CAT, 2, parts);
	}
	/* Empty chunks and nesting beyond the string flattener's fixed stack
	   must neither truncate nor reorder a process argument list. */
	for (index = 0; index < 160; index++) {
		ouro_v *parts[2] = {arguments, ouro_ctor(0, 0, 0)};
		arguments = ouro_ctor(OURO_TAG_CAT, 2, parts);
	}
	for (index = 0; index < 2; index++) {
		ouro_v *action = ouro_apply(ouro_io_prim(names[index]), ouro_str("printf"));
		ouro_v *result;
		ouro_v *out;
		ouro_v *err;
		action = ouro_apply(action, arguments);
		result = ouro_apply(action, ouro_ctor(0, 0, 0));
		if (result == 0 || result->tag != 0 || result->n != (index == 0 ? 3 : 2) ||
		    OURO_F(result, 0)->tag != OURO_TAG_NAT || OURO_F(result, 0)->n != 0)
			return fail("concatenated process argument status");
		out = index == 0 ? OURO_F(result, 1) : OURO_F(OURO_F(result, 1), 0);
		err = index == 0 ? OURO_F(result, 2) : OURO_F(OURO_F(result, 1), 1);
		if (!host_bytes_eq(out, expected, strlen(expected)) || !host_bytes_eq(err, "", 0))
			return fail("concatenated process argument streams");
		{
			ouro_v *many = ouro_ctor(0, 0, 0);
			ouro_v *parts[2];
			char repeated[65];
			int word;
			for (word = 0; word < 64; word++) {
				parts[0] = ouro_str("x");
				parts[1] = many;
				many = ouro_ctor(1, 2, parts);
				repeated[word] = 'x';
			}
			repeated[64] = 0;
			parts[0] = string_list_one("%s");
			parts[1] = many;
			action = ouro_apply(ouro_io_prim(names[index]), ouro_str("printf"));
			action = ouro_apply(action, ouro_ctor(OURO_TAG_CAT, 2, parts));
			result = ouro_apply(action, ouro_ctor(0, 0, 0));
			out = index == 0 ? OURO_F(result, 1) : OURO_F(OURO_F(result, 1), 0);
			if (OURO_F(result, 0)->tag != OURO_TAG_NAT || OURO_F(result, 0)->n != 0 ||
			    !host_bytes_eq(out, repeated, 64))
				return fail("process argument vector growth");
		}
		/* A malformed tail must reject the whole launch, even after a valid
		   printf operand that would otherwise produce output. */
		{
			ouro_v *parts[2] = {string_list_one("must-not-run"), ouro_ctor(3, 0, 0)};
			action = ouro_apply(ouro_io_prim(names[index]), ouro_str("printf"));
			action = ouro_apply(action, ouro_ctor(OURO_TAG_CAT, 2, parts));
			result = ouro_apply(action, ouro_ctor(0, 0, 0));
			if (OURO_F(result, 0)->tag != OURO_TAG_NAT || OURO_F(result, 0)->n != 127)
				return fail("malformed process arguments launched a child");
		}
	}
	return 0;
}

static int process_inherit_unavailable_check(void)
{
	ouro_v *run = ouro_io_prim("ouro.process.inherit");
	ouro_v *partial;
	ouro_v *action;
	int iteration;
	if (run == 0 || run->tag != OURO_TAG_CLOS)
		return fail("missing checked inherited process primitive");
	partial = ouro_apply(run, ouro_str("no-child-may-be-launched"));
	if (partial == 0 || partial->tag != OURO_TAG_CLOS)
		return fail("inherited process partial application is not deferred");
	action = ouro_apply(partial, ouro_ctor(0, 0, 0));
	if (action == 0 || action->tag != OURO_TAG_CLOS)
		return fail("inherited process is not a stored Runtime action");
	for (iteration = 0; iteration < 2; iteration++) {
		ouro_v *result = ouro_apply(action, ouro_ctor(0, 0, 0));
		if (result == 0 || result->tag != 0 || result->n != 2 ||
		    OURO_F(result, 0) == 0 || OURO_F(result, 0)->tag != OURO_TAG_NAT ||
		    OURO_F(result, 0)->n != 120 || OURO_F(result, 1) == 0 ||
		    OURO_F(result, 1)->tag != OURO_TAG_NAT || OURO_F(result, 1)->n != 0)
			return fail("inherited process host unavailability must be OS error 120");
	}
	return 0;
}

static ouro_v *bounded_pair2(ouro_v *a, ouro_v *b)
{
	ouro_v *fields[2];
	fields[0] = a;
	fields[1] = b;
	return ouro_ctor(0, 2, fields);
}

static ouro_v *bounded_request(ouro_v *stdin_v, unsigned long timeout_ms,
	unsigned long memory_mb, unsigned long cpu,
	unsigned long long out_cap, unsigned long long err_cap)
{
	return bounded_pair2(stdin_v,
		bounded_pair2(ouro_nat(timeout_ms),
		bounded_pair2(ouro_nat(memory_mb),
		bounded_pair2(ouro_nat(cpu),
		bounded_pair2(ouro_nat_u64(out_cap), ouro_nat_u64(err_cap))))));
}

static int bounded_nat_eq(ouro_v *v, unsigned long long want)
{
	unsigned long got = 0;
	if (v == 0)
		return 0;
	if (want <= (unsigned long)INT_MAX && v->tag == OURO_TAG_NAT)
		return v->n == (int)want;
	if (!ouro_nat_to_ulong(v, &got))
		return 0;
	return (unsigned long long)got == want;
}

/* Unpack kind/detail/peak/stdout/stderr; 1 on well-formed reply. */
static int bounded_unpack(ouro_v *result, ouro_v **kind, ouro_v **detail,
	ouro_v **peak, ouro_v **out, ouro_v **err)
{
	ouro_v *r1;
	ouro_v *r2;
	ouro_v *streams;
	if (result == 0 || result->tag != 0 || result->n != 2)
		return 0;
	*kind = OURO_F(result, 0);
	r1 = OURO_F(result, 1);
	if (r1 == 0 || r1->tag != 0 || r1->n != 2)
		return 0;
	*detail = OURO_F(r1, 0);
	r2 = OURO_F(r1, 1);
	if (r2 == 0 || r2->tag != 0 || r2->n != 2)
		return 0;
	*peak = OURO_F(r2, 0);
	streams = OURO_F(r2, 1);
	if (streams == 0 || streams->tag != 0 || streams->n != 2)
		return 0;
	*out = OURO_F(streams, 0);
	*err = OURO_F(streams, 1);
	return 1;
}

static ouro_v *bounded_action(const char *executable, const char *mode, ouro_v *request)
{
	ouro_v *run = ouro_io_prim("ouro.process.capture_bounded");
	ouro_v *partial;
	if (run == 0 || run->tag != OURO_TAG_CLOS)
		return 0;
	partial = ouro_apply(run, ouro_str(executable));
	if (partial == 0 || partial->tag != OURO_TAG_CLOS)
		return 0;
	partial = ouro_apply(partial, mode != 0 ? string_list_one(mode) : ouro_ctor(0, 0, 0));
	if (partial == 0 || partial->tag != OURO_TAG_CLOS)
		return 0;
	return ouro_apply(partial, request);
}

static int process_bounded_check(const char *executable)
{
	ouro_v *kind;
	ouro_v *detail;
	ouro_v *peak;
	ouro_v *out;
	ouro_v *err;
	ouro_v *action;
	ouro_v *result;
#ifdef _WIN32
	int iteration;
	static const char binary[] = "A\0\377\200\n\rZ";
	/* Deferred construction launches nothing, twice reusable. */
	action = bounded_action("no-child-may-be-launched", 0,
		bounded_request(ouro_str(""), 5000, 64, 1, 0, 0));
	if (action == 0 || action->tag != OURO_TAG_CLOS)
		return fail("bounded capture is not a stored Runtime action");
	/* Basic completion with exact binary streams and nonzero exit. */
	action = bounded_action(executable, "--capture-child",
		bounded_request(ouro_str(""), 10000, 64, 1, 64, 64));
	if (action == 0)
		return fail("bounded capture basic action");
	for (iteration = 0; iteration < 2; iteration++) {
		unsigned long peak_bytes = 0;
		result = ouro_apply(action, ouro_ctor(0, 0, 0));
		if (!bounded_unpack(result, &kind, &detail, &peak, &out, &err) ||
		    !bounded_nat_eq(kind, 0) || !bounded_nat_eq(detail, 7) ||
		    !host_bytes_eq(out, "capture-out", 11) ||
		    !host_bytes_eq(err, "capture-err", 11) ||
		    !ouro_nat_to_ulong(peak, &peak_bytes) || peak_bytes == 0)
			return fail("bounded capture basic completion");
	}
	/* Tail slashes must survive bounded argv quoting and action reuse. */
	{
		static const char single[] = "C:\\p10\\trail\\\0tail\0";
		static const char doubled[] = "ends\\\\\0\0tail\0";
		static const char quoted_tail[] = { ' ', '\\', '\\', '"', '\\', 0 };
		char long_word[300];
		char long_expected[sizeof long_word + sizeof "tail"];
		const struct {
			const char *name;
			const char *words[4];
			size_t count;
			const char *expected;
			size_t bytes;
			int concat_depth;
		} cases[] = {
			{"bounded capture argv trailing single slash",
			 {"--host-arguments", "C:\\p10\\trail\\", "tail", 0},
			 3, single, sizeof single - 1U, 0},
			{"bounded capture argv trailing double slash",
			 {"--host-arguments", "ends\\\\", "", "tail"},
			 4, doubled, sizeof doubled - 1U, 0},
			{"bounded capture argv growth with escaped quote and trailing slash",
			 {"--host-arguments", long_word, "tail", 0},
			 3, long_expected, sizeof long_expected, 70},
		};
		size_t row;
		memset(long_word, 'x', sizeof long_word);
		memcpy(long_word + sizeof long_word - sizeof quoted_tail, quoted_tail, sizeof quoted_tail);
		memcpy(long_expected, long_word, sizeof long_word);
		memcpy(long_expected + sizeof long_word, "tail", sizeof "tail");
		for (row = 0; row < sizeof cases / sizeof cases[0]; row++) {
			ouro_v *arguments = ouro_ctor(0, 0, 0);
			size_t word;
			int depth;
			for (word = cases[row].count; word > 0; word--) {
				const char *argument = cases[row].words[word - 1U];
				ouro_v *value;
				ouro_v *fields[2];

				if (argument == long_word) {
					size_t prefix = sizeof long_word - sizeof quoted_tail;
					ouro_v *pieces[2] = {
						ouro_packed((const unsigned char *)long_word, (unsigned long)prefix),
						ouro_bytes((const unsigned char *)quoted_tail, sizeof quoted_tail - 1U)
					};
					value = ouro_ctor(OURO_TAG_CAT, 2, pieces);
				} else {
					value = ouro_str(argument);
				}
				fields[0] = value;
				fields[1] = arguments;
				arguments = ouro_ctor(1, 2, fields);
			}
			for (depth = 0; depth < cases[row].concat_depth; depth++)
				arguments = ouro_ctor(OURO_TAG_CAT, 2,
					(ouro_v *[]){arguments, ouro_ctor(0, 0, 0)});
			action = ouro_io_prim("ouro.process.capture_bounded");
			if (action == 0 || action->tag != OURO_TAG_CLOS)
				return fail("bounded capture argv primitive");
			action = ouro_apply(action, ouro_str(executable));
			if (action == 0 || action->tag != OURO_TAG_CLOS)
				return fail("bounded capture argv executable");
			action = ouro_apply(action, arguments);
			if (action == 0 || action->tag != OURO_TAG_CLOS)
				return fail("bounded capture argv partial");
			action = ouro_apply(action,
				bounded_request(ouro_str(""), 10000, 64, 1,
					cases[row].bytes > 64 ? cases[row].bytes : 64, 0));
			if (action == 0 || action->tag != OURO_TAG_CLOS)
				return fail("bounded capture argv stored action");
			for (iteration = 0; iteration < 2; iteration++) {
				unsigned long peak_bytes = 0;
				result = ouro_apply(action, ouro_ctor(0, 0, 0));
				if (!bounded_unpack(result, &kind, &detail, &peak, &out, &err))
					return fail("bounded capture argv reply shape");
				if (!bounded_nat_eq(kind, 0) || !bounded_nat_eq(detail, 0))
					return fail("bounded capture argv child outcome");
				if (!ouro_nat_to_ulong(peak, &peak_bytes) || peak_bytes == 0)
					return fail("bounded capture argv child peak");
				if (!host_bytes_eq(err, "", 0))
					return fail("bounded capture argv child stderr");
				if (!host_bytes_eq(out, cases[row].expected, cases[row].bytes)) {
					if (out != 0 && (out->tag == OURO_TAG_STR || out->tag == OURO_TAG_BYTES) &&
					    out->u.s != 0 &&
					    out->n >= 0 && out->n <= 64) {
						size_t byte;
						fprintf(stderr, "OURO_IO_SELFTEST: ARGV_HEX row=%lu attempt=%d ",
							(unsigned long)row, iteration);
						for (byte = 0; byte < (size_t)out->n; byte++)
							fprintf(stderr, "%02x", (unsigned int)(unsigned char)out->u.s[byte]);
						fputc('\n', stderr);
					}
					return fail(cases[row].name);
				}
			}
		}
	}
	{
		static const unsigned char with_nul[] = {'a', 0, 'b'};
		ouro_v *arguments[] = {
			ouro_ctor(1, 2, (ouro_v *[]){ouro_packed(with_nul, sizeof with_nul), ouro_ctor(0, 0, 0)}),
			ouro_ctor(1, 2, (ouro_v *[]){OURO_STR_LITERAL("--bounded-child73\0ignored"), ouro_ctor(0, 0, 0)}),
			ouro_ctor(OURO_TAG_CAT, 2, (ouro_v *[]){string_list_one("--host-arguments"), ouro_ctor(77, 0, 0)})
		};
		size_t i;

		for (i = 0; i < sizeof arguments / sizeof arguments[0]; i++) {
			action = ouro_apply(ouro_io_prim_req("ouro.process.capture_bounded"), ouro_str(executable));
			action = ouro_apply(ouro_apply(action, arguments[i]),
				bounded_request(ouro_str(""), 10000, 64, 1, 0, 0));
			result = ouro_apply(action, ouro_ctor(0, 0, 0));
			if (!bounded_unpack(result, &kind, &detail, &peak, &out, &err) ||
			    !bounded_nat_eq(kind, 1) || !bounded_nat_eq(detail, 87) ||
			    !host_bytes_eq(out, "", 0) || !host_bytes_eq(err, "", 0))
				return fail("bounded capture accepted invalid arguments");
		}
	}
	/* Binary stdin round-trips exactly, including interior NUL. */
	{
		ouro_v *inputs[] = {
			ouro_packed((const unsigned char *)binary, sizeof binary - 1U),
			ouro_str_literal(binary, sizeof binary - 1U)
		};
		size_t i;
		for (i = 0; i < sizeof inputs / sizeof inputs[0]; i++) {
			action = bounded_action(executable, "--bounded-echo",
				bounded_request(inputs[i], 10000, 64, 1, 64, 0));
			if (action == 0)
				return fail("bounded capture stdin action");
			result = ouro_apply(action, ouro_ctor(0, 0, 0));
			if (!bounded_unpack(result, &kind, &detail, &peak, &out, &err) ||
			    !bounded_nat_eq(kind, 0) || !bounded_nat_eq(detail, 0) ||
			    !host_bytes_eq(out, binary, sizeof binary - 1U) ||
			    !host_bytes_eq(err, "", 0))
				return fail("bounded capture stdin echo");
		}
	}
	/* Exit 73 stays a completed child status, not host failure. */
	action = bounded_action(executable, "--bounded-child73",
		bounded_request(ouro_str(""), 10000, 64, 1, 0, 0));
	if (action == 0)
		return fail("bounded capture exit73 action");
	result = ouro_apply(action, ouro_ctor(0, 0, 0));
	if (!bounded_unpack(result, &kind, &detail, &peak, &out, &err) ||
	    !bounded_nat_eq(kind, 0) || !bounded_nat_eq(detail, 73))
		return fail("bounded capture exit 73");
	/* Timeout kills the child and keeps the kind distinct from exit. */
	action = bounded_action(executable, "--bounded-sleep",
		bounded_request(ouro_str(""), 250, 64, 1, 64, 64));
	if (action == 0)
		return fail("bounded capture timeout action");
	result = ouro_apply(action, ouro_ctor(0, 0, 0));
	if (!bounded_unpack(result, &kind, &detail, &peak, &out, &err) ||
	    !bounded_nat_eq(kind, 2))
		return fail("bounded capture timeout kind");
	/* Stream caps report actual lengths without truncated success. */
	action = bounded_action(executable, "--capture-child",
		bounded_request(ouro_str(""), 10000, 64, 1, 5, 64));
	if (action == 0)
		return fail("bounded capture stdout-cap action");
	result = ouro_apply(action, ouro_ctor(0, 0, 0));
	if (!bounded_unpack(result, &kind, &detail, &peak, &out, &err) ||
	    !bounded_nat_eq(kind, 6) || !bounded_nat_eq(detail, 11) ||
	    !host_bytes_eq(out, "", 0) || !host_bytes_eq(err, "", 0))
		return fail("bounded capture stdout cap");
	action = bounded_action(executable, "--capture-child",
		bounded_request(ouro_str(""), 10000, 64, 1, 64, 5));
	if (action == 0)
		return fail("bounded capture stderr-cap action");
	result = ouro_apply(action, ouro_ctor(0, 0, 0));
	if (!bounded_unpack(result, &kind, &detail, &peak, &out, &err) ||
	    !bounded_nat_eq(kind, 7) || !bounded_nat_eq(detail, 11))
		return fail("bounded capture stderr cap");
	/* Missing binaries are OS errors, never child exits. */
	action = bounded_action("./__ouro_absent_bounded_5f79d__.exe", 0,
		bounded_request(ouro_str(""), 5000, 64, 1, 0, 0));
	if (action == 0)
		return fail("bounded capture missing action");
	result = ouro_apply(action, ouro_ctor(0, 0, 0));
	if (!bounded_unpack(result, &kind, &detail, &peak, &out, &err) ||
	    !bounded_nat_eq(kind, 1) || bounded_nat_eq(detail, 0))
		return fail("bounded capture missing binary");
#else
	(void)executable;
	(void)kind;
	(void)detail;
	(void)peak;
	(void)out;
	(void)err;
	action = bounded_action("no-child-may-be-launched", 0,
		bounded_request(ouro_str(""), 5000, 64, 1, 0, 0));
	if (action == 0 || action->tag != OURO_TAG_CLOS)
		return fail("bounded capture is not a stored Runtime action");
	result = ouro_apply(action, ouro_ctor(0, 0, 0));
	if (!bounded_unpack(result, &kind, &detail, &peak, &out, &err) ||
	    !bounded_nat_eq(kind, 1) || !bounded_nat_eq(detail, 120))
		return fail("bounded capture POSIX unavailability");
	return 0;
#endif
	/* Invalid limits name their field without launching. */
	{
		struct {
			unsigned long timeout;
			unsigned long memory;
			unsigned long cpu;
			unsigned long long out_cap;
			unsigned long long err_cap;
			unsigned long long field;
			const char *name;
		} cases[] = {
			{0, 64, 1, 0, 0, 1, "zero timeout"},
			{5000, 0, 1, 0, 0, 2, "zero memory"},
			{5000, 64, 2, 0, 0, 3, "cpu count"},
			{5000, 64, 1, 0xFFFFFFFFFFFFFFFFULL, 0, 4, "stdout cap"},
			{5000, 64, 1, 0, 0xFFFFFFFFFFFFFFFFULL, 5, "stderr cap"},
		};
		size_t i;
		for (i = 0; i < sizeof cases / sizeof cases[0]; i++) {
			action = bounded_action(executable, "--capture-child",
				bounded_request(ouro_str(""), cases[i].timeout,
					cases[i].memory, cases[i].cpu,
					cases[i].out_cap, cases[i].err_cap));
			if (action == 0)
				return fail("bounded capture invalid action");
			result = ouro_apply(action, ouro_ctor(0, 0, 0));
			if (!bounded_unpack(result, &kind, &detail, &peak, &out, &err) ||
			    !bounded_nat_eq(kind, 4) ||
			    !bounded_nat_eq(detail, cases[i].field))
				return fail(cases[i].name);
		}
	}
	/* Malformed shapes fail closed as OS parameter errors. */
	action = bounded_action(executable, "--capture-child", ouro_ctor(0, 0, 0));
	if (action == 0)
		return fail("bounded capture malformed action");
	result = ouro_apply(action, ouro_ctor(0, 0, 0));
	if (!bounded_unpack(result, &kind, &detail, &peak, &out, &err) ||
	    !bounded_nat_eq(kind, 1) || !bounded_nat_eq(detail, 87))
		return fail("bounded capture malformed request");
	return 0;
}

static ouro_v *bounded_at_action(ouro_v *executable, ouro_v *arguments,
	ouro_v *directory, ouro_v *request)
{
	ouro_v *action = ouro_io_prim("ouro.process.capture_bounded_at");
	if (action == 0 || action->tag != OURO_TAG_CLOS)
		return 0;
	action = ouro_apply(action, executable);
	action = ouro_apply(action, arguments);
	action = ouro_apply(action, directory);
	return ouro_apply(action, request);
}

#ifdef _WIN32
static int bounded_directory_child(int argc, char **argv)
{
	static const unsigned char binary[] = {65, 0, 255, 128, 10, 13, 90};
	unsigned char input[8];
	wchar_t *directory = _wgetcwd(NULL, 0);
	wchar_t *expected = 0;
	int okay = argc == 5 && directory != 0 &&
		ouro_host_wide_path(argv[2], &expected) == 0;
	if (okay) {
		wchar_t *part;
		for (part = expected; *part != 0; part++)
			if (*part == L'/')
				*part = L'\\';
		okay = wcscmp(directory, expected) == 0 &&
			strcmp(argv[3], "a \"b\\") == 0 && strcmp(argv[4], "") == 0;
	}
	free(directory);
	free(expected);
	if (!okay || _setmode(_fileno(stdin), _O_BINARY) == -1 ||
	    _setmode(_fileno(stdout), _O_BINARY) == -1 ||
	    _setmode(_fileno(stderr), _O_BINARY) == -1)
		return 91;
	if (fread(input, 1, sizeof input, stdin) != sizeof binary ||
	    memcmp(input, binary, sizeof binary) != 0 || ferror(stdin) ||
	    fwrite(binary, 1, sizeof binary, stdout) != sizeof binary ||
	    fwrite(binary, 1, sizeof binary, stderr) != sizeof binary)
		return 91;
	return 259;
}
#endif

static int process_bounded_at_check(const char *executable)
{
	ouro_v *kind;
	ouro_v *detail;
	ouro_v *peak;
	ouro_v *out;
	ouro_v *err;
	ouro_v *action;
	ouro_v *result;
	ouro_v *unit = ouro_ctor(0, 0, 0);
#ifdef _WIN32
	static const unsigned char binary[] = {65, 0, 255, 128, 10, 13, 90};
	static const unsigned char nul[] = {'C', ':', '\\', 0, 'x'};
	static const unsigned char invalid_utf8[] = {'C', ':', '\\', 255};
	ouro_v *directory = ouro_apply(ouro_apply(ouro_io_prim_req("prim_fs_realpath"),
		ouro_str("_build/c")), unit);
	ouro_v *program = ouro_apply(ouro_apply(ouro_io_prim_req("prim_fs_realpath"),
		ouro_str(executable)), unit);
	ouro_v *words[2];
	ouro_v *arguments = ouro_ctor(0, 0, 0);
	wchar_t *before = _wgetcwd(NULL, 0);
	wchar_t *after;
	int iteration;
	int status = 0;
	if (before == 0 || directory == 0 || directory->u.s == 0 || directory->n == 0 ||
	    program == 0 || program->u.s == 0 || program->n == 0) {
		free(before);
		return fail("bounded cwd canonical fixture paths");
	}
	words[0] = ouro_str(""); words[1] = arguments; arguments = ouro_ctor(1, 2, words);
	words[0] = ouro_str("a \"b\\"); words[1] = arguments; arguments = ouro_ctor(1, 2, words);
	words[0] = directory; words[1] = arguments; arguments = ouro_ctor(1, 2, words);
	words[0] = ouro_str("--bounded-cwd-child"); words[1] = arguments; arguments = ouro_ctor(1, 2, words);
	action = bounded_at_action(program, arguments, directory,
		bounded_request(ouro_packed(binary, sizeof binary), 10000, 64, 1, 7, 7));
	if (action == 0 || action->tag != OURO_TAG_CLOS) {
		status = fail("bounded cwd deferred action");
		goto done;
	}
	for (iteration = 0; iteration < 2; iteration++) {
		result = ouro_apply(action, unit);
		if (!bounded_unpack(result, &kind, &detail, &peak, &out, &err) ||
		    !bounded_nat_eq(kind, 0) || !bounded_nat_eq(detail, 259) ||
		    !host_bytes_eq(out, (const char *)binary, sizeof binary) ||
		    !host_bytes_eq(err, (const char *)binary, sizeof binary)) {
			status = fail("bounded cwd repeated literal argv and binary streams");
			goto done;
		}
	}
	{
		ouro_v *nul_literal = OURO_STR_LITERAL("C:\\\0x");
		ouro_v *invalid[] = {ouro_str(""), ouro_str("relative"), ouro_str("C:relative"),
			ouro_packed(nul, sizeof nul), nul_literal,
			ouro_packed(invalid_utf8, sizeof invalid_utf8), program};
		size_t index;
		for (index = 0; index < sizeof invalid / sizeof invalid[0]; index++) {
			action = bounded_at_action(program, arguments, invalid[index],
				bounded_request(ouro_str(""), 10000, 64, 1, 0, 0));
			result = ouro_apply(action, unit);
			if (!bounded_unpack(result, &kind, &detail, &peak, &out, &err) ||
			    !bounded_nat_eq(kind, 1) || bounded_nat_eq(detail, 0) ||
			    (invalid[index] == nul_literal && !bounded_nat_eq(detail, 87))) {
				status = fail("bounded cwd invalid or file directory became child success");
				goto done;
			}
		}
	}
	action = bounded_at_action(program, string_list_one("--bounded-sleep"), directory,
		bounded_request(ouro_str(""), 250, 64, 1, 0, 0));
	result = ouro_apply(action, unit);
	if (!bounded_unpack(result, &kind, &detail, &peak, &out, &err) || !bounded_nat_eq(kind, 2)) {
		status = fail("bounded cwd timeout kind");
		goto done;
	}
	action = bounded_at_action(program, arguments, directory,
		bounded_request(ouro_packed(binary, sizeof binary), 10000, 64, 1, 5, 7));
	result = ouro_apply(action, unit);
	if (!bounded_unpack(result, &kind, &detail, &peak, &out, &err) ||
	    !bounded_nat_eq(kind, 6) || !bounded_nat_eq(detail, sizeof binary)) {
		status = fail("bounded cwd output cap");
		goto done;
	}
	action = bounded_at_action(program, arguments, directory,
		bounded_request(ouro_packed(binary, sizeof binary), 10000, 64, 1, 7, 5));
	result = ouro_apply(action, unit);
	if (!bounded_unpack(result, &kind, &detail, &peak, &out, &err) ||
	    !bounded_nat_eq(kind, 7) || !bounded_nat_eq(detail, sizeof binary)) {
		status = fail("bounded cwd error cap");
		goto done;
	}
done:
	after = _wgetcwd(NULL, 0);
	if (after == 0 || wcscmp(before, after) != 0)
		status = fail("bounded cwd changed parent directory");
	free(before);
	free(after);
	return status;
#else
	action = bounded_at_action(ouro_str(executable), ouro_ctor(0, 0, 0), ouro_str("C:\\unused"),
		bounded_request(ouro_str(""), 5000, 64, 1, 0, 0));
	if (action == 0 || action->tag != OURO_TAG_CLOS)
		return fail("bounded cwd deferred POSIX action");
	result = ouro_apply(action, unit);
	if (!bounded_unpack(result, &kind, &detail, &peak, &out, &err) ||
	    !bounded_nat_eq(kind, 1) || !bounded_nat_eq(detail, 120))
		return fail("bounded cwd POSIX unavailability");
	return 0;
#endif
}

static int http_unavailable_check(void)
{
	const char *reason = "HTTP transport unavailable in C host";
	ouro_v *request = ouro_io_prim("ouro.http.post");
	ouro_v *header_fields[2] = {ouro_str("X-Test"), ouro_str("deferred")};
	ouro_v *headers[2] = {ouro_ctor(0, 2, header_fields), ouro_ctor(0, 0, 0)};
	ouro_v *action;
	ouro_v *result;
	ouro_v *response;
	int iteration;
	if (request == 0 || request->tag != OURO_TAG_CLOS)
		return fail("missing checked HTTP primitive");
	action = ouro_apply(request, ouro_str(""));
	if (action == 0 || action->tag != OURO_TAG_CLOS)
		return fail("HTTP URL partial application is not deferred");
	action = ouro_apply(action, ouro_ctor(1, 2, headers));
	if (action == 0 || action->tag != OURO_TAG_CLOS)
		return fail("HTTP headers partial application is not deferred");
	action = ouro_apply(action, ouro_str("request body"));
	if (action == 0 || action->tag != OURO_TAG_CLOS)
		return fail("HTTP request did not return a stored Runtime action");
	for (iteration = 0; iteration < 2; iteration++) {
		result = ouro_apply(action, ouro_ctor(0, 0, 0));
		if (result == 0 || result->tag != 0 || result->n != 2 ||
		    OURO_F(result, 0) == 0 || OURO_F(result, 0)->tag != OURO_TAG_NAT ||
		    OURO_F(result, 0)->n != 0)
			return fail("unavailable HTTP transport did not return status zero");
		response = OURO_F(result, 1);
		if (response == 0 || response->tag != 0 || response->n != 2 ||
		    !host_bytes_eq(OURO_F(response, 0), "", 0) ||
		    !host_bytes_eq(OURO_F(response, 1), reason, strlen(reason)))
			return fail("unavailable HTTP transport body/reason pair");
	}
	return 0;
}

int main(int argc, char **argv)
{
	const char *path = "_build/c/io_selftest.txt";
#ifndef _WIN32
	const char *target = "_build/c/io_selftest_target.txt";
	const char *link = "_build/c/io_selftest_link.txt";
#endif
	ouro_v *w;
	ouro_v *r;
	ouro_v *unit;
	FILE *f;
	char buf[64];

	if (!ouro_host_utf8_argv(&argc, &argv))
		return fail("invalid Windows command line");
	if (argc == 2 && strcmp(argv[1], "--string-concat-only") == 0)
		return binary_string_concat_check();
	if (argc == 2 && strcmp(argv[1], "--string-operations-only") == 0)
		return binary_string_equality_check() || binary_string_order_check() || binary_string_concat_check() ||
		       binary_string_operations_check() || string_sum_u32_check() || string_text_search_check() ||
		       string_segments_check() || string_replace_check() || packed_string_conversion_check() ||
		       json_string_primitive_check();
	if (argc >= 2 && strcmp(argv[1], "--host-arguments") == 0) {
		int i;
		ouro_io_set_argv(argc, argv);
		for (i = 2; i < argc; i++) {
			if (fwrite(argv[i], 1, strlen(argv[i]) + 1U, stdout) != strlen(argv[i]) + 1U)
				return fail("argv observer output");
		}
		return 0;
	}
	if (argc == 2 && strcmp(argv[1], "--capture-child") == 0) {
		fputs("capture-out", stdout);
		fputs("capture-err", stderr);
		return 7;
	}
	if (argc == 2 && strcmp(argv[1], "--text-stream-child") == 0) {
		static const unsigned char out[] = "skipcapture-out\0tail";
		static const unsigned char err[] = "err\0tail";
		ouro_v *packed = ouro_packed(out, sizeof out - 1U);
		ouro_v *chunks[] = { ouro_str("capture-"), ouro_bytes(err, sizeof err - 1U) };
		ouro_v *joined = ouro_ctor(OURO_TAG_CAT, 2, chunks);
		ouro_v *unit = ouro_ctor(0, 0, 0);

		ouro_apply(ouro_apply(ouro_io_prim_req("prim_stdout_write"), ouro_packed_suffix(packed, 4)), unit);
		ouro_apply(ouro_apply(ouro_io_prim_req("prim_stderr_write"), joined), unit);
		return 0;
	}
#ifdef _WIN32
	if (argc >= 2 && strcmp(argv[1], "--bounded-cwd-child") == 0)
		return bounded_directory_child(argc, argv);
#endif
	if (argc == 2 && strcmp(argv[1], "--bounded-echo") == 0) {
		char chunk[4096];
		size_t got;
#ifdef _WIN32
		_setmode(_fileno(stdin), _O_BINARY);
		_setmode(_fileno(stdout), _O_BINARY);
#endif
		while ((got = fread(chunk, 1, sizeof chunk, stdin)) > 0) {
			if (fwrite(chunk, 1, got, stdout) != got)
				return 11;
		}
		return ferror(stdin) ? 11 : 0;
	}
	if (argc == 2 && strcmp(argv[1], "--bounded-sleep") == 0) {
#ifdef _WIN32
		Sleep(10000);
#else
		sleep(10);
#endif
		return 91;
	}
	if (argc == 2 && strcmp(argv[1], "--bounded-child73") == 0)
		return 73;
	ouro_rt_warmup();
#ifndef _WIN32
	if (argc == 3 && strcmp(argv[1], "--write-symlink") == 0) {
		w = ouro_apply(ouro_io_prim_req("prim_fs_write_file"), ouro_str(argv[2]));
		w = ouro_apply(w, ouro_str("overwrite\n"));
		(void)ouro_apply(w, ouro_ctor(0, 0, 0));
		return fail("symlink writer returned");
	}
#endif
	if (argc == 2 && (strcmp(argv[1], "--stdin-over-limit") == 0 ||
	                  strcmp(argv[1], "--stdin-read-error") == 0)) {
		unsigned long want = strcmp(argv[1], "--stdin-over-limit") == 0 ? (unsigned long)INT_MAX + 1UL : 1UL;
		ouro_v *action = ouro_apply(ouro_io_prim_req("prim_stdin_read_bytes"), ouro_nat(want));
		ouro_apply(action, ouro_ctor(0, 0, 0));
		return fail("invalid stdin read returned a value");
	}
	if (argc == 2 && strcmp(argv[1], "--stdin-bytes") == 0) {
		static const unsigned char header_bytes[] = {0, 13, 10, 255};
		ouro_v *action;
		ouro_v *single;
		ouro_v *first = 0;
		int attempt;
#ifdef _WIN32
		if (_setmode(_fileno(stdin), _O_BINARY) == -1 || _setmode(_fileno(stdout), _O_BINARY) == -1)
			return fail("stdin byte observer binary mode");
#endif
		r = ouro_apply(ouro_apply(ouro_io_prim_req("prim_stdin_read_bytes"), ouro_nat(0)), ouro_ctor(0, 0, 0));
		if (!host_bytes_eq(r, "", 0))
			return fail("zero-byte stdin read");
		single = ouro_apply(ouro_io_prim_req("prim_stdin_read_bytes"), ouro_nat(1));
		for (attempt = 0; attempt < (int)sizeof header_bytes; attempt++) {
			if (ungetc(header_bytes[attempt], stdin) == EOF)
				return fail("stdin single-byte pushback");
			r = ouro_apply(single, ouro_ctor(0, 0, 0));
			if (!host_bytes_eq(r, (const char *)header_bytes + attempt, 1))
				return fail("stdin single-byte contents");
			if (attempt == 0)
				first = r;
		}
		if (!host_bytes_eq(first, (const char *)header_bytes, 1))
			return fail("stdin single-byte result changed after reuse");
		action = ouro_apply(ouro_io_prim_req("prim_stdin_read_bytes"), ouro_nat(8));
		for (attempt = 0; attempt < 2; attempt++) {
			r = ouro_apply(action, ouro_ctor(0, 0, 0));
			if (r == 0 || r->tag != OURO_TAG_BYTES || r->n < 0 || r->n > 8)
				return fail("stdin read did not return bounded packed bytes");
			if (r->n && fwrite(r->u.s, 1, (size_t)r->n, stdout) != (size_t)r->n)
				return fail("stdin byte observer output");
		}
		if (feof(stdin) && !host_bytes_eq(ouro_apply(single, ouro_ctor(0, 0, 0)), "", 0))
			return fail("stdin single-byte EOF contents");
		return ferror(stdin) ? fail("stdin byte observer read") : 0;
	}
	if (argc == 3 && (strcmp(argv[1], "--read-file") == 0 || strcmp(argv[1], "--read-status") == 0 ||
	    strcmp(argv[1], "--read-deferred-status") == 0 || strcmp(argv[1], "--read-status-nul-path") == 0 ||
	    strcmp(argv[1], "--read-status-invalid-utf8-path") == 0 || strcmp(argv[1], "--read-nul-path") == 0 ||
	    strcmp(argv[1], "--read-invalid-utf8-path") == 0)) {
		ouro_v *name = ouro_str(argv[2]);
		int status_read = strstr(argv[1], "status") != 0;
		ouro_io_set_argv(argc, argv);
		if (strcmp(argv[1], "--read-nul-path") == 0 || strcmp(argv[1], "--read-status-nul-path") == 0) {
			static const unsigned char suffix[] = { 0, 'x' };
			name = ouro_apply(ouro_apply(ouro_io_prim_req("prim_string_concat"), name),
			    ouro_packed(suffix, sizeof suffix));
		}
		if (strcmp(argv[1], "--read-invalid-utf8-path") == 0 || strcmp(argv[1], "--read-status-invalid-utf8-path") == 0)
			name = ouro_apply(ouro_apply(ouro_io_prim_req("prim_string_concat"), name), ouro_str("\xC0\xAF"));
		r = ouro_apply(ouro_io_prim_req(status_read ? "prim_fs_read_file_status" : "prim_fs_read_file"), name);
		if (strcmp(argv[1], "--read-deferred-status") == 0 && remove(argv[2]) != 0)
			return fail("deferred read removal");
		r = ouro_apply(r, ouro_ctor(0, 0, 0));
		if (status_read) {
			ouro_v *status;
			if (r == 0 || r->tag != 0 || r->n != 2 || OURO_F(r, 0)->tag != OURO_TAG_NAT)
				return fail("read status did not return status/body pair");
			status = OURO_F(r, 0);
			r = OURO_F(r, 1);
			if (status->n != 0) {
				if (!host_bytes_eq(r, "", 0))
					return fail("read status failure exposed partial bytes");
				fprintf(stderr, "read OS status=%lu\n", (unsigned long)status->n);
				return 1;
			}
		}
		if (r == 0 || r->tag != OURO_TAG_BYTES || r->n < 0)
			return fail("read did not return packed bytes");
		if (fwrite(r->u.s, 1, (size_t)r->n, stdout) != (size_t)r->n)
			return fail("read observer output failed");
		return 0;
	}
	if (argc == 3 && (strcmp(argv[1], "--path-info") == 0 || strcmp(argv[1], "--path-info-nul") == 0 ||
	    strcmp(argv[1], "--path-info-invalid-utf8") == 0)) {
		ouro_v *name = ouro_str(argv[2]);
		ouro_v *exists;
		ouro_v *directory;
		if (strcmp(argv[1], "--path-info-nul") == 0) {
			static const unsigned char suffix[] = { 0, 'x' };
			name = ouro_apply(ouro_apply(ouro_io_prim_req("prim_string_concat"), name),
			    ouro_packed(suffix, sizeof suffix));
		}
		if (strcmp(argv[1], "--path-info-invalid-utf8") == 0)
			name = ouro_apply(ouro_apply(ouro_io_prim_req("prim_string_concat"), name), ouro_str("\xC0\xAF"));
		exists = ouro_apply(ouro_apply(ouro_io_prim_req("prim_fs_exists"), name), ouro_ctor(0, 0, 0));
		directory = ouro_apply(ouro_apply(ouro_io_prim_req("prim_fs_is_dir"), name), ouro_ctor(0, 0, 0));
		if (exists == 0 || directory == 0 || exists->n != 0 || directory->n != 0 ||
		    exists->tag < 0 || exists->tag > 1 || directory->tag < 0 || directory->tag > 1)
			return fail("path predicate result");
		printf("exists=%d directory=%d\n", exists->tag == 0, directory->tag == 0);
		return 0;
	}
	if (argc == 5 && strcmp(argv[1], "--replace-files") == 0) {
		int status = rename_result_status(replace_action(ouro_str(argv[2]), ouro_str(argv[3]), ouro_str(argv[4])));
		printf("%d\n", status);
		return status == 0 ? 0 : 1;
	}
	if (argc == 2 && strcmp(argv[1], "--arguments-only") == 0)
		return process_arguments_check();
	if (argc == 2 && strcmp(argv[1], "--runtime-only") == 0)
		return runtime_operations_check();
	if (argc == 2 && strcmp(argv[1], "--invalid-u8") == 0) {
		w = ouro_apply(ouro_io_prim_req("ouro.u8.sub.wrap"), ouro_ctor(0, 0, 0));
		(void)ouro_apply(w, ouro_nat(1));
		return fail("invalid U8 subtraction returned");
	}
	if (argc == 2 && strcmp(argv[1], "--invalid-u32") == 0) {
		w = ouro_apply(ouro_io_prim_req("ouro.u32.add.wrap"), ouro_nat_u64(UINT64_C(4294967296)));
		(void)ouro_apply(w, ouro_nat(0));
		return fail("invalid U32 addition returned");
	}
	if (argc == 2 && strcmp(argv[1], "--invalid-f32") == 0) {
		w = ouro_apply(ouro_io_prim_req("ouro.f32.add"), ouro_nat_u64(UINT64_C(1) << 32));
		(void)ouro_apply(w, ouro_nat(0));
		return fail("invalid F32 addition returned");
	}
	if (argc == 2 && strcmp(argv[1], "--invalid-loop") == 0) {
		w = ouro_apply(ouro_io_prim_req("ouro.runtime.loop"), ouro_nat(0));
		w = ouro_apply(w, ouro_clos(invalid_loop_condition, 0));
		w = ouro_apply(w, ouro_clos(loop_step, 0));
		(void)ouro_apply(w, ouro_ctor(0, 0, 0));
		return fail("invalid Runtime loop condition returned");
	}
	{
		char *dir = "_build/c";
#ifdef _WIN32
		_mkdir("_build");
		_mkdir(dir);
#else
		mkdir("_build", 0777);
		mkdir(dir, 0777);
#endif
	}
	if (process_bounded_check(argv[0]) != 0 || process_bounded_at_check(argv[0]) != 0)
		return 1;
	if (argc == 2 && strcmp(argv[1], "--bounded-only") == 0)
		return 0;
	if (argc == 2 && strcmp(argv[1], "--inherit-only") == 0)
		return process_inherit_unavailable_check();
	if (process_inherit_unavailable_check() != 0)
		return 1;
	if (argc == 2 && strcmp(argv[1], "--http-only") == 0)
		return http_unavailable_check();
	if (http_unavailable_check() != 0)
		return 1;
	if (process_capture_pair_check(argv[0]) != 0)
		return 1;
	if (process_arguments_check() != 0)
		return 1;
	if (ouro_io_prim("prim_stdout_write") == 0)
		return fail("missing prim_stdout_write");
	if (ouro_io_prim("prim_fs_write_file") == 0)
		return fail("missing prim_fs_write_file");
	if (ouro_io_prim("io_bind") == 0)
		return fail("missing io_bind");

	if (runtime_operations_check() != 0)
		return 1;
	if (packed_codes_reverse_check() != 0)
		return 1;
	if (deep_codes_concat_check() != 0)
		return 1;
	if (binary_file_roundtrip_check() != 0)
		return 1;
	if (binary_string_equality_check() != 0)
		return 1;
	if (binary_string_order_check() != 0)
		return 1;
	if (binary_string_concat_check() != 0)
		return 1;
	if (binary_string_operations_check() != 0)
		return 1;
	if (string_sum_u32_check() != 0)
		return 1;
	if (string_text_search_check() != 0)
		return 1;
	if (string_segments_check() != 0)
		return 1;
	if (string_replace_check() != 0)
		return 1;
	if (packed_string_conversion_check() != 0)
		return 1;
	if (json_string_primitive_check() != 0)
		return 1;
	w = ouro_io_prim("ouro.managed.allocated_requested_bytes");
	if (w == 0)
		return fail("managed requested bytes action unavailable");
	r = ouro_apply(w, ouro_ctor(0, 0, 0));
	if (r == 0 || r->tag != 0 || r->n != 0)
		return fail("C heap observer must return Nothing");
	r = ouro_apply(w, ouro_ctor(0, 0, 0));
	if (r == 0 || r->tag != 0 || r->n != 0)
		return fail("C heap observer action reuse");

	if (private_temp_check() != 0)
		return 1;
	if (file_rename_check() != 0)
		return 1;
	if (file_replace_check() != 0)
		return 1;
	if (private_process_capture_check() != 0)
		return 1;

	w = ouro_io_prim("prim_fs_write_file");
	w = ouro_apply(w, ouro_str(path));
	w = ouro_apply(w, ouro_str("hello-c-io\n"));
	unit = ouro_apply(w, ouro_ctor(0, 0, 0));
	(void)unit;

	f = fopen(path, "rb");
	if (f == 0)
		return fail("write did not create file");
	if (fgets(buf, (int)sizeof buf, f) == 0) {
		fclose(f);
		return fail("empty file");
	}
	fclose(f);
	if (strcmp(buf, "hello-c-io\n") != 0)
		return fail("file contents");

#ifndef _WIN32
	f = fopen(target, "wb");
	if (f == 0 || fputs("keep\n", f) < 0 || fclose(f) != 0)
		return fail("symlink target setup");
	unlink(link);
	if (symlink("io_selftest_target.txt", link) != 0)
		return fail("symlink setup");
	if (file_write_refusal_check(argv[0], link) != 0)
		return 1;
	f = fopen(target, "rb");
	if (f == 0 || fread(buf, 1, sizeof buf, f) != 5U || ferror(f)) {
		if (f != 0)
			fclose(f);
		return fail("symlink target read");
	}
	if (fclose(f) != 0)
		return fail("symlink target close");
	if (memcmp(buf, "keep\n", 5U) != 0)
		return fail("write followed symlink");
	unlink(link);
#endif

	r = ouro_io_prim("prim_fs_read_file");
	r = ouro_apply(r, ouro_str(path));
	r = ouro_apply(r, ouro_ctor(0, 0, 0));
	if (!host_bytes_eq(r, "hello-c-io\n", 11))
		return fail("read mismatch");

	w = ouro_io_prim("prim_stdout_write");
	w = ouro_apply(w, ouro_str("hello-c-io\n"));
	(void)ouro_apply(w, ouro_ctor(0, 0, 0));

	fputs("OURO_IO_SELFTEST: PASS prims=io_bind,stdout,fs_read,fs_write,rename,temp,json,proc,codes_reverse,binary\n",
	      stdout);
	return 0;
}
