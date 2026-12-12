# Ouro documentation

Follow [Getting started](getting_started.md) to build the compiler and
evaluate the [addition example](../README.md#quick-start). For a guide to
the implementation, start with the [compiler pipeline](architecture.md#main-layers).

## Getting started

- [Tutorial](../samples/tutorial/README.md), [example gallery](../samples/examples/README.md) and [IO demos](../samples/demo/README.md)
- [Practical programs](practical_programs.md) and [application walkthrough](practical_application_surface.md)
- [Standard library guide](practical_stdlib.md) and [generated signatures by module](api/README.md)
- [Scientific tools](../samples/scientific/README.md) and [bioinformatics](../samples/bioinformatics/README.md)

## Language

- [Surface syntax](syntax.md) and [desugaring rules](language/ergonomic_syntax.md)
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
- [Collection and string composition diagnostics](clippy_collections_performance.md)
- [Analyzer implementation](../tools/analyze/README.md)

## Compiler and trust

- [Architecture](architecture.md) and [tests by feature](architecture.md#from-a-feature-to-its-tests)
- [Canonical source pipeline](canonical_source.md) and [compiler checking](kernel_design.md)
- [Build and bootstrap](build.md), [stage0 inputs](../compiler/stage0/README.md) and [stage comparison](build.md#generated-artifacts-and-stage-loop)
- [Systems contract support](architecture.md#systems-contract-support)
- [Trusted computing base](tcb.md) and [browser runtime lifetimes](tcb.md#browser-runtime-lifetimes)
- [Checked snapshots and archived Core artifacts](kernel_core_artifact.md)

## Performance and research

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
