#!/bin/sh
set -eu
phase=all
shard=
usage='usage: lint_suite.sh [--phase=all|fixtures|production|shed|contracts] [--shard=1/4|2/4|3/4|4/4]'
case "$#" in
0) ;;
1)
	case "$1" in
	--phase=shed|--phase=clippy) phase=clippy ;;
	--phase=all|--phase=fixtures|--phase=production|--phase=contracts) phase=${1#--phase=} ;;
	*)
		printf '%s\n' "$usage" >&2
		exit 2
		;;
	esac
	;;
2)
	if [ "$1" != --phase=production ]; then
		printf '%s\n' "$usage" >&2
		exit 2
	fi
	phase=production
	case "$2" in
	--shard=1/4|--shard=2/4|--shard=3/4|--shard=4/4) shard=${2#--shard=} ;;
	*)
		printf '%s\n' "$usage" >&2
		exit 2
		;;
	esac
	;;
*)
	printf '%s\n' "$usage" >&2
	exit 2
	;;
esac
ROOT=$(CDPATH='' cd "$(dirname "$0")/.." && pwd)
cd "$ROOT"
ulimit -s unlimited 2>/dev/null || true
# shellcheck source=scripts/python.sh
. "$ROOT/scripts/python.sh"
if [ -z "${PYTHON:-}" ]; then
	echo "LINT_SUITE: FAIL no working Python" >&2
	exit 127
fi
# shellcheck source=scripts/quality_timing.sh
. "$ROOT/scripts/quality_timing.sh"
quality_shadow_report=
case "$phase:${OURO_CI_GATE_NAME:-lint-clippy}" in
all:lint-clippy|clippy:lint-clippy|contracts:lint-clippy|contracts:lint-semantic-contracts)
	quality_shadow_init lint "$phase"
	;;
esac
if [ "$phase" != production ]; then
	unset OURO_CI_PREPARED_LINT
fi
lint_stage=${OURO_CI_LINT_STAGE:-}
case "$lint_stage" in
'') ;;
setup|worker)
	if [ "$phase" != production ] || [ -z "$shard" ] || [ "${OURO_CI_PREPARED_LINT:-}" != 1 ] ||
		[ -z "${OURO_CI_LINT_WORK_DIR:-}" ]; then
		echo "LINT_SUITE: FAIL production stage requires a prepared shard and a work directory" >&2
		exit 2
	fi
	if [ "$lint_stage" = worker ] && [ -z "${OURO_CI_LINT_SUBSHARD:-}" ]; then
		echo "LINT_SUITE: FAIL production worker requires a subshard" >&2
		exit 2
	fi
	;;
*)
	echo "LINT_SUITE: FAIL invalid production stage $lint_stage" >&2
	exit 2
	;;
esac

if [ "$phase" = all ] || [ "$phase" = fixtures ]; then
	"$PYTHON" "$ROOT/scripts/quality_shadow_test.py" QualityShadowTests
	"$PYTHON" "$ROOT/scripts/tool_preparation_suite.py"
	"$PYTHON" "$ROOT/scripts/bench_suite.py" --quality-selftest
	"$PYTHON" "$ROOT/tests/clippy_semantic/session_protocol.py" --selftest
fi

clippy_timing_start() {
	clippy_started_at=$(date +%s 2>/dev/null) || clippy_started_at=
}

clippy_timing_finish() {
	clippy_finished_at=$(date +%s 2>/dev/null) || clippy_finished_at=
	clippy_elapsed_s=unavailable
	case "$clippy_started_at:$clippy_finished_at" in
	:*|*:|*:*:*|*[!0-9:]*) ;;
	*)
		if [ "$clippy_finished_at" -ge "$clippy_started_at" ]; then
			clippy_elapsed_s=$((clippy_finished_at - clippy_started_at))
		fi
		;;
	esac
	printf 'LINT_SUITE_TIMING %s rc=%s elapsed_s=%s\n' "$1" "$2" "$clippy_elapsed_s" >&2 || :
}

BIN="${OURO_C_BUILD_DIR:-_build/c}/ouro-lint"
compiler="${BIN%/*}/ouro1"
suite_lint=0
if [ -n "${OURO_PR_LINT_TOOLS:-}" ] && [ -z "${OURO1_COMPILER:-}" ] && [ "${OURO_CACHE:-}" != 0 ] &&
	[ "$(CDPATH='' cd "${BIN%/*}" 2>/dev/null && pwd -P)" = "$OURO_PR_LINT_TOOLS" ]; then
	suite_lint=1
fi

prepare_lint_tool() {
	if [ "$suite_lint" = 1 ]; then
		"$PYTHON" "$ROOT/scripts/native_tool_build.py" "$1" "$2" --compiler "$compiler" --verify-published
	else
		OURO_BUILD_TOOL_MODE=native sh "$ROOT/scripts/build_tool.sh" "$1" "$2"
	fi
}

# The builder checks the complete source/compiler/build receipt. A short mtime
# list misses changes to imports and build-owned Windows process metadata.
if [ "$phase" = clippy ] || [ "$phase" = contracts ]; then
	clippy_timing_start
	lint_prepare_start=$(quality_clock_ms)
	clippy_prepare_status=0
	prepare_lint_tool tools/clippy/main.ouro \
		"${OURO_C_BUILD_DIR:-_build/c}/ouro-clippy-grade-firewall" || clippy_prepare_status=$?
	clippy_timing_finish clippy-prepare "$clippy_prepare_status"
	quality_timing_finish lint prepare clippy-reporter "$clippy_prepare_status" "$lint_prepare_start"
	[ "$clippy_prepare_status" -eq 0 ] || exit "$clippy_prepare_status"
elif [ "${OURO_CI_PREPARED_LINT:-}" != 1 ]; then
	lint_prepare_start=$(quality_clock_ms)
	lint_prepare_status=0
	prepare_lint_tool tools/lint.ouro "$BIN" || lint_prepare_status=$?
	quality_timing_finish lint prepare lint-bundle "$lint_prepare_status" "$lint_prepare_start"
	[ "$lint_prepare_status" -eq 0 ] || exit "$lint_prepare_status"
fi

lint_launcher_prepared=${OURO_CI_PREPARED_LINT:-0}
# Reuse the published bundle when the suite and launcher select the same producer.
if [ "$suite_lint" = 1 ] || { [ "${OURO_CACHE:-}" = 0 ] && [ -n "${OURO_C_BUILD_DIR:-}" ] && [ -z "${OURO1_COMPILER:-}" ]; }; then
	lint_launcher_prepared=1
fi

run_suite_lint() {
	OURO_CI_PREPARED_LINT="$lint_launcher_prepared" sh "$ROOT/scripts/ouro1.sh" lint "$@"
}

if [ "$phase" = contracts ]; then
	out="${LINT_SUITE_OUT:-$ROOT/_build/tmp/lint_suite-contracts}"
else
	out="${LINT_SUITE_OUT:-$ROOT/_build/tmp/lint_suite}"
fi
if [ "$lint_stage" != worker ]; then
	mkdir -p "$out"
fi
out=$(CDPATH='' cd "$out" && pwd)
stage_out="$out"
if [ -n "$lint_stage" ]; then
	stage_out=$(CDPATH='' cd "$OURO_CI_LINT_WORK_DIR" && pwd)
fi
quality_inputs="$out/quality-input-tests"
quality_diagnostics="$out/quality-diagnostic-tests"
semantic_perf="$out/clippy-semantic-performance"
semantic_session="$out/clippy-session-laws"
semantic_wire="$out/clippy-session-wire-laws"
session_worker="${BIN%/*}/ouro-clippy-structural"
pkg="$out/ouro-pkg"
if [ "$phase" = all ] || [ "$phase" = fixtures ]; then
# Batch tool preparation uses the bootstrap compiler and validates each
# binary against its complete content receipt.
set --
if [ "${OURO_CACHE:-}" = 0 ] || [ "$suite_lint" = 1 ]; then
	# The lint build already published this worker as a transitive companion.
	"$PYTHON" "$ROOT/scripts/native_tool_build.py" tools/clippy/structural_main.ouro "$session_worker" \
		--compiler "$compiler" --verify-published
else
	set -- --tool tools/clippy/structural_main.ouro "$session_worker"
fi
if [ "$phase" = all ]; then
	set -- "$@" --tool tools/pkg/main.ouro "$pkg"
fi
"$PYTHON" "$ROOT/scripts/native_tool_build.py" \
	--compiler "$compiler" \
	--batch-report "$out/tool-preparation.json" \
	--tool tests/quality_input_tests.ouro "$quality_inputs" \
	--tool tests/quality_diagnostic_tests.ouro "$quality_diagnostics" \
	--tool tests/clippy_semantic/performance.ouro "$semantic_perf" \
	--tool tests/clippy_semantic/session.ouro "$semantic_session" \
	--tool tests/clippy_semantic/session_wire.ouro "$semantic_wire" \
	"$@"
elif [ "$phase" = production ] && [ "$lint_stage" != worker ]; then
	set --
	if [ "${OURO_CI_PREPARED_LINT:-}" = 1 ]; then
		set -- --verify-published
	fi
	"$PYTHON" "$ROOT/scripts/native_tool_build.py" \
		--compiler "$compiler" \
		--batch-report "$stage_out/tool-preparation.json" \
		--tool tools/pkg/main.ouro "$pkg" \
		"$@"
fi

if [ "$phase" = all ] || [ "$phase" = fixtures ]; then
if [ ! -x "$quality_inputs" ] && [ -x "${quality_inputs}.exe" ]; then
	quality_inputs="${quality_inputs}.exe"
fi
"$quality_inputs" "$out/input-fixtures" >"$out/quality-input-tests.out"
tr -d '\r' <"$out/quality-input-tests.out" | grep -Fx 'QUALITY_INPUT_TESTS rows=30 failures=0' >/dev/null

"$quality_diagnostics" >"$out/quality-diagnostic-tests.out" 2>"$out/quality-diagnostic-tests.err"
test ! -s "$out/quality-diagnostic-tests.err"
test "$(grep -c '^ok ' "$out/quality-diagnostic-tests.out")" -eq 29

fixtures=$("$PYTHON" "$ROOT/scripts/anvil.py" prepare --group lint)
"$BIN" --selftest "--out=$out" "--bad-root=$fixtures/bad" "--good-root=$fixtures/good" \
	>"$out/selftest.out" 2>"$out/selftest.err"
cat "$out/selftest.out"
test ! -s "$out/selftest.err"
tr -d '\r' <"$out/selftest.out" | grep -Fx 'bad_miss=0' >/dev/null
tr -d '\r' <"$out/selftest.out" | grep -Fx 'good_fp=0' >/dev/null

# Invalid import syntax must retain its compiler-owned diagnostic even when
# its target is absent. A dependency read failure must not mask these IDs.
for import_case in malformed:001 duplicate:002 unknown:003 reserved:004; do
	import_name=${import_case%:*}
	import_code=${import_case#*:}
	grep -F "OURO-IMP-$import_code:" "$out/bad_lint-import-$import_name.out" >/dev/null
done

# Directory discovery must reach the large fixture, and a crashed child must
# fail the public launcher instead of being reported as a successful skip.
out=$(CDPATH='' cd "$out" && pwd)
(
	cd "$fixtures"
	set +e
	run_suite_lint --deny bad >"$out/launcher-bad.out" 2>"$out/launcher-bad.err"
	st=$?
	set -e
	if [ "$st" -ne 1 ] ||
		! grep -E '^bad/large-source\.ouro:[0-9]+:[0-9]+: warning\[OURO-LINT002\]' "$out/launcher-bad.out" >/dev/null; then
		echo "LINT_SUITE: FAIL launcher missed large-source unbound diagnostic" >&2
		exit 1
	fi
	run_suite_lint --deny good >"$out/launcher-good.out" 2>"$out/launcher-good.err"
	if [ -s "$out/launcher-good.out" ] || [ -s "$out/launcher-good.err" ]; then
		echo "LINT_SUITE: FAIL launcher reported a clean fixture" >&2
		exit 1
	fi
	set +e
	run_suite_lint good/_build/ignored.ouro \
		>"$out/launcher-explicit.out" 2>"$out/launcher-explicit.err"
	st=$?
	set -e
	if [ "$st" -ne 1 ] || ! grep -F 'OURO-LINT002' "$out/launcher-explicit.out" >/dev/null; then
		echo "LINT_SUITE: FAIL explicit file was hidden by directory exclusions" >&2
		exit 1
	fi
	grep -F 'bad/unsupported-mutual.ouro: parse-fail' "$out/launcher-bad.out" >/dev/null || {
		echo "LINT_SUITE: FAIL parser rejection was masked" >&2
		exit 1
	}
	broken=$(mktemp -d "$out/launcher-failure.XXXXXX")
	trap 'rm -rf "$broken"' EXIT
	printf '%s\n' '#!/bin/sh' 'echo "simulated out of memory" >&2' 'exit 137' >"$broken/ouro-lint"
	printf '%s\n' '#!/bin/sh' 'exit 99' >"$broken/ouro1"
	chmod +x "$broken/ouro-lint" "$broken/ouro1"
	"$PYTHON" -B -c '
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from language_speed_simplicity_suite import bind_lint_test_worker
root = Path(sys.argv[2])
bind_lint_test_worker(root, root / "ouro-lint")
' "$ROOT/scripts" "$broken"
	printf '%s\n' '#!/bin/sh' 'echo "BUILD_TOOL: FAIL changed test worker" >&2' 'exit 23' >"$broken/scripts/build_tool.sh"
	set +e
	OURO_ROOT="$broken" OURO_CI_PREPARED_LINT=0 OURO_CI_GATE_NAME='' PYTHON="$PYTHON" \
		OURO_C_BUILD_DIR="$broken" OURO1_COMPILER="$broken/ouro1" \
		sh "$ROOT/scripts/ouro1.sh" lint good/expression-0.ouro \
		>"$out/launcher-failure.out" 2>"$out/launcher-failure.err"
	st=$?
	set -e
	if [ "$st" -ne 137 ] || ! grep -F 'simulated out of memory' "$out/launcher-failure.err" >/dev/null; then
		echo "LINT_SUITE: FAIL launcher masked child failure" >&2
		exit 1
	fi
	cp -p "$broken/ouro-lint" "$broken/worker.mtime"
	printf '%s\n' '# changed' >>"$broken/ouro-lint"
	touch -r "$broken/worker.mtime" "$broken/ouro-lint"
	set +e
	OURO_ROOT="$broken" OURO_CI_PREPARED_LINT=0 OURO_CI_GATE_NAME='' PYTHON="$PYTHON" \
		OURO_C_BUILD_DIR="$broken" OURO1_COMPILER="$broken/ouro1" \
		sh "$ROOT/scripts/ouro1.sh" lint good/expression-0.ouro \
		>"$out/launcher-stale.out" 2>"$out/launcher-stale.err"
	st=$?
	set -e
	if [ "$st" -eq 0 ] || [ "$st" -eq 137 ] || \
		grep -F 'simulated out of memory' "$out/launcher-stale.err" >/dev/null; then
		echo "LINT_SUITE: FAIL launcher reused a stale injected worker" >&2
		exit 1
	fi
	grep -F 'BUILD_TOOL: FAIL' "$out/launcher-stale.err" >/dev/null
)

echo "=== native lint input boundaries ==="
boundary="$out/input-boundary"
mkdir -p "$boundary/empty"
printf '%s\n' 'import "missing.ouro";' 'def ok : Type := Type;' >"$boundary/bad.ouro"
printf '%s\n' '-- import "missing.ouro";' 'def ok : Type := Type;' >"$boundary/near-miss.ouro"
run_suite_lint --deny "$boundary/near-miss.ouro" \
	>"$out/near-miss.out" 2>"$out/near-miss.err"
test ! -s "$out/near-miss.out"
test ! -s "$out/near-miss.err"
# An explicitly excluded semantic family must not even validate its executable.
OURO_LINT_SEMANTIC_EXE="$out/semantic-must-not-be-started" \
	"$BIN" --family style "$boundary/near-miss.ouro" \
	>"$out/style-only.out" 2>"$out/style-only.err"
test ! -s "$out/style-only.out"
test ! -s "$out/style-only.err"
set +e
run_suite_lint --deny "$boundary/bad.ouro" \
	>"$out/missing-import.out" 2>"$out/missing-import.err"
missing_status=$?
run_suite_lint --deny "$boundary/empty" \
	>"$out/empty-scope.out" 2>"$out/empty-scope.err"
empty_status=$?
run_suite_lint --enable-no-such-rule \
	>"$out/unknown-option.out" 2>"$out/unknown-option.err"
unknown_status=$?
set -e
test "$missing_status" -eq 1
grep -F 'missing.ouro' "$out/missing-import.err" >/dev/null
test "$empty_status" -eq 2
grep -F 'no selected source files' "$out/empty-scope.err" >/dev/null
test "$unknown_status" -eq 2
grep -F 'unknown lint option' "$out/unknown-option.err" >/dev/null

# Import scanning must preserve the root lexer diagnostic in both worker modes.
printf '%s\n' 'def text : String := "unterminated' >"$boundary/lex-malformed.ouro"
lex_diagnostic_path="$boundary/lex-malformed.ouro"
case "$(uname -s 2>/dev/null || echo unknown)" in
MINGW*|MSYS*|CYGWIN*|Windows_NT*) lex_diagnostic_path=$(cygpath -m "$lex_diagnostic_path") ;;
esac
for mode in single-file batch-files; do
	set +e
	"$BIN" "--$mode" "$boundary/lex-malformed.ouro" \
		>"$out/lex-$mode.out" 2>"$out/lex-$mode.err"
	lex_status=$?
	set -e
	test "$lex_status" -eq 1
	test ! -s "$out/lex-$mode.err"
	test "$(tr -d '\r' <"$out/lex-$mode.out")" = "$lex_diagnostic_path: lex-malformed"
done

mkdir -p "$boundary/sub"
printf '%s\n' 'inductive Flag : Type := | On : Flag;' >"$boundary/shared.ouro"
printf '%s\n' 'import "shared.ouro" exposing (On as Enabled);' 'def a : Flag := Enabled;' >"$boundary/first.ouro"
printf '%s\n' 'import "sub/../shared.ouro" exposing (On as Active);' 'def b : Flag := Active;' \
	'def c : Flag := unknown_after_error;' >"$boundary/last.ouro"
set -- "$boundary/first.ouro" "$boundary/bad.ouro" "$boundary/last.ouro"
: >"$out/single-series.out"
: >"$out/single-series.err"
for file in "$@"; do
	st=0
	"$BIN" --single-file "$file" >>"$out/single-series.out" 2>>"$out/single-series.err" || st=$?
	case "$file" in
	*/first.ouro) test "$st" -eq 0 ;;
	*) test "$st" -eq 1 ;;
	esac
done
st=0
"$BIN" --batch-files "$@" >"$out/batch-series.out" 2>"$out/batch-series.err" || st=$?
test "$st" -eq 1
grep -F 'missing.ouro' "$out/batch-series.err" >/dev/null
grep -F 'last.ouro:3:' "$out/batch-series.out" >/dev/null
cmp "$out/single-series.out" "$out/batch-series.out"
cmp "$out/single-series.err" "$out/batch-series.err"

# Directory inventory, child argv and diagnostic locations must all retain
# UTF-8; renaming the same source cannot erase an unbound-name finding.
unicode_dir="$boundary/каталог с пробелами"
mkdir -p "$unicode_dir"
printf '%s\n' 'def unicode_value : Type := not_defined;' >"$unicode_dir/漢字 file.ouro"
set +e
"$BIN" --deny "$unicode_dir" >"$out/unicode.out" 2>"$out/unicode.err"
unicode_status=$?
set -e
test "$unicode_status" -eq 1
test ! -s "$out/unicode.err"
grep -F '漢字 file.ouro:1:29: warning[OURO-LINT002]' "$out/unicode.out" >/dev/null

echo "=== semantic definition scheduling parity ==="
if [ -x "${semantic_perf}.exe" ]; then
	semantic_perf="${semantic_perf}.exe"
fi
"$semantic_perf" >"$out/semantic-performance.out" 2>"$out/semantic-performance.err"
cat "$out/semantic-performance.out"
test ! -s "$out/semantic-performance.err"
test "$(grep -c '^PASS ' "$out/semantic-performance.out")" -eq 24
if grep -q '^FAIL ' "$out/semantic-performance.out"; then
	exit 1
fi

echo "=== bounded Shed session transport and scheduling ==="
if [ -x "${semantic_session}.exe" ]; then
	semantic_session="${semantic_session}.exe"
fi
session_suffix=$("$PYTHON" -c 'import os, sys; sys.stdout.write(".exe" if os.name == "nt" else "")')
session_worker="$session_worker$session_suffix"
if [ ! -x "$session_worker" ]; then
	printf 'LINT_SUITE: FAIL prepared Shed worker unavailable: %s\n' "$session_worker" >&2
	exit 1
fi
session_lifetime=$(mktemp -d "$out/session-lifetime.XXXXXX")
"$semantic_session" "$session_lifetime" >"$out/session-laws.out" 2>"$out/session-laws.err"
test ! -s "$out/session-laws.err"
test "$(grep -c '^PASS ' "$out/session-laws.out")" -eq 28
if grep -q '^FAIL ' "$out/session-laws.out"; then
	exit 1
fi
if [ -x "${semantic_wire}.exe" ]; then
	semantic_wire="${semantic_wire}.exe"
fi
"$semantic_wire" >"$out/session-wire-laws.out" 2>"$out/session-wire-laws.err"
test ! -s "$out/session-wire-laws.err"
test "$(grep -c '^PASS ' "$out/session-wire-laws.out")" -eq 28
if grep -q '^FAIL ' "$out/session-wire-laws.out"; then
	exit 1
fi
# Fresh captures, shared imports, repeated paths and a failure in the middle.
# The observer keeps binary source frames intact under the existing limiter.
session_dir=$(mktemp -d "$out/session.XXXXXX")
mkdir -p "$session_dir/sources"
printf '%s\n' 'inductive Nat : Type := | Z : Nat | S : Nat -> Nat;' \
	'def shared (x : Nat) : Nat := x;' >"$session_dir/sources/dep.ouro"
printf '%s\n' 'import "dep.ouro";' \
	'inductive Pick : Type := | First : Pick | Second : Pick;' \
	'def a (p : Pick) (x : Nat) : Nat := match p with | First => x | Second => x end;' \
	>"$session_dir/sources/a.ouro"
printf '%s\n' 'import "dep.ouro";' 'def b (x : Nat) : Nat := shared x;' \
	>"$session_dir/sources/b.ouro"
printf '%s\n' 'def broken : Nat := ;' >"$session_dir/sources/bad.ouro"
printf '%s\n' '["a.ouro","b.ouro","a.ouro","bad.ouro","b.ouro","a.ouro"]' \
	>"$session_dir/paths.json"
index=0
for path in a.ouro b.ouro a.ouro bad.ouro b.ouro a.ouro; do
	"$PYTHON" "$ROOT/tests/clippy_semantic/session_protocol.py" --capture \
		"$session_dir" "single-$index" "$session_worker" "$session_dir/sources" "$path"
	if [ "$path" = bad.ouro ]; then
		test "$(sed -n '2p' "$session_dir/single-$index.out")" = error
	else
		test "$(sed -n '2p' "$session_dir/single-$index.out")" = ok
	fi
	index=$((index + 1))
done
for iteration in 0 1 2 3 4 5 6 7 8 9; do
	"$PYTHON" "$ROOT/tests/clippy_semantic/session_protocol.py" --capture \
		"$session_dir" "session-$iteration" "$session_worker" --session \
		"$session_dir/sources" a.ouro b.ouro a.ouro bad.ouro b.ouro a.ouro
done
"$PYTHON" "$ROOT/tests/clippy_semantic/session_protocol.py" --compare "$session_dir"
"$PYTHON" "$ROOT/tests/clippy_semantic/session_protocol.py" --stress "$session_dir" "$session_worker"

# Public kernel types must survive a transitive compiler import. Unknown
# signature types must still fail instead of turning into unchecked stubs.
mkdir -p "$session_dir/sources/compiler"
printf '%s\n' 'inductive Entry : Type := | Empty : Entry;' \
	>"$session_dir/sources/compiler/kernel_core.ouro"
printf '%s\n' 'import "kernel_core.ouro";' 'def identity (x : Entry) : Entry := x;' \
	>"$session_dir/sources/compiler/bridge.ouro"
printf '%s\n' 'import "compiler/bridge.ouro";' 'def root (x : Entry) : Entry := identity x;' \
	>"$session_dir/sources/transitive.ouro"
printf '%s\n' 'import "compiler/bridge.ouro";' 'def root (x : Missing) : Missing := x;' \
	>"$session_dir/sources/transitive-bad.ouro"
for path in transitive transitive-bad; do
	"$PYTHON" "$ROOT/tests/clippy_semantic/session_protocol.py" --capture \
		"$session_dir" "$path" "$session_worker" "$session_dir/sources" "$path.ouro"
done
test "$(sed -n '2p' "$session_dir/transitive.out")" = ok
test "$(sed -n '2p' "$session_dir/transitive-bad.out")" = error
grep -F 'unresolved executable declaration: Missing' "$session_dir/transitive-bad.out" >/dev/null

# Ordinary compiler paths retain all three edges, including non-type filenames.
printf '%s\n' 'inductive ChainType : Type := | ChainValue : ChainType;' \
    >"$session_dir/sources/compiler/transitive_types.ouro"
printf '%s\n' 'import "transitive_types.ouro";' \
    'def chain_identity (x : ChainType) : ChainType := x;' \
    >"$session_dir/sources/compiler/transitive_bridge.ouro"
printf '%s\n' 'import "transitive_bridge.ouro";' \
    'def chain_wrapper (x : ChainType) : ChainType := chain_identity x;' \
    >"$session_dir/sources/compiler/transitive_facade.ouro"
printf '%s\n' 'import "compiler/transitive_facade.ouro";' \
    'def root (x : ChainType) : ChainType := chain_wrapper x;' \
    >"$session_dir/sources/transitive-ordinary.ouro"
printf '%s\n' 'import "compiler/transitive_facade.ouro";' \
    'def root (x : Missing) : Missing := x;' \
    >"$session_dir/sources/transitive-ordinary-bad.ouro"
printf '%s\n' 'import "transitive_missing.ouro";' \
    >"$session_dir/sources/compiler/transitive_missing_facade.ouro"
printf '%s\n' 'import "missing_leaf.ouro";' \
    >"$session_dir/sources/compiler/transitive_missing.ouro"
printf '%s\n' 'import "compiler/transitive_missing_facade.ouro";' \
    >"$session_dir/sources/transitive-missing.ouro"
for path in transitive-ordinary transitive-ordinary-bad transitive-missing; do
    "$PYTHON" "$ROOT/tests/clippy_semantic/session_protocol.py" --capture \
        "$session_dir" "$path" "$session_worker" "$session_dir/sources" "$path.ouro"
done
test "$(sed -n '2p' "$session_dir/transitive-ordinary.out")" = ok
test "$(sed -n '2p' "$session_dir/transitive-ordinary-bad.out")" = error
grep -F 'unresolved executable declaration: Missing' "$session_dir/transitive-ordinary-bad.out" >/dev/null
test "$(sed -n '2p' "$session_dir/transitive-missing.out")" = error
grep -F 'expected a regular quality source file' "$session_dir/transitive-missing.out" >/dev/null
fi

if [ "$phase" = all ] || [ "$phase" = production ]; then
echo "=== native lint production sources ==="
# Only the package sample needs a writable snapshot: `pkg install` vendors
# into _ouro_pkgs/. Do not copy std/compiler/tools/samples/runtime; lint the
# live trees plus that prepared copy. The app file-relative import of
# ../../../../std/io.ouro is resolved through a directory symlink. Semantic
# harvest of std/runtime.ouro then needs ../runtime/native_types.ouro beside
# that symlink, so runtime is linked the same way.
case "$lint_stage" in
setup)
	production="$stage_out/production"
	mkdir "$production"
	;;
worker)
	production="$stage_out/production"
	if [ ! -f "$production/.ready" ]; then
		echo "LINT_SUITE: FAIL production package snapshot is incomplete" >&2
		exit 1
	fi
	;;
*) production=$(mktemp -d "$out/production.XXXXXX") ;;
esac
if [ "$lint_stage" != worker ]; then
	mkdir -p "$production/samples"
	cp -R samples/pkg "$production/samples/"
	ln -s "$ROOT/std" "$production/std"
	ln -s "$ROOT/runtime" "$production/runtime"
	(
		cd "$production/samples/pkg/app"
		"$pkg" install
	) >"$stage_out/production-package.log" 2>&1
fi
if [ "$lint_stage" = setup ]; then
	touch "$production/.ready"
	exit 0
fi
set --
for entry in samples/*; do
	[ -d "$entry" ] || continue
	name=${entry##*/}
	# pkg is prepared in a writable snapshot. bench is a lint fixture
	# directory (holes in samples/bench/synthesis); core_suite is explicit.
	if [ "$name" != "pkg" ] && [ "$name" != "bench" ]; then
		set -- "$@" "$entry"
	fi
done
# One driver: language, proven style, and Shed. Sequential
# family dispatch keeps json and the compiler frontend in separate
# processes. Do not raise the 8 GiB parent / 3072 MiB Shed caps.
if [ -n "$shard" ]; then
	set -- --shard "$shard" std compiler tools "$@" \
		"$production/samples/pkg" samples/bench/core_suite.ouro
else
	set -- std compiler tools "$@" \
		"$production/samples/pkg" samples/bench/core_suite.ouro
fi
production_started=$(quality_clock_ms)
production_status=0
run_suite_lint --deny "$@" || production_status=$?
production_case="production-${shard:-all}"
if [ "$lint_stage" = worker ]; then
	production_case="$production_case-worker-$OURO_CI_LINT_SUBSHARD"
fi
quality_timing_finish lint run "$production_case" "$production_status" "$production_started"
[ "$production_status" -eq 0 ] || exit "$production_status"
fi

if [ "$phase" = all ] || [ "$phase" = clippy ] || [ "$phase" = contracts ]; then
	check_semantic_fixture() {
		fixture=$1
		source_path="tests/clippy_semantic/$2.ouro"
		diagnostic=${3:-}
		detail=${4:-}
		result="$out/$fixture"
		started=$(quality_clock_ms)
		status=0
		"$PYTHON" "$ROOT/scripts/shed.py" --profile strict --lint-companion \
			--scope "$source_path" >"$result.out" 2>"$result.err" || status=$?
		quality_timing_finish lint run "$fixture" "$status" "$started"
		if [ -z "$diagnostic" ]; then
			if [ "$status" -eq 0 ] && [ ! -s "$result.out" ] && [ ! -s "$result.err" ]; then
				quality_shadow_observe "$fixture" passed "$status"
				return
			fi
		elif [ "$status" -eq 1 ] && [ ! -s "$result.err" ] &&
			[ "$(grep -Ec ': [a-z]+\[OURO-' "$result.out")" -eq 1 ] &&
			grep -F "$source_path:" "$result.out" | grep -F "$diagnostic" | grep -F "$detail" >/dev/null; then
			quality_shadow_observe "$fixture" passed "$status"
			return
		fi
		quality_shadow_observe "$fixture" failed "$status"
		cat "$result.out" "$result.err" >&2
		echo "LINT_SUITE: FAIL semantic fixture $source_path exit=$status" >&2
		exit 1
	}
	check_semantic_fixture lsp-declarations-distinct lsp_declarations/distinct
	check_semantic_fixture lsp-declarations-ambiguous lsp_declarations/ambiguous \
		':1:1: fatal[OURO-CLIPPY-FRONTEND-001]' 'ambiguous or unsorted semantic declarations'
	check_semantic_fixture pure-parse-match fixtures/pure-parse-match
	check_semantic_fixture pure-parse-nat-discard fixtures/pure-parse-nat-discard ': deny[OURO-CLIPPY-ERROR-004]'
	check_semantic_fixture unresolved-callee fixtures/unresolved-callee \
		':1:1: fatal[OURO-CLIPPY-FRONTEND-001]' 'unresolved executable declaration: no_such_function'
fi

if [ "$phase" = all ] || [ "$phase" = clippy ]; then
echo "=== Shed native compiler check ==="
# Check the split Shed units. Grade and structural cones stay separate so
# one unit never imports both std/json and the compiler frontend. Do not
# treat an OOM as acceptance.
for clippy_unit in \
	tools/clippy/core.ouro \
	tools/clippy/scan.ouro \
	tools/clippy/structural_main.ouro \
	tools/clippy/main.ouro; do
	clippy_stem=$(basename "$clippy_unit" .ouro)
	clippy_timing_start
	set +e
	sh "$ROOT/scripts/ouro1.sh" check "$clippy_unit" 60000 \
		>"$out/clippy-check-$clippy_stem.out" 2>"$out/clippy-check-$clippy_stem.err"
	clippy_check_status=$?
	set -e
	clippy_timing_finish "clippy-check-$clippy_stem" "$clippy_check_status"
	if [ "$clippy_check_status" -ne 0 ] ||
		! grep -Fx CHECK_OK "$out/clippy-check-$clippy_stem.out" >/dev/null ||
		grep -q CHECK_FAIL "$out/clippy-check-$clippy_stem.out"; then
		echo "LINT_SUITE: FAIL Shed native check $clippy_unit" >&2
		cat "$out/clippy-check-$clippy_stem.out" >&2
		cat "$out/clippy-check-$clippy_stem.err" >&2
		exit 1
	fi
done

echo "=== Shed deny firewall fixtures ==="
clippy_timing_start
clippy_grade_status=0
"$PYTHON" "$ROOT/scripts/clippy_grade_suite.py" --out "$out/clippy_grade" \
	--prepared-firewall-dir "${BIN%/*}" || clippy_grade_status=$?
clippy_timing_finish clippy-grade "$clippy_grade_status"
[ "$clippy_grade_status" -eq 0 ] || exit "$clippy_grade_status"
fi

if [ "$phase" = all ]; then
	echo "lint_suite: OK"
else
	if [ -n "$shard" ]; then
		echo "lint_suite: OK phase=$phase shard=$shard"
	else
		echo "lint_suite: OK phase=$phase"
	fi
fi
