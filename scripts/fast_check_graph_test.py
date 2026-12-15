"""Offline tests for selecting Ouro checks after an edit."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fast_check_graph import affected_roots, declaration_fingerprints, plan_changes
from repo_support import hash_json, sha256_bytes


class FastCheckGraphTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.cache = self.root / "cache"

    def write(self, name, source):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf-8")

    def test_reverse_closure_through_unlisted_import_and_cycle(self):
        self.write("lib/base.ouro", "def count : Nat := 1;")
        self.write("helper.ouro", 'import "./lib/base.ouro", "consumer.ouro";')
        self.write("consumer.ouro", 'import "helper.ouro" as H;')
        self.write("other.ouro", '-- import "lib/base.ouro";\ndef sample := r#"import \"helper.ouro\";"#;')
        selected = affected_roots(self.root, ["lib/base.ouro"], ["consumer.ouro", "other.ouro"], None)
        self.assertEqual(selected, ["consumer.ouro", "lib/base.ouro"])
        self.assertFalse(self.cache.exists())

    def test_removed_import(self):
        self.write("consumer.ouro", 'import "deleted.ouro";')
        selected = affected_roots(self.root, ["deleted.ouro"], ["consumer.ouro"], self.cache)
        self.assertEqual(selected, ["consumer.ouro"])

    def test_only_listed_roots_with_an_unlisted_change(self):
        self.write("test.ouro", 'import "helper.ouro", "removed.ouro";')
        self.write("helper.ouro", "def value : Nat := 42;")
        self.write("negative.ouro", "import 123;")
        for changed in ("helper.ouro", "removed.ouro"):
            roots = affected_roots(self.root, [changed, "negative.ouro"], ["test.ouro"], self.cache, include_changed=False)
            self.assertEqual(roots, ["test.ouro"])

    def test_cache_signatures_bodies_and_identical_size_changes(self):
        self.write("main.ouro", 'import "impl.ouro"; def entry : Nat := f;')
        self.write("impl.ouro", "private def f : Nat := 1;")
        args = (self.root, ["impl.ouro"], ["main.ouro"], self.cache)
        initial = plan_changes(*args)
        with patch("fast_check_graph.declaration_fingerprints", side_effect=AssertionError):
            warm = plan_changes(*args)
        self.assertEqual(initial.roots, warm.roots)
        self.assertEqual(warm.reused_files, 1)
        self.write("impl.ouro", "private def f : Nat := 2;")
        body = plan_changes(*args)
        self.assertEqual(body.declaration_changes, {"impl.ouro": {"f": "body"}})
        self.assertEqual(body.roots, ["impl.ouro", "main.ouro"])
        self.write("impl.ouro", "def f : Nat := 2; axiom lemmaA : Nat;")
        self.assertEqual(plan_changes(*args).declaration_changes, {"impl.ouro": {"f": "signature", "lemmaA": "added"}})
        (self.root / "impl.ouro").unlink()
        removed = plan_changes(*args)
        self.assertEqual(removed.roots, ["main.ouro"])
        self.assertEqual(removed.declaration_changes, {"impl.ouro": {"f": "removed", "lemmaA": "removed"}})

    def test_fingerprints_handle_nested_defaults_private_and_quoted_tokens(self):
        first = 'private static def f (x : Nat := 2) : String := ":= def fake";'
        original = declaration_fingerprints(first)
        self.assertEqual(set(original), {"f"})
        self.assertEqual(original, declaration_fingerprints(first.replace(" Nat", " -- trivia\n Nat")))
        body = declaration_fingerprints(first.replace("fake", "other"))
        signature = declaration_fingerprints(first.replace(" := 2)", " := 3)"))
        self.assertEqual(original["f"][0], body["f"][0])
        self.assertNotEqual(original["f"][1], body["f"][1])
        self.assertNotEqual(original["f"][0], signature["f"][0])
        self.assertEqual(original["f"][1], signature["f"][1])

    def test_expression_directives_are_part_of_the_body(self):
        source = "#macro triple(x) := x + x + x;\ndef f :=\n  #eval(#triple(2));\n#assert f;"
        fingerprints = declaration_fingerprints(source)
        self.assertEqual(set(fingerprints), {"#macro triple", "f"})
        changed = declaration_fingerprints(source.replace("(2)", "(3)"))
        self.assertEqual(fingerprints["f"][0], changed["f"][0])
        self.assertNotEqual(fingerprints["f"][1], changed["f"][1])
        self.assertEqual(fingerprints["#macro triple"], changed["#macro triple"])

    def test_only_changed_files_need_declaration_indexing(self):
        self.write("main.ouro", 'import "leaf.ouro";')
        self.write("leaf.ouro", "def answer : Nat := 42;")
        args = (self.root, ["leaf.ouro"], ["main.ouro"])
        with patch("fast_check_graph.declaration_fingerprints", side_effect=AssertionError):
            self.assertEqual(affected_roots(*args, None), ["leaf.ouro", "main.ouro"])
        with patch("fast_check_graph.declaration_fingerprints", wraps=declaration_fingerprints) as fingerprints:
            plan = plan_changes(*args, self.cache)
        self.assertEqual(plan.reused_files, 0)
        fingerprints.assert_called_once_with("def answer : Nat := 42;")

    def test_malformed_intermediate_and_independent_edit_share_the_plan(self):
        self.write("entry.ouro", 'import "broken.ouro";')
        self.write("broken.ouro", "import 123;")
        self.write("other.ouro", "def ready : Nat := 1;")
        self.write("unrelated.ouro", "def idle : Nat := 2;")
        plan = plan_changes(self.root, ["other.ouro"], ["entry.ouro", "unrelated.ouro"], None)
        self.assertEqual(plan.roots, ["broken.ouro", "entry.ouro", "other.ouro"])
        self.assertEqual(len(plan.issues), 1)
        self.assertIn("broken.ouro", plan.issues[0])

    def test_corrupt_rows_cannot_omit_a_consumer(self):
        self.write("main.ouro", 'import "leaf.ouro"; def entry : Nat := v;')
        self.write("leaf.ouro", "def v : Nat := 0;")
        args = (self.root, ["leaf.ouro"], ["main.ouro"], self.cache)
        expected = ["leaf.ouro", "main.ouro"]
        self.assertEqual(affected_roots(*args), expected)
        path = next(self.cache.glob("*.json"))
        path.write_text("{", encoding="utf-8")
        self.assertEqual(affected_roots(*args), expected)
        record = json.loads(path.read_text(encoding="utf-8"))
        record["files"]["main.ouro"] = {
            "source_sha256": sha256_bytes((self.root / "main.ouro").read_bytes()),
            "imports": [], "declarations": {},
        }
        record["files"]["leaf.ouro"]["declarations"] = {"f": None}
        record["sha256"] = hash_json(record["files"])
        path.write_text(json.dumps(record), encoding="utf-8")
        repaired = plan_changes(*args)
        self.assertEqual(repaired.roots, expected)
        self.assertEqual(repaired.reused_files, 0)

    def test_invalid_inputs_name_the_offending_file(self):
        self.write("entry.ouro", 'import "../outside.ouro";')
        with self.assertRaisesRegex(ValueError, "entry.ouro.*outside.ouro"):
            affected_roots(self.root, ["entry.ouro"], [], None)
        (self.root / "entry.ouro").write_bytes(b"\xff")
        with self.assertRaisesRegex(ValueError, r"entry\.ouro"):
            affected_roots(self.root, ["entry.ouro"], [], None)
        with self.assertRaisesRegex(ValueError, r"absent\.ouro"):
            affected_roots(self.root, [], ["absent.ouro"], None)


if __name__ == "__main__":
    unittest.main()
