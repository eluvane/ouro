# RFC 0003: Word, crypto, HTTP-message, and sequential sleep library slice

- Status: accepted
- Authors: Ouro maintainers
- Created: 2026-08-21

## Summary

The original library change added word operations, SHA-256 and HMAC,
HTTP/1.0 messages, and sequential sleep. The
[current runtime](#current-runtime) uses a different HTTP transport.

## Motivation

Peano arithmetic made the 32-bit operations needed for SHA-256 expensive.
Accelerating those operations in the runtime let Ouro implement the
higher-level algorithms and codecs without moving entire crypto and
networking libraries into the host.

## Decision

| Module | Role at acceptance | Limit at acceptance |
| --- | --- | --- |
| [`std/word.ouro`](../../std/word.ouro) | 32-bit bitwise, shift, rotate, and addition operations | Existing kernel numeric types |
| [`std/crypto.ouro`](../../std/crypto.ouro) | SHA-256 and HMAC-SHA256 over byte strings | No signatures or TLS |
| [`std/http.ouro`](../../std/http.ouro) | HTTP/1.0 request and response codec, POST via a host command | No native socket or TLS stack |
| [`std/async.ouro`](../../std/async.ouro) | Sequential sleep and delay helper | No scheduler, race, or green threads |

At acceptance, `prim_http_post` had no runtime binding. The request helper
called the host's `curl` command through the process API. Word operations
used runtime acceleration with ordinary Ouro definitions for checking.

### Current runtime

`http_post` now calls `prim_http_request`. Native Windows uses WinHTTP.
The C host returns status `0` and a transport error for outbound requests.
See [networking](../effects_design.md#networking) for response fields and
failure behavior. [Sequential sleep](../design.md#retained-slice-and-experimental-limits)
uses Windows `Sleep` and blocks the caller.

## Compatibility

The change added modules to the pre-1.0 standard library. Programs that did
not import them were unaffected.

## Trust

The decision changed no kernel rules. Runtime word operations, the original
host `curl` command, clocks, and processes were outside the logical trusted
computing base.

## Validation and documentation

See the [crypto example](../../samples/examples/crypto_demo.ouro),
[SHA-256 and HMAC reference](../practical_stdlib.md#one-shot-sha-256-and-hmac),
and [API index](../api/README.md). Current fixtures cover
[hash behavior](../../tests/native_crypto_hash_laws.ouro),
[HTTP status handling](../../tests/native_managed/http_status.ouro), and
[sequential delay](../../tests/native_async_sleep_probe.ouro).
