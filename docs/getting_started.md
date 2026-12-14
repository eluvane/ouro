# Getting started

Build Ouro from the checked-in bootstrap inputs, check a module, and
evaluate `add four two` on the build host. The optional
[native program exercise](#run-a-native-program) requires a host that can
run Windows x86-64 executables.

## Requirements

Use a POSIX-compatible shell with Python 3.10 or later (3.12 recommended)
and a GCC-compatible C compiler available as `cc` or `gcc`. Use Git to
clone the repository. The [bootstrap inputs](build.md#pinned-recovery-inputs)
are in the checkout, so the build can run offline.

Linux and macOS provide a POSIX shell. On Windows, use WSL with a Linux C
compiler or Git Bash with a Windows C compiler such as MinGW-w64. Use the
same shell and toolchain for the build and the exercises. The shell scripts
look for `python3` and then `python`. Set `PYTHON` to an interpreter path to
override that choice. OCaml, opam and Dune are unnecessary.

The bootstrap rejects an effective memory budget below 3,072 MiB. To limit
parallel work, add `--jobs 1` to the bootstrap command. See
[worker and memory limits](build.md#bootstrap-workers-and-memory).

## Build the bootstrap toolchain

If you need a checkout, use network access to clone the source into `ouro/`.

```sh
git clone https://github.com/eluvane/ouro.git
cd ouro
```

Run the build from the repository root. Use that directory for the remaining
commands. The default configuration writes build outputs to `_build/` and
cache data to `_cache/ouro/`.

```sh
sh scripts/bootstrap.sh
```

A successful build exits with status 0 and reports `BUILD: OK` at normal
verbosity. The driver installs the compiler at `_build/c/ouro1` by default.
Use `scripts/ouro1.sh` for the following commands. It prepares additional
tools, including the import collector, on first use. If the wrapper cannot
find the compiler, check the [output directory settings](build.md#configuration)
with `sh scripts/ouro1.sh config show`.

## Check a module

Check the [natural numbers module](../samples/tutorial/02_nat.ouro) without
running it.

```sh
sh scripts/ouro1.sh check samples/tutorial/02_nat.ouro
```

`check` prints `CHECK_OK` on stdout when the module and its imports pass
typechecking. Import paths are relative to the importing file. To inspect
dependency order, run the collector on a module with imports.

```sh
sh scripts/ouro1.sh collect samples/demo/01_hello.ouro
```

The entry file comes last. If collection fails, check the paths and look
for an import cycle. If typechecking fails, keep the diagnostic on stderr,
including any `OURO-*` code, with the input and command.

## Evaluate an expression

Use a writable source directory. The wrapper creates a temporary file beside
the [addition example](../samples/examples/nat.ouro), then compiles the
checked program to C, links it with the host runtime and runs it.

```sh
sh scripts/ouro1.sh eval samples/examples/nat.ouro --print four
sh scripts/ouro1.sh eval samples/examples/nat.ouro --eval 'add four two'
```

`--print` selects the declaration `four`. `--eval` evaluates an expression
in the same module. Expect these values on stdout, in order.

```text
S (S (S (S Z))) : Nat
S (S (S (S (S (S Z))))) : Nat
```

The result type defaults to `Nat`. Pass `--type TYPE` for another type. The
`EVAL_BACKEND` line goes to stderr. See [check and evaluate](tooling.md#check-and-evaluate)
for the difference between evaluation and typechecking.

## Run a native program

On a host that cannot run Windows executables, try the
[C-hosted program examples](practical_programs.md#runnable-examples).

The [hello demo](../samples/demo/01_hello.ouro) declares `main : IO Unit`
to run standard-library IO actions. The import below assumes the demo's
location in `samples/demo/`. See the
[native declaration reference](syntax.md#experimental-native-declarations)
for the supported managed entry types.

```ouro
import "../../std/io.ouro";

-- @entry main
def main : IO Unit :=
  do println "hello";
      exit 0
```

In a POSIX-compatible shell that can execute Windows x86-64 PE files, build
the program to `_build/native/01_hello.exe` and run it.

```sh
sh scripts/ouro1.sh build samples/demo/01_hello.ouro
./_build/native/01_hello.exe
```

To build and execute it in one command, use `run`. The wrapper prints the
path to `_build/native/run/01_hello.exe` on stdout before the program runs.

```sh
sh scripts/ouro1.sh run samples/demo/01_hello.ouro
```

The program prints [`hello`](../samples/demo/01_hello.golden). To capture
only that line, run the executable directly as shown above. The
[echo demos](../samples/demo/README.md) also read one line from stdin.
See the [native build command reference](tooling.md#native-program-compile)
for target and output options.

## Format, test, and document code

Use `--out` for a local documentation preview. Without it, `doc` writes
to the [committed API directory](tooling.md#documentation-generator) and
replaces its index with one for the supplied modules.

```sh
sh scripts/ouro1.sh fmt --check samples/demo/01_hello.ouro
sh scripts/ouro1.sh test samples/examples/test_demo.ouro
sh scripts/ouro1.sh doc --out _build/api std/io.ouro
```

The formatter checks the file without rewriting it. The test runner checks,
builds and runs [two assertions](../samples/examples/test_demo.ouro) and
ends a successful run with `test: ok`. The last command writes a local
preview of the IO API under `_build/api/`.

The repository also provides analyzers, a linter, a local package manager, an
experimental language server, and a VS Code extension. See
[Tooling](tooling.md), including the [documentation generator](tooling.md#documentation-generator),
and [Packages](pkg.md).

## Learn the language

Continue with the [tutorial sequence](../samples/tutorial/README.md),
[syntax reference](syntax.md), the
[example gallery](../samples/examples/README.md), and the generated
[standard-library API](api/README.md).

## Compiler checking development

For compiler work, read [Compiler checking](kernel_design.md) and use the
focused checks in [CI](ci.md#local-profiles).
