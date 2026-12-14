# Quality precision validation on 2026-09-17

The [Linux validation record](quality_precision_validation.json) covers a
provisional P1 compiler. It identifies the source snapshot, commands and
resource limits. The [rule audit](clippy_rule_audit.json) explains why the
snapshot retired line, name and size heuristics. It also changed semantic
indexing and clone comparison and restricted result and repeated-work facts
to registered contracts.

## Semantic source cases

| Outcome | Cases out of 33 |
| --- | ---: |
| Passed in the full run | 18 |
| Passed after correcting the missing-import expectation and rerunning that case | 1 |
| Blocked by resource limits | 14 |

P1 also completed the native fact, fix, analyzer-style, protocol and selected
public CLI checks.

## Incomplete validation

P2 failed during frontend Core emission. The public fixer build timed out
before producing `ouro-fix-check`. Production Clippy and lint scans timed
out. The whole-tree fix, format and analyzer checks and the repository
gate did not run.

Release readiness, clean production diagnostics, and whole-tree fix and format
convergence remained unverified. See the [CI profiles](../docs/ci.md#local-profiles),
[active rule contracts](../docs/clippy_grade_firewall.md#active-rules), and
[rewrite policy](../docs/quality.md#precision-and-safe-rewrites).
