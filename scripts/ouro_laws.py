"""Explore equations over List Nat with the prepared Ouro checker."""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from itertools import product
from pathlib import Path

import fast_check as fast
from law_observations import read_rows
from law_terms import Function, functions, scoped_types

Value = tuple[int, ...]
Row = tuple[Value, ...]
LIST = "List Nat"
MAX_CELLS = 2048
STATIC_WITNESS = "static def ouro_laws_verified : Nat := let witness := ouro_laws_proof in Z;\n"


@dataclass(frozen=True)
class Term:
    text: str
    result: str = LIST


@dataclass(frozen=True)
class Equation:
    left: Term
    right: Term
    binary: bool = False
    witness: str = ""


def inputs(max_length: int) -> list[Value]:
    return [xs for size in range(max_length + 1) for xs in product((0, 1), repeat=size)]


def literal(xs: Value) -> str:
    term = "Nil Nat"
    for item in reversed(xs):
        term = f"Cons Nat {'(S Z)' if item else 'Z'} ({term})"
    return f"({term})"


def apply(fn: Function, term: Term) -> Term:
    argument = term.text if term.text == "xs" else f"({term.text})"
    return Term(f"{fn.call} {argument}", fn.result)


def enumerate_terms(signature: list[Function], depth: int, samples: list[Value]) -> tuple[list[Term], list[Function]]:
    unary = [fn for fn in signature if fn.arity == 1]
    binary = [fn for fn in signature if fn.arity == 2]
    terms = [Term("xs")]
    frontier = terms.copy()
    for _ in range(depth):
        if (len(terms) + len(frontier) * len(unary) + len(binary) * len(samples)) * len(samples) > MAX_CELLS:
            raise ValueError(f"more than {MAX_CELLS} observations, reduce --functions, --depth or --max-length")
        children = [apply(fn, arg) for arg in frontier for fn in unary]
        terms.extend(children)
        frontier = [term for term in children if term.result == LIST]
    return terms, binary


def observation_source(terms: list[Term], binary: list[Function], samples: list[Value]) -> tuple[str, dict[str, str]]:
    expressions = list(terms)
    for fn in binary:
        expressions.extend(Term(f"{fn.call} {literal(xs)} xs") for xs in samples)
    calls = ", ".join(f"ouro_laws_f {literal(xs)}" for xs in samples)
    lines = [f"def ouro_laws_observe (ouro_laws_f : List Nat -> List Nat) : List (List Nat) := "
             f"([{calls}] : List (List Nat));"]
    expressions_by_name = {}
    for index, term in enumerate(expressions):
        name = f"ouro_laws_row_{index}"
        expressions_by_name[name] = term.text
        body = term.text if term.result == LIST else f"Cons Nat ({term.text}) (Nil Nat)"
        lines.append(f"static def {name} : List (List Nat) := ouro_laws_observe (fun (xs : List Nat) => {body});")
    return "\n".join(lines) + "\n", expressions_by_name


def display(value: Value) -> str:
    return "[" + ", ".join(map(str, value)) + "]"


def compare_unary(left: Term, right: Term, lhs: Row, rhs: Row, samples: list[Value]) -> Equation:
    for xs, a, b in zip(samples, lhs, rhs, strict=True):
        if a != b:
            return Equation(left, right, witness=f"xs={display(xs)}  lhs={display(a)}  rhs={display(b)}")
    return Equation(left, right)


def compare_binary(fn: Function, matrix: list[Row], samples: list[Value]) -> list[Equation]:
    xs = Term("xs")
    values = tuple(samples)
    laws = [
        compare_unary(Term(f"{fn.call} (Nil Nat) xs"), xs, matrix[0], values, samples),
        compare_unary(Term(f"{fn.call} xs (Nil Nat)"), xs, tuple(row[0] for row in matrix), values, samples),
    ]
    witness = ""
    for i, j in product(range(len(samples)), repeat=2):
        a, b = matrix[i][j], matrix[j][i]
        if a != b:
            witness = f"xs={display(samples[i])}  ys={display(samples[j])}  lhs={display(a)}  rhs={display(b)}"
            break
    laws.append(Equation(Term(f"{fn.call} xs ys"), Term(f"{fn.call} ys xs"), True, witness))
    return laws


def discover(signature: list[Function], terms: list[Term], binary: list[Function],
             rows: list[Row], samples: list[Value]) -> list[Equation]:
    width = len(samples)
    if len(rows) != len(terms) + len(binary) * width or any(len(row) != width for row in rows):
        raise ValueError("incomplete observation table")
    if rows[0] != tuple(samples):
        raise ValueError("List Nat input constructors do not match the sample domain")
    laws = []
    for i, fn in enumerate(binary):
        offset = len(terms) + i * width
        laws.extend(compare_binary(fn, rows[offset:offset + width], samples))

    seen: dict[tuple[str, Row], Term] = {}
    observed = dict(zip(terms, rows[:len(terms)], strict=True))
    for term, row in observed.items():
        if term.result == "Nat" and any(len(value) != 1 for value in row):
            raise ValueError(f"expected singleton Nat observations for {term.text}")
        key = term.result, row
        if key in seen:
            laws.append(Equation(term, seen[key]))
        else:
            seen[key] = term
    for fn in signature:
        if fn.arity != 1 or fn.result != LIST:
            continue
        once = apply(fn, Term("xs"))
        twice = apply(fn, once)
        if twice in observed and observed[twice] != observed[once]:
            laws.append(compare_unary(twice, once, observed[twice], observed[once], samples))
    return laws


def proof_source(law: Equation) -> str:
    # Transport through an arbitrary predicate tests conversion without trusting
    # a user-supplied Eq. The static dependency check also visits unused lets.
    variables = "(xs : List Nat)" + (" (ys : List Nat)" if law.binary else "")
    return (f"def ouro_laws_proof {variables} (ouro_laws_p : {law.left.result} -> Type) "
            f"(ouro_laws_h : ouro_laws_p ({law.left.text})) : ouro_laws_p ({law.right.text}) := ouro_laws_h;\n"
            + STATIC_WITNESS)


def induction_source(law: Equation) -> str:
    typ = law.left.result
    if law.binary or typ != law.right.result or typ not in {LIST, "Nat"}:
        raise ValueError("list induction requires a unary equation over List Nat or Nat")
    predicate = f"(ouro_laws_p : {typ} -> Type)"
    claim = (f"{predicate} -> ouro_laws_p (ouro_laws_left xs) -> "
             "ouro_laws_p (ouro_laws_right xs)")
    cons = "Cons Nat ouro_laws_head ouro_laws_tail"
    # The tail hypothesis accepts any predicate, including P composed with the result constructor.
    constructor = "S" if typ == "Nat" else "Cons Nat ouro_laws_head"
    return (
        f"def ouro_laws_left (xs : List Nat) : {typ} := {law.left.text};\n"
        f"def ouro_laws_right (xs : List Nat) : {typ} := {law.right.text};\n"
        f"def ouro_laws_proof : (xs : List Nat) -> {claim} :=\n"
        f"  fix ouro_laws_step (xs : List Nat) : {claim} :=\n"
        "    match xs with\n"
        f"    | Nil => fun {predicate} (ouro_laws_h : ouro_laws_p (ouro_laws_left (Nil Nat))) => ouro_laws_h\n"
        f"    | Cons ouro_laws_head ouro_laws_tail => fun {predicate}\n"
        f"        (ouro_laws_h : ouro_laws_p (ouro_laws_left ({cons}))) =>\n"
        f"          ouro_laws_step ouro_laws_tail (fun (ouro_laws_v : {typ}) =>\n"
        f"            ouro_laws_p ({constructor} ouro_laws_v)) ouro_laws_h\n"
        "    end;\n"
        + STATIC_WITNESS
    )


def require_generated_source(path: Path, source: bytes) -> None:
    with path.open("rb") as generated:
        if generated.read(len(source) + 1) != source:
            raise ValueError("generated source changed during validation")


def prove(tools: fast.Toolchain, units: list[str], source: str) -> bool:
    path = fast.ROOT / units[-1]
    expected = source.encode("utf-8")
    path.write_bytes(expected)
    try:
        tools.check(units, timeout=60)
    except fast.ToolFailure as failure:
        result = failure.result
        lines = result.stderr.splitlines()
        if not (result.status == "ok" and result.returncode == 1 and not result.stdout and len(lines) >= 2
                and lines[0] == f"{units[-1]}: type mismatch in ouro_laws_proof"
                and re.fullmatch(r"ouro1: CErr code=41 det=[0-9]+", lines[-1])
                and all(line in {"", "CHECK_FAIL: front end rejected the input", "ouro1: CErr tag=0 n=1"}
                        or re.fullmatch(rf"\s*--> {re.escape(units[-1])}:\d+:\d+|\s*\d*\s*\|.*", line)
                        for line in lines[1:-1])):
            raise
        accepted = False
    else:
        accepted = True
    require_generated_source(path, expected)
    return accepted


def report(tools: fast.Toolchain, units: list[str], header: str, laws: list[Equation],
           budget: int, *, induct: bool = False) -> list[str]:
    lines = []
    for law in laws:
        verdict = "REFUTED" if law.witness else "DISCOVERED"
        if not law.witness and budget:
            budget -= 1
            accepted = prove(tools, units, header + proof_source(law))
            if not accepted and induct and not law.binary:
                accepted = prove(tools, units, header + induction_source(law))
            if accepted:
                verdict = "PROVED"
        suffix = f"  {law.witness}" if law.witness else ""
        lines.append(f"{verdict:<10}  {law.left.text} = {law.right.text}{suffix}")
    return lines


def explore(tools: fast.Toolchain, args: argparse.Namespace) -> list[str]:
    root = fast.file_name(args.file)
    entry = fast.ROOT / root
    if any(char in entry.name for char in '"\\\r\n'):
        raise ValueError("unsupported import path")
    closure = tools.collect(root)
    baseline = fast.snapshot(closure)
    paths = [fast.ROOT / path for path in closure]
    signature = functions(paths, args.functions)
    if any(fn.name in {"xs", "ys"} or fn.name.startswith("ouro_laws_") for fn in signature):
        raise ValueError("function name conflicts with a generated binder")
    samples = inputs(args.max_length)
    terms, binary = enumerate_terms(signature, args.depth, samples)
    body, expressions = observation_source(terms, binary, samples)
    header = f'import "../{entry.name}";\n'
    with tempfile.TemporaryDirectory(prefix=".ouro-laws-", dir=entry.parent) as temp:
        driver = Path(temp) / "laws.ouro"
        artifact = Path(temp) / "laws.checked"
        expected = (header + body).encode("utf-8")
        driver.write_bytes(expected)
        source = fast.file_name(driver)
        phase = "collect"
        try:
            units = tools.collect(source)
            if units[:-1] != closure:
                raise ValueError("generated driver changed the import closure")
            phase = "static evaluation"
            tools.check(units, artifact=artifact, timeout=120)
            require_generated_source(driver, expected)
            phase = "read observations"
            rows = read_rows(artifact, list(expressions), len(samples), scoped=scoped_types(paths))
            laws = discover(signature, terms, binary, rows, samples)
            phase = "check proof"
            lines = report(tools, units, header, laws, args.proofs, induct=args.induct)
        except (OSError, ValueError) as error:
            message = str(error).replace(source, "<laws>").replace(str(temp), "<laws>")
            row = re.search(r"\bouro_laws_row_[0-9]+\b", message)
            if row and row[0] in expressions:
                phase += f" of {expressions[row[0]]}"
            raise ValueError(f"{phase}: {message}") from error
    if fast.snapshot(closure) != baseline:
        raise ValueError("input changed during law discovery")
    return [f"LAWS {root}  samples={len(samples)}  depth={args.depth}  observations={len(rows) * len(samples)}",
            *lines, f"LAWS_DONE equations={len(lines)}"]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ouro1 laws", allow_abbrev=False, description=__doc__)
    parser.add_argument("file", type=Path)
    parser.add_argument("--functions", type=lambda names: names.split(","), metavar="NAME,...",
                        help="include only these visible functions")
    parser.add_argument("--depth", type=int, default=2, choices=range(1, 5), help="unary composition depth")
    parser.add_argument("--max-length", type=int, default=3, choices=range(1, 5), help="test all lists of 0 and 1 up to this length")
    parser.add_argument("--proofs", type=int, default=2, choices=range(17), metavar="N",
                        help="try proofs on up to N equations (0 to 16)")
    parser.add_argument("--induct", action="store_true",
                        help="also try structural list induction on unary equations when conversion fails")
    args = parser.parse_args(argv)
    try:
        fuel = int(os.environ.get("OURO1_CHECK_FUEL") or "16000")
        if fuel < 1:
            raise ValueError("OURO1_CHECK_FUEL must be positive")
        tools = fast.prepared_toolchain(fast.build_directory(), fuel)
        for line in explore(tools, args):
            print(line)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"LAWS_FAIL {args.file}: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
