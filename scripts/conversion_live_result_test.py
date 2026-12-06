#!/usr/bin/env python3
"""Check returned conversion values from the experimental hybrid engine."""
from __future__ import annotations

import argparse
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from conversion_differential_test import SORT_ONE, SORT_ZERO, query_records
from conversion_trace import TRACE_KIND
from conversion_trace_e2e import CANDIDATE, ENGINE_ENV, FNV_OFFSET, OUTCOMES, STATS_ENV, engine_stats
import conversion_trace_replay as replay
from conversion_trace_selftest import jsonl
from ourosmith.limits import clean_env
from redundant_work_support import run_bounded


TRACE_ENV = "OURO_CONVERSION_TRACE"
OPEN_LOCAL = ("CRel", 0)
OPEN_ETA = ("CLam", SORT_ZERO, ("CApp", ("CRel", 1), OPEN_LOCAL))
OPEN_BETA = ("CApp", ("CLam", SORT_ZERO, ("CRel", 2)), SORT_ZERO)
UNRESOLVED_LITERAL = ("CStrLit", 1, 2)
CASES = (
    (1, SORT_ZERO, SORT_ZERO, "equal", None, "equal"),
    (1, SORT_ZERO, SORT_ONE, "unequal", None, "unequal"),
    (64, UNRESOLVED_LITERAL, UNRESOLVED_LITERAL, "malformed", "NormalizeUnresolvedLiteral", "unsupported"),
    (1, ("CRel", 1), OPEN_BETA, "exhausted", None, "exhausted"),
    (64, OPEN_LOCAL, OPEN_ETA, "equal", None, "unsupported"),
)


def fixture_records() -> list[list]:
    rows = [[TRACE_KIND, 1, None]]
    node_count = 0
    for ordinal, (fuel, left, right, outcome, fault, _) in enumerate(CASES, 1):
        _, *nodes, query, _ = query_records(fuel, left, right, outcome, fault)
        for _, ref, tag, size, payload in nodes:
            fields = [node_count + child for child in payload] if tag >= 0 else payload
            rows.append(["node", node_count + ref, tag, size, fields])
        rows.append(["query", ordinal, None, *(node_count + ref for ref in query[3:])])
        node_count += len(nodes)
    rows.append(["complete", node_count, len(CASES)])
    return rows


class ConversionLiveResultTests(unittest.TestCase):
    executable: Path

    def setUp(self) -> None:
        directory = TemporaryDirectory(prefix="ouro-conversion-live-")
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        source = self.directory / "synthetic.jsonl"
        self.binary = self.directory / "input.bin"
        self.stats_path = self.directory / "hybrid.stats.json"
        self.hybrid_env = {ENGINE_ENV: "hybrid", STATS_ENV: str(self.stats_path)}
        source.write_bytes(jsonl(fixture_records()))
        self.fixture = replay.encode_trace(source, self.binary)

    def run_replay(self, mode: str, env: dict[str, str] | None = None) -> dict:
        result = run_bounded([str(self.executable), mode, str(self.binary)], cwd=self.directory,
                             timeout_seconds=10, memory_mib=512, max_output_bytes=4096,
                             env={**clean_env(), **(env or {})})
        self.assertTrue(result["memory_enforced"] and result["descendants_enforced"], result)
        return result

    def success_output(self, result: dict) -> str:
        self.assertEqual((result["status"], result["returncode"]), ("ok", 0), result["stderr"])
        self.assertEqual(result["stderr"], "")
        return result["stdout"]

    def check_replay_error(self, result: dict, code: int, message: str) -> None:
        self.assertEqual((result["status"], result["returncode"]), ("failed", code), result["stderr"])
        self.assertEqual(result["stdout"], "")
        self.assertIn(message, result["stderr"])

    def test_returned_values_match_canonical_results(self) -> None:
        canonical = self.success_output(self.run_replay("verify"))
        _, counts = replay.verification(canonical, self.fixture)
        verified_rows = replay.QUERY_LINE.findall(canonical)
        self.assertEqual(tuple(int(candidate) for _, _, candidate in verified_rows),
                         tuple(CANDIDATE.index(candidate) for *_, candidate in CASES))
        oracle_codes = tuple(int(outcome) for _, outcome, _ in verified_rows)

        output = self.success_output(self.run_replay("hybrid-result", self.hybrid_env))
        expected = [f"H {ordinal} {outcome}\n" for ordinal, outcome in enumerate(oracle_codes, 1)]
        expected.append(f"HYBRID_DONE {self.fixture.nodes} {self.fixture.queries}\n")
        self.assertEqual(output, "".join(expected))

        stats = engine_stats(self.stats_path, "hybrid", clocked=False)
        self.assertEqual(stats["queries"], self.fixture.queries)
        self.assertEqual(stats["reference_calls"], 3)
        self.assertEqual(stats["candidate"], dict(zip(CANDIDATE, counts)))
        self.assertEqual(stats["outcomes"], {name: oracle_codes.count(index) for index, name in enumerate(OUTCOMES)})
        digest = int(FNV_OFFSET, 16)
        for outcome in oracle_codes:
            digest = ((digest ^ outcome) * 0x100000001B3) & ((1 << 64) - 1)
        self.assertEqual(stats["digest"], f"{digest:016x}")

    def test_canonical_modes_reject_observation(self) -> None:
        options = {ENGINE_ENV: "hybrid", TRACE_ENV: str(self.directory / "trace.jsonl")}
        for mode in ("verify", "reference", "candidate"):
            for name, value in options.items():
                with self.subTest(mode=mode, variable=name):
                    result = self.run_replay(mode, {name: value})
                    self.check_replay_error(result, 1, "replay needs the canonical reference worker")

    def test_live_mode_checks_environment_and_exclusive_stats(self) -> None:
        required = "hybrid-result replay requires OURO_CONVERSION_ENGINE=hybrid and OURO_CONVERSION_STATS"
        for env, message in (
            ({STATS_ENV: str(self.stats_path)}, required),
            ({**self.hybrid_env, ENGINE_ENV: "verify"}, required),
            ({ENGINE_ENV: "hybrid"}, required),
            ({**self.hybrid_env, TRACE_ENV: str(self.directory / "trace.jsonl")},
             "hybrid-result replay requires conversion tracing disabled"),
        ):
            with self.subTest(env=env):
                self.check_replay_error(self.run_replay("hybrid-result", env), 1, message)
        self.assertFalse(self.stats_path.exists())
        original = b"existing statistics\n"
        self.stats_path.write_bytes(original)
        self.check_replay_error(self.run_replay("hybrid-result", self.hybrid_env), 125,
                                "could not create statistics file exclusively")
        self.assertEqual(self.stats_path.read_bytes(), original)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--replay", type=Path, required=True, help="built conversion replay executable")
    options = parser.parse_args()
    executable = options.replay.resolve()
    if not executable.is_file() or executable.suffix.lower() in {".bat", ".cmd"}:
        parser.error("--replay must be an executable file")
    ConversionLiveResultTests.executable = executable
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(ConversionLiveResultTests)
    return 0 if unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
