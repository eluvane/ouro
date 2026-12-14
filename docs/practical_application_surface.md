# Build and use the sample data CLI

[`ouro-app-surface`](../tools/app_surface.ouro) validates and minifies JSON,
selects CSV columns, reads configuration, scans directories and runs `echo`.
Use the repository fixtures to compare stdout, stderr and exit status.

The CLI uses input paths directly. Choose files and a scan root you intend
to read. [Workspace path validation](#safety-model) is a separate helper.
JSON validation checks syntax only. See [data limits](#data-limits) before
trying other inputs.

## Build and run

Use a POSIX-compatible shell in the repository root with the
[bootstrap toolchain available](getting_started.md#build-the-bootstrap-toolchain).

```sh
sh scripts/build_tool.sh tools/app_surface.ouro _build/tools/ouro-app-surface
./_build/tools/ouro-app-surface --help
```

The help command prints the command list and exits with status 0.

### Validate JSON and inspect configuration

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
Both write to stdout and leave the input file unchanged.

```sh
./_build/tools/ouro-app-surface json minify samples/examples/browser_maximum/exports.json
./_build/tools/ouro-app-surface config normalize samples/examples/app_config.kv
```

### Select and project CSV columns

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

### Scan files and capture a process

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

### Interpret failures

| Condition | Stream and diagnostic | Exit status |
| --- | --- | --- |
| Usage error or typed file-read error | stderr, `error:` and a diagnostic | 1 |
| Invalid JSON passed to `json validate` | stdout, JSON report with `"pass":false` and `"message":"invalid_json"` | 1 |
| Invalid JSON passed to `json minify` | stderr, `error: invalid json` | 1 |
| Incomplete `fs scan` | stdout, JSON report identifying a truncated, unreadable, or unsafe path | 1 |
| Completed `run echo` | stdout, JSON process report | The reported child status |

## Writing a similar tool

The entry point handles arguments, IO and exit status.
[`tools/app_surface_lib.ouro`](../tools/app_surface_lib.ouro) builds reports
and implements the transformations. JSON minification, CSV selection and
TSV projection return `Either AppSurfaceError String`. The CLI renders errors
with `app_surface_error_message`.

Use [`std/cli.ouro`](practical_stdlib.md#cli-arguments) for typed arguments,
[`std/fsx.ouro`](practical_stdlib.md#filesystem-workspace-and-config) for checked
file operations, and the [JSON and CSV helpers](practical_stdlib.md#json-csv-and-tables)
for parsed data.

## Safety model

The CLI reads the paths supplied to its JSON, CSV, and config commands
through `fsx_read_text`. `fs scan` uses `fs_walk_checked` from the supplied
root and reports truncation, unreadable entries, and unsafe paths.

The application tests exercise `app_path_within_workspace` separately from
the CLI. That helper rejects absolute paths and lexical `..` escapes before
joining a path to a workspace root.

Process execution uses a program and an argument list through the
[command specification](practical_stdlib.md#process-runners-and-command-workflows).

## Data limits

Both JSON commands use `parse_json` to check syntax. They do not validate
a schema or apply the explicit byte and work limits of `parse_json_checked`.
Each CSV record occupies one input line. Configuration uses line-based
`key=value` entries. See the supported
[JSON and CSV formats](practical_stdlib.md#json-csv-and-tables) and
[config format](practical_stdlib.md#filesystem-workspace-and-config).

## Acceptance checks

From the repository root, run the generated standard-library application
case and the application helper tests with the bootstrap toolchain.

```sh
python3 scripts/anvil.py replay --layer surface --seed 1 --case stdlib_application
sh scripts/ouro1.sh test tests/practical_application_surface_tests.ouro
```

These checks exercise [the application helpers](../tests/practical_application_surface_tests.ouro).
Use the [CLI examples](#build-and-run) to check argument handling, streams,
and exit status separately.
