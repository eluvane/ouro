"""Tests for Nat-to-list functional ornaments."""

import tempfile
import unittest
from pathlib import Path

from lab_ornament import generate

PRELUDE = Path(__file__).resolve().parents[1] / "std" / "prelude.ouro"


class OrnamentTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "operation.ouro"

    def source(self, text: str, name: str) -> str:
        self.path.write_text(text, encoding="utf-8")
        return generate(self.path, name)

    def test_prelude_add_lifts_to_polymorphic_concatenation(self):
        source = generate(PRELUDE, "add")
        self.assertIn("def add_list (A : Type) : List A -> List A -> List A :=", source)
        self.assertIn("| Nil => ys\n    | Cons item rest => Cons A item (lift rest ys)", source)
        self.assertIn("(P : Nat -> Type) -> P (length A (add_list A xs ys)) -> "
                      "P (add (length A xs) (length A ys))", source)
        self.assertIn("=> prove rest ys (fun (n : Nat) => P (S n)) witness", source)
        static = source.split("static def add_list_verified : Nat :=", 1)[1]
        self.assertIn("(h : P (length A (Nil A))) : P Z := h in", static)
        self.assertIn("(h : P (length A (Cons A item rest))) : P (S (length A rest)) := h in", static)
        self.assertIn("let witness := add_list_length in Z;", static)

    def test_accumulator_uses_the_same_head_in_a_different_position(self):
        source = self.source("""
          def gather : Nat -> Nat -> Nat := fix advance (n acc : Nat) : Nat :=
            match n with | S n => advance(n, S(acc),) | Z => acc end;
        """, "gather")
        self.assertIn("| Nil => ys\n    | Cons item rest => lift rest (Cons A item ys)", source)
        self.assertIn("=> prove rest (Cons A item ys) P witness", source)
        self.assertIn("P (gather (length A xs) (length A ys))", source)

    def test_uniform_function_name_does_not_determine_the_translation(self):
        source = self.source("""
          def add : Nat -> Nat := fix loop (size : Nat) : Nat :=
            match size with | Z => Z | S k => S (S (loop k)) end;
        """, "add")
        self.assertIn("| Nil => Nil A\n    | Cons item rest => Cons A item (Cons A item (lift rest))", source)
        self.assertIn("=> prove rest (fun (n : Nat) => P (S (S n))) witness", source)
        self.assertIn("P (add (length A xs))", source)

    def test_three_arguments_and_reconstructed_scrutinee(self):
        source = self.source("""
          def choose : Nat -> Nat -> Nat -> Nat := fix loop (n left right : Nat) : Nat :=
            match n with | Z => right | S k => loop k n left end;
        """, "choose")
        self.assertIn("| Nil => zs\n    | Cons item rest => lift rest (Cons A item rest) ys", source)
        self.assertIn("=> prove rest (Cons A item rest) ys P witness", source)
        self.assertIn("P (choose (length A xs) (length A ys) (length A zs))", source)

    def test_nonrecursive_step_and_pattern_shadowing(self):
        source = self.source("""
          def drop_one : Nat -> Nat := fix project (n : Nat) : Nat :=
            match n with | Z => n | S n => n end;
        """, "drop_one")
        self.assertIn("| Nil => Nil A\n    | Cons item rest => rest", source)
        self.assertEqual(source.count("=> witness"), 2)

    def test_names_in_the_source_cannot_capture_the_proof_goal(self):
        for name, result in [
            ("xs", "P (xs (length A xs'))"),
            ("P", "P' (P (length A xs))"),
            ("A", "P (A (length A' xs))"),
            ("prove", "fix prove' (xs : List A)"),
        ]:
            with self.subTest(name=name):
                source = self.source(f"""
                  def {name} : Nat -> Nat := fix go (first : Nat) : Nat :=
                    match first with | Z => Z | S _ => first end;
                """, name)
                self.assertIn(result, source)

    def test_scope_and_lexical_selection(self):
        text = '''
          -- def claimed : Nat -> Nat := fix ...
          def text := "def claimed : Nat -> Nat :=";
          private def hidden : Nat -> Nat := fix h (n : Nat) : Nat := match n with | Z => Z | S k => k end;
          def real : Nat -> Nat := fix go (n : Nat) : Nat := match n with | Z => Z | S tail => tail end;
        '''
        self.assertIn("def real_list ", self.source(text, "real"))
        for name, message in [("claimed", "not found"), ("hidden", "public"), ("real; def", "invalid")]:
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, message):
                self.source(text, name)
        with self.assertRaisesRegex(ValueError, "multiple definitions"):
            self.source(text + text, "real")

    def test_outside_the_fragment_is_rejected(self):
        for base, step, message in [
            ("S Z", "k", "no list element"),
            ("loop n m", "k", "immediate predecessor"),
            ("m", "loop n m", "immediate predecessor"),
            ("m", "loop k", "fully applied"),
            ("m", "loop k (loop k m)", "nested recursive"),
            ("m", "add k m", "unsupported application"),
            ("m", "unbound", "unsupported branch term"),
            ("m", "S", "one argument"),
        ]:
            with self.subTest(base=base, step=step), self.assertRaisesRegex(ValueError, message):
                self.source(f"""
                  def example : Nat -> Nat -> Nat := fix loop (n m : Nat) : Nat :=
                    match n with | Z => {base} | S k => {step} end;
                """, "example")

    def test_signature_recursion_and_coverage_are_checked(self):
        for source, message in [
            ("def item : Bool -> Nat := Z;", "expected 'Nat'"),
            ("def item : Nat -> Nat := fix go (x y : Nat) : Nat := x;", "expected 1 Nat fix"),
            ("def item : Nat -> Nat := fix go (x : Nat) : Nat := match y with", "expected 'x'"),
            ("def item : Nat -> Nat := fix go (x : Nat) : Nat := match x with | Z => Z | Z => Z end;",
             "one Z branch"),
            ("def item : Nat -> Nat := fix go (x : Nat) : Nat := match x with | Z => Z | S k => k;",
             "expected 'end'"),
        ]:
            with self.subTest(source=source), self.assertRaisesRegex(ValueError, message):
                self.source(source, "item")


if __name__ == "__main__":
    unittest.main()
