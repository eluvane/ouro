# Analyzer internals

These Ouro programs extract repository and source facts and report policy
findings. The compiler checker retains authority over program acceptance.

The `ouro1 analyze` wrapper coordinates two Ouro programs.

- [Base runner](main.ouro) extracts file, import, declaration, reference,
  export, constructor, branch, and suppression facts. The
  [policy adapters](policy.ouro) pass these to the architecture, dead-code,
  suppression, API-surface, and trust cores. `families.ouro` retains the
  strict format text pass.
- [Structured drive](drive_main.ouro) parses each selected source with the
  compiler frontend and runs the requested structured families. The shared
  frontend and `Ast` dependencies are linked into this binary.

Run the wrapper from the repository root.

```sh
sh scripts/ouro1.sh analyze --strict --enable-strict
sh scripts/ouro1.sh analyze --strict --enable-cfg --scope tools/analyze/cfg.ouro
sh scripts/ouro1.sh analyze --strict --include-fixtures --enable-taint --scope tests/analyze/taint_bad
```

`scripts/ouro1.sh analyze` runs the base runner on every call and the drive only when a structured flag is present. `ANALYZE_OK` is printed only when both binaries are clean; any `OURO-*` line or rejected source makes the command exit `1`.

## Native bounded entry

`tools/analyze/native_main.ouro` supplies a standalone native entry, and native
`coil analyze` forwards literal arguments to the fixed `ouro-analyze.exe`
beside its loaded image. The entry preserves the caller directory, validates
arguments and input selection, then runs fixed base/drive siblings through
checked bounded capture with explicit working directories. Image, policy,
process, input, completion and cleanup failures remain nonzero.

`native_analyze_base_read` in `native_base_report.ouro` returns an
`Either NativeAnalyzeCompositionError NativeAnalyzeBaseSummary`. The summary
constructor is `MkNativeAnalyzeBaseReport`. The separate
`NativeAnalyzeBaseReport` constructor denotes a malformed completion error.

Root discovery belongs to this analyzer entry. An explicit `OURO_ROOT`, including
an empty value, uses the existing checked quality-root owner; invalid values do
not fall back to discovery. Without `OURO_ROOT`, the entry starts at the canonical
caller directory and selects the nearest regular `Ouro.seal`. It inspects at
most 128 directories, including the caller, and obtains each parent through OS
realpath of `current/..`. Drive, share, extended UNC and slash roots stop the
search. A wrong-kind or unavailable listed marker, an unreadable directory,
failed canonicalization, a repeated or non-immediate parent, no marker or limit
exhaustion fails nonzero. An unavailable file kind alone does not establish
absence: checked directory listing requires the existing listable guard.
Scope and API-baseline arguments remain relative to the original caller; the
entry does not change cwd or mutate `OURO_ROOT`. The shared quality-root and LSP
authorization owners remain unchanged. The directory bound limits traversal
count, not OS call duration or listing materialization. Path checks do not hold
an enduring directory handle; native root/UNC and failure probes remain required.

The entry policy is provisional: every base/drive worker has a new 120-second
deadline, one CPU, and 16 MiB per captured stream with 32 MiB aggregate. Base
workers use a 500 MiB Windows Job committed-memory cap; drive workers, including
family queries, use 3072 MiB. The base number does not exceed the 512000 KiB
`analyzer-batch` numeric ceiling. The drive number uses the existing process
owner's 3072 MiB cap and is below the 3300000 KiB
`analyzer-drive-largest-file` numeric ceiling. These are separate runtime caps,
not conversions of RSS measurements. The old analyzer supervisor and RSS
watcher have no per-worker deadline; 120 seconds is a new bounded scheduling
contract whose compatibility requires actual probes. The report verifier's
30-second policy and the tool-build 900-second policy are not worker defaults.

Keep `scripts/analyze_precision_suite.sh`, `scripts/memory_budget_suite.py`,
the current RSS budgets, and the existing launcher below until native IO,
precision, memory and integration acceptance is established. Child Job limits
do not bound the analyzer parent's source/baseline materialization or prove
RSS parity. Global requests still require at most eight files and 65536 bytes;
every requested drive input is capped at 40960 bytes.

Provision a fresh sibling group using an accepted native `coil` with its build
sibling already installed. The raw main owner must be named
`ouro-analyze-base.exe`; giving the scheduler's name to that base route causes
recursive dispatch. From the repository root, with a fresh output directory:

```powershell
New-Item -ItemType Directory _build/native-analyze-candidate
.\_build\native\coil.exe build tools/coil.ouro --out _build/native-analyze-candidate/coil.exe
.\_build\native\coil.exe build tools/analyze/main.ouro --out _build/native-analyze-candidate/ouro-analyze-base.exe
.\_build\native\coil.exe build tools/analyze/drive_main.ouro --out _build/native-analyze-candidate/ouro-analyze-drive.exe
.\_build\native\coil.exe build tools/analyze/native_main.ouro --out _build/native-analyze-candidate/ouro-analyze.exe
.\_build\native-analyze-candidate\coil.exe analyze --strict --scope=std/args.ouro
```

These commands specify SOURCE-to-image routing. Their presence is not evidence
that products were provisioned or accepted. Build receipts, complete closure
checking, the native laws and actual worker probes remain required.

## Bounded execution

Both binaries run through `scripts/analyze_bounded.py`, one low-priority native process per file, because the extracted runtime keeps a process-lifetime arena. Scope, batch, and keep policy live in `bounded_text.ouro` (`bounded_run`) and are typechecked by the precision suite; the process supervisor is still the Python runner. Limits on a local host:

- global base-runner modes (`--enable-deadcode`, `--enable-trust`, `--dump-facts`, `--enable-heavy`, `--enable-all`, `--architecture-only`) need a scope of at most 8 files and 64 KiB in total;
- the drive rejects a single source larger than 40 KiB before starting; the limit covers every production source, and the memory suite selects the largest current source for the budget row `analyzer-drive-largest-file` in `quality/memory_budgets.json`;
- `OURO_ANALYZE_ALLOW_UNBOUNDED=1` lifts both guards and is meant for a dedicated high-memory host only.

The wrapper requires the repository Python runner and fails closed without it unless the same override is explicit. Dump the base runner's fact table with `sh scripts/ouro1.sh analyze --dump-facts --scope PATH`.

Both native runners use `tools/quality/source.ouro` for checked source discovery
and reads. The base runner preserves repeated `--scope` and `--scope=PATH`
values, deduplicates canonical path aliases, rejects an empty final selection,
and prunes build, cache, Git, and
dependency directories. Explicit source files beneath those directories remain
selectable. Fixture opt-in and the default `std`, `compiler`, `tools/analyze`,
and `samples` scopes remain unchanged. These native checks do not replace the
Python wrapper's inventory, skeleton, or budget responsibilities. See
[quality input boundaries](../../docs/quality.md#native-input-boundary-and-host-adapter-retirement)
for Unicode path checks and the Windows C-host UTF-8 process manifest.

## Structured drive

`unit.ouro` builds one `AnalysisUnit` per source with the compiler frontend (`preprocess_imports_reg` → `preprocess_records_reg` → `lex_all_import` → `parse_file`, then `expr_adapt.ouro` per definition). The unit carries definition names and lines, constructor/owner pairs plus the constructors of indexed families and the uninhabited inductives (`UnitTypes`), interned capability ids, layer marks, and the comment annotations parsed by `runtime_contracts.ouro`. Cores never see raw tokens.

`std/process.ouro` belongs to the stdlib IO layer: it owns the checked process
wrappers over the runtime intrinsics. This exact path classification leaves
other stdlib modules subject to the pure-layer capability and effect checks.

The exact entry points `tools/analyze/main.ouro` and
`tools/analyze/drive_main.ouro` use the host-tool layer for filesystem and process
IO. The native bounded entry's exact host owners are `native_main.ouro`,
`native_request.ouro`, `native_workspace.ouro`, `native_composition.ouro`,
`native_base_executor.ouro`, `native_drive_executor.ouro` and `native_executor.ouro`
under that directory. The policy, base report, skeleton and family-query modules
keep the pure analyzer layer. A matching basename in another directory does not
grant host capabilities; none of these host roles grants HTTP capability.

Every core returns issues that `drive.ouro` turns into `Finding` values (`finding.ouro`: code, definition line and name, witness). `drive_main.ouro` prints them in the base runner's format, sorted by file/line/column/code and deduplicated, followed by one banner:

```text
ANALYZE_DRIVE files=N findings=N rejected=N families=effects,capability
```

`rejected` counts sources the frontend could not build a unit for; each one is reported on stderr as `PATH: structured analyzer could not build the unit: WHY` and is never counted as clean. The drive exits `1` on any finding or rejection.

`--print-families` prints `ANALYZE_FAMILIES families=...` for the selected flags
without reading sources. It is profile metadata, not an analysis completion
report. The bounded runner queries this native owner once per sweep, then
requires one processed file per worker and matching family lists, diagnostic
counts, source locations and exit codes. A malformed or incomplete report fails
the run, including in the advisory production sweep.

### Flags and family sets

One flag per family: `--enable-effects`, `--enable-capability`, `--enable-extract`, `--enable-match`, `--enable-cfg`, `--enable-dataflow`, `--enable-semantic`, `--enable-property`, `--enable-absint`, `--enable-symexec`, `--enable-taint`, `--enable-contracts`, `--enable-metrics` (complexity, bounds, minimal), `--enable-duplication`, `--enable-trust`, `--enable-simplify`, `--enable-perf`, `--enable-naming`, `--enable-errors`. The unions are:

| Flag | Families |
| --- | --- |
| `--enable-light` | effects, match, cfg, dataflow, semantic, property, metrics, simplify, perf, naming, errors |
| `--enable-heavy` | capability, extract, taint, contracts, absint, symexec, duplication, trust |
| `--enable-strict` | the promoted set below |
| `--enable-all` | every family |

`--enable-trust`, `--enable-heavy`, and `--enable-all` also switch on the base runner's import-graph trust pass (`OURO-TRUST001`) over the same scope, and `--enable-all` its dead-code pass, which is why those flags are bounded like the other global modes.

## Strict quality-gate status

`analyze --strict` runs the base policy cores over the production source
scope. Architecture, suppressions, and the strict format subset are blocking;
API surface uses the explicit baseline `quality/api_surface.tsv`. Dead code
remains an opt-in bounded pass because host-wired helpers may appear unreachable.
The structured families are selected with `--enable-strict` and checked by the
nightly production sweep. Intentionally bad fixtures require
`--include-fixtures` and an explicit scope.

The nightly sweep reads `quality/analyze_production.json`, rejects unlisted
frontend failures and stale allowances, and counts the all-family sweep for
triage. Default `analyze --strict` stays on the smaller base runner because
the structured drive needs a larger memory budget. [CI](../../docs/ci.md#local-profiles)
owns the current gate schedule and result.

A clean base run prints `ANALYZE_OK` with coverage counts. Any finding, rejected
source, missing worker result, or inconsistent count fails the bounded runner.

## Analyzer families

| Source | Entry | Diagnostics | Input |
| --- | --- | --- | --- |
| `ast.ouro` | `ast_children`, `ast_any`, `ast_exists`, `ast_arms`, `ast_core_body` | shared surface `Ast` | One 22-constructor inductive shared by every structured core, with the spine, binder, arm (`AstArm`), scrutinee, and declared-type helpers they need. |
| `expr_adapt.ouro` | `adapt` | Expr → Ast | Total adapter from `compiler/ast.ouro`; the drive runs it per definition. |
| `string_prims.ouro` | string host primitives | shared by analyzer cores | `String` and `prim_string_*` without `std/runtime.ouro`'s Windows platform cone. |
| `unit.ouro` | `unit_of_source` | `AnalysisUnit` | Frontend pipeline into defs with name/line, `UnitTypes`, `CapIds`, layer marks. |
| `finding.ouro` | `show_finding`, `rule_of_code`, `sort_findings`, `dedupe_findings` | `Finding` | Structured diagnostic plus the code → family/rule/message/hint table. |
| `drive_env.ouro` | `DriveEnv`, `DefInfo`, `finding_at`, `fam_on` | shared by the drive modules | Family names, the per-unit environment, the per-definition record, and the finding constructor the wiring modules share. |
| `drive_smells.ouro` | `simplify_findings`, `perf_findings`, `naming_findings`, `errors_findings`, `ctor_name_findings` | simplify, perf, naming, errors | Resolves the names those cores key on and maps their issues to codes. |
| `drive.ouro` | `drive_findings`, `all_families` | structured families | Runs the enabled families over one unit and maps issues to codes. Light/heavy cores are wired through `drive_light.ouro` and `drive_heavy.ouro` so no single selected file keep-imports every family implementation. |
| `effects.ouro` | `analyze_effects` | `OURO-EFF001`–`006` | Pure holes, constant rebinding, unhandled `perform`, handle missing an op, discarded continuation, effect under `@pure`. |
| `capability.ouro` | `analyze_capability` | `OURO-CAP001`–`004` | Call-site policy for `prim_fs_*` (including rename), process capture, HTTP request, their retained legacy raw names, and host-fast Peano bodies. |
| `extract_leak.ouro` | `analyze_extract_leak` | `OURO-XTR001`–`003` | Type-as-value, proof/Sort in IO, kernel names from std. |
| `match_cover.ouro` | `analyze_match_ast` | `OURO-MATCH001`–`002` | Partial match and dead branch using the unit's constructor signatures; refined arms (`MkBox n On`) are not dead. |
| `cfg.ouro` | `analyze_cfg` | `OURO-CFG001`–`004` | Empty match, trivial single arm, recursion without a matched parameter, repeated arm constructor; dependent eliminations and uninhabited scrutinees are exempt. |
| `dataflow.ouro` | `analyze_dataflow` | `OURO-DF001`–`004` | Unused parameter (declared type counts as a read), dead `let`, alias `let`, hole in value position. |
| `semantic.ouro` | `analyze_semantic` | `OURO-SEM001`–`005` | Magic numbers, complex scrutinee, lambda nesting, one-arm Bool match, odd identity (discard parameters excluded). |
| `property.ouro` | `analyze_property` | `OURO-PROP001`–`004` | `@property no-holes`, `exhaustive`, `terminates` claims. |
| `absint.ouro` | `analyze_absint` | `OURO-ABS001`–`003` | Constant-zero divisor, arm that cannot fire, body definitely zero, on a sign/zero domain. |
| `symexec.ouro` | `analyze_symexec` | `OURO-SYM001`–`003` | Path conditions over nested matches: contradiction, unsatisfiable arm, self-call with every argument unchanged. |
| `taint.ouro` | `analyze_taint` | `OURO-TAINT001`–`003` | Sources and sinks from `-- ouro-analyze:source=`/`sink=` comments plus the fixed prim list; tainted or hole value into a sink, secret in a public definition. |
| `contracts.ouro` / `runtime_contracts.ouro` | `analyze_contracts`, `ctr_parse_anno` | `OURO-CTR001`–`008` | `@requires`/`@ensures`/`@modifies`/`@pure` and the other comment tags: orphan, empty, duplicate, unknown, missing on public, `@pure` that performs. |
| `complexity.ouro` / `bounds.ouro` / `minimal.ouro` | `complexity_metrics`, `bounds_metrics`, `minimal_issues` | `OURO-CX001`–`002`, `OURO-BND001`, `OURO-MIN001` | Cyclomatic and cognitive limits, `@bound(metric <= n)` claims, `@minimal` scoring. |
| `duplication.ouro` | `analyze_duplication`, `alpha_eq`, `near_eq` | `OURO-DUP001`–`002` | Structural clone detection over all definitions of a unit with binder alpha-renaming and global-id preservation. |
| `simplify.ouro` | `analyze_simplify` | `OURO-SIMP001`–`007` | Rewrite smells with the replacement in the finding: Bool match that returns or negates its scrutinee, arms sharing one body, eta-expanded lambda, `notb (notb e)`, `andb`/`orb` with a constant operand, arms that rebuild their own constructor. The definition of `notb` and lambdas that forward to the enclosing fix are exempt. |
| `perf.ouro`, `perf_path.ouro`, `perf_tail.ouro`, `perf_work.ouro` | `analyze_perf`, `analyze_perf_for_audit` | `OURO-PERF001`–`007` | Cost smells include large literals or accumulator appends in recursion, `length` used for emptiness, repeated calls and conversions, strict Boolean operands containing control flow, and repeated measurement along recursion on a structural list tail. |
| `naming.ouro` | `analyze_naming`, `nm_ctor_misspelt` | `OURO-NAME001`–`004` | Conventions the other cores depend on: a `_`-spelt binder that is read (shadowing-aware), one-character definition names, a capital initial on a value definition (type-level results are exempt), and lowercase or underscore constructors, anchored at the owning `inductive` line. |
| `errors.ouro` | `analyze_errors` | `OURO-ERR001`–`003` | Declared `Either String` result (also under `IO`), a failure arm (`Left`, `Fail`) that drops its payload and returns the paired success constructor through lets, `do`, or `io_pure`, and `io_bind` over an `Either` whose result is bound to a discard. |

| `format.ouro` | `analyze`, `format` | `OURO-FMT*` | Local text formatter/checker shared with `tools/fmt.ouro`. |
| `policy_ids.ouro`, `host.ouro` | layer predicates, exit codes | — | Layer policy shared by the cores; profile and exit-code names for the base runner. |

Named-call labels are metadata, not variable reads. The analyzer traverses the
callee and actual argument values; known primitive capability, effect, and taint
checks still apply. `OURO-ERR003` recognizes a named `io_bind` only when its
interned `A`, `B`, `action`, and `next` labels identify every argument exactly
once and the callee is not locally shadowed. Other position-sensitive analyzer
rules do not infer a declaration-order mapping for named calls. This `io_bind`
case is an analyzer AST boundary: the current compiler rejects named calls to
its dependent parameter domains, so it is not an accepted source example.

## Themes shared with Clippy

`OURO-SIMP003`, `OURO-PERF004`, `OURO-ERR002`, `OURO-ERR003`, `OURO-DUP001`,
and `OURO-DUP002` stay in this analyzer. The matching Clippy proofs
(`OURO-CLIPPY-REDUNDANT-004`, `OURO-CLIPPY-PERF-001`, `OURO-CLIPPY-ERROR-003`,
`OURO-CLIPPY-CHECKED-006`, `OURO-CLIPPY-MAINT-007`) require registered
contracts, closed enums, or token identity, and they leave the syntactic
cases above to these warnings. The two IDs use different suppression syntax.
See [Quality](../../docs/quality.md).

## Redundant-work audit

`scripts/redundant_work_audit.py` inventories source and coordinates existing
analyzer owners: the Python structural pass, GCC frontend diagnostics from the
C suite, and current prebuilt Ouro drive/Clippy binaries. It does not build
tools, install dependencies, contact the network, or replace compiler acceptance
and strict quality gates. Run from the repository root with Python 3.10 or newer:

```sh
python3 scripts/redundant_work_audit.py --report-only
python3 scripts/redundant_work_audit.py --fix-safe
```

Both modes write `_build/redundant-work/report.md` and `report.json`.

The audit selects `--enable-redundant-work` in Drive. This mode extends
`OURO-PERF004` to local bindings and enables `OURO-PERF006` for `length`
scans on recurring structural list tails. `OURO-PERF007` uses the same
evaluation paths as `OURO-PERF004`. It finds repeated direct calls with equal
local binding identities and written literals. Local callees must be fully
applied and have a body with a call or list construction. The rule skips
projections and compositions of already classified cheap local calls. For an
imported callee, the rule requires a use of the same call as a `match` subject or `if`
condition in the definition. The rule skips explicitly ascribed calls,
`if let` arms, and `??` fallbacks. Deferred bodies have separate evaluation paths. Local
opens, `?` tokens, and explicit effects limit coverage. Verify inferred
arguments, purity and cost before reusing the result. Clippy also reports matching `take`
and `drop` prefixes as `OURO-CLIPPY-PERF-024`.
The default is `--report-only`, which leaves source unchanged. `--fix-safe`
requires Linux ownership/xattr/ACL support and applies only the literal-list
certificate below. Other hosts can analyze and report; automatic replacement
is refused. Tests and diagnostic fixtures are never automatically rewritten.

The default scope includes every supported source file, including tests.
Generated `compiler/stage0`, `_build`, `_cache`, `.git`, vendor/dependency trees,
symlinks, and nested Git checkouts are excluded. Use repeatable `--scope`
arguments for a narrower run.

```sh
python3 scripts/redundant_work_audit.py --report-only --scope scripts --scope runtime
```

### Coverage and evidence

| Source | Existing owner | Limits |
| --- | --- | --- |
| Ouro | `OURO-PERF001`–`007` and Clippy `PERF`/`REDUNDANT` diagnostics. | Requires current native receipts. Drive retains its 40960-byte input bound. Imported witnesses support manual review. |
| Python | `structural_quality_python_work.py`, exported through `structural_quality.py` and reused in the existing structural pass. | Intraprocedural AST evidence. Annotations and stable-looking names do not prove exact types, purity, or alias safety. |
| C and headers | `c_static_analysis_suite.analyze_redundant_work`, using GCC JSON and existing per-source flags. | Host configuration only; no Clang AST or general alias/allocation analysis. Implementation headers can require an including translation unit. |
| Shell, JavaScript, TypeScript, OCaml | Available local shell, Node, TypeScript, or OCaml parser. | Syntax coverage only, without redundant-work detection. JavaScript uses `node --jitless --check` without executing source. Missing parsers are recorded. |

The Ouro adapter verifies the build owner's complete current source closure,
ordered `.sources`, source/binary hashes, build key, platform and environment.
Clippy also requires its structural companion. This binds findings to an
artifact; it does not rerun compiler acceptance or attest the producer executable.
Missing, stale or changed receipts make coverage incomplete. Default tool
locations follow `OURO_C_BUILD_DIR`, `_build/c`, `_build/native` and
`_build/native-analyze-candidate`. `--drive-bin` and `--clippy-bin` can select
other existing repository-local binaries with matching receipts.

### Additional rule IDs

| Rule | Evidence | Confidence and action |
| --- | --- | --- |
| `STRUCT_PY_LOOP_INVARIANT_SCAN` | Stable-looking text scanning or normalization repeated inside a loop/comprehension. | `HIGH CONFIDENCE`; review types, effects, exceptions and empty paths before hoisting. |
| `STRUCT_PY_PREFIX_RESCAN` | A prefix slice is processed repeatedly. | `HIGH CONFIDENCE`; consider incremental validated offsets or an index while preserving malformed-input failures. |
| `STRUCT_PY_LOOP_CONTAINER_BUILD` | A collection is rebuilt for repeated membership checks. | `HIGH CONFIDENCE`; verify alias/mutation, equality and lifetime before reusing it. |
| `STRUCT_PY_LITERAL_CONCAT` | Concatenation of exact list literals containing immutable scalar constants. | `PROVEN` under the value contract below; eligible for a positional edit. Calls, starred elements, comments and uncertain forms are excluded. |
| `OURO-RW-C-001` | GCC `-Wduplicated-cond`. | `HIGH CONFIDENCE`; review repeated conditions and effects. |
| `OURO-RW-C-002` | GCC `-Wduplicated-branches`. | `HIGH CONFIDENCE`; check whether condition evaluation remains required. |
| `OURO-RW-C-003` | GCC `-Wlogical-op`. | `HIGH CONFIDENCE`; preserve short-circuit, volatile/atomic, error and safety behavior. |

The Python work rules are informational in the structural gate; existing
blocking severity is unchanged. C discovery removes `-Werror` only from its
advisory invocation, leaving the strict suite intact. Compiler optimization
may already remove the reported C work; a warning is not a measured speedup.

The literal-concatenation contract preserves list type, element values, order
and element references. Resource exhaustion, tracing temporary allocations and
interpreter allocation identity are outside this equivalence claim. The fixer
rederives the AST certificate from current bytes, validates the supplied edit,
parses and compiles the candidate without executing it, and requires selected
findings to disappear. It refuses overlapping edits, stale bytes, symlinks,
hard links, read-only sources and unsupported metadata. Checked same-directory
replacement preserves ownership, permissions and extended attributes, advances
mtime, and retains recovery until verification. Comparison and rename are
separate operations: an uncooperative editor can race between them. Observed
unexpected concurrent bytes are preserved and recovery retained.

### Reports, bounds and exit codes

Each finding contains its original ID, source location, snippet, work description,
evidence, before/after cost model, applicability, expected effect, proposed
change, testing obligation, confidence and provenance. Same-rule/same-location
duplicates are merged; conflicting evidence is rejected. Separate locations
remain separate. Native definition anchors are labeled explicitly.

The report distinguishes `PROVEN`, `HIGH CONFIDENCE`, `PROFILE REQUIRED` and
`REJECTED`. Ordering uses production/test role, confidence and potential scaling.
No numerical improvement is claimed without measurement. JSON also retains
initial and remaining findings, verified automatic edits, exclusions, every
source's status/hash, tool identity and incomplete operations. Inventory is
not evidence of successful parsing or semantic analysis.

Processing is sequential. Defaults are 20 seconds per operation, a 300-second
dispatch budget, 768 MiB per worker, 2 MiB per source and captured output,
20000 files, 5000 findings, and 16 MiB retained evidence. The corresponding
options are `--timeout-seconds`, `--budget-seconds`, `--memory-mib`,
`--max-source-bytes`, `--max-output-bytes`, `--max-files`, `--max-findings` and
`--max-evidence-bytes`. Larger native workloads can require an explicit higher
memory cap. Receipt verification has separate bounded input/time limits.
POSIX uses address-space/CPU/file-size limits and process-group cleanup;
Windows reuses the existing OuroSmith Job Object for memory and descendant
lifetime. Captured output is bounded on both platforms. Linux tests do not
establish native Windows execution.

Exit `0` means complete declared coverage with no remaining findings; `1`
means complete coverage with findings; `2` means an incomplete operation or
invalid configuration. Missing tools, timeouts, parse failures, malformed
protocols and mismatched completion counts cannot produce a clean audit.
Successful syntax-only checks remain distinguished from redundant-work checks.

See [focused adapter tests](../../docs/ci.md#redundant-work-adapters).
Changes to `perf.ouro` still require the existing native precision suite and
compiler acceptance; host protocol fixtures do not establish native correctness.

## Diagnostic contract

Every diagnostic emitted by either binary has:

- stable `OURO-*` code;
- severity;
- analyzer name;
- rule id;
- file/line/column span;
- short message;
- actionable hint;
- witness/proof data;
- deterministic ordering by file, line, column, code.

Example:

```text
path/to/file.ouro:3:8: error[OURO-ARCH002] architecture/forbidden-dependency-direction: import points from an inner layer to an outer layer
  hint: Move the dependency behind an allowed lower-layer interface or add a versioned architecture-policy exception.
  witness: edge path/to/file.ouro(layer=0) -> path/to/outer.ouro(layer=3)
```

## Current policy diagnostic families

### Architecture

- `OURO-ARCH001`: cycle in the module/import graph.
- `OURO-ARCH002`: forbidden dependency direction, using the convention that lower layer numbers are more trusted/inner.
- `OURO-ARCH003`: std/runtime code imports compiler-internal source.
- `OURO-ARCH004`: wider layer-boundary escape.
- `OURO-ARCH005`: non-TCB source crosses into trusted/kernel source without explicit policy allowance.

The native extractor classifies production source by explicit versioned policy: `std/` is lower shared/runtime layer, `compiler/` is compiler-internal, `compiler/kernel.ouro` is trusted, `tools/analyze/` is analyzer policy, and samples are outer users. Fixtures may override this with `-- ouro-analyze:layer=N trusted=true compiler-internal=true std-runtime=true` policy comments.

### Dead code

- `OURO-DEAD001`: unreachable definition.
- `OURO-DEAD002`: unreachable export.
- `OURO-DEAD003`: unreachable constructor.
- `OURO-DEAD004`: unreachable module.
- `OURO-DEAD005`: unreachable branch.

The pure core and native opt-in runner root reachability from real entry facts plus explicit public/API roots. Public API is not dead only because it lacks an internal repository caller. Branch diagnostics remain non-strict until typed control-flow facts prove unreachability.

### Duplication

- `OURO-DUP001`: exact structural clone modulo alpha-renamed binders.
- `OURO-DUP002`: near structural clone where only literal/hole leaves drift.

Bound variables are compared by binding depth; unbound/global `AVar` ids must match, so two unrelated globals with the same tree shape do not become duplicates just because the source text looks similar. The drive compares every pair of definitions in one unit.

### API surface

- `OURO-API001`: unexpected new export.
- `OURO-API002`: duplicate public API.
- `OURO-API003`: API/ABI signature hash changed relative to baseline.
- `OURO-API004`: public definition appears internal-only.
- `OURO-API005`: unnecessary public surface growth.

The explicit production baseline is `quality/api_surface.tsv`. It is reproducible: each row is `path<TAB>name<TAB>fnv1a64(normalized_signature)`. The native runner uses it by default for `std/` public definitions.

### Trust

- `OURO-TRUST001`: untrusted definition influences kernel/checking/proof path.
- `OURO-TRUST002`: effect crosses a trust boundary without policy allowance.
- `OURO-TRUST003`: untrusted component reaches a trusted runtime primitive.
- `OURO-TRUST004`: tainted value reaches proof/trusted path.
- `OURO-TRUST005`: component violates declared TCB policy.

`trust.ouro` consumes the effect and taint facts of the drive unit and the import facts of the base runner. It intentionally does not reimplement taint propagation.

### Suppressions

- `OURO-SUP001`: broad/all-rules suppression.
- `OURO-SUP002`: missing reason.
- `OURO-SUP003`: unknown lint id.
- `OURO-SUP004`: unused suppression.
- `OURO-SUP005`: forbidden suppression for this rule.
- `OURO-SUP006`: suppression scope is wider than the configured maximum.

The native parser recognizes source suppressions in comments of the form `-- ouro-lint:disable=OURO-CODE reason=...`. The directive must begin the line comment after `--` and optional whitespace; later mentions in explanatory prose are not suppressions. Valid suppressions are narrow next-line suppressions only. `OURO-TRUST*` and `OURO-ARCH005` are forbidden to suppress in source.

## Fixture contract

`tests/analyze/` holds one directory per family with `bad` sources (one per code) and `good` sources that guard against false positives, each parsed by the real frontend. `tests/analyze/golden/` holds the expected output of every scope (`cfg_bad.txt`, `cfg_good.txt`, ...), and `tests/analyze/manifest.json` lists every scope with its codes and golden. `sh scripts/analyze_precision_suite.sh` typechecks every core, runs every scope, and compares the output with its golden line by line; `--regen` rewrites the goldens after a reviewed behavior change. `quality/diagnostics.json` points each structured code at its fixture, and `scripts/strict_quality_firewall.py` checks that those files exist.

The production tree is an expectation, not a golden: `project_no_fp` requires `ANALYZE_OK` from `sh scripts/ouro1.sh analyze --strict`, and the nightly production suite requires zero findings from `--enable-strict`.

## Removed surfaces

The former `--enable-lint` flag is retired; use `ouro1 lint` for source lint.
The old PCC certificate surface has no active generator. The current structured
families parse compiler `Ast` through `unit.ouro`; they do not use the retired
text-token walker. `OURO-NAME002` is retired because a one-character name alone
is not evidence of a defect.

## Useful validation commands

[CI](../../docs/ci.md#local-profiles) owns analyzer precision, production,
resource-budget, and strict policy validation commands.
