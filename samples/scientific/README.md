# Typed external-tool execution

The runner accepts a typed invocation and returns either an error or
evidence that the process exited successfully and produced an output file.
Use a dedicated output path. The runner attempts to remove any existing file
there before launch.

## Flow

An invocation pairs typed inputs with a tool specification. The runner
checks the invocation, records the process result and checks the output
path. A stage can then use evidence of success to construct a typed output
with provenance.

| Module | Responsibility |
| --- | --- |
| [`identity.ouro`](identity.ouro) | Source, content, transformation, and derived-artifact identities |
| [`execution_evidence.ouro`](execution_evidence.ouro) | Process attempts and typed evidence of success |
| [`transformation.ouro`](transformation.ouro) | Invocation validation and transformation identity |
| [`external_tool.ouro`](external_tool.ouro) | Process execution and output checks |

The input and output parameters are type indices. Evidence produced for one
stage cannot be passed to a completion function for another stage without a
type error.

## Process boundary

The runner records the declared tool and version, ordered arguments and
parameters, environment and determinism declarations, input identities, output
contract, exit status, and stdout/stderr metadata.

After validating the invocation and attempting to clear the output path,
`runExternalTool` refuses to launch if
`fs_file_exists` still reports a file. After a successful exit, it checks
the path again. A file must be present to return `Right`. These checks
cannot establish who wrote the file if another process shares the path.

Match the returned `Either` before using the evidence. A zero value from
`externalToolErrorStatus` can mean that the tool never ran or that it exited
successfully but left no output. Use `externalToolErrorCode` to distinguish
the cases.

| Error code | Execution attempt available through `externalToolErrorAttempt` |
| --- | --- |
| `invalid_spec` or `output_preparation_failed` | None |
| `process_failed` | Exit status and stderr metadata. The runner substitutes empty stdout. |
| `expected_output_missing` | Exit status and metadata for both streams |

## Identity and reproducibility

`invocationTransformationIdentity` hashes the declared invocation with SHA-256.
The hash covers the ordered arguments, declared input identities and output
contract, including the output path. The derived artifact carries this
transformation identity and leaves its optional content digest absent.

`reproducibilityFor` marks the metadata complete only for a declared pinned
environment and deterministic tool. The runner cannot guarantee bit-for-bit
determinism, enforce the declared environment, or verify the executable version.

## Scope

This example does not inspect scientific file formats or prove scientific
correctness. Constructors remain public, so callers can construct evidence
directly. The type indices distinguish stages but cannot certify that a caller
used the runner.

Scheduling, isolation, caching and persistence are outside the runner's scope.

## Check the runner

After [building the toolchain](../../docs/getting_started.md#build-the-bootstrap-toolchain),
check the runner and its imports from the repository root in a POSIX-compatible
shell.

```sh
sh scripts/ouro1.sh check samples/scientific/external_tool.ouro
```

Expect `CHECK_OK`. The [module checker](../../docs/tooling.md#check-and-evaluate)
does not launch the external process. The [sample suite](../../docs/ci.md#validation-matrix)
checks these four library modules and runs the
[domain fixtures](../bioinformatics/README.md).
