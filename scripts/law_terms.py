"""Project public Ouro signatures onto calls over lists of natural numbers."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from structural_quality import IDENT, lex, pairs

if TYPE_CHECKING:
    from pathlib import Path


@dataclass(frozen=True)
class Function:
    name: str
    call: str
    arity: int
    result: str


@dataclass(frozen=True)
class _Signature:
    parameters: tuple[tuple[str | None, tuple[str, ...]], ...]
    result: tuple[str, ...]


def _unparen(words: list[str]) -> list[str]:
    links = pairs(words)
    start, stop = 0, len(words)
    while start < stop and words[start] == "(" and links.get(start) == stop - 1:
        start, stop = start + 1, stop - 1
    return words[start:stop]


def _binder(words: list[str]) -> list[tuple[str, tuple[str, ...]]]:
    if ":" not in words:
        return []
    colon = words.index(":")
    names = words[:colon]
    if not names or not words[colon + 1:] or not all(IDENT.fullmatch(name) for name in names):
        return []
    domain = tuple(_unparen(words[colon + 1:]))
    return [(name, domain) for name in names]


def _arrow_parts(words: list[str]) -> list[list[str]]:
    words = _unparen(words)
    links = pairs(words)
    parts = []
    start = pos = 0
    while pos < len(words):
        if words[pos] == "->":
            parts.append(words[start:pos])
            start = pos + 1
        elif words[pos] in {"(", "[", "{"}:
            if pos not in links:
                return []
            pos = links[pos]
        pos += 1
    return [*parts, words[start:]]


def _signature(header: list[str]) -> _Signature | None:
    links = pairs(header)
    parameters = []
    pos = 0
    while pos < len(header) and header[pos] == "(" and pos in links:
        close = links[pos]
        group = _binder(header[pos + 1:close])
        if not group:
            return None
        parameters.extend(group)
        pos = close + 1
    if header[pos:pos + 1] != [":"]:
        return None
    parts = _arrow_parts(header[pos + 1:])
    if not parts or not all(parts):
        return None
    for domain in parts[:-1]:
        unwrapped = _unparen(domain)
        group = _binder(unwrapped) if unwrapped != domain else []
        parameters.extend(group or [(None, tuple(unwrapped))])
    return _Signature(tuple(parameters), tuple(_unparen(parts[-1])))


def _declarations(path: Path, kind: str):
    try:
        tokens, _ = lex(path.read_bytes().decode("utf-8"), "ouro", collect_comments=False)
    except (OSError, ValueError) as error:
        raise ValueError(f"{path}: cannot read source: {error}") from error
    words = [token.value for token in tokens]
    for pos, word in enumerate(words):
        if word == "import":
            end = pos + 1
            while end < len(words) and (words[end].startswith('"') or words[end] == ","):
                end += 1
            if words[end:end + 1] != [";"]:
                raise ValueError(f"{path}:{tokens[pos].line}: laws supports only plain imports")
        if word != kind or pos + 1 >= len(words) or not IDENT.fullmatch(words[pos + 1]):
            continue
        start = pos
        while start and words[start - 1] in {"private", "static"}:
            start -= 1
        name = words[pos + 1]
        hidden = "private" in words[start:pos]
        if hidden or kind != "def":
            yield name, hidden, None
            continue
        end = pos + 2
        while end < len(words) and words[end] not in {":=", ";", "def"}:
            end += 1
        signature = _signature(words[pos + 2:end]) if words[end:end + 1] == [":="] else None
        yield name, False, signature


def _project(name: str, signature: _Signature, *, has_equality: bool) -> Function | None:
    call = [name]
    types: set[str] = set()
    arity = 0
    for binder, domain in signature.parameters:
        specialized = tuple("Nat" if word in types else word for word in domain)
        if specialized == ("List", "Nat"):
            arity += 1
        elif arity:
            return None
        elif domain == ("Type",) and binder and binder not in {"Nat", "List", "Bool", "Type"}:
            types.add(binder)
            call.append("Nat")
        elif binder == "eq" and has_equality and specialized == ("Nat", "->", "Nat", "->", "Bool"):
            call.append("eq_nat")
        elif len(domain) == 3 and domain[0] in types and domain[2] in types and domain[1] == "->":
            call.append("S")
        else:
            return None
    result = tuple("Nat" if word in types else word for word in signature.result)
    if result == ("Nat",) and arity != 1:
        return None
    if arity not in {1, 2} or result not in {("Nat",), ("List", "Nat")}:
        return None
    return Function(name, " ".join(call), arity, " ".join(result))


def scoped_types(units: list[Path]) -> tuple[str, str] | None:
    """Return the compiler's scoped names for visible List and Nat inductives."""
    names = {}
    for index, path in enumerate(units):
        for name, hidden, _ in _declarations(path, "inductive"):
            if hidden or name not in {"List", "Nat"}:
                continue
            if name in names:
                return None
            names[name] = f"_ouro_m_{index}_{name}"
    if "List" in names and "Nat" in names:
        return names["List"], names["Nat"]
    return None


def functions(units: list[Path], selected: list[str] | None) -> list[Function]:
    """Select functions from a resolved plain-import closure in dependency order."""
    definitions: dict[str, _Signature | None] = {}
    private: set[str] = set()
    root_names: list[str] = []
    for path in units:
        for name, hidden, signature in _declarations(path, "def"):
            if hidden:
                private.add(name)
                continue
            if name in definitions:
                raise ValueError(f"{path}: ambiguous public function {name!r}")
            definitions[name] = signature
            if path == units[-1]:
                root_names.append(name)

    equality = definitions.get("eq_nat")
    has_equality = (
        equality is not None
        and tuple(domain for _, domain in equality.parameters) == (("Nat",), ("Nat",))
        and equality.result == ("Bool",)
    )
    names = selected if selected is not None else [
        *root_names, *(name for name in ("append", "length", "map") if name not in root_names),
    ]
    result = []
    seen = set()
    for name in names:
        if name in seen:
            raise ValueError(f"duplicate function {name!r}")
        seen.add(name)
        signature = definitions.get(name)
        function = _project(name, signature, has_equality=has_equality) if signature else None
        if function:
            result.append(function)
        elif selected is not None:
            if name in definitions:
                raise ValueError(f"unsupported signature for {name!r}")
            if name in private:
                raise ValueError(f"private function {name!r}")
            raise ValueError(f"unknown function {name!r}")
    if not result:
        raise ValueError("no supported public functions selected")
    return result
