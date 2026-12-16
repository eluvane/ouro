from __future__ import annotations

import io
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

import ouro_lab as lab


class DriverTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(dir=Path.cwd())
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name).resolve()
        self.path = self.directory / "program.ouro"
        self.path.write_text("def example : Nat := Z;", encoding="utf-8")
        self.tools = Mock(spec=lab.fast.Toolchain)
        self.unit = lab.fast.file_name(self.path)
        self.tools.collect.side_effect = lambda name: [name] if name == self.unit else [self.unit, name]
        self.module = lab.Module.load(self.tools, self.path)

    def test_return_exact_checked_source_and_remove_driver(self):
        checked = []

        def capture(units, **_kwargs):
            generated = lab.fast.ROOT / units[-1]
            checked.append((generated, generated.read_bytes()))

        self.tools.check.side_effect = capture
        fragment = "def copy : Nat := example; -- \u03bb\n"
        source, costs = self.module.verify(fragment)
        self.assertIn('program.ouro";', source)
        self.assertTrue(source.endswith(fragment))
        self.assertEqual(costs, [])
        self.assertEqual(checked[0][1], source.encode("utf-8"))
        self.assertFalse(checked[0][0].exists())

    def test_checker_failure_cannot_publish_generated_source(self):
        self.tools.check.side_effect = ValueError("type mismatch in sample")
        stdout, stderr = io.StringIO(), io.StringIO()
        with (patch.object(lab.fast, "prepared_toolchain", return_value=self.tools),
              patch("lab_specialize.generate", return_value="def result : Nat := Z;"),
              redirect_stdout(stdout), redirect_stderr(stderr)):
            result = lab.main(["specialize", str(self.path), "example"])
        self.assertEqual(2, result)
        self.assertFalse(stdout.getvalue())
        self.assertIn("type mismatch", stderr.getvalue())
        self.assertFalse((lab.fast.ROOT / self.tools.check.call_args.args[0][-1]).exists())

    def test_guard_closure_and_source_stability(self):
        self.tools.collect.side_effect = lambda name: [name]
        with self.assertRaisesRegex(ValueError, "import closure"):
            self.module.verify("def copied : Nat := example;")
        self.tools.check.assert_not_called()
        self.tools.collect.side_effect = lambda name: [self.unit, name]
        self.path.write_text("def example : Nat := S Z;", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "input changed"):
            self.module.verify("def copied : Nat := example;")

    def test_tampered_generation_is_rejected(self):
        def replace(units, **_kwargs):
            (lab.fast.ROOT / units[-1]).write_text("def unsafe : Nat := Z;", encoding="utf-8")

        def append(units, **_kwargs):
            with (lab.fast.ROOT / units[-1]).open("ab") as stream:
                stream.write(b" ")

        for change in (replace, append):
            with self.subTest(change=change.__name__), self.assertRaisesRegex(ValueError, "generated source changed"):
                self.tools.check.side_effect = change
                self.module.verify("def copied : Nat := example;")

    def test_missing_generation_preserves_the_checker_error(self):
        def fail(units, **_kwargs):
            (lab.fast.ROOT / units[-1]).unlink()
            raise ValueError("type mismatch")

        self.tools.check.side_effect = fail
        with self.assertRaisesRegex(ValueError, "generated module: type mismatch"):
            self.module.verify("def copied : Nat := example;")

    def test_cost_requires_the_checked_source_before_and_after_analysis(self):
        def append(path):
            with path.open("ab") as stream:
                stream.write(b" ")

        with patch("lab_cost.analyze") as cost:
            self.tools.check.side_effect = lambda units, **_: append(lab.fast.ROOT / units[-1])
            with self.assertRaisesRegex(ValueError, "generated source changed"):
                self.module.verify("def copied : Nat := example;", cost_of="copied")
            cost.assert_not_called()
            self.tools.check.side_effect = None
            cost.side_effect = lambda path, *_args, **_kwargs: append(path)
            with self.assertRaisesRegex(ValueError, "generated source changed"):
                self.module.verify("def copied : Nat := example;", cost_of="copied")
            cost.assert_called_once()

    def test_cost_runs_on_the_checked_transport(self):
        root = lab.fast.ROOT / "std/prelude.ouro"
        module = lab.Module.load(self.tools, root)
        self.tools.collect.side_effect = lambda name: [*module.units, name]
        self.tools.check.return_value = None
        captured = []

        def cost(path, name, *, units):
            self.tools.check.assert_called_once()
            self.assertEqual(units[-1], path)
            captured.append((name, path.read_text(encoding="utf-8")))
            return ["bound"]

        err = io.StringIO()
        with patch("lab_cost.analyze", side_effect=cost), redirect_stderr(err):
            status, lines = lab.execute(module, lab.arguments(["ornament", str(root), "add", "--cost"]))
        self.assertEqual(0, status)
        self.assertEqual([("add_list", lines[0] + "\n")], captured)
        self.assertEqual("bound\n", err.getvalue())
        with patch("lab_cost.analyze", side_effect=ValueError("invalid cost")):
            with self.assertRaisesRegex(ValueError, "invalid cost"):
                lab.execute(module, lab.arguments(["ornament", str(root), "add", "--cost"]))

    def test_closed_euclid_witness_has_exact_predecessors(self):
        self.assertIn("EuclidStep 6 3 (EuclidStep 4 1 (EuclidDone 2))", lab.euclid(6, 4))
        self.assertIn("EuclidDomain 0 0 := EuclidDone 0", lab.euclid(0, 0))
        self.assertIn("predicate 7 := value", lab.euclid(0, 7))
        for pair in [(-1, 0), (3, -1), (256, 1)]:
            with self.subTest(pair=pair), self.assertRaises(ValueError):
                lab.euclid(*pair)

    def test_reference_disagreement_uses_checked_observations(self):
        self.path.write_text("def result : Nat := Z;", encoding="utf-8")
        previous = self.directory / "previous.ouro"
        previous.write_text("def result : Nat := S Z;", encoding="utf-8")
        self.tools.collect.side_effect = lambda name: [name]
        module = lab.Module.load(self.tools, self.path)
        args = lab.arguments(["why", str(self.path), "--against", str(previous)])
        with patch.object(lab.Module, "observe", side_effect=[{"result": 1}, {"result": 0}]) as observed:
            status, lines = lab.diagnose(module, args)
        self.assertEqual(observed.call_count, 2)
        self.assertEqual(status, 1)
        self.assertIn("SUSPECT", lines[-1])
        previous.write_text("def other : Nat := S Z;", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "missing observations"):
            lab.diagnose(module, args)


if __name__ == "__main__":
    unittest.main()
