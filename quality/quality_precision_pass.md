# Quality precision validation on 2026-09-17

This historical report covers a Linux build with a provisional P1 compiler.
The [validation record](quality_precision_validation.json) identifies the
snapshot, commands and resource limits. The [rule audit](clippy_rule_audit.json)
records which heuristics were retired and why.

The snapshot replaced line, name, and size heuristics. It changed semantic
indexing and clone comparison and restricted result and repeated-work facts to
registered contracts.

P1 completed the native fact, fix, analyzer-style, protocol and selected
public CLI checks. Of 33 semantic source cases, 18 passed in the full run
and one passed on a focused rerun after correcting the missing-import
expectation. Resource limits blocked the other 14.

The P2 frontend failed during core emission. The public fixer build timed
out before it produced `ouro-fix-check`. Production Clippy and lint scans
also timed out. The whole-tree fix, format and analyzer checks and the
repository gate did not run.

Release readiness, clean production diagnostics, and whole-tree fix and format
convergence remained unverified. See the [CI profiles](../docs/ci.md#local-profiles),
[active rule contracts](../docs/clippy_grade_firewall.md#active-rules), and
[rewrite policy](../docs/quality.md#precision-and-safe-rewrites).
