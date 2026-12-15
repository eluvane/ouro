/* Runtime for generated C. Constructors carry a tag and fields. Closures
   carry a linked environment indexed by compiled references. Clone phase
   results into the permanent heap before resetting the phase heap. */
#ifndef OURO_RT_H
#define OURO_RT_H

#include <stdio.h> /* FILE, for ouro_write_codes */
#include <stdint.h>
#ifdef _WIN32
#include <wchar.h>
#endif

typedef struct ouro_v ouro_v;
typedef struct ouro_env ouro_env;
typedef struct ouro_heap_context ouro_heap_context;

#define OURO_TAG_CLOS (-1)
#define OURO_TAG_STR (-2)
#define OURO_TAG_THUNK (-3)
#define OURO_TAG_NAT (-4)
#define OURO_TAG_BYTES (-5)
#define OURO_TAG_CAT (-6)
#define OURO_TAG_BIG_NAT (-7)

/* One 24-byte cell for every value. The payload is variant-specific:
   constructors and OURO_TAG_CAT keep up to two fields inline and larger
   field lists directly after the cell (see ouro_fields), closures and
   thunks keep their code and environment, strings and byte strings keep
   their bytes, small packed nats use n, and larger naturals keep n
   little-endian 32-bit limbs after the cell. Generated C never reads these
   members; it goes through ouro_ctor / ouro_case / ouro_app / ouro_get. */
struct ouro_v {
	int tag;
	int n;
	union {
		ouro_v *inl[2];
		struct {
			ouro_v *(*fn)(ouro_env *, ouro_v *);
			ouro_env *env;
		} c;
		const char *s;
	} u;
};

struct ouro_env {
	ouro_v *v;
	ouro_env *next;
};

#define OURO_INLINE_FIELDS 2

/* Field vector of a constructor or concat cell; valid for tag >= 0 and
   OURO_TAG_CAT only. Never call it on closures, strings, or packed nats. */
static inline ouro_v **ouro_fields(ouro_v *v)
{
	return v->n <= OURO_INLINE_FIELDS ? v->u.inl : (ouro_v **)(v + 1);
}

#define OURO_F(v, i) (ouro_fields(v)[(i)])

void *ouro_alloc(unsigned long size);
/* Host seam: clone survivors, then drop the phase bump. Used between
   compile/lower stages when the C arena would otherwise retain every
   temporary from the previous unit or declaration. */
ouro_v *ouro_keep(ouro_v *v);
void ouro_static_begin(void);
void ouro_static_end(void);
void ouro_perm_begin(void);
void ouro_perm_end(void);
void ouro_perm_select(int bank);
void ouro_perm_reset_bank(int bank);
void *ouro_perm_alloc(unsigned long size);
ouro_v *ouro_clone_perm(ouro_v *v);
ouro_v *ouro_clone_perm_with_stack_scratch(ouro_v *v);
/* Like ouro_clone_perm, but only static nodes are shared. A perm spine
   with phase children is copied instead of returned as-is. */
ouro_v *ouro_clone_perm_deep(ouro_v *v);
/* Copy only phase nodes allocated after ouro_heap_mark onto the permanent
   bank. Earlier phase and permanent nodes stay shared. */
ouro_v *ouro_clone_since_mark(ouro_v *v);
void ouro_gc_set_stack_base(void *p);
void ouro_gc_collect(void);
void ouro_gc_push_root(ouro_v **slot);
void ouro_gc_pop_roots(unsigned long n);
unsigned long ouro_gc_root_count(void);
void ouro_heap_report(const char *label);
unsigned long long ouro_heap_live_bytes(void);
unsigned long long ouro_heap_total_alloc_bytes(void);
/* Phase bytes returned early by ouro_app / ouro_case (see ouro_rt.c). */
unsigned long long ouro_heap_reclaimed_bytes(void);
void ouro_heap_mark(void);
void ouro_heap_mark_save(unsigned long *n, unsigned long *used);
void ouro_heap_mark_restore(unsigned long n, unsigned long used);
void ouro_heap_reset(void);
void ouro_heap_discard_phase(void);
/* Suspend the caller's phase/permanent banks while a bounded host operation
   uses fresh banks. Leave restores the caller's allocation domain and copies
   only the survivor nodes allocated in the nested banks. Caller-owned intern
   and AST identities are shared so repeated parses do not recopy the table. */
ouro_heap_context *ouro_heap_context_enter(void);
ouro_v *ouro_heap_context_leave(ouro_heap_context *context, ouro_v *survivor);
void ouro_rt_warmup(void);

/* Nullary constructors and short unary chains can share immutable cells. */
ouro_v *ouro_ctor(int tag, int n, ouro_v **fields);

static inline ouro_v *ouro_ctor_chain(unsigned long depth)
{
	ouro_v *value = ouro_ctor(0, 0, 0);
	while (depth != 0) {
		value = ouro_ctor(1, 1, &value);
		depth--;
	}
	return value;
}

ouro_v *ouro_clos(ouro_v *(*fn)(ouro_env *, ouro_v *), ouro_env *env);
/* Self-referential closure: the value is pushed onto its own environment. */
ouro_v *ouro_fix(ouro_v *(*fn)(ouro_env *, ouro_v *), ouro_env *env);
/* A branch without fields stays unevaluated until ouro_case selects it. */
ouro_v *ouro_thunk(ouro_v *(*fn)(ouro_env *, ouro_v *), ouro_env *env);
ouro_v *ouro_str(const char *s);
/* Borrow a static C literal. len excludes its trailing terminator. */
ouro_v *ouro_str_literal(const char *s, size_t len);
/* Adjacent empty literals reject pointer arguments. */
#define OURO_STR_LITERAL(text) \
	ouro_str_literal("" text "", sizeof("" text "") - 1U)
/* Copy len readable bytes, including embedded NULs, and append a NUL.
   The byte count must fit in int. */
ouro_v *ouro_str_copy_prefix(const char *s, unsigned long len);

/* Host-side construction of the standard Nat/List layout (Z=0, S=1, Nil=0,
   Cons=1). Lets a C host feed real input into compiled Ouro without any
   algorithm in C. */
ouro_v *ouro_nat(unsigned long n);
/* Full 64-bit Nat construction for byte counts and peaks. */
ouro_v *ouro_nat_u64(uint64_t number);
/* Checked host-size conversion; no truncation of a large or malformed Nat. */
int ouro_nat_to_ulong(ouro_v *value, unsigned long *out);
int ouro_nat_to_u64(ouro_v *value, uint64_t *out);
uint32_t ouro_nat_low32(ouro_v *value);
uint64_t ouro_nat_low64(ouro_v *value);
ouro_v *ouro_nat_decimal(ouro_v *value);
ouro_v *ouro_bytes(const unsigned char *b, unsigned long len);
/* One-cell packed byte string. The lexer matches it as List Nat. */
ouro_v *ouro_packed(const unsigned char *b, unsigned long len);
/* Copy both byte ranges. Return NULL for a null input or a sum above INT_MAX. */
ouro_v *ouro_packed_concat(const char *left, unsigned long left_len,
			   const char *right, unsigned long right_len);
/* Borrow a NUL-terminated suffix from a packed buffer that outlives it.
   The byte offset start must be at most the buffer length. */
ouro_v *ouro_packed_suffix(ouro_v *source, unsigned long start);
ouro_v *ouro_string_codes(const char *s);
void ouro_slash_path(char *p);
void ouro_write_codes(ouro_v *list, FILE *out);

/* Host text boundaries; POSIX retains its native byte paths and argv. */
int ouro_host_utf8_argv(int *argc, char ***argv);
FILE *ouro_host_fopen(const char *path, const char *mode);
#ifdef _WIN32
unsigned long ouro_host_wide_path(const char *path, wchar_t **output);
#endif

ouro_env *ouro_cons(ouro_v *v, ouro_env *next);
ouro_v *ouro_get(ouro_env *env, int k);

#if defined(__OPTIMIZE__) && !defined(OURO_RT_DEFINE_GET)
static inline ouro_v *ouro_get_inline(ouro_env *env, int k)
{
	if (env != 0 && k <= 1) {
		ouro_env *slot = k == 1 ? env->next : env;
		if (slot != 0)
			return slot->v;
	}
	return ouro_get(env, k);
}

#define ouro_get(env, k) ouro_get_inline((env), (k))
#endif

/* Application for generated code. The dispatcher may reclaim a single-use
   closure at the top of the phase heap before its body runs. After the
   body returns, it may reclaim the environment spine and move a small
   constructor result. Callers must not use f again after ouro_app. */
ouro_v *ouro_app(ouro_v *f, ouro_v *a);
/* Application for handwritten hosts. The dispatcher borrows the closure
   so the host can reuse it while its heap stays live. */
ouro_v *ouro_apply(ouro_v *f, ouro_v *a);
/* Branch dispatch: branches stay curried, the scrutinee's fields are applied
   here, so the emitter needs no name for the match itself. Fresh branch cells
   that sit on top of the phase heap are reclaimed once the arm is chosen;
   callers must not reuse the branch array after ouro_case. */
ouro_v *ouro_case(ouro_v *s, int n, ouro_v **branches);
ouro_v *ouro_err(int code);

/* Host replacements for extracted Peano/list recursion. Same values, linear
   work. The C emitter does not rewrite tail calls; ouro1 needs these to print
   a compiler module without quadratic Peano append. */
ouro_v *ouro_fast(const char *name);

/* Return -1 to use the ordinary traversal for an unsupported input. */
typedef int (*ouro_mem_nat_probe)(ouro_v *name, ouro_v *list);
ouro_mem_nat_probe ouro_set_mem_nat_probe(ouro_mem_nat_probe probe);

/* Render constructor N as {t:N,a:[...]}. */
void ouro_show(ouro_v *v);
void ouro_show_line(ouro_v *v);

/* Last intern table from the frontend glue compile (ids → names). */
ouro_v *ouro_fe_last_intern(void);

/* Views of the last successful CheckedProgram, before the legacy projection. */
ouro_v *ouro_fe_checked_dump(ouro_v *fuel);
ouro_v *ouro_fe_checked_type_globals(ouro_v *fuel);
ouro_v *ouro_fe_checked_c_shims(void);
int ouro_fe_checked_eval_is_nat(ouro_v *fuel);
ouro_v *ouro_fe_checked_emission_cores(ouro_v *fuel);
/* Return the type globals and keep the erasure closure in the current phase. */
ouro_v *ouro_fe_checked_emission_plan(ouro_v *fuel, ouro_v **prepare_cores);
/* Explicit C ownership boundary: discards phase storage and replaces both
   permanent banks. The caller must retain unrelated data outside those banks.
   The curried entry instead isolates work storage for ordinary Ouro callers.
   Both return CompResult CheckedProgram when frontend_link.c is linked. */
ouro_v *ouro_fe_compile_checked_units(ouro_v *fuel, ouro_v *root, ouro_v *files);
ouro_v *ouro_fe_compile_checked_units_clos(void);

#endif
