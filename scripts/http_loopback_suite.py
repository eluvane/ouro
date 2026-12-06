#!/usr/bin/env python3
"""Run the validate-http binary against the local TCP stack."""

import argparse
import queue
import re
import socket
import subprocess
import threading
import time
from pathlib import Path


def bound_port(process: subprocess.Popen) -> int:
    lines = queue.Queue()
    threading.Thread(target=lambda: lines.put(process.stdout.readline()), daemon=True).start()
    try:
        line = lines.get(timeout=10).strip()
    except queue.Empty as exc:
        raise RuntimeError("validate-http did not announce its address") from exc
    match = re.fullmatch(rb"http://127\.0\.0\.1:([1-9][0-9]{0,4})", line)
    if match is None or int(match[1]) > 65535:
        raise RuntimeError(f"invalid validate-http address: {line!r}")
    return int(match[1])


def exchange(port: int, request: bytes) -> bytes:
    with socket.create_connection(("127.0.0.1", port), timeout=5) as client:
        client.sendall(request)
        result = bytearray()
        while chunk := client.recv(4096):
            result.extend(chunk)
            if len(result) > 16384:
                raise AssertionError("response exceeded the transport limit")
    return bytes(result)


def expect(port: int, request: bytes, status: bytes, body: bytes) -> None:
    response = exchange(port, request)
    head, separator, actual = response.partition(b"\r\n\r\n")
    lines = head.split(b"\r\n")
    if (not separator or not lines[0].startswith(b"HTTP/1.1 " + status + b" ")
            or lines.count(b"Content-Length: " + str(len(body)).encode()) != 1
            or lines.count(b"Connection: close") != 1 or actual != body):
        raise AssertionError(f"expected {status!r} and {body!r}, received {response!r}")


def post(body: bytes) -> bytes:
    return (b"POST /validate HTTP/1.1\r\nHost: localhost\r\nContent-Length: "
            + str(len(body)).encode() + b"\r\n\r\n" + body)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    binary = parser.parse_args().binary.resolve()
    with subprocess.Popen([str(binary), "0", "7"], stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
        try:
            port = bound_port(process)
            expect(port, post(b'{"port":8080}'), b"200", b'{"ok":true}')
            expect(port, post(b"{"), b"400", b'{"error":"invalid JSON or JSON limits exceeded"}')
            expect(port, post(b'{"port":65536}'), b"422",
                   b'{"errors":["port must be an integer from 1 to 65535"]}')
            expect(port, b"POST /validate HTTP/1.1\r\nHost: localhost\r\nContent-Length: 4097\r\n\r\n", b"413", b"")
            expect(port, b"POST /validate HTTP/1.1\r\nHost: localhost\r\nContent-Length: 0\r\n"
                   b"Content-Length: 0\r\n\r\n", b"400", b"")
            started = time.monotonic()
            if exchange(port, b"POST /validate HTTP/1.1\r\nHost:") != b"":
                raise AssertionError("incomplete request received a response")
            if time.monotonic() - started < 1.5:
                raise AssertionError("incomplete request closed before its deadline")
            expect(port, post(b'{"port":1}'), b"200", b'{"ok":true}')
            stdout, stderr = process.communicate(timeout=5)
            if process.returncode != 0 or stdout or stderr:
                raise AssertionError(f"validate-http exited {process.returncode}: {stdout!r} {stderr!r}")
        finally:
            if process.poll() is None:
                process.kill()
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=4):
            raise AssertionError("listener still accepts connections after service exit")
    except ConnectionRefusedError:
        pass
    print("PASS validate-http loopback responses, deadline, and shutdown")


if __name__ == "__main__":
    main()
