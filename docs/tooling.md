# Ouro command reference

Use the hosted launchers for a source checkout. For a standalone Windows
installation, start with the [native tool setup](#standalone-native-tools).
After [building the bootstrap toolchain](getting_started.md#build-the-bootstrap-toolchain),
run hosted examples from the checkout root in a POSIX-compatible shell
unless a command specifies another directory.

| Launcher | When to use it |
| --- | --- |
| `sh scripts/ouro1.sh` | Hosted commands. The wrapper builds most tools on demand. |
| `sh scripts/coil.sh` | The same hosted toolchain with project shortcuts such as `add`, `install` and `lock`. |
| `coil.exe` | Native Windows x86-64 commands. [Prepare its sibling executables](#standalone-native-tools) separately. |

- [Check or evaluate a module](#check-and-evaluate), [explore equations](#experimental-law-discovery), [compile a Windows program](#native-program-compile) or [select a named program](#named-programs).
- [Build a Wasm library](#browser-library-build), [package an extension](#package-a-browser-extension) or [run a browser probe](#browser-extension-probe).
- [Format](#formatter), [apply fixes](#autofixer), [analyze and lint](#analyzer-and-linter), [test](#user-tests) or [generate API pages](#documentation-generator).
- [Manage packages](pkg.md#commands), [start the language server](#language-server) or [configure VS Code](../editors/vscode/README.md).
- [Try checked transformations, cost contracts and differential tests](research/optimization_contracts.md#checked-language-experiments) with the hosted `lab` commands.

## Check and evaluate

Use the [natural-number example](../samples/examples/nat.ouro) to check a
module, inspect its dependency order and evaluate two terms. For `eval`,
the source directory must be writable. The wrapper creates a temporary
source file beside the input and runs the compiled program on the host.

```sh
sh scripts/ouro1.sh check samples/examples/nat.ouro
sh scripts/ouro1.sh collect samples/examples/nat.ouro
sh scripts/ouro1.sh eval samples/examples/nat.ouro --print four
sh scripts/ouro1.sh eval samples/examples/nat.ouro --eval 'add four two' --type Nat
```

`check` typechecks the module and all its imports. Look for `CHECK_OK`.
`collect` prints the source paths in dependency order, entry file last.
Both resolve relative input paths from the caller's directory. The checked
program output path also starts there. The collector verifies that normalizing
the entry path preserves the file and its directory for relative imports.
Hosted `check` and `collect` reject line breaks in entry paths and literal
backslashes in POSIX entry paths. Use forward slashes
for portable module names. To set the check budget, pass the fuel after
the file name. The hosted default is `OURO1_CHECK_FUEL` or `16000` if unset.

`check` and `build` reject [repeated pure calls](architecture.md#checking-and-checked-data)
with `OURO-WORK-001`. For example, if `work` computes a `Nat` from a local
`n`, replace `plus (work n) (work n)` with
`let value : Nat := work n in plus value value`. Check nested arguments and
intervening `let` bindings too. A wrapper that forwards `n` to `work` can
trigger the same diagnostic. Run the same command again after the edit.
When the two direct calls can be located, the diagnostic underlines
`first call` and `repeated call`. For a forwarded call or an ambiguous
pair, it can show the enclosing declaration instead. The compiler leaves
the source unchanged.

`eval` resolves relative paths from the checkout root. Choose one of
`--print NAME` and `--eval EXPR`. The wrapper checks the term in the module's
scope, emits C, and runs the resulting program with the C runtime. The two
examples print four and six as `Nat` constructors. The default result type
is `Nat`. Use `--type TYPE` for another type and `--fuel N` to override the
evaluation command's default compiler budget of `2000`.
The printer uses the checked result type to select the `Nat` format.
Other constructors use the runtime tag and field list, without a type label.

For transformation tests, write a
[checked snapshot](kernel_core_artifact.md#current-checked-snapshot)
to a dedicated output file. This can overwrite the destination. Use the
snapshot only after a successful check. An earlier file may survive a
failed check and a write failure can leave partial output.
The hosted `check FILE` command accepts one optional decimal fuel argument
and one `--emit-checked-program PATH`. Invalid arguments exit with status 2
before the collector or compiler starts.

```sh
sh scripts/ouro1.sh check samples/examples/nat.ouro --emit-checked-program _build/nat.checked
```

The [serializer](../compiler/checked_program_output.ouro) writes
`ouro.checked-program.v1`. For the retired JSON replay format, see the
[archive](kernel_core_artifact.md#archived-json-format).

### Fast checks while editing

Use the prepared compiler and collector to check several files in one run.
The hosted command checks the installed collector's build receipt against its current
sources and build settings. It also checks the scanner receipt when using `--lint`.
The command reports missing or stale tools without starting a build. To check with
a separate development toolchain, set `OURO1_COMPILER` and `OURO_PREPARED_COLLECTOR`
to the executable paths. This explicit collector can have its own sources and build settings.
Results reflect the selected compiler version, even after compiler source edits. In PowerShell, replace
`sh scripts/coil.sh check --fast` with `python -B scripts/fast_check.py`.
Both entry points select the compiler directory from `OURO_C_BUILD_DIR`,
then from the toolchain's `Ouro.seal`, with `_build/c` as the default.

```sh
sh scripts/coil.sh check --fast samples/examples/nat.ouro std/types.ouro
sh scripts/coil.sh check --fast --watch samples/examples/nat.ouro
sh scripts/coil.sh check --fast --base origin/main --plan
sh scripts/coil.sh check --fast --base origin/main --jobs 2
```

With explicit paths, each file is a root. Without paths, the hosted command
compares the working tree with `HEAD`, including staged and untracked files.
`--base REF` compares with the merge base of `HEAD` and a local ref. Both Git
modes check host script inventory coverage and follow reverse imports from
changed and deleted Ouro files. Consumers include compiler, standard library,
runtime and tool sources, registered compiler tests and sample cases.
Changes to native CLI, toolchain and release test inventories also trigger
the Windows runner's checks for test names and counts.
Under `tests/`, only registered cases are automatic roots. Other fixtures
can contain deliberate errors. Pass them explicitly to see their diagnostics.

- Use `--plan` to see the selected roots and hints without running the compiler.
  An edit to a common import can select many roots.
- The declaration index in `_cache/fast-check` reports signature and body
  changes since the previous scan. Use `--no-cache` to bypass it. The compiler
  checks every selected root and its imports regardless of index hits.
- Hints point to possible missing type annotations. The optional `--lint`
  flag also requires a prepared `ouro-strict-quality-firewall` in the C build
  directory and applies its release scan to changed production sources.
- `--jobs N` limits concurrent checks. The default is two. CPU and memory
  limits may reduce that count. Results appear as each process finishes.
  Use `--jobs 1` for input order. `--fuel N` overrides `OURO1_CHECK_FUEL`.
- `--watch` requires explicit paths. It polls the content of each root and
  its imports every second and runs fresh checks for affected roots. Stop
  with Ctrl+C. Restart after a collection failure or a toolchain change.

The [native Windows launcher](#standalone-native-tools) accepts
`coil.exe check --fast FILE.ouro [FILE.ouro ...]` for sequential checks.
Use `coil.exe check --fast --watch FILE.ouro` for one persistent editor
session. It checks immediately. Send `check` on stdin after saving a file
and `quit` to exit. End each command with LF or CRLF. Each response is
`CHECK_OK reused=N` or `CHECK_FAIL` on stdout. Errors go to stderr.
`N` counts declarations reused from the last successful snapshot.
Quit or an empty EOF returns the latest status. Start a new process after
64 checks to release the compiler arena.

Both batch commands continue after a rejected root and exit nonzero on
failure. A root can stop at its first blocking error. Run the relevant
[CI checks](ci.md#validation-matrix) for execution, generated artifacts,
bootstrap and platform behavior.

### Preview CI before pushing

Run `coil predict` in the checkout to inspect the [hosted job selection](ci.md#hosted-workflows).
In PowerShell use `python -B scripts/ci_predict.py` with the same options.
The preview assumes the workflow is triggered. Push and pull request events
in this workflow target `main` or `master`. A push to a feature branch alone
does not trigger this workflow.

```sh
sh scripts/coil.sh predict --event push --base origin/main --head HEAD
sh scripts/coil.sh predict --event pull_request --base origin/main --worktree
sh scripts/coil.sh predict --event pull_request --base "$BASE" --pr-head "$SOURCE" --head HEAD --json
sh scripts/coil.sh predict --event merge_group --base "$GROUP_BASE" --head HEAD --impact
```

For push use the previous ref value as the base. For a PR check out the
tested merge, pass its first parent as `--base` and its source parent as
`--pr-head`. Without `--head` a PR preview estimates from the source checkout.
For a merge group use the group base and the checked-out group head.
All revisions must be available locally.

The default diff compares commits. The JSON report lists staged, unstaged
and untracked paths separately. A dirty checkout can change policy or import
resolution, so this preview is approximate. Use `--worktree` to estimate
selection for current files, including untracked files and deletions.
It cannot reproduce the hosted text-only documentation shortcut.
`--impact` also traces quoted imports in the base and working tree for
production roots under `compiler/`, `std/`, `runtime/` and `tools/`.
These additional roots do not change the hosted lint command.

Planning runs no builds or CI jobs. Each invocation recomputes the selection.
The JSON report includes the scoped commands, fixture IDs, workflow owners,
matrix rows and dependencies. It cannot certify the host compiler or serve
as a Kernel receipt. A planned job has no execution result.

To check a single selected file in a clean checkout, request a probe.

```sh
sh scripts/coil.sh predict --event push --base origin/main --head HEAD \
  --probe lint-changed-fast -- compiler/extract.ouro
```

Repeat `--probe lint-changed-fast` once per path after `--`. The probe
requires an installed compiler with current bootstrap evidence and a matching
lint bundle. It may query the system C compiler version. It never builds
missing tools. Each file has a 60 second, 1024 MiB and 256 KiB output budget.
A successful file check leaves the rest of the job unverified.

Exit 0 means the requested preview or probes completed without a reproduced
failure. Exit 1 means a selected file reproduced a blocking lint diagnostic.
Exit 2 means the input, selection or requested checks are incomplete.
Inspect `gaps` in JSON or the error output. A preview never establishes CI success.

### Experimental law discovery

Use the hosted `laws` command to compare expressions over `List Nat`.
It uses the [prepared compiler and collector](#fast-checks-while-editing).
It creates a temporary directory beside the input, checks a module that
imports it and removes the directory on exit. The source directory must be
writable. No C compilation or program execution is required.

```sh
sh scripts/coil.sh laws std/prelude.ouro --functions append --max-length 1
sh scripts/coil.sh laws std/listx.ouro --functions reverse_lin,length,map
sh scripts/coil.sh laws std/assoc.ouro --functions set_from_list,nub,reverse_lin --depth 3
```

In PowerShell use `python -B scripts/ouro_laws.py` in place of
`sh scripts/coil.sh laws`. The standalone Windows launcher has no `laws` command.
The first example reports three different outcomes.

```text
PROVED      append Nat (Nil Nat) xs = xs
DISCOVERED  append Nat xs (Nil Nat) = xs
REFUTED     append Nat xs ys = append Nat ys xs  xs=[0]  ys=[1]  lhs=[0, 1]  rhs=[1, 0]
```

- `PROVED` requires the compiler to check an open proof for arbitrary input
  lists. For every predicate `P`, the generated function returns its argument
  of type `P lhs` at type `P rhs`. This works when conversion identifies both
  sides. A [static definition](tcb.md#checked-values) checks the proof's
  dependencies. With `--induct`, a failed conversion can also trigger a
  [structural induction attempt](research/optimization_contracts.md#discover-and-prove-equations).
- `DISCOVERED` means that the checked values matched on the selected finite
  domain. A larger domain may separate them. For example, lists of length two
  cannot expose every difference in duplicate handling on `[0, 1, 0]`.
- `REFUTED` includes the first differing input and both values. Lists are
  compared in order, including duplicates. A counterexample is a normal
  search result. Compiler errors, timeouts, missing tools and malformed
  observations stop the command with a nonzero exit status.

The default signature includes supported public definitions in the file
and visible `append`, `length` and `map`. Use `--functions NAME,...` to select
exact names from the file or its plain imports. Aliases and selective imports
are unsupported. The search accepts unary list transformations, functions
from lists to `Nat` and binary operations returning lists. Explicit type
parameters specialize to `Nat`. An equality parameter named `eq` uses
`eq_nat` when available. A supported function argument such as the one in
`map` uses `S`. These choices appear in the output.

The search groups expressions with the same result type and observations.
It also tests idempotence, empty-list identities and commutativity where
applicable. It reads normalized constructor data from a fresh
[checked snapshot](kernel_core_artifact.md#current-checked-snapshot).
No conjecture changes compiler optimization or program acceptance.

| Option | Default | Scope |
| --- | ---: | --- |
| `--depth N` | 2 | Compose unary functions up to depth 1–4. |
| `--max-length N` | 3 | Enumerate all lists over 0 and 1 up to length 1–4, starting with the empty list. Binary operations use all ordered pairs. |
| `--proofs N` | 2 | Attempt proofs for the first N matching equations, from 0 to 16. |
| `--induct` | Off | After conversion fails, try induction on a single list variable. |

The driver rejects searches over 2,048 observations before generating a
module. Narrow the function list or lower the bounds to fit this limit.
To turn a candidate identity into a checked replacement, see the
[end-to-end simplification](research/optimization_contracts.md#follow-one-simplification-end-to-end).

## Native program compile

`build FILE.ouro` checks the entry file and its imports and emits a Windows
PE image. The default program backend is `native` and the default
target is `x86_64-windows`. Use `doctor` to inspect the target, backend and
fuel settings. The native builder rejects `legacy-c`.

```sh
sh scripts/coil.sh doctor
sh scripts/ouro1.sh build samples/demo/01_hello.ouro --target x86_64-windows
sh scripts/ouro1.sh build samples/demo/01_hello.ouro --backend native --out _build/native/app.exe
```

The first build writes `_build/native/01_hello.exe`. The second selects a
different output path. Each option requires a value and may appear once.

Win64 builds can check execution contracts on named scalar functions. The
same options work with a source path or `--program NAME`.

```sh
sh scripts/coil.sh build tests/native_execution_contracts/scalar.ouro --noalloc double_word --tailrec double_word
```

`--noalloc NAME` checks the function and its direct callees for managed
allocation. It follows calls transitively, including recursive calls. Stack
storage and writes through existing pointers are permitted. `--tailrec NAME`
requires an acyclic call graph after optimization. A self-call converted to
a loop satisfies the contract, as does a function with no calls. A remaining
direct or mutual recursion fails. The check also follows allocation runtime calls.
Both checks require a local body for every call and reject indirect and foreign
calls, including foreign functions marked `nogc`. They preserve the named
function even if it is inlined elsewhere. The builder checks the optimized MIR
before writing the executable and reports the failed option and function.

With a source path, the hosted wrapper resolves relative input and output
paths from the checkout root. `run FILE.ouro [PROGRAM_ARG ...]` builds
`_build/native/run/<stem>.exe`, prints its path on stdout and executes it
on Windows x86-64. The wrapper suppresses the build path for
[`run --program NAME`](#named-programs).

The hosted wrapper routes `--target wasm32` to the [browser builder](#browser-library-build).
Otherwise, an argument ending in `.ouro` selects program compilation.
Without one, `sh scripts/ouro1.sh build --profile dev` and
`sh scripts/ouro1.sh build --profile release` build the toolchain.
See [output publication and host limits](build.md#host-bound-build-boundary)
and the [native target contract](design.md#native-toolchain-contract).

The [native CLI](../tools/coil.ouro) checks library modules without requiring
an executable entry point. Native `coil check` defaults to 16000 fuel.
Program builds and runs use 200000. Unknown, repeated, or incomplete
check/build options return nonzero before compilation.

For an unknown command such as `coil chek`, the CLI suggests `check`
and exits with status 2. A suggestion requires a single matching command
within one insertion, deletion, replacement or swap of adjacent letters.
The CLI never runs a suggested command.

Native `coil run` checks, builds and atomically publishes
`_build/native/run/<stem>.exe`, then runs it with inherited stdin, stdout, stderr,
current directory and environment. Every argument after the source is passed
literally, including `--out` and `--`. The command has no build options. The
child owns stdout without a preceding build-path line. Build or process setup/wait errors
produce a `coil:` diagnostic and exit 1. Completed child exit codes, including
259, are preserved. Process cancellation uses the inherited-process runtime's
owned-job cleanup contract.

### Windows x64 kernel image

Select the experimental `x86_64-windows-kernel` target explicitly. With no
`--out`, the builder writes `_build/native/<stem>.sys`. Declare the PE entry point in the root module as
[`DriverEntry`](https://learn.microsoft.com/en-us/windows-hardware/drivers/ddi/wdm/nc-wdm-driver_initialize).
Ouro represents the driver object and registry path as opaque pointers.
The result holds the 32-bit NTSTATUS bits.

```ouro
def DriverEntry (_driver : RawPtr U8) (_registry_path : RawPtr U8) : Runtime I32 :=
    runtime_pure I32 (i32_sub (i32_literal 0) (i32_literal 1073741823));
```

Build [this fixture](../tests/native_kernel/entry.ouro) for offline inspection.
It ignores both arguments and returns `STATUS_UNSUCCESSFUL` (0xc0000001).

```sh
sh scripts/ouro1.sh build tests/native_kernel/entry.ouro --target x86_64-windows-kernel
```

The [lifecycle fixture](../tests/native_kernel/lifecycle.ouro) returns
`STATUS_SUCCESS` and defines a local
[`DriverUnload`](https://learn.microsoft.com/en-us/windows-hardware/drivers/ddi/wdm/nc-wdm-driver_unload)
callback. It owns no devices or resources. To build it, run

```sh
sh scripts/ouro1.sh build tests/native_kernel/lifecycle.ouro --target x86_64-windows-kernel
```

A function named exactly `DriverUnload` must have type
`RawPtr U8 -> Runtime Unit`. Declare it in the root module. Its presence
instructs the builder to register it in the driver object before the
`DriverEntry` body runs. With this callback, only the OS may call
`DriverEntry`. Without it the builder leaves the unload slot untouched.
The driver must release any resources it owns on failed initialization
and on unload.

To test a freshly built native producer, pass its path to
`python -B scripts/windows_kernel_artifact.py --producer PATH`. The test reads
three images as data. It checks PE headers, checksums, unwind records,
entry points, relocations, callback registration, instruction sequences
and rejected builds. It never loads an image into Windows.

With NASM and QEMU installed, use the optional CPU test. Pass paths to
`nasm` and `qemu-system-x86_64` after `--emulate`.

```sh
python -B scripts/windows_kernel_artifact.py --producer PATH --emulate NASM QEMU
```

The [test ROM](../tests/native_kernel/lifecycle.asm) runs the lifecycle
fixture's text section in a single emulated CPU without disks or networking.
It calls the entry with a synthetic driver object, verifies the returned
status and pointer, then calls the registered callback. It checks the stack
and surrounding memory. This test does not exercise the Windows loader,
signing policy or I/O manager.

The builder emits an unsigned PE32+ image with subsystem `NATIVE` and no
imports. It provides no driver package, signature, device setup or loader.
Use the [kernel memory declarations](../runtime/platform/windows_kernel_memory.ouro)
for the supported operations. Read the [memory contract](design.md#windows-x64-kernel-memory)
and [compiler restrictions](tcb.md#native-lowering-and-pe-validation) before use.

### Named programs

Declare independent entry files in the project's `Ouro.seal`.

```text
seal 1

programs {
  quick = "src/quick.ouro"
  report = "src/report.ouro"
}
```

Run from the directory containing `Ouro.seal`. Use quoted relative `.ouro`
paths with forward slashes. Each entry file declares the imports for its own
program. Put `--program NAME` immediately after the command.

```sh
coil check --program quick
coil build --program report --out out/report.exe
coil run --program report --format csv
```

Use `sh /path/to/ouro/scripts/coil.sh` in place of `coil` with the hosted
launcher. The tool selects the entry before it collects imports. It checks every
import and declaration reached from that entry, including types and proofs.
Source files reachable only from other entries can be absent.

Relative output paths start at the project directory. The default build and
run outputs are `_build/native/<name>.exe` and
`_build/native/run/<name>.exe`. Run passes everything after the name to the
program.

Use an aliased import and [`open Alias in expr`](syntax.md#import-aliases) to limit where
unqualified names are visible inside a file.

### Native tool dispatch

For these commands, native `coil.exe` looks for a fixed executable beside
its loaded Windows image. It forwards the remaining arguments unchanged.
The child validates options and inherits stdin, stdout, stderr, the working
directory and the environment. The launcher preserves the completed child's
Windows exit code. Image or process failures produce a `coil:` diagnostic
on stderr and exit 1.

| Command | Executable | Additional requirements |
| --- | --- | --- |
| [`coil fmt`](#formatter) | `ouro-fmt.exe` | [Compiler worker for writes](#standalone-native-tools) |
| [`coil analyze`](../tools/analyze/README.md#native-bounded-entry) | `ouro-analyze.exe` | Separate base and drive workers |
| [`coil lsp`](#language-server) | `ouro-lsp.exe` | Native checker, formatter and an authorized workspace root |
| [`coil pkg`](pkg.md#native-commands) | `ouro-pkg.exe` | Native checker for package verification |
| [`coil test`](#user-tests) | `ouro-test.exe` | Native checker and builder |
| [`coil toolchain rebuild`](#native-successor-rebuild) | `ouro-toolchain.exe` | Accepted native producer |

The analyzer applies a provisional policy per worker. The dispatch code alone
cannot establish that a bundle was provisioned or that native IO and memory
use meet their targets. Keep the existing analyzer launchers and gates.

`coil lsp` reserves stdout for the server's protocol frames. It prints no
startup line. Before launch it checks `OURO_TEST_CHECK`, `OURO_PKG_CHECK`,
`OURO_HOSTED_COMPILER_WRAPPER` and `OURO_HOSTED_FMT` in order. It refuses
the first override returned by `prim_env_get`. The standalone
[hosted server](#hosted-language-server) uses those settings separately.

## Browser library build

Use the hosted wrapper with `--target wasm32` to build an experimental
library for a [custom popup](#use-an-ouro-function-in-your-extension),
[packaged application](#package-a-browser-extension) or
[browser probe](#browser-extension-probe). The build uses prepared local tools.
Set the following shell variables to absolute paths before running the examples.

| Variable | Required input |
| --- | --- |
| `OURO1_COMPILER` | The built Ouro compiler that emits C, normally `_build/c/ouro1` or `_build/c/ouro1.exe` |
| `LLVM_BIN` | Directory containing `clang` and `lld` 21.1.5 |
| `EMSCRIPTEN_ROOT` | Emscripten 6.0.8-git root with the [pinned revision](../scripts/browser_wasm_build.py), system sources and sysroot |
| `WASM_OPT` | Binaryen 132 `wasm-opt` executable |

The builder also uses Node.js for validation. Put `node` on `PATH` or
pass `--node FILE`. Choose a new output directory for each build. On
Windows, the direct command is `python -B scripts/browser_wasm_build.py`
followed by the arguments after `build`.

### Choose the exports

For one unary export, use `--export NAME`. The default signature is
`Bool -> Bool`. Use `--signature u64` for `MachineU64 -> MachineU64`
with exact JavaScript `BigInt` arguments and results. For byte lists, see
[the owned-byte profile](#pass-bytes-between-ouro-and-an-extension).

```sh
sh scripts/ouro1.sh build tests/browser/checked_wasm_bool.ouro --target wasm32 \
  --export invert --compiler "$OURO1_COMPILER" --llvm-bin "$LLVM_BIN" \
  --emscripten-root "$EMSCRIPTEN_ROOT" --wasm-opt "$WASM_OPT" --out _build/browser-bool

sh scripts/ouro1.sh build tests/browser/checked_wasm_u64.ouro --target wasm32 \
  --signature u64 --export identity_u64 --compiler "$OURO1_COMPILER" --llvm-bin "$LLVM_BIN" \
  --emscripten-root "$EMSCRIPTEN_ROOT" --wasm-opt "$WASM_OPT" --out _build/browser-u64
```

Use `--abi FILE` to declare several exports or a function with multiple
arguments. Omit both `--export` and `--signature` in this mode.
The v1 schema accepts closed libraries with up to 64 named exports.
Each export takes up to 32 `bool` or `u64` arguments and returns one of those
types. An empty parameter list exports a checked value as a zero-argument
function. The compiler checks every declaration against the named Ouro value.

```sh
sh scripts/ouro1.sh build tests/browser/checked_wasm_library.ouro --target wasm32 \
  --abi tests/browser/checked_wasm_library_abi.json --compiler "$OURO1_COMPILER" --llvm-bin "$LLVM_BIN" \
  --emscripten-root "$EMSCRIPTEN_ROOT" --wasm-opt "$WASM_OPT" --out _build/browser-library
```

After loading this library, `library.exports.choose(true, 9007199254740993n, 0n)`
returns `9007199254740993n`. See the [ABI declaration](../tests/browser/checked_wasm_library_abi.json)
and its [Ouro definitions](../tests/browser/checked_wasm_library.ouro).

### Build an external project

Set `PROJECT` to the absolute path of the project directory. Pass that
directory with `--project-root` and give the entry file as a separate
argument. Imports are relative to the file that contains them. The project
root reserves `std/` and `runtime/` for the toolchain's modules. For an entry in
`src/main.ouro`, use `import "../std/types.ouro";` for the standard Bool type
and `import "helper.ouro";` for a file alongside the entry.

The following example assumes the project exports `invert : Bool -> Bool`
and has a [version 2 package lock](pkg.md#lockfile-and-verification).
Omit `--locked` for a project without a lock.

```sh
sh scripts/ouro1.sh build "$PROJECT/src/main.ouro" --project-root "$PROJECT" --locked --target wasm32 \
  --export invert --compiler "$OURO1_COMPILER" --llvm-bin "$LLVM_BIN" \
  --emscripten-root "$EMSCRIPTEN_ROOT" --wasm-opt "$WASM_OPT" --out "$PROJECT/build/browser"
```

`--locked` requires `--project-root`. It checks each imported package's
complete installed tree in `_ouro_pkgs/`, including binary assets. The
compiler receipt records the lockfile SHA-256 and package digests. This
offline check allows 256 KiB for the lockfile, 1,024 tree entries and 64 MiB
of file bytes across checked packages, and 512 UTF-8 bytes per project-relative
path. Each package must contain a regular `Ouro.seal`.

### Use 64-bit arithmetic

Import `MachineU64` from `runtime/word_u64.ouro` in browser programs. The native
`U64` type aliases the same registered type. Import
`runtime/word_u64_ops.ouro` for arithmetic. For example, an entry in
`src/main.ouro` can expose checked multiplication with a caller-provided fallback.

```ouro
import "../std/types.ouro", "../runtime/word_u64.ouro";
import "../runtime/word_u64_ops.ouro" as Word;

def product_or (left : MachineU64) (right : MachineU64) (fallback : MachineU64) : MachineU64 :=
    match Word.u64_mul_checked left right with
    | Just value => value
    | Nothing => fallback
    end;
```

Declare this export with three `u64` parameters and a `u64` result using
`--abi`. The current C driver supports wrapping addition, subtraction and
multiplication, checked addition, subtraction, multiplication, division and
remainder, bitwise AND, OR and XOR, equality and unsigned less-than. Checked
overflow, underflow, and a zero divisor return `Nothing`. The build receipt's
`target.supported_intrinsics` lists the operations available with that compiler.
Older prepared compilers retain scalar transfer only. Shifts and word
conversions need separate lowering. For a checked U64 operation without a
browser implementation, the current emitter includes its canonical key in
the C diagnostic, for example `unsupported browser U64 primitive ouro.u64.shr`.

Large decimal and hexadecimal `Nat` literals can exhaust memory in the C
backend. The checked term for a literal such as `0x0102_0304` expands to
successor applications at execution time. For large public word inputs, pass
a `BigInt` through the `u64` ABI. The native C regression fixtures construct
large `Nat` boundaries from small operands using packed prelude arithmetic.

### Inspect the build

The output directory contains the library `module.wasm`, its schema `abi.json`,
the JavaScript loader `abi.mjs`, and their hashes in the compiler receipt
`manifest.json`. The [receipt](build.md#browser-build-inventory) lists the
Ouro sources and the C sources and headers Clang reported for each
translation unit. The builder hashes those inputs before compilation,
checks the compiler's dependency list,
and rechecks their bytes before linking. It also rechecks the prepared tool
executables before publishing.

Each publication attempt checks the recorded build scripts, loader, byte bridge
template and requested ABI when present. Subprocesses use a restricted
environment, and Clang uses explicit flags with default configuration files
disabled. A detected change fails the build.

The C input paths identify generated files, runtime sources, SDK files, or
Clang resources. Consumers accept compiler receipts up to 1 MiB. The
[browser target proposal](rfc/README.md#rfc-0006-browser-extension-libraries)
records the toolchain versions and profile limits.

When an export fails its requested signature, the builder reports the source
file, export name, and expected Ouro type alongside the checker diagnostic.
A uniquely located declaration also gets a one-based line and UTF-8 byte
column in the captured source.
The builder accepts up to 32 source files, 64 KiB each and 256 KiB in total.
If a nested import is missing or exceeds a source-collection limit, the
diagnostic shows the import path from the entry file to the failing source.
The source graphs of `std/bytes.ouro`, `std/crypto.ouro` and `std/jsonrpc.ouro`
fit the collection limits. Export signatures and supported primitives
still depend on the browser profile. For byte lists, use
`std/byte_validation.ouro` to validate octets,
`std/hex.ouro` to decode ASCII hex, or `std/leb128.ouro` to read an
unsigned LEB128 value.

To reduce the shipped Wasm size, add `--optimize-size` to
`ouro1 build FILE.ouro --target wasm32`. This selects Clang `-Oz` and
LLD `--strip-all`. The default is `-O2` with `--strip-debug`. Both modes
record the flags in the compiler receipt. Stripping removes internal symbol
names. With `--debug-map`, public export indices refer to the final Wasm.

Add `--debug-map` to the build command to write `debug-map.json` in the output
directory. For each public export, it records the name's zero-based, half-open
UTF-8 byte range in the captured Ouro source. It also records the one-based line
and UTF-8 byte column, the checked entry and C bridge names, and the Wasm export
name and function index. The map includes the source and module SHA-256 values.
A build with this option requires a unique public declaration and Wasm function
index for each mapped export. The owned-bytes profile maps the requested Ouro
name to `invoke_bytes`. Keep the map in the local build directory when packaging
an extension.

### Use an Ouro function in your extension

Copy `module.wasm`, `abi.json`, and `abi.mjs` from the build directory next to your popup's
JavaScript module. Keep your extension's own HTML and manifest. Its extension
page CSP needs `'wasm-unsafe-eval'` in `script-src` to compile local Wasm.
For example, the popup can call the checked `invert` export from the build above.

```js
import { compileBrowserModule, instantiateBrowserExports } from "./abi.mjs";

async function localAsset(name) {
  const response = await fetch(new URL(name, import.meta.url));
  if (!response.ok) throw new Error(`Failed to load ${name}`);
  return response;
}

const [schema, bytes] = await Promise.all([
  localAsset("abi.json").then(response => response.json()),
  localAsset("module.wasm").then(response => response.arrayBuffer()),
]);
const module = await compileBrowserModule(new Uint8Array(bytes));
const library = instantiateBrowserExports(schema, module);
try {
  document.querySelector("output").textContent = String(library.exports.invert(true));
} finally {
  library.close();
}
```

In a popup containing `<output></output>`, the module displays `false`.

### Pass bytes between Ouro and an extension

Use the owned-byte profile for a checked `List Nat -> List Nat` export.
The loader accepts one `Uint8Array` and returns a fresh `Uint8Array`.
Each side of the call has a 16 KiB limit. The result must contain values
from 0 through 255. An invalid element or oversized result fails the call.

```sh
sh scripts/ouro1.sh build tests/browser/checked_wasm_bytes.ouro --target wasm32 \
  --signature bytes --export increment_first --compiler "$OURO1_COMPILER" --llvm-bin "$LLVM_BIN" \
  --emscripten-root "$EMSCRIPTEN_ROOT" --wasm-opt "$WASM_OPT" --out _build/browser-bytes
```

Load the three files from this build with the same popup code above.
Call `library.exports.increment_first(Uint8Array.of(10, 0, 255))` to obtain
`Uint8Array.of(11, 0, 255)`. Later calls and writes to the input do not change
that result. Keep the loader from the same build with the Wasm module.

## Package a browser extension

The `app` packager combines a checked library with your own popup, background
module and local assets. The maximum example compares two unsigned 64-bit
integers in Ouro. Its popup sends the decimal strings to the background and
displays the returned value. [Application source](../samples/examples/browser_maximum/app/popup.mjs) ·
[Ouro export](../samples/examples/browser_maximum/maximum.ouro)

```sh
sample=samples/examples/browser_maximum
sh scripts/ouro1.sh build "$sample/maximum.ouro" --target wasm32 --abi "$sample/exports.json" \
  --compiler "$OURO1_COMPILER" --llvm-bin "$LLVM_BIN" --emscripten-root "$EMSCRIPTEN_ROOT" \
  --wasm-opt "$WASM_OPT" --out _build/browser-maximum
node scripts/browser_extension.mjs app chrome _build/browser-maximum "$sample/app" _build/maximum-chrome
node scripts/browser_extension.mjs app firefox _build/browser-maximum "$sample/app" _build/maximum-firefox
```

Each package needs a new output directory outside the library and application
directories. Its parent must already exist. The application directory contains
`popup.html`, `popup.mjs`, `background.mjs` and `app.json`. Set the extension
name and version in `app.json` and list any extra local assets there. For
example, `{"name":"Unsigned integer maximum","version":"1.0.0","assets":["popup.css"]}`
includes the popup stylesheet.

The packager verifies the compiler receipt, the ABI and the exact loader,
generates the Manifest V3 background entry for the selected browser, and records
the package hashes in `build.json`. This profile requests zero browser or host
permissions. The package's `manifest.json` is the browser manifest. Keep the
separate compiler receipt in `_build/browser-maximum` for
[browser checks](ci.md#checked-browser-wasm-build)
and the inventory command below.

Select `"adapters": ["dom"]` in `app.json` to use `bindTextForm` from
`./webextension/dom.mjs`. Pass a form, its named text inputs, its submit
button and its output element. The handler receives a frozen snapshot of the
input strings and returns a string or a promise of one. While it runs, the
button is disabled. The adapter writes the result or the supplied error text
as literal text. Call the returned function to remove the binding.
[Form example](../samples/examples/browser_maximum/app/popup.mjs)

To use the public WebCrypto provider or ordinary IndexedDB, select the
corresponding adapters in `app.json`. The packager includes the scheduler
automatically for either provider, or you can select `tasks` on its own.

```json
{
  "name": "Public digest",
  "version": "1.0",
  "adapters": ["crypto-provider", "storage"]
}
```

Import the selected modules from `./webextension/crypto-provider.mjs`,
`./webextension/storage.mjs` and `./webextension/tasks.mjs`. Create a
scheduler with `createTaskScheduler()`. Pass `scheduler.grant("Crypto")`
to `createPublicCryptoProvider` in its `authority` field. For
`createBrowserStorage`, pass `scheduler.grant("Storage")` and a database name.
`digestPublic`, `read` and `compareAndSwap` return task descriptions. Use
`start`, `join` and `closeTask` on the same scheduler. A completed
compare-and-swap can report a revision conflict. [Digest and storage example](../tests/browser/extension_host_conformance.mjs)

Register the message listener at background startup. Bind the allowed page and
the export name in the background module. The binding reuses its verified ABI
and compiled module until the background context closes. Each call checks its
inputs, creates a fresh Wasm instance and closes it after execution.
[Background module](../samples/examples/browser_maximum/app/background.mjs)

`requestExtensionCall(runtime, id, name, args)` sends a correlated request
from that page. Use a unique lowercase alphanumeric ID of up to 32 characters.
Pass 64-bit integers as canonical decimal strings and bytes as dense arrays
of octets. Calls accept up to 32 arguments and 16 KiB of octets in total.
A second request while the first is running receives `busy`. A lost message
channel rejects the pending request. The client can display the result with
`textContent`. The two contexts exchange independent public values.

To inventory an unsigned application package, run the SBOM command with
the original compiler receipt. Write its output outside the package.

```sh
node scripts/browser_extension.mjs sbom _build/maximum-chrome _build/browser-maximum/manifest.json \
  > _build/maximum-chrome.cdx.json
```

The command compares the actual files with the package receipt and the
library artifacts with the compiler receipt. It writes a CycloneDX 1.6
document to stdout on success. The document includes each shipped file's
SHA-256, the recorded build tools and available information on locked
dependencies. [Build and license inventory](build.md#browser-build-inventory)

## Browser extension probe

The experimental probe packages a trusted scalar or owned-byte WASM library and its ABI v1
schema as an unpacked Manifest V3 extension. It uses a service worker in Chrome
and an event page in Firefox. The package uses local assets and requests no
extension or host permissions.

Supply a probe JSON file with `export`, `arguments` and `result` fields.
Encode `u64` and `i64` as decimal strings, owned bytes as arrays of octets,
and `null` for a void result. Owned-byte packages require the compiler receipt.
The checked Bool fixture uses public values.

```json
{"export":"invert","arguments":[true],"result":false}
```

Package the output from the [browser library build](#browser-library-build)
with Node.js. The parent of each output directory must exist.

```sh
node scripts/browser_extension.mjs chrome _build/browser-bool/module.wasm _build/browser-bool/abi.json \
  tests/browser/checked_wasm_bool_probe.json _build/browser-chrome --compiler-receipt _build/browser-bool/manifest.json
node scripts/browser_extension.mjs firefox _build/browser-bool/module.wasm _build/browser-bool/abi.json \
  tests/browser/checked_wasm_bool_probe.json _build/browser-firefox --compiler-receipt _build/browser-bool/manifest.json
node --test tests/browser/webextension.test.mjs
```

The packager checks the WASM import and export surface and rejects a start
section. It copies the module and schema byte for byte and records SHA-256
digests of the bundled files in `build.json`. When packaging a checked Ouro
build, add `--compiler-receipt BUILD_DIR/manifest.json` to verify the module,
schema and recorded loader digests against the compiler's receipt. Keep it with the test
results.

Use **Load unpacked** in `chrome://extensions` for Chrome. In Firefox, use
**Load Temporary Add-on** in `about:debugging#/runtime/this-firefox` and select
the Firefox package's `manifest.json`. Open the toolbar popup. A test driver
can also open `webextension/probe.html` as a top-level extension page. The page
displays `PASS` when the export matches its expected result and the background
rejects a message with an unsupported version. A failed stage displays a
fixed error code. Record the full browser version, compiler build information
and `build.json` with actual browser results.

With Python Playwright and its Chromium build already available, run the
same popup and a service worker restart in a temporary browser profile.

```sh
python3 -B tests/browser/run_chromium_extension.py _build/browser-chrome _build/browser-bool/manifest.json
```

Use `--executable` to select an installed Chromium binary.

## Standalone native tools

On Windows x86-64, place `coil.exe` and its `ouro-native-build.exe` worker
in `_build/native`. Run these PowerShell commands from the repository root
to build the native tools and the compiler worker required for formatter writes.

```powershell
.\_build\native\coil.exe build tools/fmt.ouro --out _build/native/ouro-fmt.exe
.\_build\native\coil.exe build tools/fix/check_main.ouro --out _build/native/ouro-fix-check.exe
.\_build\native\coil.exe build tools/lsp.ouro --out _build/native/ouro-lsp.exe
.\_build\native\coil.exe build tools/pkg/main.ouro --out _build/native/ouro-pkg.exe
.\_build\native\coil.exe build tools/test/main.ouro --out _build/native/ouro-test.exe
.\_build\native\coil.exe build tools/native_toolchain.ouro --out _build/native/ouro-toolchain.exe
```

Invoke the formatter through `coil fmt` or `ouro-fmt.exe`. Formatter writes that
change source require the `ouro-fix-check.exe` compiler worker beside the
formatter. A missing worker prevents the write. The worker checks the complete
import closure, and accepted original units require an accepted candidate before
publication. Editor snippets rejected by the compiler retain the formatter's
existing token and fixpoint checks.

Use `coil lsp`, `coil pkg`, `coil test` or the standalone executables. On the
native path, the language server locates `ouro-native-build.exe` and `ouro-fmt.exe`
beside its loaded Windows image. The package verifier and test runner locate
`coil.exe` there. The subprocesses inherit the working directory and receive
literal arguments. A missing sibling, timeout, resource failure, or malformed
process result fails the operation.

Each child tree uses one CPU, 3072 MiB and 16 MiB per captured stream. The
provisional deadlines are 30 seconds for LSP checks, 10 seconds for formatting,
120 seconds per package source, 1800 seconds for a test check/build, 300 seconds
per test executable and 4000 seconds for the recursive runner probe. These
limits still need measurements with native tool workloads.
The native test policy laws check the exact deadlines and all resource fields.
Large deadlines use small Nat factors so C-host builds avoid deeply nested
constant constructors without changing those limits.

Native `coil` currently exposes `doctor`, `check`, `build`, `run`, `fmt`, `test`,
`lsp`, `pkg`, `analyze`, and `toolchain rebuild`.
Other tool dispatch and automatic tool builds are separate work. The retained
shell suites still prepare fixtures and check results. Native acceptance
must provision direct-PE candidates and their siblings before running those
assertions. A C-host candidate cannot exercise the bounded native process API.
Use `--native-tools DIR` in the [native acceptance suites](ci.md#native-tool-acceptance)
to test the provisioned tools.

### Hosted package and test wrappers

The hosted `ouro1 pkg` wrapper supplies `OURO_PKG_CHECK` when both that
variable and `OURO_TEST_CHECK` are empty or unset. The hosted `ouro1 test`
wrapper sets `OURO_TEST_CHECK` when it is empty or unset and also provides
defaults for `OURO_TEST_BUILD` and `OURO_HOSTED_COMPILER_WRAPPER` in that case.
With `OURO_TEST_CHECK` set, the runner uses the hosted C process interface for
test executables.

## Native successor rebuild

On Windows x86-64, run the following PowerShell commands from the repository
root with an accepted `ouro-native-build.exe` beside `ouro-toolchain.exe`.
Choose new output directories with existing parents. Keep source inputs and
their parent tree read-only, and prevent other processes from modifying the
command's snapshot, output, or parent paths while it runs.

```powershell
.\_build\native\ouro-toolchain.exe rebuild --source . --out _build/native-rebuild --stages 3 --no-cache
.\_build\native\coil.exe toolchain rebuild --source . --out _build/native-rebuild-next --stages 3 --no-cache
```

The command accepts exactly these options. It copies the complete ordered
import closure of `tools/native_build.ouro`, including that root and
`Ouro.seal`, into an owned snapshot. It refuses imports outside the declared
source root. Native handle-based resolution checks each source parent against
that root, and the bounded file reader refuses final reparse points. The
inventory retains logical relative paths and their order. The parent working
directory does not change. The command is subject to
time-of-check to time-of-use races if another process modifies these paths.

N1 is the fixed loaded-image sibling. N1 builds N2, then N2 builds N3 from the
same copied inputs and fixed native target, entry and fuel. Source, configuration
and producer bytes are checked before and after successful stages. The complete
unsigned N2/N3 images are compared, including padding and bytes after NUL.
The command uses no cache, prefix comparison or seed promotion. A successful
comparison prints only `NATIVE_REBUILD_COMPARE_OK`. Completed child streams, the ordered
inventory and policy are retained under the output directory. Failures leave
that owned directory for inspection and return nonzero.

The accepted snapshot is limited to 256 MiB in total. Discovery separately
limits each source file to 256 MiB. The file limits do not guarantee a
bound on total allocation.
Each complete image is limited to 512 MiB. Each child tree has its own
900-second deadline, 3072 MiB, one CPU and 16 MiB per captured stream, with empty
stdin. The pair therefore does not have a single 900-second deadline.
Malformed native path encoding and raw allocation or cleanup can still exit 73.
The four hosted overrides refused by native `coil test` are also refused here.
Provisioning and native N1 behavior remain prerequisites. Image inspection
and stage equality cannot establish the [native toolchain contract](design.md#native-toolchain-contract)
or isolated-host independence.

## Formatter

Preview formatted text on stdout, check a file without changing it or
write the result in place. Hosted `fmt` and `fix` resolve relative paths
from the caller's directory. Replace the sample path with your file.

```sh
sh scripts/ouro1.sh fmt samples/demo/01_hello.ouro
sh scripts/ouro1.sh fmt --check samples/demo/01_hello.ouro
sh scripts/ouro1.sh fmt --write samples/demo/01_hello.ouro
```

`--check` reports `path: needs formatting` on stderr and exits 1 if any
file differs. A successful write prints `formatted path` for each changed
file. Already formatted files produce no output in either mode.

For both `fmt` and `fix`, a directory argument selects the sorted `.ouro`
files beneath it. Discovery skips `_build`, `_cache`, `_opam`, `_tools`,
`.git`, and `node_modules`. Explicit files remain accepted regardless of
extension or skipped directory names. A directory with no selected sources
exits 1 with `path: no .ouro files` and does not write. Missing paths report
`path: no such file`. The tool processes other valid roots and exits 1.

The formatter normalizes line endings, tabs, trailing whitespace, match-arm
spacing, spaces around `|>`, and the final newline. It is intentionally a
conservative text formatter that preserves comments and hand-aligned
continuation lines.
Unknown options, conflicting write/check modes and mixed file/selftest modes
exit `2` before reading or changing source files.

`ouro-fmt --selftest --fixtures DIR --out DIR` runs the retained golden,
idempotence, multiline, write/refusal and tree-drift checks through Ouro-owned
worker orchestration. Each worker and each tree file runs in a separate process.
`--selftest-plan` keeps the shell orchestration used by `fmt_suite.sh`. That suite
retains its fixture preparation and host checks. It does not by itself exercise
the public `--selftest` orchestration.

For a flat comma call already spread across lines, with each argument and the
closing parenthesis on its own line, the formatter indents arguments two spaces
past the opening line and aligns the closing parenthesis. It preserves comments,
quoted text, line breaks, and the presence or absence of a trailing comma.
Nested groups and declaration parameter lists keep their existing layout.

## Autofixer

Preview the changes first. `--check` reports pending edits and suggestions
without writing. Use `--write` only after reviewing the preview. It replaces
the source in place and leaves suggestions that need review on stderr.
Directory selection follows the [formatter rules](#formatter).

```sh
sh scripts/ouro1.sh fix samples/demo/01_hello.ouro
sh scripts/ouro1.sh fix --check samples/demo/01_hello.ouro
sh scripts/ouro1.sh fix --write samples/demo/01_hello.ouro
```

`fix` applies mechanical lint fixes to a positional token stream until the
rules produce no changes. It preserves comments, string contents and
unaffected formatting. It leaves constructs that do not match a rule's
expected shape unchanged.

| Mode | Output and status |
| --- | --- |
| No mode flag | Print the corrected text on stdout. |
| `--check` | Report `path:line: rule: message` on stderr. Exit 1 for pending edits or suggestions that need review. |
| `--write` | Save automatic edits and print them on stdout. Report review suggestions on stderr. |

When the candidate differs from the input, `path (candidate):line` refers
to the rewritten and formatted text. Unknown options, conflicting modes
and mixed selftest/file modes exit 2 before reading or changing source
files. Use `--` before a filename that starts with a dash.

A prepared `ouro-fix` executable runs its rewrite rules directly, without
a Python wrapper or fallback. The former `scripts/syntax_quality_fix.py`
command is removed. Suites invoke the native binary with `--check`,
`--write`, and file arguments.

Every preview/check and each automatic transformation class requires compiler
verification. [Safe rewrites](quality.md#precision-and-safe-rewrites) own
staging, replacement, recovery, and refusal conditions.

| Rule | Publication applicability |
| --- | --- |
| `dup-import` | automatic only for the identical path and alias, with trivia preserved |
| `do-bind` | automatic syntax canonicalization to `do let! x := action;` |
| `double-semi` | automatic removal of a redundant separator |
| `dead-let`, `identity-let` | review required to preserve binding identity and evaluation |
| `list-literal`, `peano-literal` | review required to confirm constructor and provider identity |
| `unused-binder`, `unreachable-arm` | review required before renaming a binder or removing an arm |
| `import-alias`, `list-type`, `nonrec-fix` | review required for changes to APIs or name resolution |

Review proposals remain visible without changing source. Unknown rules,
conflicting edits, cycles, and reopened formatting fail. The
[Shed boundary](clippy_grade_firewall.md#fix-publication-and-convergence)
records remaining convergence limits.

## Enumeration list preview

The experimental [enumeration tool](../tools/enum_list.ouro) checks a named
list against the constructors of a type in the same file. It runs only on
request. Run it from the root of a stable, trusted checkout. On Windows
x86-64, use a current C host compiler and an existing
[native builder](#standalone-native-tools). Keep the build receipt beside
the tool and put the native reader in the same directory.

```powershell
python -B scripts/native_tool_build.py tools/enum_list.ouro _build/enum-list/ouro-enum-list.exe --compiler _build/c/ouro1 --fuel 200000
& _build/native/ouro-native-build.exe tools/enum_list/read_main.ouro _build/enum-list/ouro-enum-read.exe
& _build/enum-list/ouro-enum-list.exe --check tests/enum_list/families.ouro LintFamily lint_all_families
```

The [example](../tests/enum_list/families.ouro) reports `state=unchanged`.
To preview a repair, omit `--check` and select a copy with `LintFamStyle`
missing. Only the literal changes.

```diff
-[ LintFamLanguage, LintFamSemantic ]
+[ LintFamLanguage, LintFamStyle, LintFamSemantic ]
```

Select a public, nonempty inductive type with no parameters, indices or
constructor fields. The target must be an ordinary public definition after
the type, with an explicit `List` annotation and a flat constructor list.
Comments inside the literal prevent replacement. Correct lists keep their
original spelling and spacing.

The tool captures the root and its imports once. It checks the original
module, reads the accepted Core body before erasure and checks the list
representation, constructor family and order. A matching list needs no
second compilation. Every proposed edit goes through both checks again
with the same imports. The report uses half-open byte ranges.
The [consumer](../tests/enum_list/consumer.ouro) prints `language`, `style`
and `semantic` on separate lines. The [witnesses](../tests/enum_list/witness.ouro)
state that this particular list equals the handwritten order and contains
each value once. The [tests](../tests/enum_witness_tests.ouro) check the
proof dependencies before erasure. Comparing the handwritten order with
the declaration still requires the separate constructor check.

Preview never writes source files. A successful preview exits 0. With
`--check`, a stale list exits 1. Input or verification errors exit 2.
The reader checks the remaining byte budget on each open file before
allocating its contents. A request permits 512 files, 8 MiB of source,
256 constructors, 256 list entries and a 64 KiB edit. The compiler worker
has 480 seconds, 5,120 MiB, one CPU, 512 KiB of stdout and 16 KiB of
stderr. Each reader has 15 seconds and 1,024 MiB within this job. Process
failure, invalid replies and exceeded limits suppress the preview.
The job limits do not protect against a concurrent directory replacement
or a same-length rewrite.

The v2 report includes normalized input paths, the tool and compiler
identities recorded in the build receipt, the rule, limits, and one
reference per constructor to the source type's byte range. Each input
row uses the analyzer's FNV-1a variant with offset `0x14650fb0739d0383`.
`snapshot.sha256` covers the ordered rows joined by LF without a final
newline. `candidate.sha256` covers the entire proposed root. Input
fingerprints detect drift but provide no authentication. Preserve the
exact source files, including uncommitted imports, along with the tool,
reader and receipt. To replay, run the same command in the saved tree,
compare the reports and review the diff before applying it by hand.

### Generate a list and count

Use `--declare ROOT TYPE LIST COUNT` to preview a new list and a count
that calls `std/prelude.ouro`'s `length` on that list. Both names must
be fresh or name the exact generated pair following the type. The tool
checks the references and the computed count. It rejects conflicts,
forward references, cycles and incomplete pairs.

Use `--codec ROOT TYPE LIST COUNT PREFIX` to generate the pair and three
functions under rule `enum-codec-and-fold.v1`. The root must provide the
standard `String`, `prim_string_eq`, `Maybe` and `foldr` names.
`PREFIX_serialize` returns the exact constructor spelling.
`PREFIX_parse` matches it case-sensitively and returns `Nothing` for an
unknown name. `PREFIX_fold A step initial` folds the list from the right
in declaration order. Given the exact pair, the preview adds just these
functions. A partial block, a name conflict or a changed function fails
verification. The tool leaves the file untouched.

The [analyzer table](../tools/analyze/host.ouro) contains ordinary Ouro
definitions. Building it requires no generator. After adding a rule,
update the list, serializer and parser together, or preview a fresh block
on a copy with the old block removed. Review the diff and run the codec
check on the resulting file. The script below repeats generation in two
clean trees and runs the [consumer](../tests/enum_list/analyzer_consumer.ouro)
against expected names and numbers. It also checks import drift, a changed
label, reordered functions and a list shortened from 19 to 18 entries.

```powershell
& _build/enum-list/ouro-enum-list.exe tools/analyze/host.ouro AnalyzeRule analyzer_rule_values
& _build/enum-list/ouro-enum-list.exe --check --declare tools/analyze/host.ouro AnalyzeRule analyzer_rule_values analyzer_rule_count
& _build/enum-list/ouro-enum-list.exe --check --codec tools/analyze/host.ouro AnalyzeRule analyzer_rule_values analyzer_rule_count analyzer_rule
python -B scripts/enum_list_check.py --tool _build/enum-list/ouro-enum-list.exe --builder _build/native/ouro-native-build.exe
```

## Analyzer and linter

```sh
sh scripts/ouro1.sh analyze --strict
sh scripts/ouro1.sh lint --deny --profile project std samples
sh scripts/ouro1.sh lint --family language samples/demo/01_hello.ouro
```

`analyze --strict` runs the base repository policy checks for architecture,
suppressions, and the strict format subset. API surface checking uses its
baseline. Dead code and trust graph checks require their own flags. Structured
families parse source with the compiler frontend. Select individual families
such as `--enable-cfg` or `--enable-taint`, or select a family set such as
`--enable-strict`. The bounded driver runs structured checks per file. Global
base-runner modes can hold the selected files in one process and have separate
scope limits.
[Analyzer flags and family sets](../tools/analyze/README.md#flags-and-family-sets) ·
[Bounded execution](../tools/analyze/README.md#bounded-execution)

`lint` runs language, style, and semantic checks over Ouro source. Language
and style checks use per-file processes. The semantic worker handles batches
in bounded sessions. Directory discovery has no file-size cutoff, and a
failed child process or memory exhaustion fails the command.
[Shed session lifetime](clippy_grade_firewall.md#session-lifetime-boundary)

Within one language check, different import spellings can reuse a file's
scanned imports and public names. The worker reads each new path and verifies
the canonical path and exact source bytes before reuse. It resolves relative
imports and selectors from the original spelling, so aliases stay local to
each import. A failed read or malformed import still fails the check.

An explicit `--family` selection in the hosted launcher prepares only the
workers that the selected families need. Semantic lint also prepares its
structural worker. Runs with all families and prepared CI runs use the complete
bundle.

`lint --shard N/M` partitions the completed, deduplicated native inventory
in its stable order. Shard 1 receives the first file, shard 2 the second, and
so on cyclically. Run all shards over the same roots and source revision to
cover the complete inventory. Each selected file retains all requested families.
Indices satisfy `1 <= N <= M <= 128`. Invalid or empty shard selections fail.
Both tools prune build and dependency directories during discovery. The analyzer
defaults to `std`, `compiler`, `tools/analyze`, and `samples`. Give an explicit
scope and `--include-fixtures` to include analyzer diagnostic fixtures. The
precision suite verifies their expected findings.

The analyzer and linter are quality tools. They do not establish compiler
acceptance. See [Quality tools](quality.md).

The repository structural gate is
`python3 scripts/strict_quality_firewall.py --structural`. It extends the existing
firewall with clone groups, wrappers, dead-code checks, recognized legacy
fallbacks, and cross-language candidates. See
[the rule and classification contract](quality.md#repository-structural-gate).

## User tests

For closed natural-number observations, the hosted
[`test --why` command](research/optimization_contracts.md#explain-a-disagreement)
can compare a reference module or ask for judgments.

Run a single test from the checkout root with the hosted launcher.

```sh
sh scripts/ouro1.sh test samples/examples/test_demo.ouro
```

Name a file explicitly or give a directory to discover `*_test.ouro`
files. The runner checks each file. A definition named `main`, an
`@entry` comment naming `main`, or a sibling `.golden` file requests
execution. The program must export `main` and exit successfully.
A golden file supplies the expected stdout. The runner
strips carriage returns from both texts before comparing them. Other files
receive a type check. See [the example](../samples/examples/test_demo.ouro)
and [test helpers](../std/test.ouro).

On Windows x86-64, provision `coil.exe`, its checked build backend, and the
standalone test runner before running these PowerShell examples.
[Standalone native tools](#standalone-native-tools)

```powershell
.\_build\native\coil.exe test samples/examples/test_demo.ouro
.\_build\native\coil.exe test --out _build/native/user-tests path/to/test-directory
.\_build\native\ouro-test.exe samples/examples/test_demo.ouro
.\_build\native\ouro-test.exe path/to/test-directory
```

Native [`coil test` dispatch](#native-tool-dispatch) runs `ouro-test.exe`.
The runner validates options, discovers files and handles manifests and
`--native-suite` inventories.

This public native command refuses a hosted override returned by `prim_env_get`
for `OURO_TEST_CHECK`, `OURO_TEST_BUILD`, `OURO_PKG_CHECK` or
`OURO_HOSTED_COMPILER_WRAPPER`, reporting the first key in that order and exiting
1 before launching the runner. The standalone hosted runner keeps its existing
compatibility behavior. `OURO_TEST_OUT` and the runner's output and report
settings retain their meanings.

The hosted `ouro1 test` wrapper keeps successful tool-build logs in
`_build/c/ouro-test.build.log`. Failed builds print their complete diagnostics.
An ordinary failing test reports `FAIL run <path>` and `test: failed`, with
exit status 1.

With no input, `ouro-test.exe` discovers `*_test.ouro` below the current
directory. It sorts directory entries and preserves input-root order,
duplicate roots and explicitly named files. Discovery excludes `_build`,
`_cache`, `_opam`, `_tools`, `.git`, `bad`, `future`, `fixtures` and `bench`.
Unknown or incomplete long options, including `--out` without a directory,
print usage and exit 2. `--out DIR` selects the native binary directory.
The default is `OURO_TEST_OUT` or `_build/ouro_test` when unset. If discovery
finds no tests, the runner prints `test: no tests found` and exits 1.
An unreadable or exhausted native inventory fails explicitly. Native checks and
builds use sibling `coil.exe` and pass fixture stdin through bounded capture.

The hosted wrapper forwards paths and options to the same runner. Quote
shell arguments that contain spaces or wildcard characters. Repository-owned
check batches use the same native tool in strict manifest mode.

```sh
python3 scripts/anvil.py manifest --prefix=IMP.,ERGO.,REC. \
  --out=_build/surface_suite --label=SURFACE_SUITE
```

Repository and compiler tests use additional suites documented in
[Contributing](../CONTRIBUTING.md). The retained `ouro1-test` suite row
restarts the loaded standalone runner on its success fixture and requires
`test: ok`. Public `coil test` dispatch needs its own loaded-image, argv,
hosted-override refusal and full runner execution probes. The standalone row
does not establish them.
For an explicit manifest, `--root` defaults to its containing directory.
The native formatter, fixer, documentation, lint, and test selftests receive
generated inputs from [Anvil](ouro_smith.md). The suite wrappers prepare
those inputs before invoking the native assertions.

## Documentation generator

For a preview, set `--out` explicitly. The default destination is the
committed `docs/api/` directory. Each write replaces the index with one for
just the supplied modules, even when the directory contains other pages.

```sh
sh scripts/ouro1.sh doc --out _build/api std/io.ouro
sh scripts/ouro1.sh doc --check --out _build/api std/io.ouro
```

The first command writes the module page `std_io.md` and the index
`README.md`. Each page links back to the index and reports the number of
declarations found in that file. The second command compares both files
with the expected text without rewriting them. `--files-from LIST`
appends one source path per nonempty line to the positional inputs. A missing
source or unreadable list fails the command.

The [CLI](../tools/doc.ouro) and LSP share a
[line-based scanner](../tools/doc/model.ouro). Start each declaration at
column one. Put `--` comments immediately above it, without a blank line.
Separate the module introduction from the first declaration with a blank
line. The scanner omits markers such as `-- @entry`. It extracts source
signatures without typechecking or following imports. For example, the
[practical module](api/std_practical.md) imports helpers but declares none.

Run `sh scripts/doc_suite.sh` for the [generator self-tests](../tools/doc/selftest.ouro)
and the complete committed reference. If the shared scanner changes, also
run `sh scripts/lsp_suite.sh` for hover and symbol lookup. Follow the
[API regeneration procedure](build.md#regenerate-the-api-reference) when
changing the published pages.

## Repository gates and CI runner

Use the [validation matrix](ci.md#validation-matrix) to select a focused check.
The [local profiles](ci.md#local-profiles) define the combined checks, and
[native repository gates](native_repo_gates.md) describe the native inventory
and migration boundary.

## Core toolchain performance evidence

The timing runner, before/after comparison, and report interpretation live in
[CI performance evidence](ci.md#performance-evidence). Build receipts and cache
freshness are documented in [Build and bootstrap](build.md#cache-model).

## Packages

Use the [package guide](pkg.md#commands) for `coil`/`ouro1 pkg` commands,
local registries, installation, locks, and verification.

## Language server

The experimental server speaks the Language Server Protocol (LSP) over
standard input and output. Start it from an editor or another LSP client.
The server waits for framed requests. For VS Code, follow the
[extension setup](../editors/vscode/README.md#toolchain).

### Native Windows server

On Windows x86-64, provision `coil.exe`, `ouro-native-build.exe`,
`ouro-lsp.exe`, and `ouro-fmt.exe` before starting the server. Run these
commands from the workspace root, with the tools at `_build/native` and
an existing `_build` directory for formatting. [Standalone native tools](#standalone-native-tools)

```powershell
$env:OURO_ROOT = (Get-Location).Path
.\_build\native\coil.exe lsp
```

### Hosted language server

Use the [source-build prerequisites](getting_started.md#requirements).
From the checkout root, build both executables and set the hosted checker
and formatter paths in the environment inherited by the client. This is
the configuration used by the [hosted LSP suite](../scripts/lsp_suite.sh).

```sh
sh scripts/build_tool.sh tools/lsp.ouro _build/tools/ouro-lsp
sh scripts/build_tool.sh tools/fmt.ouro _build/tools/ouro-fmt
export OURO_HOSTED_COMPILER_WRAPPER="$PWD/scripts/ouro1.sh"
export OURO_HOSTED_FMT="$PWD/_build/tools/ouro-fmt"
```

Use the actual executable names, including `.exe` on Windows. The client
must pass the absolute checkout path as `OURO_ROOT` to `ouro-lsp` and
provide `sh` on `PATH`. The VS Code extension sets `OURO_ROOT` from its
selected folder. Leave `OURO_TEST_CHECK` and `OURO_PKG_CHECK` unset.
The server checks them in that order before `OURO_HOSTED_COMPILER_WRAPPER`.
Switch to an environment without hosted overrides before running native
[`coil lsp`](#native-tool-dispatch).

### Requests and document updates

The server provides diagnostics, hover, definition lookup, completion,
document and workspace symbols, and document formatting. It uses full-text
document synchronization and refreshes open buffers on watched-file changes.

Positions use UTF-16 code units, including after Unicode string contents.
The server converts compiler byte columns before publishing diagnostics. Definition
and symbol URIs percent-encode path bytes so spaces, `%`, `#`, `?`, and Unicode
retain their file identity. Malformed JSON-RPC request envelopes receive
`Invalid Request` (`-32600`). Valid notifications receive no response.
Direct requests to `textDocument/prepareRename` and `textDocument/rename`
receive `Method not found` (`-32601`).

### Select a checked expression

The experimental Windows request `ouro/synthesize` uses an optional sibling
process. Build the [worker](../tools/lsp_synthesis_worker.ouro) with a C
host compiler and place it beside the language server.

```powershell
python -B scripts/native_tool_build.py tools/lsp_synthesis_worker.ouro _build/tools/ouro-synthesize.exe --compiler _build/c/ouro1 --fuel 200000
```

In an open document, select the entire `_` or `?name` in a definition
with an explicit result type. For example, the
selection in `def keep (A : Type) (x : A) : A := _;` starts at UTF-16
column 35 and ends at 36. The only candidate is `x`. Send the current
document URI, version and half-open range in the request parameters.

```json
{
  "textDocument": {"uri": "file:///C:/project/example.ouro", "version": 1},
  "range": {"start": {"line": 0, "character": 35}, "end": {"line": 0, "character": 36}}
}
```

The response echoes the document and range and supplies `status` and
`candidates`. Only `unique` and `ambiguous` offer edits. The client must
ask the user to select one and recheck the document version before editing.
`noSolution` means the supported search finished without a match.
Other outcomes are `stale`, `unsupported`, `budget` and
`rejected`. A compiler rejection includes its numeric code and detail.

The worker inspects a checked identity function in the original parameter
context. It follows the selected expression through a lambda, a `let` body,
an annotated initializer, a branch of a single-subject `match` or a positional
argument of a named function or constructor. For example, selecting
`?arg` in the following definition offers `(g x)`. The parentheses keep
the replacement inside the argument of `f`.

```ouro
def compose (A B C : Type) (f : B -> C) (g : A -> B) (x : A) : C := f ?arg;
```

Simple names and applications provide the types for these steps.
Match arms require a non-indexed constructor pattern with flat fields.
The worker checks the whole module and its imports for every replacement,
then compares the selected part of the checked body with the candidate.
Within a multi-file request it can [reuse preparation and parsing](architecture.md)
for unchanged modules.

The search tries local variables and matching nullary constructors first,
then other visible values, calls with one or two arguments and nested calls
such as `f (g x)`. It returns the first group with accepted candidates.
Earlier definitions and constructors in the root and public names from
direct imports can supply candidates. This includes renamed `exposing`
imports. Qualified names, private imports and ambiguous spellings are
excluded. If imported names exceed the search budget, the worker can still
offer a local solution. An unsuccessful local search then reports `budget`.

In files with directives or records, the worker uses the compiler's
source map to locate the selected hole and its result annotation.
Both must correspond to original source text. A hole inside a macro
invocation is outside the supported selection.

The selected path supports up to 31 steps and eight enclosing binders.
The search considers up to 32 names, 128 intermediate applications and
4,096 type comparisons per layer. It checks at most eight complete
substitutions. A candidate can contain seven names and occupy 256 bytes.
The worker accepts up to 32 modules, 64 KiB per module and 512 KiB total. The server bounds
the process to 30 seconds and 3,072 MiB. Normal compiler checks still
reject an unresolved goal. The request never writes to the workspace.

### Navigation and completion

Type `#` to request completions for [source directives](syntax.md#source-directives)
and local macros. Hover shows the directive syntax or macro signature.
Macros stay in the defining file. The server indexes declarations generated
by `#reflect` and `#derive` and points definition requests back to the
directive. For example, `level_parse` leads to `#derive Level as level;`.
These suggestions use source expansion and can appear before checking finishes.

Hover and definition lookup follow direct module aliases and renamed
`exposing` imports. A qualified reference uses the member's original name.
When an ordinary reference may refer to a local binder, or several imported
declarations share the name, lookup can return `null`. Identifier text
inside comments and literals has no definition.

Completion keeps name-prefix suggestions. In a direct top-level definition
with a simple explicit result type, such as `def value : Choice := Re`, it also
suggests matching nullary constructors from a local, non-parameterized
`inductive Choice` declaration. This editor hint does not infer types in nested
expressions or resolve constructors from imports. Complex constructor
signatures and families with more than 256 arms keep ordinary prefix completion.

The native server sends the original paths and text of open documents to the
sibling `ouro-native-build.exe` in a bounded check request. The checker uses
those buffers wherever they appear in the import closure. It reads closed
dependencies from disk. An edit or close clears previously published
diagnostics for open documents that may depend on that file. Those documents
receive fresh results at their next check or watched-file refresh. A
publication includes the checked document version when the client provides
one. The server ignores a change older than or equal to the retained version.
A full edit over the source byte limit makes that open document unavailable.
Checks that reach it fail until the client sends a valid newer edit or closes it.

The native checker reports `OURO-META-001` through `OURO-META-005` at
the original directive location when it can identify the source uniquely.
If an import fails, the importing document receives a check failure naming
the dependency. The server converts source byte positions to UTF-16 columns
in the affected document. Each check starts a separate process.

The server waits for each checker or formatter response before reading its
next request. Native checks and formatting use the
[child process limits](#standalone-native-tools). Missing checker
tools or check process failures produce diagnostics. A formatter failure
returns a `null` result.

The hosted compatibility checker rewrites import paths for its scratch file
and maps reported coordinates back to the original buffer. It publishes
`TOOL_ERROR` when a reachable open dependency has unsaved bytes.

Hover, definition, and completion can reuse a file's declarations and import
spellings when the path and source bytes match a cached entry. A workspace
symbol request can share those entries across open documents within the
request. The server uses the open buffer for each document, authorizes import
paths again, and reads the imported files from disk. The cache retains at most
64 entries, with a cost limit per entry for text and rows.

### Workspace paths and limits

For a Windows workspace on a UNC share, the server reads and emits URIs of
the form `file://server/share/path`. A remote file URI must identify the
workspace share.

The explicitly configured `OURO_ROOT` is the authorization boundary for
file URIs, imports, diagnostics, formatting and symbol indexing. Imports
resolve relative to the importing document. The server rejects absolute
imports, non-file URIs, file links and reparse points, and resolved paths
outside the root.

Protocol frames are limited to 1 MiB, one retained document
to 512 KiB, and all open document text to 2 MiB. A checker snapshot holds up
to 512 documents, with a 16 MiB encoded limit. Formatting and hosted checks
use exclusive scratch files under the root's existing `_build` directory
and remove them after the child command completes. A hosted check that cannot
create or write scratch publishes `TOOL_ERROR`. A formatting scratch failure
returns a `null` result.

## VS Code

The extension's installation, build, and settings are in the
[VS Code guide](../editors/vscode/README.md). The server protocol and
capabilities are described [above](#language-server).

## Building standalone tools

To build a C-hosted tool, run `sh scripts/build_tool.sh ENTRY.ouro OUTPUT [FUEL]`
from a POSIX-compatible shell. Relative entry and output paths start at
the caller's directory. The default fuel is 60000. The default
`OURO_BUILD_TOOL_MODE=native` uses the [C bootstrap](build.md#entry-points)
and host compiler. For direct Windows PE builds with `coil.exe`, see
[standalone native tools](#standalone-native-tools). See [Anvil](ouro_smith.md)
for generated tool properties and replay commands.

## Text-file statistics

`tools/lines.ouro` reports line, byte, empty-line, and non-empty-line counts.
LF and CRLF both end a line. The byte count includes the full line ending.

```sh
sh scripts/build_tool.sh tools/lines.ouro _build/tools/ouro-lines
_build/tools/ouro-lines --summary --ext .ouro --contains 'import' samples/demo
```

`--summary` omits per-file rows. `--contains TEXT` counts lines containing
the text. Directory searches include `.ouro`, `.md`, `.py`, `.sh`, `.c` and
`.h` by default. Explicit files can have any extension. `--ext EXT` filters
both. If a directory walk is incomplete, the command prints the reason and
path to stderr and exits with status 1. Run `sh scripts/lines_suite.sh`
for the text-file statistics suite.
