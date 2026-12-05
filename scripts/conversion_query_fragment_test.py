#!/usr/bin/env python3
"""Check the partial comparator against the bounded conversion worker."""
from __future__ import annotations

import argparse
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from conversion_differential_test import CORE_TAGS, SORT_ONE, SORT_ZERO, query_records
from conversion_trace import NAT
import conversion_trace_replay as replay
from conversion_trace_selftest import jsonl


def add_constant_entry(rows: list[list], name: int, annotation: tuple, body: tuple | None) -> None:
    query, trailer = rows[-2:]
    del rows[-2:]

    def constructor(tag: int, *fields: int) -> int:
        ref = len(rows)
        rows.append(["node", ref, tag, len(fields), list(fields)])
        return ref

    def nat(value: int) -> int:
        ref = len(rows)
        rows.append(["node", ref, NAT, value, None])
        return ref

    def core(term: tuple) -> int:
        kind, *fields = term
        refs = [core(value) if isinstance(value, tuple) else nat(value) for value in fields]
        return constructor(CORE_TAGS[kind], *refs)

    # Reuse the old environment node to keep every wire node reachable.
    empty_index = query[4]
    empty_entries = rows[empty_index][4][0]
    rows[empty_index][2:] = [0, 0, []]
    key = nat(name)
    definition = empty_entries if body is None else constructor(1, core(body))
    entry = constructor(0, key, core(annotation), definition)
    entries = constructor(1, entry, empty_entries)
    index = constructor(1, nat(1), key, constructor(1, entry), empty_index, empty_index)
    query[4] = constructor(0, entries, index)
    trailer[1] = len(rows) - 1
    rows.extend((query, trailer))


class ConversionQueryFragmentTests(unittest.TestCase):
    executable: Path

    def setUp(self) -> None:
        temporary = TemporaryDirectory(prefix="ouro-conversion-query-")
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "query.jsonl"

    def check_records(self, rows: list[list], candidate: str) -> None:
        self.path.write_bytes(jsonl(rows))
        stdout, stderr = StringIO(), StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = replay.main(["--replay", str(self.executable), "--trace", str(self.path), "--timeout", "10"])
        self.assertEqual(code, 0, stderr.getvalue())
        counts = json.loads(stdout.getvalue())["traces"][0]["coverage"]["candidate"]
        self.assertEqual(counts[candidate], 1, f"expected {candidate}, got {counts}")

    def check_query(self, fuel: int, left: tuple, right: tuple, outcome: str, candidate: str, *,
                    fault: str | None = None, binding: tuple[int, tuple, tuple | None] | None = None) -> None:
        rows = query_records(fuel, left, right, outcome, fault)
        if binding is not None:
            add_constant_entry(rows, *binding)
        self.check_records(rows, candidate)

    def test_rigid_atoms_at_positive_fuel(self) -> None:
        for left, right, outcome in (
            (("CInd", 7), ("CInd", 7), "equal"),
            (("CInd", 7), ("CInd", 8), "unequal"),
            (("CRel", 7), ("CRel", 8), "unequal"),
            (("CRel", 7), ("CInd", 7), "unequal"),
        ):
            with self.subTest(left=left, right=right):
                self.check_query(1, left, right, outcome, outcome)
        self.check_query(0, ("CInd", 7), ("CInd", 7), "exhausted", "exhausted")

    def test_packed_local_index_equals_peano_index(self) -> None:
        rows = query_records(1, ("CRel", 1), ("CRel", 1), "equal", None)
        query = rows[-2]
        _, _, _, _, empty_environment, _, right, _ = query
        # The empty list has the same wire representation as Peano zero.
        peano_zero = rows[empty_environment][4][0]
        right_index = rows[right][4][0]
        rows[right_index][2:] = [1, 1, [peano_zero]]
        self.check_records(rows, "equal")

    def test_exact_rigid_spine_and_open_product(self) -> None:
        application = ("CApp", ("CRel", 1), ("CRel", 0))
        product = ("CPi", ("CInd", 7), application)
        for term, fuel in ((application, 2), (product, 3)):
            with self.subTest(term=term):
                self.check_query(fuel - 1, term, term, "exhausted", "exhausted")
                self.check_query(fuel, term, term, "equal", "equal")

    def test_beta_exposes_open_local_at_worker_fuel_boundary(self) -> None:
        redex = ("CApp", ("CLam", SORT_ZERO, ("CRel", 2)), SORT_ZERO)
        local = ("CRel", 1)
        self.check_query(1, local, redex, "exhausted", "exhausted")
        self.check_query(2, local, redex, "equal", "equal")

    def test_let_exposes_an_inductive_name(self) -> None:
        inductive = ("CInd", 7)
        redex = ("CLetIn", inductive, SORT_ZERO, ("CRel", 0))
        beta = ("CApp", ("CLam", SORT_ZERO, inductive), SORT_ZERO)
        self.check_query(2, redex, inductive, "equal", "equal")
        self.check_query(2, redex, ("CInd", 8), "unequal", "unequal")
        self.check_query(2, redex, beta, "equal", "equal")

    def test_let_exposes_an_opaque_constant(self) -> None:
        constant = ("CConst", 4)
        redex = ("CLetIn", constant, SORT_ZERO, ("CRel", 0))
        binding = (4, SORT_ZERO, None)
        self.check_query(1, constant, redex, "exhausted", "exhausted", binding=binding)
        self.check_query(2, constant, redex, "equal", "equal", binding=binding)
        self.check_query(2, ("CRel", 4), redex, "unequal", "unequal", binding=binding)

    def test_transparent_alias_exposes_an_opaque_constant(self) -> None:
        constant = ("CConst", 4)
        alias = ("CConst", 8)
        binding = (8, SORT_ZERO, constant)
        self.check_query(1, constant, alias, "exhausted", "exhausted", binding=binding)
        self.check_query(2, constant, alias, "equal", "equal", binding=binding)
        self.check_query(2, alias, ("CConst", 5), "unequal", "unequal", binding=binding)

    def test_distinct_applications_expose_the_same_opaque_constant(self) -> None:
        constant = ("CConst", 4)
        function = ("CConst", 8)
        left, right = ("CApp", function, SORT_ZERO), ("CApp", function, SORT_ONE)
        binding = (8, ("CPi", SORT_ONE, SORT_ZERO), ("CLam", SORT_ONE, constant))
        self.check_query(2, left, right, "exhausted", "exhausted", binding=binding)
        self.check_query(3, left, right, "equal", "equal", binding=binding)
        self.check_query(3, constant, right, "equal", "equal", binding=binding)
        discarded = ("CApp", function, ("CStrLit", 1, 2))
        self.check_query(3, discarded, constant, "equal", "equal", binding=binding)

    def test_distinct_arguments_to_transparent_constant_use_fallback(self) -> None:
        constant = ("CConst", 4)
        left, right = ("CApp", constant, SORT_ZERO), ("CApp", constant, SORT_ONE)
        domain = ("CSort", 2)
        binding = (4, ("CPi", domain, SORT_ONE), ("CLam", domain, SORT_ZERO))
        self.check_query(64, left, right, "equal", "unsupported", binding=binding)

    def test_structural_equality_precedes_unfolding_a_malformed_constant(self) -> None:
        constant = ("CConst", 4)
        binding = (4, SORT_ZERO, ("CStrLit", 1, 2))
        self.check_query(1, constant, constant, "equal", "equal", binding=binding)
        self.check_query(2, constant, SORT_ZERO, "malformed", "unsupported", binding=binding,
                         fault="NormalizeUnresolvedLiteral")

    def test_opaque_constant_eta_uses_fallback(self) -> None:
        constant = ("CConst", 4)
        expanded = ("CLam", SORT_ZERO, ("CApp", constant, ("CRel", 0)))
        for left, right in ((constant, expanded), (expanded, constant)):
            with self.subTest(left=left, right=right):
                self.check_query(64, left, right, "equal", "unsupported")

    def test_rigid_inductive_spine_preserves_a_malformed_argument(self) -> None:
        left = ("CApp", ("CInd", 7), ("CStrLit", 1, 2))
        right = ("CApp", ("CInd", 8), SORT_ZERO)
        self.check_query(64, left, right, "malformed", "unsupported", fault="NormalizeUnresolvedLiteral")

    def test_unresolved_literals_require_fallback(self) -> None:
        literal = ("CStrLit", 1, 2)
        demanded = ("CApp", ("CLam", SORT_ZERO, ("CRel", 0)), literal)
        residual = ("CApp", ("CLam", SORT_ZERO, ("CApp", ("CRel", 1), ("CRel", 0))), literal)
        for left, right in ((literal, literal), (demanded, ("CInd", 8)), (residual, ("CInd", 8))):
            with self.subTest(left=left, right=right):
                self.check_query(64, left, right, "malformed", "unsupported", fault="NormalizeUnresolvedLiteral")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--replay", type=Path, required=True, help="built offline replay executable")
    options = parser.parse_args()
    ConversionQueryFragmentTests.executable = options.replay
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(ConversionQueryFragmentTests)
    return 0 if unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
