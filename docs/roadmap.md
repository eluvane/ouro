# Roadmap

Ouro can emit native Windows programs, but building the compiler still
requires a C toolchain. The [milestones](#transition-stages) describe how
to reach a [standalone release](design.md#native-toolchain-contract).
Each target needs its own [acceptance evidence](#acceptance-and-compatibility).

## Current direction

The [compiler checker](kernel_design.md) has replaced independent OCaml and
Python Core replay. The [transition baseline](build.md#native-transition-baseline)
records the recovery revision, earlier host dependencies and measurements.

[Program builds](tooling.md#native-program-compile) can emit a Windows
x86-64 PE32+ executable directly. The [compiler bootstrap](build.md#c-bootstrap)
and required validation still depend on [host tools](build.md#native-transition-dependency-owners).

The [experimental Linux backend](architecture.md#experimental-linux-backend)
can emit freestanding ELF64 images for a scalar subset. A Linux runtime,
CLI target selection and a native seed remain outside that subset.

## Transition stages

The table gives acceptance criteria for P0–P11. A stage number alone does
not indicate completion. The C bootstrap also uses the names
P1 and P2 for two successive compiler builds. It compares their generated
frontend and backend C. P7 requires a separate comparison of complete
unsigned native images.

| Stage | Acceptance criteria |
| --- | --- |
| P0. Contract and baseline | Preserve a recoverable working revision. Record commands, host and tool versions, bootstrap hashes, the [retained language and runtime](design.md#retained-slice-and-experimental-limits), and external dependency owners. Measure cold and warm builds, checking, program execution and LSP workloads. |
| P1. Complete Ouro checking | One checker validates every supported declaration in the full import closure, including imported bodies and effect roots. Typed failures distinguish malformed input, unsupported features, type errors, resource limits, cancellation and internal errors. Positive and negative tests cover the migrated rules. |
| P2. Remove the OCaml dependency | Migrate all consumers to the Ouro checker and pass the retained semantic corpus before removing OCaml, Dune, opam, independent replay requirements and unused kernel protocol consumers. |
| P3. Native systems foundation | Define and implement typed machine operations, pointers, memory layouts, ABI calls, binary IO, and runtime contracts through a bootstrap-compatible compiler path. |
| P4. Direct Windows executable | Ouro emits a minimal x86-64 PE32+ image with tested instruction encodings, ABI calls, imports, fixups, and relocations, without external code generation or linking. |
| P5. Ouro runtime and platform layer | Object layout, closures, thunks, allocation, an exact non-moving collector, shadow-stack roots, startup, IO, and resource cleanup work in Ouro. GC and long-running workloads demonstrate reclamation. |
| P6. Native program coverage | Native lowering supports the retained runtime language slice, standard library, real programs, error paths, and diagnostics. Differential behavior tests remain separate from stage comparison. |
| P7. Native self-hosting | A native compiler builds its successor, which builds the next compiler from the same declared inputs. The complete unsigned images match. Document seed provenance and a recovery path. |
| P8. Native build and tools | Native CLI, dependency/build orchestration, tests, formatting, analysis, LSP, and mandatory repository/release checks replace their required Python/shell implementations. All active intrinsics and platform APIs work. |
| P9. Retire the legacy path | After the replacements and native rebuild pass their checks, remove C emission, the C runtime and host adapters, the generated C seed, obsolete caches and configuration, and temporary fallbacks from the native path. Keep historical bootstrap recoverable from Git. |
| P10. Standalone distribution | A published seed and release bundle pass use, rebuild, dependency/artifact inspection, and behavior acceptance on an isolated Windows host without the removed toolchains. Documentation matches the supported surface. |
| P11. Next target | Support Linux x86-64 with the shared native compiler, a target-specific ABI, an ELF writer and an OS adapter. Demonstrate acceptance independently on Linux. |

Keep each implementation and its required checks until the replacement meets
the contract and every consumer has migrated. Required checks must remain
blocking throughout the transition. The
[experimental browser target](rfc/README.md#rfc-0006-browser-extension-libraries)
has separate acceptance criteria for its C-to-Wasm build.

## Acceptance and compatibility

A standalone release must meet all four obligations.

1. The release bundle checks, builds, runs, tests, formats, analyzes, and serves
   LSP on a clean supported host.
2. Native seed plus sources and declared inputs reproduce subsequent compiler
   stages without a legacy bootstrap fallback.
3. Shipped artifacts, executable imports, process execution, and file accesses
   show no hidden compiler, assembler/linker, C runtime, CRT, or downloaded
   toolchain dependency. OS API dependencies remain declared.
4. Compiler and negative tests, runtime/GC stress, stdlib, and tools meet their
   behavioral and resource contracts independently of stage equality.

Use a VM or runner without the removed toolchains. Changing `PATH` alone
leaves those tools accessible by absolute path. Record the evidence for each
supported target separately. Port previously supported targets or explicitly
remove them from the release support set before legacy retirement.

Preserve supported syntax, dependent types, structural recursion and the
documented IO operations. Follow the [compatibility policy](stability.md)
for experimental capabilities. Retain them, limit them temporarily with
explicit diagnostics, or document their removal as a breaking change.
Changes to recursion, type computation, unsafe operations or effects require
separate semantic decisions.

## Research directions

Longer-horizon research includes checked generation, bounded synthesis,
hole-driven development, self-applicable metaprogramming, richer effect models,
and formal study of checking and compilation. Maintaining an independent OCaml
kernel is no longer a research or release requirement.

These topics have no release commitments. Record reproducible negative results
when they change the research direction.

## Major risks

- **Incomplete checking.** Root-only preflight or unchecked imported bodies
  cannot become authoritative merely by removing the independent checker.
- **Bootstrap closure.** A new primitive or syntax must be compilable by the
  preceding stage before it is required by the successor.
- **Runtime correctness.** Roots, closure capture, ABI boundaries, and resource
  cleanup need negative tests and sustained workloads, beyond toy executables.
- **Hidden dependencies.** Native binaries may still invoke or embed removed
  implementations. Inspect processes and artifacts from the actual release.
- **Performance and scope.** Direct code generation does not guarantee speed.
  Measure useful workloads and finish the Windows vertical slice before adding
  platforms or speculative backend frameworks.

See [CI](ci.md) for validation and performance reporting, and
[GitHub releases](https://github.com/eluvane/ouro/releases) for published versions.
