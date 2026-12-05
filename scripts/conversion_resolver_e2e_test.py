#!/usr/bin/env python3

import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import sys
import sysconfig
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import conversion_resolver_e2e as e2e
from conversion_product_pair import ABI_TOOL_KIND, BACKEND_ROOT, FRONTEND_TUS, bootstrap, RECEIPT as PRODUCT_RECEIPT
from repo_support import hash_json, sha256_bytes, write_json_atomic

CHECKED = b"ouro.checked-program.v1\n1 0 \n"
GENERATED = b'#include "ouro_rt.h"\nouro_v *ouro_export_value(int i){switch(i){}return 0;}\n'
REFUSAL = (b"lib/types.ouro: type mismatch\r\nCHECK_FAIL: front end rejected the input\r\n"
           b"ouro1: CErr tag=0 n=1\r\nouro1: CErr code=41 det=15\r\n")


class ResolverE2eTests(unittest.TestCase):
    def setUp(self):
        resources = ExitStack()
        self.addCleanup(resources.close)
        self.work = Path(resources.enter_context(TemporaryDirectory(prefix="ouro-resolver-e2e-test-"))).resolve()
        self.repo = self.work / "repo"
        self.root = "src/main.ouro"
        self.sources = {
            "lib/types.ouro": b"-- Dependency with CRLF\r\n",
            self.root: b'import r#"../lib\\types.ouro"#;\r\n-- Root with CRLF\r\n',
        }
        for name, data in self.sources.items():
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        (self.repo / "unused.ouro").write_bytes(b"-- Outside the import closure\n")
        self.options = argparse.Namespace(root=Path(self.root), source_dir=None, tools=self.work, out=self.work / "out", rounds=2,
                                          product_control=None, product_treatment=None,
                                          product_control_source=None, product_treatment_source=None,
                                          expect="accept", fuel=16000, timeout=3, memory_mib=96, artifact_mib=2,
                                          emit_c=False)
        self.images = {}
        inputs = {"compiler": "local stock producer"}
        binaries = {}
        for mode in e2e.MODES:
            image = self.work / (f"resolver-{mode}" + (".exe" if os.name == "nt" else ""))
            image.write_bytes(mode.encode())
            self.images[mode] = image
            binaries[mode] = {"path": image.name, "sha256": sha256_bytes(mode.encode())}
        self.receipt = self.work / e2e.RECEIPT
        write_json_atomic(self.receipt, {"kind": "ouro.conversion-resolver-build.v1", "status": "pass",
                                         "inputs": inputs, "inputs_sha256": hash_json(inputs), "binaries": binaries})
        self.calls = []
        self.events = []
        self.tick = 100
        self.refusal = None
        self.rewrite = None
        collect = e2e.trace.source_snapshot
        record = e2e.trace.record_run

        def count_collect(*args, **kwargs):
            self.events.append("collect")
            self.tick += 10
            return collect(*args, **kwargs)

        def count_save(*args, **kwargs):
            self.events.append("save")
            self.tick += 100
            return record(*args, **kwargs)

        resources.enter_context(patch.object(e2e.trace, "ROOT", self.repo))
        resources.enter_context(patch.object(e2e.trace, "source_snapshot", side_effect=count_collect))
        resources.enter_context(patch.object(e2e.trace, "record_run", side_effect=count_save))
        resources.enter_context(patch.object(e2e.trace, "run_bounded", side_effect=self.checker))
        resources.enter_context(patch.object(e2e, "measurement_host", return_value={"system": "test"}))
        resources.enter_context(patch.object(e2e, "perf_counter_ns", side_effect=self.clock))

    def clock(self):
        self.events.append("clock")
        return self.tick

    def checker(self, argv, cwd, **limits):
        self.events.append("check")
        mode = next(mode for mode, image in self.images.items() if str(image) == argv[0])
        self.tick += 20 if mode == "control" else 16
        self.assertTrue(cwd.is_relative_to(self.options.out))
        self.assertEqual({path.relative_to(cwd).as_posix(): path.read_bytes()
                          for path in cwd.rglob("*") if path.is_file()}, self.sources)
        self.assertEqual(argv[1:4], ["check", self.root, "16000"])
        units = [arg for path in self.sources for arg in ("--unit", path)]
        self.assertEqual(argv[-len(units):], units)
        flags = argv[4:-len(units)]
        self.assertEqual(limits, {"timeout_seconds": 3, "memory_mib": 96, "capture_bytes": True,
                                 "max_file_bytes": 2 * e2e.MIB,
                                 "max_output_bytes": (3 if flags == ["--emit-c"] else 2) * e2e.MIB})
        artifact = None
        if flags and flags[0] == "--emit-checked-program":
            artifact = Path(flags[1])
            self.assertEqual(flags, ["--emit-checked-program", str(self.options.out / f"{mode}.checked-program")])
            if self.refusal is None:
                artifact.write_bytes(CHECKED)
        elif flags:
            self.assertEqual(flags, ["--emit-c"])
        self.calls.append((mode, flags[0] if flags else None))
        result = {"status": "ok", "returncode": 0, "stdout": b"CHECK_OK\n", "stderr": b"",
                  "output_truncated": False, "memory_enforced": True, "descendants_enforced": True,
                  "file_size_enforced": os.name == "posix"}
        if self.refusal is not None:
            result.update(status="failed", returncode=1, stdout=b"", stderr=self.refusal)
        elif flags == ["--emit-c"]:
            result.update(stdout=GENERATED, stderr=b"CHECK_OK\n")
        if self.rewrite is not None:
            self.rewrite(mode, flags, artifact, result)
        return result

    def report(self):
        self.assertFalse(any(self.options.out.glob(".source-*")))
        return json.loads((self.options.out / "report.json").read_bytes())

    def product_images(self, *, treatment_opt="-O1", external_outputs=False, overlap_outputs=False):
        cc = self.work / "gcc"
        cc.write_bytes(b"matched C compiler")
        cc_sha = sha256_bytes(cc.read_bytes())
        roots = [source for _, _, source, _ in FRONTEND_TUS] + [BACKEND_ROOT]
        graph = {name: [name] for name in (*roots, *bootstrap.ACCEPTANCE_ROOTS)}
        phase_sources = {"c0": "historical/c0", "bridge": "historical/bridge", "p1": "o", "p2": "o"}

        def artifact(directory, name, data):
            path = directory / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            return sha256_bytes(data)

        for mode in e2e.MODES:
            checkout = self.work / mode / "source"
            output = self.work / mode / "win-cold-1" if external_outputs else Path("_build/product")
            if overlap_outputs and mode == "control":
                output = self.work / "treatment" / "source" / "control-output"
            c_dir, build_dir = str(output / "c"), str(output / "build")
            work = checkout / build_dir / "bootstrap" / "trial"
            compiler_inputs = {name: b"-- current Ouro source\n" for name in graph}
            compiler_inputs["Ouro.seal"] = b"seal 1\n"
            compiler_inputs[BACKEND_ROOT] += mode.encode()
            sources = {name: artifact(checkout, name, data) for name, data in compiler_inputs.items()}
            frozen = {f"o/{name}": artifact(work, f"o/{name}", data) for name, data in compiler_inputs.items()}
            pins = {name: artifact(checkout, name, b"pinned stage0 C") for name in bootstrap.bootstrap_inputs.STAGE0}
            for name in pins:
                path = f"historical/c0/{name}"
                frozen[path] = artifact(work, path, b"pinned stage0 C")
            selected = {"kind": bootstrap.KIND, "roots": roots, "unit_graph": graph, "sources": sources,
                        "source_form": "original", "stage0": pins,
                        "archive_sha256": artifact(checkout, bootstrap.bootstrap_inputs.ARCHIVE, b"archive"),
                        "manifest_sha256": artifact(checkout, bootstrap.bootstrap_inputs.MANIFEST, b"manifest"),
                        "platform": sys.platform, "machine": sysconfig.get_platform(), "cc": "gcc",
                        "cc_executable": str(cc), "cc_id": json.dumps({"cc": "gcc", "path": str(cc), "version": ["test GCC"]}),
                        "cc_sha256": cc_sha, "cflags": [treatment_opt if mode == "treatment" else "-O1"],
                        "link_flags": [], "environment": {}}
            key = hash_json(selected)
            snapshot = {"kind": bootstrap.KIND + ".inputs", "key": key, "selected": selected, "inputs": frozen,
                        "roots": phase_sources, "config": {"build_dir": build_dir, "c_build_dir": c_dir}}
            write_json_atomic(work / "inputs.json", snapshot)
            report = {"kind": bootstrap.KIND, "key": key, "pass": True, "changed_inputs": [], "phases": [],
                      "inputs_sha256": sha256_bytes((work / "inputs.json").read_bytes())}
            comparison = {}
            previous = None
            for phase, source_root in phase_sources.items():
                binary = f"out/{phase}/" + ("c/" if phase == "c0" else "") + "ouro1"
                image_data = f"{mode} {phase}".encode() + b"\x00" * 4097
                row = {"phase": phase, "pass": True, "source_root": source_root, "binary": binary,
                       "binary_sha256": artifact(work, binary, image_data), "commands": []}
                if previous is not None:
                    row.update(producer=str(work / previous["binary"]), producer_sha256=previous["binary_sha256"])
                if phase != "c0":
                    for name, field in (("driver_u.c", "frontend_sha256"), ("backend_u.c", "backend_sha256")):
                        data = name.encode() + (mode.encode() if phase != "bridge" else b"")
                        row[field] = artifact(work, f"out/{phase}/{name}", data)
                        if phase in ("p1", "p2"):
                            comparison.setdefault(name, {})[f"{phase}_sha256"] = row[field]
                    row["all_current_roots_strictly_checked_before_use"] = True
                report["phases"].append(row)
                previous = row
            p1, p2 = report["phases"][-2:]
            image = checkout / c_dir / "ouro1"
            self.images[mode] = image
            image_sha = artifact(checkout / c_dir, image.name, (work / p2["binary"]).read_bytes())
            abi = "out/p2/abi.exe" if os.name == "nt" else "out/p2/abi"
            abi_inputs = {"entry": bootstrap.ABI_ROOT, "fuel": int(bootstrap.FUEL), "compiler_sha256": p1["binary_sha256"],
                          "cc_sha256": cc_sha}
            write_json_atomic(work / "out/p2/abi-build.json", {"kind": ABI_TOOL_KIND, "key": hash_json(abi_inputs),
                                                              "inputs": abi_inputs, "binary_sha256": artifact(work, abi, b"ABI tool")})
            for label, stdout, stderr in ((bootstrap.ABI_CHECK_LABEL, GENERATED, b"CHECK_OK\n"),
                                          ("abi-laws", bootstrap.ABI_STDOUT.encode("utf-8"), b"")):
                command = {"label": label, "status": "ok", "returncode": 0, "argv": [str(work / abi)],
                           "checked_c": True, "source_accepted": True}
                for stream, data in (("stdout", stdout), ("stderr", stderr)):
                    path = f"out/p2/{label}.{stream}"
                    command.update({stream: path, f"{stream}_sha256": artifact(work, path, data)})
                p2["commands"].append(command)
            p2["commands"].extend({"label": label, "status": "ok", "returncode": expected}
                                  for label, expected in (("abi-build", 0), ("behavior-good", 0), ("behavior-bad", 1)))
            report.update(binary=p2["binary"], binary_sha256=image_sha, complete_generated_c_comparison=comparison)
            write_json_atomic(work / "report.json", report)
            write_json_atomic(image.with_name(PRODUCT_RECEIPT), {"kind": bootstrap.KIND, "selected": selected,
                              "key": key, "work": str(work), "binary_sha256": image_sha,
                              "report_sha256": sha256_bytes((work / "report.json").read_bytes())})
        self.options.tools = None
        self.options.product_control = self.images["control"]
        self.options.product_treatment = self.images["treatment"]
        self.options.source_dir = self.repo

    def test_p2_pair_validates_bootstrap_receipts_and_uses_fixed_workload(self):
        self.product_images()
        with (patch.object(bootstrap, "_checked_backend_exports"),
              patch.object(e2e.trace, "ROOT", self.work / "unused-repository")):
            report = e2e.measure(self.options)
        self.assertEqual(self.report(), report)
        self.assertEqual(report["source_dir"], str(self.repo))
        self.assertEqual(report["build"]["kind"], bootstrap.KIND)
        self.assertEqual(set(report["build"]["source_changes"]), {BACKEND_ROOT})
        self.assertEqual(report["build"]["unit_graph_changes"], {})
        first, second = (report["build"]["binaries"][mode] for mode in e2e.MODES)
        self.assertNotEqual(first["historical_artifacts"]["out/c0/c/ouro1"], second["historical_artifacts"]["out/c0/c/ouro1"])
        self.assertEqual(first["abi"]["laws_sha256"], sha256_bytes(bootstrap.ABI_STDOUT.encode("utf-8")))
        self.assertEqual(report["median_wall_ns"], {"control": 30, "treatment": 26})

    def test_p2_rejects_rehashed_report_with_wrong_abi_laws(self):
        self.product_images()
        receipt = self.images["treatment"].with_name(PRODUCT_RECEIPT)
        data = json.loads(receipt.read_bytes())
        work = Path(data["work"])
        report_path = work / "report.json"
        report = json.loads(report_path.read_bytes())
        laws = next(row for row in report["phases"][-1]["commands"] if row["label"] == "abi-laws")
        wrong = b"COMPILER_ABI: PASS\n"
        (work / laws["stdout"]).write_bytes(wrong)
        laws["stdout_sha256"] = sha256_bytes(wrong)
        write_json_atomic(report_path, report)
        data["report_sha256"] = sha256_bytes(report_path.read_bytes())
        write_json_atomic(receipt, data)
        with patch.object(bootstrap, "_checked_backend_exports"), self.assertRaisesRegex(ValueError, "P2 ABI laws differ"):
            e2e.measure(self.options)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.report()["error"]["phase"], "inputs")

    def test_p2_accepts_explicit_checkouts_with_sibling_build_outputs(self):
        self.product_images(external_outputs=True)
        (self.work / "Ouro.seal").write_bytes(b"seal 1\n")
        self.options.product_control_source = self.work / "control" / "source"
        self.options.product_treatment_source = self.work / "treatment" / "source"
        with patch.object(bootstrap, "_checked_backend_exports"):
            report = e2e.measure(self.options)
        for mode, build in report["build"]["binaries"].items():
            base = self.work / mode
            self.assertEqual(Path(build["checkout"]), base / "source")
            self.assertEqual(Path(build["build_dir"]), base / "win-cold-1" / "build")
            self.assertEqual(Path(build["c_build_dir"]), base / "win-cold-1" / "c")

    def test_p2_external_outputs_cannot_select_an_outer_checkout(self):
        self.product_images(external_outputs=True)
        (self.work / "Ouro.seal").write_bytes(b"seal 1\n")
        with self.assertRaisesRegex(ValueError, "--product-control-source"):
            e2e.measure(self.options)
        self.assertEqual(self.calls, [])

    def test_p2_rejects_output_overlapping_the_other_checkout(self):
        self.product_images(external_outputs=True, overlap_outputs=True)
        self.options.product_control_source = self.work / "control" / "source"
        self.options.product_treatment_source = self.work / "treatment" / "source"
        with patch.object(bootstrap, "_checked_backend_exports"), self.assertRaisesRegex(ValueError, "product paths overlap"):
            e2e.measure(self.options)
        self.assertEqual(self.calls, [])

    def test_p2_rejects_a_pair_with_different_c_flags(self):
        self.product_images(treatment_opt="-O2")
        with patch.object(bootstrap, "_checked_backend_exports"), self.assertRaisesRegex(ValueError, r"protocols differ \(cflags\)"):
            e2e.measure(self.options)
        self.assertEqual(self.calls, [])

    def test_correctness_and_balanced_fresh_collection(self):
        self.options.rounds = 6
        self.options.emit_c = True
        report = e2e.measure(self.options)
        self.assertEqual(report, self.report())
        self.assertEqual(report["status"], "complete")
        self.assertEqual(report["verdict"], "accept")
        self.assertEqual(self.calls[:4], [("control", "--emit-checked-program"), ("treatment", "--emit-checked-program"),
                                          ("control", "--emit-c"), ("treatment", "--emit-c")])
        self.assertEqual(self.calls[4:], [("control", None), ("treatment", None),
                                         ("treatment", None), ("control", None)] * 3)
        self.assertEqual(self.events[self.events.index("clock"):-2], ["clock", "collect", "check", "clock", "save"] * 12)
        self.assertEqual(report["median_wall_ns"], {"control": 30, "treatment": 26})
        self.assertEqual(report["paired_delta_ns"], {"median": -4, "min": -4, "max": -4, "treatment_faster_rounds": 6})
        self.assertEqual(report["build"]["receipt_sha256"], sha256_bytes(self.receipt.read_bytes()))
        files = [{"path": name, "bytes": len(data), "sha256": sha256_bytes(data)} for name, data in self.sources.items()]
        self.assertEqual(report["source_closure"], {"files": files, "sha256": hash_json(files)})
        for sample in report["samples"]:
            for mode, run in sample["runs"].items():
                self.assertEqual(run["image_sha256"], sha256_bytes(mode.encode()))
                self.assertEqual(run["source_closure_sha256"], hash_json(files))
        for mode in e2e.MODES:
            self.assertEqual((self.options.out / f"{mode}.checked-program").read_bytes(), CHECKED)
            emitted = report["runs"][f"emit-c-{mode}"]["stdout"]
            self.assertEqual(emitted["sha256"], sha256_bytes(GENERATED))
            self.assertEqual((self.options.out / emitted["path"]).read_bytes(), GENERATED)

    def test_typed_refusal_keeps_exact_bytes_and_no_artifact(self):
        self.refusal = REFUSAL
        self.options.expect = "reject"
        report = e2e.measure(self.options)
        self.assertEqual(report["verdict"], "reject")
        self.assertEqual(report["runs"]["checked-control"]["outcome"],
                         {"verdict": "reject", "error_code": 41, "error_detail": 15})
        self.assertEqual((self.options.out / "checked-control.stderr").read_bytes(), REFUSAL)
        self.assertFalse(list(self.options.out.glob("*.checked-program")))

    def test_different_checked_program_prevents_timing(self):
        def rewrite(mode, _flags, artifact, _result):
            if mode == "treatment":
                artifact.write_bytes(CHECKED.replace(b"1 0 ", b"1 1 "))

        self.rewrite = rewrite
        with self.assertRaisesRegex(ValueError, "checked program differ"):
            e2e.measure(self.options)
        report = self.report()
        self.assertEqual(report["error"]["phase"], "checked-treatment")
        self.assertEqual(report["samples"], [])

    def test_incomplete_or_different_c_prevents_timing(self):
        self.options.emit_c = True
        for idx, (payload, diagnostic, reason) in enumerate((
            (b"", b"CHECK_OK\n", "did not complete"),
            (GENERATED[:30], b"CHECK_OK\n", "did not complete"),
            (GENERATED, b"CHECK_OK", "did not complete"),
            (GENERATED.replace(b"switch", b"if"), b"CHECK_OK\n", "generated C or emission diagnostics differ"),
        )):
            with self.subTest(reason=reason):
                self.options.out = self.work / f"out-c-{idx}"

                def rewrite(mode, flags, _artifact, result, payload=payload, diagnostic=diagnostic):
                    if mode == "treatment" and flags == ["--emit-c"]:
                        result.update(stdout=payload, stderr=diagnostic)

                self.rewrite = rewrite
                with self.assertRaisesRegex(ValueError, reason):
                    e2e.measure(self.options)
                report = self.report()
                self.assertEqual(report["error"]["phase"], "emit-c-treatment")
                self.assertEqual(report["samples"], [])

    def test_failed_trials_remain_in_report_without_aggregate(self):
        self.refusal = REFUSAL
        self.options.expect = "reject"
        for status in ("timeout", "memory", "failed"):
            with self.subTest(status=status):
                self.options.out = self.work / f"out-{status}"

                def rewrite(mode, flags, _artifact, result, status=status):
                    if mode == "treatment" and not flags:
                        result.update(status=status, stderr=REFUSAL.replace(b"\r\n", b"\n"))

                self.rewrite = rewrite
                reason = status if status != "failed" else "timed check verdict or diagnostic bytes differ"
                with self.assertRaisesRegex(ValueError, reason):
                    e2e.measure(self.options)
                report = self.report()
                self.assertEqual(report["error"]["phase"], "sample-01-treatment")
                failed = report["samples"][0]["runs"]["treatment"]
                self.assertEqual(failed["status"], status)
                self.assertEqual(failed["wall_ns"], 26)
                self.assertNotIn("median_wall_ns", report)

    def test_rechecks_live_sources_and_images(self):
        changes = ((self.repo / self.root, "source closure changed"),
                   (self.images["treatment"], "resolver treatment image differs from receipt"))
        for idx, (path, reason) in enumerate(changes):
            with self.subTest(path=path):
                self.options.out = self.work / f"out-change-{idx}"
                self.calls.clear()
                original = path.read_bytes()

                def rewrite(_mode, _flags, _artifact, _result, path=path):
                    if len(self.calls) == 6:
                        path.write_bytes(b"-- changed during check\n")

                self.rewrite = rewrite
                with self.assertRaisesRegex(ValueError, reason):
                    e2e.measure(self.options)
                self.assertEqual(self.report()["error"]["phase"], "input recheck")
                path.write_bytes(original)


if __name__ == "__main__":
    unittest.main()
