#!/usr/bin/env sh
# Compatibility launcher; ouro-fmt owns formatter suite cases and assertions.
set -eu
ulimit -s unlimited 2>/dev/null || true
ROOT=$(CDPATH='' cd "$(dirname "$0")/.." && pwd)
cd "$ROOT"

OUT="${FMT_SUITE_OUT:-$ROOT/_build/fmt_suite}"
mkdir -p "$OUT"
# shellcheck source=scripts/python.sh
. "$ROOT/scripts/python.sh"
FIXTURES=$("$PYTHON" "$ROOT/scripts/ouro_smith.py" prepare --group fmt)

CC_BIN="${CC:-cc}"
command -v "$CC_BIN" >/dev/null 2>&1 || CC_BIN=gcc
if ! command -v "$CC_BIN" >/dev/null 2>&1; then
	echo "FMT_SUITE: SKIP no system C compiler" >&2
	exit 0
fi

FMT="$OUT/ouro-fmt"
# The native builder resolves the destination before installing the image.
for image in "$FMT" "$FMT.exe"; do
	if [ -L "$image" ]; then
		rm -f "$image"
	fi
done
if ! OURO_BUILD_TOOL_MODE=native sh "$ROOT/scripts/build_tool.sh" tools/fmt.ouro "$FMT" >"$OUT/build.log" 2>&1; then
	echo "FMT_SUITE: FAIL build" >&2
	tail -n 20 "$OUT/build.log" >&2
	exit 1
fi

fmt_suffix=$("$PYTHON" -c 'import os, sys; sys.stdout.write(".exe" if os.name == "nt" else "")')
FMT="$FMT$fmt_suffix"
if [ ! -x "$FMT" ]; then
	printf 'FMT_SUITE: FAIL prepared native formatter unavailable: %s\n' "$FMT" >&2
	exit 1
fi
printf '%s\n' 'def argument_value : Nat :=0;' >"$OUT/arguments.original"
printf '%s\n' 'def argument_value : Nat := 0;' >"$OUT/arguments-clean.ouro"
argument_refusal() {
	name=$1
	shift
	cp "$OUT/arguments.original" "$OUT/arguments.ouro"
	set +e
	"$FMT" "$@" >"$OUT/arguments-$name.out" 2>"$OUT/arguments-$name.err"
	status=$?
	set -e
	test "$status" -eq 2
	test ! -s "$OUT/arguments-$name.out"
	grep -F 'fmt: invalid arguments' "$OUT/arguments-$name.err" >/dev/null
	cmp "$OUT/arguments.original" "$OUT/arguments.ouro"
}
argument_refusal unknown-value --write --unknown=1 "$OUT/arguments.ouro"
argument_refusal unknown-flag --write "$OUT/arguments.ouro" --unknown
argument_refusal unknown-short --write -x "$OUT/arguments.ouro"
argument_refusal bool-value --write=true "$OUT/arguments.ouro"
argument_refusal conflicting --check --write "$OUT/arguments.ouro"
argument_refusal conflicting-clean --check --write "$OUT/arguments-clean.ouro"
argument_refusal selftest-write --selftest --write "$OUT/arguments.ouro"
argument_refusal selftest-positional --selftest "$OUT/arguments.ouro"
argument_refusal selftest-missing --selftest --out
argument_refusal selftest-empty --selftest --out=
argument_refusal selftest-unknown --selftest --unknown=1
argument_refusal worker-write --selftest-worker=clean --write
argument_refusal mixed-workers --selftest-worker=clean --selftest-plan
argument_refusal orphan-tree-flag --tree-failed "$OUT/arguments.ouro"
argument_refusal orphan-probe-flag --selftest-probe-failure "$OUT/arguments.ouro"

checker_dir="$OUT/formatter-checker"
mkdir -p "$checker_dir"
missing_import="$checker_dir/compiler rejected source.ouro"
printf '%s\n' 'import "absent.ouro";' 'axiom Value : Type;  ' >"$checker_dir/missing.original"
cp "$checker_dir/missing.original" "$missing_import"
set +e
"$FMT" --write "$missing_import" >"$checker_dir/missing.out" 2>"$checker_dir/missing.err"
missing_status=$?
set -e
test "$missing_status" -eq 1
test ! -s "$checker_dir/missing.out"
grep -F 'collect_units: missing' "$checker_dir/missing.err" >/dev/null
cmp "$checker_dir/missing.original" "$missing_import"

rejected_snippet="$checker_dir/snippet.ouro"
printf '%s\n' 'def snippet : Type :=unbound_value;' >"$rejected_snippet"
printf '%s\n' 'def snippet : Type := unbound_value;' >"$checker_dir/snippet.expected"
"$FMT" --write "$rejected_snippet" >"$checker_dir/snippet.out" 2>"$checker_dir/snippet.err"
grep -F 'formatted ' "$checker_dir/snippet.out" >/dev/null
test ! -s "$checker_dir/snippet.err"
cmp "$checker_dir/snippet.expected" "$rejected_snippet"

SOURCE_WRITE="$OUT/quality-source-write"
if ! OURO_BUILD_TOOL_MODE=native sh "$ROOT/scripts/build_tool.sh" tests/quality_source_write_driver.ouro "$SOURCE_WRITE" >"$OUT/source-write.build" 2>&1; then
	echo "FMT_SUITE: FAIL source transaction driver build" >&2
	tail -n 20 "$OUT/source-write.build" >&2
	exit 1
fi
if [ -f "$SOURCE_WRITE.exe" ]; then SOURCE_WRITE="$SOURCE_WRITE.exe"; fi
"$PYTHON" scripts/fs_replace_suite.py --driver "$SOURCE_WRITE" --fmt "$FMT" \
	--out "$OUT/source-transactions"

# Exercise the public IO path as well as pure formatting cases. Both UTF-8
# argv and the write target must survive spaces and non-ASCII directory names.
unicode_dir="$OUT/каталог с пробелами"
unicode_file="$unicode_dir/漢字 file.ouro"
mkdir -p "$unicode_dir"
printf '%s\n' 'def unicode_value : Nat :=0;' >"$unicode_file"
printf '%s\n' 'def unicode_value : Nat := 0;' >"$OUT/unicode.expected"
set +e
"$FMT" --check "$unicode_file" >"$OUT/unicode-check.out" 2>"$OUT/unicode-check.err"
unicode_status=$?
set -e
test "$unicode_status" -eq 1
grep -F '漢字 file.ouro: needs formatting' "$OUT/unicode-check.err" >/dev/null
"$FMT" --write "$unicode_file" >"$OUT/unicode-write.out" 2>"$OUT/unicode-write.err"
cmp "$OUT/unicode.expected" "$unicode_file"
"$FMT" --check "$unicode_file"
"$FMT" --write "$unicode_file" >"$OUT/unicode-repeat.out" 2>"$OUT/unicode-repeat.err"
test ! -s "$OUT/unicode-repeat.out"
test ! -s "$OUT/unicode-repeat.err"
cmp "$OUT/unicode.expected" "$unicode_file"

# Directories select sorted .ouro files. Build/cache trees stay skipped unless
# a file under them is named explicitly. Empty scopes stay fail-closed.
dir_root="$OUT/dir-case"
mkdir -p "$dir_root/sub" "$dir_root/_build" "$OUT/empty-dir" "$OUT/notes-only"
printf '%s\n' 'def dirty_value : Nat :=0;' >"$dir_root/dirty.ouro"
printf '%s\n' 'def clean_value : Nat := 0;' >"$dir_root/clean.ouro"
printf '%s\n' 'def nested_value : Nat :=0;' >"$dir_root/sub/nested.ouro"
printf '%s\n' 'def ignored_value : Nat :=0;' >"$dir_root/_build/ignored.ouro"
printf '%s\n' 'def note_value : Nat :=0;' >"$dir_root/note.txt"
cp "$dir_root/_build/ignored.ouro" "$OUT/ignored.original"
cp "$dir_root/note.txt" "$OUT/note.original"
printf '%s\n' 'def notes_only : Nat :=0;' >"$OUT/notes-only/readme.txt"
cp "$dir_root/clean.ouro" "$OUT/dir-clean.original"
printf '%s\n' 'def dirty_value : Nat := 0;' >"$OUT/dir-dirty.expected"
printf '%s\n' 'def nested_value : Nat := 0;' >"$OUT/dir-nested.expected"
set +e
"$FMT" --check "$dir_root" >"$OUT/dir-check.out" 2>"$OUT/dir-check.err"
dir_check_status=$?
set -e
test "$dir_check_status" -eq 1
test ! -s "$OUT/dir-check.out"
grep -F 'dirty.ouro: needs formatting' "$OUT/dir-check.err" >/dev/null
grep -F 'nested.ouro: needs formatting' "$OUT/dir-check.err" >/dev/null
if grep -F 'clean.ouro' "$OUT/dir-check.err" >/dev/null; then
	echo "FMT_SUITE: FAIL clean directory member reported" >&2
	exit 1
fi
if grep -F 'ignored.ouro' "$OUT/dir-check.err" >/dev/null; then
	echo "FMT_SUITE: FAIL skipped _build member reported" >&2
	exit 1
fi
if grep -F 'note.txt' "$OUT/dir-check.err" >/dev/null; then
	echo "FMT_SUITE: FAIL non-ouro directory member reported" >&2
	exit 1
fi
cmp "$OUT/ignored.original" "$dir_root/_build/ignored.ouro"
cmp "$OUT/note.original" "$dir_root/note.txt"
"$FMT" --write "$dir_root" >"$OUT/dir-write.out" 2>"$OUT/dir-write.err"
cmp "$OUT/dir-dirty.expected" "$dir_root/dirty.ouro"
cmp "$OUT/dir-nested.expected" "$dir_root/sub/nested.ouro"
cmp "$OUT/dir-clean.original" "$dir_root/clean.ouro"
cmp "$OUT/ignored.original" "$dir_root/_build/ignored.ouro"
cmp "$OUT/note.original" "$dir_root/note.txt"
grep -F 'formatted ' "$OUT/dir-write.out" >/dev/null
grep -F 'dirty.ouro' "$OUT/dir-write.out" >/dev/null
grep -F 'nested.ouro' "$OUT/dir-write.out" >/dev/null
if grep -F 'ignored.ouro' "$OUT/dir-write.out" >/dev/null; then
	echo "FMT_SUITE: FAIL skipped _build member written" >&2
	exit 1
fi
"$FMT" --check "$dir_root"
"$FMT" --write "$dir_root" >"$OUT/dir-repeat.out" 2>"$OUT/dir-repeat.err"
test ! -s "$OUT/dir-repeat.out"
test ! -s "$OUT/dir-repeat.err"
set +e
"$FMT" --check "$dir_root/_build/ignored.ouro" >"$OUT/dir-explicit.out" 2>"$OUT/dir-explicit.err"
explicit_status=$?
set -e
test "$explicit_status" -eq 1
grep -F 'ignored.ouro: needs formatting' "$OUT/dir-explicit.err" >/dev/null
set +e
"$FMT" --write "$OUT/empty-dir" >"$OUT/empty-dir.out" 2>"$OUT/empty-dir.err"
empty_status=$?
"$FMT" --check "$OUT/notes-only" >"$OUT/notes-only.out" 2>"$OUT/notes-only.err"
notes_status=$?
"$FMT" --check "$OUT/missing-dir.ouro" "$dir_root/clean.ouro" >"$OUT/mixed-missing.out" 2>"$OUT/mixed-missing.err"
mixed_status=$?
set -e
test "$empty_status" -eq 1
test ! -s "$OUT/empty-dir.out"
grep -F 'empty-dir: no .ouro files' "$OUT/empty-dir.err" >/dev/null
test "$notes_status" -eq 1
grep -F 'notes-only: no .ouro files' "$OUT/notes-only.err" >/dev/null
test "$mixed_status" -eq 1
grep -F 'missing-dir.ouro: no such file' "$OUT/mixed-missing.err" >/dev/null
if grep -F 'clean.ouro: needs formatting' "$OUT/mixed-missing.err" >/dev/null; then
	echo "FMT_SUITE: FAIL clean sibling reported after missing path" >&2
	exit 1
fi

FMT_SUITE_DISPLAY_OUT="$OUT"
MSYS2_ENV_CONV_EXCL="${MSYS2_ENV_CONV_EXCL:+$MSYS2_ENV_CONV_EXCL;}FMT_SUITE_DISPLAY_OUT"
export FMT_SUITE_DISPLAY_OUT MSYS2_ENV_CONV_EXCL
PROBE=$("$FMT" --selftest-plan "--out=$OUT" "$@")
LAUNCHER="$OUT/.fmt-selftest-launcher.sh"
exec sh "$LAUNCHER" "$FMT" "$OUT" "$OUT" "$PROBE" "$LAUNCHER" "$FIXTURES"
