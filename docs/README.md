# Ouro documentation

Start with a source build or look up the syntax, tools, or compiler behavior
for a specific task.

## Getting started

- [Getting started](getting_started.md)
- [Tutorial](../samples/tutorial/README.md) and [example gallery](../samples/examples/README.md)
- [Practical programs](practical_programs.md)
- [Practical standard library](practical_stdlib.md)
- [Application walkthrough](practical_application_surface.md)
- [Scientific tools](../samples/scientific/README.md) and [bioinformatics](../samples/bioinformatics/README.md)

## Language

- [Syntax](syntax.md) and [ergonomic syntax](language/ergonomic_syntax.md)
- [Design goals](design.md) and [historical proposal](ouro.md)
- [Effects and IO](effects_design.md)
- [Stability](stability.md)
- [Standard-library API](api/README.md)

## Tooling and packages

- [Command reference](tooling.md)
- [Packages](pkg.md)
- [Build a library for your browser extension](tooling.md#browser-library-build) and [RFC 0006](rfc/README.md#rfc-0006-browser-extension-libraries)
- [VS Code](../editors/vscode/README.md)

## Quality

- [Quality tools and policy](quality.md)
- [Code optimization and efficiency standard](code_optimization.md)
- [Shed semantic lint](clippy_grade_firewall.md)
- [Collection and string composition diagnostics](clippy_collections_performance.md)
- [Analyzer implementation](../tools/analyze/README.md)

## Compiler and trust

- [Architecture](architecture.md) and [feature → test → command map](architecture.md#from-a-feature-to-its-tests)
- [Optimization contracts and dependencies](research/optimization_contracts.md)
- [Conversion during source checks](research/cold_conversion.md)
- [Systems contract support](architecture.md#systems-contract-support)
- [Canonical source pipeline](canonical_source.md)
- [Build and bootstrap](build.md)
- [Compiler checking](kernel_design.md)
- [Trusted computing base](tcb.md) and [browser runtime lifetimes](tcb.md#browser-runtime-lifetimes)
- [Core artifacts](kernel_core_artifact.md)

## Contributing and maintenance

- [Contributing](../CONTRIBUTING.md)
- [Contract-first development](contract_first.md), when the maintainer
  requires it for automated work
- [Parallel agent lanes](agent_parallel.md)
- [Continuous integration](ci.md) and [native repository gates](native_repo_gates.md)
- [Anvil generated tests](ouro_smith.md)
- [Releasing](releasing.md)
- [RFCs](rfc/README.md)
- [Roadmap](roadmap.md)
- [Security policy](../SECURITY.md)
