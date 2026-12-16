"""Select the entry points affected by edits to an Ouro workspace."""
from __future__ import annotations

import os
import posixpath
import re
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath

from repo_support import decode_source_text, hash_json, read_json_object_or_none, sha256_bytes, write_json_atomic_compact
from selfhost_module_cache import FileDigest, ModulePlan, quoted_import_targets, reverse_dependency_closure
from structural_quality_legacy import IDENT, lex


@dataclass
class ChangePlan:
    roots: list[str]
    reused_files: int
    declaration_changes: dict[str, dict[str, str]]
    issues: list[str]


def declaration_fingerprints(source: str) -> dict[str, tuple[str, str]]:
    tokens, _ = lex(source, "ouro", collect_comments=False)
    words = [token.value for token in tokens]
    kinds = {"def", "axiom", "inductive", "record", "effect", "representation", "extern", "intrinsic"}
    boundaries = kinds | {"import", "#"}
    starts = []
    for index, word in enumerate(words):
        if word not in boundaries:
            continue
        start = index
        while start and words[start - 1] in {"private", "static"}:
            start -= 1
        if start and words[start - 1] == ".":
            continue
        kind, name = word, None
        if word in kinds and index + 1 < len(words) and IDENT.fullmatch(words[index + 1]):
            name = words[index + 1]
            if word == "representation":
                name = f"representation {name}"
        elif word == "#":
            directive = words[index + 1] if index + 1 < len(words) else ""
            if (start and words[start - 1] != ";") or directive not in {"macro", "derive", "reflect", "assert"}:
                continue
            kind = "#" + directive
            if kind != "#assert" and index + 2 < len(words) and IDENT.fullmatch(words[index + 2]):
                name = f"{kind} {words[index + 2]}"
        starts.append((start, kind, name))
    result = {}
    for row, (start, kind, name) in enumerate(starts):
        if name is None:
            continue
        end = starts[row + 1][0] if row + 1 < len(starts) else len(words)
        if words[end - 1] == ";":
            end -= 1
        split = end
        # Constructors, record fields and effect operations contribute to the type signature.
        if kind in {"def", "extern", "intrinsic", "representation", "#macro"}:
            depth = 0
            for index in range(start, end):
                word = words[index]
                if word == ":=" and depth == 0:
                    split = index
                    break
                depth += (word in {"(", "[", "{"}) - (word in {")", "]", "}"})
        key = f"{name}@{tokens[start].line}.{tokens[start].start}" if name in result else name
        result[key] = hash_json(words[start:split]), hash_json(words[split + 1:end])
    return result


def _relative(parent: str, spelling: str) -> str:
    name = spelling.replace("\\", "/")
    path = posixpath.normpath(posixpath.join(parent, name))
    if not name or "\x00" in path or PureWindowsPath(name).drive or path.startswith(("/", "../")) or path in {".", ".."}:
        raise ValueError(f"{parent or '.'}: expected a workspace-relative path, got {spelling!r}")
    return path


def _local_file(root: Path, name: str) -> Path:
    file = root / name
    target = file.resolve()
    if not target.is_relative_to(root):
        raise ValueError(f"{name}: link escapes workspace")
    if file.parent != target.parent:
        parents = [parent.resolve() for parent in file.parents if parent.is_relative_to(root)]
        if len(set(parents)) < len(parents):
            raise ValueError(f"{name}: recursive directory link")
    return target


def _changes(before: dict, after: dict) -> dict[str, str]:
    differences = {}
    for name in sorted(before.keys() | after.keys()):
        if name not in before:
            differences[name] = "added"
        elif name not in after:
            differences[name] = "removed"
        elif before[name][0] != after[name][0]:
            differences[name] = "signature"
        elif before[name][1] != after[name][1]:
            differences[name] = "body"
    return differences


def _saved(cache_file: Path | None, root: Path) -> dict:
    try:
        record = read_json_object_or_none(cache_file) if cache_file else None
        if not record or record.get("root") != str(root):
            return {}
        rows = record.get("files")
        if not isinstance(rows, dict) or record.get("sha256") != hash_json(rows):
            return {}
    except RecursionError:
        return {}
    return rows


def _fingerprints(row: object) -> dict | None:
    if not isinstance(row, dict) or row.keys() != {"declarations", "source_sha256"} or not _digest(row["source_sha256"]):
        return None
    values = row["declarations"]
    if not isinstance(values, dict) or not all(
        name.isprintable() and isinstance(pair, list) and len(pair) == 2 and all(_digest(value) for value in pair)
        for name, pair in values.items()
    ):
        return None
    return values


def _digest(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value) is not None


def _update_index(previous: dict | None, text: str, digest: str, changed: bool) -> tuple[dict | None, bool, dict]:
    prior = _fingerprints(previous)
    if prior is None and not changed:
        return None, False, {}
    if prior is not None and previous["source_sha256"] == digest:
        return previous, True, {}
    current = {key: list(value) for key, value in declaration_fingerprints(text).items()}
    delta = _changes(prior, current) if changed and prior is not None else {}
    return {"source_sha256": digest, "declarations": current}, False, delta


def plan_changes(root: Path, changed: list[str], sources: list[str], cache_dir: Path | None, *,
                 include_changed: bool = True) -> ChangePlan:
    root = root.resolve(strict=True)
    seeds = {_relative("", name) for name in changed}
    listed = {_relative("", name) for name in sources}
    entries = listed | {name for name in seeds if include_changed and name.endswith(".ouro")}
    cache_file = cache_dir / "declaration-fingerprints-v1.json" if cache_dir is not None else None
    saved = _saved(cache_file, root)
    updated = {}
    differences = {}
    errors = {}
    modules = {}
    visited = set()
    absent = set()
    pending = sorted(entries, reverse=True)
    reused = 0
    while pending:
        name = pending.pop()
        if name in visited:
            continue
        visited.add(name)
        try:
            file = _local_file(root, name)
            data = file.read_bytes()
        except FileNotFoundError as exc:
            absent.add(name)
            if name in listed and name not in seeds:
                errors[name] = str(exc)
            continue
        except OSError as exc:
            errors[name] = str(exc)
            continue
        digest = sha256_bytes(data)
        imports = ()
        try:
            text = decode_source_text(data)
            # Import edges come from the live source. Cached hashes only explain declaration changes.
            imports = tuple(quoted_import_targets(text, name, resolve=lambda owner, target: _relative(posixpath.dirname(owner), target)))
            if cache_file:
                row, hit, delta = _update_index(saved.get(name), text, digest, name in seeds)
                if row is not None:
                    updated[name] = row
                reused += hit
                if delta:
                    differences[name] = delta
        except ValueError as exc:
            errors[name] = str(exc)
        physical = file.relative_to(root).as_posix()
        edges = imports if physical == name else (*imports, physical)
        modules[name] = ModulePlan(name, FileDigest(name, digest, len(data)), edges, (), digest)
        pending.extend(imports)
    for name in sorted(seeds & absent):
        if removed := _fingerprints(saved.get(name)):
            differences[name] = _changes(removed, {})
    if cache_file and saved != updated:
        write_json_atomic_compact(cache_file, {"root": str(root), "files": updated, "sha256": hash_json(updated)})
    normalized = {os.path.normcase(name) for name in seeds | errors.keys()}
    invalidated = {name for name in visited | seeds if os.path.normcase(name) in normalized}
    affected = reverse_dependency_closure(sorted(invalidated), sorted(modules), modules)
    issues = [f"{name}: {errors[name]}" for name in sorted(errors)]
    roots = [name for name in affected if name in entries or (include_changed and name in errors)]
    return ChangePlan(roots, reused, differences, issues)


def affected_roots(root: Path, changed: list[str], sources: list[str], cache_dir: Path | None, *,
                   include_changed: bool = True) -> list[str]:
    plan = plan_changes(root, changed, sources, cache_dir, include_changed=include_changed)
    if plan.issues:
        raise ValueError("\n".join(plan.issues))
    return plan.roots
