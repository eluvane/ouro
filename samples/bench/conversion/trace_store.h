#ifndef OURO_CONVERSION_TRACE_STORE_H
#define OURO_CONVERSION_TRACE_STORE_H

#include "ouro_rt.h"

typedef struct ConversionTraceStore ConversionTraceStore;

ConversionTraceStore *trace_store_open(const char *path, const char *root, const char **error);
/* Declaration roots and their descendants must stay live and immutable until leave. */
int trace_store_enter_declaration(ConversionTraceStore *store, const ouro_v *mode,
	const ouro_v *item, const ouro_v *environment);
int trace_store_leave_declaration(ConversionTraceStore *store);
/* Query values must stay live for the call. */
int trace_store_query(ConversionTraceStore *store, const ouro_v *fuel,
	const ouro_v *environment, const ouro_v *left, const ouro_v *right, const ouro_v *result);
const char *trace_store_error(const ConversionTraceStore *store);
/* Both calls consume the store. Finish writes the trailer only for a healthy store. */
int trace_store_finish(ConversionTraceStore *store, const char **error);
void trace_store_abort(ConversionTraceStore *store);

#endif
