# Ouro optimization contracts

Find a transformation in the [proposal inventory](#proposal-inventory),
check its [implementation limits](#contracts-for-the-current-slices), then
choose a [validation procedure](#validation-order). The inventory maps the
proposals from revision `7893ec8c418b2786a5d1d538e8cd9027850f90f8` to
their implementations and [RFC 0005](../rfc/0005-performance-execution-contracts.md).

Read the [acceptance state](#acceptance-state) separately for each claim.
A compiler law, an executed target case and a measured speedup require
different evidence. See [contract-first development](../contract_first.md)
and the [optimization standard](../code_optimization.md) for the criteria.

For compiler latency, see [conversion and resolver measurements](cold_conversion.md)
and [shared work across requests](toolchain_performance_architecture.md).
For the hosted `laws` and `lab` commands, see the
[implementation map and regression tests](#checked-language-experiments).

## Dependencies

```text
Current pipeline
Complete checked Core and checked primitive identities
  -> Scalar lowering -> constant folding and named callbacks -> MIR
  -> Managed lowering -> checked words, U32 workers and guarded Nat specialization -> MIR
  -> Raw buffer range contract -> aligned scalar access
  -> Immutable String storage -> retained read-only views and direct SHA-256 block reads
Validated MIR -> scalar leaf inlining -> reachable functions -> guard and self-tail rewrites
Win64 code generation -> scalar register reuse and four-lane U32 reductions -> PE
Shared x64 literal shifts -> PE or supported ELF execution

Proposed generalizations
Execution order, traps, and resource observation contract
  -> Shared executable IR design
  -> Call and closure analysis -> specialization and representation selection
  -> SSA and scalar register allocation -> target and GC validation
Systems layout and provenance decision
  -> Owned storage, initialization and loans -> checked arrays and mutation
Relevance and trust policy
  -> Proof erasure -> static bounds elimination with checked storage
Layout, effects and alias analysis
  -> Loop transformations -> SIMD and wider fusion
```

## Contracts for the current slices

| Requirement | Contract | Acceptance coverage |
| --- | --- | --- |
| `REQ-OPT-PAIRED` Paired measurements | `CON-OPT-PAIRED` Run the same case in both prebuilt directories for each pair under the existing bounded runner. Preserve pair order and raw samples, require stable inputs and binary directories, and publish ratios only after response parity. | Host-only protocol tests with synthetic samples and mutations. |
| `REQ-OPT-CONVERT` Fold scalar conversions | `CON-OPT-CONVERT` After source checking, fold canonical fixed-width integer constants for wrapping, extension and reinterpretation. Preserve signedness, prior emitted work, typed failures and dynamic conversions. Scalar checked word-to-word conversions remain unsupported. | Scalar lowering laws and Linux source cases. |
| `REQ-OPT-FOLD` Fold scalar operators | `CON-OPT-FOLD` Use the checked primitive identity and canonical `MirBits` operands. Preserve wrapping, signed interpretation, width masking, and work already emitted for the operands. | Scalar lowering laws and a Windows target fixture. |
| `REQ-OPT-SHIFT` Select x64 immediate shifts | `CON-OPT-SHIFT` Apply the existing width mask and choose a signed right shift only for `I32`. Keep the dynamic count path and result normalization. Both C-hosted and Ouro codegen select the same instructions. | Assembly byte laws and C dispatch parity. |
| `REQ-OPT-LOOP` Direct named loop callbacks | `CON-OPT-LOOP` Use a known, checked first-order declaration as a loop callback through ordinary saturated call lowering. Initialize the cell once. Run the condition before each step, including the first. Each call reads the current state. Keep typed signature and unsupported-callback failures. | Windows scalar source fixtures, including a zero-iteration loop and an effect ordering case. |
| `REQ-OPT-BIND` Direct named continuations | `CON-OPT-BIND` Resolve the checked named continuation through ordinary call lowering. Keep action construction deferred and pass the result of each action execution to its continuation. | MIR call order and a repeated-action Windows fixture. |
| `REQ-OPT-WORD` Machine arithmetic with typed failure | `CON-OPT-WORD` Lower already registered arithmetic by nominal word type. Produce the registered `Maybe` result. Use the exact result within range and the absent case on overflow or an invalid divisor where supported. Keep argument order, ABI, allocation roots, and checked primitive metadata. | Managed lowering laws and Windows target fixtures. |
| `REQ-OPT-U32-C` Run modular workers on the C host | `CON-OPT-U32-C` Bind the registered `U32` wrapping addition and subtraction keys to C host operations modulo 2^32. Reject malformed word payloads before arithmetic. | C runtime laws at zero, maximum and the host signed-width boundary. |
| `REQ-OPT-U32-WORKER` Remove intermediate boxes in small workers | `CON-OPT-U32-WORKER` Use the existing checked scalar ABI and managed bridge. Select only saturated functions within the bounded checked `U32` add/sub grammar. Charge the worker to the MIR nodes saved by one direct call. | Managed MIR laws for selection, reuse, budget fallback and closure compatibility. |
| `REQ-OPT-NAT` Bounded managed Nat arithmetic | `CON-OPT-NAT` A recognized checked body can use a fixed-width operation only on an exact supported shape and compatible operands. Keep the checked fallback, including wide operands and zero divisors. Respect execution and resource observations. | Recognition, lowering and native execution cases. |
| `REQ-PERF-NUM` Compact exact `Nat` literals | `CON-PERF-NUM-01` Decode the exact checked closed binary literal shape through 64 bits before closure lowering. Keep the original lowering for an unmatched term or an exhausted recognizer. | Compiled source literal shapes, exact word bytes, fallback cases and a managed allocation law. |
| `REQ-OPT-BUFFER` Aligned scalar buffer access | `CON-OPT-BUFFER` Check the full width and alignment of the address. Validate the result destination before any access. Reject failed checks without writing. Retain raw caller obligations for lifetime, allocation, and initialization. | Raw buffer target fixtures for success, bounds and alignment. |
| `REQ-OPT-VIEW` Read immutable bytes as words | `CON-OPT-VIEW` Retain the original immutable `String` in every nonempty view. Check word alignment, extent and index under one format definition for the views. Keep construction private and return typed errors for rejected extents. | Binary byte and little-endian word fixtures, extent and index boundaries, and a private-constructor rejection. |
| `REQ-OPT-INDEX` Reuse checked index evidence | `CON-OPT-INDEX` Construct `Index extent` only after checking `index < extent` and target representability. Construct `IndexedU32View extent` only after checking the entire immutable range. A read needs matching extents at checking time and can reuse the element bound. Individual String byte accesses retain their checks. | Boundary reads on two views sharing an extent, and rejection of private constructors and mismatched extents. |
| `REQ-PERF-COST` Sum a dense `U32` view | `CON-PERF-COST-01` Sum the initialized little-endian words modulo 2^32. Recheck backing length, alignment and extent before an indexed load. An empty range has sum zero. The native loop has no call or allocation and uses a fixed frame. | Managed MIR laws, C runtime laws, Windows byte and checksum fixtures, and the independent benchmark oracle. |
| `REQ-OPT-SSE2` Reduce complete vector lanes | `CON-OPT-SSE2` For a recognized dense `U32` reduction, Win64 combines full 16-byte groups by wrapping addition, XOR, OR or AND. Combine the lanes with the original accumulator and process remaining words on the scalar path. The C runtime uses SSE2 for wrapping sums on supported hosts. [Win64 selector](../../compiler/native/codegen_u32_sum.ouro) | Check different starting accumulators, byte alignments, lane and tail boundaries, addition wraparound and a protected following page. Exercise both targets separately. |
| `REQ-OPT-SHA256` Read a complete SHA-256 block from its source | `CON-OPT-SHA256` Use the existing byte access and compression logic on complete 64-byte blocks. Keep stream counts and partial tails unchanged. | Streaming hash regression with binary data, a block-crossing split, an empty update and final bytes. |

## Proposal inventory

| Report section | Current implementation and follow-on work | State |
| --- | --- | --- |
| §3, §8 phase measurement, cache reuse and indexing | The compiler indexes declaration positions. Conversion traces and resolver profiles measure selected phases. Reusing positivity certificates must preserve remaining fuel and rejection order. | [Source-check results](cold_conversion.md) cover particular workloads. Cross-root reuse needs separate evidence. |
| §3 source refinement and lowering | [Source refinement](../../compiler/file_refine.ouro) infers the longest application prefix once when its head and arguments are atomic and the scope has no local definitions. [Match lowering](../../compiler/lower_support.ouro) collects the constructor family once to compute arities and reuses the result length for branch order. | An irregular family keeps first-match lookup by index. A failed refinement probe replays the shorter prefixes in order. The final Core check still runs on refined terms. |
| §5.1 calls and inlining | Named scalar loop callbacks and continuations use direct calls. Win64 can inline a small integer leaf into a direct call site. Managed lowering can use checked U32 workers and bypass closures for selected saturated calls. [Win64 inlining](../../compiler/native/mir_inline.ouro) · [Managed lowering](../../compiler/native/managed_terms_common.ouro) | The Win64 pass substitutes a move or a single supported operation. Partial applications retain closures. |
| §5.2 specialization | Checked word operations reuse the managed optional result path. Nat multiplication and recognized repeated-subtraction quotient and remainder use guarded machine operations. | Exact-body specializations. General specialization deferred. |
| §5.3, §6 relevance and proof erasure | Checked `apply_erased` sites and [named erased parameters](../../tests/native_managed/source_checked_erased_function.ouro) preserve the logical type. Execution omits marked arguments after relevance and dependency checks. | Closed proof types and witnesses. Calls must supply the marked arguments. General higher-order erasure remains open. |
| §5.4 compile-time evaluation | A `static def` must normalize to a closed constructor value or String bytes during compilation. The compiler checks the normalized value against its declared or inferred type. [Evaluator](../../compiler/static_eval.ouro) | A residual call or an exhausted evaluation budget rejects the definition. Ordinary definitions can use bounded scalar folding during lowering. |
| §5.5 tails and loops | Scalar self-tail calls can become backedges with parallel argument assignment. Win64 tail calls also have a bounded ABI path. [Self-tail rewrite](../../compiler/native/mir_tail_loop.ouro) | The optional `--tailrec` check rejects any remaining call cycle reachable from the named function. |
| §5.6 unboxing and layout | Small managed U32 workers keep intermediate values unboxed behind the existing ABI. A [Boolean case](../../compiler/native/managed_case.ouro) can branch directly on word comparisons and string equality. | A comparison stored or returned as a value still produces a boxed Boolean. Aggregate layout decisions remain open. |
| §5.7 arrays and bounds | Read-only views retain immutable String storage. [Guard reuse](../../compiler/native/mir_dominating_guards.ouro) can remove a repeated branch when a chain of unique predecessors establishes the same comparison and preserves the operands. | General bounds elimination and memory versioning remain open. |
| §5.8 ownership, mutation and regions | Alongside the single-buffer plan, [structured buffer programs](../architecture.md#structured-buffer-programs) check multiple owners, moves, lexical loans, initialization and one-shot actions. | Confined to the checked fragment. The [systems design decisions](../rfc/README.md#systems-design-decisions) govern broader integration. |
| §5.9 effect summaries | The heap observer contract allows changes to physical requested bytes. Existing GC effects continue to apply. | Trap, divergence, alias and effect summaries remain open for general motion and elimination. |
| §5.10 fusion and rewrite rules | Managed string equality can compare a [left-hand slice](../../compiler/native/managed_string_access.ouro) in its original storage. It uses the same clamped byte range as the copying path and retains the owner through evaluation of the right operand. The [Win64 join](../../compiler/native/managed_string_join.ouro) measures the input list, allocates one result string and copies the bytes in a second pass. | The [join recognizer](../../compiler/native/managed_join_shape.ouro) checks the function and its dependencies. Other definitions keep ordinary lowering. General rewrite rules still require equivalence and effect checks. |
| §5.11 intrinsics and SIMD | The C runtime accelerates dense wrapping U32 sums with SSE2. The Win64 MIR selector also recognizes U32 XOR, OR and AND reductions. [Reduction selector](../../compiler/native/codegen_u32_sum.ouro) | Both paths use scalar tails. Selection requires a known operation and layout. |
| §5.12 parallelism | Win64 supports a bounded pair of processes and a separate [two-thread U32 reduction](../architecture.md#windows-parallel-u32-reduction). The latter checks overflow and gives each worker a private heap. | D12 covers closed workers. Shared mutable objects, public atomics and general thread entry points remain outside the contract. |
| §5.13, §7 guarantees and optimizer pipeline | Win64 accepts `--noalloc NAME` and `--tailrec NAME` for named scalar functions. Both checks inspect the optimized MIR, follow direct calls and require a local body for each target. [Native build options](../tooling.md#native-program-compile) | The checks reject managed allocation and surviving call cycles respectively. Indirect calls prevent either check from passing. |
| §7.5 incremental compilation and PGO | Before writing an edit, `fmt` and `fix` can reuse checked state for an identical ordered prefix of declarations when rechecking with the same fuel. [Edit checking](../../compiler/edit_check.ouro) · [Prefix comparison](../../compiler/file_elab.ouro) | Reuse is local to one pair of checks. An extern or the first changed declaration ends the shared prefix. |

The proposed executable IR is distinct from [E1 systems models](../design.md#proposed-systems-foundation).
Possible implementation must give shared lowering, resource checking, and target
selection clear interfaces before introducing new IR or public syntax.

## Performance design coverage

The M01–M18 identifiers refer to the separate *High-performance Ouro*
design. [D07 and D08](../rfc/README.md#systems-design-decisions) cover
read-only storage. [RFC 0005](../rfc/0005-performance-execution-contracts.md)
defines the additional proof, buffer and Win64 contracts.
The [heap observation contract](../tcb.md#managed-heap-observations) governs
allocation-changing optimizations.

| Design item | Implementation and remaining obligation |
| --- | --- |
| M01 Machine arithmetic | Managed Windows supports checked addition, subtraction, multiplication, division and remainder for signed and unsigned 8-, 16-, 32- and 64-bit words and `USize`. The native backend supports `F32` and `F64` arithmetic and comparisons. The C host binds wrapping `U32` addition and subtraction. [Machine words and ABI](../architecture.md#machine-words) |
| M02 Representations and unboxing | The narrow U32 worker has a scalar interior and an existing boxed bridge. Aggregate selection, unboxed sums, and general specialization remain open. |
| M03 Layout and dense storage | The read-only Windows slice uses retained immutable String storage. The view module owns the String byte format. Native value and FFI layouts still follow the existing ABI rules. SystemsCore checking, an aggregate layout engine and unboxed dense lowering are pending. |
| M04 Erasure | The compiler checks relevance and transitive proof dependencies for direct applications and marked parameters in named definitions. General erased function types remain open. |
| M05 Checked indexing | The indexed view and private checked index share a static extent. MIR can reuse an identical integer comparison along a bounded predecessor path. General memory versions remain open. |
| M06 Ownership | Checked `Sys` programs track scoped owners, lexical loans, moves, initialization and deferred captures. General resource-carrying values remain open. |
| M07 Regions | Windows launch uses one private workspace for command text, cursor and startup storage. General arenas, stack placement and escape analysis remain open. |
| M08 GC | The approved observer describes physical requested bytes in the current build. Allocation domains and collector policy experiments still require evidence. |
| M09 Calls | Known eligible U32 calls use direct workers. Scalar loops and bind can use named first-order callbacks. Partial applications and unknown functions use the boxed path. |
| M10 Loops | Scalar loops support named callbacks and eligible self-tail calls. Mixed loop-carried representations remain open. |
| M11 Specialization | The first worker uses a bounded exact body classification. Representation-directed cross-module specialization is pending. |
| M12 Byte pipelines | Immutable views offer a dense read interface. SHA-256 reads complete blocks directly from the input String. ASCII trim scans byte boundaries, and import scanning bounds the Unicode escape slice passed to the decoder. |
| M13 SSA and registers | Win64 keeps scalar values in R8 and R9 over bounded spans and across the backedge of a recognized two-block `U32` or `U64` loop. A call ends a span. Loop exit writes back the carried values. [Register selection](../../compiler/native/codegen_registers.ouro) |
| M14 Alias and escape | Existing raw contracts remain in use. No new alias or escape fact is inferred from a raw address. |
| M15 Compile-time evaluation | `static def` requires bounded normalization and checking before emission. Closed constructor trees include lists with materializable elements. [Static evaluation tests](../../tests/compiler_static_eval_tests.ouro) |
| M16 SIMD | The C runtime uses SSE2 for dense wrapping sums. Win64 selects packed addition, XOR, OR and AND for four consecutive U32 values and runs the scalar tail. |
| M17 Parallel execution | Win64 joins separate processes under a shared deadline. Closed reduction threads use private copies or read ranges of one immutable snapshot. The caller joins them before releasing storage. |
| M18 IPO and build budgets | The managed `U32` worker can inline checked saturated calls within one aggregate budget. Win64 can replace a direct integer leaf call with one MIR instruction. The backend validates each changed program under its original limits. |

## Roadmap acceptance

R0–R8 identify validation work for the performance design. The
[native toolchain roadmap](../roadmap.md#transition-stages) has its own
P0–P11 acceptance criteria.

| Milestone | Remaining acceptance work |
| --- | --- |
| R0 Baseline | Use the seeded sum corpus and independent checksum oracle with Windows producer receipts. Record allocation evidence separately from timing. |
| R1 Workers | Run managed MIR and Windows target fixtures. Measure producer time and image bytes. Extend worker coverage only after results for U32. |
| R2 Immutable storage | The U32 sum uses a checked read-only view and a scalar MIR loop. Check the Win64 vector prefix and scalar tail against the same oracle. Run bounds, overflow, alignment, lifetime and target execution cases. |
| R3 Evidence | Check direct and named erasure, private index evidence and guard reuse. Include missing proofs, changed operands and branches with more than one predecessor. |
| R4 Resources | Validate and execute both single-buffer plans and structured programs. Exercise move errors, invalid loans, unrun captures and cleanup on failure. |
| R5 Loops | Check scalar self-tail argument swaps, register materialization across calls and exits, and carried scalar values on a backedge. Compare the transformed and original programs on the same inputs. |
| R6 Consumers | Compare byte-oriented trim and import scanning on identical inputs. Measure the separate streaming SHA-256 workload before claiming its end-to-end gain. |
| R7 Allocation policy | Verify combined launch workspace size and cleanup over repeated launches. Collector and pool choices require independent sustained evidence. |
| R8 Target extensions | Exercise the C and Win64 reduction paths, worker and MIR inlining, binary64 addition, the fixed-arity Win64 binary64 ABI, process pairs and closed reduction threads independently. Include partial thread launch failure. |

## Acceptance state

The last column identifies the evidence needed for a specific build.
The presence of a fixture does not establish that it passed on that build.

| Implemented in source | Static review | Evidence required |
| --- | --- | --- |
| Scalar constant conversion for PE and ELF | Validity, exact bytes, dynamic fallback and prior MIR work | Compiler laws and target execution |
| Scalar arithmetic folding for PE and ELF | Width, signedness, shift masking, and operand order | Compiler laws and target execution |
| Direct named scalar loop callbacks and continuations | Scope, call path and deferred action order | Compiler laws and Windows PE execution |
| Managed U32 workers | Checked identity, boxed bridge, bounded shape and MIR node accounting | Managed laws, Windows PE execution and size measurement |
| Checked integer arithmetic | Signed and unsigned guards, `Maybe` control flow and existing GC protocol | Compiler laws and Windows PE execution for each supported width |
| Exact-body Nat quotient and remainder | Operand fits, nonzero divisor, original fallback and diagnostic propagation | Managed laws and Windows PE execution |
| Compact binary Nat literals | Exact checked encoding and bounded recognition, with the existing packed Nat representation | Full managed MIR suite |
| Aligned U32 raw buffer access | Effective addresses, guard order and rejection without writes | Windows PE execution |
| Read-only immutable views | Source retention, full extent and private constructor | Checker rejection and Windows PE execution |
| Dense immutable U32 sum | Checked range and aligned indexed loads with scalar wrapping accumulation | Full managed MIR suite and native allocation counts |
| Win64 vector prefix | Complete groups of four words, the original accumulator and a scalar tail | Compare each reduction at lane boundaries and inspect emitted instructions |
| Guard and self-tail rewrites | Operand preservation and parallel assignment | [Guard laws](../../tests/native_mir_dominating_guards_tests.ouro) and [tail laws](../../tests/native_tail_tests.ouro) |
| Win64 scalar loop registers | State at each external entry and at loop exit | [Register and control-flow tests](../../tests/native_codegen_register_tests.ouro) |
| Win64 small-function inlining | Callee shape, integer operands and preserved observable behavior | [MIR and image tests](../../tests/native_mir_inline_tests.ouro) |
| Native execution checks | Managed allocation and surviving call cycles through direct callees | [Positive and negative execution checks](../../tests/native_execution_contract_tests.ouro) |
| Closed Win64 workers | Ownership, start and join order, overflow and cleanup | [Worker identity checks](../../tests/native_parallel_worker_replay_tests.ouro) and [Windows reduction cases](../../tests/native_managed/source_parallel_u32.ouro) |
| Streaming SHA-256 String blocks | Big-endian word assembly and shared compression | Hash and stream laws on both hosts |
| C host U32 wrapping operations | Packed word checks and host modular arithmetic | C IO suite |
| x64 immediate shift selection | Widths, encodings and C-hosted dispatch to the canonical emitter | Assembly laws, C-host parity and target execution |
| Paired benchmark protocol | Mocked host tests for parity, ordering and input immutability | Real workloads and performance measurements |

## Validation order

Run from the repository root with the [build prerequisites](../getting_started.md#requirements).
Choose the checks for the transformation under review. Use fresh output
directories and a POSIX-compatible shell for the `sh` examples. The Windows
target examples require a Windows x86-64 host. Stop on any unexpected exit
or output before interpreting a timing report.

### Build and run the compiler laws

The following drivers run on the C host. The MIR driver includes the
[register tests](../../tests/native_codegen_register_tests.ouro).

```sh
set -e
sh scripts/bootstrap.sh
sh scripts/build_tool.sh tests/native_lower_tests.ouro _build/opt-validation/native-lower
sh scripts/build_tool.sh tests/native_linux_source_tests.ouro _build/opt-validation/linux-source
sh scripts/build_tool.sh tests/native_managed_phase_tests.ouro _build/opt-validation/managed-phase
sh scripts/build_tool.sh tests/native_mir_tests.ouro _build/opt-validation/native-mir
sh scripts/build_tool.sh tests/native_mir_dominating_guards_tests.ouro _build/opt-validation/guards
sh scripts/build_tool.sh tests/native_tail_tests.ouro _build/opt-validation/tails
sh scripts/build_tool.sh tests/native_parallel_worker_replay_tests.ouro _build/opt-validation/worker-replay
sh scripts/build_tool.sh tests/native_small_nat_tests.ouro _build/opt-validation/small-nat-shapes
sh scripts/build_tool.sh tests/native_small_nat_boundary_tests.ouro _build/opt-validation/small-nat-boundary
_build/opt-validation/native-lower
_build/opt-validation/linux-source
_build/opt-validation/managed-phase
_build/opt-validation/native-mir
_build/opt-validation/guards
_build/opt-validation/tails
_build/opt-validation/worker-replay
_build/opt-validation/small-nat-shapes
_build/opt-validation/small-nat-boundary
```

### Execute Windows target cases

The `native-lower` driver built above emits decimal bytes for a PE through
the scalar path. The second loop builds managed programs from source.
Check the expected exit code even for a successful program returning a
nonzero value.

```sh
set -e
for case in loop_named_zero loop_named_order named_bind constant_conversions constant_arithmetic; do
  _build/opt-validation/native-lower --image "$case" > "_build/opt-validation/$case.csv" || exit 1
  python3 -c 'import sys; from pathlib import Path; Path(sys.argv[2]).write_bytes(bytes(map(int, Path(sys.argv[1]).read_text().strip().split(","))))' \
    "_build/opt-validation/$case.csv" "_build/opt-validation/$case.exe" || exit 1
  status=0
  "_build/opt-validation/$case.exe" || status=$?
  expected=0
  case "$case" in
    constant_conversions) expected=42 ;;
    constant_arithmetic) expected=130 ;;
  esac
  test "$status" -eq "$expected" || exit 1
done
for case in checked_words immutable_views immutable_index checked_erased_apply \
            checked_erased_function systems_buffer systems_checked u32_worker; do
  sh scripts/ouro1.sh build "tests/native_managed/source_$case.ouro" --out "_build/opt-validation/$case.exe" || exit 1
  status=0
  "_build/opt-validation/$case.exe" > "_build/opt-validation/$case.stdout" || status=$?
  test "$status" -eq 42 || exit 1
done
test ! -s _build/opt-validation/checked_words.stdout || exit 1
test ! -s _build/opt-validation/immutable_views.stdout || exit 1
test ! -s _build/opt-validation/immutable_index.stdout || exit 1
test ! -s _build/opt-validation/checked_erased_apply.stdout || exit 1
test ! -s _build/opt-validation/systems_buffer.stdout || exit 1
test ! -s _build/opt-validation/systems_checked.stdout || exit 1
printf 'ERASED_TELESCOPE\n' > _build/opt-validation/erased.expected
cmp _build/opt-validation/erased.expected _build/opt-validation/checked_erased_function.stdout
printf 'U32_WORKER\n' > _build/opt-validation/u32_worker.expected
cmp _build/opt-validation/u32_worker.expected _build/opt-validation/u32_worker.stdout || exit 1
sh scripts/ouro1.sh build tests/native_managed/source_small_nat.ouro --out _build/opt-validation/small-nat.exe || exit 1
status=0
_build/opt-validation/small-nat.exe native_divrem > _build/opt-validation/small-nat.stdout || status=$?
test "$status" -eq 42 || exit 1
printf 'SMALL_NAT_OK native_divrem\n' > _build/opt-validation/small-nat.expected
cmp _build/opt-validation/small-nat.expected _build/opt-validation/small-nat.stdout || exit 1
status=0
sh scripts/ouro1.sh check tests/native_managed/reject/source_immutable_view_constructor.ouro 60000 \
  > _build/opt-validation/immutable-view-reject.log 2>&1 || status=$?
test "$status" -eq 1 || exit 1
grep -q 'CErr code=95 ' _build/opt-validation/immutable-view-reject.log || exit 1
```

### Check host bindings and Windows integration

The following checks cover the hosted runtime, native binary64 and a pair
of child processes. The [closed reduction threads](../../tests/native_managed/source_parallel_u32.ouro)
have a separate fixture for input validation, overflow and cleanup.

```sh
set -e
python3 scripts/frontend_host_suite.py --compiler _build/c/ouro1 --out _build/opt-validation/frontend-host
sh scripts/runtime_io_suite.sh
sh scripts/ouro1.sh build tests/native_managed/source_binary64.ouro --out _build/opt-validation/binary64.exe
python3 scripts/native_binary64_suite.py _build/opt-validation/binary64.exe
sh scripts/ouro1.sh build tests/native_managed/source_binary64_abi.ouro --out _build/opt-validation/binary64-abi.exe
python3 scripts/native_binary64_suite.py _build/opt-validation/binary64-abi.exe --abi-cc gcc
sh scripts/ouro1.sh build tests/native_managed/process_parallel.ouro --out _build/opt-validation/parallel.exe
python3 scripts/frontend_native_parallel.py --binary _build/opt-validation/parallel.exe --out _build/opt-validation/parallel
```

The frontend host suite checks C/Ouro codegen parity and runs the native RawFn
stdio case with the U32 buffer laws, a view read and checked arithmetic
outcomes. The runtime IO suite covers the C wrap bindings, malformed payload
rejection and the hosted crypto laws. The ABI fixture builds a test DLL with
x86-64 MinGW GCC, checks argument positions and NaN payload transport, and uses
the same integer addition oracle as the software fixture.

Run the Windows native SHA-256 regression
with the provisioned [direct-PE test runner](../ci.md#native-tool-acceptance).

```powershell
.\_build\native\ouro-test.exe --out _build/opt-validation/crypto-native tests/quality_crypto_native_regressions.ouro
```

### Reproduce generated stages

For changes that affect generated code, use the
[generated artifact procedure](../build.md#generated-artifacts-and-stage-loop).
The following commands check reproduction. Promotion is a separate operation.

```sh
set -e
sh scripts/stage_loop.sh
python3 scripts/generated_artifact_drift_check.py --mode hashes
python3 scripts/generated_artifact_drift_check.py --mode frontend
python3 scripts/generated_artifact_drift_check.py --mode stage-loop
sh scripts/doc_suite.sh
```

### Measure the U32 sum

On Windows x86-64, start with the [bootstrap compiler](../build.md#c-bootstrap).
Build the C-hosted producer and retain its adjacent `.build.json` receipt.
The benchmark records the producer hash and checks the receipt when present.
The corpus contains 0 to 1,048,576 little-endian words per case. The host
computes the expected checksums independently using integer arithmetic
modulo 2^32.

```powershell
python -B scripts/native_tool_build.py tools/native_build.ouro _build/opt-validation/ouro-native-build.exe `
  --compiler _build/c/ouro1 --fuel 60000
python scripts/bench_suite.py --sum-u32-corpus --out _build/sum-u32-corpus
python scripts/bench_suite.py --sum-u32-build --source samples/bench/sum_u32.ouro --producer _build/opt-validation/ouro-native-build.exe --out _build/sum-u32-bin
python scripts/bench_suite.py --sum-u32-manifest _build/sum-u32-corpus/manifest.json --corpus _build/sum-u32-corpus --bin-dir _build/sum-u32-bin --label candidate --out _build/sum-u32-report
```

Keep `sum-u32.exe`, its build receipt and both build logs together. For a
second checkout, select its producer and pass `--source-root` to
`--sum-u32-build`. Supply the resulting baseline directory with `--pair-with`
when measuring the candidate. Keep the report outside the corpus and both
binary directories.

The default series has three warm-ups and twenty measured processes per
case and variant. Each process must print the decimal checksum followed
by a single LF, leave stderr empty and exit with status zero.
Wall time includes startup, input and checksum output.
The report does not isolate loop time, allocation or compiler costs.

### Compare tool performance

Build `ouro-lint` and its companions with the same options in two separate
checkouts. Set `BASE_BIN` to the baseline binary directory and `CORPUS` to
one fixed source tree containing the [manifest inputs](../../quality/linter_bench.json).
Keep the baseline and candidate binary directories disjoint. The following
commands run in the candidate checkout.

```sh
set -e
sh scripts/build_tool.sh tools/lint.ouro _build/opt-validation/after-bin/ouro-lint
python3 scripts/bench_suite.py --quality-manifest quality/linter_bench.json --corpus "$CORPUS" \
  --bin-dir _build/opt-validation/after-bin --pair-with "$BASE_BIN" --pair-seed 0 \
  --label HEAD --out _build/opt-validation/lint-paired --repeats 7 \
  --case lint-small --case lint-shared-imports
```

Both cases run all three families under `--deny --profile project`.
`lint-small` checks `std/args.ouro`. `lint-shared-imports` adds
`std/config.ouro` and `std/table.ouro` in the same invocation. All three
sources import `std/map.ouro`. To isolate one family on the same inputs,
replace `lint-` in both names with `language-`, `style-` or `semantic-`.

The seed controls which variant runs first in each pair. The runner checks
exit status, stdout and stderr bytes for every process, including warm-up.
It verifies both binary directories and the corpus again after sampling.
In `report.json`, each entry in
`wall_time_ratios` is the baseline time divided by the paired candidate
time. A ratio above one favors the candidate.
`median_wall_time_ratio` summarizes the paired ratios after warm-up.

Wall time includes the bounded launcher. Compare the median and maximum
per-run memory peaks after warm-up. Windows records Job commit in
`peak_commit_mib` and `max_peak_commit_mib`. POSIX records the largest
descendant RSS high-water mark in `peak_rss_mib` and `max_peak_rss_mib`.
Unavailable metrics and unobserved counters are `null`.

A passing comparison can still show a slowdown or a memory increase.
The source arguments identify the requested files. Matching clean output
cannot establish how many files were parsed or which rules ran. Check the
[lint fixtures](../ci.md#local-profiles) separately.

When using `--before`, both reports must use the same complete manifest,
even if only a subset of cases runs. These cases measure hosted lint.
Assess generated Windows code with matched target workloads, allocation
measurements and image sizes.

## Checked language experiments

These are opt-in experiments for a source checkout. They share the existing
Ouro checker. No command installs a compiler, changes an input module or
enables a rewrite in ordinary builds. The source position change below is
part of the compiler itself.

Use [prepared tools](../tooling.md#fast-checks-while-editing) from the
checkout root. In PowerShell, replace `sh scripts/coil.sh lab` with
`python -B scripts/ouro_lab.py`. The two other entry points use
`python -B scripts/ouro_laws.py` and `python -B scripts/ouro_lab.py why`.
The native Windows launcher does not implement these commands.

### Entry points and tests

| Experiment | Implementation | Regression tests |
| --- | --- | --- |
| Equation discovery and induction | [Search and proofs](../../scripts/ouro_laws.py), [signatures](../../scripts/law_terms.py), [observations](../../scripts/law_observations.py) | [Equations](../../scripts/ouro_laws_test.py), [visibility](../../scripts/law_terms_test.py), [snapshot integrity](../../scripts/law_observations_test.py) |
| Membership representation | [Selection and certification](../../scripts/lab_collections.py) | [Selection tests](../../scripts/lab_collections_test.py) |
| Interpreter specialization | [Residual expressions](../../scripts/lab_specialize.py) | [Static and dynamic branches](../../scripts/lab_specialize_test.py) |
| Algorithmic debugging | [Dependency trace](../../scripts/lab_why.py) | [Judgments and pruning](../../scripts/lab_why_test.py) |
| Functional ornaments | [Structural transport](../../scripts/lab_ornament.py) | [Constructor and recursive cases](../../scripts/lab_ornament_test.py) |
| Recursion on domain evidence | [Euclid](../../tools/experimental/euclid.ouro), [witness synthesis](../../scripts/ouro_lab.py) | [Accepted witnesses](../../tests/experimental/euclid.ouro), [wrong remainder](../../tests/experimental/euclid_bad.ouro) |
| Incremental source positions | [Static rewrites](../../compiler/meta_static.ouro), [origin map](../../compiler/source_origin.ouro) | [Source regions](../../tests/source_origin_tests.ouro), [directives](../../tests/compiler_meta_static_tests.ouro) |
| Resource bounds | [Recurrences and contracts](../../scripts/lab_cost.py), [shared expression parser](../../scripts/lab_syntax.py) | [Linear and quadratic cases](../../scripts/lab_cost_test.py) |

### What a successful command establishes

[The hosted driver](../../scripts/ouro_lab.py) uses the collector and compiler
from [fast check](../../scripts/fast_check.py). Generators return candidate
Ouro text. The driver imports the input into a temporary module in the current
directory, checks the import closure and requires `CHECK_OK`. It compares the
generated bytes after checking and again after any cost analysis. The current
directory must be writable. Save generated source in that directory to preserve
relative imports. Use a new file name and check the command's exit status before use.

`laws` checks the temporary module against the generated bytes before reading
observations and after each proof attempt. A mismatch stops the command before
it can report a result or retry the proof by induction. The observation
reader checks the snapshot's entry and emission counts, compares emitted
bodies with their checked definitions and rejects trailing data.

A generated equality transports evidence through an arbitrary predicate on
the result. The checker verifies the term with open variables. A closed
`static def` also forces the [strict dependency check](../tcb.md#checked-values)
on the proof before discarding its value. An error stops publication. The
[driver tests](../../scripts/lab_driver_test.py) cover changed files,
unexpected imports, failed checks and the cost check on generated code.

A finite observation, a proof of equality and a cost estimate answer different
questions. The cost pass uses a restricted source model implemented on the
host. It produces no kernel proof of machine costs. None of the passes measures
elapsed time, heap traffic or an actual speedup.

### Follow one simplification end to end

```sh
sh scripts/coil.sh lab simplify std/prelude.ouro append
```

The command considers `f xs` for a unary list transformation and
`f xs (Nil Nat)` for a binary operation, with `Nat` type arguments
where needed. It proposes replacing this expression with `xs`.

1. `identity_candidate` in [ouro_lab.py](../../scripts/ouro_lab.py) uses the
   law search on all seven lists over 0 and 1 of length at most two.
2. `induction_source` in [ouro_laws.py](../../scripts/ouro_laws.py) generates
   both functions and the universally quantified proof. The prepared
   compiler must accept the entire module, including the static witness.
3. `compare_identity` in [lab_cost.py](../../scripts/lab_cost.py) checks the
   exact bodies of the two functions. It requires a supported input
   traversal and a replacement that returns the original argument.
4. The driver prints the verified source to stdout and the law and resource
   bounds to stderr. On failure it emits no replacement.

For `append`, the visit bound goes from `n + 1` to zero and the bound on new
`Cons` cells goes from `n` to zero. The checked replacement is
`ouro_laws_right`. No source file or backend rule changes automatically.

The [negative fixture](../../tests/experimental/finite_identity.ouro)
returns the first two elements. It agrees on the entire search domain but
fails induction. Keep this rejection when adding candidates. A new pattern
needs a generator, a proof for every dynamic input, a cost rule covering
both expressions and a mutation that survives sampling.

### Discover and prove equations

```sh
sh scripts/coil.sh laws std/prelude.ouro --functions append --max-length 1 --induct
sh scripts/coil.sh laws std/prelude.ouro --functions map,length --max-length 1 --induct
```

See [law discovery](../tooling.md#experimental-law-discovery) for the
sampling domain and budgets. When conversion fails, `--induct` tries a
structural proof on one free list. The base case reduces at `Nil`. The step
transports the induction hypothesis through `S` or `Cons` with the original
head. This covers right identity of append and length after mapping `S`.
The latter theorem quantifies over lists, with the function fixed to `S`.
A proof for an arbitrary function requires a new signature and motive.
Never use a `DISCOVERED` result to authorize an optimization.

### Choose a membership representation

```sh
sh scripts/coil.sh lab collections tools/experimental/collections.ouro keys
sh scripts/coil.sh lab collections tools/experimental/collections.ouro sparse_keys
```

The [input](../../tools/experimental/collections.ouro) contains a literal
`List Nat` and a public membership query. The selector recognizes direct
unqualified calls to `mem` or `elem`. It prefers a query using `eq_nat`.
A literal with at least three entries qualifies for a `List Bool` table
when the range from zero through its maximum fits in eight slots and at
least half the slots are occupied. Sparse inputs and custom equality keep
the original query. The generated accessor is `lab_<name>_member`.

Each table entry evaluates the actual query. The proof covers every slot and
the arbitrary tail beyond the table, which calls the original query. The
list remains available with its original order and duplicates. Indexing the
table still walks a list. A packed representation needs its own lookup law
and measurements before changing this selection rule.

### Specialize an interpreter

```sh
sh scripts/coil.sh lab specialize tools/experimental/specialize.ouro fold_known_branch
sh scripts/coil.sh lab specialize tools/experimental/specialize.ouro branch_on_input
```

The [interpreter](../../tools/experimental/specialize.ouro) accepts
`ProgramInput`, `ProgramZero`, `ProgramSucc` and `ProgramIfZero`.
A public, closed constructor tree is static. Its input remains a free
`Nat`. The first example reduces to `S input`. The second retains a
`match` on the input. The output includes a proof against
`interpret_nat_program` for all inputs. Named subprogram references,
arbitrary interpreters and self-application are outside this fragment.

### Explain a disagreement

```sh
sh scripts/coil.sh test --why tests/experimental/why.ouro
```

This [deliberately failing comparison](../../tests/experimental/why.ouro)
returns 1. It reports `result` as 1 instead of 2, then `shifted_index` as
0 instead of 1. Its dependency `local_index` agrees. The suspect is the
definition of `shifted_index` on line 5.

Use `--root NAME` to select a public closed `def NAME : Nat` instead of
`result`. Supply `expected_NAME` values in the same file, use
`--against FILE` for a reference module with the same observation names,
or use `--ask` to answer missing judgments interactively. The checker
normalizes the named observations. The driver prunes agreeing subtrees and
follows the first dependency that disagrees. A missing judgment yields
`UNRESOLVED`.

Only straight-line references to named observations in the input file form
edges. Calls to helpers are opaque. Expose a call result as a named `Nat`
to inspect it. Local binders, branches and recursive expressions in the
observation itself are unsupported. Exit 0 means the selected root agreed,
1 means a disagreement, and 2 means the diagnosis failed. Use the existing
[test runner](../tooling.md#user-tests) for programs with `main` or a golden
file. This command does not trace the runtime or diagnose arbitrary IO tests.

### Transport a recursive function and bound its cost

```sh
sh scripts/coil.sh lab ornament std/prelude.ouro add --cost
```

The generator reads the `Z` and `S` branches of a structural fixpoint
on the first `Nat`. It maps natural arguments to lists, `Z` to `Nil`,
and each successor in the step to `Cons` of the current head. Recursive
calls must consume the immediate predecessor. A successor in the base
case has no element to supply and fails. External calls and nested
recursive arguments are unsupported.

For `add`, the result is `add_list A xs ys`. An inductive proof relates
its length to addition of the two lengths. Separate checks establish the
two constructor equations for the visible `length`. The law says nothing
about element order. A transport to vectors would also need index and
element obligations.

With `--cost`, the same checked module must pass the cost analysis before
the driver prints the source. The bound goes to stderr. For
`n = length xs`, this operation visits at most `n + 1` list constructors
and builds at most `n` new `Cons` cells.

### Supply termination evidence

```sh
sh scripts/coil.sh lab euclid 6 4
```

`EuclidDomain a b` indexes a chain of legal transitions. A successor of
the divisor requires evidence for exactly `(b, mod_nat a b)`. The
generated witness for this example is
`EuclidStep 6 3 (EuclidStep 4 1 (EuclidDone 2))`. The kernel verifies
each index and the result 2. Host synthesis accepts closed inputs from
0 through 255. The library function `euclid` consumes the witness
structurally. The separate `euclid_search` returns `Nothing` if its
search budget expires. The public `gcd_nat` remains unchanged. Replacing
it requires a total witness builder, including a proof of strict decrease
for positive divisors.

### Maintain byte positions during rewrites

`meta_static_copy` writes each unchanged prefix to the reversed output
and returns the remaining input in one traversal. `meta_static_emit`
advances the output cursor by the copied byte count and
the replacement width already computed during expansion. It records
half-open input and output ranges with `original_capture_at`.
`original_capture_finish` validates bounds, monotonicity and copy widths
for both representations. Both of its reversals use `reverse_lin`.

The direct path covers `#eval` and `#assert`. The macro, dispatch and
record passes still use `original_capture_change` with list snapshots.
When migrating a producer, compare the copied bytes and parent ranges and
preserve the existing rejection codes. Benchmark packed and ordinary
lists separately before making a speed claim.

### Verify a resource contract

```sh
sh scripts/coil.sh lab cost std/prelude.ouro length
sh scripts/coil.sh lab cost tools/experimental/cost.ouro suffix_lengths
```

The [second input](../../tools/experimental/cost.ouro) computes the length
of every tail. A list match costs one visit. A constructed `Cons` costs
one allocation in this model. Arguments are already evaluated values.
The recurrence adds the base charge and sums the step charge over tail
lengths from 0 to `n - 1`. The second example has a bound of
`binom(n,2) + 2*n + 1` visits and `n` allocations.

Place `-- @time O(n)` or `-- @allocations <= n` directly above a supported
definition. Annotations on their own lines between a modifier and `def`
also apply. Time contracts accept `O(1)`, `O(n)` and `O(n^2)`. Allocation
contracts accept `0` or `n`. The pass rejects `@space` because counting new
cells does not bound peak live memory. It requires one recursive call on
the immediate tail and checks callees in the same fragment. Unresolved
work, unsupported syntax and violated contracts fail the command.
Ordinary `check` does not enforce these experimental annotations.

### Reproduce the checks

The first two commands run host unit tests without compiling Ouro.
The [acceptance suite](../../scripts/lab_acceptance.py) requires prepared
tools and includes intentionally corrupted certificates. A compiler crash
or a timeout is a failure. The last command exercises the compiler source
map tests and may build the hosted test runner.

```sh
python -B -m unittest discover -s scripts -p '*law*_test.py'
python -B -m unittest discover -s scripts -p 'lab_*_test.py'
python -B scripts/lab_acceptance.py
sh scripts/ouro1.sh test tests/source_origin_tests.ouro tests/compiler_meta_static_tests.ouro
```

When extending a generator, add a rejected mutation that changes its
result while keeping the proposed proof. A successful type check of the
unchanged example alone does not establish that the certificate checks
the intended relation. Keep the [acceptance criteria](#acceptance-state)
separate from experimental claims.
