# Canonical compact source pipeline

Ordinary compilation works on tokens in memory. The
[release bootstrap](#materialization) also creates a private compact source
tree and checks it against the original. The compact copy can have different
line numbers. Use the original files for tools that need comments or layout.

The [source driver](../compiler/driver.ouro) follows this path without
writing a compact copy or computing a semantic hash.

```text
original source bytes
  -> import and record preprocessing in memory
  -> lexer -> tokens -> parser
  -> module resolution -> lowering -> elaboration -> declaration checking
```

For checked compilation, `compile_checked_units` takes the root path and
the source files for its import closure. It uses `lex_go_import` on each
preprocessed file and parses declarations with their visibility. For a
single input without imports, use `compile_checked_source`.
[Frontend and import resolution](architecture.md#source-and-frontend)

The syntax-only helper `lex_then_parse` sends the supplied bytes directly to
`lex_all`. On success, it builds a `CanonicalSourceUnit` with
`canonical_from_lexed` and passes `canonical_tokens` to the parser. It returns
a parse result. To inspect the unit, call `canonical_from_lexed` with the
bytes and tokens from the same lexer run.

## Removed trivia

The lexer owns lexical semantics. It discards whitespace, blank lines, CRLF/LF
layout trivia, and ordinary `--` comments outside literals.

The [serializer](../compiler/canonical_source.ouro) inserts spaces where
adjacent spellings could change tokenization. For example, `x 2` must stay
two tokens. In `b "A"` the space separates an identifier from a string,
while `b"A"` is one byte-string token.

The serializer preserves the three hole spellings `_`, `?`, and `?name`.
It keeps the space in `_ 1` because `_1` is an identifier. Use the same
lexer mode when reading compact bytes. The import-aware lexer reads `open`
as a scoped-open keyword, and the ordinary lexer reads it as an identifier.

## Preserved metadata

`canonical_directives` returns the unit's `SourceDirective` records in
source order. The scanner skips spaces and tabs after `--` and keeps the
comment if the next byte is `@`. It stores the text from `@` up to CR, LF
or the end of input. The byte range starts at the first dash and includes
the terminating LF when present. Directives such as `@entry`, `@export`,
`@doc`, and `@bound` stay outside the token stream.

The semantic artifact omits prose and documentation comments. The formatter,
language server, analyzer, fixer and documentation generator read the
original source.

## Source mapping

Keep the parser's zero-based token positions separate from byte offsets.
For example, the lexical input `-- @entry x\nx 2`, with one LF in place of
`\n`, has 15 bytes. Its directive covers bytes `[0, 12)`.

| Token | Token range | Byte range in the lexical input |
| --- | --- | --- |
| `x` | `[0, 1)` | `[12, 13)` |
| `2` | `[1, 2)` | `[14, 15)` |
| End of file | `[2, 3)` | `[15, 15)` |

In the [canonical model](../compiler/canonical_model.ouro),
`canonical_original_position` returns the token ordinal for every in-range
position, including EOF. Past the map it returns the lexical input's byte
length. In this example, positions 2 and 3 return 2 and 15 respectively.

The byte-span helpers in [`source_spans.ouro`](../compiler/source_spans.ouro)
step the production lexer and mark token boundaries. `token_span_bytes`
maps a nonempty token range `[first, past)` to the bytes from the start of
the first token through the end of the last. Empty or out-of-range token
intervals return `Nothing`. Tools can use `parse_spanned` to record expression
ranges as `ESpan` nodes and `strip_spans` to recover the ordinary tree.

[Import preprocessing](../compiler/preprocess_import.ouro) replaces the dot
in a qualified alias reference with a one-byte internal marker. It masks
alias and selector clauses and top-level opens with equal-width whitespace,
preserving CR and LF. Expression-level opens stay in the input for parsing.
A raw marker outside comments or literals is rejected. Record expansion can
shift the byte offsets of later tokens.

Use the lexed text for byte offsets unless you have an original source map.
Shed reports a proof range only when its lexed text matches the original.
`compile_checked_units_with_source_origins` uses a
[checked map](../compiler/source_origin.ouro) to recover original declaration
ranges. A generated accessor can point to the whole record. Ambiguous
ownership leaves the range unknown. Invalid metadata returns a separate
`SourceOriginError` and preserves the compilation result.

## Hashes and cache identity

Pass the identifier and string tables from the lexer's `InternState` to
`canonical_bytes_from` and `canonical_semantic_hash_from`. The unit stores
token IDs, so the serializer needs the matching tables to recover their
spellings. It omits comments, directives and EOF, prints natural numbers in
decimal, and escapes string contents. For example, the character literal
`'A'` and the number `65` both serialize as `65`.

The [hash implementation](../compiler/canonical_hash.ouro) processes the
serialized bytes using two 32-bit words. Missing identifier, string or
keyword entries and byte-string values above 255 produce
`CanonicalBytesErr`. Hashing propagates the same code and detail as
`CanonicalHashErr`.

Use the semantic hash as a cache identity only for work independent of omitted
source data. A cache for source-aware tooling must include the metadata or
raw source it depends on. Keep trust checks independent of the semantic hash.

## Materialization

Release builds emit the final bootstrap stage from a checked compact source
tree. To reproduce this mode, meet the build requirements and run the command
from the repository root in a POSIX-compatible shell. The build writes outputs
under `_build/` by default and reports `BUILD: OK` on success.
[Build requirements](getting_started.md#requirements)

```sh
python3 scripts/ouro_build.py build --compact-sources
```

The [bootstrap driver](build.md#c-bootstrap) keeps its original snapshot `o/`
and writes a separate `compact/` tree inside the private build attempt.
The [compactor](../scripts/compact_source.py) removes ordinary comments,
blank lines, indentation and repeated whitespace. It preserves literal
bytes, `-- @...` directives, token separators, relative module paths and
line breaks between surviving source lines. The token serializer omits
directives, so the bootstrap driver uses a separate compactor.

The [bootstrap sequence](../scripts/bootstrap_compiler.py) checks both forms.

1. The second historical bridge checks the original compiler roots and
   builds P1 from the original sources.
2. P1 strictly checks the compiler and acceptance roots in both trees.
   The ABI laws run on compact sources. P1 emits P2 from the compact tree.
3. The complete generated frontend and backend C must match between P1
   and P2. P2 then runs the positive and exact negative String-index probes
   against the original snapshot.

The build key includes the compaction mode and helper contents. `inputs.json`
records both trees' hashes and per-file byte counts. The driver rechecks
frozen inputs before bootstrap commands. The
[release workflow](../.github/workflows/ouro-release.yml) uploads the input
manifest, `report.json` and the installed compiler receipt together as
`bootstrap-evidence-<platform>-<run_attempt>`.
Archives retain the original readable sources. Diagnostics during the compact
stage refer to that private copy, whose line numbers can differ from the original.
Both `build` and `rebuild` accept the flag and use original sources by default.

## Regression checks

From the repository root, run the Python checks for host-side materialization
and bootstrap ordering. A passing run exits with status zero.

```sh
python3 scripts/bootstrap_compiler_test.py
```

Run the [compiler-checking suite](ci.md#validation-matrix) under the same
build prerequisites. Look for these fixtures in the suite report.

| Fixture | What it checks |
| --- | --- |
| [`compiler_structural`](../tests/compiler_structural_tests.ouro) | The `canonical source smoke behavior` assertion runs [serialization, literal, directive, mapping, intern-table and hash cases](../tests/canonical.ouro), including removed-byte counts. |
| [`source_spans`](../tests/source_span_tests.ouro) | Lexer and parser agreement on inline and repository sources, including parsing individual expression ranges. |
| [`source_origin`](../tests/source_origin_tests.ouro) | Original byte ranges across CRLF, UTF-8, private declarations, imports and record expansion, plus rejection of malformed maps. |
