#!/usr/bin/env python3
"""Report Shed omissions that a long compiler or lint job would find later.

The walker in tools/clippy/semantic_unit.ouro drops selected import cones so
one lint process stays inside its address-space cap. This command reads those
literal inventories, the import graph, and match arms. It does not run the
compiler. A reported name is a declaration lint would not harvest, a bare name
whose only definition was never imported, a stub-list line that is missing or
repeated, or a match that dropped one or two constructors.
"""
from __future__ import annotations

import os
import re
import sys
import tempfile
from collections import defaultdict
from fnmatch import fnmatch
from functools import cache, lru_cache
from itertools import chain
from pathlib import Path
from typing import TYPE_CHECKING

from selfhost_module_cache import DECL_RE, quoted_import_targets

if TYPE_CHECKING:
    from collections.abc import Container, Iterator, Mapping

ROOT = Path(__file__).resolve().parents[1]
UNIT = ROOT / "tools/clippy/semantic_unit.ouro"
WORKER = ROOT / "tools/lint_worker.ouro"
PLATFORM_PREFIX = "runtime/platform/"
LIST_RE = re.compile(
    r"^def (?P<name>[A-Za-z_][A-Za-z0-9_']*) : List String :=\s*\[(?P<body>[^\]]*)\];",
    re.MULTILINE,
)
IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_']*")
DECL_HEAD_RE = re.compile(
    r"^\s*(private\s+)?(def|inductive|record|axiom|theorem|lemma|effect|handler|intrinsic|extern)"
    r"\s+([A-Za-z_][A-Za-z0-9_']*)"
)
NEXT_DECL_RE = re.compile(
    r"^\s*(?:private\s+)?(?:def|inductive|record|axiom|theorem|lemma|effect|handler|intrinsic|extern|import)\b"
)
CTOR_RE = re.compile(r"\|\s*([A-Za-z_][A-Za-z0-9_']*)\b")
CONTRACT_CALL_RE = re.compile(
    r"cm_skip_import_(?P<kind>path|for)\s+\"(?P<a>[^\"\n]+)\"(?:\s+\"(?P<b>[^\"\n]+)\")?"
)
KEYWORDS = {
    "def", "inductive", "record", "axiom", "theorem", "lemma", "effect", "handler",
    "match", "with", "end", "let", "in", "if", "then", "else", "fix", "fun", "Type",
    "import", "do", "where", "private", "public", "module", "open", "as", "exposing",
    "intrinsic", "extern", "representation",
}
DECL_WORDS = {
    "def", "inductive", "record", "axiom", "theorem", "lemma", "effect", "handler",
    "intrinsic", "extern",
}
ImportSnapshot = dict[str, tuple[str, list[str]]]


class GapError(ValueError):
    """The inventories or an import graph cannot be read."""


def string_list(source: str, name: str) -> tuple[str, ...]:
    found = [match for match in LIST_RE.finditer(source) if match.group("name") == name]
    if len(found) != 1:
        raise GapError(f"{name} is not a single literal String list")
    body = found[0].group("body")
    items = tuple(re.findall(r'"([^"\\\n]*)"', body))
    if not items or re.sub(r'"[^"\\\n]*"|[\s,]', "", body):
        raise GapError(f"{name} is not a single literal String list")
    return items


def load_rules(source: str) -> dict[str, tuple[str, ...]]:
    if f'prim_string_starts path "{PLATFORM_PREFIX}"' not in source:
        raise GapError("runtime platform prefix differs from the Shed stub rule")
    return {
        "keep": string_list(source, "cm_keep_import_paths"),
        "exact": string_list(source, "cm_skip_exact_paths"),
        "analyze": string_list(source, "cm_skip_analyze_paths"),
        "impl": string_list(source, "cm_skip_impl_paths"),
    }


def stubbed(path: str, root: str, direct: set[str], rules: Mapping[str, Container[str]]) -> bool:
    if path == root or path in direct or path in rules["keep"]:
        return False
    if root.startswith("runtime/") and path.startswith(PLATFORM_PREFIX):
        return False
    if path.startswith(PLATFORM_PREFIX) or path in rules["exact"] or path in rules["analyze"] or path in rules["impl"]:
        return True
    return False


def code_words(source: str) -> Iterator[tuple[str, int, str | None]]:
    """Words outside comments and literals, with the preceding word."""
    index = 0
    line = 1
    previous: str | None = None
    while index < len(source):
        if source[index] == "\n":
            line += 1
            index += 1
            continue
        if source[index].isspace():
            index += 1
            continue
        if source.startswith("--", index):
            end = source.find("\n", index)
            index = len(source) if end < 0 else end
            continue
        if source.startswith('"""', index) or source.startswith('r#"', index) or source[index] in "\"'":
            if source.startswith('"""', index):
                end = source.find('"""', index + 3)
                index = len(source) if end < 0 else end + 3
            elif source.startswith('r#"', index):
                end = source.find('"#', index + 3)
                index = len(source) if end < 0 else end + 2
            else:
                quote = source[index]
                index += 1
                while index < len(source) and source[index] != quote:
                    index += 2 if source[index] == "\\" else 1
                index += int(index < len(source))
            continue
        match = IDENT_RE.match(source, index)
        if match is None:
            index += 1
            continue
        word = match.group(0)
        yield word, line, previous
        previous = word
        index = match.end()


def definitions(source: str) -> set[str]:
    return {match.group(2) for line in source.splitlines() if (match := DECL_RE.match(line))}


def read_source(resolved_root: Path, path: str) -> str:
    file = (resolved_root / path).resolve()
    if not file.is_relative_to(resolved_root) or not file.is_file():
        raise GapError(f"import target is missing: {path}")
    return file.read_text(encoding="utf-8")


def production_roots(root: Path) -> list[str]:
    worker = (root / "tools/lint_worker.ouro").read_text(encoding="utf-8")
    directories = string_list(worker, "defaults")
    found: list[str] = []
    for directory in directories:
        base = root / directory
        if not base.is_dir():
            raise GapError(f"lint root is missing: {directory}")
        found.extend(sorted(path.relative_to(root).as_posix() for path in base.rglob("*.ouro")))
    if not found:
        raise GapError("lint roots contain no Ouro sources")
    return found


def gaps_for(root: Path, rules: dict[str, tuple[str, ...]], roots: list[str], *,
             import_snapshot: ImportSnapshot | None = None) -> list[str]:
    resolved_root = root.resolve()
    rule_paths = {key: frozenset(paths) for key, paths in rules.items()}
    text: dict[str, str] = {}
    imports: dict[str, list[str]] = {}

    def load(path: str) -> str:
        if path not in text:
            source = read_source(resolved_root, path)
            targets = quoted_import_targets(source, path)
            text[path], imports[path] = source, targets
            if import_snapshot is not None:
                import_snapshot[path] = (source, targets)
        return text[path]

    @cache
    def declared_names(path: str) -> set[str]:
        return definitions(text[path])

    @lru_cache(maxsize=64)
    def used_lines(path: str) -> dict[str, list[int]]:
        source = text[path]
        binders = set(re.findall(r"\(\s*([A-Za-z_][A-Za-z0-9_']*)\s*:", source))
        positions: dict[str, list[int]] = defaultdict(list)
        for word, line, previous in code_words(source):
            if previous == "def" or word in binders:
                continue
            lines = positions[word]
            if not lines or lines[-1] != line:
                lines.append(line)
        return positions

    full_of: dict[str, set[str]] = {}

    def full_closure(path: str) -> set[str]:
        cached = full_of.get(path)
        if cached is not None:
            return cached
        load(path)
        seen = {path}
        pending = list(imports[path])
        while pending:
            nxt = pending.pop()
            if nxt in seen:
                continue
            seen.add(nxt)
            load(nxt)
            pending.extend(imports[nxt])
        full_of[path] = seen
        return seen

    def reachable(entry: str) -> tuple[set[str], bool]:
        """Return harvested files and whether any import was stubbed."""
        load(entry)
        direct = set(imports[entry])
        harvested: set[str] = set()
        seen: set[str] = set()
        pending = [entry]
        had_stub = False
        while pending:
            path = pending.pop()
            if path in seen:
                continue
            seen.add(path)
            load(path)
            if stubbed(path, entry, direct, rule_paths):
                had_stub = True
                continue
            harvested.add(path)
            pending.extend(imports[path])
        return harvested, had_stub

    reports: dict[tuple[str, str, str], str] = {}
    for entry in roots:
        harvested, had_stub = reachable(entry)
        if not had_stub:
            continue
        beyond: dict[str, str] = {}
        for path in full_closure(entry):
            if path in harvested:
                continue
            for name in declared_names(path):
                beyond.setdefault(name, path)
        if not beyond:
            continue
        available: set[str] = set()
        for path in harvested:
            available.update(declared_names(path))
        missing = beyond.keys() - available
        if not missing:
            continue
        for path in harvested:
            positions = used_lines(path)
            reached = None
            for word in positions.keys() & missing:
                owner = beyond[word]
                if reached is None:
                    reached = full_closure(path)
                if owner not in reached:
                    continue
                for line in positions[word]:
                    key = (f"{path}:{line}", word, owner)
                    reports.setdefault(key, f"CLIPPY_IMPORT_GAP root={entry} use={path}:{line} name={word} stub={owner}")
    return sorted(reports.values())


def inventory_problems(root: Path, rules: dict[str, tuple[str, ...]]) -> list[str]:
    seen: dict[str, str] = {}
    found: list[str] = []
    for key in ("keep", "exact", "analyze", "impl"):
        for path in rules[key]:
            previous = seen.get(path)
            if previous is not None:
                found.append(
                    f"CLIPPY_IMPORT_OMISSION kind=duplicate-path list={key} path={path} also={previous}"
                )
            else:
                seen[path] = key
            if not (root / path).is_file():
                found.append(f"CLIPPY_IMPORT_OMISSION kind=missing-file list={key} path={path}")
    return found


def function_body(source: str, name: str) -> str | None:
    marker = f"def {name} "
    start = source.find(marker)
    if start < 0:
        return None
    lines = source[start:].splitlines()
    body = [lines[0]]
    for line in lines[1:]:
        if line.startswith("def "):
            break
        body.append(line)
    return "\n".join(body)


def contract_problems(source: str, rules: dict[str, tuple[str, ...]]) -> list[str]:
    body = function_body(source, "cm_import_bound_contracts")
    if body is None:
        return ["CLIPPY_IMPORT_OMISSION kind=contract detail=missing"]
    found: list[str] = []
    calls = list(CONTRACT_CALL_RE.finditer(body))
    if not calls:
        return ["CLIPPY_IMPORT_OMISSION kind=contract detail=unreadable"]
    for call in calls:
        prefix = body[max(0, call.start() - 40):call.start()]
        expect_stub = re.search(r"notb\s*\(\s*$", prefix) is None
        if call.group("kind") == "path":
            path = call.group("a")
            entry = "compiler/root.ouro"
            label = f"cm_skip_import_path path={path}"
        else:
            entry = call.group("a")
            path = call.group("b")
            if path is None:
                return ["CLIPPY_IMPORT_OMISSION kind=contract detail=unreadable"]
            label = f"cm_skip_import_for entry={entry} path={path}"
        actual = stubbed(path, entry, set(), rules)
        if actual != expect_stub:
            found.append(f"CLIPPY_IMPORT_OMISSION kind=contract call={label} stub={actual}")
    return found


def source_tokens(source: str) -> list[tuple[str, str, int, bool]]:
    tokens: list[tuple[str, str, int, bool]] = []
    index = 0
    line = 1
    while index < len(source):
        if source[index] == "\n":
            line += 1
            index += 1
            continue
        if source[index].isspace():
            index += 1
            continue
        if source.startswith("--", index):
            end = source.find("\n", index)
            index = len(source) if end < 0 else end
            continue
        if source.startswith('"""', index) or source.startswith('r#"', index) or source[index] in "\"'":
            if source.startswith('"""', index):
                end = source.find('"""', index + 3)
                chunk = source[index:len(source) if end < 0 else end]
                line += chunk.count("\n")
                index = len(source) if end < 0 else end + 3
            elif source.startswith('r#"', index):
                end = source.find('"#', index + 3)
                chunk = source[index:len(source) if end < 0 else end]
                line += chunk.count("\n")
                index = len(source) if end < 0 else end + 2
            else:
                quote = source[index]
                index += 1
                while index < len(source) and source[index] != quote:
                    if source[index] == "\n":
                        line += 1
                    index += 2 if source[index] == "\\" else 1
                index += int(index < len(source))
            continue
        match = IDENT_RE.match(source, index)
        if match is not None:
            tokens.append(("w", match.group(0), line, index > 0 and source[index - 1] == "."))
            index = match.end()
            continue
        if source.startswith(("=>", ":=", "||"), index):
            tokens.append(("s", source[index:index + 2], line, False))
            index += 2
            continue
        tokens.append(("s", source[index], line, False))
        index += 1
    return tokens


def module_facts(source: str) -> tuple[set[str], dict[str, tuple[str, ...]]]:
    public: set[str] = set()
    inductives: dict[str, tuple[str, ...]] = {}
    lines = source.splitlines()
    index = 0
    while index < len(lines):
        match = DECL_HEAD_RE.match(lines[index])
        if match is None:
            index += 1
            continue
        private = match.group(1) is not None
        kind = match.group(2)
        name = match.group(3)
        if not private:
            public.add(name)
        if kind != "inductive":
            index += 1
            continue
        body = [lines[index]]
        index += 1
        while index < len(lines) and NEXT_DECL_RE.match(lines[index]) is None:
            body.append(lines[index])
            index += 1
            if body[-1].rstrip().endswith(";") and not body[-1].lstrip().startswith("|"):
                break
        ctors = tuple(item.group(1) for item in CTOR_RE.finditer("\n".join(body)))
        if ctors:
            inductives[name] = ctors
            if not private:
                public.update(ctors)
    return public, inductives


def repo_sources(root: Path) -> list[str]:
    found: list[str] = []
    for directory, children, files in os.walk(root, followlinks=False):
        relative = Path(directory).relative_to(root)
        children[:] = [
            name for name in children if name != "_build"
            and not (name == "_cache" and not relative.parts)
            and not (name == "stage0" and relative.parts == ("compiler",))
        ]
        # Matching directories and links must still reach read_source for validation.
        found.extend((relative / name).as_posix() for name in chain(children, files) if fnmatch(name, "*.ouro"))
    if not found:
        raise GapError("repository contains no Ouro sources")
    return sorted(found)


def binder_and_matches(
    tokens: list[tuple[str, str, int, bool]], constructors: set[str]
) -> tuple[set[str], list[tuple[str, int]], list[tuple[int, list[str]]]]:
    binders: set[str] = set()
    matches: list[tuple[int, list[str]]] = []
    pattern_at: set[int] = set()
    conditional_fields: dict[int, set[str]] = {}
    index = 0
    count = len(tokens)
    while index < count:
        kind, text, line, dotted = tokens[index]
        if kind == "w" and text in DECL_WORDS and not dotted and index + 1 < count and tokens[index + 1][0] == "w":
            binders.add(tokens[index + 1][1])
        if kind == "w" and text == "let" and not dotted:
            cursor = index + 1
            if cursor < count and tokens[cursor][1] == "!":
                cursor += 1
            if index and tokens[index - 1][1] == "if" and cursor < count and tokens[cursor][0] == "w":
                cursor += 1
                while cursor + 1 < count and tokens[cursor][1] == "." and tokens[cursor + 1][0] == "w":
                    cursor += 2
                start = cursor
                while cursor < count and tokens[cursor][0] == "w":
                    cursor += 1
                if cursor < count and tokens[cursor][1] == ":=":
                    conditional_fields[index - 1] = {tokens[pos][1] for pos in range(start, cursor)}
                    pattern_at.update(range(start, cursor))
            elif cursor < count and tokens[cursor][0] == "w":
                binders.add(tokens[cursor][1])
        if kind == "w" and text in ("fix", "as") and not dotted and index + 1 < count and tokens[index + 1][0] == "w":
            binders.add(tokens[index + 1][1])
        if kind == "w" and text == "fun" and not dotted:
            cursor = index + 1
            if cursor < count and tokens[cursor][1] == "(":
                cursor += 1
            if cursor < count and tokens[cursor][0] == "w":
                binders.add(tokens[cursor][1])
        if kind == "s" and text == "(" and index + 2 < count and tokens[index + 1][0] == "w" and tokens[index + 2][1] == ":":
            binders.add(tokens[index + 1][1])
        if kind == "w" and text in ("match", "handle") and not dotted:
            cursor = index + 1
            nested = 0
            while cursor < count:
                word_kind, word, _word_line, _word_dotted = tokens[cursor]
                if word_kind == "w" and word == "match":
                    nested += 1
                elif word_kind == "w" and word == "with" and nested == 0:
                    break
                elif word_kind == "w" and word == "end" and nested:
                    nested -= 1
                cursor += 1
            else:
                index += 1
                continue
            arms: list[str] = []
            cursor += 1
            depth = 0
            while cursor < count:
                word_kind, word, _word_line, _word_dotted = tokens[cursor]
                if word_kind == "w" and word == "match":
                    depth += 1
                elif word_kind == "w" and word == "end":
                    if depth == 0:
                        break
                    depth -= 1
                elif depth == 0 and word_kind == "s" and word == "|":
                    if cursor + 1 < count and tokens[cursor + 1][0] == "w":
                        arms.append(tokens[cursor + 1][1])
                    elif cursor + 1 < count and tokens[cursor + 1][1] == "_":
                        arms.append("_")
                    else:
                        arms.append("?")
                    look = cursor + 1
                    parentheses = 0
                    expect_constructor = True
                    while look < count:
                        look_kind, look_text, _look_line, _look_dotted = tokens[look]
                        pattern_at.add(look)
                        if look_kind == "s" and look_text == "(":
                            parentheses += 1
                            expect_constructor = True
                        elif look_kind == "s" and look_text == ")":
                            parentheses = max(0, parentheses - 1)
                            expect_constructor = False
                        elif look_kind == "s" and look_text in ("=>", "|") and parentheses == 0:
                            break
                        elif look_kind == "w":
                            if not (expect_constructor and look_text in constructors):
                                binders.add(look_text)
                            expect_constructor = False
                        look += 1
                cursor += 1
            matches.append((line, arms))
        index += 1
    uses = []
    conditions: list[tuple[int, bool]] = []
    for index, (kind, text, line, dotted) in enumerate(tokens):
        if kind == "w" and not dotted:
            if text == "if":
                conditions.append((index, False))
            elif text == "then" and conditions:
                conditions[-1] = (conditions[-1][0], True)
            elif text == "else" and conditions:
                conditions.pop()
        if kind != "w" or dotted or index in pattern_at or text in KEYWORDS or text in DECL_WORDS:
            continue
        if index + 1 < count and tokens[index + 1][1] in (":", ":="):
            continue
        if any(active and text in conditional_fields.get(start, ()) for start, active in conditions):
            continue
        uses.append((text, line))
    return binders, uses, matches


def read_tree(root: Path, files: list[str], *,
              import_snapshot: ImportSnapshot | None = None) -> tuple[dict[str, str], dict[str, list[str]]]:
    resolved_root = root.resolve()
    text: dict[str, str] = {}
    imports: dict[str, list[str]] = {}
    for path in files:
        source = read_source(resolved_root, path)
        text[path] = source
        previous = import_snapshot.pop(path, None) if import_snapshot is not None else None
        imports[path] = previous[1] if previous is not None and previous[0] == source else quoted_import_targets(source, path)
    return text, imports


def omission_scan(root: Path, checked: list[str], *, import_snapshot: ImportSnapshot | None = None) -> list[str]:
    files = repo_sources(root)
    text, imports = read_tree(root, files, import_snapshot=import_snapshot)
    # A name with more than one owner cannot produce a forgotten-import finding.
    public_owner: dict[str, str | None] = {}
    shapes: dict[str, set[tuple[str, ...]]] = {}
    ctor_owner: dict[str, str] = {}
    ambiguous: set[str] = set()
    for path in files:
        names, inductives = module_facts(text[path])
        for name in names:
            if public_owner.setdefault(name, path) != path:
                public_owner[name] = None
        for inductive, ctors in inductives.items():
            shapes.setdefault(inductive, set()).add(ctors)
            for ctor in ctors:
                previous = ctor_owner.get(ctor)
                if previous is not None and previous != inductive:
                    ambiguous.add(ctor)
                ctor_owner[ctor] = inductive
    conflicts = {name for name, rows in shapes.items() if len(rows) != 1}
    constructors = set(ctor_owner)
    closures: dict[str, set[str]] = {}

    def closure(path: str) -> set[str]:
        cached = closures.get(path)
        if cached is not None:
            return cached
        seen: set[str] = set()
        pending = [path]
        while pending:
            current = pending.pop()
            if current in seen:
                continue
            if current not in text:
                raise GapError(f"import target is missing: {current}")
            seen.add(current)
            pending.extend(imports[current])
        closures[path] = seen
        return seen

    reports: dict[tuple[str, str, str], str] = {}
    for path in checked:
        if path not in text:
            raise GapError(f"import target is missing: {path}")
        binders, uses, matches = binder_and_matches(source_tokens(text[path]), constructors)
        reached = closure(path)
        seen_names: set[str] = set()
        for name, line in uses:
            if name in binders or name in seen_names:
                continue
            owner = public_owner.get(name)
            if owner is None or owner in reached:
                continue
            seen_names.add(name)
            reports[(f"{path}:{line}", name, owner)] = (
                f"CLIPPY_IMPORT_OMISSION kind=forgotten-import use={path}:{line} name={name} owner={owner}"
            )
        for line, arms in matches:
            if not arms or any(arm in ("_", "?") or arm in ambiguous or arm not in ctor_owner for arm in arms):
                continue
            owners = {ctor_owner[arm] for arm in arms}
            if len(owners) != 1:
                continue
            inductive = next(iter(owners))
            if inductive in conflicts:
                continue
            expected = set(next(iter(shapes[inductive])))
            if len(expected) < 4:
                continue
            have = set(arms)
            if not have <= expected:
                continue
            missing = expected - have
            if not missing or len(missing) > 2 or len(have) < len(expected) - 2:
                continue
            for ctor in sorted(missing):
                reports[(f"{path}:{line}", inductive, ctor)] = (
                    f"CLIPPY_IMPORT_OMISSION kind=match-arm use={path}:{line} inductive={inductive} missing={ctor}"
                )
    return sorted(reports.values())


def scan(root: Path) -> list[str]:
    unit = (root / "tools/clippy/semantic_unit.ouro").read_text(encoding="utf-8")
    rules = load_rules(unit)
    roots = production_roots(root)
    import_snapshot: ImportSnapshot = {}
    found = gaps_for(root, rules, roots, import_snapshot=import_snapshot)
    found.extend(inventory_problems(root, rules))
    found.extend(contract_problems(unit, rules))
    found.extend(omission_scan(root, roots, import_snapshot=import_snapshot))
    return sorted(set(found))


def self_test() -> int:
    from unittest.mock import patch

    failures: list[str] = []
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary) / "repo"
        excluded = [root / name for name in ("_build", "_cache", "compiler/stage0", "src/_build")]
        for directory in excluded:
            directory.mkdir(parents=True)
            (directory / "ignored.ouro").touch()
        for relative in (".hidden/.name.ouro", "src/_cache/source.ouro", "compiler/stage0x/keep.ouro", "upper.OURO"):
            source = root / relative
            source.parent.mkdir(parents=True, exist_ok=True)
            source.touch()
        (root / "directory.ouro").mkdir()
        outside = Path(temporary) / "external"
        outside.mkdir()
        (outside / "external.ouro").touch()
        link = root / "link.ouro"
        try:
            link.symlink_to(outside, target_is_directory=True)
        except OSError as error:
            # Windows error 1314 means the account cannot create a symbolic link.
            if os.name != "nt" or getattr(error, "winerror", None) != 1314:
                raise
        expected = sorted(path.relative_to(root).as_posix() for path in root.rglob("*.ouro")
                          if not any(directory in path.parents for directory in excluded))
        with patch.object(os, "scandir", wraps=os.scandir) as scanned:
            actual = repo_sources(root)
        if actual != expected:
            failures.append("repository discovery changed glob matches or order: " + repr(actual))
        visited = {Path(call.args[0]) for call in scanned.call_args_list}
        if root not in visited or visited.intersection([*excluded, link]):
            failures.append("repository discovery entered a pruned tree or followed a directory link")
    rules = {
        "keep": ("compiler/base.ouro",),
        "exact": ("std/process.ouro",),
        "analyze": (),
        "impl": (),
    }
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary)
        (root / "compiler").mkdir()
        (root / "std").mkdir()
        (root / "runtime/platform").mkdir(parents=True)
        middle = root / "compiler/middle.ouro"
        middle_source = ('import "../std/process.ouro";\n'
                         "def bridge : Nat := add process_spawn process_spawn;\n"
                         "def other : Nat := process_spawn Z;\n"
                         "def bound (hidden_only : Nat) : Nat := hidden_only;\n")
        middle.write_text(middle_source, encoding="utf-8")
        (root / "compiler/root.ouro").write_text(
            'import "middle.ouro", "base.ouro";\n'
            "def main : Nat := add (process_spawn deeper_only) base_value;\n",
            encoding="utf-8",
        )
        (root / "compiler/second.ouro").write_text(
            'import "middle.ouro", "base.ouro";\ndef second : Nat := bridge;\n', encoding="utf-8",
        )
        (root / "std/deeper.ouro").write_text("def deeper_only : Nat := Z;\n", encoding="utf-8")
        (root / "std/hidden.ouro").write_text(
            'import "deeper.ouro";\ndef hidden_only : Nat := Z;\n',
            encoding="utf-8",
        )
        (root / "std/process.ouro").write_text(
            'import "hidden.ouro";\ndef process_spawn (n : Nat) : Nat := n;\n',
            encoding="utf-8",
        )
        (root / "compiler/base.ouro").write_text("def base_value : Nat := Z;\n", encoding="utf-8")
        (root / "runtime/platform/windows_fs.ouro").write_text("def platform_only : Nat := Z;\n", encoding="utf-8")
        (root / "std/direct.ouro").write_text(
            'import "process.ouro";\ndef use_direct : Nat := process_spawn Z;\n',
            encoding="utf-8",
        )
        (root / "compiler/quoted.ouro").write_text(
            'import "../std/process.ouro";\n'
            'def text : String := "process_spawn";\n',
            encoding="utf-8",
        )
        entries = ["compiler/root.ouro", "compiler/second.ouro"]
        fixture_root = root / "compiler" / ".."
        with (patch.object(sys.modules[__name__], "definitions", wraps=definitions) as declared,
              patch.object(sys.modules[__name__], "code_words", wraps=code_words) as lexed,
              patch.object(Path, "resolve", autospec=True, side_effect=Path.resolve) as resolutions):
            found = gaps_for(fixture_root, rules, entries)
        shared_gaps = [
            f"CLIPPY_IMPORT_GAP root=compiler/root.ouro use=compiler/middle.ouro:{line} "
            "name=process_spawn stub=std/process.ouro"
            for line in (2, 3)
        ]
        root_gaps = [
            "CLIPPY_IMPORT_GAP root=compiler/root.ouro use=compiler/root.ouro:2 "
            "name=deeper_only stub=std/deeper.ouro",
            "CLIPPY_IMPORT_GAP root=compiler/root.ouro use=compiler/root.ouro:2 "
            "name=process_spawn stub=std/process.ouro",
        ]
        expected_gaps = [*shared_gaps, *root_gaps]
        if found != expected_gaps:
            failures.append("stubbed declarations were not reported exactly: " + repr(found))
        if declared.call_count != 7:
            failures.append(f"shared declarations were extracted {declared.call_count} times across seven sources")
        middle_scans = sum(call.args == (middle_source,) for call in lexed.call_args_list)
        if middle_scans != 1:
            failures.append(f"the shared source was scanned {middle_scans} times")
        reversed_gaps = [*root_gaps, *(line.replace("root=compiler/root.ouro", "root=compiler/second.ouro")
                                      for line in shared_gaps)]
        if gaps_for(root, rules, entries[::-1]) != reversed_gaps:
            failures.append("the gap scan did not credit the first root that harvested a shared use")
        if [call.args[0] for call in resolutions.call_args_list].count(fixture_root) != 1:
            failures.append("the import gap scan resolved its root more than once")

        unit = root / "tools/clippy/semantic_unit.ouro"
        unit.parent.mkdir(parents=True)
        unit.write_text('def cm_import_bound_contracts : Bool := cm_skip_import_path "std/process.ouro";\n',
                        encoding="utf-8")
        module = sys.modules[__name__]
        with (patch.object(module, "load_rules", return_value=rules),
              patch.object(module, "production_roots", return_value=entries)):
            with (patch.object(module, "read_source", wraps=read_source) as reads,
                  patch.object(module, "quoted_import_targets", wraps=quoted_import_targets) as parsed):
                combined = scan(root)
            if combined != expected_gaps:
                failures.append("the combined scan changed the exact findings: " + repr(combined))
            middle_path = "compiler/middle.ouro"
            middle_reads = sum(call.args[1] == middle_path for call in reads.call_args_list)
            middle_parses = sum(call.args[1] == middle_path for call in parsed.call_args_list)
            if (middle_reads, middle_parses) != (2, 1):
                failures.append(f"the combined scan read the shared source {middle_reads} times "
                                f"and parsed its imports {middle_parses} times")

            def change_import(source: str, current_rules: dict[str, tuple[str, ...]],
                              check_contracts=contract_problems) -> list[str]:
                middle.write_text(middle_source.replace("std/process.ouro", "std/missing.ouro"), encoding="utf-8")
                return check_contracts(source, current_rules)

            with patch.object(module, "contract_problems", side_effect=change_import):
                try:
                    scan(root)
                except GapError as error:
                    if str(error) != "import target is missing: std/missing.ouro":
                        failures.append("a changed import reported a different error: " + str(error))
                else:
                    failures.append("the omission scan accepted an import replaced between phases")
        middle.write_text(middle_source, encoding="utf-8")

        (root / "std/deeper.ouro").write_text("def new_deeper : Nat := Z;\n", encoding="utf-8")
        if gaps_for(root, rules, entries) != [*shared_gaps, root_gaps[-1]]:
            failures.append("a later scan kept declarations from an earlier source snapshot")
        middle.write_text(middle_source.replace("process_spawn", "process_spare"), encoding="utf-8")
        if gaps_for(root, rules, entries) != root_gaps[-1:]:
            failures.append("a later scan kept uses from an earlier source snapshot")
        try:
            read_tree(root / "compiler", ["../std/deeper.ouro"])
        except GapError as error:
            if str(error) != "import target is missing: ../std/deeper.ouro":
                failures.append("an escaping path reported a different import error")
        else:
            failures.append("the omission scanner read outside its root")
        visits: dict[str, int] = defaultdict(int)

        class TrackedImports(list[str]):
            def __init__(self, path: str, targets: list[str]):
                super().__init__(targets)
                self.path = path

            def __iter__(self):
                visits[self.path] += 1
                return super().__iter__()

        def track_imports(source: str, path: str, parse=quoted_import_targets) -> list[str]:
            return TrackedImports(path, parse(source, path))

        with patch.object(module, "quoted_import_targets", side_effect=track_imports):
            if gaps_for(root, rules, ["std/direct.ouro"]):
                failures.append("a direct import of a stub path was treated as stubbed")
        if visits != {"std/direct.ouro": 2, "std/process.ouro": 1, "std/hidden.ouro": 1, "std/deeper.ouro": 1}:
            failures.append("fully harvested dependencies were traversed twice: " + repr(dict(visits)))

        if gaps_for(root, rules, ["compiler/quoted.ouro"]):
            failures.append("a quoted name was treated as a use")
        hidden = root / "std/hidden.ouro"
        hidden_source = hidden.read_text(encoding="utf-8")
        hidden.write_text(hidden_source.replace("deeper.ouro", "absent.ouro"), encoding="utf-8")
        try:
            gaps_for(root, rules, entries)
        except GapError as error:
            if str(error) != "import target is missing: std/absent.ouro":
                failures.append("a missing dependency behind a stub reported a different error: " + str(error))
        else:
            failures.append("a stub hid its missing transitive dependency")
        finally:
            hidden.write_text(hidden_source, encoding="utf-8")

        covered = root / "compiler/covered.ouro"
        covered.write_text('import "middle.ouro";\n'
                           'def process_spawn : Nat := Z;\n'
                           'def hidden_only : Nat := Z;\n'
                           'def new_deeper : Nat := Z;\n', encoding="utf-8")
        with patch.object(module, "code_words", wraps=code_words) as lexed:
            if gaps_for(root, rules, ["compiler/covered.ouro"]) or lexed.called:
                failures.append("covered stub names must not require a use scan")
        if not stubbed("runtime/platform/windows_fs.ouro", "std/io.ouro", set(), rules):
            failures.append("platform cone was harvested from outside runtime")
        if stubbed("runtime/platform/windows_fs.ouro", "runtime/managed.ouro", set(), rules):
            failures.append("runtime root lost its platform cone")
        if stubbed("compiler/base.ouro", "compiler/root.ouro", set(), rules):
            failures.append("keep-list module was stubbed")
        overlap = {
            "keep": ("compiler/base.ouro",),
            "exact": ("compiler/base.ouro", "compiler/missing.ouro"),
            "analyze": (),
            "impl": (),
        }
        listed = inventory_problems(root, overlap)
        if listed != [
            "CLIPPY_IMPORT_OMISSION kind=duplicate-path list=exact path=compiler/base.ouro also=keep",
            "CLIPPY_IMPORT_OMISSION kind=missing-file list=exact path=compiler/missing.ouro",
        ]:
            failures.append("stub list overlap was not reported exactly: " + repr(listed))
        wrong_contract = 'def cm_import_bound_contracts : Bool :=\n    notb (cm_skip_import_path "std/process.ouro");\n'
        contracts = contract_problems(wrong_contract, rules)
        if contracts != [
            "CLIPPY_IMPORT_OMISSION kind=contract call=cm_skip_import_path path=std/process.ouro stub=True"
        ]:
            failures.append("contract drift was not reported exactly: " + repr(contracts))
    grouped = "match state with | Ready | Queued => enabled || remote_flag | Failed _ => False end"
    binders, uses, matches = binder_and_matches(source_tokens(grouped), {"Ready", "Queued", "Failed"})
    if matches != [(1, ["Ready", "Queued", "Failed"])] or "Queued" in binders or ("remote_flag", 1) not in uses:
        failures.append("grouped patterns or logical OR changed the constructors, binders or references")
    conditional = (
        "if let S previous := previous then\n"
        "  if let Cons first rest := previous then first else previous\n"
        "else previous"
    )
    binders, uses, _ = binder_and_matches(source_tokens(conditional), {"S", "Cons"})
    if binders or uses != [("S", 1), ("previous", 1), ("Cons", 2), ("previous", 3)]:
        failures.append("if let fields escaped the then branch or hid a constructor: " + repr(uses))
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary)
        (root / "std").mkdir()
        (root / "compiler").mkdir()
        (root / "std/remote.ouro").write_text("def only_remote : Nat := Z;\ndef x : Nat := Z;\n", encoding="utf-8")
        (root / "std/other.ouro").write_text("def x : Nat := Z;\n", encoding="utf-8")
        (root / "compiler/forgot.ouro").write_text(
            "def main : Nat := only_remote x;\ndef repeat : Nat := only_remote;\n", encoding="utf-8",
        )
        (root / "compiler/bound.ouro").write_text(
            "def main : Nat :=\n  do let! only_remote := Z;\n     only_remote;\n",
            encoding="utf-8",
        )
        (root / "compiler/quoted.ouro").write_text(
            'def text : String := "only_remote";\n',
            encoding="utf-8",
        )
        (root / "compiler/imported.ouro").write_text(
            'import "../std/remote.ouro";\ndef main : Nat := only_remote;\n',
            encoding="utf-8",
        )
        (root / "compiler/gate.ouro").write_text(
            "inductive Gate : Type :=\n"
            "  | GateOpen : Gate\n"
            "  | GateClosed : Gate\n"
            "  | GateLocked : Gate\n"
            "  | GateBroken : Gate;\n"
            "inductive Bit : Type :=\n"
            "  | BitOn : Bit\n"
            "  | BitOff : Bit;\n"
            "def full (g : Gate) : Nat :=\n"
            "  match g with\n"
            "  | GateOpen => Z\n"
            "  | GateClosed => Z\n"
            "  | GateLocked => Z\n"
            "  | GateBroken => Z\n"
            "  end;\n"
            "def forgot (g : Gate) : Nat :=\n"
            "  match g with\n"
            "  | GateOpen => Z\n"
            "  | GateClosed => Z\n"
            "  | GateLocked => Z\n"
            "  end;\n"
            "def partial (g : Gate) : Nat :=\n"
            "  match g with\n"
            "  | GateOpen => Z\n"
            "  end;\n"
            "def caught (g : Gate) : Nat :=\n"
            "  match g with\n"
            "  | GateOpen => Z\n"
            "  | _ => Z\n"
            "  end;\n"
            "def bit (b : Bit) : Nat :=\n"
            "  match b with\n"
            "  | BitOn => Z\n"
            "  end;\n",
            encoding="utf-8",
        )
        (root / "compiler/labels.ouro").write_text(
            "record Point : Type where\n  x : Nat;\nend;\n"
            "def origin : Point := { x := Z };\n"
            "def run : Nat :=\n  handle perform read Z with\n"
            "  | read n k => k n\n"
            "  | pure x => x\n"
            "  end;\n",
            encoding="utf-8",
        )
        found = omission_scan(
            root,
            [
                "compiler/forgot.ouro",
                "compiler/bound.ouro",
                "compiler/quoted.ouro",
                "compiler/imported.ouro",
                "compiler/gate.ouro",
                "compiler/labels.ouro",
            ],
        )
        expected = [
            "CLIPPY_IMPORT_OMISSION kind=forgotten-import use=compiler/forgot.ouro:1 name=only_remote owner=std/remote.ouro",
            "CLIPPY_IMPORT_OMISSION kind=match-arm use=compiler/gate.ouro:17 inductive=Gate missing=GateBroken",
        ]
        if found != expected:
            failures.append("omissions were not reported exactly: " + repr(found))
    try:
        real_source = UNIT.read_text(encoding="utf-8")
        real_rules = load_rules(real_source)
    except GapError as error:
        failures.append(str(error))
    else:
        real_listed = inventory_problems(ROOT, real_rules) + contract_problems(real_source, real_rules)
        if real_listed:
            failures.append("checked inventories disagree: " + repr(real_listed[:8]))
    if failures:
        print("CLIPPY_IMPORT_GAP_SELFTEST: FAIL", *failures, sep="\n", file=sys.stderr)
        return 1
    print("CLIPPY_IMPORT_GAP_SELFTEST: PASS")
    return 0


def main(argv: list[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    if arguments == ["--self-test"]:
        return self_test()
    if arguments:
        print("CLIPPY_IMPORT_GAP: FAIL unknown arguments", file=sys.stderr)
        return 2
    try:
        found = scan(ROOT)
    except (GapError, OSError, UnicodeError, ValueError) as error:
        print(f"CLIPPY_IMPORT_GAP: FAIL {error}", file=sys.stderr)
        return 1
    if found:
        omissions = [line for line in found if line.startswith("CLIPPY_IMPORT_OMISSION ")]
        for line in omissions[:40]:
            print(line)
        if len(omissions) > 40:
            print(f"CLIPPY_IMPORT_OMISSION ... {len(omissions) - 40} more")
        grouped: dict[str, list[str]] = {}
        for line in found:
            if line.startswith("CLIPPY_IMPORT_OMISSION "):
                continue
            parts = dict(token.split("=", 1) for token in line.split()[1:])
            grouped.setdefault(parts["stub"], []).append(line)
        shown = 0
        for stub, rows in sorted(grouped.items()):
            print(f"CLIPPY_IMPORT_GAP stub={stub} uses={len(rows)}")
            for line in rows[:8]:
                parts = dict(token.split("=", 1) for token in line.split()[1:])
                print(f"  {parts['name']} {parts['use']} root={parts['root']}")
                shown += 1
            if len(rows) > 8:
                print(f"  ... {len(rows) - 8} more")
        print(
            "CLIPPY_IMPORT_GAP: FAIL "
            f"omissions={len(omissions)} stubs={len(grouped)} uses={len(found) - len(omissions)} shown={shown}",
            file=sys.stderr,
        )
        return 1
    print("CLIPPY_IMPORT_GAP: PASS gaps=0")
    return 0


if __name__ == "__main__":
    sys.exit(main())
