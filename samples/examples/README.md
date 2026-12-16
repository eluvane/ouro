# Example gallery

To run a first example, [evaluate an addition](../../README.md#quick-start).
For examples that read input or launch a process, follow the
[C host instructions](../../docs/practical_programs.md#runnable-examples).
The [tutorial](../tutorial/README.md) introduces the language in six lessons.

## Core language

- [`nat.ouro`](nat.ouro) — inductive natural numbers and structural addition.
- [`list.ouro`](list.ouro) — polymorphic lists.
- [`string_demo.ouro`](string_demo.ouro) — string operations.
- [`effect_ask_io.ouro`](effect_ask_io.ouro) and the other `effect_*` examples
  — [experimental one-shot handlers](../../docs/effects_design.md#experimental-handlers).

## IO and data

- [`io_hello.ouro`](io_hello.ouro) — console output.
- [`io_echo.ouro`](io_echo.ouro) — stdin and stdout.
- [`io_word_count.ouro`](io_word_count.ouro) — bytes, lines, and words from stdin.
- [`io_file_stats.ouro`](io_file_stats.ouro) — checked file reads and text statistics.
- [`io_copy_file.ouro`](io_copy_file.ouro) — write, copy, and read back files under
  `_build/ouro_samples/io_copy/`. Check the printed status of each operation.
- [`io_grep_lines.ouro`](io_grep_lines.ouro) — stdin line filtering.
- [`file_kv_lookup.ouro`](file_kv_lookup.ouro) — checked file reads and key lookup.
- [`csv_demo.ouro`](csv_demo.ouro) — CSV parsing and output.
- [`json_demo.ouro`](json_demo.ouro) — JSON parsing and output.
- [`cli_argv_env.ouro`](cli_argv_env.ouro) — arguments and environment variables.

## Inputs and expected output

The [sample registry](../../tools/test/sample_cases.ouro) selects which
programs to check and which to build and run. For example, the suite feeds
[`io_grep_lines.stdin`](io_grep_lines.stdin) to [`io_grep_lines.ouro`](io_grep_lines.ouro)
and compares stdout with [`io_grep_lines.golden`](io_grep_lines.golden).
The filter keeps lines containing lowercase `ouro`.

See the [practical and workflow programs](../../docs/practical_programs.md#runnable-examples)
for `practical_*` and `workflow_*` inputs, and the [application walkthrough](../../docs/practical_programs.md#build-and-use-the-sample-data-cli)
for a CLI that validates JSON, projects CSV columns and runs a child process.

## Libraries and tools

- [Browser extension](../../docs/tooling.md#package-a-browser-extension) — compare unsigned 64-bit integers from a Chrome or Firefox popup with a checked Ouro library.
- [`crypto_demo.ouro`](crypto_demo.ouro) — SHA-256 using runtime word operations.
- [`test_demo.ouro`](test_demo.ouro) — assertions for the [user test runner](../../docs/tooling.md#user-tests).

Regression-only programs live in `tests/`, including the practical and workflow
stdlib tests and rejected effect programs. Run them through the maintained test
and sample suites described in [CI](../../docs/ci.md).

## Examples outside the sample suite

`future/` contains sketches for syntax and synthesis.

[`net_client.ouro`](net_client.ouro) uses the
[Windows native HTTP transport](../../docs/effects_design.md#networking)
to POST to `http://127.0.0.1:8765/echo`. Supply a local server for that route.
The program prints the response body and ignores the status and reason.
