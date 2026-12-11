# Core artifacts and checked snapshots

Use `ouro.checked-program.v1` to compare what the compiler checked before
and after a source transformation. The [archived JSON format](#archived-json-format)
describes inputs to the retired replay tools. Neither format can be loaded
as an accepted program.

## Current checked snapshot

Run `check` with [`--emit-checked-program`](tooling.md#check-and-evaluate)
for each input with the same compiler and fuel. Use separate output paths
and compare the entire files only if both commands succeed. The
[C driver](../runtime/bootstrap.c) serializes the program before opening
the destination. A failed check or serialization can leave an older file
in place. A failed write or close can leave incomplete output.

The [Ouro serializer](../compiler/checked_program_output.ouro) writes two
ASCII lines, each terminated by LF. The first is `ouro.checked-program.v1`.
The second contains two consecutive lists. Each list starts with its element
count. Every natural number, including the last, ends with one ASCII space.

| List | Order | Contents |
| --- | --- | --- |
| Environment entries | Newest declaration first | Tag `0` for a type and optional body, `1` for an inductive descriptor, `2` for a typed intrinsic or extern binding, `3` for a representation role. |
| Emission bodies | Emission order | Each definition's resolved name and checked Core body, before executable erasure. |

Global references carry the interned spelling as a list of numbers. Local
references carry de Bruijn indices. Renumbering interned names or renaming
a local binder can therefore leave the snapshot unchanged. A change to a
literal byte, a primitive key or a GC policy can change the snapshot even
when the declaration names stay the same.

The [serializer tests](../tests/compiler_checked_output_tests.ouro) check
exact encodings and error order. For example, `CSort 3` emits `1 3` followed
by a space. Exhaustion returns `ErrCode 44 0`. An unknown name or unresolved
string literal returns `ErrCode 46` with the offending identifier.

The [Anvil reader](../scripts/ourosmith/surface/run.py) checks framing.
Surface transformation tests compare complete snapshots. These comparisons
do not reconstruct declarations or check their types. Native lowering
[rechecks the typed program](tcb.md#native-replay)
and its metadata independently of the dump.

## Archived JSON format

The [archived schema](spec/ouro.kernel-core-artifact.v1.schema.json) defines
the JSON transport for the retired OCaml and Python replay tools. It permits
exactly four top-level fields. The `kind` must be
`ouro.kernel-core-artifact.v1`, `name` names the case, `expect` records
`accept` or `reject`, and `decls` contains the ordered declarations.
Declaration kinds are `def`, `axiom` and `ind`. Terms use tagged arrays such
as `Rel`, `Sort` and `StringLit`.

The [archived corpus](../quality/smith/corpus/kernel/) includes negative
cases and fixture metadata. For example,
[`unmarked_axiom.json`](../quality/smith/corpus/kernel/unmarked_axiom.json)
has `origin` and `reason` fields outside the schema. Its `def` has a null body
and `admit` set to false. The schema permits a null body, but the
[historical replay contract](rfc/0002-kernel-core-artifact.md) required an
explicit admission for a bodyless constant. A schema check alone cannot
reproduce that rejection.

## Retained contracts

For a semantic regression, start with the
[retained laws](../tests/compiler_retained_tests.ouro), compiler property
suites and [Anvil Core laws](ouro_smith.md). These typed Ouro fixtures cover
scope and references, declaration order and duplicates, explicit assumptions,
universes, inductives and positivity, case metadata and motives, structural
recursion, substitution, conversion, string normalization and resource limits.

The historical JSON decoder and private OCaml facade, memo and replay APIs
are retired. Use the [compiler checking entry points](kernel_design.md#entry-points-and-results)
to check an ordered declaration list and inspect a typed rejection.
