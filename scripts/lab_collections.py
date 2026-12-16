"""Select a checked membership representation for a literal Ouro collection."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from structural_quality import IDENT, lex

if TYPE_CHECKING:
    from pathlib import Path


MAX_TABLE_SLOTS = 8
MIN_TABLE_ITEMS = 3
DECLARATIONS = {"def", "axiom", "inductive", "record", "effect", "intrinsic", "extern", "representation", "import"}
NAT_LITERAL = re.compile(r"(?:[0-9](?:_?[0-9])*|0[xX][0-9a-fA-F](?:_?[0-9a-fA-F])*|0[bB][01](?:_?[01])*)\Z")


def _definitions(words: list[str]):
    for pos, word in enumerate(words[:-1]):
        if word != "def":
            continue
        start = pos
        while start and words[start - 1] in {"static", "private"}:
            start -= 1
        end = pos + 2
        while end < len(words) and words[end] != ";" and words[end] not in DECLARATIONS:
            end += 1
        yield words[pos + 1], "private" in words[start:pos], words[pos + 2:end]


def _literal_keys(path: Path, name: str, definition: list[str]) -> list[int]:
    error = f"{path}: {name!r} requires a literal List Nat such as [2, 0, 2, 3]"
    match definition:
        case [":", "List", "Nat", ":=", "[", *items, "]"] | [":=", "(", "[", *items, "]", ":", "List", "Nat", ")"]:
            pass
        case [":=", "[", *items, "]"] if items:
            pass
        case _:
            raise ValueError(error)
    if any(separator != "," for separator in items[1::2]):
        raise ValueError(error)
    keys = []
    for item in items[::2]:
        if item == "Z":
            keys.append(0)
        elif NAT_LITERAL.fullmatch(item):
            base = {"0x": 16, "0b": 2}.get(item[:2].lower(), 10)
            number = item if base == 10 else item[2:]
            digits = number.replace("_", "").lstrip("0") or "0"
            # A key above the last slot selects the list regardless of its exact value.
            if len(digits) > MAX_TABLE_SLOTS.bit_length():
                keys.append(MAX_TABLE_SLOTS)
            else:
                keys.append(int(digits, base))
        else:
            raise ValueError(error)
    return keys


def _query_equality(definition: list[str], collection: str, declared: set[str]) -> str | None:
    match definition:
        case (["(", key, ":", "Nat", ")", ":", "Bool", ":=", operation, *args]
              | [":", "Nat", "->", "Bool", ":=", "fun", key, "=>", operation, *args]
              | [":", "Nat", "->", "Bool", ":=", "fun", "(", key, ":", "Nat", ")", "=>", operation, *args]):
            pass
        case _:
            return None
    if not IDENT.fullmatch(key) or key == collection or operation not in {"mem", "elem"} or operation in declared:
        return None
    if args[:1] == ["("] and args[-1:] == [")"]:
        args = args[1:-1]
        if args[-1:] == [","]:
            args = args[:-1]
        if args[1::2] != [",", ",", ","]:
            return None
        args = args[::2]
    if len(args) == 4 and args[0] == "Nat" and args[2:] == [key, collection] and IDENT.fullmatch(args[1]):
        return args[1]
    return None


def _table_lookup(prefix: str, query: str, key: str, width: int) -> str:
    entries = ", ".join(f"{query} {index}" for index in range(width))
    return (
        f"static def {prefix}_table : List Bool := [{entries}];\n\n"
        f"def {prefix}_member ({key} : Nat) : Bool :=\n"
        f"    (fix {key}_probe ({key}_slots : List Bool) ({key}_index : Nat) : Bool :=\n"
        f"       match {key}_slots with\n"
        f"       | Nil => {query} {key}\n"
        "       | Cons value rest =>\n"
        f"           match {key}_index with | Z => value | S earlier => {key}_probe rest earlier end\n"
        f"       end) {prefix}_table {key};\n"
    )


def _table_proof(prefix: str, query: str, key: str, width: int) -> str:
    lines = []
    subject = key
    for index in range(width):
        indent = " " * (4 + 2 * index)
        tail = f"{key}_{index}"
        lines.extend([f"{indent}match {subject} with", f"{indent}| Z => {prefix}_refl ({query} {index})",
                      f"{indent}| S {tail} =>"])
        subject = tail
    outside = "(S " * width + subject + ")" * width
    lines.append(" " * (4 + 2 * width) + f"{prefix}_refl ({query} {outside})")
    lines.extend(" " * (4 + 2 * index) + "end" for index in reversed(range(width)))
    return "\n".join(lines) + ";\n"


def generate(path: Path, name: str) -> str:
    if not IDENT.fullmatch(name):
        raise ValueError(f"{path}: invalid collection name {name!r}")
    try:
        tokens, _ = lex(path.read_bytes().decode("utf-8"), "ouro", collect_comments=False)
    except (OSError, ValueError) as error:
        raise ValueError(f"{path}: cannot read Ouro source: {error}") from error
    words = [token.value for token in tokens]
    definitions = list(_definitions(words))
    matches = [(hidden, definition) for label, hidden, definition in definitions if label == name]
    if len(matches) != 1 or matches[0][0]:
        raise ValueError(f"{path}: expected one public collection definition named {name!r}")
    keys = _literal_keys(path, name, matches[0][1])
    declared = {words[pos + 1] for pos, word in enumerate(words[:-1]) if word in DECLARATIONS and word != "import"}
    queries = [(label, equality) for label, hidden, definition in definitions
               if not hidden and (equality := _query_equality(definition, name, declared)) is not None]
    if not queries:
        raise ValueError(f"{path}: {name!r} requires a public membership query using mem or elem on that collection")
    query, equality = next((item for item in queries if item[1] == "eq_nat"), queries[0])
    width = max(keys, default=-1) + 1
    dense = (equality == "eq_nat" and equality not in declared and len(keys) >= MIN_TABLE_ITEMS and width <= MAX_TABLE_SLOTS
             and 2 * len(set(keys)) >= width)
    prefix = f"lab_{name}"
    key = "lookup_key" if query.startswith("lab_key") else "lab_key"
    prop = f"{key}_property"
    generated = [f"{prefix}_{suffix}" for suffix in ("member", "member_correct", "refl", "verified")]
    if dense:
        generated.append(f"{prefix}_table")
    for symbol in generated:
        if symbol in declared:
            raise ValueError(f"{path}: the generated name {symbol!r} already has a declaration")
    if dense:
        source = _table_lookup(prefix, query, key, width)
        proof = _table_proof(prefix, query, key, width)
    else:
        source = f"def {prefix}_member ({key} : Nat) : Bool := {query} {key};\n"
        proof = f"    {prefix}_refl ({query} {key});\n"
    return (
        source + f"\nprivate def {prefix}_refl (value : Bool) (property : Bool -> Type)\n"
        "    (holds : property value) : property value := holds;\n\n"
        f"def {prefix}_member_correct ({key} : Nat) :\n"
        f"    ({prop} : Bool -> Type) -> {prop} ({query} {key}) -> {prop} ({prefix}_member {key}) :=\n"
        + proof + f"\nstatic def {prefix}_verified : Nat := let certificate := {prefix}_member_correct in Z;\n"
    )
