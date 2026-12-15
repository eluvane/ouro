"""Compare Git-visible scripts with the lists used by the native host inventory."""
from __future__ import annotations

from collections import Counter
from pathlib import Path

from structural_quality_legacy import lex

ENTRY = "tools/ci_gate/host_inventory.ouro"
ROW_ARITY = {
    "host_script": 4,
    "thin_host_script": 4,
    "host_partial_script": 5,
    "thin_script": 5,
    "removed_dead_script": 4,
    "removed_replaced_script": 5,
}


def _quoted(atom):
    if not isinstance(atom, str) or not atom.startswith('"') or not atom.endswith('"') or "\\" in atom:
        raise ValueError("expected a literal inventory path")
    return atom[1:-1]


def _split(items, separator):
    start = 0
    for index, item in enumerate(items):
        if item == separator:
            yield items[start:index]
            start = index + 1
    if start < len(items):
        yield items[start:]


def _statements(path):
    try:
        source = path.read_text(encoding="utf-8")
    except OSError as error:
        raise ValueError(f"{path.name}: cannot read inventory module ({type(error).__name__})") from error
    tokens, _ = lex(source, "ouro", collect_comments=False)
    stack = [[]]
    closes = {")": "(", "]": "["}
    for token in tokens:
        value = token.value
        if value in ("(", "["):
            stack.append([value])
        elif value in closes:
            if len(stack) == 1 or stack[-1][0] != closes[value]:
                raise ValueError(f"{path.name}:{token.line}: unexpected {value}")
            group = tuple(stack.pop())
            stack[-1].append(group)
        else:
            stack[-1].append(value)
    if len(stack) != 1 or (stack[0] and stack[0][-1] != ";"):
        raise ValueError(f"{path.name}: incomplete inventory declaration")
    return _split(stack[0], ";")


def _definitions(root):
    definitions = {}
    pending = [root / ENTRY]
    seen = set()
    while pending:
        path = pending.pop()
        if path in seen:
            continue
        seen.add(path)
        for statement in _statements(path):
            if not statement:
                continue
            if statement[0] == "import":
                for target in _split(statement[1:], ","):
                    if len(target) != 1:
                        raise ValueError(f"{path.name}: unsupported inventory import")
                    name = _quoted(target[0])
                    if Path(name).name != name or not name.startswith("host_inventory") or not name.endswith(".ouro"):
                        raise ValueError(f"{path.name}: unsupported inventory import {name}")
                    if name != "host_inventory_model.ouro":
                        pending.append(path.with_name(name))
            elif statement[0] == "def" and ":=" in statement:
                name = statement[1]
                if name in definitions:
                    raise ValueError(f"{path.name}: duplicate definition {name}")
                definitions[name] = statement[statement.index(":=") + 1:]
            else:
                raise ValueError(f"{path.name}: unsupported inventory declaration")
    return definitions


def _row(args, relative=None):
    constructor, *fields = args
    if constructor == "MkHostPath" and len(fields) == 8:
        kind = _quoted(fields.pop(0))
        if kind not in {"host-bound", "thin-wrapper", "migrate", "remove"}:
            raise ValueError(f"unknown host inventory status {kind}")
        removed = kind == "remove"
    elif len(fields) == ROW_ARITY.get(constructor):
        removed = constructor.startswith("removed_")
    else:
        raise ValueError(f"unsupported inventory row {constructor}")
    path = fields[0]
    match path:
        case ("(", "str_concat", prefix, "relative") if relative is not None:
            return _quoted(prefix) + relative, removed
    return _quoted(path), removed


def _mapped_row(function, relative, definitions):
    if isinstance(function, tuple) and function[:4] == ("(", "fun", ("(", "relative", ":", "String"), "=>"):
        return _row(function[4:], relative)
    if function == "host_smith_path":
        body = definitions.get(function, [])
        while body[:3] == ["match", "str_eq", "relative"] and body[4:8] == ["with", "|", "True", "=>"]:
            boundary = body.index("|", 8)
            if body[boundary:boundary + 3] != ["|", "False", "=>"] or body[-1] != "end":
                raise ValueError("unsupported branch in host_smith_path")
            if _quoted(body[3]) == relative:
                return _row(body[8:boundary], relative)
            body = body[boundary + 3:-1]
        if body:
            return _row(body, relative)
    raise ValueError("unsupported inventory map function")


def _rows(args, definitions, visiting):
    match args:
        case ["append", "HostPath", left, right]:
            yield from _rows([left], definitions, visiting)
            yield from _rows([right], definitions, visiting)
        case ["Cons", "HostPath", ("(", *head), tail]:
            yield _row(head)
            yield from _rows([tail], definitions, visiting)
        case ["Nil", "HostPath"]:
            return
        case ["map", "String", "HostPath", function, ("(", ("[", *values), ":", "List", "String")]:
            for entry in _split(values, ","):
                if len(entry) != 1:
                    raise ValueError("expected a string in an inventory map")
                yield _mapped_row(function, _quoted(entry[0]), definitions)
        case [("[", *items)]:
            for row in _split(items, ","):
                if not row:
                    raise ValueError("empty inventory row")
                yield _row(row)
        case [("(", *expression)]:
            yield from _rows(expression, definitions, visiting)
        case [str(name)] if name in definitions and name not in visiting:
            yield from _rows(definitions[name], definitions, (*visiting, name))
        case _:
            raise ValueError(f"unsupported expression in {visiting[-1] if visiting else 'host_bound_paths'}")


def inventory_issues(root: Path, paths: list[str]) -> list[str]:
    try:
        rows = list(_rows(["host_bound_paths"], _definitions(root), ()))
    except (ValueError, RecursionError) as error:
        return [f"{ENTRY}: incomplete host script inventory check: {error}"]
    visible = {p for p in paths if p.endswith((".py", ".sh"))}
    counts = Counter(p for p, _ in rows if p.endswith((".py", ".sh")))
    retired = {p for p, removed in rows if removed and p in counts}
    findings = [(p, "missing from host script inventory") for p in visible - counts.keys()]
    findings.extend((p, "host script inventory entry has no file") for p in counts.keys() - visible - retired)
    findings.extend((p, "retired host script exists") for p in visible & retired)
    findings.extend((p, "duplicate host script inventory entry") for p, count in counts.items() if count > 1)
    return [f"{path}: {message}" for path, message in sorted(findings)]


def native_law_issues(paths: list[str]) -> list[str]:
    observer = "scripts/frontend_native_process.py"
    if observer not in paths and not any(p.startswith("tests/") for p in paths):
        return []
    from frontend_native_process import CLI_ENTRIES, cli_law_names, source_law_config, source_law_names

    issues = []
    if observer in paths or CLI_ENTRIES[2] in paths:
        try:
            cli_law_names()
        except (OSError, ValueError) as exc:
            issues.append(f"{CLI_ENTRIES[2]}: {exc} ({observer})")
    for section in ("toolchain", "release-stage"):
        laws, _ = source_law_config(section)
        if observer in paths or any(entry in paths for entry, _, _ in laws):
            try:
                source_law_names(section)
            except (OSError, ValueError) as exc:
                issues.append(f"{observer}: {section}: {exc}")
    return issues
