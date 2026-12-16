from __future__ import annotations

import argparse
from contextlib import redirect_stderr
from io import StringIO
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import ci_predict_probe as probe
import native_tool_build as native
from ci_plan import scoped_commands
from repo_support import hash_json, sha256_file

SOURCE = "compiler/extract.ouro"
FINDING = SOURCE + ":39:21: warning[OURO-LINT004] lint/shadow: binder shadows an outer name\n"


def command(pull_request=True):
    return scoped_commands([probe.GATE], [SOURCE, "tools/lsp_metadata.ouro"], [], pull_request=pull_request)[probe.GATE]


class LintProbeTests(unittest.TestCase):
    def test_command_must_belong_to_scoped_gate(self):
        examples = ([*command(), "../outside.ouro"], [*command(), "C:\\bad.ouro"], [*command(), SOURCE],
                    ["bash", *command()[1:]], command()[:4], [*command()[:4], "--profile", "release", *command()[4:]])
        with patch.object(probe, "run_bounded") as run:
            for argv in examples:
                with self.subTest(argv=argv):
                    self.assertEqual(probe.probe_lint(argv, SOURCE)["execution"], "not_run")
            self.assertEqual(probe.probe_lint(command(), "std/io.ouro")["result"], "error")
            run.assert_not_called()

    def test_event_families_resource_limits_and_environment(self):
        capture = {"status": "failed", "returncode": 2, "stdout": "", "stderr": probe.ERROR + "missing compiler\n",
                   "output_truncated": False}
        with (patch.dict(os.environ, {"TOKEN": "unused", "OURO_LINT_STYLE_EXE": "unknown"}),
              patch.object(probe, "run_bounded", return_value=capture) as run):
            for pr, family in ((True, "language"), (False, "style")):
                result = probe.probe_lint(command(pr), SOURCE)
                self.assertEqual((result["evidence"], result["reason"]), ("unknown", "missing compiler"))
                argv, root = run.call_args.args
                self.assertEqual(root, probe.ROOT)
                self.assertEqual(argv[-2:], [family, SOURCE])
                kwargs = run.call_args.kwargs
                self.assertEqual((kwargs["memory_mib"], kwargs["timeout_seconds"]), (1024, 60))
                self.assertLessEqual(kwargs["max_output_bytes"], 256 * 1024)
                self.assertFalse({"TOKEN", "OURO_LINT_STYLE_EXE"}.intersection(kwargs["env"]))
                self.assertFalse(Path(kwargs["env"]["TMP"]).exists())

    def test_single_file_status_and_diagnostic_ownership(self):
        argv = [str(probe.ROOT / "_build/c/ouro-lint"), *command()[3:-2], SOURCE]
        start = probe.START + json.dumps({"probe_argv": argv, "compiler_sha256": "1" * 64,
                                          "tool_key": "2" * 64, "input_key": "3" * 64}) + "\n"
        def result(status, code, stdout="", stderr="", truncated=False):
            run = {"returncode": code, "status": status, "stdout": stdout, "stderr": start + stderr,
                   "output_truncated": truncated}
            with patch.object(probe, "run_bounded", return_value=run):
                return probe.probe_lint(command(), SOURCE)

        fail = result("failed", 1, FINDING * 2)
        self.assertEqual((fail["execution"], fail["result"], fail["evidence"]), ("ran", "fail", "reproduced"))
        self.assertEqual([row["code"] for row in fail["findings"]], ["OURO-LINT004"] * 2)
        self.assertEqual([row["line"] for row in fail["findings"]], [39, 39])
        self.assertEqual(fail["probe_argv"], argv)
        self.assertEqual(result("ok", 0)["result"], "pass")
        self.assertEqual(result("failed", 2, stderr=probe.SPAWN_FAILED + "\n")["execution"], "not_run")
        for case in (("failed", 1), ("ok", 0, FINDING), ("failed", 1, FINDING, "LINT_FAIL: missing import"),
                     ("failed", 1, FINDING.replace(SOURCE, "std/io.ouro")), ("failed", 1, FINDING + "garbage\n"),
                     ("failed", 2, FINDING), ("memory", 1, FINDING), ("timeout", None, FINDING),
                     ("failed", 1, FINDING, "", True), ("failed", 2, "", probe.ERROR + "source changed")):
            with self.subTest(case=case):
                row = result(*case)
                self.assertEqual((row["result"], row["evidence"]), ("error", "unknown"))
                self.assertNotIn("findings", row)

    def test_style_requires_the_selected_family_and_the_companion_protocol(self):
        header = f"{SOURCE}:2:3: deny[OURO-LINT041] lint/lint041: untyped list literal binding\n"
        replacement = "  replacement: Add the expected List type.\n"
        for pr, text, expect in ((True, header + replacement, "error"), (False, header, "error"),
                                 (False, header + replacement + "  witness: let xs := [1]\n", "fail"),
                                 (False, FINDING + replacement, "error")):
            planned = command(pr)
            metadata = {"probe_argv": [str(probe.ROOT / "_build/c/ouro-lint"), *planned[3:-2], SOURCE],
                        "input_key": "1" * 64, "tool_key": "2" * 64, "compiler_sha256": "3" * 64}
            capture = {"status": "failed", "returncode": 1, "stdout": text, "output_truncated": False,
                       "stderr": probe.START + json.dumps(metadata) + "\n"}
            with self.subTest(pr=pr, text=text), patch.object(probe, "run_bounded", return_value=capture):
                result = probe.probe_lint(planned, SOURCE)
                self.assertEqual(result["result"], expect)
                if expect == "fail":
                    self.assertEqual(result["findings"][0]["replacement"], "Add the expected List type.")

    def test_import_digest_and_declared_source_change(self):
        with TemporaryDirectory() as work, patch.object(probe, "ROOT", Path(work).resolve()):
            library = probe.ROOT / "lib.ouro"
            library.write_text("def n : Nat := 0;", encoding="utf-8")
            (probe.ROOT / "root.ouro").write_text('import "lib.ouro";', encoding="utf-8")
            executable = probe.ROOT / "ouro-lint"
            executable.write_bytes(b"binary")
            before = probe.lint_input_key("root.ouro", True, executable)
            library.write_text("def n : Nat := 1;", encoding="utf-8")
            self.assertNotEqual(probe.lint_input_key("root.ouro", True, executable), before)
            (probe.ROOT / "root.ouro").write_text('import "/outside.ouro";', encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "repository-relative"):
                probe.lint_input_key("root.ouro", True, executable)
            (probe.ROOT / "root.ouro").write_text('import "../lib.ouro";', encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "outside the checkout"):
                probe.lint_input_key("root.ouro", True, executable)

    def test_changed_source_and_unverified_tool_never_publish_finding(self):
        with (patch.object(probe, "_installed_lint", return_value=(Path("/verified/ouro-lint"), "1" * 64, "2" * 64, "before")),
              patch.object(probe, "lint_input_key", return_value="after"),
              patch.object(probe.subprocess, "run") as run, redirect_stderr(StringIO()) as protocol):
            with self.assertRaisesRegex(ValueError, "changed"):
                probe.run_lint_file(SOURCE, True)
            self.assertTrue(protocol.getvalue().startswith(probe.START))
            self.assertEqual(run.call_args.args[0], [str(Path("/verified/ouro-lint")), *command()[3:-2], SOURCE])
        with (patch.object(probe, "_installed_lint", side_effect=ValueError("receipt differs")),
              patch.object(probe.subprocess, "run") as run, self.assertRaisesRegex(ValueError, "receipt")):
            probe.run_lint_file(SOURCE, True)
        run.assert_not_called()

    def test_receipt_must_match_system_cc_before_version_and_current_compiler_before_lint(self):
        import bootstrap_compiler as bootstrap
        import ci_prepared_tools as prepared
        import ouro_build as build

        with TemporaryDirectory() as work:
            root = (Path(work) / "checkout").resolve()
            build_dir = root / "_build/c"
            build_dir.mkdir(parents=True)
            cc = Path(work) / "cc"
            cc.write_bytes(b"fixture")
            (build_dir / ("ouro-lint.exe" if os.name == "nt" else "ouro-lint")).touch()
            receipt = build_dir / "ouro1.bootstrap.json"
            selected = {"cc_executable": str(cc.resolve()), "cc": "cc", "cc_sha256": "0" * 64}
            record = {"work": str(root / "_build/bootstrap/snapshot"), "selected": selected}
            receipt.write_text(json.dumps(record), encoding="utf-8")
            with (patch.object(probe, "ROOT", root), patch.object(prepared, "ROOT", root),
                  patch.object(build, "load_config", return_value=build.ResolvedConfig({"c_build_dir": str(build_dir)}, {})),
                  patch.object(build, "locate_cc", return_value=("cc", str(cc))),
                  patch.object(bootstrap, "current_inputs", return_value=selected) as current,
                  patch.object(bootstrap, "installed_current", return_value=False) as installed,
                  patch.object(native, "verify_published_tool") as verify, patch.object(probe.subprocess, "run") as run):
                with self.assertRaisesRegex(ValueError, "system C compiler differs"):
                    probe.run_lint_file(SOURCE, True)
                current.assert_not_called()
                installed.assert_not_called()
                selected["cc_sha256"] = sha256_file(cc)
                receipt.write_text(json.dumps(record), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "bootstrap evidence is stale"):
                    probe.run_lint_file(SOURCE, True)
                current.assert_called_once()
                installed.assert_called_once()
                verify.assert_not_called()
                run.assert_not_called()

    def test_partial_receipt_preserves_companion_selection(self):
        with TemporaryDirectory() as work:
            root = Path(work)
            base = root / "ouro-lint"
            args = argparse.Namespace(entry=native.LINT_ENTRY, output=base, compiler=root / "ouro1", fuel=60000)
            def inputs(entry, *_args, lint_companions=None, **_kwargs):
                return [entry], {"sources": {entry: "s"}, "entry": entry, "bundle": lint_companions}
            def install(output, entry, mode):
                _, facts = inputs(entry, lint_companions=mode)
                binary = root / (output + (".exe" if os.name == "nt" else ""))
                binary.write_bytes(entry.encode())
                binary.chmod(0o755)
                (root / (output + ".sources")).write_text(entry + "\n", encoding="utf-8")
                (root / (output + ".build.json")).write_text(json.dumps({
                    "kind": native.KIND, "inputs": facts, "key": hash_json(facts), "cache": "miss",
                    "binary_sha256": sha256_file(binary),
                }), encoding="utf-8")
            with (patch.object(native.build, "load_config"), patch.object(native.frontend, "ouro1_usable", return_value=True),
                  patch.object(native, "tool_inputs", side_effect=inputs)):
                install("ouro-lint", native.LINT_ENTRY, "none")
                self.assertTrue(native.verify_published_tool(args, lint_companions="none")["current"])
                with self.assertRaisesRegex(ValueError, "receipt differs"):
                    native.verify_published_tool(args)
                install("ouro-lint", native.LINT_ENTRY, "style")
                with self.assertRaisesRegex(ValueError, "tools/lint_style.ouro"):
                    native.verify_published_tool(args, lint_companions="style")
                install("ouro-lint-style", "tools/lint_style.ouro", None)
                self.assertTrue(native.verify_published_tool(args, lint_companions="style")["current"])
                (root / ("ouro-lint-style.exe" if os.name == "nt" else "ouro-lint-style")).write_bytes(b"changed")
                with self.assertRaisesRegex(ValueError, "tools/lint_style.ouro"):
                    native.verify_published_tool(args, lint_companions="style")


if __name__ == "__main__":
    unittest.main()
