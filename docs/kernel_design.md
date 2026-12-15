# Compiler checking

The [declaration checker](../compiler/file_elab.ouro) takes an ordered
list of Core declarations. It returns a complete environment or the first
failure. The frontend, program builds, evaluation, compiler builds and
language server share this checker. The independent OCaml and Python
[replay tools](kernel_core_artifact.md#archived-json-format) are retired.
The [trust map](tcb.md#assurance-limits) lists the evidence available for
each route and the errors shared checking cannot detect.

For a new caller, choose an [entry point](#entry-points-and-results) and
supply the complete import closure. For a failing check, start with
[the rejection](#reading-a-rejection), then check [resource limits](#resource-limits)
and the [regression commands](#regression-commands).

## Core and declarations

Core includes universes, dependent functions, lambdas, applications,
let-bindings, global constants, inductives, constructors, dependent cases,
structural fixpoints and typed literal forms. De Bruijn indices identify
local binders. Display names do not determine equality.

[Import resolution](architecture.md#source-and-frontend) places dependencies
before their importers. The frontend checks all reached declarations,
including imported bodies and effect roots, before making a `CheckedProgram`.
Effect lowering must produce checkable Core. Cycles, incomplete dependency
input and unsupported handler combinations fail compilation.

Source-only entry points such as `compile_checked_source` have no filesystem
access or dependency inventory. They report missing-unit error `92` before
lowering for any unresolved import, including unused imports and imports in
effect roots. `compile_checked_from_decls` also rejects unresolved imports.
For source with imports, pass the complete module closure to
`compile_checked_units` or supply it with `--unit` when invoking the compiler
directly. The lexer distinguishes imports from the same text in comments
and string literals.

The checker starts a declaration list with an empty environment. In
`CheckExactCore` it checks the supplied terms directly. In `CheckSourceCore`
it first refines annotations and definition bodies and closes constructors
in refined bodies. Both modes check the terms that enter the environment.

| [File item](../compiler/file_check_model.ouro) | What the checker accepts |
| --- | --- |
| `FDef` | A type and a body checked against it. The name becomes available to later declarations only after both checks succeed. |
| `FAxiom` | A checked type with no body. Its inhabitant is an explicit assumption. |
| `FInd` | A family and its constructors after the [inductive checks](#inductives-cases-and-structural-recursion). |
| `FIntrinsic`, `FExtern` | A checked type and a validated primitive or foreign binding. |
| `FRepresentation` | A role for an earlier checked inductive. This entry introduces no new global name. |

Unknown globals, duplicate names, invalid constructor references and
unresolved literals remain errors. A definition cannot refer to itself
as a global while its body is being checked. Recursion uses a local fixpoint.

## Entry points and results

| Entry point or type | Contract |
| --- | --- |
| `check_declarations mode poll fuel items` | Check every item in the selected mode. The caller supplies the cancellation callback. |
| `check_module fuel required items` | Check every item in source mode, then verify coverage of the required names. |
| `DeclarationResult` | Complete accepted environment, or the failing declaration, phase, and typed failure. |
| `infer_checked`, `check_term_checked` | Checked term inference and expected-type checking. |
| `whnf_checked`, `normalize_checked`, `conv_checked` | Bounded pure reduction and conversion with explicit malformed-input and resource outcomes. |

The `required` list expresses a coverage check. An empty list still checks
every body. Names may appear out of declaration order, and each required
occurrence needs a matching item. A declaration failure or exhausted traversal
takes precedence over a missing name. Otherwise the first missing occurrence
produces `CheckDeclarationPlan` with `CheckMalformedCore (CheckUnboundGlobal name)`.

`check_declarations` polls at ordinal zero, between declarations and before
returning the completed environment. At each boundary, `CheckStop` takes
precedence over exhausted fuel. Either failure names the next item, or zero
at the end of the list. Neither exposes a successful prefix.

### Reading a rejection

`DeclarationsErr name phase failure` identifies where the checker stopped.
The phase distinguishes the plan, declaration type, definition body and
inductive declaration. `CheckFailure` distinguishes type failures, malformed
Core, reduction failures, resource limits, unsupported features, cancellation,
internal failures and primitive-contract failures.

For example, the [module tests](../tests/compiler_module_tests.ouro) check
a definition numbered `90` whose body refers to missing global `77`. The
checker reports declaration `90`, phase `CheckDeclarationBody` and failure
`CheckMalformedCore (CheckUnboundGlobal 77)`. The compatibility projection
`declaration_file_result` gives code `6` in exact mode and `1` in source mode.
The [source pipeline](../compiler/pipeline_support.ouro) adds `40` when it
converts a declaration failure to `ErrCode`. Inspect the typed result when
two failures share a code. Earlier frontend errors have their own codes.

## Conversion and cumulativity

Conversion tests definitional equality. In
[`conv_checked_worker`](../compiler/file_elab_core.ouro), structurally equal
terms pass immediately. Otherwise the checker normalizes both terms and
compares the results. It compares two lambdas by their bodies. When just
one side is a lambda and the other is neutral, it lifts the neutral term
under the binder, applies it to the bound variable and normalizes that
application. This eta rule lets a neutral function `f` compare equal to
`fun (x : A) => f x`. It does not expand sorts, products or strings.

[`check_inferred`](../compiler/file_elab_infer.ouro) checks an inferred type
against an expected type by [cumulativity](../compiler/file_elab_term.ouro).
If conversion returns false, `cumul_checked_indexed` reduces both types to
weak head normal form and applies two directional rules.

- A universe at level `u` fits an expected universe at level `v` if `u <= v`.
- Two dependent function types must have convertible domains. The checker
  compares their codomains recursively by cumulativity. For example,
  `Nat -> Type` fits `Nat -> Type1`. Comparing `Type -> Type` with
  `Type1 -> Type` fails because the domains differ.

Other unequal forms fail the comparison. Malformed reductions and
[exhausted budgets](#resource-limits) propagate as errors. The
[reduction tests](../tests/compiler_reduce_tests.ouro) cover this distinction
and eta expansion. The [checker tests](../tests/compiler_check_tests.ouro)
cover the direction of the universe and function rules.

## Inductives, cases, and structural recursion

The checker validates the family type against earlier declarations. It then
adds the family to a provisional environment so constructor types can refer
to it. Constructor names reserve slots to prevent duplicates. The environment
becomes available to later declarations only after constructor typing,
positivity and universe checks succeed.

Case checking covers parameter and index counts, dependent motives, branch
types and coverage. Conversion compares fixpoint arity and structural-argument
index and ignores the binder's display name.

Only leading lambda parameters identify a fixpoint's structural input. The
termination walk records that binder when it enters scope. Annotations, local
bindings, case fields, and nested binders cannot stand in for an input that has
not been introduced. A nonrecursive body may still return a function without
an explicit lambda prefix.

Reduction unfolds a fixpoint only when the selected argument reduces to
a fully applied constructor. The checker counts uniform parameters and
fields using the constructor type in the checked environment. A partial
constructor such as `S` must stay neutral, just like `fun (n : Nat) => S n`.
Otherwise substituting a fixpoint into two eta-equal terms could make
only one of them reduce.

An immediately applied nested fixpoint may inherit a strict-subterm witness
from its initial structural argument. The application must supply at least its
declared arity, and that argument must already be smaller than the enclosing
fixpoint's input. Only the structural parameter inherits the witness. An
accumulator may grow without becoming a decreasing argument.

The nested fixpoint is also checked independently. Bare or escaping recursive
functions, unchanged structural inputs, and calls through growing accumulators
remain rejected. A positive nested inductive occurrence is permitted only when
the declaration's parameter variance makes it positive. Negative occurrences
remain rejected. These rules have positive, negative, and source-mutation tests.

Type computation performs pure supported reduction. IO, raw memory, and
platform calls are not executed by the checker. Intrinsic and extern
declarations are verified as contracts. Optimized standard types are identified
by resolved representation bindings, so an unrelated declaration with the
same display name does not acquire primitive semantics. See [Syntax](syntax.md)
for the declaration syntax and [TCB](tcb.md) for the pure dependency boundary.

## Implementation and ownership

| Area | Owner |
| --- | --- |
| Surface and Core term definitions | [`compiler/core.ouro`](../compiler/core.ouro) |
| Declaration data and typed failures | [`compiler/file_check_model.ouro`](../compiler/file_check_model.ouro) |
| Derived environment indexes | [`compiler/file_check_environment.ouro`](../compiler/file_check_environment.ouro) |
| Input and normalization work limits | [`compiler/file_check_work.ouro`](../compiler/file_check_work.ouro) |
| Lookup, lifting and substitution | [`compiler/file_elab_lookup.ouro`](../compiler/file_elab_lookup.ouro) |
| Surface elaboration | [`compiler/surface_elaboration.ouro`](../compiler/surface_elaboration.ouro) |
| Source refinement and constructor closure | [`compiler/file_refine.ouro`](../compiler/file_refine.ouro) and [`compiler/constructor_closures.ouro`](../compiler/constructor_closures.ouro) |
| Reduction and conversion | [`compiler/file_elab_core.ouro`](../compiler/file_elab_core.ouro) and the [string reduction modules](tcb.md#pure-dependency-closure) |
| Positivity and structural recursion | [`compiler/file_elab_positive.ouro`](../compiler/file_elab_positive.ouro) and [`compiler/file_elab_term.ouro`](../compiler/file_elab_term.ouro) |
| Inference and expected-type checking | [`compiler/file_elab_infer.ouro`](../compiler/file_elab_infer.ouro) |
| Declaration traversal | [`compiler/file_elab.ouro`](../compiler/file_elab.ouro) |
| Primitive identities and signatures | [Primitive registry](../compiler/primitive_registry.ouro), [checks](../compiler/primitive_check.ouro) and [representation roles](../compiler/primitive_roles.ouro) |
| Checked program and diagnostic serialization | [`compiler/checked_program.ouro`](../compiler/checked_program.ouro) and [`compiler/checked_program_output.ouro`](../compiler/checked_program_output.ouro) |

The environment stores the newest entry first. Its index accelerates lookup
by numeric name. Rebuilding the index from a supplied entry list preserves
the first matching global. A reserved constructor name blocks reuse without
providing a global constant type. Rebuilding an index does not check the
supplied declarations.

Within an ordered declaration check, the checker proves the variance of each
accepted parameterized family against its earlier environment. Later declarations
can reuse that result for the same prefix. The proof uses a lower bound on the
fuel available to every later replay. If that fuel is insufficient, the checker
replays the entries with the current declaration's budget. Raw Core inputs and
resumed edit prefixes rebuild their certificates from the ordered entries.

### Resource limits

The checker bounds input traversal separately from reduction depth.
`checker_input_work_limit` allows 500,000 work units per input check.
Term nodes and list traversal both consume work. A declaration that exceeds
the limit fails with `CheckResourceLimit` before recursive checking.
The checker also bounds local-definition expansion and lifting before
materializing let substitutions, including before source refinement.

Deferred substitutions and application processing preserve binder scope
and the observable reduction budget.
The local-definition work check reuses the resolved value when an alias names
the immediately preceding closed atomic definition. This avoids traversing
earlier definitions repeatedly in those chains. Open and compound definitions
retain their binder scope.

A full normalization starts with an allowance of 500,000 visits and spends one
unit before reducing each demanded head. The remainder passes to later visits.
Conversion shares the allowance across its initial left and right normal forms.
Structural equality can establish conversion before normalization starts. Each
eta normalization starts a separate allowance. Head reduction, substitution, and
primitive computation can take multiple steps within one visit. Depth fuel still
applies to the traversal and head reduction. A demanded visit with no remaining
work returns `NormalizeExhausted`, which the checker maps to `CheckResourceLimit`.

Sort and function views require positive fuel and project already exposed
`CSort` and `CPi` fields directly without intermediate `Maybe` values. Aliases
and other heads use bounded reduction with typed failures. A crash or
process timeout is a test failure even when a test expects the checker
to report resource exhaustion.

## Regression commands

Run the compiler checking row of the [CI validation matrix](ci.md#validation-matrix).
For changes to checker imports or constructor access, also review the
[pure dependency closure](tcb.md#pure-dependency-closure) and
[native replay requirements](tcb.md#checked-values).

The [retained laws](../tests/compiler_retained_tests.ouro) cover semantic
contracts from the [archived kernel corpus](kernel_core_artifact.md#retained-contracts).
Generated properties exercise substitution, scope, reduction, type checking
and rejection classes. [Anvil fault injection](ouro_smith.md#process-limits-and-fault-injection)
first runs the designated law on the unmodified checker, then requires the
same law to detect its assigned source mutation.

The [hardening suite](tcb.md#guardrails) executes retained laws in three
cache modes. Scale and checked-API depth probes enforce their own complete
input and resource contracts.

These checks are executable regression evidence. The checker has no complete
machine-checked proof of soundness, normalization, substitution, positivity, or
structural recursion.
