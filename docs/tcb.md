# Trusted computing base

The trusted computing base (TCB) consists of the components that must
work correctly for a specific claim to hold. Begin a review by identifying
that claim. Compiler acceptance, executable behavior and reproducible
builds depend on different components.

| Question | What to examine |
| --- | --- |
| Did the compiler check the intended source and imports? | [Source resolution](#source-resolution), declaration order and the [pure checker](#pure-dependency-closure). |
| Can native lowering use a supplied program? | [Exact replay](#native-replay), primitive metadata, emission bodies and proof dependencies. |
| Will the executable behave as intended? | [Host and runtime assumptions](#current-host-assumptions), target-specific lowering and execution tests. |
| What does a successful build establish? | [Project metadata and evidence](#project-metadata-and-evidence), [bootstrap inputs](build.md#c-bootstrap) and [assurance limits](#assurance-limits). |

## Compiler checking boundary

The [source pipeline](architecture.md#source-and-frontend) must supply every
reached declaration, including imported bodies and effect roots. The pure
checker receives an ordered plan. It has no filesystem access to discover
an omitted unit. To check a source tree, use the
[compiler entry points](kernel_design.md#core-and-declarations) with the
complete import closure.

[`compiler/file_elab.ouro`](../compiler/file_elab.ouro) checks declared
types, bodies, inductive parameters and constructors, positivity, structural
recursion and primitive contracts. Malformed input, rejection, exhaustion
and cancellation remain errors. Only a completed traversal returns the
accepted environment. Positivity certificates depend on actual entries
in the earlier environment. Constructor reservations alone do not
invalidate a certificate.

The [repeated work check](architecture.md#checking-and-checked-data) can
reject a source build after declaration and erasure checks. It reads the
accepted environment and emission bodies. It cannot change a body, accept
a rejected declaration or authorize native replay.

### Source resolution

`compiler/module_registry.ouro` and `compiler/module_names.ouro` resolve
source-module names before the ordered declaration plan reaches the checker.
They determine what a name denotes and which declarations are visible.
Visibility controls references. It never removes a reached declaration
from the checker input.

The name cache lives within one rewrite batch and derives only from that batch's
immutable member list. It stores no declaration-checking results.

The transitional C frontend accelerates `module_lookup` only after the generator
binds its alias, `lookup`, and `eqNat` to their canonical source owners and checks
their complete source shapes and data layouts. It scans canonical packed keys
that fit the host word, preserving the first matching payload and leaving the
unvisited tail untouched. Unsupported key or list shapes call the captured
original function with the complete original list. This host walk adds no
declaration acceptance authority and does not establish native independence.

The packed lowerer can also accelerate `lookup_def_info`. The packer checks
the [lookup body](../compiler/lower_env.ouro), the
[`DefInfo` layout](../compiler/pipeline_abi.ouro) and the equality and list
bindings used by `lookup_local`. The index belongs to one lowering call and
only applies to the original definition list. The first matching row wins,
even when it has no implicit parameters. Keys outside the index range use
a linear scan. If the host cannot compare the keys or read the list, it
calls the original Ouro function from the head of the list.

The [source directives](syntax.md#source-directives) run inside the source
pipeline. Their expansion affects which program the compiler checks.
Reflection projects source signatures before elaboration. The parser and
checker still validate the complete expanded module. Static expressions
use the existing dependency check and normalization limits. The checker
does not validate the choice of a serialization format or whether a macro
represents the author's intent.

The [incremental path](../compiler/incremental_units.ouro) can reuse
preparation and parsing within one process. Its input comparisons are part
of source resolution. The source unit cache holds no checked declarations
or proof results. The [edit checker](../compiler/edit_check.ouro) separately
validates the reusable declaration prefix against the new plan. A live
session accepts a new snapshot only after checking the remaining declarations,
module coverage, erasure, repeated work and static evaluation. The hosted
[fast check](tooling.md#fast-checks-while-editing) stores declaration
fingerprints on disk for reporting only. They cannot authorize a skip
or supply checked entries to the compiler.

The parser records each private declaration and its generated members in the
owning source unit. Module resolution keeps owner-local access and removes
those members from external plain, selected, qualified, local-open, transitive,
and generated record-grant scopes.

Record preprocessing uses canonical source paths and local import bindings to
select the shape of a qualified literal or projection. It preserves the
qualified type and base, and fails when the aliased file does not own the
record accessor. Generated constructor and accessor references carry exact
marker, owner, and member grants for atoms actually emitted by record sugar.
The module resolver validates those grants against the file's effective
import scope, so a selective edge cannot expose a hidden accessor through
record syntax. Raw source cannot spell the marker separator, and each
generated reference still passes through module resolution and the complete
declaration checker.

The text-only record preprocessor rejects output that
would require this metadata. Dotted expression references left after import
preprocessing still undergo projection validation when the record registry is empty.
Comments and quoted literals cannot activate that path, and an unknown prefix
cannot establish a module owner.

When a qualified reference resolves to a global name also used by a lexical
binder, the module pass interns a distinct binder ID before lowering. It
rewrites bound uses with that ID and keeps the qualified reference attached to
the global declaration.
The direct declaration compiler rejects any residual expression-level `open`
before desugaring or lowering. Only module resolution may erase that scope.

The declaration plan derives definition membership from its supplied name
list using the numeric-name index. Filtering retains Core order, duplicate
bodies and complete terms.

Character literals are decoded by `compiler/source_text.ouro` and the lexer
into `TNat`/`ENat` values. The decoder rejects noncanonical UTF-8, surrogates,
out-of-range scalars and multi-scalar payloads before ordinary Nat checking.
Preprocessors and tools preserve or skip the original quoted bytes at an
identifier boundary. Literal validation remains with the decoder. This
syntax adds no Core form, primitive type, runtime role or bootstrap ABI.

Machine literals use the registered type and constructor keys in the
import closure. A name alone grants no binding. Integer literal syntax
checks the range before constructing a word. Explicit calls to an integer
`ouro.<word>.literal` intrinsic preserve the low bits of a `Nat` of any size.
The [registry](../compiler/primitive_registry.ouro) checks the nominal
argument and result types. The [floating-point converter](../compiler/literal_float.ouro)
computes the bit pattern using integers before the existing reinterpretation.
These operations are pure and give no authority to run IO during checking.

### Diagnostic metadata

The [frontend](architecture.md#source-and-frontend) attaches diagnostic
data to the result of the original traversal. The renderer can report a
known owner or span. It cannot infer a missing owner from the root path,
the first matching name or a source scan.

| Producer | Information retained |
| --- | --- |
| `compile_program_with_location` | Failing occurrence, resolved name and phase (future slot, duplicate, future global, surface or Core). `compile_program_with_owner` drops the occurrence. `compile_program_result` and `compile_program_located_result` recover the original `CompResult`. |
| `lower_expr_env2_with_cause` and `lower_run_with_cause` | Direct list and named-hole failures. Ordinary lowering drops the cause and preserves `LowerVal`, `Surface` and hole IDs. |
| [Driver](../compiler/driver.ouro) `compile_checked_*_with_origin` | The resolved declaration's source unit and cause when known. `source_result_comp` retains the error or checked payload. `source_failure_diagnostic` supplies the known owner to the split C renderer. |
| [Source excerpts](../compiler/source_failure_excerpt.ouro) `source_failure_excerpt` | After rejection, use the [file parser](../compiler/parser_file.ouro) callback `parse_file_visibility_with_occurrences` to locate the reported owner in the captured input. This lookup cannot change the checker result or diagnostic code. |

`compile_checked_from_decls_with_origin`, `stitch_checked_source_with_origin`
and `stitch_checked_units_with_origin` carry these results through the same
declaration plan. Contexts, seen names, future declarations, fuel and
structural Core checks still determine the preflight result.

The optional `compile_checked_units_with_source_origins` entry keeps the
checked source packet and intern table alongside a map of preprocessing
regions and parser occurrences. Invalid regions prevent use of the map and
leave the original `SourceResult` available. Ambiguous ownership stays
unknown. Public constructors allow callers to construct these records, so
they cannot authenticate a native address map or establish acceptance.

Building the map requires no additional IO or intrinsics. It measures
retained suffixes and output prefixes repeatedly and revisits lists when
composing regions and matching occurrences. Measure time and retained
storage separately before using this nonlinear path on large inputs.

### Pure dependency closure

The [checker module list](../tools/repo_gate/checker_boundary_paths.ouro) defines the
pure dependency closure for the repository gate and analyzer. Clients may call
the public checker. The [boundary gate](../tools/repo_gate/compiler_boundary.ouro)
also checks which compiler modules may construct a checked result.

| Responsibility | Modules |
| --- | --- |
| Data and terms | `std/types.ouro`, `std/prelude.ouro`, `std/data.ouro`, `std/natx.ouro`, `std/listx.ouro`, `compiler/base.ouro`, `compiler/core.ouro`, `compiler/file_check_model.ouro` |
| Surface elaboration | `compiler/surface_elaboration.ouro` |
| Primitive contracts | `compiler/primitive_model.ouro`, `compiler/primitive_contracts.ouro`, `compiler/primitive_registry_base.ouro`, `compiler/primitive_registry.ouro`, `compiler/primitive_check.ouro`, `compiler/primitive_roles.ouro` |
| String reduction | `compiler/string_nf_bytes.ouro`, `compiler/string_nf_values.ouro`, `compiler/string_nf_eval.ouro` |
| Environment and resource accounting | `compiler/file_check_environment.ouro`, `compiler/file_check_work.ouro` |
| Declaration checking | `compiler/file_elab_core.ouro`, `compiler/file_elab_lookup.ouro`, `compiler/file_check_result.ouro`, `compiler/file_elab_positive.ouro`, `compiler/file_elab_term.ouro`, `compiler/file_elab_infer.ouro`, `compiler/file_elab.ouro` |
| Dependent refinement and constructors | `compiler/file_refine_scope.ouro`, `compiler/file_refine_case.ouro`, `compiler/file_refine.ouro`, `compiler/constructor_closures.ouro` |
| Execution relevance and proof provenance | `compiler/execution_erasure.ouro`, `compiler/proof_dependencies.ouro` |

These modules may import only other modules on the list. Primitive and
foreign declarations in the program being checked are data. The checker
verifies their identities and signatures without running them. The shared
types in `std/types.ouro` follow the same restrictions as the helpers in
`std/prelude.ouro` and `std/data.ouro`. Representation annotations grant no
host access.

The `compiler-boundary` repository profile runs three blocking checks.

| Check | What fails |
| --- | --- |
| `compiler-checker-dependencies` | Imports outside the allowlist, invalid import paths, empty modules or the tokens `axiom`, `intrinsic`, `extern`, `effect`, `perform` and `handle` in checker code. |
| `compiler-checked-value-owners` | References to the [restricted constructors](#checked-values) outside their allowed compiler modules, including qualified references. |
| `compiler-boundary-documentation` | A missing boundary or checked-values heading, module path or constructor owner on this page. |

The source checks use the shared positional tokenizer. Comments and quoted
text cannot introduce imports or declarations. An unreadable, unsafe or
truncated source inventory blocks the profile. The documentation check
looks for required text. Reviewers must still check that the descriptions
match the implementation. A new checker dependency requires an intentional
update to the allowlist and this page. See the
[boundary fixtures](../tests/repo_gate_boundary_tests.ouro) and
[CI profiles](ci.md#local-profiles).

## Checked values

The [checked program](../compiler/checked_program.ouro) carries the intern
table, environment entries and an ordered list of definition bodies for
emission. Its constructor is public. CI restricts which compiler modules
may refer to the following constructors.

| Constructor | Allowed compiler modules |
| --- | --- |
| `CheckedProgramOf` | `compiler/checked_program.ouro`, `compiler/pipeline_support.ouro`, `compiler/checked_program_output.ouro`, `compiler/native/lower_boundary.ouro` |
| `DeclarationsOk` | `compiler/file_check_model.ouro`, `compiler/file_elab.ouro`, `compiler/pipeline_support.ouro`, `compiler/native/lower_boundary.ouro` |

The [source pipeline](../compiler/pipeline_support.ouro) resolves literals,
checks the declaration plan and checks execution erasure before constructing
a program. It looks up each requested body in an index of accepted
definitions and axioms. Lookup preserves the requested order and uses the
first matching entry. A missing or bodyless item returns `ErrCode 46` with
the requested name.

For a [static definition](../compiler/static_eval.ouro), the compiler first
checks the original program. The declared type and body share a strict
dependency traversal, visited set and work budget before either can discard
an assumption by reduction. The compiler normalizes the body in the environment of
accepted predecessors and checks the resulting value against the declared
type. Only closed constructor data and string values can replace the body.
An unsupported result or an exhausted evaluation budget rejects the definition.

### Native replay

The [native boundary](../compiler/native/lower_boundary.ouro) treats the
contents of a supplied `CheckedProgram` as unverified. The public
`lower_recheck_program` entry performs three checks in order.

1. Rebuild the declaration list from oldest to newest and check it in
   `CheckExactCore` mode from an empty environment. A rejected declaration
   reports its name, phase and failure. Resource exhaustion stops replay.
2. Compare entry IDs and kinds, primitive identities, execution and GC
   policies, specializations, foreign ABI signatures and representation
   roles. A mismatch produces `LowerMetadataMismatch`.
3. Compare the supplied emission list with all definition bodies from the
   fresh environment in declaration order. A different length, an ID out
   of order or a body that fails bounded Core equality produces
   `LowerBodyMismatch`. Exhaustion is a separate error.

Replay covers the supplied declarations. It retains the supplied intern
table and cannot establish the origin or completeness of a source tree.
The [lowering tests](../tests/native_lower_tests.ouro) exercise forged
metadata, invalid declarations and missing or duplicated bodies.

[`native_prepare_rechecked_program`](../compiler/native/lower.ouro) then
checks execution erasure and binds the replayed program to its fuel in a
privately constructed `NativeRecheckedProgram`. Automatic lowering passes
the same value to the managed and scalar branches. Direct lowering entries
that take a `CheckedProgram` run their own replay.

### Emission and proof dependencies

`compiler/erasure_checked.ouro` uses the same normalized telescope for global
type families and local parameter annotations. A parameter whose type ends in
a sort is erased, including constructor fields and case binders. For executable
calls, emission checks the callee's original parameter before dropping an
argument. An inductive type application retains its value indices and has
no runtime calling convention.
C emission rejects a type family supplied to a retained polymorphic slot
with code 50 and the one-based argument position.
This view never replaces checked declarations or diagnostic snapshots. Resource,
reduction and unsupported residual type-computation failures stop emission.
The C adapter isolates preparation temporaries per accepted body and retains
the typed result before releasing that body's temporary arena.
The packed C driver classifies type globals once for each emission. Runtime
shims and deferred body preparation use the same classification from the
accepted program, fuel and lookup environment. Older packed frontends use
their existing classification and preparation entry points.

For `std/collections.ouro`'s `split_at`, C emission and managed native lowering
can select the single-pass implementation. The source definition reduces to a
pair of `take` and `drop`, including for open arguments. The emission pass checks
the complete selector and both operation types against the registered `Nat`,
`List` and `Pair` identities. A checked theorem must map `P (reference A n xs)`
to `P (implementation A n xs)` for every predicate `P` on the result.

The strict proof check follows that theorem's dependencies. A missing certificate
or exhausted proof budget uses the original body. Errors from preparing the
original body still stop emission.

The logical reference keeps its two list operations for open reduction. Its
line-scoped `PERF-024` exception is paired with the managed phase test, which
requires the single-pass callee in both emission paths for the actual standard library.

[Executable erasure](../compiler/execution_erasure.ouro) uses the checked
`ouro.erased.apply` and `ouro.erased.function` identities. When either marker
is present, source checking and native preparation inspect all reached
definition bodies. A relevance walk rejects runtime occurrences of erased
binders, including through nested lambdas and fixpoints.

The bounded [dependency walk](../compiler/proof_dependencies.ouro) inspects the
original checked witness, its declared type and their transitive checked signatures
and bodies. It includes inductive constructor types and intrinsic
specializations. It rejects axioms,
externs, runtime actions, erasure markers and unbound references. Both walks
fail on resource exhaustion.

The emission view leaves the accepted logical terms intact and uses type-erased
binders to preserve local indices. Calls to a named erased telescope must provide
checked witnesses for its marked slots. The projected call retains the original
order of the other operands.
[Checked execution erasure](syntax.md#checked-execution-erasure)

The [`ouro.checked-program.v1` dump](kernel_core_artifact.md#current-checked-snapshot)
supports diagnostic comparison. It cannot authorize skipping any of these
checks. Caches, generated outputs, analyzer reports and build receipts also
remain outside compiler acceptance.

## Current host assumptions

The [C producer](#c-producer-and-windows-paths) depends on the
[frontend's allocation lifetimes](#frontend-allocation-lifetimes) and
[allocation scopes for pure calls](#c-hosted-pure-calls). For a Windows
executable, also check [native lowering](#native-lowering-and-pe-validation),
[MIR validation](#mir-budgets-and-validation-order) and the
[managed heap](#native-windows-managed-heap). The [browser runtime](#browser-runtime-lifetimes)
has separate ownership and suspension rules.

### C producer and Windows paths

The transitional C codegen preserves the full six-argument `codegen_block`
fallback contract, including canonical liveness facts. Safepoint root clearing
uses the Ouro liveness and clearing operations; incomplete facts remain errors.
Descriptor metadata deduplicates complete host-representable symbol IDs without
a 16-bit cutoff. Unrepresentable or malformed metadata declines the fast path
before publishing a registry. The frontend-host suite compares these paths with
canonical metadata and emitted bytes, including forced fallback. This is
regression evidence within the existing execution assumptions, not a new
program-acceptance authority.

The working producer still uses committed stage0 C, a system C compiler, the
repository C runtime and IO adapters, and Python/shell build orchestration.
Windows producer tools reserve a 2 GiB PE stack so the native-build cone can
be checked and emitted without `STATUS_STACK_OVERFLOW`; that reserve is a host
limit, not an acceptance judgment. The C printer walk budget (`print_c`
`big_fuel`) is the same kind of host emission limit and does not change
checker acceptance.

The Windows C host converts the wide command line to strict UTF-8. Bootstrap
file opens, checked reads, and path probes convert UTF-8 paths to UTF-16 and
reject invalid encoding. Legacy C directory mutations and file copies use
narrow paths. These conversions take place outside declaration checking.
[Build entry points](build.md#entry-points) and
[filesystem mutations and path resolution](effects_design.md#filesystem-mutations-and-path-resolution)

### Native Windows managed heap

The Windows native backend and Ouro raw runtime have a separate, limited
execution path. A native PE fixture does not establish a native compiler
bootstrap or garbage collection; those require their own end-to-end checks.

Managed object storage uses `HeapCreate`, `HeapAlloc`, `HeapFree` and
`HeapDestroy` through typed NoGc Windows extern declarations. These APIs join
the platform allocation assumptions; checker acceptance, object headers,
descriptor checks and exact shadow-root tracing retain their existing owners.
The private heap is used only for published managed objects. Its allocation
path cannot collect or call user code between an OS allocation and publication.

Only exact owned allocation bases reach `HeapFree`; mappedness and
`HeapValidate` are not accepted as ownership proofs. Empty-owner destruction
requires an empty allocation list and zero object/requested-byte counters.
An OS release failure preserves the remaining objects or heap handle.
The private context gains one raw handle word after its allocation budget;
native images and raw context clients must be rebuilt for that footer.

### Frontend allocation lifetimes

The split frontend host bounds temporary allocations around the canonical
Ouro lexer, lowerer, preflight compiler, elaborator, and declaration checker.
Preflight and elaboration callbacks retain their results before releasing their
temporary storage; the Ouro pipeline still selects each pass and fallback.

The indexed preflight derives first and last name positions from the
ordered surface declarations. An earlier first position identifies a duplicate.
A later last position identifies a future reference for the same fuel-bounded
surface traversal.

For multi-file compilation, the split frontend supplies an
item scope to `compile_program_with_location_indexed_with`. Each item borrows
the prepared indexes and the ordered traversal's arguments. Older export tables
use the same item scope with the list-based callback.

The lifetime adapter retains the failure phase and error, or the future suffix and
Core term, in the caller before releasing the isolated context. Both routes preserve declaration
order, fuel, first-error metadata and context advancement.
Downstream declaration checking determines compiler acceptance.
The fallback depth predicate preserves the existing threshold condition;
it does not replace the complete hole scan or declaration checking.
The curried compilation entry
isolates its phase and permanent banks from the caller, then copies the checked
result and diagnostic metadata into the caller's restored allocation context
before freeing compiler storage. This lifetime machinery does not choose types,
declaration order, fuel outcomes, or acceptance judgments. The C-hosted
native-build driver uses the same `compile_checked_units` seam so a
compiler-sized program does not retain every parse and check temporary.

Temporary contexts use a 64 KiB minimum for the first block of each phase and
permanent bank. Subsequent blocks grow by two up to the existing 1 MiB block
size; larger requests retain their aligned size. This policy follows the
exchanged banks, so survivor copies use the restored caller's policy. Root and
static banks keep their 1 MiB minimum, including static allocation inside a
context. Released blocks of the standard 64 KiB to 1 MiB sizes are kept for
reuse by any bank, newest first, up to 64 MiB in total; other blocks, blocks
beyond that bound, and every block in AddressSanitizer builds return to the C
heap. Alignment overflow fails before allocation. Clone
ownership, allocation counters, checker authority and native acceptance remain
separate from this reserved-block policy.

The C runtime shares chains of up to 255 unary tag-1 constructors rooted at
the shared tag-0 nullary. It allocates the table on first use in the static
bank. Each cell keeps its original tag, arity and child pointer, including
when another inductive type uses the same constructor layout.

For standalone C programs the Ouro emitter can write a closed chain of eight
or more such constructors as a single `ouro_ctor_chain` call. The helper
builds the same cells with `ouro_ctor`. The emitter checks the full chain,
including the nullary base, within the original expression fuel. It does
not infer a Nat type from the tags. Named bootstrap modules and browser
emission retain the expanded form.

Static cells are immutable and never released, so the runtime remembers the
packed value of a successor chain rooted in the static bank. At most 1 MiB of
such values is built in the static bank; past that bound, a result that needs
allocation is rebuilt in the current bank on each use. Chains rooted in other
banks are packed on every use.

The `lower_recheck_program` host wrapper supplies that same bounded declaration
callback to Ouro's exact replay. The callback resolves and captures the canonical
checker once when constructed. Each declaration uses isolated allocation banks;
the result returns to the caller's restored allocator and shares caller-owned
terms and earlier accepted entries. The ordinary public entry still selects the
canonical checker; declaration order, metadata equality, complete body lists,
fuel failures, and rejection semantics remain Ouro-owned.

Indexed normalization, type-former classification, managed preparation, and
per-function lowering use nested temporary allocation contexts. Each wrapper
returns the complete canonical result, including typed failures, to the restored
caller; immutable arguments and captured lookup environments remain borrowed
from that caller. These boundaries do not cache callback results or implement
normalization, classification, checking, or MIR decisions in C.

Managed finish stays outside them because its compiler and generated-getter state retain
allocator pins. This temporary C-host lifetime mechanism is not evidence of
native toolchain independence.

### C-hosted pure calls

The canonical `compiler/source_name_index.ouro::source_name_compare` also uses
the existing pure binary scope. The wrapper borrows its raw closure and both
arguments before entering the context. Both raw curry applications run inside
that context. Its complete Ordering returns to the caller before comparison
temporaries are freed. The Ouro body still compares full canonical Nat values
and chooses the lexicographic result; C does not compare names or narrow bytes.

The installer requires the exact public body, imports, Nat/List/Ordering shapes,
original source owner and getter, binary curry, cache and installed wrapper.
It retains every generated helper body. The internal `source_name_compare_scope`
export alias leaves user homonyms intact.

Source, installer and runtime hashes bind the frontend caches. Selected TU hits
replay the installed-form guard; full and packed hits verify signatures and output hashes.
This boundary limits retained work across comparisons. It does not limit the
cost or peak storage of one comparison or establish native acceptance.

The canonical `std/data.ouro::elem` uses the same scope at erased arity three.
The predicate, target and list remain borrowed from the caller. All three raw
curry applications run inside one context after the third argument arrives.
The complete Bool returns before that context is freed. The Ouro body keeps
both eager `orb` operands, full list traversal and the supplied predicate;
the wrapper does not implement membership or change callback evaluation order.

The installer checks the exact public `elem` and `orb` bodies, sole imports,
Bool/List declarations and representations, original owners and unique getters,
all six generated helpers, cache and installed form. The `orb` dependency is
resolved locally; only the internal `elem_scope` alias enters the closed route
inventory. Generic name hooks and user homonyms keep their existing behavior.

Source, installer and runtime hashes bind the frontend caches. Selected TU
hits replay the installed-body guard; full and packed hits verify signatures
and output hashes. This boundary limits retained work between
saturated calls. It does not bound the peak storage of one traversal, reclaim
caller recursion frames or establish native acceptance.

The C-host tool builder scopes `std/crypto.ouro::sha_compress` and its private
`sha_compress_words` worker. Streaming updates call the word worker directly.
Each scope returns the complete hash state before releasing the temporary
message schedule and round values. The builder resolves the original
source-owned getter and verifies the installed wrapper. Only the in-place
hook resolves the private getter. Export aliases require public declarations.
The SHA-256 algorithm and its inputs stay in Ouro.

The C-host synthesis worker uses the same private getter checks for
`synthesis_cached_packet`. Each multi-file probe or substitution borrows
its inputs for one call. The existing three-argument allocation scope
returns the next source cache and the complete result before releasing
temporary values. Ouro still checks every candidate.

### Browser runtime lifetimes

The experimental [browser scalar ABI](../runtime/browser/abi.mjs) admits
synchronous functions with scalar arguments and results. Its loader accepts a
compiled WebAssembly module with no imports and exactly the declared function
exports. A trap or an invalid result encoding retires the instance. Closing the
instance disables calls through previously returned wrappers.

A synchronous scalar export creates a C heap context before boxing input. It
computes and validates the result while the context is live, copies the
scalar, then leaves the context without a survivor. Generated calls use
`ouro_app`, which can reclaim single-use closures. Handwritten host calls
borrow reusable closures through `ouro_apply`. The call finishes before any
host suspension or reentry. A trap can leave an open context and requires
instance retirement.

The browser builder passes `OURO_EMIT_BROWSER_U64=1` to checked C emission.
For a library it also passes the count of generated ABI wrappers (1–64).
The compiler checks and emits every body before selecting the dispatch table.
Each slot must resolve to exactly one generated wrapper name and retains its
original getter ID. The linker can then discard code unreachable from these
wrappers. Diagnostic builds keep the full table.

The C driver binds a global ID to a word operation using the checked primitive
key. Its allowlist is shared with the browser runtime.

The cached function belongs to the static heap. Partial applications and results live in the
caller's heap context. The runtime validates word representations and constructs
checked results using the registered `Maybe` and `Bool` layouts. The browser
mode rejects simultaneous host IO shims. Unsupported operation references fail
during C compilation. [Operation table](../runtime/browser_u64_ops.h) ·
[Word implementation](../runtime/browser/u64.c)

The [browser C shim](../runtime/browser/freestanding.c) traps on C diagnostics
and exit. Its heap growth stays within the maximum configured by the linker.
A Node diagnostic build with checked two-case ADT code completed 2,050 scoped
calls. After warmup, live C storage stayed at 48 bytes and linear memory at
1,245,184 bytes. A request to allocate more bytes than fit in the module
trapped. The diagnostic build exposed memory and counters to the harness. The
C live byte counter includes active, suspended and static banks and
excludes the block cache.

The [C root registration calls](../runtime/ouro_rt.c) are stubs. The
[browser scheduler](../runtime/browser/tasks.mjs) carries JS-owned values.
A [diagnostic bridge](../tests/browser/checked_wasm_closure.c) retains one
Ouro closure in a dedicated allocation bank across a timer. It exposes a
generation token, rejects stale completion or cancellation and resets the
bank when the pending closure finishes or is cancelled. The
[timer test](../tests/browser/checked_wasm_closure.mjs) checks that live
storage returns to its baseline on both paths.

This single slot leaves general suspension of Ouro values outside the
browser ABI. General suspension needs roots for values live at allocation
points, globals, pending continuations, callbacks and host-held values. The
[Windows managed runtime](architecture.md#windows-heap-and-liveness) implements
exact roots on its own target.

For local diagnostics, pass `maxTraceEntries` (1 to 1024) to
`createTaskScheduler`. Recording is off by default. The scheduler owner's
`drainTrace()` returns the retained events in order and the number dropped
since the previous drain. Use `traceId(handle)` to correlate an open task with
its events. Each event contains a scheduler-local task ID, a
state or queue event, monotonic time in milliseconds, and queue entry and byte
counts. A terminal failure can carry a scheduler error code. Other provider
errors appear as `provider-failure`. The diagnostic buffer stores only these
fields. It can be drained after the scheduler closes.

The [owned-byte adapter](../runtime/browser/bytes.mjs) has access to the
module-owned linear memory of its instance. This authority belongs to the
bundled adapter in the `wasm32-browser-bytes-v1` profile. The public interface
exposes a checked transform and close. The adapter checks the module's memory
limits, export signatures, and two disjoint fixed transfer windows. It accepts
an attached view over nonshared bytes. The [C bridge](../runtime/browser/bytes.c)
copies the input into an Ouro value and checks the length and elements of the
result while the scope is live. The adapter reads the output through a fresh
view after the call and returns an independent copy. The packaged loader and
other code running with the same extension privileges remain trusted.

An application binds one named export for its popup. The background checks
the browser-supplied extension ID, page URL and, for a tab sender, the top
frame before it dispatches a call. The message carries decimal strings for
64-bit words and arrays of octets for byte values. The caller and callee
copy these arrays at the message boundary. One call may be active per
listener. [Message protocol](../runtime/browser/webextension/protocol.mjs)

The [public digest adapter](../runtime/browser/crypto-provider.mjs) copies an
accepted `Uint8Array` before it dispatches the task. Its test supplies a
subrange of nonshared `WebAssembly.Memory`. In Node, `grow(0)` and `grow(1)`
both detach the previous view. The digest covers the original snapshot
after growth and overwrite. A later request using the detached view fails.

```sh
node --test --test-name-pattern 'WASM growth' runtime/browser/crypto-provider.test.mjs
```

Public JS byte snapshots can create several copies. The C allocator can reuse
freed storage with its previous contents, and value graph clones can copy
payloads. Secret handling requires provider-owned storage with instance-scoped
opaque identities and explicit close or consumption. Raw secret loans must end
before suspension, reentry or leaving the owning scope. A cleanup guarantee
requires evidence of every authorized copy, normal and cancellation paths, and
the wipe in the optimized artifact. Its scope is the owned storage. Browser
termination and provider-internal copies require separate evidence.

### Native lowering and PE validation

The experimental [Windows kernel target](tooling.md#windows-x64-kernel-image)
retains source checking, declaration replay and execution erasure. Replay
compares the extern target. Lowering checks every extern before pruning and
requires `DriverEntry : RawPtr U8 -> RawPtr U8 -> Runtime I32` before pointer
types lose their pointees. The user target rejects kernel externs. The kernel
target accepts only the checked `ouro.memory` catalog, including for unused
declarations. The emitter validates the erased signatures again.

The [kernel profile](../compiler/native/kernel_profile.ouro) checks all MIR
functions after typed validation. It permits integers, raw pointers and
direct noncollecting calls. It rejects data objects, managed operations,
indirect calls, MIR symbol addresses, division, remainder, explicit traps and
recursion. The longest call path may consume at most 1024 bytes including
frame allocations and return addresses. Inline memory operations add no
callee frame. This budget excludes the caller's existing stack use.

A local `DriverUnload` requires one opaque byte pointer and a `Runtime Unit`
result. The profile checks the erased signature and uniqueness and rejects
direct calls to the registering entry. The emitter obtains the callback
address with a RIP-relative LEA. Before spilling the entry arguments it
stores the address in the x64
[`DRIVER_OBJECT`](https://learn.microsoft.com/en-us/windows-hardware/drivers/ddi/wdm/ns-wdm-_driver_object)
at byte 104. This compiler-generated write trusts Windows to supply the
driver object in RCX. The [WDK assertions](../tests/windows_kernel_layout.c)
check the field offset and width. The compiler does not verify driver-owned
resources or cleanup.

The [kernel emitter](../compiler/native/codegen_kernel.ouro) skips managed
startup and general optimization. It uses the Win64 argument registers,
expands the memory operations in place and writes a
[PE32+ image](https://learn.microsoft.com/en-us/windows/win32/debug/pe-format).
Correctness depends on instruction selection, frame and unwind encoding,
entry selection, relocation and checksum generation. Static inspection
cannot establish Windows loader acceptance, pointer validity or device
behavior. See the [caller obligations](design.md#windows-x64-kernel-memory).

The temporary N1 host also checkpoints the managed preparation result and
lowers raw contracts through the existing Ouro step with per-contract storage.
It preserves contract order, typed failures, and all scalar fallback inputs;
malformed host result or list shapes fail explicitly. These lifetime boundaries
do not replace managed finish or the complete MIR check.

The PE byte-check callback retains its captured input before the allocation
mark and its typed error or unvisited suffix before releasing temporary storage.
Ouro computes the suffix inside that same callback. Byte validity and error
order remain with the same Ouro validator; the C callback does not inspect or
rewrite image bytes.

Bulk PE fixup planning derives a symbol index that retains the first original
symbol for each ID. The existing resolver still checks that symbol's section
and RVA; slot, target and ordering diagnostics keep their original precedence.
Complete image validation continues to reject duplicate and malformed symbols.

The temporary C host evaluates the complete canonical fixup plan in a nested
allocation context, retaining its full patch list or typed error before freeing
the symbol-index and traversal temporaries. Curried arguments and the caller
remain live. The wrapper does not resolve targets, inspect slots or change
patch bytes, ordering, validation or diagnostic precedence.

Inside that plan, a pure Ouro step checks one fixup and returns its complete
patch and next cursor, or the first typed error. Its unary host runner enters
a nested allocation context after the thunk captures its lookup, symbol index,
imports and cursor. It copies new result cells into the caller context and
shares immutable caller-owned inputs before releasing step temporaries.
Bounds, original zero-slot checks, relative origin, target resolution, ordering
and cursor traversal remain in the same Ouro order. The public planner keeps
its signature and patch-list construction. This limits temporary lifetime to
one fixup. The cost of an individual fixup remains unbounded by this scope.

The current native builder binds this runner to its canonical source closure,
exact step and state declarations, and generated unary body, getter, cache and
export inventory. Changed bodies, owners, layouts or declarations fail before
publication. Source, installer, route and runtime hashes remain in the existing
content-addressed build key.

Patch application, indexed fixup resolution, function scanning and 32-bit field
encoding also run in nested allocation contexts. These boundaries preserve
their complete canonical result and caller-owned inputs while releasing
operation-local temporaries; the host does not implement the PE decisions.
After `pe_patch_prefix_step` splits a list, the host may store its complete
prefix as packed bytes. It keeps the original pair if the prefix contains a
value above 255 or exceeds 1024 elements. The suffix still comes from Ouro
and may share storage with the caller.

### MIR budgets and validation order

The MIR node, byte and flow budgets each have a ceiling of 16,777,216
(`pe_byte3_place`, or 256 cubed). `native_compiler_limits` sets all three
budgets to that ceiling. The Ouro checker returns `MirResourceExhausted`
when a requested budget exceeds its ceiling or validation exhausts an active
budget. The C-hosted `mir_check_bounds` adapter checks the same ceilings for
host-representable budgets and calls the canonical Ouro counting and budget
operations. Converting a budget wider than the host integer fails in the C
adapter. [MIR budget definitions](../compiler/native/mir_model.ouro) and
[C host bounds adapter](../runtime/frontend_link.c)

The N1 producer host requires `mir_check_program` to accept the complete
lowered program before GC inference, annotation, GC checking, and
`codegen_checked`. Per-function lifetime callbacks preserve the Ouro checker's
result while reclaiming its temporary allocations.

Inside a function, the canonical type, reachability, and initialized-use callbacks run in nested
allocation contexts. Each callback copies its complete typed result back
before freeing its context. Each instruction's
canonical type judgment also runs in a nested context after its program,
locals and function arguments are supplied. It returns the complete typed
result and borrows those caller-owned inputs.

The outer function mark and captured program remain live. Phase order, declared-flow
facts, fuel, and error selection stay in the existing Ouro callbacks.

[Function validation](../compiler/native/mir_flow.ouro) uses
`mir_check_indexed_flow_with` after the instruction and block checks.
Reachability indexes successors and expands only the newly reached IDs.
Each level costs one fuel step, including the final level that finds no
new IDs. The first unreachable block is reported in declaration order.
The separate `mir_reachable_with` interface lets a callback supply the
next reached-ID list. It keeps the original right fold and frozen seen
set because the callback can observe order and return duplicate IDs.
Its C runner retains the entire list before releasing a round.

Definite assignment starts with the arguments at entry and all declared
locals elsewhere. The predecessor index preserves declaration order. The
first predecessor supplies the initial values. Each intersection preserves
their order and multiplicity. A block publishes its incoming fact before
the next block reads it. Ouro compares complete rounds and charges fuel
through the confirming round. `mir_check_declared_flow_with` still passes
the complete ordered lists to custom predecessor callbacks.

The C runner scopes the reachability check, each incoming set, each
assignment round and the final use check. It retains the complete typed
result or error before releasing a context. Copying all facts together
preserves shared tails. Borrowed inputs and the previous round remain
live until their consumers finish. These scopes impose no fixed upper
bound on the memory needed for one phase.

Retained MIR and codegen contexts follow each supplied
argument and are cleared before frontend compilation resets permanent storage.
Neither successful GC annotation nor executable
encoding substitutes for MIR validation. The Ouro
`managed_validate_parts` / `native_emit_image` path retains the same check.

C wraps around `mir_gc_infer`, `mir_gc_annotate`, `mir_gc_check`,
`x64_encode`, `codegen_assemble`, `codegen_parts`,
`codegen_instruction`, `codegen_block`, and `codegen_body` substitute
equivalent host walks for the same Ouro functions so a compiler-sized
image can finish on the C-hosted producer. Liveness facts are computed by the
canonical Ouro solver in a nested allocation context. The host retains its
complete facts or typed error before releasing temporary storage.

The same two-argument lifetime wrapper retains the result of each Jacobi round. Ouro
resolves edges, schedules predecessors, reads frozen input facts and checks
convergence and fuel. Accelerated function emission runs that same
liveness check first for managed-root
functions, preserving unknown-edge and convergence-budget failures.

The [Win64 block selector](../compiler/native/codegen_ops.ouro) and the C
host use `codegen_block_instructions` for one frame and its liveness facts.
When roots exist, each block checks its successors and propagates the
first missing fact. Scalar frames receive empty live sets. The host retains
the closure across block calls within the function. It copies each complete
annotation result or error to the caller before releasing temporary storage.

At block entry every managed slot may hold a pointer. Before a safepoint,
the selector schedules every such slot outside the live set for clearing.
Only live slots may still hold pointers after that clear. Every instruction
with a managed destination adds it to the candidate set, including the
result of the safepoint itself. This preserves the old value of a destination
also read as a call argument. No assumption about cleared slots crosses
a block boundary.

The host delegates both entry initialization and safepoint clearing to
the [Ouro root emitter](../compiler/native/codegen_roots.ouro).
`codegen_clear_planned_roots` selects managed slots in frame order.
The loop uses volatile R10 as an index and RAX as zero. Each indexed
store covers one selected slot. A live slot or gap ends the run.

The `codegen_instruction` wrapper covers managed allocation and managed
context instructions. Unrecognized instruction shapes fall back to the
generated closures. The MIR checker retains authority over acceptance.
The Win64 emitter and the C adapter initialize the runtime descriptor table
when the program uses a managed slot, allocation or `MirManagedContext`.
A context-only program stores a zero count at offset 32 on entry.
The diagnostic N1 executable enables progress messages explicitly.
Ordinary generated programs leave them disabled. Failure diagnostics
and exit status are independent of that setting.

### Arithmetic and collection bindings

The `ouro.string.sum_u32_le` identity checks `String -> Nat -> Nat -> Maybe U32`
and remains opaque to conversion. Both execution paths reject a start beyond
the backing byte length, a count beyond the complete remaining words, and a
misaligned nonempty start. The native path validates the String descriptor and
its payload length, then retains the String as the owner of each indexed MIR
load. The sum loop makes no element loads on rejection or for an empty range.
A successful sum uses wrapping `U32` arithmetic and boxes the result after the
reads.

Native Nat multiplication specialization requires a complete checked Core
body that matches its template, an exact checked addition dependency, and the
registered Nat shape. Both operands and their product must fit `U64` for
machine multiplication. For a right operand above one, the upper bound on
the left is `U64_MAX / right`. Otherwise the product always fits if both
operands fit. On overflow the native backend calls the captured original
body, which recurses on its first argument. When only the right operand fits
`U32`, the backend passes it first. Both operands have already been evaluated
in source order. The checker still reduces the original term.

The native quotient and remainder specialization checks exact repeated-
subtraction Core bodies, their subtraction and comparison dependencies, and
the registered Nat and Bool shapes. Unsigned division requires two valid
`U64` operands and a nonzero divisor. The original checked body handles
wide operands and zero divisors.

The transitional C runtime's existing Nat arithmetic bindings use compact
small values and arbitrary-length 32-bit limbs for larger naturals. Addition,
multiplication, comparison, saturating subtraction, constructor matching and
decimal formatting preserve values beyond the host word width. Heap-context
copies retain the limbs. Host-size conversions reject overflow; only the
explicit Word32 operations and byte conversion discard high bits. These remain
runtime assumptions in the existing C host boundary, exercised by arithmetic,
conversion and lifetime regressions and the bounded-process API laws.

Ordinary C emission extracts the checked body of each definition. A local
or imported function named `add32`, `reverse` or `eqNat` retains its source
behavior, including under partial application. Standalone emission and
`eval` use the same path.

Transitional flat tools, split frontend units and the self-host backend bind the existing C `add`,
`mul` and saturating `sub` fast paths to the canonical `std/prelude.ouro`
declarations. The subtraction contract requires the complete typed recursive
body and both value curry parameters. Runtime regressions must cover full Nat
values, Peano and packed inputs, saturation and retained partial applications.

If `std/data.ouro` belongs to the ordered source closure, the same installer binds
its exact `compareNat` declaration to the existing C comparison. It checks the
Nat layout and the unrepresented, nullary Ordering constructors `LT`, `EQ`,
`GT` in declaration order. Closures without `std/data.ouro` retain the existing
add/mul/sub contract and do not require that owner.

If `compiler/base.ouro` belongs to the closure, its exact public `eqNat`
body and sole `std/data.ouro` import also bind the existing C equality.
The installer requires the canonical Nat shape and representation and Bool
constructors `True`, `False` in that order with the `ouro.bool` representation.
Closures without that source owner do not receive this equality binding.

The same owner supplies `memNat`. The installer verifies the typed source,
the captured Nat followed by the List, and the seven generated helpers,
including the call to that owner's `eqNat`. Only this definition can use the
existing C membership operation. During lowering it can consult the current
expression's index for the exact constant or inductive name list. Other
queries use the normal List search. No index survives the expression.

The same producer entry point also binds the canonical `std/prelude.ouro`
`length` declaration to the existing C List length operation. This separate
List contract requires the exact body and sole `std/types.ouro` import, the
canonical Nat layout, and List constructors `Nil`, `Cons` in that order with
the `ouro.list` representation. Its Type binder is erased; one value curry
parameter remains. User homonyms retain their bodies. The existing C host
must count compact Lists, concatenation nodes and packed bytes without losing
branches or narrowing the Nat result. The source and generated-family guards
do not establish those runtime properties; focused runtime regressions are
required before this binding is accepted.

The canonical `append` declaration also binds the existing C concatenation
operation under the same Nat and List layout contract. Its Type binder is
erased. The generated fix captures `xs`, then matches `Nil` and `Cons` before
capturing `ys` in each branch. The installer requires that exact getter and
all five helper bodies, including the constructor tag, field order, recursive
self and tail arguments. This binding preserves user homonyms and introduces
no new runtime operation. Concatenation nodes must preserve List element order
and values when unfolded; their runtime laws require behavioral regressions.

The canonical `std/data.ouro` list `reverse` uses that verified `append`
getter. The installer checks the source rule and all four emitted helpers,
including the recursive call on the tail and the singleton containing the
head. The backend verifies prebound getters from the archived producer and
checks the same bindings again when reading installed output.

The installer checks exact source bodies and imports, ordered source owners,
distinct getters, caches, the required value curry parameters, and complete generated helper
families before publication. Imported private scopes retain the same Nat/List
binding; user definitions with the same names retain their own bodies.

The flat C build of the PE writer binds the canonical `std/data.ouro` list
`drop` after checking its source and generated getter. The C runtime advances
an immutable list cursor iteratively and can skip a packed byte range in one
step. Zero preserves the original list. The runtime must preserve the suffix
for ordinary constructors, packed bytes and concatenations, including counts
larger than a host word. The PE writer still checks the original section
bounds and the prolog at the resulting cursor.

The installer removes the replaced canonical function bodies only when no
remaining generated code refers to them. Raw and already-bound producer forms
must satisfy the same contract. Cache keys bind the selected source owners and
binding helpers; installed cache readback requires the exact bound form.
An unbound fast Nat, List length or append call is rejected. This does not
change checker acceptance or establish native toolchain independence.

The separately pinned historical bootstrap bridge retains its archived
arithmetic bindings. Its regeneration mode has distinct cache keys and is not
exposed by the current tool or frontend CLI.
When that bridge builds `bridge2`, it emits the bound Nat and List getters
directly. The driver disables frontend caching and requires that neither
the output C file nor the regeneration manifest exists. It checks the
source owners and exact bound getters, including `memNat`, and
rejects leftover helpers. In this archive the C host also bound a two-argument
`nth` returning `Maybe A` to the three-argument `std/listx.ouro` function
returning `A`. For that getter only, the installer verifies the source owner,
declaration, import and exact old getter, then restores the checked cases for
the default, index and list. Current frontend emission still requires the raw
`memNat` body and its seven helpers.

### Runtime calls and filesystem operations

Native managed startup adapters resolve `ouro.runtime.argv` and
`ouro.runtime.env_get` through checked primitive identities and normalized
types. Their raw Windows helpers require a checked ordinary body with the
complete pointee types and a raw lowering contract for that same declaration
ID. Names, erased pointer shapes, or an extern/axiom replacement alone do
not authorize a call. Raw staging never casts a managed pointer into an OS
pointer. Windows buffer ownership and Unicode API behavior remain runtime
assumptions outside the pure checker. Stdin actions use the same checked
ordinary-body and complete-pointer-type boundary for their raw reader,
allocator, and release helpers; its Windows handle is process-owned.

The managed compiler retains a canonical lookup environment derived from the
same ordered declarations after the program recheck. Raw-contract updates keep
that environment; helper body, normalization, and signature comparisons still
run for every requested binding. The lookup index carries no separate acceptance
authority.

Helper lookup selects a unique checked declaration by exact ordinary spelling
or one canonical `_ouro_m_<decimal>_<name>` spelling. Lexical-only intern names
are ignored; ambiguous candidates and duplicate IDs in identifier or declaration
rows are rejected. A module envelope does not authenticate source ownership;
checked bodies, complete normalized Core types and raw contracts for the same
declaration ID remain required.

Native file adapters use checked `ouro.fs.read_file` and `ouro.fs.write_file`
identities with the existing String/Runtime/Unit types. Their raw helpers use
the same checked-body, complete-pointee and matching-contract requirements.

C host filesystem read/write and string `of_char_codes` are length-based
temporary adapters for native PE emission.
The temporary C host also executes the checked Runtime pure, bind and loop
operations and the pure [numeric operations](architecture.md#machine-words).
The new integer bindings validate operand widths and represent signed values
by their unsigned bits. Floating-point bindings rely on the host's binary32
and binary64 arithmetic. The checker validates primitive identities and
signatures. These operations add no kernel reduction rules. The adapters
preserve deferred actions and reject malformed loop flags. Windows externs
remain outside the C host.

Windows handle validity, size queries, binary transfers, reparse attributes,
truncation and close results remain runtime assumptions. The write guard
inspects the opened final component before truncation. File scopes track raw
pages and handles separately from managed roots; process-terminal managed
heap exhaustion is handled by the shared allocator, outside local cleanup.

The Win64 buffer executor accepts a closed operation plan. A pure verifier
checks its layout, ownership, loans, initialized prefix, and exit before
allocation. Only the module that verifies the plan can construct the checked
image wrapper. The executor derives addresses from its own allocation and the
checked offsets. Existing raw range checks still apply. Only scalar reads or
a typed failure cross its public result boundary.
[Checked buffer plans](architecture.md#checked-buffer-plans)

The structured `Sys` executor extends this boundary to multiple private
allocations. The checker validates fresh binding order, lexical rights,
deferred ownership and each checked access. Only the verifier can construct
a `Sys` value. The executor realizes storage for each run and returns
scalar reads or an error after raw cleanup. Failed OS release is terminal.
[Structured buffer programs](architecture.md#structured-buffer-programs)

The parallel U32 launch intrinsic is private to its checked runtime source
unit. Source resolution records the binding identity before checking, and
native replay requires that record and the matching worker and import
contracts. The backend validates that the selected worker can run without
the managed heap. The runtime owns its descriptor and input lifetime until
join. Shared inputs reside on read-only pages. A path identifies the runtime
source unit within a build. The build's source and artifact checks still
determine which runtime implementation was compiled.
[Parallel reduction](architecture.md#windows-parallel-u32-reduction)

The additional closed `ouro.fs.read_file_status` identity uses the existing
String, Runtime, Nat and Pair roles; it adds no Core reduction rule or raw
foreign authority. Its entire `String -> Runtime (Pair Nat String)` signature
and the existing raw helper bodies and pointee contracts are checked before
lowering. Native OS status propagation, binary length and cleanup remain
runtime assumptions. Returning a read error requires successful local raw
cleanup; failed close or release remains terminal rather than discarding an
unconsumed owner.

Existing primitive equality codes and the archived bridge
are retained. Current P1 compiler roots do not import this stdlib intrinsic;
P2 uses the current registry when checking the stdlib consumers. A new
source-bound bootstrap receipt is still required for a changed registry.

Native directory identities `ouro.fs.list_dir` and `ouro.fs.listable` use
checked String, List and Bool roles with ordinary Runtime actions. Helper
selection retains complete pointee types, checked bodies and matching raw
contracts. The literal access probe, handle metadata, search results and
FindClose behavior rely on Windows. Search names are bounded by the actual
WIN32_FIND_DATAW filename storage and decoded strictly before managed copying.
Raw pages, probe handles and search handles have explicit lifetimes; managed
paths, names and list tails stay rooted across calls. The separate probe and
search do not establish a snapshot or a no-follow property.

Source publication adds the closed `ouro.fs.replace_file` identity with three
String arguments and a deferred Runtime Nat status. Existing primitive codes
are unchanged. Its native helper uses the same checked-body, signature,
complete-pointee and GC-root contracts as rename. Windows file identities,
link counts, security descriptors, flush/close and `ReplaceFileW` are additional
runtime IO assumptions; none can authorize a declaration. The temporary C
host mirrors this filesystem operation for bootstrap-built tools. Ouro owns
staging, content verification, recovery and cleanup. An IO success is not a
compiler acceptance result, an atomic snapshot against concurrent editors, or
a power-loss durability guarantee.

Native `ouro.fs.realpath` retains String/Runtime identity and the same checked
ordinary-body and complete-pointer-type helper boundary. Windows
GetFinalPathNameByHandleW resolves the opened target with a bounded sizing
query and fill. Empty paths and OS unavailability return an empty String;
invalid storage, malformed text, incomplete fills and cleanup failures exit
with 73. One file scope owns the handle and all conversion pages, and retains
the final managed String during cleanup. Resolution follows links; the query
and fill do not provide an atomic filesystem snapshot.

## Outside the checker

### Analyzer execution

The native bounded analyzer entry selects explicit, provisional worker limits:
120 seconds, one CPU and 16 MiB per captured stream. Base and drive workers use
500 MiB and 3072 MiB Windows Job committed-memory caps respectively. Job commit
is a different metric from the retained RSS budgets; these caps do not establish
their parity or native IO acceptance.

The existing analyzer precision, memory and launcher gates remain required. The
separate raw base sibling is bound to `tools/analyze/main.ouro` as
`ouro-analyze-base.exe`; the scheduler owns `ouro-analyze.exe`, avoiding
self-dispatch. Exact native analyzer IO owner paths
receive the host-tool layer, while pure policy and basename homonyms retain
their existing restrictions. No primitive identity or checker authority is
added. [Analyzer internals](../tools/analyze/README.md#native-bounded-entry)
own provisioning, policy rationale and the complete host-path inventory.

### Project metadata and evidence

The `trust {}` block in `Ouro.seal` records project intent.
`trust.compiler = "required"` names the active authority. The build
configuration parser rejects the retired `trust.kernel` key. `Ouro.lock`
records resolved package inputs and vendored source digests. The compiler still
checks every declaration and imported body before accepting the program.
[Package seal](pkg.md#seal) and [lockfile verification](pkg.md#lockfile-and-verification)

Source buffers, display paths, analyzer facts, cache manifests, executable
bytes, and host reports remain outside the pure declaration checker. The
runtime, code generator, C compiler, and bootstrap seed remain part of the
current execution and compilation assumptions. A correct declaration judgment
alone cannot prove their implementation correct.

Anvil generates typed Core and exercises the canonical checker. Its
construction laws, known rejections, source mutants, and independent
surface/runtime expectations are regression evidence. It contains no required
second Core interpreter. Surface runtime object reuse goes through the existing
checked C object cache; source/dependency, command, compiler executable, object,
and depfile hashes bind reuse. Each generated sample still compiles, links, and
runs under the same bounded process-tree limits. This preparation does not
authorize generated C or replace compiler-owned acceptance. The former OCaml
and Python replay owners are retired;
their historical schema and corpus are documented in
[Core artifacts](kernel_core_artifact.md).

### Executable path and timed actions

The checked current-executable path API calls `GetModuleFileNameW` through
an ordinary typed Win64 extern and existing raw allocation, UTF-16 validation
and UTF-8 conversion capabilities. Windows supplies the loaded image path;
this query does not establish canonical identity, source provenance or byte
integrity. The source owns one disjoint buffer allocation until the complete
managed String exists, then releases its base once. A failed release returns
a typed cleanup error with any earlier error retained; the reservation may
remain live until termination.

Error categories do not assume numeric `GetLastError` preservation across managed
foreign-call return boxing. No new primitive identity, compiler raw-helper root or
checker reduction rule authorizes this API. OS path-query, conversion and release behavior remain
runtime assumptions.

Sequential sleep uses an ordinary typed Win64 `Sleep` extern and the existing
managed `runtime_loop` and checked word conversions. The remaining seconds
stay a full `Nat`; only 1000 milliseconds and loop flag 1 are converted to
machine words. Zero performs no OS wait; no call passes `INFINITE`. The source
introduces no primitive identity, raw-helper root, checker reduction rule or
raw storage owner. Windows timer resolution and thread scheduling remain
runtime assumptions. `Sleep` returns no status; failed runtime constants are
reported explicitly instead of consulting `GetLastError` or skipping the delay.

### Child process guarantees

Native foreground processes use the closed `ouro.process.inherit` identity
and existing String/List/Nat/Pair/Runtime representations. Raw helper selection
still requires checked ordinary bodies, complete pointee types and matching
lowering contracts. The runtime assumes Win64 structure layout, strict UTF
conversion, handle duplication, `CreateProcessW` job-list attachment, nested
job restrictions and kill-on-close semantics.

The job is unnamed and its only handle is not inherited. This prevents a
create-then-assign interval in which parent termination could abandon an
uncontained child. Windows 10 / Server 2016 is the documented floor for job-list
creation; enclosing job restrictions return their OS error without an uncontained
retry. These are runtime OS assumptions, not proofs of checker or GC correctness.

Bounded capture adds the closed `ouro.process.capture_bounded` identity and
checked helper bodies. It reuses creation-time Job assignment and capture-file
ownership. Additional runtime assumptions cover Win64 Job limit/accounting
layout, process affinity, completion-port messages, monotonic ticks and finite
process waits. The runtime checks ActiveProcesses=0 before capture reads;
waiting on the Job handle itself is not an active-zero completion barrier.
Stream lengths are checked before raw and managed capture allocation. Ordinary
capture retains its prior behavior; it does not acquire an implicit timeout.

The memory policy matches the current Python supervisor's hard Job cap plus
events 9/10 and peak observation. Windows does not guarantee all hard-limit
completion messages. Peak commit is not a history of denied allocation attempts,
so a missing event does not prove that no resource denial occurred. Observed
resource violations cannot become expected-negative child success. This
limitation is retained explicitly; the API does not claim stronger attribution
or change the runtime's terminal allocation-failure semantics. No compiler
program-acceptance rule, external replay owner, or C production process engine
is added by this primitive.

The transitional C host mirrors this bounded identity on Windows only, with the
same typed reply contract: creation-time Job assignment with kill-on-close,
completion-port termination events, private capture files, and peak-commit
observation. It validates CPU count 1 without affinity pinning, reports
resource events only from observed port events, and keeps the POSIX stub
returning OS status 120. Windows Job behavior, event delivery, and capture-file
IO remain runtime assumptions; the adapter cannot authorize a declaration and
does not change checker acceptance. The C IO selftest and the fix compiler-check
suite cover this adapter boundary.

The additional closed `ouro.process.capture_bounded_at` identity has code 275;
existing codes and the three-argument bounded-capture ABI stay unchanged. Its
four-argument signature and ordinary Runtime helper body require the same full
declaration, pointee, GC and lowering checks. The child cwd uses existing owned
argument storage and the accepted `CreateProcessW` directory parameter with
existing process authority. It adds no OS import, shell or parent cwd mutation.
This is a runtime/primitive contract addition; it supplies neither compiler
acceptance nor whole-analyzer evidence. The runtime contract covers checked
directory validation and terminal cleanup limits.
[Bounded capture with a child directory](effects_design.md#bounded-capture-with-a-child-directory)

The Windows launch adapter lays out command text, its cursor and startup
storage in one owned page allocation. Each field has a fixed range and the
cursor and startup fields are eight-byte aligned. The allocation ends after
launch and process-information transfer. The job and its handles keep their
separate lifetimes.

The two-process adapter starts each child in its own job with inherited
standard handles. The joins share one finite timeout after both starts.
Cleanup closes both job handles before reaping the direct children. It relies
on the same Windows termination and handle guarantees as foreground launch.
Descendant termination relies on job kill-on-close.
[Windows process pairs](architecture.md#windows-io-and-platform-adapters)

### Managed heap observations

The closed `ouro.managed.allocated_requested_bytes` identity has append-only
code 276 and exact type `Runtime (Maybe Nat)`. It is an effectful, allocating
action; ordinary source receives no context pointer or mutable metadata.
Compiler-owned lowering obtains the current context through `MirManagedContext`
when the deferred action runs. Its ordinary raw helper must have a checked
body, complete `RawPtr U8 -> Runtime USize` type and the corresponding raw
lowering contract.

Full import/declaration checking, replay, role validation,
fuel limits and MIR/GC validation remain required. A name, axiom or foreign
binding alone cannot authorize that helper. The maintained native allocator,
sweeper and readonly helper are runtime correctness assumptions; type checking
does not prove the accounting invariant or a substituted helper's semantics.

The native helper captures context word 3 (byte offset 24) before boxing the
result with exact USize-to-Nat conversion. It performs no allocation, mutation,
collection, heap traversal or callback. Its constant-time ownership/accounting
sanity checks use the existing terminal runtime invariant failure 73. They do
not independently recompute the complete allocation list. `Just bytes` counts
currently allocated managed-object requested bytes, including headers and
unswept objects. OS heap overhead, raw storage, frames, context/descriptor
storage and static data are excluded; reachability, RSS, process peak commit
and cumulative allocation are different quantities.

The sample describes the physical heap of the selected build. Internal
allocation optimizations may change the sample, including results that
branch on it. Optimizations preserve the sequence of observations and
other effects. Explicit allocation failures, allocator callbacks and
defined traps retain their contracts.

The transitional C adapter returns typed `Nothing`, never a zero measurement.
The C structural-worker hook continues to report its existing arena bytes;
that lifetime owner and all numerical budgets remain unchanged. The two
metrics have no claimed parity. [Session lifetime](clippy_grade_firewall.md#session-lifetime-boundary)
owns their consumer and acceptance limits. This primitive adds a readonly
runtime observation contract, not compiler program-acceptance authority,
native-stage evidence or a replacement for the C lifetime owner.

## Guardrails

The [hardening profile](../scripts/kernel_profile.py) runs the retained
laws in three modes, in order.

1. Build with caching disabled.
2. Build with a fresh cache.
3. Reuse the cache from the second build.

Each mode requires source and producer receipts and execution within budget.
The profile also requires all three [boundary checks](#pure-dependency-closure).

The scale and depth profiles require complete probe protocols, current inputs
and exact typed results. Crashes, timeouts, missing rows and stale receipts
fail these contracts. See the [CI commands and required profiles](ci.md#local-profiles).

## Assurance limits

| Route | Evidence to inspect | What still requires a separate check |
| --- | --- | --- |
| Source check | Resolved imports and the ordered declarations in the [checked dump](kernel_design.md#core-and-declarations) | A change of binder or a dropped branch during desugaring can leave a well-typed term. Compare source examples with their expected values and intentional rejections. |
| Exact Core replay | The declaration list, primitive registrations, bodies and [replay result](#native-replay) | Replay uses the same typing and conversion rules. It cannot detect a defect shared with source checking. |
| Strict proofs and static definitions | Dependency traversal over the original terms, including unused bindings and static types | A list of names records dependencies. It supplies no independent derivation of the typing judgment. |
| Generated C and native code | Executed examples on each target, including constructor fields, numeric boundaries and effects | Type checking precedes erasure, calling conventions and runtime dispatch. Each can change an observable result. |

The [historical kernel mirror](../compiler/kernel.ouro) has its own test
inputs. Normal source checks do not invoke it. The checked dump records
declarations, not a reduction trace or an independently verifiable proof.

The checker applies its typing rules to the supplied declarations under
explicit assumptions. An axiom's truth, the user's intended behavior,
foreign-code safety, GC correctness and the compiler's metatheory require
separate evidence.

Matching stage bytes show reproducibility for the stages and inputs actually
compared. A claim of toolchain independence also requires an isolated host,
inspection of the built artifacts and behavior tests on each supported target.
See the [acceptance criteria](roadmap.md#acceptance-and-compatibility).
