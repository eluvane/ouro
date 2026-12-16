#!/usr/bin/env python3
"""Regenerate or verify the analyzer public-API baseline from ``std/`` source.

The analyzer baseline stores ``path<TAB>name<TAB>fnv1a64(signature)`` plus
maintainer-owned namespace/use-intent metadata. Generated hashes are refreshed;
records contribute one projection per public field.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Optional, Sequence

from repo_support import bind_relative_path, write_json_atomic
from structural_quality_legacy import IDENT, Token, lex

ROOT = Path(__file__).resolve().parents[1]
rel = bind_relative_path(ROOT)
BASELINE = ROOT / "quality" / "api_surface.tsv"
BASELINE_FRAGMENT_DIR = BASELINE.parent / "api_surface"
REPORT_KIND = "ouro.api-baseline.v1"
HEADER = "# Ouro public API baseline v2. Columns: path<TAB>name<TAB>fnv1a64(sig)<TAB>namespace<TAB>use-intent"
DECLARATIONS = {"private", "def", "axiom", "inductive", "record", "effect", "import", "intrinsic", "representation"}
BRACKETS = {"(": ")", "[": "]", "{": "}"}


def hash_text(text: str) -> int:
    value = 1469598103934665603
    for byte in text.encode("utf-8", "surrogateescape"):
        value ^= byte
        value = (value * 1099511628211) & 0xFFFFFFFFFFFFFFFF
    return value


def header_text(tokens: Sequence[Token]) -> str:
    parts = []
    previous_end = tokens[0].start
    for token in tokens:
        if token.start != previous_end:
            parts.append(" ")
        parts.append(token.value)
        previous_end = token.end
    return " ".join("".join(parts).split())


def static_def_at(tokens: Sequence[Token], index: int) -> bool:
    # Without a semicolon, static can be the last operand of the preceding definition.
    return (tokens[index].value == "static" and index + 1 < len(tokens) and tokens[index + 1].value == "def"
            and (index == 0 or tokens[index - 1].value in {";", "private"}))


def signature_at(tokens: Sequence[Token], start: int, path: str) -> tuple[str, int]:
    name_index = start + (2 if static_def_at(tokens, start) else 1)
    closing: list[str] = []
    for index in range(name_index, len(tokens)):
        token = tokens[index]
        if token.value in DECLARATIONS:
            break
        if not closing and token.value == ":=":
            return header_text(tokens[start:index]), token.line
        if not closing and token.value == ";":
            break
        if token.value in BRACKETS:
            closing.append(BRACKETS[token.value])
        elif token.value in BRACKETS.values():
            if not closing or closing.pop() != token.value:
                raise ValueError(f"{path}:{tokens[start].line}: malformed API signature")
    raise ValueError(f"{path}:{tokens[start].line}: unterminated API signature")


def collect_signature(lines: Sequence[str], start: int, path: str) -> tuple[str, int]:
    try:
        tokens, _ = lex("\n" * start + "\n".join(lines[start:]), "ouro", collect_comments=False)
    except ValueError as error:
        raise ValueError(f"{path}:{start + 1}: unterminated API signature") from error
    if not tokens:
        raise ValueError(f"{path}:{start + 1}: unterminated API signature")
    return signature_at(tokens, 0, path)


def std_sources() -> list[Path]:
    return sorted((path for path in (ROOT / "std").rglob("*.ouro") if path.is_file()), key=lambda path: path.relative_to(ROOT).as_posix())


def baseline_paths() -> list[Path]:
    paths = [BASELINE]
    if BASELINE_FRAGMENT_DIR.is_dir():
        paths.extend(sorted(path for path in BASELINE_FRAGMENT_DIR.glob("*.tsv") if path.is_file()))
    return paths


def read_combined_baseline() -> str:
    lines = [HEADER]
    seen: set[tuple[str, str]] = set()
    for path in baseline_paths():
        if not path.is_file():
            continue
        for raw in path.read_text(encoding="utf-8").splitlines():
            if raw.startswith("#") or not raw.strip():
                continue
            columns = raw.split("\t")
            if len(columns) < 2:
                continue
            key = (columns[0], columns[1])
            if key in seen:
                continue
            seen.add(key)
            lines.append(raw)
    return "\n".join(lines) + "\n"


def record_bare_names(tokens: list[Token]) -> set[str]:
    names = set()
    for index, token in enumerate(tokens):
        if not IDENT.fullmatch(token.value):
            continue
        if index + 1 < len(tokens) and tokens[index + 1].value == "@" and token.end == tokens[index + 1].start:
            continue
        if index >= 2 and tokens[index - 1].value == "@" and tokens[index - 2].end == tokens[index - 1].start:
            if tokens[index - 1].end == token.start and IDENT.fullmatch(tokens[index - 2].value):
                continue
        names.add(token.value)
    return names


def record_signatures(tokens: list[Token], index: int, relative: str) -> list[tuple[str, str]]:
    start = tokens[index]
    fields = []
    try:
        record = tokens[index + 1].value
        if not IDENT.fullmatch(record) or tokens[index + 2].value != ":":
            raise ValueError
        ctor = "Mk" + record
        index += 3
        while tokens[index].value != "where":
            if tokens[index].value in {";", "def", "record"}:
                raise ValueError
            index += 1
        index += 1
        while tokens[index].value != "end":
            name, following = tokens[index:index + 2]
            if name.value == "constructor" and IDENT.fullmatch(following.value) and tokens[index + 2].value == ";":
                ctor = following.value
                index += 3
                continue
            if not IDENT.fullmatch(name.value) or following.value != ":":
                raise ValueError
            index += 2
            begin = index
            closing = []
            while closing or tokens[index].value != ";":
                value = tokens[index].value
                if value in BRACKETS:
                    closing.append(BRACKETS[value])
                elif value in BRACKETS.values():
                    if not closing or closing.pop() != value:
                        raise ValueError
                index += 1
            if begin == index:
                raise ValueError
            parts = tokens[begin:index]
            fields.append((name.value, header_text(parts), record_bare_names(parts)))
            index += 1
    except (IndexError, ValueError):
        raise ValueError(f"{relative}:{start.line}: malformed API record") from None
    result = []
    for label, field_type, names in fields:
        binder = "p"
        while binder == ctor or binder in names:
            binder = "_" + binder
        name = f"{record}_{label}"
        result.append((name, f"def {name} ({binder} : {record}) : {field_type}"))
    return result


def rows_for(path: Path) -> list[tuple[str, str, str, str]]:
    relative = path.relative_to(ROOT).as_posix()
    rows: list[tuple[str, str, str, str]] = []
    source = path.read_text(encoding="utf-8")
    try:
        tokens, _ = lex(source, "ouro", collect_comments=False)
    except ValueError as error:
        raise ValueError(f"{relative}: {error}") from error
    for index, token in enumerate(tokens):
        if token.value not in {"def", "record"}:
            continue
        start = index - 1 if index and static_def_at(tokens, index - 1) else index
        if start and tokens[start - 1].value == "private":
            continue
        if token.value == "record":
            entries = record_signatures(tokens, index, relative)
        else:
            if index + 1 >= len(tokens) or not IDENT.fullmatch(tokens[index + 1].value):
                raise ValueError(f"{relative}:{token.line}: missing API definition name")
            signature, _ = signature_at(tokens, start, relative)
            entries = [(tokens[index + 1].value, signature)]
        for name, signature in entries:
            rows.append((relative, name, f"{hash_text(signature):x}", signature))
    return rows


def existing_rows() -> list[tuple[str, str, str]]:
    if not BASELINE.is_file():
        return []
    rows: list[tuple[str, str, str]] = []
    for line in read_combined_baseline().splitlines():
        if line.startswith("#"):
            continue
        columns = line.split("\t")
        if len(columns) >= 3:
            rows.append((columns[0], columns[1], line))
    return rows


def changed_members(before: str, after: str) -> dict[str, list[str]]:
    def entries(text: str) -> dict[str, str]:
        rows = (line.split("\t", 2) for line in text.splitlines() if line.strip() and not line.startswith("#"))
        return {f"{path}::{name}": remaining for path, name, remaining in rows if path and name}

    old = entries(before)
    new = entries(after)
    return {
        "removed": sorted(old.keys() - new.keys()),
        "added": sorted(new.keys() - old.keys()),
        "changed": sorted(key for key in old.keys() & new.keys() if old[key] != new[key]),
    }


def render_baseline() -> tuple[str, int, int]:
    sources = std_sources()
    generated: dict[tuple[str, str], tuple[str, str, str, str]] = {}
    order: list[tuple[str, str]] = []
    for source in sources:
        for row in rows_for(source):
            key = (row[0], row[1])
            if key in generated:
                raise ValueError(f"{row[0]}: duplicate public definition {row[1]}")
            generated[key] = row
            order.append(key)

    existing = existing_rows()
    metadata: dict[tuple[str, str], tuple[str, str]] = {}
    for path, name, raw in existing:
        columns = raw.split("\t")
        if len(columns) >= 5:
            metadata[(path, name)] = (columns[3], columns[4].split("#", 1)[0].strip())

    def render(key: tuple[str, str]) -> str:
        path, name, digest, signature = generated[key]
        namespace, intent = metadata.get(key, ("std", "public"))
        return f"{path}\t{name}\t{digest}\t{namespace or 'std'}\t{intent or 'public'}\t# {signature}"

    lines = [HEADER]
    emitted: set[tuple[str, str]] = set()
    for path, name, _ in existing:
        key = (path, name)
        if key in generated:
            lines.append(render(key))
            emitted.add(key)
    for key in order:
        if key not in emitted:
            lines.append(render(key))
            emitted.add(key)
    return "\n".join(lines) + "\n", len(lines) - 1, len(sources)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="fail instead of updating when the baseline drifts")
    parser.add_argument("--allow-removals", action="store_true", help="write reviewed removals to the baseline")
    parser.add_argument("--report", default="_build/api_baseline/api-baseline.json")
    args = parser.parse_args(argv)

    if not BASELINE.is_file():
        raise SystemExit(f"API_BASELINE: missing {BASELINE.relative_to(ROOT).as_posix()}")
    try:
        rendered, rows, source_count = render_baseline()
    except ValueError as error:
        print(f"API_BASELINE: FAIL {error}", file=sys.stderr)
        return 1
    # Fragments are maintainer inputs; the analyzer loads only the generated
    # aggregate, so check that file itself rather than a virtual merged view.
    current = BASELINE.read_text(encoding="utf-8")
    drift = rendered != current
    try:
        changes = changed_members(current, rendered)
    except ValueError:
        print(f"API_BASELINE: FAIL malformed row in {rel(BASELINE)}", file=sys.stderr)
        return 1
    wrote = False
    if drift and not args.check and (not changes["removed"] or args.allow_removals):
        BASELINE.write_text(rendered, encoding="utf-8", newline="\n")
        wrote = True
        drift = False

    report_path = Path(args.report)
    if not report_path.is_absolute():
        report_path = ROOT / report_path
    report = {
        "kind": REPORT_KIND,
        "pass": not drift,
        "check_only": args.check,
        "baseline": BASELINE.relative_to(ROOT).as_posix(),
        "baseline_fragments": [path.relative_to(ROOT).as_posix() for path in baseline_paths()[1:]],
        "rows": rows,
        "std_sources": source_count,
        "drift": drift,
        "wrote": wrote,
        "members": changes,
    }
    write_json_atomic(report_path, report)
    if drift:
        print(f"API_BASELINE: DRIFT rows={rows} sources={source_count} report={rel(report_path)}")
        for change, members in changes.items():
            for member in members:
                print(f"  {change} {member}")
        if changes["removed"] and not args.check:
            print("  Review the removed exports before regenerating with --allow-removals.")
        return 1
    state = "WROTE" if wrote else "OK unchanged"
    print(f"API_BASELINE: {state} rows={rows} sources={source_count} report={rel(report_path)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
