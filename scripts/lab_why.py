"""Locate a disagreement between closed, named Nat computations."""

from __future__ import annotations

import sys
from dataclasses import dataclass
from typing import TYPE_CHECKING

from structural_quality import IDENT, lex

if TYPE_CHECKING:
    from pathlib import Path

MAX_NODES = 64


@dataclass(frozen=True)
class Binding:
    line: int
    body: tuple[str, ...]


def bindings(path: Path) -> dict[str, Binding]:
    tokens, _ = lex(path.read_bytes().decode("utf-8"), "ouro", collect_comments=False)
    words = [token.value for token in tokens]
    result = {}
    if path.with_suffix(".golden").exists():
        raise ValueError("use ordinary test for programs with golden output")
    for pos, word in enumerate(words[:-1]):
        if word != "def":
            continue
        name = words[pos + 1]
        if name == "main":
            raise ValueError("use ordinary test for programs with main")
        if not IDENT.fullmatch(name) or words[pos + 2:pos + 5] != [":", "Nat", ":="]:
            continue
        start = pos - 1
        if start >= 0 and words[start] == "static":
            start -= 1
        if start >= 0 and words[start] == "private":
            continue
        if name in result:
            raise ValueError(f"duplicate computation {name}")
        end = words.index(";", pos + 5) if ";" in words[pos + 5:] else len(words)
        result[name] = Binding(tokens[pos].line, tuple(words[pos + 5:end]))
    return result


def trace(values: dict[str, Binding], root: str) -> dict[str, tuple[str, ...]]:
    if root not in values:
        raise ValueError(f"expected a public def {root} : Nat")
    positions = {name: index for index, name in enumerate(values)}
    nodes = {}
    pending = [root]
    while pending:
        name = pending.pop()
        if name in nodes:
            continue
        if len(nodes) == MAX_NODES:
            raise ValueError(f"dependency trace exceeds {MAX_NODES} named observations")
        body = values[name].body
        if not body or any(word in {"let", "match", "if", "fun", "fix", "do", "open", "handle", "perform"}
                           or not (IDENT.fullmatch(word) or word.isdecimal() or word in {"(", ")", ","})
                           for word in body):
            raise ValueError(f"{name}: expose branches and local bindings through a named helper")
        children = tuple(dict.fromkeys(word for word in body if word in values))
        if any(positions[child] >= positions[name] for child in children):
            raise ValueError(f"{name}: expected earlier named dependencies")
        nodes[name] = children
        pending.extend(reversed(children))
    return nodes


def observation_source(names: list[str]) -> tuple[str, list[str]]:
    labels = [f"ouro_why_value_{index}" for index in range(len(names))]
    definitions = [
        f"static def {label} : List (List Nat) := "
        f"Cons (List Nat) (Cons Nat {name} (Nil Nat)) (Nil (List Nat));"
        for label, name in zip(labels, names, strict=True)
    ]
    return "\n".join(definitions) + "\n", labels


def ask(name: str, actual: int) -> bool:
    print(f"Is {name} = {actual} correct? [y/n] ", file=sys.stderr, end="", flush=True)
    answer = sys.stdin.readline().strip().lower()
    if answer not in {"yes", "y", "no", "n"}:
        raise ValueError("expected yes or no")
    return answer in {"yes", "y"}


def locate(path: Path, values: dict[str, Binding], nodes: dict[str, tuple[str, ...]],
           actual: dict[str, int], expected: dict[str, int], *, interactive: bool = False) -> tuple[int, list[str]]:
    current = next(iter(nodes))
    answers = {}
    lines = []

    def agrees(name: str) -> bool | None:
        if name not in answers:
            got = actual[name]
            if name in expected:
                answers[name] = got == expected[name]
            elif interactive:
                answers[name] = ask(name, got)
            else:
                return None
            verdict = "OK" if answers[name] else "DIFF"
            detail = f" expected={expected[name]}" if name in expected else ""
            lines.append(f"{verdict} {name} actual={got}{detail}")
        return answers[name]

    matched = agrees(current)
    if matched is None:
        raise ValueError(f"provide expected_{current}, --against FILE or --ask")
    if matched:
        return 0, lines
    while True:
        unknown = []
        for child in nodes[current]:
            correct = agrees(child)
            if correct is None:
                unknown.append(child)
            elif not correct:
                current = child
                break
        else:
            if unknown:
                lines.append(f"UNRESOLVED {current} missing={','.join(unknown)}")
            else:
                lines.append(f"SUSPECT {path}:{values[current].line} {current}")
            return 1, lines
