# RFC 0004: Source module identity and import names

- Status: proposed
- Authors: Ouro contributors
- Created: 2026-09-26
- Supersedes: none
- Superseded by: none

## Summary

Under the proposal, `import "path.ouro" as A` binds `A` to the declaring
source unit. `A.member` selects a direct declaration of that unit. Plain
imports expose short names when lookup is unique.

The compiler already supports aliases, selective imports, scoped opens and
private declarations. Check the [implemented lookup rules](../syntax.md#modules-and-imports)
and [migration examples](../stability.md#import-migration) when updating
source. The [remaining design questions](#diagnostics-and-remaining-design)
are still open.

## Motivation

The original import prepass removed aliases and qualification before parsing.
The resolver then flattened all imported declarations. If two modules
declared `value`, callers could not distinguish them with `A.value` and
`B.value`. A qualified spelling could also reach a different import.
Adding an import must not silently change the declaration selected by an
existing short name.

## Proposal

### Source identity

The normalized source path identifies a module. The compiler records the
owning path of every declaration, including generated record constructors and
accessors where their generated names are unique. An import alias is local to
the file containing its import and binds to the canonical path. Importing
one unit through equivalent spellings or several paths through the graph
preserves its identity. Supplying two distinct units under the same
normalized path is an error. Input order cannot select a body.

### Qualified and bare references

`A.member` searches direct declarations of the module bound to `A`. It never
falls back to the flattened import closure. To qualify a transitive
dependency, import its declaring file directly. A local binder named `A`
cannot redirect `A.member`. A missing direct member and an unbound dotted
prefix have [distinct diagnostics](#diagnostics-and-remaining-design).

Bare lookup uses the first matching scope in this order.

1. A lexical term binder.
2. A declaration owned by the current file.
3. A local `open A in expression`, from the innermost open outwards.
   Each open selects direct declarations of its alias target and applies
   only inside its expression.
4. A unique visible imported name. Distinct imported owners of the same
   visible name make a bare reference ambiguous.

### Selective imports

`import "a.ouro" as A exposing (value as chosen, TypeName,)` selects direct
declarations of that file. The optional `as` in an item changes the name
used for bare references and local opens.

| Reference | Result for this import |
| --- | --- |
| `chosen` or `open A in chosen` | Selects the original `value` declaration. |
| `A.value` | Uses the original member name. |
| `A.chosen` | Rejected. The rename creates no qualified member. |
| `value` | Hidden on this import path. |

`exposing ()` grants no names. Repeated imports of the same canonical file
in one source unit must use the same selector clause. A selector cannot
import a transitive name. Plain imports inherit the target's exported
bindings, including local names introduced by a selective import. Each
importing file has its own selectors. An independent unrestricted path
can expose a declaration hidden on another path.

### Resolution and checking

When the resolver reaches a selective import, it gives each imported
declaration its own internal identity. A hidden bare name cannot accidentally
retain a flattened identifier. Generated record references require an exact
compiler-issued marker, record owner, and member grant. The symbol must be
visible in the importing file's effective scope.

Name resolution runs before lowering and emits unique internal identities for
distinct declarations. It does not discard imports, declarations, or bodies.
The existing compiler-owned declaration checker still receives the complete
ordered import closure and decides acceptance. Missing units, cycles, name
resolution exhaustion, and malformed source remain typed failures.

### Implementation scope

The original proposal deferred private declarations, explicit re-exports,
and two same-named record declarations. Record generation used a shared
registry before declaration ownership was assigned.

The [module registry](../../compiler/module_registry.ouro) resolves each
file's references against its own declarations and the exports reachable
through its imports. This includes graphs that contain only plain imports.
A root importing two independent files gives neither file access to the
other's declarations. The declaring file can use its private names. Other files
cannot reach them through plain imports, selectors, aliases, local opens,
or generated record references. Explicit re-export control remains outside
the supported syntax.

A graph with only plain imports and no private declarations retains the
duplicate-declaration error for collisions. Adding private declarations
to such a graph still leaves public collisions invalid.

## Compatibility and migration

Existing plain imports with unique short names keep their spelling. If two
siblings previously shared names through their common importer, add a plain
import to the file that uses the declaration. Code that
relied on `A.member` to find a declaration from another imported file must
import that file directly and use its own alias. In a graph with aliases or
selectors, qualify an ambiguous imported reference or use a scoped open.
Rename any existing binder or declaration named `private` before upgrading.

Selective imports restrict names, including constructor and accessor names.
Select all needed direct members or use an unrestricted import. An alias can
still qualify only selected members under their original spelling. The full
import closure remains checked. Tooling that merely harvests import paths does
not become an acceptance authority for selector semantics.

Colliding `IO`, `io_bind`, or `pure` wrapper names currently report ambiguity
even when qualified. Their lowering uses a single legacy operation slot.
The compiler refuses to choose a wrapper by spelling. String and
represented List/Unit literal hints instead use intrinsic and representation
role declarations, with the checker validating those roles before acceptance.

The formatter, dependency scanners, package tooling, diagnostics, and
source-span mapping need their existing gates before release. The alias and
open prepass preserves source length and line endings when it masks syntax.
The record prepass has its own source mapping contract.

## Trust and security

The compiler frontend owns module identity and name resolution. This proposal
adds no IO, network, process, or checker dependency. It does not
expand the pure checker allowlist. Every reached imported body remains in the
checker input, including bodies that no source reference uses. Source rewrites
or analyzer facts alone cannot authorize a declaration.

## Alternatives

Textually removing `A.` retains the existing collision and foreign-member
problems. Accepting the first short-name match makes behavior depend on import
order. Rejecting all collisions prevents two libraries with the same short
name from being used together. A canonical module-and-declaration identity
allows explicit disambiguation while preserving ordinary imports.

## Validation

The [compiler driver fixtures](../../tests/compiler_driver_tests.ouro)
exercise source-level imports, record access, and visibility. The
[module name tests](../../tests/compiler_module_names_tests.ouro) check
lookup, collisions, and export maps directly.

Compiler fixtures need distinct modules with the same short name, qualified
selection of both, rejected ambiguous bare use, rejected unknown alias and
member, direct versus transitive qualification, and path normalization.
Fixtures must cover local binder and record-projection collisions, file-local
alias scope, generated record declarations, cycles, and an invalid imported
body that remains rejected when unused.

Selective fixtures need local renames, empty clauses, hidden
bare/qualified/open/constructor/accessor references,
cross-file selectors, transitive plain inheritance, and an independent plain
path.

Parser, source-span, formatter, dependency-tool, package, and checker
suites retain their existing gates. [Stage-loop evidence](../build.md#generated-artifacts-and-stage-loop)
is required before any generated bootstrap update.

## Documentation

Keep [module syntax](../syntax.md#modules-and-imports),
[grouped imports](../language/ergonomic_syntax.md#grouped-imports),
[frontend architecture](../architecture.md#source-and-frontend), and the
[checking boundary](../tcb.md#compiler-checking-boundary) in sync with
changes to lookup and visibility.

## Diagnostics and remaining design

| Code | Failure |
| --- | --- |
| 11 | Raw source contains a compiler marker. |
| 77 | An unknown dotted prefix fails record projection. |
| 95 | The requested member is missing or hidden. |
| 96 | An imported short name is ambiguous or visible public names collide in a plain graph with private declarations. |
| 97 | Name resolution exhausted its fuel. |
| 98 | The name mapping is malformed or a qualified marker occurs in a declaration or binder. |

The broader privacy and re-export contract still needs a decision.
