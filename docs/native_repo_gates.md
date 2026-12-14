# Native repository gates

Choose the repository gate to check documentation, project metadata,
workflow policy or host-script retirement. Choose the CI runner to group
checks and collect logs. The two launchers give the name `pr-native`
[different scopes](#explicit-execution-paths).

Use the [local PR profile](ci.md#local-profiles) for full PR validation.
Hosted GitHub reachability requires a separate probe.

## Explicit execution paths

Run the [shell commands](ci.md#ouro-native-control-plane-displacement)
from the repository root with Git and the [build prerequisites](getting_started.md#requirements).
Compare the selected checks with `--list`. Both launchers can build their
tools while listing. Neither executes the selected checks in this mode.

```sh
sh scripts/ouro_repo_gate.sh --profile pr-native --list
sh scripts/ouro_ci_gate.sh --profile pr-native --list
```

| Launcher | Default profile | Scope of `pr-native` | Report under `--out` |
| --- | --- | --- | --- |
| [Repository gate](../tools/repo_gate/main.ouro) | `repo` | Alias for `repo`. Checks docs, project metadata and workflows. | `repo-gate.json` |
| [CI runner](../tools/ci_gate/main.ouro) | `smoke` | Runs those three groups separately and adds `compiler-boundary`. | `ci-summary.json`, per-gate JSON and logs |

The launchers print `EXECUTION_BACKEND=ouro-native-repo-gate` or
`EXECUTION_BACKEND=ouro-native-ci-gate` on stderr. Check the report's
`execution_backend`, `execution_mode` and requested profile. The repository
gate records the original profile name even for an alias. Its mode is
`native`. The CI runner records `native-orchestrator` or `host-bound`.

The [build cache contract](build.md#cache-model) owns `OURO_BUILD_TOOL_MODE`,
source manifests, rebuild receipts, and stale-binary refusal.

Only the CI runner accepts `--gate NAME`. Use a name from that profile's
`--list` output. The `host-bound` profile runs one fixed inventory operation
and rejects `--gate`. Both tools exit with status 2 for invalid options,
missing values, positional arguments, unknown profiles or an empty selection.
A completed check exits with 0 on success or 1 on a blocking failure.

## Standalone native host-bound worker

Use PowerShell from the repository root on Windows x86-64. Provision
[`coil.exe` and its checked build worker](tooling.md#standalone-native-tools)
in `_build/native/`. Keep Git on `PATH` for the repository inventory.
Build both images there and stop if either build fails. The last command
writes reports under `_build/ouro_ci/host-bound-native/`.

```powershell
.\_build\native\coil.exe build tools/repo_gate/main.ouro --out _build/native/ouro-repo-gate.exe
if ($LASTEXITCODE -ne 0) { throw 'Repository gate build failed' }
.\_build\native\coil.exe build tools/ci_gate/native_host_bound_main.ouro --out _build/native/ouro-ci-host-bound.exe
if ($LASTEXITCODE -ne 0) { throw 'Host-bound worker build failed' }
.\_build\native\ouro-ci-host-bound.exe --profile host-bound --root . --out _build/ouro_ci/host-bound-native
```

The worker resolves `ouro-repo-gate.exe` beside its loaded Windows image.
The child inherits the working directory and receives the supplied root
and the `inventory-validation` subdirectory of the selected output directory.
Missing siblings, loaded-image errors, capture failures and a zero child
status without the required current report fail the run. The provisional
[child limits](../tools/ci_gate/native_host_bound_model.ouro) are one CPU,
3072 MiB, a 900-second deadline and 16 MiB per captured stream. Exceeding
a capture limit fails the run.

The [Windows entry](../tools/ci_gate/native_host_bound_main.ouro) and the
shell-backed CI runner use the same [report validation](../tools/ci_gate/host_bound.ouro).
Both invalidate prior reports before starting the child and write the same
inventory and summary. The standalone worker supplies evidence for the
host-bound profile. Full CI parity and [isolated-host acceptance](roadmap.md#acceptance-and-compatibility)
require additional evidence.

## Compatibility and host-reference boundaries

Python and shell entry points remain available as bootstrap, reference, suite,
or compatibility layers until the host-bound report marks them eligible for
removal. Consult that report for remaining migration blockers.

### Host-bound inventory and validation

The CI `host-bound` profile writes `host-bound.json` with kind
`ouro.host-bound-control-plane-report.v3`. Its `paths` array comes from the
[host inventory](../tools/ci_gate/host_inventory.ouro). Coverage includes
existing tracked and non-ignored untracked `.py` and `.sh` files, plus
explicit `remove` rows for retired scripts. Each row records `kind`, `path`,
`role`, `native_replacement`, `parity_status`, `removal_eligibility`, `blocker`,
`evidence`, and `migration_status` (`remove`, `migrate`, `thin-wrapper`, or
`host-bound`).

Inspect `ci-summary.json` for the overall result and `host-bound-report.json`
for the gate result. The delegated repository profile `control-plane-native`
checks [inventory consistency](../tools/repo_gate/parity_closure.ouro).
Missing, stale, duplicate or reappearing retired paths fail validation.
The child must exit successfully and write a fresh `ouro.repo-gate-report.v1`
to `inventory-validation/repo-gate.json` with all of the following properties.

- Version string `"1"`, profile `control-plane-native`, backend `ouro-native-repo-gate`,
  and execution mode `native`.
- Unique keys in the report, gate, and metric objects.
- A nonempty list of well-formed passing gates.
- Empty issue lists for the report and each gate, with `pass=true` in the report.

A missing, malformed, or non-passing report fails the profile even when the
child exits with status zero.

Keep `wrapper-only` paths limited to CLI compatibility and delegate policy
logic to its owner. Record the concrete host capability or reviewed trust or
parity blocker for every `not-removable` path before considering removal.

The host inventory includes the [Markdown prose gate](ci.md#validation-matrix)
and its tests. The gate uses Git and Python to check repository documentation
before compiler tools are available.

### Retirement checks

In the repository gate, `control-plane-native` combines the docs, project
and workflow checks with inventory validation. It rejects script,
replacement and evidence paths that escape the repository, including
Windows drive paths. The `retirement` profile also rejects any remaining
`migration_status=migrate` row. Stale wrapper, reference or removal metadata
fails both profiles.

In the [CI gate registry](../tools/ci_gate/gates.ouro), both profiles run
the corresponding repository profile, the host-bound report and the
retirement fixtures. Run the [bootstrap suite](../scripts/ouro_native_repo_ci_suite.sh)
with `sh scripts/ouro_native_repo_ci_suite.sh` to exercise native replacements,
checker regressions, invalid inventories, manifest validation and host-bound
startup, report and rebuild failures.

### Compatibility wrapper reports

The local docs, project, and workflow policy lives in `tools/repo_gate/`.
`scripts/docs_examples_gate.py`, `scripts/github_project_gate.py`, and
`scripts/github_workflow_gate.py` remove any previous native report before
delegating. Their [shared validator](../scripts/repo_support.py) requires a
fresh `ouro.repo-gate-report.v1` with the requested profile, native backend
and mode, unique JSON keys and a nonempty gate list. Each gate's status
must agree with its issues. The top-level issues must match the combined
gate issues in order, and `pass` must agree with both the issues and the
native exit code.

A missing, malformed, stale or contradictory report fails the wrapper even
when the child exits with status zero. The docs and project wrappers put
their metadata in `execution`. The workflow wrapper uses `compatibility_wrapper`.
Each records `mode=compatibility-wrapper`, `delegated_backend`,
`native_returncode`, `effective_returncode` and `native_report_valid`.
Check the effective return code for the wrapper outcome. A valid report
can describe a failed check.

### Workflow policy

The [workflow scanner](../tools/repo_gate/workflow_checks.ouro) reads the
two-space mapping subset used by the YAML files in [workflows](../.github/workflows/).
When it finds a local action reference, it scans every `action.yml` and
`action.yaml` under [actions](../.github/actions/). Each reference, including
a nested one, must resolve to exactly one checked manifest.

Structural checks read mapping entries. Release checks also inspect
publication commands. The scanner rejects duplicate keys, tabs, quoted or
complex keys, anchors, aliases, merges, tags and flow mappings. Structured
checks reject privileged triggers, broad write permissions, `continue-on-error`,
mutable external action refs, missing runner-job timeouts, duplicate display
names, unsafe cache save paths and unsupported `scripts/ci_gate.py` invocations.
The scanner checks native asynchronous steps in workflow jobs. Local
composite actions and publishing jobs require synchronous steps.

The permitted reusable workflow call is the release candidate's exact-SHA
call to Full. Assembly depends on
the candidate, Full and the platform toolchains. The scanner limits
`contents: write` to `publish`, after assembly and attestation. The `attest`
job uses `id-token: write` and `attestations: write` under the same publication
guard. The scanner checks the checksum commands, the draft step's tag guard
and the snapshot step's guarded main-branch schedule or dispatch.

The `publish-pages` job receives `pages: write` and `id-token: write`,
where the scanner checks the guard for pushes to `main` and the official
`actions/deploy-pages` action. The workflow also allows publication after a
manual dispatch on `main`.

Full PR readiness and profile composition are defined in [CI](ci.md#local-profiles).
