# Ouro optimization contracts

This record maps the optimization research at revision
`7893ec8c418b2786a5d1d538e8cd9027850f90f8` to the current compiler. Changes
use the existing checked native pipeline. Target execution is a separate
acceptance obligation.
[Contract-first development](../contract_first.md) ·
[Optimization standard](../code_optimization.md)

## Dependencies

```text
Complete checked Core and checked primitive identities
  -> Scalar lowering -> constant folding and named callbacks -> MIR
  -> Managed lowering -> checked words, U32 workers and guarded Nat specialization -> MIR
  -> Raw buffer range contract -> aligned scalar access
  -> Immutable String storage -> retained read-only views and direct SHA-256 block reads
MIR validation and existing GC/ABI checks -> x64 literal shifts -> PE or supported ELF execution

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
| `REQ-OPT-CONVERT` Fold scalar conversions | `CON-OPT-CONVERT` Fold only checked, valid fixed-width integer constants. Preserve signedness, prior emitted work, typed failures, and dynamic conversions. | Scalar lowering laws and Linux source cases. |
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
| `REQ-OPT-SSE2` Sum complete vector lanes | `CON-OPT-SSE2` The C host with SSE2 support uses complete 16-byte ranges for packed `U32` addition. Reduce the lanes modulo 2^32 and process the remaining words with the scalar path. Use the same checked range for scalar builds. | All byte alignments, lane and tail boundaries, wraparound, and a protected following page. |
| `REQ-OPT-SHA256` Read a complete SHA-256 block from its source | `CON-OPT-SHA256` Use the existing byte access and compression logic on complete 64-byte blocks. Keep stream counts and partial tails unchanged. | Streaming hash regression with binary data, a block-crossing split, an empty update and final bytes. |

## Proposal inventory

| Report section | Current implementation and follow-on work | State |
| --- | --- | --- |
| §3, §8 phase measurement, cache reuse and indexing | Focused quality scenarios use the existing runner. Full phase attribution, indexes and memory improvements require representative measurements. Reusing positivity certificates must preserve the exact remaining fuel and rejection order. | Focused runner available. Measurements and reuse deferred. |
| §5.1 calls and inlining | Named scalar loop callbacks and continuations use direct calls. Managed saturated calls can use checked U32 workers. | Narrow call slices. General capture trimming, arity raising and inlining deferred. |
| §5.2 specialization | Checked word operations reuse the managed optional result path. Nat multiplication and recognized repeated-subtraction quotient and remainder use guarded machine operations. | Exact-body specializations. General specialization deferred. |
| §5.3, §6 relevance and proof erasure | Checked `apply_erased` sites use an inline binder and a closed witness with strict dependency checks. | Direct applications supported. A general relevance telescope and higher-order ABI remain open. |
| §5.4 compile-time evaluation | Bounded scalar folding stays in lowering after admission. A mandatory `comptime` contract needs a policy for budgets and static failure. | Narrow scalar slice. Mandatory evaluation deferred. |
| §5.5 tails and loops | The checked scalar loop has a CFG representation. Win64 tail calls have a bounded ABI path. General constant-stack obligations depend on call and effect analysis. | Existing path with narrow callback extension. General guarantee deferred. |
| §5.6 unboxing and layout | Small managed U32 workers keep intermediate values unboxed behind the existing ABI. | Bounded worker. Aggregate layout decisions remain open. |
| §5.7 arrays and bounds | Raw helpers validate the access range. Read-only views over immutable String storage validate extent and index and retain the source. | Library views. Compiler resource checking and bounds elimination pending. |
| §5.8 ownership, mutation and regions | A closed buffer plan checks ownership, lexical loans, initialized ranges and one deferred write capture before Win64 execution. | The [systems design decisions](../rfc/README.md#systems-design-decisions) still govern broader integration. |
| §5.9 effect summaries | The heap observer contract allows changes to physical requested bytes. Existing GC effects continue to apply. | Trap, divergence, alias and effect summaries remain open for general motion and elimination. |
| §5.10 fusion and rewrite rules | Existing collection and string tooling identifies avoidable materialization. Automatic and user rules need an executable equivalence and effect protocol. | Deferred behind executable IR and effect analysis. |
| §5.11 intrinsics and SIMD | The C host uses SSE2 for checked dense sums when compiled with SSE2. The scalar fallback uses the same extent and wrapping behavior. | Native vector IR, ABI and target dispatch remain open. |
| §5.12 parallelism | Two Win64 jobs can execute in separate processes with bounded waits and owned cleanup. | Shared-memory threads need the D12 ownership, synchronization and collector decisions. |
| §5.13, §7 guarantees and optimizer pipeline | Existing MIR/GC validation remains authoritative for its structural contracts. Shared executable IR, SSA, register allocation, `noalloc` and `tailrec` need verification and agreed observation boundaries. | Shared IR and public guarantees blocked on architecture decisions. Low-level optimization is staged. |
| §7.5 incremental compilation and PGO | Existing build receipts and the benchmark runner support reproducible evidence. Semantic caches need precise dependencies, versioning and unchanged typed failures. | Deferred. No acceptance authority from cache hits. |

The proposed executable IR is distinct from [E1 systems models](../design.md#proposed-systems-foundation).
Possible implementation must give shared lowering, resource checking, and target
selection clear interfaces before introducing new IR or public syntax.

## Performance design coverage

The M01–M18 identifiers refer to the separate *High-performance Ouro*
design. The approved read-only scope is recorded in [D07 and D08](../rfc/README.md#systems-design-decisions).
The [heap observation contract](../tcb.md#managed-heap-observations) governs
allocation-changing optimizations.

| Design item | Implementation and remaining obligation |
| --- | --- |
| M01 Machine arithmetic | Managed Windows implements checked add, sub, mul, div and rem for the five existing word types. C host binds wrapping U32 add and sub. New widths, floating-point rules, and full backend parity remain open. |
| M02 Representations and unboxing | The narrow U32 worker has a scalar interior and an existing boxed bridge. Aggregate selection, unboxed sums, and general specialization remain open. |
| M03 Layout and dense storage | The read-only Windows slice uses retained immutable String storage. The view module owns the String byte format. Native value and FFI layouts still follow the existing ABI rules. SystemsCore checking, an aggregate layout engine and unboxed dense lowering are pending. |
| M04 Erasure | The compiler checks relevance and transitive proof dependencies at direct `apply_erased` sites. General erased function types remain open. |
| M05 Checked indexing | The indexed view and private checked index share a static extent. General dominating facts and memory versions remain open. |
| M06 Ownership | The checked Win64 buffer plan models an owner, loans, initialized storage, drop and a single deferred write action. General resource-carrying values remain open. |
| M07 Regions | Windows launch uses one private workspace for command text, cursor and startup storage. General arenas, stack placement and escape analysis remain open. |
| M08 GC | The approved observer describes physical requested bytes in the current build. Allocation domains and collector policy experiments still require evidence. |
| M09 Calls | Known eligible U32 calls use direct workers. Scalar loops and bind can use named first-order callbacks. Partial applications and unknown functions use the boxed path. |
| M10 Loops | Existing scalar CFG loops support the named path. General self-tail lowering and mixed loop-carried representations remain open. |
| M11 Specialization | The first worker uses a bounded exact body classification. Representation-directed cross-module specialization is pending. |
| M12 Byte pipelines | Immutable views offer a dense read interface. SHA-256 reads complete blocks directly from the input String. ASCII trim scans byte boundaries, and import scanning bounds the Unicode escape slice passed to the decoder. |
| M13 SSA and registers | Win64 keeps one-use comparison and indexed-load temporaries in flags and a volatile register for adjacent consumers. General SSA and register allocation remain open. |
| M14 Alias and escape | Existing raw contracts remain in use. No new alias or escape fact is inferred from a raw address. |
| M15 Compile-time evaluation | Scalar folding evaluates exact canonical operands during lowering. Mandatory staging and an evaluator for general checked terms are pending. |
| M16 SIMD | The C host has a checked SSE2 sum with a scalar tail and fallback. Native vector legality and target selection remain open. |
| M17 Parallel execution | The Win64 process pair joins separate jobs under a shared deadline. In-process memory, transfer and collector coordination remain D12 work. |
| M18 IPO and build budgets | The managed `U32` worker can inline checked saturated calls within one aggregate budget. General checked summaries and LTO remain open. |

## Roadmap acceptance

| Milestone | Remaining acceptance work |
| --- | --- |
| R0 Baseline | Use the seeded sum corpus and independent checksum oracle with Windows producer receipts. Record allocation evidence separately from timing. |
| R1 Workers | Run managed MIR and Windows target fixtures. Measure producer time and image bytes. Extend worker coverage only after results for U32. |
| R2 Immutable storage | The U32 sum uses a checked read-only view and a scalar MIR loop. Run bounds, overflow, alignment, lifetime and target execution cases. Broader SystemsCore integration remains subject to the accepted systems scope. |
| R3 Evidence | Check direct erasure and private static extent evidence. Extend to a relevance telescope and general dominating guards with separate acceptance rules. |
| R4 Resources | Validate and execute closed Win64 buffer plans. Wider ownership, loans and once-only actions need checked frontend and artifact integration. |
| R5 Loops | Validate adjacent scalar selection in the existing MIR and Win64 backend. Shared executable IR, general tail loops and register allocation remain open. |
| R6 Consumers | Compare byte-oriented trim and import scanning on identical inputs. Measure the separate streaming SHA-256 workload before claiming its end-to-end gain. |
| R7 Allocation policy | Verify combined launch workspace size and cleanup over repeated launches. Collector and pool choices require independent sustained evidence. |
| R8 Target extensions | Check the C SSE2 sum, bounded `U32` inlining, binary64 addition, the fixed-arity Win64 binary64 ABI and isolated Windows jobs independently. General vector IR, mixed floating-point signatures, LTO and shared-memory concurrency remain open. |

## Acceptance state

| Implemented in source | Static review | Evidence pending |
| --- | --- | --- |
| Scalar constant conversion for PE and ELF | Validity, exact bytes, dynamic fallback and prior MIR work | Compiler laws and target execution |
| Scalar arithmetic folding for PE and ELF | Width, signedness, shift masking, and operand order | Compiler laws and target execution |
| Direct named scalar loop callbacks and continuations | Scope, call path and deferred action order | Compiler laws and Windows PE execution |
| Managed U32 workers | Checked identity, boxed bridge, bounded shape and MIR node accounting | Managed laws, Windows PE execution and size measurement |
| Checked arithmetic for the five machine word types | Signed and unsigned guards, `Maybe` control flow and existing GC protocol | Compiler laws and Windows PE execution |
| Exact-body Nat quotient and remainder | Operand fits, nonzero divisor, original fallback and diagnostic propagation | Managed laws and Windows PE execution |
| Compact binary Nat literals | Exact checked encoding and bounded recognition, with the existing packed Nat representation | Full managed MIR suite |
| Aligned U32 raw buffer access | Effective addresses, guard order and rejection without writes | Windows PE execution |
| Read-only immutable views | Source retention, full extent and private constructor | Checker rejection and Windows PE execution |
| Dense immutable U32 sum | Checked range and aligned indexed loads with scalar wrapping accumulation | Full managed MIR suite and native allocation counts |
| Streaming SHA-256 String blocks | Big-endian word assembly and shared compression | Hash and stream laws on both hosts |
| C host U32 wrapping operations | Packed word checks and host modular arithmetic | C IO suite |
| x64 immediate shift selection | Widths, encodings and C-hosted dispatch to the canonical emitter | Assembly laws, C-host parity and target execution |
| Paired benchmark protocol | Mocked host tests for parity, ordering and input immutability | Real workloads and performance measurements |

## Validation order

Run from the repository root with the [build prerequisites](../getting_started.md#requirements).
The commands below build artifacts or execute workloads. Use a separate
validation session and fresh output directories.

### Build and run the compiler laws

```sh
sh scripts/bootstrap.sh
sh scripts/build_tool.sh tests/native_lower_tests.ouro _build/opt-validation/native-lower
sh scripts/build_tool.sh tests/native_linux_source_tests.ouro _build/opt-validation/linux-source
sh scripts/build_tool.sh tests/native_managed_phase_tests.ouro _build/opt-validation/managed-phase
sh scripts/build_tool.sh tests/native_mir_tests.ouro _build/opt-validation/native-mir
sh scripts/build_tool.sh tests/native_small_nat_tests.ouro _build/opt-validation/small-nat-shapes
sh scripts/build_tool.sh tests/native_small_nat_boundary_tests.ouro _build/opt-validation/small-nat-boundary
_build/opt-validation/native-lower
_build/opt-validation/linux-source
_build/opt-validation/managed-phase
_build/opt-validation/native-mir
_build/opt-validation/small-nat-shapes
_build/opt-validation/small-nat-boundary
```

Use a Windows x86-64 host for the following target cases. Keep the compiler
laws separate from execution evidence. The native lower test driver emits
decimal bytes for a PE built through the scalar path.

```sh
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
for case in checked_words immutable_views immutable_index checked_erased_apply systems_buffer u32_worker; do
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

```sh
sh scripts/stage_loop.sh
python3 scripts/generated_artifact_drift_check.py --mode hashes
python3 scripts/generated_artifact_drift_check.py --mode frontend
python3 scripts/generated_artifact_drift_check.py --mode stage-loop
sh scripts/doc_suite.sh
```

Use the [generated artifact procedure](../build.md#generated-artifacts-and-stage-loop)
for any separately authorized promotion. The checked word and view modules
are in the runtime vocabulary. The standard-library API signatures remain the
same.

### Measure the U32 sum

Use the Windows x86-64 kernel and a C-hosted native-build producer with its
build receipt. The corpus contains binary little-endian words and expected
checksums computed with host integers. Use fresh output directories.

```powershell
python scripts/bench_suite.py --sum-u32-corpus --out _build/sum-u32-corpus
python scripts/bench_suite.py --sum-u32-build --source samples/bench/sum_u32.ouro --producer _build/opt-validation/ouro-native-build.exe --out _build/sum-u32-bin
python scripts/bench_suite.py --sum-u32-manifest _build/sum-u32-corpus/manifest.json --corpus _build/sum-u32-corpus --bin-dir _build/sum-u32-bin --label candidate --out _build/sum-u32-report
```

Use `--source-root` in the build command for a separate source checkout and
`--pair-with` in the measurement command for its recorded executable directory.
The report binds the inputs, expected checksums, producer and PE image to the
observed runs. Wall time covers the program from startup through file read and
checksum output. The managed MIR test covers loop shape separately.

### Compare tool performance

Prepare executable directories for base and candidate with the same build
options. Each directory must contain `ouro-lint` and its companions. Use
one immutable corpus, separately from both source checkouts.

```sh
sh scripts/build_tool.sh tools/lint.ouro _build/opt-validation/after-bin/ouro-lint
python3 scripts/bench_suite.py --quality-manifest quality/linter_bench.json --corpus /fixed/corpus \
  --bin-dir _build/opt-validation/after-bin --pair-with /before/bin --pair-seed 0 \
  --label HEAD --out _build/opt-validation/lint-paired --repeats 7 \
  --case language-small --case semantic-small
```

Build the base binaries from its checkout with the same `build_tool.sh`
command and its own output directory. The comparison checks exit status and
stdout and stderr bytes within each pair. Use independent correctness oracles
for the workloads. This command measures hosted lint. Native code quality
still needs matched Windows workloads and allocation and image-size evidence.
