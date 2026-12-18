# Release packages and verification

To use a release, choose the archive for the host that will run the compiler.
[Verify the download](#verify-a-downloaded-archive) before extracting it.
Every package contains a C-hosted compiler. The default
[native program target](tooling.md#native-program-compile) is Windows x86-64
PE regardless of the compiler host.

To prepare a release, check the [version](#version), run the
[candidate checks](#release-candidate-checks), then follow the
[packaging](#build-release-files) and [publication](#github-release)
procedures. The [workflow](../.github/workflows/ouro-release.yml) uses
these platform names and runners.

| Platform | Host | Workflow runner |
| --- | --- | --- |
| `darwin` | macOS x86-64 | `macos-26-intel` |
| `darwin_aarch64` | macOS ARM64 | `macos-latest` |
| `linux` | Linux x86-64 | `ubuntu-latest` |
| `linux_aarch64` | Linux ARM64 | `ubuntu-24.04-arm` |
| `windows` | Windows x86-64 | `windows-latest` |

The archive names are `ouro-<version>-<platform>.tar.zst` and
`ouro-<version>-<platform>.zip`.

Keep the extracted directory together. The `bin/ouro` wrapper sets
`OURO_ROOT` to that directory and `OURO1_COMPILER` to its `bin/ouro1` or
`bin/ouro1.exe`. It dispatches through the packaged `scripts/ouro1.sh`.
Windows also includes `bin/ouro.cmd`. Without Bash on `PATH`, the command
file invokes the compiler directly, so shell commands such as `eval` are
unavailable. On first use the wrapper builds additional tools, including
the import collector, with the packaged compiler. It sets
`OURO_BUILD_TOOL_COMPILER` to the same executable. Keep the
[host build prerequisites](getting_started.md#requirements) available.

The experimental [WebAssembly library target](tooling.md#browser-library-build)
needs its own tools. Platform code signing and formal verification are outside the
release contract.

## Version

Release tags use `v<version>`. Keep the version in sync across these files.

- [`Ouro.seal`](../Ouro.seal) (`project.version`)
- [`editors/vscode/package.json`](../editors/vscode/package.json)
- [`editors/vscode/package-lock.json`](../editors/vscode/package-lock.json)

Bump the shared files before tagging. The packer checks that the versions
are present and agree. The hosted tag build requires the matching tag name
and a clean checkout.

## Release-candidate checks

Before pushing a release tag, run the public project and workflow policy
checks in the [validation matrix](ci.md#validation-matrix). Run the commands
below from the repository root with the
[source-build prerequisites](getting_started.md#requirements), a Git checkout,
and Python 3.12. See the [CI profiles](ci.md#local-profiles) for the validation
commands and their coverage.

The package check validates the shared version and
[generated artifact hashes](generated_artifact_hashes.sha256). It writes
a manifest, report and `SHA256SUMS` under `_build/release_check/` without
creating archives. Plain `--check` records a dirty checkout in the manifest
and can still succeed. To check a planned tag against the version and
require a clean checkout, add `--expect-tag` with that tag, for example
`--expect-tag v0.1.0`.

```sh
python3 scripts/release_package.py --check --out _build/release_check
python3 scripts/ci_gate.py --profile pr --out _build/ci/release-pr
```

Require `RELEASE_PACKAGE: PASS` and passing CI results before continuing.
Review the PR profile reports under `_build/ci/release-pr/`.

Add the `kernel` compatibility profile for compiler-checking changes.

```sh
python3 scripts/ci_gate.py --profile kernel --out _build/ci/release-kernel
```

Add the stage-loop profile when generated compiler artifacts or bootstrap
behavior changed.

```sh
python3 scripts/ci_gate.py --profile stage-loop --out _build/ci/release-stage-loop
```

## Build release files

Run these commands from the repository root with the release-candidate
prerequisites. This example builds and packages the Linux x86-64 host
compiler using the default build directories and
[compact source materialization](canonical_source.md#materialization).
For another host, substitute its platform name and compiler path. On Windows,
`--platform windows --compiler _build/c/ouro1` also finds `ouro1.exe` if
the suffixless path is absent.

Use a dedicated package output directory. The packer replaces matching
artifacts and writes `release-package-report.json` before computing
`SHA256SUMS`. The checksums cover the artifacts, report, and any other files
already in the output directory.

```sh
python3 scripts/ouro_build.py build --compact-sources
python3 scripts/release_package.py \
  --toolchain \
  --platform linux \
  --compiler _build/c/ouro1 \
  --out _build/release
cat _build/release/SHA256SUMS
```

On success, the packer reports `RELEASE_PACKAGE: PASS` and writes the
toolchain archives, manifest and checksums. It checks the compiler file's
minimum size and the leading bytes of the executable format. These checks
do not establish that the binary runs on the target CPU.

To exercise the packaged compiler as the platform job does, run the
following command on the same clean Linux x86-64 checkout,
with the same build configuration and compiler. The probe needs `CC` or
`cc` to link a C program.

```sh
python3 scripts/release_admission.py --verify-platform linux \
  --source-sha "$(git rev-parse HEAD)" --compiler _build/c/ouro1 \
  --out _build/release
```

The probe writes `platform-admission.json` after checking the package.
For local source inspection, the packer's `--source` option produces
`.tar.gz` and `.zip` archives. Keep these out of the hosted release set.

A complete hosted set is the ten toolchain archives, a release manifest,
and `SHA256SUMS`. Repository-local state such as
`.git/`, `_build/`, `_cache/`, editor outputs, Python bytecode, and
`node_modules/` is excluded from the source members.
The packer rejects tracked symlinks and selected paths that traverse a
symlink or Windows reparse point. Archive members are regular files only.

The packer normalizes archive timestamps and ownership metadata. For byte
comparisons, use the same inputs and compression implementation. Hosted
toolchain jobs create a Python 3.12 virtual environment for packaging and
install `zstandard==0.23.0` into it. The local packer can fall back to other
compression implementations.

## GitHub release

### Candidate validation

Release resolves the tag or event ref to one commit for all five toolchain
jobs. For tag pushes and manual runs without snapshot publication, it calls
[Full](../.github/workflows/ouro-nightly-full.yml) with that SHA. Assembly
requires Full to succeed with `complete=true`, the same `tested_sha` and a
SHA-256 digest of its coverage manifest.

For both scheduled and manually published snapshots, assembly checks the latest
[CI](../.github/workflows/ouro-pr.yml) push run on `main` for that exact SHA.
The run, its `Kernel` job and the step that verifies all selected jobs must
have succeeded on the same attempt. Missing or incomplete evidence blocks
publication. The release manifest records the workflow, run, attempt and job.

Each toolchain job [verifies](../scripts/release_admission.py) its
compact-source bootstrap receipt and the
contents of both archives against its checkout, compiler and wrappers. From
the extracted ZIP prefix it reproduces the [historical lower bridge](build.md#pinned-recovery-inputs)
from the included sources. It checks valid and invalid inputs with the packaged
compiler. The first CLI invocation builds the collector from a cold installation.
A second check imports a module with a type error and must fail. The job checks
for a redundant bootstrap, emits C, links against the packaged runtime and checks
the executable's output. Its `platform-admission.json` records the source SHA,
bootstrap key, compiler digest and both archive digests.

For the quarterly recovery check, start in a fresh source export without
Git history or build caches. [Regenerate the lower bridge and verify the
retained bridge2 inputs](build.md#pinned-recovery-inputs). Record both archive
and manifest digests with the release evidence. If the original bridge2 input
kit is unavailable, record its missing input digest and the incomplete result.

Assembly checks all five platform reports and rehashes the ten archives.
It writes `ouro-<version>-release-manifest.json` with the CI or Full result in
`validation` and platform results in `toolchains`. The packer's
`--verify-dir --checksums-only` step checks the archive inventory and writes
a **new** `SHA256SUMS`. Never use it to verify a downloaded checksum file.

### Attestation and publication

For version-tag pushes and snapshot publication on `main`, the attestation
job verifies the digest of the assembled `SHA256SUMS`. It submits the names
and SHA-256 digests of the ten toolchain archives to GitHub in one signed
SLSA build provenance statement. This job alone can request an OIDC token and
write attestations. `Publish` requires GitHub to return an attestation ID.
It checks the downloaded `SHA256SUMS` against the assembly digest, then rehashes
each listed file before creating a draft or snapshot. Only `Publish` can write
repository contents.

### Version tags

Push an annotated `v<version>` tag after the candidate checks and package
review. A push matching `v*.*.*` starts the workflow. Before creating the
draft, `Publish` checks that the remote tag still points to the validated
commit. GitHub generates notes from merged pull requests using the
[release categories](../.github/release.yml). The comparison starts at
the highest reachable `vX.Y.Z` tag other than the current tag. Snapshot
and weekly tags are excluded. Without a previous version tag, GitHub
chooses the comparison automatically.

A maintainer reviews the draft's notes, checksums, validation reports,
security status, and generated-artifact hashes before publication.

### Snapshots and manual runs

The daily schedule at 08:17 UTC builds a snapshot every third UTC day
counted from 1970-01-01. [CI health](ci.md#hosted-workflows) monitors Full independently.
Manual dispatch ignores this cadence. The default `package_only=true` prevents
publication. To publish a snapshot manually, select `main`, set
`snapshot=true` and clear `package_only`. Wait for push CI on that commit
to pass before dispatching. Use Full for diagnostic profiles.

On `main`, publication compares the candidate with the most recently created
`snapshot-*` or `weekly-*` release among the 200 releases requested by the
workflow. If none is found, it looks for commits in the last three days.
An existing release for the day or an interval without new commits can skip
publication after attestation. A tag pointing to a different commit fails
the job.

The `snapshot-YYYYMMDD` tag points to the validated commit. The release
keeps the project version, uses the title `Snapshot YYYY-MM-DD` and leaves
the latest release unchanged. Its notes link to the comparison or, for the
first snapshot, the commit history.

Check a UTC date without building or publishing.

```sh
python3 scripts/release_package.py --snapshot-due --date 2026-09-25
```

This prints `true`. The next two dates print `false`.

Describe user-visible changes in pull requests and keep canonical
documentation and migration guidance current. Git history and GitHub releases
carry the change history.

## Verify a downloaded archive

For an attested version or snapshot, use GitHub CLI with network access
to fetch the attestation. In a POSIX-compatible shell, change to the
download directory and replace the example filename with the archive for
your version and platform. Stop before extraction if verification fails.

```sh
gh attestation verify ouro-0.1.0-linux.tar.zst --repo eluvane/ouro \
  --signer-workflow eluvane/ouro/.github/workflows/ouro-release.yml
```

To require a particular source commit, add `--source-digest` with its full
commit SHA. To check the triggering ref, add `--source-ref refs/tags/v<version>`
for a version tag or `--source-ref refs/heads/main` for a snapshot.
See the [GitHub CLI verification options](https://cli.github.com/manual/gh_attestation_verify).

The attestation covers each archive, including the compiler and wrapper.
The manifest and checksum file are outside the set of attested subjects.
For a complete downloaded bundle, run the same checksum comparison as
`Publish` in the directory containing all listed files, using GNU Coreutils.

```sh
sha256sum --strict --check SHA256SUMS
```

For local builds, package-only runs and older releases, a checksum match
establishes agreement with the supplied list. It cannot identify who
produced the archive.

A reproducible host package establishes a reviewable byte baseline for that
runner. It does not prove type-system soundness, compiler correctness, runtime
safety, or the truth of generated program intent.
