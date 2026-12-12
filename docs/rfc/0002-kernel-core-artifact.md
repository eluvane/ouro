# RFC 0002: Versioned kernel core-artifact schema

- Status: superseded by the compiler-owned checking transition
- Authors: Ouro maintainers
- Created: 2026-08-20

This RFC records the retired JSON replay interface. The archived schema
preserves the original format. See
[checked snapshots and retained contracts](../kernel_core_artifact.md) for
the compiler-owned checking path.

## Summary

The independent kernel replay tools consumed a single versioned JSON format,
`ouro.kernel-core-artifact.v1`. It carried candidate declarations from an
untrusted Core producer to the replay tools. The compiler now emits
[`ouro.checked-program.v1`](../kernel_core_artifact.md#current-checked-snapshot)
for comparison after checking succeeds.

Generated C, compiler caches, frontend ASTs, and module artifacts were outside
the replay format. Reuse confers no checking authority.

## Motivation

Without a published boundary, producers could choose incompatible encodings
or mistake a cache entry for checked Core. A versioned schema gave tests,
compiler emitters, and replay tools a common contract for rejecting
malformed input.

## Decision

The [archived schema](../spec/ouro.kernel-core-artifact.v1.schema.json)
defines the original encoding. The top-level `kind` is exactly
`ouro.kernel-core-artifact.v1`. Terms use tagged arrays. Declarations are
definitions (`def`), explicit axioms (`axiom`), or inductive declarations
(`ind`). The replay contract required an explicit admit for a bodyless
constant.

The packaged checker could emit this artifact for validation and replay.
The retired Python codec `core_artifact.py` handled host encoding and
validation. OuroSmith supplemented the
[conformance corpus](../../quality/smith/corpus/kernel/) with typed
generation and known rejection classes. See the
[archived JSON format](../kernel_core_artifact.md#archived-json-format)
for an example of a negative fixture and the limits of schema validation.

## Compatibility

The decision required a new `kind` and RFC for a breaking encoding change.
Version 1 kept its original meaning. Replay rejected unknown tags and
declaration kinds.

## Trust

The schema added no logical trust. Acceptance required structural validation
and kernel checking from a fresh environment.

## Validation and documentation

The original validation plan covered the schema, host validator, artifact
emission, positive and negative corpus, and kernel replay. Today the
[retained laws](../../tests/compiler_retained_tests.ouro) exercise semantic
contracts in Ouro. See [compiler checking](../kernel_design.md) and the
[trusted computing base](../tcb.md) for current acceptance rules.
