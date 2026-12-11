# Semantic proof validation on 2026-09-18

This historical report covers a provisional P1 build on Linux x86-64.
The [validation record](semantic_proof_validation.json) identifies the
snapshot, commands and results. The [rule audit](semantic_proof_rule_audit.json)
records ownership and applicability.

The snapshot introduced typed proof kinds, bounded per-snapshot contract
summaries, and syntax repair certificates. The compiler determines program
acceptance. See the [semantic boundary](../docs/clippy_grade_firewall.md#semantic-boundary)
and [rewrite policy](../docs/quality.md#precision-and-safe-rewrites).

P1 passed 122 native checks covering proofs, contracts, resources, precision,
fixes and lifetimes. All 48 cases in the final source mutation matrix passed.
The full bootstrap exceeded its validation limit and P2 acceptance remained
incomplete.

The strict and release Clippy scans and the production `lint --deny` run
timed out. The provisional analyzer exited with status 1. Two fix runs and
two format runs each requested 450 production files in a staged tree.
All four exhausted memory and exited with status 1. Fix also reported a
missing `ouro-fix-check` worker. No staged files changed or were promoted.

The parser lifetime probe measured approximately 44.1 MB of retained runtime
heap after a checked-read chain. Peak process memory cannot be inferred
from this value. Some experiments shared a 4 GiB memory limit and overlapped,
so the record cannot attribute each termination to one worker. The release
seal, production convergence and repository gates remained unverified.
See the [current CI profiles](../docs/ci.md#local-profiles).
