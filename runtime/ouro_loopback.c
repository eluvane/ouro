#define _POSIX_C_SOURCE 200809L
#ifdef __APPLE__
#define _DARWIN_C_SOURCE 1
#endif
#include "ouro_loopback.h"

#include <stdint.h>
#include <stdlib.h>

#ifdef _WIN32
#include <winsock2.h>
#include <windows.h>
typedef SOCKET loopback_socket;
typedef int loopback_address_length;
#define LOOPBACK_INVALID_SOCKET INVALID_SOCKET
#define loopback_close_socket closesocket
#else
#include <errno.h>
#include <fcntl.h>
#include <netinet/in.h>
#include <poll.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>
typedef int loopback_socket;
typedef socklen_t loopback_address_length;
#define LOOPBACK_INVALID_SOCKET (-1)
#define loopback_close_socket close
#endif

struct ouro_loopback_listener {
	loopback_socket socket;
};

struct ouro_loopback_connection {
	loopback_socket socket;
	uint64_t deadline;
};

static int loopback_now(uint64_t *now)
{
#ifdef _WIN32
	*now = GetTickCount64();
#else
	struct timespec t;
	if (clock_gettime(CLOCK_MONOTONIC, &t) != 0)
		return 0;
	*now = (uint64_t)t.tv_sec * 1000 + (uint64_t)t.tv_nsec / 1000000;
#endif
	return 1;
}

static int loopback_retry(void)
{
#ifdef _WIN32
	int error = WSAGetLastError();
	return error == WSAEWOULDBLOCK || error == WSAEINTR;
#else
	return errno == EAGAIN || errno == EWOULDBLOCK || errno == EINTR;
#endif
}

static int loopback_configure(loopback_socket socket)
{
#ifdef _WIN32
	u_long nonblocking = 1;
	return SetHandleInformation((HANDLE)socket, HANDLE_FLAG_INHERIT, 0) &&
		ioctlsocket(socket, FIONBIO, &nonblocking) == 0;
#else
	int flags = fcntl(socket, F_GETFL);
	if (flags < 0 || fcntl(socket, F_SETFL, flags | O_NONBLOCK) < 0 ||
		fcntl(socket, F_SETFD, FD_CLOEXEC) < 0)
		return 0;
#ifdef SO_NOSIGPIPE
	int enabled = 1;
	if (setsockopt(socket, SOL_SOCKET, SO_NOSIGPIPE, &enabled, sizeof enabled) < 0)
		return 0;
#endif
	return 1;
#endif
}

static ouro_loopback_status loopback_wait(loopback_socket socket, uint64_t deadline,
	int writing)
{
	for (;;) {
		uint64_t now;
		int ready;
		if (!loopback_now(&now))
			return OURO_LOOPBACK_IO;
		if (now >= deadline)
			return OURO_LOOPBACK_TIMEOUT;
#ifdef _WIN32
		WSAPOLLFD fd = {socket, writing ? POLLWRNORM : POLLRDNORM, 0};
		ready = WSAPoll(&fd, 1, (int)(deadline - now));
#else
		struct pollfd fd = {socket, writing ? POLLOUT : POLLIN, 0};
		ready = poll(&fd, 1, (int)(deadline - now));
#endif
		if (ready > 0) {
			if (fd.revents & POLLNVAL || !loopback_now(&now))
				return OURO_LOOPBACK_IO;
			return now < deadline ? OURO_LOOPBACK_OK : OURO_LOOPBACK_TIMEOUT;
		}
		if (ready < 0 && !loopback_retry())
			return OURO_LOOPBACK_IO;
	}
}

ouro_loopback_status ouro_loopback_open(unsigned port, ouro_loopback_listener **out,
	unsigned *bound_port)
{
	struct sockaddr_in address = {0};
	loopback_address_length length = sizeof address;
	ouro_loopback_listener *listener;
	loopback_socket listener_socket;
#ifdef _WIN32
	WSADATA data;
#endif
	*out = NULL;
	*bound_port = 0;
	if (port > 65535)
		return OURO_LOOPBACK_INVALID;
#ifdef _WIN32
	if (WSAStartup(MAKEWORD(2, 2), &data) != 0)
		return OURO_LOOPBACK_IO;
	listener_socket = WSASocketW(AF_INET, SOCK_STREAM, IPPROTO_TCP, NULL, 0,
		WSA_FLAG_NO_HANDLE_INHERIT);
#else
	listener_socket = socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
#endif
	if (listener_socket == LOOPBACK_INVALID_SOCKET)
		goto fail_start;
#ifdef _WIN32
	{
		BOOL exclusive = TRUE;
		if (setsockopt(listener_socket, SOL_SOCKET, SO_EXCLUSIVEADDRUSE,
			(const char *)&exclusive, sizeof exclusive) != 0)
			goto fail_socket;
	}
#endif
	address.sin_family = AF_INET;
	address.sin_port = htons((uint16_t)port);
	address.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
	if (!loopback_configure(listener_socket) ||
		bind(listener_socket, (struct sockaddr *)&address, sizeof address) != 0 ||
		listen(listener_socket, 4) != 0 ||
		getsockname(listener_socket, (struct sockaddr *)&address, &length) != 0)
		goto fail_socket;
	listener = malloc(sizeof *listener);
	if (!listener)
		goto fail_socket;
	listener->socket = listener_socket;
	*out = listener;
	*bound_port = ntohs(address.sin_port);
	return OURO_LOOPBACK_OK;

fail_socket:
	loopback_close_socket(listener_socket);
fail_start:
#ifdef _WIN32
	WSACleanup();
#endif
	return OURO_LOOPBACK_IO;
}

ouro_loopback_status ouro_loopback_accept(ouro_loopback_listener *listener,
	unsigned wait_ms, unsigned connection_ms, ouro_loopback_connection **out)
{
	uint64_t now, deadline;
	loopback_socket client;
	ouro_loopback_connection *connection;
	*out = NULL;
	if (!listener || wait_ms == 0 || wait_ms > OURO_LOOPBACK_MAX_TIMEOUT_MS ||
		connection_ms == 0 || connection_ms > OURO_LOOPBACK_MAX_TIMEOUT_MS)
		return OURO_LOOPBACK_INVALID;
	if (!loopback_now(&now))
		return OURO_LOOPBACK_IO;
	deadline = now + wait_ms;
	for (;;) {
		ouro_loopback_status status = loopback_wait(listener->socket, deadline, 0);
		if (status != OURO_LOOPBACK_OK)
			return status;
#ifdef _WIN32
		client = WSAAccept(listener->socket, NULL, NULL, NULL, 0);
#else
		client = accept(listener->socket, NULL, NULL);
#endif
		if (client != LOOPBACK_INVALID_SOCKET)
			break;
		if (!loopback_retry())
			return OURO_LOOPBACK_IO;
	}
	if (!loopback_now(&now) || !loopback_configure(client)) {
		loopback_close_socket(client);
		return OURO_LOOPBACK_IO;
	}
	connection = malloc(sizeof *connection);
	if (!connection) {
		loopback_close_socket(client);
		return OURO_LOOPBACK_IO;
	}
	connection->socket = client;
	connection->deadline = now + connection_ms;
	*out = connection;
	return OURO_LOOPBACK_OK;
}

ouro_loopback_status ouro_loopback_read(ouro_loopback_connection *connection,
	void *buffer, size_t capacity, size_t *received)
{
	*received = 0;
	if (!connection || !buffer || capacity == 0 || capacity > OURO_LOOPBACK_MAX_IO)
		return OURO_LOOPBACK_INVALID;
	for (;;) {
		ouro_loopback_status status = loopback_wait(connection->socket, connection->deadline, 0);
		int count;
		if (status != OURO_LOOPBACK_OK)
			return status;
		count = (int)recv(connection->socket, buffer, (int)capacity, 0);
		if (count > 0) {
			*received = (size_t)count;
			return OURO_LOOPBACK_OK;
		}
		if (count == 0)
			return OURO_LOOPBACK_EOF;
		if (!loopback_retry())
			return OURO_LOOPBACK_IO;
	}
}

ouro_loopback_status ouro_loopback_write(ouro_loopback_connection *connection,
	const void *buffer, size_t length)
{
	const char *bytes = buffer;
	int flags = 0;
#ifdef MSG_NOSIGNAL
	flags = MSG_NOSIGNAL;
#endif
	if (!connection || !buffer || length > OURO_LOOPBACK_MAX_IO)
		return OURO_LOOPBACK_INVALID;
	while (length > 0) {
		ouro_loopback_status status = loopback_wait(connection->socket, connection->deadline, 1);
		int count;
		if (status != OURO_LOOPBACK_OK)
			return status;
		count = (int)send(connection->socket, bytes, (int)length, flags);
		if (count > 0) {
			bytes += count;
			length -= (size_t)count;
		} else if (count == 0 || !loopback_retry()) {
			return OURO_LOOPBACK_IO;
		}
	}
	return OURO_LOOPBACK_OK;
}

void ouro_loopback_close_connection(ouro_loopback_connection *connection)
{
	if (connection) {
		loopback_close_socket(connection->socket);
		free(connection);
	}
}

void ouro_loopback_close_listener(ouro_loopback_listener *listener)
{
	if (listener) {
		loopback_close_socket(listener->socket);
		free(listener);
#ifdef _WIN32
		WSACleanup();
#endif
	}
}
