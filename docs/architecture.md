# Compiler architecture

The frontend resolves imports and lowers source to Core. The checker
validates the ordered declarations before any backend emits code. A
successful check can cover a library with no executable entry point.

| Output | Path through the compiler |
| --- | --- |
| Host executable or browser library | [C extraction](#transitional-c-path), also used for bootstrap and evaluation |
| Windows x86-64 PE32+ | [Direct native backend](#direct-windows-backend) and [managed heap](#windows-heap-and-liveness) |
| Linux x86-64 ELF64 | [Experimental scalar subset](#experimental-linux-backend) |

Follow the [pipeline](#main-layers) to locate a stage, the
[systems inventory](#systems-contract-support) to trace a primitive to its
machine representation, or the [test map](#from-a-feature-to-its-tests)
to find fixtures. The [standalone toolchain contract](design.md#native-toolchain-contract)
defines release requirements.

## Main layers

```text
Root module and source files for its imports
  -> preprocessing, lexing and parsing -> Decl and Expr
  -> module resolution and dependency ordering
  -> desugaring and lowering -> Surface
  -> elaboration -> CoreTerm and ordered FileItem plan
  -> declaration and erasure checks -> CheckedProgram
       ├─ extraction -> JsIR -> C -> host executable or browser library
       ├─ native replay and lowering -> MIR -> Windows x86-64 PE32+
       └─ native replay and scalar lowering -> MIR -> Linux x86-64 ELF64
```

An ordinary `check` can stop at `CheckedProgram`. A build also needs a
supported entry point, operations and target ABI. To verify the resulting program's
behavior, run the artifact on the target. A cache hit or matching generated
files alone cannot establish that behavior.

## Source and frontend

[`scripts/ouro1.sh`](../scripts/ouro1.sh) wraps the hosted compiler.
[`scripts/coil.sh`](../scripts/coil.sh) exposes project commands and
`Ouro.seal` records project defaults and package identity. Both launchers
still use the transitional host build machinery.

The [source driver](../compiler/driver.ouro) connects the
[lexer](../compiler/lexer.ouro), parser, resolver and checker through the
[pipeline](../compiler/pipeline.ouro). `compile_checked_units` takes the
root path and a list of files, each represented by its path and source bytes.
`compile_checked_source` takes a single byte stream and has no
filesystem resolver. It rejects unresolved imports with code 92, even when
the module uses none of the imported names.

### Parsing and module scope

The frontend preprocesses import aliases and selectors, expands
[source directives](syntax.md#source-directives), then expands records
before lexing. The [import preprocessor](../compiler/preprocess_import.ouro) leaves
expression-level opens in place so the parser can delimit their scope.
With collector output the record preprocessor walks from dependencies to the
entry. It also accepts the reverse ordering used by in-memory drivers. The
parser interns names in the supplied unit order in both cases.
The [record preprocessor](../compiler/preprocess_record.ouro) records the
owner and member of generated qualified references. The resolver checks
these references against the file's imports. Raw code cannot supply the
internal qualification marker. See [canonical source](canonical_source.md)
for token positions, directive metadata and hash inputs.

The [directive dispatcher](../compiler/meta_dispatch.ouro) runs expression
macros before reflection and derivation. It then lifts closed expressions
into static definitions. It composes byte ranges between passes so errors
can refer to the original directive. Expansion reads the current source
unit and emits ordinary source. It cannot provide an accepted Core term.

The [incremental driver](../compiler/incremental_units.ouro) retains the
previous batch of prepared and parsed modules in memory. Start a session
with `empty_source_unit_cache` and pass the first result of
`compile_source_units_cached` to the next call. The other result has the
same type as `compile_checked_units_with_source_origins`.
Import preprocessing depends on the path and source bytes. Preparing a
module also depends on the incoming record registry. Parsing checks the
expanded bytes, source map, parser fuel and incoming intern tables.
`source_unit_cache_hits` reports how many units skipped preparation and
how many skipped parsing. Switching source map collection on or off
starts a fresh batch.

The [enumeration preview](tooling.md#enumeration-list-preview) requests
source maps for its original and candidate checks. For multi-file synthesis,
`compile_source_packet_cached` skips map collection and shares the batch
between the probe and substitutions. Both callers resolve imports and check
the full declaration plan for each candidate. The [edit checker](../compiler/edit_check.ouro)
uses the same preparation and parsing steps before its existing declaration
prefix check. Each worker discards the batch when it exits.

In a [native edit session](tooling.md#fast-checks-while-editing),
`check_units_in_session` retains the last successful source cache and
declaration history. With the same fuel, it compares the new resolved
items in order, including their bodies. At the first mismatch it rebuilds
the environment index from the matching prefix and checks the remaining
items. Success replaces the history, including any shortened tail.
Failure leaves the previous snapshot available for the next request.

The C-hosted multi-file frontend carries two spelling indexes across the units
in one compilation. Identifiers, string literals, source paths, and resolved
import paths extend the indexes and their ordered intern tables together.
Lexer callers that pass an `InternState` derive their indexes from its ordered
tables on each call. Both interfaces preserve assigned IDs and the first entry
for duplicate keys.

The [parser](../compiler/parser.ouro) shares the `parse_a.ouro` and
`parse_b.ouro` mode helpers and `parser_min.ouro` ABI with split bootstrap
compilation. Its dispatcher bounds recursive calls. The resulting
[syntax tree](../compiler/ast.ouro) uses `Decl` for declarations and `Expr`
for expressions.

The [module registry](../compiler/module_registry.ouro) assigns distinct
identities to colliding declarations and isolates imported declarations
when a selective import is reached. [Name resolution](../compiler/module_names.ouro)
respects lexical binders. A selective import filters the target's direct
declarations. A plain import inherits the target's visible names. Private
members remain local to the defining file, including generated record members.

Visibility controls which names a file can use. The
[import traversal](../compiler/import_resolve.ouro) still includes every
reached declaration and body. `resolve_imports_with_sources` records each
declaration's canonical unit ID. The final reversal puts dependencies before
their importers and restores source order within each unit.
`resolve_import_paths` uses the same graph walk to return only paths.
`resolve_imports_fuel` returns the ordered declarations without unit IDs.
The resolver uses one budget for the complete walk. A closed graph with
`E` reachable import occurrences takes `2E + 2` steps. Repeated imports
count toward this limit and each unit contributes its declarations once.
The default budget allows 262,144 import occurrences. The C host accepts
at most 512 `--unit` arguments. Callers can supply a smaller budget to
`resolve_imports_fuel`. The public `resolve_imports_cap` constant remains
256 for callers that use this explicit budget. Cycles, missing units and
exhaustion report the affected path and stop the traversal.

### Lowering and elaboration

The [declaration pipeline](../compiler/pipeline_support.ouro) desugars
matches, collects a lowering environment and rewrites declarations. The
[lowerer](../compiler/lower.ouro) uses the declared type as the expected
type when lowering a definition body to `Surface`. The
[elaborator](../compiler/surface_elaboration.ouro) converts local references
to de Bruijn indices in `CoreTerm`. Both representations live in
[`core.ouro`](../compiler/core.ouro).

The [plan builder](../compiler/pipeline_check.ouro) pairs bodies with their
signatures and adds the other declarations, including inductives, axioms,
effect operations, intrinsics, externs and representation requests. The
pipeline resolves literals in this ordered list of
[`FileItem` values](../compiler/file_check_model.ouro) before calling
`check_module`.

### Diagnostics and source locations

The [split frontend](../runtime/frontend_link.c) consumes the failure from
`compile_checked_from_decls_with_origin`. During preflight the compiler
tracks the failing declaration, its occurrence and the phase. It preserves
the original `CompError` without recompiling the declaration for diagnosis.
If preflight returns code 2 for a sufficiently deep set of bodies with no
holes, the pipeline can elaborate them directly. This clears the preliminary
failure and still requires full declaration checking.

The [lowering diagnostics](../compiler/pipeline_abi.ouro) distinguish three
causes at the root of a lowered expression.

- `OURO-LIST-001` covers an empty list without an expected type, a first
  element with no type hint or a placeholder in its hint, and an expected
  type that cannot be resolved to a list.
- `OURO-HOLE-001` identifies a direct named hole.
- `OURO-NUM-001` reports a numeric literal that does not fit the expected
  type or needs a compatible type annotation.

The renderer cannot infer these causes from an earlier list, a nested
failure, a discarded inference result or a later checker failure. A generic
lowering failure retains code 2 and its original detail.

`compile_checked_units_with_origin` returns the result and intern table.
The span remains `Nothing`. After rejection, the CLI can parse the original
bytes of the reported unit with token spans. For a type mismatch between two
parameterless inductive types, it can mark the argument of a direct call, a
typed `let` value, or a match branch and print both type names. It also marks
a nested named hole or an unknown name when the local scope establishes the
cause. Dependent types, aliases and incomplete scope retain the declaration
excerpt. Repeated-work errors can show both direct calls. Missing or ambiguous
source data leaves the diagnostic without an excerpt. This step does not run
the checker again. The single-input
`compile_checked_source_with_origin` takes no path and reports `<input>`.
The older diagnostic remapping APIs retain their own messages.

For original byte ranges, `compile_checked_units_with_source_origins`
also records the boundaries of record expansion, body rewrites and parsed
declarations, including visibility prefixes. A generated accessor inherits
the range of the original record. The [source map](canonical_source.md#source-mapping)
requires a unique match between a unit and a declaration slot. Ambiguity
leaves the range unknown. Lexing, parsing or resolution failures without a
declaration owner also lack a range. A separate `SourceOriginError` reports
malformed metadata while preserving the original result and intern table.

For Windows address lookup, the separate
[native debug entry](../compiler/native/source_debug.ouro)
`native_compile_units_auto_with_source_origins` joins those occurrences
with function origins from lowering and address ranges from PE emission.
It returns the image and the source map as separate results. Invalid map
metadata can leave a successful image available. The
[lookup functions](../compiler/native/source_debug_map.ouro) validate the
full range table before looking up a relative virtual address or a program
counter with its loaded image base. They distinguish a gap between functions,
a function with no known source, and a function with a whole-declaration
source range.

## Checking and checked data

The [declaration checker](../compiler/file_elab.ouro) checks each item in
the environment of accepted predecessors. `check_module` uses
`CheckSourceCore` and verifies that the plan includes all required names.
The pipeline then checks [execution erasure](../compiler/execution_erasure.ouro)
and looks up each requested body in the accepted definitions. A missing or
bodyless definition stops emission. See [compiler checking](kernel_design.md)
for the rules and typed failures and the [TCB](tcb.md#compiler-checking-boundary)
for the checker's pure dependencies.

When `fmt` or `fix` checks an edit, its worker checks the original and the
candidate in one process. It resolves each import closure and declaration
plan separately. With the same fuel, the [checker](../compiler/file_elab.ouro)
can resume after identical consecutive declarations at the start of the plans.
It checks the rest from the accepted prefix and verifies the required names
for the candidate. An extern ends prefix reuse. Both programs pass the usual
checks after declaration checking. The worker discards the saved entries
when it exits.

Before returning a checked program, the pipeline checks the selected bodies
for [repeated work](../compiler/repeated_work.ouro). The check follows
strict arguments, nested expressions and successive `let` bindings. Each
branch, lambda and recursive body starts a separate search. A local alias
keeps the identity of its binding. Shadowed variables have distinct identities.

The check covers fully applied calls to computing definitions with data
results, including `USize`, and selected pure string operations. It compares
resolved callees and simple arguments, including at least one local variable.
It follows up to eight direct forwarding calls, substituting the arguments
at each step. It skips partial applications, external calls and actions
that return `Runtime`. The first match stops compilation with
[`OURO-WORK-001`](tooling.md#check-and-evaluate). Error 66 carries the
callee ID. Source diagnostics also identify the enclosing definition.

[`CheckedProgram`](../compiler/checked_program.ouro) holds the intern tables,
the accepted environment entries and an ordered list of named Core bodies.
The [diagnostic snapshot](kernel_core_artifact.md) records checked content
for comparison. The [emission view](tcb.md#checked-values) can normalize
type arguments and erase checked witnesses while preserving the original
logical declarations for checking and diagnostics.

Prepared tool stages bind reusable data to the inputs that produced it. The
source collector owns the [build snapshot](build.md#memory-behavior), the
analyzer prepares its global and file-local reference indexes together, and
the fixer shares the tokens for each source version across its planner and
certificate checks. Their public input types hide the constructors, so callers
have to use the producer before passing a value to a later stage.

## Backends and runtime

### Transitional C path

The [C host](../runtime/bootstrap.c) requests an
[emission plan](../compiler/checked_program_output.ouro) for the checked
program. It uses the checked primitive bindings for runtime adapters and
the type globals for extraction. The [extractor](../compiler/extract.ouro)
translates prepared bodies into [`JsIR`](../compiler/jsir.ouro), an
intermediate representation with lambdas, applications, constructors,
switches, fixpoints and strings. The [C printer](../compiler/print_c.ouro)
emits definitions and export tables. The standalone
[`pieces_to_c`](../compiler/backend.ouro) entry accepts only numbered
Core bodies and emits an empty export table.

For a checked machine-word literal, C extraction can load up to eight
little-endian bytes through a local `let`. A full `Nat` use shares the
packed value when it fits in 64 bits. For a wider value, extraction keeps
the constructor form whenever a consumer needs the full `Nat`.

For [`ouro1 eval`](tooling.md#check-and-evaluate), the shell wrapper copies
the source to a temporary file beside the original and appends a typed
`__ouro_eval` definition. It collects the wrapper's imports, compiles the
module to C and links it with `ouro_rt.c`, `ouro_io.c` and
[`ouro_eval_main.c`](../runtime/ouro_eval_main.c). That entry point reads
the last export and prints its value. This execution is separate from the
pure reduction used for type conversion. The C runtime manages allocations
by [phase and process lifetime](build.md#memory-behavior).

The experimental [browser library build](tooling.md#browser-library-build)
also starts from checked C emission. The
[build driver](../scripts/browser_wasm_build.py) compiles generated C,
the export bridge and freestanding runtime inputs for Wasm using the
[browser toolchain](build.md#browser-build-inventory). Browser calls have
their own [runtime lifetimes](tcb.md#browser-runtime-lifetimes).

### Direct Windows backend

The [native build tool](../tools/native_build.ouro) calls
[`native_compile_units_auto`](../compiler/native/managed_stdio_compile.ouro).
After source checking and entry lookup, the
[native boundary](../compiler/native/lower_boundary.ouro) reconstructs the
declaration plan in source order, rechecks it in `CheckExactCore` mode and
compares the supplied metadata and bodies with the new results.
[`native_prepare_rechecked_program`](../compiler/native/lower.ouro) also
checks execution erasure and binds the result to the checking fuel.

Automatic selection tries [managed lowering](../compiler/native/managed_source.ouro)
first. Only `LowerUnsupportedType` and `LowerUnknownGlobal` trigger a scalar
attempt with the same replayed program. Other failures, including resource
exhaustion and unsupported primitives, propagate to the caller. The separate
[`native_compile_units`](../compiler/native/lower_source.ouro) entry requests
scalar lowering directly.

### Machine IR and code generation

[`MirProgram`](../compiler/native/mir_model.ouro) holds functions, data,
import libraries and an entry symbol. Each function has typed arguments,
locals and a designated entry block. Each block ends with a jump, branch,
return or trap. Raw pointers and managed roots have distinct types.

[`mir_validate`](../compiler/native/mir.ouro) checks resource bounds,
symbols, the entry signature, instruction types and control flow. It checks
that locals are initialized on every incoming path before use, then infers
collection effects and checks call annotations. The
[validation contract](tcb.md#mir-budgets-and-validation-order) defines the
limits and failure order.

After validating the entire program, the Windows backend can inline a direct
`MirNoGc` call with up to four integer arguments and an integer result.
The callee must have one block and at most one local besides its parameters.
It can return a literal, a parameter or the result of one move, conversion,
comparison or supported integer operation. Division and remainder keep their
calls. Each replacement writes the original call destination with one
instruction. [MIR inlining](../compiler/native/mir_inline.ouro)

The backend follows symbol references from the entry function and any
functions named by execution checks. It follows direct calls, addresses
taken for indirect calls and the allocator and collector used by managed
allocations. It drops unreachable functions, unused imports and empty
libraries. Retained symbols keep their original order. All data objects
stay in place because raw code can use offsets from a base symbol.
[Reachability](../compiler/native/mir_reachable.ouro)

The backend can also reuse a dominating comparison when the same operands
reach a repeated branch without modification and replace a checked scalar
self-tail call with a loop backedge. The
[Windows code generator](../compiler/native/codegen.ouro) validates each
changed program. If an optional rewrite or its validation exhausts the
budget, it keeps the last validated version. Other errors stop emission.

Win64 builds can check a named scalar function and its transitive callees
in the optimized MIR used for emission. `--noalloc` rejects managed
allocation. `--tailrec` rejects any cycle of calls that survives optimization.
A loop backedge within a function satisfies the recursion check. Both checks
require local bodies for all calls and reject indirect calls. [Build options](tooling.md#native-program-compile)

On x86-64, each argument and local has a [stack slot](../compiler/native/codegen_model.ouro)
of 1, 2, 4 or 8 bytes according to its MIR type. The frame groups slots by
decreasing width for natural alignment. References and managed roots occupy
eight bytes. Win64 places managed roots together before the other eight-byte
slots. The root map keeps the MIR declaration order. Stack arguments at
call boundaries keep the eight-byte ABI stride.
Win64 and System V round the complete frame to align the stack before calls.

Register reuse normally stays within a block. In a two-block scalar loop
with a comparison header, the generator can keep one or two `U32` or `U64`
values in R8 and R9 across the backedge. The body must update these values
with addition, subtraction, multiplication or bitwise AND, OR or XOR.
External entries load the values from their stack slots. Loop exit writes
them back. [Register selection](../compiler/native/codegen_registers.ouro)

A spill writes only the slot width. Reloads clear the high bits. Signed
operations extend the sign as needed.
When a 64-bit literal fits in 32 unsigned bits, a 32-bit register write
sets the upper half to zero.

For a recognized loop over consecutive `U32` words in managed storage, the
Win64 backend can reduce four lanes at a time with SSE2 wrapping addition,
XOR, OR or AND. It combines the lanes with the original accumulator and
leaves the remaining words to the scalar loop. The C-hosted Win64 builder
uses the same selector. The C runtime primitive for dense `U32` sums has
its own SSE2 implementation.
[Reduction selector](../compiler/native/codegen_u32_sum.ouro)

The [x86-64 encoder](../compiler/native/x64.ouro) and
[PE writer](../compiler/native/pe.ouro) produce the executable with its
imports, fixups and unwind information. Each function has its own entry
in `.pdata`. Identical unwind records share storage in `.xdata`.
[Execution contracts](rfc/0005-performance-execution-contracts.md)

### Windows heap and liveness

The managed heap uses exact, non-moving mark-and-sweep collection with typed
object descriptors and shadow roots. Each context lazily owns one growable
Windows private heap. `HeapAlloc` supplies zeroed blocks, and `HeapFree`
reclaims unreachable blocks. Small objects share OS pages. `HeapDestroy`
returns the heap's pages when the allocation list is empty and the object
count and requested-byte total are both zero.
The owner handle is cleared only after successful destruction. Raw buffers
and collector scratch retain their separate `VirtualAlloc` ownership.

Call-graph checks propagate allocation effects. Backward liveness identifies
dead managed slots before allocation and calls that may collect.
Liveness resolves successor IDs in block order and computes GEN and KILL once
per block. Each Jacobi round reads the previous round's facts. When an ordered
fact changes, the next round revisits its predecessors. The solver returns
the confirming round's facts in block order after their sets stop growing.
Unknown edges and exhausted fuel return errors before roots can be removed.
The [Win64 selector](../compiler/native/codegen_ops.ouro) tracks which
roots could hold pointers within each block. It skips a dead slot that was
already cleared and has had no intervening write. A new block starts with
all roots potentially occupied. The [root emitter](../compiler/native/codegen_roots.ouro)
uses a counted loop for eight or more adjacent slots selected for clearing.
The loop stops at gaps and never clears a live slot.

Indexed MIR loads and stores read the object owner
and unsigned byte offset separately. Liveness retains the owner through
preceding safepoints. The temporary machine address exists only during the
memory instruction.

After validating the full heap, collection indexes its exact allocation bases
in bounded raw scratch storage. Marking uses that index and still validates
each found object and its mark state. Standalone inspection and the original
scratch-buffer entry point keep their list scans. Full checks before and after
collection and cleanup after failed release remain. Unrepresentable scratch
sizes or failed reservations report failure before changing the heap.

Allocation sites retain their `MayGc` effect and clear dead roots before
checking a runtime budget. A due allocation calls the existing collector and
requires exactly `True` before entering the allocator. Direct `managed_collect`
calls always perform full collection. Successful collection grants the larger
of 1 MiB and the post-sweep live requested bytes plus a conservative 4 KiB
accounting charge per live object. Successful allocations consume their
requested bytes plus the same charge. The charge accounts for allocations
independently of OS page size. A request exceeding the remaining budget
collects first. A single large request can exhaust that budget, making the
following allocation collect again.

Accounting overflow and failed collection remain errors. The private context
keeps its existing prefix and descriptor offsets. The descriptor table is
followed by a zero budget word and a zero private-heap handle word; the first
allocation collects and acquires an owner lazily. Raw clients reserve both
footer words. Footer arithmetic checks the complete final word for overflow.
The collector checks roots and heap state on each collection. It can detect
corruption introduced between collections on the next collection.

### Windows calls and value representations

A call with up to four arguments can reuse the current frame when its
continuation only copies and returns its result. This path unlinks the
shadow frame and uses a Windows-recognized tail-jump epilog. Calls with
stack arguments or further computation retain ordinary call and return.

Constructors, closures, partial application, and deferred `Runtime` actions use
the managed heap, including checked Windows externs passed as function values.
String intrinsics used as values are eta-expanded from their normalized checked
signatures, rechecked, and passed through ordinary managed closure conversion.
Partial applications use those closures. Saturated calls keep direct intrinsic
lowering. The compiler selects operations by registered identity.

The registered `Nat` representation stores variable-length unsigned limbs.
Successor, predecessor, machine-word conversions and decimal rendering retain
values beyond 64 bits. Native addition with either operand zero and subtraction
of zero reuse the unchanged immutable operand after validating both inputs.

The managed lowerer recognizes the closed binary encoding of checked `Nat`
literals from 256 through the maximum `U64`. It emits one packed `Nat` value.
A different term, a wider literal, or an exhausted recognition budget uses
ordinary lowering. See [binary literal lowering](../compiler/native/lower_binary_nat.ouro).

Machine-word arithmetic keeps its separate width and overflow contracts.
Exact checked Nat addition, subtraction, equality, and comparison bodies can
select operations over complete limb values. Selection is independent of
display names.

Multiplication has a bounded machine-word path when the checked body and its
addition dependency match their Core templates. If both operands fit in `U32`,
the path returns the full `U64` product as a `Nat`. Exact repeated-subtraction
quotient and remainder bodies and dependencies can select unsigned `U64`
division when both operands fit and the divisor is nonzero. Every guard miss
uses the original checked body. The `std/natx.ouro` division projections use
ordinary managed lowering.

A saturated call to a checked function with two to four `U32` parameters
can use a scalar worker when the body stays within the bounded wrapping
add/sub grammar. It can expand saturated calls to eligible checked definitions,
including definitions from imports. One node budget covers the caller and
the expanded bodies. The call bridges the existing boxed arguments and result.
The worker introduces no intermediate managed allocations. Other callers
use ordinary managed application. [U32 workers](../compiler/native/managed_u32_worker.ouro)

The Win64 selector can keep a comparison in flags for the next branch and
an indexed word in a volatile register for the next add or XOR. Selection
requires exactly one read of the temporary in the function and leaves the
existing frame, unwind information and GC root placement in force.
[Win64 instruction selection](../compiler/native/codegen.ouro)

Strings store an explicit byte length, preserving NUL and
non-UTF-8 bytes through access, slicing, search, replacement, splitting, and
byte-list conversion. These operations preserve checked representation
identities and keep source objects rooted while allocating their results.
Win64 compares strings in eight-byte blocks and handles the remaining bytes
individually. Substring search computes the block boundary once per pattern
and stops at the first match. Concatenation, slicing and specialized joins
use the same block size when copying into fresh strings. Loads and stores
retain their owners and stay within the checked ranges, even at unaligned
offsets.

### Windows IO and platform adapters

See the [runtime surface](effects_design.md#runtime-surface) for user-facing
behavior and the [trusted boundary](tcb.md#current-host-assumptions) for host
assumptions.

`IO A` is a transparent alias of `Runtime A`. The `io_pure` and `io_bind`
wrappers retain their public types. The standard library and raw runtime share
the same data-type identities through the declarations in `std/types.ouro`.
The raw vocabulary imports that module without executable standard-library
helpers.

Managed entry accepts `U32`, `Runtime U32`, or `Runtime Unit`; completing a Unit
action returns status zero after cleanup. `runtime_loop` evaluates its test and
step actions at each iteration and keeps the current managed state rooted.

Standard output, error output, flush, and process exit have checked action
identities. The native stream adapter copies bounded chunks into raw staging
storage, preserving source roots until the synchronous write completes and
releasing staging storage after failure. Standard input actions allocate their
managed result before acquiring one bounded raw staging page. They copy only
initialized input bytes, retain the result as a GC root, and release staging after
success or failure.

The checked clock action reads Windows UTC when executed, releases its raw
buffer, and converts FILETIME to decimal Unix-epoch milliseconds in Ouro.

Realpath actions open the current target when executed, resolve its final
Unicode path, remove the exact Windows extended prefix, and normalize path
separators to `/`. The result remains a GC root through handle and raw-page
cleanup. Missing paths and other OS unavailability return an empty String;
failed raw contracts, text conversion and incomplete reads exit with 73.
Argument and environment actions copy strictly converted Windows text into
managed strings and containers, with explicit raw-storage cleanup.

The [managed primitive dispatcher](../compiler/native/managed_primitives.ouro)
also selects adapters for [file operations](effects_design.md#file-reads-and-writes),
[directory queries](effects_design.md#directory-queries-and-listing) and
[child processes](effects_design.md#child-processes). The latter support
inherited streams, capture and bounded capture. Support depends on the
target. For example, [HTTP POST](effects_design.md#networking) uses WinHTTP
on Windows and reports transport unavailability on the C host. The
[inbound loopback service](effects_design.md#inbound-loopback-service)
requires a C host built with `OURO_ENABLE_LOOPBACK`. Managed Windows lowering
rejects it with `LowerUnsupportedPrimitive`.

The raw Windows adapters provide page ownership, UTF-8/UTF-16 conversion,
files, directory enumeration, command-line arguments, environment, current
directory, and clocks. They return explicit status codes and use caller-owned
storage. Their unsafe pointer and handle lifetime contracts remain explicit
at each API; range checks cannot prove ownership of arbitrary addresses.
Process creation takes an explicit executable, argument vector, environment,
working directory, and standard handles. It uses an explicit inheritance list;
capture uses temporary files, with wait, direct-child cancellation, and close
operations that retain ownership when closing fails.

`process_run_pair_inherited` accepts two `CommandSpec` values and a finite
positive timeout in milliseconds. It starts both in Windows jobs before
joining, and returns typed setup, timeout or wait errors, or the two exit
codes in submission order. Both processes inherit the caller's standard
streams, current directory and environment. The OS determines stream
interleaving. [Windows process pairs](../runtime/platform/windows_parallel.ouro)

Native fixtures exercise these operations through the Windows loader,
including collector reclamation across calls and loops. Coverage remains
narrower than the general compiler and toolchain surface. Native compiler
bootstrap and sustained compiler workloads require separate completion
evidence.

#### Win64 structure layout

The layout API describes naturally aligned Win64 records and fixed-size
arrays as Ouro data. Use the foreign function's prototype to choose the
layout and access permissions for caller-owned storage passed by pointer.
The foreign declaration checker validates the calling convention, argument
types and return type. [Layout module](../runtime/win64_layout.ouro) ·
[Foreign declaration checker](../compiler/primitive_registry.ouro)

The [kernel layout module](../runtime/platform/windows_kernel_layout.ouro)
describes three 16-byte Win64 records with 8-byte alignment. `UNICODE_STRING`
has lengths at offsets 0 and 2 and a buffer pointer at 8. `LIST_ENTRY` has
links at 0 and 8. `IO_STATUS_BLOCK` has an opaque union at 0 and `Information`
at 8. Writing the four-byte `Status` leaves the other four union bytes
unspecified. These are host-side layout descriptions for pointer-based ABI
checks. The [kernel readers](../runtime/platform/windows_kernel_records.ouro)
accept a live, aligned pointer to a full record. Lengths count bytes.
Read `Status` only when that union member is active. The caller must ensure
that each field is initialized and stable throughout the read.
With x64 WDK headers, compile the [C11 assertions](../tests/windows_kernel_layout.c)
against `ntddk.h` to compare them with the platform declarations.

`win64_scalar_layout` supports signed and unsigned 8-, 16-, 32- and 64-bit
integers, `F32`, `F64`, `USize` and `Win64Pointer`. A pointer field stores a
`RawPtr U8`. Scalar size and alignment are 1, 2, 4 or 8 bytes.
`win64_struct_layout fields` places fields in declaration order, aligns each
field start and pads the final size to the largest field alignment.
`win64_array_layout element count` uses the full element size, including tail
padding, as the stride. Records and arrays can nest. Both constructors return
`Either Win64LayoutError Win64Layout` and reject empty records, zero counts
and sizes outside `USize`.

In a source file at the project root, this record has byte offsets 0, 8 and
16. `win64_layout_size` returns 24 and `win64_layout_alignment` returns 8.

```ouro
import "runtime/win64_layout.ouro";

def example_layout : Either Win64LayoutError Win64Layout :=
    win64_struct_layout [win64_scalar_layout Win64U8,
      win64_scalar_layout Win64Pointer, win64_scalar_layout Win64U16];
```

`win64_root layout` selects the complete layout. `win64_field parent index`
selects a record field and `win64_element parent index` selects an array
element. Indices start at zero. Both operations preserve the root and return a
typed error for an invalid index or parent kind. `win64_offset location` gives
the byte offset from the root.

`win64_address base capacity location` checks that the base is nonzero and
aligned for the root, that the full root fits within capacity and that the
last byte address fits in `USize`. It returns the selected address as a
`RawPtr U8`. Use `win64_scalar_pointer Win64U16 base capacity location` for a
`RawPtr U16` suitable for `raw_load_u16` or `raw_store_u16`. This operation
also checks the declared scalar kind, distinguishing signed, unsigned, float
and pointer fields of the same width. Both operations are `Runtime` actions
with an `Either Win64LayoutError` result.
[Pointer operations](../runtime/win64_layout_pointer.ouro)

The caller supplies the true allocation extent and keeps the allocation live
for every access. Loads require initialized bytes. Stores and foreign calls
must meet the allocation's permission and aliasing requirements and the
function's contract. A stored pointer also requires a live target when
dereferenced. Bit fields, unions, flexible arrays, explicit packing and
aggregate-by-value calls are unsupported.

`windows_file_metadata_into path units base capacity` validates the output
buffer and calls `GetFileAttributesExW` with `GetFileExInfoStandard` (0).
Pass a terminated UTF-16 path and a separate writable output allocation of
at least 36 bytes aligned to four bytes. The path length in code units
excludes the terminator. Both addresses are borrowed until the synchronous
call returns. Windows status zero yields the root location of the initialized
record. Failure returns a layout error or Windows status and leaves the
output bytes unspecified. [Metadata adapter](../runtime/platform/windows_file_layout.ouro) ·
[Raw Windows call](../runtime/platform/windows_fs.ouro)

In `WIN32_FILE_ATTRIBUTE_DATA`, the attribute word begins at offset 0, the
three nested `FILETIME` records at 4, 12 and 20, and the high and low size
words at 28 and 32. The compiler's file kind and file predicate helpers use
the allocation size and attribute offset from the same
[ABI description](../runtime/platform/windows_file_metadata_abi.ouro).

Run the probe from the repository root on Windows x86-64 with a prepared
native builder, a GCC-compatible C11 compiler and the Windows headers.

```powershell
python -B scripts/win32_file_layout.py --builder _build/native/ouro-native-build.exe
```

The C fixture checks the structure, field offsets and calling convention
against `windows.h`. The probe compares all nine words read by the C and
Ouro fixtures for the same file and the status for a missing file. It checks
rejection of the by-value signature and direct use of the private location
constructor. The layout tests cover nested arrays, padding, machine
overflow, address checks and typed memory access. They also check the
compiler's two layout constants against the computed record.
[Probe](../scripts/win32_file_layout.py) · [C fixture](../tests/win32_file_layout.c) ·
[Ouro fixture](../tests/win32_file_layout.ouro) · [Layout tests](../tests/win64_layout_tests.ouro)

### Experimental Linux backend

[`native_compile_linux_units`](../compiler/native/lower_linux_source.ouro)
checks the source closure, lowers a scalar entry and returns the bytes of a
freestanding x86-64 ELF64 image. The
[Linux code generator](../compiler/native/codegen_linux.ouro) validates MIR
before applying target restrictions. It supports concrete System V calls
and requires a parameterless MIR entry returning `U32`. The backend rejects
foreign library imports, managed operations and frames of 4,096 bytes or more.

Source lowering emits MIR with an empty data list, which selects the
[text writer](../compiler/native/elf.ouro). MIR callers can also provide
image-local data. The [data writer](../compiler/native/elf_data.ouro) puts
read-only and writable objects in separate non-executable segments. CLI
target dispatch, a Linux runtime and a native seed remain outside this subset.

## Systems contract support

This inventory describes the experimental pre-1.0 systems slice. `CON-BASE-01`
ties each checked identity to its lowering and the evidence needed at execution.
The proposed resource and memory rules have their own acceptance criteria.
[Systems proposal](design.md#proposed-systems-foundation) ·
[Decision record](rfc/README.md#systems-design-decisions)

### Checked buffer plans

`systems_buffer_check` validates a closed `SystemsBufferPlan` for one dense
`U8` or `U32` buffer. The plan has at most 1,024 operations and 65,536 bytes
of storage. It starts with owner zero. Operations use consecutive fresh
bindings for moves, loans and deferred writes. Shared loans close in reverse
order. An exclusive loan suspends its owner. A read requires a live permission
and an initialized index. Writes can extend the initialized prefix by one
element. A deferred write consumes the owner and can run once to restore it
under a fresh binding.

`systems_buffer_run_windows` checks the plan, allocates one raw buffer, and
interprets the checked offsets. It returns scalar reads in order or a typed
failure. Normal exit, explicit drop and a raised error release the same
allocation. An OS release failure is terminal. Owners and loans are local to
the plan. [Checked plan](../compiler/systems/buffer_core.ouro) ·
[Win64 executor](../runtime/systems_buffer.ouro)

### Structured buffer programs

`systems_check` converts a list of `SysOp` operations to a checked `Sys`
program. `SysWithBuffer` introduces a scoped U8 or U32 buffer. Buffers may
coexist, and `SysWithLoan` gives a named shared or exclusive permission for
the body of that loan. Moves and deferred one-shot actions consume their
owners. Scalar reads and writes enforce bounds, width, initialization and
the current permission. Names are assigned consecutively from zero.

Each `systems_run_windows` call realizes new allocations. Normal scope
exit, explicit drop, and recoverable failure release the applicable
allocations. Scope exit releases owners held by unrun one-shot actions.
Error cleanup releases live reservations newest first. The limits are 1,024 operations,
including deferred accesses, and 65,536 bytes of simultaneously live buffer
payload. The result can contain scalar reads or a typed error.
[Checked `Sys`](../compiler/systems/checked.ouro) ·
[Win64 executor](../runtime/systems_buffer.ouro)

The [PE section example](../tests/pe_buffer_program.ouro) transfers the
owner of a 40-byte U8 buffer, initializes it in order under an exclusive
loan, then reads it after the loan closes. It compares all bytes with a
manual fixture and checks the four fields with the PE section decoder.
The [host tests](../tests/pe_buffer_tests.ouro) also reject a moved owner,
a conflicting loan and a read beyond the initialized prefix. The
[allocation audit](../tests/pe_buffer_audit.py) instruments a temporary
copy of the Win64 executor. It checks matching allocation and release
addresses on normal return and on a handled error.

```powershell
python -B tests/pe_buffer_audit.py _build/native/ouro-native-build.exe
```

#### Checked buffer ranges

`systems_buffer_check_ranges layout extent operations` turns range fills,
copies and reads into a checked `Sys` program for a scoped `U8` or `U32`
buffer. In a source file at the project root, this program initializes four
bytes and replaces the middle two. [Range operations](../compiler/systems/ranges.ouro) ·
[Structured buffer programs](#structured-buffer-programs)

```ouro
import "compiler/systems/ranges.ouro";

def packet_program : Either SystemsRangeError Sys :=
    let packet := MkSystemsBufferRange 0 4 in
    let middle := MkSystemsBufferRange 1 2 in
    systems_buffer_check_ranges SystemsBufferU8 4
      [ BufferRangeFill packet (SystemsBufferByte (u8_literal 0))
      , BufferRangeCopyIn middle [SystemsBufferByte (u8_literal 80), SystemsBufferByte (u8_literal 69)]
      , BufferRangeRead packet
      ];
```

Import `runtime/systems_buffer.ouro` and `runtime/managed.ouro` in the Win64
entry module. Pass the successful result to `systems_run_windows`. Its four
byte reads are `0, 80, 69, 0`. The Win64 example copies the result of reading
one allocation into another. [Win64 example](../tests/native_managed/systems_ranges.ouro)

`MkSystemsBufferRange start count` describes a half-open range in elements.
For `U32`, elements 1 and 2 have byte offsets 4 and 8. The whole range must
fit the allocation. An empty range may start at its end.
`systems_buffer_subrange parent inner` checks a relative range and returns
the corresponding absolute range. Its bounds are checked against the
allocation when used.

| Operation | Behavior |
|---|---|
| `BufferRangeFill range scalar` | Stores the value in each element under one exclusive loan. |
| `BufferRangeCopyIn range values` | Stores the supplied scalar values under one exclusive loan. Their number must equal the range count. |
| `BufferRangeRead range` | Reads the elements under one shared loan. The executor returns every read in program order. |

Stores must match the layout and can extend the initialized prefix one
element at a time. Reads require every selected element to be initialized.
Empty operations still acquire a loan. An empty fill stores no scalar and
an empty copy requires an empty input list.

The range checker validates the extent, range bounds and copy inputs.
Allocation costs one operation. Each range costs one loan plus one access
per element. A single fill can therefore cover 1,022 elements within the
1,024-operation limit. The byte limit is 65,536 for either layout. The
checker verifies the remaining budget before building each range's accesses.
`BufferRangeAt` identifies the one-based range operation. `BufferRangeRejected`
preserves the diagnostic from checking the expanded program.

To insert a range into a program with other allocations, moves or loans,
call `systems_buffer_range_loan extent owner fresh operation` with the
owner's element count, current binding and next fresh loan name. Put the
resulting `SysOp` inside the owner's scope and call `systems_check` on the
whole program. It checks the actual bindings, permissions, bounds of each
access, initialization and total operation budget. An empty loan has no
element access, so the declared extent is its only range check.

### Windows parallel U32 reduction

`parallel_u32_sum_owned_windows` gives each of two workers a private copy of
its dense little-endian input. `parallel_u32_sum_shared_windows` lets both
workers read ranges of one immutable snapshot. Each worker computes a checked
U32 sum and reports overflow. Each worker has a private descriptor and heap.
Both workers signal readiness before the start event releases them. The caller
joins every started worker before releasing raw storage. Results contain scalar
totals and thread IDs. Setup and worker failures return typed errors after cleanup.
[Parallel reduction](../runtime/platform/windows_parallel_reduce.ouro)

### Checked identities

The declaration checker resolves an `intrinsic` by registry key, checks its
signature against registered primitive types and representation roles, and
retains any normalized specialization with the checked binding. An `extern`
retains the checked target, ABI, library, symbol, GC policy, and concrete scalar
signature. Native lowering replays the ordered declarations and binding metadata
before deriving MIR. A matching source name confers no binding authority.
[Source syntax](syntax.md#experimental-native-declarations) ·
[Declaration checker](../compiler/file_elab.ouro) ·
[Primitive checking](../compiler/primitive_check.ouro) ·
[Native replay](../compiler/native/lower_boundary.ouro)

Machine-word computations and typed null are `PrimitivePureValue`. Type
conversion treats these values, externs, and `PrimitiveRuntimeAction` terms as
opaque. `PrimitiveNoGc` describes the scalar operation. Managed boxing and
action construction can allocate, so the backend derives safepoints from MIR.
[Primitive contracts](../compiler/primitive_contracts.ouro) ·
[Primitive model](../compiler/primitive_model.ouro) ·
[MIR call effects](../compiler/native/mir_gc.ouro)

### Machine words

`runtime/binary64.ouro` provides `binary64_add` over two `U64` encodings on
managed Win64. It uses nearest-even rounding and gradual underflow. A NaN
input or opposite infinities produce `0x7ff8000000000000`. Exact cancellation
produces positive zero. Two negative zeros produce negative zero. The
operation uses integer word bindings and the existing `U64` ABI.
[Binary64 addition](../runtime/binary64.ouro)

`win64-binary64` is an explicit foreign calling convention. It transfers
one through four `U64` bit carriers through XMM0 through XMM3 and returns
a bit carrier from XMM0. The checker requires `Runtime U64` as the result
type. Floating-point rounding and exceptional results of a foreign call
are determined by the callee.
[Extern syntax](syntax.md#experimental-native-declarations)

The [numeric types module](../runtime/numeric_types.ouro) imports the shared
vocabulary and adds the remaining integer widths and both floating-point
types. The following widths apply to the x86-64 backends.

| Bits | Signed | Unsigned | Floating point |
| --- | --- | --- | --- |
| 8 | `I8` | `U8` | |
| 16 | `I16` | `U16` | |
| 32 | `I32` | `U32` | `F32` |
| 64 | `I64` | `U64`, `USize` | `F64` |

Each type has a lowercase `PrimitiveTypeOnly` key such as `ouro.i16` or
`ouro.f64`. Integer literals default to `Nat`. With an expected machine
type the [lowerer](../compiler/lower_numeric.ouro) checks integer bounds
or computes the [rounded IEEE bits](../compiler/literal_float.ouro).

The [natural literal lowerer](../compiler/lower_nat.ouro) uses successor
chains through 255. For a known zero/successor family, larger literals use
closed applications with size proportional to the digit count. Conversion
can compare identical applications directly. A structural recursion that
inspects every successor can spend more work unfolding those applications.

[Infix operators](syntax.md#arithmetic-and-comparisons) enter the frontend
as applications with an operator head. For `Nat` the module resolver maps
the source operation to its visible global definition. For machine types
the [operator lowerer](../compiler/lower_operator.ouro) selects the existing
intrinsic by type and operation key. Both paths produce ordinary checked
applications. Non-strict machine comparisons bind each operand once and
combine ordered less-than with equality to preserve unordered NaN behavior.

The logical operators lower to a case on the registered `Bool` family.
Only one branch contains the right operand. For a single subject the
[match parser](../compiler/parse_match_alternatives.ouro) expands grouped
patterns into individual rows before constructor ordering and coverage
checks. It parses the shared result once and bounds expansion by parser fuel.

[Range loops](syntax.md#ranges-and-loops) lower to a structural fixpoint
on the number of remaining iterations. The [managed Win64 path](../compiler/native/managed_for.ouro)
recognizes the checked tail call and emits a loop backedge. For computed
endpoints, [distance selection](../compiler/native/managed_for_align.ouro)
recognizes the matching two-argument recursion and uses the existing
multiword comparison and subtraction. Other shapes use ordinary lowering.

[Packed static arrays](syntax.md#packed-static-arrays) store little-endian
bytes in a private one-field constructor. Static evaluation normalizes and
rechecks the value. The [managed reader](../compiler/native/managed_static_array.ouro)
can substitute the checked byte literal for a direct projection of a
constant table. A recognized byte read uses a bounds check and read-only
MIR data shared by equal payloads. Escaping tables and other uses retain
the ordinary managed representation.

[Array loops](../compiler/lower_array.ouro) project the bytes once and
advance a byte offset by the element width. The [Win64 loop](../compiler/native/managed_array_fold.ouro)
requires a checked static projection, a matching reader and stride, and
an exact payload size. It uses a single word load per iteration. A wrapping
sum keeps the accumulator unboxed across iterations. Other arrays use the
ordinary byte reads and structural loop.

An integer `.literal` intrinsic takes a `Nat` and retains its low bits.
Signed types interpret these bits in two's complement. The floating-point
path applies `from_bits` to an unsigned carrier of the same width.
[Shared vocabulary](../runtime/native_types.ouro) ·
[Checked machine arithmetic](../runtime/checked_words.ouro) ·
[Signature templates](../compiler/primitive_registry_base.ouro) ·
[Number syntax](syntax.md#numbers-and-strings)

The floating-point keys use `ouro.f32` or `ouro.f64` with `.add`, `.sub`,
`.mul`, `.div`, `.eq` and `.lt`. The native backend uses scalar SSE or SSE2.
NaN compares false for both equality and less-than. The two zeros compare
equal. `i32_to_f32` and `i32_to_f64` convert a signed value. The
`from_bits` and `to_bits` operations preserve its binary representation
through `U32` and `U64`, respectively. Direct Ouro calls carry the bits in
integer slots. External and indirect signatures reject `F32` and `F64`.
The explicit `win64-binary64` bridge still takes `U64` carriers.
[Numeric acceptance program](../tests/native_managed/source_numeric_types.ouro)

In the integer operation table, `W` stands for an integer type and `w`
for its lowercase name. After MIR validation, x64 shifts with a literal
count use a width-masked immediate count. A masked count of zero needs no shift instruction. Dynamic
counts use the count register. Right shifts copy the sign bit for signed types.
[x64 instruction selection](../compiler/native/codegen_ops.ouro)

The C host implements the registered integer truncations, extensions,
reinterpretations and checked conversions. A checked conversion returns
`Nothing` when the mathematical value falls outside the destination range.
[C host runtime](../runtime/ouro_io.c)

| Registry key and checked signature | Result and failure | Lowering and MIR |
| --- | --- | --- |
| `ouro.w.add.wrap`, `sub.wrap`, `mul.wrap`, `and`, `or`, `xor` use `W -> W -> W`. `shl`, `shr` use `W -> U32 -> W`. `eq`, `lt` use `W -> W -> Bool`. | Wrapping arithmetic keeps the low bits. Shifts mask their count by the width minus one. Right shift and less-than use signed semantics for `I8`, `I16`, `I32` and `I64`. These keys have `PrimitiveNoGc` metadata. | Scalar lowering folds canonical bits for these keys and emits `MirBinaryOp` or `MirCompare` for dynamic operands. Managed lowering unboxes inputs. A comparison used directly by a Boolean case can branch on its flag. Other results are boxed. The C host also implements `U32` wrapping addition and subtraction. [Scalar lowering](../compiler/native/lower_ops.ouro) · [Managed words](../compiler/native/managed_word.ouro) · [C host runtime](../runtime/ouro_io.c) |
| `ouro.w.add.checked`, `sub.checked`, `mul.checked`, `div.checked`, `rem.checked` use `W -> W -> Maybe W`. | The registry checks the `Maybe` role and assigns `PrimitiveMayGc`. The checked contract calls for `Nothing` on overflow, a zero divisor, or the minimum signed value divided by `-1`. | Managed Windows implements all five operations for the listed widths. It checks division and remainder before executing them. Multiplication widens narrower operands and checks the round trip. For unsigned 64-bit operands it checks the quotient bound before multiplying when the right operand exceeds one. Signed 64-bit multiplication checks the wrapped product by guarded division. The scalar path reports `LowerUnsupportedPrimitive` for these checked arithmetic keys. [Managed words](../compiler/native/managed_word.ouro) · [Scalar lowering](../compiler/native/lower_ops.ouro) · [Division trap cases](../tests/native_mir_tests.ouro) |
| `ouro.convert.src.dst.narrow.wrap`, `zext`, `sext`, `reinterpret` use `Src -> Dst`. `ouro.convert.src.dst.checked` uses `Src -> Maybe Dst`. | The registry checks widths and signedness for truncation, extension, and equal-width reinterpretation. Checked conversions are limited to distinct members of `U8`, `U32`, `I32`, `U64` and `USize` and have `PrimitiveMayGc` metadata. The other modes have `PrimitiveNoGc` metadata. | Scalar `lower_conversion` folds canonical integer literals for unchecked modes and emits `MirConvert` for dynamic operands. Managed Windows also implements checked `USize -> Maybe U32` with the `U32` upper bound and a branch to the registered `Maybe`. Remaining managed checked conversions and all scalar checked word conversions return `LowerUnsupportedPrimitive`. [Conversion rules](../compiler/primitive_contracts.ouro) · [Scalar lowering](../compiler/native/lower_ops.ouro) · [Managed words](../compiler/native/managed_word.ouro) |
| `ouro.w.from_nat.checked` uses `Nat -> Maybe W`. `ouro.w.to_nat.bits` uses `W -> Nat`. | Out-of-range `Nat` gives `Nothing`. Conversion back interprets signed values as unsigned bit patterns of the same width. Both keys have `PrimitiveMayGc` metadata. | `lower_from_nat` reduces a bounded constant `Nat` for local `Maybe` elimination with a typed `MirBits` payload. The scalar path supports only this constant conversion. Managed Windows supports both keys for dynamic values, using guards and a branch for `Maybe` and preserving all word bits on return to `Nat`. [Scalar constants](../compiler/native/lower_constants.ouro) · [Managed words](../compiler/native/managed_word.ouro) · [Managed `Nat`](../compiler/native/managed_nat.ouro) |

### Raw pointers, calls, and actions

`ouro.raw_ptr`, `ouro.raw_fn`, and `ouro.runtime` are `PrimitiveTypeOnly` keys
for constructors of kind `Type -> Type`. Scalar lowering classifies `Runtime`
as an action and retains normalized pointee and function signature types when
selecting `MirRawPtr` for raw values.
Storage specialization uses the same classifier as the scalar ABI. `RawPtr A`
describes an address with pointee type `A`. The caller must justify access to
the complete width of the storage, its required alignment, lifetime and
read or write permission. Reads require initialized storage. Raw instructions
provide no typed address-failure result.
[ABI and storage registry](../compiler/primitive_registry.ouro) ·
[Native scalar types](../compiler/native/lower_types.ouro)

| Registry key or declaration | Checked signature and effect | Lowering and representation |
| --- | --- | --- |
| `ouro.raw.null` | `(A : Type) -> RawPtr A`. Pure typed zero address with `PrimitiveNoGc` metadata. | `lower_raw_null` emits `MirBits MirRawPtr` zero. The managed path boxes zero as a raw pointer payload. [Scalar raw lowering](../compiler/native/lower_raw.ouro) · [Managed pointer boxing](../compiler/native/managed_actions.ouro) |
| `ouro.raw.add.wrap` | `(A : Type) -> RawPtr A -> USize -> Runtime (RawPtr A)`. Adds bytes modulo 2^64. | `lower_raw_add` and `managed_raw_add` emit `MirPointerAdd`; x64 adds the offset to the base. [Scalar raw lowering](../compiler/native/lower_raw.ouro) · [Managed raw lowering](../compiler/native/managed_raw.ouro) · [x64 emission](../compiler/native/codegen_ops.ouro) |
| `ouro.raw.cast` | `(A : Type) -> (B : Type) -> RawPtr A -> Runtime (RawPtr B)`. Preserves the address bits. | `lower_raw_cast` retains the scalar value under the checked result type. `managed_raw_cast` wraps the existing pointer value in a deferred action. [Scalar raw lowering](../compiler/native/lower_raw.ouro) · [Managed raw lowering](../compiler/native/managed_raw.ouro) |
| `ouro.raw.to_bits`, `ouro.raw.from_bits` | `(A : Type) -> RawPtr A -> Runtime USize` and `(A : Type) -> USize -> Runtime (RawPtr A)`. Preserves bits without an allocation identity or permission. | `lower_raw_bits` and `managed_raw_bits` emit `MirConvert MirRawToBits` or `MirRawFromBits`. x64 transfers the bits without changing them. [Scalar raw lowering](../compiler/native/lower_raw.ouro) · [Managed actions](../compiler/native/managed_actions.ouro) · [x64 emission](../compiler/native/codegen_ops.ouro) |
| `ouro.raw.load`, `ouro.raw.store` with specialization `T` | `RawPtr T -> Runtime T` and `RawPtr T -> T -> Runtime Unit`. `T` resolves to a word, raw pointer, or concrete `RawFn`. | `lower_raw_load`, `lower_raw_store`, and `managed_raw_storage` emit `MirLoad` or `MirStore` at displacement zero. Operand types select 1, 2, 4, or 8 bytes for ordinary x64 loads and stores. [Scalar raw lowering](../compiler/native/lower_raw.ouro) · [Managed raw lowering](../compiler/native/managed_raw.ouro) · [x64 emission](../compiler/native/codegen_ops.ouro) |
| `ouro.fn.call` with specialization `S` | `RawFn S -> S` for a concrete nondependent telescope `S` of scalar arguments ending in `Runtime R`. `R` is a scalar or the registered `Unit`. The address must designate a live callable with the selected ABI and signature. Calls are `PrimitiveMayGc`. | `lower_fn_call` and `managed_fn_call` derive a concrete `MirSignature` and a `MirCall` with `MirIndirect`. The ABI backends select the argument and result locations. The managed path defers invocation in an action. [Scalar raw lowering](../compiler/native/lower_raw.ouro) · [Managed raw lowering](../compiler/native/managed_raw.ouro) · [Win64 calls](../compiler/native/codegen_ops.ouro) · [System V calls](../compiler/native/sysv_call.ouro) |
| `ouro.runtime.pure`, `ouro.runtime.bind`, `ouro.runtime.loop` | `(A : Type) -> A -> Runtime A`, `(A : Type) -> (B : Type) -> Runtime A -> (A -> Runtime B) -> Runtime B`, and `(A : Type) -> A -> (A -> Runtime U8) -> (A -> Runtime A) -> Runtime A`. All have `PrimitiveMayGc` metadata. | Scalar `pure` keeps the returned value, `bind` sequences a saturated action with a lambda, and `loop` initializes state and emits a `MirBranch` before each step. A zero condition returns the current state. Managed actions capture values and invoke the action bodies when run. The loop carries no termination or single-use guarantee. [Scalar sequencing](../compiler/native/lower_ops.ouro) · [Scalar loops](../compiler/native/lower_loop.ouro) · [Managed actions](../compiler/native/managed_actions.ouro) · [IO surface](effects_design.md#runtime-surface) |
| `extern` with `windows-kernel-x86_64`, `win64` | Only `ouro.memory`, exact symbol, width, pointer and result types, and `nogc`. | [Kernel memory emission](../compiler/native/codegen_kernel_memory.ouro) replaces each call inline under the [x64 memory contract](design.md#windows-x64-kernel-memory). |
| `extern` with `windows-x86_64`, `win64` | Concrete nondependent scalar arguments and a scalar or registered `Unit` inside `Runtime`. The registry requires bounded nonempty ASCII library and symbol fields and a nonvariadic signature. `nogc` is a foreign contract and `maygc` permits collection. | `lower_libraries` retains `MirExtern` signatures and mappings. Raw calls are direct. Managed `managed_external` defers the call until invocation and adapts boxed arguments and results. x64 emits Win64 argument placement and a PE import call. A correct foreign implementation and its declared policy are caller obligations. [Extern registry](../compiler/primitive_registry.ouro) · [Import lowering](../compiler/native/lower.ouro) · [Managed extern lowering](../compiler/native/managed_extern.ouro) · [PE imports](../compiler/native/pe_imports.ouro) |

Raw add, cast, bit conversion, load, and store have metadata
`PrimitiveRuntimeAction` and `PrimitiveNoGc`. For a live byte buffer,
`raw_buffer_range` checks that the range fits the supplied capacity. For a
nonempty range, it rejects a null base or an address calculation that wraps.
The caller owns the allocation and supplies its true capacity.
`raw_buffer_write_u32` and `raw_buffer_read_u32` validate all four bytes and
the alignment of the effective address before accessing memory. The read
also validates its output address before it loads or stores. Its output
may alias the source when it is a live, writable `U32`. A rejected access
performs no load or store.
[Raw buffer helpers](../runtime/raw_buffer.ouro) ·
[Primitive effects](../compiler/primitive_contracts.ouro)

In a scalar `Runtime.loop`, an immediate lambda is lowered in place. A
named first-order callback goes through saturated direct-call lowering with
the current loop state as its argument. Scalar `Runtime.bind` can also
use a checked named continuation. It calls the continuation after the
deferred action, with the action result as its argument.
[Scalar loops](../compiler/native/lower_loop.ouro) ·
[Scalar operations](../compiler/native/lower_ops.ouro) ·
[Loop fixtures](../tests/native_lower_loop_fixtures.ouro)

The Windows read-only views use existing immutable `String` byte storage.
The constructor checks the represented length, byte start and element count.
A nonempty `U32` view also requires a four-byte-aligned offset within the
source. A nonempty view retains its source. Reads require an in-range element
index and return `Maybe`. The view module defines the `String` byte format.
`U32` reads decode little-endian bytes through the existing byte accessor.
[Immutable views](../runtime/immutable_views.ouro)

`immutable_u8_view_read_u32_le view offset` reads four bytes at a byte offset
relative to the view. The start can be unaligned. The result is `Nothing`
if any byte lies outside the view, even when the source has more bytes.
The [PE section decoder](../tools/test/native_pe_section.ouro) checks the
entire 40-byte record before reading its virtual size, RVA, raw size and
raw file offset. The [test adapter](../tests/native_pe_section_adapter.ouro)
uses the inspector's existing section range and overlap checks.

`immutable_u32_view_sum` sums the words modulo 2^32. It returns zero for an
empty view. The sum primitive checks the actual backing String length, start,
alignment and count before reading. The Windows loop loads one `U32` from the
retained owner per iteration and keeps the offset and sum in scalar MIR locals.
It has one loop condition. Boxing takes place after the loop. The C host uses
explicit-length little-endian decoding with the same checked range contract.
[Native sum lowering](../compiler/native/managed_string_sum.ouro) ·
[Validation](research/optimization_contracts.md#measure-the-u32-sum)

### Layout and managed roots

`primitive_validate_layout` checks a supplied `PrimitiveRawLayout` and returns
`Either PrimitiveError PrimitiveCheckedLayout`. It requires a positive size at
most 2^31 minus one, a power-of-two alignment through 4096, and a size divisible
by that alignment.

Fields have unique IDs and ordered nonoverlapping ranges.
Bounds use `offset <= size` and `width <= size - offset` before calculating the
end. Unpacked fields require offsets divisible by the scalar width and aggregate
alignment at least that width. Packed fields bypass just those field alignment
checks.

Invalid sizes, alignments and field ranges yield `PrimitiveInvalidLayout`.
The validator also rechecks normalized ABI field types. Production source
declarations and MIR currently have no raw aggregate layout consumer.
[Layout validator](../compiler/primitive_registry.ouro) ·
[Alignment rules](../compiler/primitive_contracts.ouro) ·
[Layout cases](../tests/compiler_primitive_registry_tests.ouro)

In the Windows managed heap, a raw pointer box is a managed object whose address
payload is untraced. The box can be rooted and gives no ownership of the storage
the payload points to. `MirRawToBits`, `MirRawFromBits`, and `MirPointerAdd` use raw
pointers.

Managed indexed access keeps the `MirManagedPtr` owner and `MirUSize`
offset as separate operands of `MirLoadAt` or `MirStoreAt`. Liveness keeps a
needed owner rooted across a preceding safepoint. Code generation computes the
effective address inside the memory instruction.

The collector uses typed descriptors and shadow roots. It traces only owned
managed objects. The Windows private heap stores managed objects, and the
collector uses a separate raw page reservation for its worklist.
[MIR types](../compiler/native/mir_types.ouro) ·
[Liveness](../compiler/native/mir_live.ouro) ·
[Shadow roots](../compiler/native/codegen_roots.ouro) ·
[Runtime roots](../runtime/managed_roots.ouro) ·
[Mark worklist](../runtime/managed_mark.ouro) ·
[Managed heap trust](tcb.md#native-windows-managed-heap)

### Verification and expected rejection

Case names and fixture paths identify intended assertions. Execution evidence
identifies the revision, host, producer, target, command and observed outcome.
Record `pass`, `fail`, `not-run`, `unsupported`, and `resource-limit` separately.
A resource limit, timeout, or skipped probe leaves the obligation open. A
negative case passes when it reports the expected failure at its owning phase.
[Validation matrix](ci.md#validation-matrix) ·
[Reports and failures](ci.md#reports-and-failures)

| Verifier | Positive and negative assertions | Evidence boundary |
| --- | --- | --- |
| Source checker and binding replay | `compiler_primitive_registry` checks canonical roles, ABI and layout. `compiler_primitive_binding` checks integration with declaration checking. `native_lower` exercises concrete adapters and rejects generic raw storage, wrong pointees or widths, dependent call signatures, and attempts to use an action as a pure result. Forged primitive metadata fails replay. Invalid primitive metadata yields `CheckPrimitiveFailure`, signature conversion can yield a type failure, and exhausted registry fuel yields `CheckResourceLimit`. [Registry cases](../tests/compiler_primitive_registry_tests.ouro) · [Binding cases](../tests/compiler_primitive_binding_tests.ouro) · [Lowering cases](../tests/native_lower_tests.ouro) | Complete import checking, normalized binding identities and typed rejections. |
| Native lowering and MIR | Checked-word fixtures in `native_source_debug` and the standalone managed phase fixture inspect the guarded `Maybe` control flow, payload roots and `LowerUnsupportedPrimitive`. `native_mir`, `native_gc`, and `native_live` cover operand types, call shape, initialized MIR locals, and safepoints. The verifiers reject examples of `MirTypeMismatch`, `MirInvalidCall`, `MirUninitialized`, and false `NoGc` claims. MIR local initialization concerns compiler temporaries. [Checked words](../tests/native_word_checked_fixtures.ouro) · [MIR validator](../compiler/native/mir.ouro) · [Indexed memory cases](../tests/native_indexed_memory_tests.ouro) · [GC cases](../tests/native_gc_tests.ouro) · [Live roots](../tests/native_live_tests.ouro) | MIR and GC metadata, including a replay before code generation. Heap initialization and foreign ABI behavior require separate evidence. |
| Machine code and image validation | `native_mir` checks x64 byte vectors and generated PE images. `native_pe` exercises import, fixup, frame and layout checks. `native_linux_source`, `native_sysv`, and `native_elf_data` cover source-to-ELF, the scalar ABI and ELF segments. The Linux source fixture requires `LinuxImportsUnsupported` for even an unused Win64 extern, and checks rejection of unsupported source operations. [PE cases](../tests/native_pe_tests.ouro) · [Linux source cases](../tests/native_linux_source_tests.ouro) · [System V cases](../tests/native_sysv_tests.ouro) · [ELF data cases](../tests/native_elf_data_tests.ouro) | Image emission and validation. Observe generated executables on the corresponding target for behavior. |
| Runtime, GC and FFI | The Windows frontend host suite emits and runs native RawFn, heap observation and liveness cases. The probes check deferred effect ordering, process status and streams, and exercised allocation and collection behavior. The C host has separate runtime selftests for its bound word operations and action sequencing. [Windows host probes](../scripts/frontend_host_suite.py) · [C runtime selftests](../runtime/ouro_io_selftest.c) | Target behavior on exercised paths. Keep evidence of faults and sustained reclamation alongside successful paths. |

The [compiler suite catalog](../tools/test/suites.ouro) registers the named
compiler cases. The [systems validation plan](design.md#systems-validation)
owns the proposed positive and negative scenarios. Their current owners are
as follows.

| Requirement and contract | Current owner and model obligation |
| --- | --- |
| `REQ-MEM-IDENTITY` / `CON-MEM-IDENTITY` | The memory model tracks allocation identity across free and address reuse. Managed collector exact-base tracking applies to its own heap and current allocation list. Raw pointer bits have no allocation identity. [Memory model cases](../tests/compiler/systems/memory_model_tests.ouro) |
| `REQ-MEM-BOUNDS` / `CON-MEM-BOUNDS` | `raw_buffer_range` checks capacity for byte-buffer callers. The layout validator checks static field extents. The memory model requires the full scalar access to fit a live allocation. [Raw buffer helpers](../runtime/raw_buffer.ouro) · [Memory model cases](../tests/compiler/systems/memory_model_tests.ouro) |
| `REQ-MEM-ALIGN` / `CON-MEM-ALIGN` | The layout validator checks field offsets. The memory model rejects a misaligned typed access. Raw loads and stores rely on their caller's storage contract. [Layout checks](#layout-and-managed-roots) · [Memory model cases](../tests/compiler/systems/memory_model_tests.ouro) |
| `REQ-MEM-INIT` / `CON-MEM-INIT` | `mir_flow` checks local definitions before use. The memory model tracks initialized bytes and a typed load's complete width. [MIR flow](../compiler/native/mir_flow.ouro) · [Memory model cases](../tests/compiler/systems/memory_model_tests.ouro) |
| `REQ-RES-UNIQUE` / `CON-RES-UNIQUE` | `RawPtr` carries no ownership. The resource model tracks unique ownership, moves and loans with explicit state. [Resource model cases](../tests/compiler/systems/resource_model_tests.ouro) |
| `REQ-ACTION-ONCE` / `CON-ACTION-ONCE` | Managed and hosted `Runtime` actions can run repeatedly. The resource model checks single consumption for actions with owning captures. [Resource model cases](../tests/compiler/systems/resource_model_tests.ouro) · [Managed reuse case](../tests/native_managed/source_loop_reuse.ouro) |
| `REQ-PURE-BOUNDARY` / `CON-PURE-BOUNDARY` | The pure checker keeps runtime operations and loops opaque. The proposed checker must apply that boundary to systems obligations over immutable indices. [Pure closure](tcb.md#pure-dependency-closure) · [Systems checking](design.md#scope-and-checking) |
| `REQ-ERASE-RELEVANCE` / `CON-ERASE-RELEVANCE` | Checked erasure prepares normalized type arguments for emission. The proposal also requires a relevance check and a simulation showing that witness erasure preserves runtime results and effects. [Checked erasure](../compiler/erasure_checked.ouro) · [Systems validation](design.md#systems-validation) |
| `REQ-TRUST-DEPENDENCY` / `CON-TRUST-DEPENDENCY` | Compiler checking accepts explicitly declared axioms as assumptions. The proposed systems trust policy must reject a disallowed transitive axiom at a strict safety root and identify the dependency chain. [Current assurance limits](tcb.md#assurance-limits) · [Systems trust](design.md#systems-trust) |
| `REQ-LOWER-NO-UB` / `CON-LOWER-NO-UB` | Scalar and managed lowering and target emitters already reject unsupported mappings. The proposed contract requires a simulation from defined model steps through MIR and the target, including rejection before any unsupported operation executes. [Native replay](../compiler/native/lower_boundary.ouro) · [Systems validation](design.md#systems-validation) |

### Stages and targets

| Stage or target | Implemented slice | Required evidence |
| --- | --- | --- |
| Source checking on a C host or with native `coil` | The Ouro checker accepts or rejects the complete import closure and checks registry keys, signatures, and metadata. Check mode also serves modules without executable entries. | Preserve acceptance and rejection in the compiler-checking suites and kernel profile. Check results cover the declaration phase. [Checking entry points](kernel_design.md#entry-points-and-results) · [Local profiles](ci.md#local-profiles) |
| C bootstrap and transitional C execution | The pinned generated C and handwritten runtime build the host producer. The C host implements `Runtime` pure, bind and loop. Word bindings include checked conversion from `Nat`, the pure operations in [numeric types](../runtime/numeric_types.ouro), conversion of `U32` bits to `Nat`, wrapping subtraction for `U8` and `U32`, and wrapping addition for `U32`. The C host reports unsupported raw operations, `RawFn` calls and Win64 externs on stderr and exits with status 70. | Record the producer, pinned inputs and artifact hashes. The stage loop compares generated frontend and backend C. The C runtime suite checks executable behavior separately. [Build and stage loop](build.md#generated-artifacts-and-stage-loop) · [Checked C binding keys](../compiler/checked_program_output.ouro) · [C bindings](../runtime/ouro_io.c) · [Runtime IO suite](../scripts/runtime_io_suite.sh) |
| Windows x86-64 scalar PE | `native_compile_units` lowers directly to x64 and PE with Win64 imports. It supports raw scalar operations, concrete indirect calls, and the bounded scalar `Runtime` slice. The raw user entry returns a `U32` representation from `U32` or `Runtime U32`. | Require checker and MIR verification, instruction and PE assertions, and the observed exit status and effects of the emitted PE on Windows x86-64. [Scalar source entry](../compiler/native/lower_source.ouro) |
| Windows x86-64 managed PE | The managed path supports closures, deferred actions, checked boxed word cases, native roots and platform adapters. `coil build` and `ouro1 build FILE.ouro` use the Windows target by default. | Require isolated native tool acceptance and target behavior separately from compiler build and PE emission. Include GC stress, foreign outcomes and retained checked IO behavior. [Managed lowering](../compiler/native/managed_source.ouro) · [Compile commands](tooling.md#native-program-compile) · [Native tool acceptance](ci.md#native-tool-acceptance) |
| Experimental Linux x86-64 ELF | `native_compile_linux_units` lowers checked scalar source to freestanding ELF with concrete System V calls. The MIR writer supports image-local data. The backend rejects managed values, foreign library imports and large frames. CLI target dispatch, a Linux runtime and a published seed are outside this subset. | Check the ELF and call bytes, then run a matching emitted image on Linux x86-64 for target behavior. `native_linux_source` can emit the byte vector for `--image exit42`. Record target execution separately from that vector. [Linux backend](#experimental-linux-backend) · [Linux source cases](../tests/native_linux_source_tests.ouro) |
| Native seed and release transition | Seed provenance, successor builds, and compatibility with retained stages remain separate obligations. | Require isolated-host rebuilds, unsigned stage comparison, artifact inspection and behavior tests for every retained target. Matching stages or valid images alone leave execution obligations open. [Native toolchain contract](design.md#native-toolchain-contract) · [Release acceptance criteria](roadmap.md#acceptance-and-compatibility) |

## Bootstrap and generated artifacts

[Build and bootstrap](build.md#generated-artifacts-and-stage-loop) owns the
current generated C seed, regeneration, stage comparison, and promotion. The
native seed acceptance criteria are in [Roadmap](roadmap.md#acceptance-and-compatibility).

## Tools and validation

Formatter, analyzer, linter, test runner, package, documentation, collector, and
LSP implementations live under `tools/`. Shared source and checking APIs own
language behavior; each tool adds its own presentation or workflow policy.
Build and CI orchestration still includes Python and shell until the native
control plane covers their required contracts.

Handwritten behavioral fixtures live in `tests/`. Analyzer and manifest fixture
directories retain their input boundaries. `quality/` owns rule registries,
baselines, and generated-test contracts. Anvil's Core generators and laws
are Ouro programs; its Python harness supplies process supervision,
source-bound receipts, and independent surface/runtime expectations. C runtime
selftests remain beside the runtime they exercise.

[CI](ci.md#validation-matrix) owns the required checks for these layers.

## Repository map

| Path | Purpose |
| --- | --- |
| `compiler/` | Ouro frontend, checking, and backends |
| `compiler/native/` | Native lowering, MIR, x86-64 encoding, PE32+ and ELF64 writers |
| `runtime/` | Transitional C host, browser support and Ouro runtime implementations |
| `compiler/stage0/` | Committed generated bootstrap artifacts |
| `std/` | Standard library |
| `tools/` | User and repository tools |
| `samples/` | User-facing examples and input/output companions |
| `tests/` | Handwritten behavioral and acceptance fixtures |
| `quality/` | Policy, baselines, generated-test laws, and historical corpora |
| `scripts/` | Transitional host build, validation, and release orchestration |
| `docs/` | Canonical documentation and generated `api/` reference |
| `site/` and `editors/` | Website and editor integrations |
| `.github/` | Hosted workflows and contribution forms |
| `_build/` and `_cache/` | Ignored local outputs |

### From a feature to its tests

Run the checks from the repository root in a POSIX-compatible shell after
setting up the [build requirements](getting_started.md#requirements).

The [compiler-checking suite](ci.md#validation-matrix) registers the
following fixtures in [`suites.ouro`](../tools/test/suites.ouro). Use the
fixture names to find their results in a suite report.

| Area | Fixture and expected behavior |
| --- | --- |
| Source locations | [`source_origin`](../tests/source_origin_tests.ouro) checks original declaration ranges, including imported definitions and generated accessors. See also [token and span checks](canonical_source.md#regression-checks). |
| Native replay | [`native_lower`](../tests/native_lower_tests.ouro) accepts checked input and rejects altered bodies, primitive metadata and foreign signatures. |
| MIR validation | [`native_mir`](../tests/native_mir_tests.ouro) checks that uninitialized locals fail even at the code generation entry point. |
| PE address lookup | [`native_source_debug`](../tests/native_source_debug_tests.ouro) checks range boundaries, ambiguous ownership, malformed maps and preservation of unsigned image bytes. |
| Linux emission | [`native_linux_source`](../tests/native_linux_source_tests.ouro) checks scalar source compilation. Running the emitted image on Linux is a separate target check. |

- **Non-positive inductive declarations.** The declaration checker emits
  `CheckNonPositive` when the positivity check rejects a declaration. Run the
  compiler-checking suite and look for `compiler_fault`, which pairs
  `CHK.positivity` with `CTL.positivity`, and `compiler_positive`, which tests
  the rule directly. The suite report should show both fixtures passed.
  [Declaration checker](../compiler/file_elab.ouro) ·
  [Positivity check](../compiler/file_elab_positive.ouro) ·
  [Diagnostic tests](../tests/compiler/diagnostics/compiler_fault_tests.ouro) ·
  [Direct rule tests](../tests/compiler/diagnostics/compiler_positive_tests.ouro) ·
  [Compiler-checking commands](ci.md#validation-matrix)
- **Generated API pages.** `tools/doc.ouro` calls `doc_module` and `doc_render`.
  The `doc_selftest_fixture` and `doc_selftest_api` cases compare generated
  pages with an independent expectation and the committed reference. Run
  `sh scripts/doc_suite.sh` to verify both comparisons.
  [Doc tool](../tools/doc.ouro) · [Doc model](../tools/doc/model.ouro) ·
  [Doc selftests](../tools/doc/selftest.ouro) ·
  [Independent expectation](../scripts/ourosmith/surface/doc_contract.py) ·
  [API regeneration](build.md#generated-artifacts-and-stage-loop)
