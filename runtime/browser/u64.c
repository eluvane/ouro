#include "browser_u64_ops.h"

enum u64_operation {
#define U64_OPERATION(name, key) U64_##name,
	OURO_BROWSER_U64_OPS(U64_OPERATION)
#undef U64_OPERATION
};

/* The scalar bridge boxes words as packed Nat cells. */
static uint64_t unpack_word(ouro_v *value)
{
	uint64_t word;
	if (value == NULL || (value->tag != OURO_TAG_NAT && value->tag != OURO_TAG_BIG_NAT) ||
	    !ouro_nat_to_u64(value, &word))
		__builtin_trap();
	return word;
}

static ouro_v *nothing(void)
{
	return ouro_ctor(0, 0, NULL);
}

static ouro_v *just_word(uint64_t word)
{
	ouro_v *field = ouro_nat_u64(word);
	return ouro_ctor(1, 1, &field);
}

/* A division-based overflow check lets Clang emit a compiler-rt wide multiply. */
static ouro_v *checked_product(uint64_t left, uint64_t right)
{
	uint64_t left_high = left >> 32;
	uint64_t right_high = right >> 32;
	uint32_t left_low = (uint32_t)left;
	uint32_t right_low = (uint32_t)right;
	if (left_high != 0 && right_high != 0)
		return nothing();
	uint64_t cross = left_high * right_low + right_high * left_low;
	uint64_t low = (uint64_t)left_low * right_low;
	uint64_t carry = low >> 32;
	if (cross > UINT32_MAX - carry)
		return nothing();
	return just_word(((cross + carry) << 32) | (uint32_t)low);
}

static ouro_v *word_operation(enum u64_operation operation, ouro_v *first, ouro_v *second)
{
	uint64_t left = unpack_word(first);
	uint64_t right = unpack_word(second);

	switch (operation) {
	case U64_AddWrap: return ouro_nat_u64(left + right);
	case U64_SubWrap: return ouro_nat_u64(left - right);
	case U64_MulWrap: return ouro_nat_u64(left * right);
	case U64_AddChecked:
		return left > UINT64_MAX - right ? nothing() : just_word(left + right);
	case U64_SubChecked:
		return left < right ? nothing() : just_word(left - right);
	case U64_MulChecked: return checked_product(left, right);
	case U64_DivChecked:
		return right == 0 ? nothing() : just_word(left / right);
	case U64_RemChecked:
		return right == 0 ? nothing() : just_word(left % right);
	case U64_BitAnd: return ouro_nat_u64(left & right);
	case U64_BitOr: return ouro_nat_u64(left | right);
	case U64_BitXor: return ouro_nat_u64(left ^ right);
	case U64_Equal: return ouro_ctor(left == right ? 0 : 1, 0, NULL);
	case U64_Less: return ouro_ctor(left < right ? 0 : 1, 0, NULL);
	}
	__builtin_trap();
}

#define U64_CURRY(name, key) \
	static ouro_v *apply_##name(ouro_env *env, ouro_v *right) \
	{ \
		return word_operation(U64_##name, ouro_get(env, 0), right); \
	} \
	static ouro_v *curry_##name(ouro_env *env, ouro_v *left) \
	{ \
		(void)env; \
		return ouro_clos(apply_##name, ouro_cons(left, NULL)); \
	}
OURO_BROWSER_U64_OPS(U64_CURRY)
#undef U64_CURRY

static int key_matches(const char *actual, const char *expected)
{
	while (*actual == *expected) {
		if (*expected == '\0')
			return 1;
		actual++;
		expected++;
	}
	return 0;
}

ouro_v *ouro_browser_u64_primitive(const char *canonical_key)
{
	if (canonical_key == NULL)
		__builtin_trap();
#define U64_LOOKUP(name, key) \
	if (key_matches(canonical_key, key)) \
		return ouro_clos(curry_##name, NULL);
	OURO_BROWSER_U64_OPS(U64_LOOKUP)
#undef U64_LOOKUP
	__builtin_trap();
}
