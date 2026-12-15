import unittest
from textwrap import dedent

from fast_check_hints import source_hints


PAIR_HELPER = """\
def gather (initial : Registry) : List Nat :=
    let add_name (pair : Pair (List Nat) Registry) (name : List Nat) :=
      let (MkPair ids previous) := pair in
      let (MkPair id next) := intern previous name in
      MkPair (List Nat) Registry (Cons Nat id ids) next in
    work add_name initial;
"""

PAIR_BRANCH = """\
def walk (node : Expr) : Bool :=
    let (MkPair location expr) := peel 16 (Nothing (Pair Nat Nat)) node in
    match expr with
    | EHole _ => if let Just tokens := location then True else False
    | EVar _ => False
    end;
"""

RECORD_FIELD = """\
inductive Candidate : Type := | Atom : Nat -> Candidate | Empty : Candidate;
inductive Term : Type := | TermOf : Candidate -> Nat -> Nat -> Term;
def fresh (value : Term) : Bool :=
    let (TermOf expression _ _) := value in
    if let Atom ref := expression then True else False;
"""

ALIASES = """\
def Files : Type := List (Pair Nat Nat);
def run (budget limit : Nat) (files : Files) : Bool := True;
"""


class FastCheckHintsTests(unittest.TestCase):
    def test_return_type_of_local_pair_builder(self):
        self.assertEqual(source_hints("names.ouro", PAIR_HELPER), [
            "names.ouro:2:9: hint: Add an explicit pair return type to local function 'add_name'.",
        ])
        annotated = PAIR_HELPER.replace("(name : List Nat) :=", "(name : List Nat) : Pair (List Nat) Registry :=")
        self.assertEqual(source_hints("names.ouro", annotated), [])

    def test_disjoint_shape_does_not_require_annotation(self):
        for source in (
            PAIR_HELPER.replace(":= pair in", ":= another in"),
            PAIR_HELPER.replace("MkPair (List Nat) Registry", "save"),
            "def foo := let build (x : Nat) := MkPair Nat Nat x x in build 1;",
            "def foo (pair : Pair Nat Nat) : Nat := let (MkPair x y) := pair in x;",
        ):
            with self.subTest(source=source):
                self.assertEqual(source_hints("valid.ouro", source), [])

    def test_if_let_on_field_returned_by_call(self):
        self.assertEqual(source_hints("walk.ouro", PAIR_BRANCH.replace("\n", "\r\n")), [
            "walk.ouro:4:40: hint: Give destructured field 'location' an explicit type in this 'if let'.",
        ])
        for source in (
            PAIR_BRANCH.replace(":= location then", ":= (location : Maybe (Pair Nat Nat)) then"),
            PAIR_BRANCH.replace("EHole _", "EHole location"),
            PAIR_BRANCH.replace(":= peel 16 (Nothing (Pair Nat Nat)) node", ":= pair"),
            PAIR_BRANCH.replace("if let Just tokens", "let location : Maybe Nat := value in if let Just tokens"),
        ):
            with self.subTest(source=source):
                self.assertEqual(source_hints("walk.ouro", source), [])

    def test_if_let_on_field_of_concrete_constructor(self):
        self.assertEqual(source_hints("fresh.ouro", RECORD_FIELD), [
            "fresh.ouro:5:24: hint: Give destructured field 'expression' an explicit type in this 'if let'.",
        ])
        typed = RECORD_FIELD.replace(":= expression then", ":= (expression : Candidate) then")
        self.assertEqual(source_hints("fresh.ouro", typed), [])
        parameterized = RECORD_FIELD.replace("Term : Type", "Term (A : Type) : Type")
        self.assertEqual(source_hints("fresh.ouro", parameterized), [])

    def test_known_local_list_alias_and_parameter_position(self):
        source = ALIASES + 'def next : Bool := run (add 1 2) 12 [] ;'
        self.assertEqual(source_hints("alias.ouro", source), [
            "alias.ouro:3:37: hint: Use a typed Nil for argument 3 of 'run' with list alias 'Files'.",
        ])
        for sample in (
            source.replace("12 []", "12 (Nil (Pair Nat Nat))"),
            ALIASES + "def next : Bool := other run 1 2 [];",
            ALIASES + "def next (run : Nat -> Nat -> List Nat -> Bool) : Bool := run 1 2 [];",
            ALIASES + "def next : Bool := let run := other in run 1 2 [];",
            ALIASES.replace("List (Pair Nat Nat);", "List Nat -> Nat;") + "def next := run 1 2 [];",
            ALIASES.replace("budget limit : Nat", "Files : Type") + "def next := run Nat [];",
            "def next : Bool := imported 2 [];",
            "def simple (xs : List Nat) : Bool := True; def next := simple [];",
        ):
            with self.subTest(source=sample):
                self.assertEqual(source_hints("alias.ouro", sample), [])

    def test_literals_and_comments(self):
        data = "let (MkPair item rest) := get node in if let Just x := item then x else 1"
        source = dedent(f'''\
            def quoted := "{data}";
            def raw := r#"{data}"#;
            def byte_data := b"{data}";
            -- def disguised := {data};
            def multi := """
            {data}
            """;
        ''')
        self.assertEqual(source_hints("literals.ouro", source), [])

    def test_nonempty_list_alias_in_bindings_and_arguments(self):
        source = ALIASES + "def next : Bool := let xs : Files := [item] in run 1 2 [item];"
        hints = source_hints("alias.ouro", source)
        self.assertEqual(len(hints), 2)
        self.assertIn("full List type before using alias 'Files'", hints[0])
        self.assertIn("argument 3 of 'run'", hints[1])
        typed = source.replace("[item]", "([item] : List (Pair Nat Nat))")
        self.assertEqual(source_hints("alias.ouro", typed), [])

    def test_column_counts_source_bytes(self):
        prefix = 'def next : Bool := let text := "\u20ac" in run 1 2 '
        message = source_hints("utf8.ouro", ALIASES + prefix + "[];")[0]
        self.assertTrue(message.startswith(f"utf8.ouro:3:{len(prefix.encode()) + 1}: hint:"))

    def test_truncated_source_is_left_to_the_compiler(self):
        for source in ("def foo := let (MkPair field", 'def s := "unterminated', "def x := if let"):
            self.assertEqual(source_hints("incomplete.ouro", source), [])


if __name__ == "__main__":
    unittest.main()
