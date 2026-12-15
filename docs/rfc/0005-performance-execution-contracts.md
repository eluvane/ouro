# RFC 0005: Performance execution contracts

- Status: accepted
- Created: 2026-11-30

## Summary

The compiler must check the full ordered program and its imports before it
can erase a proof or specialize execution. The decision covers three
experimental cases.

- [Proof erasure](#proof-parameters-and-bounds) determines which arguments can be omitted at runtime.
- [Affine execution](#affine-execution) constrains how a program uses buffers.
- [Win64 execution](#win64-execution) specifies the supported native operations.

See the [validation requirements](#validation) for the evidence each optimization needs.

## Motivation

Dense buffer and scalar code should run without proof values, repeated
checks for the same fact, or per-element managed allocation. An optimization
needs evidence about the executable representation, the lifetime of storage,
and the side effects at each boundary. A valid source type alone supplies
none of these facts.

## Proposal

### Proof parameters and bounds

An explicit `ouro.erased.function` binding marks a parameter in a named
definition's leading telescope. The logical type remains dependent. The
execution telescope omits marked parameters and keeps the order of the
remaining parameters. Before erasure, a direct call must supply every
argument in the declared telescope, including proofs. Supplying only the
marked arguments can still leave an invalid partial call. A function with
marked parameters cannot escape as an ordinary runtime value. The first
implementation requires closed erased parameter types and witnesses. The
local `ouro.erased.apply` form follows the same relevance rules.
See the [source forms](../syntax.md#checked-execution-erasure) and
[runtime declarations](../../runtime/checked_erasure.ouro).

Runtime uses of an erased value are errors. Safety proofs may use checked
definitions and registered primitive types and pure values. The dependency
walk is transitive and rejects axioms, foreign functions, runtime actions,
and erasure markers. Exhausting a mandatory proof check is an error. `Index` values
carry the numeric index for execution. Immutable views retain the owner and
check that the view extent agrees with the index's range.

The first MIR guard rewrite may reuse the outcome of an identical integer
comparison on a dominating edge. Its operands must have the same values on
every path from that edge to the repeated check. The first check still
decides the original failure path. The rewrite derives the fact again from
MIR and preserves all other reachable effects and live roots.

### Affine execution

[`Sys`](../architecture.md#structured-buffer-programs) is a separate
checked fragment for buffer operations. It extends the
[single-buffer model](../architecture.md#checked-buffer-plans) to multiple
allocations. A move transfers ownership and makes the source unavailable.
Shared and exclusive loans are lexical. Access checks the
owner, range, offset, word width, and initialization state. Writes require a
valid exclusive right. The result and unrestricted closures cannot carry a
loan, a raw address, or an owner.

Owners are released once on structured completion and recoverable failure.
A deferred one-shot action takes ownership of its capture. Running the
action consumes it. Scope exit releases a capture whose action did not run.
Error cleanup releases live reservations in reverse acquisition order.
Repeating a closed `Sys` program acquires new resources. Existing
effectful allocator APIs keep their failure and callback behavior.

### Win64 execution

#### Scalar and vector code

Checked scalar self-tail calls may become jumps with parallel argument
assignment. Small direct integer calls can inline to a single MIR
instruction. The register pass keeps scalar values in registers within a
block or across a recognized two-block integer loop. It writes carried
values to the stack on loop exit. Reserved registers and precise root slots
follow the ABI and liveness rules. A known immediate saturated closure may
execute directly when its arguments retain their evaluation order and
proof, effect, and failure behavior. These choices preserve public layouts
and the managed ABI.

Win64 can use SSE2 for wrapping `U32` sums and bitwise XOR, OR and AND
reductions over dense managed storage. It consumes complete in-bounds
groups of four elements. The original scalar loop handles the tail.
The [machine IR contract](../architecture.md#machine-ir-and-code-generation)
describes the eligible loops and calls.

Interprocedural workers use the ordered checked source closure of one build
and a bounded specialization budget. Each changed MIR program passes
structural, dataflow and GC validation under the original limits. If an
optional MIR rewrite or its validation exhausts the budget, the backend
uses the last validated program.

On request, a Win64 build checks the optimized MIR of a named scalar
function and its transitive callees before emission. `--noalloc` rejects
managed allocation. `--tailrec` requires the remaining call graph to be
acyclic. Both checks reject calls with indirect or foreign targets.
[Build options](../tooling.md#native-program-compile)

#### Binary64 calls

The experimental `win64-binary64` foreign ABI accepts one through four
`U64` bit carriers and returns `Runtime U64`. The arguments and return use
the corresponding Win64 XMM registers. The first ABI excludes mixed,
variadic, pointer, and stack-argument signatures. Native calls expose the
foreign function's own numeric behavior. The portable binary64 arithmetic
contract uses round-to-nearest ties-to-even and canonicalizes NaNs. It does
not depend on a process floating-point control setting.

#### Parallel reduction

The [parallel U32 reduction](../architecture.md#windows-parallel-u32-reduction)
starts two closed compiler-selected workers. They either own separate input
copies or read ranges of one immutable snapshot. Each worker checks its
sum for overflow and reports failure if the sum exceeds `U32`. Each has its own
allocation domain. Start and join synchronization protect publication
of inputs and results. The caller joins workers before releasing inputs or
examining returned values. No managed pointer may cross the thread boundary.
The fragment excludes shared mutable Ouro objects, user-provided thread
entry pointers, and public atomics.

## Compatibility and migration

Existing declarations, checked buffer plans, and scalar and boxed fallbacks
remain available. The C producer continues to check the source closure and
support the existing stage loop. A target-specific operation requires an
explicit target and ABI. The new worker and storage formats are private to
the build or runtime that creates them.

## Trust and security

The execution contracts add no logical conversion or proof irrelevance rule.
Proof provenance is checked against the source environment. The runtime
and lowering validate storage and platform assumptions at their respective
boundaries. C host acceleration may reduce allocation and transport costs.
It cannot approve unchecked code or override a failing mandatory check.
Cached summaries do not carry acceptance authority.

## Alternatives

Implicit erasure would hide source-level decisions about proof relevance.
A general affine type system and shared managed heap would require a wider
migration of existing modules and synchronization rules. An external code
generator would change the build dependencies and needs its own integration
decision.

## Validation

Run accepted and rejected source fixtures through canonical checking and
supported emitters. Measure compile budget and code size separately from
runtime performance.

| Contract | Required evidence |
| --- | --- |
| [Proof erasure](../../tests/compiler_erasure_cases.ouro) | Check the definition and emitted call together. Reject runtime proof uses, partial calls, and witnesses that depend on axioms. |
| [Buffer programs](../../tests/compiler/systems/checked_tests.ouro) | Exercise initialization, alias and move errors, and cleanup on failure. |
| [Native lowering](../architecture.md#direct-windows-backend) | Compare guards, scalar loops, and register materialization with the baseline on identical inputs. Exercise live roots, tail sizes, and page boundaries. |
| [Native execution checks](../../tests/native_execution_contract_tests.ouro) | Exercise direct and transitive allocation, self-tail backedges, surviving call cycles, and foreign and indirect calls. |
| [Binary64 arithmetic](../../tests/native_managed/source_binary64.ouro) and [foreign ABI](../../tests/native_binary64_abi_mir_tests.ouro) | Check bit results separately from XMM calling conventions. |
| [Parallel reduction](../../tests/native_managed/source_parallel_u32.ouro) | Exercise worker overlap, overflow, and partial launch failure. |

## Documentation

[Syntax](../syntax.md), [architecture](../architecture.md),
[trusted computing base](../tcb.md), and [build and artifacts](../build.md)
describe the supported behavior and validation requirements.

## Unresolved questions

General layouts and aggregate foreign ABIs, raw and managed resource
interoperability, separately linked artifacts, and shared-memory concurrency
require separate decisions.
