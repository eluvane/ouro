# Practical Ouro programs

Build a program for the C host and compare its output with a checked-in
fixture. Start with [stdin](#count-text-from-stdin), a
[configuration file](#look-up-keys-in-a-file) or a
[numeric report](#sum-numeric-fields). These programs use small inputs
within the [standard-library limits](practical_stdlib.md#current-limits).

## Runnable examples

After [building the toolchain](getting_started.md#build-the-bootstrap-toolchain),
run these commands from the repository root in a POSIX-compatible shell.
`scripts/build_tool.sh` builds an executable for the current C host.

### Count text from stdin

[`io_word_count.ouro`](../samples/examples/io_word_count.ouro) reads stdin
with `read_all` and counts bytes, lines, and words. Use small inputs within the
[stdin read limit](practical_stdlib.md#linedata-processors).

```sh
sh scripts/build_tool.sh samples/examples/io_word_count.ouro _build/tools/io_word_count
./_build/tools/io_word_count < samples/examples/io_word_count.stdin
```

With the [committed input](../samples/examples/io_word_count.stdin), expect
these three lines on stdout.

```text
bytes=37
lines=2
words=7
```

### Look up keys in a file

[`file_kv_lookup.ouro`](../samples/examples/file_kv_lookup.ouro) opens
[`samples/examples/app_config.kv`](../samples/examples/app_config.kv)
relative to the working directory. It looks up three keys and prints
`missing` for the absent one. A failed read prints a diagnostic on stderr
and exits with status 1.

```sh
sh scripts/build_tool.sh samples/examples/file_kv_lookup.ouro _build/tools/file_kv_lookup
./_build/tools/file_kv_lookup
```

The successful run prints the following lines.

```text
mode=release
threads=4
missing=missing
```

### Sum numeric fields

[`workflow_stdin_report.ouro`](../samples/examples/workflow_stdin_report.ouro)
counts nonblank, noncomment lines, then parses whitespace-separated
`Nat` fields. The [fixture](../samples/examples/workflow_stdin_report.stdin)
includes `2 3` on one line and `bad` on another. Both lines contribute to
`kept`. Only the first contributes numbers.

```sh
sh scripts/build_tool.sh samples/examples/workflow_stdin_report.ouro _build/tools/workflow_stdin_report
./_build/tools/workflow_stdin_report < samples/examples/workflow_stdin_report.stdin
```

Compare stdout with [the expected report](../samples/examples/workflow_stdin_report.golden).

```text
kind=stdin-line-report
kept=4
values=4
sum=10
```

### Choose another program

Use the same build command with the source and output names changed.
The two workspace examples write to fixed locations under `_build/`.
Preserve any files you need in those directories before running them.

| Program | Inputs and behavior |
| --- | --- |
| [`practical_cli_file.ouro`](../samples/examples/practical_cli_file.ouro) | Pass `--upper samples/examples/app_config.kv` to print the file in uppercase. Omit `--upper` to copy its contents to stdout. |
| [`practical_stdin_aggregate.ouro`](../samples/examples/practical_stdin_aggregate.ouro) | Parse one `Nat` per line of stdin. Skip lines that fail to parse and report count, sum, minimum, maximum, and floor mean. |
| [`practical_config_report.ouro`](../samples/examples/practical_config_report.ouro) | Pass a config path. Missing `name`, `limit`, and `enabled` default to `unknown`, `0`, and `false`. Malformed numeric and boolean values also use the defaults. |
| [`workflow_json_table_transform.ouro`](../samples/examples/workflow_json_table_transform.ouro) | Read embedded JSON values and count CSV rows with `status=ok`. |
| [`workflow_process_runner.ouro`](../samples/examples/workflow_process_runner.ouro) | Run `echo ouro` and report its stdout or a process error. |
| [`workflow_validation_report.ouro`](../samples/examples/workflow_validation_report.ouro) | Report two deliberate validation failures together and exit 0. |
| [`workflow_workspace_tool.ouro`](../samples/examples/workflow_workspace_tool.ouro) | Write and copy a file in `_build/workflow_workspace_tool/`. |
| [`workflow_config_transform.ouro`](../samples/examples/workflow_config_transform.ouro) | Write a config and input file, then prefix the data lines in `_build/workflow_config_transform/`. |

The [example gallery](../samples/examples/README.md) indexes the other
samples. The [application walkthrough](practical_application_surface.md)
combines JSON, CSV, configuration, file, and process operations in one CLI.

## How the sample suite checks these programs

The [sample registry](../tools/test/sample_cases.ouro) selects the three
`practical_*` programs for typechecking. The [sample suite](ci.md#validation-matrix)
also builds and runs each of the six `workflow_*` programs, checks its exit
status, and compares stdout with the committed `.golden` file.

See [Anvil](ouro_smith.md) for generated properties and the
[API regeneration procedure](build.md#regenerate-the-api-reference) for
signature checks.

## Current limits

These examples process small, bounded inputs. The
[standard-library limits](practical_stdlib.md#current-limits) and
[runtime contract](effects_design.md#runtime-surface) define the underlying
behavior.
