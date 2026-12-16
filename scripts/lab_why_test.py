from __future__ import annotations

import io
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import patch

import lab_why as why

CASE = Path(__file__).resolve().parents[1] / "tests/experimental/why.ouro"


class TraceTests(unittest.TestCase):
    def setUp(self):
        self.values = why.bindings(CASE)
        self.nodes = why.trace(self.values, "result")
        self.actual = {"result": 1, "shifted_index": 0, "local_index": 0}

    def test_isolates_first_disagreement_with_good_children(self):
        self.assertEqual(self.nodes, {"result": ("shifted_index",), "shifted_index": ("local_index",),
                                      "local_index": ()})
        expected = {"result": 2, "shifted_index": 1, "local_index": 0}
        code, lines = why.locate(CASE, self.values, self.nodes, self.actual, expected)
        self.assertEqual(code, 1)
        self.assertEqual(lines[-1], f"SUSPECT {CASE}:5 shifted_index")
        self.assertIn("OK local_index actual=0 expected=0", lines)

    def test_agreeing_root_prunes_its_dependencies(self):
        status, lines = why.locate(CASE, self.values, self.nodes, self.actual, {"result": 1})
        self.assertEqual(status, 0)
        self.assertEqual(lines, ["OK result actual=1 expected=1"])

    def test_no_guess_for_unjudged_child(self):
        status, lines = why.locate(CASE, self.values, self.nodes, self.actual, {"result": 7})
        self.assertEqual(status, 1)
        self.assertEqual(lines[-1], "UNRESOLVED result missing=shifted_index")

    def test_interactive_judgment_and_eof(self):
        with patch("sys.stdin", io.StringIO("no\nyes\n")), redirect_stderr(io.StringIO()):
            status, lines = why.locate(CASE, self.values, self.nodes, self.actual, {}, interactive=True)
            self.assertEqual(status, 1)
            self.assertEqual(lines[-1], f"SUSPECT {CASE}:6 result")
            with self.assertRaisesRegex(ValueError, "yes or no"):
                why.locate(CASE, self.values, self.nodes, self.actual, {}, interactive=True)

    def test_rejects_local_scope_forward_dependencies_and_missing_goals(self):
        for body in [("let", "x", ":=", "Z", "in", "x"), ("if", "True", "then", "Z", "else", "S", "Z"),
                     ("later",), ("result",)]:
            graph = {"result": why.Binding(1, body), "later": why.Binding(1, ("Z",))}
            with self.subTest(body=body), self.assertRaises(ValueError):
                why.trace(graph, "result")
        with self.assertRaisesRegex(ValueError, "expected a public def"):
            why.trace(self.values, "missing")

    def test_public_observations_keep_their_lines_and_final_expression(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "case.ouro"
            path.write_text("private static def hidden : Nat := 2;\n"
                            "static def first : Nat := hidden;\n"
                            "def result : Nat := S first", encoding="utf-8")
            self.assertEqual(why.bindings(path), {
                "first": why.Binding(2, ("hidden",)),
                "result": why.Binding(3, ("S", "first")),
            })

    def test_adjacent_observations_end_at_the_next_declaration(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "case.ouro"
            path.write_text("def static : Nat := 0x1\n"
                            "private def hidden : Nat := 0\n"
                            "def result : Nat := S static\n"
                            "def expected_result : Nat := 2\n"
                            "axiom unrelated : Nat;", encoding="utf-8")
            values = why.bindings(path)
            self.assertEqual(values, {
                "static": why.Binding(1, ("0x1",)),
                "result": why.Binding(3, ("S", "static")),
                "expected_result": why.Binding(4, ("2",)),
            })
            self.assertEqual(why.trace(values, "result"), {"result": ("static",), "static": ()})

    def test_nat_literal_spellings(self):
        for literal in ("1_0", "0xA", "0X0_A", "0b1010", "0B10_10"):
            with self.subTest(literal=literal):
                values = {"result": why.Binding(1, (literal,))}
                self.assertEqual(why.trace(values, "result"), {"result": ()})
        for literal in ("1__0", "0x_A", "0b2", "12u32"):
            with self.subTest(literal=literal), self.assertRaises(ValueError):
                why.trace({"result": why.Binding(1, (literal,))}, "result")

    def test_never_substitutes_for_program_and_golden_tests(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "case.ouro"
            path.write_text('def main : Nat := 0;', encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "ordinary test"):
                why.bindings(path)
            path.write_text('private def hidden : Nat := 2; -- def main : Nat := hidden;\ndef result : Nat := 3;', encoding="utf-8")
            self.assertEqual(list(why.bindings(path)), ["result"])
            path.with_suffix(".golden").touch()
            with self.assertRaisesRegex(ValueError, "ordinary test"):
                why.bindings(path)


if __name__ == "__main__":
    unittest.main()
