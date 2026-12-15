"""Source hints for a fast check before the compiler reports its verdict."""
from __future__ import annotations

from structural_quality import IDENT, RESERVED, Token, lex, pairs


def _name(word: str) -> bool:
    return bool(IDENT.fullmatch(word)) and word not in RESERVED


class _Terms:
    def __init__(self, tokens: list[Token]):
        self.words = [t.value for t in tokens]
        self.links = pairs(self.words)

    def at(self, pos: int) -> str:
        return self.words[pos] if 0 <= pos < len(self.words) else ""

    def atom_end(self, pos: int) -> int:
        word = self.at(pos)
        if word in {"(", "[", "{"} and pos in self.links:
            return self.links[pos] + 1
        if _name(word) or word[:1].isdigit() or word.startswith(('"', "'", 'b"', 'r#"')):
            return pos + 1
        return pos

    def parameters(self, start: int):
        while self.at(start) == "(" and start in self.links:
            stop = self.links[start]
            colon = start + 1
            while colon < stop and _name(self.at(colon)):
                colon += 1
            if colon == start + 1 or self.at(colon) != ":" or colon + 1 >= stop:
                break
            yield self.words[start + 1:colon], self.words[colon + 1:stop], stop + 1
            start = stop + 1

    def unpack(self, pos: int):
        if self.words[pos:pos + 2] != ["let", "("] or pos + 1 not in self.links:
            return None
        close = self.links[pos + 1]
        pattern = self.words[pos + 2:close]
        if len(pattern) < 3 or not all(_name(word) for word in pattern) or self.at(close + 1) != ":=":
            return None
        first = close + 2
        end = self.atom_end(first)
        while end > first and (following := self.atom_end(end)) > end:
            end = following
        if first == end or self.at(end) != "in":
            return None
        return pattern, first, end


def _pair_return(terms: _Terms, pos: int):
    name = terms.at(pos + 1)
    if not _name(name):
        return None
    params = list(terms.parameters(pos + 2))
    if not params or terms.at(params[-1][2]) != ":=":
        return None
    pair_parameters = {p for names, typ, _ in params if typ[0] == "Pair" for p in names}
    destruct = terms.unpack(params[-1][2] + 1)
    if not destruct or terms.at(destruct[1]) not in pair_parameters or destruct[2] != destruct[1] + 1:
        return None
    while destruct and destruct[0][0] == "MkPair":
        body = destruct[2] + 1
        if terms.at(body) == "MkPair":
            return pos + 1, f"Add an explicit pair return type to local function '{name}'."
        destruct = terms.unpack(body)
    return None


def _field_test(terms: _Terms, pos: int, constructors: set[str]):
    destruct = terms.unpack(pos)
    if not destruct:
        return None
    pattern, first, end = destruct
    if end == first + 1 and pattern[0] not in constructors:
        return None
    # branch_binder_pairs gives the final field a separate family hint.
    fields = set(pattern[1:-1]) - {"_"}
    body = end + 1
    if terms.at(body) == "match" and terms.words[body + 2:body + 4] == ["with", "|"]:
        body += 4
        if not _name(terms.at(body)):
            return None
        body += 1
        while _name(terms.at(body)):
            fields.discard(terms.at(body))
            body += 1
        if terms.at(body) != "=>":
            return None
        body += 1
    if terms.words[body:body + 2] != ["if", "let"] or not _name(terms.at(body + 2)):
        return None
    assign = body + 3
    while _name(terms.at(assign)):
        assign += 1
    field = terms.at(assign + 1)
    if terms.at(assign) == ":=" and field in fields and terms.at(assign + 2) == "then":
        return assign + 1, f"Give destructured field '{field}' an explicit type in this 'if let'."
    return None


def _alias_arguments(terms: _Terms, pos: int, aliases: set[str]) -> dict[int, str]:
    result = {}
    bound: set[str] = set()
    count = 0
    for names, typ, _ in terms.parameters(pos):
        if len(typ) == 1 and typ[0] in aliases and typ[0] not in bound:
            for index in range(count, count + len(names)):
                result[index] = typ[0]
        bound.update(names)
        count += len(names)
    return result


def _literal_arguments(terms: _Terms, pos: int, parameters: dict[int, str]):
    arg = pos + 1
    for index in range(max(parameters) + 1):
        end = terms.atom_end(arg)
        if end == arg:
            break
        if index in parameters and terms.at(arg) == "[":
            fix = "Use a typed Nil" if terms.at(arg + 1) == "]" else "Annotate the literal with its full List type"
            yield arg, f"{fix} for argument {index + 1} of '{terms.at(pos)}' with list alias '{parameters[index]}'."
        arg = end


def source_hints(path: str, source: str) -> list[str]:
    try:
        tokens, _ = lex(source, "ouro", collect_comments=False)
    except ValueError:
        return []
    terms = _Terms(tokens)
    words = terms.words
    aliases: set[str] = set()
    constructors: set[str] = set()
    signatures: dict[str, dict[int, str]] = {}
    masked: set[str] = set()
    hints = []
    in_definition = False
    in_monomorphic_family = False
    for pos, word in enumerate(words):
        if word in {"def", "axiom", "inductive", "record", "import", "effect", "intrinsic", "extern"}:
            name = terms.at(pos + 1)
            in_definition = word == "def"
            in_monomorphic_family = word == "inductive" and words[pos + 2:pos + 5] == [":", "Type", ":="]
            masked.clear()
            if in_definition:
                if (words[pos + 2:pos + 6] == [":", "Type", ":=", "List"]
                        and terms.at(terms.atom_end(pos + 6)) == ";" and terms.at(pos + 6) != ";"):
                    aliases.add(name)
                arguments = _alias_arguments(terms, pos + 2, aliases)
                if arguments:
                    signatures[name] = arguments
        elif in_monomorphic_family:
            if word == ";":
                in_monomorphic_family = False
            elif word == "|" and terms.at(pos + 2) == ":":
                constructors.add(terms.at(pos + 1))
        elif in_definition:
            if word == ":" and terms.at(pos + 1) in aliases and words[pos + 2:pos + 4] == [":=", "["] and pos + 3 in terms.links:
                hints.append((pos + 3, f"Give the literal its full List type before using alias '{terms.at(pos + 1)}'."))
            if word == "let":
                hint = _field_test(terms, pos, constructors) or _pair_return(terms, pos)
                if hint:
                    hints.append(hint)
            if word in signatures and word not in masked:
                if terms.at(pos - 1) in {":=", "=>", "in", "then", "else", "match", "("} and terms.at(pos + 1) != ":":
                    hints.extend(_literal_arguments(terms, pos, signatures[word]))
                else:
                    # A binding or unresolved use may shadow the file's signature.
                    masked.add(word)
    findings = []
    for pos, message in sorted(hints):
        token = tokens[pos]
        line_start = source.rfind("\n", 0, token.start) + 1
        column = len(source[line_start:token.start].encode("utf-8")) + 1
        findings.append(f"{path}:{token.line}:{column}: hint: {message}")
    return findings
