#include "browser_u64_ops.h"

#define TEST_KEY(name, key) static const char key_##name[] = key;
OURO_BROWSER_U64_OPS(TEST_KEY)
#undef TEST_KEY

enum result_kind { WORD, JUST_WORD, NOTHING, BOOLEAN };

struct operation_case {
	const char *key;
	uint64_t left;
	uint64_t right;
	enum result_kind kind;
	uint64_t expected;
};

#define HIGH_BIT (UINT64_C(1) << 63)

static const struct operation_case cases[] = {
	{key_AddWrap, UINT64_MAX, 2, WORD, 1},
	{key_SubWrap, 0, 1, WORD, UINT64_MAX},
	{key_MulWrap, HIGH_BIT, 2, WORD, 0},
	{key_AddChecked, UINT64_MAX - 1, 1, JUST_WORD, UINT64_MAX},
	{key_AddChecked, UINT64_MAX, 1, NOTHING, 0},
	{key_SubChecked, HIGH_BIT, 1, JUST_WORD, HIGH_BIT - 1},
	{key_SubChecked, 0, 1, NOTHING, 0},
	{key_MulChecked, HIGH_BIT - 1, 2, JUST_WORD, UINT64_MAX - 1},
	{key_MulChecked, 2, UINT64_MAX, NOTHING, 0},
	{key_MulChecked, HIGH_BIT, HIGH_BIT, NOTHING, 0},
	{key_MulChecked, UINT64_C(0x1FFFFFFFF), UINT32_MAX, NOTHING, 0},
	{key_MulChecked, UINT64_MAX, 0, JUST_WORD, 0},
	{key_DivChecked, UINT64_MAX, 2, JUST_WORD, HIGH_BIT - 1},
	{key_DivChecked, UINT64_MAX, 0, NOTHING, 0},
	{key_RemChecked, UINT64_MAX, 2, JUST_WORD, 1},
	{key_RemChecked, UINT64_MAX, 0, NOTHING, 0},
	{key_BitAnd, HIGH_BIT | 5, HIGH_BIT | 3, WORD, HIGH_BIT | 1},
	{key_BitOr, HIGH_BIT | 5, HIGH_BIT | 3, WORD, HIGH_BIT | 7},
	{key_BitXor, HIGH_BIT | 5, HIGH_BIT | 3, WORD, 6},
	{key_Equal, UINT64_MAX, UINT64_MAX, BOOLEAN, 1},
	{key_Equal, HIGH_BIT, 0, BOOLEAN, 0},
	{key_Less, 0, UINT64_MAX, BOOLEAN, 1},
	{key_Less, HIGH_BIT, HIGH_BIT - 1, BOOLEAN, 0},
};

static int matches(ouro_v *value, enum result_kind kind, uint64_t expected)
{
	uint64_t actual;
	if (value == NULL)
		return 0;
	if (kind == NOTHING)
		return value->tag == 0 && value->n == 0;
	if (kind == BOOLEAN)
		return value->tag == (expected ? 0 : 1) && value->n == 0;
	if (kind == JUST_WORD) {
		if (value->tag != 1 || value->n != 1)
			return 0;
		value = OURO_F(value, 0);
	}
	return value != NULL && (value->tag == OURO_TAG_NAT || value->tag == OURO_TAG_BIG_NAT) &&
	       ouro_nat_to_u64(value, &actual) && actual == expected;
}

static int check_case(const struct operation_case *test)
{
	ouro_heap_context *scope = ouro_heap_context_enter();
	ouro_v *left = ouro_nat_u64(test->left);
	ouro_v *right = ouro_nat_u64(test->right);
	ouro_v *primitive = ouro_browser_u64_primitive(test->key);
	ouro_v *partial = ouro_app(primitive, left);
	int ok = matches(ouro_app(partial, right), test->kind, test->expected);
	ouro_heap_context_leave(scope, NULL);
	return ok;
}

static int check_retained_partial(void)
{
	ouro_heap_context *scope = ouro_heap_context_enter();
	ouro_v *primitive = ouro_browser_u64_primitive(key_AddChecked);
	ouro_v *partial = ouro_apply(primitive, ouro_nat_u64(HIGH_BIT));
	partial = ouro_heap_context_leave(scope, partial);
	scope = ouro_heap_context_enter();
	int ok = matches(ouro_apply(partial, ouro_nat_u64(7)), JUST_WORD, HIGH_BIT + 7) &&
	         matches(ouro_apply(partial, ouro_nat_u64(HIGH_BIT)), NOTHING, 0);
	ouro_heap_context_leave(scope, NULL);
	return ok;
}

#ifdef __wasm32__
__attribute__((export_name("check_u64_runtime")))
#endif
int check_u64_runtime(uint32_t invalid_input)
{
	if (invalid_input == 1) {
		ouro_browser_u64_primitive("ouro.u64.add.wrap.extra");
		return -1;
	}
	if (invalid_input == 2) {
		ouro_v *primitive = ouro_browser_u64_primitive(key_AddWrap);
		ouro_v *partial = ouro_apply(primitive, ouro_ctor(0, 0, NULL));
		ouro_apply(partial, ouro_nat_u64(1));
		return -1;
	}
	for (size_t i = 0; i < sizeof(cases) / sizeof(cases[0]); i++) {
		if (!check_case(&cases[i]))
			return (int)i + 1;
	}
	ouro_heap_context *scope = ouro_heap_context_enter();
	int ok = check_retained_partial();
	ouro_heap_context_leave(scope, NULL);
	return ok ? 0 : -1;
}

#ifndef __wasm32__
int main(void)
{
	return check_u64_runtime(0);
}
#endif
