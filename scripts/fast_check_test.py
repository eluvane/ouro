from __future__ import annotations

import io
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import Mock, call, patch

import fast_check as fast
from ourosmith.limits import RunResult


def process(out="CHECK_OK\n", code=0, status="ok", error=""):
    return RunResult(status, code, out, error, 0, 0)


class FastCheckTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        environment = patch.dict(os.environ, {"OURO_C_BUILD_DIR": str(self.root), "OURO1_CHECK_FUEL": "16000"})
        environment.start()
        self.addCleanup(environment.stop)
        replacement = patch.object(fast, "ROOT", self.root)
        replacement.start()
        self.addCleanup(replacement.stop)
        self.compiler = self.root / "compiler"
        self.collector = self.root / "collector"
        self.compiler.touch()
        self.collector.touch()
        self.tools = fast.Toolchain(self.compiler, self.collector, 123)
        for file in ("a.ouro", "b.ouro", "lib.ouro"):
            (self.root / file).write_text("def n : Nat := 1;", encoding="utf-8")
        self.out, self.err = io.StringIO(), io.StringIO()

    def run_cli(self, *args):
        with redirect_stdout(self.out), redirect_stderr(self.err):
            return fast.main(list(args))

    def test_plan_needs_no_compiler_and_never_accepts(self):
        with patch.object(fast, "binary", side_effect=AssertionError):
            status = self.run_cli("--plan", str(self.root / "a.ouro"))
        self.assertEqual(status, 0)
        self.assertIn("PLAN a.ouro", self.out.getvalue())
        self.assertIn("compiler=not-run", self.out.getvalue())
        self.assertNotIn("CHECK_OK", self.out.getvalue())

    def test_direct_command_uses_the_manifest_c_build_directory(self):
        manifest = self.root / "Ouro.seal"
        manifest.write_text('seal 1\nbuild {\nc_out = "alternate"\n}\n', encoding="utf-8")
        with (patch.dict(os.environ, {"OURO_C_BUILD_DIR": ""}),
              patch.object(fast, "binary", side_effect=ValueError("end probe")) as lookup):
            self.assertEqual(self.run_cli(str(self.root / "a.ouro")), 2)
        lookup.assert_called_once_with(self.root / "alternate", "ouro1", "OURO1_COMPILER")

    def test_missing_file_does_not_drop_the_remaining_plan(self):
        status = self.run_cli("--plan", str(self.root / "missing.ouro"), str(self.root / "a.ouro"))
        self.assertEqual(status, 1)
        self.assertIn("missing.ouro", self.err.getvalue())
        self.assertIn("PLAN a.ouro", self.out.getvalue())

    def test_advisory_hints_cannot_decide_the_compiler_verdict(self):
        with (patch.object(fast, "source_hints", return_value=["a.ouro:1:2: hint: annotate"]),
              patch.object(fast, "binary", side_effect=[self.compiler, self.collector]),
              patch.object(fast, "verify_tool") as verify,
              patch.object(fast, "configure_native_stack"),
              patch.object(fast, "run_limited", side_effect=[process("a.ouro\n"), process()]) as run):
            status = self.run_cli(str(self.root / "a.ouro"))
        self.assertEqual(status, 0)
        self.assertEqual(run.call_count, 2)
        verify.assert_called_once_with("tools/collect.ouro", self.collector, self.compiler)
        self.assertIn("hint: annotate", self.err.getvalue())

    def test_source_mismatch_fails_before_invoking_collector(self):
        with (patch.object(fast, "binary", side_effect=[self.compiler, self.collector]),
              patch("native_tool_build.verify_published_tool", side_effect=ValueError("receipt differs")),
              patch.object(fast, "run_limited", side_effect=AssertionError)):
            self.assertEqual(self.run_cli(str(self.root / "a.ouro")), 2)
        self.assertIn("receipt differs", self.err.getvalue())

    def test_explicit_developer_collector_keeps_compiler_acceptance(self):
        with (patch.dict(os.environ, {"OURO_PREPARED_COLLECTOR": str(self.collector)}),
              patch.object(fast, "binary", side_effect=[self.compiler, self.collector]),
              patch.object(fast, "verify_tool", side_effect=AssertionError),
              patch.object(fast, "run_limited", side_effect=[process("a.ouro\n"), process("CHECK_FAIL\n", 1)]) as run):
            self.assertEqual(self.run_cli(str(self.root / "a.ouro")), 1)
        self.assertEqual(run.call_args.args[0][:2], [str(self.compiler), "check"])

    def test_selection_includes_staged_untracked_and_deleted_paths_since_merge_base(self):
        (self.root / "new file.ouro").touch()
        with patch.object(fast, "git", side_effect=["commit\n", "merge\n", "gone.ouro\0a.ouro\0",
                                                    "new file.ouro\0", "a.ouro\0gone.ouro\0b.ouro\0"]) as git:
            changes, visible = fast.changed_files(self.root, "upstream")
        self.assertEqual(changes, ["a.ouro", "gone.ouro", "new file.ouro"])
        self.assertEqual(visible, ["a.ouro", "b.ouro", "new file.ouro"])
        self.assertIn("merge", git.call_args_list[2].args)

    def test_git_plan_filters_negative_roots_and_keeps_real_dependents(self):
        (self.root / "tests").mkdir()
        (self.root / "tests/bad.ouro").write_text("invalid", encoding="utf-8")
        (self.root / "a.ouro").write_text('import "lib.ouro";', encoding="utf-8")
        changed = ["lib.ouro", "tests/bad.ouro"]
        visible = [*changed, "a.ouro", "b.ouro"]
        with (patch.object(fast, "changed_files", return_value=(changed, visible)),
              patch.object(fast, "inventory_issues", return_value=["missing script"]),
              patch("ci_gate.compiler_fixture_roots", return_value=["a.ouro", "b.ouro"]),
              patch("ci_sample_paths._inventory", return_value=({}, {}, {}))):
            status = self.run_cli("--no-cache", "--plan")
        self.assertEqual(status, 1)
        self.assertIn("missing script", self.err.getvalue())
        self.assertIn("PLAN lib.ouro\nPLAN a.ouro\n", self.out.getvalue())
        self.assertNotIn("PLAN tests/bad.ouro", self.out.getvalue())
        self.assertFalse((self.root / "_cache").exists())

    def test_compiler_requires_success_status_and_exact_output(self):
        for result in (process(""), process("CHECK_OK\nextra\n"), process(code=1), process(status="timeout")):
            with self.subTest(result=result), patch.object(fast, "run_limited", return_value=result):
                with self.assertRaises(ValueError):
                    self.tools.check(["a.ouro"])

    def test_reject_incomplete_collector_outputs(self):
        for text in ("", "b.ouro\n", "missing.ouro\na.ouro\n", "a.ouro\na.ouro\n", "--unit\na.ouro\n"):
            with self.subTest(output=text), patch.object(fast, "run_limited", return_value=process(text)) as run:
                result = fast.check_root(self.tools, "a.ouro")
                self.assertTrue(result.error)
                run.assert_called_once()

    def test_root_requires_the_same_file_and_import_directory(self):
        shadow = self.root / "other"
        shadow.mkdir()
        (shadow / "a.ouro").touch()
        for returned, valid in (("./a.ouro", True), ("other/a.ouro", False)):
            with (self.subTest(returned=returned),
                  patch.object(fast, "run_limited", return_value=process(returned + "\n")),
                  patch.object(Path, "samefile", autospec=True, side_effect=[True, valid]) as identity):
                if valid:
                    self.assertEqual(self.tools.collect("a.ouro"), [returned])
                else:
                    with self.assertRaisesRegex(ValueError, "different root"):
                        self.tools.collect("a.ouro")
                identity.assert_called_with(self.root, (self.root / returned).parent)

    @unittest.skipUnless(os.name == "posix", "POSIX filename and symlink semantics")
    def test_posix_names_and_symlink_parents_preserve_host_identity(self):
        source = self.root / "slash\\name.ouro"
        source.touch()
        with self.assertRaisesRegex(ValueError, "invalid source path"):
            fast.file_name(source)
        sub = self.root / "other/sub"
        sub.mkdir(parents=True)
        (self.root / "other/a.ouro").touch()
        alias = self.root / "alias"
        alias.symlink_to(sub, target_is_directory=True)
        path = fast.file_name(alias / "../a.ouro")
        with patch.object(fast, "run_limited", return_value=process("a.ouro\n")):
            with self.assertRaisesRegex(ValueError, "different root"):
                self.tools.collect(path)
        os.link(self.root / "a.ouro", sub / "a.ouro")
        with patch.object(fast, "run_limited", return_value=process("other/sub/a.ouro\n")):
            with self.assertRaisesRegex(ValueError, "different root"):
                self.tools.collect("a.ouro")
        with self.assertRaisesRegex(ValueError, "expected a readable .ouro"):
            fast.file_name(self.root / "absent/../a.ouro")

    def test_unit_order_and_effect_singleton(self):
        (self.root / "b.ouro").write_text("effect X : Type;", encoding="utf-8")
        with patch.object(fast, "run_limited", return_value=process()) as run:
            self.tools.check(["lib.ouro", "a.ouro"])
            self.tools.check(["b.ouro"])
            self.tools.check(["a.ouro"])
        self.assertEqual([c.args[0][1:] for c in run.call_args_list], [
            ["check", "a.ouro", "123", "--unit", "lib.ouro", "--unit", "a.ouro"],
            ["check", "b.ouro", "123", "--unit", "b.ouro"],
            ["check", "a.ouro", "123"],
        ])

    def test_rejection_does_not_hide_a_second_result_or_lose_the_exit_code(self):
        responses = [process("a.ouro\n"), process("", 1, error="CErr code=41"),
                     process("b.ouro\n"), process()]
        with (patch.object(fast, "binary", side_effect=[self.compiler, self.collector]),
              patch.object(fast, "verify_tool"),
              patch.object(fast, "configure_native_stack"),
              patch.object(fast, "run_limited", side_effect=responses)):
            status = self.run_cli("--jobs", "1", str(self.root / "a.ouro"), str(self.root / "b.ouro"))
        self.assertEqual(status, 1)
        self.assertIn("CErr code=41", self.err.getvalue())
        self.assertIn("CHECK_OK b.ouro", self.out.getvalue())
        self.assertIn("roots=2 failures=1", self.out.getvalue())

    def test_parallel_failures_are_reported_immediately_but_results_keep_selection_order(self):
        tools = Mock()
        tools.collect.side_effect = lambda name: [name]
        tools.check.side_effect = ValueError("refused")
        with (patch.object(fast, "jobs_for", return_value=2), patch.object(fast, "as_completed", reversed),
              redirect_stderr(self.err)):
            results = fast.run_batch(tools, ["b.ouro", "a.ouro"], 2)
        self.assertEqual([r.root for r in results if r.error], ["b.ouro", "a.ouro"])
        errors = self.err.getvalue()
        self.assertLess(errors.index("a.ouro"), errors.index("b.ouro"))

    def test_edit_during_compilation_rejects_the_snapshot(self):
        tools = Mock()
        tools.collect.return_value = ["lib.ouro", "a.ouro"]
        tools.check.side_effect = lambda _: (self.root / "lib.ouro").write_bytes(b"edited")
        self.assertIn("changed during compilation", fast.check_root(tools, "a.ouro").error)

    def test_watch_detects_content_even_with_unchanged_timestamps(self):
        a = fast.Outcome("a.ouro", "old error", fast.snapshot(["lib.ouro", "a.ouro"]))
        b = fast.Outcome("b.ouro", "", fast.snapshot(["b.ouro"]))
        self.assertEqual(fast.recheck_paths([a, b]), [])
        lib = self.root / "lib.ouro"
        stat = lib.stat()
        lib.write_bytes(lib.read_bytes().replace(b"1", b"2"))
        os.utime(lib, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        fixed = fast.Outcome("a.ouro", "", fast.snapshot(["lib.ouro", "a.ouro"]))
        with (patch.object(fast.time, "sleep", side_effect=[None, KeyboardInterrupt]),
              patch.object(fast, "verify_tool"),
              patch.object(fast, "run_batch", return_value=[fixed]) as run):
            status = fast.watch(self.tools, [a, b], 1, None, [])
        self.assertEqual(run.call_args_list, [call(self.tools, ["a.ouro"], 1)])
        self.assertEqual(status, 0)

    def test_watch_keeps_preflight_failure_and_does_not_spin_on_collection_failure(self):
        good = fast.Outcome("a.ouro", "", fast.snapshot(["a.ouro"]))
        broken = fast.Outcome("a.ouro", "bad import", {})
        with patch.object(fast.time, "sleep", side_effect=KeyboardInterrupt) as sleep, redirect_stderr(self.err):
            self.assertEqual(fast.watch(self.tools, [good], 1, None, ["lint"]), 1)
            self.assertEqual(fast.watch(self.tools, [broken], 1, None, []), 1)
            sleep.assert_called_once()

    def test_watch_rejects_replaced_compiler_with_preserved_mtime_before_recheck(self):
        snapshot = fast.Outcome("a.ouro", "", fast.snapshot(["a.ouro"]))
        def edit(_seconds):
            timestamp = self.compiler.stat().st_mtime_ns
            self.compiler.write_bytes(b"replaced")
            os.utime(self.compiler, ns=(timestamp, timestamp))
            (self.root / "a.ouro").write_bytes(b"trigger check")
        with (patch.object(fast.time, "sleep", side_effect=edit),
              patch.object(fast, "run_batch", side_effect=AssertionError),
              self.assertRaisesRegex(ValueError, "toolchain changed")):
            fast.watch(self.tools, [snapshot], 1, None, [])

    def test_missing_linter_does_not_trigger_a_build(self):
        with patch("strict_quality_firewall._strict_binary", side_effect=AssertionError):
            self.assertEqual(self.run_cli("--lint", "--plan", str(self.root / "a.ouro")), 2)
        self.assertIn("ouro-strict-quality-firewall", self.err.getvalue())

    def test_prepared_lint_reports_a_blocker_alongside_the_plan(self):
        directory = self.root / "tools"
        directory.mkdir()
        source = directory / "check.ouro"
        source.write_bytes(b"def n : Nat := 1;")
        finding = '{"code":"OURO-LINT041","level":"deny","message":"type required","replacement":"use List Nat"}'
        with (patch.object(fast, "binary", return_value=self.compiler),
              patch.object(fast, "verify_tool") as verify,
              patch("strict_quality_firewall._strict_binary", side_effect=AssertionError),
              patch("ourosmith.limits.run_limited", return_value=process(f"[{finding}]")) as run):
            status = self.run_cli("--plan", "--lint", str(source))
        self.assertEqual(status, 1)
        verify.assert_called_once_with("tools/strict/main.ouro", self.compiler, self.compiler)
        self.assertEqual(run.call_args.args[0][0], str(self.compiler))
        self.assertEqual(run.call_args.kwargs["stdin_text"], "def n : Nat := 1;")
        self.assertIn("OURO-LINT041 type required use List Nat", self.err.getvalue())
        self.assertIn("PLAN tools/check.ouro", self.out.getvalue())

    def test_explicit_aliases_cannot_skip_production_lint(self):
        source = self.root / "tools" / "check.ouro"
        source.parent.mkdir()
        source.write_text("def n : Nat := 1;", encoding="utf-8")
        aliases = [self.root / "tools" / ".." / "tools" / "check.ouro",
                   self.root / ".." / self.root.name / "tools" / "check.ouro"]
        if os.name == "nt":
            aliases.append(self.root / "Tools" / "check.ouro")
        for alias in aliases:
            with (self.subTest(alias=alias), patch.object(fast, "binary", return_value=self.compiler),
                  patch.object(fast, "verify_tool"),
                  patch("strict_quality_firewall.scan_source", side_effect=ValueError("blocked")) as scan):
                self.assertEqual(self.run_cli("--plan", "--lint", str(alias)), 1)
                self.assertEqual(scan.call_args.args[0], Path("tools/check.ouro"))
        with patch("strict_quality_firewall.scan_source", side_effect=AssertionError):
            self.assertEqual(fast.preflight(["tools/../a.ouro"], self.compiler), [])

    def test_options_are_checked_before_selection(self):
        self.assertEqual(fast.arguments(["--fuel", "0"]).fuel, 0)
        for args in (["--base", "main", "a.ouro"], ["--watch"], ["--jobs", "0"], ["--fuel", "-1"]):
            with self.subTest(args=args), self.assertRaises(SystemExit) as failure:
                self.run_cli(*args)
            self.assertEqual(failure.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
