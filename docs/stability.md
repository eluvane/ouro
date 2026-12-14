# Stability and compatibility

Ouro is pre-1.0 research software. The `0.x` series permits
[breaking changes](#what-counts-as-breaking). Before upgrading, check the
[policy for each interface](#current-promises) and the
[import migration guide](#import-migration).

## Versioning

[Releasing](releasing.md#version) identifies release tags and shared version
files. For each breaking user-visible change, update the canonical page,
add tests or fixtures, and explain how to migrate. Substantial language or
trust-boundary changes also need an [RFC](rfc/README.md#process).

## Current promises

| Surface | Pre-1.0 policy |
| --- | --- |
| Kernel/core acceptance | Changes are deliberate, tested against valid and invalid corpora, and documented with the trust boundary. |
| Surface syntax and semantics | May evolve. Update examples, diagnostics, formatting and documentation together. |
| Standard library | Module names and signatures may change. Update generated API pages and samples together. |
| CLI and tools | Commands may evolve. The [focused validation suites](ci.md#validation-matrix) cover tool behavior. The [documentation gate](ci.md#documentation-and-repository-checks) covers repository paths, links, and selected examples. |
| Diagnostic codes | Prefer stable codes within a release line. Record replacements when a code changes. |
| Package files | `Ouro.seal` and `Ouro.lock` are experimental and may require migration. |
| Core artifact schema | A breaking encoding receives a new version identifier rather than silent reinterpretation. |
| Generated bootstrap artifacts | Internal implementation inputs, not a user API. |

## What counts as breaking

A change is breaking when it alters how existing code or automation is
accepted, evaluated, imported, packaged, or invoked. Diagnostic codes and
trusted components are also part of this policy.

## Experimental areas

Before 1.0, expect changes in these areas.

- Effect handlers and runtime IO
- Package formats and registry conventions
- Language server and editor integration
- Modules and imports
- Self-hosting and bootstrap artifacts
- Code generation and synthesis interfaces

## Import migration

The [module syntax reference](syntax.md#modules-and-imports) describes
the implemented rules. [RFC 0004](rfc/0004-module-identity.md) records the
proposal and its rationale. When updating an older module, check these
cases first.

| Symptom | Migration |
| --- | --- |
| An alias no longer finds a transitive declaration | Import the declaring file directly and qualify the name with its alias. |
| A new import makes a bare name ambiguous | Qualify the reference or use [a local open](syntax.md#local-opens). A graph of plain imports still rejects colliding public declarations. |
| A selected name works bare but fails after the alias | Use the original name after the alias. For `nth as at`, write `at` or `Lists.nth` when the alias is `Lists`. |
| A binder or declaration is named `private` | Rename it. The compiler reserves `private` as a declaration modifier. |

After changing an import, [check the importing module](tooling.md#check-and-evaluate).
An `exposing` clause restricts visible names. The checker still checks
every declaration in the imported modules, including private bodies.

## Assurance is separate from compatibility

Compatibility describes whether an interface stays the same. The
[trusted computing base](tcb.md#assurance-limits) states what compiler checking
does and does not establish.
