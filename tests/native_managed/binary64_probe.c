#include <emmintrin.h>
#include <stdint.h>
#include <string.h>

static uint64_t binary64_bits(double value)
{
	uint64_t bits;

	memcpy(&bits, &value, sizeof bits);
	return bits;
}

static double binary64_value(uint64_t bits)
{
	double value;

	memcpy(&value, &bits, sizeof value);
	return value;
}

__declspec(dllexport) double ouro_binary64_add(double left, double right)
{
	unsigned int saved = _mm_getcsr();
	volatile __m128d sum;
	uint64_t bits;

	_mm_setcsr(0x1f80);
	sum = _mm_add_sd(_mm_set_sd(left), _mm_set_sd(right));
	_mm_setcsr(saved);
	bits = binary64_bits(_mm_cvtsd_f64(sum));
	if ((bits & UINT64_C(0x7fffffffffffffff)) > UINT64_C(0x7ff0000000000000))
		return binary64_value(UINT64_C(0x7ff8000000000000));
	return binary64_value(bits);
}

__declspec(dllexport) double ouro_binary64_ordered(double first, double second, double third, double fourth)
{
	if (binary64_bits(first) == 1 && binary64_bits(second) == 2 && binary64_bits(third) == 3)
		return fourth;
	return binary64_value(0);
}

__declspec(dllexport) double ouro_binary64_echo(double value)
{
	return value;
}

__declspec(dllexport) uint64_t ouro_binary64_integer_echo(uint64_t value)
{
	return value;
}
