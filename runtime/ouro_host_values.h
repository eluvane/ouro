/* Value decoding shared by the bootstrap and split frontend host adapters. */
#ifndef OURO_HOST_VALUES_H
#define OURO_HOST_VALUES_H
#include "ouro_rt.h"
#include <limits.h>
#include <string.h>
#include <stdlib.h>

static inline int list_done(ouro_v *cur)
{
	if (cur == 0)
		return 1;
	if (cur->tag == 0 && cur->n == 0)
		return 1;
	if (cur->tag == OURO_TAG_NAT && cur->n == 0)
		return 1;
	if (cur->tag == OURO_TAG_BYTES && cur->n == 0)
		return 1;
	return 0;
}

static inline unsigned long as_nat(ouro_v *v)
{
	unsigned long n = 0;
	if (v != 0 && v->tag == OURO_TAG_NAT && v->n >= 0)
		return (unsigned long)v->n;
	if (v != 0 && !ouro_nat_to_ulong(v, &n)) {
		fputs("ouro host: Nat does not fit the host operation\n", stderr);
		exit(1);
	}
	return n;
}

struct core_body {
	ouro_v *term;
	const char *name; /* Borrowed from the C name table. */
};

struct core_list_branch {
	ouro_v *node;
	ouro_v *slow;
	int move_slow;
};

struct core_list_cursor {
	struct core_list_branch stack[256];
	int depth;
};

static inline void start_core_list(struct core_list_cursor *cursor, ouro_v *list)
{
	cursor->depth = 1;
	cursor->stack[0] = (struct core_list_branch){list, list, 0};
}

static inline const char *next_core_pair(struct core_list_cursor *cursor, ouro_v **pair)
{
	*pair = 0;
	while (cursor->depth > 0) {
		struct core_list_branch *branch = &cursor->stack[cursor->depth - 1];
		ouro_v *node = branch->node;
		ouro_v *head;
		if (!node)
			return "null core list";
		if (list_done(node)) {
			cursor->depth--;
			continue;
		}
		if (node->n != 2 || (node->tag != 1 && node->tag != OURO_TAG_CAT))
			return "cores is not a list";
		head = OURO_F(node, 0);
		branch->node = OURO_F(node, 1);
		/* Each frame follows right links. Its slow pointer stays on that
		   path while a nested frame visits the left side of a concat. */
		if (branch->move_slow)
			branch->slow = OURO_F(branch->slow, 1);
		branch->move_slow = !branch->move_slow;
		if (branch->node == branch->slow)
			return "cycle in core list";
		if (node->tag == OURO_TAG_CAT) {
			if (cursor->depth == (int)(sizeof cursor->stack / sizeof cursor->stack[0]))
				return "cores nest too deep";
			cursor->stack[cursor->depth++] = (struct core_list_branch){head, head, 0};
			continue;
		}
		if (!head || head->tag != 0 || head->n != 2 ||
		    !OURO_F(head, 0) || !OURO_F(head, 1))
			return "core pair expected";
		*pair = head;
		return 0;
	}
	return 0;
}

static inline const char *checked_core_count(ouro_v *checked, int *count)
{
	struct core_list_cursor cursor;
	ouro_v *pair;
	const char *error;
	start_core_list(&cursor, checked);
	*count = 0;
	while (!(error = next_core_pair(&cursor, &pair)) && pair) {
		if (*count == INT_MAX)
			return "core count exceeds host index range";
		(*count)++;
	}
	return error;
}

static inline const char *collect_emission_cores(ouro_v *checked, ouro_v *prepared,
		int count, ouro_v **ids, struct core_body *bodies, FILE *progress)
{
	struct core_list_cursor source, emission;
	int i = 0;
	start_core_list(&source, checked);
	start_core_list(&emission, prepared);
	for (;;) {
		ouro_v *original, *body;
		unsigned long source_id, emitted_id;
		const char *error = next_core_pair(&source, &original);
		if (!error)
			error = next_core_pair(&emission, &body);
		if (error)
			return error;
		if (!original && !body && i == count)
			return 0;
		if (!original || !body || i >= count)
			return "checked and prepared core counts differ";
		if (!ouro_nat_to_ulong(OURO_F(original, 0), &source_id) ||
		    !ouro_nat_to_ulong(OURO_F(body, 0), &emitted_id))
			return "invalid core ID";
		if (source_id != emitted_id)
			return "checked and prepared core IDs differ";
		ids[i] = OURO_F(body, 0);
		bodies[i].term = OURO_F(body, 1);
		i++;
		if (progress && (i & 63) == 0) {
			fprintf(progress, "ouro1: walk n=%d sp=%d\n", i, emission.depth - 1);
			fflush(progress);
		}
	}
}

static inline int codes_to_buf(ouro_v *xs, char *buf, int cap)
{
	int n = 0;
	ouro_v *stack[64];
	int sp = 0;
	for (;;) {
		if (list_done(xs)) {
			if (sp == 0) {
				if (n < cap)
					buf[n] = 0;
				return n;
			}
			xs = stack[--sp];
			continue;
		}
		if (xs->tag == OURO_TAG_CAT && xs->n == 2) {
			if (sp < 63)
				stack[sp++] = OURO_F(xs, 1);
			xs = OURO_F(xs, 0);
			continue;
		}
		if (xs->tag == OURO_TAG_BYTES) {
			int k = xs->n;
			if (k > cap - 1 - n)
				k = cap - 1 - n;
			if (k > 0 && xs->u.s != 0)
				memcpy(buf + n, xs->u.s, (size_t)k);
			n += k;
			if (sp == 0) {
				if (n < cap)
					buf[n] = 0;
				return n;
			}
			xs = stack[--sp];
			continue;
		}
		if (xs->tag == 1 && xs->n == 2) {
			unsigned long b = as_nat(OURO_F(xs, 0));
			if (n < cap - 1)
				buf[n++] = (char)(b & 0xFFUL);
			xs = OURO_F(xs, 1);
			continue;
		}
		if (n < cap)
			buf[n] = 0;
		return n;
	}
}

#endif
