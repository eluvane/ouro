# Effects and IO

The compiler lowers supported effects and handlers to Core, then checks the
complete declaration closure. The standard library and runtime adapters
provide console, filesystem, process, clock, and other host operations.

## IO programs

An IO program declares [`main : IO Unit`](getting_started.md#run-a-native-program).
The compiler lowers [`do` and `let!`](syntax.md#io-and-do) through the IO
representation. The typechecker remains pure.

## Runtime surface

`std/string_prims.ouro` declares `String` and its checked string intrinsics.
`std/runtime.ouro` imports those declarations and defines the checked stream,
exit, argument, environment, clock, filesystem, temporary-file, and process
intrinsics. [Trusted computing base](tcb.md)

Use these standard-library modules for higher-level operations.

- `std/io.ouro` for console IO, arguments, environment variables, time, exit,
  and child processes;
- `std/fs.ouro` for files and directories;
- `std/async.ouro` for the current sequential sleep helper;
- `std/http.ouro` for HTTP message handling and the native Windows POST helper.

Programs built with `scripts/build_tool.sh` link the C runtime and IO host under
`runtime/`.

### Console streams and exit

The experimental Windows native path preserves exact stdout/stderr bytes,
including NUL, and performs no newline conversion. Writes and exit remain
deferred actions when stored or passed as values. A write, staging-allocation,
or cleanup failure terminates with status 73. Native `flush` is a deferred
no-op because these writes are synchronous; native `exit` accepts a Nat
through 4294967295 and uses status 73 when conversion overflows. The
transitional C host retains its existing text-stream and exit behavior.

Native `readLine` and `readBytes` are reusable deferred actions. `readLine`
consumes through LF or at most 8,191 bytes, removing only LF and retaining
CR. Bytes beyond that limit remain for the next read. `readBytes n` waits
for `n` bytes or EOF; a short result means EOF. Neither action reads ahead,
and `readBytes 0` returns an empty string without inspecting stdin. Native
input preserves NUL and other byte values. The transitional C byte reader
also packs the actual byte count, including embedded NUL; its line reader
still uses the text String bridge. C byte-read limits and allocation/stream
failure reporting retain their legacy behavior. Native count overflow, invalid handles, OS
errors, allocation failure, and failed staging cleanup terminate with
status 73. The existing `IO String` signatures remain unchanged.

### Clock, arguments, and environment

Native `now` reads UTC on each execution of the action and returns decimal
Unix-epoch milliseconds rounded down, including negative values before 1970.
It uses the Windows 8+ precise wall clock; allocation, query, and cleanup
failures terminate with status 73. Wall time is not a monotonic interval clock.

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
failed closes with status 73. An empty String therefore denotes a successful
empty read. C writes return Unit only after a successful direct open,
complete byte transfer and close. A null converted path, an open/preparation
failure, a failed or short transfer, and a failed close terminate with
status 73. Failed transfers still attempt to close the file and can leave a
prefix or a truncated file. The C writer uses one transfer and does not
promise native positive-partial retries. Publishers still verify staged
bytes before replacing an existing output.

The separate deferred `ouro.fs.read_file_status` operation returns ordinary
`Pair Nat String`: zero carries exactly the captured file length, including
all binary bytes; a nonzero status carries an empty body. Native statuses
retain the full Win32 error; the transitional C host uses errno. Positive
partial reads retry. Native EOF before the captured length is reached returns
`ERROR_HANDLE_EOF` (38); any earlier prefix is discarded. This still does
not provide an atomic snapshot. `fs_read_checked` retains its existing
precheck errors and maps later OS open, length and read failures to
`FsOperationFailed "read OS status=..." path`. Native and Windows C paths
reject malformed UTF-8; other C hosts retain byte-path fopen rules. Path
validation, compiler storage/progress guards, allocation exhaustion and failed close/release
remain terminal status 73. Cleanup attempts every owned release; a cleanup
failure dominates the recoverable read error. Legacy `fs_read` and writes
keep their preceding contracts.
The raw status channel does not distinguish provider validation from an OS
verdict: for example, code 87 can originate from either. A nonzero code
remains a failure and never supplies a partial body.

### Source file replacement

`ouro.fs.replace_file source stage backup` is a separate deferred three-path
operation. It returns zero only after publication; nonzero retains the OS
error. Native path conversion, allocation and cleanup retain the fatal status
73 contract. The checked `fs_replace_file` wrapper rejects empty paths with
`FsReplaceFailed 87` before conversion on both backends. All paths must
designate distinct ordinary, single-link files on one
volume, and backup must be an empty private reservation. It flushes and closes
the candidate before replacement. It never falls back to copying into the
source or deleting the source first.

On Windows, `ReplaceFileW` runs with neither ACL nor merge errors ignored. The
adapter checks source/stage owner and primary-group equality, and prepares the
source attributes on the stage. Creation time, the DACL and its inheritance
protection, and existing named streams follow the Windows replacement contract.
Supported attribute bits are hidden, system, archive, normal, temporary and
not-content-indexed. Read-only, reparse, sparse, compressed, encrypted, offline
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
Temporary-file and process-capture lowering also have native runtime owners;
the compiler producer and compatibility launchers remain host-bound.

### Child processes

`prim_process_capture` returns an exit code and separate stdout/stderr strings
as `Pair Nat (Pair String String)`. `prim_proc_exec` wraps that checked action
into the existing `ProcResult`, preserving `proc_exec` consumers. Reusing a
stored action launches another child. Child execution does not inherit the
caller's stdin; this API has no timeout or cancellation argument. The
transitional C Windows adapter retains its private-directory command launcher.
The typed scientific examples build their execution-evidence layer on this API.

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

Bounded captured processes use a native Windows Job for the child tree. The
capture limits require a positive finite timeout, a positive memory cap, one
CPU, and explicit stdout/stderr byte caps; zero byte caps require empty
streams. The `_with_input` actions send an exact binary stdin String. A
completed nonzero child exit is a result, while timeout, OS or cleanup failure,
observed memory violation, and overflow are typed failures. Overflow never
returns truncated success.

The owner waits for the contained tree to stop before reading private capture
files, with a separate five-second cleanup budget. Captures are flushed before
measuring their length and removed on close. The execution timeout begins at
launch; argument/input preparation and filesystem IO are not separately
bounded. The cap measures aggregate committed Job memory rather than resident
memory. Windows may not deliver a memory event for every denied allocation,
so absence of an event is not complete resource attribution. The Windows C
host uses a narrow adapter with the same typed reply contract; the POSIX C
host returns OS status 120 without launching a child. There is no streaming
pipeline or separate cancellation token.

### Bounded capture with a child directory

The separate `ouro.process.capture_bounded_at` action adds a literal child cwd
between argv and the existing request. Its request and tagged reply retain the
bounded-capture representation. The checked `_at` APIs reject empty, relative,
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

The repository includes a narrow one-shot handler subset using `effect`,
`perform`, and `handle`. It exists to exercise parsing, lowering, and checked
examples; it is not a complete algebraic-effects system.

Examples live in:

- `samples/tutorial/06_effects.ouro`;
- `samples/examples/effect_demo.ouro`;
- `samples/examples/effect_ask_handler.ouro`;
- `samples/examples/effect_nested_ask.ouro`;
- `samples/examples/effect_ask_io.ouro`.

Check a sample with:

```sh
sh scripts/ouro1.sh check samples/tutorial/06_effects.ouro
```

The current implementation does not promise effect rows, multi-shot
continuations, general handler composition, or a stable public handler syntax.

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

`std/http_server.ouro` exposes `http_serve_loopback` for executables built by
`scripts/build_tool.sh` on the C path. The checked host action can bind only
IPv4 `127.0.0.1`. The program chooses a port (`0` asks the OS for one) and a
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

Loopback limits reachability, not identity. Do not use this example to expose
secrets or privileged operations. The [validate-http example](practical_stdlib.md#http-messages-and-requests)
shows how to run and test the service.

## Trust boundary

The [trusted computing base](tcb.md#outside-the-checker) defines what checking
establishes and which host operations remain outside it.
