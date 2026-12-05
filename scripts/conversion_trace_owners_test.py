#!/usr/bin/env python3
"""Exercise owner binding against saved trace and native log fixtures."""

from contextlib import redirect_stderr
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import conversion_phase_profile as phase
import conversion_trace as trace
from conversion_capture_test import coverage_stats
import conversion_trace_owners as owners
from repo_support import hash_json, read_json_object, sha256_bytes, write_json_atomic

ROOT = "samples/main.ouro"


def trace_rows(captured):
    rows = [[trace.TRACE_KIND, 1, ROOT.encode().hex()]]

    def node(tag, size, payload):
        index = len(rows)
        rows.append(["node", index, tag, size, payload])
        return index

    if not captured:
        return [*rows, ["complete", 0, 0]]

    zero = node(0, 0, [])
    fuel = node(trace.NAT, 64, None)
    environment = node(0, 2, [zero, zero])
    operand = node(1, 1, [zero])
    equal = node(0, 1, [zero])
    query_rows = []
    for index, owner in enumerate(captured, 1):
        owner_ref = None
        if owner is not None:
            ordinal, mode, kind, name_id = owner
            mode_ref = node(trace.MODES.index(mode), 0, [])
            name_ref = node(trace.NAT, name_id, None)
            if kind == "FInd":
                name_ref = node(0, 5, [name_ref, zero, zero, zero, zero])
            tag = next(index for index, (variant, _) in enumerate(trace.ITEMS) if variant == kind)
            arity = trace.ITEMS[tag][1]
            item_ref = node(tag, arity, [name_ref, *([zero] * (arity - 1))])
            owner_ref = [ordinal, mode_ref, item_ref]
        query_rows.append(["query", index, owner_ref, fuel, environment, operand, operand, equal])
    return [*rows, *query_rows, ["complete", len(rows) - 1, len(query_rows)]]


def declaration(ordinal, name_id, name, *, mode="source", result="ok"):
    return (f"n1-host: declaration-start ordinal={ordinal} mode={mode} name_id={name_id} name={name} fuel=64\n"
            f"n1-host: declaration-end ordinal={ordinal} result={result} elapsed_s=0.{100-ordinal:06d} "
            f"allocated_bytes={100-ordinal}\n").encode()


class OwnerBindingTests(unittest.TestCase):
    def setUp(self):
        workspace = TemporaryDirectory(prefix="ouro-conversion-owner-test-")
        self.addCleanup(workspace.cleanup)
        self.work = Path(workspace.name).resolve()
        self.capture = self.work / "capture" / "report.json"
        self.profile = self.work / "phase" / "report.json"
        self.capture.parent.mkdir()
        self.profile.parent.mkdir()

    def save_case(self, captured, profiled, *, imports=(), code=0, declarations=None,
                  selection=trace.DEFAULT_SELECTION, queries=None):
        names = [*imports, ROOT]
        files = [{"path": name, "bytes": len(name), "sha256": sha256_bytes(name.encode())} for name in names]
        closure = {"sha256": hash_json(files), "files": files}
        build = {
            "entry": trace.ENTRY, "capture_coverage": trace.COVERAGE_KIND,
            "receipt_sha256": "1" * 64, "inputs_sha256": "2" * 64, "compiler_sha256": "3" * 64,
            "cc_sha256": "4" * 64, "emitted_sha256": "5" * 64,
            "binaries": {
                "baseline": {"path": "tools/baseline", "generated_sha256": "5" * 64, "sha256": "6" * 64},
                "instrumented": {"path": "tools/instrumented", "generated_sha256": "7" * 64, "sha256": "8" * 64},
            },
        }
        stderr = f"conversion trace: {ROOT}: compiler rejected code=41 detail=7\n".encode() if code else b""
        result = {"returncode": code, "status": "failed" if code else "ok", "output_truncated": False,
                  "stdout": b"" if code else b"CHECK_OK\n", "stderr": stderr}
        path = self.capture.parent / "trace.jsonl"
        path.write_bytes("".join(json.dumps(row) + "\n" for row in trace_rows(captured)).encode())
        summary = trace.analyze_trace(path, expected_root=ROOT)
        count = len(profiled) if declarations is None else declarations
        summary["declaration_coverage"]["total_invocations"] = count
        population = coverage_stats([0] * (len(captured) if queries is None else queries),
                                    [0] * len(captured), selection, declarations=count)
        write_json_atomic(self.capture.parent / trace.COVERAGE_FILE, population)
        write_json_atomic(self.capture, {
            "kind": trace.REPORT_KIND, "status": "complete", "root": ROOT, "checker_exit": code,
            "build": build, "source_closure": closure, "trace": {"path": path.name, **summary},
            "limits": dict(zip(("query_start", "query_stride", "query_limit"), selection, strict=True)),
            "population": population,
            "runs": {mode: trace.record_run(self.capture.parent, mode, result) for mode in ("baseline", "instrumented")},
        })

        counters = b"".join(f"n1-host: check-profile phase={name} calls=0{items} "
                            "elapsed_s=0.000000 allocated_bytes=0\n".encode("ascii")
                            for name, items in zip(phase.CHECK_SCOPES, ("", " items=0", ""), strict=True))
        measured_stderr = b"".join(profiled) + counters + stderr
        record = trace.record_run(self.profile.parent, "check-profile", {**result, "stderr": measured_stderr})
        _, native = phase.native_check_profile(measured_stderr)
        record.update(argv=["tools/instrumented", ROOT], environment={phase.CHECK_PROFILE_ENV: "1"},
                      memory_enforced=True, descendants_enforced=True)
        write_json_atomic(self.profile, {
            "kind": phase.REPORT_KIND, "status": "complete", "root": ROOT, "build": build,
            "limits": {"capture_bytes_per_run": 4096}, "source_closure": closure,
            "checker": {"returncode": code, "verdict": "rejected" if code else "accepted"},
            "runs": {"check-profile": record}, "native_check_profile": native,
        })

    def test_binds_sampled_owner_outside_top_ten(self):
        self.save_case([(12, "CheckSourceCore", "FDef", 17), None],
                       [declaration(index, index + 5, f"owner{index}") for index in range(1, 13)],
                       selection=(2, 2, 2), queries=5)
        report = owners.bind(self.capture, self.profile)
        self.assertEqual(report["queries"], {"population": 5, "recorded": 2,
                                             "selection": {"start": 2, "stride": 2, "limit": 2}})
        self.assertEqual(report["unowned"]["query_count"], 1)
        self.assertEqual(report["declaration_coverage"]["total_invocations"], 12)
        owner, = report["declarations"]
        self.assertEqual((owner["ordinal"], owner["name_id"], owner["name"], owner["source_unit"]),
                         (12, 17, "owner12", ROOT))
        self.assertEqual(owner["source_unit_evidence"], "single-source-closure")
        self.assertEqual(owner["check"]["allocated_bytes"], 88)

    def test_import_origins_are_unknown_for_duplicate_and_generated_names(self):
        self.save_case([(1, "CheckSourceCore", "FInd", 4), (2, "CheckSourceCore", "FRepresentation", 4),
                        (3, "CheckSourceCore", "FDef", 8)],
                       [declaration(1, 4, "same"), declaration(2, 4, "same"),
                        declaration(3, 8, "_ouro_m_0_same", result="refused")],
                       imports=("samples/same.ouro", "samples/_ouro_m_0_same.ouro"), code=1)
        report = owners.bind(self.capture, self.profile)
        self.assertEqual([(row["declaration_kind"], row["name"], row["source_unit"], row["check"]["result"])
                          for row in report["declarations"]],
                         [("FInd", "same", None, "ok"), ("FRepresentation", "same", None, "ok"),
                          ("FDef", "_ouro_m_0_same", None, "refused")])

    def test_exact_mode_and_unavailable_spelling(self):
        self.save_case([(1, "CheckExactCore", "FAxiom", 5)], [declaration(1, 5, "<unknown>", mode="exact")])
        owner, = owners.bind(self.capture, self.profile)["declarations"]
        self.assertIsNone(owner["name"])
        self.assertIsNone(owner["source_unit"])

    def test_early_refusal_with_empty_population(self):
        self.save_case([], [], code=1)
        report = owners.bind(self.capture, self.profile)
        self.assertEqual(report["checker"], {"verdict": "rejected", "returncode": 1})
        self.assertEqual(report["declaration_coverage"]["total_invocations"], 0)
        self.assertEqual(report["queries"]["recorded"], 0)
        self.assertEqual(report["declarations"], [])

    def test_rejects_mismatched_declaration_identity_and_population(self):
        captured = [(1, "CheckSourceCore", "FDef", 7)]
        for profiled in ([declaration(1, 8, "same")], [declaration(1, 7, "same", mode="exact")]):
            with self.subTest(profiled=profiled):
                self.save_case(captured, profiled)
                with self.assertRaisesRegex(ValueError, "owner differs.*ordinal 1"):
                    owners.bind(self.capture, self.profile)
        self.save_case(captured, [declaration(1, 7, "same")], declarations=2)
        with self.assertRaisesRegex(ValueError, "declaration count differs"):
            owners.bind(self.capture, self.profile)

    def test_rejects_capture_summary_different_from_raw_owner(self):
        self.save_case([(1, "CheckSourceCore", "FDef", 7)], [declaration(1, 7, "example")])
        capture = read_json_object(self.capture)
        capture["trace"]["declarations"][0]["name_id"] = 8
        write_json_atomic(self.capture, capture)
        with self.assertRaisesRegex(ValueError, "capture report differs from the trace"):
            owners.bind(self.capture, self.profile)

    def test_rejects_different_source_build_and_raw_logs(self):
        self.save_case([], [], code=1, imports=("samples/dep.ouro",))
        profile = read_json_object(self.profile)
        profile["source_closure"]["files"][0]["sha256"] = "0" * 64
        profile["source_closure"]["sha256"] = hash_json(profile["source_closure"]["files"])
        write_json_atomic(self.profile, profile)
        with self.assertRaisesRegex(ValueError, "source closure differs"):
            owners.bind(self.capture, self.profile)

        self.save_case([], [], code=1)
        profile = read_json_object(self.profile)
        profile["build"]["binaries"]["instrumented"]["sha256"] = "0" * 64
        write_json_atomic(self.profile, profile)
        with self.assertRaisesRegex(ValueError, "checker build differs"):
            owners.bind(self.capture, self.profile)

        self.save_case([], [], code=1)
        path = self.profile.parent / "check-profile.stderr"
        path.write_bytes(path.read_bytes().replace(b"calls=0", b"calls=1"))
        with self.assertRaisesRegex(ValueError, "log differs from the phase report"):
            owners.bind(self.capture, self.profile)

    def test_cli_writes_new_report_only(self):
        self.save_case([], [], code=1)
        out = self.work / "owners.json"
        argv = ["--capture", str(self.capture), "--phase", str(self.profile), "--out", str(out)]
        self.assertEqual(owners.main(argv), 0)
        saved = out.read_bytes()
        self.assertEqual(read_json_object(out)["status"], "verified")
        with redirect_stderr(StringIO()):
            self.assertEqual(owners.main(argv), 1)
        self.assertEqual(out.read_bytes(), saved)


if __name__ == "__main__":
    unittest.main()
