# Anvil

<a name="ourosmith"></a>

Use Anvil to generate tests from a seed or
[replay a failure](#findings-and-replay). Ouro programs generate and check
typed Core. Python supervises the processes, checks independent expectations
for source and runtime behavior, and validates the reports.

Choose a [profile](#profiles-and-expectations) for a range of seeds.
Check [process limits](#process-limits-and-fault-injection) before changing
parallelism or interpreting an incomplete run.

## Run Anvil

Run commands from the repository root with the
[build prerequisites](getting_started.md#requirements). On Windows, use
native Python and a Windows shell executable such as Git Bash's `sh.exe`.
Set `OURO_SH` to the shell executable's path if the runner cannot find it.
Anvil uses the configured `ouro1` and can build it if missing. To select a
specific compiler for a profile, pass `--compiler` with the path to an
existing binary inside the checkout.

Profile output defaults to `_build/smith/<profile>/`. Use a fresh `--out`
directory inside the checkout for each result you want to keep. A profile
run removes its old `report.json` before starting. When it writes a new
report, it replaces the entire `findings/` directory for that run.

To inspect the strategy inventory, use `--list`. It writes
`_build/smith/inventory/inventory.json`. To execute generated cases, choose
one of the profile commands. Look for `report.json` in the selected directory.

```sh
python3 scripts/anvil.py --list
python3 scripts/anvil.py --profile kernel --out _build/smith/kernel
python3 scripts/anvil.py --profile pr --out _build/smith/pr
```

For `nightly`, first complete the
[stage loop](build.md#generated-artifacts-and-stage-loop). The parity
recipe and the full parity suite read `_build/stage_loop/result.json`.
Each copies the recorded final stage, verifies the copy's SHA-256 against
the fixpoint report and runs that copy. A missing fixpoint fails `nightly`.
The PR profile records an absent fixpoint as unavailable. Both profiles
reject an invalid recorded fixpoint.

```sh
python3 scripts/anvil.py --profile nightly --out _build/smith/nightly
```

The original OuroSmith command, `python3 scripts/ouro_smith.py`, remains
available for existing scripts.

Profiles use the Ouro checker. Missing tools, exhausted resources, incomplete
protocols, and stale build receipts prevent a passing report.

## Profiles and expectations

The [seed registry](../quality/smith/seeds.json) defines the inclusive
ranges and generation budgets. The [runner](../scripts/anvil.py) selects
the default layers. The default profile is `pr`.

| Profile | Layers | Seed range | Depth | Maximum definitions | Shrink budget |
| --- | --- | --- | --- | --- | --- |
| `pr` | `kernel`, `surface` | 1–40 (40 seeds) | 4 | 4 | 40 |
| `kernel` | `kernel` | 1–100 (100 seeds) | 5 | 5 | 60 |
| `nightly` | `kernel`, `surface` | 100000–100399 (400 seeds) | 6 | 6 | 200 |

Use `--layer kernel` or `--layer surface` to restrict the run. `--seed N`
sets the start of the range and `--seeds N` sets its size. For one seed,
use both options or pass `--seed-list` with that seed alone.

```sh
python3 scripts/anvil.py run --profile pr --layer kernel --seed-list 17 --out _build/smith/core-17
```

`--seed-list 1,7,23` selects distinct seeds in the given order. If the
selection differs from the profile's ordered range, the inventory check
records a nonblocking gap and sets `checked_exercised` to `false` in
`sections.completeness` for that layer. A focused run can pass without
establishing full-profile strategy coverage.

Full surface profiles count each successful generated seed case and mutation
by its zero-based position in the profile and its seed. Completeness checks
the exact case IDs and requires one observation per ID. Both profiles mutate
positions 0 and 1. Nightly also mutates positions 20, 40 and so on.

### What each layer checks

| Layer | Expectations |
| --- | --- |
| Core | Ouro typed generation, explicit expected terms, scope/substitution/reduction laws, and canonical checking; mutations require specific typed rejection classes. |
| Surface | Typed expressions and a Python evaluator; known invalid programs require registered diagnostic codes or lint prefixes. |
| Formatter | Python layout for the generated subset, idempotence, check-mode status, and unchanged emitted core after formatting or comments. |
| Runtime | Native C output compared with the Python evaluator, plus generated test-runner pass/fail counts and golden mismatch checks. |
| Imports and caches | Dependency order, alias equivalence, cold/warm/disabled cache results, dependency invalidation, and worker-count agreement. |
| Doc and LSP | Generated declaration signatures and comments, known definition positions, hover text, and protocol responses. |
| Library and IO | Python string, path, collection, JSON, CSV, hash, filesystem, and process contracts; native output and file bytes must match. |
| Analyzer traversal | Independent node counts for all analyzer AST constructors, adapter shapes, deep paths, binder shadowing, and byte-preserving line splitting. |

Kernel runs keep their randomly generated definitions and add an explicit
nested-recursion witness. String signatures also exercise concatenation with
distinct, nonempty operands, independently of random term selection.

### Strategy inventory

The source inventory is extracted from constructor tables, tokens, diagnostics,
and canonical checker error classes. Constructor extraction ignores comments and
string literals, including embedded declaration delimiters.
`quality/smith/strategies.json` maps these items to
generators, negative cases, properties, or explicit exceptions. A full-profile
run checks both the registry and executed coverage. After implementing a
strategy, the following command rewrites both `quality/smith/strategies.json`
and `quality/smith/diagnostic_contract.json`. Review both diffs.

```sh
python3 scripts/anvil.py inventory --write
```

`quality/smith/diagnostic_contract.json` records the exact accepted diagnostic
classes. A crash, timeout, or unrelated rejection does not satisfy a negative
case. The inventory lists exceptions separately from executed properties.

### Limits of the evidence

Surface transformations compare the compiler's complete
[`CheckedProgram` snapshot](tooling.md#check-and-evaluate): declared types,
bodies, inductives, intrinsic and extern bindings, representation roles, and
emission order. The Ouro serializer resolves global IDs to names and preserves
de Bruijn binder identity, so local alpha-renaming remains comparable. The host
compares all emitted bytes after checking framing. Snapshot equality establishes
transformation consistency; compiler acceptance, typed Core laws, and independent
runtime expectations are checked separately. There is no second Core decoder or
normalizer in the Python harness.

Analyzer families and general autofix semantics also require separate gates;
the fixer property covers its generated rewrite, checking, linting, runtime
result, and idempotence. Separate parameterized text contracts preserve the
formatter and fixer rules previously recorded in goldens, including incomplete
editor inputs. These text contracts assert exact output and check-mode status;
they do not assert that incomplete input typechecks.

Documentation compares a complete generated page against known signatures and prose associations.
Lint contracts retain positive protection for imported constructors, refined
pattern slots, multi-match rows, and handler scopes. Refined-pattern lint
checks do not claim runtime support beyond the maintained pattern language.
Protocol generation bounds numeric values independently of the seed magnitude.

## Findings and replay

Inspect the exit status and [report](../scripts/ourosmith/report.py) in
the selected output directory. A completed profile exits with 0 for
`pass=true` or 1 for `pass=false`. Check `summary.layers` for executed
cases, `findings` for failed properties, `skips` for unavailable checks
and `gaps` for incomplete coverage. Findings, skips, empty runs,
abstentions and blocking gaps prevent a pass. The report fingerprint
excludes `timing_s`. Compare full runs with the same configuration and
source state to check determinism.

A finding records the seed, profile, generator hash, input, failed
property, expected and actual results, and classification. It distinguishes
wrong acceptance, wrong rejection, diagnostic disagreement, divergence,
property violations, crashes, timeouts, memory exhaustion, generator
errors and unavailable oracles.

### Reproduce a failure

For a saved `kernel` or `surface` finding, replace `ID` with its `id` from
`report.json`. The first command uses the saved `minimal_input`. The other
two regenerate cases from the current sources with the default PR budgets.
Use the original profile and generation bounds when replaying a seed.

```sh
python3 scripts/anvil.py replay --finding _build/smith/pr/findings/ID.json --out _build/smith/saved
python3 scripts/anvil.py replay --layer surface --seed 17 --case surface-17 --out _build/smith/replay-surface
python3 scripts/anvil.py replay --layer kernel --seed 17 --case core-17 --out _build/smith/replay-core
```

Replaying a generated `surface-<seed>-runtime_io` case uses the selected Ouro
compiler and the host C toolchain. Its report records the Ouro compiler hash.
Full surface runs and saved surface findings prepare the complete tool set.

Saved surface inputs can contain an expression tree, a mutation with
source and dependencies, or a recipe. A generated Core finding stores
the profile, seed, depth, definition bound and generator hash. It replays
the whole seed. A changed generator hash rejects the recipe. Recover the
matching generator sources or port the case to an explicit typed Ouro
regression. Shrinking must retain the exact failed law and diagnostic class.

For a `kernel-corpus` finding, use the retained law or recipe name with
`corpus --only`. For example, run the retained laws with `nat_id` selected.

```sh
python3 scripts/anvil.py corpus --only nat_id
```

### Retain a regression

Promote a reviewed `kernel` or `surface` finding with a unique descriptive
name. This writes a repository file and refuses to overwrite an existing
case. Use lowercase letters, digits, underscores or hyphens, beginning
with a letter or digit.

```sh
python3 scripts/anvil.py --update-corpus _build/smith/pr/findings/ID.json --name regression_name
```

For a Core recipe, `corpus --check` validates the saved files without
executing any laws. The second command runs the selected recipe and all
55 [retained Core laws](../tests/compiler_retained_tests.ouro). Selecting
a retained law by name also runs the entire typed runner. Default kernel
layer runs include all retained laws and all saved native recipes.

```sh
python3 scripts/anvil.py corpus --check
python3 scripts/anvil.py corpus --only regression_name
```

Native recipes live under `quality/smith/corpus/native/`. The former JSON
cases under `quality/smith/corpus/kernel/` are archived migration data.
Surface regressions go to `quality/smith/regressions/`. The surface runner
loads them after generated cases. Verify a promoted surface finding with
the surface layer.

```sh
python3 scripts/anvil.py run --profile pr --layer surface --out _build/smith/surface
```

## Process limits and fault injection

### Process and build limits

Anvil runs native checks with a timeout and a scrubbed environment.
Surface probes use their case directories. Core law drivers run from the
repository root, including their strict checks and builds. The runner
stores their evidence in the selected output directory.

Windows uses a Job Object to limit committed memory across the process
tree and terminate descendants. On Linux, each process inherits an
`RLIMIT_AS` address-space limit. On Darwin, processes retain the host's
inherited address-space limit. POSIX launches use a process session to
terminate descendants. Where the host permits it, the POSIX launcher sets a
native stack limit of up to 128 MiB, within the address-space and inherited
hard stack limits. Use these limits with repository-owned programs and
recipes. They provide resource bounds only.

The strict checks and builds for native law drivers request 3072 MiB.
The scheduler assigns memory to each prepared surface tool. Generated
programs use `--memory-mb` at execution time. The ordinary defaults are
20 seconds and 2048 MiB. Use `--timeout` and `--memory-mb` to override them.
A preparation failure fails the run.

Surface execution probes compile their generated C, link and execute a
fresh program. The parser contract and analyzer line-splitting probes compile
their generated C at `-O0` and their runtime objects at `-O1`. Crypto probes
use `-O2` for both. Other probes compile at `-O1`.
Only unchanged runtime translation units use the verified C object cache
shared across recipe and seed workers. Its keys include the selected C
compiler bytes, flags, source and header dependencies. The build checks
object and depfile hashes before reuse. `OURO_CACHE=0` uses fresh object
paths. The compile deadline also covers the Python build child and its C
subprocesses on a cache miss.

Hosted surface checks use the selected producer and the prepared collector and
formatter from the source-bound tool map. They retain the ordinary runtime
deadline; helper preparation stays outside those commands.
The user test runner recipe builds both fixtures with the selected producer.
For default discovery, `ouro1 test` verifies the prepared runner against that
producer before searching the fixture directory and running its tests.

### Scheduling and memory measurements

Generated manifest suites run disjoint prefix batches against the same complete
manifest. Batches contain at most 29 IDs to leave deadline headroom for
sequential compiler scenarios. Each batch retains a 300-second deadline and
3072 MiB memory limit.
The suite fails unless every selected ID appears exactly once in complete native
reports and every batch succeeds. `manifest-batches.json` in the requested output
directory records the selections, reports and failures.

`OURO_JOBS` defaults to 20. The runner caps parallelism by available CPUs
and by `OURO_SCHEDULER_JOBS` when set.
Import and cache properties also compare single-worker results with the
configured worker count.

Surface expression samples and independent tool recipes use the same worker
count in separate pools. Each worker owns its files and report; results merge
in seed or recipe order. Recipes that invoke wrappers with shared build
outputs run serially after the independent recipes.

The parser contract and analyzer line scanner also run serially by default.
The analyzer's typecheck and compilation
phases, and those of the stdlib and IO integration recipes, use the same
900-second preparation deadline as native law drivers for their complete
dependency graphs. Small generated checker cases still use `--timeout`.

Generated programs retain the ordinary runtime deadline. Command logs record
each phase's deadline, duration, and peak memory.

For a Linux resource experiment, set `OURO_SMITH_RECIPE_OVERLAP=1`.
With at least two CPU slots and three times the per-command memory limit
(6144 MiB at the default 2048 MiB), the scheduler can run one of
`parser_contract` and `analyzer_lines` alongside ordinary recipes. These two
recipes take turns. The default is `0`.

```sh
OURO_SCHEDULER_JOBS=2 OURO_SCHEDULER_MEMORY_MIB=6144 OURO_SMITH_RECIPE_OVERLAP=1 \
  python3 scripts/anvil.py --profile pr --out _build/smith/pr-overlap
```

Compare runs of the same profile, compiler and seed range in separate output
directories. Under `timing_s`, check `surface.recipes.scheduler.overlap_enabled`
and each large recipe's `overlapping_recipes`, `paired_rss_samples` and
`paired_peak_tree_rss_mib`. The peak covers the Anvil process tree during
sampled overlap. It is absent when no valid sample was collected.

### Self-test and fault injection

Run the harness self-test separately from the fault campaign. Fault
injection builds modified copies of the components under test.

```sh
python3 scripts/anvil.py --self-test
python3 scripts/anvil.py --faults --profile pr --out _build/smith/faults
```

The harness self-test exercises actual memory exhaustion and descendant
termination, protocol validation, saved-input replay, and failure reporting.
The blocking `smith-selftest` CI gate runs it before the generated profile in
the PR `smith` group. Nightly and Manual run it in a separate required
`smith-selftest` group; `trust` keeps stage-loop and the generated Nightly
profile in the same checkout.

Checker fault injection patches temporary copies of the canonical Ouro
checker and builds the designated detector with exact input receipts. Each
mutant requires a clean unmodified baseline and the named semantic failure.
Stale source patches, unbuildable mutants, unrelated crashes, and survivors
fail the fault run. Retired OCaml facade and memo mechanisms receive no
semantic migration credit.

Surface fault injection rebuilds copies of the frontend, formatter, linter,
fixer, documentation generator, LSP, and test runner. It also changes copied eval-wrapper, runtime-printer
and module-cache sources, and compiles generated AST observations against a
copied analyzer module. Each has a clean baseline and a named property that
must detect that fault; an unrelated crash does not count as its detection.

The parity recipe compares generated inputs through the direct compiler,
host wrapper, native runtime, and `eval`, using Python results and exact
rejection contracts. The [stage requirements](#run-anvil) apply to this recipe.
Saved parity and IO inputs include their source, dependencies, expected
results, process helper, arguments, environment value, and stdin as applicable.

### Prepare suite inputs

By default, `prepare` writes specifications into a fresh directory on each call.

```sh
python3 scripts/anvil.py prepare --group fmt --out _build/smith/inputs
python3 scripts/anvil.py manifest --prefix=ERGO.,REC.,IMP.
```

`prepare` supports formatter, fixer, documentation, lint, manifest, runtime,
user-test, LSP, and security inputs. Its output is the created directory;
native selftests take it through `--fixtures` (lint uses `--bad-root` and
`--good-root`). Expected text and runtime output come from Python contracts.
The runtime and user-test suites pass `--stable` to give identical generated
inputs the same path within their output directory. Each invocation verifies
the complete input tree before passing it to the native runner. Test output
stays in the suite's working directory.
Manifest checks require `CHECK_OK` on acceptance and exit 1 on rejection.
Crash exit codes cannot satisfy a negative row.

## Migration from the manual corpus

The legacy `test/` tree has been retired. The checked-in migration matrix
preserves the approval snapshot from before retirement, including the original
Git revision and file hashes. Run a fresh audit when generators, strategies,
or consumers change. The validation command runs the full set of migration
checks. The audit below writes its matrix to `_build/smith/migration/`.

```sh
python3 scripts/anvil.py validate --out _build/smith/validation
python3 scripts/anvil.py migration --report _build/smith/validation/pr/report.json --validation _build/smith/validation
```

Use `migration --write` with the same arguments only for an approved update
to `quality/smith/migration_matrix.json`. This archive records covered
categories and gaps. The retirement criteria include complete category
mappings, preserved unique contracts, independent oracles, fault evidence
for each critical layer,
deterministic PR runs, a complete nightly run, updated consumers, recovery
evidence, and passing aggregate gates.

The migration command reports missing evidence and does not delete files.
`validate` records every required command, its exit status and log, source and
binary hashes, repeated PR fingerprints, and the complete fault catalogue. A
changed tree invalidates that evidence.

The matrix retains the original Git revision and tree, file hashes, and category
mappings. After retirement, the audit reconstructs these from local Git objects
before checking fresh validation results. Missing history, altered categories,
or incomplete archive data block the audit.
An audit with evidence gaps writes its report under `--out` and preserves
the verified retirement archive.

The full PR run executes after CI rebuilds the tools. It can supply the
first deterministic report when its source and binary hashes still match.
The validation journal records the actual CI command and hashes of its log
and report. Missing or stale evidence triggers a fresh PR run. The second
PR run always executes separately. See [CI](ci.md#local-profiles) for the
aggregate and [compiler checking](kernel_design.md) for the acceptance boundary.
