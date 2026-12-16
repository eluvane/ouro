#!/usr/bin/env python3
"""Public API header and baseline preservation contracts; no native claims."""
from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import api_baseline_regen as api


class SignatureContracts(unittest.TestCase):
    def signature(self, text):
        return api.collect_signature(text.splitlines(), 0, "std/api.ouro")[0]

    def test_existing_one_line_hash(self):
        signature = self.signature("def stable_api : Nat := Z; -- public")
        self.assertEqual(signature, "def stable_api : Nat")
        self.assertEqual(f"{api.hash_text(signature):x}", "4ca5958dd1a1ccef")

    def test_continuation_and_comments_equal_one_line_header(self):
        one = "def continued (x : Nat) : Nat := x;"
        many = "def continued (x : Nat) -- comment\n\t-- another comment\n : Nat\n := x;"
        self.assertEqual(self.signature(one), self.signature(many))

    def test_static_modifier_is_part_of_the_public_header(self):
        signature = self.signature("static -- constant\n def table : Nat := 9;")
        self.assertEqual(signature, "static def table : Nat")
        self.assertEqual(f"{api.hash_text(signature):x}", "df6378caf14f6343")

    def test_same_first_line_changed_result_changes_hash(self):
        first = "def continued (x : Nat)\n"
        before = self.signature(first + " : Nat := x;")
        after = self.signature(first + " : Bool := True;")
        self.assertNotEqual(api.hash_text(before), api.hash_text(after))

    def test_body_is_excluded(self):
        first = "def continued (x : Nat)\n : Nat := "
        self.assertEqual(self.signature(first + "x;"),
                         self.signature(first + "S x; -- changed body"))

    def test_nested_assignment_stays_in_header(self):
        source = "def defaulted {A : Type} (x : Nat := 30)\n : Nat := x;"
        self.assertEqual(self.signature(source),
                         "def defaulted {A : Type} (x : Nat := 30) : Nat")

    def test_quoted_markers_stay_in_header(self):
        for literal in ['"left := -- right"', 'r#"left := -- right"#']:
            with self.subTest(literal=literal):
                source = f"def key : Eq String {literal}\n {literal} := witness;"
                self.assertEqual(self.signature(source),
                                 f"def key : Eq String {literal} {literal}")

    def test_triple_quoted_signature_keeps_embedded_declarations_and_delimiters(self):
        source = 'def key : Eq String """\nraw " := --\ndef hidden : Nat := Z;\n""" value := body;'
        self.assertEqual(self.signature(source), 'def key : Eq String """ raw " := -- def hidden : Nat := Z; """ value')

    def test_character_boundaries_and_primed_names(self):
        source = "def key' : Eq Char ')' ')'\n := witness;"
        self.assertEqual(self.signature(source), "def key' : Eq Char ')' ')'")

    def test_malformed_and_unterminated_headers_fail(self):
        for source in ["def incomplete : Nat", "def incomplete : Nat;",
                       "def incomplete (x : Nat := x;", "def incomplete ] := x;",
                       'def incomplete : Eq String "unfinished',
                       'def incomplete : Eq String r#"unfinished',
                       "def incomplete : Eq Char 'unfinished"]:
            with self.subTest(source=source), self.assertRaisesRegex(
                    ValueError, "std/api.ouro:1: (malformed|unterminated) API signature"):
                self.signature(source)

    def test_next_declaration_cannot_finish_header(self):
        for declaration in ["def next : Nat := Z;", "axiom Next : Type;",
                            "inductive Next : Type := | New : Next;",
                            "private def next : Nat := Z;"]:
            with self.subTest(declaration=declaration), self.assertRaisesRegex(
                    ValueError, "unterminated API signature"):
                self.signature("def incomplete : Nat\n" + declaration)

class InventoryContracts(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.module = root / "std" / "api.ouro"
        self.module.parent.mkdir()
        self.baseline = root / "api_surface.tsv"
        self.baseline.write_text(api.HEADER + "\n", encoding="utf-8")
        self.report = root / "report.json"
        self.enterContext(patch.multiple(api, ROOT=root, BASELINE=self.baseline, BASELINE_FRAGMENT_DIR=root / "fragments"))
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))

    def run_baseline(self, *args):
        return api.main([*args, "--report", str(self.report)])

    def test_removed_renamed_private_and_moved_exports(self):
        original = "def visible : Nat := Z;\n"
        moved = self.module.with_name("moved.ouro")
        self.module.write_text(original, encoding="utf-8")
        self.assertEqual(self.run_baseline(), 0)
        snapshot = self.baseline.read_bytes()
        for replacement in ("", "private " + original, original.replace("visible", "renamed"), "-- moved"):
            with self.subTest(replacement=replacement):
                self.module.write_text(replacement, encoding="utf-8")
                if replacement == "-- moved":
                    moved.write_text(original, encoding="utf-8")
                self.assertEqual(self.run_baseline("--check"), 1)
                self.assertEqual(json.loads(self.report.read_text())["members"]["removed"], ["std/api.ouro::visible"])
                self.assertEqual(self.baseline.read_bytes(), snapshot)

    def test_check_detects_extractor_omitting_an_available_definition(self):
        self.module.write_text("def live_export : Nat := Z;\n", encoding="utf-8")
        self.assertEqual(self.run_baseline(), 0)
        snapshot = self.baseline.read_bytes()
        self.assertEqual([row[1] for row in api.rows_for(self.module)], ["live_export"])
        with patch.object(api, "rows_for", return_value=[]):
            self.assertEqual(self.run_baseline("--check"), 1)
            self.assertEqual(self.run_baseline(), 1)
            self.assertEqual(self.baseline.read_bytes(), snapshot)
            self.assertEqual(self.run_baseline("--allow-removals"), 0)
            self.assertNotIn("live_export", self.baseline.read_text(encoding="utf-8"))

    def test_metadata_survives_only_while_the_source_exports_the_name(self):
        self.module.write_text("record Pairing : Type where\n field : Nat;\nend;\n"
                               "def continued (x : Nat)\n : Nat := x;\n", encoding="utf-8")
        self.assertEqual(self.run_baseline(), 0)
        text = self.baseline.read_text(encoding="utf-8")
        self.assertIn("# def Pairing_field (p : Pairing) : Nat", text)
        self.baseline.write_text(text.replace("\tstd\tpublic", "\tmaintainer\tplanned"), encoding="utf-8")
        self.assertEqual(self.run_baseline("--check"), 0)
        self.module.write_text("private record Pairing : Type where field : Nat; end;\n"
                               "def continued (x : Nat) : Nat := x;\n", encoding="utf-8")
        self.assertEqual(self.run_baseline("--check"), 1)
        self.assertEqual(json.loads(self.report.read_text())["members"]["removed"], ["std/api.ouro::Pairing_field"])

    def test_multiline_literals_and_comments_cannot_supply_exports(self):
        self.module.write_text('def text : String := """\ndef phantom : Nat := Z;\n""";\n'
                               'def raw : String := r#"\nrecord Fake : Type where x : Nat; end;\n"#;\n'
                               '-- def comment : Nat := Z;\ndef visible : Nat := Z;\n', encoding="utf-8")
        self.assertEqual([row[1] for row in api.rows_for(self.module)], ["text", "raw", "visible"])

    def test_static_visibility_and_ordinary_identifier(self):
        self.module.write_text(
            "static def first := 9;\n"
            "private -- internal\n static -- computed\n def hidden := 9;\n"
            "static -- public\n def total : Nat := first;\n"
            "def static : Nat := first;\n"
            "def alias : Nat := static -- final operand\n def next : Nat := alias;\n",
            encoding="utf-8",
        )
        self.assertEqual([(row[1], row[3]) for row in api.rows_for(self.module)], [
            ("first", "static def first"), ("total", "static def total : Nat"),
            ("static", "def static : Nat"), ("alias", "def alias : Nat"), ("next", "def next : Nat"),
        ])

    def test_record_projection_binders_and_comments_match_the_generated_header(self):
        self.module.write_text("record Datum : Type where constructor p; value : -- pick a binder\n _p; end;\n"
                               "record Plain : Type where value : Module@p; end;\n", encoding="utf-8")
        self.assertEqual([row[3] for row in api.rows_for(self.module)], [
            "def Datum_value (__p : Datum) : _p", "def Plain_value (p : Plain) : Module@p",
        ])


if __name__ == "__main__":
    unittest.main()
