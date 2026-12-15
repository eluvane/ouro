"""Shared parser for first-order applications in the experimental passes."""

from __future__ import annotations

from dataclasses import dataclass

from structural_quality import IDENT


@dataclass(frozen=True)
class Term:
    name: str
    arguments: tuple[Term, ...] = ()


class Cursor:
    def __init__(self, words: list[str], position: int = 0):
        self.words = words
        self.position = position

    def peek(self) -> str:
        return self.words[self.position] if self.position < len(self.words) else ""

    def take(self, word: str) -> bool:
        if self.peek() != word:
            return False
        self.position += 1
        return True

    def expect(self, *words: str) -> None:
        for word in words:
            if not self.take(word):
                raise ValueError(f"unsupported syntax: expected {word!r}, found {self.peek() or 'end of file'!r}")

    def identifier(self) -> str:
        word = self.peek()
        if not IDENT.fullmatch(word):
            raise ValueError(f"unsupported syntax: expected an identifier, found {word or 'end of file'!r}")
        self.position += 1
        return word

    def expression(self) -> Term:
        if self.take("("):
            head = self.expression()
            self.expect(")")
        else:
            head = Term(self.identifier())
        arguments = list(head.arguments)
        while self.peek() not in {"", ",", ")", "|", "end", ";"}:
            if self.take("("):
                arguments.append(self.expression())
                while self.take(",") and self.peek() != ")":
                    arguments.append(self.expression())
                self.expect(")")
            else:
                arguments.append(Term(self.identifier()))
        return Term(head.name, tuple(arguments))
