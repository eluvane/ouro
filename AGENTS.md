# Repository automation policy

## Scope and authority

Run `git status --short --branch` before editing. Preserve existing work and
the agreed checkout, base and scope. Default to local `main` for integration.

Apply these rules in priority order.

1. **Protect required checks.** Stop and report any proposed weakening of
   gates, assertions, baselines, hash checks or rechecks. Exit nonzero on
   [blocking findings](docs/quality.md#levels-and-profiles).
2. **Require explicit approval** for scope changes, repository-wide rewrites,
   incompatible public API choices, fixture deletion, checks using external networks,
   compiler acceptance changes, trusted computing base (TCB) extensions,
   stage0 promotion, [pinned input changes](docs/build.md#pinned-recovery-inputs)
   and the [listed Git operations](#collaboration-and-integration).
3. **Proceed independently** with routine decisions and offline checks.
   Honor existing approvals. If a necessary decision or permission is missing,
   ask once and pause only the affected action. Silence grants no permission.

## Task references

Read the relevant contracts, implementation, callers, tests and fixtures.

| Task | References |
| --- | --- |
| Commands and examples | [Getting started](docs/getting_started.md) and [Tooling](docs/tooling.md) |
| Language, diagnostics and fixtures | [Syntax](docs/syntax.md) and [Quality](docs/quality.md) |
| Standard library | [Guide](docs/practical_stdlib.md), [API](docs/api/README.md) and [regeneration](docs/build.md#regenerate-the-api-reference) |
| Law discovery, transformations, cost analysis and source positions | [Experiments and tests](docs/research/optimization_contracts.md#checked-language-experiments) |
| Compiler and trust | [Architecture](docs/architecture.md), [Checker](docs/kernel_design.md) and [TCB](docs/tcb.md) |
| Builds, caches and bootstrap | [Build](docs/build.md) and [CI](docs/ci.md) |
| Toolchain changes | [Native toolchain contract](docs/design.md#native-toolchain-contract) and [acceptance criteria](docs/roadmap.md#acceptance-and-compatibility) |
| User-visible changes | [Documentation index](docs/README.md) and [compatibility rules](CONTRIBUTING.md#documentation-and-compatibility) |

## Changes and evidence

Demonstrate the bug before fixing it or explain what blocks reproduction.
Make the smallest change in the owning layer. Reuse checked APIs and propagate
typed errors. Reject malformed input. Identify the failing input or phase.
Preserve CLI exit codes, stdout and stderr.

Add regression tests to the owning suite. Cover acceptance and rejection.
Preserve failing cases, diagnostic IDs and profile severity. Update the rule
inventory when public rules change.
Justify golden output changes with evidence. Document user-visible changes
on the canonical page. Link new canonical pages from the documentation index.

## Trust and generated files

Require compiler acceptance even on cache hits. The
[source pipeline](docs/tcb.md#compiler-checking-boundary) must resolve the
full import closure and submit every reached declaration to the checker.
Before native lowering,
[replay](docs/tcb.md#native-replay) the supplied `CheckedProgram` declarations,
verify binding metadata and emission bodies, then check execution erasure.
Replay cannot establish source origin or completeness. Fail closed.
Justify and test TCB extensions. Document their trust impact.

Never hand-edit generated files. Keep the source or generator change,
regeneration command and checks together. Update stage0 only through
[verified promotion](docs/build.md#promote-a-fixpoint) with matching hashes
and stage-loop evidence. Toolchain independence requires an isolated host,
artifact inspection and behavior tests on each supported target.

## Validation and reporting

Start with the smallest applicable [checks](docs/ci.md#validation-matrix).
Run adjacent suites when changes cross modules. Run changed examples.
Use [`coil predict`](docs/tooling.md#preview-ci-before-pushing) with `--event`
and `--base` to preview jobs. The `--worktree` estimate includes untracked files,
omits the hosted text-only shortcut and returns 2. Inspect `gaps` or stderr.

For Markdown changes, run [`docs-text`](docs/ci.md#documentation-and-repository-checks)
without staging files. Check heading anchors separately. For added or removed
pages, verify that the [native inventory](docs/ci.md#ouro-native-control-plane-displacement)
reports a numeric count for the agreed base. In read-only reviews, report
any checks skipped because they write files.

Inspect the diff and untracked paths. Verify coverage, exit status and
reports from the same run. Use the [CI report labels](docs/ci.md#reports-and-failures).
Report failures, skips and unchecked inputs separately. A prediction cannot
establish CI success.

## Collaboration and integration

Assign [one writer per path](docs/agent_parallel.md). Delegated writers leave
refs and remotes unchanged. The coordinator handles integration of reviewed
work and any authorized publication.

Use detached worktrees at the agreed revision when needed. Isolate or serialize
runs when one writes a path another reads or writes. Check configured build,
cache and report paths even in separate worktrees.
Remove only task-owned worktrees after preserving results, uncommitted changes
and commits outside the integration branch.

Commits, branch or tag changes, remote writes, PR merges, workflow dispatches
and [releases](docs/releasing.md) each require explicit authorization.
Force-push only with explicit permission to rewrite your own branch.
Keep local build output out of commits. Use one branch per PR. Follow the
[pre-PR checks](CONTRIBUTING.md#build-and-test) and [submission rules](CONTRIBUTING.md#opening-a-pull-request).
Include the [required acknowledgment](CONTRIBUTING.md#license-and-contribution-terms)
only if the contributor supplied or confirmed it. Verify it before merging.
