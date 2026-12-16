"""Tests for selecting public list functions for law generation."""

import tempfile
import unittest
from pathlib import Path

from law_terms import Function, functions, scoped_types


class LawTermsTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def unit(self, name: str, source: str) -> Path:
        path = self.root / name
        path.write_text(source, encoding="utf-8")
        return path

    def test_explicit_grouped_arrow_and_mixed_domains(self):
        root = self.unit("root.ouro", """
            def identity : List Nat -> List Nat := fun xs => xs;
            def group (xs ys : List Nat) : List Nat := xs;
            def mixed (xs : List Nat) : List Nat -> List Nat := fun ys => xs;
            def binary_count (xs ys : List Nat) : Nat := Z;
            def count : (List Nat) -> Nat := fun xs => Z;
            def inferred := identity;
            def bool_result (xs : List Nat) : Bool := True;
            def nested (xs : List (List Nat)) : Nat := Z;
            def three (xs ys zs : List Nat) : List Nat := zs;
            def late (xs : List Nat) (A : Type) : List Nat := xs;
        """)
        self.assertEqual(functions([root], None), [
            Function("identity", "identity", 1, "List Nat"),
            Function("group", "group", 2, "List Nat"),
            Function("mixed", "mixed", 2, "List Nat"),
            Function("count", "count", 1, "Nat"),
        ])
        with self.assertRaisesRegex(ValueError, "unsupported.*binary_count"):
            functions([root], ["binary_count"])

    def test_dependencies_defaults_and_explicit_transitive_selection(self):
        prelude = self.unit("prelude.ouro", """
            def map (A B : Type) (f : A -> B) : List A -> List B := body;
            def length (A : Type) : List A -> Nat := body;
            def append (A : Type) : List A -> List A -> List A := body;
            def eq_nat (left right : Nat) : Bool := body;
            def imported (xs : List Nat) : List Nat := xs;
        """)
        lists = self.unit("lists.ouro", """
            import "prelude.ouro";
            def rev_append (A : Type) : List A -> List A -> List A := body;
            def reverse_lin (A : Type) (xs : List A) : List A := xs;
            def nub (A : Type) (eq : A -> A -> Bool) (xs : List A) : List A := xs;
            def set_from_list (A : Type) (eq : A -> A -> Bool) : List A -> List A := body;
            def sort_insert (A : Type) (le : A -> A -> Bool) : List A -> List A := body;
        """)
        root = self.unit("root.ouro", """
            import "prelude.ouro", "lists.ouro",;
            def first (xs : List Nat) : Nat := Z;
            def second (xs : List Nat) : List Nat := xs;
        """)
        units = [prelude, lists, root]
        self.assertEqual(functions(units, None), [
            Function("first", "first", 1, "Nat"), Function("second", "second", 1, "List Nat"),
            Function("append", "append Nat", 2, "List Nat"), Function("length", "length Nat", 1, "Nat"),
            Function("map", "map Nat Nat S", 1, "List Nat"),
        ])
        self.assertEqual(functions(units, ["nub", "rev_append", "set_from_list", "reverse_lin", "imported"]), [
            Function("nub", "nub Nat eq_nat", 1, "List Nat"),
            Function("rev_append", "rev_append Nat", 2, "List Nat"),
            Function("set_from_list", "set_from_list Nat eq_nat", 1, "List Nat"),
            Function("reverse_lin", "reverse_lin Nat", 1, "List Nat"),
            Function("imported", "imported", 1, "List Nat"),
        ])
        with self.assertRaisesRegex(ValueError, "unsupported.*sort_insert"):
            functions(units, ["sort_insert"])

    def test_equality_must_be_public_and_have_the_expected_type(self):
        root = self.unit("root.ouro", """
            import "compare.ouro";
            def nub (A : Type) (eq : A -> A -> Bool) : List A -> List A := body;
        """)
        for definition in [
            "",
            "private def eq_nat : Nat -> Nat -> Bool := body;",
            "def eq_nat : Nat -> Nat := body;",
            "def eq_nat : Nat -> Bool -> Bool := body;",
            "def eq_nat : Nat -> Nat -> Nat := body;",
        ]:
            with self.subTest(definition=definition):
                dependency = self.unit("compare.ouro", definition)
                with self.assertRaisesRegex(ValueError, "unsupported.*nub"):
                    functions([dependency, root], ["nub"])
        dependency = self.unit("compare.ouro", "def eq_nat : Nat -> Nat -> Bool := body;")
        self.assertEqual(functions([dependency, root], ["nub"]), [
            Function("nub", "nub Nat eq_nat", 1, "List Nat"),
        ])

    def test_comments_literals_and_private_functions_are_not_exported(self):
        root = self.unit("root.ouro", '''
            -- def commented : List Nat -> Nat := body;
            def text := "def quoted : List Nat -> Nat := body;";
            def raw := r#"def raw_name : List Nat -> Nat := body;"#;
            def lines := """
            first
            def multiline : List Nat -> Nat := body;
            import "ignored.ouro" as Hidden;
            """;
            private def hidden (xs : List Nat) : Nat := Z;
            def visible (xs : List Nat) : List Nat := xs;
        ''')
        self.assertEqual(functions([root], None), [Function("visible", "visible", 1, "List Nat")])
        for name in ["commented", "quoted", "raw_name", "multiline", "absent", "visible Nat", "visible; def other"]:
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "unknown"):
                functions([root], [name])
        with self.assertRaisesRegex(ValueError, "private.*hidden"):
            functions([root], ["hidden"])
        with self.assertRaisesRegex(ValueError, "duplicate.*visible"):
            functions([root], ["visible", "visible"])
        with self.assertRaisesRegex(ValueError, "no supported public functions"):
            functions([root], [])

    def test_alias_or_selective_imports_fail_closed_even_in_a_dependency(self):
        root = self.unit("root.ouro", 'import "middle.ouro"; def local (xs : List Nat) : List Nat := xs;')
        for clause in ["as Lib", "as Lib exposing (length,)", "exposing (length,)"]:
            with self.subTest(clause=clause):
                middle = self.unit("middle.ouro", f'import "dependency.ouro" {clause};')
                with self.assertRaisesRegex(ValueError, r"middle\.ouro:1:.*plain imports"):
                    functions([middle, root], ["local"])

    def test_absence_of_eligible_functions_is_an_error(self):
        root = self.unit("root.ouro", "def named (n : Nat) : List Nat := Nil Nat;")
        for units in [[root], []]:
            with self.subTest(units=units), self.assertRaisesRegex(ValueError, "no supported public functions"):
                functions(units, None)

    def test_repository_list_signatures(self):
        std = Path(__file__).resolve().parents[1] / "std"
        units = [std / name for name in ("types.ouro", "prelude.ouro", "data.ouro", "natx.ouro", "listx.ouro")]
        self.assertEqual(scoped_types(units), ("_ouro_m_0_List", "_ouro_m_0_Nat"))
        self.assertEqual(functions(units, ["reverse_lin", "map", "nub", "append", "rev_append", "length"]), [
            Function("reverse_lin", "reverse_lin Nat", 1, "List Nat"),
            Function("map", "map Nat Nat S", 1, "List Nat"),
            Function("nub", "nub Nat eq_nat", 1, "List Nat"),
            Function("append", "append Nat", 2, "List Nat"),
            Function("rev_append", "rev_append Nat", 2, "List Nat"),
            Function("length", "length Nat", 1, "Nat"),
        ])

    def test_scoped_types_follow_unit_order_and_visibility(self):
        private_nat = self.unit("private.ouro", """
            private inductive Nat : Type := | Number : Nat;
            -- inductive List (A : Type) : Type := ...
            def doc := "inductive Nat : Type := ...";
        """)
        nats = self.unit("nats.ouro", "inductive Nat : Type := | Z : Nat | S : Nat -> Nat;")
        lists = self.unit("lists.ouro", "inductive List (A : Type) : Type := | Nil : List A;")
        self.assertIsNone(scoped_types([private_nat, lists]))
        self.assertIsNone(scoped_types([nats]))
        self.assertEqual(scoped_types([private_nat, nats, lists]), ("_ouro_m_2_List", "_ouro_m_1_Nat"))


if __name__ == "__main__":
    unittest.main()
