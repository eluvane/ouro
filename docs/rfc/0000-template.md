# RFC NNNN: Title

Replace `NNNN` and `Title` with the next available [RFC number](README.md#index)
and a short decision title. Fill in the authors and creation date. Identify
related RFCs when one decision replaces another. Remove these instructions
before submitting.

- Status: proposed
- Authors: [names]
- Created: [YYYY-MM-DD]
- Supersedes: [RFC number or none]
- Superseded by: [RFC number or none]

## Summary

State the decision under review and who it affects. Distinguish the
[RFC status](README.md#process) from the behavior available in the toolchain.

## Motivation

Describe the user or implementation problem. Include concrete examples and
explain why the current behavior is insufficient.

## Proposal

Specify the new behavior, interfaces, syntax, or architecture precisely enough
to review and test.

## Compatibility and migration

Identify affected source, artifacts, commands, packages, and trusted
components. For a [breaking change](../stability.md#what-counts-as-breaking),
show how users and repository code migrate.

## Trust and security

State whether the kernel, trusted computing base, runtime assumptions,
generated artifacts, package verification, or workflow permissions change.

## Alternatives

Record credible alternatives and why they were not selected.

## Validation

Link the [checks](../ci.md#validation-matrix) and fixtures for each affected
contract. State which inputs must succeed and which must fail. Record observed
results and remaining gaps separately from the acceptance criteria.

## Documentation

Link the [canonical pages](../README.md) that need updates and identify
the behavior each page should document.

## Unresolved questions

Keep open decisions explicit. Remove this section when no questions remain.
