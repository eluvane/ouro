#!/usr/bin/env sh
# The hosted dispatcher uses the Ouro collector for check and collect.

set -eu
ulimit -s unlimited 2>/dev/null || true
ROOT="${OURO_ROOT:-}"
if [ -z "$ROOT" ]; then
	ROOT=$(CDPATH='' cd "$(dirname "$0")/.." && pwd)
fi
# Use the same MSYS path form for the root and its prefixes when comparing
# source paths passed to compile_units.
if command -v cygpath >/dev/null 2>&1; then
	case "$ROOT" in
	[A-Za-z]:*|*\\*) ROOT=$(cygpath -u -- "$ROOT") ;;
	esac
fi
OLDPWD_OURO=$(pwd -P)
cd "$ROOT"
ROOT=$(pwd -P)
export OURO_ROOT="$ROOT"

usage() {
	printf '%s\n' "usage:" "  ouro1 <file.ouro> [fuel] [--module SUF] [--unit PATH]..." \
		"  ouro1 check FILE [fuel] [--emit-checked-program FILE]" "  ouro1 collect FILE" \
		"  ouro1 check --fast [--base REF | FILE ...] [--jobs N] [--plan | --watch] [--lint]" \
		"  ouro1 predict --event pull_request|push|merge_group --base REF [--head REF] [--pr-head REF] [--json] [--probe lint-changed-fast -- FILE]" \
		"  ouro1 laws FILE [--functions NAME,...] [--depth N] [--max-length N] [--proofs N] [--induct]" \
		"  ouro1 lab (collections|specialize|ornament|cost|euclid|simplify) ..." \
		"  ouro1 test --why FILE [--root NAME] [--against FILE | --ask]" \
		"  ouro1 eval FILE (--eval EXPR | --print NAME) [--type TYPE]" \
		"  ouro1 rebuild" "  ouro1 analyze [--strict] [--dump-facts] [--enable-FAMILY|--enable-style|--enable-light|--enable-heavy|--enable-all] [--scope PATH]..." \
		"  ouro1 lint [--deny] [--profile project|strict|release] [--family language|style|semantic] [PATH...]" \
		"  ouro1 fmt [--check | --write] FILE..." \
		"  ouro1 fix [--check | --write] FILE..." \
		"  ouro1 pkg (init | add NAME | remove NAME | install | lock | update | list | verify)" \
		"  ouro1 test [PATH...]" \
		"  ouro1 doc [--check] [--out DIR] FILE..." \
		"  ouro1 lsp   (language server on stdio)" \
		"  ouro1 build FILE.ouro [--backend native] [--target x86_64-windows|x86_64-windows-kernel] [--out FILE] [--noalloc NAME] [--tailrec NAME]" \
		"  ouro1 build FILE.ouro --target wasm32 (--export NAME | --abi FILE) --out DIR [browser toolchain options]" \
		"  ouro1 build [--profile dev|release]" "  ouro1 run FILE.ouro" \
		"  ouro1 build|check|run --program NAME ..." \
		"  ouro1 cache status|clean" "  ouro1 config show"
}

cmd=${1:-}
program=""
case "$cmd:${2:-}" in
	build:--program|check:--program|run:--program)
		[ "$#" -ge 3 ] || { echo "ouro1: --program requires a name" >&2; exit 2; }
		program=$3
		# shellcheck source=scripts/python.sh
		. "$ROOT/scripts/python.sh"
		if [ -z "${PYTHON:-}" ]; then
			echo "OURO1: FAIL no working Python for named program selection" >&2
			exit 127
		fi
		source=$("$PYTHON" -B "$ROOT/scripts/ouro_seal.py" "$OLDPWD_OURO/Ouro.seal" "$program") || exit $?
		shift 3
		set -- "$cmd" "$source" "$@"
		;;
esac
case "$cmd" in
	build|cache|config|clean)
		program_build=0
		if [ "$cmd" = build ]; then
			previous=""
			for arg do
				if [ "$previous" = --target ] && [ "$arg" = wasm32 ]; then
					shift
					# shellcheck source=scripts/python.sh
					. "$ROOT/scripts/python.sh"
					if [ -z "${PYTHON:-}" ]; then
						echo "OURO1: FAIL no working Python for browser build" >&2
						exit 127
					fi
					cd "$OLDPWD_OURO"
					exec "$PYTHON" -B "$ROOT/scripts/browser_wasm_build.py" "$@"
				fi
				previous=$arg
				case "$arg" in
				*.ouro) program_build=1 ;;
				esac
			done
		fi
		if [ "$program_build" -eq 0 ]; then
			shift
			# shellcheck source=scripts/python.sh
			. "$ROOT/scripts/python.sh"
			if [ -z "${PYTHON:-}" ]; then
				echo "OURO1: FAIL no working Python for $cmd" >&2
				exit 127
			fi
			exec "$PYTHON" "$ROOT/scripts/ouro_build.py" "$cmd" "$@"
		fi
		;;
	-h|--help|help)
		usage
		exit 2
		;;
esac

cfg_c_build_dir() {
	[ -f "$ROOT/Ouro.seal" ] || return 0
	# Keep the warm compiler path free of Python for standard build settings.
	# Delegate other seal syntax to the build driver's parser.
	if projection=$(awk '
	function trim(s) { sub(/^[[:space:]]+/, "", s); sub(/[[:space:]]+$/, "", s); return s }
	function fallback() { slow = 1; exit }
	/^[[:space:]]*(#|--|$)/ { next }
	{
		if ($0 ~ /["\047]/ && $0 ~ /#|--/) fallback()
		out = $0; sub(/(#|--).*/, "", out); out = trim(out)
		if (!header) {
			if (out != "seal 1") fallback()
			header = 1; next
		}
		if (block == "") {
			if (out !~ /^(project|build|cache|trust)[[:space:]]*\{$/) fallback()
			sub(/[[:space:]]*\{$/, "", out)
			if (out in blocks) fallback()
			blocks[out] = 1; block = out; next
		}
		if (out == "}") { block = ""; next }
		if (out !~ /^[a-z_]+[[:space:]]*=/) fallback()
		key = out; sub(/[[:space:]]*=.*/, "", key)
		if ((block, key) in seen) fallback()
		seen[block, key] = 1
		if ((block == "project" && key !~ /^(name|version|root)$/) ||
			(block == "build" && key !~ /^(jobs|profile|cc|opt|out|c_out|c_build_dir|verbosity|reproducible)$/) ||
			(block == "cache" && key !~ /^(enabled|dir|size|cleanup|ccache)$/) ||
			(block == "trust" && key !~ /^(compiler|generated|effects)$/)) fallback()
		sub(/^[^=]*=/, "", out); out = trim(out)
		if (out ~ /^"[^"]*"$/) out = substr(out, 2, length(out) - 2)
		else if (out !~ /^[A-Za-z_][A-Za-z0-9_-]*$/ && out !~ /^[0-9]+([mM][bB])?$/) fallback()
		else if (block == "build" && key ~ /^(c_out|c_build_dir)$/) fallback()
		if (out == "") fallback()
		if (block == "cache" && key == "size" && out !~ /^[0-9]+([mM][bB])?$/) fallback()
		if (block == "build") paths[key] = out
	}
	END {
		if (slow || !header || block != "") exit 2
		print (("c_build_dir" in paths) ? paths["c_build_dir"] : paths["c_out"])
	}' "$ROOT/Ouro.seal"); then
		printf '%s\n' "$projection"
	else
		# shellcheck source=scripts/python.sh
		. "$ROOT/scripts/python.sh"
		if [ -z "${PYTHON:-}" ]; then
			echo "CONFIG: cannot read $ROOT/Ouro.seal without Python" >&2
			return 127
		fi
		"$PYTHON" -B "$ROOT/scripts/ouro_seal.py" --c-build-dir "$ROOT/Ouro.seal"
	fi
}

make_abs() {
	case "$1" in
		/*) printf '%s\n' "$1" ;;
		[A-Za-z]:*)
			# Treat drive-qualified Windows output paths as absolute.
			printf '%s\n' "$1" | tr "\\\\" '/'
			;;
		*) printf '%s/%s\n' "${2:-$ROOT}" "$1" ;;
	esac
}

C_BUILD_DIR=${OURO_C_BUILD_DIR:-}
if [ -z "$C_BUILD_DIR" ]; then
	C_BUILD_DIR=$(cfg_c_build_dir)
fi
if [ -z "$C_BUILD_DIR" ]; then
	C_BUILD_DIR="_build/c"
fi
C_BUILD_DIR=$(make_abs "$C_BUILD_DIR")
export OURO_C_BUILD_DIR="$C_BUILD_DIR"

run_prepared_driver() {
	driver=$1
	python_error=$2
	shift 2
	# shellcheck source=scripts/python.sh
	. "$ROOT/scripts/python.sh"
	if [ -z "${PYTHON:-}" ]; then
		printf '%s\n' "$python_error" >&2
		exit 127
	fi
	cd "$OLDPWD_OURO"
	exec "$PYTHON" -B "$ROOT/scripts/$driver" "$@"
}

if [ "$cmd" = check ] && [ "${2:-}" = --fast ] && [ -z "$program" ]; then
	shift 2
	run_prepared_driver fast_check.py "CHECK_FAIL: no working Python for check --fast" "$@"
fi

if [ "$cmd" = predict ]; then
	shift
	run_prepared_driver ci_predict.py "PREDICT_FAIL: no working Python for predict" "$@"
fi

if [ "$cmd" = laws ]; then
	shift
	run_prepared_driver ouro_laws.py "LAWS_FAIL: no working Python for laws" "$@"
fi

if [ "$cmd" = lab ]; then
	shift
	run_prepared_driver ouro_lab.py "LAB_FAIL: no working Python for lab" "$@"
fi

if [ "$cmd" = test ] && [ "${2:-}" = --why ]; then
	shift 2
	run_prepared_driver ouro_lab.py "LAB_FAIL: no working Python for test --why" why "$@"
fi

if [ "$cmd" = check ]; then
	shift
	case "${1:-}" in
	''|-*) echo "CHECK_FAIL: expected a source path" >&2; exit 2 ;;
	esac
	file=$1
	shift
	fuel=""
	artifact=""
	while [ "$#" -gt 0 ]; do
		case "$1" in
		--emit-checked-program)
			[ -z "$artifact" ] || { echo "CHECK_FAIL: duplicate --emit-checked-program" >&2; exit 2; }
			case "${2:-}" in
			''|-*) echo "CHECK_FAIL: --emit-checked-program needs a path" >&2; exit 2 ;;
			esac
			artifact=$2
			shift 2
			;;
		-*) echo "CHECK_FAIL: unexpected argument: $1" >&2; exit 2 ;;
		''|*[!0-9]*) echo "CHECK_FAIL: invalid check fuel: $1" >&2; exit 2 ;;
		*)
			[ -z "$fuel" ] || { echo "CHECK_FAIL: unexpected argument: $1" >&2; exit 2; }
			fuel=$1
			shift
			;;
		esac
	done
fi

COMPILER="${OURO1_COMPILER:-$C_BUILD_DIR/ouro1}"
prepared_lint=0
prepared_check=0
require_prepared_compiler() {
	if [ -z "${OURO1_COMPILER:-}" ] || [ ! -f "$COMPILER" ] || [ ! -x "$COMPILER" ]; then
		echo "$1: prepared compiler unavailable: $COMPILER" >&2
		exit 125
	fi
}
if [ "$cmd" = check ] && [ "${OURO_PREPARED_COLLECTOR+x}" = x ]; then
	prepared_check=1
	# A missing prepared tool is an infrastructure failure, including in negative tests.
	require_prepared_compiler CHECK_FAIL
elif [ "$cmd" = test ] && [ "${OURO_PREPARED_TEST_RUNNER+x}" = x ]; then
	require_prepared_compiler TEST_FAIL
elif [ "$cmd" = lint ] && [ "${OURO_CI_PREPARED_LINT:-}" = 1 ]; then
	prepared_lint=1
else
	[ -x "$COMPILER" ] || COMPILER="$ROOT/_build/ouro1"
	if [ ! -x "$COMPILER" ]; then
		sh "$ROOT/scripts/bootstrap.sh"
		C_BUILD_DIR="${OURO_C_BUILD_DIR:-$C_BUILD_DIR}"
		COMPILER="${OURO1_COMPILER:-$C_BUILD_DIR/ouro1}"
		[ -x "$COMPILER" ] || COMPILER="$ROOT/_build/ouro1"
	fi
fi
# Git Bash can match a suffixless path in file tests. Use the actual .exe
# filename when invoking the Windows compiler.
if [ -z "${OURO1_COMPILER:-}" ] && [ -x "${COMPILER}.exe" ]; then
	COMPILER="${COMPILER}.exe"
elif [ -z "${OURO1_COMPILER:-}" ] && [ -x "$C_BUILD_DIR/ouro1.exe" ]; then
	COMPILER="$C_BUILD_DIR/ouro1.exe"
fi
if [ "$prepared_lint" -eq 1 ] && [ ! -x "$COMPILER" ]; then
	echo "LINT_FAIL: prepared compiler unavailable: $COMPILER" >&2
	exit 1
fi

installed_executable() {
	case "$1" in *.exe) printf '%s\n' "$1"; return ;; esac
	if [ ! -x "$1" ] && [ -x "${1}.exe" ]; then
		printf '%s\n' "${1}.exe"
		return
	fi
	case "$(uname -s)" in
	MINGW*|MSYS*|CYGWIN*|Windows_NT*)
		if [ -x "${1}.exe" ]; then printf '%s\n' "${1}.exe"; return; fi ;;
	esac
	printf '%s\n' "$1"
}

launch_cc() {
	case "${CC:-cc}" in cc|gcc|clang) ;; *) return 1 ;; esac
	command -v "${CC:-cc}" || { [ "${CC:-cc}" = cc ] && command -v gcc; }
}

launch_companions() {
	case "$1" in
	tools/fmt.ouro|tools/fix/main.ouro) printf '%s\n' ouro-fix-check ;;
	*) printf '%s\n' - ;;
	esac
}

launch_digest() (
	entry=$1
	out=$2
	images=$out
	companion=$(launch_companions "$entry")
	if [ "$companion" != - ]; then images=$(printf '%s\n' "$out" "${out%/*}/$companion"); fi
	[ -f "$out.sources" ] && [ -s "$out.sources" ] && [ -f "$tool_compiler" ] && [ -x "$tool_compiler" ] || return 1
	if command -v sha256sum >/dev/null 2>&1; then
		launch_hash() { sha256sum "$@"; }
	else
		launch_hash() { shasum -a 256 "$@"; }
	fi
	cc=$(launch_cc) || return 1
	[ -f "$cc" ] || return 1
	version=$("$cc" --version 2>&1) || return 1
	host=$(uname -sm) || return 1
	environment=$(printf '%s\0' "${CC-}" "${OURO_PROFILE-}" "${OURO_OPT_LEVEL-}" "${OURO_REPRODUCIBLE-}" \
		"${OURO_JOBS-}" "${OURO_CACHE_SIZE_MB-}" "${OURO_CACHE-}" "${OURO_CCACHE-}" \
		"${OURO_VERBOSITY-}" "${OURO_CACHE_CLEANUP_POLICY-}" \
		"${CPATH+x}${CPATH-}" "${C_INCLUDE_PATH+x}${C_INCLUDE_PATH-}" "${LIBRARY_PATH+x}${LIBRARY_PATH-}" \
		"${SDKROOT+x}${SDKROOT-}" "${MACOSX_DEPLOYMENT_TARGET+x}${MACOSX_DEPLOYMENT_TARGET-}" \
		"${SOURCE_DATE_EPOCH+x}${SOURCE_DATE_EPOCH-}" "$host" "$entry" "$version" | launch_hash) || return 1
	set -- "$cc" "$tool_compiler" scripts/ouro1.sh
	if [ -e Ouro.seal ]; then [ -f Ouro.seal ] || return 1; set -- "$@" Ouro.seal; fi
	for header in runtime/*.h; do
		if [ -e "$header" ]; then [ -f "$header" ] || return 1; set -- "$@" "$header"; fi
	done
	while IFS= read -r logical; do
		exe=$(installed_executable "$logical") || return 1
		[ -f "$exe" ] && [ -x "$exe" ] && [ -f "$logical.build.json" ] && [ -f "$logical.sources" ] || return 1
		if [ "$logical" != "$exe" ]; then
			for path in "$logical"*; do [ "$logical" != "$path" ] || return 1; done
		fi
		set -- "$@" "$exe" "$logical.build.json" "$logical.sources"
	done <<EOF
$images
EOF
	cr=$(printf '\r')
	while IFS= read -r path; do
		path=${path%"$cr"}
		[ -f "$path" ] || return 1
		case "$path" in -*) path=./$path ;; esac
		set -- "$@" "$path"
	done <"$out.sources"
	files=$(launch_hash -- "$@") || return 1
	printf '%s\n' "$environment" "$files" | launch_hash
)

prepare_tool() (
	cd "$ROOT" || return 1
	entry=$1
	out=$2
	mode=${3:-${OURO_BUILD_TOOL_MODE:-native}}
	tool_compiler=${OURO_BUILD_TOOL_COMPILER-"$COMPILER"}
	stamp="$out.launch"
	before=
	if [ "$mode" = native ]; then
		before=$(launch_digest "$entry" "$out" 2>/dev/null) || before=
		if [ -n "$before" ] && [ -f "$stamp" ] && [ "$(cat "$stamp")" = "$before" ]; then
			installed_executable "$out"
			return
		fi
		# shellcheck source=scripts/python.sh
		. "$ROOT/scripts/python.sh"
		[ -n "${PYTHON:-}" ] || { echo "BUILD_TOOL: FAIL receipt verification requires Python: $entry" >&2; return 1; }
		verify() {
			"$PYTHON" "$ROOT/scripts/native_tool_build.py" "$entry" "$out" \
				--compiler "$tool_compiler" --verify-published --launch-context
		}
	fi
	if [ "$mode" != native ] || ! context=$(verify 2>/dev/null); then
		mkdir -p "${out%/*}" || return 1
		if ! OURO_BUILD_TOOL_MODE="$mode" OURO_BUILD_TOOL_COMPILER="$tool_compiler" \
			sh "$ROOT/scripts/build_tool.sh" "$entry" "$out" >"$out.build.log" 2>&1; then
			cat "$out.build.log" >&2
			return 1
		fi
		if [ "$mode" = native ]; then
			before=$(launch_digest "$entry" "$out" 2>/dev/null) || before=
			context=$(verify) || return 1
		elif grep -q '^BUILD_TOOL_BACKEND: host-wrapper ' "$out.build.log"; then
			printf '%s\n' "$out"
			return
		fi
	fi
	# Record a hot launch only if the inputs stayed unchanged across full verification.
	if [ "$mode" = native ] && [ -n "$before" ]; then
		cc=$(launch_cc) || cc=
		context=$(printf '%s\n' "$context" | tr -d '\r')
		newline='
'
		companions=${context##*"$newline"}
		context=${context%"$newline"*}
		expected_cc=${context#*"$newline"}
		requested_cc=${context%%"$newline"*}
		if [ "$companions" = "$(launch_companions "$entry")" ] &&
			[ "$requested_cc" = "${CC:-cc}" ] && [ "$cc" -ef "$expected_cc" ]; then
			if [ "$(launch_digest "$entry" "$out" 2>/dev/null)" != "$before" ]; then
				echo "BUILD_TOOL: FAIL inputs changed during receipt verification: $entry" >&2
				return 1
			fi
			if [ -e "$stamp" ] && [ ! -f "$stamp" ]; then installed_executable "$out"; return; fi
			tmp=$(mktemp "$stamp.XXXXXX") || { installed_executable "$out"; return; }
			if ! printf '%s\n' "$before" >"$tmp" || ! mv -f "$tmp" "$stamp"; then rm -f "$tmp"; fi
		fi
	fi
	installed_executable "$out"
)

ensure_collect() {
	if [ "$prepared_check" -eq 1 ]; then
		COLLECT=$OURO_PREPARED_COLLECTOR
		if [ ! -f "$COLLECT" ] || [ ! -x "$COLLECT" ]; then
			echo "CHECK_FAIL: prepared collector unavailable: $COLLECT" >&2
			return 125
		fi
		return 0
	fi
	COLLECT=$(prepare_tool tools/collect.ouro "$C_BUILD_DIR/ouro-collect" native)
}

ensure_native_build() {
	NATIVE_BUILD=$(prepare_tool tools/native_build.ouro "$C_BUILD_DIR/ouro-native-build" native)
}

# Host collect on Windows may emit CRLF. IFS splitting must not keep CR in paths.
collect_unit_lines() {
	_units=$("$COLLECT" "$1") || return 1
	printf '%s\n' "$_units" | sed "s/$(printf '\r')\$//"
}

host_source_spelling() {
	case "$1" in
	*"$(printf '\r')"*|*'
'*) echo "collect_units: source path contains a line break" >&2; return 1 ;;
	esac
	case "$1" in
	*\\*|[A-Za-z]:*)
		if command -v cygpath >/dev/null 2>&1; then
			cygpath -u -- "$1"
			return
		fi
		case "$1" in *\\*) echo "collect_units: backslash in POSIX source path: $1" >&2; return 1 ;; esac
		;;
	esac
	printf '%s\n' "$1"
}

collect_entry_lines() {
	_entry_units=$(collect_unit_lines "$1") || return 1
	[ -n "$_entry_units" ] || { echo "CHECK_FAIL: empty source closure" >&2; return 1; }
	_entry_last=${_entry_units##*'
'}
	# Two links to one source can have different relative imports.
	if [ "$1" != "$_entry_last" ] &&
		{ [ ! "$1" -ef "$_entry_last" ] || [ ! "$(dirname -- "$1")" -ef "$(dirname -- "$_entry_last")" ]; }; then
		printf 'collect_units: requested %s but collector returned %s\n' "$1" "$_entry_last" >&2
		return 1
	fi
	printf '%s\n' "$_entry_units"
}

# compile_units match-fails if the root is absolute under ROOT while units are
# repo-relative. Keep the same spelling as `ouro1 check`.
normalize_ouro_source() {
	_src=$(host_source_spelling "$1") || return 1
	case "$_src" in
	"$ROOT"/*) _src=${_src#"$ROOT"/} ;;
	esac
	printf '%s\n' "$_src"
}

native_build_program() {
	_root=$(normalize_ouro_source "$1") || return 1
	_out=$2
	"$NATIVE_BUILD" "$_root" "$_out"
}

case "$cmd" in
	eval)
		shift
		file=""
		expr=""
		print=""
		eval_type="Nat"
		fuel="2000"
		while [ $# -gt 0 ]; do
			case "$1" in
				--eval)
					[ $# -ge 2 ] || { echo "EVAL_FAIL: require exactly one of --eval / --print" >&2; exit 2; }
					expr=$2
					shift 2
					;;
				--print)
					[ $# -ge 2 ] || { echo "EVAL_FAIL: require exactly one of --eval / --print" >&2; exit 2; }
					print=$2
					shift 2
					;;
				--fuel)
					[ $# -ge 2 ] || { echo "EVAL_FAIL: extra argument" >&2; exit 2; }
					fuel=$2
					shift 2
					;;
				--type)
					[ $# -ge 2 ] || { echo "EVAL_FAIL: --type requires a type" >&2; exit 2; }
					eval_type=$2
					shift 2
					;;
				-*)
					echo "EVAL_FAIL: extra argument" >&2
					exit 2
					;;
				*)
					if [ -n "$file" ]; then
						echo "EVAL_FAIL: extra argument" >&2
						exit 2
					fi
					file=$1
					shift
					;;
			esac
		done
		if [ -z "$file" ]; then
			echo "usage: ouro1 eval FILE (--eval EXPR | --print NAME) [--type TYPE]" >&2
			exit 2
		fi
		if [ -n "$expr" ] && [ -n "$print" ]; then
			echo "EVAL_FAIL: require exactly one of --eval / --print" >&2
			exit 2
		fi
		if [ -z "$expr" ] && [ -z "$print" ]; then
			echo "EVAL_FAIL: require exactly one of --eval / --print" >&2
			exit 2
		fi
		if [ ! -f "$file" ]; then
			echo "EVAL_FAIL: missing $file" >&2
			exit 2
		fi
		body=${print:-$expr}
		dir=$(dirname "$file")
		mkdir -p "$ROOT/_build/eval"
		eval_dir=$(mktemp -d "$ROOT/_build/eval/eval.XXXXXX")
		wrap="$dir/.ouro_eval_wrap_${eval_dir##*.}.ouro"
		emitted="$eval_dir/wrapped.c"
		exe="$eval_dir/wrapped.exe"
		frontend_err="$eval_dir/frontend.err"
		cc_log="$eval_dir/cc.log"
		trap 'rm -f "$wrap" "$emitted" "$exe" "$frontend_err" "$cc_log"; rmdir "$eval_dir"' EXIT
		{
			cat "$file"
			printf '\n\ndef __ouro_eval : %s := %s;\n' "$eval_type" "$body"
		} >"$wrap"
		ensure_collect
		units=$(collect_unit_lines "$wrap") || {
			echo "EVAL_FAIL $file: front end rejected the input" >&2
			echo "EVAL_BACKEND: lexer=ouro parser=ouro elab=ouro normalize=kernel-not-invoked runtime=c" >&2
			exit 1
		}
		set --
		while IFS= read -r u; do
			[ -n "$u" ] || continue
			set -- "$@" --unit "$u"
		done <<EOF
$units
EOF
		set +e
		OURO_EMIT_EVAL_TYPE=1 OURO_EMIT_IO_SHIMS=1 "$COMPILER" "$wrap" "$fuel" "$@" >"$emitted" 2>"$frontend_err"
		st=$?
		set -e
		if [ "$st" -ne 0 ]; then
			echo "EVAL_FAIL $file: front end rejected the input" >&2
			cat "$frontend_err" >&2 || true
			echo "EVAL_BACKEND: lexer=ouro parser=ouro elab=ouro normalize=kernel-not-invoked runtime=c" >&2
			exit 1
		fi
		CC_BIN="${CC:-cc}"
		command -v "$CC_BIN" >/dev/null 2>&1 || CC_BIN=gcc
		set +e
		"$CC_BIN" -O1 -std=c99 -DOURO_EVAL_CHECKED -Werror=implicit-function-declaration \
			-I "$ROOT/runtime" -o "$exe" "$emitted" \
			"$ROOT/runtime/ouro_rt.c" "$ROOT/runtime/ouro_io.c" "$ROOT/runtime/ouro_eval_main.c" \
			>"$cc_log" 2>&1
		st=$?
		set -e
		if [ "$st" -ne 0 ]; then
			echo "EVAL_FAIL $file: emitted C rejected by $CC_BIN" >&2
			cat "$cc_log" >&2 || true
			exit 1
		fi
		set +e
		"$exe"
		st=$?
		set -e
		if [ "$st" -ne 0 ]; then
			echo "EVAL_FAIL $file: extracted program exited $st" >&2
			exit 1
		fi
		echo "EVAL_BACKEND: lexer=ouro parser=ouro elab=ouro normalize=kernel-not-invoked runtime=c" >&2
		exit 0
		;;
	collect)
		shift
		ensure_collect
		cd "$OLDPWD_OURO"
		[ "$#" -eq 1 ] || { echo "usage: ouro1 collect FILE.ouro" >&2; exit 2; }
		file=$(host_source_spelling "$1") || exit 1
		collect_entry_lines "$file"
		exit $?
		;;
	build)
		shift
		file=""
		out=""
		backend="native"
		target="x86_64-windows"
		noalloc=""
		tailrec=""
		build_usage="usage: ouro1 build FILE.ouro [--backend native] [--target x86_64-windows|x86_64-windows-kernel] [--out FILE] [--noalloc NAME] [--tailrec NAME]"
		seen_build_options=""
		while [ "$#" -gt 0 ]; do
			case "$1" in
			--backend|--target|--out|--noalloc|--tailrec)
				case "${2:-}" in
				''|-*) echo "ouro1: $1 requires a value" >&2; exit 2 ;;
				esac
				case " $seen_build_options " in
				*" $1 "*) echo "ouro1: duplicate option $1" >&2; exit 2 ;;
				esac
				seen_build_options="$seen_build_options $1"
				case "$1" in
				--backend) backend=${2:-} ;;
				--target) target=${2:-} ;;
				--out) out=${2:-} ;;
				--noalloc) noalloc=$2 ;;
				--tailrec) tailrec=$2 ;;
				esac
				shift 2 || exit 2
				;;
			--entry|--fuel)
				echo "ouro1: $1 is not supported on the C-hosted native driver" >&2
				exit 2
				;;
			--*)
				echo "$build_usage" >&2
				exit 2
				;;
			*.ouro)
				if [ -n "$file" ]; then
					echo "$build_usage" >&2
					exit 2
				fi
				file=$1
				shift
				;;
			*)
				echo "$build_usage" >&2
				exit 2
				;;
			esac
		done
		if [ -z "$file" ]; then
			echo "$build_usage" >&2
			exit 2
		fi
		if [ "$backend" != native ]; then
			echo "native-build: unsupported backend: $backend" >&2
			exit 1
		fi
		case "$target" in
			x86_64-windows) extension=exe ;;
			x86_64-windows-kernel) extension=sys ;;
			*) echo "native-build: unsupported target: $target" >&2; exit 1 ;;
		esac
		if [ -n "$program" ]; then
			out=$(make_abs "${out:-_build/native/${program}.$extension}" "$OLDPWD_OURO")
		elif [ -z "$out" ]; then
			stem=$(basename "$file")
			case "$stem" in
			*.ouro) stem=${stem%.ouro} ;;
			esac
			out="$ROOT/_build/native/${stem}.$extension"
		fi
		ensure_native_build || exit 1
		if [ "$target" = x86_64-windows-kernel ] || [ -n "$noalloc$tailrec" ]; then
			file=$(normalize_ouro_source "$file") || exit 1
			set -- --coil-dispatch build "$file" --out "$out"
			if [ "$target" = x86_64-windows-kernel ]; then set -- "$@" --target "$target"; fi
			if [ -n "$noalloc" ]; then set -- "$@" --noalloc "$noalloc"; fi
			if [ -n "$tailrec" ]; then set -- "$@" --tailrec "$tailrec"; fi
			exec "$NATIVE_BUILD" "$@"
		fi
		native_build_program "$file" "$out"
		exit $?
		;;
	run)
		shift
		if [ "$#" -lt 1 ]; then
			echo "usage: ouro1 run FILE.ouro" >&2
			exit 2
		fi
		file=$1
		shift
		case "$file" in
			*.[sS][yY][sS]) echo "ouro1: run requires an Ouro source file" >&2; exit 2 ;;
		esac
		ensure_native_build || exit 1
		stem=$(basename "$file")
		case "$stem" in
		*.ouro) stem=${stem%.ouro} ;;
		esac
		outdir="$ROOT/_build/native/run"
		if [ -n "$program" ]; then
			stem=$program
			outdir="$OLDPWD_OURO/_build/native/run"
		fi
		mkdir -p "$outdir"
		out="$outdir/${stem}.exe"
		if [ -n "$program" ]; then
			native_build_program "$file" "$out" >/dev/null || exit $?
			cd "$OLDPWD_OURO"
		else
			native_build_program "$file" "$out" || exit $?
		fi
		exec "$out" "$@"
		;;
	doctor)
		shift
		ensure_native_build || exit 1
		exec "$NATIVE_BUILD" doctor "$@"
		;;
	check)
		if [ -n "$artifact" ]; then
			artifact=$(make_abs "$artifact" "$OLDPWD_OURO")
		fi
		[ -n "$fuel" ] || fuel="${OURO1_CHECK_FUEL:-16000}"
		# Resolve relative input paths from the caller's directory. For example,
		# pkg verify passes files from its project outside the toolchain root.
		file=$(host_source_spelling "$file") || exit 1
		case "$file" in
			/*) ;;
			*) file="$OLDPWD_OURO/$file" ;;
		esac
		if [ ! -f "$file" ]; then
			printf '%s\n' "CHECK_FAIL: missing $file" >&2
			exit 1
		fi
		case "$file" in
			"$ROOT"/*) file=${file#"$ROOT"/} ;;
		esac
		ensure_collect
		units=$(collect_entry_lines "$file") || exit 1
		set --
		nunits=0
		first_unit=""
		last_unit=""
		while IFS= read -r u; do
			[ -n "$u" ] || continue
			nunits=$((nunits + 1))
			[ -n "$first_unit" ] || first_unit=$u
			last_unit=$u
			set -- "$@" --unit "$u"
		done <<EOF
$units
EOF
		[ "$nunits" -gt 0 ] || { echo "CHECK_FAIL: empty source closure" >&2; exit 1; }
		# The collector owns path normalization and emits the entry last.
		# Use that spelling for root identity, including inputs with ./ segments.
		file=$last_unit
		# Seed compile_units still turns some surface diagnostics
		# (OURO-LIST-001) into CErr 2. A singleton closure is the
		# compile_to_cores path and keeps the stable code.
		# Effect/perform/handle needs compile_units so fe_link can
		# run rewrite_handlers (stitch_source never does).
		if [ "$nunits" -le 1 ] && { [ -z "$first_unit" ] || [ "$first_unit" = "$file" ]; }; then
			if ! grep -Eq '(^|[[:space:]])(effect|perform|handle)[[:space:]]' "$file"
			then
				set --
			fi
		fi
		if [ -n "$artifact" ]; then
			set -- --emit-checked-program "$artifact" "$@"
		fi
		exec "$COMPILER" check "$file" "$fuel" "$@"
		;;
	rebuild)
		shift
		exec sh "$ROOT/scripts/stage_loop.sh" "$@"
		;;
	analyze)
		shift
		# A profile is a union of existing native families, not another runner.
		# Rotate the original argv once so quoted paths and option values remain
		# intact. Values named --enable-style are paths, never profile switches.
		style_value=0
		for a do
			shift
			if [ "$style_value" -eq 1 ]; then
				set -- "$@" "$a"
				style_value=0
			else
				case "$a" in
				--scope|--api-baseline)
					set -- "$@" "$a"
					style_value=1
					;;
				--enable-style)
					set -- "$@" --enable-dataflow --enable-metrics \
						--enable-simplify --enable-perf --enable-naming
					;;
				*) set -- "$@" "$a" ;;
				esac
			fi
		done
		BIN=$(prepare_tool tools/analyze/main.ouro "$C_BUILD_DIR/ouro-analyze" native)
		want_drive=0
		for a in "$@"; do
			case "$a" in
			--enable-effects|--enable-capability|--enable-extract|--enable-match|--enable-cfg|--enable-dataflow|--enable-semantic|--enable-property|--enable-absint|--enable-symexec|--enable-taint|--enable-contracts|--enable-metrics|--enable-duplication|--enable-trust|--enable-simplify|--enable-perf|--enable-redundant-work|--enable-naming|--enable-errors|--enable-light|--enable-heavy|--enable-strict|--enable-all)
				want_drive=1
				;;
			esac
		done
		cd "$OLDPWD_OURO"
		# shellcheck source=scripts/python.sh
		. "$ROOT/scripts/python.sh"
		if [ -z "${PYTHON:-}" ] && \
			[ "${OURO_ANALYZE_ALLOW_UNBOUNDED:-0}" != "1" ]; then
			echo "ANALYZE_FAIL: bounded analyzer runner requires Python; install Python or set OURO_ANALYZE_ALLOW_UNBOUNDED=1 on a dedicated host" >&2
			exit 1
		fi
		# Nested IO can drop the `exit n` thunk. Map shown diagnostics
		# to a non-zero status so packaged analyze matches the suite
		# contract (any OURO-* line means failure).
		tmp="$ROOT/_build/analyze.last.out"
		set +e
		if [ "$want_drive" -eq 0 ]; then
			# The extracted runtime owns a process-lifetime arena. Large safe
			# profiles therefore run one native analyzer process per file plus
			# a compact native architecture pass.
			if [ -n "${PYTHON:-}" ]; then
				"$PYTHON" "$ROOT/scripts/analyze_bounded.py" \
					--bin "$BIN" --caller "$OLDPWD_OURO" -- "$@" >"$tmp"
			else
				"$BIN" "$@" >"$tmp"
			fi
		else
			if [ -n "${PYTHON:-}" ]; then
				"$PYTHON" "$ROOT/scripts/analyze_bounded.py" \
					--bin "$BIN" --caller "$OLDPWD_OURO" -- "$@" >"$tmp"
			else
				"$BIN" "$@" >"$tmp"
			fi
		fi
		st=$?
		drive_tmp="$ROOT/_build/analyze.last.drive.out"
		: >"$drive_tmp"
		st2=0
		if [ "$want_drive" -eq 1 ] && [ "$st" -ne 2 ]; then
			DRIVE=$(prepare_tool tools/analyze/drive_main.ouro "$C_BUILD_DIR/ouro-analyze-drive" native)
			st2=$?
			if [ "$st2" -eq 0 ]; then
				if [ -n "${PYTHON:-}" ]; then
					"$PYTHON" "$ROOT/scripts/analyze_bounded.py" --drive \
						--bin "$DRIVE" --caller "$OLDPWD_OURO" -- "$@" >"$drive_tmp"
				else
					"$DRIVE" "$@" >"$drive_tmp"
				fi
				st2=$?
			fi
		fi
		# A dropped exit thunk is not proof of a clean structured run. Require
		# complete zero-count banners as well as rc=0, and reject diagnostics
		# from either binary. An enabled family must process at least one file.
		if [ "$want_drive" -eq 1 ] && [ "$st" -ne 2 ] && [ "$st2" -eq 0 ]; then
			drive_report=$(tr -d '\r' <"$drive_tmp" | grep '^ANALYZE_DRIVE ')
			if [ "$(printf '%s\n' "$drive_report" | grep -c '^ANALYZE_DRIVE ')" -ne 1 ] ||
				printf '%s\n' "$drive_report" | grep -Ev \
					'^ANALYZE_DRIVE files=[1-9][0-9]* findings=0 rejected=0 families=[a-z]+(,[a-z]+)*$' >/dev/null ||
				grep -F "OURO-" "$drive_tmp" >/dev/null; then
				echo "ANALYZE_FAIL: structured runner did not provide a consistent clean report" >&2
				st2=1
			fi
		fi
		set -e
		# ANALYZE_OK is the verdict of the whole run, never of one half alone.
		if [ "$st" -ne 0 ] || [ "$st2" -ne 0 ] || grep -F "OURO-" "$tmp" >/dev/null; then
			grep -v -e '^ANALYZE_OK ' -e '^ANALYZE_FACTS ' "$tmp" || true
			st=1
		else
			cat "$tmp"
		fi
		cat "$drive_tmp"
		if [ "$st" -ne 0 ]; then
			exit 1
		fi
		exit 0
		;;
	lint)
		shift
		lint_timing_phase=
		lint_timing_finish() {
			if [ -n "$lint_timing_phase" ]; then
				quality_timing_finish "$OURO_CI_GATE_NAME" "$lint_timing_phase" lint "$1" "$lint_phase_started"
			fi
		}
		case "${OURO_CI_GATE_NAME:-}" in
		lint-changed|lint-changed-fast)
			# shellcheck source=scripts/python.sh
			. "$ROOT/scripts/python.sh"
			[ -n "${PYTHON:-}" ] || { echo "LINT_FAIL: no working Python" >&2; exit 127; }
			# shellcheck source=scripts/quality_timing.sh
			. "$ROOT/scripts/quality_timing.sh"
			lint_timing_phase=prepare
			lint_phase_started=$(quality_clock_ms)
			trap 'lint_timing_finish "$?"' EXIT
			;;
		esac
		need_style=1
		need_semantic=1
		families_explicit=0
		prev=""
		for arg do
			case "$prev" in
			--family)
				if [ "$families_explicit" -eq 0 ]; then
					need_style=0
					need_semantic=0
					families_explicit=1
				fi
				case "$arg" in
				style) need_style=1 ;;
				semantic) need_semantic=1 ;;
				esac
				prev=""
				continue
				;;
			--profile|--shard)
				prev=""
				continue
				;;
			esac
			case "$arg" in
			--) break ;;
			--family|--profile|--shard) prev=$arg ;;
			esac
		done
		lint_bundle=all
		if [ "$prepared_lint" -eq 0 ]; then
			case "$need_style:$need_semantic" in
			0:0) lint_bundle=none ;;
			1:0) lint_bundle=style ;;
			0:1) lint_bundle=semantic ;;
			esac
		fi
		lint_dir=$C_BUILD_DIR
		BIN="$C_BUILD_DIR/ouro-lint"
		# shellcheck source=scripts/python.sh
		. "$ROOT/scripts/python.sh"
		if [ -z "${PYTHON:-}" ]; then
			echo "LINT_FAIL: native build receipt verification requires Python" >&2
			exit 127
		fi
		# Successful preparation must preserve lint's quiet-success protocol.
		if [ "$prepared_lint" -eq 1 ]; then
			"$PYTHON" "$ROOT/scripts/native_tool_build.py" tools/lint.ouro "$BIN" \
				--compiler "$COMPILER" --verify-published >/dev/null
		elif [ "$lint_bundle" != all ]; then
			# A partial receipt must never replace the published bundle.
			lint_dir="$C_BUILD_DIR/lint-families/$lint_bundle"
			BIN="$lint_dir/ouro-lint"
			lint_selected() {
				"$PYTHON" "$ROOT/scripts/native_tool_build.py" tools/lint.ouro "$BIN" \
					--compiler "$COMPILER" --lint-companions "$lint_bundle" "$@"
			}
			if ! lint_selected --check >/dev/null 2>&1; then
				mkdir -p "$lint_dir"
				if ! lint_selected >"$lint_dir/ouro-lint.build.log" 2>&1; then
					cat "$lint_dir/ouro-lint.build.log" >&2
					exit 1
				fi
			fi
		else
			BIN=$(prepare_tool tools/lint.ouro "$BIN" native)
		fi
		BIN=$(installed_executable "$BIN")
		# MSYS may resolve a suffixless -e test to .exe. Native companion
		# validation still needs the actual filename in its environment.
		if [ "$need_style" -eq 1 ]; then
			STYLE="$lint_dir/ouro-lint-style"
			if [ -x "${STYLE}.exe" ]; then
				STYLE="${STYLE}.exe"
			fi
			OURO_LINT_STYLE_EXE="$STYLE"
			export OURO_LINT_STYLE_EXE
		fi
		if [ "$need_semantic" -eq 1 ]; then
			SEMANTIC="$lint_dir/ouro-clippy-grade-firewall"
			if [ -x "${SEMANTIC}.exe" ]; then
				SEMANTIC="${SEMANTIC}.exe"
			fi
			OURO_LINT_SEMANTIC_EXE="$SEMANTIC"
			export OURO_LINT_SEMANTIC_EXE
		fi
		cd "$OLDPWD_OURO"
		# Ouro owns selection, exclusions, import discovery and per-file child
		# execution. The host only supplies a memory cap and checks the quiet
		# success protocol; it never chooses which source files to analyze.
		out=$(mktemp)
		err=$(mktemp) || { rm -f "$out"; exit 1; }
		trap 'lint_timing_finish "$?"; rm -f "$out" "$err"' EXIT
		if [ -n "$lint_timing_phase" ]; then
			lint_timing_finish 0
			lint_timing_phase=run
			lint_phase_started=$(quality_clock_ms)
		fi
		set +e
		if command -v prlimit >/dev/null 2>&1; then
			prlimit --as=8589934592 -- "$BIN" "$@" >"$out" 2>"$err"
		else
			"$BIN" "$@" >"$out" 2>"$err"
		fi
		st=$?
		set -e
		cat "$out"
		cat "$err" >&2
		if [ "$st" -eq 0 ] && { [ -s "$out" ] || [ -s "$err" ]; }; then
			echo "LINT_FAIL: native runner returned success with diagnostic output" >&2
			st=1
		fi
		exit "$st"
		;;
	fmt)
		shift
		BIN=$(prepare_tool tools/fmt.ouro "$C_BUILD_DIR/ouro-fmt" native)
		cd "$OLDPWD_OURO"
		exec "$BIN" "$@"
		;;
	fix)
		shift
		BIN=$(prepare_tool tools/fix/main.ouro "$C_BUILD_DIR/ouro-fix")
		cd "$OLDPWD_OURO"
		exec "$BIN" "$@"
		;;
	doc)
		shift
		BIN=$(prepare_tool tools/doc.ouro "$C_BUILD_DIR/ouro-doc")
		exec "$BIN" "$@"
		;;
	pkg)
		# Resolve package manifests from the caller's directory. When no checker
		# is configured, pkg verify uses this wrapper to check installed modules.
		shift
		if [ -z "${OURO_PKG_CHECK:-}" ] && [ -z "${OURO_TEST_CHECK:-}" ]; then
			OURO_PKG_CHECK="$ROOT/scripts/ouro1.sh"
			export OURO_PKG_CHECK
		fi
		BIN=$(prepare_tool tools/pkg/main.ouro "$C_BUILD_DIR/ouro-pkg")
		cd "$OLDPWD_OURO"
		exec "$BIN" "$@"
		;;
	test)
		shift
		if [ -z "${OURO_TEST_CHECK:-}" ]; then
			OURO_TEST_CHECK="$ROOT/scripts/ouro1.sh"
			OURO_TEST_BUILD="${OURO_TEST_BUILD:-$ROOT/scripts/build_tool.sh}"
			OURO_HOSTED_COMPILER_WRAPPER="${OURO_HOSTED_COMPILER_WRAPPER:-$OURO_TEST_CHECK}"
			export OURO_TEST_CHECK OURO_TEST_BUILD OURO_HOSTED_COMPILER_WRAPPER
		fi
		BIN="$C_BUILD_DIR/ouro-test"
		if [ "${OURO_PREPARED_TEST_RUNNER+x}" = x ]; then
			BIN=$OURO_PREPARED_TEST_RUNNER
			# shellcheck source=scripts/python.sh
			. "$ROOT/scripts/python.sh"
			if [ -z "$BIN" ] || [ -z "${PYTHON:-}" ]; then
				echo "TEST_FAIL: prepared test runner verification needs a runner path and Python" >&2
				exit 125
			fi
			"$PYTHON" "$ROOT/scripts/native_tool_build.py" tools/test/main.ouro "$BIN" \
				--compiler "$COMPILER" --verify-published >/dev/null || exit 125
		else
			BIN=$(prepare_tool tools/test/main.ouro "$BIN")
		fi
		cd "$OLDPWD_OURO"
		exec "$BIN" "$@"
		;;
	lsp)
		# Resolve the language client's relative paths from the caller's directory.
		shift
		BIN=$(prepare_tool tools/lsp.ouro "$C_BUILD_DIR/ouro-lsp")
		cd "$OLDPWD_OURO"
		exec "$BIN" "$@"
		;;
esac

[ -x "$COMPILER" ] || {
	echo "ouro1: compiler missing" >&2
	exit 1
}
exec "$COMPILER" "$@"
