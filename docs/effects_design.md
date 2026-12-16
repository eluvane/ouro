# Effects and IO

An `IO A` value describes a host action that returns an `A` when run.
Checking a program validates the resulting Core declarations and their
imports without performing those actions.

- To sequence actions or handle a failure, start with [IO programs](#io-programs).
- For files, streams or processes, check the [runtime support for your host](#runtime-surface).
- For HTTP clients and loopback services, see [networking](#networking).
- For the restricted source rewrite behind `perform` and `handle`, see [experimental handlers](#experimental-handlers).

## IO programs

An IO program declares [`main : IO Unit`](getting_started.md#run-a-native-program).
In [`std/runtime.ouro`](../std/runtime.ouro), `IO A` is a transparent alias
of `Runtime A`. `io_pure A value` returns the value in an action. The
expression `io_bind A B action next` runs `action` and passes its result
to `next : A -> IO B` when the combined action executes.

[`do` and `let!`](syntax.md#io-and-do) express the same sequencing. An
ordinary `let` can store an action. Running that action twice performs
the operation twice. To reuse its result, bind the result once with
`let!`. For example, two executions of `readLine` consume successive
input, while printing a bound line twice needs only one read.

### Handling errors

For `IO (Either E A)`, `match!` executes one action and exposes either
the error or the value. In a source file at the repository root, this
program writes the contents of `README.md` to stdout. Run it from that
directory so that the host resolves the input path there.

```ouro
import "std/fs.ouro";

-- @entry main
def main : IO Unit :=
  match! fs_read_checked "README.md" with
  | Left error => do eprintln (fs_error_message error);
                     exit 1
  | Right contents => print contents
  end;
```

`Left` is a value. The error branch chooses to report it on stderr and
exit with status 1. An empty file yields `Right ""`. Some runtime failures,
such as failure to release raw storage after a native read, terminate the
process before either branch can run. Check the operation's failure
contract before relying on recovery.

## Runtime surface

Here **native** means the experimental Windows x86-64 managed backend.
The **C host** is the transitional runtime under `runtime/` used by
`scripts/build_tool.sh`. A checked declaration establishes the primitive's
identity and signature. Backend availability and runtime failures depend on
the selected host.

The C emitter selects host adapters by checked primitive binding. Applying
an ordinary function axiom in a standalone C program reports the global
name and exits with status 70.

| Task | Standard-library entry points | Runtime details |
| --- | --- | --- |
| Read and write streams | [`std/io.ouro`](../std/io.ouro) provides `readLine`, `print`, `println`, and `eprintln` | [Console streams and exit](#console-streams-and-exit) |
| Inspect the host | `argv`, `env_get`, and `now` in the same module | [Clock, arguments, and environment](#clock-arguments-and-environment) |
| Access files and directories | [`std/fs.ouro`](../std/fs.ouro) provides checked reads, writes, copies, and renames | [File IO](#file-reads-and-writes) · [Listing](#directory-queries-and-listing) · [Mutations](#filesystem-mutations-and-path-resolution) |
| Launch a command | `proc_exec` in `std/io.ouro` or the bounded runners in [`std/process.ouro`](../std/process.ouro) | [Child processes](#child-processes) · [Bounded capture](#bounded-capture) |
| Exchange HTTP messages | [`std/http.ouro`](../std/http.ouro) and [`std/http_server.ouro`](../std/http_server.ouro) | [Native POST](#networking) · [C loopback service](#inbound-loopback-service) |

[`std/string_prims.ouro`](../std/string_prims.ouro) declares `String` and
its checked intrinsics. `std/runtime.ouro` imports those declarations and
defines the stream, exit, argument, environment, clock, filesystem,
temporary-file, and process intrinsics.

Importing `std/io.ouro` also loads the checked Windows providers and
managed allocator through `std/runtime.ouro`, including on the C host.
The Win64 backend resolves these providers from the program's checked
modules. Code that only transforms text can import `std/string.ouro`.
Code that only composes actions can use `Runtime`, `runtime_pure`, and
`runtime_bind` from [the runtime types module](../runtime/native_types.ouro).

### Console streams and exit

The experimental Windows native path preserves exact stdout/stderr bytes,
including NUL, and performs no newline conversion. Writes and exit remain
deferred actions when stored or passed as values. A write, staging-allocation,
or cleanup failure terminates with status 73. Native `flush` is a deferred
no-op because these writes are synchronous; native `exit` accepts a Nat
through 4294967295 and uses status 73 when conversion overflows. The
transitional C host retains its existing text-stream and exit behavior.

Native `readLine` and `prim_stdin_read_bytes` are reusable deferred actions.
`readLine` consumes through LF or at most 8,191 bytes. It removes only LF
and retains CR. Bytes beyond that limit remain for the next read. An empty
result can mean an empty line or EOF.

`prim_stdin_read_bytes n` waits for `n` bytes or EOF. A short result means EOF.
Neither action reads ahead, and `prim_stdin_read_bytes 0` returns an empty
string without inspecting stdin. Native input preserves NUL and other byte
values. [`read_all`](practical_stdlib.md#linedata-processors) checks for EOF
at its read limit and exits with status 73 if more input remains.
`read_all_bounded` returns the collected bytes with an explicit end or limit
status and leaves the stream positioned after those bytes.

Native count overflow, invalid handles, OS errors, allocation failure,
and failed staging cleanup terminate with status 73.

The [C stream adapter](../runtime/ouro_io.c) uses `fgets` and `strlen`
for lines and `fputs` for output. An embedded NUL can truncate the text.
The byte reader packs the actual count from `fread`, including embedded
NUL. A read error exits with status 73, even after a partial read. A
request above `INT_MAX` or failure to allocate the read buffer exits with
status 70. A zero-byte request does not touch the stream.

### Clock, arguments, and environment

Native `now : IO String` reads UTC on each execution and returns decimal
Unix-epoch milliseconds rounded down, including negative values before 1970.
It uses the Windows 8+ precise wall clock. Allocation, query, and cleanup
failures terminate with status 73. Wall time is not a monotonic interval clock.

For a sequential Windows delay, [`std/async.ouro`](../std/async.ouro)
provides `sleep_s n` and `delay_then A n action`. Each execution waits
for `n` one-second intervals on the current thread. Zero skips the OS wait.
`delay_then` then runs the supplied action and preserves its result. These
helpers provide no scheduler or cancellation.

Native `argv` is a reusable deferred action. It retains `argv[0]`, order,
and empty arguments, converting Windows UTF-16 strictly to managed UTF-8
strings. Each argument scan permits at most 32,768 UTF-16 code-unit probes,
including the terminating NUL: at most 32,767 non-NUL code units. This is
a scan bound; the live Windows argv owner supplies the storage contract.

Native `env_get name` captures its name and reads the environment each
time the resulting action runs. A missing variable or empty name returns
`Nothing`; a present empty value returns `Just ""`. Lookup performs one
sizing query and one fill. Growth, shrinkage, disappearance between those
calls, a NUL in the name, malformed Unicode, or a host/conversion failure
terminates with status 73. A value changed to another of the same length
is the value observed by the fill; lookup provides no atomic snapshot.

The argument and environment adapters release owned raw buffers in reverse
allocation order. The argument adapter closes the argv table before freeing
its owner cell. Failed cleanup still attempts every remaining owned release
and terminates with status 73. Managed results and captured names remain GC
roots across raw calls.

### File reads and writes

Native `fs_read` and `fs_write` preserve all file-content bytes, including NUL
and non-UTF-8 bytes, without newline conversion. Paths are nonempty strict
UTF-8 with no embedded NUL and are passed to Windows as UTF-16. Construction
and partial application only capture arguments; each execution reopens the
file. A write replaces the file contents, including truncating an existing
file to zero bytes for an empty String. The opened final component must not
be a reparse point; this is checked before truncation.

Reading captures the opened file's size once and reads exactly that many
bytes, retrying positive partial transfers. Later growth is ignored; early
EOF or another read failure terminates with status 73. This does not provide
an atomic content snapshot. Writes also retry positive partial transfers;
a failed write can leave a prefix in the file. Invalid paths, open, size,
prepare, transfer, raw-allocation and cleanup failures terminate with status
73. Cleanup attempts to close the owned handle before releasing raw pages in
reverse order and attempts every remaining release even after an error. Managed results
and captured paths/content remain roots across raw calls. Shared managed-heap
exhaustion is process-terminal and is not intercepted by these local scopes.

The transitional C file host preserves file-content bytes by length, and
String equality compares the full byte sequence, including bytes after NUL.
Reads reject empty or NUL-containing paths, nonregular files, failed opens,
sizes beyond the packed String limit, seeks, allocation, incomplete reads and
failed closes with status 73. An empty `String` therefore denotes a successful
empty read.

C writes return `Unit` only after a successful direct open,
complete byte transfer and close. A null converted path, an open/preparation
failure, a failed or short transfer, and a failed close terminate with
status 73. Failed transfers still attempt to close the file and can leave a
prefix or a truncated file. The C writer uses one transfer and does not
promise native positive-partial retries. Publishers still verify staged
bytes before replacing an existing output.

#### Checked file operations

`fs_read_checked` first checks the path and file kind. It preserves those
errors and maps subsequent OS open, length, and read failures to
`FsOperationFailed "read OS status=..." path`. The deferred operation
`prim_fs_read_file_status` (registry key `ouro.fs.read_file_status`) supplies
a `Pair Nat String`. Status zero carries every byte of the captured length.
A nonzero status carries an empty body. Positive partial reads retry.
Native EOF before the captured length returns `ERROR_HANDLE_EOF` (38)
and discards the prefix.

Native statuses preserve the full Win32 error. A code can also come from
provider validation, so code 87 alone cannot identify its origin. The C
host uses `errno`. Native and Windows C paths reject malformed UTF-8.
Other C hosts use byte paths with `fopen`. Runtime path validation,
compiler storage and progress guards, allocation exhaustion, and failed
close or release remain terminal with status 73. Cleanup attempts every
owned release. A cleanup failure takes precedence over a recoverable read
error.

`fs_write_checked` rejects an empty path or a directory, attempts parent
creation, calls `fs_write`, then checks that the destination is a file.
It cannot turn a fatal write failure into `Left` or verify the written
bytes by checking the file kind. See the
[filesystem reference](practical_stdlib.md#filesystem-workspace-and-config)
for bounded reads and other checked wrappers.

### Source file replacement

[`std/fs_replace.ouro`](../std/fs_replace.ouro) provides
`fs_replace_file source stage backup`. It returns `FsReplaced` or
`FsReplaceFailed status` in IO. The wrapper rejects empty paths with
`FsReplaceFailed 87` before conversion on both backends. All three paths
must designate distinct ordinary, single-link files on one volume.
`backup` must be an empty private reservation.

The deferred intrinsic `prim_fs_replace_file` (registry key
`ouro.fs.replace_file`) flushes and closes the candidate before
replacement. It returns zero only after publication. A nonzero result
preserves the provider status. The operation never falls back to copying
into the source or deleting the source first. Native path conversion,
allocation, and cleanup failures remain fatal with status 73. Inspect all
three paths after a failure and verify the installed bytes before removing
the backup.

On Windows, `ReplaceFileW` runs with neither ACL nor merge errors ignored. The
adapter checks source/stage owner and primary-group equality, and prepares the
source attributes on the stage. Creation time, the DACL and its inheritance
protection, and existing named streams follow the Windows replacement contract.
Supported attribute bits are hidden, system, archive, normal, temporary and
not-content-indexed.

Read-only, reparse, sparse, compressed, encrypted, offline
and other unsupported attribute modes are refused. The DACL's auto-inherited
descriptor flag can be normalized by Windows while its ACEs and protection
remain unchanged. Owner/group descriptors are bounded to 256 bytes each;
unavailable or larger descriptors fail before publication.
The observer checks owner, primary group and DACL; SACL preservation is not
established by this contract and is not inferred from those checks.

With an explicit backup, Windows errors 1175/1176 retain the original source
name; error 1177 can leave it under the backup name. The Ouro source writer
checks the observed state and restores that backup only when the source is
absent or still contains the candidate. An unexpected or unreadable current
source is preserved, and the error names the retained recovery files. POSIX
host publication copies mode, owner, group and extended attributes, retaining
the original inode under a hard-link backup before rename. Metadata-copy or
precommit close failures leave the original path unchanged. Other platforms
without that implementation return an unsupported-operation error.

These operations do not lock out concurrent editors or provide an atomic
metadata/content snapshot. Candidate flush is not a directory durability
guarantee, and process termination can leave private stage/recovery files.
Callers must distinguish a completed replacement, a refused operation and a
state requiring recovery; ordinary artifact rename does not provide this
source-publication contract.

### Directory queries and listing

Native `fs_exists` and `fs_is_dir` query Win32 path attributes each time their
action executes. Empty paths, missing entries and ordinary query errors return
`False`. Existence uses query success; directory checks use the directory bit,
including on reparse points. A live or dangling directory junction therefore
reports `True` for both predicates. These are attribute queries and do not
provide the no-follow safety classification of `prim_fs_kind`.

Paths use strict UTF-8 with no embedded NUL. Invalid encoding, invalid raw
storage, allocation and cleanup failures terminate with status 73. Captured
paths and managed Bool results remain rooted across raw calls; all owned raw
pages are released. Following Win32, `file/` and `file\` return `False`, while
trailing separators on directories remain accepted. This differs from the
transitional C CRT's trailing-separator and NUL behavior. `prim_fs_kind` is the
no-follow classification: `0` for an empty path or OS query failure, `1` for a
file, `2` for a directory, and `3` for a reparse point. Malformed UTF-8,
embedded NUL, allocation and cleanup failures exit 73.

Native `fs_list` returns entry names, excluding only `.` and `..`. Names are
converted from bounded, terminated UTF-16 to UTF-8 without replacement. It
preserves the order reported by Windows; that order is unspecified. Callers
requiring a stable order must sort the returned names themselves. Construction
and aliases capture the path, and each action execution reads the directory
again. Earlier list results remain ordinary managed values across collection.

Both listing and `prim_fs_listable` first open the literal path with directory
list/read-attributes access and check the directory bit on that handle.
Listability returns False when this probe cannot establish an accessible
directory, including a missing path or a file. A successful probe returns True
for an empty directory. Listing appends a search wildcard, preserving a bare
drive's current-directory meaning (`I:*`). Only the first search's no-match
result may produce an empty list after the successful probe.
Subsequent iteration failures never return an empty or partial list.

Empty paths, embedded NUL and malformed UTF-8 arguments fail with status 73.
Listing also fails with 73 on probe/search errors or malformed returned names.
Raw-allocation and cleanup failures are fatal for both actions. A successful
probe handle is closed with CloseHandle before enumeration starts; every
successful search handle is closed with FindClose, including after conversion
or iteration failure. Cleanup then attempts all owned raw releases. Global
managed-heap exhaustion remains outside these local cleanup scopes.

The probe and enumeration are separate operations: a directory can change
between them or during iteration. This provides neither an atomic snapshot
nor a no-follow guarantee. The transitional C list host retains its prior
behavior: it prepends names, returns an empty list after an open failure,
ignores close status, and does not distinguish iteration errors from EOF.
Its listability probe still returns a Boolean from opendir success. These
hosts do not promise the same enumeration order or error handling.

### Filesystem mutations and path resolution

Native `fs_mkdir_p` attempts parent creation before the final directory;
`fs_remove` removes a file entry or an empty directory without enumerating
children. Empty paths do nothing. Their low-level Unit result does not
confirm success: ordinary OS errors return Unit, while invalid-parameter
status 87, malformed UTF-8/NUL, raw allocation and cleanup failures terminate
with status 73. Use `fs_mkdir_p_checked` and `fsx_remove_if_exists` to check the
postcondition. Parent creation may leave earlier directories after a later
failure; these operations provide neither rollback nor atomicity.

Native `fs_copy` invokes `CopyFileW` with overwrite enabled. It preserves
binary contents, including an empty source replacing a nonempty target.
Both paths must be nonempty strict UTF-8 with no NUL. Copy errors, invalid
parameters, conversion, raw allocation and cleanup failures terminate with
status 73. Copy follows Windows path behavior and does not apply the
`fs_write` final-component reparse guard. The low-level operation does not
create missing target parents; `fs_copy_checked` composes parent creation
and postcondition checks. It provides no atomic snapshot or rollback.

For all three operations, construction and partial application capture
arguments; a stored action performs new filesystem work on each execution.
Captured paths and results remain roots across raw calls. Cleanup attempts
every owned raw release in reverse order, including after an error. Windows
owns handles used internally by `CopyFileW`. Shared managed-heap exhaustion
is process-terminal and remains outside these local cleanup scopes. The
transitional C directory mutation host retains its silent failures and
narrow paths.

C copy streams binary data through a fixed buffer. It uses narrow paths
and rejects empty paths and embedded NUL. Path, open, transfer, and close
failures terminate with status 73. The adapter attempts to close both opened
streams and reports the first failure. A failed transfer can leave a partial
destination.

`prim_fs_rename source target` is a deferred same-volume replacement action
returning an OS status as `Nat`: zero is success. The Windows implementation
uses `MoveFileExW` with replacement enabled and without cross-volume copying
or delayed actions. A failed rename preserves the source and destination;
callers own any staging cleanup. `fs_rename_checked` adds path/file checks and
returns a typed error with the failed destination and OS status. It does not
create target parents.

Native rename uses strict UTF-8 paths and the existing fatal path-conversion
and cleanup contract. Its C-host adapter rejects empty paths and embedded NUL
with an explicit parameter error, converts Windows UTF-8 paths strictly to
UTF-16, and returns `GetLastError` after an OS refusal. On POSIX it uses
`rename` and `errno`, retaining the platform's byte-path semantics. Neither
adapter falls back to copy/delete or promises power-loss durability.

Native `prim_fs_realpath` captures its path and resolves it anew whenever the
action runs. It follows links and junctions, returns UTF-8 with forward
slashes, removes the Windows extended path prefix, and keeps UNC paths
starting with `//`. Empty paths and OS unavailability return an empty String.
Paths must be strict UTF-8 without NUL; malformed text, invalid raw storage,
raw allocation, incomplete conversion/fill and cleanup failures exit 73.

Resolution opens the target, performs one bounded sizing query and one fill,
and converts the complete result. Growth beyond that capacity fails without
returning partial text. The action attempts to close its handle and release
every owned conversion buffer, preserving the result as a managed root
during cleanup. Shared managed-heap exhaustion remains outside these local
cleanup scopes. Resolution provides no atomic filesystem snapshot; the
transitional C host retains its previous error and cleanup behavior.

### Temporary files

`prim_fs_temp_file` creates a private empty file and returns its unique
path. `prim_fs_temp_file_in directory` uses an existing directory supplied
by the caller. An empty path result signals failure. After success, the
caller owns removal of the file. The compiler producer and compatibility
launchers remain host-bound.

### Child processes

`proc_exec command arguments` returns an `IO ProcResult`. Inspect
`proc_code`, `proc_stdout`, and `proc_stderr` separately. Running a stored
action again launches another child. The child does not inherit stdin.
This API has no timeout or cancellation argument. For a finite budget, use
[bounded capture](#bounded-capture).

`prim_process_capture` returns the exit code and separate
stdout/stderr strings as `Pair Nat (Pair String String)`. `prim_proc_exec`
wraps that result in `ProcResult`. The transitional C Windows adapter uses
a private-directory command launcher. The typed scientific examples build
their execution evidence on this API.

`prim_process_inherit` is a separate deferred action with the checked result
`Pair Nat Nat`: OS error and child exit. The native owner inherits all three
standard handles, directory and environment, and preserves the complete U32
exit code after a successful wait. It retains a non-inheritable child job
handle with `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`; `PROC_THREAD_ATTRIBUTE_JOB_LIST`
attaches that job within `CreateProcessW`, before child execution. No new
console, process group, breakaway permission or Ctrl+C-ignore state is set.
The adapter closes the owned job and raw argument storage before returning.
The temporary C host returns `(120, 0)` when this action executes. Construction
and partial application do not create a child.

### Bounded capture

`process_run_captured_bounded limits command arguments` returns
`IO (Either ProcessCaptureError ProcessCaptureResult)`. The
`_with_input` variant takes an additional binary `String` for stdin.
The default input is empty. The checked wrapper validates
`ProcessCaptureLimitsOf timeout memory cpu output error` before launch.

| Field | Accepted values |
| --- | --- |
| `timeout` | 1 through `2^32 - 2` milliseconds |
| `memory` | 1 through `2^44 - 1` MiB |
| `cpu` | 1 |
| `output`, `error` | 0 through `2^64 - 48` bytes for each respective stream. Zero requires an empty stream. |

A nonzero child exit can still produce `Right`. Use
`process_capture_proc_result` to inspect the child result and
`process_capture_peak_bytes` for the measured peak. Invalid limits, timeout,
reported OS or cleanup errors, observed memory violations, output overflow,
and protocol errors produce `Left`. Overflow never returns truncated success.

Windows uses a Job to contain the child tree. The runtime waits for the
tree to stop before reading private capture files, with a separate
five-second cleanup budget. The runtime flushes capture files before
measuring their length and removes them on close. The execution timeout
begins at launch. Argument and input preparation and filesystem IO have
no separate time bound. The cap measures aggregate committed Job memory.
Windows can deny an allocation without reporting a memory event, so the
event count alone cannot establish resource use.

The Windows C host uses an adapter with the same typed reply contract.
The POSIX C host returns OS status 120 without launching a child. There
is no streaming pipeline or separate cancellation token.

### Bounded capture with a child directory

Use `process_run_captured_bounded_at limits directory command arguments`
to set the child's working directory. The lower-level intrinsic
`ouro.process.capture_bounded_at` places the directory between argv and the
request. Its request and tagged reply retain the bounded-capture
representation. The checked `_at` APIs reject empty, relative,
drive-relative, NUL-containing or malformed UTF-8 directories before launch;
valid input must be drive-rooted or have a double-backslash Windows prefix
(including UNC). The checked wrappers return
`IO (Either ProcessDirectoryError ProcessCaptureResult)` and wrap capture
failures in `ProcessDirectoryCapture`. Directory validation precedes limit
validation. Windows checks existence and access at launch.

The native owner stages an owned UTF-16 copy after argv and excludes it from
the child's arguments. The C host passes an owned wide copy to
`CreateProcessW`; neither adapter changes the parent's cwd. Each action
execution creates fresh ownership. Existing tree containment, stream caps,
full child exit codes and cleanup semantics apply. Existing native allocation,
storage and final close/release boundaries can still terminate with status 73.
Argument and cwd preparation remain outside the execution timeout. The POSIX C
host returns OS status 120. The analyzer owns its scheduling and validation.
[Native bounded analyzer](../tools/analyze/README.md#native-bounded-entry)

## Experimental handlers

The [tutorial](../samples/tutorial/06_effects.ouro) and the
[Ask example](../samples/examples/effect_ask_handler.ouro) declare one
operation with no arguments. The handler supplies a `String` at the
`perform Ask` expression. This version uses a repository-root import path.

```ouro
import "std/string_prims.ouro";

effect Ask : String;

def answer : String :=
  handle perform Ask with
  | Ask k => k "Ouro"
  | pure x => x
  end;
```

The compiler checks the clause against the declared result type `String`.
Each `perform Ask` calls that implementation in its lexical scope. The
`pure` clause receives the resulting string.

Check the original tutorial from the repository root.

```sh
sh scripts/ouro1.sh check samples/tutorial/06_effects.ouro
```

The supported rewrite has these limits.

- Use `effect Name where` for a group of operations. The
  [two-operation example](../samples/examples/effect_demo.ouro) handles
  `perform write (perform read (S Z))`. The clause `| write (n) k => k n`
  names the operation argument in parentheses and the continuation last.
- An operation clause takes one binder per declared argument and ends in
  a direct call `k value`. Give the continuation a distinct name and use
  it once. The checker validates the clause against the operation signature
  even when the computation never performs it. Each call checks every
  supplied argument, including arguments the clause ignores. Free names in
  the clause keep their scope at the handler.
- The [nested example](../samples/examples/effect_nested_ask.ouro) uses
  the nearest handler with a matching clause. Its inner `Ask` supplies
  `"inner"`.
- End the clauses with `| pure x => body`. The compiler binds `x` to
  the rewritten computation at the expected result type. For `IO Unit`,
  `x` is the action itself. The [IO example](../samples/examples/effect_ask_io.ouro)
  resumes three operations with writes and supplies a pure string for the
  final write. For an operation declared to return `IO A`, a `let!` runs
  the resumed action once and binds its payload, including when the payload is unused. A
  literal, ascribed value, and named value produce the same sequencing.
  A `let!` on a handled operation with a declared inductive or string
  result binds the value directly. For an opaque result, the ordinary
  IO bind must typecheck.
  A [pure-only handler](../samples/examples/io_handler_do_bind.ouro) can
  also return an existing IO action unchanged.

The [rewrite](../compiler/lower_rewrite.ouro) operates on source expressions.
The [declaration plan](../compiler/pipeline_check.ouro) represents operation
signatures as axioms. The checker validates the declarations and resulting
Core, including imports. A proof that reaches an unhandled operation depends
on its declared axiom. The source analyzer reports an unhandled `perform`
as `OURO-EFF003`. Strict proof-dependency checking rejects a witness that
reaches this axiom. A handled operation can supply a checked witness.
[Strict proof dependencies](tcb.md#emission-and-proof-dependencies)

The implementation provides no general effect-row checking,
multi-shot continuations, or arbitrary handler composition. The syntax is
experimental.

## Networking

`std/http.ouro` provides HTTP message codecs and `http_post`, backed by the
checked `prim_http_request` intrinsic (`ouro.http.post`). Native Windows
lowering calls WinHTTP directly; TLS certificate verification belongs to the
OS. Requests do not require `curl`, shell commands, or temporary body files.

The intrinsic returns the HTTP status, exact response bytes, and a transport
failure reason. Transport failures use status `0`; HTTP errors retain their
server status and body. `http_post` preserves these fields in `HttpResp` but
currently returns an empty response-header list. The transitional C host has
no outbound HTTP transport: executing its deferred action returns status `0`, an empty
body, and `HTTP transport unavailable in C host` as the reason.

This remains an experimental Windows runtime surface. Source wiring alone
does not establish native execution, portability, or isolated-host bootstrap.

### Inbound loopback service

`std/http_server.ouro` exposes
`http_serve_loopback port connections bound handler` for executables built
by `scripts/build_tool.sh` on the C path. The pure handler maps `HttpReq`
to `HttpResp`. The action returns `IO (Either HttpServeError Unit)`, with
distinct errors for invalid configuration, accept timeout, and transport
failure.

The checked host action can bind only IPv4 `127.0.0.1`. The program
chooses a port (`0` asks the OS for one) and a
budget of 1–1024 accepted connections. The bound-port callback runs before
the first accept. The host owns all sockets; it closes each connection before
accepting the next and closes the listener on return. A read action is usable
only during its connection callback and no socket value is exposed to Ouro.

The listener waits up to five seconds for each accept. Reads and writes share
a two-second deadline measured from acceptance. Each connection carries one
HTTP/1.1 request and at most one response. The request head is limited to
8192 bytes and the body to 4096 bytes; the rendered response is limited to
16384 bytes. The parser rejects `Transfer-Encoding` and duplicate
`Content-Length`. It closes incomplete connections without a response.
There is no TLS, keep-alive, chunked framing, or concurrent request handling.

Loopback restricts reachability. It does not authenticate callers.
Do not use this example to expose secrets or privileged operations.
The [validate-http example](practical_stdlib.md#http-messages-and-requests)
shows how to run and test the service.

## Trust boundary

The [pure checker](tcb.md#pure-dependency-closure) verifies primitive
identities and signatures. [Runtime calls](tcb.md#runtime-calls-and-filesystem-operations)
and [child process guarantees](tcb.md#child-process-guarantees) depend on
the host, the runtime implementation, and the behavior of the built artifact.
