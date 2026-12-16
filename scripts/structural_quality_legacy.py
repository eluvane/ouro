#!/usr/bin/env python3
"""Python structural-quality owner with a frozen lex/extraction oracle.

The lex/extraction routines retain the pre-migration implementation compared by
scripts/structural_lex_parity.py. Dependency discovery shares the host collector.
The public entry scripts/structural_quality.py is a thin launcher plus
compatibility re-exports; scripts/structural_quality_suite.py exercises this
reference through those re-exports without modification.

Cross-file structural pass for the existing strict quality firewall.

Python bodies use the standard AST. Other languages use lossless lexical
regions, binding/operation fingerprints and a repository reference index; this
is deliberately not a second compiler. Exact evidence keeps globals, operators,
types and literals. Semantic candidates never assert program equivalence.
"""
from __future__ import annotations

import ast
import collections
import hashlib
import json
import posixpath
import re
import subprocess
import sys
import tokenize
import io
from dataclasses import dataclass, field
from itertools import pairwise
from pathlib import Path

from repo_support import write_json_atomic
from selfhost_module_cache import quoted_import_targets

KIND = "ouro.structural-quality.v1"
SOURCE_SUFFIXES = {".ouro", ".py", ".sh", ".c", ".h", ".ml", ".mli"}
CATEGORIES = {"independent-oracle", "trust-boundary", "bootstrap-seed",
              "public-compatibility", "platform-adapter", "generated-artifact",
              "performance-specialization"}
MARKER = "ouro-structural:"
IDENT = re.compile(r"[A-Za-z_][A-Za-z_0-9']*\Z")
WORD = re.compile(r"[A-Za-z_][A-Za-z_0-9']*")
OPERATORS = (":=", "=>", "->", "<-", "|>", "&&", "||", "==", "!=", "<=", ">=",
             "::", "++", "--", "<<", ">>", "+=", "-=", "...", "${", "$(")
_OPERATORS_BY_FIRST: dict[str, list[str]] = {}
for _operator in OPERATORS:
    _OPERATORS_BY_FIRST.setdefault(_operator[0], []).append(_operator)
CONTROL = {"match", "with", "end", "fix", "if", "then", "else", "elif", "fi",
           "case", "esac", "for", "while", "try", "except", "return", "raise",
           "switch", "do", "done", "break", "continue", "catch", "finally"}
RESERVED = CONTROL | {"let", "in", "fun", "rec", "def", "inductive", "record",
                      "axiom", "import", "as", "Type", "type", "and", "of",
                      "static", "const", "unsigned", "signed", "struct", "void"}
PURPOSES = {
    "path": ({"path", "canon", "canonical", "normalize", "confinement", "realpath"},
             {"path", "resolve", "realpath", "relative", "is_absolute", "normpath", "prim_fs_realpath", "path_normalize"}),
    "walk": ({"walk", "files", "sources", "collect", "traverse"},
             {"rglob", "glob", "listdir", "walk", "iterdir", "prim_fs_list_dir", "fs_list_dir", "readdir"}),
    "parser": ({"parse", "parser", "manifest", "seal", "semver", "grammar", "decode"},
               {"split", "loads", "parse", "lex_all", "token_tag", "parse_import_line", "str_split_lines", "str_trim"}),
    "graph": ({"dfs", "bfs", "cycle", "topological", "reachability", "reachable", "closure", "traversal", "collect"},
              {"seen", "visited", "pending", "edges", "stack", "queue", "work", "append", "add", "mem"}),
    "process": ({"run", "exec", "process", "spawn", "command", "timeout", "returncode"},
                {"run", "Popen", "returncode", "stdout", "stderr", "wait", "prim_proc_exec", "proc_exec"}),
    "config": ({"config", "option", "options", "env", "setting", "defaults", "knob"},
               {"environ", "getenv", "prim_env_get", "get", "add_argument", "default", "lookup", "config_get"}),
    "report": ({"report", "json", "sarif", "diagnostic", "envelope", "status"},
               {"dumps", "write_text", "write_json_atomic", "kind", "pass", "findings", "json_object", "json_string", "str_json_quote"}),
}
SPECIAL_RULES = {"path": "STRUCT_DUPLICATE_PATH_POLICY", "walk": "STRUCT_DUPLICATE_FS_WALK",
                 "parser": "STRUCT_DUPLICATE_PARSER", "graph": "STRUCT_DUPLICATE_GRAPH_ALGORITHM",
                 "process": "STRUCT_DUPLICATE_PROCESS_POLICY", "config": "STRUCT_DUPLICATE_CONFIG",
                 "report": "STRUCT_DUPLICATE_REPORT_MODEL"}
PYTHON_WORK_RULES = {
    "STRUCT_PY_LOOP_INVARIANT_SCAN": "recomputation",
    "STRUCT_PY_PREFIX_RESCAN": "traversal",
    "STRUCT_PY_LOOP_CONTAINER_BUILD": "indexing",
    "STRUCT_PY_LITERAL_CONCAT": "memory",
}
RULES = {
    "STRUCT_DUPLICATE_IMPLEMENTATION": "clone",
    "STRUCT_PARALLEL_SEMANTICS": "semantics",
    "STRUCT_PASS_THROUGH_WRAPPER": "wrapper",
    "STRUCT_WRAPPER_CHAIN": "wrapper",
    "STRUCT_REDUNDANT_ALIAS": "compatibility",
    "STRUCT_UNUSED_DEF": "dead-code", "STRUCT_UNUSED_TYPE": "dead-code",
    "STRUCT_UNUSED_MODULE": "dead-code", "STRUCT_UNUSED_SCRIPT": "dead-code",
    "STRUCT_UNUSED_MODE": "dead-code", "STRUCT_UNUSED_CONFIG": "dead-code",
    "STRUCT_UNREACHABLE_BRANCH": "dead-code",
    "STRUCT_LEGACY_FALLBACK": "fallback", "STRUCT_SILENT_FALLBACK": "fallback",
    "STRUCT_PARALLEL_BACKEND_FALLBACK": "fallback",
    "STRUCT_COMPAT_RESIDUE": "compatibility",
    "STRUCT_CONFIG_ALIAS_CHAIN": "configuration",
    "STRUCT_PARSER_DRIFT": "semantics",
    "STRUCT_DUPLICATE_DIAGNOSTIC_FORMAT": "semantics",
    "STRUCT_STDLIB_OVERLAP": "stdlib", "STRUCT_STDLIB_ALIAS": "stdlib",
    "STRUCT_UNUSED_RUNTIME_PRIMITIVE": "runtime",
    "STRUCT_REDUNDANT_RUNTIME_PRIMITIVE": "runtime", "STRUCT_POLICY_IN_RUNTIME": "runtime",
    "STRUCT_HOST_POLICY_DUPLICATION": "host", "STRUCT_SCRIPT_WRAPPER_CHAIN": "host",
    "STRUCT_SCRIPT_DUPLICATE_HELPER": "host",
    "STRUCT_CROSS_LANGUAGE_DUPLICATION": "semantics",
    "STRUCT_INVALID_CLASSIFICATION": "coverage", "STRUCT_SCAN_INCOMPLETE": "coverage",
    **{rule: purpose for purpose, rule in SPECIAL_RULES.items()},
    **PYTHON_WORK_RULES,
}


@dataclass(frozen=True)
class Token:
    value: str
    start: int
    end: int
    line: int


@dataclass
class Symbol:
    path: str
    name: str
    line: int
    end: int
    language: str
    kind: str
    tokens: list[str]
    normalized: tuple
    refs: set[str]
    calls: tuple[str, ...]
    public: bool = False
    wrapper: str = ""
    controls: tuple[str, ...] = ()
    tree: ast.AST | None = None
    classifications: list[dict] = field(default_factory=list)
    bindings: tuple[str, ...] = ()
    token_lines: tuple[int, ...] = ()
    module_private: bool = False

    @property
    def key(self):
        return f"{self.path}#{self.name}"


def digest(value):
    return hashlib.sha256(json.dumps(value, separators=(",", ":"), ensure_ascii=True).encode()).hexdigest()


def lex(source, language, *, only_lexeme: str | None = None, collect_comments: bool = True):
    """Retain every non-trivia byte, including preprocessor/shell syntax.

    No identifier/literal is inferred from comments. OCaml comments nest; shell
    here-documents are data regions. Unsupported/unclosed regions are errors.
    Filtering tokens or omitting comments still scans and validates the source.
    """
    result, comments, i, line, heredocs = [], [], 0, 1, []
    lexeme_width = len(only_lexeme) if only_lexeme is not None else 0
    line_opener = {"ouro": "--", "sh": "#", "c": "//", "h": "//"}.get(language)
    block = {"ml": ("(*", "*)"), "mli": ("(*", "*)"), "c": ("/*", "*/"), "h": ("/*", "*/")}.get(language)
    while i < len(source):
        start, first_line = i, line
        char = source[i]
        if char.isspace():
            line += char == "\n"
            i += 1
            if char == "\n" and heredocs:
                for delimiter, tabs in heredocs:
                    begin, begin_line = i, line
                    while i < len(source):
                        end = source.find("\n", i)
                        end = len(source) if end < 0 else end
                        current = source[i:end].lstrip("\t") if tabs else source[i:end]
                        i = min(len(source), end + 1)
                        line += end < len(source)
                        if current == delimiter:
                            break
                    else:
                        raise ValueError(f"unclosed here-document at line {begin_line}")
                    value = '"' + source[begin:i] + '"'
                    if only_lexeme is None or value == only_lexeme:
                        result.append(Token(value, begin, i, begin_line))
                heredocs = []
            continue
        if language == "sh" and char == "<" and source.startswith("<<", i) and not source.startswith("<<<", i):
            match = re.match(r"<<(-?)\s*(['\"]?)([A-Za-z_][A-Za-z_0-9]*)\2", source[i:])
            if match:
                heredocs.append((match[3], bool(match[1])))
                value = match[0]
                i += len(value)
                if only_lexeme is None or value == only_lexeme:
                    result.append(Token(value, start, i, first_line))
                continue
        if line_opener is not None and char == line_opener[0] and source.startswith(line_opener, i):
            i = source.find("\n", i)
            if i < 0:
                i = len(source)
            if collect_comments:
                comments.append((first_line, source[start:i]))
            continue
        if block is not None and char == block[0][0] and source.startswith(block[0], i):
            depth, i = 1, i + 2
            while i < len(source) and depth:
                if block[0] == "(*" and source.startswith(block[0], i):
                    depth, i = depth + 1, i + 2
                elif source.startswith(block[1], i):
                    depth, i = depth - 1, i + 2
                else:
                    i += 1
            if depth:
                raise ValueError(f"unclosed comment at line {line}")
            if collect_comments:
                comments.append((line, source[start:i]))
            line += source.count("\n", start, i)
            continue
        if language == "ouro" and char == '"' and source.startswith('"""', i):
            body = i + 3
            if source.startswith("\r\n", body):
                current = body + 2
            elif source.startswith("\n", body):
                current = body + 1
            else:
                raise ValueError(f"unclosed string at line {line}")
            while current < len(source):
                quote = current
                while quote < len(source) and source[quote] in " \t":
                    quote += 1
                if source.startswith('"""', quote):
                    i = quote + 3
                    break
                end = source.find("\n", current)
                if end < 0:
                    raise ValueError(f"unclosed string at line {line}")
                current = end + 1
            else:
                raise ValueError(f"unclosed string at line {line}")
            if only_lexeme is None or (i - start == lexeme_width and source.startswith(only_lexeme, start)):
                result.append(Token(source[start:i], start, i, first_line))
            line += source.count("\n", start, i)
            continue
        if language == "ouro" and char == "r" and source.startswith('r#"', i):
            close = source.find('"#', i + 3)
            if close < 0:
                raise ValueError(f"unclosed raw string at line {line}")
            i = close + 2
            if only_lexeme is None or (i - start == lexeme_width and source.startswith(only_lexeme, start)):
                result.append(Token(source[start:i], start, i, first_line))
            line += source.count("\n", start, i)
            continue
        if language == "ouro" and char == "b" and source.startswith('b"', i):
            i += 1
            char = source[i]
        # A quote inside an Ouro/OCaml identifier is not a string delimiter.
        is_quote = char == '"' or (char == "'" and language in {"c", "h", "sh", "ouro"})
        if language in {"ml", "mli"} and char == "'":
            is_quote = bool(re.match(r"'(?:[^'\\\n]|\\.)'", source[i:]))
        if is_quote:
            quote_end = source.find(char, i + 1)
            if quote_end < 0:
                raise ValueError(f"unclosed string at line {line}")
            if (char == "'" and language == "sh") or (first_escape := source.find("\\", i + 1, quote_end)) < 0:
                i = quote_end + 1
            else:
                i = first_escape
                while i < len(source):
                    if source[i] == "\\":
                        i += 2
                    elif source[i] == char:
                        i += 1
                        break
                    else:
                        i += 1
                else:
                    raise ValueError(f"unclosed string at line {line}")
            line += source.count("\n", start, i)
        elif char.isalpha() or char == "_":
            i += 1
            while i < len(source) and (
                source[i].isalnum() or (source[i] in "_'" and language != "sh"
                                       and (source[i] != "'" or language not in {"c", "h"}))
            ):
                i += 1
        elif char.isdigit():
            i += 1
            while i < len(source) and (source[i].isalnum() or source[i] in "._"):
                i += 1
        else:
            op = char
            for candidate in _OPERATORS_BY_FIRST.get(char, ()):
                if source.startswith(candidate, i):
                    op = candidate
                    break
            i += len(op)
        if only_lexeme is None or (i - start == lexeme_width and source.startswith(only_lexeme, start)):
            result.append(Token(source[start:i], start, i, first_line))
    return result, comments


def pairs(tokens):
    stack, links = [], {}
    for i, lexeme in enumerate(tokens):
        if lexeme in {"(", "[", "{"}:
            stack.append((lexeme, i))
        elif lexeme in {")", "]", "}"}:
            if not stack or stack[-1][0] != {")": "(", "]": "[", "}": "{"}[lexeme]:
                return {}
            _, start = stack.pop()
            links[start], links[i] = i, start
    return links if not stack else {}


def _ouro_binder_name(token):
    return token not in RESERVED and IDENT.fullmatch(token) is not None


def _ouro_typed_binders(tokens):
    links = pairs(tokens)
    candidates = {}
    for opening, closing in links.items():
        if tokens[opening] != "(":
            continue
        first = opening + 1
        colon = first
        while colon < closing and _ouro_binder_name(tokens[colon]):
            colon += 1
        if first < colon < closing and tokens[colon] == ":":
            candidates[opening] = tokens[first:colon]
    if not candidates:
        return {}

    # Typed groups bind in parameter telescopes and at the head of a dependent arrow.
    typed = {}
    expression_starts = {"(", "[", ",", ";", ":", ":=", "->", "=>", "<-", "?", "!",
                         "if", "then", "else", "in", "match", "do", "handle"}
    for i, lexeme in enumerate(tokens):
        if lexeme == "fun":
            next_param = i + 1
        elif lexeme in {"def", "inductive", "record", "effect", "let", "fix"}:
            if lexeme == "let" and i and tokens[i - 1] == "if":
                continue
            name = i + 1
            if name < len(tokens) and tokens[name] in {"!", "rec"}:
                name += 1
            if name >= len(tokens) or not _ouro_binder_name(tokens[name]):
                continue
            next_param = name + 1
            if lexeme == "effect" and next_param < len(tokens) and tokens[next_param] == "where":
                next_param += 1
        elif i in candidates and (i == 0 or tokens[i - 1] in expression_starts):
            telescope, tail = {}, i
            while tail in candidates:
                telescope[tail] = candidates[tail]
                tail = links[tail] + 1
            if tail < len(tokens) and tokens[tail] == "->":
                typed.update(telescope)
            continue
        else:
            continue

        while next_param < len(tokens):
            if next_param in links and tokens[next_param] in {"(", "{"}:
                if next_param in candidates:
                    typed[next_param] = candidates[next_param]
                next_param = links[next_param] + 1
            elif lexeme == "fun" and _ouro_binder_name(tokens[next_param]):
                next_param += 1
            else:
                break
    return typed


def binders(tokens, language):
    bound = []
    typed = _ouro_typed_binders(tokens) if language == "ouro" else {}
    if language in {'c', 'h'}:
        types = {'char', 'int', 'long', 'short', 'float', 'double', 'size_t', 'ouro_v', 'ouro_env'}
        for i, lexeme in enumerate(tokens):
            if lexeme not in types and not lexeme.endswith('_t'):
                continue
            j = i + 1
            while j < len(tokens) and tokens[j] in {'*', 'const', 'unsigned', 'signed', *types}:
                j += 1
            if j + 1 < len(tokens) and IDENT.fullmatch(tokens[j]) and tokens[j + 1] in {'=', ';', ',', ')', '['}:
                bound.append(tokens[j])
    for i, lexeme in enumerate(tokens):
        if language == "ouro" and lexeme == "let" and i and tokens[i - 1] == "if":
            # The field scope ends at else. Keep the pattern rigid here.
            continue
        if lexeme in {"let", "fix", "fun"} and i + 1 < len(tokens):
            j = i + 1
            if tokens[j] in {"!", "rec"}:
                j += 1
            if j < len(tokens) and IDENT.fullmatch(tokens[j]) and tokens[j] not in RESERVED:
                bound.append(tokens[j])
        if lexeme == "(" and language == "ouro":
            bound.extend(typed.get(i, ()))
        if lexeme == "|" and language == "ouro":
            j = i + 2  # constructor identity is rigid
            while j < len(tokens) and tokens[j] != "=>":
                if tokens[j] in {"|", ";", "end"}:
                    break
                if IDENT.fullmatch(tokens[j]) and tokens[j][:1].islower():
                    bound.append(tokens[j])
                j += 1
    return [x for x in bound if x != '_']


def normalize(tokens, name, bound):
    # Repeated binder spellings may shadow in separate scopes. Keep them rigid
    # until the lexical adapter can prove their scope, rather than merge them.
    unique = list(dict.fromkeys(bound))
    mapping = {} if len(unique) != len(bound) else {x: f"$local{i}" for i, x in enumerate(unique)}
    mapping.setdefault(name, '$self')
    return tuple(mapping.get(x, x) for x in tokens)


def call_names(tokens, bound):
    return tuple(x for x in tokens if IDENT.fullmatch(x) and x not in RESERVED
                 and x not in bound and x != "_")


def lexical_symbols(path, source):
    language = Path(path).suffix[1:]
    tokens, comments = lex(source, language)
    values, regions = [x.value for x in tokens], []
    if language == "ouro":
        starts = [i for i, t in enumerate(values) if t in {"def", "axiom", "inductive", "record", "effect", "import"}]
        for start, end in zip(starts, [*starts[1:], len(tokens)] if starts else [], strict=True):
            if values[start] != "import" and start + 1 < end:
                regions.append((start, end, start + 1, values[start]))
    elif language in {"c", "h", "sh"}:
        links = pairs(values)
        if language in {'c', 'h'} and any(v in {'(', '{', '['} for v in values) and not links:
            raise ValueError('unbalanced C delimiter regions')
        if language == "sh":
            # `case` patterns have unmatched ')' and need not be C expressions.
            # Match function braces independently of test/substitution syntax.
            stack, links = [], {}
            for i, value in enumerate(values):
                if value in {"{", "${"}:
                    stack.append(i)
                elif value == "}" and stack:
                    opening = stack.pop()
                    links[opening] = i
                elif value == ")" and i and values[i - 1] == "(":
                    links[i] = i - 1
        for i, lexeme in enumerate(values):
            if lexeme != "{" or i not in links or i < 2 or values[i - 1] != ")":
                continue
            opening = links.get(i - 1, 0)
            name = opening - 1
            if name < 0 or not IDENT.fullmatch(values[name]) or values[name] in RESERVED:
                continue
            if any(a <= name < b for a, b, _, _ in regions):
                continue
            start = name
            while start and values[start - 1] not in {";", "}", "{"} and tokens[start - 1].line == tokens[name].line:
                start -= 1
            regions.append((start, links[i] + 1, name, "def"))
        if language == "sh":
            regions.append((0, len(tokens), -1, "script"))
    elif language in {"ml", "mli"}:
        starts = [i for i, t in enumerate(tokens) if t.value in {"let", "and", "type", "module", "val"}
                  and not source[source.rfind("\n", 0, t.start) + 1:t.start].strip()
                  and t.start == source.rfind("\n", 0, t.start) + 1]
        for start, end in zip(starts, [*starts[1:], len(tokens)] if starts else [], strict=True):
            name = start + 1 + (start + 1 < end and values[start + 1] == "rec")
            if name < end and IDENT.fullmatch(values[name]):
                regions.append((start, end, name, "def" if values[start] in {"let", "and"} else "type"))
    declared_names = {values[name] for _, _, name, _ in regions if name >= 0}
    export_lines: dict[str, int] = {}
    mark_comments: dict[int, list[str]] = collections.defaultdict(list)
    # The lexer reports comments in source order.
    for line, comment in comments:
        if "@" in comment:
            for names in re.findall(r"@(?:entry|export|api)\s+([^;@]+)", comment):
                for name in WORD.findall(names):
                    if name in declared_names:
                        export_lines.setdefault(name, line)
        if MARKER in comment:
            mark_comments[line].append(comment)
    symbols = []
    for start, end, name_index, kind in regions:
        name = "<module>" if name_index < 0 else values[name_index]
        ts = values[start:end]
        if not ts:
            continue
        bound = binders(ts, language)
        body = ts
        wrapper = ""
        if language == "ouro" and ":=" in ts:
            at = ts.index(":=")
            body = ts[at + 1:]
            args = binders(ts[:at], language)
            if body[-1:] == [";"]:
                body = body[:-1]
            if body and IDENT.fullmatch(body[0]) and body[1:] == args and (args or "->" in ts[:at]):
                wrapper = body[0]
            # The outer declaration name is not part of the fingerprint.
            ts = ts[2:]
        elif language == 'sh' and kind == 'def':
            body = ts[ts.index('{') + 1:-1]
            if body[-1:] == [';']:
                body = body[:-1]
            if body[:1] == ['exec']:
                body = body[1:]
            if len(body) == 2 and IDENT.fullmatch(body[0]) and body[1] == '"$@"':
                wrapper = body[0]
        module_private = language == "ouro" and (values[max(0, start - 1):start] == ["private"]
                                                 or values[max(0, start - 2):start] == ["private", "static"])
        public = (path.startswith("std/") or name == "main" or kind in {"axiom", "effect"}) and not module_private
        if language in {"c", "h"}:
            public = "static" not in ts[:ts.index("{")] if "{" in ts else True
        if language in {"ml", "mli"}:
            public = True  # .mli/embedding visibility needs module-aware proof
        start_line = tokens[start].line
        public = public or export_lines.get(name, start_line) < start_line
        marks = [json.loads(comment.split(MARKER, 1)[1].removesuffix("*/").removesuffix("*)").strip())
                 for comment in mark_comments.get(start_line - 1, ())]
        refs = set(x for x in ts if IDENT.fullmatch(x)) - set(bound) - {name}
        symbols.append(Symbol(path, name, start_line, tokens[end - 1].line,
                              language, kind, ts, normalize(ts, name, bound), refs,
                              call_names(body, bound), public, wrapper,
                              tuple(x for x in body if x in CONTROL), classifications=marks,
                              bindings=tuple(bound), token_lines=tuple(t.line for t in tokens[start:end]),
                              module_private=module_private))
        if language in {'c', 'h'}:
            # Declarations and argument names are not call operations.
            symbols[-1].calls = tuple(value for i, value in enumerate(body[:-1])
                                     if IDENT.fullmatch(value) and body[i + 1] == '('
                                     and value not in RESERVED and value not in {name, 'sizeof'})
    # OCaml rebinding and C platform branches may define one spelling more than
    # once. They have distinct bodies and must never overwrite fingerprint keys.
    occurrences = collections.Counter(s.name for s in symbols)
    ordinal = collections.Counter()
    for s in symbols:
        original = s.name
        ordinal[original] += 1
        if occurrences[original] > 1:
            s.name += f"@{ordinal[original]}"
            s.public = True
    return symbols, tokens, comments


def ast_name(node):
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return ast_name(node.value) + "." + node.attr
    return ""


def python_symbols(path, source):
    tree = ast.parse(source, filename=path)
    symbols = []
    lines = source.splitlines()
    for parent in [tree, *(n for n in ast.walk(tree) if isinstance(n, ast.ClassDef))]:
        for node in parent.body:
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            nodes = tuple(ast.walk(node))
            name = node.name if parent is tree else parent.name + "." + node.name
            local = [a.arg for a in (*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs)]
            if node.args.vararg:
                local.append(node.args.vararg.arg)
            if node.args.kwarg:
                local.append(node.args.kwarg.arg)
            local += [n.id for n in nodes if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)]
            local += [n.name for n in nodes if isinstance(n, ast.ExceptHandler) and n.name]
            mapping = {n: f"$local{i}" for i, n in enumerate(dict.fromkeys(local))}
            mapping[node.name] = "$self"
            # Nested Python scopes, comprehensions, global/nonlocal statements
            # and declaration-time expressions require separate binding scopes.
            # Keep their identifiers rigid rather than infer a false alpha match.
            scope_nodes = (ast.Lambda, ast.ListComp, ast.SetComp, ast.DictComp,
                           ast.GeneratorExp, ast.Global, ast.Nonlocal, ast.ClassDef)
            nested = any(isinstance(n, scope_nodes) or
                         (isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n is not node)
                         for n in nodes)
            declaration_refs = {n.id for part in [node.args, node.returns, *node.decorator_list]
                                if part is not None for n in ast.walk(part) if isinstance(n, ast.Name)}
            if nested or declaration_refs & set(local):
                mapping = {node.name: "$self"}

            def canonical(value, mapping=mapping):
                if isinstance(value, list):
                    return tuple(canonical(x) for x in value if not (isinstance(x, ast.Expr) and isinstance(x.value, ast.Constant) and isinstance(x.value.value, str)))
                if not isinstance(value, ast.AST):
                    return (type(value).__name__, repr(value)) if isinstance(value, (bytes, complex)) or value is Ellipsis else value
                return (type(value).__name__, tuple((key, mapping.get(item, item) if key in {"id", "arg", "name"} and isinstance(item, str) else canonical(item))
                        for key, item in ast.iter_fields(value) if key not in {"type_comment"}))

            normalized = (type(node).__name__, canonical(node.args), canonical(node.returns),
                          canonical(node.body), canonical(node.decorator_list))
            refs = {n.id for n in nodes if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)} - set(local) - {node.name}
            calls = tuple(ast_name(n.func) for n in nodes if isinstance(n, ast.Call))
            body = [n for n in node.body if not (isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant) and isinstance(n.value.value, str))]
            wrapper = ""
            if (isinstance(node, ast.FunctionDef) and len(body) == 1
                    and isinstance(body[0], ast.Return) and isinstance(body[0].value, ast.Call)):
                call = body[0].value
                if not call.keywords and [ast_name(x) for x in call.args] == local:
                    wrapper = ast_name(call.func)
            marks = []
            if node.lineno > 1 and MARKER in lines[node.lineno - 2]:
                marks = [json.loads(lines[node.lineno - 2].split(MARKER, 1)[1].strip())]
            symbols.append(Symbol(path, name, node.lineno, node.end_lineno, "py", "def",
                                  [type(n).__name__ for n in nodes], normalized,
                                  refs, calls, parent is not tree or not node.name.startswith("_") or bool(node.decorator_list),
                                  wrapper, tuple(type(n).__name__.lower() for n in nodes
                                                 if isinstance(n, (ast.If, ast.For, ast.While, ast.Try, ast.Match))), node, marks))
            if isinstance(parent, ast.ClassDef) and node.name.startswith('test_') and any(ast_name(base).split('.')[-1] == 'TestCase' for base in parent.bases):
                symbols[-1].kind = 'test'
    top = ast.Module(body=[n for n in tree.body if not isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))], type_ignores=[])
    for node in top.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name) and isinstance(node.value, ast.Constant):
            name = node.targets[0].id
            if name.startswith('_') and set(name.lower().split('_')) & {'mode', 'config', 'flag'}:
                kind = 'mode' if 'mode' in name.lower().split('_') else 'config'
                symbols.append(Symbol(path, name, node.lineno, node.end_lineno, 'py', kind, [], (), set(), ()))
    top_nodes = tuple(ast.walk(top))
    symbols.append(Symbol(path, '<module>', 1, len(lines), 'py', 'module', [], (),
                          {n.id for n in top_nodes if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)},
                          tuple(ast_name(n.func) for n in top_nodes if isinstance(n, ast.Call)),
                          public=True, tree=top))
    return symbols, tree


def make_finding(rule, symbols, evidence, reason, suggestion, confidence="high", blocking=True):
    ordered = sorted(symbols, key=lambda s: (s.path, s.line, s.name))
    first = ordered[0]
    identity = digest([rule, sorted(s.key for s in ordered)])[:20]
    return {"id": identity, "rule_id": rule, "category": RULES[rule],
            "severity": "error" if blocking else "info", "confidence": confidence,
            "path": first.path, "line": first.line, "symbol": first.name,
            "related_paths": sorted({s.path for s in ordered[1:]}),
            "related_symbols": [s.key for s in ordered[1:]],
            "members": [s.key for s in ordered], "evidence": evidence,
            "reason": reason, "suggestion": suggestion, "classification": None}


def purposes(symbol):
    words = set(re.findall(r"[a-z]+", re.sub(r"([a-z])([A-Z])", r"\1_\2", symbol.name).lower()))
    operations = set(symbol.calls) | set(symbol.tokens)
    if symbol.tree is not None:
        for node in ast.walk(symbol.tree):
            if isinstance(node, ast.Name):
                operations.add(node.id)
            elif isinstance(node, ast.Attribute):
                operations.add(node.attr)
            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                operations.update(WORD.findall(node.value))
    operations |= {part for call in symbol.calls for part in call.split(".")}
    # A small capability vocabulary bridges host and native spelling. These
    # landmarks are evidence for candidates, never a claim of equivalence.
    for operation in list(operations):
        parts = set(re.findall(r"[a-z]+", operation.lower()))
        operations.update(parts)
        if parts & {"realpath", "normalize", "normpath", "canonicalize"}:
            operations.add("resolve")
        if {'is', 'absolute'} <= parts:
            operations.add('is_absolute')
        if parts & {"listdir", "iterdir", "readdir", "rglob"} or {"list", "dir"} <= parts:
            operations.add("walk")
        if parts & {"visited", "seen"}:
            operations.add("seen")
        if parts & {"proc", "subprocess", "spawn", "exec"}:
            operations.add("run")
    result = {}
    for purpose, (names, primitives) in PURPOSES.items():
        evidence = operations & primitives
        if purpose == 'process' and not any(set(re.split(r'[._]', call)) & {'run', 'Popen', 'exec', 'spawn', 'execve', 'fork'} for call in symbol.calls):
            continue
        if words & names and evidence:
            result[purpose] = evidence
    return result


def _python_owner_bindings(path, body):
    bindings = {}
    for node in body:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                local = alias.asname or alias.name.split('.')[0]
                if isinstance(node, ast.ImportFrom):
                    module = node.module or ''
                    candidate = posixpath.join(posixpath.dirname(path), module.replace('.', '/') + '.py')
                    imported = (candidate, alias.name)
                else:
                    module, imported = alias.name, None
                bindings[local] = ('import:' + module + ':' + alias.name, imported)
        elif isinstance(node, (ast.Assign, ast.AnnAssign, ast.ClassDef)):
            names = [node.name] if isinstance(node, ast.ClassDef) else [n.id for n in ast.walk(node)
                     if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)]
            bindings.update({name: (path + '#' + name, None) for name in names})
    return bindings


def _ouro_member_names(symbol):
    if symbol.kind == "inductive":
        for marker, name in pairwise(symbol.tokens):
            if marker == "|":
                yield name
    elif symbol.kind == "record":
        constructor = "Mk" + symbol.name
        for i, marker in enumerate(symbol.tokens):
            if marker == "end":
                break
            if marker == "constructor" and i + 1 < len(symbol.tokens):
                constructor = symbol.tokens[i + 1]
            elif marker in {"where", ";"} and i + 2 < len(symbol.tokens) and symbol.tokens[i + 2] == ":":
                yield symbol.name + "_" + symbol.tokens[i + 1]
        yield constructor


def _ouro_scope_bindings(symbols):
    for symbol in symbols:
        key = symbol.key
        yield symbol.name, key, symbol.module_private
        for name in _ouro_member_names(symbol):
            yield name, key + "/" + name, symbol.module_private


def owned_fingerprints(symbols, sources, *, python_bindings=None):
    """Resolve Ouro's flat import scopes before claiming equality.

    Distinct nominal datatypes/constructors remain distinct even when their
    spellings agree. Equivalent helper groups are interned before their callers,
    allowing renamed helpers without erasing arbitrary global identities.
    """
    _by_name, by_path = symbol_index(symbols)
    imports, python_owners = {}, {}
    for path, source in sources.items():
        if path.endswith(".ouro"):
            imports[path] = quoted_import_targets(source, path)
        elif path.endswith('.py'):
            owners = {s.name: s.key for s in by_path.get(path, {}).values()}
            bindings = (_python_owner_bindings(path, ast.parse(source).body)
                        if python_bindings is None else python_bindings[path])
            # An import can name a file that failed extraction later in the scan.
            for name, (fallback, imported) in bindings.items():
                owners[name] = (imported[0] + '#' + imported[1]
                                if imported is not None and imported[0] in sources else fallback)
            python_owners[path] = owners
    scopes, module_bindings = {}, {}
    for path in imports:
        if path not in by_path:
            continue
        todo, seen = [path], set()
        while todo:
            p = todo.pop()
            if p not in seen:
                seen.add(p)
                todo.extend(imports.get(p, []))
        scope = collections.defaultdict(set)
        for p in sorted(seen):
            if p not in module_bindings:
                module_bindings[p] = list(_ouro_scope_bindings(by_path.get(p, {}).values()))
            for name, owner, module_private in module_bindings[p]:
                if p == path or not module_private:
                    scope[name].add(owner)
        scopes[path] = scope
    symbol_keys = [symbol.key for symbol in symbols]
    representatives = {key: key for key in symbol_keys}

    def resolve_fingerprint(symbol) -> tuple[str, tuple[str, ...]]:
        normalized = symbol.normalized
        dependencies: set[str] = set()
        if symbol.language == 'py':
            owners = python_owners[symbol.path]

            def resolve(value):
                if not isinstance(value, tuple):
                    return value
                if len(value) == 2 and value[0] == 'id' and isinstance(value[1], str):
                    owner = owners.get(value[1])
                    if owner:
                        dependencies.add(owner)
                        return ('id', '@' + representatives.get(owner, owner))
                return tuple(resolve(v) for v in value)

            normalized = resolve(normalized)
        elif symbol.language == 'ouro':
            normalized = []
            scope = scopes.get(symbol.path, {})
            for lexeme in symbol.normalized:
                candidates = scope.get(lexeme)
                if not candidates:
                    normalized.append(lexeme)
                elif len(candidates) == 1:
                    owner = next(iter(candidates))
                    dependencies.add(owner)
                    normalized.append("@" + representatives.get(owner, owner))
                else:
                    normalized.append("@ambiguous:" + symbol.path + ":" + lexeme)
        return digest(normalized), tuple(dependencies)

    fingerprints = {}
    changed_owners: set[str] = set()
    # Repeated keys can have distinct bodies. Each input row owns its fingerprint.
    snapshots: list[tuple[str, tuple[str, ...]] | None] = [None] * len(symbols)
    # Union only proven equivalent implementations. Each successful round
    # strictly decreases the number of owners; cycles never require unfolding.
    for _ in range(len(symbols) + 1):
        groups = collections.defaultdict(list)
        for index, (symbol, key) in enumerate(zip(symbols, symbol_keys, strict=True)):
            snapshot = snapshots[index]
            if snapshot is None or not changed_owners.isdisjoint(snapshot[1]):
                snapshot = resolve_fingerprint(symbol)
                snapshots[index] = snapshot
            fingerprint, _dependencies = snapshot
            fingerprints[key] = fingerprint
            if symbol.kind == "def":
                groups[(symbol.language, fingerprint)].append(key)
        changed_owners = set()
        for group in groups.values():
            owner = min(representatives[key] for key in group)
            for key in group:
                if representatives[key] != owner:
                    representatives[key] = owner
                    changed_owners.add(key)
        if not changed_owners:
            break
    return fingerprints


def _clone_candidate(s):
    # Tiny adapters belong to the wrapper rules. Literal data tables do not
    # establish shared algorithms. The stdlib requires a substantial body.
    if s.kind != "def" or s.wrapper:
        return False
    limit = 60 if s.path.startswith("std/") else 16 if s.language == 'py' else 24
    algorithm = (set(s.controls) - {'return', 'raise'}) or len(s.calls) >= (1 if s.language == 'py' else 2 if s.language in {'c', 'h'} else 6)
    return bool(algorithm) and (len(s.tokens) >= limit or (s.language == 'py' and len(s.calls) >= 2))


def clone_findings(symbols, fingerprints):
    buckets = collections.defaultdict(list)
    for s in symbols:
        if _clone_candidate(s):
            buckets[(s.language, fingerprints[s.key])].append(s)
    findings = []
    for (_, fingerprint), group in sorted(buckets.items()):
        if len(group) < 2:
            continue
        shared = set.intersection(*(set(s.calls) for s in group))
        families = {SPECIAL_RULES[p] for s in group for p in purposes(s)}
        if any(s.path.startswith('std/') for s in group):
            families.add('STRUCT_STDLIB_OVERLAP')
        if group[0].language in {'py', 'sh'}:
            families.add('STRUCT_SCRIPT_DUPLICATE_HELPER')
            families.add('STRUCT_HOST_POLICY_DUPLICATION')
        if any('report' in purposes(s) and any(word in s.name for word in ['error', 'diagnostic', 'format']) for s in group):
            families.add('STRUCT_DUPLICATE_DIAGNOSTIC_FORMAT')
        findings.append(make_finding("STRUCT_DUPLICATE_IMPLEMENTATION", group,
            {"fingerprint": fingerprint, "similarity": 100, "shared_calls": sorted(shared)[:20],
             "rule_families": sorted(families),
             "representation": "python-ast" if group[0].language == "py" else "bound-token-operation-sequence",
             "structural_differences": [], "sizes": [len(s.tokens) for s in group]},
            "Bodies agree after local binding normalization and resolved helper ownership; types, literals and operations agree.",
            "Choose the existing owner with the smallest valid dependency cone; delegate or delete copies."))
    return findings


def near_findings(symbols, fingerprints):
    """Index operation shapes for advisory comparisons."""
    groups = collections.defaultdict(list)
    for s in symbols:
        if s.kind != 'def':
            continue
        if len(s.tokens) < 24 or not s.controls:
            if s.language != 'py' or not _clone_candidate(s):
                continue
            shape = s.normalized[1:]
        elif s.language == 'ouro':
            shape = tuple('$literal' if t[:1] == '"' or t[:1].isdigit() else t for t in s.normalized)
        elif s.language == 'py':
            def loosen(value):
                if isinstance(value, tuple):
                    if value and value[0] == 'Constant':
                        return ('Constant',)
                    return tuple(loosen(x) for x in value)
                return value
            shape = loosen(s.normalized[1:])
        else:
            continue
        groups[(s.language, digest(shape))].append(s)
    return [make_finding('STRUCT_PARSER_DRIFT' if any('parser' in purposes(s) for s in group)
                         else 'STRUCT_PARALLEL_SEMANTICS', group,
                {'similarity': 'same operation shape', 'structural_differences': 'call kind, literal values or global ownership'},
                'Operation shapes agree. Call kinds, constants or owners may change the contract.',
                'Compare the concrete constants, helper owners and callers before sharing implementation.', 'medium', False)
            for _, group in sorted(groups.items()) if len(group) > 1 and len({fingerprints[s.key] for s in group}) > 1
            and len({digest(s.normalized) for s in group}) > 1]


def semantic_findings(symbols, clones):
    exact = {frozenset(f["members"]) for f in clones}
    buckets = collections.defaultdict(list)
    for s in symbols:
        if s.kind != "def" or len(s.tokens) < (16 if s.language == 'py' else 24) or s.wrapper:
            continue
        for purpose, evidence in purposes(s).items():
            # Posting lists indexed by responsibility and operation signatures;
            # no all-pairs comparison of the repository.
            if len(evidence) >= 2:
                subject = ''
                if purpose == 'parser':
                    context = set(re.findall(r'[a-z]+', (s.path + ' ' + s.name).lower()))
                    subject = next((topic for topic in ['seal', 'semver', 'json', 'csv', 'http', 'workflow', 'manifest', 'args', 'source', 'unit', 'lexer'] if topic in context), 'syntax')
                buckets[(purpose, subject, tuple(sorted(evidence)))].append(s)
    findings = []
    for (purpose, subject, evidence), group in sorted(buckets.items()):
        if len(group) < 2 or len({s.path for s in group}) < 2 or frozenset(s.key for s in group) in exact:
            continue
        rule = "STRUCT_CROSS_LANGUAGE_DUPLICATION" if len({s.language for s in group}) > 1 else SPECIAL_RULES[purpose]
        findings.append(make_finding(rule, group,
            {"responsibility": purpose, "subject": subject, "shared_operations": list(evidence),
             "owners": sorted({s.path for s in group}), "control_shapes": [list(s.controls) for s in group]},
            "Responsibility vocabulary and multiple operation landmarks overlap; equivalence is not established.",
            "Compare error, ordering, trust and platform contracts before selecting a canonical owner.", "candidate", False))
    return findings


def symbol_index(symbols):
    by_name = collections.defaultdict(list)
    by_path = collections.defaultdict(dict)
    for s in symbols:
        if not s.module_private:
            by_name[s.name].append(s)
        by_path[s.path][s.name] = s
    return by_name, by_path


def wrapper_findings(symbols, by_name, by_path):
    findings, seen = [], set()
    for s in symbols:
        if not s.wrapper:
            continue
        chain, current = [s], s
        while current.wrapper:
            target = by_path[current.path].get(current.wrapper)
            if target is None and len(by_name.get(current.wrapper, [])) == 1:
                target = by_name[current.wrapper][0]
            if target is None or target in chain:
                break
            chain.append(target)
            current = target
        if len(chain) >= 3 and not any(x.public for x in chain[:-1]):
            key = tuple(x.key for x in chain)
            if key not in seen:
                rule = 'STRUCT_SCRIPT_WRAPPER_CHAIN' if s.language == 'sh' else 'STRUCT_WRAPPER_CHAIN'
                findings.append(make_finding(rule, chain,
                    {"chain": list(key)}, "Intermediate calls forward parameters unchanged without validation or conversion.",
                    "Call the implementation directly and retain only documented public or host boundaries."))
                seen.add(key)
        elif not s.public and s.wrapper in by_path[s.path] and len(s.tokens) > 1:
            findings.append(make_finding("STRUCT_PASS_THROUGH_WRAPPER", [s, by_path[s.path][s.wrapper]],
                {"target": s.wrapper}, "Internal definition only forwards its arguments to a local implementation.",
                "Replace internal calls with the canonical owner and delete the intermediate definition."))
    return findings


def fallback_findings(symbols):
    findings = []
    for s in symbols:
        if s.tree is not None:
            for node in ast.walk(s.tree):
                if not isinstance(node, ast.Try):
                    continue
                calls = sorted({ast_name(x.func) for n in node.body for x in ast.walk(n) if isinstance(x, ast.Call)})
                for handler in node.handlers:
                    alternatives = sorted({ast_name(x.func) for n in handler.body for x in ast.walk(n) if isinstance(x, ast.Call)})
                    legacy = [x for x in alternatives if set(re.split(r"[_.]", x.lower())) & {"legacy", "compat", "fallback", "old"}]
                    enumeration = {'scandir', 'listdir', 'walk', 'glob', 'rglob', 'iterdir'}
                    primary_walks = [x for x in calls if x.rsplit('.', 1)[-1] in enumeration]
                    retry_walks = [x for x in alternatives if x.rsplit('.', 1)[-1] in enumeration]
                    if calls and legacy:
                        findings.append(make_finding("STRUCT_LEGACY_FALLBACK", [s],
                            {"line": handler.lineno, "primary_calls": calls, "fallback_calls": legacy},
                            "Failure switches to an implementation explicitly named as legacy/compatibility.",
                            "Remove the alternate implementation or classify the exact platform/bootstrap boundary."))
                    elif primary_walks and retry_walks and primary_walks != retry_walks and not any(
                            isinstance(x, ast.Raise) for n in handler.body for x in ast.walk(n)):
                        findings.append(make_finding("STRUCT_PARALLEL_BACKEND_FALLBACK", [s],
                            {"line": handler.lineno, "primary_calls": primary_walks, "fallback_calls": retry_walks},
                            "A failed directory inventory is replaced by a different enumeration API; skipped inputs can look like an empty successful scan.",
                            "Keep one inventory owner and propagate enumeration failure, or classify the exact platform boundary."))
                    elif calls and handler.type is None and all(isinstance(x, ast.Pass) for x in handler.body):
                        findings.append(make_finding("STRUCT_SILENT_FALLBACK", [s],
                            {"line": handler.lineno, "primary_calls": calls}, "A bare exception handler silently discards every failure.",
                            "Catch the supported failure explicitly and preserve error semantics."))
        elif s.language == 'ouro':
            tokens = s.tokens
            for i in range(len(tokens) - 3):
                if tokens[i] != '|' or tokens[i + 1] not in {'Left', 'Nothing', 'Error', 'False'}:
                    continue
                arrow = next((j for j in range(i + 2, len(tokens)) if tokens[j] in {'=>', '|', 'end'}), len(tokens))
                if (arrow + 2 >= len(tokens) or tokens[arrow] != '=>'
                        or tokens[arrow + 1] in {'|', 'end'} or tokens[arrow + 2] in {'|', 'end'}):
                    continue
                alternate = tokens[arrow + 1]
                if alternate not in s.bindings and set(alternate.lower().split('_')) & {'legacy', 'compat', 'fallback', 'old'}:
                    findings.append(make_finding('STRUCT_LEGACY_FALLBACK', [s],
                        {'failure_constructor': tokens[i + 1], 'alternate_call': alternate},
                        'A failed result selects a named compatibility implementation.',
                        'Propagate the failure or classify this exact compatibility boundary.'))
        elif s.language in {'c', 'h'}:
            for i, lexeme in enumerate(s.tokens[:-2]):
                if lexeme != 'if' or s.tokens[i + 1] != '(':
                    continue
                depth, end = 1, i + 2
                while end < len(s.tokens) and depth:
                    depth += s.tokens[end] == '('
                    depth -= s.tokens[end] == ')'
                    end += 1
                condition = s.tokens[i + 2:end - 1]
                failure = '!' in condition or ('==' in condition and '0' in condition)
                if not failure or any(t in {'defined', 'platform', '_WIN32'} for t in condition):
                    continue
                stop = end
                if stop < len(s.tokens) and s.tokens[stop] == '{':
                    depth, stop = 1, stop + 1
                    while stop < len(s.tokens) and depth:
                        depth += s.tokens[stop] == '{'
                        depth -= s.tokens[stop] == '}'
                        stop += 1
                else:
                    while stop < len(s.tokens) and s.tokens[stop] != ';':
                        stop += 1
                calls = [s.tokens[j] for j in range(end, stop - 1) if s.tokens[j + 1] == '('
                         and set(s.tokens[j].lower().split('_')) & {'legacy', 'compat', 'fallback', 'old'}]
                if calls:
                    findings.append(make_finding('STRUCT_LEGACY_FALLBACK', [s],
                        {'failure_condition': condition, 'alternate_calls': calls},
                        'A failed native operation selects a named historical implementation.',
                        'Propagate the original typed error through the canonical owner.'))
        elif s.language == "sh" and s.kind == "script":
            values = s.tokens
            for i, lexeme in enumerate(values):
                if lexeme != "||":
                    continue
                # A shell newline ends the right-hand command. Do not mistake
                # unconditional cleanup/verification on the next line for a
                # backend selected by failure. Braced groups and explicit
                # continuations still belong to the same alternate.
                alternate, depth = [], 0
                for j in range(i + 1, len(values)):
                    value = values[j]
                    if alternate and depth == 0 and (
                            value in {";", "&&", "||", "}"}
                            or (s.token_lines[j] != s.token_lines[j - 1] and values[j - 1] != "\\")):
                        break
                    alternate.append(value)
                    depth += value in {"{", "${"}
                    depth -= value == "}"
                if any(re.search(r"(?:legacy|compat|fallback|\.py)", x) for x in alternate):
                    findings.append(make_finding("STRUCT_PARALLEL_BACKEND_FALLBACK", [s],
                        {"primary": values[max(0, i - 8):i], "alternate": alternate},
                        "Command failure selects a second named implementation/backend.",
                        "Propagate failure or classify the exact platform/bootstrap boundary."))
            for i, lexeme in enumerate(values[:-2]):
                if lexeme != 'if' or values[i + 1] in {'[', 'test'}:
                    continue
                then = next((j for j in range(i + 1, len(values)) if values[j] in {'then', 'fi'}), len(values))
                if then == len(values) or values[then] != 'then':
                    continue
                depth, alternate, stop = 1, None, len(values)
                for j in range(then + 1, len(values)):
                    depth += values[j] == 'if'
                    depth -= values[j] == 'fi'
                    if values[j] == 'else' and depth == 1:
                        alternate = j + 1
                    if depth == 0:
                        stop = j
                        break
                if values[i + 1] == '!':
                    start, stop = then + 1, alternate - 1 if alternate else stop
                elif alternate is not None:
                    start = alternate
                else:
                    continue
                arm = values[start:stop]
                if any(set(re.findall(r'[a-z]+', value.lower())) & {'legacy', 'compat', 'fallback'} for value in arm):
                    findings.append(make_finding('STRUCT_LEGACY_FALLBACK', [s],
                        {'primary_condition': values[i + 1:then], 'alternate': arm[:12]},
                        'A failed shell command selects a named historical implementation.',
                        'Propagate failure or classify this exact bootstrap/platform boundary.'))
    return findings


def surface_findings(symbols, source_refs):
    findings = []
    std_aliases = collections.defaultdict(list)
    for s in symbols:
        if s.path.startswith('std/') and s.wrapper:
            std_aliases[s.wrapper].append(s)
        legacy = set(s.name.lower().split('_')) & {'legacy', 'deprecated', 'compat', 'obsolete'}
        if legacy and s.kind == 'def':
            findings.append(make_finding('STRUCT_COMPAT_RESIDUE', [s],
                {'callers': sorted(source_refs.get(s.name, set()) - {s.path}), 'public': s.public},
                'The declaration advertises a retained historical compatibility surface.',
                'Check documented callers and migration requirements before retiring the surface.', 'candidate', False))
        if s.kind == 'axiom' and s.name.startswith('prim_') and not source_refs.get(s.name, set()) - {s.path}:
            findings.append(make_finding('STRUCT_UNUSED_RUNTIME_PRIMITIVE', [s],
                {'external_api': True, 'incoming_files': []},
                'No repository consumer names this exported host primitive.',
                'Audit runtime dispatch and external API compatibility before removal.', 'candidate', False))
        if s.wrapper and s.public and legacy:
            rule = 'STRUCT_STDLIB_ALIAS' if s.path.startswith('std/') else 'STRUCT_REDUNDANT_ALIAS'
            findings.append(make_finding(rule, [s], {'target': s.wrapper, 'external_api': True},
                'An externally visible adapter forwards arguments unchanged.',
                'Preserve stable API adapters; share their implementation and review undocumented aliases.', 'candidate', False))
        if s.tree is not None:
            for node in ast.walk(s.tree):
                if not isinstance(node, ast.Call) or ast_name(node.func) not in {'os.getenv', 'os.environ.get'}:
                    continue
                if len(node.args) < 2 or not isinstance(node.args[1], ast.Call):
                    continue
                other = node.args[1]
                if ast_name(other.func) not in {'os.getenv', 'os.environ.get'} or not other.args:
                    continue
                if all(isinstance(x, ast.Constant) and isinstance(x.value, str) for x in [node.args[0], other.args[0]]):
                    findings.append(make_finding('STRUCT_CONFIG_ALIAS_CHAIN', [s],
                        {'line': node.lineno, 'knobs': [node.args[0].value, other.args[0].value]},
                        'Two environment names participate in one default chain.',
                        'Check whether these are supported overrides or obsolete independent knobs.', 'candidate', False))
        elif s.language == 'sh' and s.kind == 'script':
            for lexeme in s.tokens:
                chain = re.findall(r'\$\{([A-Za-z_][A-Za-z_0-9]*):-\$\{([A-Za-z_][A-Za-z_0-9]*)', lexeme)
                for knobs in chain:
                    findings.append(make_finding('STRUCT_CONFIG_ALIAS_CHAIN', [s], {'knobs': list(knobs)},
                        'Two environment names participate in one shell default chain.',
                        'Keep documented overrides and remove stale aliases with a migration note.', 'candidate', False))
        if s.language == 'c':
            dispatch = collections.defaultdict(list)
            for i, lexeme in enumerate(s.tokens):
                if lexeme != 'strcmp' or i + 6 >= len(s.tokens) or s.tokens[i + 3] != ',':
                    continue
                label = s.tokens[i + 4]
                end = next((j for j in range(i + 5, len(s.tokens)) if s.tokens[j] in {'else', ';'}), len(s.tokens))
                arm = s.tokens[i + 5:end]
                if 'ouro_clos' in arm:
                    at = arm.index('ouro_clos')
                    if at + 2 < len(arm):
                        dispatch[arm[at + 2]].append(label)
            aliases = {target: names for target, names in sorted(dispatch.items()) if len(names) > 1}
            if aliases:
                findings.append(make_finding('STRUCT_REDUNDANT_RUNTIME_PRIMITIVE', [s], {'dispatch_aliases': aliases},
                    'Multiple exported runtime spellings select the same host implementation.',
                    'Check ABI users and preserve documented aliases; keep a single implementation.', 'candidate', False))
            policy = [t for t in s.tokens if t.startswith('"') and any(landmark in t for landmark in ['Ouro.seal', 'Ouro.lock', 'ouro.repo-gate', 'ouro.ci-gate'])]
            if policy and s.path.startswith('runtime/'):
                findings.append(make_finding('STRUCT_POLICY_IN_RUNTIME', [s], {'project_policy_literals': sorted(set(policy))},
                    'A host runtime operation depends on a repository or package policy format.',
                    'Keep host integration here and move package/gate interpretation to its Ouro owner.', 'candidate', False))
    for target, group in sorted(std_aliases.items()):
        if len(group) > 1:
            findings.append(make_finding('STRUCT_STDLIB_ALIAS', group, {'target': target},
                'Several public adapters forward to the same operation.',
                'Review API roles and retain documented compatibility names without copying implementation.', 'candidate', False))
    return findings


def dead_findings(symbols, source_refs):
    referrers = collections.defaultdict(set)
    for s in symbols:
        for ref in s.refs:
            referrers[ref].add(s.key)
    by_name, by_path = symbol_index(symbols)
    private_members = {}
    for symbol in symbols:
        if symbol.module_private and symbol.kind in {"inductive", "record"}:
            members = tuple(_ouro_member_names(symbol))
            private_members[symbol.key] = members
            for name in members:
                by_path[symbol.path].setdefault(name, symbol)
    reachable = set()
    pending = [s for s in symbols if s.public or (not s.module_private and source_refs.get(s.name, set()) - {s.path})]
    while pending:
        current = pending.pop()
        if current.key in reachable:
            continue
        reachable.add(current.key)
        for ref in current.refs:
            local = by_path[current.path].get(ref)
            pending.extend([local] if local else by_name.get(ref, []))
    findings = []
    for s in symbols:
        if s.public or s.kind == "script" or s.language not in {"py", "ouro", "c"}:
            continue
        if s.key in reachable:
            continue
        if s.kind not in {"def", "inductive", "record", "type", 'mode', 'config'}:
            continue
        rule = {'def': 'STRUCT_UNUSED_DEF', 'mode': 'STRUCT_UNUSED_MODE', 'config': 'STRUCT_UNUSED_CONFIG'}.get(s.kind, 'STRUCT_UNUSED_TYPE')
        internal = s.language != "ouro" or s.path.startswith(("compiler/", "runtime/", "tools/")) or s.name.startswith("_")
        if not internal:
            continue  # externally checkable examples do not declare privacy
        incoming = sorted({key for name in (s.name, *private_members.get(s.key, ())) for key in referrers.get(name, ())
                           if key != s.key and (not s.module_private or key.rsplit("#", 1)[0] == s.path)})
        findings.append(make_finding(rule, [s], {"incoming_references": incoming, "visibility": "internal", "self_recursion_is_not_a_root": True},
            "No public, protocol, top-level or external repository reference reaches this internal declaration.",
            "Confirm no external protocol root is missing, then remove the definition and its private dependency tail.",
            "high" if internal else "candidate", internal))
    return findings


def orphan_findings(symbols, sources, source_refs):
    _, by_path = symbol_index(symbols)
    findings = []
    for path, declarations in sorted(by_path.items()):
        if not path.startswith(('scripts/', 'compiler/', 'runtime/', 'tools/')):
            continue
        stem = Path(path).stem
        # Inventories, CLI manifests and module imports are explicit external
        # roots. A public main/export is an externally consumable entry point.
        if source_refs.get(stem, set()) - {path} or any(s.public and s.kind not in {'module', 'script'} for s in declarations.values()):
            continue
        source = sources[path]
        if '__name__' in source or not declarations:
            continue
        representative = next(iter(declarations.values()))
        rule = 'STRUCT_UNUSED_SCRIPT' if path.endswith(('.py', '.sh')) else 'STRUCT_UNUSED_MODULE'
        findings.append(make_finding(rule, [representative], {'module': path, 'incoming_files': []},
            'The repository has no named file consumer or declared public entry point for this module.',
            'Check dynamic loading and CLI roots, then delete the orphan or declare its actual entry point.', 'candidate', False))
    return findings


def unreachable_findings(symbols):
    findings = []
    for s in symbols:
        if s.language == 'ouro':
            tokens = s.tokens
            if any(tokens[i] == 'match' and tokens[i + 1] in ('True', 'False') and tokens[i + 2] == 'with'
                   for i in range(len(tokens) - 2)):
                findings.append(make_finding('STRUCT_UNREACHABLE_BRANCH', [s], {'condition': 'literal Boolean match'},
                    'A literal Boolean scrutinee fixes the selected branch.',
                    'Replace the match with its selected expression.'))
        if s.tree is None:
            continue
        for node in ast.walk(s.tree):
            if isinstance(node, ast.If) and isinstance(node.test, ast.Constant) and isinstance(node.test.value, bool):
                findings.append(make_finding("STRUCT_UNREACHABLE_BRANCH", [s],
                    {"line": node.lineno, "condition": node.test.value}, "A literal condition makes a branch unreachable.",
                    "Remove the unreachable branch after checking supported feature/platform modes."))
    return findings


def classify(findings, symbols):
    issues, used = [], set()
    by_members = {}
    for finding in findings:
        by_members.setdefault((finding["rule_id"], frozenset(finding["members"])), []).append(finding)
    for s in symbols:
        for index, mark in enumerate(s.classifications):
            if not isinstance(mark, dict) or set(mark) != {"rule", "category", "related", "reason"} or mark.get("rule") not in RULES or mark.get("category") not in CATEGORIES or not isinstance(mark.get("reason"), str) or len(mark["reason"].strip()) < 24 or not isinstance(mark.get("related"), list):
                issues.append(f"{s.key}: invalid local structural classification")
                continue
            if any(not isinstance(x, str) or "#" not in x or "*" in x for x in mark["related"]):
                issues.append(f"{s.key}: related members must be exact path#symbol names")
                continue
            matches = by_members.get((mark["rule"], frozenset({s.key, *mark["related"]})), ())
            for f in matches:
                if f["classification"] is not None:
                    issues.append(f"{s.key}: duplicate classification for {f['id']}")
                f["classification"] = {"category": mark["category"], "reason": mark["reason"], "at": s.key}
                used.add((s.key, index))
            if (s.key, index) not in used:
                issues.append(f"{s.key}: stale classification for {mark['rule']}")
    return issues


def _is_within_directory(resolved_path: Path, directory: Path) -> bool:
    return resolved_path.is_relative_to(directory) or resolved_path.is_relative_to(directory.resolve())


def inventory(root):
    result = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"], cwd=root,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
    if result.returncode:
        raise ValueError("git source inventory failed: " + result.stderr.decode(errors="replace"))
    paths = sorted(set(x for x in result.stdout.decode().split("\0") if x))
    if not paths:
        raise ValueError("empty repository inventory")
    for path in paths:
        full = root / path
        resolved = None if full.is_symlink() or not full.is_file() else full.resolve()
        if resolved is None or not _is_within_directory(resolved, root):
            raise ValueError(f"required tracked/source input missing or unsafe: {path}")
    return paths


def boundaries(root, paths):
    result = {}
    known_paths = set(paths)
    generated = root / "docs/generated_artifact_hashes.sha256"
    if generated.is_file():
        for line in generated.read_text().splitlines():
            expected, path = line.split()
            if path not in known_paths or hashlib.sha256((root / path).read_bytes()).hexdigest() != expected:
                raise ValueError(f"generated source missing or stale: {path}")
            result[path] = {"kind": "generated-artifact", "owner": "docs/generated_artifact_hashes.sha256"}
    for manifest_path in ("tests/analyze/manifest.json", "quality/fixtures/manifest.json",
                          "tests/clippy_semantic/cases.json"):
        file = root / manifest_path
        if not file.is_file():
            continue
        parent = file.parent

        def visit(value, parent=parent, manifest_path=manifest_path):
            if isinstance(value, dict):
                if "scope" in value:
                    local = (parent / value['scope']).resolve()
                    if not _is_within_directory(local, parent):
                        raise ValueError('fixture scope escapes its harness: ' + manifest_path)
                    try:
                        relative = local.relative_to(root)
                    except ValueError:
                        relative = local.relative_to(root.resolve())
                    scope = relative.as_posix()
                    prefix = scope + "/"
                    for path in paths:
                        if path == scope or path.startswith(prefix):
                            result[path] = {"kind": "fixture-input", "owner": manifest_path}
                if "path" in value:
                    path = value["path"]
                    if not isinstance(path, str) or not path:
                        raise ValueError('invalid fixture path: ' + manifest_path)
                    if not _is_within_directory((root / path).resolve(), parent):
                        raise ValueError('fixture path escapes its harness: ' + manifest_path)
                    if path not in known_paths:
                        raise ValueError('required fixture missing from inventory: ' + path)
                    result[path] = {"kind": "fixture-input", "owner": manifest_path}
                for child in value.values():
                    visit(child)
            elif isinstance(value, list):
                for child in value:
                    visit(child)
        visit(json.loads(file.read_text()))
    lex_manifest = "quality/fixtures/structural_lex/manifest.json"
    if (root / lex_manifest).is_file():
        from structural_lex_parity import load_cases

        for case in load_cases((root / lex_manifest).parent):
            path = (Path(lex_manifest).parent / case["file"]).as_posix()
            if path not in known_paths:
                raise ValueError("required lex fixture missing from inventory: " + path)
            result[path] = {"kind": "fixture-input", "owner": lex_manifest,
                            "expected_lex_error": case["error"]}
    return result


def encoded_symbol_names(tokens):
    """Collect ASCII identifiers encoded as byte strings or numeric lists."""
    names = set()
    for index, token in enumerate(tokens):
        if token.value.startswith('b"'):
            name = re.sub(r'\\x([0-9A-Fa-f]{2})', lambda match: chr(int(match[1], 16)), token.value[2:-1])
            if IDENT.fullmatch(name):
                names.add(name)
            continue
        if token.value != '[':
            continue
        codes = []
        cursor = index + 1
        while cursor < len(tokens) and tokens[cursor].value.isdecimal():
            code = int(tokens[cursor].value)
            if code > 127:
                break
            codes.append(code)
            cursor += 1
            if cursor >= len(tokens):
                break
            if tokens[cursor].value == ']':
                name = ''.join(chr(code) for code in codes)
                if IDENT.fullmatch(name):
                    names.add(name)
                break
            if tokens[cursor].value != ',':
                break
            cursor += 1
    return names


def _managed_runtime_lookups(symbols, source, path):
    if any(s.name == "managed_runtime_symbol" for s in symbols):
        return set()
    uses = [s for s in symbols if "managed_runtime_symbol" in s.refs]
    if not uses or "compiler/native/managed_runtime_symbols.ouro" not in quoted_import_targets(source, path):
        return set()
    return {arg[1:-1] for symbol in uses for name, arg in pairwise(symbol.tokens)
            if name == "managed_runtime_symbol" and arg.startswith('"') and arg.endswith('"') and IDENT.fullmatch(arg[1:-1])}


def _top_level_symbol_references(symbols, tokens):
    pending = {symbol.name for symbol in symbols}
    exposed = set()
    if not pending:
        return exposed
    spans = iter(sorted((symbol.line, symbol.end) for symbol in symbols))
    span = next(spans, None)
    covered_until = 0
    # The lexer emits tokens in line order. Declaration spans may overlap.
    for token in tokens:
        if token.value not in pending:
            continue
        while span is not None and span[0] <= token.line:
            covered_until = max(covered_until, span[1])
            span = next(spans, None)
        if token.line > covered_until:
            pending.remove(token.value)
            exposed.add(token.value)
    return exposed


def analyze(root, *, supplied=None):
    # Bootstrap imports the lexer from a smaller frozen helper set.
    from structural_quality_python_work import structural_python_work_analysis

    paths = sorted(supplied) if supplied is not None else inventory(root)
    bounds = {} if supplied is not None else boundaries(root, paths)
    symbols, file_rows, source_refs, issues, sources = [], [], collections.defaultdict(set), [], {}
    python_bindings = {}
    runtime_lookups = set()
    work_findings = []
    for path in paths:
        suffix = Path(path).suffix
        data = supplied[path] if supplied is not None else (root / path).read_bytes()
        source = data if isinstance(data, str) else data.decode("utf-8", errors="strict") if suffix in SOURCE_SUFFIXES or suffix in {".json", ".md", ".yml", ".yaml", ".seal", ".tsv"} else ""
        if suffix not in SOURCE_SUFFIXES:
            # Explicit strings in configs/docs/generated inputs can be dynamic
            # command/ABI roots. Comments inside source are not callers.
            for word in set(WORD.findall(source)):
                source_refs[word].add(path)
            continue
        boundary = bounds.get(path)
        if boundary and boundary["kind"] == "generated-artifact":
            for word in set(WORD.findall(source)):
                source_refs[word].add(path)
            file_rows.append({"path": path, "language": suffix[1:], "symbols": 0, "boundary": boundary})
            continue
        try:
            sources[path] = source
            if suffix == ".py":
                found, tree = python_symbols(path, source)
                if boundary:
                    comment_tokens = tokenize.generate_tokens(io.StringIO(source).readline)
                else:
                    findings, comment_tokens = structural_python_work_analysis(path, source, tree=tree)
                    work_findings.extend(findings)
                comments = [(t.start[0], t.string) for t in comment_tokens if t.type == tokenize.COMMENT]
                strings, refs = [], set()
                for node in ast.walk(tree):
                    if isinstance(node, ast.Constant) and isinstance(node.value, str):
                        strings.append(node.value)
                    elif isinstance(node, ast.Name):
                        refs.add(node.id)
                    elif isinstance(node, ast.Attribute):
                        refs.add(node.attr)
                python_bindings[path] = _python_owner_bindings(path, tree.body)
            else:
                found, tokens, comments = lexical_symbols(path, source)
                strings = [t.value for t in tokens if t.value.startswith(('"', "'"))]
                refs = set(t.value for t in tokens if IDENT.fullmatch(t.value))
                if suffix == '.ouro':
                    refs.update(encoded_symbol_names(tokens))
                    if path.startswith("compiler/native/") and "managed_runtime_symbol" in refs and not boundary:
                        runtime_lookups.update(_managed_runtime_lookups(found, source, path))
                # Macro tables and top-level dispatch glue are references too;
                # their identifiers must not be confused with declarations.
                exposed = _top_level_symbol_references(found, tokens)
                for s in found:
                    if s.name in exposed:
                        s.public = True
            if boundary and boundary.get("expected_lex_error"):
                issues.append(f"{path}: negative lex fixture unexpectedly accepted")
            if sum(MARKER in comment for _, comment in comments) != sum(len(s.classifications) for s in found):
                issues.append(f'{path}: every structural classification must attach to exactly one declaration')
            literal_words = set(WORD.findall("\n".join(strings)))
            for s in found:
                if s.name in literal_words and not s.module_private:
                    s.public = True
            for word in refs | literal_words:
                source_refs[word].add(path)
            # Isolated fixture programs are data consumed by a named harness,
            # not competing production ownership. They still get lexed/parsed.
            file_rows.append({"path": path, "language": suffix[1:], "symbols": len(found), "boundary": boundary})
            if not boundary:
                symbols.extend(found)
        except (ValueError, SyntaxError, RecursionError, tokenize.TokenError) as exc:
            sources.pop(path, None)
            if boundary and boundary.get("expected_lex_error") and isinstance(exc, ValueError):
                file_rows.append({"path": path, "language": suffix[1:], "symbols": 0,
                                  "boundary": boundary})
            else:
                issues.append(f"{path}: incomplete structural extraction: {exc}")
    for symbol in symbols:
        if symbol.path.startswith("runtime/") and symbol.language == "ouro" and symbol.name in runtime_lookups:
            symbol.public = True
    fingerprints = owned_fingerprints(symbols, sources, python_bindings=python_bindings)
    clones = clone_findings(symbols, fingerprints)
    by_name, by_path = symbol_index(symbols)
    findings = [*clones, *work_findings, *semantic_findings(symbols, clones),
                *wrapper_findings(symbols, by_name, by_path), *dead_findings(symbols, source_refs),
                *fallback_findings(symbols), *unreachable_findings(symbols),
                *near_findings(symbols, fingerprints), *surface_findings(symbols, source_refs),
                *orphan_findings(symbols, sources, source_refs)]
    unique = {}
    for finding in findings:
        if finding['id'] in unique:
            first = unique[finding['id']]
            first['evidence'].setdefault('additional_instances', []).append(finding['evidence'])
        else:
            unique[finding['id']] = finding
    findings = list(unique.values())
    issues.extend(classify(findings, symbols))
    findings.sort(key=lambda f: (f["path"], f["line"], f["rule_id"], f["id"]))
    blocking = sum(f["severity"] == "error" and f["classification"] is None for f in findings)
    return {"kind": KIND, "complete": not issues, "pass": not issues and not blocking,
            "files_scanned": len(file_rows), "symbols_scanned": len(symbols),
            "clone_groups": len(clones), "actionable_findings": blocking,
            "intentional_cases": sum(f["classification"] is not None for f in findings),
            "informational_candidates": sum(f["severity"] == "info" and f["classification"] is None for f in findings),
            "inventory_digest": digest(paths), "files": file_rows, "findings": findings,
            "issues": sorted(issues)}


def validate_report(report):
    """Reject malformed or internally inconsistent evidence before accepting it."""
    if not isinstance(report, dict) or report.get('kind') != KIND:
        raise ValueError('invalid structural report kind')
    for key in ['complete', 'pass']:
        if type(report.get(key)) is not bool:
            raise ValueError('invalid structural report flag: ' + key)
    for key in ['files_scanned', 'symbols_scanned', 'clone_groups', 'actionable_findings', 'intentional_cases', 'informational_candidates']:
        if type(report.get(key)) is not int or report[key] < 0:
            raise ValueError('invalid structural report count: ' + key)
    if not isinstance(report.get('files'), list) or not isinstance(report.get('findings'), list) or not isinstance(report.get('issues'), list):
        raise ValueError('invalid structural report collections')
    if report['files_scanned'] != len(report['files']):
        raise ValueError('structural source coverage count mismatch')
    paths = set()
    for row in report['files']:
        if not isinstance(row, dict) or not {'path', 'language', 'symbols', 'boundary'} <= row.keys():
            raise ValueError('malformed structural coverage row')
        path = row['path']
        if not isinstance(path, str) or path.startswith('/') or '..' in path.split('/') or path in paths:
            raise ValueError('unsafe or duplicate structural source path')
        if '.' + row['language'] not in SOURCE_SUFFIXES or type(row['symbols']) is not int or row['symbols'] < 0:
            raise ValueError('invalid structural language coverage')
        paths.add(path)
    if report['symbols_scanned'] != sum(row['symbols'] for row in report['files'] if not row['boundary']):
        raise ValueError('structural symbol coverage count mismatch')
    ids = set()
    for finding in report['findings']:
        required = {'id', 'rule_id', 'severity', 'confidence', 'path', 'line', 'symbol', 'related_paths', 'related_symbols',
                    'evidence', 'reason', 'suggestion', 'classification', 'members'}
        if not isinstance(finding, dict) or not required <= finding.keys():
            raise ValueError('malformed structural finding')
        if finding['rule_id'] not in RULES or finding['id'] in ids or finding['severity'] not in {'error', 'info'}:
            raise ValueError('unknown or duplicate structural finding')
        if finding['confidence'] not in {'high', 'medium', 'candidate'} or not isinstance(finding['evidence'], dict):
            raise ValueError('malformed structural evidence')
        if finding['path'] not in paths or type(finding['line']) is not int or finding['line'] < 1:
            raise ValueError('invalid structural finding location')
        for key in ['id', 'symbol', 'reason', 'suggestion']:
            if not isinstance(finding[key], str) or not finding[key]:
                raise ValueError('invalid structural finding text')
        for key in ['related_paths', 'related_symbols', 'members']:
            if not isinstance(finding[key], list) or any(not isinstance(value, str) for value in finding[key]):
                raise ValueError('invalid related structural symbols')
        classification = finding['classification']
        if classification is not None and (not isinstance(classification, dict) or classification.get('category') not in CATEGORIES
                                           or not isinstance(classification.get('reason'), str) or classification.get('at') not in finding['members']):
            raise ValueError('invalid structural classification evidence')
        ids.add(finding['id'])
    blocking = sum(f['severity'] == 'error' and f['classification'] is None for f in report['findings'])
    if report['actionable_findings'] != blocking or report['intentional_cases'] != sum(f['classification'] is not None for f in report['findings']):
        raise ValueError('structural finding count mismatch')
    if report['clone_groups'] != sum(f['rule_id'] == 'STRUCT_DUPLICATE_IMPLEMENTATION' for f in report['findings']):
        raise ValueError('structural clone group count mismatch')
    if report['informational_candidates'] != sum(f['severity'] == 'info' and f['classification'] is None for f in report['findings']):
        raise ValueError('structural candidate count mismatch')
    if report['pass'] != (report['complete'] and not report['issues'] and not blocking):
        raise ValueError('inconsistent structural gate verdict')


def run(root, report_path):
    try:
        report = analyze(root)
        validate_report(report)
    except (OSError, ValueError, RecursionError) as exc:
        report = {"kind": KIND, "complete": False, "pass": False, "actionable_findings": 0,
                  "files_scanned": 0, "symbols_scanned": 0, "clone_groups": 0, "intentional_cases": 0,
                  "informational_candidates": 0, "files": [], "findings": [], "issues": [str(exc)]}
    write_json_atomic(report_path, report)
    saved = json.loads(report_path.read_text(encoding='utf-8'))
    validate_report(saved)
    if saved != report:
        raise ValueError('structural report changed during publication')
    for finding in report["findings"]:
        if finding["severity"] != "error" or finding["classification"]:
            continue
        print(f"{finding['rule_id']} {finding['path']}:{finding['line']} {finding['symbol']}")
        print("  " + finding["reason"])
        print("  related: " + ", ".join(finding["related_symbols"][:8]))
        print("  " + finding["suggestion"])
    for issue in report["issues"]:
        print("STRUCT_SCAN_INCOMPLETE " + issue, file=sys.stderr)
    print(f"STRUCTURAL_QUALITY {'PASS' if report['pass'] else 'FAIL'} blocking={report['actionable_findings']} "
          f"intentional={report.get('intentional_cases', 0)} candidates={report.get('informational_candidates', 0)} report={report_path}")
    return 0 if report["pass"] else 1
