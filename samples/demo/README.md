# Run the IO demos

Each demo defines `main : IO Unit`. The matching `.stdin` file supplies
input and the `.golden` file records expected stdout.

## Run the echo program

First [build and run the hello program](../../docs/getting_started.md#run-a-native-program).
Then use a POSIX-compatible shell in the repository root on Windows x86-64.
Run the executable directly to compare stdout. The
[hosted `run` command](../../docs/tooling.md#native-program-compile) also
prints the executable path.

```sh
sh scripts/ouro1.sh build samples/demo/02_io_echo.ouro
./_build/native/02_io_echo.exe < samples/demo/02_io_echo.stdin
```

[`02_io_echo.ouro`](02_io_echo.ouro) reads `alpha` and prints
[`echo=alpha`](02_io_echo.golden).

## Compare bindings and handlers

Use each program's own `.stdin` file when repeating the exercise.

| Program | Source of the value | Expected stdout |
| --- | --- | --- |
| [`03_do_bind.ouro`](03_do_bind.ouro) | `let!` binds the line read from stdin. | `line=alpha` |
| [`04_pure_handler.ouro`](04_pure_handler.ouro) | A handler with only a `pure` clause wraps the stdin action. | `handler=beta` |
| [`05_effect_handler.ouro`](05_effect_handler.ouro) | The `AskName` handler resumes with `"Ouro"`. | `hello Ouro` |

See the [native command reference](../../docs/tooling.md#native-program-compile)
for build and run options. Keep new demos small and use the
[current IO syntax](../../docs/syntax.md#io-and-do) except in fixtures
that intentionally cover legacy spelling.
