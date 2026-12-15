"""Specialize a closed NatProgram to a function of its dynamic Nat input."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from structural_quality import IDENT, lex

if TYPE_CHECKING:
    from pathlib import Path


_ARITY = {"ProgramInput": 0, "ProgramZero": 0, "ProgramSucc": 1, "ProgramIfZero": 3}


@dataclass(frozen=True, slots=True)
class _Residual:
    is_zero: bool | None
    fragments: tuple[str | _Residual, ...]

    def render(self) -> str:
        parts = []
        pending: list[str | _Residual] = [self]
        while pending:
            part = pending.pop()
            if isinstance(part, str):
                parts.append(part)
            else:
                pending.extend(reversed(part.fragments))
        return "".join(parts)


def _apply(constructor: str, arguments: list[_Residual], input_name: str) -> _Residual:
    if constructor not in _ARITY:
        raise ValueError(f"unsupported NatProgram constructor {constructor!r}")
    if len(arguments) != _ARITY[constructor]:
        raise ValueError(f"wrong arity for {constructor}: expected {_ARITY[constructor]}, got {len(arguments)}")
    if constructor == "ProgramInput":
        return _Residual(None, (input_name,))
    if constructor == "ProgramZero":
        return _Residual(True, ("Z",))
    if constructor == "ProgramSucc":
        return _Residual(False, ("(S ", arguments[0], ")"))
    test, when_zero, when_succ = arguments
    if test.is_zero is None:
        # Conversion keeps a match on an unknown value even if the branches agree.
        return _Residual(None, ("(match ", test, " with | Z => ", when_zero, " | S _ => ", when_succ, " end)"))
    return when_zero if test.is_zero else when_succ


def _call(parts: list[str | _Residual], input_name: str) -> _Residual:
    if not parts:
        raise ValueError("expected a NatProgram constructor")
    head, *operands = parts
    if isinstance(head, _Residual):
        if operands:
            raise ValueError("a NatProgram value cannot take arguments")
        return head
    arguments = [part if isinstance(part, _Residual) else _apply(part, [], input_name) for part in operands]
    return _apply(head, arguments, input_name)


def _specialize(words: list[str], input_name: str) -> str:
    parts: list[str | _Residual] = []
    groups: list[tuple[list[str | _Residual], list[_Residual]]] = []
    for word in words:
        if word == "(":
            groups.append((parts, []))
            parts = []
        elif word == ",":
            if not groups or not groups[-1][0]:
                raise ValueError("unexpected comma outside constructor arguments")
            groups[-1][1].append(_call(parts, input_name))
            parts = []
        elif word == ")":
            if not groups:
                raise ValueError("unexpected closing parenthesis")
            parent, arguments = groups.pop()
            if parts or not arguments:
                arguments.append(_call(parts, input_name))
            parent.extend(arguments)
            parts = parent
        else:
            parts.append(word)
    if groups:
        raise ValueError("unclosed constructor expression")
    return _call(parts, input_name).render()


def generate(path: Path, name: str) -> str:
    if not IDENT.fullmatch(name) or name == "_":
        raise ValueError(f"{path}: invalid program name {name!r}")
    try:
        tokens, _ = lex(path.read_bytes().decode("utf-8"), "ouro", collect_comments=False)
    except (OSError, ValueError) as error:
        raise ValueError(f"{path}: cannot read source: {error}") from error
    words = [token.value for token in tokens]
    definitions = [pos for pos, word in enumerate(words) if word == "def" and words[pos + 1:pos + 2] == [name]]
    if not definitions:
        raise ValueError(f"{path}: no definition of {name!r}")
    if len(definitions) > 1:
        raise ValueError(f"{path}: duplicate definition of {name!r}")
    pos = definitions[0]
    location = f"{path}:{tokens[pos].line}: {name}"
    start = pos
    while start and words[start - 1] in {"private", "static"}:
        start -= 1
    if "private" in words[start:pos]:
        raise ValueError(f"{location}: private program")
    body = pos + 2
    if words[body:body + 2] == [":", "NatProgram"]:
        body += 2
    if words[body:body + 1] != [":="]:
        raise ValueError(f"{location}: expected a closed definition of type NatProgram")
    try:
        end = words.index(";", body + 1)
    except ValueError as error:
        raise ValueError(f"{location}: expected ';' after the program") from error
    argument = "input_" if name == "input" else "input"
    predicate = "predicate_" if name == "predicate" else "predicate"
    try:
        residual = _specialize(words[body + 1:end], argument)
    except ValueError as error:
        raise ValueError(f"{location}: {error}") from error

    function = f"{name}_specialized"
    # The static dependency check follows the proof's type through the unused let.
    return (f"def {function} ({argument} : Nat) : Nat := {residual};\n\n"
            f"def {function}_correct ({argument} : Nat) ({predicate} : Nat -> Type)\n"
            f"    (evidence : {predicate} (interpret_nat_program {name} {argument})) :\n"
            f"    {predicate} ({function} {argument}) := evidence;\n\n"
            f"static def {function}_checked : Nat := let witness := {function}_correct in Z;\n")
