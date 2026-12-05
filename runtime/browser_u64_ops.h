#ifndef OURO_BROWSER_U64_OPS_H
#define OURO_BROWSER_U64_OPS_H

#include "ouro_rt.h"

/* Exact primitive keys shared by checked emission and the browser runtime. */
#define OURO_BROWSER_U64_OPS(X) \
	X(AddWrap, "ouro.u64.add.wrap") \
	X(SubWrap, "ouro.u64.sub.wrap") \
	X(MulWrap, "ouro.u64.mul.wrap") \
	X(AddChecked, "ouro.u64.add.checked") \
	X(SubChecked, "ouro.u64.sub.checked") \
	X(MulChecked, "ouro.u64.mul.checked") \
	X(DivChecked, "ouro.u64.div.checked") \
	X(RemChecked, "ouro.u64.rem.checked") \
	X(BitAnd, "ouro.u64.and") \
	X(BitOr, "ouro.u64.or") \
	X(BitXor, "ouro.u64.xor") \
	X(Equal, "ouro.u64.eq") \
	X(Less, "ouro.u64.lt")

ouro_v *ouro_browser_u64_primitive(const char *canonical_key);

#endif
