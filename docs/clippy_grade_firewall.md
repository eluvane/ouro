# Shed semantic lint

<a name="clippy-grade-deny-firewall"></a>

Shed checks the `semantic` family of `ouro1 lint`, including clone
analysis. It uses the compiler lexer, parser, import resolver and a
read-only declaration index. See the [semantic boundary](#semantic-boundary)
for what the analysis can prove.

To interpret a finding, look up the [rule ID](#active-rules) and the
[conditions for a fix](#fix-publication-and-convergence). For repository
graphs and structured analysis, use the [analyzer](../tools/analyze/README.md).

## Run it

After [building the bootstrap toolchain](getting_started.md#build-the-bootstrap-toolchain),
run these commands from the repository root in a POSIX-compatible shell.
For a source check, select the semantic family. Any emitted finding makes
lint exit nonzero, including a project warning.

```sh
sh scripts/ouro1.sh lint --deny --family semantic --profile project std/args.ouro
```

With only `--scope` and `--profile`, [shed.py](../scripts/shed.py) also
invokes native lint with `--deny --family semantic`. To get a report with
profile-specific severity, request JSON or SARIF explicitly. For example,
check the same file with the strict profile and write both formats.

```sh
python3 scripts/shed.py --profile strict --scope std/args.ouro \
  --report _build/quality/clippy-grade-firewall.json \
  --sarif _build/quality/clippy-grade-firewall.sarif
```

In report mode, `strict` and `release` reject `--warn-only` and fail on
unsuppressed `deny` and all `fatal` findings. With `--profile project`,
`--warn-only` allows advisory reporting of ordinary debt. Fatal errors,
malformed registries, missing rules and incomplete inventories still fail.
See [levels and profiles](quality.md#levels-and-profiles).

Report mode and `--print-files` use the native file inventory. Set
`OURO_CLIPPY_JOBS` to a number from 1 through 4 to limit parallel report
workers. Each worker returns the paths it scanned. Shed checks those paths,
the diagnostic counts, SARIF results and exit status before publishing the
combined report. The JSON `files` array lists each selected source once.
The lint companion runs once and writes its diagnostics to stdout.

Use separate queries to list rules, validate the inventory, inspect file
selection and check for gaps in the import model.

```sh
python3 scripts/shed.py --list-rules --profile strict
python3 scripts/shed.py --validate-rules
python3 scripts/shed.py --print-files --scope std
python3 scripts/clippy_import_gap.py
```

`clippy_import_gap.py` reads the stub inventories, import graph, and match arms.
It reports a harvested use of a declaration that the walker would not load, a
bare name whose only definition is outside that import closure, a stub-list
line that is missing or repeated, and a match that dropped one or two
constructors of an inductive it otherwise covers. It does not run the compiler
and does not decide whether a program is well typed.

The original Clippy command, `python3 scripts/clippy_grade_firewall.py`,
delegates to the same adapter. See [regression coverage](#regression-coverage-and-current-limits)
for focused suites.

## Semantic boundary

[The unit loader](../tools/clippy/semantic_unit.ouro) follows transitive
imports for each requested root. To limit memory, it retains function bodies
and expression spans only for the selected root. Direct imports are loaded.
For indirect imports, `cm_skip_import_path` identifies platform sources,
`std/process.ouro` and selected implementation modules to stub. The loader
retains collection, path, format and JSON access helpers and the bounded Windows file
adapter. A root under `runtime/` also keeps indirect `runtime/platform/`
imports. Missing required imports and exhausted queue, file or graph
budgets produce input errors.

If short names collide, Shed uses the compiler's module exports and scope
decisions to select a unique visible owner. Ambiguous names still fail.
Local record expansion uses the file's canonical path and requires a grant
for the generated name. For a static definition with an inferred type,
Shed visits the body and skips the parser's placeholder for the omitted
annotation. Explicit holes in annotations or bodies still fail.

Imported declarations retain names and arities. Imports under `std/` and
the exact module `tools/quality/registry.ouro` also retain the result spine.
This lets Shed recognize the executed Either returned by `qr_write_text`
and `qr_write_json`. The registry still determines which calls require
observation. The loader drops parameter domains and cannot infer the result
shape of an arbitrary imported wrapper from its delegation contract alone.
For other imports, a nullary constructor whose signature returns its declared
parent keeps that parent as one `EVar`. The family, module and visibility
checks still apply. The loader drops other result trees and parses imports
without token-span wrappers.

A worker shares an intern table and an import cache across
[allocation epochs](#session-lifetime-boundary). A cache hit requires a
canonical relative path, byte length, exact source and content hash match.
The worker can then reuse import rules, signatures and compact source origins bound to
declaration identities and compiler-owned private names. For small definitions
it can also retain a [structural key](#shared-implementations) with type and
body tokens. The cache omits parsed parameter domains, function bodies and
completed contracts. A structural key grants no effect or result contract.
Each root resolves origins against its current import graph and recomputes
summaries and proofs within the inference limits.
The worker builds reverse indexes for names and strings once per root.
It keeps successful and failed alias resolutions local to that root.

[The registry](../tools/clippy/semantic_registry.ouro) binds contracts by
canonical module and declaration identity from
[semantic scope](../compiler/semantic_scope.ouro) or by intrinsic ABI
identity. A local function with the same spelling cannot inherit a standard
library contract. Unknown calls interrupt reasoning that requires purity.
Use `ouro1 check` for compiler acceptance.

The worker produces `ouro.clippy-semantic.v3`: exact byte-framed root source,
complete proof count, then rule, owner, node ordinal, optional byte range, and
explanation. The range is two lines, `-` when absent and canonical byte offsets
otherwise. It is absent when import-alias or record preprocessing rewrote the
file, because those token indexes no longer address the snapshot. When present,
the reported line and column are the expression's first byte, so a suppression
on the previous line applies to that expression. The reporting cone rejects
incomplete, noncanonical, or out-of-range frames and unknown emitted IDs. A
range is a position, not an automatic edit. Shed findings remain
manual suggestions.

Each definition is traversed once into shared call/value/binder/flow facts.
Import comparisons also use a bounded projection of the signature and body.
Repeated-work rules compare all argument identities, resolved callee, branch,
effect epoch, registered purity and relevant cost. Higher-order arguments are
part of the key. Constant inputs do not establish expensive repeated work.

Checked-result obligations come only from explicitly registered checked APIs
and activate when an IO action is executed. Each execution of an opaque action
has a fresh value identity and effect boundary, including repeated executions
of an alias.
Proven `io_pure` preserves its exact payload without executing nested actions.
Aliases of an executed result preserve producer identity; a match,
return or escape can discharge observation. Generic Either/Maybe values do not
acquire a must-observe contract from their type or spelling alone.

`OURO-CLIPPY-CHECKED-006` checks whether any observation or escape exists
in the definition. It does not prove that every exit observes the result.
Two experimental proof groups run only in the native law suite.
[checked-exits](../tests/clippy_semantic/checked_exits.ouro) distinguishes a
terminal success that drops a checked read from the sibling branch that
handles or returns it. [nat-paths](../tests/clippy_semantic/nat_paths.ouro)
intersects bounds along a selected branch of a resolved Nat comparison.
It tracks aliases and saturating subtraction by a literal. Unsupported
expressions leave the result unknown. Neither group emits a lint diagnostic.

`OURO-CLIPPY-ERROR-004` separately requires observation of a fully applied pure
parser registered by canonical identity: `std/text.ouro::str_parse_nat`,
`std/text.ouro::str_parse_bool`, or `std/json.ouro::parse_json`. An ignored
`let _parsed := str_parse_nat text in ...` can lose parse failure even though
the call performs no IO. Aliases preserve the obligation; matching, returning,
explicit default handling or a possible escape discharges it. Partial calls,
same-spelled local functions and generic Either/Maybe values stay outside this
rule. It is `warn` in baseline/project and `deny` in strict/release; handling
or propagating failure requires manual review.

A helper that returns a resolved nullary constructor can have proven ignored
arguments. The current declaration index must identify the constructor and its
own family, with zero parameters and a signature returning that family.
Ordinary global functions, unresolved names and constructors requiring arguments
do not acquire this summary. Local bindings retain their parameter identities;
import caches keep source candidates, not completed purity contracts. Private
constructors and delegates are available to their own module's helper summaries;
a foreign reference cannot establish that proof or resolve as an executable.
Public wrappers retain their own private implementation facts, and public type
aliases retain their owner-private type lookup.

Failure-to-success diagnostics require a checked failure arm and no intervening
effect/recovery boundary. Literal error codes and rendering are not success
constructors. Explicit registered default policies and successful checked retry
branches invalidate the unrecovered-failure proof. This is conservative local
reasoning, not path-complete validation or interprocedural error tracking.

### Shared implementations

Shed reports findings only in the selected source file. It can compare
definitions there and look for matching implementations in direct imports.
Review each suggestion. Preserve public names, independent checks and error
behavior.

- `MAINT-007` sorts candidates by their normalized base-131 keys and compares
  the complete token streams. Local binders may be renamed. Global identities,
  constructors and literal values must agree. A key match alone is insufficient.
- `MAINT-009` uses the same eligibility checks as `MAINT-007`. Both require
  at least 120 structural tokens and two calls with known pure contracts.
  The [comparison](../tools/clippy/semantic_templates.ouro) holds the signature,
  operation order and every other literal fixed. A single differing natural
  number or string in the body can become a parameter. The diagnostic names
  the other definition and the one-based position among those body literals.
  Exact copies stay with `MAINT-007`. Named calls, interpolation, list spreads,
  fallible blocks and effect operations are excluded from this comparison.
- `MAINT-010` compares single-call definitions with the same normalized
  signature. Each must forward every parameter once, in order, to the same
  pure target. The resolver follows at most 16 declarations, including
  the target. An incomplete contract, reordered arguments or a changed
  arity stops the proof. A single forwarding definition is insufficient.
- `MAINT-011` compares a definition with the loaded implementation of a
  registered standard library operation. For example, a recursive copy of
  `length` can match after renaming its parameters and recursive binder.
  Changing the base case or recursive step breaks the match.
- `MAINT-012` compares a definition with a public definition from a direct
  project import. Both must use the same operations in the same order.
  Each call needs a known pure contract or a constructor. A private target,
  a transitive import or a name excluded by `exposing` cannot supply a match.
- `MAINT-013` checks a single private forwarder. Its immediate target must
  be a pure definition in the same file with the same signature. The
  forwarding checks from `MAINT-010` apply. If that rule reports a pair,
  neither member receives an additional private forwarding report.
- `MAINT-014` compares compound Nat formulas across definitions with the
  same signature. Each call must contribute to the returned value. A
  separate computation in either body prevents the match.
- `MAINT-015` checks direct aliases of public functions in the same file,
  such as `def successor : Nat -> Nat := increment`. The two signatures
  must agree. A public entry point for a private function is excluded.
- `MAINT-016` names a visible standard operation. For example,
  `if leb_nat x y then x else y` selects `minNat x y`. The rule also
  recognizes `maxNat` and the standard order of bounds in
  `maxNat lo (minNat hi x)`. Reversing the nesting can change the result
  for inverted bounds. The suggested operation must be directly imported.
- `MAINT-017` follows a local forwarder through a directly imported
  forwarder to a visible pure standard operation. It identifies both
  the intermediate function and the standard target. An imported adapter
  with distinct call labels or implicit parameters blocks this advice.

`MAINT-011` and `MAINT-012` require at least two calls and compare complete
[structural keys](../tools/clippy/semantic_shape.ouro). These encode types,
local binding positions, global identities, arguments, literals and control
flow. The key budget is 64 steps across signature and body, with up to eight
binders per pattern. Unsupported syntax or exhaustion yields no key.
The private forwarding rule uses the same limit for each signature.
Rules `MAINT-009` through `MAINT-013` skip definitions with explicit label
changes, implicit type parameters, defaults or static evaluation markers.
The same exclusion applies to the definition comparisons in `MAINT-014`,
`MAINT-015` and `MAINT-017`.

The comparison excludes registered policy and boundary definitions. A group
of copies produces adjacent witnesses in sorted order. The rules establish
specific structural relationships and cannot decide arbitrary program
equivalence or authorize deletion.

The [Nat formula comparison](../tools/clippy/semantic_formulas.ouro) also
detects repeated work within one execution region (`PERF-025`). It compares
registered calls to `add`, `mul`, `sub`, `minNat` and `maxNat`. Only commutative
operations may exchange operands. For example, `add (mul x y) x` and
`add x (mul y x)` agree. Subtracting in the opposite order does not.
The comparison requires dynamic input and at least two operations. It keeps
up to 16 recent formulas and 64 tokens per formula. Unknown calls, effects
and branch changes break the chain. The comparison never reassociates terms.

[Branch checks](../tools/clippy/semantic_guards.ouro) use the nearest
enclosing `if`. `REDUNDANT-027` recognizes the same local Boolean value
or a Nat comparison fixed by the selected arm. For example, `x < y` implies
`x ≤ y`. The reverse implication fails when the values are equal. A new
execution region or effect invalidates the fact. `REDUNDANT-028` recognizes
`if test then True else False`. Keep the original evaluation of `test`.

`REDUNDANT-029` recognizes `append A (Nil A) xs`. The constructor must
be fresh, unbound and of the same element type. A shared prefix is excluded.

The [analyzer families](../tools/analyze/README.md#analyzer-families)
cover unused parameters (`OURO-DF001`), unreachable definitions
(`OURO-DEAD001`), changes to the public API (`OURO-API`) and module
dependencies (`OURO-ARCH`). Shed findings do not establish that an export
has no external callers.

`REDUNDANT-026` checks a fully applied `std/prelude.ouro` list `map`.
The input and output types must have the same known identity. The callback
must be a lambda returning its own parameter or a unary function with a
complete, pure contract that proves the same result. This includes resolved
aliases. A captured outer value, a local function named `map`, an unknown
callback or a partial application supplies no such proof.

## Active rules

The [rule inventory](../quality/clippy_grade_rules.json) gives every active
ID, profile level and suggested fix. The [rule audit](../quality/clippy_rule_audit.json)
records retired rules and reasons. Name length, `_checked` spelling, function size, parameter counts,
stdout text, basename/layer guesses and apparent overwrite intent no longer
produce Shed diagnostics. Existing lint duplicate-import checks remain.

The table covers frontend, suppression, checked API, logic and selected
composition rules. For other IDs, see [Result and Maybe rules](#result-and-maybe-rules),
[collection and string performance](#rule-laws)
and [collection composition](#collection-composition-laws).

| Rule | Strict | Evidence |
| --- | --- | --- |
| `OURO-CLIPPY-FRONTEND-001` | `fatal` | The compiler frontend or structural fact build did not complete, so Shed cannot publish a successful analysis. |
| `OURO-CLIPPY-SUPPRESS-001` | `fatal` | Blanket Shed suppressions hide quality debt across unrelated findings. |
| `OURO-CLIPPY-SUPPRESS-002` | `fatal` | A Shed suppression without a reason is not reviewable. |
| `OURO-CLIPPY-SUPPRESS-003` | `fatal` | A suppression references a rule id that is not in the Shed inventory. |
| `OURO-CLIPPY-REDUNDANT-001` | `deny` | An unannotated local is immediately returned through the same lexical binder, with no intervening expression. |
| `OURO-CLIPPY-REDUNDANT-004` | `deny` | Every distinct arm of a complete closed local enum match returns the same proven value; the scrutinee is a value and the arms contain no calls. |
| `OURO-CLIPPY-CHECKED-001` | `deny` | User-facing code bypasses checked filesystem reading. |
| `OURO-CLIPPY-CHECKED-002` | `deny` | User-facing code bypasses checked filesystem writing. |
| `OURO-CLIPPY-CHECKED-003` | `deny` | User-facing code invokes a process through an unchecked primitive. |
| `OURO-CLIPPY-CHECKED-006` | `deny` | An executed, registered must-observe checked result has no observation or escape through any alias. |
| `OURO-CLIPPY-ERROR-001` | `deny` | A known error branch exits or returns success status. |
| `OURO-CLIPPY-ERROR-003` | `deny` | A failure arm of a registered must-observe checked result returns the resolved success constructor. |
| `OURO-CLIPPY-ERROR-004` | `deny` | A fully applied registered pure parser result has no observation or escape through any alias. |
| `OURO-CLIPPY-MAINT-007` | `deny` | Eligible declarations have identical structural token streams after local binder normalization. Global identities, callees and literals must match. |
| `OURO-CLIPPY-MAINT-009` | `deny` | Two eligible implementations differ at one body literal. Review a shared helper with that parameter. |
| `OURO-CLIPPY-MAINT-010` | `deny` | Two matching signatures forward the same arguments to one pure operation. Review the extra entry point. |
| `OURO-CLIPPY-MAINT-011` | `deny` | A local implementation matches a directly imported standard library operation. |
| `OURO-CLIPPY-MAINT-012` | `deny` | A local definition duplicates a visible implementation from a direct project import. |
| `OURO-CLIPPY-MAINT-013` | `deny` | A private definition only forwards its parameters to a matching pure definition in the same file. |
| `OURO-CLIPPY-MAINT-014` | `deny` | Two matching signatures compute the same pure Nat formula. |
| `OURO-CLIPPY-MAINT-015` | `deny` | Two public names expose the same local function value and signature. |
| `OURO-CLIPPY-MAINT-016` | `deny` | A selection or composition implements an available standard operation. |
| `OURO-CLIPPY-MAINT-017` | `deny` | An imported forwarder and its caller pass all arguments unchanged to a visible standard operation. |
| `OURO-CLIPPY-REDUNDANT-026` | `deny` | A list map applies a pure identity with unchanged element type. Reuse the input list. |
| `OURO-CLIPPY-REDUNDANT-027` | `deny` | An enclosing branch already establishes the outcome of this test. |
| `OURO-CLIPPY-REDUNDANT-028` | `deny` | The two arms return True and False respectively. |
| `OURO-CLIPPY-REDUNDANT-029` | `deny` | List append consumes a fresh empty list as its left input. |
| `OURO-CLIPPY-PERF-001` | `deny` | Repeated registered pure conversion, parse or normalization with identical value identities. |
| `OURO-CLIPPY-PERF-002` | `deny` | Repeated identical registered pure traversal, including callback and all argument identities. |
| `OURO-CLIPPY-PERF-024` | `warn` | Canonical `take` and `drop` scan the same list prefix with identical type, count, and list identities in one branch and effect epoch. |
| `OURO-CLIPPY-PERF-025` | `deny` | The same nonconstant compound Nat calculation occurs twice in one effect-free region. |
| `OURO-CLIPPY-LOGIC-001` | `deny` | Registered reflexive Nat/String equality compares one semantic value with itself. |
| `OURO-CLIPPY-LOGIC-002` | `deny` | Registered strict Nat ordering compares one semantic value with itself. |
| `OURO-CLIPPY-REDUNDANT-008` | `deny` | A resolved Nat arithmetic operation has a proven neutral operand and returns its other argument unchanged. |
| `OURO-CLIPPY-LOGIC-010` | `deny` | Resolved Nat multiplication by zero, saturating subtraction from zero or itself, or remainder by one is proven to return zero. |
| `OURO-CLIPPY-LOGIC-007` | `deny` | A resolved Nat division or remainder API receives a literal zero divisor through its semantic value identity. |
| `OURO-CLIPPY-LOGIC-008` | `deny` | A resolved Nat comparison is constant because no Nat is less than zero, zero is at most every Nat, or a Nat is at most itself. |
| `OURO-CLIPPY-LOGIC-009` | `deny` | A resolved clamp_nat or between call has literal lower and upper bounds with lower greater than upper. |
| `OURO-CLIPPY-REDUNDANT-009` | `deny` | A resolved binary string concatenation receives an explicitly present empty-string literal from the compiler intern pool. |
| `OURO-CLIPPY-REDUNDANT-010` | `deny` | A resolved conjunction or disjunction is redundant by a registered Boolean identity or by identical known value identities. |
| `OURO-CLIPPY-LOGIC-011` | `deny` | A resolved conjunction with False or disjunction with True has a proven constant result. |
| `OURO-CLIPPY-REDUNDANT-011` | `deny` | A resolved list take or drop call receives a proven zero count. |
| `OURO-CLIPPY-REDUNDANT-012` | `deny` | The same resolved Boolean negation consumes its own result in the same branch and effect epoch. |
| `OURO-CLIPPY-PERF-003` | `deny` | The same registered idempotent string normalization consumes its own result in one effect-free execution region. A registered traversal cost and nonconstant original input are required. |
| `OURO-CLIPPY-PERF-004` | `deny` | The same resolved list reversal consumes its own result with identical element-type identity in one effect-free execution region. A registered traversal cost and nonconstant original input are required. |
| `OURO-CLIPPY-LOGIC-012` | `deny` | A resolved Nat clamp has identical lower and upper value identities and always returns that bound. |
| `OURO-CLIPPY-REDUNDANT-013` | `deny` | Resolved Nat minimum/maximum has identical operands or a proven zero operand. |
| `OURO-CLIPPY-REDUNDANT-014` | `deny` | Resolved Nat power has exponent zero or one, or base one; zero to exponent zero is one in this API. |
| `OURO-CLIPPY-REDUNDANT-015` | `deny` | Resolved text replacement has the same known needle and replacement value. |
| `OURO-CLIPPY-LOGIC-013` | `deny` | Resolved starts/ends/contains searches for an explicitly present empty-string literal and is always true. |
| `OURO-CLIPPY-LOGIC-014` | `deny` | A literal byte index is at or beyond the proven literal byte length; byte lookup returns sentinel zero, not a panic. |
| `OURO-CLIPPY-REDUNDANT-016` | `deny` | A resolved byte slice has a proven zero count and returns empty text. |
| `OURO-CLIPPY-LOGIC-015` | `deny` | A resolved byte slice starts at or beyond a literal's byte length with a positive literal count and returns empty text. |
| `OURO-CLIPPY-LOGIC-019` | `deny` | Resolved starts/ends/contains searches a string for the same semantic value and is always true. |
| `OURO-CLIPPY-REDUNDANT-017` | `deny` | A resolved Result predicate consumes a known Left/Right producer with matching error and payload type identities in the same branch and effect epoch. |
| `OURO-CLIPPY-REDUNDANT-018` | `deny` | A resolved Result default consumes a known Right producer with matching types, so its fallback cannot be selected. |
| `OURO-CLIPPY-REDUNDANT-019` | `deny` | Opposite resolved Nat extrema share the outer operand: min x (max x y) or max x (min x y). |
| `OURO-CLIPPY-REDUNDANT-020` | `deny` | A resolved Maybe default consumes a known Just producer with the same payload type. |
| `OURO-CLIPPY-PERF-005` | `deny` | List length consumes an unbound reversal of a nonconstant list with matching element type and registered traversal costs. |
| `OURO-CLIPPY-PERF-006` | `deny` | List length consumes an unbound list append with nonconstant left input, matching element type and registered traversal costs. |
| `OURO-CLIPPY-PERF-007` | `deny` | An outer take has a positive literal count at least as large as its producer take's positive bound, with matching type and execution region. |
| `OURO-CLIPPY-LOGIC-016` | `deny` | A drop count is at least its producer take's positive literal bound, so the result is empty. |
| `OURO-CLIPPY-REDUNDANT-021` | `deny` | An outer clamp contains its producer clamp's entire ordered literal interval and cannot change that result. |
| `OURO-CLIPPY-LOGIC-017` | `deny` | A range predicate contains or is disjoint from its producer clamp's ordered literal interval, fixing the Boolean result. |
| `OURO-CLIPPY-LOGIC-018` | `deny` | A resolved conjunction/disjunction combines a Boolean value with its proven negation through producer lineage in one execution region. |

Operation laws require resolved registered APIs, exact arity, known values,
and the rule-specific proof premise. Transparent ordered pass-through
summaries retain operation roles; changing or unknown wrappers do not.
An absent string-pool entry is not an empty literal. Nested negation,
normalization and reversal join producer identities with calls in the
same branch and effect epoch, without another expression traversal.
Those same-operation laws require the same resolved callee; composition
laws instead require their explicitly registered compatible operation roles.
These suggestions require review. Check the registry for each profile.
For example, `OURO-CLIPPY-PERF-024` stays at `warn` even in strict and release.

Composition proofs use the existing sorted producer/consumer join, not source
spelling or ordinal ordering. Result/Maybe tests and defaults require known
constructors and matching type arguments; generic or checked results without
that constructor proof remain unreported. An unused fallback is not permission
to remove its eager evaluation. Count dominance and interval containment use
ordered literal facts; unknown counts, inverted bounds and partial interval
overlap do not establish those proofs.

Length-of-reversal/append findings require an unbound temporary producer.
Existing binder facts conservatively exclude any locally bound producer,
including aliases, because another consumer may need the collection. An append
with constant left input does not establish an avoidable-allocation finding.
Literal text bounds use the byte length reconstructed from a present intern
entry, not a character count; valid UTF-8 continuation-byte indexes stay clean.
The zero-count slice and empty-needle search rules take precedence at their
intersections with out-of-bounds slicing and reflexive search.

### Result and Maybe rules

The `OURO-CLIPPY-REDUNDANT-` rules below depend on a known constructor,
callback or selected match arm. Review the evaluation of every argument
before removing an unreachable handler.

| Suffix | Evidence |
| --- | --- |
| `101`–`107` | A Result or Maybe constructor rules out a map, continuation or recovery handler, or selects a fold branch. |
| `108`–`115` | A conversion, default, two-input map, unit conversion or round trip has a known result or redundant step. |
| `116`–`118` | A Result success map, error map or Maybe map uses an identity callback. |
| `119`–`120` | A selected checked Result arm determines the outcome of a repeated test or rules out a fallback. |
| `121` | `maybe_bind` receives `Nothing` and skips the continuation. |
| `122` | `maybe_unwrap_or_else` on `Just` or `result_unwrap_or_else` on `Right` skips the fallback call. |

Even when the fallback call cannot run, the expression producing the
callback is evaluated. On `Nothing`, `mapMaybe` and `maybe` skip their handler
without requiring it to be pure. The default argument to `maybe` is eager
on both constructors.

## Fix publication and convergence

The [autofixer](tooling.md#autofixer) owns CLI modes and rule applicability;
[safe rewrites](quality.md#precision-and-safe-rewrites) own compiler checking,
source staging, and recovery. Shed findings are review suggestions:
a proof of a finding is not an edit certificate. `fix --check` remains nonzero
while review-required proposals remain. Whole-production fix/format convergence
and post-fix cross-tool severity checks are not established.

## Regression coverage and current limits

### Validation commands

The [Shed phase](../scripts/lint_suite.sh) compiler-checks the four
entry files listed under [fixtures and reports](quality.md#fixtures-and-reports)
and runs the grade suite. It also accepts `--phase=clippy`.

```sh
sh scripts/lint_suite.sh --phase=shed
```

Use the following commands to isolate a failure.

| Change | Command |
| --- | --- |
| Proof premises or value laws | `python3 scripts/clippy_grade_suite.py --laws-only` |
| Source recognition, expected codes or alias resolution | `python3 scripts/clippy_grade_suite.py --precision-only` |

Both commands cover their respective tests across rule families. For a source
failure, compare the observed IDs under
`_build/quality/clippy-grade-suite/semantic-precision/` with the
[precision inventory](../tests/clippy_semantic/cases.json).

`tests/clippy_semantic/cases.json` contains positive and negative source
fixtures for registered rules, including shadowed names, changed wrappers,
branch/effect differences, malformed registries, and byte-boundary cases.
Native proof laws independently mutate required evidence. A fixture or proof
law is not evidence that a production run completed; [CI](ci.md#local-profiles)
owns that result.

The semantic worker is diagnostic-only where exact expression spans or
preservation certificates are absent. It analyzes the selected source and
supported imported contracts; it does not typecheck the entire program or
prove whole-program equivalence.

## Prepare tools together

[Build and bootstrap](build.md#cache-model) owns content-addressed native tool
preparation, companion validation, cache receipts, and batch reports. An older
companion is never used after a failed freshness check.

## Session lifetime boundary

The structural worker accepts `--session SOURCE_ROOT PATH...`; the production
lint and the Shed reporter supervise these sessions. Build a C-host worker
through `native_tool_build.py`: plain C emission without its required
lifetime hooks is not a session-enabled tool build. The legacy single-root
and at-most-two-root batch paths keep their existing dispatch and errors.
Each proof frame is `ouro.clippy-semantic.v3`.

`tools/clippy/session.ouro` evaluates one root to its exact source/proof
snapshot before moving on. `cg_s_snapshot_request` returns that snapshot and
only the next intern/import-harvest state, including compact source origins,
not a `ClippySemanticUnit` or inferred contracts.
The C host enters an arena when the IO thunk executes, not when it is
constructed, and copies its result back through the existing runtime API.
Parsing, registry validation, dataflow, proofs and typed errors stay in Ouro.
The host does not implement an alternative analyzer or acceptance path.

The reporter's `cg_load_inventory` uses the same IO arena boundary for reading
and validating the rule registry. Only the compact rule map and validation
issues survive before a worker starts; the parsed JSON and validation
temporaries are released. Its required native hook changes allocation lifetime,
not registry decisions or errors.

A second IO lifetime surrounds an epoch of at most two roots, using the same
bound as the legacy batch. It emits completed frames inside that scope and
returns the current intern/cache pair and completion state. Intermediate
versions, source snapshots and temporary graphs are released; current intern
identities and harvested signatures/origins survive into the next epoch.
A malformed oversized epoch fails explicitly. Allocation epochs are distinct
from the heap watermark and process-recycling policy.

The [session policy](../tools/clippy/session_policy.ouro) checks for
1,024 combined name and string entries after each completed root, including
the first root in an epoch. Reaching that threshold ends reuse. At epoch
boundaries, the worker also checks for 128 completed roots, 8 MiB of cached
source, a root of at least 256 KiB or a 256 MiB heap watermark. The supervisor
can send the remaining requests to a fresh worker. These thresholds limit
reuse and do not exclude large sources.

When a root starts with an empty import cache and reaches the intern limit,
the worker stops saving new imports for later roots. It still processes the
entire import graph and finishes the current root before recycling. A root
that starts with cached imports keeps the usual validation and eviction order.

The native managed worker samples `ouro.managed.allocated_requested_bytes`, a
readonly `Runtime (Maybe Nat)` action. `Just bytes` is the current native
allocator's requested managed-object bytes, including object headers and
objects awaiting sweep. The counter is captured when the action executes,
before allocating its Nat and Maybe result. Observation does not collect,
reset accounting, walk objects or invoke user callbacks. Null or misaligned
context storage, inconsistent empty/nonempty accounting and a missing private
heap owner terminate with the existing runtime invariant code 73.

This metric excludes private-heap overhead, raw reservations, shadow frames,
context/descriptor storage and static data. It is neither exact reachable
bytes nor process commit, peak memory or cumulative allocation. The C worker
retains its required `ouro_quality_scope.h` arena-byte hook and the same
two-Unit sample ABI. The C primitive adapter returns `Nothing`; an unhooked
C worker reports observer unavailability and exits 1. Native requested bytes
and C arena bytes are distinct measurements. The existing 256 MiB watermark
and all other recycling limits remain unchanged; their numeric equality does
not establish metric or session-memory parity.

`compiler_managed_heap_observer_tests.ouro` is registered in the compiler
suite. `frontend_host_suite.py` requires eight Windows native rows: real
allocation/free and root retention, deferred action reuse across allocations,
and six accounting/pointer invariant failures. Five checked helper refusals
cover missing, axiom, extern, pointee and result contracts. Its reports pin the
complete source closures, producer, generated source, images and raw streams;
timeouts, memory failures and missing rows cannot satisfy the native section.

The C IO selftest separately requires typed `Nothing` on repeated executions.
These component checks do not replace complete structural-worker session,
protocol, analyzer-result and resource acceptance against the actual native
tool. Keep the C lifetime owner until those consumers have working replacements.

The source root, compiled frontend and semantic options are fixed for the
entire invocation. Mutable state is not serialized across processes or reused
with another source root. Root source and proofs are recomputed on every
request; dependency contents are still reread and checked against the existing
cache key. Successful requests replace the intern/cache pair together. A root
error keeps the last valid pair and does not publish partial harvests. State
is dropped when the worker exits. This does not establish a cross-run cache,
dependency snapshot protocol or full semantic-unit reuse.

The `ouro.clippy-session.v2` wire format is separate from the semantic proof frame:

```text
ouro.clippy-session.v2
REQUEST_COUNT
root
ZERO_BASED_REQUEST_ID
PATH_BYTE_LENGTH
EXACT_REQUESTED_PATH_BYTES followed by LF
one complete ouro.clippy-semantic.v3 ok/error frame
... remaining requests in input order ...
done
COMPLETED_COUNT
ok or error or recycle
```

Paths preserve the requested spelling; `SOURCE_ROOT` supplies their common
context and the loader still owns canonicalization. Repeated paths receive
different request IDs. A handled root error emits its frame, retains the last
valid reusable state and continues within the resource limits. Failure is
sticky: any error requires the final `error` status and exit 1. A successful
completed prefix ends with `recycle`; a prefix containing handled errors ends
with `error` and exit 1.

The supervisor verifies either prefix and sends every
remaining request to a fresh worker, retaining all fatal findings from the
prefix. All-success sessions exit 0, including a validated recycle boundary.
A crash, unexpected stderr, missing trailer, duplicate ID, wrong count,
identity mismatch or trailing output is not a clean session. Completed frames
may be retained for inspection, but a crash or malformed worker response
cannot be treated as a resumable prefix.

`tests/clippy_semantic/session_protocol.py --selftest` checks synthetic
transport boundaries without Ouro. The lint suite also builds the native
scheduling laws and captures six roots, including shared imports, duplicate
paths and a parse failure, in ten sessions under the existing 3072 MiB tree
limit. It compares every source/proof/error frame byte-for-byte against legacy
single-root responses and writes `ouro.clippy-session-parity.v1` JSON. The
observer redirects bytes before the host limiter's text normalization; it
does not parse Ouro or approve findings. This is snapshot transport parity,
not complete reporter fields, fix applicability or analyzer-report parity.

`tests/clippy_semantic/session_scope.c` is a standalone real-runtime fixture
for deferred IO, surviving closures/errors, ancestor identity sharing and
100 nested epoch resets. Its allocation workload is synthetic, not a native
Shed RSS or throughput benchmark. Native compilation and execution are
required before any memory-bound claim. Source/protocol tests alone do not
establish native memory usage, throughput, or full diagnostic/analyzer/fix parity.

## Collection and string composition diagnostics

The [rule table](#rule-laws) covers `OURO-CLIPPY-PERF-008` through
`OURO-CLIPPY-PERF-023` and `OURO-CLIPPY-REDUNDANT-022` through
`OURO-CLIPPY-REDUNDANT-025`. For `OURO-CLIPPY-COLLECTION-*`, see the
[collection composition laws](#collection-composition-laws).

The [PERF-008 fixture](../tests/clippy_semantic/fixtures/collections-perf-008-bad.ouro)
imports `std/listx.ouro`. This excerpt builds a temporary list to count
its elements.

```ouro
def collection_example (xs : List Bool) : Nat :=
    length Bool (map Bool Bool notb xs);
```

The [matching good fixture](../tests/clippy_semantic/fixtures/collections-perf-008-good.ouro)
uses `length Bool xs`. The two expressions return the same count. Removing
the map also skips every call to `notb`. The rule therefore requires
[callback totality](#callback-totality-and-ownership) even when the mapped
values never reach the caller.

### Integration and proof boundary

The [policy registry](../quality/clippy_grade_rules.json) defines the rule IDs.
`CmCollectionLaw` enumerates the recognized laws and `CmCollectionProof law`
packs one into `CmProofKind`. `cc_rule` maps each law to its registry ID.

[The detector](../tools/clippy/semantic_collections.ouro) consumes
`ClippyCallFact` values and a resolved `CmApiIndex`. In
[semantic_rules.ouro](../tools/clippy/semantic_rules.ouro),
`cm_collection_laws_with_bindings` matches a consumer to the call that
produced its argument. It uses the same sorted facts as repeated-work
analysis. The definition fold builds each semantic definition once. This
avoids a second AST traversal, source matching and a search of the entire
event stream for each call. The fact-only entry points remain available.

The local API discriminators refine existing canonical contract keys because
map/filter share work role 20, string normalizers share role 42, and reversals
share role 43. A discriminator requires lookup by the compiler-owned callee ID,
matching canonical module/export contract, matching direct contract role and
cost, and exact arity. A same-spelled user function or a changing wrapper does
not acquire an API law from its name or inferred work role.

Each proof must establish the owner, subject and completion of the traversal.
The detector also requires all of the following.

- resolved callees, known non-IO arguments, pure calls, and exact arity;
- the consumed value's exact producer identity, branch identity and effect epoch;
- canonical contract agreement and compatible intermediate element-type identity;
- registered traversal cost and a nonconstant lexical original source;
- an allocation/work-elimination condition, total callbacks, and the specific
  collection equivalence condition.

`cm_proof_valid` remains the publication gate. Missing, unknown, false,
duplicated or contradictory evidence invalidates the proof. Performance cost
is not inferred from an arbitrary call result, constant constructor, literal,
or unresolved value. A runtime input can still be empty or short; a finding is
an allocation/traversal law, not a promise of measurable speedup on every input.

#### Callback totality and ownership

Purity alone cannot justify skipping or reordering calls. A pure function
can be partial or fail to terminate. The detector accepts
only direct unary canonical `notb`, `str_len`, `str_trim`, `str_ltrim`,
`str_rtrim`, `str_lower`, and `str_upper`. Filters additionally require the
known Boolean predicate `notb`. This deliberately leaves many valid fusions
unreported. Local lambdas, unknown function arguments, partially applied
functions, and inferred wrappers are not promoted to total callbacks.
Aliases that retain the actual canonical declaration identity can qualify.

Intermediate-allocation rules require an unbound producer. Existing binder
facts, including producer aliases, conservatively exclude possible sharing.
Repeated filtering and side-trim after full trim are the two exceptions:
they remove only the outer traversal and can preserve the inner result and
its other consumers. A second occurrence is not treated as exclusive ownership.

All 20 rules require manual review. The [reporter](#run-it) assigns `warn`
in baseline and project and `deny` in strict and release. A proposed edit
must preserve argument evaluation, ordering, ownership, public types and
comments.

### Rule laws

Notation below omits explicit Ouro type arguments. `T(f)` means the audited
total callback obligation above; `fresh` means no binding of the intermediate
producer. Every row also requires the shared proof boundary above. Every row
has its own bad/good fixture and native detector/equivalence law.

| Rule ID | Law constructor | Reported pattern and proposed change | Additional conditions / exclusions |
| --- | --- | --- | --- |
| OURO-CLIPPY-PERF-008 | CcLengthMap | `length (map f xs)` → `length xs` | `T(f)`, fresh mapped cells; no removal of unknown callbacks. |
| OURO-CLIPPY-PERF-009 | CcLengthFilter | `length (filter p xs)` → `count_if p xs` | `T(p)`, fresh selected cells; same predicate and element type. |
| OURO-CLIPPY-PERF-010 | CcMapMap | `map f (map g xs)` → one map with `f (g x)` | `T(f)`, `T(g)`, fresh inner map; producer output type equals consumer input type, not necessarily every map type. |
| OURO-CLIPPY-PERF-011 | CcLengthTake | `length (take n xs)` → a count-bounded length traversal | Proven literal `n > 0`, fresh prefix; do **not** replace it with full `length xs`, which may traverse much more. |
| OURO-CLIPPY-PERF-012 | CcMapFilter | `map f (filter p xs)` → one selection/mapping traversal | `T(f)`, `T(p)`, fresh filter; map only selected elements. |
| OURO-CLIPPY-PERF-013 | CcFilterMap | `filter p (map f xs)` → one map/test traversal | `T(f)`, `T(p)`, fresh map; bind each mapped value once, test it and reuse it, never duplicate mapper calls. |
| OURO-CLIPPY-PERF-014 | CcTakeMap | `take n (map f xs)` → `map f (take n xs)` | `T(f)`, fresh map, literal `n > 0`; avoid work on a discarded suffix when present. |
| OURO-CLIPPY-PERF-015 | CcDropMap | `drop n (map f xs)` → `map f (drop n xs)` | `T(f)`, fresh map, literal `n > 0`; discarded prefix need not be mapped or copied. |
| OURO-CLIPPY-PERF-016 | CcNarrowTake | `take a (take b xs)` → `take a xs` | Fresh producer and literal `0 < a < b`; equal/larger outer bounds belong to the existing dominated-take rule, not this one. |
| OURO-CLIPPY-PERF-017 | CcDropTakeWindow | `drop d (take n xs)` → `take (n-d) (drop d xs)` | Fresh producer and literal `0 < d < n`; unknown, zero and exhausting counts do not establish this rule. |
| OURO-CLIPPY-PERF-018 | CcReverseAppend | `reverse (append xs ys)` → `rev_append ys (reverse xs)` | Fresh append with a dynamic left input; the **right** input is rev-appended onto the reversed **left** input. |
| OURO-CLIPPY-PERF-019 | CcLeftAppend | `append (append xs ys) zs` → `append xs (append ys zs)` | Fresh inner append and dynamic original left input; only the copied left producer edge qualifies. Right association is already clean. |
| OURO-CLIPPY-PERF-020 | CcMapReverse | `map f (reverse xs)` → forward fold accumulating `Cons (f x)` | `T(f)`, fresh reversal; preserve reversed final order, callback reordering needs totality. |
| OURO-CLIPPY-PERF-021 | CcFilterReverse | `filter p (reverse xs)` → forward fold selecting and prepending | `T(p)`, fresh reversal; preserve reversed survivor order. |
| OURO-CLIPPY-PERF-022 | CcReverseMap | `reverse (map f xs)` → forward map-and-prepend fold | `T(f)`, fresh map; no second allocation of all mapped cells. |
| OURO-CLIPPY-PERF-023 | CcReverseFilter | `reverse (filter p xs)` → forward select-and-prepend fold | `T(p)`, fresh filter; preserve final order while avoiding the selected intermediate. |
| OURO-CLIPPY-REDUNDANT-022 | CcFilterFilter | `filter p (filter p xs)` → inner result | Same total predicate identity and element type; inner result may remain shared. Different predicates do not qualify. |
| OURO-CLIPPY-REDUNDANT-023 | CcTrimSide | `str_trim (str_ltrim s)` / `str_trim (str_rtrim s)` → `str_trim s` | Fresh canonical side trim; full trim already includes both boundaries. |
| OURO-CLIPPY-REDUNDANT-024 | CcSideTrim | `str_ltrim (str_trim s)` / `str_rtrim (str_trim s)` → inner trim | Canonical full trim; preserve any other consumers of the inner result. |
| OURO-CLIPPY-REDUNDANT-025 | CcCaseAbsorption | `str_lower (str_upper s)` → `str_lower s`, and the opposite direction | Fresh inner normalization; specifically the registered ASCII case semantics, not locale-sensitive or Unicode case folding. |

For nested `take` calls with positive literal counts, `PERF-016` covers
a strictly smaller outer count. `PERF-007` covers an equal or larger outer
count. If the direct canonical call pair also qualifies for
[`COLLECTION-015`](#collection-composition-laws),
Shed emits only `PERF-016` for that pair. The broader collection rule can
still apply to a proven transparent wrapper.

The list laws follow the definitions of `map`, `append`, `length`, `filter`,
`take`, `drop`, `reverse`, `rev_append`, `reverse_lin`, `foldl`, `foldr` and
`count_if` in `std/prelude.ouro`, `std/data.ouro`, and `std/listx.ouro`.
The string laws use `std/string.ouro` and ASCII character/whitespace operations
in `std/char.ouro`. No short-circuit behavior is assumed for `any` or `all`:
their recursive Boolean argument is evaluated eagerly in this implementation.
Round-trip conversion laws and arbitrary fold/callback transformations remain
out of scope until their domain, evaluation and totality obligations are known.

### Fixtures and native tests

The [Shed precision inventory](../tests/clippy_semantic/cases.json) lists
`collections-{perf,redundant}-NNN-{bad,good}.ouro` fixtures and cases for callback
identity and ownership. Each bad file expects the exact rule ID, and each good
file expects no diagnostics. Positive cases cover callback alias preservation
and heterogeneous map composition.

Counterexamples cover same-spelled user functions, shadowed map and
callback names, bound producer aliases, changing collection and normalization
wrappers, effects, branches, constant list/string inputs, and unknown counts.
The existing Python runner only launches the native semantic worker and
validates its registered proof protocol and exact diagnostic inventory; it
does not recognize patterns or reimplement the detector.

The [proof tests](../tests/clippy_semantic/proofs.ouro) import
[collection_laws.ouro](../tests/clippy_semantic/collection_laws.ouro)
and check the following properties.

- A positive production-join case for every rule, plus independent producer
  and consumer mutations of purity, role, cost, argument availability, IO,
  arity, branch, effect epoch, callee and type identity; bound producer policy,
  missing producers and missing API indexes are checked as well.
- Explicit same-spelling/work-role rejection, unknown totality, changed
  predicate identity, incorrect lineage, clean right association, heterogeneous
  types, unknown/zero/equal/exhausting counts, and both string law directions.
- Executable std value laws over all Boolean lists of length at most four and
  all four total Boolean callbacks, including empty/short lists, asymmetric
  append operands, and bounds beyond length. String cases include whitespace,
  non-ASCII text, NUL and byte-oriented inputs. These finite checks are
  regression tests for the audited std laws, not a claim of formal universal
  verification by enumeration.

`pr_rule_kinds` includes all 20 `CmCollectionProof` variants. The proof-law tests
check missing, false, unknown, and duplicate evidence for every required premise.

## Collection composition laws

`OURO-CLIPPY-COLLECTION-001` through `020` use the same producer join as
[list and string performance rules](#rule-laws).
[The proof kinds](../tools/clippy/semantic_quality_kinds.ouro) enumerate
the cases of `CmQualityProof`. [The detector](../tools/clippy/semantic_quality.ouro)
works on `ClippyCallFact` values at the join without traversing the AST
again. The [registry](../quality/clippy_grade_rules.json) assigns all twenty
`warn` in baseline and project and `deny` in strict and release.

Every row below requires resolved registered contracts, exact arities, known
non-IO arguments, pure calls, matching element-type identities, a List producer
edge, and the same branch and effect epoch. All twenty conservatively require
an unbound producer and nonconstant relevant data. A bound producer, including
an alias, may be needed by another consumer and is not diagnosed here.
The eight added `std/listx.ouro` roles (55–62) are direct contracts only;
lexical callee aliases preserve declaration identity, but these new roles are
not inferred through function wrappers. Changing and unknown wrappers stay
silent. Existing summary behavior for older roles is unchanged.

The table gives value laws, not text rewrites. Type arguments are omitted for
readability; `replicate x n` means payload `x` followed by count `n`, and
`head d`, `last d`, and `nth d i` retain the explicit default. `sub` saturates
at zero. Inputs/defaults/payloads must still be evaluated as required by the
original program; ownership and evaluation order need manual review.

| Rule suffix | Reported composition | Replacement direction and additional premise |
| --- | --- | --- |
| `COLLECTION-001` | `nullb (reverse xs)` | `nullb xs`; reversal cost and nonconstant input. |
| `COLLECTION-002` | `head d (reverse xs)` or `last d (reverse xs)` | Query the opposite endpoint of `xs` with the same default. |
| `COLLECTION-003` | `nullb (append xs ys)` | `andb (nullb xs) (nullb ys)`; the left input must be nonconstant. |
| `COLLECTION-004` | `length (replicate x n)` | Use `n`, retaining payload evaluation. |
| `COLLECTION-005` | `nullb (replicate x n)` | Test `n` against zero. |
| `COLLECTION-006` | `head/last d (replicate x n)` | Select `d` at zero count and `x` otherwise. |
| `COLLECTION-007` | `reverse (replicate x n)` | Retain the replicate; both operation costs must be known. |
| `COLLECTION-008` | `take/drop k (replicate x n)` | Replicate at `minNat n k` / `sub n k`; proven zero `k` belongs to the existing zero-count rule. |
| `COLLECTION-009` | `nth d i (replicate x n)` | Select `x` when `i < n`, otherwise `d`. |
| `COLLECTION-010` | `length (intersperse s xs)` | Measure `xs` once and use `sub (mul 2 n) 1`. |
| `COLLECTION-011` | `nullb (intersperse s xs)` | Test `xs` directly. |
| `COLLECTION-012` | `head/last d (intersperse s xs)` | Query the same endpoint of `xs`. |
| `COLLECTION-013` | `nullb (take k xs)` | Test `xs`; `k` must be a positive literal fact. |
| `COLLECTION-014` | `head d (take k xs)` | Query `head d xs`; `k` must be a positive literal fact. |
| `COLLECTION-015` | `take k (take n xs)` | Use `take k xs`; literal facts must prove `0 < k < n`. |
| `COLLECTION-016` | `drop k (drop n xs)` | One drop at `add n k`; both offsets must be positive literal facts. No allocation or asymptotic saving is claimed. |
| `COLLECTION-017` | `length/nullb (singleton x)` | One / False, retaining payload evaluation. |
| `COLLECTION-018` | `head/last d (singleton x)` or `nth d 0 (singleton x)` | Use `x`, retaining eager default evaluation. Nonzero/unknown indices do not qualify. |
| `COLLECTION-019` | `tail (singleton x)` | An empty list of the same element type. |
| `COLLECTION-020` | `reverse (singleton x)` | Retain the singleton without reversal. |

The first fifteen require the producer's registered traversal/allocation cost.
The last five are redundancy laws, not claims of expensive work. A dynamic
type argument or intersperse separator alone never proves useful traversal
work; known constant input collections remain excluded. Replication with a
proven zero count is excluded even when its payload is dynamic. The strict
smaller-prefix law `015` is disjoint from existing `OURO-CLIPPY-PERF-007`,
which owns the greater-or-equal outer count. Endpoint variants share one rule
rather than increasing the rule count.

`tests/clippy_semantic/quality_expansion/` contains paired bad and good fixtures
for every rule. It also covers alias, shadowing, same-spelled global, changed
wrapper, branch, effect, unknown and constant-input cases. The `cases.json`
inventory records the exact expected codes. `quality_laws.ouro` checks the
exact diagnostic from the production producer join. It independently mutates
types, purity, arities, lineage, costs, branch, epoch, and producer binding.
Its finite value checks call the standard library on empty, singleton, and
longer lists.
`proofs.ouro` checks missing, unknown, false, and duplicate evidence for all
twenty proof kinds. These laws support review suggestions.

[CI](ci.md#local-profiles) owns the required Shed suite. Authored fixtures
and laws do not imply a completed production run.
