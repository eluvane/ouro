"""Lift first-order structural Nat functions to lists and prove their length law."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from lab_syntax import Cursor, Term
from structural_quality import IDENT, lex

if TYPE_CHECKING:
    from pathlib import Path


@dataclass(frozen=True)
class _Operation:
    recursive_name: str
    parameters: tuple[str, ...]
    predecessor: str
    zero: Term
    successor: Term


class _Reader(Cursor):
    def operation(self) -> _Operation:
        self.expect(":", "Nat")
        arity = 0
        while self.take("->"):
            self.expect("Nat")
            arity += 1
        if not arity:
            raise ValueError("expected at least one Nat argument")
        self.expect(":=", "fix")
        recursive_name = self.identifier()
        parameters = []
        while self.take("("):
            parameters.append(self.identifier())
            while self.peek() != ":":
                parameters.append(self.identifier())
            self.expect(":", "Nat", ")")
        if len(parameters) != arity:
            raise ValueError(f"expected {arity} Nat fix parameters, found {len(parameters)}")
        binders = [recursive_name, *parameters]
        if len(set(binders)) != len(binders) or {"_", "S", "Z"}.intersection(binders):
            raise ValueError("fix binders must be distinct names other than _, S and Z")
        self.expect(":", "Nat", ":=", "match", parameters[0], "with")
        self.take("|")
        branches = {}
        predecessor = ""
        for index in range(2):
            if index:
                self.expect("|")
            constructor = self.identifier()
            if constructor not in {"Z", "S"} or constructor in branches:
                raise ValueError("expected one Z branch and one S branch")
            if constructor == "S":
                predecessor = self.identifier()
                if predecessor in {recursive_name, "S", "Z"}:
                    raise ValueError(f"unsupported shadowing by pattern binder {predecessor!r}")
            self.expect("=>")
            branches[constructor] = self.expression()
        self.expect("end", ";")
        return _Operation(recursive_name, tuple(parameters), predecessor, branches["Z"], branches["S"])


def _read(source: str, name: str) -> _Operation:
    tokens, _ = lex(source, "ouro", collect_comments=False)
    words = [token.value for token in tokens]
    positions = []
    for pos, word in enumerate(words):
        if word != "def" or words[pos + 1:pos + 2] != [name]:
            continue
        start = pos
        while start and words[start - 1] in {"private", "static"}:
            start -= 1
        if start and words[start - 1] != ";":
            continue
        if start != pos:
            raise ValueError(f"expected a public ordinary definition, found {' '.join(words[start:pos + 1])}")
        positions.append(pos)
    if not positions:
        raise ValueError("public definition not found in the input file")
    if len(positions) != 1:
        raise ValueError("multiple definitions in the input file")
    return _Reader(words, positions[0] + 2).operation()


def _apply(function: str, *arguments: str) -> str:
    return " ".join([function, *(f"({arg})" if " " in arg else arg for arg in arguments)])


@dataclass(frozen=True)
class _Image:
    term: str
    recursive_arguments: tuple[str, ...] = ()
    successors: int = 0


def _lift(term: Term, operation: _Operation, element: str, variables: dict[str, str],
          *, step: bool, allow_recursion: bool = True) -> _Image:
    successors = 0
    while term.name == "S":
        if not step:
            raise ValueError("S in the Z branch has no list element to supply")
        if len(term.arguments) != 1:
            raise ValueError("S requires one argument")
        term = term.arguments[0]
        successors += 1

    recursive_arguments = ()
    if term.name == operation.recursive_name:
        if not allow_recursion:
            raise ValueError("nested recursive calls in arguments are unsupported")
        if (not step or len(term.arguments) != len(operation.parameters) or operation.predecessor == "_"
                or term.arguments[0] != Term(operation.predecessor)):
            raise ValueError("a recursive call must be fully applied to the immediate predecessor first")
        others = (_lift(arg, operation, element, variables, step=True, allow_recursion=False).term
                  for arg in term.arguments[1:])
        recursive_arguments = ("rest", *others)
        result = _apply("lift", *recursive_arguments)
    elif term.arguments:
        raise ValueError(f"unsupported application of {term.name!r}")
    elif term.name == "Z":
        result = _apply("Nil", element)
    elif term.name in variables:
        result = variables[term.name]
    else:
        raise ValueError(f"unsupported branch term {term.name!r}")

    for _ in range(successors):
        result = _apply("Cons", element, "item", result)
    return _Image(result, recursive_arguments, successors)


def _proof_branch(image: _Image, proof: str, predicate: str, premise: str) -> str:
    body = "witness"
    if image.recursive_arguments:
        motive = predicate
        if image.successors:
            # Transport the induction hypothesis through each S above the recursive call.
            value = "n"
            for _ in range(image.successors):
                value = _apply("S", value)
            motive = f"fun (n : Nat) => {_apply(predicate, value)}"
        body = _apply(proof, *image.recursive_arguments, motive, "witness")
    return f"fun ({predicate} : Nat -> Type) (witness : {_apply(predicate, premise)}) => {body}"


def _generate(name: str, operation: _Operation) -> str:
    def fresh(binder: str) -> str:
        return binder + "'" if binder == name else binder

    element, predicate, proof = fresh("A"), fresh("P"), fresh("prove")
    arity = len(operation.parameters)
    standard = ["xs", "ys", "zs"][:arity] + [f"items{i}" for i in range(4, arity + 1)]
    arguments = [fresh(arg) for arg in standard]
    first, *others = arguments
    lifted = f"{name}_list"
    list_type = f"List {element}"
    binders = [f"({arg} : {list_type})" for arg in arguments]
    variables = dict(zip(operation.parameters, arguments, strict=True))
    empty, cons = _apply("Nil", element), _apply("Cons", element, "item", "rest")
    # The proof specializes the scrutinee to its constructor even when a branch uses its original name.
    variables[operation.parameters[0]] = empty
    base = _lift(operation.zero, operation, element, variables, step=False)
    variables[operation.parameters[0]] = cons
    if operation.predecessor != "_":
        variables[operation.predecessor] = "rest"
    step = _lift(operation.successor, operation, element, variables, step=True)

    def length_of_lift(structure: str) -> str:
        return _apply("length", element, _apply(lifted, element, structure, *others))

    right = _apply(name, *(_apply("length", element, arg) for arg in arguments))
    law = f"({predicate} : Nat -> Type) -> {_apply(predicate, length_of_lift(first))} -> {_apply(predicate, right)}"
    list_domain = " -> ".join([list_type] * (arity + 1))
    return (
        f"def {lifted} ({element} : Type) : {list_domain} :=\n"
        f"  fix lift {' '.join(binders)} : {list_type} :=\n"
        f"    match {first} with\n"
        f"    | Nil => {base.term}\n"
        f"    | Cons item rest => {step.term}\n"
        "    end;\n\n"
        f"def {lifted}_length ({element} : Type) : {' -> '.join(binders)} ->\n"
        f"    {law} :=\n"
        f"  fix {proof} {' '.join(binders)} :\n"
        f"      {law} :=\n"
        f"    match {first} with\n"
        f"    | Nil => {_proof_branch(base, proof, predicate, length_of_lift(empty))}\n"
        f"    | Cons item rest => {_proof_branch(step, proof, predicate, length_of_lift(cons))}\n"
        "    end;\n\n"
        f"static def {lifted}_verified : Nat :=\n"
        "  let nil_length (A : Type) (P : Nat -> Type) (h : P (length A (Nil A))) : P Z := h in\n"
        "  let cons_length (A : Type) (item : A) (rest : List A) (P : Nat -> Type)\n"
        "      (h : P (length A (Cons A item rest))) : P (S (length A rest)) := h in\n"
        f"  let witness := {lifted}_length in Z;\n"
    )


def generate(path: Path, name: str) -> str:
    """Generate an Ouro source fragment. The caller must import the input and check the result."""
    if not IDENT.fullmatch(name):
        raise ValueError(f"{path}: invalid definition name {name!r}")
    try:
        operation = _read(path.read_bytes().decode("utf-8"), name)
        return _generate(name, operation)
    except (OSError, ValueError) as error:
        raise ValueError(f"{path}: ornament {name}: {error}") from error
    except RecursionError as error:
        raise ValueError(f"{path}: ornament {name}: expression nesting exceeds the parser limit") from error
