# Ouro documentation

[Build the compiler and evaluate an expression](getting_started.md) to
try Ouro from a source checkout. If you already have the toolchain, look
up a [language form](syntax.md), a [command](tooling.md) or a
[standard-library function](api/README.md). For compiler changes, trace
the [pipeline](architecture.md#main-layers) to the
[tests for each feature](architecture.md#from-a-feature-to-its-tests).

## Getting started

- [Addition and structural recursion](../README.md#quick-start)
- [Tutorial](../samples/tutorial/README.md), [example gallery](../samples/examples/README.md) and [IO demos](../samples/demo/README.md)
- [Practical programs](practical_programs.md) and [application walkthrough](practical_programs.md#build-and-use-the-sample-data-cli)
- [Standard library guide](practical_stdlib.md) and [generated signatures by module](api/README.md)
- [Scientific tools](../samples/scientific/README.md) and [bioinformatics](../samples/bioinformatics/README.md)

## Language

- [Surface syntax](syntax.md) and [desugaring rules](language/ergonomic_syntax.md)
- [Expression macros](syntax.md#expression-macros), [declaration reflection](syntax.md#declaration-reflection),
  [derived operations](syntax.md#deriving-operations) and [compile-time expressions](syntax.md#compile-time-expressions-and-assertions)
- [Checked buffer ranges](architecture.md#checked-buffer-ranges) and [Win64 structure layout](architecture.md#win64-structure-layout)
- [Dependent functions](syntax.md#definitions-and-dependent-functions),
  [pattern matching](syntax.md#inductive-data-and-pattern-matching) and
  [structural recursion](syntax.md#structural-recursion)
- [Effects and IO](effects_design.md)
- [Compatibility and migration](stability.md)
- [Design goals](design.md) and [historical proposal](ouro.md)

## Tooling and packages

- [Command reference](tooling.md), [packages](pkg.md) and [user tests](tooling.md#user-tests)
- [Native programs](tooling.md#native-program-compile) and [standalone Windows tools](tooling.md#standalone-native-tools)
- [Browser libraries](tooling.md#browser-library-build),
  [extension packaging](tooling.md#package-a-browser-extension) and
  [proposed RFC 0006](rfc/README.md#rfc-0006-browser-extension-libraries)
- [Language server](tooling.md#language-server) and [VS Code](../editors/vscode/README.md)

## Quality

- [Quality tools and policy](quality.md), [diagnostic registry](quality.md#diagnostic-registry) and [structural checks](quality.md#repository-structural-gate)
- [Shed semantic lint](clippy_grade_firewall.md)
- [Collection and string composition diagnostics](clippy_grade_firewall.md#collection-and-string-composition-diagnostics)
- [Analyzer implementation](../tools/analyze/README.md)

## Compiler and trust

- [Architecture](architecture.md) and [native toolchain contract](design.md#native-toolchain-contract)
- [Canonical source pipeline](canonical_source.md) and [compiler checking](kernel_design.md)
- [Build and bootstrap](build.md), [stage0 inputs](../compiler/stage0/README.md) and [stage comparison](build.md#generated-artifacts-and-stage-loop)
- [Systems contract support](architecture.md#systems-contract-support)
- [Trusted computing base](tcb.md) and [browser runtime lifetimes](tcb.md#browser-runtime-lifetimes)
- [Checked snapshots and archived Core artifacts](kernel_core_artifact.md)

## Performance and research

- [Checked language experiments, implementation map and tests](research/optimization_contracts.md#checked-language-experiments)
- [Optimization guidelines](code_optimization.md), [benchmarks](build.md#benchmarks) and [CI timing reports](ci.md#performance-evidence)
- [Optimization contracts and dependencies](research/optimization_contracts.md)
- [Conversion during source checks](research/cold_conversion.md)
- [Sharing work across compiler and editor requests](research/toolchain_performance_architecture.md)

## Contributing and maintenance

- [Contributing](../CONTRIBUTING.md), [review roles](../.github/workflow-owners.md) and [focused checks by change](ci.md#validation-matrix)
- [Contract-first development](contract_first.md), when the maintainer
  requires it for automated work
- [Parallel agent lanes](agent_parallel.md)
- [Continuous integration](ci.md) and [native repository gates](native_repo_gates.md)
- [Anvil generated tests](ouro_smith.md)
- [Releasing](releasing.md)
- [RFCs](rfc/README.md)
- [Roadmap](roadmap.md)
- [Security policy](../SECURITY.md)
