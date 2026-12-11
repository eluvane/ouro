# RFC 0001: Strict project syntax and quality policy

- Status: accepted
- Authors: Ouro maintainers
- Created: 2026-08-17

## Summary

This decision applies a restricted syntax and quality profile to
project-owned Ouro source. The profile favors forms the compiler and tools
can check consistently. Stable diagnostics and fixtures identify what the
profile rejects and where it permits migration debt.

## Motivation

Keeping old and new spellings indefinitely increases formatter, analyzer,
documentation, and maintenance cost. Immediate parser removal is also risky
when the bootstrap compiler and project source must migrate together.

A repository profile can block new uses of a discouraged form while the
parser still accepts it during migration.

## Decision

The [diagnostic registry](../../quality/diagnostics.json) records each
diagnostic, its replacement, profile levels, and fixture coverage. The
[strict firewall](../../tools/strict/main.ouro) checks the registry,
suppression rules, and debt manifest. The
[Python launcher](../../scripts/strict_quality_firewall.py) delegates
ordinary profile checks to that tool.

The decision established these [project style](../quality.md#project-style)
preferences.

- Use records and projections in place of repeated manual accessors.
- Use typed list literals for literal-shaped constructor chains.
- Use `do let!` in place of retired bind notation.
- Use pipes where they clarify data flow into the final argument.
- Limit names in scope with local opens and explicit aliases.
- Use structured diagnostics in place of ad hoc panic text.
- Document public APIs and keep modules focused.

A rule may block source only when its replacement is implemented, documented,
and covered by fixtures. Broader or uncertain rules remain warnings.

## Compatibility

External experiments can use the `baseline` profile. See
[levels and profiles](../quality.md#levels-and-profiles) for the scope of
`project`, `strict`, `compiler`, and `release`.

The [migration debt manifest](../../quality/strict_debt_manifest.json)
caps existing findings. The gate rejects debt growth and requires a lower
cap when debt shrinks. The [structural gate](../quality.md#repository-structural-gate)
has no debt allowance. Removing a form from the parser requires a separate
compatibility decision.

## Trust

The quality firewall is outside the logical trusted computing base. It may
reject repository source as policy, but it cannot accept a core declaration or
change kernel semantics.

## Validation and documentation

The [fixture manifest](../../quality/fixtures/manifest.json) pairs accepted
and rejected cases with stable codes. Accepted cases must stay clean and
rejected cases must produce the expected code. See the [analyzer and lint
suites](../ci.md#validation-matrix) and [surface syntax](../syntax.md) for
the separate checks on policy and language behavior.
