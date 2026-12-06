#ifndef OURO_LOOPBACK_H
#define OURO_LOOPBACK_H

#include <stddef.h>

typedef struct ouro_loopback_listener ouro_loopback_listener;
typedef struct ouro_loopback_connection ouro_loopback_connection;

typedef enum {
	OURO_LOOPBACK_OK,
	OURO_LOOPBACK_INVALID,
	OURO_LOOPBACK_IO,
	OURO_LOOPBACK_TIMEOUT,
	OURO_LOOPBACK_EOF
} ouro_loopback_status;

enum { OURO_LOOPBACK_MAX_IO = 16384, OURO_LOOPBACK_MAX_TIMEOUT_MS = 60000 };

ouro_loopback_status ouro_loopback_open(unsigned port, ouro_loopback_listener **out,
	unsigned *bound_port);
/* Close each connection before its listener. The connection timeout runs
   from acceptance and is shared by all reads and writes. */
ouro_loopback_status ouro_loopback_accept(ouro_loopback_listener *listener,
	unsigned wait_ms, unsigned connection_ms, ouro_loopback_connection **out);
ouro_loopback_status ouro_loopback_read(ouro_loopback_connection *connection,
	void *buffer, size_t capacity, size_t *received);
ouro_loopback_status ouro_loopback_write(ouro_loopback_connection *connection,
	const void *buffer, size_t length);
void ouro_loopback_close_connection(ouro_loopback_connection *connection);
void ouro_loopback_close_listener(ouro_loopback_listener *listener);

#endif
