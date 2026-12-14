# Semantic proof validation on 2026-09-18

The [Linux x86-64 validation record](semantic_proof_validation.json)
covers a provisional P1 build with typed proof kinds, bounded per-snapshot
contract summaries and syntax repair certificates. The [rule audit](semantic_proof_rule_audit.json)
records ownership and applicability. Compiler checking still determines
program acceptance. See the [semantic boundary](../docs/clippy_grade_firewall.md#semantic-boundary)
and [rewrite policy](../docs/quality.md#precision-and-safe-rewrites).

## Results by check

| Check | Observed result |
| --- | --- |
| Native proof, contract, resource, precision, fix and lifetime checks | 122 passed on P1 |
| Final source mutation matrix | All 48 cases passed |
| Full bootstrap | Exceeded the validation limit. P2 acceptance remained incomplete. |
| Strict and release Clippy scans and production `lint --deny` | Timed out |
| Provisional analyzer | Exited with status 1 |
| Two fix and two format runs on 450 staged production files each | All four exhausted memory and exited with status 1 |

Fix also reported a missing `ouro-fix-check` worker. No staged files changed
or were promoted.

## Measurement limits

The parser lifetime probe measured approximately 44.1 MB of retained runtime
heap after a checked-read chain. Peak process memory cannot be inferred
from this value. Some experiments shared a 4 GiB memory limit and overlapped,
so the record cannot attribute each termination to one worker. The release
seal, production convergence and repository gates remained unverified.
See the [current CI profiles](../docs/ci.md#local-profiles).
