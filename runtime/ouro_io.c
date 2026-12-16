/* Host implementation of std/runtime.ouro prims; compiler algorithms must not live here.
   IO a is represented as a thunk: a closure applied to Unit. */
#define _POSIX_C_SOURCE 200809L
#define _XOPEN_SOURCE 700
#ifdef __APPLE__
/* Darwin keeps O_NOFOLLOW behind its extended interface feature macro. */
#define _DARWIN_C_SOURCE 1
#endif
#include "ouro_rt.h"
#include "ouro_io.h"
#ifdef OURO_ENABLE_LOOPBACK
#include "ouro_loopback.h"
#endif

#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <float.h>
#include <limits.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <time.h>

#ifdef __SSE2__
#include <emmintrin.h>
#endif

#ifdef _WIN32
#include <io.h>
#include <process.h>
#include <windows.h>
#else
#include <sys/wait.h>
#include <unistd.h>
#endif

#ifdef _WIN32
static void slash_path(char *p)
{
	ouro_slash_path(p);
}

static int file_exists(const char *path)
{
	FILE *f;

	if (path == 0 || path[0] == 0)
		return 0;
	f = fopen(path, "rb");
	if (f == 0)
		return 0;
	fclose(f);
	return 1;
}

/* PE system() is cmd.exe and cannot parse POSIX quotes. Tools and the
   runtime_io suite need a real sh (Git for Windows). OURO_POSIX_SH wins. */
static const char *find_posix_sh(void)
{
	static char found[512];
	static const char *const well_known[] = {
		"C:/Program Files/Git/bin/sh.exe",
		"C:/Program Files/Git/usr/bin/sh.exe",
		"C:/Program Files (x86)/Git/bin/sh.exe",
		"C:/Program Files (x86)/Git/usr/bin/sh.exe",
		0
	};
	const char *env;
	const char *p;
	size_t i;

	env = getenv("OURO_POSIX_SH");
	if (env != 0 && file_exists(env))
		return env;
	for (i = 0; well_known[i] != 0; i++) {
		if (file_exists(well_known[i]))
			return well_known[i];
	}
	env = getenv("PATH");
	if (env == 0)
		return 0;
	p = env;
	while (*p != 0) {
		const char *semi = strchr(p, ';');
		size_t n = semi != 0 ? (size_t)(semi - p) : strlen(p);

		if (n > 0 && n + 8 < sizeof found) {
			memcpy(found, p, n);
			found[n] = 0;
			slash_path(found);
			if (n > 0 && found[n - 1] != '/')
				snprintf(found + n, sizeof found - n, "/sh.exe");
			else
				snprintf(found + n, sizeof found - n, "sh.exe");
			if (file_exists(found))
				return found;
		}
		if (semi == 0)
			break;
		p = semi + 1;
	}
	return 0;
}

static void win_slashes(char *p)
{
	for (; p != 0 && *p != 0; p++) {
		if (*p == '/')
			*p = '\\';
	}
}

static int system_posix(const char *line, const char *script_path)
{
	const char *sh = find_posix_sh();
	FILE *f;
	char sh_win[512];
	char script_win[4096];
	char cmdline[8192];
	STARTUPINFOA si;
	PROCESS_INFORMATION pi;
	DWORD code = 127;

	if (sh == 0)
		return -1;
	f = fopen(script_path, "wb");
	if (f == 0)
		return -1;
	fputs(line, f);
	fputc('\n', f);
	fclose(f);
	snprintf(sh_win, sizeof sh_win, "%s", sh);
	snprintf(script_win, sizeof script_win, "%s", script_path);
	win_slashes(sh_win);
	win_slashes(script_win);
	if (snprintf(cmdline, sizeof cmdline, "\"%s\" \"%s\"", sh_win,
		    script_win) < 0) {
		remove(script_path);
		return -1;
	}
	ZeroMemory(&si, sizeof si);
	si.cb = sizeof si;
	ZeroMemory(&pi, sizeof pi);
	if (!CreateProcessA(sh_win, cmdline, NULL, NULL, FALSE, CREATE_NO_WINDOW,
		NULL, NULL, &si, &pi)) {
		remove(script_path);
		return -1;
	}
	WaitForSingleObject(pi.hProcess, INFINITE);
	GetExitCodeProcess(pi.hProcess, &code);
	CloseHandle(pi.hProcess);
	CloseHandle(pi.hThread);
	remove(script_path);
	return (int)code;
}

#endif

static char **io_argv;
static int io_argc;
static int io_sandbox;
static int io_exit_status;

int ouro_io_exit_status(void)
{
	return io_exit_status;
}

void ouro_io_set_argv(int argc, char **argv)
{
#ifdef _WIN32
	/* LSP/JSON-RPC frames are byte-exact (`\r\n\r\n` + Content-Length).
	   Windows text-mode stdin strips CR so the header never ends and
	   the server exits 1 with an empty reply. */
	_setmode(_fileno(stdin), _O_BINARY);
	_setmode(_fileno(stdout), _O_BINARY);
	_setmode(_fileno(stderr), _O_BINARY);
#endif
	io_argc = argc;
	io_argv = argv;
}

void ouro_io_set_sandbox(int on)
{
	io_sandbox = on;
}

static ouro_v *v_unit(void)
{
	return ouro_ctor(0, 0, 0);
}

/* std/prelude.ouro: inductive Bool := True | False, so True is tag 0. */
static ouro_v *v_true(void)
{
	return ouro_ctor(0, 0, 0);
}

static ouro_v *v_false(void)
{
	return ouro_ctor(1, 0, 0);
}

static ouro_v *v_bool(int ok)
{
	return ok ? v_true() : v_false();
}

static ouro_v *v_nothing(void)
{
	return ouro_ctor(0, 0, 0);
}

static ouro_v *v_just(ouro_v *x)
{
	ouro_v *f[1];
	f[0] = x;
	return ouro_ctor(1, 1, f);
}

/* Nat is either a Peano chain of S cells or one packed cell the runtime
   folds S/Z over (ouro_rt.c ouro_nat / ouro_case). */
static unsigned long nat_u(ouro_v *v)
{
	unsigned long n = 0;
	if (v != 0 && v->tag == OURO_TAG_NAT && v->n >= 0)
		return (unsigned long)v->n;
	if (v != 0 && !ouro_nat_to_ulong(v, &n)) {
		fputs("ouro run: Nat does not fit the host operation\n", stderr);
		exit(70);
	}
	return n;
}

static char *codes_to_cstr(ouro_v *xs, unsigned long *len_out);
static const char *string_input_cstr(ouro_v *value, char **owned);

static char *cstr_of(ouro_v *v)
{
	if (v != 0 && v->tag == OURO_TAG_STR && v->u.s != 0)
		return strdup(v->u.s);
	if (v != 0 && v->tag == OURO_TAG_BYTES && v->u.s != 0) {
		char *p = (char *)malloc((unsigned long)v->n + 1UL);
		if (p == 0)
			return 0;
		memcpy(p, v->u.s, (unsigned long)v->n);
		p[v->n] = 0;
		return p;
	}
	/* Concat nodes and plain code lists: flatten. A String produced by
	   Ouro code can be any of these shapes. */
	if (v != 0 && (v->tag == OURO_TAG_CAT || (v->tag == 1 && v->n == 2)))
		return codes_to_cstr(v, 0);
	return strdup("");
}

static ouro_v *owned_str(const char *s)
{
	if (s == 0)
		s = "";
	return ouro_str_copy_prefix(s, (unsigned long)strlen(s));
}

/* Use the stored byte length so writes preserve embedded NULs in PE images. */
static int write_value_bytes(FILE *f, ouro_v *v)
{
	unsigned long len = 0;
	char *owned = 0;
	const char *data = 0;
	size_t wrote;

	if (v != 0 && (v->tag == OURO_TAG_STR || v->tag == OURO_TAG_BYTES) &&
	    v->u.s != 0 && v->n >= 0) {
		data = v->u.s;
		len = (unsigned long)v->n;
	} else {
		owned = codes_to_cstr(v, &len);
		data = owned;
	}
	if (data == 0) {
		free(owned);
		return -1;
	}
	wrote = fwrite(data, 1, (size_t)len, f);
	free(owned);
	return wrote == (size_t)len ? 0 : -1;
}

static int grow_code_buffer(char **buf, unsigned long *cap, unsigned long need)
{
	unsigned long next = *cap;
	char *grown;
	while (next < need) {
		if (next > ULONG_MAX / 2UL) {
			next = need;
			break;
		}
		next *= 2UL;
	}
	if ((unsigned long)(size_t)next != next)
		return 0;
	grown = (char *)realloc(*buf, (size_t)next);
	if (grown == 0)
		return 0;
	*buf = grown;
	*cap = next;
	return 1;
}

/* Checked strings use the stored byte length of each chunk. */
static char *flatten_codes(ouro_v *xs, unsigned long *len_out, int checked_string)
{
	unsigned long cap = 128;
	unsigned long n = 0;
	char *buf = (char *)malloc(cap);
	ouro_v *local_stack[128];
	ouro_v **stack = local_stack;
	size_t sp = 0;
	size_t capacity = sizeof local_stack / sizeof local_stack[0];
	if (buf == 0)
		return 0;
	for (;;) {
		if (checked_string && (xs == 0 ||
		    ((xs->tag == OURO_TAG_BYTES || xs->tag == OURO_TAG_STR) &&
		     (xs->n < 0 || xs->u.s == 0))))
			goto fail;
		if (xs == 0 || (xs->tag == 0 && xs->n == 0) ||
		    (!checked_string && xs->tag == OURO_TAG_NAT && xs->n == 0) ||
		    (xs->tag == OURO_TAG_BYTES && xs->n == 0) ||
		    (xs->tag == OURO_TAG_STR && (checked_string ? xs->n == 0 :
		     (xs->u.s == 0 || xs->u.s[0] == 0)))) {
			if (sp == 0)
				break;
			xs = stack[--sp];
			continue;
		}
		if (xs->tag == OURO_TAG_CAT && xs->n == 2) {
			if (sp == capacity) {
				ouro_v **grown;
				if (capacity > SIZE_MAX / sizeof *stack / 2U)
					goto fail;
				capacity *= 2U;
				grown = stack == local_stack ? (ouro_v **)malloc(capacity * sizeof *stack) :
					(ouro_v **)realloc(stack, capacity * sizeof *stack);
				if (grown == 0)
					goto fail;
				if (stack == local_stack)
					memcpy(grown, local_stack, sizeof local_stack);
				stack = grown;
			}
			stack[sp++] = OURO_F(xs, 1);
			xs = OURO_F(xs, 0);
			continue;
		}
		if (xs->tag == OURO_TAG_BYTES || xs->tag == OURO_TAG_STR) {
			unsigned long k;
			if (xs->u.s == 0 || (xs->tag == OURO_TAG_BYTES && xs->n < 0))
				goto fail;
			k = checked_string || xs->tag == OURO_TAG_BYTES ? (unsigned long)xs->n :
				(unsigned long)strlen(xs->u.s);
			if (k > ULONG_MAX - n - 1UL ||
			    (n + k + 1UL > cap && !grow_code_buffer(&buf, &cap, n + k + 1UL)))
				goto fail;
			memcpy(buf + n, xs->u.s, (size_t)k);
			n += k;
			if (sp == 0)
				break;
			xs = stack[--sp];
			continue;
		}
		if (xs->tag == 1 && xs->n == 2) {
			uint64_t code;
			if (checked_string) {
				if (!ouro_nat_to_u64(OURO_F(xs, 0), &code) || code > UINT8_MAX)
					goto fail;
			} else {
				code = ouro_nat_low32(OURO_F(xs, 0));
			}
			if (n > ULONG_MAX - 2UL || (n + 2UL > cap && !grow_code_buffer(&buf, &cap, n + 2UL)))
				goto fail;
			((unsigned char *)buf)[n++] = (unsigned char)code;
			xs = OURO_F(xs, 1);
			continue;
		}
		if (checked_string)
			goto fail;
		break;
	}
	buf[n] = 0;
	if (len_out != 0)
		*len_out = n;
	if (stack != local_stack)
		free(stack);
	return buf;

fail:
	if (stack != local_stack)
		free(stack);
	free(buf);
	return 0;
}

static char *codes_to_cstr(ouro_v *xs, unsigned long *len_out)
{
	return flatten_codes(xs, len_out, 0);
}

static ouro_v *list_cons_str(const char *s, ouro_v *tail)
{
	ouro_v *cell[2];
	cell[0] = owned_str(s);
	cell[1] = tail;
	return ouro_ctor(1, 2, cell);
}

static void sandbox_die(const char *op)
{
	if (io_sandbox) {
		fprintf(stderr, "OURO_SANDBOX: blocked %s\n", op);
		exit(1);
	}
}

static ouro_v *thunk(ouro_v *(*fn)(ouro_env *, ouro_v *), ouro_env *env)
{
	return ouro_clos(fn, env);
}

static ouro_v *io_pure_x(ouro_env *env, ouro_v *u)
{
	(void)u;
	return env->v;
}

static ouro_v *f_io_pure(ouro_env *env, ouro_v *x)
{
	(void)env;
	return thunk(io_pure_x, ouro_cons(x, 0));
}

static ouro_v *io_bind_run(ouro_env *env, ouro_v *u)
{
	ouro_v *ma = ouro_get(env, 1);
	ouro_v *f = ouro_get(env, 0);
	ouro_v *a;
	ouro_v *kb;
	(void)u;
	a = ouro_apply(ma, v_unit());
	kb = ouro_apply(f, a);
	return ouro_apply(kb, v_unit());
}

static ouro_v *f_io_bind_f(ouro_env *env, ouro_v *f)
{
	return thunk(io_bind_run, ouro_cons(f, env));
}

static ouro_v *f_io_bind_ma(ouro_env *env, ouro_v *ma)
{
	(void)env;
	return ouro_clos(f_io_bind_f, ouro_cons(ma, 0));
}

/* Checked word construction for the raw Runtime operations used by the
   standard library. Words use packed cells; they are not Peano naturals. */
static ouro_v *word_from_nat(ouro_v *value, uint64_t limit)
{
	uint64_t count;
	if (!ouro_nat_to_u64(value, &count) || count > limit)
		return v_nothing();
	return v_just(ouro_nat_u64(count));
}

static ouro_v *f_u8_from_nat(ouro_env *env, ouro_v *value)
{
	(void)env;
	return word_from_nat(value, UINT8_MAX);
}

static ouro_v *f_u32_from_nat(ouro_env *env, ouro_v *value)
{
	(void)env;
	return word_from_nat(value, UINT32_MAX);
}

static ouro_v *f_u64_from_nat(ouro_env *env, ouro_v *value)
{
	(void)env;
	return word_from_nat(value, UINT64_MAX);
}

static unsigned long word8_value(ouro_v *value)
{
	if (value == 0 || value->tag != OURO_TAG_NAT ||
	    value->n < 0 || value->n > UINT8_MAX) {
		fputs("ouro run: invalid U8 runtime value\n", stderr);
		exit(70);
	}
	return (unsigned long)value->n;
}

static ouro_v *f_u8_sub_right(ouro_env *env, ouro_v *right)
{
	return ouro_nat((word8_value(env->v) - word8_value(right)) & UINT8_MAX);
}

static ouro_v *f_u8_sub(ouro_env *env, ouro_v *left)
{
	(void)env;
	return ouro_clos(f_u8_sub_right, ouro_cons(left, 0));
}

static uint32_t word32_value(ouro_v *value)
{
	uint64_t bits;
	if (value == 0 ||
	    (value->tag != OURO_TAG_NAT && value->tag != OURO_TAG_BIG_NAT) ||
	    !ouro_nat_to_u64(value, &bits) || bits > UINT32_MAX) {
		fputs("ouro run: invalid U32 runtime value\n", stderr);
		exit(70);
	}
	return (uint32_t)bits;
}

static ouro_v *f_u32_to_nat(ouro_env *env, ouro_v *value)
{
	(void)env;
	(void)word32_value(value);
	/* U32 and Nat share the packed representation in the C host. */
	return value;
}

static ouro_v *f_u32_add_right(ouro_env *env, ouro_v *right)
{
	uint32_t first = word32_value(env->v);
	uint32_t second = word32_value(right);
	return ouro_nat_u64((uint32_t)(first + second));
}

static ouro_v *f_u32_sub_right(ouro_env *env, ouro_v *right)
{
	uint32_t first = word32_value(env->v);
	uint32_t second = word32_value(right);
	return ouro_nat_u64((uint32_t)(first - second));
}

static ouro_v *f_u32_add(ouro_env *env, ouro_v *left)
{
	(void)env;
	return ouro_clos(f_u32_add_right, ouro_cons(left, 0));
}

static ouro_v *f_u32_sub(ouro_env *env, ouro_v *left)
{
	(void)env;
	return ouro_clos(f_u32_sub_right, ouro_cons(left, 0));
}

enum scalar_kind {
	SC_I8, SC_I16, SC_U16, SC_I64, SC_F32, SC_F64, SC_I32, SC_U32, SC_U8, SC_U64, SC_USIZE
};

static const struct {
	const char *key;
	unsigned width;
	int is_signed;
} scalar_kinds[] = {
	[SC_I8]  = {"i8", 8, 1},   [SC_I16] = {"i16", 16, 1}, [SC_U16] = {"u16", 16, 0},
	[SC_I64] = {"i64", 64, 1}, [SC_F32] = {"f32", 32, 0}, [SC_F64] = {"f64", 64, 0},
	[SC_I32] = {"i32", 32, 1}, [SC_U32] = {"u32", 32, 0}, [SC_U8] = {"u8", 8, 0},
	[SC_U64] = {"u64", 64, 0}, [SC_USIZE] = {"usize", 64, 0}
};

static uint64_t scalar_mask(enum scalar_kind kind)
{
	return UINT64_MAX >> (64 - scalar_kinds[kind].width);
}

static uint64_t scalar_sign(enum scalar_kind kind)
{
	return scalar_kinds[kind].is_signed ? UINT64_C(1) << (scalar_kinds[kind].width - 1) : 0;
}

static uint64_t scalar_bits(enum scalar_kind kind, ouro_v *value)
{
	uint64_t bits;
	if (value == NULL || (value->tag != OURO_TAG_NAT && value->tag != OURO_TAG_BIG_NAT) ||
	    !ouro_nat_to_u64(value, &bits) || bits > scalar_mask(kind)) {
		fprintf(stderr, "ouro run: invalid %s runtime value\n", scalar_kinds[kind].key);
		exit(70);
	}
	return bits;
}

enum scalar_op {
	SC_ADD, SC_SUB, SC_MUL, SC_AND, SC_OR, SC_XOR, SC_SHL, SC_SHR, SC_EQ, SC_LT,
	SC_ADD_CHECKED, SC_SUB_CHECKED, SC_MUL_CHECKED, SC_DIV_CHECKED, SC_REM_CHECKED, SC_FDIV
};

static ouro_v *scalar_checked_arithmetic(enum scalar_op op, uint64_t a, uint64_t b,
					uint64_t mask, uint64_t sign)
{
	uint64_t value, left, right, limit;
	int negative;
	if (op == SC_ADD_CHECKED) {
		value = (a + b) & mask;
		if (sign ? (~(a ^ b) & (a ^ value) & sign) != 0 : a > mask - b)
			return v_nothing();
	} else if (op == SC_SUB_CHECKED) {
		value = (a - b) & mask;
		if (sign ? ((a ^ b) & (a ^ value) & sign) != 0 : a < b)
			return v_nothing();
	} else {
		left = (a & sign) ? (-a & mask) : a;
		right = (b & sign) ? (-b & mask) : b;
		negative = ((a ^ b) & sign) != 0;
		if (op == SC_MUL_CHECKED) {
			limit = sign ? (negative ? sign : sign - 1) : mask;
			if (right && left > limit / right)
				return v_nothing();
			value = left * right;
		} else {
			if (!right || (sign && a == sign && b == mask))
				return v_nothing();
			if (op == SC_DIV_CHECKED)
				value = left / right;
			else {
				value = left % right;
				negative = (a & sign) != 0;
			}
		}
		if (negative)
			value = -value & mask;
	}
	return v_just(ouro_nat_u64(value));
}

static ouro_v *scalar_integer(enum scalar_kind kind, enum scalar_op op, uint64_t left, uint64_t right)
{
	uint64_t mask = scalar_mask(kind), sign = scalar_sign(kind);
	unsigned count;
	switch (op) {
	case SC_ADD: return ouro_nat_u64((left + right) & mask);
	case SC_SUB: return ouro_nat_u64((left - right) & mask);
	case SC_MUL: return ouro_nat_u64((left * right) & mask);
	case SC_AND: return ouro_nat_u64(left & right);
	case SC_OR:  return ouro_nat_u64(left | right);
	case SC_XOR: return ouro_nat_u64(left ^ right);
	case SC_EQ:  return v_bool(left == right);
	case SC_LT:  return v_bool((left ^ sign) < (right ^ sign));
	case SC_SHL: return ouro_nat_u64((left << (right & (scalar_kinds[kind].width - 1))) & mask);
	case SC_SHR:
		count = (unsigned)(right & (scalar_kinds[kind].width - 1));
		return ouro_nat_u64((left >> count) | ((left & sign) ? (mask ^ (mask >> count)) : 0));
	case SC_ADD_CHECKED: case SC_SUB_CHECKED: case SC_MUL_CHECKED:
	case SC_DIV_CHECKED: case SC_REM_CHECKED:
		return scalar_checked_arithmetic(op, left, right, mask, sign);
	default: abort();
	}
}

#if FLT_RADIX != 2 || FLT_MANT_DIG != 24 || FLT_MAX_EXP != 128 || DBL_MANT_DIG != 53 || DBL_MAX_EXP != 1024
#error "Ouro floating words require IEEE binary32 and binary64"
#endif
typedef char ouro_float_widths[(sizeof(float) == sizeof(uint32_t) && sizeof(double) == sizeof(uint64_t)) ? 1 : -1];

static double scalar_float_value(enum scalar_kind kind, uint64_t bits)
{
	if (kind == SC_F32) {
		uint32_t word = (uint32_t)bits;
		float single;
		memcpy(&single, &word, sizeof single);
		return single;
	} else {
		double wide;
		memcpy(&wide, &bits, sizeof wide);
		return wide;
	}
}

static ouro_v *scalar_float_bits(enum scalar_kind kind, double number)
{
	if (kind == SC_F32) {
		float single = (float)number;
		uint32_t word;
		memcpy(&word, &single, sizeof word);
		return ouro_nat_u64(word);
	} else {
		uint64_t word;
		memcpy(&word, &number, sizeof word);
		return ouro_nat_u64(word);
	}
}

static ouro_v *scalar_float(enum scalar_kind kind, enum scalar_op op, uint64_t a, uint64_t b)
{
	double left = scalar_float_value(kind, a), right = scalar_float_value(kind, b);
	double value;
	switch (op) {
	case SC_ADD: value = kind == SC_F32 ? (float)left + (float)right : left + right; break;
	case SC_SUB: value = kind == SC_F32 ? (float)left - (float)right : left - right; break;
	case SC_MUL: value = kind == SC_F32 ? (float)left * (float)right : left * right; break;
	case SC_FDIV:
		if (right == 0.0) {
			uint64_t sign = UINT64_C(1) << (scalar_kinds[kind].width - 1);
			uint64_t infinity = kind == SC_F32 ? UINT32_C(0x7f800000) : UINT64_C(0x7ff0000000000000);
			if ((a & (sign - 1)) > infinity || left == 0.0)
				return ouro_nat_u64(kind == SC_F32 ? UINT32_C(0x7fc00000) : UINT64_C(0x7ff8000000000000));
			return ouro_nat_u64(infinity | ((a ^ b) & sign));
		}
		value = kind == SC_F32 ? (float)left / (float)right : left / right;
		break;
	case SC_EQ: return v_bool(left == right);
	case SC_LT: return v_bool(left < right);
	default: abort();
	}
	return scalar_float_bits(kind, value);
}

static ouro_v *scalar_apply_right(ouro_env *env, ouro_v *value)
{
	enum scalar_kind kind = (enum scalar_kind)ouro_get(env, 2)->n;
	enum scalar_op op = (enum scalar_op)ouro_get(env, 1)->n;
	uint64_t left = scalar_bits(kind, env->v);
	uint64_t right = scalar_bits(op == SC_SHL || op == SC_SHR ? SC_U32 : kind, value);
	if (kind == SC_F32 || kind == SC_F64)
		return scalar_float(kind, op, left, right);
	return scalar_integer(kind, op, left, right);
}

static ouro_v *scalar_apply_left(ouro_env *env, ouro_v *value)
{
	return ouro_clos(scalar_apply_right, ouro_cons(value, env));
}

static ouro_v *scalar_from_nat(ouro_env *env, ouro_v *value)
{
	enum scalar_kind kind = (enum scalar_kind)env->v->n;
	return word_from_nat(value, scalar_mask(kind) ^ scalar_sign(kind));
}

static ouro_v *scalar_literal(ouro_env *env, ouro_v *value)
{
	enum scalar_kind kind = (enum scalar_kind)env->v->n;
	return ouro_nat_u64(ouro_nat_low64(value) & scalar_mask(kind));
}

static ouro_v *scalar_to_nat(ouro_env *env, ouro_v *value)
{
	(void)scalar_bits((enum scalar_kind)env->v->n, value);
	return value;
}

static int scalar_key_part(const char **key, enum scalar_kind *kind)
{
	size_t i;
	for (i = 0; i < sizeof scalar_kinds / sizeof scalar_kinds[0]; i++) {
		size_t length = strlen(scalar_kinds[i].key);
		if (strncmp(*key, scalar_kinds[i].key, length) == 0 && (*key)[length] == '.') {
			*key += length + 1;
			*kind = (enum scalar_kind)i;
			return 1;
		}
	}
	return 0;
}

static int scalar_float_carrier(enum scalar_kind word, enum scalar_kind carrier)
{
	return (word == SC_F32 && carrier == SC_U32) || (word == SC_F64 && carrier == SC_U64);
}

static int scalar_checked_kind(enum scalar_kind word)
{
	return word == SC_I32 || word == SC_U8 || word == SC_U32 || word == SC_U64 || word == SC_USIZE;
}

/* These modes match the checked signatures in compiler/primitive_contracts.ouro. */
static int scalar_conversion_valid(enum scalar_kind from, enum scalar_kind to, const char *mode)
{
	unsigned src = scalar_kinds[from].width, dst = scalar_kinds[to].width;
	if (from == SC_F32 || from == SC_F64 || to == SC_F32 || to == SC_F64) {
		if (strcmp(mode, "float") == 0)
			return from == SC_I32 && (to == SC_F32 || to == SC_F64);
		return strcmp(mode, "reinterpret") == 0 && (scalar_float_carrier(from, to) || scalar_float_carrier(to, from));
	}
	if (strcmp(mode, "checked") == 0)
		return from != to && scalar_checked_kind(from) && scalar_checked_kind(to);
	if (src == dst)
		return strcmp(mode, "reinterpret") == 0;
	if (src > dst)
		return strcmp(mode, "narrow.wrap") == 0;
	return strcmp(mode, scalar_kinds[from].is_signed ? "sext" : "zext") == 0;
}

static ouro_v *scalar_convert(ouro_env *env, ouro_v *value)
{
	enum scalar_kind from = (enum scalar_kind)env->v->n, to = (enum scalar_kind)ouro_get(env, 1)->n;
	uint64_t bits = scalar_bits(from, value);
	uint64_t sign = scalar_sign(from);
	if (from == SC_I32 && (to == SC_F32 || to == SC_F64)) {
		double number = (bits & sign) ? -(double)(UINT64_C(0x100000000) - bits) : (double)bits;
		return scalar_float_bits(to, number);
	}
	if (scalar_kinds[from].width < scalar_kinds[to].width && (bits & sign))
		bits |= ~scalar_mask(from);
	return ouro_nat_u64(bits & scalar_mask(to));
}

static ouro_v *scalar_checked_convert(ouro_env *env, ouro_v *value)
{
	enum scalar_kind from = (enum scalar_kind)env->v->n, to = (enum scalar_kind)ouro_get(env, 1)->n;
	uint64_t bits = scalar_bits(from, value);
	if (bits & scalar_sign(from)) {
		uint64_t magnitude = -bits & scalar_mask(from);
		if (magnitude > scalar_sign(to))
			return v_nothing();
		bits = -magnitude;
	} else if (bits > (scalar_mask(to) ^ scalar_sign(to))) {
		return v_nothing();
	}
	return v_just(ouro_nat_u64(bits & scalar_mask(to)));
}

static ouro_v *scalar_primitive(const char *name)
{
	static const struct {
		const char *integer, *floating;
		enum scalar_op op;
	} ops[] = {
		{"add.wrap", "add", SC_ADD}, {"sub.wrap", "sub", SC_SUB}, {"mul.wrap", "mul", SC_MUL},
		{"and", NULL, SC_AND}, {"or", NULL, SC_OR}, {"xor", NULL, SC_XOR},
		{"shl", NULL, SC_SHL}, {"shr", NULL, SC_SHR}, {"eq", "eq", SC_EQ}, {"lt", "lt", SC_LT},
		{"add.checked", NULL, SC_ADD_CHECKED}, {"sub.checked", NULL, SC_SUB_CHECKED},
		{"mul.checked", NULL, SC_MUL_CHECKED}, {"div.checked", NULL, SC_DIV_CHECKED},
		{"rem.checked", NULL, SC_REM_CHECKED}, {NULL, "div", SC_FDIV}
	};
	enum scalar_kind k;
	size_t i;
	if (strncmp(name, "convert.", 8) == 0) {
		enum scalar_kind from, to;
		ouro_env *env;
		name += 8;
		if (!scalar_key_part(&name, &from) || !scalar_key_part(&name, &to) || !scalar_conversion_valid(from, to, name))
			return NULL;
		env = ouro_cons(ouro_nat(from), ouro_cons(ouro_nat(to), NULL));
		return ouro_clos(strcmp(name, "checked") == 0 ? scalar_checked_convert : scalar_convert, env);
	}
	if (scalar_key_part(&name, &k)) {
		int floating = k == SC_F32 || k == SC_F64;
		const char *suffix = name;
		if (!floating && strcmp(suffix, "literal") == 0)
			return ouro_clos(scalar_literal, ouro_cons(ouro_nat((unsigned long)k), NULL));
		if (!floating && strcmp(suffix, "from_nat.checked") == 0)
			return ouro_clos(scalar_from_nat, ouro_cons(ouro_nat((unsigned long)k), NULL));
		if (!floating && strcmp(suffix, "to_nat.bits") == 0)
			return ouro_clos(scalar_to_nat, ouro_cons(ouro_nat((unsigned long)k), NULL));
		for (i = 0; i < sizeof ops / sizeof ops[0]; i++) {
			const char *op = floating ? ops[i].floating : ops[i].integer;
			if (op && strcmp(suffix, op) == 0) {
				ouro_env *env = ouro_cons(ouro_nat((unsigned long)k), NULL);
				return ouro_clos(scalar_apply_left, ouro_cons(ouro_nat(ops[i].op), env));
			}
		}
	}
	return NULL;
}

static ouro_v *runtime_loop_run(ouro_env *env, ouro_v *unit)
{
	ouro_v *state = ouro_get(env, 2);
	ouro_v *condition = ouro_get(env, 1);
	ouro_v *step = ouro_get(env, 0);
	(void)unit;
	for (;;) {
		ouro_v *test = ouro_apply(ouro_apply(condition, state), v_unit());
		if (word8_value(test) == 0)
			return state;
		state = ouro_apply(ouro_apply(step, state), v_unit());
	}
}

static ouro_v *f_runtime_loop_step(ouro_env *env, ouro_v *step)
{
	return thunk(runtime_loop_run, ouro_cons(step, env));
}

static ouro_v *f_runtime_loop_condition(ouro_env *env, ouro_v *condition)
{
	return ouro_clos(f_runtime_loop_step, ouro_cons(condition, env));
}

static ouro_v *f_runtime_loop(ouro_env *env, ouro_v *initial)
{
	(void)env;
	return ouro_clos(f_runtime_loop_condition, ouro_cons(initial, 0));
}

static ouro_v *stream_write_run(FILE *out, ouro_env *env, ouro_v *u)
{
	char *owned = 0;
	const char *s = string_input_cstr(env->v, &owned);
	(void)u;
	if (s) {
		fputs(s, out);
		fflush(out);
	}
	free(owned);
	return v_unit();
}

static ouro_v *stdout_run(ouro_env *env, ouro_v *u)
{
	return stream_write_run(stdout, env, u);
}

static ouro_v *f_stdout(ouro_env *env, ouro_v *s)
{
	(void)env;
	return thunk(stdout_run, ouro_cons(s, 0));
}

static ouro_v *stderr_run(ouro_env *env, ouro_v *u)
{
	return stream_write_run(stderr, env, u);
}

static ouro_v *f_stderr(ouro_env *env, ouro_v *s)
{
	(void)env;
	return thunk(stderr_run, ouro_cons(s, 0));
}

static ouro_v *stdin_run(ouro_env *env, ouro_v *u)
{
	char buf[8192];
	(void)env;
	(void)u;
	if (fgets(buf, (int)sizeof buf, stdin) == 0)
		return owned_str("");
	{
		size_t n = strlen(buf);
		if (n > 0 && buf[n - 1] == '\n')
			buf[n - 1] = 0;
	}
	return owned_str(buf);
}

static ouro_v *f_stdin(ouro_env *env, ouro_v *u)
{
	(void)env;
	(void)u;
	return stdin_run(0, 0);
}

static ouro_v *exit_run(ouro_env *env, ouro_v *u)
{
	(void)u;
	exit((int)nat_u(env->v));
	return v_unit();
}

static ouro_v *f_exit(ouro_env *env, ouro_v *code)
{
	(void)env;
	io_exit_status = (int)nat_u(code);
	return thunk(exit_run, ouro_cons(code, 0));
}

static ouro_v *argv_run(ouro_env *env, ouro_v *u)
{
	ouro_v *list = ouro_ctor(0, 0, 0);
	int i;
	(void)env;
	(void)u;
	for (i = io_argc - 1; i >= 0; i--)
		list = list_cons_str(io_argv[i], list);
	return list;
}

static ouro_v *f_argv(ouro_env *env, ouro_v *u)
{
	(void)env;
	(void)u;
	return argv_run(0, 0);
}

static ouro_v *env_run(ouro_env *env, ouro_v *u)
{
	char *name = cstr_of(env->v);
	const char *v;
	(void)u;
	if (name == 0)
		return v_nothing();
	v = getenv(name);
	free(name);
	if (v == 0)
		return v_nothing();
	return v_just(owned_str(v));
}

static ouro_v *f_env(ouro_env *env, ouro_v *name)
{
	(void)env;
	return thunk(env_run, ouro_cons(name, 0));
}

static const char *checked_path_text(ouro_v *value, char **owned);

static ouro_v *read_fail(FILE *f, char *buf, const char *phase)
{
	free(buf);
	if (f)
		fclose(f);
	fprintf(stderr, "ouro run: fs_read_file: %s failed\n", phase);
	exit(73);
}

static ouro_v *fs_read_run(ouro_env *env, ouro_v *u)
{
	char *owned_path = 0;
	const char *path;
	FILE *f;
	long len;
	char *buf;
	struct stat info;
	ouro_v *r;
	(void)u;
	sandbox_die("fs_read_file");
	path = checked_path_text(env->v, &owned_path);
	if (path == 0)
		return read_fail(0, 0, "path");
	f = ouro_host_fopen(path, "rb");
	free(owned_path);
	if (f == 0)
		return read_fail(0, 0, "open");
	if (fstat(fileno(f), &info) != 0 || !S_ISREG(info.st_mode))
		return read_fail(f, 0, "regular file");
	if (fseek(f, 0L, SEEK_END) != 0 || (len = ftell(f)) < 0 || len > INT_MAX)
		return read_fail(f, 0, "size");
	if (fseek(f, 0L, SEEK_SET) != 0)
		return read_fail(f, 0, "seek");
	buf = (char *)malloc((unsigned long)len + 1UL);
	if (buf == 0)
		return read_fail(f, 0, "allocation");
	if (len > 0 && fread(buf, 1, (unsigned long)len, f) != (unsigned long)len)
		return read_fail(f, buf, "complete read");
	buf[len] = 0;
	if (fclose(f) != 0)
		return read_fail(0, buf, "close");
	r = ouro_packed((const unsigned char *)buf, (unsigned long)len);
	free(buf);
	return r;
}

static ouro_v *f_fs_read(ouro_env *env, ouro_v *p)
{
	(void)env;
	return thunk(fs_read_run, ouro_cons(p, 0));
}

static ouro_v *fs_read_status_reply(unsigned long status, ouro_v *body)
{
	ouro_v *fields[2];
	fields[0] = ouro_nat(status);
	fields[1] = body;
	return ouro_ctor(0, 2, fields);
}

static int fs_read_errno(void)
{
	return errno > 0 ? errno : EIO;
}

static ouro_v *fs_read_status_error(FILE *f, char *buf, int status)
{
	free(buf);
	if (f && fclose(f) != 0)
		return read_fail(0, 0, "close");
	return fs_read_status_reply((unsigned long)status, ouro_packed((const unsigned char *)"", 0));
}

static ouro_v *fs_read_status_run(ouro_env *env, ouro_v *u)
{
	char *owned_path = 0;
	const char *path;
	FILE *f;
	long len;
	char *buf;
	size_t offset, actual;
	struct stat info;
	ouro_v *body;
	int status;
#ifdef _WIN32
	wchar_t *wide_path = 0;
#endif
	(void)u;
	sandbox_die("fs_read_file_status");
	path = checked_path_text(env->v, &owned_path);
	if (path == 0)
		return read_fail(0, 0, "path");
#ifdef _WIN32
	if (ouro_host_wide_path(path, &wide_path) != ERROR_SUCCESS) {
		free(wide_path);
		return read_fail(0, owned_path, "path");
	}
	errno = 0;
	f = _wfopen(wide_path, L"rb");
	status = fs_read_errno();
	free(wide_path);
#else
	errno = 0;
	f = ouro_host_fopen(path, "rb");
	status = fs_read_errno();
#endif
	free(owned_path);
	if (f == 0)
		return fs_read_status_error(0, 0, status);
	errno = 0;
	if (fstat(fileno(f), &info) != 0)
		return fs_read_status_error(f, 0, fs_read_errno());
	if (!S_ISREG(info.st_mode))
		return fs_read_status_error(f, 0, EINVAL);
	errno = 0;
	if (fseek(f, 0L, SEEK_END) != 0)
		return fs_read_status_error(f, 0, fs_read_errno());
	errno = 0;
	len = ftell(f);
	if (len < 0)
		return fs_read_status_error(f, 0, fs_read_errno());
	if (len > INT_MAX)
		return fs_read_status_error(f, 0, EFBIG);
	errno = 0;
	if (fseek(f, 0L, SEEK_SET) != 0)
		return fs_read_status_error(f, 0, fs_read_errno());
	buf = (char *)malloc((unsigned long)len + 1UL);
	if (buf == 0)
		return read_fail(f, 0, "allocation");
	for (offset = 0; offset < (size_t)len; offset += actual) {
		errno = 0;
		actual = fread(buf + offset, 1, (size_t)len - offset, f);
		if (ferror(f) || actual == 0)
			return fs_read_status_error(f, buf, fs_read_errno());
	}
	buf[len] = 0;
	if (fclose(f) != 0)
		return read_fail(0, buf, "close");
	body = ouro_packed((const unsigned char *)buf, (unsigned long)len);
	free(buf);
	return fs_read_status_reply(0, body);
}

static ouro_v *f_fs_read_status(ouro_env *env, ouro_v *p)
{
	(void)env;
	return thunk(fs_read_status_run, ouro_cons(p, 0));
}

/* Scratch files may live below an untrusted workspace.  Open the final path
   without following a link so a write cannot be redirected outside it. */
static FILE *open_write_file(const char *path)
{
#ifdef _WIN32
	HANDLE h;
	FILE_ATTRIBUTE_TAG_INFO info;
	int fd;
	FILE *f;

	h = CreateFileA(path, GENERIC_WRITE, 0, NULL, OPEN_ALWAYS,
	    FILE_ATTRIBUTE_NORMAL | FILE_FLAG_OPEN_REPARSE_POINT, NULL);
	if (h == INVALID_HANDLE_VALUE)
		return 0;
	if (!GetFileInformationByHandleEx(h, FileAttributeTagInfo, &info,
	        sizeof info) || (info.FileAttributes & FILE_ATTRIBUTE_REPARSE_POINT)) {
		CloseHandle(h);
		return 0;
	}
	if (SetFilePointer(h, 0, NULL, FILE_BEGIN) == INVALID_SET_FILE_POINTER &&
	    GetLastError() != NO_ERROR) {
		CloseHandle(h);
		return 0;
	}
	if (!SetEndOfFile(h)) {
		CloseHandle(h);
		return 0;
	}
	fd = _open_osfhandle((intptr_t)h, _O_WRONLY | _O_BINARY);
	if (fd < 0) {
		CloseHandle(h);
		return 0;
	}
	f = _fdopen(fd, "wb");
	if (f == 0)
		_close(fd);
	return f;
#else
	int fd;
	FILE *f;

	fd = open(path, O_WRONLY | O_CREAT | O_TRUNC | O_NOFOLLOW, 0666);
	if (fd < 0)
		return 0;
	f = fdopen(fd, "wb");
	if (f == 0)
		close(fd);
	return f;
#endif
}

static ouro_v *write_fail(FILE *f, char *path, const char *phase)
{
	if (f && fclose(f) != 0)
		phase = "close";
	free(path);
	fprintf(stderr, "ouro run: fs_write_file: %s failed\n", phase);
	exit(73);
}

static ouro_v *fs_write_run(ouro_env *env, ouro_v *u)
{
	char *path;
	FILE *f;
	(void)u;
	sandbox_die("fs_write_file");
	path = cstr_of(env->next->v);
	if (path == 0)
		return write_fail(0, 0, "path");
	f = open_write_file(path);
	if (f == 0)
		return write_fail(0, path, "open");
	if (write_value_bytes(f, env->v) != 0 || ferror(f))
		return write_fail(f, path, "complete write");
	if (fclose(f) != 0)
		return write_fail(0, path, "close");
	free(path);
	return v_unit();
}

static ouro_v *f_fs_write_c(ouro_env *env, ouro_v *content)
{
	return thunk(fs_write_run, ouro_cons(content, env));
}

static ouro_v *f_fs_write_p(ouro_env *env, ouro_v *p)
{
	(void)env;
	return ouro_clos(f_fs_write_c, ouro_cons(p, 0));
}

#ifdef _WIN32
static DWORD path_attributes(ouro_v *value)
{
	char *owned_path = 0;
	const char *path = checked_path_text(value, &owned_path);
	wchar_t *wide = 0;
	DWORD attributes = INVALID_FILE_ATTRIBUTES;
	if (path != 0 && ouro_host_wide_path(path, &wide) == ERROR_SUCCESS)
		attributes = GetFileAttributesW(wide);
	free(wide);
	free(owned_path);
	return attributes;
}
#else
static int path_stat(ouro_env *env, struct stat *st)
{
	char *path = cstr_of(env->v);
	int ok = path != 0 && stat(path, st) == 0;
	free(path);
	return ok;
}
#endif

static ouro_v *fs_exists_run(ouro_env *env, ouro_v *u)
{
#ifndef _WIN32
	struct stat st;
#endif
	(void)u;
	sandbox_die("fs_exists");
#ifdef _WIN32
	return v_bool(path_attributes(env->v) != INVALID_FILE_ATTRIBUTES);
#else
	return v_bool(path_stat(env, &st));
#endif
}

static ouro_v *f_fs_exists(ouro_env *env, ouro_v *p)
{
	(void)env;
	return thunk(fs_exists_run, ouro_cons(p, 0));
}

static ouro_v *fs_is_dir_run(ouro_env *env, ouro_v *u)
{
#ifdef _WIN32
	DWORD attributes;
#else
	struct stat st;
#endif
	(void)u;
	sandbox_die("fs_is_dir");
#ifdef _WIN32
	attributes = path_attributes(env->v);
	return v_bool(attributes != INVALID_FILE_ATTRIBUTES &&
	    (attributes & FILE_ATTRIBUTE_DIRECTORY) != 0);
#else
	return v_bool(path_stat(env, &st) && S_ISDIR(st.st_mode));
#endif
}

static ouro_v *f_fs_is_dir(ouro_env *env, ouro_v *p)
{
	(void)env;
	return thunk(fs_is_dir_run, ouro_cons(p, 0));
}

/* No-follow path kind used by security-sensitive tree walkers.
   0 = missing/error, 1 = regular file, 2 = directory, 3 = link/reparse/other. */
static unsigned long path_kind(const char *path)
{
#ifdef _WIN32
	DWORD attrs;
	if (path == 0 || path[0] == 0)
		return 0UL;
	attrs = GetFileAttributesA(path);
	if (attrs == INVALID_FILE_ATTRIBUTES)
		return 0UL;
	if ((attrs & FILE_ATTRIBUTE_REPARSE_POINT) != 0)
		return 3UL;
	if ((attrs & FILE_ATTRIBUTE_DIRECTORY) != 0)
		return 2UL;
	return 1UL;
#else
	struct stat st;
	if (path == 0 || path[0] == 0 || lstat(path, &st) != 0)
		return 0UL;
	if (S_ISREG(st.st_mode))
		return 1UL;
	if (S_ISDIR(st.st_mode))
		return 2UL;
	return 3UL;
#endif
}

static ouro_v *fs_kind_run(ouro_env *env, ouro_v *u)
{
	char *path;
	unsigned long kind;
	(void)u;
	sandbox_die("fs_kind");
	path = cstr_of(env->v);
	kind = path_kind(path);
	free(path);
	return ouro_nat(kind);
}

static ouro_v *f_fs_kind(ouro_env *env, ouro_v *p)
{
	(void)env;
	return thunk(fs_kind_run, ouro_cons(p, 0));
}

static char *canonical_path(const char *path)
{
#ifdef _WIN32
	HANDLE h;
	DWORD need;
	char *raw;
	char *out;
	const char *start;
	if (path == 0 || path[0] == 0)
		return 0;
	h = CreateFileA(path, FILE_READ_ATTRIBUTES,
		FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, NULL,
		OPEN_EXISTING, FILE_FLAG_BACKUP_SEMANTICS, NULL);
	if (h == INVALID_HANDLE_VALUE)
		return 0;
	need = GetFinalPathNameByHandleA(h, NULL, 0,
		FILE_NAME_NORMALIZED | VOLUME_NAME_DOS);
	if (need == 0) {
		CloseHandle(h);
		return 0;
	}
	raw = (char *)malloc((size_t)need + 1U);
	if (raw == 0) {
		CloseHandle(h);
		return 0;
	}
	if (GetFinalPathNameByHandleA(h, raw, need + 1U,
		    FILE_NAME_NORMALIZED | VOLUME_NAME_DOS) == 0) {
		free(raw);
		CloseHandle(h);
		return 0;
	}
	CloseHandle(h);
	start = raw;
	if (strncmp(raw, "\\\\?\\UNC\\", 8) == 0) {
		size_t n = strlen(raw + 8);
		out = (char *)malloc(n + 3U);
		if (out != 0) {
			out[0] = '/';
			out[1] = '/';
			memcpy(out + 2, raw + 8, n + 1U);
		}
		free(raw);
		if (out != 0)
			slash_path(out);
		return out;
	}
	if (strncmp(raw, "\\\\?\\", 4) == 0)
		start = raw + 4;
	out = _strdup(start);
	free(raw);
	if (out != 0)
		slash_path(out);
	return out;
#else
	if (path == 0 || path[0] == 0)
		return 0;
	return realpath(path, NULL);
#endif
}

static ouro_v *fs_realpath_run(ouro_env *env, ouro_v *u)
{
	char *path;
	char *resolved;
	ouro_v *result;
	(void)u;
	sandbox_die("fs_realpath");
	path = cstr_of(env->v);
	resolved = canonical_path(path);
	result = owned_str(resolved != 0 ? resolved : "");
	free(resolved);
	free(path);
	return result;
}

static ouro_v *f_fs_realpath(ouro_env *env, ouro_v *p)
{
	(void)env;
	return thunk(fs_realpath_run, ouro_cons(p, 0));
}

static ouro_v *fs_list_run(ouro_env *env, ouro_v *u)
{
	char *path;
	DIR *d;
	struct dirent *e;
	ouro_v *list;
	(void)u;
	sandbox_die("fs_list_dir");
	path = cstr_of(env->v);
	list = ouro_ctor(0, 0, 0);
	if (path == 0)
		return list;
	d = opendir(path);
	free(path);
	if (d == 0)
		return list;
	while ((e = readdir(d)) != 0) {
		if (strcmp(e->d_name, ".") == 0 || strcmp(e->d_name, "..") == 0)
			continue;
		list = list_cons_str(e->d_name, list);
	}
	closedir(d);
	return list;
}

static ouro_v *f_fs_list(ouro_env *env, ouro_v *p)
{
	(void)env;
	return thunk(fs_list_run, ouro_cons(p, 0));
}

static ouro_v *fs_listable_run(ouro_env *env, ouro_v *u)
{
	char *path;
	DIR *dir;
	int ok = 0;
	(void)u;
	sandbox_die("fs_listable");
	path = cstr_of(env->v);
	if (path != 0) {
		dir = opendir(path);
		if (dir != 0) {
			ok = 1;
			closedir(dir);
		}
	}
	free(path);
	return v_bool(ok);
}

static ouro_v *f_fs_listable(ouro_env *env, ouro_v *p)
{
	(void)env;
	return thunk(fs_listable_run, ouro_cons(p, 0));
}

static ouro_v *time_run(ouro_env *env, ouro_v *u)
{
	char buf[32];
	(void)env;
	(void)u;
	snprintf(buf, sizeof buf, "%ld000", (long)time(0));
	return owned_str(buf);
}

static ouro_v *f_managed_requested_bytes_unavailable(ouro_env *env, ouro_v *u)
{
	(void)env;
	(void)u;
	return v_nothing();
}

static ouro_v *f_time(ouro_env *env, ouro_v *u)
{
	(void)env;
	(void)u;
	return time_run(0, 0);
}

static const char *flat_string_bytes(ouro_v *value)
{
	if (value != 0 && (value->tag == OURO_TAG_BYTES || value->tag == OURO_TAG_STR) &&
	    value->n >= 0)
		return value->u.s;
	return 0;
}

static const char *checked_string_input_bytes(ouro_v *value, unsigned long *len, char **owned)
{
	const char *bytes = flat_string_bytes(value);
	if (bytes != 0) {
		*len = (unsigned long)value->n;
		return bytes;
	}
	*owned = flatten_codes(value, len, 1);
	return *owned;
}

static const char *string_input_cstr(ouro_v *value, char **owned)
{
	/* Packed buffers and their suffix views carry a trailing NUL. */
	const char *bytes = flat_string_bytes(value);
	if (bytes != 0)
		return bytes;
	*owned = cstr_of(value);
	return *owned;
}

static ouro_v *str_concat(ouro_env *env, ouro_v *b)
{
	unsigned long an = 0;
	unsigned long bn = 0;
	char *owned_a = 0;
	char *owned_b = 0;
	const char *as = checked_string_input_bytes(env->v, &an, &owned_a);
	const char *bs = checked_string_input_bytes(b, &bn, &owned_b);
	ouro_v *r = ouro_packed_concat(as, an, bs, bn);
	free(owned_a);
	free(owned_b);
	if (r == 0) {
		fputs("ouro run: string concatenation exceeds host capacity\n", stderr);
		exit(70);
	}
	return r;
}

static ouro_v *f_str_concat(ouro_env *env, ouro_v *a)
{
	(void)env;
	return ouro_clos(str_concat, ouro_cons(a, 0));
}

static ouro_v *f_str_length(ouro_env *env, ouro_v *s)
{
	unsigned long length = 0;
	char *owned = 0;
	const char *bytes = checked_string_input_bytes(s, &length, &owned);
	(void)env;
	if (bytes == 0)
		return ouro_nat(0);
	if (owned != 0)
		free(owned);
	return ouro_nat(length);
}

static ouro_v *str_byte_at_run(ouro_env *env, ouro_v *index_v)
{
	unsigned long index = nat_u(index_v);
	unsigned long length = 0;
	unsigned long value = 0UL;
	char *owned = 0;
	const char *bytes = checked_string_input_bytes(env->v, &length, &owned);
	if (bytes != 0 && index < length)
		value = (unsigned char)bytes[index];
	if (owned != 0)
		free(owned);
	return ouro_nat(value);
}

static ouro_v *f_str_byte_at(ouro_env *env, ouro_v *s)
{
	(void)env;
	return ouro_clos(str_byte_at_run, ouro_cons(s, 0));
}

static ouro_v *str_sum_u32_le_run(ouro_env *env, ouro_v *count_v)
{
	ouro_v *source = ouro_get(env, 1);
	const unsigned char *bytes;
	char *owned = 0;
	unsigned long length = 0;
	uint64_t start;
	uint64_t count;
	uint32_t sum = 0;

	if (!ouro_nat_to_u64(ouro_get(env, 0), &start) ||
	    !ouro_nat_to_u64(count_v, &count) || (count != 0 && start % 4U != 0))
		return v_nothing();
	bytes = (const unsigned char *)checked_string_input_bytes(source, &length, &owned);
	if (bytes == 0 || start > length || count > (length - start) / 4U) {
		free(owned);
		return v_nothing();
	}
	bytes += (size_t)start;
#ifdef __SSE2__
	if (count >= 4U) {
		__m128i lanes = _mm_setzero_si128();
		do {
			__m128i words;
			/* A packed suffix can start at an unaligned address. */
			memcpy(&words, bytes, sizeof words);
			lanes = _mm_add_epi32(lanes, words);
			bytes += sizeof words;
			count -= 4U;
		} while (count >= 4U);
		lanes = _mm_add_epi32(lanes, _mm_srli_si128(lanes, 8));
		lanes = _mm_add_epi32(lanes, _mm_srli_si128(lanes, 4));
		sum = (uint32_t)_mm_cvtsi128_si32(lanes);
	}
#endif
	for (; count != 0; count--, bytes += 4U) {
		uint32_t word = (uint32_t)bytes[0] | ((uint32_t)bytes[1] << 8) |
				((uint32_t)bytes[2] << 16) | ((uint32_t)bytes[3] << 24);
		sum += word;
	}
	free(owned);
	return v_just(ouro_nat_u64(sum));
}

static ouro_v *f_str_sum_u32_le_start(ouro_env *env, ouro_v *start)
{
	return ouro_clos(str_sum_u32_le_run, ouro_cons(start, env));
}

static ouro_v *f_str_sum_u32_le(ouro_env *env, ouro_v *source)
{
	(void)env;
	return ouro_clos(f_str_sum_u32_le_start, ouro_cons(source, 0));
}

/* Older generated C calls this host ABI directly. The returned Pair is
   (Maybe String, next byte). */
static ouro_v *json_string_parse_run(ouro_env *env, ouro_v *index_v)
{
	ouro_v *value_v = env->v;
	char *owned = 0;
	const unsigned char *s;
	unsigned long len;
	unsigned long i = nat_u(index_v);
	unsigned long failure = i;
	unsigned char *out = 0;
	unsigned long used = 0;
	ouro_v *fields[2];
	int ok = 0;

	if (value_v != 0 &&
	    (value_v->tag == OURO_TAG_STR || value_v->tag == OURO_TAG_BYTES) &&
	    value_v->u.s != 0 && value_v->n >= 0) {
		s = (const unsigned char *)value_v->u.s;
		len = (unsigned long)value_v->n;
	} else {
		owned = cstr_of(value_v);
		if (owned == 0) {
			fields[0] = v_nothing();
			fields[1] = ouro_nat(i);
			return ouro_ctor(0, 2, fields);
		}
		s = (const unsigned char *)owned;
		len = (unsigned long)strlen(owned);
	}
	if (i >= len || s[i] != '"')
		goto done;
	i++;
	out = (unsigned char *)malloc(len - i + 1UL);
	if (out == 0)
		goto done;
	while (i < len) {
		unsigned char c = s[i++];
		failure = i - 1UL;
		if (c == '"') {
			ok = 1;
			failure = i;
			break;
		}
		if (c < 0x20U)
			goto done;
		if (c == '\\') {
			if (i >= len)
				goto done;
			failure = i;
			c = s[i++];
			switch (c) {
			case '"': case '\\': case '/': break;
			case 'b': c = 8U; break;
			case 'f': c = 12U; break;
			case 'n': c = 10U; break;
			case 'r': c = 13U; break;
			case 't': c = 9U; break;
			default: goto done;
			}
		}
		out[used++] = c;
	}
done:
	if (ok) {
		out[used] = 0;
		fields[0] = v_just(owned_str((const char *)out));
		fields[1] = ouro_nat(failure);
	} else {
		fields[0] = v_nothing();
		fields[1] = ouro_nat(failure);
	}
	free(out);
	free(owned);
	return ouro_ctor(0, 2, fields);
}

static ouro_v *f_json_string_parse(ouro_env *env, ouro_v *s)
{
	(void)env;
	return ouro_clos(json_string_parse_run, ouro_cons(s, 0));
}

static ouro_v *f_str_eq_b(ouro_env *env, ouro_v *b)
{
	unsigned long an = 0;
	unsigned long bn = 0;
	char *owned_a = 0;
	char *owned_b = 0;
	const char *as = checked_string_input_bytes(env->v, &an, &owned_a);
	const char *bs = checked_string_input_bytes(b, &bn, &owned_b);
	int eq = as != 0 && bs != 0 && an == bn && memcmp(as, bs, (size_t)an) == 0;
	if (owned_a != 0)
		free(owned_a);
	if (owned_b != 0)
		free(owned_b);
	return v_bool(eq);
}

static ouro_v *f_str_eq(ouro_env *env, ouro_v *a)
{
	(void)env;
	return ouro_clos(f_str_eq_b, ouro_cons(a, 0));
}

static const char *string_find_bytes(const char *s, size_t size, const char *pat, size_t width)
{
	const char *limit;
	const char *candidate = s;
	if (width == 0)
		return s;
	if (width > size)
		return 0;
	if (width == 1)
		return (const char *)memchr(s, (unsigned char)pat[0], size);
	limit = s + (size - width + 1U);
	while ((candidate = (const char *)memchr(candidate, (unsigned char)pat[0],
						 (size_t)(limit - candidate))) != 0) {
		if (memcmp(candidate + 1, pat + 1, width - 1U) == 0)
			return candidate;
		candidate++;
	}
	return 0;
}

static const char *require_string_input_bytes(ouro_v *value, unsigned long *len, char **owned)
{
	const char *bytes = checked_string_input_bytes(value, len, owned);
	if (bytes == 0) {
		fputs("ouro run: cannot read string bytes\n", stderr);
		exit(70);
	}
	return bytes;
}

static ouro_v *str_starts_run(ouro_env *env, ouro_v *pre_v)
{
	unsigned long size, width;
	char *owned_s = 0;
	char *owned_pre = 0;
	const char *s = require_string_input_bytes(env->v, &size, &owned_s);
	const char *pre = require_string_input_bytes(pre_v, &width, &owned_pre);
	int ok = width <= size && memcmp(s, pre, width) == 0;
	free(owned_s);
	free(owned_pre);
	return v_bool(ok);
}

static ouro_v *f_str_starts(ouro_env *env, ouro_v *s)
{
	(void)env;
	return ouro_clos(str_starts_run, ouro_cons(s, 0));
}

static ouro_v *str_ends_run(ouro_env *env, ouro_v *suf_v)
{
	unsigned long size, width;
	char *owned_s = 0;
	char *owned_suf = 0;
	const char *s = require_string_input_bytes(env->v, &size, &owned_s);
	const char *suf = require_string_input_bytes(suf_v, &width, &owned_suf);
	int ok = width <= size && memcmp(s + (size - width), suf, width) == 0;
	free(owned_s);
	free(owned_suf);
	return v_bool(ok);
}

static ouro_v *f_str_ends(ouro_env *env, ouro_v *s)
{
	(void)env;
	return ouro_clos(str_ends_run, ouro_cons(s, 0));
}

static int string_find_value(ouro_v *input, ouro_v *pattern, unsigned long *offset)
{
	unsigned long size = 0;
	unsigned long width = 0;
	char *owned_s = 0;
	char *owned_pat = 0;
	const char *s = require_string_input_bytes(input, &size, &owned_s);
	const char *pat = require_string_input_bytes(pattern, &width, &owned_pat);
	const char *found = string_find_bytes(s, size, pat, width);
	int ok = found != 0;
	if (ok && offset != 0)
		*offset = (unsigned long)(found - s);
	free(owned_s);
	free(owned_pat);
	return ok;
}

static ouro_v *str_contains_run(ouro_env *env, ouro_v *pat_v)
{
	return v_bool(string_find_value(env->v, pat_v, 0));
}

static ouro_v *f_str_contains(ouro_env *env, ouro_v *s)
{
	(void)env;
	return ouro_clos(str_contains_run, ouro_cons(s, 0));
}

static ouro_v *str_index_run(ouro_env *env, ouro_v *pat_v)
{
	unsigned long offset;
	return string_find_value(env->v, pat_v, &offset) ? v_just(ouro_nat(offset)) : v_nothing();
}

static ouro_v *f_str_index(ouro_env *env, ouro_v *s)
{
	(void)env;
	return ouro_clos(str_index_run, ouro_cons(s, 0));
}

static ouro_v *string_list_cons_slice(const char *s, size_t start, size_t end,
				       ouro_v *tail)
{
	ouro_v *cell[2];
	if (end - start > INT_MAX) {
		fputs("ouro run: string segment exceeds host capacity\n", stderr);
		exit(70);
	}
	cell[0] = ouro_str_copy_prefix(s + start, (unsigned long)(end - start));
	cell[1] = tail;
	return ouro_ctor(1, 2, cell);
}

static ouro_v *str_split_run(ouro_env *env, ouro_v *sep_v)
{
	unsigned long size;
	char *owned = 0;
	const char *s = require_string_input_bytes(env->v, &size, &owned);
	uint64_t sep;
	ouro_v *list = ouro_ctor(0, 0, 0);
	size_t end = size;
	size_t i;
	if (!ouro_nat_to_u64(sep_v, &sep)) {
		/* A successor chain can push a packed Nat past UINT64_MAX. */
		while (sep_v != 0 && sep_v->tag == 1 && sep_v->n == 1)
			sep_v = OURO_F(sep_v, 0);
		if (sep_v == 0 || sep_v->tag != OURO_TAG_BIG_NAT || sep_v->n < 2) {
			fputs("ouro run: invalid string split separator\n", stderr);
			exit(70);
		}
		sep = UINT8_MAX + 1U;
	}
	if (sep <= UINT8_MAX) {
		for (i = end; i > 0; i--) {
			if ((unsigned char)s[i - 1] == sep) {
				list = string_list_cons_slice(s, i, end, list);
				end = i - 1;
			}
		}
	}
	list = string_list_cons_slice(s, 0, end, list);
	free(owned);
	return list;
}

static ouro_v *f_str_split(ouro_env *env, ouro_v *s)
{
	(void)env;
	return ouro_clos(str_split_run, ouro_cons(s, 0));
}

static ouro_v *str_replace_run(ouro_env *env, ouro_v *rep_v)
{
	unsigned long s_len, pat_len, rep_len;
	char *owned_s = 0;
	char *owned_pat = 0;
	char *owned_rep = 0;
	const char *s = require_string_input_bytes(ouro_get(env, 1), &s_len, &owned_s);
	const char *pat = require_string_input_bytes(ouro_get(env, 0), &pat_len, &owned_pat);
	const char *rep = require_string_input_bytes(rep_v, &rep_len, &owned_rep);
	size_t count = 0;
	size_t out_len = s_len;
	const char *end = s + s_len;
	const char *scan;
	const char *found;
	char *out;
	char *dst;
	ouro_v *result;
	if (pat_len != 0) {
		for (scan = s; (found = string_find_bytes(scan, (size_t)(end - scan), pat, pat_len)) != 0;
		     scan = found + pat_len)
			count++;
	}
	if (rep_len > pat_len && count != 0) {
		size_t growth = rep_len - pat_len;
		if (s_len > INT_MAX || count > ((size_t)INT_MAX - s_len) / growth)
			goto too_long;
		out_len += count * growth;
	} else if (pat_len > rep_len) {
		out_len -= count * (pat_len - rep_len);
	}
	if (out_len > INT_MAX)
		goto too_long;
	if (count == 0) {
		result = ouro_str_copy_prefix(s, s_len);
		goto done;
	}
	out = (char *)malloc(out_len + 1U);
	if (out == 0) {
		fputs("ouro run: string replacement allocation failed\n", stderr);
		exit(70);
	}
	dst = out;
	scan = s;
	while ((found = string_find_bytes(scan, (size_t)(end - scan), pat, pat_len)) != 0) {
		size_t prefix_len = (size_t)(found - scan);
		memcpy(dst, scan, prefix_len);
		dst += prefix_len;
		memcpy(dst, rep, rep_len);
		dst += rep_len;
		scan = found + pat_len;
	}
	memcpy(dst, scan, (size_t)(end - scan));
	result = ouro_str_copy_prefix(out, (unsigned long)out_len);
	free(out);
done:
	free(owned_s);
	free(owned_pat);
	free(owned_rep);
	return result;
too_long:
	fputs("ouro run: string replacement exceeds host capacity\n", stderr);
	exit(70);
}

static ouro_v *f_str_replace_pat(ouro_env *env, ouro_v *pat)
{
	return ouro_clos(str_replace_run, ouro_cons(pat, env));
}

static ouro_v *f_str_replace(ouro_env *env, ouro_v *s)
{
	(void)env;
	return ouro_clos(f_str_replace_pat, ouro_cons(s, 0));
}

static ouro_v *str_le_run(ouro_env *env, ouro_v *b_v)
{
	unsigned long an = 0;
	unsigned long bn = 0;
	char *owned_a = 0;
	char *owned_b = 0;
	const char *a = checked_string_input_bytes(env->v, &an, &owned_a);
	const char *b = checked_string_input_bytes(b_v, &bn, &owned_b);
	int ordered = 0;
	if (a != 0 && b != 0) {
		size_t prefix = (size_t)(an < bn ? an : bn);
		int order = memcmp(a, b, prefix);
		ordered = order < 0 || (order == 0 && an <= bn);
	}
	if (owned_a != 0)
		free(owned_a);
	if (owned_b != 0)
		free(owned_b);
	return v_bool(ordered);
}

static ouro_v *f_str_le(ouro_env *env, ouro_v *a)
{
	(void)env;
	return ouro_clos(str_le_run, ouro_cons(a, 0));
}

static int string_ws(unsigned char c)
{
	return c == 32U || c == 9U || c == 10U || c == 13U;
}

static ouro_v *f_str_tokens(ouro_env *env, ouro_v *s_v)
{
	unsigned long size;
	char *owned = 0;
	const char *s = require_string_input_bytes(s_v, &size, &owned);
	ouro_v *list = ouro_ctor(0, 0, 0);
	size_t i = size;
	(void)env;
	while (i > 0) {
		size_t end;
		while (i > 0 && string_ws((unsigned char)s[i - 1]))
			i--;
		end = i;
		while (i > 0 && !string_ws((unsigned char)s[i - 1]))
			i--;
		if (end > i)
			list = string_list_cons_slice(s, i, end, list);
	}
	free(owned);
	return list;
}

static ouro_v *str_slice_run(ouro_env *env, ouro_v *len_v)
{
	/* env = [start, s]; an overlong slice ends at the final byte. */
	ouro_v *source = ouro_get(env, 1);
	unsigned long have = 0;
	unsigned long start = nat_u(ouro_get(env, 0));
	unsigned long want = nat_u(len_v);
	char *owned = 0;
	const char *data = checked_string_input_bytes(source, &have, &owned);
	ouro_v *r;
	if (data == 0) {
		fputs("ouro run: string slice allocation failed\n", stderr);
		exit(70);
	}
	if (start >= have) {
		free(owned);
		return owned_str("");
	}
	if (source->tag == OURO_TAG_BYTES && want >= have - start)
		return ouro_packed_suffix(source, start);
	if (want > have - start)
		want = have - start;
	r = ouro_packed((const unsigned char *)data + start, want);
	free(owned);
	return r;
}

static ouro_v *f_str_slice_start(ouro_env *env, ouro_v *start)
{
	return ouro_clos(str_slice_run, ouro_cons(start, env));
}

static ouro_v *f_str_slice(ouro_env *env, ouro_v *s)
{
	(void)env;
	return ouro_clos(f_str_slice_start, ouro_cons(s, 0));
}

static ouro_v *f_str_of_nat(ouro_env *env, ouro_v *n)
{
	(void)env;
	return ouro_nat_decimal(n);
}

static ouro_v *f_str_to_codes(ouro_env *env, ouro_v *s)
{
	unsigned long length = 0;
	char *owned = 0;
	const char *bytes = checked_string_input_bytes(s, &length, &owned);
	ouro_v *r;
	(void)env;
	if (bytes == 0)
		return ouro_ctor(0, 0, 0);
	/* The packed representation already supports List Nat operations. */
	if (s->tag == OURO_TAG_BYTES)
		return s;
	r = ouro_packed((const unsigned char *)bytes, length);
	if (owned != 0)
		free(owned);
	return r;
}

static ouro_v *f_str_of_codes(ouro_env *env, ouro_v *xs)
{
	unsigned long len = 0;
	char *p;
	ouro_v *r;
	(void)env;
	if (xs != 0 && xs->tag == OURO_TAG_BYTES && flat_string_bytes(xs) != 0)
		return xs;
	p = codes_to_cstr(xs, &len);
	if (p == 0)
		return ouro_packed((const unsigned char *)"", 0);
	r = ouro_packed((const unsigned char *)p, len);
	free(p);
	return r;
}

static int mkdir_one(const char *path)
{
#ifdef _WIN32
	return mkdir(path);
#else
	return mkdir(path, 0777);
#endif
}

static void mkdir_p(const char *path)
{
	char buf[4096];
	size_t n = strlen(path);
	size_t i;
	if (n == 0 || n >= sizeof buf)
		return;
	memcpy(buf, path, n + 1);
	for (i = 1; i < n; i++) {
		if (buf[i] != '/' && buf[i] != '\\')
			continue;
		buf[i] = 0;
		mkdir_one(buf);
		buf[i] = path[i];
	}
	mkdir_one(buf);
}

static ouro_v *fs_mkdir_run(ouro_env *env, ouro_v *u)
{
	char *path;
	(void)u;
	sandbox_die("fs_mkdir");
	path = cstr_of(env->v);
	if (path != 0) {
		mkdir_p(path);
		free(path);
	}
	return v_unit();
}

static ouro_v *f_fs_mkdir(ouro_env *env, ouro_v *p)
{
	(void)env;
	return thunk(fs_mkdir_run, ouro_cons(p, 0));
}

static ouro_v *fs_remove_run(ouro_env *env, ouro_v *u)
{
	char *path;
	(void)u;
	sandbox_die("fs_remove");
	path = cstr_of(env->v);
	if (path != 0) {
		if (remove(path) != 0)
			rmdir(path);
		free(path);
	}
	return v_unit();
}

static ouro_v *f_fs_remove(ouro_env *env, ouro_v *p)
{
	(void)env;
	return thunk(fs_remove_run, ouro_cons(p, 0));
}

static const char *host_temp_dir(void)
{
	const char *tmp = getenv("TMPDIR");
#ifdef _WIN32
	/* Git Bash exports TMPDIR=/tmp; native PE programs cannot use it. */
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

/* Create a private, previously nonexistent scratch file in an existing
   directory.  Its path is passed to a child tool, so the file remains named
   until the caller removes it. */
static char *create_private_temp_file_in(const char *tmp)
{
	char path[4096];
	if (tmp == 0 || tmp[0] == 0)
		return 0;
#ifdef _WIN32
	static LONG sequence;
	unsigned long attempt;
	for (attempt = 0; attempt < 256UL; attempt++) {
		LARGE_INTEGER ticks;
		HANDLE h;
		QueryPerformanceCounter(&ticks);
		snprintf(path, sizeof path, "%s/ouro_tmp_%lu_%lx_%lx",
			 tmp, (unsigned long)GetCurrentProcessId(),
			 (unsigned long)ticks.LowPart,
			 (unsigned long)InterlockedIncrement(&sequence));
		slash_path(path);
		h = CreateFileA(path, GENERIC_READ | GENERIC_WRITE, 0, NULL,
			CREATE_NEW, FILE_ATTRIBUTE_TEMPORARY, NULL);
		if (h != INVALID_HANDLE_VALUE) {
			CloseHandle(h);
			return _strdup(path);
		}
		if (GetLastError() != ERROR_FILE_EXISTS &&
		    GetLastError() != ERROR_ALREADY_EXISTS)
			return 0;
	}
	return 0;
#else
	int fd;
	if (snprintf(path, sizeof path, "%s/ouro_tmp_XXXXXX", tmp) < 0 ||
	    strlen(path) >= sizeof path - 1U)
		return 0;
	fd = mkstemp(path);
	if (fd < 0)
		return 0;
	(void)fchmod(fd, 0600);
	close(fd);
	return strdup(path);
#endif
}

static char *create_private_temp_file(void)
{
	return create_private_temp_file_in(host_temp_dir());
}

static ouro_v *fs_temp_file_run(ouro_env *env, ouro_v *u)
{
	char *path;
	ouro_v *result;
	(void)env;
	(void)u;
	sandbox_die("fs_temp_file");
	path = create_private_temp_file();
	result = owned_str(path != 0 ? path : "");
	free(path);
	return result;
}

static ouro_v *f_fs_temp_file(ouro_env *env, ouro_v *u)
{
	(void)env;
	(void)u;
	return fs_temp_file_run(0, 0);
}

static ouro_v *fs_temp_file_in_run(ouro_env *env, ouro_v *u)
{
	char *dir = cstr_of(env->v);
	char *path;
	ouro_v *result;
	(void)u;
	sandbox_die("fs_temp_file_in");
	path = create_private_temp_file_in(dir);
	result = owned_str(path != 0 ? path : "");
	free(path);
	free(dir);
	return result;
}

static ouro_v *f_fs_temp_file_in(ouro_env *env, ouro_v *dir)
{
	(void)env;
	return thunk(fs_temp_file_in_run, ouro_cons(dir, 0));
}

static const char *fs_copy_bytes(FILE *in, FILE *out)
{
	char buffer[8192];
	size_t count;
	while ((count = fread(buffer, 1, sizeof buffer, in)) > 0) {
		if (ferror(in))
			return "read";
		if (fwrite(buffer, 1, count, out) != count || ferror(out))
			return "write";
	}
	return ferror(in) ? "read" : 0;
}

static ouro_v *fs_copy_run(ouro_env *env, ouro_v *u)
{
	char *owned_src = 0;
	char *owned_dst = 0;
	const char *src;
	const char *dst;
	const char *phase = "path";
	FILE *in = 0;
	FILE *out = 0;
	(void)u;
	sandbox_die("fs_copy_file");
	src = checked_path_text(env->next->v, &owned_src);
	dst = checked_path_text(env->v, &owned_dst);
	if (src != 0 && dst != 0) {
		phase = "open source";
		in = fopen(src, "rb");
		if (in != 0) {
			phase = "open destination";
			out = fopen(dst, "wb");
			if (out != 0)
				phase = fs_copy_bytes(in, out);
		}
	}
	if (out != 0 && fclose(out) != 0 && phase == 0)
		phase = "close destination";
	if (in != 0 && fclose(in) != 0 && phase == 0)
		phase = "close source";
	if (phase != 0)
		fprintf(stderr, "ouro run: fs_copy_file: %s failed: %s -> %s\n", phase,
		    src != 0 ? src : "<invalid source>", dst != 0 ? dst : "<invalid destination>");
	free(owned_src);
	free(owned_dst);
	if (phase != 0)
		exit(73);
	return v_unit();
}

static ouro_v *f_fs_copy_dst(ouro_env *env, ouro_v *dst)
{
	return thunk(fs_copy_run, ouro_cons(dst, env));
}

static ouro_v *f_fs_copy(ouro_env *env, ouro_v *src)
{
	(void)env;
	return ouro_clos(f_fs_copy_dst, ouro_cons(src, 0));
}

/* Validate every chunk before passing a NUL-terminated path to the OS. */
static const char *checked_path_text(ouro_v *value, char **owned)
{
	ouro_v *original = value;
	ouro_v *pending[128];
	size_t depth = 0;
	size_t length = 0;
	const char *flat;
	errno = EINVAL;
	for (;;) {
		if (value == 0)
			return 0;
		if (value->tag == OURO_TAG_CAT && value->n == 2) {
			if (depth == sizeof pending / sizeof pending[0] - 1U)
				return 0;
			pending[depth++] = OURO_F(value, 1);
			value = OURO_F(value, 0);
			continue;
		}
		if (value->tag == OURO_TAG_STR || value->tag == OURO_TAG_BYTES) {
			if (value->n < 0 || (value->n != 0 && (value->u.s == 0 ||
			    memchr(value->u.s, 0, (size_t)value->n) != 0)))
				return 0;
			if ((size_t)value->n > (size_t)INT_MAX - 1U - length)
				return 0;
			length += (size_t)value->n;
		} else if (value->tag == 1 && value->n == 2) {
			unsigned long byte = nat_u(OURO_F(value, 0));
			if (byte == 0 || byte > 255UL || length == (size_t)INT_MAX - 1U)
				return 0;
			length++;
			value = OURO_F(value, 1);
			continue;
		} else if (value->tag != 0 || value->n != 0) {
			return 0;
		}
		if (depth == 0)
			break;
		value = pending[--depth];
	}
	if (length == 0)
		return 0;
	flat = flat_string_bytes(original);
	if (flat != 0)
		return flat;
	*owned = codes_to_cstr(original, 0);
	if (*owned == 0)
		errno = ENOMEM;
	return *owned;
}

static ouro_v *fs_rename_run(ouro_env *env, ouro_v *unit)
{
	char *owned_source = 0;
	char *owned_target = 0;
	const char *source;
	const char *target = 0;
	unsigned long status;
#ifdef _WIN32
	wchar_t *wide_source = 0;
	wchar_t *wide_target = 0;
#endif
	(void)unit;
	sandbox_die("fs_rename");
	source = checked_path_text(env->next->v, &owned_source);
	if (source != 0)
		target = checked_path_text(env->v, &owned_target);
	if (source == 0 || target == 0) {
#ifdef _WIN32
		status = errno == ENOMEM ? ERROR_NOT_ENOUGH_MEMORY : ERROR_INVALID_PARAMETER;
#else
		status = (unsigned long)errno;
#endif
	} else {
#ifdef _WIN32
		status = ouro_host_wide_path(source, &wide_source);
		if (status == ERROR_SUCCESS)
			status = ouro_host_wide_path(target, &wide_target);
		if (status == ERROR_SUCCESS &&
		    !MoveFileExW(wide_source, wide_target, MOVEFILE_REPLACE_EXISTING))
			status = GetLastError();
#else
		status = rename(source, target) == 0 ? 0UL : (unsigned long)errno;
#endif
	}
#ifdef _WIN32
	free(wide_target);
	free(wide_source);
#endif
	free(owned_target);
	free(owned_source);
	return ouro_nat(status);
}

static ouro_v *f_fs_rename_dst(ouro_env *env, ouro_v *dst)
{
	return thunk(fs_rename_run, ouro_cons(dst, env));
}

static ouro_v *f_fs_rename(ouro_env *env, ouro_v *src)
{
	(void)env;
	return ouro_clos(f_fs_rename_dst, ouro_cons(src, 0));
}

#include "ouro_fs_replace.h"

static ouro_v *stdin_bytes_run(ouro_env *env, ouro_v *u)
{
	unsigned long want = nat_u(env->v);
	unsigned char byte;
	unsigned char *buf;
	size_t got;
	ouro_v *r;
	(void)u;
	if (want == 0)
		return owned_str("");
	if (want > INT_MAX) {
		fputs("ouro run: stdin_read_bytes: requested size exceeds the string limit\n", stderr);
		exit(70);
	}
	buf = want == 1 ? &byte : (unsigned char *)malloc((size_t)want);
	if (buf == 0) {
		fputs("ouro run: stdin_read_bytes: allocation failed\n", stderr);
		exit(70);
	}
	got = fread(buf, 1, (size_t)want, stdin);
	if (ferror(stdin)) {
		if (buf != &byte)
			free(buf);
		fputs("ouro run: stdin_read_bytes: read failed\n", stderr);
		exit(73);
	}
	r = ouro_packed(buf, (unsigned long)got);
	if (buf != &byte)
		free(buf);
	return r;
}

static ouro_v *f_stdin_bytes(ouro_env *env, ouro_v *n)
{
	(void)env;
	return thunk(stdin_bytes_run, ouro_cons(n, 0));
}

static ouro_v *stdout_flush_run(ouro_env *env, ouro_v *u)
{
	(void)env;
	(void)u;
	fflush(stdout);
	return v_unit();
}

static ouro_v *f_stdout_flush(ouro_env *env, ouro_v *u)
{
	(void)env;
	(void)u;
	return stdout_flush_run(0, 0);
}

static char *copy_string(const char *s)
{
	size_t n;
	char *copy;
	if (s == 0)
		return 0;
	n = strlen(s);
	copy = (char *)malloc(n + 1U);
	if (copy != 0)
		memcpy(copy, s, n + 1U);
	return copy;
}

typedef struct {
	ouro_v *rest;
	ouro_v *local[16];
	ouro_v **stack;
	size_t count;
	size_t capacity;
} proc_arg_stream;

enum { PROC_ARG_MALFORMED = -1, PROC_ARG_NO_MEMORY = -2 };

static int proc_arg_next(proc_arg_stream *stream, ouro_v **arg)
{
	ouro_v **stack = stream->stack != 0 ? stream->stack : stream->local;
	size_t capacity = stream->stack != 0 ? stream->capacity : sizeof stream->local / sizeof *stack;
	for (;;) {
		ouro_v *node = stream->rest;
		if (node == 0)
			return PROC_ARG_MALFORMED;
		if (node->tag == OURO_TAG_CAT && node->n == 2) {
			if (stream->count == capacity) {
				ouro_v **grown;
				int used_local = stream->stack == 0;
				if (capacity > SIZE_MAX / sizeof *stack / 2U)
					return PROC_ARG_NO_MEMORY;
				capacity *= 2U;
				grown = (ouro_v **)realloc(stream->stack, capacity * sizeof *stack);
				if (grown == 0)
					return PROC_ARG_NO_MEMORY;
				if (used_local)
					memcpy(grown, stream->local, sizeof stream->local);
				stack = stream->stack = grown;
				stream->capacity = capacity;
			}
			stack[stream->count++] = OURO_F(node, 1);
			stream->rest = OURO_F(node, 0);
		} else if (node->tag == 0 && node->n == 0) {
			if (stream->count == 0)
				return 0;
			stream->rest = stack[--stream->count];
		} else if (node->tag == 1 && node->n == 2) {
			*arg = OURO_F(node, 0);
			stream->rest = OURO_F(node, 1);
			return 1;
		} else {
			return PROC_ARG_MALFORMED;
		}
	}
}

static char **proc_argv_of(char *cmd, ouro_v *args, size_t *argc_out)
{
	proc_arg_stream stream = { .rest = args };
	ouro_v *arg;
	int step;
	size_t capacity = 16;
	size_t i = 1;
	size_t j;
	char **argv;
	*argc_out = 0;
	if (cmd == 0)
		return 0;
	argv = (char **)calloc(capacity, sizeof *argv);
	if (argv == 0) {
		free(cmd);
		return 0;
	}
	argv[0] = cmd;
	while ((step = proc_arg_next(&stream, &arg)) > 0) {
		if (i == capacity - 1U) {
			char **grown;
			if (capacity > SIZE_MAX / sizeof *argv / 2U)
				goto fail;
			capacity *= 2U;
			grown = (char **)realloc(argv, capacity * sizeof *argv);
			if (grown == 0)
				goto fail;
			argv = grown;
		}
		argv[i] = cstr_of(arg);
		if (argv[i] == 0)
			goto fail;
		i++;
	}
	if (step < 0)
		goto fail;
	free(stream.stack);
	argv[i] = 0;
	*argc_out = i;
	return argv;
fail:
	free(stream.stack);
	for (j = 0; j < i; j++)
		free(argv[j]);
	free(argv);
	return 0;
}

static void proc_argv_free(char **argv, size_t argc)
{
	size_t i;
	if (argv == 0)
		return;
	for (i = 0; i < argc; i++)
		free(argv[i]);
	free(argv);
}

#ifdef _WIN32
static char *shell_quote_alloc(const char *s)
{
	size_t cap = strlen(s) * 4U + 3U;
	size_t at = 0;
	char *out = (char *)calloc(cap, 1U);
	if (out == 0)
		return 0;
	out[at++] = '\'';
	for (; *s != 0; s++) {
		if (*s == '\'') {
			memcpy(out + at, "'\\''", 4U);
			at += 4U;
		} else {
			out[at++] = *s;
		}
	}
	out[at++] = '\'';
	out[at] = 0;
	return out;
}

static int line_append(char *line, size_t cap, size_t *used,
	const char *piece, int spaced)
{
	size_t n = strlen(piece);
	size_t extra = n + (spaced ? 1U : 0U);
	if (*used + extra + 1U > cap)
		return 0;
	if (spaced)
		line[(*used)++] = ' ';
	memcpy(line + *used, piece, n + 1U);
	*used += n;
	return 1;
}

static int create_private_capture_dir(char *dir, size_t cap)
{
	char base[2048];
	DWORD n = GetTempPathA((DWORD)sizeof base, base);
	static LONG sequence;
	unsigned long attempt;
	if (n == 0 || n >= sizeof base)
		return 0;
	for (attempt = 0; attempt < 256UL; attempt++) {
		LARGE_INTEGER ticks;
		QueryPerformanceCounter(&ticks);
		if (snprintf(dir, cap, "%souro_exec_%lu_%lx_%lx", base,
			    (unsigned long)GetCurrentProcessId(),
			    (unsigned long)ticks.LowPart,
			    (unsigned long)InterlockedIncrement(&sequence)) < 0)
			return 0;
		slash_path(dir);
		if (CreateDirectoryA(dir, NULL))
			return 1;
		if (GetLastError() != ERROR_ALREADY_EXISTS)
			return 0;
	}
	return 0;
}

static int create_empty_private_file(const char *path)
{
	HANDLE h = CreateFileA(path, GENERIC_READ | GENERIC_WRITE, 0, NULL,
		CREATE_NEW, FILE_ATTRIBUTE_TEMPORARY, NULL);
	if (h == INVALID_HANDLE_VALUE)
		return 0;
	CloseHandle(h);
	return 1;
}

static ouro_v *read_whole_file(const char *path)
{
	FILE *f = fopen(path, "rb");
	char chunk[8192];
	char *acc = (char *)malloc(1U);
	size_t used = 0;
	size_t got;
	ouro_v *result;
	if (f == 0 || acc == 0) {
		if (f != 0)
			fclose(f);
		free(acc);
		return owned_str("");
	}
	acc[0] = 0;
	while ((got = fread(chunk, 1, sizeof chunk, f)) > 0) {
		char *grown = (char *)realloc(acc, used + got + 1U);
		if (grown == 0)
			break;
		acc = grown;
		memcpy(acc + used, chunk, got);
		used += got;
		acc[used] = 0;
	}
	fclose(f);
	result = owned_str(acc);
	free(acc);
	return result;
}

static unsigned long proc_exec_host(char **argv, size_t argc,
	ouro_v **out_v, ouro_v **err_v)
{
	char dir[4096];
	char out_path[4096];
	char err_path[4096];
	char script_path[4096];
	char line[32768];
	size_t used = 0;
	size_t i;
	int status = -1;
	int ready = 0;
	if (!create_private_capture_dir(dir, sizeof dir))
		goto done;
	if (snprintf(out_path, sizeof out_path, "%s/out", dir) < 0 ||
	    snprintf(err_path, sizeof err_path, "%s/err", dir) < 0 ||
	    snprintf(script_path, sizeof script_path, "%s/run.sh", dir) < 0)
		goto cleanup_dir;
	if (!create_empty_private_file(out_path) ||
	    !create_empty_private_file(err_path))
		goto cleanup_files;
	line[0] = 0;
	for (i = 0; i < argc; i++) {
		char *quoted = shell_quote_alloc(argv[i]);
		if (quoted == 0 || !line_append(line, sizeof line, &used, quoted, i > 0)) {
			free(quoted);
			goto cleanup_files;
		}
		free(quoted);
	}
	{
		char *quoted_out = shell_quote_alloc(out_path);
		char *quoted_err = shell_quote_alloc(err_path);
		if (quoted_out == 0 || quoted_err == 0 ||
		    !line_append(line, sizeof line, &used, ">", 1) ||
		    !line_append(line, sizeof line, &used, quoted_out, 1) ||
		    !line_append(line, sizeof line, &used, "2>", 1) ||
		    !line_append(line, sizeof line, &used, quoted_err, 1) ||
		    !line_append(line, sizeof line, &used, "< /dev/null", 1)) {
			free(quoted_out);
			free(quoted_err);
			goto cleanup_files;
		}
		free(quoted_out);
		free(quoted_err);
	}
	status = system_posix(line, script_path);
	ready = 1;
cleanup_files:
	*out_v = ready ? read_whole_file(out_path) : owned_str("");
	*err_v = ready ? read_whole_file(err_path) : owned_str("");
	remove(script_path);
	remove(out_path);
	remove(err_path);
cleanup_dir:
	RemoveDirectoryA(dir);
done:
	if (!ready) {
		*out_v = owned_str("");
		*err_v = owned_str("");
	}
	return status < 0 ? 127UL : (unsigned long)status;
}
#else
static int posix_capture_fd(void)
{
	char path[4096];
	const char *tmp = host_temp_dir();
	int written = snprintf(path, sizeof path, "%s/ouro_exec_XXXXXX", tmp);
	int fd;
	if (written < 0 || (size_t)written >= sizeof path)
		return -1;
	fd = mkstemp(path);
	if (fd < 0)
		return -1;
	(void)fchmod(fd, 0600);
	(void)unlink(path);
	return fd;
}

static ouro_v *read_capture_fd(int fd)
{
	char chunk[8192];
	char *acc = (char *)malloc(1U);
	size_t used = 0;
	ssize_t got;
	ouro_v *result;
	if (acc == 0)
		return owned_str("");
	acc[0] = 0;
	(void)lseek(fd, 0, SEEK_SET);
	while ((got = read(fd, chunk, sizeof chunk)) > 0) {
		char *grown = (char *)realloc(acc, used + (size_t)got + 1U);
		if (grown == 0)
			break;
		acc = grown;
		memcpy(acc + used, chunk, (size_t)got);
		used += (size_t)got;
		acc[used] = 0;
	}
	result = owned_str(acc);
	free(acc);
	return result;
}

static unsigned long proc_exec_host(char **argv, size_t argc,
	ouro_v **out_v, ouro_v **err_v)
{
	int out_fd = posix_capture_fd();
	int err_fd = posix_capture_fd();
	pid_t child = -1;
	int status = 0;
	unsigned long code = 127UL;
	(void)argc;
	if (out_fd < 0 || err_fd < 0)
		goto done;
	child = fork();
	if (child == 0) {
		int null_fd = open("/dev/null", O_RDONLY);
		if (null_fd >= 0)
			(void)dup2(null_fd, STDIN_FILENO);
		(void)dup2(out_fd, STDOUT_FILENO);
		(void)dup2(err_fd, STDERR_FILENO);
		if (null_fd > STDERR_FILENO)
			close(null_fd);
		if (out_fd > STDERR_FILENO)
			close(out_fd);
		if (err_fd > STDERR_FILENO)
			close(err_fd);
		execvp(argv[0], argv);
		_exit(127);
	}
	if (child > 0) {
		while (waitpid(child, &status, 0) < 0 && errno == EINTR)
			;
		if (WIFEXITED(status))
			code = (unsigned long)WEXITSTATUS(status);
		else if (WIFSIGNALED(status))
			code = 128UL + (unsigned long)WTERMSIG(status);
	}
done:
	*out_v = out_fd < 0 ? owned_str("") : read_capture_fd(out_fd);
	*err_v = err_fd < 0 ? owned_str("") : read_capture_fd(err_fd);
	if (out_fd >= 0)
		close(out_fd);
	if (err_fd >= 0)
		close(err_fd);
	return code;
}
#endif

/* POSIX executes the argv vector directly into already-open unlinked capture
   descriptors. Windows quotes argv into a script inside a newly-created
   private directory whose capture files are opened with CREATE_NEW/no sharing.
   Neither path reuses an attacker-predictable shared filename. */
static ouro_v *proc_exec_run(ouro_env *env, ouro_v *u)
{
	ouro_v *args = env->v;
	char *cmd = cstr_of(env->next->v);
	char **argv;
	size_t argc = 0;
	unsigned long code = 127UL;
	ouro_v *fields[3];
	(void)u;
	sandbox_die("proc_exec");
	if (cmd == 0)
		cmd = copy_string("");
	argv = proc_argv_of(cmd, args, &argc);
	fields[1] = owned_str("");
	fields[2] = owned_str("");
	if (argv != 0 && argc > 0 && argv[0][0] != 0)
		code = proc_exec_host(argv, argc, &fields[1], &fields[2]);
	fields[0] = ouro_nat(code);
	proc_argv_free(argv, argc);
	return ouro_ctor(0, 3, fields);
}

static ouro_v *f_proc_exec_args(ouro_env *env, ouro_v *args)
{
	return thunk(proc_exec_run, ouro_cons(args, env));
}

static ouro_v *f_proc_exec(ouro_env *env, ouro_v *cmd)
{
	(void)env;
	return ouro_clos(f_proc_exec_args, ouro_cons(cmd, 0));
}

/* Share the process implementation with ProcResult and adapt its result
   to the pair layout required by the checked intrinsic. */
static ouro_v *proc_capture_run(ouro_env *env, ouro_v *unit)
{
	ouro_v *result = proc_exec_run(env, unit);
	ouro_v *fields[2];
	ouro_v *streams;
	fields[0] = OURO_F(result, 1);
	fields[1] = OURO_F(result, 2);
	streams = ouro_ctor(0, 2, fields);
	fields[0] = OURO_F(result, 0);
	fields[1] = streams;
	return ouro_ctor(0, 2, fields);
}

static ouro_v *f_proc_capture_args(ouro_env *env, ouro_v *args)
{
	return thunk(proc_capture_run, ouro_cons(args, env));
}

static ouro_v *f_proc_capture(ouro_env *env, ouro_v *cmd)
{
	(void)env;
	return ouro_clos(f_proc_capture_args, ouro_cons(cmd, 0));
}

/* The native Windows runtime owns foreground inherited execution.
   The C host reports ERROR_CALL_NOT_IMPLEMENTED when the action runs. */
static ouro_v *proc_inherit_unavailable_run(ouro_env *env, ouro_v *unit)
{
	ouro_v *fields[2];
	(void)env;
	(void)unit;
	fields[0] = ouro_nat(120);
	fields[1] = ouro_nat(0);
	return ouro_ctor(0, 2, fields);
}

static ouro_v *f_proc_inherit_args(ouro_env *env, ouro_v *args)
{
	(void)env;
	(void)args;
	return thunk(proc_inherit_unavailable_run, 0);
}

static ouro_v *f_proc_inherit(ouro_env *env, ouro_v *command)
{
	(void)env;
	(void)command;
	return ouro_clos(f_proc_inherit_args, 0);
}

/* Narrow Windows adapter for ouro.process.capture_bounded (transitional C
   host only). The Direct-PE Ouro owner under runtime/platform/ remains the
   reference; this adapter mirrors its reply contract from std/process.ouro:
   kinds 0 child exit, 1 OS error, 2 timeout, 3 cleanup failure, 4 invalid
   limits (field 1..5), 5 memory event, 6 stdout cap, 7 stderr cap. No child
   runs until the IO thunk runs; partial application stays pure and reusable.
   Scope: Windows Job with kill-on-close and a job-memory cap, completion-port
   memory events 9/10, creation-time job assignment (no uncontained retry),
   private temp capture files, finite waits only. CPU policy is validated as
   exactly 1 without additional affinity pinning. POSIX keeps reporting host
   unavailability (kind 1/detail 120). Malformed request shapes fail closed
   as OS error 87. See docs/tcb.md for the retained runtime assumptions. */
static ouro_v *bounded_reply(uint64_t kind, uint64_t detail, uint64_t peak,
	const unsigned char *out, unsigned long out_len,
	const unsigned char *err, unsigned long err_len)
{
	ouro_v *fields[2];
	ouro_v *result;
	fields[0] = ouro_packed(out, out_len);
	fields[1] = ouro_packed(err, err_len);
	result = ouro_ctor(0, 2, fields);
	fields[0] = ouro_nat_u64(peak);
	fields[1] = result;
	result = ouro_ctor(0, 2, fields);
	fields[0] = ouro_nat_u64(detail);
	fields[1] = result;
	result = ouro_ctor(0, 2, fields);
	fields[0] = ouro_nat((unsigned long)kind);
	fields[1] = result;
	return ouro_ctor(0, 2, fields);
}

static ouro_v *bounded_empty(uint64_t kind, uint64_t detail)
{
	return bounded_reply(kind, detail, 0, 0, 0, 0, 0);
}

#ifdef _WIN32
#ifndef PROC_THREAD_ATTRIBUTE_JOB_LIST
#define PROC_THREAD_ATTRIBUTE_JOB_LIST 0x2000D
#endif
/* Non-fatal Nat to u64. Peano spines, packed cells and up to two limbs are
   accepted; larger or malformed values fail closed without exiting. */
static int bounded_nat_u64(ouro_v *v, uint64_t *out)
{
	uint64_t successors = 0;
	uint64_t number = 0;
	int i;
	while (v != 0 && v->tag == 1 && v->n == 1) {
		if (successors == UINT64_MAX)
			return 0;
		successors++;
		v = OURO_F(v, 0);
	}
	if (v == 0)
		return 0;
	if (v->tag == OURO_TAG_NAT && v->n >= 0) {
		number = (uint64_t)v->n;
	} else if (v->tag == OURO_TAG_BIG_NAT && v->n > 0 && v->n <= 2) {
		uint32_t *limbs = (uint32_t *)(v + 1);
		for (i = v->n; i-- > 0;)
			number = (number << 32) | limbs[i];
	} else if (v->tag == 0 && v->n == 0) {
		number = 0;
	} else {
		return 0;
	}
	if (number > UINT64_MAX - successors)
		return 0;
	*out = number + successors;
	return 1;
}

static int bounded_pair(ouro_v *v, ouro_v **a, ouro_v **b)
{
	if (v == 0 || v->tag != 0 || v->n != 2)
		return 0;
	*a = OURO_F(v, 0);
	*b = OURO_F(v, 1);
	return 1;
}

static int bounded_utf16(const char *bytes, unsigned long len, wchar_t **out, DWORD *err)
{
	int need;
	wchar_t *wide;
	*out = 0;
	need = MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, bytes, (int)len, NULL, 0);
	if (need <= 0) {
		*err = GetLastError();
		return 0;
	}
	wide = (wchar_t *)malloc(((size_t)need + 1U) * sizeof(wchar_t));
	if (wide == 0) {
		*err = 14;
		return 0;
	}
	if (MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, bytes, (int)len, wide, need) != need) {
		*err = GetLastError();
		free(wide);
		return 0;
	}
	wide[need] = 0;
	*out = wide;
	return 1;
}

/* MSVC-style quoting so CommandLineToArgvW recovers each argument exactly. */
static int bounded_cmd_append_quoted(char **line, size_t *used, size_t *cap,
	const char *arg, size_t len, int spaced)
{
	size_t overhead = spaced ? 4U : 3U;
	size_t required;
	size_t at = *used;
	size_t slashes = 0;
	const char *p;
	char *buf;
	if (len > (SIZE_MAX - overhead) / 2U)
		return 0;
	required = len * 2U + overhead;
	if (at > SIZE_MAX - required)
		return 0;
	required += at;
	if (required > *cap) {
		size_t next = *cap <= SIZE_MAX / 2U ? *cap * 2U : required;
		char *grown;
		if (next < required)
			next = required;
		grown = (char *)realloc(*line, next);
		if (grown == 0)
			return 0;
		*line = grown;
		*cap = next;
	}
	buf = *line;
	if (spaced)
		buf[at++] = ' ';
	buf[at++] = '"';
	for (p = arg; p < arg + len; p++) {
		if (*p == '\\') {
			slashes++;
			continue;
		}
		if (*p == '"') {
			size_t i;
			for (i = 0; i < slashes * 2U + 1U; i++)
				buf[at++] = '\\';
			buf[at++] = '"';
			slashes = 0;
			continue;
		}
		{
			size_t i;
			for (i = 0; i < slashes; i++)
				buf[at++] = '\\';
			slashes = 0;
		}
		buf[at++] = *p;
	}
	{
		size_t i;
		for (i = 0; i < slashes * 2U; i++)
			buf[at++] = '\\';
	}
	buf[at++] = '"';
	buf[at] = 0;
	*used = at;
	return 1;
}

/* Terminate the private job, then wait for ActiveProcesses=0 with a finite
   budget. Success means no descendant survives; failure is kind 3. */
static int bounded_quiesce(HANDLE job, DWORD *err)
{
	ULONGLONG start = GetTickCount64();
	if (!TerminateJobObject(job, 1)) {
		*err = GetLastError();
		return 0;
	}
	for (;;) {
		JOBOBJECT_BASIC_ACCOUNTING_INFORMATION acct;
		if (!QueryInformationJobObject(job, JobObjectBasicAccountingInformation,
		    &acct, sizeof acct, NULL)) {
			*err = GetLastError();
			return 0;
		}
		if (acct.ActiveProcesses == 0)
			return 1;
		if (GetTickCount64() - start > 5000) {
			*err = 258;
			return 0;
		}
		Sleep(10);
	}
}

static void bounded_drain_port(HANDLE port, int *saw9, int *saw10)
{
	for (;;) {
		DWORD code = 0;
		ULONG_PTR key = 0;
		LPOVERLAPPED ov = NULL;
		if (!GetQueuedCompletionStatus(port, &code, &key, &ov, 0))
			return;
		if (code == 9)
			*saw9 = 1;
		if (code == 10)
			*saw10 = 1;
	}
}

/* 0 ok, 1 over cap (actual set, no allocation), 2 OS error. */
static int bounded_read_file(const char *path, uint64_t cap,
	unsigned char **buf, unsigned long *len, uint64_t *actual, DWORD *err)
{
	HANDLE h = CreateFileA(path, GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE,
		NULL, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, NULL);
	LARGE_INTEGER size;
	unsigned char *p;
	uint64_t off = 0;
	*buf = 0;
	*len = 0;
	if (h == INVALID_HANDLE_VALUE) {
		*err = GetLastError();
		return 2;
	}
	if (!GetFileSizeEx(h, &size) || size.QuadPart < 0) {
		*err = GetLastError();
		CloseHandle(h);
		return 2;
	}
	*actual = (uint64_t)size.QuadPart;
	if (*actual > cap) {
		CloseHandle(h);
		return 1;
	}
	if (*actual > (uint64_t)INT_MAX) {
		CloseHandle(h);
		*err = 14;
		return 2;
	}
	p = (unsigned char *)malloc((size_t)*actual + 1U);
	if (p == 0) {
		CloseHandle(h);
		*err = 14;
		return 2;
	}
	if (*actual > 0) {
		while (off < *actual) {
			DWORD chunk = (*actual - off) > 0x1000000ULL ?
				0x1000000 : (DWORD)(*actual - off);
			DWORD got = 0;
			if (!ReadFile(h, p + off, chunk, &got, NULL) || got == 0) {
				*err = GetLastError();
				free(p);
				CloseHandle(h);
				return 2;
			}
			off += got;
		}
	}
	CloseHandle(h);
	p[*actual] = 0;
	*buf = p;
	*len = (unsigned long)*actual;
	return 0;
}

static const char *bounded_input_bytes(ouro_v *value, unsigned long *len, char **owned)
{
	const char *bytes = flat_string_bytes(value);
	if (bytes != 0) {
		*len = (unsigned long)value->n;
		return bytes;
	}
	*owned = codes_to_cstr(value, len);
	return *owned;
}

static ouro_v *proc_bounded_run_at(ouro_env *env, ouro_v *unit, ouro_v *directory_v)
{
	ouro_v *request;
	ouro_v *args;
	ouro_v *command_v;
	ouro_v *stdin_v;
	ouro_v *r1;
	ouro_v *timeout_v;
	ouro_v *r2;
	ouro_v *memory_v;
	ouro_v *r3;
	ouro_v *cpu_v;
	ouro_v *r4;
	ouro_v *out_cap_v;
	ouro_v *err_cap_v;
	uint64_t timeout_ms;
	uint64_t memory_mb;
	uint64_t cpu;
	uint64_t out_cap;
	uint64_t err_cap;
	const char *stdin_bytes;
	char *owned_stdin = 0;
	unsigned long stdin_len = 0;
	const char *cmd_bytes;
	char *owned_cmd = 0;
	unsigned long cmd_len = 0;
	char *cmdline = 0;
	size_t cmd_used = 0;
	size_t cmd_cap = 0;
	wchar_t *exe_w = 0;
	wchar_t *cmdline_w = 0;
	wchar_t *directory_w = 0;
	char *owned_directory = 0;
	unsigned long directory_len = 0;
	char dir[4096];
	char stdin_path[4096];
	char out_path[4096];
	char err_path[4096];
	HANDLE job = NULL;
	HANDLE port = NULL;
	HANDLE h_stdin = INVALID_HANDLE_VALUE;
	HANDLE h_stdout = INVALID_HANDLE_VALUE;
	HANDLE h_stderr = INVALID_HANDLE_VALUE;
	HANDLE h_process = NULL;
	LPPROC_THREAD_ATTRIBUTE_LIST attrs = 0;
	ouro_v *reply = 0;
	proc_arg_stream arguments = { 0 };
	ouro_v *arg;
	int arg_step;
	int dir_ready = 0;
	int stdin_ready = 0;
	int out_ready = 0;
	int err_ready = 0;
	DWORD err = 0;
	(void)unit;
	(void)directory_v;
	sandbox_die("proc_bounded");
	if (env == 0 || env->next == 0 || env->next->next == 0)
		return bounded_empty(1, 87);
	request = env->v;
	args = env->next->v;
	command_v = env->next->next->v;
	if (!bounded_pair(request, &stdin_v, &r1) ||
	    !bounded_pair(r1, &timeout_v, &r2) ||
	    !bounded_pair(r2, &memory_v, &r3) ||
	    !bounded_pair(r3, &cpu_v, &r4) ||
	    !bounded_pair(r4, &out_cap_v, &err_cap_v))
		return bounded_empty(1, 87);
	if (!bounded_nat_u64(timeout_v, &timeout_ms) ||
	    timeout_ms == 0 || timeout_ms >= 0xFFFFFFFFULL)
		return bounded_empty(4, 1);
	if (!bounded_nat_u64(memory_v, &memory_mb) ||
	    memory_mb == 0 || memory_mb >= 0x100000000000ULL)
		return bounded_empty(4, 2);
	if (!bounded_nat_u64(cpu_v, &cpu) || cpu != 1)
		return bounded_empty(4, 3);
	if (!bounded_nat_u64(out_cap_v, &out_cap) ||
	    out_cap >= 0xFFFFFFFFFFFFFFD1ULL)
		return bounded_empty(4, 4);
	if (!bounded_nat_u64(err_cap_v, &err_cap) ||
	    err_cap >= 0xFFFFFFFFFFFFFFD1ULL)
		return bounded_empty(4, 5);
	stdin_bytes = bounded_input_bytes(stdin_v, &stdin_len, &owned_stdin);
	if (stdin_bytes == 0)
		return bounded_empty(1, 14);
	cmd_bytes = bounded_input_bytes(command_v, &cmd_len, &owned_cmd);
	if (cmd_bytes == 0) {
		free(owned_stdin);
		return bounded_empty(1, 14);
	}
	if (cmd_len == 0 || memchr(cmd_bytes, 0, cmd_len) != 0) {
		free(owned_stdin);
		free(owned_cmd);
		return bounded_empty(1, 87);
	}
	cmdline = (char *)malloc(256);
	if (cmdline == 0) {
		free(owned_stdin);
		free(owned_cmd);
		return bounded_empty(1, 14);
	}
	cmd_cap = 256;
	if (!bounded_cmd_append_quoted(&cmdline, &cmd_used, &cmd_cap, cmd_bytes, cmd_len, 0)) {
		free(owned_stdin);
		free(owned_cmd);
		free(cmdline);
		return bounded_empty(1, 14);
	}
	arguments.rest = args;
	while ((arg_step = proc_arg_next(&arguments, &arg)) > 0) {
		const char *text;
		char *owned_text = 0;
		unsigned long text_len = 0;
		int ok;
		text = bounded_input_bytes(arg, &text_len, &owned_text);
		if (text == 0) {
			reply = bounded_empty(1, 14);
			goto cleanup;
		}
		ok = memchr(text, 0, text_len) == 0
			&& bounded_cmd_append_quoted(&cmdline, &cmd_used, &cmd_cap, text, text_len, 1);
		free(owned_text);
		if (!ok) {
			reply = bounded_empty(1, 87);
			goto cleanup;
		}
	}
	if (arg_step < 0) {
		reply = bounded_empty(1, arg_step == PROC_ARG_NO_MEMORY ? 14 : 87);
		goto cleanup;
	}
	free(arguments.stack);
	arguments.stack = 0;
	if (!bounded_utf16(cmd_bytes, cmd_len, &exe_w, &err) ||
	    !bounded_utf16(cmdline, (unsigned long)cmd_used, &cmdline_w, &err)) {
		reply = bounded_empty(1, err);
		goto cleanup;
	}
	if (directory_v != 0) {
		const char *directory_bytes;
		size_t units;
		int drive;
		directory_bytes = bounded_input_bytes(directory_v, &directory_len, &owned_directory);
		if (directory_bytes == 0) {
			reply = bounded_empty(1, 14);
			goto cleanup;
		}
		if (memchr(directory_bytes, 0, (size_t)directory_len) != 0) {
			reply = bounded_empty(1, ERROR_INVALID_PARAMETER);
			goto cleanup;
		}
		if (!bounded_utf16(directory_bytes, directory_len, &directory_w, &err)) {
			reply = bounded_empty(1, err);
			goto cleanup;
		}
		units = wcslen(directory_w);
		drive = units >= 3 &&
			((directory_w[0] >= L'A' && directory_w[0] <= L'Z') ||
			 (directory_w[0] >= L'a' && directory_w[0] <= L'z')) &&
			directory_w[1] == L':' &&
			(directory_w[2] == L'\\' || directory_w[2] == L'/');
		if (units < 3 || (!drive &&
		    !(directory_w[0] == L'\\' && directory_w[1] == L'\\'))) {
			reply = bounded_empty(1, ERROR_INVALID_PARAMETER);
			goto cleanup;
		}
	}
	if (wcslen(cmdline_w) >= 32767) {
		reply = bounded_empty(1, 87);
		goto cleanup;
	}
	if (!create_private_capture_dir(dir, sizeof dir)) {
		reply = bounded_empty(1, GetLastError());
		goto cleanup;
	}
	dir_ready = 1;
	if (snprintf(stdin_path, sizeof stdin_path, "%s/stdin", dir) < 0 ||
	    snprintf(out_path, sizeof out_path, "%s/out", dir) < 0 ||
	    snprintf(err_path, sizeof err_path, "%s/err", dir) < 0) {
		reply = bounded_empty(1, 87);
		goto cleanup;
	}
	if (!create_empty_private_file(stdin_path) ||
	    !create_empty_private_file(out_path) ||
	    !create_empty_private_file(err_path)) {
		reply = bounded_empty(1, GetLastError());
		goto cleanup;
	}
	stdin_ready = out_ready = err_ready = 1;
	{
		FILE *f = fopen(stdin_path, "wb");
		if (f == 0) {
			reply = bounded_empty(1, GetLastError());
			goto cleanup;
		}
		if (stdin_len > 0 && fwrite(stdin_bytes, 1, stdin_len, f) != stdin_len) {
			err = GetLastError();
			fclose(f);
			reply = bounded_empty(1, err);
			goto cleanup;
		}
		if (fclose(f) != 0) {
			reply = bounded_empty(1, GetLastError());
			goto cleanup;
		}
	}
	job = CreateJobObjectW(NULL, NULL);
	if (job == NULL) {
		reply = bounded_empty(1, GetLastError());
		goto cleanup;
	}
	{
		JOBOBJECT_EXTENDED_LIMIT_INFORMATION limits;
		ULONGLONG job_bytes = memory_mb * 1024ULL * 1024ULL;
		ZeroMemory(&limits, sizeof limits);
		limits.BasicLimitInformation.LimitFlags =
			JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE |
			JOB_OBJECT_LIMIT_JOB_MEMORY |
			JOB_OBJECT_LIMIT_DIE_ON_UNHANDLED_EXCEPTION;
		limits.JobMemoryLimit = (SIZE_T)job_bytes;
		if (!SetInformationJobObject(job, JobObjectExtendedLimitInformation,
		    &limits, sizeof limits)) {
			reply = bounded_empty(1, GetLastError());
			goto cleanup;
		}
	}
	port = CreateIoCompletionPort(INVALID_HANDLE_VALUE, NULL, 0, 1);
	if (port == NULL) {
		reply = bounded_empty(1, GetLastError());
		goto cleanup;
	}
	{
		JOBOBJECT_ASSOCIATE_COMPLETION_PORT assoc;
		assoc.CompletionKey = (PVOID)(ULONG_PTR)1;
		assoc.CompletionPort = port;
		if (!SetInformationJobObject(job, JobObjectAssociateCompletionPortInformation,
		    &assoc, sizeof assoc)) {
			reply = bounded_empty(1, GetLastError());
			goto cleanup;
		}
	}
	{
		SECURITY_ATTRIBUTES sa;
		sa.nLength = sizeof sa;
		sa.lpSecurityDescriptor = NULL;
		sa.bInheritHandle = TRUE;
		h_stdin = CreateFileA(stdin_path, GENERIC_READ, FILE_SHARE_READ,
			&sa, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, NULL);
		h_stdout = CreateFileA(out_path, GENERIC_WRITE, FILE_SHARE_READ,
			&sa, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, NULL);
		h_stderr = CreateFileA(err_path, GENERIC_WRITE, FILE_SHARE_READ,
			&sa, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, NULL);
		if (h_stdin == INVALID_HANDLE_VALUE ||
		    h_stdout == INVALID_HANDLE_VALUE ||
		    h_stderr == INVALID_HANDLE_VALUE) {
			reply = bounded_empty(1, GetLastError());
			goto cleanup;
		}
	}
	{
		SIZE_T need = 0;
		HANDLE handles[3];
		HANDLE jobs[1];
		STARTUPINFOEXW siex;
		PROCESS_INFORMATION pi;
		InitializeProcThreadAttributeList(NULL, 2, 0, &need);
		if (need == 0) {
			reply = bounded_empty(1, GetLastError());
			goto cleanup;
		}
		attrs = (LPPROC_THREAD_ATTRIBUTE_LIST)malloc(need);
		if (attrs == 0) {
			reply = bounded_empty(1, 14);
			goto cleanup;
		}
		if (!InitializeProcThreadAttributeList(attrs, 2, 0, &need)) {
			reply = bounded_empty(1, GetLastError());
			goto cleanup;
		}
		handles[0] = h_stdin;
		handles[1] = h_stdout;
		handles[2] = h_stderr;
		if (!UpdateProcThreadAttribute(attrs, 0, PROC_THREAD_ATTRIBUTE_HANDLE_LIST,
		    handles, sizeof handles, NULL, NULL)) {
			reply = bounded_empty(1, GetLastError());
			goto cleanup;
		}
		jobs[0] = job;
		if (!UpdateProcThreadAttribute(attrs, 0, PROC_THREAD_ATTRIBUTE_JOB_LIST,
		    jobs, sizeof jobs, NULL, NULL)) {
			reply = bounded_empty(1, GetLastError());
			goto cleanup;
		}
		ZeroMemory(&siex, sizeof siex);
		siex.StartupInfo.cb = sizeof siex;
		siex.StartupInfo.dwFlags |= STARTF_USESTDHANDLES;
		siex.StartupInfo.hStdInput = h_stdin;
		siex.StartupInfo.hStdOutput = h_stdout;
		siex.StartupInfo.hStdError = h_stderr;
		siex.lpAttributeList = attrs;
		ZeroMemory(&pi, sizeof pi);
		if (!CreateProcessW(exe_w, cmdline_w, NULL, NULL, TRUE,
		    EXTENDED_STARTUPINFO_PRESENT | CREATE_NO_WINDOW |
		    BELOW_NORMAL_PRIORITY_CLASS,
		    NULL, directory_w, &siex.StartupInfo, &pi)) {
			reply = bounded_empty(1, GetLastError());
			goto cleanup;
		}
		CloseHandle(pi.hThread);
		h_process = pi.hProcess;
	}
	CloseHandle(h_stdin);
	CloseHandle(h_stdout);
	CloseHandle(h_stderr);
	h_stdin = h_stdout = h_stderr = INVALID_HANDLE_VALUE;
	{
		DWORD status = WaitForSingleObject(h_process, (DWORD)timeout_ms);
		DWORD exit_code = 0;
		uint64_t kind = 0;
		uint64_t detail = 0;
		uint64_t peak = 0;
		int saw9 = 0;
		int saw10 = 0;
		unsigned char *out_buf = 0;
		unsigned long out_len = 0;
		unsigned char *err_buf = 0;
		unsigned long err_len = 0;
		uint64_t out_actual = 0;
		uint64_t err_actual = 0;
		int close_ok = 1;
		if (status == WAIT_OBJECT_0) {
			if (!GetExitCodeProcess(h_process, &exit_code)) {
				DWORD qerr = GetLastError();
				bounded_quiesce(job, &qerr);
				reply = bounded_empty(1, qerr);
				goto cleanup;
			}
			kind = 0;
			detail = exit_code;
		} else if (status == WAIT_TIMEOUT) {
			kind = 2;
			detail = timeout_ms;
		} else {
			DWORD werr = GetLastError();
			DWORD qerr = 0;
			bounded_quiesce(job, &qerr);
			reply = bounded_empty(1, werr);
			goto cleanup;
		}
		if (!bounded_quiesce(job, &err)) {
			reply = bounded_empty(3, err);
			goto cleanup;
		}
		bounded_drain_port(port, &saw9, &saw10);
		{
			JOBOBJECT_EXTENDED_LIMIT_INFORMATION ex;
			if (!QueryInformationJobObject(job,
			    JobObjectExtendedLimitInformation, &ex, sizeof ex, NULL)) {
				reply = bounded_empty(1, GetLastError());
				goto cleanup;
			}
			peak = (uint64_t)ex.PeakJobMemoryUsed;
		}
		if (saw9 || saw10) {
			kind = 5;
			detail = saw10 ? 10 : 9;
		}
		if (kind == 0 || kind == 2 || kind == 5) {
			int out_rc = bounded_read_file(out_path, out_cap,
				&out_buf, &out_len, &out_actual, &err);
			int err_rc = 0;
			if (out_rc == 2) {
				reply = bounded_empty(1, err);
				goto cleanup;
			}
			err_rc = bounded_read_file(err_path, err_cap,
				&err_buf, &err_len, &err_actual, &err);
			if (err_rc == 2) {
				free(out_buf);
				reply = bounded_empty(1, err);
				goto cleanup;
			}
			if ((out_rc == 1 || err_rc == 1) && kind != 5) {
				if (out_rc == 1) {
					kind = 6;
					detail = out_actual;
				} else {
					kind = 7;
					detail = err_actual;
				}
				free(out_buf);
				free(err_buf);
				out_buf = err_buf = 0;
				out_len = err_len = 0;
			} else if (out_rc == 1 || err_rc == 1) {
				free(out_buf);
				free(err_buf);
				out_buf = err_buf = 0;
				out_len = err_len = 0;
			}
			reply = bounded_reply(kind, detail, peak, out_buf, out_len,
				err_buf, err_len);
			free(out_buf);
			free(err_buf);
		} else {
			reply = bounded_empty(kind, detail);
		}
		if (h_process != NULL && !CloseHandle(h_process))
			close_ok = 0;
		h_process = NULL;
		if (!CloseHandle(job))
			close_ok = 0;
		job = NULL;
		if (!CloseHandle(port))
			close_ok = 0;
		port = NULL;
		if (!close_ok) {
			reply = bounded_empty(3, GetLastError());
			goto cleanup;
		}
		goto cleanup;
	}
cleanup:
	free(arguments.stack);
	free(owned_stdin);
	free(owned_cmd);
	free(cmdline);
	free(exe_w);
	free(cmdline_w);
	free(owned_directory);
	free(directory_w);
	if (attrs != 0) {
		DeleteProcThreadAttributeList(attrs);
		free(attrs);
	}
	if (h_stdin != INVALID_HANDLE_VALUE)
		CloseHandle(h_stdin);
	if (h_stdout != INVALID_HANDLE_VALUE)
		CloseHandle(h_stdout);
	if (h_stderr != INVALID_HANDLE_VALUE)
		CloseHandle(h_stderr);
	if (h_process != NULL)
		CloseHandle(h_process);
	if (job != NULL)
		CloseHandle(job);
	if (port != NULL)
		CloseHandle(port);
	if (stdin_ready)
		remove(stdin_path);
	if (out_ready)
		remove(out_path);
	if (err_ready)
		remove(err_path);
	if (dir_ready)
		RemoveDirectoryA(dir);
	if (reply == 0)
		reply = bounded_empty(1, 14);
	return reply;
}
#else
static ouro_v *proc_bounded_run_at(ouro_env *env, ouro_v *unit, ouro_v *directory_v)
{
	(void)env;
	(void)unit;
	(void)directory_v;
	return bounded_empty(1, 120);
}
#endif
static ouro_v *proc_bounded_run(ouro_env *env, ouro_v *unit)
{
	return proc_bounded_run_at(env, unit, 0);
}
static ouro_v *proc_bounded_directory_run(ouro_env *env, ouro_v *unit)
{
	ouro_env request;
	ouro_env arguments;
	ouro_env program;
	if (env == 0 || env->next == 0 || env->next->next == 0 ||
	    env->next->next->next == 0)
		return bounded_empty(1, 87);
	program.v = env->next->next->next->v;
	program.next = 0;
	arguments.v = env->next->next->v;
	arguments.next = &program;
	request.v = env->v;
	request.next = &arguments;
	return proc_bounded_run_at(&request, unit, env->next->v);
}
static ouro_v *f_proc_bounded_at_request(ouro_env *env, ouro_v *request)
{
	return thunk(proc_bounded_directory_run, ouro_cons(request, env));
}
static ouro_v *f_proc_bounded_at_directory(ouro_env *env, ouro_v *directory)
{
	return ouro_clos(f_proc_bounded_at_request, ouro_cons(directory, env));
}
static ouro_v *f_proc_bounded_at_args(ouro_env *env, ouro_v *args)
{
	return ouro_clos(f_proc_bounded_at_directory, ouro_cons(args, env));
}
static ouro_v *f_proc_bounded_at(ouro_env *env, ouro_v *command)
{
	(void)env;
	return ouro_clos(f_proc_bounded_at_args, ouro_cons(command, 0));
}

static ouro_v *f_proc_bounded_limits(ouro_env *env, ouro_v *limits)
{
	return thunk(proc_bounded_run, ouro_cons(limits, env));
}
static ouro_v *f_proc_bounded_args(ouro_env *env, ouro_v *args)
{
	return ouro_clos(f_proc_bounded_limits, ouro_cons(args, env));
}
static ouro_v *f_proc_bounded(ouro_env *env, ouro_v *command)
{
	(void)env;
	return ouro_clos(f_proc_bounded_args, ouro_cons(command, 0));
}

/* The C host preserves the checked HTTP signature. Only running the action
   reports that transport is unavailable. */
static ouro_v *http_unavailable_run(ouro_env *env, ouro_v *unit)
{
	ouro_v *fields[2];
	ouro_v *response;
	(void)env;
	(void)unit;
	fields[0] = owned_str("");
	fields[1] = owned_str("HTTP transport unavailable in C host");
	response = ouro_ctor(0, 2, fields);
	fields[0] = ouro_nat(0);
	fields[1] = response;
	return ouro_ctor(0, 2, fields);
}

static ouro_v *f_http_body(ouro_env *env, ouro_v *body)
{
	(void)env;
	(void)body;
	return thunk(http_unavailable_run, 0);
}

static ouro_v *f_http_headers(ouro_env *env, ouro_v *headers)
{
	(void)env;
	(void)headers;
	return ouro_clos(f_http_body, 0);
}

static ouro_v *f_http_post(ouro_env *env, ouro_v *url)
{
	(void)env;
	(void)url;
	return ouro_clos(f_http_headers, 0);
}

#ifdef OURO_ENABLE_LOOPBACK
static ouro_v *loopback_read_run(ouro_env *env, ouro_v *unit)
{
	ouro_loopback_connection *connection;
	char buffer[1024];
	size_t count = 0;
	ouro_v *fields[2];
	(void)unit;
	memcpy(&connection, env->v->u.s, sizeof(connection));
	fields[0] = ouro_nat(ouro_loopback_read(connection, buffer, sizeof(buffer), &count));
	fields[1] = ouro_str_copy_prefix(buffer, (unsigned long)count);
	return ouro_ctor(0, 2, fields);
}

static ouro_loopback_status loopback_exchange(ouro_loopback_connection *connection, ouro_v *handler)
{
	ouro_heap_context *heap = ouro_heap_context_enter();
	/* The callback returns only a String. The read action and its private
	   handle cannot survive the exchange. */
	ouro_v *handle = ouro_str_copy_prefix((const char *)&connection, sizeof(connection));
	ouro_v *read = thunk(loopback_read_run, ouro_cons(handle, 0));
	ouro_v *response = ouro_apply(ouro_apply(handler, read), ouro_ctor(0, 0, 0));
	unsigned long len = 0;
	char *bytes = 0;
	ouro_loopback_status status = OURO_LOOPBACK_INVALID;
	if (ouro_nat_to_ulong(f_str_length(0, response), &len) && len <= OURO_LOOPBACK_MAX_IO) {
		bytes = flatten_codes(response, &len, 1);
		if (bytes != 0)
			status = len == 0 ? OURO_LOOPBACK_OK : ouro_loopback_write(connection, bytes, len);
		else
			status = OURO_LOOPBACK_IO;
	}
	free(bytes);
	ouro_heap_context_leave(heap, 0);
	return status;
}

static ouro_v *loopback_serve_run(ouro_env *env, ouro_v *unit)
{
	ouro_loopback_listener *listener;
	ouro_loopback_status status, result = OURO_LOOPBACK_OK;
	unsigned long port, remaining;
	unsigned bound_port;
	sandbox_die("loopback.serve");
	if (!ouro_nat_to_ulong(env->next->next->next->v, &port) || port > 65535UL ||
	    !ouro_nat_to_ulong(env->next->next->v, &remaining) || remaining == 0 || remaining > 1024UL)
		return ouro_nat(OURO_LOOPBACK_INVALID);
	status = ouro_loopback_open((unsigned)port, &listener, &bound_port);
	if (status != OURO_LOOPBACK_OK)
		return ouro_nat(status);
	ouro_apply(ouro_apply(env->next->v, ouro_nat(bound_port)), unit);
	while (remaining-- != 0) {
		ouro_loopback_connection *connection;
		status = ouro_loopback_accept(listener, 5000, 2000, &connection);
		if (status != OURO_LOOPBACK_OK) {
			result = status;
			break;
		}
		status = loopback_exchange(connection, env->v);
		ouro_loopback_close_connection(connection);
		if (status != OURO_LOOPBACK_OK)
			result = OURO_LOOPBACK_IO;
	}
	ouro_loopback_close_listener(listener);
	return ouro_nat(result);
}

static ouro_v *f_loopback_handler(ouro_env *env, ouro_v *handler)
{
	return thunk(loopback_serve_run, ouro_cons(handler, env));
}

static ouro_v *f_loopback_bound(ouro_env *env, ouro_v *bound)
{
	return ouro_clos(f_loopback_handler, ouro_cons(bound, env));
}

static ouro_v *f_loopback_count(ouro_env *env, ouro_v *count)
{
	return ouro_clos(f_loopback_bound, ouro_cons(count, env));
}

static ouro_v *f_loopback_serve(ouro_env *env, ouro_v *port)
{
	(void)env;
	return ouro_clos(f_loopback_count, ouro_cons(port, 0));
}
#endif

static ouro_v *type_stub_apply(ouro_env *env, ouro_v *a)
{
	const char *nm = env != 0 && env->v != 0 && env->v->tag == OURO_TAG_STR &&
					 env->v->u.s != 0 ?
				 env->v->u.s :
				 "?";
	(void)a;
	fprintf(stderr,
		"ouro run: global %s has no runtime value "
		"(erased type argument or unwired axiom)\n",
		nm);
	exit(70);
}

/* Stand-in for a global that extraction kept as a value but that carries no
   runtime content: an inductive/Type axiom name used as a type argument.
   Passing it around is fine; applying or matching it fails loudly. */
ouro_v *ouro_io_type_stub(const char *name)
{
	ouro_v *v;
	/* Generated code caches this value for the whole process; it must not
	   sit at the top of the phase heap, where ouro_app reclaims temporaries. */
	ouro_static_begin();
	v = ouro_clos(type_stub_apply, ouro_cons(ouro_str(name), 0));
	ouro_static_end();
	return v;
}

ouro_v *ouro_io_prim_req(const char *name)
{
	ouro_v *v = ouro_io_prim(name);
	if (v == 0) {
		fprintf(stderr,
			"ouro run: runtime prim %s is not wired in the C host\n",
			name);
		exit(70);
	}
	return v;
}

static ouro_v *io_prim_new(const char *name);

/* Host prims are process-lifetime values that generated code caches in a
   global; they live in the static bank for the same reason as ouro_fast. */
ouro_v *ouro_io_prim(const char *name)
{
	ouro_v *v;
	ouro_static_begin();
	v = io_prim_new(name);
	ouro_static_end();
	return v;
}

static ouro_v *io_prim_new(const char *name)
{
	if (strcmp(name, "ouro.runtime.pure") == 0)
		return ouro_clos(f_io_pure, 0);
	if (strcmp(name, "ouro.runtime.bind") == 0)
		return ouro_clos(f_io_bind_ma, 0);
	if (strcmp(name, "ouro.runtime.loop") == 0)
		return ouro_clos(f_runtime_loop, 0);
	if (strcmp(name, "ouro.u8.from_nat.checked") == 0)
		return ouro_clos(f_u8_from_nat, 0);
	if (strcmp(name, "ouro.u32.from_nat.checked") == 0)
		return ouro_clos(f_u32_from_nat, 0);
	if (strcmp(name, "ouro.u64.from_nat.checked") == 0 ||
	    strcmp(name, "ouro.usize.from_nat.checked") == 0)
		return ouro_clos(f_u64_from_nat, 0);
	if (strcmp(name, "ouro.u32.to_nat.bits") == 0)
		return ouro_clos(f_u32_to_nat, 0);
	if (strcmp(name, "ouro.u8.sub.wrap") == 0)
		return ouro_clos(f_u8_sub, 0);
	if (strcmp(name, "ouro.u32.add.wrap") == 0)
		return ouro_clos(f_u32_add, 0);
	if (strcmp(name, "ouro.u32.sub.wrap") == 0)
		return ouro_clos(f_u32_sub, 0);
	if (strncmp(name, "ouro.", 5) == 0) {
		ouro_v *scalar = scalar_primitive(name + 5);
		if (scalar != NULL)
			return scalar;
	}
	if (strcmp(name, "io_pure") == 0)
		return ouro_clos(f_io_pure, 0);
	if (strcmp(name, "io_bind") == 0)
		return ouro_clos(f_io_bind_ma, 0);
	if (strcmp(name, "prim_stdout_write") == 0)
		return ouro_clos(f_stdout, 0);
	if (strcmp(name, "prim_stderr_write") == 0)
		return ouro_clos(f_stderr, 0);
	if (strcmp(name, "prim_stdin_read_line") == 0)
		return ouro_clos(f_stdin, 0);
	if (strcmp(name, "prim_exit") == 0)
		return ouro_clos(f_exit, 0);
	if (strcmp(name, "prim_argv") == 0)
		return ouro_clos(f_argv, 0);
	if (strcmp(name, "prim_env_get") == 0)
		return ouro_clos(f_env, 0);
	if (strcmp(name, "prim_fs_read_file") == 0)
		return ouro_clos(f_fs_read, 0);
	if (strcmp(name, "prim_fs_read_file_status") == 0)
		return ouro_clos(f_fs_read_status, 0);
	if (strcmp(name, "prim_fs_write_file") == 0)
		return ouro_clos(f_fs_write_p, 0);
	if (strcmp(name, "prim_fs_exists") == 0)
		return ouro_clos(f_fs_exists, 0);
	if (strcmp(name, "prim_fs_list_dir") == 0)
		return ouro_clos(f_fs_list, 0);
	if (strcmp(name, "prim_fs_listable") == 0)
		return ouro_clos(f_fs_listable, 0);
	if (strcmp(name, "prim_fs_kind") == 0)
		return ouro_clos(f_fs_kind, 0);
	if (strcmp(name, "prim_fs_realpath") == 0)
		return ouro_clos(f_fs_realpath, 0);
	if (strcmp(name, "ouro.managed.allocated_requested_bytes") == 0)
		return ouro_clos(f_managed_requested_bytes_unavailable, 0);
	if (strcmp(name, "prim_time_now") == 0)
		return ouro_clos(f_time, 0);
	if (strcmp(name, "prim_string_concat") == 0)
		return ouro_clos(f_str_concat, 0);
	if (strcmp(name, "prim_string_length") == 0)
		return ouro_clos(f_str_length, 0);
	if (strcmp(name, "prim_string_byte_at") == 0)
		return ouro_clos(f_str_byte_at, 0);
	if (strcmp(name, "ouro.string.sum_u32_le") == 0)
		return ouro_clos(f_str_sum_u32_le, 0);
	if (strcmp(name, "prim_json_string_parse") == 0)
		return ouro_clos(f_json_string_parse, 0);
	if (strcmp(name, "prim_string_eq") == 0)
		return ouro_clos(f_str_eq, 0);
	if (strcmp(name, "prim_string_slice") == 0)
		return ouro_clos(f_str_slice, 0);
	if (strcmp(name, "prim_string_of_nat") == 0)
		return ouro_clos(f_str_of_nat, 0);
	if (strcmp(name, "prim_string_to_char_codes") == 0)
		return ouro_clos(f_str_to_codes, 0);
	if (strcmp(name, "prim_string_of_char_codes") == 0)
		return ouro_clos(f_str_of_codes, 0);
	if (strcmp(name, "prim_string_starts") == 0)
		return ouro_clos(f_str_starts, 0);
	if (strcmp(name, "prim_string_ends") == 0)
		return ouro_clos(f_str_ends, 0);
	if (strcmp(name, "prim_string_contains") == 0)
		return ouro_clos(f_str_contains, 0);
	if (strcmp(name, "prim_string_index") == 0)
		return ouro_clos(f_str_index, 0);
	if (strcmp(name, "prim_string_split") == 0)
		return ouro_clos(f_str_split, 0);
	if (strcmp(name, "prim_string_replace") == 0)
		return ouro_clos(f_str_replace, 0);
	if (strcmp(name, "prim_string_le") == 0)
		return ouro_clos(f_str_le, 0);
	if (strcmp(name, "prim_string_tokens") == 0)
		return ouro_clos(f_str_tokens, 0);
	if (strcmp(name, "prim_fs_is_dir") == 0)
		return ouro_clos(f_fs_is_dir, 0);
	if (strcmp(name, "prim_fs_mkdir") == 0)
		return ouro_clos(f_fs_mkdir, 0);
	if (strcmp(name, "prim_fs_remove") == 0)
		return ouro_clos(f_fs_remove, 0);
	if (strcmp(name, "prim_fs_temp_file") == 0)
		return ouro_clos(f_fs_temp_file, 0);
	if (strcmp(name, "prim_fs_temp_file_in") == 0)
		return ouro_clos(f_fs_temp_file_in, 0);
	if (strcmp(name, "prim_fs_copy_file") == 0)
		return ouro_clos(f_fs_copy, 0);
	if (strcmp(name, "prim_fs_rename") == 0)
		return ouro_clos(f_fs_rename, 0);
	if (strcmp(name, "prim_fs_replace_file") == 0)
		return ouro_clos(f_fs_replace, 0);
	if (strcmp(name, "prim_stdin_read_bytes") == 0)
		return ouro_clos(f_stdin_bytes, 0);
	if (strcmp(name, "prim_stdout_flush") == 0)
		return ouro_clos(f_stdout_flush, 0);
	if (strcmp(name, "prim_proc_exec") == 0)
		return ouro_clos(f_proc_exec, 0);
	if (strcmp(name, "ouro.process.capture_bounded") == 0)
		return ouro_clos(f_proc_bounded, 0);
	if (strcmp(name, "ouro.process.capture_bounded_at") == 0)
		return ouro_clos(f_proc_bounded_at, 0);
	if (strcmp(name, "ouro.process.inherit") == 0)
		return ouro_clos(f_proc_inherit, 0);
	if (strcmp(name, "ouro.process.capture") == 0)
		return ouro_clos(f_proc_capture, 0);
#ifdef OURO_ENABLE_LOOPBACK
	if (strcmp(name, "ouro.loopback.serve") == 0)
		return ouro_clos(f_loopback_serve, 0);
#endif
	if (strcmp(name, "ouro.http.post") == 0)
		return ouro_clos(f_http_post, 0);
	return 0;
}
