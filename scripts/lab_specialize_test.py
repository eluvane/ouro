"""Tests for specializing closed Nat programs with an open input."""

import tempfile
import unittest
from pathlib import Path

from lab_specialize import generate


EXAMPLES = Path(__file__).resolve().parents[1] / "tools" / "experimental" / "specialize.ouro"


class SpecializeTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.source = Path(directory.name) / "program.ouro"

    def test_examples_emit_the_residual_and_open_conversion_proof(self):
        for name, body in (
            ("increment_twice", "(S (S input))"),
            ("fold_known_branch", "(S input)"),
            ("branch_on_input", "(match input with | Z => (S Z) | S _ => Z end)"),
        ):
            with self.subTest(name=name):
                result = generate(EXAMPLES, name)
                function = f"{name}_specialized"
                self.assertEqual(result.splitlines()[0], f"def {function} (input : Nat) : Nat := {body};")
                self.assertIn(f"def {function}_correct (input : Nat) (predicate : Nat -> Type)", result)
                self.assertIn(f"(evidence : predicate (interpret_nat_program {name} input)) :", result)
                self.assertIn(f"predicate ({function} input) := evidence;", result)
                self.assertIn(f"static def {function}_checked : Nat := let witness := {function}_correct in Z;", result)

    def test_user_program_folds_nested_static_tests_and_keeps_dynamic_match(self):
        self.source.write_text('''
            import "specialize.ouro";
            -- def choose : NatProgram := ProgramZero;
            def label : String := "def choose := ProgramZero;";
            def choose : NatProgram := ProgramIfZero(
              ProgramIfZero(ProgramZero, ProgramInput, ProgramSucc ProgramZero),
              ProgramSucc ((ProgramSucc ProgramInput)),
              ProgramIfZero (ProgramSucc ProgramInput) ProgramZero ProgramInput,
            );
        ''', encoding="utf-8")
        self.assertEqual(generate(self.source, "choose").splitlines()[0],
                         "def choose_specialized (input : Nat) : Nat := (match input with | Z => (S (S input)) | S _ => input end);")

    def test_equal_branches_on_dynamic_input_keep_the_match(self):
        self.source.write_text("def choose := ProgramIfZero ProgramInput ProgramZero ProgramZero;", encoding="utf-8")
        self.assertIn("(match input with | Z => Z | S _ => Z end);", generate(self.source, "choose"))

    def test_dynamic_binders_do_not_capture_the_program_name(self):
        for name, argument, predicate in (("input", "input_", "predicate"), ("predicate", "input", "predicate_")):
            with self.subTest(name=name):
                self.source.write_text(f"def {name} := ProgramInput;", encoding="utf-8")
                result = generate(self.source, name)
                self.assertIn(f"({argument} : Nat) : Nat := {argument};", result)
                self.assertIn(f"({predicate} : Nat -> Type)", result)
                self.assertIn(f"{predicate} (interpret_nat_program {name} {argument})", result)

    def test_rejects_unsupported_and_malformed_programs(self):
        for body, message in (
            ("", "expected a NatProgram constructor"),
            ("ProgramSucc", "wrong arity for ProgramSucc: expected 1, got 0"),
            ("ProgramSucc ProgramSucc ProgramInput", "wrong arity for ProgramSucc: expected 1, got 0"),
            ("ProgramZero ProgramInput", "wrong arity for ProgramZero: expected 0, got 1"),
            ("ProgramIfZero()(ProgramInput)", "expected a NatProgram constructor"),
            ("ProgramIfZero (ProgramInput,,ProgramZero)", "expected a NatProgram constructor"),
            ("(ProgramInput,ProgramZero)", "unexpected comma"),
            ("ProgramSucc (ProgramInput", "unclosed"),
            ("ProgramInput)", "unexpected closing"),
            ("(ProgramZero) ProgramInput", "cannot take arguments"),
            ("ProgramIfZero ProgramZero ProgramInput foreign", "unsupported NatProgram constructor 'foreign'"),
        ):
            with self.subTest(body=body):
                self.source.write_text(f"def chosen : NatProgram := {body};", encoding="utf-8")
                with self.assertRaisesRegex(ValueError, message):
                    generate(self.source, "chosen")

    def test_requires_an_unambiguous_public_closed_definition(self):
        for source, message in (
            ("axiom chosen : NatProgram;", "no definition"),
            ("private static def chosen := ProgramZero;", "private program"),
            ("def chosen := ProgramZero; def chosen := ProgramInput;", "duplicate definition"),
            ("def chosen (n : Nat) : NatProgram := ProgramZero;", "expected a closed definition"),
            ("def chosen : Nat := Z;", "expected a closed definition"),
            ("def chosen := ProgramZero", "expected ';'"),
        ):
            with self.subTest(source=source):
                self.source.write_text(source, encoding="utf-8")
                with self.assertRaisesRegex(ValueError, message):
                    generate(self.source, "chosen")

    def test_reports_invalid_name_unreadable_file_and_lex_error(self):
        with self.assertRaisesRegex(ValueError, "invalid program name"):
            generate(self.source, "x; def forged")
        with self.assertRaisesRegex(ValueError, "cannot read source"):
            generate(self.source, "chosen")
        self.source.write_text('def text := "unterminated', encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "unclosed string"):
            generate(self.source, "chosen")


if __name__ == "__main__":
    unittest.main()
