"""Cost recurrence and rejection cases for checked first-order list folds."""

import sys
import tempfile
import unittest
from contextlib import chdir
from pathlib import Path

from lab_cost import analyze, compare_identity
from lab_ornament import generate

STD = Path(__file__).resolve().parents[1] / "std"
SUFFIXES = (STD.parent / "tools/experimental/cost.ouro").read_text(encoding="utf-8").split("\ndef ", 1)[1]
SUFFIXES = "def " + SUFFIXES.strip()
LIFTED = """def add_list (A : Type) : List A -> List A -> List A :=
    fix lift (xs : List A) (ys : List A) : List A := match xs with
    | Nil => ys
    | Cons item rest => Cons A item (lift rest ys)
    end;"""
IDENTITY = """
def ouro_laws_left (xs : List Nat) : List Nat := append Nat xs (Nil Nat);
def ouro_laws_right (xs : List Nat) : List Nat := xs;
"""


class LabCostTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name).resolve()
        std = root / "std"
        std.mkdir()
        for name in ("types.ouro", "prelude.ouro"):
            (std / name).write_bytes((STD / name).read_bytes())
        self.closure = [std / "types.ouro", std / "prelude.ouro"]
        self.unit = root / "examples" / "test.ouro"
        self.unit.parent.mkdir()

    def analyze_source(self, source: str, name: str = "suffix_lengths"):
        self.unit.write_text('import "../std/prelude.ouro";\n' + source, encoding="utf-8")
        return analyze(self.unit, name, units=[*self.closure, self.unit])

    def test_prelude_and_lifted_add(self):
        for name, cells in (("length", "0"), ("append", "n")):
            with self.subTest(name=name):
                self.assertEqual(analyze(STD / "prelude.ouro", name), [
                    f"COST {name} n=length(xs)", "  list_visits <= n + 1",
                    f"  cons_allocations <= {cells}", "  time O(n)",
                ])
        self.assertEqual(self.analyze_source(LIFTED, "add_list"), [
            "COST add_list n=length(xs)", "  list_visits <= n + 1",
            "  cons_allocations <= n", "  time O(n)",
        ])
        self.assertIn("  cons_allocations <= n", analyze(STD / "listx.ouro", "rev_append"))

    def test_cost_of_generated_ornament_with_its_checked_witness(self):
        source = generate(STD / "prelude.ouro", "add")
        self.assertEqual(self.analyze_source(source, "add_list"), [
            "COST add_list n=length(xs)", "  list_visits <= n + 1",
            "  cons_allocations <= n", "  time O(n)",
        ])

    def test_identity_cost_is_bound_to_both_expressions(self):
        source = 'import "../std/prelude.ouro";' + IDENTITY
        units = [*self.closure, self.unit]
        self.unit.write_text(source, encoding="utf-8")
        expected = ["  list_visits <= n + 1 -> 0", "  cons_allocations <= n -> 0"]
        self.assertEqual(compare_identity(self.unit, "append", units=units), expected)
        with chdir(self.unit.parent):
            relative = Path(self.unit.name)
            self.assertEqual(compare_identity(relative, "append", units=units), expected)
            with self.assertRaisesRegex(ValueError, "outside the checked closure"):
                compare_identity(relative, "append", units=self.closure)
        for altered in [source.replace("xs (Nil Nat)", "(Nil Nat) xs"),
                        source.replace(":= xs;", ":= append Nat (Nil Nat) xs;")]:
            self.unit.write_text(altered, encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "expression in the identity proof"):
                compare_identity(self.unit, "append", units=units)

    def test_analysis_depth_is_rejected_for_both_cost_checks(self):
        depth = sys.getrecursionlimit()
        helper = LIFTED.replace("add_list", "helper").replace("Nil => ys", "Nil => " + "(" * depth + "ys" + ")" * depth)
        caller = LIFTED.replace("Nil => ys", "Nil => helper A xs ys")
        source = f'import "../std/prelude.ouro";\n{helper}\n{caller}' + IDENTITY.replace("append", "add_list")
        self.unit.write_text(source, encoding="utf-8")
        for check in (analyze, compare_identity):
            with self.subTest(check=check.__name__):
                with self.assertRaisesRegex(ValueError, "unsupported cost analysis depth") as caught:
                    check(self.unit, "add_list", units=[*self.closure, self.unit])
                self.assertNotIn(": add_list:", str(caught.exception))

    def test_triangular_visits_and_contracts(self):
        contracts = "-- @time O(n^2)\n-- @allocations <= n\n-- @bound(nodes <= 80)\n\n"
        self.assertEqual(self.analyze_source(contracts + SUFFIXES), [
            "COST suffix_lengths n=length(xs)", "  list_visits <= binom(n,2) + 2*n + 1",
            "  cons_allocations <= n", "  time O(n^2)",
            "  VERIFIED @time O(n^2)", "  VERIFIED @allocations <= n",
        ])
        with self.assertRaisesRegex(ValueError, r"contract violated: @time O\(n\).*binom"):
            self.analyze_source("-- @time O(n)\n" + SUFFIXES)
        with self.assertRaisesRegex(ValueError, r"contract violated: @allocations <= 0"):
            self.analyze_source("-- @allocations <= 0\n" + SUFFIXES)
        with self.assertRaisesRegex(ValueError, r"contract violated: @time O\(1\)"):
            self.analyze_source("-- @time O(1)\n" + LIFTED, "add_list")

    def test_bounds_compose_for_allocations_and_visits(self):
        source = LIFTED.replace("Cons A item (lift rest ys)", "append(A, rest, lift rest ys,)")
        self.assertEqual(self.analyze_source(source, "add_list")[1:4], [
            "  list_visits <= binom(n,2) + 2*n + 1", "  cons_allocations <= binom(n,2)", "  time O(n^2)",
        ])
        with self.assertRaisesRegex(ValueError, r"contract violated: @allocations <= n"):
            self.analyze_source("-- @allocations <= n\n" + source, "add_list")
        current = SUFFIXES.replace("length Nat rest", "length Nat xs")
        self.assertIn("  list_visits <= binom(n,2) + 3*n + 1", self.analyze_source(current))
        extra = LIFTED.replace("| Nil => ys", "| Nil => Cons A item ys").replace("(ys : List A)", "(item : A) (ys : List A)")
        extra = extra.replace("List A -> List A -> List A", "List A -> A -> List A -> List A")
        extra = extra.replace("Cons item rest", "Cons _ rest").replace("lift rest ys", "lift rest item ys")
        with self.assertRaisesRegex(ValueError, r"contract violated: @allocations <= n .*n \+ 1"):
            self.analyze_source("-- @allocations <= n\n" + extra, "add_list")

    def test_annotation_scope_and_syntax(self):
        unrelated = '-- @time O(n)\ndef text : Nat := Z; -- @time O(1)\n'
        self.assertEqual(self.analyze_source(unrelated + SUFFIXES)[-1], "  time O(n^2)")
        private = "-- @time O(n^2)\nprivate\n-- @allocations <= n\n"
        self.assertEqual(self.analyze_source(private + SUFFIXES)[-2:],
                         ["  VERIFIED @time O(n^2)", "  VERIFIED @allocations <= n"])
        for annotation, message in [
            ("-- @time O(log n)", "invalid cost contract"),
            ("-- @time O(n^2)\n-- @space O(1)", "unsupported cost contract @space"),
            ("-- @time O(n^2)\nprivate\n-- @space O(1)", "unsupported cost contract @space"),
            ("private\n-- @time O(n)", "contract violated: @time"),
            ("-- @allocations <= n\nprivate\n-- @allocations <= 0", "duplicate cost contract"),
            ("-- @allocations < n", "invalid cost contract"),
            ("-- @allocations <= n\n-- @allocations <= 0", "duplicate cost contract"),
        ]:
            with self.subTest(annotation=annotation), self.assertRaisesRegex(ValueError, message):
                self.analyze_source(annotation + "\n" + SUFFIXES)

    def test_bare_carriage_return_does_not_end_an_ouro_comment(self):
        source = 'import "../std/prelude.ouro";\n-- hidden\r' + " ".join(LIFTED.split()) + "\n"
        self.unit.write_bytes(source.encode("utf-8"))
        with self.assertRaisesRegex(ValueError, "unknown name 'add_list'"):
            analyze(self.unit, "add_list")

    def test_unsupported_work_and_recursion(self):
        for branch, reason in [
            ("opaque (lift rest ys)", "unknown name 'opaque'"),
            ("lift xs ys", "immediate tail"),
            ("lift rest (lift rest ys)", "found 2"),
            ("Cons A item ys", "found 0"),
            ("lift rest (append A ys ys)", "first list length is unknown"),
            ("append A (lift rest ys) ys", "first list length is unknown"),
            ("let unused := length A rest in lift rest ys", "unsupported"),
            ("ys (lift rest ys)", "unsupported call"),
        ]:
            with self.subTest(branch=branch), self.assertRaisesRegex(ValueError, reason):
                self.analyze_source(LIFTED.replace("Cons A item (lift rest ys)", branch), "add_list")
        with self.assertRaisesRegex(ValueError, "unsupported"):
            analyze(STD / "prelude.ouro", "map")

    def test_all_branches_and_trailing_code_are_consumed(self):
        for source in [
            SUFFIXES.replace("| Nil => Nil Nat", ""),
            SUFFIXES.replace("| Nil => Nil Nat", "| Nil => Nil Nat | Nil => Nil Nat"),
            SUFFIXES.replace("| Nil => Nil Nat", "| Other => Nil Nat"),
            SUFFIXES.replace("end;", "end (length Nat xs);"),
            SUFFIXES.replace("match xs", "match (copy Nat xs)"),
            SUFFIXES.replace("Cons _ rest", "Cons _ xs"),
            SUFFIXES.replace("Cons _ rest", "Cons _ go"),
            SUFFIXES.replace("Cons _ rest", "Cons S rest"),
        ]:
            with self.subTest(source=source), self.assertRaisesRegex(ValueError, "unsupported"):
                self.analyze_source(source)
        reverse = SUFFIXES.replace("| Nil => Nil Nat\n    ", "").replace("    end", "    | Nil => Nil Nat end")
        self.assertEqual(self.analyze_source(reverse), self.analyze_source(SUFFIXES))

    def test_names_and_the_checked_import_closure(self):
        self.analyze_source(SUFFIXES)
        with self.assertRaisesRegex(ValueError, "outside the checked closure"):
            analyze(self.unit, "suffix_lengths", units=[self.unit])
        with self.assertRaisesRegex(ValueError, "selected file"):
            analyze(self.unit, "length")
        with self.assertRaisesRegex(ValueError, "ambiguous name 'Cons'"):
            self.analyze_source("def Cons := expensive;\n" + SUFFIXES)
        with self.assertRaisesRegex(ValueError, "ambiguous name 'S'"):
            self.analyze_source("axiom S : Nat -> Nat;\n" + SUFFIXES)
        self.unit.write_text('import "../std/prelude.ouro" as P exposing (length);\n' + SUFFIXES, encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "unsupported import"):
            analyze(self.unit, "suffix_lengths")
        fake = (STD / "types.ouro").read_text(encoding="utf-8").replace("Cons : A -> List A", "Cons : List A -> A")
        self.closure[0].write_text(fake, encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "unsupported List family"):
            self.analyze_source(SUFFIXES)


if __name__ == "__main__":
    unittest.main()
