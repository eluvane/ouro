#!/usr/bin/env sh
# LSP evidence feeds a scripted stdio session at once; replies are still verified in protocol order.

set -eu
ROOT=$(CDPATH='' cd "$(dirname "$0")/.." && pwd)
cd "$ROOT"
# shellcheck source=scripts/python.sh
. "$ROOT/scripts/python.sh"

# Native acceptance uses an explicitly provisioned directory, never a C fallback.
NATIVE_TOOLS=""
if [ "${1:-}" = --native-tools ]; then
	if [ "$#" -lt 2 ] || [ -z "$2" ]; then
		echo "usage: sh scripts/lsp_suite.sh --native-tools DIR [suite options]" >&2
		exit 2
	fi
	NATIVE_TOOLS=$2
	case "$NATIVE_TOOLS" in
	/* | [A-Za-z]:*) ;;
	*) NATIVE_TOOLS="$ROOT/$NATIVE_TOOLS" ;;
	esac
	NATIVE_TOOLS=$(CDPATH='' cd "$NATIVE_TOOLS" && pwd -P) || {
		echo "LSP_SUITE: FAIL native candidate directory" >&2
		exit 1
	}
	shift 2
fi

OUT="${LSP_SUITE_OUT:-$ROOT/_build/lsp_suite}"
mkdir -p "$OUT"
# file:// URIs sent to the server must be absolute; uri_file_path drops relative paths.
OUT=$(CDPATH='' cd "$OUT" && pwd)

if [ -n "$NATIVE_TOOLS" ]; then
	"$PYTHON" "$ROOT/scripts/native_suite_tools.py" --directory "$NATIVE_TOOLS" --suite lsp \
		--receipt "$OUT/native-candidates.json"
	LSP="$NATIVE_TOOLS/ouro-lsp.exe"
else
	CC_BIN="${CC:-cc}"
	command -v "$CC_BIN" >/dev/null 2>&1 || CC_BIN=gcc
	if ! command -v "$CC_BIN" >/dev/null 2>&1; then
		echo "LSP_SUITE: SKIP no system C compiler" >&2
		exit 0
	fi

	LSP="$OUT/ouro-lsp"
	# Windows and WSL can share an output directory. Discard an image built
	# for the other host before preparing the language server.
	if [ -e "$LSP" ]; then
		case "$(uname -s 2>/dev/null || echo unknown)" in
		MINGW*|MSYS*|CYGWIN*|Windows_NT*)
			file "$LSP" 2>/dev/null | grep -qi 'PE32' || rm -f "$LSP"
			;;
		Linux)
			file "$LSP" 2>/dev/null | grep -qi 'ELF' || rm -f "$LSP"
			;;
		esac
	fi
	sh "$ROOT/scripts/build_tool.sh" tools/lsp.ouro "$LSP" >"$OUT/build.log" 2>&1 || {
		echo "LSP_SUITE: FAIL build" >&2
		tail -n 20 "$OUT/build.log" >&2
		exit 1
	}
	FMT="$OUT/ouro-fmt"
	sh "$ROOT/scripts/build_tool.sh" tools/fmt.ouro "$FMT" >"$OUT/fmt.build.log" 2>&1 || {
		echo "LSP_SUITE: FAIL formatter build" >&2
		tail -n 20 "$OUT/fmt.build.log" >&2
		exit 1
	}
	OURO_HOSTED_COMPILER_WRAPPER="$ROOT/scripts/ouro1.sh"
	OURO_HOSTED_FMT="$FMT"
	export OURO_HOSTED_COMPILER_WRAPPER OURO_HOSTED_FMT
fi

rows=0
fail=0
ok() {
	rows=$((rows + 1))
	echo "LSP_OK $1"
}
bad() {
	rows=$((rows + 1))
	fail=$((fail + 1))
	echo "LSP_FAIL $1 $2" >&2
}

# One framed message. Content-Length counts bytes of the body.
frame() {
	printf 'Content-Length: %d\r\n\r\n%s' "$(printf '%s' "$1" | wc -c)" "$1"
}

# A file as a JSON string body, so the client sends the same text the checker
# reads from disk and the reported positions line up.
json_text() {
	"$PYTHON" -c 'import json, pathlib, sys
text = pathlib.Path(sys.argv[1]).read_bytes().decode("utf-8")
sys.stdout.write(json.dumps(text, ensure_ascii=False)[1:-1])' "$1"
}

FIXTURES=$("$PYTHON" scripts/anvil.py prepare --group lsp --out "$OUT/inputs")
SAMPLE="$FIXTURES/sample.ouro"
MESSY="$FIXTURES/messy.ouro"
BROKEN="$OUT/broken.ouro"
printf -- '-- @entry broken\n\ndef broken : Nat := no_such_name Z;\n' >"$BROKEN"
UNSAVED="$OUT/unsaved.ouro"
printf -- 'inductive Nat : Type := | Z : Nat | S : Nat -> Nat;\n\ndef ok : Nat := Z;\n' >"$UNSAVED"

uri_of_path() {
	case "$(uname -s 2>/dev/null || echo unknown)" in
	MINGW*|MSYS*|CYGWIN*|Windows_NT*)
		printf 'file:///%s\n' "$(cygpath -m "$1")"
		;;
	*) printf 'file://%s\n' "$1" ;;
	esac
}
SAMPLE_URI=$(uri_of_path "$SAMPLE")
MESSY_URI=$(uri_of_path "$MESSY")
BROKEN_URI=$(uri_of_path "$BROKEN")
UNSAVED_URI=$(uri_of_path "$UNSAVED")

# Declaration padding varies with the seed; the expected position follows
# the generated source, independently of the LSP reply.
WIDGET_LINE=$(grep -n '^def widget ' "$SAMPLE" | cut -d: -f1)
WIDGET_COL=5
DEF_LINE=$((WIDGET_LINE - 1))

{
	frame '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"processId":null,"rootUri":null,"capabilities":{}}}'
	frame '{"jsonrpc":"2.0","method":"initialized","params":{}}'
	frame "{\"jsonrpc\":\"2.0\",\"method\":\"textDocument/didOpen\",\"params\":{\"textDocument\":{\"uri\":\"$SAMPLE_URI\",\"languageId\":\"ouro\",\"version\":1,\"text\":\"$(json_text "$SAMPLE")\"}}}"
	frame "{\"jsonrpc\":\"2.0\",\"id\":2,\"method\":\"textDocument/hover\",\"params\":{\"textDocument\":{\"uri\":\"$SAMPLE_URI\"},\"position\":{\"line\":$DEF_LINE,\"character\":$WIDGET_COL}}}"
	frame "{\"jsonrpc\":\"2.0\",\"id\":3,\"method\":\"textDocument/definition\",\"params\":{\"textDocument\":{\"uri\":\"$SAMPLE_URI\"},\"position\":{\"line\":$DEF_LINE,\"character\":$WIDGET_COL}}}"
	frame "{\"jsonrpc\":\"2.0\",\"id\":8,\"method\":\"textDocument/completion\",\"params\":{\"textDocument\":{\"uri\":\"$SAMPLE_URI\"},\"position\":{\"line\":$DEF_LINE,\"character\":7}}}"
	frame "{\"jsonrpc\":\"2.0\",\"id\":9,\"method\":\"textDocument/documentSymbol\",\"params\":{\"textDocument\":{\"uri\":\"$SAMPLE_URI\"}}}"
	frame '{"jsonrpc":"2.0","id":10,"method":"workspace/symbol","params":{"query":"widget"}}'
	frame "{\"jsonrpc\":\"2.0\",\"id\":11,\"method\":\"textDocument/prepareRename\",\"params\":{\"textDocument\":{\"uri\":\"$SAMPLE_URI\"},\"position\":{\"line\":$DEF_LINE,\"character\":$WIDGET_COL}}}"
	frame "{\"jsonrpc\":\"2.0\",\"id\":4,\"method\":\"textDocument/hover\",\"params\":{\"textDocument\":{\"uri\":\"$SAMPLE_URI\"},\"position\":{\"line\":0,\"character\":0}}}"
	frame "{\"jsonrpc\":\"2.0\",\"method\":\"textDocument/didOpen\",\"params\":{\"textDocument\":{\"uri\":\"$MESSY_URI\",\"languageId\":\"ouro\",\"version\":1,\"text\":\"$(json_text "$MESSY")\"}}}"
	frame "{\"jsonrpc\":\"2.0\",\"id\":5,\"method\":\"textDocument/formatting\",\"params\":{\"textDocument\":{\"uri\":\"$MESSY_URI\"},\"options\":{\"tabSize\":4,\"insertSpaces\":true}}}"
	frame "{\"jsonrpc\":\"2.0\",\"method\":\"textDocument/didOpen\",\"params\":{\"textDocument\":{\"uri\":\"$BROKEN_URI\",\"languageId\":\"ouro\",\"version\":1,\"text\":\"$(json_text "$BROKEN")\"}}}"
	frame "{\"jsonrpc\":\"2.0\",\"method\":\"textDocument/didChange\",\"params\":{\"textDocument\":{\"uri\":\"$BROKEN_URI\",\"version\":2},\"contentChanges\":[{\"text\":\"$(json_text "$BROKEN")\"}]}}"
	frame "{\"jsonrpc\":\"2.0\",\"method\":\"textDocument/didSave\",\"params\":{\"textDocument\":{\"uri\":\"$BROKEN_URI\"}}}"
	frame "{\"jsonrpc\":\"2.0\",\"method\":\"textDocument/didOpen\",\"params\":{\"textDocument\":{\"uri\":\"$UNSAVED_URI\",\"languageId\":\"ouro\",\"version\":1,\"text\":\"$(json_text "$UNSAVED")\"}}}"
	frame "{\"jsonrpc\":\"2.0\",\"method\":\"textDocument/didChange\",\"params\":{\"textDocument\":{\"uri\":\"$UNSAVED_URI\",\"version\":2},\"contentChanges\":[{\"text\":\"$(json_text "$BROKEN")\"}]}}"
	frame "{\"jsonrpc\":\"2.0\",\"method\":\"textDocument/didClose\",\"params\":{\"textDocument\":{\"uri\":\"$BROKEN_URI\"}}}"
	frame "{\"jsonrpc\":\"2.0\",\"id\":6,\"method\":\"textDocument/rename\",\"params\":{\"textDocument\":{\"uri\":\"$SAMPLE_URI\"},\"position\":{\"line\":$DEF_LINE,\"character\":$WIDGET_COL},\"newName\":\"widget2\"}}"
	frame '{"jsonrpc":"2.0","id":7,"method":"shutdown","params":{}}'
	frame '{"jsonrpc":"2.0","method":"exit"}'
} >"$OUT/session.in"

set +e
OURO_ROOT="$ROOT" "$LSP" <"$OUT/session.in" >"$OUT/session.out" 2>"$OUT/session.err"
status=$?
set -e

if [ "$status" -eq 0 ]; then
	ok "exit status=0 after shutdown"
else
	bad exit "status=$status"
	tail -n 5 "$OUT/session.err" >&2
fi
if [ -s "$OUT/session.err" ]; then
	bad stderr "$(head -n 1 "$OUT/session.err")"
else
	ok "stderr empty"
fi

# Replies are one long line each; split them so a grep cannot match across two.
tr '\r' '\n' <"$OUT/session.out" | grep '^{' >"$OUT/session.jsonl" || true

want() {
	if grep -q -- "$2" "$OUT/session.jsonl"; then
		ok "$1"
	else
		bad "$1" "missing: $2"
	fi
}

want framing '"jsonrpc":"2.0"'
want capabilities '"documentFormattingProvider":true'
want capabilities-completion '"completionProvider":{"triggerCharacters":\["#"\]}'
want capabilities-document-symbol '"documentSymbolProvider":true'
want capabilities-workspace-symbol '"workspaceSymbolProvider":true'
want diagnostics-clean "\"uri\":\"$SAMPLE_URI\",\"diagnostics\":\[\]"
# Literal JSON needle; backslashes must not expand.
# shellcheck disable=SC2016
want hover-signature '"id":2,"result":{"contents":{"kind":"markdown","value":"```ouro\\ndef widget (n : Nat)\\n    : Nat\\n```'
want hover-doc 'Doubles a natural'
want definition-line "\"id\":3,\"result\":{\"uri\":\"$SAMPLE_URI\",\"range\":{\"start\":{\"line\":$DEF_LINE,"
want completion-widget '"id":8,"result":'
want completion-label '"label":"widget"'
want completion-prefix '"label":"widget_zero"'
want document-symbol '"id":9,"result":\['
want document-symbol-widget '"name":"widget"'
want workspace-symbol '"id":10,"result":\['
want workspace-symbol-widget '"name":"widget"'
want hover-miss '"id":4,"result":null'
want formatting-strips-trailing-ws '"newText":".*def messy : Nat := add (S Z) Z;\\n"'
want diagnostics-error "\"uri\":\"$BROKEN_URI\",\"diagnostics\":\[{\"range\""
want diagnostics-severity '"severity":1,"code":"CHECK_FAIL"'
# Open, change, and save each re-run check; then close clears.
broken_fail=$(grep -c -- "\"uri\":\"$BROKEN_URI\",\"diagnostics\":\[{\"range\"" "$OUT/session.jsonl" || true)
if [ "$broken_fail" -ge 3 ]; then
	ok "diagnostics-on-save"
else
	bad "diagnostics-on-save" "CHECK_FAIL publishes=$broken_fail want>=3"
fi
if grep -q -- "\"uri\":\"$UNSAVED_URI\",\"diagnostics\":\[{\"range\"" "$OUT/session.jsonl"; then
	ok "diagnostics-on-change"
else
	bad "diagnostics-on-change" "unsaved buffer CHECK_FAIL missing"
fi
want diagnostics-cleared-on-close "\"uri\":\"$BROKEN_URI\",\"diagnostics\":\[\]"
want shutdown '"id":7,"result":null'

if "$PYTHON" - "$OUT/session.out" <<'PY'
import pathlib, sys
sys.path.insert(0, str(pathlib.Path("scripts").resolve()))
from ourosmith.surface.tools import responses
messages = responses(pathlib.Path(sys.argv[1]).read_bytes().decode("utf-8"))
initialize = [message for message in messages if message.get("id") == 1]
assert len(initialize) == 1, initialize
assert "renameProvider" not in initialize[0]["result"]["capabilities"], initialize
for request_id in (6, 11):
    replies = [message for message in messages if message.get("id") == request_id]
    assert len(replies) == 1, replies
    assert replies[0]["error"]["code"] == -32601 and "result" not in replies[0], replies
PY
then
	ok "rename capability omitted and both requests rejected"
else
	bad rename-unavailable "unexpected capability or response"
fi

"$PYTHON" - "$OUT/envelopes.in" <<'PY'
import json, pathlib, sys
messages = [
    {"jsonrpc": "2.0", "id": 700, "method": "initialize", "params": {}},
    None, 0, [],
    {"jsonrpc": "1.0", "id": 701, "method": "initialize", "params": {}},
    {"jsonrpc": "2.0", "id": [], "method": "initialize", "params": {}},
    {"jsonrpc": "2.0", "id": 702, "method": False, "params": {}},
    {"jsonrpc": "2.0", "id": None, "method": "unknown", "params": {}},
    {"jsonrpc": "2.0", "method": "initialized", "params": {}},
    {"jsonrpc": "2.0", "method": "unknown", "params": {}},
    {"jsonrpc": "2.0", "method": "textDocument/rename", "params": {}},
    {"jsonrpc": "2.0", "method": "initialize", "params": {}},
    {"jsonrpc": "2.0", "id": 703, "method": "shutdown", "params": {}},
    {"jsonrpc": "2.0", "method": "exit"},
]
frames = []
for message in messages:
    body = json.dumps(message, separators=(",", ":")).encode("utf-8")
    frames.append(f"Content-Length: {len(body)}\r\n\r\n".encode() + body)
pathlib.Path(sys.argv[1]).write_bytes(b"".join(frames))
PY
set +e
OURO_ROOT="$ROOT" "$LSP" <"$OUT/envelopes.in" >"$OUT/envelopes.out" 2>"$OUT/envelopes.err"
envelope_status=$?
set -e
if [ "$envelope_status" -eq 0 ] && [ ! -s "$OUT/envelopes.err" ] &&
	"$PYTHON" - "$OUT/envelopes.out" <<'PY'
import pathlib, sys
sys.path.insert(0, str(pathlib.Path("scripts").resolve()))
from ourosmith.surface.tools import responses
messages = responses(pathlib.Path(sys.argv[1]).read_bytes().decode("utf-8"))
assert len(messages) == 9, messages
assert messages[0]["id"] == 700 and "result" in messages[0], messages
assert "renameProvider" not in messages[0]["result"]["capabilities"], messages[0]
for message, request_id in zip(messages[1:7], [None, None, None, 701, None, 702]):
    assert message["id"] == request_id and message["error"]["code"] == -32600, message
assert messages[7]["id"] is None and messages[7]["error"]["code"] == -32601, messages
assert messages[8]["id"] == 703 and messages[8]["result"] is None, messages
PY
then
	ok "invalid envelopes rejected, notifications quiet, shutdown responsive"
else
	bad envelopes "status=$envelope_status or unexpected JSON-RPC response"
fi

"$PYTHON" - "$OUT" <<'PY'
import json, pathlib, sys
out = pathlib.Path(sys.argv[1]).resolve()
document = out / "%41#unicode space.ouro"
source = ('inductive Nat : Type := | Z : Nat | S : Nat -> Nat;\n'
          'intrinsic String : Type := "ouro.string";\n'
          'def target : Nat := Z;\n'
          'def bmp : Nat := let literal : String := "雪" in target;\n'
          'def astral : Nat := let literal : String := "😀" in target;\n')
document.write_bytes(source.encode("utf-8"))
uri = document.as_uri()
lines = source.splitlines()
messages = [
    {"jsonrpc": "2.0", "id": 710, "method": "initialize", "params": {}},
    {"jsonrpc": "2.0", "method": "textDocument/didOpen", "params": {
        "textDocument": {"uri": uri, "languageId": "ouro", "version": 1, "text": source}}},
]
for line, base in [(3, 711), (4, 715)]:
    column = len(lines[line][:lines[line].index("target")].encode("utf-16-le")) // 2
    for offset, method in [(0, "hover"), (1, "definition"), (2, "rename"), (3, "completion")]:
        params = {"textDocument": {"uri": uri}, "position": {"line": line, "character": column + 3}}
        if method == "rename":
            params["newName"] = "next\ntail"
        messages.append({"jsonrpc": "2.0", "id": base + offset, "method": "textDocument/" + method,
                         "params": params})
messages.extend([
    {"jsonrpc": "2.0", "id": 719, "method": "textDocument/documentSymbol",
     "params": {"textDocument": {"uri": uri}}},
    {"jsonrpc": "2.0", "method": "textDocument/didClose", "params": {"textDocument": {"uri": uri}}},
    {"jsonrpc": "2.0", "id": 720, "method": "shutdown", "params": {}},
    {"jsonrpc": "2.0", "method": "exit"},
])
frames = []
for message in messages:
    body = json.dumps(message, separators=(",", ":")).encode("utf-8")
    frames.append(f"Content-Length: {len(body)}\r\n\r\n".encode() + body)
(out / "unicode.in").write_bytes(b"".join(frames))
(out / "unicode.expected.json").write_text(json.dumps({"uri": uri}), encoding="utf-8")
PY
set +e
OURO_ROOT="$ROOT" "$LSP" <"$OUT/unicode.in" >"$OUT/unicode.out" 2>"$OUT/unicode.err"
unicode_status=$?
set -e
if [ "$unicode_status" -eq 0 ] && [ ! -s "$OUT/unicode.err" ] &&
	"$PYTHON" - "$OUT/unicode.out" "$OUT/unicode.expected.json" <<'PY'
import json, pathlib, sys
sys.path.insert(0, str(pathlib.Path("scripts").resolve()))
from ourosmith.surface.tools import responses
messages = responses(pathlib.Path(sys.argv[1]).read_bytes().decode("utf-8"))
expected = json.loads(pathlib.Path(sys.argv[2]).read_text(encoding="utf-8"))
replies = {message["id"]: message for message in messages if "id" in message}
assert replies[710]["result"]["capabilities"]["positionEncoding"] == "utf-16", replies[710]
for line, base in [(3, 711), (4, 715)]:
    assert "def target : Nat" in replies[base]["result"]["contents"]["value"], replies[base]
    definition = replies[base + 1]["result"]
    assert definition["uri"] == expected["uri"] and definition["range"]["start"]["line"] == 2, definition
    rename = replies[base + 2]
    assert rename["error"]["code"] == -32601 and "result" not in rename, rename
    assert [item["label"] for item in replies[base + 3]["result"]] == ["target"], replies[base + 3]
assert all(item["location"]["uri"] == expected["uri"] for item in replies[719]["result"]), replies[719]
assert replies[720]["result"] is None, replies[720]
PY
then
	ok "UTF-16 BMP/non-BMP lookup and encoded definition/symbol URIs"
else
	bad unicode-positions "status=$unicode_status or unexpected UTF-16/URI result"
fi

# The formatter must not leave the trailing blank it was asked to remove.
if grep -q 'Z;   ' "$OUT/session.jsonl"; then
	bad formatting "trailing whitespace survived"
else
	ok "formatting removed trailing whitespace"
fi

# A direct annotated definition can offer nullary constructors from a local
# family. A constructor with a value field, another family, or a nested
# expression must not become an expected-type suggestion.
CTOR_DOC="$OUT/constructors.ouro"
STRING_REL=$("$PYTHON" -c 'import os,sys; print(os.path.relpath(sys.argv[1], sys.argv[2]).replace("\\", "/"))' "$ROOT/std/string.ouro" "$OUT")
printf 'import "%s";\n' "$STRING_REL" >"$CTOR_DOC"
cat >>"$CTOR_DOC" <<'EOF'
inductive LspChoice : Type := | LspRed : LspChoice | LspWrap : LspChoice -> LspChoice | LspBlue : LspChoice;
inductive LspOther : Type := | LspOrange : LspOther;
def chosen : LspChoice := LspRed;
def other : LspOther := LspOrange;
def nested : LspChoice := let picked : LspChoice := LspRed in picked;
def commented : LspChoice := -- Lsp
  LspRed;
def quoted : String := "
def fakeQuoted : LspChoice := Lsp
";
def raw : String := r#"
def fakeRaw : LspChoice := Lsp
"#;
EOF
CTOR_URI=$(uri_of_path "$CTOR_DOC")
CHOICE_PREFIX='def chosen : LspChoice := Lsp'
OTHER_PREFIX='def other : LspOther := Lsp'
NESTED_PREFIX='def nested : LspChoice := let picked : LspChoice := Lsp'
COMMENT_PREFIX='def commented : LspChoice := -- Lsp'
QUOTED_PREFIX='def fakeQuoted : LspChoice := Lsp'
RAW_PREFIX='def fakeRaw : LspChoice := Lsp'
DUP_DOC="$OUT/duplicate-constructors.ouro"
cat >"$DUP_DOC" <<'EOF'
inductive LspDuplicate : Type := | LspSame : LspDuplicate | LspSame : LspDuplicate;
def duplicate : LspDuplicate := LspSame;
EOF
DUP_URI=$(uri_of_path "$DUP_DOC")
DUP_PREFIX='def duplicate : LspDuplicate := LspS'
ADJ_DOC="$OUT/adjacent-constructors.ouro"
printf 'inductive LspAdjacent : Type := | LspOnly : LspAdjacent;\ndef\tadjacent : LspAdjacent := LspOnly;\ndef untyped := LspOnly;\n' >"$ADJ_DOC"
ADJ_URI=$(uri_of_path "$ADJ_DOC")
ADJ_PREFIX=$(printf 'def\tadjacent : LspAdjacent := Lsp')
UNTYPED_PREFIX='def untyped := Lsp'
LARGE_DOC="$OUT/large-constructors.ouro"
{
	printf 'inductive LspLarge : Type := '
	arm=1
	while [ "$arm" -le 128 ]; do
		printf '| LspArm%s : LspLarge ' "$arm"
		arm=$((arm + 1))
	done
	printf ';\ndef large : LspLarge := LspArm128;\n'
	printf 'inductive LspBoundary : Type := '
	arm=1
	while [ "$arm" -le 256 ]; do
		printf '| LspBoundaryArm%s : LspBoundary ' "$arm"
		arm=$((arm + 1))
	done
	printf ';\ndef boundary : LspBoundary := LspBoundaryArm256;\n'
	printf 'inductive LspOver : Type := '
	arm=1
	while [ "$arm" -le 257 ]; do
		printf '| LspOverArm%s : LspOver ' "$arm"
		arm=$((arm + 1))
	done
	printf ';\ndef over : LspOver := LspOverArm257;\n'
} >"$LARGE_DOC"
LARGE_URI=$(uri_of_path "$LARGE_DOC")
LARGE_PREFIX='def large : LspLarge := LspArm128'
BOUNDARY_PREFIX='def boundary : LspBoundary := LspBoundaryArm256'
OVER_PREFIX='def over : LspOver := LspOverArm257'
{
	frame '{"jsonrpc":"2.0","id":300,"method":"initialize","params":{"capabilities":{}}}'
	frame '{"jsonrpc":"2.0","method":"initialized","params":{}}'
	frame "{\"jsonrpc\":\"2.0\",\"method\":\"textDocument/didOpen\",\"params\":{\"textDocument\":{\"uri\":\"$CTOR_URI\",\"languageId\":\"ouro\",\"version\":1,\"text\":\"$(json_text "$CTOR_DOC")\"}}}"
	frame "{\"jsonrpc\":\"2.0\",\"id\":301,\"method\":\"textDocument/completion\",\"params\":{\"textDocument\":{\"uri\":\"$CTOR_URI\"},\"position\":{\"line\":3,\"character\":${#CHOICE_PREFIX}}}}"
	frame "{\"jsonrpc\":\"2.0\",\"id\":302,\"method\":\"textDocument/completion\",\"params\":{\"textDocument\":{\"uri\":\"$CTOR_URI\"},\"position\":{\"line\":4,\"character\":${#OTHER_PREFIX}}}}"
	frame "{\"jsonrpc\":\"2.0\",\"id\":303,\"method\":\"textDocument/completion\",\"params\":{\"textDocument\":{\"uri\":\"$CTOR_URI\"},\"position\":{\"line\":5,\"character\":${#NESTED_PREFIX}}}}"
	frame "{\"jsonrpc\":\"2.0\",\"id\":305,\"method\":\"textDocument/completion\",\"params\":{\"textDocument\":{\"uri\":\"$CTOR_URI\"},\"position\":{\"line\":6,\"character\":${#COMMENT_PREFIX}}}}"
	frame "{\"jsonrpc\":\"2.0\",\"id\":306,\"method\":\"textDocument/completion\",\"params\":{\"textDocument\":{\"uri\":\"$CTOR_URI\"},\"position\":{\"line\":9,\"character\":${#QUOTED_PREFIX}}}}"
	frame "{\"jsonrpc\":\"2.0\",\"id\":307,\"method\":\"textDocument/completion\",\"params\":{\"textDocument\":{\"uri\":\"$CTOR_URI\"},\"position\":{\"line\":12,\"character\":${#RAW_PREFIX}}}}"
	frame "{\"jsonrpc\":\"2.0\",\"method\":\"textDocument/didOpen\",\"params\":{\"textDocument\":{\"uri\":\"$DUP_URI\",\"languageId\":\"ouro\",\"version\":1,\"text\":\"$(json_text "$DUP_DOC")\"}}}"
	frame "{\"jsonrpc\":\"2.0\",\"id\":308,\"method\":\"textDocument/completion\",\"params\":{\"textDocument\":{\"uri\":\"$DUP_URI\"},\"position\":{\"line\":1,\"character\":${#DUP_PREFIX}}}}"
	frame "{\"jsonrpc\":\"2.0\",\"method\":\"textDocument/didOpen\",\"params\":{\"textDocument\":{\"uri\":\"$ADJ_URI\",\"languageId\":\"ouro\",\"version\":1,\"text\":\"$(json_text "$ADJ_DOC")\"}}}"
	frame "{\"jsonrpc\":\"2.0\",\"id\":304,\"method\":\"textDocument/completion\",\"params\":{\"textDocument\":{\"uri\":\"$ADJ_URI\"},\"position\":{\"line\":1,\"character\":${#ADJ_PREFIX}}}}"
	frame "{\"jsonrpc\":\"2.0\",\"id\":313,\"method\":\"textDocument/completion\",\"params\":{\"textDocument\":{\"uri\":\"$ADJ_URI\"},\"position\":{\"line\":2,\"character\":${#UNTYPED_PREFIX}}}}"
	frame "{\"jsonrpc\":\"2.0\",\"method\":\"textDocument/didOpen\",\"params\":{\"textDocument\":{\"uri\":\"$LARGE_URI\",\"languageId\":\"ouro\",\"version\":1,\"text\":\"$(json_text "$LARGE_DOC")\"}}}"
	frame "{\"jsonrpc\":\"2.0\",\"id\":309,\"method\":\"textDocument/completion\",\"params\":{\"textDocument\":{\"uri\":\"$LARGE_URI\"},\"position\":{\"line\":1,\"character\":${#LARGE_PREFIX}}}}"
	frame "{\"jsonrpc\":\"2.0\",\"id\":310,\"method\":\"textDocument/completion\",\"params\":{\"textDocument\":{\"uri\":\"$LARGE_URI\"},\"position\":{\"line\":3,\"character\":${#BOUNDARY_PREFIX}}}}"
	frame "{\"jsonrpc\":\"2.0\",\"id\":311,\"method\":\"textDocument/completion\",\"params\":{\"textDocument\":{\"uri\":\"$LARGE_URI\"},\"position\":{\"line\":5,\"character\":${#OVER_PREFIX}}}}"
	frame '{"jsonrpc":"2.0","id":314,"method":"shutdown","params":{}}'
	frame '{"jsonrpc":"2.0","method":"exit"}'
} >"$OUT/constructors.in"
set +e
OURO_ROOT="$ROOT" "$LSP" <"$OUT/constructors.in" >"$OUT/constructors.out" 2>"$OUT/constructors.err"
ctor_status=$?
set -e
tr '\r' '\n' <"$OUT/constructors.out" | grep '^{' >"$OUT/constructors.jsonl" || true
if [ "$ctor_status" -eq 0 ] && [ ! -s "$OUT/constructors.err" ]; then
	ok "constructor completion session exits cleanly"
else
	bad constructor-session "status=$ctor_status"
fi
choice_result=$(grep -F '"id":301,"result":' "$OUT/constructors.jsonl" || true)
other_result=$(grep -F '"id":302,"result":' "$OUT/constructors.jsonl" || true)
nested_result=$(grep -F '"id":303,"result":' "$OUT/constructors.jsonl" || true)
comment_result=$(grep -F '"id":305,"result":' "$OUT/constructors.jsonl" || true)
quoted_result=$(grep -F '"id":306,"result":' "$OUT/constructors.jsonl" || true)
raw_result=$(grep -F '"id":307,"result":' "$OUT/constructors.jsonl" || true)
duplicate_result=$(grep -F '"id":308,"result":' "$OUT/constructors.jsonl" || true)
adjacent_result=$(grep -F '"id":304,"result":' "$OUT/constructors.jsonl" || true)
untyped_result=$(grep -F '"id":313,"result":' "$OUT/constructors.jsonl" || true)
large_result=$(grep -F '"id":309,"result":' "$OUT/constructors.jsonl" || true)
boundary_result=$(grep -F '"id":310,"result":' "$OUT/constructors.jsonl" || true)
over_result=$(grep -F '"id":311,"result":' "$OUT/constructors.jsonl" || true)
case "$choice_result" in
	*'"label":"LspRed","kind":4'*'"label":"LspBlue","kind":4'*) ok "local nullary constructors match explicit type" ;;
	*) bad constructor-choice "missing LspRed or LspBlue" ;;
esac
case "$choice_result" in
	*'"label":"LspWrap"'*) bad constructor-arity "non-nullary constructor suggested" ;;
	*) ok "constructor with a value field is omitted" ;;
esac
case "$other_result" in
	*'"label":"LspOrange","kind":4'*) ok "other family suggests its own constructor" ;;
	*) bad constructor-other "missing LspOrange" ;;
esac
case "$other_result" in
	*'"label":"LspRed"'* | *'"label":"LspBlue"'*) bad constructor-family "wrong-family constructor suggested" ;;
	*) ok "other family excludes LspChoice constructors" ;;
esac
case "$nested_result" in
	*'"kind":4'*) bad constructor-nested "nested expression acquired a direct result type" ;;
	*'"label":"LspChoice"'*) ok "nested expression keeps ordinary prefix completion" ;;
	*) bad constructor-nested "ordinary prefix completion missing" ;;
esac
case "$adjacent_result" in
	*'"label":"LspOnly","kind":4'*) ok "adjacent family and tab-separated def use the LSP line" ;;
	*) bad constructor-adjacent "adjacent constructor missing" ;;
esac
for response in "$comment_result" "$quoted_result" "$raw_result" "$duplicate_result" "$untyped_result"; do
	case "$response" in
		*'"result":'*)
			case "$response" in
				*'"kind":4'*) bad constructor-context "constructor suggested in comment, string, duplicate family, or unannotated def" ;;
				*) ok "unsupported context omits constructor hint" ;;
			esac ;;
		*) bad constructor-context "completion reply missing" ;;
	esac
done
case "$large_result" in
	*'"label":"LspArm128","kind":4'*) ok "large family keeps a late nullary constructor" ;;
	*) bad constructor-large "late constructor missing" ;;
esac
case "$boundary_result" in
	*'"label":"LspBoundaryArm256","kind":4'*) ok "exact arm budget keeps its last constructor" ;;
	*) bad constructor-boundary "constructor at exact arm budget missing" ;;
esac
case "$over_result" in
	*'"kind":4'*) bad constructor-budget "family beyond arm budget produced a hint" ;;
	*'"result":'*) ok "family beyond arm budget keeps ordinary completion" ;;
	*) bad constructor-budget "completion reply missing" ;;
esac

# A document root is launch-authorized. Relative traversal, absolute imports,
# and non-file URIs must never enter the symbol index.
ATTACK_ROOT="$OUT/attack-root"
ATTACK_BUILD="$ATTACK_ROOT/_build"
mkdir -p "$ATTACK_BUILD"
OUTSIDE="$OUT/outside.ouro"
ATTACK_DOC="$ATTACK_ROOT/main.ouro"
printf -- 'def allowed_name : Nat := Z;\n' >"$ATTACK_ROOT/allowed.ouro"
printf -- 'def secret_outside : Nat := Z;\n' >"$OUTSIDE"
printf -- 'import "../outside.ouro";\n\ndef local : Nat := secret\n' >"$ATTACK_DOC"
ATTACK_URI=$(uri_of_path "$ATTACK_DOC")
OUTSIDE_HOST="$OUTSIDE"
case "$(uname -s 2>/dev/null || echo unknown)" in
MINGW*|MSYS*|CYGWIN*|Windows_NT*) OUTSIDE_HOST=$(cygpath -m "$OUTSIDE") ;;
esac
{
	frame '{"jsonrpc":"2.0","id":100,"method":"initialize","params":{"capabilities":{}}}'
	frame '{"jsonrpc":"2.0","method":"initialized","params":{}}'
	frame "{\"jsonrpc\":\"2.0\",\"method\":\"textDocument/didOpen\",\"params\":{\"textDocument\":{\"uri\":\"$ATTACK_URI\",\"languageId\":\"ouro\",\"version\":1,\"text\":\"$(json_text "$ATTACK_DOC")\"}}}"
	frame "{\"jsonrpc\":\"2.0\",\"id\":101,\"method\":\"textDocument/completion\",\"params\":{\"textDocument\":{\"uri\":\"$ATTACK_URI\"},\"position\":{\"line\":2,\"character\":25}}}"
	frame "{\"jsonrpc\":\"2.0\",\"method\":\"textDocument/didChange\",\"params\":{\"textDocument\":{\"uri\":\"$ATTACK_URI\",\"version\":2},\"contentChanges\":[{\"text\":\"import \\\"$OUTSIDE_HOST\\\";\\n\\ndef local : Nat := secret\\n\"}]}}"
	frame "{\"jsonrpc\":\"2.0\",\"id\":102,\"method\":\"textDocument/completion\",\"params\":{\"textDocument\":{\"uri\":\"$ATTACK_URI\"},\"position\":{\"line\":2,\"character\":25}}}"
	frame "{\"jsonrpc\":\"2.0\",\"method\":\"textDocument/didChange\",\"params\":{\"textDocument\":{\"uri\":\"$ATTACK_URI\",\"version\":3},\"contentChanges\":[{\"text\":\"import \\\"allowed.ouro\\\", -- second path\\n \\\"../outside.ouro\\\",;\\n\\ndef local : Nat := secret\\n\"}]}}"
	frame "{\"jsonrpc\":\"2.0\",\"id\":109,\"method\":\"textDocument/completion\",\"params\":{\"textDocument\":{\"uri\":\"$ATTACK_URI\"},\"position\":{\"line\":3,\"character\":25}}}"
	frame "{\"jsonrpc\":\"2.0\",\"method\":\"textDocument/didChange\",\"params\":{\"textDocument\":{\"uri\":\"$ATTACK_URI\",\"version\":4},\"contentChanges\":[{\"text\":\"import \\\"allowed.ouro\\\", \\\"$OUTSIDE_HOST\\\";\\n\\ndef local : Nat := secret\\n\"}]}}"
	frame "{\"jsonrpc\":\"2.0\",\"id\":110,\"method\":\"textDocument/completion\",\"params\":{\"textDocument\":{\"uri\":\"$ATTACK_URI\"},\"position\":{\"line\":2,\"character\":25}}}"
	frame '{"jsonrpc":"2.0","method":"textDocument/didOpen","params":{"textDocument":{"uri":"untitled:outside","languageId":"ouro","version":1,"text":"secret"}}}'
	frame '{"jsonrpc":"2.0","id":103,"method":"textDocument/completion","params":{"textDocument":{"uri":"untitled:outside"},"position":{"line":0,"character":6}}}'
	frame '{"jsonrpc":"2.0","id":104,"method":"shutdown","params":{}}'
	frame '{"jsonrpc":"2.0","method":"exit"}'
} >"$OUT/attack.in"
set +e
OURO_ROOT="$ATTACK_ROOT" OURO_LSP_OURO1=/dev/null \
	"$LSP" <"$OUT/attack.in" >"$OUT/attack.out" 2>"$OUT/attack.err"
attack_status=$?
set -e
tr '\r' '\n' <"$OUT/attack.out" | grep '^{' >"$OUT/attack.jsonl" || true
if [ "$attack_status" -eq 0 ]; then
	ok "workspace attack session exits after shutdown"
else
	bad workspace-attack-exit "status=$attack_status"
fi
if grep -q 'secret_outside' "$OUT/attack.jsonl"; then
	bad workspace-containment "external declaration disclosed"
else
	ok "workspace traversal and absolute imports hidden"
fi
want_attack() {
	if grep -q -- "$2" "$OUT/attack.jsonl"; then
		ok "$1"
	else
		bad "$1" "missing: $2"
	fi
}
want_attack traversal-completion-empty '"id":101,"result":\[\]'
want_attack absolute-completion-empty '"id":102,"result":\[\]'
want_attack non-file-uri-empty '"id":103,"result":\[\]'
want_attack grouped-traversal-completion-empty '"id":109,"result":\[\]'
want_attack grouped-absolute-completion-empty '"id":110,"result":\[\]'

# Group operands all enter the index, including a decoded Unicode escape in
# an unsaved multiline group relocated to the private checker scratch file.
GROUP_DIR="$OUT/group-imports"
mkdir -p "$GROUP_DIR"
GROUP_LEFT="$GROUP_DIR/left.ouro"
GROUP_RIGHT="$GROUP_DIR/right.ouro"
GROUP_DOC="$GROUP_DIR/main.ouro"
GROUP_BUFFER="$GROUP_DIR/buffer.ouro"
printf -- 'axiom lsp_group_left_leaf : Type;\n' >"$GROUP_DIR/left-leaf.ouro"
printf -- 'axiom lsp_group_right_leaf : Type;\n' >"$GROUP_DIR/right-leaf.ouro"
printf -- 'import "left-leaf.ouro";\ninductive LspGroupNat : Type := | LspGroupZero : LspGroupNat;\ndef lsp_group_left : LspGroupNat := LspGroupZero;\n' >"$GROUP_LEFT"
printf -- 'import "left.ouro", "right-leaf.ouro";\ndef lsp_group_right : LspGroupNat := LspGroupZero;\n' >"$GROUP_RIGHT"
printf -- 'import "left.ouro", "right.ouro";\n\ndef use_group : LspGroupNat := lsp_group_right;\n' >"$GROUP_DOC"
printf -- 'import -- first operand\n "left.ouro", -- second operand\n "\\u{72}ight.ouro",;\n\ndef use_group : LspGroupNat := lsp_group_right;\n' >"$GROUP_BUFFER"
GROUP_URI=$(uri_of_path "$GROUP_DOC")
GROUP_RIGHT_URI=$(uri_of_path "$GROUP_RIGHT")
{
	frame '{"jsonrpc":"2.0","id":200,"method":"initialize","params":{"capabilities":{}}}'
	frame '{"jsonrpc":"2.0","method":"initialized","params":{}}'
	frame "{\"jsonrpc\":\"2.0\",\"method\":\"textDocument/didOpen\",\"params\":{\"textDocument\":{\"uri\":\"$GROUP_URI\",\"languageId\":\"ouro\",\"version\":1,\"text\":\"$(json_text "$GROUP_DOC")\"}}}"
	frame "{\"jsonrpc\":\"2.0\",\"method\":\"textDocument/didChange\",\"params\":{\"textDocument\":{\"uri\":\"$GROUP_URI\",\"version\":2},\"contentChanges\":[{\"text\":\"$(json_text "$GROUP_BUFFER")\"}]}}"
	frame "{\"jsonrpc\":\"2.0\",\"id\":201,\"method\":\"textDocument/hover\",\"params\":{\"textDocument\":{\"uri\":\"$GROUP_URI\"},\"position\":{\"line\":4,\"character\":34}}}"
	frame "{\"jsonrpc\":\"2.0\",\"id\":202,\"method\":\"textDocument/definition\",\"params\":{\"textDocument\":{\"uri\":\"$GROUP_URI\"},\"position\":{\"line\":4,\"character\":34}}}"
	frame '{"jsonrpc":"2.0","id":204,"method":"workspace/symbol","params":{"query":"lsp_group_"}}'
	frame '{"jsonrpc":"2.0","id":203,"method":"shutdown","params":{}}'
	frame '{"jsonrpc":"2.0","method":"exit"}'
} >"$OUT/group-imports.in"
set +e
OURO_ROOT="$ROOT" "$LSP" <"$OUT/group-imports.in" >"$OUT/group-imports.out" 2>"$OUT/group-imports.err"
group_status=$?
set -e
tr '\r' '\n' <"$OUT/group-imports.out" | grep '^{' >"$OUT/group-imports.jsonl" || true
if [ "$group_status" -eq 0 ] && [ ! -s "$OUT/group-imports.err" ]; then
	ok "group import session exits cleanly"
else
	bad group-import-session "status=$group_status"
fi
group_clean=$(grep -c -- "\"uri\":\"$GROUP_URI\",\"diagnostics\":\[\]" "$OUT/group-imports.jsonl" || true)
if [ "$group_clean" -eq 2 ]; then
	ok "inline and unsaved multiline group diagnostics are clean"
else
	bad group-import-diagnostics "clean publishes=$group_clean want=2"
fi
if grep -q '"id":201,"result":{"contents".*def lsp_group_right' "$OUT/group-imports.jsonl" &&
	grep -q "\"id\":202,\"result\":{\"uri\":\"$GROUP_RIGHT_URI\"" "$OUT/group-imports.jsonl"; then
	ok "second group operand supplies hover and definition"
else
	bad group-import-index "second dependency missing from hover or definition"
fi
if "$PYTHON" - "$OUT/group-imports.out" <<'PY'
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path("scripts").resolve()))
from ourosmith.surface.tools import responses

rows = responses(pathlib.Path(sys.argv[1]).read_bytes().decode("utf-8"))
matches = [row["result"] for row in rows if row.get("id") == 204]
assert len(matches) == 1, matches
names = [item["name"] for item in matches[0]]
assert names == ["lsp_group_left", "lsp_group_right", "lsp_group_left_leaf", "lsp_group_right_leaf"], names
PY
then
	ok "workspace symbols keep breadth-first import order"
else
	bad group-import-order "workspace symbols differ from breadth-first import order"
fi

if "$PYTHON" - "$LSP" "$ROOT" "$OUT" <<'PY'
import os
import pathlib
import queue
import subprocess
import sys
import threading

sys.path.insert(0, str(pathlib.Path("scripts").resolve()))
from ourosmith.surface.tools import frame, responses

directory = pathlib.Path(sys.argv[3]).resolve() / "navigation"
directory.mkdir(exist_ok=True)
base = directory / "base.ouro"
dependency = directory / "dep.ouro"
document = directory / "main.ouro"
second_document = directory / "second.ouro"
base.write_bytes(b"inductive LspNavNat : Type := | LspNavZero : LspNavNat;\n")
declaration = b"def nav_target : LspNavNat := LspNavZero;\n"
old = b'import "base.ouro";\n-- Old doc. \n' + declaration
new = b'import "base.ouro";\n\n-- New doc.\n' + declaration
assert len(old) == len(new)
dependency.write_bytes(old)
source = 'import "dep.ouro";\ndef nav_use : LspNavNat := nav_target;\n'
document.write_bytes(source.encode())
second_source = source.replace("nav_use", "nav_other")
second_document.write_bytes(second_source.encode())
alias_target = directory / "alias-target.ouro"
alias_target.write_bytes(
    b'import "base.ouro";\n-- Direct alias target.\n'
    b'def nav_original : LspNavNat := LspNavZero;\n'
    b'def nav_shadowed : LspNavNat := LspNavZero;\n'
    b'def nav_private_target : LspNavNat := LspNavZero;\n')
other_target = directory / "other-target.ouro"
other_target.write_bytes(
    b'import "base.ouro";\n-- Other alias target.\n'
    b'def nav_original : LspNavNat := LspNavZero;\n')
io_fixture = directory / "navigation-io.ouro"
io_fixture.write_bytes(
    b'intrinsic String : Type := "ouro.string";\n'
    b'inductive Unit : Type := | MkUnit : Unit;\n'
    b'representation Unit := "ouro.unit";\n'
    b'intrinsic Runtime : Type -> Type := "ouro.runtime";\n'
    b'intrinsic runtime_pure : (A : Type) -> A -> Runtime A := "ouro.runtime.pure";\n'
    b'intrinsic runtime_bind : (A : Type) -> (B : Type) -> Runtime A -> (A -> Runtime B) -> Runtime B '
    b':= "ouro.runtime.bind";\n'
    b'def IO (A : Type) : Type := Runtime A;\n'
    b'def io_pure (A : Type) (value : A) : IO A := runtime_pure A value;\n'
    b'def io_bind (A : Type) (B : Type) (action : IO A) (next : A -> IO B) : IO B := '
    b'runtime_bind A B action next;\n'
    b'def io_unit : IO Unit := io_pure Unit MkUnit;\n')
alias_document = directory / "aliases.ouro"
alias_source = (
    'import "base.ouro";\n'
    'import "other-target.ouro" as Other exposing (nav_original as nav_other_visible);\n'
    'import "alias-target.ouro" as Direct exposing (\n'
    '  nav_original as nav_visible,\n'
    '  nav_shadowed as nav_local,\n'
    '  nav_private_target as nav_private,\n'
    ');\n'
    'def nav_local : LspNavNat := LspNavZero;\n'
    'private def nav_private : LspNavNat := LspNavZero;\n'
    'def nav_use_visible : LspNavNat := nav_visible;\n'
    'def nav_use_other : LspNavNat := nav_other_visible;\n'
    'def nav_use_local : LspNavNat := nav_local;\n'
    'def nav_use_private : LspNavNat := nav_private;\n'
    'def nav_use_parameter (nav_visible : LspNavNat) : LspNavNat := nav_visible;\n'
    'def nav_use_first_parameter (nav_visible other : LspNavNat) : LspNavNat := nav_visible;\n'
    'def nav_use_last_parameter (other nav_visible : LspNavNat) : LspNavNat := nav_visible;\n'
    'import "navigation-io.ouro";\n'
    'def nav_use_do : IO LspNavNat :=\n'
    '  do let! nav_visible := io_pure LspNavNat LspNavZero;\n'
    '     io_unit;\n'
    '     io_pure LspNavNat nav_visible;\n'
    'def nav_after_do : LspNavNat := nav_visible;\n'
    'def nav_direct_member : LspNavNat := Direct.nav_original;\n'
    'def nav_other_member : LspNavNat := let label : String := "😀😀😀" in Other.nav_original;\n'
    'def nav_global : LspNavNat := LspNavZero;\n'
    'def nav_shadow (nav_global : LspNavNat) : LspNavNat := nav_global;\n'
    'def nav_literal : String := """\n'
    'def nav_phantom : LspNavNat := Other.nav_original;\n'
    '""";\n'
    '-- Other.nav_original\n')
alias_document.write_bytes(alias_source.encode())
uri = document.as_uri()
second_uri = second_document.as_uri()
alias_uri = alias_document.as_uri()
params = {"textDocument": {"uri": uri}}
position = {**params, "position": {"line": 1, "character": source.splitlines()[1].index("nav_target") + 1}}
prefix = {**params, "position": {"line": 1, "character": source.splitlines()[1].index("nav_target") + len("nav_")}}
replies = queue.Queue()


def receive(pipe):
    try:
        while header := pipe.readline(64):
            assert header.startswith(b"Content-Length: "), header
            size = int(header.split(b":", 1)[1])
            assert 0 < size <= 1048576, header
            separator = pipe.readline(3)
            packet = header + separator + pipe.read(size)
            replies.put(responses(packet.decode())[0])
    except Exception as error:
        replies.put(error)
    finally:
        replies.put(None)


def next_reply():
    result = replies.get(timeout=40)
    if isinstance(result, Exception):
        raise result
    return result


log = directory / "stderr.log"
executable = pathlib.Path(sys.argv[1]).resolve()
if os.name == "nt" and not executable.is_file():
    executable = executable.with_name(executable.name + ".exe")
with log.open("wb") as stderr, subprocess.Popen(
    [str(executable)], executable=str(executable),
    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=stderr,
    env={**os.environ, "OURO_ROOT": sys.argv[2]},
) as server:
    reader = threading.Thread(target=receive, args=(server.stdout,), daemon=True)
    reader.start()

    def send(method, arguments, request_id=None):
        message = {"jsonrpc": "2.0", "method": method, "params": arguments}
        if request_id is not None:
            message["id"] = request_id
        server.stdin.write(frame(message).encode())
        server.stdin.flush()

    def request(request_id, method, arguments):
        send(method, arguments, request_id)
        reply = next_reply()
        assert reply is not None and reply.get("id") == request_id, reply
        return reply["result"]

    def clean_diagnostics(document_uri=uri, version=1):
        message = next_reply()
        assert message is not None and message.get("method") == "textDocument/publishDiagnostics", message
        expected = {"uri": document_uri, "diagnostics": []}
        if version is not None:
            expected["version"] = version
        assert message["params"] == expected, message

    def completion(request_id, labels):
        items = request(request_id, "textDocument/completion", prefix)
        assert [item["label"] for item in items] == labels, items
        return items

    def workspace(request_id, names, dependency_line):
        items = request(request_id, "workspace/symbol", {"query": "nav_"})
        assert [item["name"] for item in items] == names, items
        locations = [item["location"] for item in items if item["name"] == "nav_target"]
        assert len(locations) == names.count("nav_target"), locations
        assert all(location["uri"] == dependency.as_uri() and location["range"]["start"]["line"] == dependency_line
                   for location in locations), locations

    try:
        assert request(801, "initialize", {})["capabilities"]["hoverProvider"]
        send("textDocument/didOpen", {
            "textDocument": {"uri": uri, "languageId": "ouro", "version": 1, "text": source}})
        clean_diagnostics()
        first_completion = completion(810, ["nav_use", "nav_target"])
        assert "Old doc." in first_completion[1]["documentation"], first_completion
        document_items = request(819, "textDocument/documentSymbol", params)
        assert [item["name"] for item in document_items] == ["nav_use"], document_items
        assert document_items[0]["location"]["uri"] == uri, document_items
        edited = source.replace("nav_use", "nav_new")
        assert len(edited) == len(source)
        send("textDocument/didChange", {
            "textDocument": {"uri": uri, "version": 2}, "contentChanges": [{"text": edited}]})
        clean_diagnostics(version=2)
        edited_items = request(824, "textDocument/documentSymbol", params)
        assert [item["name"] for item in edited_items] == ["nav_new"], edited_items
        send("textDocument/didChange", {
            "textDocument": {"uri": uri, "version": 3}, "contentChanges": [{"text": source}]})
        clean_diagnostics(version=3)
        send("textDocument/didChange", {
            "textDocument": {"uri": uri, "version": 2}, "contentChanges": [{"text": edited}]})
        assert request(825, "textDocument/documentSymbol", params) == document_items
        assert completion(811, ["nav_use", "nav_target"]) == first_completion
        saved_document = directory / "saved-main.ouro"
        document.replace(saved_document)
        try:
            document.mkdir()
            completion(817, [])
        finally:
            if document.is_dir():
                document.rmdir()
            saved_document.replace(document)
        assert completion(818, ["nav_use", "nav_target"]) == first_completion
        first = request(802, "textDocument/hover", position)
        assert "Old doc." in first["contents"]["value"], first
        assert request(803, "textDocument/hover", position) == first
        location = request(804, "textDocument/definition", position)
        assert location["uri"] == dependency.as_uri() and location["range"]["start"]["line"] == 2, location
        one_document = ["nav_use", "nav_target"]
        workspace(821, one_document, 2)
        stat = dependency.stat()
        try:
            dependency.write_bytes(new)
            os.utime(dependency, ns=(stat.st_atime_ns, stat.st_mtime_ns))
            workspace(822, one_document, 3)
        finally:
            dependency.write_bytes(old)
            os.utime(dependency, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        workspace(823, one_document, 2)
        send("textDocument/didOpen", {
            "textDocument": {"uri": second_uri, "languageId": "ouro", "version": 1, "text": second_source}})
        clean_diagnostics(second_uri)
        names = ["nav_use", "nav_target", "nav_other", "nav_target"]
        workspace(814, names, 2)

        stat = dependency.stat()
        dependency.write_bytes(new)
        os.utime(dependency, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        workspace(815, names, 3)
        changed_completion = completion(812, ["nav_use", "nav_target"])
        assert "New doc." in changed_completion[1]["documentation"], changed_completion
        location = request(805, "textDocument/definition", position)
        assert location["uri"] == dependency.as_uri() and location["range"]["start"]["line"] == 3, location
        hover = request(806, "textDocument/hover", position)
        assert "New doc." in hover["contents"]["value"], hover

        dependency.unlink()
        workspace(816, ["nav_use", "nav_other"], None)
        assert request(820, "textDocument/documentSymbol", params) == document_items
        completion(813, ["nav_use"])
        assert request(807, "textDocument/definition", position) is None
        assert request(808, "textDocument/hover", position) is None
        send("textDocument/didClose", params)
        clean_diagnostics(version=None)
        # The missing import leaves the second document's dependencies uncertain.
        clean_diagnostics(second_uri)
        send("textDocument/didClose", {"textDocument": {"uri": second_uri}})
        clean_diagnostics(second_uri, version=None)
        send("textDocument/didOpen", {
            "textDocument": {"uri": alias_uri, "languageId": "ouro", "version": 1, "text": alias_source}})
        clean_diagnostics(alias_uri)
        items = request(892, "textDocument/documentSymbol", {"textDocument": {"uri": alias_uri}})
        labels = [item["name"] for item in items]
        assert "nav_literal" in labels and "nav_phantom" not in labels, labels

        def alias_position(prefix, name):
            line, row = next((line, row) for line, row in enumerate(alias_source.splitlines())
                             if row.startswith(prefix))
            character = len(row[:row.rindex(name) + 1].encode("utf-16-le")) // 2
            return {"textDocument": {"uri": alias_uri}, "position": {
                "line": line, "character": character}}

        for request_id, (declaration, name, path, declaration_line, hover_text) in enumerate([
            ("nav_use_visible", "nav_visible", alias_target, 2, "Direct alias target."),
            ("nav_use_other", "nav_other_visible", other_target, 2, "Other alias target."),
            ("nav_use_local", "nav_local", alias_document, 7, "def nav_local"),
            ("nav_after_do", "nav_visible", alias_target, 2, "Direct alias target."),
            ("nav_direct_member", "nav_original", alias_target, 2, "Direct alias target."),
            ("nav_other_member", "nav_original", other_target, 2, "Other alias target."),
        ], start=840):
            params_at_alias = alias_position(f"def {declaration} ", name)
            location = request(request_id, "textDocument/definition", params_at_alias)
            assert location == {"uri": path.as_uri(), "range": {
                "start": {"line": declaration_line, "character": 0},
                "end": {"line": declaration_line, "character": 0}}}, location
            hover = request(request_id + 30, "textDocument/hover", params_at_alias)
            assert hover_text in hover["contents"]["value"], hover
        for request_id, (prefix, name) in enumerate([
            ("def nav_use_private ", "nav_private"),
            ("def nav_use_parameter ", "nav_visible"),
            ("def nav_use_first_parameter ", "nav_visible"),
            ("def nav_use_last_parameter ", "nav_visible"),
            ("def nav_shadow ", "nav_global"),
            ("def nav_phantom ", "nav_original"),
            ("-- Other.nav_original", "nav_original"),
            ("     io_pure LspNavNat nav_visible;", "nav_visible"),
        ], start=850):
            params_at_alias = alias_position(prefix, name)
            assert request(request_id, "textDocument/definition", params_at_alias) is None
            assert request(request_id + 30, "textDocument/hover", params_at_alias) is None
        send("textDocument/didClose", {"textDocument": {"uri": alias_uri}})
        clean_diagnostics(alias_uri, version=None)
        assert request(809, "shutdown", {}) is None
        send("exit", {})
        assert server.wait(timeout=5) == 0
        assert next_reply() is None
    finally:
        if server.poll() is None:
            server.kill()
        server.wait(timeout=5)
        reader.join(timeout=5)
assert log.stat().st_size == 0, log.read_text(encoding="utf-8")
PY
then
	ok "warm navigation reflects unnotified changes and removed imports"
else
	bad navigation-cache "unexpected request, reply, or exit"
fi

# A sibling save must preserve diagnostics for the dirty buffer. Reading
# the saved file in place of the unsaved text would clear the error.
WATCH_DIR="$OUT/watch-root"
mkdir -p "$WATCH_DIR"
WATCH_CLEAN="$WATCH_DIR/dirty.ouro"
WATCH_BROKEN="$WATCH_DIR/watch-broken.ouro"
WATCH_OTHER="$WATCH_DIR/other.ouro"
printf -- 'inductive Nat : Type := | Z : Nat | S : Nat -> Nat;\n\ndef ok : Nat := Z;\n' >"$WATCH_CLEAN"
printf -- '-- @entry broken\n\ndef broken : Nat := no_such_name Z;\n' >"$WATCH_BROKEN"
printf -- 'inductive Nat : Type := | Z : Nat | S : Nat -> Nat;\n\ndef other : Nat := Z;\n' >"$WATCH_OTHER"
WATCH_URI=$(uri_of_path "$WATCH_CLEAN")
WATCH_OTHER_URI=$(uri_of_path "$WATCH_OTHER")
{
	frame '{"jsonrpc":"2.0","id":300,"method":"initialize","params":{"capabilities":{}}}'
	frame '{"jsonrpc":"2.0","method":"initialized","params":{}}'
	frame "{\"jsonrpc\":\"2.0\",\"method\":\"textDocument/didOpen\",\"params\":{\"textDocument\":{\"uri\":\"$WATCH_URI\",\"languageId\":\"ouro\",\"version\":1,\"text\":\"$(json_text "$WATCH_CLEAN")\"}}}"
	frame "{\"jsonrpc\":\"2.0\",\"method\":\"textDocument/didChange\",\"params\":{\"textDocument\":{\"uri\":\"$WATCH_URI\",\"version\":2},\"contentChanges\":[{\"text\":\"$(json_text "$WATCH_BROKEN")\"}]}}"
	frame "{\"jsonrpc\":\"2.0\",\"method\":\"workspace/didChangeWatchedFiles\",\"params\":{\"changes\":[{\"uri\":\"$WATCH_OTHER_URI\",\"type\":2}]}}"
	frame '{"jsonrpc":"2.0","id":301,"method":"shutdown","params":{}}'
	frame '{"jsonrpc":"2.0","method":"exit"}'
} >"$OUT/watch.in"
set +e
OURO_ROOT="$ROOT" "$LSP" <"$OUT/watch.in" >"$OUT/watch.out" 2>"$OUT/watch.err"
watch_status=$?
set -e
tr '\r' '\n' <"$OUT/watch.out" | grep '^{' >"$OUT/watch.jsonl" || true
if [ "$watch_status" -eq 0 ]; then
	ok "watch session exits after shutdown"
else
	bad watch-exit "status=$watch_status"
fi
watch_fail=$(grep -c -- "\"uri\":\"$WATCH_URI\",\"diagnostics\":\[{\"range\"" "$OUT/watch.jsonl" || true)
if [ "$watch_fail" -ge 2 ]; then
	ok "diagnostics-on-watch-keep-unsaved"
else
	bad "diagnostics-on-watch-keep-unsaved" "CHECK_FAIL publishes=$watch_fail want>=2"
fi
# The last publish for the dirty URI must still be the buffer error, not
# a disk-clean wipe.
watch_last=$(grep -- "\"uri\":\"$WATCH_URI\",\"diagnostics\":" "$OUT/watch.jsonl" | tail -n 1 || true)
case "$watch_last" in
*"\"diagnostics\":[]"*)
	bad "diagnostics-on-watch-last" "final publish cleared unsaved CHECK_FAIL"
	;;
*"\"diagnostics\":[{\"range\""*)
	ok "diagnostics-on-watch-last"
	;;
*)
	bad "diagnostics-on-watch-last" "missing final publish"
	;;
esac

if "$PYTHON" - "$LSP" "$ROOT" "$OUT" "$NATIVE_TOOLS" <<'PY'
import os
import pathlib
import shlex
import subprocess
import sys

sys.path.insert(0, str(pathlib.Path("scripts").resolve()))
from ourosmith.surface.tools import frame, responses

executable, workspace, out = (pathlib.Path(value).resolve() for value in sys.argv[1:4])
if os.name == "nt" and not executable.is_file():
    executable = executable.with_name(executable.name + ".exe")
native = bool(sys.argv[4])
directory = out / "snapshot-wire"
directory.mkdir(exist_ok=True)
root_file = directory / "unsaved-root.ouro"
dependency = directory / "dependency.ouro"
bridge = directory / "bridge.ouro"
independent = directory / "independent.ouro"
disk_source = "axiom OldOverlay : Type;\n"
edited_source = "axiom NewOverlay : Type;\n"
dependency.write_bytes(disk_source.encode())
bridge.write_bytes(b'import "dependency.ouro"; axiom from_overlay : NewOverlay;\n')
independent_source = "axiom Independent : Type;\n"
independent.write_bytes(independent_source.encode())
root_source = 'import "bridge.ouro"; axiom RootMarker : Type;\n'


def notice(method, arguments):
    return {"jsonrpc": "2.0", "method": "textDocument/" + method, "params": arguments}


def open_document(path, version, text):
    return notice("didOpen", {"textDocument": {"uri": path.as_uri(), "version": version,
                                               "languageId": "ouro", "text": text}})


def change_document(path, version, text):
    return notice("didChange", {"textDocument": {"uri": path.as_uri(), "version": version},
                                "contentChanges": [{"text": text}]})


def captured(messages, extra_env=None):
    payload = [*messages,
               {"jsonrpc": "2.0", "method": "shutdown", "id": 1001, "params": {}},
               {"jsonrpc": "2.0", "method": "exit"}]
    env = {**os.environ, "OURO_ROOT": str(workspace), **(extra_env or {})}
    result = subprocess.run([str(executable)], input="".join(map(frame, payload)).encode(),
                            capture_output=True, timeout=120, env=env)
    assert result.returncode == 0 and not result.stderr, result
    replies = responses(result.stdout.decode())
    assert replies[-1].get("id") == 1001 and replies[-1]["result"] is None, replies
    return [reply["params"] for reply in replies if reply.get("method") == "textDocument/publishDiagnostics"]


def publications(rows, path):
    return [row for row in rows if row["uri"] == path.as_uri()]


assert not root_file.exists(), root_file
rows = captured([
    open_document(root_file, -1, root_source),
    open_document(dependency, 1, edited_source),
    change_document(root_file, 0, root_source),
    change_document(root_file, -1, "axiom Stale : Type;\n"),
    change_document(dependency, 2, "--" + " " * (512 * 1024)),
    change_document(dependency, 1, edited_source),
    notice("didSave", {"textDocument": {"uri": root_file.as_uri()}}),
    open_document(independent, 1, independent_source),
    change_document(independent, 2, 'import "missing-peer.ouro"; ' + independent_source),
    notice("didClose", {"textDocument": {"uri": independent.as_uri()}}),
    change_document(dependency, 3, edited_source),
    notice("didSave", {"textDocument": {"uri": root_file.as_uri()}}),
    notice("didClose", {"textDocument": {"uri": dependency.as_uri()}}),
    notice("didSave", {"textDocument": {"uri": root_file.as_uri()}}),
])
root_rows = publications(rows, root_file)
assert [item.get("version") for item in root_rows] == [-1, -1, 0, 0, 0, 0, 0, 0, 0], root_rows
initial, invalidated, edited, rejected, blocked, recovered, updated, closed, saved = [
    item["diagnostics"] for item in root_rows
]
assert initial and initial[0]["code"] != "TOOL_ERROR", initial
assert invalidated == rejected == recovered == closed == [], root_rows
dependency_rows = publications(rows, dependency)
assert [item.get("version") for item in dependency_rows] == [1, 2, 3, None], dependency_rows
assert dependency_rows[1]["diagnostics"][0]["message"] == "open document source is unavailable", dependency_rows
if native:
    assert edited == updated == [], root_rows
    assert blocked and "unavailable" in blocked[0]["message"], blocked
else:
    for diagnostics in (edited, blocked, updated):
        assert len(diagnostics) == 1 and diagnostics[0]["code"] == "TOOL_ERROR", diagnostics
        assert diagnostics[0]["message"] == "hosted checker cannot read unsaved workspace imports", diagnostics
assert saved and saved[0]["code"] != "TOOL_ERROR", saved
independent_rows = publications(rows, independent)
assert [item.get("version") for item in independent_rows] == [1, 2, None], independent_rows
plain, missing, departed = [item["diagnostics"] for item in independent_rows]
assert plain == departed == [] and missing and missing[0]["code"] == "CHECK_FAIL", independent_rows
assert "missing-peer.ouro" in missing[0]["message"], missing
assert not root_file.exists() and dependency.read_bytes() == disk_source.encode(), rows

if native:
    directive = directory / "unsaved directive.ouro"
    prefix = 'def text := "😀"; '
    column = len(prefix.encode("utf-16-le")) // 2
    rows = publications(captured([
        open_document(directive, 1, prefix + "#reflect Missing as info;"),
        change_document(directive, 2, "-- changed\r\n  #assert ;"),
    ]), directive)
    assert [row["version"] for row in rows] == [1, 2], rows
    for row, (code, line, col) in zip(rows, [("OURO-META-001", 0, column), ("OURO-META-005", 1, 2)]):
        error, = row["diagnostics"]
        assert error["code"] == code and error["severity"] == 1, error
        assert error["range"] == {"start": {"line": line, "character": col},
                                  "end": {"line": line, "character": col + 1}}, error
else:
    checker = directory / "position-check.py"
    checker.write_text(
        'import pathlib, sys\n'
        'assert sys.argv[1] == "check", sys.argv\n'
        'path = pathlib.Path(sys.argv[2])\n'
        'text = path.read_bytes()\n'
        "assert text.startswith(b'import \"../') and text.endswith(b'\\r\\n'), text\n"
        'column = text.splitlines()[0].index(b"missing") + 1\n'
        'print(f"OURO-POSITION error {path.name}:1:{column} invalid name")\n'
        'raise SystemExit(1)\n',
        encoding="utf-8", newline="\n",
    )
    wrapper = directory / "position-check.sh"
    program = " ".join(shlex.quote(path) for path in (pathlib.Path(sys.executable).as_posix(), checker.as_posix()))
    wrapper.write_text(f'exec {program} "$@"\n', encoding="utf-8", newline="\n")
    position_file = directory / "position-root.ouro"
    source = 'import "dependency.ouro"; def x : String := let text : String := "雪😀" in missing;\r\n'
    prefix = source[:source.index("missing")]
    column = len(prefix.encode("utf-16-le")) // 2
    rows = publications(captured([open_document(position_file, 1, source)],
                                 {"OURO_TEST_CHECK": wrapper.as_posix()}), position_file)
    assert len(rows) == 1 and rows[0]["version"] == 1, rows
    diagnostics = rows[0]["diagnostics"]
    assert len(diagnostics) == 1 and diagnostics[0]["code"] == "OURO-POSITION", diagnostics
    assert diagnostics[0]["range"] == {"start": {"line": 0, "character": column},
                                        "end": {"line": 0, "character": column + 1}}, diagnostics
PY
then
	ok "versioned workspace diagnostics and hosted import position mapping"
else
	bad workspace-snapshot "unexpected version, diagnostics, or source modification"
fi

# Hosted checks need scratch storage. The native worker receives the original bytes.
SCRATCH_ROOT=$(mktemp -d "$OUT/no-scratch-XXXXXX")
SCRATCH_DOC="$SCRATCH_ROOT/main.ouro"
printf 'inductive Nat : Type := | Z : Nat;\ndef good : Nat := Z;\n' >"$SCRATCH_DOC"
SCRATCH_URI=$(uri_of_path "$SCRATCH_DOC")
{
	frame '{"jsonrpc":"2.0","id":109,"method":"initialize","params":{"capabilities":{}}}'
	frame "{\"jsonrpc\":\"2.0\",\"method\":\"textDocument/didOpen\",\"params\":{\"textDocument\":{\"uri\":\"$SCRATCH_URI\",\"languageId\":\"ouro\",\"version\":1,\"text\":\"$(json_text "$SCRATCH_DOC")\"}}}"
	frame "{\"jsonrpc\":\"2.0\",\"method\":\"textDocument/didChange\",\"params\":{\"textDocument\":{\"uri\":\"$SCRATCH_URI\",\"version\":2},\"contentChanges\":[{\"text\":\"$(json_text "$BROKEN")\"}]}}"
	frame "{\"jsonrpc\":\"2.0\",\"method\":\"textDocument/didClose\",\"params\":{\"textDocument\":{\"uri\":\"$SCRATCH_URI\"}}}"
	frame '{"jsonrpc":"2.0","id":110,"method":"shutdown","params":{}}'
	frame '{"jsonrpc":"2.0","method":"exit"}'
} >"$OUT/scratch-failure.in"
set +e
OURO_ROOT="$SCRATCH_ROOT" "$LSP" <"$OUT/scratch-failure.in" \
	>"$OUT/scratch-failure.out" 2>"$OUT/scratch-failure.err"
scratch_status=$?
set -e
if [ "$scratch_status" -eq 0 ] && [ ! -s "$OUT/scratch-failure.err" ] &&
	"$PYTHON" - "$OUT/scratch-failure.out" "$SCRATCH_URI" "$NATIVE_TOOLS" <<'PY'
import pathlib, sys
sys.path.insert(0, str(pathlib.Path("scripts").resolve()))
from ourosmith.surface.tools import responses
messages = responses(pathlib.Path(sys.argv[1]).read_bytes().decode("utf-8"))
publications = [m["params"] for m in messages
                if m.get("method") == "textDocument/publishDiagnostics" and m["params"]["uri"] == sys.argv[2]]
assert len(publications) == 3, publications
assert [item.get("version") for item in publications] == [1, 2, None], publications
diagnostics = [item["diagnostics"] for item in publications]
if sys.argv[3]:
    assert diagnostics[0] == [] and diagnostics[1], diagnostics
    assert diagnostics[1][0]["code"] != "TOOL_ERROR", diagnostics
else:
    for rows in diagnostics[:2]:
        assert len(rows) == 1, rows
        assert rows[0]["code"] == "TOOL_ERROR", rows
        assert rows[0]["severity"] == 1, rows
        assert rows[0]["message"] == "could not create checker scratch file", rows
assert diagnostics[2] == [], diagnostics
assert any(m.get("id") == 110 and m.get("result", "missing") is None for m in messages), messages
PY
then
	ok "native snapshot and hosted scratch failure retain versions until close"
else
	bad scratch-failure "status=$scratch_status or unexpected diagnostic protocol"
fi

if "$PYTHON" - "$LSP" "$ROOT" <<'PY'
import json
import os
import pathlib
import subprocess
import sys

sys.path.insert(0, str(pathlib.Path("scripts").resolve()))
from ourosmith.surface.tools import frame, responses


def padded_header(message, size):
    body = json.dumps(message, separators=(",", ":")).encode()
    prefix = f"Content-Length: {len(body)}\r\nX-Fill: ".encode()
    header = prefix + b"x" * (size - len(prefix) - 4) + b"\r\n\r\n"
    assert len(header) == size
    return header + body


def run(data):
    return subprocess.run([sys.argv[1]], input=data, capture_output=True,
                          env={**os.environ, "OURO_ROOT": sys.argv[2]}, timeout=10)


sizes = (64, 65, 66, 67, 68, 4095)
initializations = b"".join(padded_header({"jsonrpc": "2.0", "id": size,
                                          "method": "initialize", "params": {}}, size)
                           for size in sizes)
shutdown = frame({"jsonrpc": "2.0", "id": 1, "method": "shutdown"}).encode()
exit_notice = frame({"jsonrpc": "2.0", "method": "exit"}).encode()
accepted = run(initializations + shutdown + exit_notice)
assert accepted.returncode == 0 and not accepted.stderr, accepted
assert [message["id"] for message in responses(accepted.stdout.decode())] == [*sizes, 1]

too_long = padded_header({"jsonrpc": "2.0", "id": 2, "method": "initialize", "params": {}}, 4096)
padded = padded_header({"jsonrpc": "2.0", "id": 3, "method": "initialize", "params": {}}, 130)
first_chunk_nul = padded.replace(b"X-Fill: x", b"X-Fill: \0", 1)
last_chunk_nul = padded.replace(b"x\r\n\r\n", b"\0\r\n\r\n", 1)
assert b"\0" in first_chunk_nul and b"\0" in last_chunk_nul
for invalid in (too_long, too_long[:100], first_chunk_nul, last_chunk_nul):
    rejected = run(invalid)
    assert rejected.returncode == 1 and not rejected.stdout and not rejected.stderr, rejected
PY
then
	ok "header chunks keep frame boundaries and the exact header limit"
else
	bad header-framing "padded header or cutoff changed the protocol"
fi

# Oversized framing is rejected from the header, and a valid value one level
# beyond the JSON nesting budget receives a parse error without killing the
# subsequent shutdown handshake.
set +e
printf 'Content-Length: 1048577\r\n\r\n' | OURO_ROOT="$ROOT" "$LSP" \
	>"$OUT/oversize.out" 2>"$OUT/oversize.err"
oversize_status=$?
set -e
if [ "$oversize_status" -eq 1 ] && [ ! -s "$OUT/oversize.out" ] && [ ! -s "$OUT/oversize.err" ]; then
	ok "oversized frame rejected before body read"
else
	bad oversized-frame "status=$oversize_status stdout=$(wc -c <"$OUT/oversize.out") stderr=$(wc -c <"$OUT/oversize.err")"
fi
DEEP=$(awk 'BEGIN { for (i=0;i<129;i++) printf "["; printf "0"; for (i=0;i<129;i++) printf "]" }')
{
	frame "$DEEP"
	frame '{"jsonrpc":"2.0","id":105,"method":"shutdown","params":{}}'
	frame '{"jsonrpc":"2.0","method":"exit"}'
} >"$OUT/deep.in"
set +e
OURO_ROOT="$ROOT" "$LSP" <"$OUT/deep.in" >"$OUT/deep.out" 2>"$OUT/deep.err"
deep_status=$?
set -e
if [ "$deep_status" -eq 0 ] && grep -q '"code":-32700' "$OUT/deep.out"; then
	ok "deep JSON rejected and server stayed responsive"
else
	bad deep-json "status=$deep_status"
fi

# The frame stays below 1 MiB, but its full-sync document exceeds the retained
# 512 KiB limit. This also exercises a long JSON string through the linear
# byte cursor and proves the server remains responsive afterwards.
BIG_DOC="$ATTACK_ROOT/big.ouro"
awk 'BEGIN { for (i=0;i<540000;i++) printf "a"; printf "\n" }' >"$BIG_DOC"
BIG_URI=$(uri_of_path "$BIG_DOC")
{
	frame '{"jsonrpc":"2.0","id":106,"method":"initialize","params":{"capabilities":{}}}'
	frame "{\"jsonrpc\":\"2.0\",\"method\":\"textDocument/didOpen\",\"params\":{\"textDocument\":{\"uri\":\"$BIG_URI\",\"languageId\":\"ouro\",\"version\":1,\"text\":\"$(json_text "$BIG_DOC")\"}}}"
	frame "{\"jsonrpc\":\"2.0\",\"id\":107,\"method\":\"textDocument/completion\",\"params\":{\"textDocument\":{\"uri\":\"$BIG_URI\"},\"position\":{\"line\":0,\"character\":1}}}"
	frame '{"jsonrpc":"2.0","id":108,"method":"shutdown","params":{}}'
	frame '{"jsonrpc":"2.0","method":"exit"}'
} >"$OUT/big.in"
set +e
OURO_ROOT="$ATTACK_ROOT" OURO_LSP_OURO1=/dev/null \
	"$LSP" <"$OUT/big.in" >"$OUT/big.out" 2>"$OUT/big.err"
big_status=$?
set -e
if [ "$big_status" -eq 0 ] && grep -q '"id":107,"result":\[\]' "$OUT/big.out"; then
	ok "over-limit document rejected after bounded linear JSON parse"
else
	bad document-limit "status=$big_status"
fi

if "$PYTHON" - "$LSP" "$ROOT" <<'PY'
import os
import pathlib
import subprocess
import sys

sys.path.insert(0, str(pathlib.Path("scripts").resolve()))
from ourosmith.surface.tools import frame, responses


def packet(method, request_id=None, params=None):
    message = {"jsonrpc": "2.0", "method": method}
    if request_id is not None:
        message["id"] = request_id
    if params is not None:
        message["params"] = params
    return frame(message).encode()


def run(data, status):
    session = subprocess.run([sys.argv[1]], input=data, capture_output=True,
                             env={**os.environ, "OURO_ROOT": sys.argv[2]}, timeout=10)
    assert session.returncode == status and not session.stderr, (session.returncode, session.stderr)
    return responses(session.stdout.decode())


startup = packet("initialize", 1, {"processId": None, "rootUri": None, "capabilities": {}})
requests = startup + packet("initialized", params={}) + packet("workspace/symbol", 2, {"query": ""})
shutdown = packet("shutdown", 3)
replies = run(requests + shutdown + packet("exit"), 0)
assert [reply["id"] for reply in replies] == [1, 2, 3], replies
assert replies[1]["result"] == [] and replies[2]["result"] is None, replies
assert run(requests, 1) == replies[:2]
assert run(requests + shutdown, 0) == replies
PY
then
	ok "session handles exit and EOF according to shutdown state"
else
	bad session-lifecycle "unexpected reply or exit status after exit or EOF"
fi

if find "$ROOT/_build" "$ATTACK_BUILD" -maxdepth 1 -type f -name 'ouro_tmp_*' -print -quit | grep -q .; then
	bad scratch-cleanup "unique LSP scratch remains"
else
	ok "unique LSP scratch cleaned after success and failure"
fi
if grep -q 'ouro-lsp-format\.ouro\|ouro-lsp-buf\.ouro' tools/lsp.ouro; then
	bad fixed-scratch "fixed scratch name remains in LSP source"
else
	ok "fixed scratch names removed"
fi

if [ -n "$NATIVE_TOOLS" ]; then
	"$PYTHON" "$ROOT/scripts/native_suite_tools.py" --directory "$NATIVE_TOOLS" --suite lsp \
		--receipt "$OUT/native-candidates.json" --verify
fi

if [ "$fail" -ne 0 ]; then
	echo "LSP_SUITE: FAIL rows=$rows failures=$fail out=$OUT" >&2
	exit 1
fi
echo "LSP_SUITE: PASS rows=$rows out=$OUT"
exit 0
