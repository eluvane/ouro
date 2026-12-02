#!/usr/bin/env python3
import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import quality_shadow


class QualityShadowTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "reports" / "shadow.json"
        self.arguments = [str(self.path), "lint", "clippy"]
        self.assertEqual(0, quality_shadow.main(self.arguments))

    def observe(self, case, status, code):
        if case in {"distinct", "ambiguous"}:
            case = "lsp-declarations-" + case
        with contextlib.redirect_stderr(io.StringIO()):
            return quality_shadow.main([*self.arguments, "--case", case,
                                        "--status", status, "--exit-code", str(code), "--elapsed-ms", "5"])

    def report(self):
        return json.loads(self.path.read_text(encoding="utf-8"))

    def test_partial_and_complete(self):
        initial = self.report()
        self.assertEqual("incomplete", initial["status"])
        self.assertTrue(all(row["status"] == "not_run" for row in initial["cases"].values()))
        self.assertEqual(0, self.observe("distinct", "passed", 0))
        partial = self.report()
        self.assertEqual("incomplete", partial["status"])
        self.assertEqual(1, self.observe("distinct", "passed", 0))
        self.assertEqual(1, self.observe("ambiguous", "passed", 0))
        self.assertEqual(partial, self.report())
        self.assertEqual(0, self.observe("ambiguous", "passed", 1))
        for case, code in (("pure-parse-match", 0), ("pure-parse-nat-discard", 1), ("unresolved-callee", 1)):
            self.assertEqual(0, self.observe(case, "passed", code))
        complete = self.report()
        self.assertEqual("passed", complete["status"])
        self.assertEqual(1, complete["cases"]["lsp-declarations-ambiguous"]["actual_exit_code"])

    def test_expected_exit_with_wrong_diagnostic(self):
        self.assertEqual(0, self.observe("ambiguous", "failed", 1))
        self.assertEqual(0, self.observe("distinct", "passed", 0))
        self.assertEqual("failed", self.report()["status"])
        self.assertEqual(0, quality_shadow.main(self.arguments))
        self.assertEqual("incomplete", self.report()["status"])


class AnalyzerContractTests(unittest.TestCase):
    scripts = Path(__file__).resolve().parent

    def test_family_inputs_and_complete_inventory(self):
        resolve = quality_shadow.analyzer_contract_families
        self.assertEqual(("errors",), resolve(["docs/ci.md", "tools/analyze/errors.ouro"]))
        self.assertEqual(("dataflow", "errors", "naming"), resolve(["tools/analyze/dataflow.ouro"]))
        self.assertEqual(("effects", "errors"), resolve(["tests/analyze/golden/errors_bad.txt", "tools/analyze/effects.ouro"]))
        self.assertEqual(("all",), resolve(["tools/analyze/unit.ouro", "tools/analyze/errors.ouro"]))
        self.assertEqual(("all",), resolve(["tests/analyze/new-family/fixture.ouro"]))
        self.assertEqual((), resolve(["docs/ci.md"]))
        suite = (self.scripts / "analyze_precision_suite.sh").read_text(encoding="utf-8")
        rows = re.findall(r"^\s*check_contract_case ([01]) \w+ (\w+)", suite, re.MULTILINE)
        expected = quality_shadow.analyzer_cases(["all"])
        self.assertEqual(len(expected), len(rows))
        self.assertEqual(expected, {name: int(code) for code, name in rows})
        with self.assertRaises(ValueError):
            quality_shadow.analyzer_cases(["missing"])
        cores = quality_shadow.ANALYZER_CORES
        self.assertEqual(list(cores), re.search(r"^\s*for precision_core in ([\w ]+); do$", suite, re.MULTILINE)[1].split())
        self.assertEqual(("host", "imports"), quality_shadow.analyzer_contract_cores([
            "tests/analyze/precision/imports.ouro", "tests/analyze/precision/host.ouro", "docs/ci.md"]))
        self.assertEqual(tuple(sorted(cores)), quality_shadow.analyzer_contract_cores(["tests/analyze/precision/assertions.ouro"]))
        with self.assertRaisesRegex(ValueError, "unregistered"):
            quality_shadow.analyzer_contract_cores(["tests/analyze/precision/unregistered.ouro"])
        with self.assertRaisesRegex(ValueError, "unknown"):
            quality_shadow.analyzer_cases([], ["unregistered"])
        quality_shadow.verify_analyzer_core_inventory(self.scripts.parent / "tests/analyze/precision")
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary).resolve()
            for core in (*cores, "assertions", "new"):
                (directory / (core + ".ouro")).touch()
            with self.assertRaisesRegex(ValueError, "unregistered=\\['new'\\]"):
                quality_shadow.verify_analyzer_core_inventory(directory)

    def test_affected_suite_executes_selected_cases_and_refuses_incomplete_facts(self):
        from ourosmith.host import shell
        from ourosmith.limits import clean_env

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            scripts = root / "scripts"
            scripts.mkdir()
            for name in ("analyze_precision_suite.sh", "quality_timing.sh", "quality_shadow.py", "repo_support.py"):
                shutil.copyfile(self.scripts / name, scripts / name)
            (scripts / "python.sh").write_text("", encoding="utf-8")
            (scripts / "build_tool.sh").write_text(
                'set -eu\nprintf "%s\\n" "$1" >>builds\nmkdir -p "$(dirname "$2")"\n'
                'case "$1" in\n*/drive_main.ouro) cp scripts/drive.sh "$2"; chmod +x "$2" ;;\n'
                '*/bounded_report_main.ouro) printf \'{"binary_sha256":"tested-report"}\\n\' >"$2.build.json" ;;\n'
                'tests/analyze/precision/host.ouro) printf \'%s\\n\' "#!/bin/sh" "echo PRECISION_SUITE host rows=1" >"$2"; '
                'chmod +x "$2" ;;\nesac\n',
                encoding="utf-8", newline="\n",
            )
            (scripts / "drive.sh").write_text(
                '#!/bin/sh\nset -eu\n[ "$*" = "--enable-contracts --scope incomplete.ouro" ]\n'
                'grep -Fx "def wrong : Type := A@Shared;" incomplete.ouro >/dev/null\n'
                'printf "ANALYZE_DRIVE files=1 findings=0 rejected=%s families=contracts\\n" "$REJECTED"\n'
                'echo "incomplete.ouro: structured analyzer could not build the unit: parse-fail" >&2\nexit 1\n',
                encoding="utf-8", newline="\n",
            )
            (scripts / "ouro1.sh").write_text(
                'set -eu\n[ "$OURO_ANALYZE_PREPARED_REPORT_SHA256" = tested-report ]\n'
                'printf "%s\\n" "$*" >>runs\n[ "$1 $2 $3" = "analyze --strict --include-fixtures" ]\nshift 3\n'
                'if [ "$1" = --dump-facts ]; then\n'
                '  [ "$*" = "--dump-facts --scope tests/analyze/facts_good" ]\n'
                '  for f in declaration constructor module branch reference export; do echo "FACT $f"; done\n'
                '  echo FACT_SUMMARY; echo "ANALYZE_OK files=1"; exit 0\nfi\n'
                'name=${3##*/}; [ "$1" = "--enable-${name%_*}" ] && [ "$2" = --scope ] || exit 91\n'
                'cat "tests/analyze/golden/$name.txt"\ncase "$name" in *_bad) exit 1 ;; esac\n',
                encoding="utf-8", newline="\n",
            )
            goldens = root / "tests" / "analyze" / "golden"
            goldens.mkdir(parents=True)
            expected = quality_shadow.analyzer_cases(["errors"], ["host"])
            for name in expected.keys() - {"facts_dump_ok", "native_incomplete_facts", "precision_run_host"}:
                shutil.copyfile(self.scripts.parent / "tests/analyze/golden" / (name + ".txt"), goldens / (name + ".txt"))
            report_path = root / "shadow.json"
            sh = shell()
            env = dict(clean_env(), PATH=str(sh.parent) + os.pathsep + os.environ.get("PATH", ""),
                       PYTHON=Path(sys.executable).as_posix(), OURO_CI_SHADOW_REPORT=report_path.as_posix(),
                       OURO_CI_GATE_NAME="analyze-precision-affected", OURO_C_BUILD_DIR="_build/c", OUT_DIR="_build/out")
            command = [str(sh), "scripts/analyze_precision_suite.sh", "--profile=contracts", "--family=errors",
                       "--family=errors", "--core=host", "--core=host"]
            result = subprocess.run(command, cwd=root, env={**env, "REJECTED": "1"}, capture_output=True, timeout=90)
            self.assertEqual(0, result.returncode, result.stderr)
            report = json.loads(report_path.read_text(encoding="utf-8"))
            self.assertEqual("passed", report["status"])
            self.assertEqual(expected, {name: row["actual_exit_code"] for name, row in report["cases"].items()})
            self.assertEqual(len(expected) - 2, len((root / "runs").read_text(encoding="utf-8").splitlines()))
            self.assertEqual(["tools/analyze/main.ouro", "tools/analyze/drive_main.ouro", "tools/analyze/bounded_report_main.ouro",
                              "tests/analyze/precision/host.ouro"],
                             (root / "builds").read_text(encoding="utf-8").splitlines())
            result = subprocess.run(command, cwd=root, env={**env, "REJECTED": "0"}, capture_output=True, timeout=90)
            self.assertNotEqual(0, result.returncode)
            report = json.loads(report_path.read_text(encoding="utf-8"))
            self.assertEqual("failed", report["status"])
            self.assertEqual("failed", report["cases"]["native_incomplete_facts"]["status"])
            self.assertEqual("not_run", report["cases"]["errors_bad"]["status"])


if __name__ == "__main__":
    unittest.main()
