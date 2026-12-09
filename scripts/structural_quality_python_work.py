"""Expression work evidence owned by the existing Python structural analyzer.

Only literal-list concatenation is an automatic rewrite. Type annotations and
stable-looking names establish candidates, never purity or runtime equivalence.
"""
from __future__ import annotations

import ast
import hashlib
import io
import tokenize
from collections import Counter
from dataclasses import dataclass

from structural_quality_legacy import PYTHON_WORK_RULES

_SCANS = {"count", "find", "rfind", "index", "rindex", "split", "rsplit",
          "splitlines", "encode", "decode", "lower", "upper", "casefold",
          "strip", "lstrip", "rstrip", "replace"}
_TYPES = {"str", "bytes", "int", "float", "bool", "list", "tuple", "set", "dict"}
_SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)
_COMPREHENSIONS = (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)


def _scope_nodes(node):
    """Nested lexical scopes do not contribute local type facts."""
    pending = list(reversed(node.body)) if hasattr(node, "body") and isinstance(node.body, list) else [node]
    while pending:
        current = pending.pop()
        yield current
        if isinstance(current, _SCOPES):
            continue
        pending.extend(reversed(list(ast.iter_child_nodes(current))))


def _annotation(node):
    if isinstance(node, ast.Subscript):
        node = node.value
    return node.id if isinstance(node, ast.Name) and node.id in _TYPES else ""


def _inferred_type(node, facts):
    if isinstance(node, ast.Constant):
        return type(node.value).__name__
    if isinstance(node, (ast.List, ast.Tuple, ast.Set, ast.Dict)):
        return type(node).__name__.lower()
    if isinstance(node, ast.Name):
        return facts.get(node.id, ("", 0))[0]
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
        receiver = _inferred_type(node.func.value, facts)
        if receiver == "str" and node.func.attr == "encode":
            return "bytes"
        if receiver == "bytes" and node.func.attr == "decode":
            return "str"
    return ""


def _scope_facts(node):
    nodes = list(_scope_nodes(node))
    writes = Counter(part.id for part in nodes if isinstance(part, ast.Name)
                     and isinstance(part.ctx, (ast.Store, ast.Del)))
    escaped = {name for part in ast.walk(node) if isinstance(part, (ast.Global, ast.Nonlocal))
               for name in part.names}
    facts = {}
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        arguments = [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs]
        for argument in arguments:
            kind = _annotation(argument.annotation)
            if kind and not writes[argument.arg] and argument.arg not in escaped:
                facts[argument.arg] = (kind, node.lineno)
    for part in nodes:
        if isinstance(part, ast.Assign) and len(part.targets) == 1:
            target, value, annotation = part.targets[0], part.value, None
        elif isinstance(part, ast.AnnAssign):
            target, value, annotation = part.target, part.value, part.annotation
        else:
            continue
        if isinstance(target, ast.Name) and writes[target.id] == 1 and target.id not in escaped:
            kind = _inferred_type(value, facts) or _annotation(annotation)
            if kind:
                facts[target.id] = (kind, part.lineno)
    return facts


def _names(node):
    return {part.id for part in ast.walk(node) if isinstance(part, ast.Name)}


def _bound_names(node):
    result = set()
    for part in ast.walk(node):
        if isinstance(part, ast.Name) and isinstance(part.ctx, (ast.Store, ast.Del)):
            result.add(part.id)
        elif isinstance(part, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            result.add(part.name)
        elif isinstance(part, ast.arg):
            result.add(part.arg)
        elif isinstance(part, (ast.Import, ast.ImportFrom)):
            result.update(alias.asname or alias.name.split(".")[0] for alias in part.names)
        elif isinstance(part, ast.ExceptHandler) and part.name:
            result.add(part.name)
    return result


def _aliases(node):
    parents = {}

    def root(name):
        while parents.get(name, name) != name:
            name = parents[name]
        return name

    for part in _scope_nodes(node):
        if isinstance(part, ast.Assign) and isinstance(part.value, ast.Name):
            for target in part.targets:
                if isinstance(target, ast.Name):
                    parents[root(target.id)] = root(part.value.id)
    return {name: root(name) for name in parents}


def _mutations(node):
    result = set()
    for part in ast.walk(node):
        if isinstance(part, (ast.Subscript, ast.Attribute)) and isinstance(part.ctx, (ast.Store, ast.Del)):
            value = part.value
            while isinstance(value, (ast.Subscript, ast.Attribute)):
                value = value.value
            if isinstance(value, ast.Name):
                result.add(value.id)
        elif isinstance(part, ast.Call):
            if isinstance(part.func, ast.Attribute) and isinstance(part.func.value, ast.Name):
                result.add(part.func.value.id)
            if not (isinstance(part.func, ast.Name) and part.func.id in {"list", "tuple", "set", "dict", "len"}):
                result.update(argument.id for argument in part.args if isinstance(argument, ast.Name))
                result.update(keyword.value.id for keyword in part.keywords if isinstance(keyword.value, ast.Name))
    return frozenset(result)


@dataclass(frozen=True)
class _Loop:
    node: ast.AST
    bound: frozenset[str]
    written: frozenset[str]
    mutated: frozenset[str]


class _WorkAnalyzer(ast.NodeVisitor):
    def __init__(self, path, source, tree):
        self.path, self.source, self.tree = path, source, tree
        self.findings = []
        self.facts, self.loops, self.symbol = _scope_facts(tree), [], "<module>"
        self.aliases = _aliases(tree)
        self.parents = {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}
        self.bound = _bound_names(tree)
        self.dynamic = any((isinstance(node, ast.ImportFrom) and any(a.name == "*" for a in node.names))
                           or (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                           and node.func.id in {"exec", "eval", "globals", "locals"})
                           for node in ast.walk(tree))
        self.lines = source.splitlines(keepends=True)
        self.starts = [0]
        for line in self.lines:
            self.starts.append(self.starts[-1] + len(line))
        self.comments = [token for token in tokenize.generate_tokens(io.StringIO(source).readline)
                         if token.type == tokenize.COMMENT]

    def _offset(self, line, byte_column):
        prefix = self.lines[line - 1].encode("utf-8")[:byte_column].decode("utf-8")
        return self.starts[line - 1] + len(prefix)

    def _fstring_text_unchanged(self, node, start, end, replacement):
        enclosing = None
        parent = self.parents.get(node)
        # An outer debug field can display the source of a nested f-string.
        while parent is not None:
            if isinstance(parent, ast.JoinedStr):
                enclosing = parent
            parent = self.parents.get(parent)
        if enclosing is None:
            return True
        if replacement is None:
            return False

        left = self._offset(enclosing.lineno, enclosing.col_offset)
        right = self._offset(enclosing.end_lineno, enclosing.end_col_offset)
        if not left <= start < end <= right:
            return False
        candidate = self.source[left:start] + replacement + self.source[end:right]
        try:
            parsed = ast.parse("(" + candidate + ")", mode="eval").body
        except (SyntaxError, RecursionError):
            return False

        def literal_parts(tree):
            return [tuple(value.value for value in part.values if isinstance(value, ast.Constant))
                    for part in ast.walk(tree) if isinstance(part, ast.JoinedStr)]

        return literal_parts(enclosing) == literal_parts(parsed)

    def _record(self, rule, node, description, evidence, before, after, applicability, suggestion,
                confidence="HIGH CONFIDENCE"):
        finding = {
            "rule_id": rule, "category": PYTHON_WORK_RULES[rule], "file": self.path,
            "line": node.lineno, "end_line": node.end_lineno,
            "column": node.col_offset + 1, "end_column": node.end_col_offset + 1,
            "snippet": ast.get_source_segment(self.source, node) or "",
            "symbol": self.symbol, "description": description, "evidence": evidence,
            "complexity_before": before, "complexity_after": after,
            "applicability": applicability, "potential_effect": "Unmeasured; workload and runtime determine elapsed-time benefit.",
            "suggestion": suggestion, "tests": ["Check empty inputs, ordering, exceptions, mutation and aliases before changing this site."],
            "confidence": confidence, "provenance": ["python-ast", "structural-quality"],
        }
        self.findings.append(finding)
        return finding

    def _pure_argument(self, node):
        if isinstance(node, ast.Constant):
            return True
        if isinstance(node, ast.Name):
            return self.facts.get(node.id, ("", 0))[0] in {"str", "bytes", "int", "float", "bool", "tuple"}
        return isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)) and isinstance(node.operand, ast.Constant)

    def _repeats(self, node, loop):
        parent = node
        while parent is not loop.node:
            parent = self.parents.get(parent)
            if parent is None or isinstance(parent, ast.Return):
                return False
        return True

    def _stable_loop(self, names, node):
        for loop in reversed(self.loops):
            if not names & (loop.bound | loop.written) and self._repeats(node, loop):
                return loop
        return None

    def _mutated(self, loop, name):
        root = self.aliases.get(name, name)
        return any(self.aliases.get(value, value) == root for value in loop.mutated)

    def visit_FunctionDef(self, node):
        previous = self.facts, self.loops, self.symbol, self.aliases
        self.facts, self.loops, self.symbol = _scope_facts(node), [], node.name
        self.aliases = _aliases(node)
        for statement in node.body:
            self.visit(statement)
        self.facts, self.loops, self.symbol, self.aliases = previous

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_ClassDef(self, node):
        previous = self.facts, self.loops, self.symbol, self.aliases
        self.facts, self.loops, self.symbol = {}, [], node.name
        self.aliases = {}
        for statement in node.body:
            self.visit(statement)
        self.facts, self.loops, self.symbol, self.aliases = previous

    def visit_Lambda(self, node):
        # Unknown argument types and late binding do not establish loop facts.
        previous = self.facts, self.loops
        self.facts, self.loops = {}, []
        self.visit(node.body)
        self.facts, self.loops = previous

    def visit_For(self, node):
        self.visit(node.iter)
        frame = _Loop(node, frozenset(_names(node.target)), frozenset(_bound_names(node)), _mutations(node))
        self.loops.append(frame)
        for statement in node.body:
            self.visit(statement)
        self.loops.pop()
        for statement in node.orelse:
            self.visit(statement)

    visit_AsyncFor = visit_For

    def visit_While(self, node):
        self.loops.append(_Loop(node, frozenset(), frozenset(_bound_names(node)), _mutations(node)))
        self.visit(node.test)
        for statement in node.body:
            self.visit(statement)
        self.loops.pop()
        for statement in node.orelse:
            self.visit(statement)

    def _comprehension(self, node):
        previous = len(self.loops)
        for generator in node.generators:
            self.visit(generator.iter)
            bound = _names(generator.target)
            self.loops.append(_Loop(node, frozenset(bound), frozenset(_bound_names(node)), _mutations(node)))
            for condition in generator.ifs:
                self.visit(condition)
        if isinstance(node, ast.DictComp):
            self.visit(node.key)
            self.visit(node.value)
        else:
            self.visit(node.elt)
        del self.loops[previous:]

    visit_ListComp = _comprehension
    visit_SetComp = _comprehension
    visit_DictComp = _comprehension
    visit_GeneratorExp = _comprehension

    def visit_Call(self, node):
        function = node.func
        if (self.loops and isinstance(function, ast.Attribute) and function.attr in _SCANS
                and isinstance(function.value, ast.Name)
                and self.facts.get(function.value.id, ("", 0))[0] in {"str", "bytes"}
                and self.facts[function.value.id][1] < node.lineno
                and all(self._pure_argument(arg) for arg in node.args)
                and all(keyword.arg is not None and self._pure_argument(keyword.value) for keyword in node.keywords)):
            loop = self._stable_loop(_names(node), node)
            if loop is not None:
                self._record("STRUCT_PY_LOOP_INVARIANT_SCAN", node,
                    "A text scan or normalization has loop-independent inputs and is repeated on the execution path.",
                    [f"AST call {function.value.id}.{function.attr} occurs in a loop at line {loop.node.lineno}.",
                     "A local declaration or annotation provides a str/bytes candidate; its name and arguments are not rebound in that loop.",
                     "Annotations do not prove exact runtime type, purity, execution frequency or freedom from closure mutation."],
                    "O(k * n) scanned bytes/characters for k executions over n-sized input",
                    "O(n + k) if one result can be reused within its valid lifetime",
                    ["Verify exact immutable str/bytes behavior, stable inputs and absence of overridden methods or nonlocal mutation.",
                     "Retain the first-execution guard, short-circuit order, empty-input behavior and exception timing."],
                    "Reuse a local result at the first required execution; hoist only when the original path is guaranteed to execute.")
        self.generic_visit(node)

    def visit_Subscript(self, node):
        if (self.loops and isinstance(node.value, ast.Name) and isinstance(node.slice, ast.Slice)
                and (node.slice.lower is None or (isinstance(node.slice.lower, ast.Constant) and node.slice.lower.value == 0))
                and node.slice.step is None and node.slice.upper is not None
                and self.facts.get(node.value.id, ("", 0))[0] in {"str", "bytes", "list", "tuple"}
                and self.facts[node.value.id][1] < node.lineno):
            changing = _names(node.slice.upper)
            for loop in reversed(self.loops):
                if (changing & (loop.bound | loop.written) and node.value.id not in loop.bound | loop.written
                        and self._repeats(node, loop)
                        and (self.facts[node.value.id][0] in {"str", "bytes"} or not self._mutated(loop, node.value.id))):
                    self._record("STRUCT_PY_PREFIX_RESCAN", node,
                        "A loop repeatedly slices an already visited prefix of the same sequence.",
                        [f"Prefix slice upper bound depends on loop state at line {loop.node.lineno}.",
                         "The source name has a sequence type candidate and is not rebound in this loop.",
                         "Monotonicity, exact runtime types, alias mutation and consumer semantics still require contract review."],
                        "O(k * n) copied/visited elements in the worst case for k prefixes of length up to n",
                        "O(n + k) with a monotone cursor, or O(n) preprocessing plus O(k) indexed queries",
                        ["Establish monotone validated offsets or construct a reusable bounded prefix index.",
                         "Preserve ordering, encoding errors, ownership, aliasing and all validation boundaries."],
                        "Track the already consumed position and process only the next interval, or reuse a prefix summary.")
                    break
        self.generic_visit(node)

    def visit_Compare(self, node):
        if self.loops and not self.dynamic:
            for operator, container in zip(node.ops, node.comparators, strict=False):
                if not isinstance(operator, (ast.In, ast.NotIn)) or not isinstance(container, ast.Call):
                    continue
                if (not isinstance(container.func, ast.Name) or container.func.id not in {"list", "tuple", "set", "dict"}
                        or container.func.id in self.bound or len(container.args) != 1 or container.keywords
                        or not isinstance(container.args[0], ast.Name)):
                    continue
                source = container.args[0]
                if self.facts.get(source.id, ("", 0))[0] not in {"str", "bytes", "list", "tuple", "set", "dict"}:
                    continue
                loop = self._stable_loop({source.id}, node)
                if loop is None or self._mutated(loop, source.id):
                    continue
                self._record("STRUCT_PY_LOOP_CONTAINER_BUILD", container,
                    "A loop rebuilds a lookup container for each membership query.",
                    [f"AST membership constructs {container.func.id}({source.id}) inside a loop at line {loop.node.lineno}.",
                     "The constructor is not statically shadowed; its input has a collection type candidate and is not rebound.",
                     "Aliasing, iterator freshness, dynamic rebinding and user-defined hash/equality behavior remain unproved."],
                    "O(k * n) construction work for k queries over n items",
                    "O(n + k) expected with a reusable hash index; retain O(k * n) comparisons for ordered list/tuple membership",
                    ["Verify that the collection and key semantics stay fixed, including mutations through aliases or calls.",
                     "Preserve duplicates, ordering, equality/hash effects, errors and the zero-query path."],
                    "Build the required container once within the validated lifetime, or query an already suitable collection.")
        self.generic_visit(node)

    def visit_BinOp(self, node):
        if not isinstance(node.op, ast.Add):
            self.generic_visit(node)
            return
        pending, elements, lists = [node], [], 0
        while pending:
            part = pending.pop()
            if isinstance(part, ast.BinOp) and isinstance(part.op, ast.Add):
                pending.extend((part.right, part.left))
            elif isinstance(part, ast.List) and all(isinstance(value, ast.Constant) for value in part.elts):
                elements.extend(part.elts)
                lists += 1
            else:
                self.generic_visit(node)
                return
        if lists < 2:
            self.generic_visit(node)
            return
        start = self._offset(node.lineno, node.col_offset)
        end = self._offset(node.end_lineno, node.end_col_offset)
        has_comment = any(start <= self.starts[token.start[0] - 1] + token.start[1] < end for token in self.comments)
        replacement = None if has_comment else "[" + ", ".join(
            ast.get_source_segment(self.source, element) for element in elements) + "]"
        preserves_text = self._fstring_text_unchanged(node, start, end, replacement)
        applicability = [
            "Only closed list displays of scalar constants are eligible; comments inside the edit span prevent automatic rewriting.",
            "As with allocation-removing optimizations, resource-exhaustion and tracing/allocation-observer behavior are outside equivalence.",
        ]
        if not preserves_text:
            applicability.append("An enclosing f-string may display the original expression spelling. Its literal text must be preserved.")
        finding = self._record("STRUCT_PY_LITERAL_CONCAT", node,
            "Concatenating private literal lists allocates temporary lists and copies references unnecessarily.",
            ["Every operand is an exact built-in list display containing only immutable literal constants.",
             "No calls, name lookups, overloaded operators, starred expansion or escaping intermediate objects occur.",
             "The replacement constructs one fresh list with the same elements in the same order."],
            "Literal-list allocations plus copying at each concatenation",
            "One fresh list allocation; each literal element is inserted once",
            applicability,
            "Combine the literal operands into one list display." if preserves_text
            else "Preserve the f-string's visible text when considering a manual rewrite.",
            "PROVEN" if preserves_text else "HIGH CONFIDENCE")
        if preserves_text and replacement is not None:
            finding["safe_fix"] = {"start": start, "end": end, "expected": self.source[start:end],
                                   "replacement": replacement,
                                   "proof": "Closed exact list displays of immutable literal constants; one fresh result, same element identities and order, no observable intermediate references."}


def _python_work_and_comments(path, source, tree):
    parsed = ast.parse(source, filename=path) if tree is None else tree
    analyzer = _WorkAnalyzer(path, source, parsed)
    analyzer.visit(parsed)
    findings = sorted(analyzer.findings, key=lambda row: (row["line"], row["column"], row["rule_id"]))
    return findings, analyzer.comments


def python_redundant_work(path, source, *, tree=None):
    """Return precise work evidence; malformed Python propagates to the owner."""
    findings, _comments = _python_work_and_comments(path, source, tree)
    return findings


def structural_python_work_analysis(path, source, *, tree=None):
    findings, comments = _python_work_and_comments(path, source, tree)
    result = []
    for finding in findings:
        identity = f"{path}:{finding['line']}:{finding['column']}:{finding['rule_id']}"
        result.append({
            "id": hashlib.sha256(identity.encode()).hexdigest()[:20],
            "rule_id": finding["rule_id"], "category": finding["category"],
            "severity": "info", "confidence": "high", "path": path,
            "line": finding["line"], "symbol": finding["symbol"],
            "related_paths": [], "related_symbols": [],
            "members": [f"{path}#{finding['symbol']}"],
            "evidence": {"redundant_work": finding},
            "reason": finding["description"], "suggestion": finding["suggestion"], "classification": None,
        })
    return result, comments
