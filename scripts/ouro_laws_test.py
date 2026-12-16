from __future__ import annotations

import io
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

import law_observations_test as observations
import ouro_laws as laws
from law_terms import Function
from ourosmith.limits import RunResult

APPEND = Function("append", "append Nat", 2, laws.LIST)
REVERSE = Function("reverse_lin", "reverse_lin Nat", 1, laws.LIST)
LENGTH = Function("length", "length Nat", 1, "Nat")


class DiscoveryTests(unittest.TestCase):
    def test_typed_composition_and_shortest_representative(self):
        domain = laws.inputs(2)
        self.assertEqual(domain, [(), (0,), (1,), (0, 0), (0, 1), (1, 0), (1, 1)])
        signature = [REVERSE, LENGTH]
        terms, binary = laws.enumerate_terms(signature, 2, domain)
        self.assertEqual([term.text for term in terms], [
            "xs", "reverse_lin Nat xs", "length Nat xs",
            "reverse_lin Nat (reverse_lin Nat xs)", "length Nat (reverse_lin Nat xs)",
        ])
        lengths = tuple((len(xs),) for xs in domain)
        rows = [tuple(domain), tuple(xs[::-1] for xs in domain), lengths, tuple(domain), lengths]
        found = laws.discover(signature, terms, binary, rows, domain)
        self.assertEqual([(law.left, law.right) for law in found],
                         [(terms[3], terms[0]), (terms[4], terms[2]), (terms[3], terms[1])])
        self.assertEqual(found[2].witness, "xs=[0, 1]  lhs=[0, 1]  rhs=[1, 0]")

    def test_cross_function_equivalence_and_depth_three(self):
        set_fn = Function("collect", "collect", 1, laws.LIST)
        signature = [set_fn, REVERSE, Function("unique", "unique", 1, laws.LIST)]
        domain = laws.inputs(2)
        terms, binary = laws.enumerate_terms(signature, 3, domain)
        self.assertEqual(len(terms), 40)
        rows = {}
        for term in terms:
            if term.text == "xs":
                values = tuple(domain)
            else:
                fn = next(op for op in signature if term.text.startswith(op.call + " "))
                child = term.text[len(fn.call) + 1:]
                previous = rows[child[1:-1] if child.startswith("(") else child]
                if fn == REVERSE:
                    values = tuple(xs[::-1] for xs in previous)
                else:
                    values = tuple(tuple(dict.fromkeys(xs[::-1] if fn == set_fn else xs)) for xs in previous)
            rows[term.text] = values
        found = laws.discover(signature, terms, binary, list(rows.values()), domain)
        equations = {(law.left.text, law.right.text): law.witness for law in found}
        self.assertEqual(equations["collect (collect (collect xs))", "collect xs"], "")
        self.assertEqual(equations["unique (reverse_lin Nat xs)", "collect xs"], "")
        self.assertIn("xs=[0, 1]", equations["collect (collect xs)", "collect xs"])

    def test_binary_counterexample_preserves_order(self):
        domain = laws.inputs(1)
        terms, binary = laws.enumerate_terms([APPEND], 2, domain)
        matrix = [tuple(xs + ys for ys in domain) for xs in domain]
        found = laws.discover([APPEND], terms, binary, [tuple(domain), *matrix], domain)
        self.assertFalse(found[0].witness)
        self.assertFalse(found[1].witness)
        self.assertEqual(found[2].witness, "xs=[0]  ys=[1]  lhs=[0, 1]  rhs=[1, 0]")
        self.assertIn("(ys : List Nat)", laws.proof_source(found[2]))

    def test_bad_rows_and_oversized_search_fail(self):
        domain = laws.inputs(1)
        terms, binary = laws.enumerate_terms([LENGTH], 2, domain)
        for rows in ([tuple(domain)], [tuple(domain), tuple(domain)], [tuple(reversed(domain)), ((0,),) * 3]):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                laws.discover([LENGTH], terms, binary, rows, domain)
        with self.assertRaisesRegex(ValueError, "observations"):
            laws.enumerate_terms([REVERSE, APPEND, Function("copy", "copy", 1, laws.LIST), LENGTH], 4, laws.inputs(4))


class DriverTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.entry = self.root / "example.ouro"
        self.entry.write_text("def same (xs : List Nat) : List Nat := xs;", encoding="utf-8")
        self.tools = Mock(spec=laws.fast.Toolchain)
        self.tools.collect.side_effect = lambda name: [name] if name == "example.ouro" else ["example.ouro", name]
        self.out, self.err = io.StringIO(), io.StringIO()

    def run_cli(self, *args):
        with (patch.object(laws.fast, "ROOT", self.root),
              patch.object(laws.fast, "prepared_toolchain", return_value=self.tools),
              patch.object(laws.fast, "build_directory", return_value=self.root),
              redirect_stdout(self.out), redirect_stderr(self.err)):
            return laws.main([str(self.entry), "--max-length", "1", "--depth", "1", *args])

    def test_observations_alone_cannot_prove(self):
        with patch.object(laws, "read_rows", return_value=[tuple(laws.inputs(1))] * 2):
            self.assertEqual(self.run_cli("--proofs", "0"), 0)
        self.assertIn("DISCOVERED  same xs = xs", self.out.getvalue())
        self.assertNotIn("PROVED", self.out.getvalue())
        self.tools.check.assert_called_once()
        self.assertEqual(list(self.root.iterdir()), [self.entry])

    def test_trailing_observations_cannot_mask_a_mismatch(self):
        body = observations.table(laws.inputs(1))
        first, last = "ouro_laws_row_0", "ouro_laws_row_1"
        tokens = observations.dump([(first, body), (last, body)])
        original = observations.emitted(last, body)
        changed = observations.emitted(last, observations.table([[], [], []]))
        tokens[-len(original):] = [*changed, *observations.emitted(first, body), *original]

        def capture(_units, *, artifact, **_kwargs):
            artifact.write_bytes(observations.snapshot(tokens))

        self.tools.check.side_effect = capture
        self.assertEqual(self.run_cli("--proofs", "0"), 1)
        self.assertIn("read observations of same xs", self.err.getvalue())
        self.assertFalse(self.out.getvalue())

    def test_proof_checks_open_terms_and_strict_dependencies(self):
        sources = []

        def capture(units, **_kwargs):
            sources.append((self.root / units[-1]).read_text(encoding="utf-8"))

        self.tools.check.side_effect = capture
        with patch.object(laws, "read_rows", return_value=[tuple(laws.inputs(1))] * 2):
            self.assertEqual(self.run_cli(), 0)
        self.assertIn("PROVED      same xs = xs", self.out.getvalue())
        self.assertIn('import "../example.ouro";', sources[0])
        self.assertIn("static def ouro_laws_row_1", sources[0])
        self.assertIn("ouro_laws_p (same xs)", sources[1])
        self.assertIn("ouro_laws_p (xs) := ouro_laws_h", sources[1])
        self.assertIn("static def ouro_laws_verified : Nat := let witness := ouro_laws_proof in Z", sources[1])

    def test_list_induction_transports_along_the_tail_for_both_results(self):
        units = [self.entry.as_posix()]
        mismatch = (f"{units[-1]}: type mismatch in ouro_laws_proof\n"
                    "ouro1: CErr tag=0 n=1\nouro1: CErr code=41 det=52\n")
        for lhs, rhs, ctor in [
            (laws.Term("append Nat xs (Nil Nat)"), laws.Term("xs"), "Cons Nat ouro_laws_head"),
            (laws.Term("length Nat (map Nat Nat S xs)", "Nat"), laws.Term("length Nat xs", "Nat"), "S"),
        ]:
            with self.subTest(lhs=lhs):
                self.tools.check.reset_mock()
                self.tools.check.side_effect = [
                    laws.fast.ToolFailure("ouro1", RunResult("ok", 1, "", mismatch, 0, 0)), None,
                ]
                results = laws.report(self.tools, units, "", [laws.Equation(lhs, rhs)], 1, induct=True)
                self.assertEqual(results, [f"PROVED      {lhs.text} = {rhs.text}"])
                self.assertEqual(self.tools.check.call_count, 2)
                source = self.entry.read_text(encoding="utf-8")
                self.assertIn(f": {lhs.result} := {lhs.text};", source)
                self.assertIn(f": {rhs.result} := {rhs.text};", source)
                self.assertIn("def ouro_laws_proof : (xs : List Nat) -> (ouro_laws_p :", source)
                self.assertIn("ouro_laws_p (ouro_laws_left xs) -> ouro_laws_p (ouro_laws_right xs)", source)
                self.assertIn("fix ouro_laws_step (xs : List Nat)", source)
                self.assertIn("| Nil =>", source)
                self.assertIn("| Cons ouro_laws_head ouro_laws_tail =>", source)
                self.assertIn("ouro_laws_step ouro_laws_tail", source)
                self.assertIn(f"ouro_laws_p ({ctor} ouro_laws_v)", source)
                self.assertIn("static def ouro_laws_verified : Nat := let witness := ouro_laws_proof in Z", source)

    def test_induction_respects_counterexamples_budget_and_binary_binders(self):
        units = [self.entry.as_posix()]
        diag = f"{units[-1]}: type mismatch in ouro_laws_proof\nouro1: CErr code=41 det=50\n"
        mismatch = laws.fast.ToolFailure("ouro1", RunResult("ok", 1, "", diag, 0, 0))
        left, right = laws.Term("length Nat xs", "Nat"), laws.Term("Z", "Nat")
        skipped = laws.Equation(left, right, witness="xs=[0]  lhs=[1]  rhs=[0]")
        false = laws.Equation(left, right)
        commutes = laws.Equation(laws.Term("append Nat xs ys"), laws.Term("append Nat ys xs"), binary=True)
        self.tools.check.side_effect = mismatch
        results = laws.report(self.tools, units, "", [skipped, commutes, false, false], 2, induct=True)
        self.assertEqual([line.split()[0] for line in results], ["REFUTED", "DISCOVERED", "DISCOVERED", "DISCOVERED"])
        self.assertEqual(self.tools.check.call_count, 3)
        for law in [commutes, laws.Equation(laws.Term("xs"), right)]:
            with self.subTest(law=law), self.assertRaisesRegex(ValueError, "unary equation"):
                laws.induction_source(law)

    def test_cli_with_induction_and_zero_proofs_only_computes_observations(self):
        with patch.object(laws, "read_rows", return_value=[tuple(laws.inputs(1))] * 2):
            self.assertEqual(self.run_cli("--induct", "--proofs", "0"), 0)
        self.tools.check.assert_called_once()
        self.assertIn("DISCOVERED  same xs = xs", self.out.getvalue())

    def test_induction_reports_strict_witness_failure(self):
        units = [self.entry.as_posix()]
        diag = f"{units[-1]}: type mismatch in ouro_laws_proof\nouro1: CErr code=41 det=52\n"
        failed_witness = f"{units[-1]}: unsupported checker operation in ouro_laws_verified"
        self.tools.check.side_effect = [
            laws.fast.ToolFailure("ouro1", RunResult("ok", 1, "", diag, 0, 0)),
            laws.fast.ToolFailure("ouro1", RunResult("ok", 1, "", failed_witness, 0, 0)),
        ]
        equation = laws.Equation(laws.Term("opaque xs"), laws.Term("xs"))
        with self.assertRaisesRegex(laws.fast.ToolFailure, "unsupported checker operation in ouro_laws_verified"):
            laws.report(self.tools, units, "", [equation], 1, induct=True)

    def test_only_the_proof_type_mismatch_is_inconclusive(self):
        units = [self.entry.as_posix()]
        diag = f"{units[-1]}: type mismatch in ouro_laws_proof\nouro1: CErr code=41 det=12\n"
        for status, code, error, expected in (
                ("ok", 1, diag, False), ("timeout", 1, diag, None), ("ok", 2, diag, None),
                ("ok", 1, diag.replace("41", "44"), None), ("ok", 1, diag.replace("_proof", "_verified"), None),
                ("ok", 1, diag.replace("\nouro1:", "\nfailed to read dependency\nouro1:"), None),
                ("ok", 1, diag.replace("\nouro1:", "\n --> dependency.ouro:5:1\nouro1:"), None),
                ("ok", 1, diag.replace("\nouro1:", "\nouro1: CErr tag=0 n=2\nouro1:"), None)):
            failure = laws.fast.ToolFailure("ouro1", RunResult(status, code, "", error, 0, 0))
            self.tools.check.side_effect = failure
            with self.subTest(status=status, code=code, error=error):
                if expected is None:
                    with self.assertRaises(laws.fast.ToolFailure):
                        laws.prove(self.tools, units, "probe")
                else:
                    self.assertFalse(laws.prove(self.tools, units, "probe"))

    def test_compiler_failure_no_snapshot_no_results(self):
        def reject(units, **_kwargs):
            raise ValueError(f"{units[-1]}: unsupported checker operation in ouro_laws_row_1")

        self.tools.check.side_effect = reject
        with patch.object(laws, "read_rows") as reader:
            self.assertEqual(self.run_cli(), 1)
        reader.assert_not_called()
        self.assertIn("static evaluation of same xs: <laws>: unsupported checker operation", self.err.getvalue())
        self.assertNotIn(".ouro-laws-", self.err.getvalue())
        self.assertFalse(self.out.getvalue())
        self.assertEqual(list(self.root.iterdir()), [self.entry])

    def test_changed_input_invalidates_all_results(self):
        def changed(*_args, **_kwargs):
            self.entry.write_text("", encoding="utf-8")
            return [tuple(laws.inputs(1))] * 2

        with patch.object(laws, "read_rows", side_effect=changed):
            self.assertEqual(self.run_cli(), 1)
        self.assertIn("input changed", self.err.getvalue())
        self.assertFalse(self.out.getvalue())

    def test_changed_driver_invalidates_observations_and_proofs(self):
        for marker, phase in [(b"ouro_laws_observe", "static evaluation"), (b"ouro_laws_proof", "check proof")]:
            def replace(units, *, target=marker, **_kwargs):
                path = self.root / units[-1]
                source = path.read_bytes()
                if target in source:
                    path.write_bytes(source.replace(b"same xs", b"xs     "))

            with self.subTest(phase=phase), patch.object(laws, "read_rows", return_value=[tuple(laws.inputs(1))] * 2):
                self.tools.check.side_effect = replace
                self.assertEqual(self.run_cli(), 1, self.out.getvalue())
                self.assertIn(f"{phase}: generated source changed", self.err.getvalue())
                self.assertFalse(self.out.getvalue())

    def test_changed_proof_cannot_trigger_induction(self):
        def reject(units, **_kwargs):
            with self.entry.open("ab") as generated:
                generated.write(b" ")
            diag = f"{units[-1]}: type mismatch in ouro_laws_proof\nouro1: CErr code=41 det=50\n"
            raise laws.fast.ToolFailure("ouro1", RunResult("ok", 1, "", diag, 0, 0))

        self.tools.check.side_effect = reject
        law = laws.Equation(laws.Term("same xs"), laws.Term("xs"))
        with self.assertRaisesRegex(ValueError, "generated source changed"):
            laws.report(self.tools, [self.entry.as_posix()], "", [law], 1, induct=True)
        self.tools.check.assert_called_once()


if __name__ == "__main__":
    unittest.main()
