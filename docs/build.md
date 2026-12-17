# Build and bootstrap

To build the compiler for the first time, follow
[Getting started](getting_started.md#build-the-bootstrap-toolchain).
The [Python driver](../scripts/ouro_build.py) builds it from the pinned C
seed and Ouro sources. The checker runs as an Ouro program. Bootstrap
requires a host C compiler. Active builds and validation run without
OCaml, opam or Dune.

| Task | Where to start |
| --- | --- |
| Select outputs or limit workers | [Entry points](#entry-points), [configuration](#configuration) and [memory limits](#bootstrap-workers-and-memory) |
| Trace compiler generation | [Five stages](#five-bootstrap-stages) and [pinned recovery inputs](#pinned-recovery-inputs) |
| Diagnose an unexpected rebuild | [Bootstrap reports](#bootstrap-reports) and [cache keys](#cache-model) |
| Compare compiler stages | [Stage loop and artifact checks](#generated-artifacts-and-stage-loop) |
| Update generated documentation | [API regeneration](#regenerate-the-api-reference) |
| Compare workloads | [Memory reports](#memory-reports) and [benchmarks](#benchmarks) |

## Entry points

Run these commands from the repository root with the
[source-build prerequisites](getting_started.md#requirements).
`sh scripts/bootstrap.sh` forwards its arguments to the same `build` command.

```sh
python3 scripts/ouro_build.py build
python3 scripts/ouro_build.py cache status
python3 scripts/ouro_build.py config show
```

The output directories have independent settings. Relative paths start at
the repository root. Changing `--build-dir` alone leaves the compiler output
path unchanged.

| Default directory | Command option | Environment variable | Contents |
| --- | --- | --- | --- |
| `_build/` | `--build-dir` | `OURO_BUILD_DIR` | Bootstrap evidence, local historical compiler cache and stage-loop results |
| `_build/c/` | `--c-build-dir` | `OURO_C_BUILD_DIR` | Installed `ouro1` compiler and `ouro1.bootstrap.json` receipt |
| `_cache/ouro/` | `--cache-dir` | `OURO_CACHE_DIR` | Shared build cache, including native tools and frontend generation |

Keep `_build/` and `_cache/` local. Do not commit them.

Before cleaning, run `config show` with the same path and configuration
overrides. Use a shared cache directory that neither contains nor sits
inside either build output directory. Keep files you need outside all
cleanup targets.

| Command after `python3 scripts/ouro_build.py` | Effect |
| --- | --- |
| `rebuild` | Removes the C output directory before building. With caching enabled, the historical stages can still be reused. |
| `clean` | Removes the build directory, including bootstrap evidence and the local historical cache. This also removes the C output directory if it is inside the build directory, as it is by default. |
| `cache clean` | Removes the shared cache directory. The installed compiler and local historical cache remain in their output directories. |

To run all five bootstrap stages without a cleanup step, use
`python3 scripts/ouro_build.py build --no-cache`. A successful build
replaces the installed compiler and its receipt.

For language and tooling commands, use [`scripts/ouro1.sh` or `scripts/coil.sh`](tooling.md).

### Host paths and stack limits

On Windows, the C bootstrap and C-hosted tools read arguments from the wide
command line and convert them to UTF-8. Bootstrap file opens, checked file reads,
and file/directory probes convert UTF-8 paths to Windows wide paths, including
Unicode source filenames and imports. Invalid encoding is rejected. Checked
path inputs also reject embedded NUL bytes. The compatibility wrapper forwards
each collected path as one literal argument, preserving spaces and wildcard
characters. POSIX retains byte paths and argv.

Reproducible Windows C-host builds use a zero PE link timestamp by default.
An explicit `SOURCE_DATE_EPOCH` supplies the timestamp to MinGW. The link
receipt records that setting so changing or removing it triggers a relink.

macOS host executables reserve a 256 MiB main-thread stack at link time through
Mach-O's `-stack_size`, including historical bootstrap producers. This reserve
does not depend on changing the stack of the host Python interpreter.
Reproducible Darwin builds link in a private directory using the final
executable basename. The macOS linker includes that name in its ad hoc signature.
The link receipt records the basename before the driver installs the executable.
The C IO host enables Darwin's extended declarations so no-follow file writes
retain `O_NOFOLLOW` under the POSIX feature flags. Clang allows bracket nesting
up to 1024 for generated constructor expressions. The selected flag is part
of the object-cache command key.

The frontend regenerator, bounded analyzer, and fix-check observer try to
raise the POSIX soft stack limit to 128 MiB, up to the inherited hard limit.
Standalone C IO programs make the same adjustment at startup because ELF
provides no link-time stack reserve. They keep a larger or unlimited soft
limit and continue with the inherited limit if the operating system rejects
the adjustment. Address-space and memory-budget limits still apply.

## Browser build inventory

Keep the library build's `manifest.json` and the extension package's `build.json`
when using the extension packager. Record the Ouro checkout, build arguments,
and prepared tool installations with the receipts. [Browser build](tooling.md#browser-library-build) ·
[Extension packaging](tooling.md#package-a-browser-extension)

| Receipt field | Inventory use |
| --- | --- |
| `source` and `sourceUnits` | Project-relative entry and checked Ouro import closure, with SHA-256 per file. Include both project and toolchain source units. |
| `buildInputs` | SHA-256 of the local Python build scripts, selected browser loader, byte bridge template when used, and the exact input to `--abi` under the portable name `requested-abi.json`. |
| `notices` | Presence and SHA-256 of the checkout's `LICENSE` and the selected SDK's `LICENSE`, `AUTHORS`, and `system/lib/libc/musl/COPYRIGHT`. |
| `packageLock` | For `--locked`, the version 2 `Ouro.lock` digest and verified tree digests for imported packages. `components` records their locked versions and hashes of recognized LICENSE, COPYING and NOTICE files, including files in subdirectories. Retain the lock and installed trees with their full notices. [Lockfile and verification](pkg.md#lockfile-and-verification) |
| `checkedC` | Generated C digest, checker fuel and emission options passed to the prepared compiler. For browser libraries, the requested entry count matches the public ABI. |
| `cInputs.files` and `cInputs.translationUnits` | SHA-256 by logical C source or header path, and the dependency list for each compiled unit. The compiled units include generated checked C and the entry bridge, the Ouro runtime, and selected SDK sources. |
| `cInputs.clangArgs` and `cInputs.lldArgs` | Ordered compile arguments for each translation unit and ordered link arguments. Paths use the same logical roots as the dependency list. |
| `toolchain` | Ouro compiler SHA-256, LLVM version and Clang and LLD hashes, Binaryen and Node.js versions and hashes, and the Emscripten version, revision, and compiled source hashes. |
| `artifacts` | SHA-256 for the library's Wasm, ABI schema, and loader. The Wasm links the selected C objects. The schema and loader stay separate files. |
| Extension `build.json` | `sha256` lists the packaged payload, including its own WebExtensions `manifest.json` and probe assets. With `--compiler-receipt`, `compilerReceiptSha256` binds the package to the library build receipt. |
| Application `build.json` | `ouro.browser-extension-app.v1` records the target browser, library profile, compiler receipt digest and hashes of the shipped manifest, application files, runtime modules and Wasm. [Application packaging](tooling.md#package-a-browser-extension) |

Resolve `runtime/` C inputs under the checkout's `runtime/` directory,
`emscripten/` under the supplied SDK root, and `clang-resource/` under the
directory reported by `clang --print-resource-dir` from the selected
toolchain. The `generated/` entries refer to staging files. Rebuilding from
the recorded inputs recreates them. The following command extracts the
inventory as JSON from a current receipt.

```sh
python3 - _build/browser-bool/manifest.json <<'PY'
import json
import sys

with open(sys.argv[1], encoding="utf-8") as stream:
    receipt = json.load(stream)
if receipt["kind"] != "ouro.browser-library.v1":
    raise SystemExit("expected an Ouro browser library receipt")
fields = ("target", "source", "sourceUnits", "buildInputs", "notices", "checkedC", "cInputs", "toolchain", "artifacts")
inventory = {field: receipt[field] for field in fields}
if "packageLock" in receipt:
    inventory["packageLock"] = receipt["packageLock"]
print(json.dumps(inventory, indent=2, sort_keys=True))
PY
```

The `ouro/` notice path is relative to the checkout. The `emscripten/` paths
are relative to the selected SDK. Each entry has a `status` of `present` or
`missing`. A present entry includes the file's SHA-256 digest. A local build
can proceed with missing notices. Notice files are limited to 64 KiB. The
builder rechecks presence and content before publishing.

For the license inventory, associate these files with the notices from the
exact checkout, vendor trees, and tool installations. Inline code and macros
from headers can contribute to the linked Wasm.

| Component | Notice to record |
| --- | --- |
| Ouro runtime and browser adapters | The [repository license](../LICENSE) identifies `LicenseRef-MoL-1.0`. Use the project and vendored-package notices for their respective source units. |
| Emscripten sources and sysroot headers | The SDK's `LICENSE` includes MIT and University of Illinois/NCSA texts. Retain it and `AUTHORS` with the per-file notices. The notice in `system/lib/dlmalloc.c` cites CC0 1.0 for Doug Lea's original allocator. Record the notice for that implementation alongside the notices for Emscripten's changes. |
| musl sources and headers in the SDK | Read `system/lib/libc/musl/COPYRIGHT` for MIT and component notices. The C inventory records both compiled musl units and the sysroot headers used by Clang. Match installed headers to their source in the pinned SDK. |
| Clang resource headers | Read the notices in the recorded headers. For example, the installed `stdint.h` carries `Apache-2.0 WITH LLVM-exception`. |
| Host tools | Keep the notices from the selected compiler, LLVM, Binaryen, Python, and Node.js installations with the build records. These tools stay on the build host when packaging the extension. |

The builder reads local sources and invokes the prepared tools. It makes no
network requests and executes no package-controlled build hooks. Build in a
fresh output directory with the same inputs to compare the unsigned Wasm,
ABI, loader, and receipts. Record the Python interpreter and host libraries
separately when comparing build environments.

The [extension SBOM command](tooling.md#package-a-browser-extension)
produces a [CycloneDX 1.6](https://cyclonedx.org/docs/1.6/json/) inventory
for the application directory. It checks each file, including the shipped
`build.json`, and identifies locked libraries by the tree digests in the compiler
receipt. Older receipts can lack library versions and notice hashes.
The formulation lists the checked Ouro source and its imports alongside
the recorded C sources and headers. Each entry carries its build-input hash.
The shipped files have their own entries. Link-time section removal can
discard code from the compiler inputs.
Compare the receipts to trusted release records and review license terms for
the complete distribution. A hash identifies the notice text that was read.

## Native transition baseline

The 2026-09-06 baseline identifies its source snapshot as recovery revision
`8ee4a175828f7eb803ca71f19bbd4c24de9b91b1`. Reproduction requires that
snapshot, including its checker tools and build flags. If Git cannot resolve
the revision, obtain the archived source before running the commands in
this section. The current tree lacks the Dune and kernel differential
scripts used below.

The native release seed is a separate artifact. The baseline records these
C bootstrap input digests from `docs/generated_artifact_hashes.sha256`.

| Bootstrap input | SHA-256 |
| --- | --- |
| `compiler/stage0/driver_u.c` | `200d75373e0b833dfdc22d3d73090e3cb32c897921a40486a55f4b157001a854` |
| `compiler/stage0/backend_u.c` | `c9a6c4b639ba6c5af7b2e611f1a50a2eb08d6b3753e864acc766c32e284169cf` |

The observed host was Windows 11 Pro 10.0.26200, x86-64, with an Intel
Core i5-14600KF (14 cores, 20 logical processors) and 34,187,538,432 bytes of
reported physical memory. Tools were Python 3.11.14, MinGW GCC 13.2.0,
opam 2.5.2, Dune 3.24.0, and OCaml 5.3.0. OCaml was selected through opam;
shell and differential commands used Git Bash's executable search path.
For the shell invocations, `PYTHON` selected that Python 3.11.14 executable.
Compilation used two workers and frontend generation one worker.

The cold C bootstrap used fresh output directories and disabled caches.

```sh
python scripts/ouro_build.py build --c-only --jobs 2 --no-cache \
  --c-build-dir _build/native-transition/baseline/c \
  --cache-dir _build/native-transition/baseline/cache \
  --build-dir _build/native-transition/baseline/build
```

The warm comparison enables caching and reuses the same directories:

```sh
OURO_JOBS=2 OURO_FRONTEND_JOBS=1 \
sh scripts/bootstrap.sh --jobs 2 \
  --c-build-dir _build/native-transition/baseline/c \
  --cache-dir _build/native-transition/baseline/cache \
  --build-dir _build/native-transition/baseline/build
```

The cold and warm samples each ran once. Their elapsed values are from the
driver's `BUILD: OK` log, not end-to-end process wall time:

| Observation | Result |
| --- | --- |
| Cold C bootstrap | Exit 0; 36 compiled objects, one link; reported elapsed time 16.944 seconds. |
| Warm C bootstrap | Exit 0; no compiled objects or links; reported elapsed time 0.413 seconds. |
| `sh ./scripts/dune.sh runtest` | Exit 0. |
| Kernel differential command below | PASS; 26 fixtures, 67 compared declarations, zero abstentions and issues. |
| Stage-loop command below, without promotion | Exit 0; PASS; stage1 and stage2 emit identical frontend and backend C artifacts. |
| Frozen compiler-source check | 51 roots: 36 accepted (exit 0), 15 rejected (exit 1). |
| Frozen surface regression check | 32 cases: 23 expected outcomes; nine invalid inputs incorrectly accepted. |

The source and surface counts above describe the recovery snapshot.
Each of its 51 top-level `compiler/*.ouro` roots received one `check`
invocation with fuel `16000`, its ordered `--unit` import closure, and a
3 GiB process-tree limit. Every process completed with status `ok`.
The 15 rejections were checker verdicts. The
frozen revision therefore does not pass checking of its entire compiler source.
The nine incorrect acceptances covered self-reference, effect declarations,
and direct or transitive imports with invalid bodies, assumptions, or positivity.
The local evidence is in `baseline/compiler-sources/report.json` and
`baseline/surface-regressions/report.json` under `_build/native-transition/`.

```sh
sh ./scripts/dune.sh runtest
python ./scripts/kernel_differential_gate.py \
  --work _build/native-transition/baseline/kernel-differential \
  --report _build/native-transition/baseline/kernel-differential.json
```

For the historical non-promoting
[stage-loop invocation](#generated-artifacts-and-stage-loop), set
`OURO_BUILD_DIR=_build/native-transition/baseline/build`,
`OURO_C_BUILD_DIR=_build/native-transition/baseline/c`,
`OURO_CACHE_DIR=_build/native-transition/baseline/cache`, `OURO_JOBS=2`, and
`OURO_FRONTEND_JOBS=1` in that archived checkout.

The stage-loop report is
`_build/native-transition/baseline/build/stage_loop/result.json`. The compared
frontend C output is 4,653,809 bytes with SHA-256
`c872566d86cd38496267eaf5fb961b31d525d698616a5318985a31a5a17b5e22`;
backend C output is 2,093,214 bytes with SHA-256
`aa61a7886c9c852bb2f809da6b3659a926f73d025de9e62332c12059395a0adf`.
This establishes a C-artifact fixpoint; native executable stage equality
requires separate evidence. No generated artifacts were promoted.

Small program and LSP measurements used the same frozen sources and runtime.
Each tool received one uncached build and three fresh process launches, with
one worker, affinity to one logical processor, and a 3 GiB process-tree limit.
The operating system's file cache was not cleared. Builds emitted C with the
frozen compiler at fuel `60000` and the ordered import closure from
`scripts/frontend_regen.py:collect_units`, ran
`scripts/pack_frontend.py --uniquify-only`, then linked the three runtime files
`ouro_rt.c`, `ouro_io.c`, and `ouro_prog_main.c`. GCC flags were `-O1 -std=c99
-D_POSIX_C_SOURCE=200809L -Werror=implicit-function-declaration`, with the runtime
include directory and `-Wl,--stack,134217728`.

These are end-to-end process-tree wall times, including the limit launcher's
startup. Peak RSS is the sum of sampled Windows working sets, requested every
10 ms; it excludes the Python limit launcher and includes compiler, linker,
shell, and checker children. Short peaks can escape sampling. The build column
covers emission, packing, and linking; it excludes building the bootstrap seed.

| Frozen entry | Generated C bytes | Build seconds / peak RSS MiB | Three-run range, seconds / peak RSS MiB | Result |
| --- | ---: | ---: | ---: | --- |
| `tools/collect.ouro` | 727,164 | 7.760 / 292.637 | 0.105–0.188 / 44.539 | 3/3 exact dependency lists |
| `tools/fmt.ouro` | 1,029,311 | 20.643 / 291.516 | 0.073–0.135 / 18.512 | 3/3 exact formatted outputs |
| `tools/lines.ouro` | 783,299 | 8.555 / 292.699 | 0.088–0.120 / 19.297 | 3/3 exact summaries |
| `tools/lsp.ouro` | 1,138,113 | 11.913 / 293.504 | 1.927–2.064 / 75.477 | 3/3 complete sessions |

The collector input was
[`samples/examples/workflow_json_table_transform.ouro`](../samples/examples/workflow_json_table_transform.ouro),
including its 25-unit closure. Formatter input and golden output came from
[`text_contracts.py`](../scripts/ourosmith/surface/text_contracts.py), case
`fmt-layout`, seed `0`. The lines command was `--summary --contains Ouro
README.md docs/tooling.md` against the frozen files: two files, 468 lines,
18,710 bytes, and 14 matching lines.

LSP used the seed-0 document recipe in
[`native_inputs.py`](../scripts/ourosmith/native_inputs.py) and the framed stdio
protocol in [`lsp_suite.sh`](../scripts/lsp_suite.sh). Each session initialized,
opened a valid buffer, changed it to an unknown-name error, restored it, closed
it, and shut down. Assertions required the full-sync capability, four ordered
diagnostic notifications (empty, `CHECK_FAIL`, empty, empty), matching URI,
shutdown response, empty stderr, exit 0, and scratch-file removal.

Checking used the frozen `scripts/ouro1.sh`, collector, and compiler with fuel
`16000`. Git Bash must be able to create its process pipes: three preceding sandboxed
sessions could not launch the driver and emitted empty diagnostics for the
invalid buffer; those failed runs are excluded from the successful range.

The measurement driver and raw reports were local artifacts. The reports
recorded command arguments, input and output hashes, file sizes, per-run
results, timeouts, and job committed-memory peaks. Reproducing the published
measurements requires reconstructing the workload from the revision,
fixtures, and build and process settings above.

These bounded samples do not establish sustained memory behavior, an extended
editor session, or a native seed. The retained language/runtime scope is listed in
[Design](design.md#retained-slice-and-experimental-limits). Record further
performance evidence with exact hardware, input, cache mode, and repetitions;
build-driver elapsed time and end-to-end wall time are different measurements.
Local reports under `_build/` remain uncommitted outputs.

## Host-bound build boundary

The build and bootstrap path is still host-bound. `scripts/bootstrap.sh`,
`scripts/build_tool.sh`, `scripts/ouro1.sh`, and `scripts/stage_loop.sh` are not
removable until an Ouro-native replacement can build the required binaries,
preserve the trust boundary, and pass the same focused parity checks.
Windows producer links reserve a 2 GiB PE stack (`-Wl,--stack,2147483648`) so
the native-build import cone can be checked and emitted. Native PE images write
the same 2 GiB `SizeOfStackReserve`; the previous 1 MiB default overflows on
that cone. On POSIX, the [host stack adjustments](#host-paths-and-stack-limits) aim for
128 MiB while respecting the inherited limits.

Native-build output publication stages the image in a private file beside its
destination, reads it back, compares every byte, and performs a same-volume
rename with replacement. A refused replacement returns an error and preserves
the previous output. The publisher checks staging cleanup on recoverable
failures; fatal runtime errors or interruption can leave the staging file.
Readback requires a full image buffer. This path does not provide power-loss
durability, native cache transactions, or isolated-host bootstrap evidence.
See [the runtime contract](effects_design.md#runtime-surface) for rename errors.

The [host-bound inventory](native_repo_gates.md#compatibility-and-host-reference-boundaries)
records each Python and shell path's migration status, replacement, blocker,
and evidence. Build, cache, stage-loop, compiler-measurement, hosted-network,
memory-observer, and release paths remain host-bound until their exact
capabilities and trust evidence exist natively. Do not delete a build script
merely because a downstream native gate exists.

### Native transition dependency owners

The [native transition](design.md#native-toolchain-contract) replaces the
functions below before removing their implementations. Daily use, CI, and
bootstrap have different dependency graphs; a dependency optional for ordinary
checking may still be required by release validation.

| Current owner and callers | Role today | Replacement and removal condition |
| --- | --- | --- |
| Compiler checker and typed semantic suites | Program acceptance, retained laws, generated cases, scale and depth checks | OCaml/Dune/opam and independent Python Core replay are retired. Host supervision of these Ouro tests remains until the native control plane implements its required contracts. |
| `compiler/backend.ouro`, `compiler/print_c.ouro`, `compiler/stage0/`; build/tool/stage drivers invoke a C compiler | Program builds, compiler bootstrap, and CI | Direct native code generation and executable writing for the retained slice, plus reproducible native successor stages, before C emission and generated C seed are removed in P9. |
| Generated programs and the split frontend use [runtime](../runtime/) files `ouro_rt.c`, `ouro_rt.h`, `ouro_io.c`, `ouro_io.h`, `bootstrap.c` and `frontend_link.c` | Values, closures, primitive fast paths, allocation, process entry, IO, and frontend result lifetimes | Ouro runtime, working GC, platform/startup APIs, primitive implementations, and lifecycle tests before P5–P9 retirement. |
| `scripts/ouro_build.py`, frontend regeneration and packing, [stage loop driver](../scripts/stage_loop.py), [stage loop launcher](../scripts/stage_loop.sh) and build and CLI launchers | Daily build orchestration, cache handling, regeneration, bootstrap comparison | Native module/build driver and rebuild-and-compare command, with matching errors, determinism, and cache-independent behavior in P7–P9. C sharding need not survive when C output disappears. |
| Python/shell CI, quality, memory, and release scripts; native gate launchers still use host build machinery | Required repository and release validation | Implement the useful checks in Ouro, migrate every active caller, and preserve strict failures before P8–P9 removal. Existing native policy subsets do not establish full parity. |
| `ccache`; C build/cache driver | Optional compilation accelerator | Remove C-specific discovery, flags, and configuration after the native cache owns retained cache behavior and there are no C consumers. |
| WinHTTP from `std/http.ouro` | Experimental native Windows HTTP POST; the C host has no HTTP transport | Retained response/error behavior and isolated native execution evidence before P8 acceptance; `curl` and shell-body staging are no longer request owners. |
| Windows `Sleep` from `std/async.ouro` | Sequential native delays | Full `Nat` seconds are consumed as finite one-second OS waits; no host command is used. Native timing, sequencing and failure evidence remain required. |
| Git, CI runner, signing tools; Node for `site/` and editor extensions | Source/release environment and separate integrations | Remain external environment; they must not provide hidden compiler, runtime, or required native CLI/build semantics. |

## Configuration

Project defaults live in [Ouro.seal](../Ouro.seal) under the `build` and `cache`
blocks. See [Packages](pkg.md) for the seal syntax. The driver takes each
setting from the first source that supplies it, in this order.

```text
command line > environment > project configuration > built-in defaults
```

The build driver's seal parser accepts `project`, `build`, `cache`, `deps`,
`registry`, `trust`, and `programs` blocks. It rejects unknown blocks and
unrecognized keys in blocks with fixed fields. Remove the retired `build.dune`
and `cache.dune` keys from older projects. Trust-key migration and the meaning
of declared trust are covered by [TCB](tcb.md).

`config show` lists each setting's value and source, including the profile,
parallelism, C compiler, optimization, output paths, cache settings,
verbosity and reproducibility mode. Pass options after the subcommand.
For example, to preview a serial build and then run it, use the same
options for both commands.

```sh
python3 scripts/ouro_build.py config show --jobs 1
python3 scripts/ouro_build.py build --jobs 1
```

Plain `build` selects the C producer without looking for OCaml tools.
`--c-only`, `--frontend`, `--dune`, and the Dune cache flags are retired.

Compiler and native tool builds can use the same cache concurrently. For the
Ouro build cache, `cache.size` sets the LRU limit in MiB. Use an integer or a
nonnegative integer with the `mb` suffix. The seal value `"2048mb"` gives a
limit of 2 GiB. A zero or negative limit disables automatic LRU cleanup.
Cleanup runs when that cache has no active build. If permissions prevent
eviction of an entry, automatic cleanup reports it and tries other entries.
`cache clean` waits for active builds to finish before removing the cache.

### Bootstrap workers and memory

The worker count defaults to `auto`. Override it with `--jobs` or
`OURO_JOBS`. Hosted compiler builds resolve the available CPU and memory
budget before computing bootstrap keys.

The five stages run in order. Within each stage, C compilation and split
frontend generation can use multiple workers. The driver caps a request
such as `--jobs 19` at the smallest of the requested count, 20, the parent
slot limit, CPU count, process affinity and whole-CPU Linux cgroup quota.
Use `--jobs 1` for serial execution.

Bootstrap fixes the CPU request, then checks available memory before each
parallel step. On Linux it uses the smallest remaining allowance across
the process's cgroup and its ancestors. A hard budget below 3072 MiB fails
the bootstrap. Standalone scheduling reserves up to 1024 MiB of headroom.
A parent allocation already includes this reserve.

| Work | Memory reservation |
| --- | --- |
| Each additional C worker | 512 MiB |
| Each additional frontend worker | 1 GiB, with further throttling based on available memory |
| Concurrent source checks on Windows | Shared job budget |
| Each source check on POSIX | Full 3 GiB allowance |

### Source checks and emission order

Independent source checks run in parallel, with one CPU slot per check. P2
combines compiler and acceptance source checks in one group. The coordinator
writes results in source order and waits for the checks before starting emission.

P1 keeps the checked program for `tests/compiler_abi_tests.ouro` in memory.
With at least two source-check slots, or one slot and at least 6144 MiB,
it also retains `compiler/pipeline.ouro` for the `_pl` frontend unit. After each
`CHECK_OK`, `--emit-c-after-checks` waits for ASCII `1` on stdin. The
coordinator sends permission after every root is accepted.

With two slots, ordinary checks share the second slot before the pipeline check starts.
With one slot, the pipeline process waits while the remaining roots are checked.
The ABI process finishes emitting C before the pipeline resumes. Each process
reserves 3072 MiB. P2 checks the current memory allowance before reserving
both processes. With less than 6144 MiB or an unknown available budget, the
single-slot build emits `_pl` during frontend generation.

The ABI builder and frontend generator verify the C digest, producer, fuel,
and ordered source hashes before using either result. The frontend generator
applies the usual export checks and packs every unit for the P1/P2 comparison.

The native ABI build and successor generation can run concurrently when the
shared CPU and memory budget can fit both. ABI laws run after the checks
and the ABI build. If the frontend allocation has 1 GiB for another worker,
the P2 frontend queue can take one CPU slot after the ABI
laws pass. With two requested slots this requires at least 7168 MiB for the
two lanes. A running translation unit continues while the next unit starts.

Report rows and the first reported failure keep the serial order of checks,
ABI build and laws, frontend, backend, and link. Stage
barriers remain serial. Frontend tasks start with
the largest source closures; C compilation starts with the largest input files.
Generated frontend modules over 1 MiB compile as pieces of about 512 KiB; a
module with an unrecognized generated layout compiles whole and is listed in
the shard report's `frontend_split_fallbacks`.
Packing, linker inputs and report rows keep their original order.

### Process limits and timing fields

Every source check and serial command retains its 3 GiB memory limit and
900-second timeout. The P2 ABI check, wait, emission and native build share
one 900-second deadline from the start of the ABI check.

On Windows, each parallel step also has a shared process-tree commit limit of 3 GiB plus the
planning estimate for each additional worker. Nested jobs retain each source
check's limit inside that shared budget. Concurrent emission and ABI build
share the phase allocation.

The report records the requested worker count in `requested_workers` and the
initial selection in `workers`. The `parallel_memory_mib` field starts with
the initial allowance. P2 raises it to at least 6144 MiB when one slot
retains the checked pipeline.
Command rows record `workers`, `memory_mib`, `started_s` and `finished_s`, with
`shared_memory_mib` for parallel source checks. A frontend command with
`wait_for_abi_slot` starts with its recorded worker count. Its phase records
`frontend_slot_released_s` when the coordinator grants one more slot.
When one slot serves two live checks, the phase records their combined
reservation in `source_check_memory_mib`. The pipeline command records the
interval when it released the CPU slot in `worker_wait_started_s` and
`worker_wait_finished_s`.
The [bootstrap report](#bootstrap-reports) includes elapsed time, peak
concurrent commands and peak allocated worker slots.

POSIX retains the inherited 3 GiB address-space limit per process except on
Darwin, which rejects finite `RLIMIT_AS`; it has no shared Windows Job budget.
On Linux, parallel bootstrap reserves 8 MiB per Python worker thread stack.
The launcher still provides the native stack allowance to compiler subprocesses.
Standalone tool and stage-loop builds retain their configured worker counts.

## C bootstrap

Use `OURO_C_BUILD_DIR` for the compiler output directory. `scripts/ouro1.sh`
accepts `OURO1_COMPILER` to select an existing compiler. For a native build
through `scripts/build_tool.sh`, set `OURO_BUILD_TOOL_COMPILER` to the selected
compiler's executable path. A missing explicit compiler fails the build. The
bootstrap driver builds its producer chain from the pinned inputs described below.
The unreferenced `OURO1_OUT_DIR` and `OURO1_OUT` aliases
are retired. `ouro_build.ensure_fe_link` owns frontend-linker emission;
the standalone `gen_fe_link.py` copy is retired.

The C path compiles each source to an object and links the resulting objects.

```text
.c -> .o + dependency file + command hash -> executable
```

Object identity includes the source, dependencies, compiler identity, flags,
profile, and reproducibility mode. Missing or malformed dependency metadata
forces recompilation.

C build callers may append flags for an exact source label. Unknown labels fail
before compiler invocation. These flags remain in the object's command and
content key; the source report links to that command stamp. The frontend host
suite applies its required module-scope selftest define only to that main, so
the six targets can reuse unchanged common objects within their fresh build.

### Five bootstrap stages

Use the [source-build prerequisites](getting_started.md#requirements) with
`scripts/bootstrap.sh` or `ouro_build.py build`. The source tree includes the
bootstrap inputs, so the build can run offline without Git history or an
installed Ouro compiler. A cold build runs five stages. P1 and P2 here
identify successive C-hosted compilers. The [roadmap](roadmap.md#transition-stages)
uses the same labels for separate project milestones.

1. The host C compiler builds **C0** from the [committed stage0 C files](../compiler/stage0/README.md)
   and their matching pinned runtime.
2. C0 builds the first historical Ouro **bridge** with its matching runtime
   from `compiler/bootstrap/c-bootstrap-v1.tar.gz`.
3. The first bridge checks all 15 roots from `bridge2-v1.tar.gz` and reports
   results in the recorded root order. After those checks pass, it builds
   **bridge2**, which supports private declarations and their module scopes.
4. The driver takes a private snapshot of the current compiler, stdlib, tool
   inputs and runtime without source transformations. The second bridge
   strictly checks all 15 current compiler roots and their ordered import
   closures before building **P1**.
5. P1 repeats those checks and checks `std/prelude.ouro`, `std/data.ouro`,
   `tools/collect.ouro`, and `tests/compiler_abi_tests.ouro` with their closures.
   The driver builds and runs the ABI laws and uses P1 to emit **P2** from
   the same snapshot. P2 runs only after those checks and laws pass.
   Full frontend and backend C must match between P1 and P2. P2 must
   also pass the positive and exact negative String-index checks before it is
   published as the current compiler.

The release workflow explicitly passes `--compact-sources` to emit P2 from a
separately checked compact copy while retaining P1's original inputs.
Selecting `--profile release` alone keeps the original sources. See
[Canonical source](canonical_source.md#materialization) for the transformation,
equality checks and evidence.

The String-index probes use the frozen, ordered import closure of
`std/data.ouro`, including its transitive dependencies. They do not maintain a
second handwritten stdlib unit list; missing units remain bootstrap failures.

### Pinned recovery inputs

The [bootstrap input manifest](../compiler/bootstrap/c-bootstrap-v1.json) lists
58 historical Ouro sources and two five-file runtime sets. It pins the
size and SHA-256 of all 68 files, the archive and the committed stage0 pair.
The C0 runtime matches that seed.

The manifest's `syntax_refresh` records the reviewed parser backport that lets the
bridge read current [ergonomic syntax](language/ergonomic_syntax.md), with its
patch and member hashes. Its `lowering_refresh` records the composed
Nat/ascription lowerer update with the exact source slices,
original-to-Nat-to-ascription patches, and member hashes.

The historical checker, runtime, and stage0 pair retain their previous bytes.
The lineage also records earlier seed and compatibility changes. These pinned
inputs stay separate from the current source snapshot and its acceptance checks
until the native bootstrap can replace this C-hosted chain.

The lowerer refresh copies six slices of the pinned Ouro sources verbatim
into `bridge/compiler/lower.ouro`. They implement compact Nat helpers,
literal dispatch and the checked expression-ascription obligation. The other
67 members, historical checker, runtime, stage0 pair and import graph remain
pinned. To check the installed bundles in a current checkout, use the
`bootstrap_inputs.py` verification commands below.

The [historical source archive](../compiler/bootstrap/lower-sources-v1.tar.gz)
contains the six complete LF source files used for the composed refresh.
The [generator](../scripts/refresh_lower_bridge.py) checks the archive SHA-256
and each original Git blob ID before regenerating the installed bridge.
Run the following checks offline from a source export or checkout.

```sh
python3 -B scripts/refresh_lower_bridge.py
python3 -B scripts/refresh_lower_bridge_test.py
```

To inspect the files, run
`python3 -m tarfile -l compiler/bootstrap/lower-sources-v1.tar.gz`.
To reproduce the archive independently, place the six files from
`SOURCE_BLOBS` at their original paths under `SOURCE_ROOT`, then run
`python3 -B scripts/refresh_lower_bridge.py --source-root "$SOURCE_ROOT" --pack-sources lower-sources-v1.tar.gz`.
The original independent Nat and ascription generators use their own
historical source and predecessor checks.

For an approved artifact update, `--write` installs the candidate archive and
manifest under `compiler/bootstrap/`. The generator rejects a changed source
owner or historical package. Running it again against the exact installed
output preserves the archive and manifest bytes.

```sh
python3 -B scripts/refresh_lower_bridge.py --write
```

Verify the installed package with the inventory and repack commands below.
Before publishing a current compiler from these inputs, obtain a fresh full
P1/P2 C comparison, passing ABI laws, and positive and negative behavior
checks. Those checks establish the bootstrap evidence beyond the source-copy
tests.

The [second bridge manifest](../compiler/bootstrap/bridge2-v1.json) pins a
separate source archive and binds it to the same C0 inputs. It records the hashes
of the checked source snapshot, bootstrap report, and compiler used to prepare
the archive. The build compiles this archive from source and retains the second
bridge checks and producer hashes in its bootstrap report. Both archives and
their manifests enter the compiler and historical cache keys.

To recover the origin of the installed second bridge, set `BOOTSTRAP_WORK`
to the directory from the original four-stage build (`c0`, `bridge`, `p1`, `p2`).
Its complete build records and producer images are external prerequisites.
The generator requires the original source form and verifies the recorded
source and binary hashes and the complete P1/P2 C comparison. It rejects a
current five-stage report because that build already depends on bridge2.

```sh
python3 -B scripts/refresh_bridge2.py --bootstrap-work "$BOOTSTRAP_WORK" --export-provenance bridge2-origin
python3 -B scripts/refresh_bridge2.py --verify-provenance bridge2-origin
```

Export requires a new destination. It copies the original snapshot and
report, four compiler images, both P1/P2 C pairs, selected source files,
and the predecessor archive, manifest and seed. It regenerates the bridge
from those copies before publishing the directory. Retain the verified
directory alongside the release evidence. To check a retained copy in an
empty workspace, use the verification command from a fresh source export.

An approved first install needs `--write` and `--export-provenance DIR`.
An existing archive and manifest must match the generated bytes.
Pass `--bridge2` before the
`bootstrap_inputs.py` subcommand to verify, unpack, or reproduce that bundle.

### Verify and reproduce the archives

The consumer validates the entire archive inventory before extraction. It
rejects links, traversal, duplicate, extra, or missing members and size/hash
mismatches, and extracts only into a new private directory. Verify both
archives and the committed stage0 pair without extracting any files.

```sh
python3 scripts/bootstrap_inputs.py verify
python3 scripts/bootstrap_inputs.py --bridge2 verify
```

To inspect the first archive's lineage and reproduce it, use new output paths.

```sh
python3 scripts/bootstrap_inputs.py lineage
mkdir -p _build
python3 scripts/bootstrap_inputs.py unpack --out _build/bootstrap-inputs-v1
python3 scripts/bootstrap_inputs.py repack --source _build/bootstrap-inputs-v1 \
  --out _build/c-bootstrap-v1.reproduced.tar.gz
```

### Bootstrap reports

Each fresh build creates a work directory under `_build/bootstrap/` by
default. The `work` field in the installed `ouro1.bootstrap.json` receipt
points to the directory for that compiler. If a check or code generation
fails, `build` preserves the previously installed compiler and its receipt.
Look in the failed attempt's directory for diagnostics. `rebuild` removes
the C output directory first. Both commands leave committed stage0 intact.

| File in the work directory | What to inspect |
| --- | --- |
| `inputs.json` | Frozen inputs, ordered source dependencies, build configuration and worker request |
| `report.json` | Stage commands, timing, hashes, failures and the complete generated C comparison when reached |
| `out/p1/` and `out/p2/` | The two stages' `driver_u.c` and `backend_u.c` files used for comparison |

Record cache decisions and timings for a build with `--bootstrap-report`.

```sh
python3 scripts/ouro_build.py build --bootstrap-report _build/bootstrap/build-timing.json
```

The report records the outer cache lookup separately from the verified
current compiler and historical stages. It includes the source and reason
for reuse or rebuilding, verification time, observed stage spans and
historical packet bytes restored or saved. A verified current compiler hit
has a zero current-stage span. An unobserved span is `null`.
The bootstrap receipts and stage reports carry the acceptance evidence.
See [CI timing reports](ci.md#performance-evidence) to inspect a saved run.

### Compiler input checks

The `--module` suffix supplies C symbol metadata. The public compiler
accepts only an empty suffix or one matching `_[A-Za-z0-9_]+`.
Lexing also keeps genuine EOF, malformed input, and exhausted fuel as distinct
results. Malformed and over-budget source therefore fail before parsing or core
artifact emission instead of being accepted as a valid prefix.

## Frontend regeneration

**Always set an output path for a local experiment.** Without `--out` or
`FRONTEND_OUT`, both `scripts/emit_frontend.sh` and its Python driver
`scripts/frontend_regen.py` target the committed `compiler/stage0/driver_u.c`.
After a default build, use a new work directory and output file under
`_build/` to inspect a fresh frontend without changing the seed.

```sh
sh scripts/emit_frontend.sh --ouro1 _build/c/ouro1 --no-cache \
  --work _build/frontend-inspect --out _build/frontend-inspect/driver_u.c
```

The work directory's `frontend-regeneration.json` records cache decisions,
timings and output hashes. Even with `--no-cache`, a matching work manifest
and output can produce a `manifest-hit`. Choose a new directory for each
fresh run. For a comparison with the installed compiler's generated C, use
the [drift check](#check-for-generated-artifact-drift).

Cache keys cover the seed compiler, source and import contents, generator
and helper versions, fuel and packing inputs. Each cached translation unit
and packed frontend needs a receipt with a matching input key and output
hash. Missing, malformed or stale receipts cause a cache miss. A cached unit
must retain its export table. The driver leaves unchanged output in place.

The split frontend includes the declaration checker. Changes to its semantics
require a stage-loop fixpoint before promotion. The generated C cannot serve
as a canonical typed AST or establish declaration acceptance.

## Cache model

### Compiler and build caches

The driver and build tools can reuse the following outputs.

- completed current compiler builds, their bootstrap evidence, and the
  historical C0, bridge, and bridge2 stages
- C objects and links
- native tools built by `scripts/build_tool.sh`, including the shared native
  test-suite runner and common runtime C objects
- self-hosted module work
- frontend regeneration units and packs
- generated-C shards
- stage-loop objects and links

Treat cached data as untrusted. Reuse requires matching input and output
identities. Keep caches content-addressed, deterministic, interruption-safe
and observable through reports. Reject malformed metadata. Compiler checking,
artifact drift checks and parity with cache-disabled runs remain required.

For ordinary local builds with caching enabled, the driver checks the
installed compiler first. The historical stages have their own cache
under the build directory, `_build/bootstrap-historical/` by default.
`cache status` measures the configured shared cache directory. With default
paths, it excludes the installed compiler and historical stages.

Compiler reuse requires identical current source, runtime, helper, bootstrap
bundle, stage0, C compiler, flags, platform, and include/library environment
identities. The installed binary, completion report, input manifest, and both
complete C comparisons must still match their hashes. On a miss, the driver
can reuse verified C0, bridge, and bridge2 outputs built from the same pinned
historical inputs, build helpers, and host toolchain. A change confined to
current Ouro sources or runtime can reuse these stages. P1 and P2 still run
in a fresh snapshot, including both strict checks of the compiler roots,
the ABI laws, the full generated C comparison, and the positive and negative
behavior checks. `--no-cache` builds all five stages.

### Compiler artifacts in CI

Hosted jobs can share a compiler build through a workflow artifact on the
same platform. See [CI caches](ci.md#caches) for the platform and provenance
requirements.
`scripts/ci_gate.py --compiler-artifact export` packages the installed binary,
its receipt, input manifest, completion report, and both complete generated C
comparisons. Consumers import the producer's archive with
`--compiler-artifact import --compiler-sha256 HASH`; they require its exact
SHA-256, file inventory, current source and host identity, and the existing
bootstrap verifier. Missing or changed evidence fails the job. This transport
retains the current C-hosted bootstrap contract. Program acceptance stays
with the checker.

### Native tool reuse

`scripts/native_tool_build.py` keys a native tool by its transitive source
contents, seed compiler and C compiler hashes, runtime sources/headers, build
helpers, fuel, flags, platform, and compiler include/library environment. It
checks a completion record and the binary hash before reuse, including reuse
at another output path. Changed content invalidates the build-tool key even
when the timestamp is preserved. Touching a file leaves its content key intact.

The hosted dispatcher verifies installed native tool receipts before use and
rebuilds stale tools. After full verification it can store a local `.launch`
digest beside the executable. A warm launch checks the bytes of all recorded
sources, the runtime headers, tool and companion images, receipts, build
settings and compilers. A missing digest or unsupported C compiler selection
returns to the full receipt check.

Successful C emission has a separate receipt that also binds the ordered unit
closure, build configuration, and emission modes. A later C compilation or link
failure can retain that emission. Reuse rechecks its complete hash and installed
host hooks before building shards, objects, and the final binary. This receipt
does not replace the completed tool receipt; `--check` still rejects an
unfinished build.

The build report records this decision as `emission_cache`.
The lint suite always invokes this receipt check before running its binary,
including when only a build helper or a transitive import has changed.
The builder also prepares every required companion beside the parent tool.
Lint requires the style and Shed workers, including Shed's structural worker;
their transitive sources and individual binary receipts must all remain current.
The lint launcher keeps successful preparation output in its build log, preserving
the empty stdout/stderr contract for a clean invocation; build failures print that log.

Each installed tool has a `.sources` manifest and a `.build.json` receipt with
its cache decision, input hashes, and elapsed time. `--batch-report PATH` writes
JSON to a new path or replaces a previous preparation report, and rejects the
`.ouro` suffix on the requested or resolved path. `OURO_CACHE=0` or the
driver's `--no-cache` forces fresh emission, compilation, and linking.

Native tool builds take the C worker count from `--jobs` or the resolved configuration.
The local scheduler bounds this count by the CPU and memory it assigns.

An automatic standalone build accounts for available memory, with 2560 MiB for
the build driver and 512 MiB per worker. When available memory is unknown, it
uses at most two workers. An explicit standalone `--jobs` sets the worker
count. External memory and timeout limits still apply.

On Windows, C-host builds of lint, both analyzers, fmt, fix, Shed and the quality
inventory worker embed a process-local UTF-8 application manifest. They require Windows 10 version 1903
or later, so command-line paths and filesystem calls use the same UTF-8 bytes
as Ouro strings. The build driver uses Windows resource APIs; no SDK tool or
system code-page change is required. It preserves other linker resources and
rejects a conflicting executable manifest. The raw linked image and the final
manifested image have separate hashes, and a failed resource update cannot
publish an installed tool or success receipt. Compiler seeds, runtime sources,
and direct-PE output are outside this tool-specific build step.

Gate launchers select the physical executable name before locating its
`.sources` manifest, including `.exe` names under MSYS. An executable without
the suffix remains preferred when both names exist; an invalid primary manifest
cannot fall back to the other executable. Missing or stale manifests still
require a successful rebuild and a second freshness check before execution.

## Generated artifacts and stage loop

The stage loop compares each stage's frontend and backend C with the
previous stage's corresponding files. A **fixpoint** means both pairs match
byte for byte. Compiler behavior and native executable equality require
separate evidence.

### Compare successive stages

Run the loop from the repository root. It uses `ouro1` from the C output
directory and invokes the bootstrap only if that seed is unavailable.
Run `build` first to verify or refresh the seed after changing inputs.
By default the loop generates up to three stages and stops at the first
fixpoint.

The loop writes `stage_loop/result.json` and `stage_loop/bootstrap-status.json`
under the configured build directory. A sibling `public/` directory no longer
triggers publication. If you publish the status, copy it separately after
verifying the run. Use separate build directories for concurrent runs.

```sh
sh scripts/stage_loop.sh
```

Check the exit status first. Before preparing the seed, the loop marks the
current run as pending with `pass: false`. On success, `result.json` records `pass`,
`fixpoint`, `frontend_eq` and `backend_eq` as `true`. A true `fast_path` means
the loop reused an earlier fixpoint. Otherwise, check each entry's `reused`
field in `stage_reports`. Before reporting a cache hit, the loop checks
the current seed, the stamp and three artifact hashes for every stage,
and matching frontend and backend hashes for the final pair. The signature
includes the host platform, C compiler bytes, flags, and the same include
and library environment as the bootstrap.

`OURO_STAGE_FAST_PATH=0` repeats the byte comparison and permits reuse of
verified stages. Set `OURO_CACHE=0 OURO_CCACHE=disabled` to regenerate the
stages, recompile the C objects and relink each executable.

With caching enabled, a comparison without promotion can reuse static runtime
objects built directly by the C compiler in the preceding stage of the same
run. Both generated C files must match byte for byte, and the compiler, command,
source, dependency, and object checks must pass. Each stage has its own
generated shards, link target, and build report.

### Check for generated artifact drift

Choose a mode for `python3 scripts/generated_artifact_drift_check.py`.
Each mode includes the checks above it.

| Mode | Checks |
| --- | --- |
| `--mode hashes` (default) | Checks the committed stage0 files against [the hash manifest](generated_artifact_hashes.sha256) and checks their generated C markers. |
| `--mode frontend` | Verifies the pinned bootstrap inputs and installed compiler evidence. Regenerates the frontend in a new directory with caching disabled and compares it with P2's `driver_u.c`. |
| `--mode stage-loop` | Runs the stage loop and compares both files from its fixpoint with P2's `driver_u.c` and `backend_u.c`. |

For the two regeneration modes, first run a plain `build` with the same
configuration. The installed receipt must match the current original
sources and host toolchain. Keep the complete P1/P2 evidence in the
configured bootstrap directory. The gate checks it before and after
regeneration, rejects frontend manifest and other fast-path hits during
the fresh regeneration, and verifies the output against its report.
The default drift report is
`_build/generated_artifact_drift/generated-artifact-drift.json`.

Windows staging C may use CRLF. The promotion writer normalizes it to LF.
Drift checks compare promotion-normalized bytes for the regenerated output and
its P2 reference and record the raw staging hashes. Hand editing stage0 breaks
this reproducibility check.

For compiler, frontend, extraction, backend or promotion changes, see
the [full stage-loop profile](ci.md#local-profiles).

### Promote a fixpoint

Promote only an approved artifact change. Keep the source or generator
change, regeneration command, matching hashes and stage-loop evidence
together. Coordinate changes to the [pinned recovery inputs](#pinned-recovery-inputs),
runtime and bundle metadata separately.

With `--promote`, the loop repeats the stages and the byte comparison,
even when stage receipts already exist. It stages the two LF-normalized
C files and their hash list in a private directory, verifies the pinned
recovery manifest and builds a fresh compiler there. Both files must match
the LF-normalized P2 output of that build. Publication rechecks
the input hashes and installs the verified compiler and its evidence.
A failed write restores the previous stage0 pair, hash list, compiler
and receipt. After a successful promotion,
`stage_loop/result.json` records both `pass: true` and `promoted: true`.
After an abrupt process or power loss during publication, verify the tracked
files and installed compiler before using them.

```sh
sh scripts/stage_loop.sh --promote
```

### Regenerate the API reference

When signatures, extracted comments or the [renderer](../tools/doc/model.ouro)
change, regenerate the complete reference. The command builds the tool and
replaces the tracked module pages and index in `docs/api/`. Preserve any
needed local edits in the source or generator first. The default report
directory is `_build/doc_suite/`.

```sh
sh scripts/doc_suite.sh --regen
```

Review the generated diff and check it with `sh scripts/doc_suite.sh`.
If the launcher reports `SKIP` because no C compiler is available, the suite
did not run, even if the shell returned zero. Keep the API source or
generator changes with the generated diff.

## Compiler checking

[Compiler checking](kernel_design.md) defines the declaration contract;
[CI](ci.md#local-profiles) owns its required commands and profiles. Missing
required tools or failed probes block the profile.

## Memory behavior

### C runtime and frontend lifetimes

The C runtime uses a process-lifetime allocation model. Compiler and tool paths
therefore control peak memory through bounded processes, phase-local heaps,
smaller dependency cones, generated-C sharding, and explicit memory budgets.
On 64-bit hosts each value occupies a 24-byte cell. Constructors keep up to
two fields inline and store larger field lists directly after the cell.
The runtime interns nullary constructors and small natural numbers.
`ouro_app` and `ouro_case` return single-use closures or thunks to the phase
allocator as soon as they consume them. Handwritten hosts that keep a closure
across calls use `ouro_apply`, which leaves the closure allocated.

Import lexing reclaims each token step's intern lookup. The retained token and
intern delta stay; the comparison spine of earlier names does not. Token and
span callbacks use nested allocation contexts and return into the caller's
allocator, so an enclosing phase reset cannot invalidate borrowed arguments.
The native frontend preserves the checked result in permanent storage and
releases compilation temporaries before scanning source for diagnostics. A
large rejected module therefore does not retain both phases' temporary heaps.

C-hosted `native-build` links the same `frontend_link` functions and routes
`compile_checked_units_with_origin` through them. It passes the checked
program directly to lowering. On a check failure, the driver renders an
excerpt from the input files it already collected.

The curried entry isolates compilation banks from the caller and copies its
result and diagnostic metadata back into the caller's restored allocation
context before freeing those banks. Caller closures and earlier results retain
their existing lifetimes across later compilations.

The focused [`frontend_link_selftest.c`](../runtime/frontend_link_selftest.c)
probes cover caller output arguments, retained results, typed failures, nested contexts,
allocation-context restoration, and exact declaration replay under the shared
memory limit. The compiler and PR gates remain required.

`sh scripts/frontend_security_suite.sh` builds and runs these C producer
probes and the MIR selftests against one fresh `tools/native_build.ouro` backend.
To select a diagnostic producer directly, run
`python scripts/frontend_host_suite.py --compiler PATH --out _build/frontend_host --jobs 1`.
The report records producer, source, generated-code and executable hashes.
Native N1/N2/N3 bootstrap requires separate evidence.

Retained lexer suffixes share immutable byte storage that already belongs to
their permanent bank. Crossing a bank boundary still copies the bytes before
the source bank is released; parsing does not keep a full source copy per token.

### Native lowering and validation

The C producer may wrap `mir_gc_infer`, `mir_gc_annotate`, `mir_gc_check`,
`x64_encode`, `codegen_assemble`, `mir_live_facts`, `codegen_parts`,
`codegen_live_instructions`, `codegen_instruction`, `codegen_block`, and
`codegen_body` with equivalent host walks, including managed allocation and
managed-context instructions. Unknown shapes fall back to the generated
closures. The wrappers control memory use and execution time. Acceptance
stays with the checker.

For Win64, the C host calls `codegen_block_instructions` to plan root
clearing and `codegen_clear_planned_roots` to emit each safepoint's stores.
It calls `codegen_clear_dead_roots` with an empty live set on entry.
The [root clearing contract](tcb.md#mir-budgets-and-validation-order)
describes the lifetime of these calls and their results.

Per-global lowering clones only new phase cells onto the permanent bank.
This avoids copying the whole checked program for every declaration.
Managed lowering shares one canonical lookup environment across runtime
helper resolution, raw lowering and global checks. Each helper still checks
its body and complete normalized signature.
Native lowering's declaration replay uses the same per-declaration lifetime
callback as initial checking. Each call isolates its work banks, then copies new
result cells into the restored caller allocator while sharing caller-owned terms
and the earlier signature. The public `lower_recheck_program` entry retains
the exact checker, complete metadata/body comparison, and typed failures.

The temporary N1 host releases prepare-phase storage and each raw contract's
lowering temporaries while retaining ordered results and the first typed error.
Phase checkpoints rebind the checked program, entry, and fuel used by scalar
fallback. The managed finish phase retains its own per-global allocation marks.

PE byte validation uses an Ouro callback that checks a chunk and returns its
unvisited suffix. Its partial application captures only that chunk's size and
remaining bytes. The C producer retains this capture before the allocation
mark, then retains each callback result and releases the chunk's checking and
suffix-traversal temporaries. Packed suffixes share the retained immutable
buffer; the original bytes, complete validation, and first typed error remain
unchanged.

The [MIR budget ceilings](tcb.md#mir-budgets-and-validation-order) for nodes,
bytes and flow are all `pe_byte3_place`. They allow the compiler-scale
`native_compiler_limits` request. Exhausting the budget returns
`MirResourceExhausted`.
Lowering each expression also preserves its result before releasing that
call's temporary allocations; the surrounding declaration pipeline stays live.
Preflight compilation and elaboration use the same result-preserving boundary,
so completed attempts release their temporary graphs before the next pass.
The preflight fallback tests whether a surface reaches its required depth,
stopping at that threshold instead of computing every exact subtree depth.
Its complete hole scan and declaration checks still run.

### Analyzer limits

Large analyzer profiles also run native file-local work in low-priority child
processes with a short inter-file pause; structured families use the same
bounded path instead of retaining every source unit in one runtime arena.
Global dead-code, duplication, trust, fact-dump, heavy, and all-family modes
fail before starting when a scope exceeds the local safety limit. Narrow the
scope for local work.

Structured profiles also reject individual source files
larger than 40 KiB because the extracted frontend retains its arena for the
process lifetime. Split a larger source, or use
`OURO_ANALYZE_ALLOW_UNBOUNDED=1` only on a dedicated high-memory host.

The production sweep uses one native process per file and allows larger sources.
The memory suite uses the same opt-in to measure the largest production source
under the `analyzer-drive-largest-file` budget in `quality/memory_budgets.json`.
That case requires an `ANALYZE_DRIVE` result.
The bounded analyzer wrapper requires the repository Python runner; it fails
closed when Python is unavailable unless that same override is explicit.

### Frontend worker limits

Each frontend worker emits a translation unit in a separate process with
its own allocation arena. On a low-memory host, use `--jobs 1` for serial frontend
regeneration. Without `--jobs`, the standalone generator reads
`OURO_FRONTEND_JOBS`, then `OURO_JOBS`, and otherwise requests ten workers.

The generator limits the pool by available CPU slots, the parent or cgroup
memory budget and a free-memory estimate. It keeps at least one worker.
`OURO_FRONTEND_WORKER_MB` sets the estimate per worker and
`OURO_MEM_RESERVE_MB` sets the headroom. Both default to 1024 MiB.
`OURO_MEM_AWARE_JOBS=0` disables the free-memory adjustment. Parent and
cgroup limits still apply.

### Memory reports

Memory regressions belong in measured reports with the exact command, input,
host, and peak RSS. Declaration-aware root checking adds a bounded second
frontend pass to native check cases; its budgets include that measured cost.
Raising a budget is not a substitute for fixing lifetime or growth bugs.

A budgeted run needs a positive RSS measurement. A zero reading fails the
budget check even if the command exits successfully. On Windows the monitor
uses the larger of the sampled process tree total and the root process's
peak working set. On POSIX a new high-water mark from `RUSAGE_CHILDREN`
also counts toward the peak. Short-lived child processes can still fall
between samples. The suite requires both JSON and Markdown reports and
checks the monitor's exit status against the command's result.

The memory suite first builds the selected native tools with the separate
3 GiB, 900-second preparation limit and records each build in
`preparation.json`. Compilation failure blocks the suite. Existing execution
RSS limits and wrapper-install cases then run unchanged; a cold native emitter
is not charged to a formatter or analyzer execution budget.

Preparation includes the measured formatter/analyzer install destinations and
the formatter suite's own images, warming the checked content cache even when
only installed tools were imported. Selecting one of those install cases still
prepares its actual destination; the report directory does not move that target.
Disabling the cache still forces fresh compilation and retains the same limits.

### Automatic source loading

The import collector jumps between lexical candidates in ordinary source to
avoid retaining per-byte traversal temporaries across an entire dependency
tree. It keeps compiler string decoding and delegates alias/open handling to
the shared preprocessor. `native_build_collection_tests.ouro --collect-only`
checks the collection laws on hosted platforms without building a PE image.

Automatic source loading for `native-build` reads each normalized dependency
path once. The collector keeps the bytes alongside each path in dependency
order. Its private constructor binds the normalized root and ordered files
into a `CollectSnapshot`. Automatic checking and image generation accept
that type and run without a reader. Explicit-unit and freshness checks use
their own input paths.

### Memory and cache checks

```sh
python3 scripts/memory_budget_suite.py
python3 scripts/cache_parity_suite.py
python3 scripts/selfhost_module_cache_suite.py
python3 scripts/generated_c_shard_cache_suite.py
python3 scripts/generated_artifact_drift_check.py --mode hashes
```

## Benchmarks

With the source-build prerequisites available, run a local wall-time sample of
`check`, `fmt --check`, and `help`. Run it from the repository root. Tool
provisioning can be part of the first invocation, so record the build and cache
state when interpreting the timings.

```sh
python3 scripts/bench_suite.py --out _build/bench
```

The harness writes `report.json` and `report.md` to the output directory.
Check the `status` field. `PASS` means the commands returned their expected
exit codes. If `sh` is unavailable, the harness exits zero with `SKIP` and
records no measurements. Base performance claims on
[comparable measurements](code_optimization.md#measure-the-effect).

### PE section reader comparison

On Windows x86-64, build the [comparison program](../tests/native_managed/pe_section_bench.ouro)
once and run both readers against the same 1,024-byte PE fixture.

```sh
sh scripts/ouro1.sh build tests/native_managed/pe_section_bench.ouro --out _build/pe-section-bench.exe
./_build/pe-section-bench.exe base 64
./_build/pe-section-bench.exe view 64
```

`base` uses the ordinary section reader. `view` uses the
[byte view decoder](../tools/test/native_pe_section.ouro). Each run checks
the expected DLL and symbols on every iteration and prints the completed
count. Both commands above should print `64`. Warm up both modes, alternate
their order and compare median wall times including process startup.
Measure allocations separately. Count calls from the executable to
`HeapAlloc` for one and two iterations of each mode. The difference includes
one inspection and its import check. It excludes fixed startup costs and
does not measure peak memory.

### Core conversion experiment

From the repository root, build the comparison probe with an existing bootstrap
compiler and run both algorithms in the same executable.

```sh
python3 -B scripts/native_tool_build.py samples/bench/conversion/main.ouro \
  _build/bench/conversion/probe --compiler _build/c/ouro1 --fuel 16000 \
  --jobs 1 --opt-level O1
python3 -B scripts/bench_suite.py --core-conversion _build/bench/conversion/probe \
  --rounds 20 --samples 5
```

On Windows, keep the default `--compiler _build/c/ouro1` path. The native
tool builder adds `.exe` to the probe's output path, so pass
`_build/bench/conversion/probe.exe` to `--core-conversion`.

The probe checks `samples/bench/core_suite.ouro` and extracts the declared types
of `id` and `comp`. It also constructs closed types that exercise dependent Pi
binders, beta reduction and `let`. Before timing, the compiler validates each
operand as a type. Verification checks each algorithm against the expected
verdict and tests the experimental comparator's unsupported and exhausted cases.

The reference is `conv_checked_indexed`. The experimental comparator checks
scope and syntax, then evaluates heads with closures. It compares exact universe
levels, bound variables and Pi types. Each Pi introduces one fresh variable for
both bodies. Global references, inductives and demanded neutral applications
are outside this experiment. Its fuel limits depth and individual reductions.

Each sample uses a fresh process. The timer starts after corpus preparation and
includes the command round trip, comparisons, verdict checks and result output.
The driver alternates engine order and reports raw times, medians and the
SHA-256 hashes of the executable and source corpus. These
measurements cover conversion on this corpus. Cold compilation and native
self-build require separate measurements.

### Conversion queries from source checks

The trace experiment calls the compiler's checked-unit frontend on an ordered
import closure. Its baseline and observed executables come from one C emission.
The observer wraps `check_indexed_declaration`, `check_prefix_declaration` and
`conv_checked_worker`. The conversion worker receives the actual fuel,
environment and two terms. A trace contains those values, the declaration active at the call and
the result returned by the worker. Calls outside a declaration have a separate
count. Universe inclusion and other rules outside this worker retain their own
compiler paths.

Phase reports from version 3 count prefix replays, including an empty prefix, under
`positive_environment_checked` and variance proof attempts under
`positive_functor_checked_indexed`. For a successful run of independent
covariant families, each attempt proves one family's variance. In version 4,
the `module_marker_maps` hook takes 14 arguments. Versions 2 and 3 record 13.
The profile reader checks the hook against the version in the build receipt.

Build the tools with a local producer. Use fresh output directories for each
corpus or measurement.

```sh
python3 -B scripts/conversion_trace_build.py --compiler _build/c/ouro1 \
  --out _build/conversion/tools --fuel 16000 --jobs 4 --opt-level O1
python3 -B scripts/conversion_trace_corpus.py --tools _build/conversion/tools \
  --out _build/conversion/corpus
python3 -B scripts/conversion_trace_corpus.py --tools _build/conversion/tools \
  --root compiler/lexer.ouro --window-size 32768 --out _build/conversion/lexer
```

Each root gets a private copy of its source bytes. Both checkers use its
ordered allowlist. Capture checks their exit codes and complete output, then
replay recomputes the original worker result. The corpus stores the source
archive, build and source hashes, completed traces, and the breakdown of
decisions and fallbacks. Each window runs the complete check. Its receipt
counts all worker returns and records their ordered outcome digest. Joining
windows also checks the digest and class counts of the recorded sequence.
`--query-stride K` records every Kth return starting at the first one.
The report gives the complete population and the number actually replayed.

For elapsed time, run one series at a time after the builds complete. Each
round starts a fresh process for the uninstrumented, reference and hybrid
engines. Six rounds cover every order. The source copy has already been read
and operating-system file caches remain warm. Per-call clocks and the
candidate-versus-reference check run separately.

```sh
python3 -B scripts/conversion_trace_e2e.py --root compiler/lexer.ouro \
  --baseline _build/conversion/tools/baseline \
  --instrumented _build/conversion/tools/instrumented \
  --samples 6 --timeout 180 --memory-mib 3072 --out _build/conversion/lexer-time
```

On Linux with a delegated systemd user manager, put the entire command in a
cgroup. For example, prefix a single-core series with
`systemd-run --user --pipe --wait --collect --quiet -p CPUAffinity=2 -p CPUQuota=100% -p MemoryMax=4G -p MemorySwapMax=0 -p TasksMax=48 --working-directory="$PWD"`.
Choose a CPU from the host's available set. On 64-bit Windows the following
command runs the series in one Job with a shared commit limit and affinity.
The evidence path must be new and its parent must exist.

```powershell
python -B scripts/conversion_trace_windows.py --cpus 1 --memory-mib 4096 `
  --reserve-mib 6144 --timeout-seconds 1800 --evidence _build/conversion/lexer-job.json -- `
  python -B scripts/conversion_trace_e2e.py --root compiler/lexer.ouro `
  --baseline _build/conversion/tools/baseline.exe `
  --instrumented _build/conversion/tools/instrumented.exe `
  --samples 6 --timeout 180 --memory-mib 3072 --out _build/conversion/lexer-time
```

### Measuring resolver changes in stock P2

Build each source version with `scripts/ouro_build.py build` in its own
checkout. Keep the two source trees, compiler installations and bootstrap
work directories until the comparison finishes. Use the same host, C
compiler, profile, optimization level and resource limits for both. For a
cold bootstrap, select fresh build, C output and cache directories, pass
`--no-cache --ccache disabled`, and time the entire build command. Short
absolute build paths matter on Windows. The tested MinGW GCC wrote a
259-character dependency path and failed at 260 characters.

The following command takes two installed P2 images and a fixed workload
checkout. Set `CONTROL_C` and `TREATMENT_C` to the respective C output
directories. Set `CONTROL_SRC` and `TREATMENT_SRC` to the sources used to
build them. `WORKLOAD` selects the exact sources to check with both images.

```sh
python3 -B scripts/conversion_resolver_e2e.py \
  --product-control "$CONTROL_C/ouro1" --product-control-source "$CONTROL_SRC" \
  --product-treatment "$TREATMENT_C/ouro1" --product-treatment-source "$TREATMENT_SRC" \
  --source-dir "$WORKLOAD" --root std/listx.ouro --expect accept --emit-c \
  --rounds 6 --out _build/conversion/p2-listx
```

Run the comparison inside the process-group limit used for the series.
The verifier checks both bootstrap receipts, source snapshots, ABI laws and
P1/P2 generated C. It compares the complete checked program or first
refusal before alternating timed checks. Each sample collects the same
ordered imports and runs the stock checker in a new process. Emitting C
and comparing artifacts take place outside the timed interval. The report
retains each sample and its order, output hashes and paired differences.
