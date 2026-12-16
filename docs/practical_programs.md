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
samples. The [application walkthrough](#build-and-use-the-sample-data-cli)
combines JSON, CSV, configuration, file, and process operations in one CLI.

## How the sample suite checks these programs

The [sample registry](../tools/test/sample_cases.ouro) selects the three
`practical_*` programs for typechecking. The [sample suite](ci.md#validation-matrix)
also builds and runs each of the six `workflow_*` programs, checks its exit
status, and compares stdout with the committed `.golden` file.

See [Anvil](ouro_smith.md) for generated properties and the
[API regeneration procedure](build.md#regenerate-the-api-reference) for
signature checks.

## Build and use the sample data CLI

[`ouro-app-surface`](../tools/app_surface.ouro) validates and minifies JSON,
selects CSV columns, reads configuration, scans directories and runs `echo`.

### Build and run

From the repository root, build the CLI and list its commands.

```sh
sh scripts/build_tool.sh tools/app_surface.ouro _build/tools/ouro-app-surface
./_build/tools/ouro-app-surface --help
```

The help command prints the command list and exits with status 0.

#### Validate JSON and inspect configuration

Use the [browser example's export manifest](../samples/examples/browser_maximum/exports.json)
and the [sample configuration](../samples/examples/app_config.kv).

```sh
./_build/tools/ouro-app-surface json validate samples/examples/browser_maximum/exports.json
./_build/tools/ouro-app-surface config report samples/examples/app_config.kv
```

Each command prints one JSON object and exits 0 for these inputs.

```json
{"kind":"ouro.app_surface.json.validate","pass":true,"message":"valid_json"}
```

```json
{"kind":"ouro.app_surface.config.report","keys":3}
```

To print the data itself, use `json minify` or `config normalize`.
Both write the result to stdout.

```sh
./_build/tools/ouro-app-surface json minify samples/examples/browser_maximum/exports.json
./_build/tools/ouro-app-surface config normalize samples/examples/app_config.kv
```

#### Select and project CSV columns

The first command creates or replaces `_build/app-surface.csv`.

```sh
printf 'name,count\nalpha,2\nbeta,3\n' > _build/app-surface.csv
./_build/tools/ouro-app-surface csv report _build/app-surface.csv
./_build/tools/ouro-app-surface csv select _build/app-surface.csv count
./_build/tools/ouro-app-surface csv tsv _build/app-surface.csv name,count
```

`csv report` counts three rows including the header, two data rows, and two
columns. `csv select` prints `2` and `3` on separate lines. `csv tsv`
includes the header and separates fields with a tab.

Try a missing column to check the error path.

```sh
./_build/tools/ouro-app-surface csv select _build/app-surface.csv status
```

Expect `error: missing column: status` on stderr and exit status 1.
If a selected field contains a tab or line break, `csv tsv` reports the path
and projected row number on stderr and exits 1 before writing TSV. The
header counts as row 1.

#### Scan files and capture a process

For `run echo`, a POSIX C host looks up an external `echo` on `PATH`. The
Windows C host uses a POSIX shell, such as the one installed with Git for
Windows. Set `OURO_POSIX_SH` to its executable path if needed.

```sh
./_build/tools/ouro-app-surface fs scan std
./_build/tools/ouro-app-surface run echo ouro
```

`fs scan` reports the root and file count and exits 0 for a complete walk. `run echo`
reports the command, child exit status, and byte counts for both streams.
The captured text stays out of the report.

#### Interpret failures

| Condition | Stream and diagnostic | Exit status |
| --- | --- | --- |
| Usage error or typed file-read error | stderr, `error:` and a diagnostic | 1 |
| Invalid JSON passed to `json validate` | stdout, JSON report with `"pass":false` and `"message":"invalid_json"` | 1 |
| Invalid JSON passed to `json minify` | stderr, `error: invalid json` | 1 |
| Incomplete `fs scan` | stdout, JSON report identifying a truncated, unreadable, or unsafe path | 1 |
| Completed `run echo` | stdout, JSON process report | The reported child status |

### Writing a similar tool

The entry point handles arguments, IO and exit status.
[`tools/app_surface_lib.ouro`](../tools/app_surface_lib.ouro) builds reports
and implements the transformations. JSON minification, CSV selection and
TSV projection return `Either AppSurfaceError String`. The CLI renders errors
with `app_surface_error_message`.

Use [`std/cli.ouro`](practical_stdlib.md#cli-arguments) for typed arguments,
[`std/fsx.ouro`](practical_stdlib.md#filesystem-workspace-and-config) for checked
file operations, and the [JSON and CSV helpers](practical_stdlib.md#json-csv-and-tables)
for parsed data.

### Safety model

The CLI reads the paths supplied to its JSON, CSV, and config commands
through `fsx_read_text`. `fs scan` uses `fs_walk_checked` from the supplied
root and reports truncation, unreadable entries, and unsafe paths.

The application tests exercise `app_path_within_workspace` separately from
the CLI. That helper rejects absolute paths and lexical `..` escapes before
joining a path to a workspace root.

Process execution uses a program and an argument list through the
[command specification](practical_stdlib.md#process-runners-and-command-workflows).

### Data limits

Both JSON commands use `parse_json` for syntax validation only.
For explicit byte and work limits, use `parse_json_checked` in your own tool.
Each CSV record occupies one input line. Configuration uses line-based
`key=value` entries. See the supported
[JSON and CSV formats](practical_stdlib.md#json-csv-and-tables) and
[config format](practical_stdlib.md#filesystem-workspace-and-config).

### Acceptance checks

Run the generated standard-library application case and the helper tests.

```sh
python3 scripts/anvil.py replay --layer surface --seed 1 --case stdlib_application
sh scripts/ouro1.sh test tests/practical_application_surface_tests.ouro
```

The [helper tests](../tests/practical_application_surface_tests.ouro) cover
transformations and workspace paths. Run the [CLI examples](#build-and-run)
to check argument handling, streams, and exit status.

## Current limits

These examples process small, bounded inputs. The
[standard-library limits](practical_stdlib.md#current-limits) and
[runtime contract](effects_design.md#runtime-surface) define the underlying
behavior.
