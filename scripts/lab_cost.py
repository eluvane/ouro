"""Infer list-visit and Cons-construction bounds for checked structural folds."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

from lab_syntax import Cursor, Term
from structural_quality import IDENT, RESERVED, lex

_CONSTRUCTORS = {"Nil", "Cons", "Z", "S"}
_PROTECTED = RESERVED | _CONSTRUCTORS | {"List", "Nat", "_"}
_DECLARATIONS = {"def", "import", "inductive", "record", "axiom", "effect", "representation", "extern", "intrinsic", "#"}


@dataclass(frozen=True)
class _Declaration:
    path: Path
    line: int
    kind: str
    name: str
    words: list[str]
    contracts: tuple[str, ...]


def _read_module(path: Path):
    # Ouro line comments end at LF. Universal newline conversion would expose text after a bare CR.
    source = path.read_bytes().decode("utf-8")
    tokens, comments = lex(source, "ouro")
    lines = source.split("\n")
    annotations = {line: comment[2:].strip() for line, comment in comments
                   if lines[line - 1].lstrip() == comment and re.match(r"--\s*@(time|allocations|space)\b", comment)}
    start = previous_line = 0
    ends = [i for i, token in enumerate(tokens) if token.value == ";"]
    for end in [*ends, len(tokens)]:
        if start < end:
            line = tokens[start].line
            if tokens[start].value == "private":
                start += 1
            if start + 1 < end and tokens[start].value == "static" and tokens[start + 1].value == "def":
                start += 1
            words = [token.value for token in tokens[start:end]]
            if len(words) < 2 or words[0] not in {"import", "def", "inductive", "representation", "axiom"}:
                raise ValueError(f"{path}:{line}: unsupported declaration in cost scope")
            if _DECLARATIONS.intersection(words[1:]):
                raise ValueError(f"{path}:{line}: cost scope requires separate declarations with plain names")
            if words[0] == "import":
                for index, word in enumerate(words[1:]):
                    if index % 2:
                        if word != ",":
                            raise ValueError(f"{path}:{line}: unsupported import, use plain relative imports")
                    elif re.fullmatch(r'"[\w./ -]+\.ouro"', word) and not word.startswith('"/'):
                        yield Path(os.path.abspath(path.parent / word[1:-1]))
                    else:
                        raise ValueError(f"{path}:{line}: unsupported import path {word!r}")
            elif words[0] != "representation":
                contracts = tuple(annotations[i] for i in range(previous_line + 1, tokens[start].line) if i in annotations)
                yield _Declaration(path, line, words[0], words[1], words[2:], contracts)
        if end < len(tokens):
            previous_line = tokens[end].line
        start = end + 1


class _Scope:
    def __init__(self, path: Path, units: list[Path] | None):
        self.names: dict[str, list[_Declaration]] = {}
        self.proofs: dict[str, _Proof] = {}
        self.active: set[str] = set()
        pending = [path]
        seen: set[Path] = set()
        checked = {Path(os.path.abspath(unit)) for unit in units} if units is not None else None
        while pending:
            unit = pending.pop()
            if unit in seen:
                continue
            if checked is not None and unit not in checked:
                raise ValueError(f"unsupported import outside the checked closure: {unit}")
            seen.add(unit)
            for entry in _read_module(unit):
                if isinstance(entry, Path):
                    pending.append(entry)
                    continue
                self.names.setdefault(entry.name, []).append(entry)
                if entry.kind == "inductive":
                    for index, word in enumerate(entry.words[:-1]):
                        candidate = entry.words[index + 1]
                        if word in {":=", "|"} and IDENT.fullmatch(candidate):
                            self.names.setdefault(candidate, []).append(entry)
        if checked is not None and checked != seen:
            raise ValueError("unsupported difference between plain imports and checked closure")

    def lookup(self, name: str) -> _Declaration:
        owners = self.names.get(name, [])
        if len(owners) != 1:
            reason = "ambiguous" if owners else "unknown"
            raise ValueError(f"unsupported {reason} name {name!r}")
        return owners[0]

    def family(self, name: str) -> None:
        declaration = self.lookup(name)
        words = declaration.words
        if name == "List" and len(words) >= 2:
            element = words[1]
            expected = f"( {element} : Type ) : Type := | Nil : List {element} | Cons : {element} -> List {element} -> List {element}"
            constructors = ("Nil", "Cons")
        else:
            expected = ": Type := | Z : Nat | S : Nat -> Nat"
            constructors = ("Z", "S")
        if (declaration.kind != "inductive" or words != expected.split()
                or any(self.lookup(ctor) is not declaration for ctor in constructors)):
            raise ValueError(f"unsupported {name} family or shadowed constructor")

    def prove(self, name: str) -> _Proof:
        if name in self.proofs:
            return self.proofs[name]
        declaration = self.lookup(name)
        if declaration.kind != "def" or declaration.name != name:
            raise ValueError(f"unsupported call to {name!r}")
        if name in self.active:
            raise ValueError(f"unsupported recursion outside the structural fix at {name!r}")
        self.active.add(name)
        try:
            proof = _prove_fold(self, declaration)
            _check_contracts(declaration.contracts, proof)
        except RecursionError as error:
            # Report once at the root. Repeating the call path at each level takes quadratic space.
            if len(self.active) > 1:
                raise
            raise ValueError("unsupported cost analysis depth") from error
        except ValueError as error:
            raise ValueError(f"{declaration.path}:{declaration.line}: {name}: {error}") from error
        finally:
            self.active.remove(name)
        self.proofs[name] = proof
        return proof


class _Cursor(Cursor):
    def fresh(self, bound: set[str]) -> str:
        name = self.identifier()
        if name in _PROTECTED or name in bound:
            raise ValueError(f"unsupported shadowed or reserved binder {name!r}")
        bound.add(name)
        return name

    def domain(self, types: set[str]) -> str:
        is_list = self.take("List")
        element = self.identifier()
        if element not in types:
            raise ValueError(f"unsupported first-order type {element!r}")
        return f"List {element}" if is_list else element

    def parameter(self, bound: set[str], types: set[str]) -> tuple[str, str]:
        self.expect("(")
        name = self.fresh(bound)
        self.expect(":")
        domain = self.domain(types)
        self.expect(")")
        return name, domain


@dataclass(frozen=True)
class _Polynomial:
    """Coefficients of binom(n, 2), n and 1 in the potential."""

    pairs: int = 0
    linear: int = 0
    constant: int = 0

    def __add__(self, other: _Polynomial) -> _Polynomial:
        return _Polynomial(self.pairs + other.pairs, self.linear + other.linear, self.constant + other.constant)

    def at(self, size: tuple[bool, int]) -> _Polynomial:
        varying, offset = size
        value = self.pairs * (offset * (offset - 1) // 2) + self.linear * offset + self.constant
        return _Polynomial(self.pairs, self.linear + offset * self.pairs, value) if varying else _Polynomial(constant=value)

    def sum_steps(self, base: _Polynomial) -> _Polynomial:
        # Sum the step charge at tail lengths 0 through n-1, then add the Nil charge.
        if self.pairs or base.pairs or base.linear:
            raise ValueError("unsupported cost recurrence above degree two")
        return _Polynomial(self.linear, self.constant, base.constant)

    def display(self) -> str:
        terms = []
        for coefficient, variable in [(self.pairs, "binom(n,2)"), (self.linear, "n")]:
            if coefficient:
                terms.append(variable if coefficient == 1 else f"{coefficient}*{variable}")
        if self.constant or not terms:
            terms.append(str(self.constant))
        return " + ".join(terms)

    def degree(self) -> int:
        return 2 if self.pairs else int(bool(self.linear))


@dataclass
class _Charge:
    visits: _Polynomial = _Polynomial(constant=1)
    allocations: _Polynomial = _Polynomial()
    calls: int = 0


@dataclass(frozen=True)
class _Proof:
    subject: str
    type_arg: bool
    arity: int
    visits: _Polynomial
    allocations: _Polynomial


class _Branch:
    def __init__(self, scope: _Scope, fix: str, arity: int, types: set[str], tail: str | None,
                 values: dict[str, tuple[bool, int] | None]):
        self.scope, self.fix, self.arity = scope, fix, arity
        self.types, self.tail, self.values = types, tail, values
        self.charge = _Charge()

    def evaluate(self, term: Term) -> tuple[bool, int] | None:
        name, args = term.name, term.arguments
        if name in self.values and not args:
            return self.values[name]
        if name in self.values or name in self.types:
            raise ValueError(f"unsupported call or value {name!r}")
        if name == self.fix:
            if len(args) != self.arity or not self.tail or args[0] != Term(self.tail):
                raise ValueError(f"unsupported recursive call: {name} must consume the immediate tail")
            self.charge.calls += 1
            for argument in args[1:]:
                self.evaluate(argument)
            return None
        if name in {"Z", "S"}:
            self.scope.family("Nat")
            if len(args) != int(name == "S"):
                raise ValueError(f"unsupported partial or excess application of {name}")
            for argument in args:
                self.evaluate(argument)
            return None
        if name in {"Cons", "Nil"}:
            if len(args) != (3 if name == "Cons" else 1) or args[0].arguments or args[0].name not in self.types:
                raise ValueError(f"unsupported {name} construction: expected saturated, explicit type argument")
            if name == "Nil":
                return False, 0
            self.evaluate(args[1])
            size = self.evaluate(args[2])
            self.charge.allocations += _Polynomial(constant=1)
            return (size[0], size[1] + 1) if size is not None else None
        helper = self.scope.prove(name)
        if helper.type_arg:
            if not args or args[0].arguments or args[0].name not in self.types:
                raise ValueError(f"unsupported type argument for {name}")
            args = args[1:]
        if len(args) != helper.arity:
            raise ValueError(f"unsupported partial or excess application of {name}")
        size = self.evaluate(args[0])
        for argument in args[1:]:
            self.evaluate(argument)
        if size is None:
            raise ValueError(f"unsupported scan by {name}: first list length is unknown")
        self.charge.visits += helper.visits.at(size)
        self.charge.allocations += helper.allocations.at(size)
        return None


def _prove_fold(scope: _Scope, declaration: _Declaration) -> _Proof:
    cursor = _Cursor(declaration.words)
    types = {"Nat"}
    bound: set[str] = set()
    if cursor.take("("):
        types.add(cursor.fresh(bound))
        cursor.expect(":", "Type", ")")
    cursor.expect(":")
    domains = [cursor.domain(types)]
    while cursor.take("->"):
        domains.append(cursor.domain(types))
    if len(domains) < 2 or not domains[0].startswith("List "):
        raise ValueError("unsupported signature: expected a structural List argument")
    if any("Nat" in domain.split() for domain in domains):
        scope.family("Nat")
    cursor.expect(":=", "fix")
    fix = cursor.fresh(bound)
    parameters = []
    while cursor.peek() == "(":
        parameters.append(cursor.parameter(bound, types))
    if not parameters or [domain for _, domain in parameters] != domains[:len(parameters)]:
        raise ValueError("unsupported fix parameters: expected the declared list function")
    cursor.expect(":")
    result = [cursor.domain(types)]
    while cursor.take("->"):
        result.append(cursor.domain(types))
    if result != domains[len(parameters):]:
        raise ValueError("unsupported fix result: expected the remaining declared domains")
    subject = parameters[0][0]
    cursor.expect(":=", "match", subject, "with")
    branches = {}
    arity = len(domains) - 1
    while cursor.take("|"):
        pattern = cursor.identifier()
        if pattern not in {"Nil", "Cons"} or pattern in branches:
            raise ValueError(f"unsupported or repeated list branch {pattern!r}")
        local = bound.copy()
        values: dict[str, tuple[bool, int] | None] = dict.fromkeys(name for name, _ in parameters)
        values[subject] = (pattern == "Cons", int(pattern == "Cons"))
        tail = None
        if pattern == "Cons":
            if not cursor.take("_"):
                values[cursor.fresh(local)] = None
            tail = cursor.fresh(local)
            values[tail] = (True, 0)
        cursor.expect("=>")
        for expected in result[:-1]:
            cursor.expect("fun")
            name, domain = cursor.parameter(local, types)
            if domain != expected:
                raise ValueError("unsupported branch parameter type")
            cursor.expect("=>")
            values[name] = None
        branch = _Branch(scope, fix, arity, types, tail, values)
        branch.evaluate(cursor.expression())
        branches[pattern] = branch.charge
    cursor.expect("end")
    if cursor.peek() or branches.keys() != {"Nil", "Cons"}:
        raise ValueError("unsupported fold: expected exactly Nil and Cons and the complete function body")
    base, step = branches["Nil"], branches["Cons"]
    if base.calls or step.calls != 1:
        raise ValueError(f"unsupported recurrence: expected one recursive call in Cons, found {step.calls}")
    return _Proof(subject, len(types) == 2, arity, step.visits.sum_steps(base.visits),
                  step.allocations.sum_steps(base.allocations))


_TIME = ("O(1)", "O(n)", "O(n^2)")


def _check_contracts(contracts: tuple[str, ...], proof: _Proof) -> None:
    seen = set()
    for contract in contracts:
        words = contract.split()
        if words[0] == "@space":
            raise ValueError("unsupported cost contract @space: peak live memory is not modeled")
        if words[0] in seen:
            raise ValueError(f"duplicate cost contract {words[0]}")
        seen.add(words[0])
        if len(words) == 2 and words[0] == "@time" and words[1] in _TIME:
            valid = proof.visits.degree() <= _TIME.index(words[1])
            evidence = f"list_visits = {proof.visits.display()}"
        elif words in (["@allocations", "<=", "n"], ["@allocations", "<=", "0"]):
            cost = proof.allocations
            valid = not cost.pairs and not cost.constant and cost.linear <= int(words[-1] == "n")
            evidence = f"cons_allocations = {cost.display()}"
        else:
            raise ValueError(f"invalid cost contract {contract!r}")
        if not valid:
            raise ValueError(f"cost contract violated: {contract} ({evidence})")


def compare_identity(path: Path, name: str, *, units: list[Path]) -> list[str]:
    """Cost the exact pair of wrappers checked by the list induction proof."""
    path = Path(os.path.abspath(path))
    scope = _Scope(path, units)
    scope.family("List")
    scope.family("Nat")
    proof = scope.prove(name)
    if proof.arity not in {1, 2} or not proof.visits.degree():
        raise ValueError("expected a traversal of the input list")
    application = [name, *(["Nat"] if proof.type_arg else []), "xs"]
    if proof.arity == 2:
        application.extend(["(", "Nil", "Nat", ")"])
    signature = "( xs : List Nat ) : List Nat :=".split()
    for side, body in (("left", application), ("right", ["xs"])):
        binding = scope.lookup("ouro_laws_" + side)
        if binding.path != path or binding.kind != "def" or binding.words != signature + body:
            raise ValueError(f"unsupported {side} expression in the identity proof")
    return [f"  list_visits <= {proof.visits.display()} -> 0",
            f"  cons_allocations <= {proof.allocations.display()} -> 0"]


def analyze(path: Path, name: str, *, units: list[Path] | None = None) -> list[str]:
    """Analyze the selected root definition after compiler acceptance of its closure."""
    path = Path(os.path.abspath(path))
    try:
        scope = _Scope(path, units)
        declaration = scope.lookup(name)
        if declaration.path != path or declaration.name != name:
            raise ValueError(f"expected a definition of {name!r} in the selected file")
        scope.family("List")
        proof = scope.prove(name)
    except (OSError, ValueError) as error:
        raise ValueError(f"cost {name} in {path}: {error}") from error
    return [
        f"COST {name} n=length({proof.subject})",
        f"  list_visits <= {proof.visits.display()}",
        f"  cons_allocations <= {proof.allocations.display()}",
        f"  time {_TIME[proof.visits.degree()]}",
        *(f"  VERIFIED {contract}" for contract in declaration.contracts),
    ]
