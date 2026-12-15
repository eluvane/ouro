"""Run experimental Ouro transformations with the prepared checker."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

import fast_check as fast
import lab_why
from law_observations import read_rows
from law_terms import scoped_types
from structural_quality import IDENT


@dataclass
class Module:
    tools: fast.Toolchain
    path: Path
    units: list[str]
    baseline: dict[str, str]

    @classmethod
    def load(cls, tools: fast.Toolchain, path: Path) -> Module:
        units = tools.collect(fast.file_name(path))
        return cls(tools, fast.ROOT / units[-1], units, fast.snapshot(units))

    def unchanged(self) -> None:
        if fast.snapshot(self.units) != self.baseline:
            raise ValueError(f"{self.path}: input changed during analysis")

    def verify(self, fragment: str, *, artifact: Path | None = None, cost_of: str | None = None,
               simplify: str | None = None) -> tuple[str, list[str]]:
        relative = Path(os.path.relpath(self.path)).as_posix()
        if any(c in relative for c in '"\\\r\n'):
            raise ValueError(f"unsupported import path {relative!r}")
        source = f'import "{relative}";\n\n{fragment.rstrip()}\n'
        if not fragment.strip():
            raise ValueError("empty generated source")
        # A sibling of the output preserves exactly the import spelling printed on stdout.
        handle = tempfile.NamedTemporaryFile(dir=Path.cwd(), prefix=".ouro-lab-", suffix=".ouro", delete=False)
        generated = Path(handle.name)
        try:
            with handle:
                handle.write(source.encode("utf-8"))
            units = self.tools.collect(fast.file_name(generated))
            if units[:-1] != self.units:
                raise ValueError("generated module changed the import closure")
            self.tools.check(units, artifact=artifact, timeout=60)
            costs = []
            if simplify is not None:
                from lab_cost import compare_identity

                costs = compare_identity(generated, simplify, units=[fast.ROOT / path for path in units])
            elif cost_of is not None:
                from lab_cost import analyze

                costs = analyze(generated, cost_of, units=[fast.ROOT / path for path in units])
            if generated.read_bytes() != source.encode("utf-8"):
                raise ValueError("generated source changed during validation")
            self.unchanged()
        except (ValueError, OSError) as exc:
            detail = str(exc).replace(generated.name, "<generated.ouro>")
            raise ValueError(f"generated module: {detail}") from exc
        finally:
            generated.unlink()
        return source, costs

    def tables(self, body: str, labels: list[str], samples: int) -> list[tuple[tuple[int, ...], ...]]:
        with tempfile.TemporaryDirectory() as temp:
            artifact = Path(temp) / "observations.checked"
            self.verify(body, artifact=artifact)
            scoped = scoped_types([fast.ROOT / unit for unit in self.units])
            return read_rows(artifact, labels, samples, scoped=scoped)

    def observe(self, names: list[str]) -> dict[str, int]:
        body, labels = lab_why.observation_source(names)
        rows = self.tables(body, labels, 1)
        if any(len(row[0]) != 1 for row in rows):
            raise ValueError("expected singleton Nat values")
        return {name: row[0][0] for name, row in zip(names, rows, strict=True)}


def identity_candidate(module: Module, name: str) -> tuple[str, str]:
    import ouro_laws as laws
    from law_terms import functions

    signature = functions([fast.ROOT / unit for unit in module.units], [name])
    fn = signature[0]
    if fn.result != laws.LIST or name in {"xs", "ys"} or name.startswith("ouro_laws_"):
        raise ValueError(f"{name}: expected a list operation with a fresh name")
    samples = laws.inputs(2)
    terms, binary = laws.enumerate_terms(signature, 1, samples)
    body, labels = laws.observation_source(terms, binary, samples)
    rows = module.tables(body, list(labels), len(samples))
    equations = laws.discover(signature, terms, binary, rows, samples)
    original = fn.call + (" xs" if fn.arity == 1 else " xs (Nil Nat)")
    for law in equations:
        if law.left.text == original and law.right.text == "xs" and not law.witness:
            return laws.induction_source(law), f"{law.left.text} = {law.right.text}"
    raise ValueError(f"no matching identity for {original}")


def diagnose(module: Module, args: argparse.Namespace) -> tuple[int, list[str]]:
    values = lab_why.bindings(module.path)
    nodes = lab_why.trace(values, args.root)
    keys = list(nodes)
    if args.against:
        reference = Module.load(module.tools, args.against)
        missing = nodes.keys() - lab_why.bindings(reference.path).keys()
        if missing:
            raise ValueError(f"{args.against}: missing observations {sorted(missing)}")
        expected = reference.observe(keys)
        actual = module.observe(keys)
        reference.unchanged()
    else:
        contracts = {name: f"expected_{name}" for name in nodes if f"expected_{name}" in values}
        if args.root not in contracts and not args.ask:
            raise ValueError(f"provide expected_{args.root}, --against FILE or --ask")
        actual = module.observe(list(dict.fromkeys([*keys, *contracts.values()])))
        expected = {name: actual[contract] for name, contract in contracts.items()}
    result = lab_why.locate(args.file, values, nodes, actual, expected, interactive=args.ask)
    module.unchanged()
    return result


def euclid(left: int, right: int) -> str:
    if min(left, right) < 0 or max(left, right) > 255:
        raise ValueError("closed Euclid inputs must be between 0 and 255")
    x, y = left, right
    steps = []
    while y:
        steps.append((x, y - 1))
        x, y = y, x % y
    witness = f"EuclidDone {x}"
    for a, predecessor in reversed(steps):
        witness = f"EuclidStep {a} {predecessor} ({witness})"
    return (f"def euclid_witness : EuclidDomain {left} {right} := {witness};\n"
            f"static def euclid_value : Nat := euclid {left} {right} euclid_witness;\n"
            f"def euclid_verified (predicate : Nat -> Type) (value : predicate euclid_value) : predicate {x} := value;\n")


def arguments(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="coil lab", allow_abbrev=False, description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    for mode, help_text in (
        ("collections", "choose a membership representation for a fixed list"),
        ("specialize", "residualize a named NatProgram"),
        ("ornament", "transport structural Nat recursion to lists"),
        ("simplify", "prove and cost a discovered list identity"),
        ("cost", "check a first-order list traversal bound"),
    ):
        command = modes.add_parser(mode, help=help_text, allow_abbrev=False)
        command.add_argument("file", type=Path)
        command.add_argument("name")
        if mode == "ornament":
            command.add_argument("--cost", action="store_true", help="require a bound on the generated traversal")
    gcd = modes.add_parser("euclid", help="synthesize a checked termination witness", allow_abbrev=False)
    gcd.add_argument("left", type=int)
    gcd.add_argument("right", type=int)
    gcd.set_defaults(file=fast.ROOT / "tools/experimental/euclid.ouro")
    why = modes.add_parser("why", help="diagnose a named Nat computation", allow_abbrev=False)
    why.add_argument("file", type=Path)
    why.add_argument("--root", default="result", help="closed Nat observation to test")
    answers = why.add_mutually_exclusive_group()
    answers.add_argument("--against", type=Path, help="reference module with the same observations")
    answers.add_argument("--ask", action="store_true", help="ask for missing judgments on stdin")
    return parser.parse_args(argv)


def execute(module: Module, args: argparse.Namespace) -> tuple[int, list[str]]:
    if args.mode == "why":
        return diagnose(module, args)
    if args.mode == "cost":
        from lab_cost import analyze

        module.tools.check(module.units, timeout=60)
        lines = analyze(module.path, args.name, units=[fast.ROOT / path for path in module.units])
        module.unchanged()
        return 0, lines
    if args.mode == "simplify":
        fragment, identity = identity_candidate(module, args.name)
    elif args.mode == "euclid":
        fragment = euclid(args.left, args.right)
    else:
        if args.mode == "specialize":
            from lab_specialize import generate
        elif args.mode == "ornament":
            from lab_ornament import generate
        else:
            from lab_collections import generate

        fragment = generate(module.path, args.name)
    cost_of = args.name + "_list" if args.mode == "ornament" and args.cost else None
    source, costs = module.verify(fragment, cost_of=cost_of,
                                  simplify=args.name if args.mode == "simplify" else None)
    if args.mode == "simplify":
        print(f"PROVED {identity}", file=sys.stderr)
    for line in costs:
        print(line, file=sys.stderr)
    return 0, [source.rstrip("\n")]


def main(argv: list[str] | None = None) -> int:
    args = arguments(argv)
    try:
        if hasattr(args, "name") and not IDENT.fullmatch(args.name):
            raise ValueError(f"invalid identifier {args.name!r}")
        fuel = int(os.environ.get("OURO1_CHECK_FUEL") or "16000")
        if fuel < 1:
            raise ValueError("OURO1_CHECK_FUEL must be positive")
        tools = fast.prepared_toolchain(fast.build_directory(), fuel)
        status, lines = execute(Module.load(tools, args.file), args)
        for line in lines:
            print(line)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"LAB_FAIL {args.mode} {args.file}: {error}", file=sys.stderr)
        return 2
    return status


if __name__ == "__main__":
    sys.exit(main())
