"""Tests for the checked collection membership planner."""

import tempfile
import unittest
from pathlib import Path

from lab_collections import generate


class CollectionPlanTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "input.ouro"

    def plan(self, source: str, name: str = "keys") -> str:
        self.path.write_text(source, encoding="utf-8")
        return generate(self.path, name)

    def test_dense_table_uses_the_source_operation_and_covers_every_key(self):
        source = """
            static def keys : List Nat := [0x2, Z, 0b10, 0_3,];
            def contains (key : Nat) : Bool := elem(Nat, eq_nat, key, keys,);
            def ordered : List Nat := keys;
        """
        result = self.plan(source)
        self.assertIn("static def lab_keys_table : List Bool := [contains 0, contains 1, contains 2, contains 3];",
                      result)
        self.assertIn("| Nil => contains lab_key", result)
        self.assertIn("| Cons value rest =>", result)
        self.assertIn("end) lab_keys_table lab_key", result)
        self.assertIn("lab_key_property (contains lab_key) -> lab_key_property (lab_keys_member lab_key)", result)
        for key in range(4):
            self.assertIn(f"| Z => lab_keys_refl (contains {key})", result)
        self.assertIn("lab_keys_refl (contains (S (S (S (S lab_key_3)))))", result)
        self.assertIn("let certificate := lab_keys_member_correct in Z;", result)
        self.assertNotIn("axiom", result)
        self.assertEqual(self.path.read_text(encoding="utf-8"), source)
        self.assertEqual(generate(self.path, "keys"), result)

    def test_size_and_density_choose_between_table_and_original_list(self):
        for keys, use_table in [
            ("", False), ("0", False), ("0,1", False), ("2,0,2", True),
            ("0,1,7,2", True), ("0,7,7,2", False), ("0,1,2,3,4,8", False),
        ]:
            with self.subTest(keys=keys):
                result = self.plan(f"def keys : List Nat := [{keys}]; "
                                   "def has (x : Nat) : Bool := mem Nat eq_nat x keys;")
                self.assertEqual("lab_keys_table" in result, use_table)
                if not use_table:
                    self.assertIn(": Bool := has lab_key;", result)
                    self.assertIn("lab_keys_refl (has lab_key);", result)

    def test_custom_comparison_stays_on_the_source_query(self):
        source = """
            def keys : List Nat := [0, 1, 2];
            def custom (x : Nat) : Bool := mem Nat same_remainder x keys;
        """
        result = self.plan(source)
        self.assertNotIn("lab_keys_table", result)
        self.assertNotIn("eq_nat", result)
        self.assertIn(": Bool := custom lab_key;", result)
        mixed = self.plan(source + "def ordinary (x : Nat) : Bool := elem Nat eq_nat x keys;")
        self.assertIn("[ordinary 0, ordinary 1, ordinary 2]", mixed)
        self.assertNotIn("custom", mixed)
        shadow = self.plan("def eq_nat (x y : Nat) : Bool := True;" + source.replace("same_remainder", "eq_nat"))
        self.assertNotIn("lab_keys_table", shadow)

    def test_arrow_signatures_and_inferred_literal_types(self):
        for definition, binder in [("[0,1,2]", "value"), ("([0,1,2] : List Nat)", "(value : Nat)")]:
            with self.subTest(definition=definition, binder=binder):
                result = self.plan(f"static def keys := {definition}; def query : Nat -> Bool := "
                                   f"fun {binder} => elem Nat eq_nat value keys;")
                self.assertIn("[query 0, query 1, query 2]", result)
        wide = self.plan("def keys : List Nat := [0,1," + "9" * 5000 + "]; "
                         "def query (x : Nat) : Bool := mem Nat eq_nat x keys;")
        self.assertNotIn("lab_keys_table", wide)

    def test_requires_an_exported_direct_membership_application(self):
        for query in [
            "-- def ignored (x : Nat) : Bool := mem Nat eq_nat x keys;",
            'def prose := r#"def ignored (x : Nat) : Bool := mem Nat eq_nat x keys;"#;',
            "private def hidden (x : Nat) : Bool := mem Nat eq_nat x keys;",
            "def other (x : Nat) : Bool := mem Nat eq_nat x elsewhere;",
            "def other (x : Nat) : Bool := mem Nat eq_nat 3 keys;",
            "def other (x : Nat) : Bool := mem Nat eq_nat x keys |> notb;",
            "def other (keys : Nat) : Bool := mem Nat eq_nat keys keys;",
            "def fake (x : Nat) : Bool := imem Nat eq_nat x keys;",
            "def people := keys;",
            "def mem := fake; def has (x : Nat) : Bool := mem Nat eq_nat x keys;",
        ]:
            with self.subTest(query=query), self.assertRaisesRegex(ValueError, "public membership query"):
                self.plan("def keys : List Nat := [3,0,3];\n" + query)

    def test_requires_one_named_public_literal_list(self):
        for source in [
            "private def keys : List Nat := [];",
            'def text := "def keys : List Nat := [1]";',
            "def keys : List Nat := []; def keys : List Nat := [0];",
            "def unrelated : List Nat := [1];",
        ]:
            with self.subTest(source=source), self.assertRaisesRegex(ValueError, "one public collection"):
                self.plan(source)
        for definition in ["Nat := 0", "List Nat := other", "List Nat := [..rest]", "List Nat := [1 2]",
                           "List Nat := [,]", "List Nat := [1,,]", "List Nat := [x]", "List Nat := [0x_F]",
                           "List Nat := [0b2]", "List Nat := [3__0]", "List Nat := [1] |> reverse"]:
            with self.subTest(definition=definition), self.assertRaisesRegex(ValueError, "literal List Nat"):
                self.plan(f"def keys : {definition};")

    def test_public_and_local_names_are_unambiguous(self):
        source = "def keys : List Nat := [0,1,2]; def lab_key_1 (x : Nat) : Bool := mem Nat eq_nat x keys;"
        result = self.plan(source)
        self.assertIn("(lookup_key : Nat)", result)
        self.assertIn("| Nil => lab_key_1 lookup_key", result)
        self.assertNotIn("| S lab_key_1 =>", result)
        with self.assertRaisesRegex(ValueError, "generated name 'lab_keys_member'"):
            self.plan(source + " def lab_keys_member := Z;")
        with self.assertRaisesRegex(ValueError, "invalid collection name"):
            self.plan(source, "keys; def injected")

    def test_repository_example_covers_both_representations(self):
        example = Path(__file__).resolve().parents[1] / "tools" / "experimental" / "collections.ouro"
        self.assertIn("[has_key 0, has_key 1, has_key 2, has_key 3]", generate(example, "keys"))
        self.assertIn(": Bool := has_sparse_key lab_key;", generate(example, "sparse_keys"))


if __name__ == "__main__":
    unittest.main()
