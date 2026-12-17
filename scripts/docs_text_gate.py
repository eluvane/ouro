#!/usr/bin/env python3
"""Check repository Markdown that can be validated without building Ouro."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Iterable
from urllib.parse import unquote, urlsplit


ROOT = Path(__file__).resolve().parents[1]
POLICY = "tools/repo_gate/policy.ouro"
PATH_COMPONENT = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*")
OBJECT_ID = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")
DIFF_ENTRY = re.compile(rb":100644 100644 ([0-9a-f]+) ([0-9a-f]+) M")
RETAINED_DOCS = {"docs/ci.md", "docs/releasing.md"}
RELEASE_NAMES = {"changelog.md", "release.md", "release_history.md", "releasing.md"}
FENCE = re.compile(r"(`{3,})([^`]*)|(~{3,})(.*)")
CONTAINER_PREFIX = re.compile(r" {0,3}(?:>[ \t]?|(?:[-+*]|[0-9]{1,9}[.)])[ \t])")
CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
INLINE_CODE = re.compile(r"(?<!`)(`+)(?!`).*?(?<!`)\1(?!`)")
HTML = re.compile(r"<(?:[!/?]|[A-Za-z])")
HTML_BLOCK = re.compile(r" {0,3}<(p|picture)(?:[ \t][^<>]*)?>[ \t]*")
HTML_BADGE_LINE = re.compile(r"\s*</?(?:p|picture|source|img)(?:[ \t][^<>]*)?>[ \t]*")
REFERENCE = re.compile(r"^ {0,3}\[([^\]]+)\]:\s*(.*)")
DESTINATION = re.compile(r"""\s*(?:<([^<>\s]+)>|([^\s<>()]+))(?:\s+(?:"[^"]*"|'[^']*'|\([^()]*\)))?\s*""")
PATH_PREFIXES = (
    "std/", "samples/", "tests/", "compiler/", "runtime/", "tools/", "scripts/",
    "docs/", "editors/", "quality/", ".github/", "site/",
)
PATH_SUFFIXES = (
    ".ouro", ".py", ".sh", ".md", ".json", ".seal", ".lock", ".toml", ".opam",
    ".c", ".h", ".yml", ".yaml", ".txt", ".tsv",
)
PATH_PUNCTUATION = str.maketrans("", "", ")],;:`<>")


def _text_path(path: str) -> bool:
    parts = path.split("/")
    lower = path.lower()
    return (
        path.endswith(".md")
        and (len(parts) == 1 or parts[0] == "docs")
        and all(PATH_COMPONENT.fullmatch(part) for part in parts)
        and lower not in RETAINED_DOCS
        and parts[-1].lower() not in RELEASE_NAMES
        and not lower.startswith("docs/api/")
    )


def _destination(raw: str) -> str:
    match = DESTINATION.fullmatch(raw)
    if not match:
        raise ValueError(f"unrecognized Markdown link destination: {raw}")
    return match[1] or match[2]


def _relative_target(target: str) -> str:
    if "\\" in target or CONTROL.search(target):
        raise ValueError(f"unrecognized Markdown link destination: {target}")
    parsed = urlsplit(target)
    if parsed.scheme in {"http", "https"} and parsed.netloc:
        return ""
    if parsed.scheme == "mailto" and parsed.path:
        return ""
    if parsed.scheme or parsed.netloc:
        raise ValueError(f"unrecognized Markdown link scheme: {target}")
    path = unquote(parsed.path, errors="strict")
    if "\\" in path or ":" in path or CONTROL.search(path):
        raise ValueError(f"unrecognized Markdown link path: {target}")
    return path


def _inline_targets(line: str) -> Iterable[str]:
    remaining = line
    while "](" in remaining:
        _, _, remaining = remaining.partition("](")
        raw, close, remaining = remaining.partition(")")
        if not close:
            raise ValueError("unclosed inline Markdown link")
        yield _destination(raw)


def _indented_code(line: str) -> bool:
    content = line.expandtabs(4)
    while prefix := CONTAINER_PREFIX.match(content):
        content = content[prefix.end():]
    return content.startswith("    ") and bool(content.strip())


def _protected_markdown(markdown: str, root_document: bool) -> tuple[tuple[str, ...], ...] | None:
    normalized = markdown.replace("\r\n", "\n")
    if CONTROL.search(normalized) or "\r" in normalized:
        return None
    blocks = []
    fence = None
    html_close = None
    for line in normalized.split("\n"):
        if fence is not None:
            blocks[-1].append(line)
            if re.fullmatch(rf" {{0,3}}{fence[0]}{{{len(fence)},}}[ \t]*", line):
                fence = None
        elif html_close is not None:
            if html_close == "" and not line.strip():
                html_close = None
            elif html_close and HTML_BADGE_LINE.fullmatch(line):
                blocks[-1].append(line)
                if line.strip() == html_close:
                    html_close = ""
            else:
                return None
        elif match := FENCE.fullmatch(line):
            fence = match[1] or match[3]
            blocks.append(["fence", line])
        elif "```" in line or "~~~" in line or _indented_code(line):
            return None
        else:
            prose = INLINE_CODE.sub("", line)
            comment = re.fullmatch(r"\s*<!--[^<>]*-->\s*", prose)
            if comment:
                blocks.append(["comment", line])
            elif badge := HTML_BLOCK.fullmatch(prose):
                blocks.append(["html", line])
                html_close = f"</{badge[1]}>"
            elif HTML.search(prose):
                return None
            elif root_document and not line.isascii():
                blocks.append(["unicode", line])
            try:
                for target in _inline_targets(prose):
                    _relative_target(target)
                if match := REFERENCE.match(prose):
                    if not match[1].startswith("^"):
                        _relative_target(_destination(match[2]))
            except ValueError:
                return None
    if fence is not None or html_close:
        return None
    return tuple(tuple(block) for block in blocks)


def text_only_change(path: str, before: str | None, after: str | None) -> bool:
    """Compare two known Markdown blobs for a path handled by the text gate."""
    if not _text_path(path) or before is None or after is None:
        return False
    root_document = "/" not in path
    protected = _protected_markdown(before, root_document)
    return protected is not None and protected == _protected_markdown(after, root_document)


def _git(root: Path, *args: str) -> bytes:
    return subprocess.run(
        ["git", "--no-replace-objects", "-C", str(root), *args], check=True, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, timeout=15,
    ).stdout


def text_only_git_changes(root: Path, base: str, tested: str, paths: Iterable[str]) -> bool:
    """Allow modified regular Markdown files when the complete Git diff proves the route."""
    expected = set(paths)
    if (
        not expected or not all(_text_path(path) for path in expected)
        or not OBJECT_ID.fullmatch(base) or not OBJECT_ID.fullmatch(tested)
    ):
        return False
    try:
        entries = _git(root, "diff-tree", "-r", "--raw", "--no-abbrev", "--no-renames", "-z", base, tested, "--")
        fields = entries.removesuffix(b"\x00").split(b"\x00")
        if len(fields) != 2 * len(expected):
            return False
        for header, raw_path in zip(fields[::2], fields[1::2], strict=True):
            path = raw_path.decode("utf-8")
            changes = DIFF_ENTRY.fullmatch(header)
            if path not in expected or not changes:
                return False
            expected.remove(path)
            before = _git(root, "cat-file", "blob", changes[1].decode("ascii")).decode("utf-8")
            after = _git(root, "cat-file", "blob", changes[2].decode("ascii")).decode("utf-8")
            if not text_only_change(path, before, after):
                return False
    except (OSError, UnicodeError, subprocess.SubprocessError):
        return False
    return not expected


def _policy_value(text: str, name: str) -> str:
    match = re.search(rf"^def {name} : [^\n]+?\s*:=\s*\[(.*?)\]\s*;", text, re.M | re.S)
    if not match:
        raise ValueError(f"{POLICY}: missing {name}")
    return match[1]


def _policy_strings(text: str, name: str) -> list[str]:
    values = json.loads(f"[{_policy_value(text, name)}]")
    if not values or not all(isinstance(value, str) for value in values):
        raise ValueError(f"{POLICY}: expected string list for {name}")
    return values


def _required_phrases(text: str) -> Iterable[tuple[str, list[str]]]:
    name = "project_required_phrase_rows"
    rows = _policy_value(text, name)
    row_pattern = re.compile(r'MkPair\s+String\s+\(List String\)\s+"([^"]+)"\s+\(\[(.*?)\]\s*:\s*List String\)', re.S)
    if not rows.strip() or row_pattern.sub("", rows).strip(" \t\r\n,"):
        raise ValueError(f"{POLICY}: expected phrase rows for {name}")
    for match in row_pattern.finditer(rows):
        phrases = json.loads(f"[{match[2]}]")
        if not phrases or not all(isinstance(phrase, str) for phrase in phrases):
            raise ValueError(f"{POLICY}: expected phrase list for {match[1]}")
        yield match[1], phrases


def _repository_link(root: Path, source: str, target: str) -> Path:
    path = _relative_target(target)
    if not path:
        return root
    candidate = (root / Path(source).parent / path).resolve()
    if not candidate.is_relative_to(root):
        raise ValueError(f"relative Markdown link escapes repository: {target}")
    return candidate


def _link_issues(root: Path, source: str, lines: list[str]) -> Iterable[str]:
    for number, line in enumerate(lines, start=1):
        prose = INLINE_CODE.sub("", line)
        prefix = f"{source}:{number}"
        try:
            for target in _inline_targets(prose):
                if not _repository_link(root, source, target).exists():
                    yield f"{prefix}: broken Markdown link: {target}"
            if (reference := REFERENCE.match(prose)) and not reference[1].startswith("^"):
                target = _destination(reference[2])
                if not _repository_link(root, source, target).exists():
                    yield f"{prefix}: broken Markdown link: {target}"
        except ValueError as exc:
            yield f"{prefix}: {exc}"

        for raw in line.split():
            path = raw.translate(PATH_PUNCTUATION)
            if (
                path.startswith(PATH_PREFIXES) and path.endswith(PATH_SUFFIXES)
                and path.rsplit("/", 1)[-1] not in PATH_SUFFIXES
                and "*" not in path and "?" not in path and not (root / path).exists()
            ):
                yield f"{prefix}: documented path does not exist: {path}"


def _markdown_paths(root: Path) -> Iterable[str]:
    paths = _git(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", "*.md")
    return (
        path for path in sorted(set(paths.decode("utf-8").split("\x00")))
        if path and not path.startswith(("docs/api/", "_build/", "_cache/", "_opam/", "_tools/"))
        and "/node_modules/" not in path
    )


def documentation_issues(root: Path) -> Iterable[str]:
    root = root.resolve()
    policy = (root / POLICY).read_text(encoding="utf-8")
    required = _policy_strings(policy, "docs_required_files") + _policy_strings(policy, "project_required_files")
    for path in dict.fromkeys(required):
        if not (root / path).is_file():
            yield f"{path}: required repository file is missing"
    for path in _policy_strings(policy, "retired_project_paths"):
        if (root / path).exists():
            yield f"{path}: retired repository path still exists"

    documents = {path: (root / path).read_text(encoding="utf-8") for path in _markdown_paths(root)}
    for path, body in documents.items():
        yield from _link_issues(root, path, body.splitlines())
    index = documents.get("docs/README.md", "")
    for target in _policy_strings(policy, "docs_index_targets"):
        if f"]({target})" not in index:
            yield f"docs/README.md: missing canonical index link: {target}"

    patterns = _policy_strings(policy, "public_patterns")
    for path, body in documents.items():
        if path in {"README.md", "CONTRIBUTING.md", "SECURITY.md"} or (
            path.startswith("docs/") and path.count("/") == 1
        ):
            for pattern in patterns:
                if pattern in body.lower():
                    yield f"{path}: public documentation contains internal wording: {pattern}"
    for path, phrases in _required_phrases(policy):
        for phrase in phrases:
            if phrase not in documents.get(path, ""):
                yield f"{path}: missing public contract phrase: {phrase}"
    syntax = documents.get("docs/syntax.md", "").lower()
    for token in _policy_strings(policy, "syntax_tokens"):
        if token.lower() not in syntax:
            yield f"docs/syntax.md: syntax documentation missing active form: {token}"

    readme = documents.get("README.md", "")
    lines = readme.splitlines()
    if len(lines) > 180:
        yield "README.md: root README is too long for a landing page"
    if sum(line.startswith("#") for line in lines) > 14:
        yield "README.md: root README has too many headings"
    marker = re.search(r"readme-example:\s*(.*?)\s*-->", readme)
    example = re.search(r"```ouro\n(.*?)\n```", readme, re.S)
    if not marker or not example:
        yield "README.md: synchronized Ouro example marker or block is missing"
    else:
        source = _repository_link(root, "README.md", marker[1])
        if not source.is_file() or source.read_text(encoding="utf-8").strip() != example[1].strip():
            yield f"README.md: Ouro example differs from {marker[1]}"


def main() -> int:
    try:
        issues = list(documentation_issues(ROOT))
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print(f"docs-text: {exc}", file=sys.stderr)
        return 1
    if issues:
        print("\n".join(issues), file=sys.stderr)
        return 1
    print("docs-text: repository Markdown checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
