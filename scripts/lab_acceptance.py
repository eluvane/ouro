"""Offline acceptance checks for the experimental commands with prepared tools."""

from __future__ import annotations

import io
import unittest
from contextlib import redirect_stderr, redirect_stdout

import fast_check as fast
import lab_collections
import lab_specialize
import ouro_lab
import ouro_laws


class CompilerChecks(unittest.TestCase):
    def command(self, *args: str, expected: int = 0) -> tuple[str, str]:
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = ouro_laws.main(list(args[1:])) if args[0] == "laws" else ouro_lab.main(list(args))
        self.assertEqual(code, expected, stderr.getvalue() or stdout.getvalue())
        return stdout.getvalue(), stderr.getvalue()

    def test_induction(self):
        for names, law in [("append", "append Nat xs (Nil Nat) = xs"),
                           ("map,length", "length Nat (map Nat Nat S xs) = length Nat xs")]:
            text, _ = self.command("laws", "std/prelude.ouro", "--functions", names, "--induct",
                                   "--max-length", "1", "--proofs", "2")
            self.assertIn(f"PROVED      {law}\n", text)

    def test_collections(self):
        text, _ = self.command("collections", "tools/experimental/collections.ouro", "keys")
        self.assertIn("static def lab_keys_table", text)
        self.assertIn("lab_keys_member_correct", text)
        sparse, _ = self.command("collections", "tools/experimental/collections.ouro", "sparse_keys")
        self.assertNotIn("lab_sparse_keys_table", sparse)
        self.assertIn("has_sparse_key", sparse)

    def test_specialization(self):
        folded, _ = self.command("specialize", "tools/experimental/specialize.ouro", "fold_known_branch")
        self.assertIn("def fold_known_branch_specialized (input : Nat) : Nat := (S input);", folded)
        dynamic, _ = self.command("specialize", "tools/experimental/specialize.ouro", "branch_on_input")
        self.assertIn("match input with", dynamic)

    def test_wrong_results_are_rejected(self):
        tools = fast.prepared_toolchain(fast.build_directory(), 16000)
        for file, generator, name, old, new, proof in [
            ("specialize", lab_specialize.generate, "fold_known_branch", ":= (S input);", ":= input;",
             "fold_known_branch_specialized_correct"),
            ("collections", lab_collections.generate, "keys", "[has_key 0,", "[False,", "lab_keys_member_correct"),
        ]:
            with self.subTest(file=file):
                module = ouro_lab.Module.load(tools, fast.ROOT / f"tools/experimental/{file}.ouro")
                source = generator(module.path, name)
                self.assertEqual(source.count(old), 1)
                with self.assertRaisesRegex(ValueError, "type mismatch in " + proof):
                    module.verify(source.replace(old, new, 1))

    def test_ornament_with_cost(self):
        generated, costs = self.command("ornament", "std/prelude.ouro", "add", "--cost")
        self.assertIn("def add_list_length", generated)
        self.assertIn("list_visits <= n + 1", costs)
        self.assertIn("cons_allocations <= n", costs)

    def test_simplification_needs_more_than_samples(self):
        source, costs = self.command("simplify", "std/prelude.ouro", "append")
        self.assertIn("static def ouro_laws_verified", source)
        self.assertIn("PROVED append Nat xs (Nil Nat) = xs", costs)
        self.assertIn("list_visits <= n + 1 -> 0", costs)
        self.assertIn("cons_allocations <= n -> 0", costs)
        rejected, message = self.command("simplify", "tests/experimental/finite_identity.ouro", "first_two", expected=2)
        self.assertEqual(rejected, "")
        self.assertNotIn("PROVED", message)
        self.assertIn("type mismatch in ouro_laws_proof", message)

    def test_quadratic_cost(self):
        text, _ = self.command("cost", "tools/experimental/cost.ouro", "suffix_lengths")
        self.assertIn("binom(n,2) + 2*n + 1", text)
        self.assertIn("VERIFIED @time O(n^2)", text)

    def test_domain(self):
        text, _ = self.command("euclid", "6", "4")
        self.assertIn("EuclidStep 6 3 (EuclidStep 4 1 (EuclidDone 2))", text)
        tools = fast.prepared_toolchain(fast.build_directory(), 16000)
        tools.check(tools.collect("tests/experimental/euclid.ouro"), timeout=60)
        units = tools.collect("tests/experimental/euclid_bad.ouro")
        with self.assertRaises(fast.ToolFailure) as failure:
            tools.check(units, timeout=60)
        result = failure.exception.result
        self.assertEqual((result.status, result.returncode), ("ok", 1))
        self.assertIn("type mismatch in wrong_remainder", result.stderr)
        self.assertIn("CErr code=41 ", result.stderr)

    def test_diagnosis(self):
        text, _ = self.command("why", "tests/experimental/why.ouro", expected=1)
        self.assertIn("OK local_index", text)
        self.assertIn("SUSPECT tests/experimental/why.ouro:5 shifted_index", text.replace("\\", "/"))


if __name__ == "__main__":
    unittest.main()
