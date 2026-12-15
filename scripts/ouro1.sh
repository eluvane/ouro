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
	[A-Za-z]:*) ROOT=$(cygpath -u "$ROOT") ;;
	esac
fi
ROOT=$(printf '%s\n' "$ROOT" | tr "\\\\" '/')
OLDPWD_OURO=$(pwd)
cd "$ROOT"
export OURO_ROOT="$ROOT"

usage() {
	printf '%s\n' "usage:" "  ouro1 <file.ouro> [fuel] [--module SUF] [--unit PATH]..." \
		"  ouro1 check FILE [fuel] [--emit-checked-program FILE]" "  ouro1 collect FILE" \
		"  ouro1 check --fast [--base REF | FILE ...] [--jobs N] [--plan | --watch] [--lint]" \
		"  ouro1 eval FILE (--eval EXPR | --print NAME) [--type TYPE]" \
		"  ouro1 rebuild" "  ouro1 analyze [--strict] [--dump-facts] [--enable-FAMILY|--enable-style|--enable-light|--enable-heavy|--enable-all] [--scope PATH]..." \
		"  ouro1 lint [--deny] [--profile project|strict|release] [--family language|style|semantic] [PATH...]" \
		"  ouro1 fmt [--check | --write] FILE..." \
		"  ouro1 fix [--check | --write] FILE..." \
		"  ouro1 pkg (init | add NAME | remove NAME | install | lock | update | list | verify)" \
		"  ouro1 test [PATH...]" \
		"  ouro1 doc [--check] [--out DIR] FILE..." \
		"  ouro1 lsp   (language server on stdio)" \
		"  ouro1 build FILE.ouro [--backend native] [--target x86_64-windows] [--out FILE] [--noalloc NAME] [--tailrec NAME]" \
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

# Read only the scalar C output setting to avoid Python startup on hosted
# commands. ouro_build.py owns full validation, overrides, and cache policy.
cfg_c_build_dir() {
	[ -f "$ROOT/Ouro.seal" ] || return 0
	awk '
	function trim(s) { sub(/^[[:space:]]+/, "", s); sub(/[[:space:]]+$/, "", s); return s }
	{
		line = $0; out = ""; quote = ""
		for (i = 1; i <= length(line); i++) {
			ch = substr(line, i, 1)
			if ((ch == "\"" || ch == "\047") && quote == "") quote = ch
			else if (ch == quote) quote = ""
			if (ch == "#" && quote == "") break
			if (ch == "-" && quote == "" && i < length(line) && substr(line, i + 1, 1) == "-") break
			out = out ch
		}
		if (out ~ /^[[:space:]]*(c_out|c_build_dir)[[:space:]]*=/) {
			sub(/^[^=]*=/, "", out); out = trim(out)
			if ((substr(out, 1, 1) == "\"" && substr(out, length(out), 1) == "\"") ||
			    (substr(out, 1, 1) == "\047" && substr(out, length(out), 1) == "\047")) {
				out = substr(out, 2, length(out) - 2)
			}
			print out; exit
		}
	}' "$ROOT/Ouro.seal"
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

if [ "$cmd" = check ] && [ "${2:-}" = --fast ] && [ -z "$program" ]; then
	shift 2
	# shellcheck source=scripts/python.sh
	. "$ROOT/scripts/python.sh"
	if [ -z "${PYTHON:-}" ]; then
		echo "CHECK_FAIL: no working Python for check --fast" >&2
		exit 127
	fi
	cd "$OLDPWD_OURO"
	exec "$PYTHON" -B "$ROOT/scripts/fast_check.py" "$@"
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

ensure_collect() {
	if [ "$prepared_check" -eq 1 ]; then
		COLLECT=$OURO_PREPARED_COLLECTOR
		if [ ! -f "$COLLECT" ] || [ ! -x "$COLLECT" ]; then
			echo "CHECK_FAIL: prepared collector unavailable: $COLLECT" >&2
			return 125
		fi
		return 0
	fi
	COLLECT="$C_BUILD_DIR/ouro-collect"
	# Windows gcc -o ouro-collect writes ouro-collect.exe and can leave a
	# host-shim script in the un-suffixed name. ouro1 check/collect must
	# use the native collector (`collect_units: import cycle`), not
	# frontend_regen via host_tools.py.
	if [ -f "$COLLECT" ] && [ "$(wc -c <"$COLLECT")" -lt 4096 ]; then
		case "$(head -n 1 "$COLLECT" 2>/dev/null)" in
		'#!'*) rm -f "$COLLECT" ;;
		esac
	fi
	if [ -x "$C_BUILD_DIR/ouro-collect.exe" ]; then
		COLLECT="$C_BUILD_DIR/ouro-collect.exe"
	fi
	if [ ! -x "$COLLECT" ] || [ -n "$(find "$ROOT/tools/collect.ouro" \
		"$ROOT/tools/collect_core.ouro" \
		-newer "$COLLECT" -print -quit 2>/dev/null)" ]; then
		mkdir -p "$C_BUILD_DIR"
		# Keep successful bootstrap output out of the check/collect protocol.
		# Failed builds retain their complete diagnostics on stderr.
		if ! OURO_BUILD_TOOL_MODE=native \
			sh "$ROOT/scripts/build_tool.sh" tools/collect.ouro \
			"$C_BUILD_DIR/ouro-collect" >"$C_BUILD_DIR/ouro-collect.build.log" 2>&1; then
			cat "$C_BUILD_DIR/ouro-collect.build.log" >&2
			return 1
		fi
		if [ -x "$C_BUILD_DIR/ouro-collect.exe" ]; then
			COLLECT="$C_BUILD_DIR/ouro-collect.exe"
		else
			COLLECT="$C_BUILD_DIR/ouro-collect"
		fi
	fi
}

ensure_native_build() {
	NATIVE_BUILD="$C_BUILD_DIR/ouro-native-build"
	if [ -f "$NATIVE_BUILD" ] && [ "$(wc -c <"$NATIVE_BUILD")" -lt 4096 ]; then
		case "$(head -n 1 "$NATIVE_BUILD" 2>/dev/null)" in
		'#!'*) rm -f "$NATIVE_BUILD" ;;
		esac
	fi
	if [ -x "$C_BUILD_DIR/ouro-native-build.exe" ]; then
		NATIVE_BUILD="$C_BUILD_DIR/ouro-native-build.exe"
	fi
	if [ ! -x "$NATIVE_BUILD" ] || [ -n "$(find "$ROOT/tools/native_build.ouro" \
		"$ROOT/tools/fast_check.ouro" \
		"$ROOT/compiler/edit_check.ouro" \
		"$ROOT/compiler/file_elab.ouro" \
		"$ROOT/tools/native_build_core.ouro" \
		"$ROOT/tools/native_build_args.ouro" \
		"$ROOT/tools/native_build_programs.ouro" \
		"$ROOT/tools/native_build_execution_contracts.ouro" \
		"$ROOT/compiler/native/execution_contracts.ouro" \
		"$ROOT/compiler/native/mir_reachable.ouro" \
		"$ROOT/compiler/native/codegen.ouro" \
		"$ROOT/tools/native_cli_args.ouro" \
		"$ROOT/tools/pkg/seal.ouro" \
		"$ROOT/tools/collect_core.ouro" \
		"$ROOT/compiler/pipeline_abi.ouro" \
		"$ROOT/compiler/pipeline_support.ouro" \
		"$ROOT/compiler/repeated_work.ouro" \
		"$ROOT/compiler/source_failure_locations.ouro" \
		"$ROOT/compiler/source_failure_excerpt.ouro" \
		"$ROOT/compiler/source_excerpt.ouro" \
		"$COMPILER" \
		"$ROOT/compiler/native/lower_source.ouro" \
		"$ROOT/compiler/native/managed_stdio_compile.ouro" \
		"$ROOT/compiler/native/diagnostics.ouro" \
		-newer "$NATIVE_BUILD" -print -quit 2>/dev/null)" ]; then
		mkdir -p "$C_BUILD_DIR"
		if ! OURO_BUILD_TOOL_MODE=native \
			sh "$ROOT/scripts/build_tool.sh" tools/native_build.ouro \
			"$C_BUILD_DIR/ouro-native-build" 60000 \
			>"$C_BUILD_DIR/ouro-native-build.build.log" 2>&1; then
			cat "$C_BUILD_DIR/ouro-native-build.build.log" >&2
			return 1
		fi
		if [ -x "$C_BUILD_DIR/ouro-native-build.exe" ]; then
			NATIVE_BUILD="$C_BUILD_DIR/ouro-native-build.exe"
		else
			NATIVE_BUILD="$C_BUILD_DIR/ouro-native-build"
		fi
	fi
}

# Host collect on Windows may emit CRLF. IFS splitting must not keep CR in paths.
collect_unit_lines() {
	_units=$("$COLLECT" "$1") || return 1
	printf '%s\n' "$_units" | tr -d '\r'
}

# compile_units match-fails if the root is absolute under ROOT while units are
# repo-relative. Keep the same spelling as `ouro1 check`.
normalize_ouro_source() {
	_src=$1
	if command -v cygpath >/dev/null 2>&1; then
		case "$_src" in
		[A-Za-z]:*) _src=$(cygpath -u "$_src") ;;
		esac
	fi
	_src=$(printf '%s\n' "$_src" | tr "\\\\" '/')
	case "$_src" in
	"$ROOT"/*) _src=${_src#"$ROOT"/} ;;
	esac
	printf '%s\n' "$_src"
}

native_build_program() {
	_root=$(normalize_ouro_source "$1")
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
		OURO_EMIT_IO_SHIMS=1 "$COMPILER" "$wrap" "$fuel" "$@" >"$emitted" 2>"$frontend_err"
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
		"$CC_BIN" -O1 -std=c99 -Werror=implicit-function-declaration \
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
		exec "$COLLECT" "$@"
		;;
	build)
		shift
		file=""
		out=""
		backend="native"
		target="x86_64-windows"
		noalloc=""
		tailrec=""
		build_usage="usage: ouro1 build FILE.ouro [--backend native] [--target x86_64-windows] [--out FILE] [--noalloc NAME] [--tailrec NAME]"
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
		if [ "$target" != x86_64-windows ]; then
			echo "native-build: unsupported target: $target" >&2
			exit 1
		fi
		if [ -n "$program" ]; then
			out=$(make_abs "${out:-_build/native/${program}.exe}" "$OLDPWD_OURO")
		elif [ -z "$out" ]; then
			stem=$(basename "$file")
			case "$stem" in
			*.ouro) stem=${stem%.ouro} ;;
			esac
			out="$ROOT/_build/native/${stem}.exe"
		fi
		ensure_native_build || exit 1
		if [ -n "$noalloc$tailrec" ]; then
			set -- --coil-dispatch build "$(normalize_ouro_source "$file")" --out "$out"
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
		shift
		file=${1:?usage: ouro1 check FILE [fuel] [--emit-checked-program FILE]}
		shift
		fuel=""
		artifact=""
		if [ -z "$program" ]; then
			case "${1:-}" in
			''|-*) ;;
			*) fuel=$1; shift ;;
			esac
		fi
		while [ $# -gt 0 ]; do
			case "$1" in
				--emit-checked-program)
					[ $# -ge 2 ] || { echo "CHECK_FAIL: --emit-checked-program needs a path" >&2; exit 2; }
				if [ -n "$program" ]; then
					[ -z "$artifact" ] || { echo "CHECK_FAIL: duplicate --emit-checked-program" >&2; exit 2; }
					case "$2" in
					''|-*) echo "CHECK_FAIL: --emit-checked-program needs a path" >&2; exit 2 ;;
					esac
				fi
					artifact=$2
					shift 2
					;;
				*)
					[ -n "$program" ] || break
					case "$1" in
					-*) echo "CHECK_FAIL: unexpected argument: $1" >&2; exit 2 ;;
					''|*[!0-9]*) echo "CHECK_FAIL: invalid check fuel: $1" >&2; exit 2 ;;
					esac
					[ -z "$fuel" ] || { echo "CHECK_FAIL: unexpected argument: $1" >&2; exit 2; }
					fuel=$1
					shift
					;;
			esac
		done
		if [ -n "$program" ] && [ -n "$artifact" ]; then
			artifact=$(make_abs "$artifact" "$OLDPWD_OURO")
		fi
		[ -n "$fuel" ] || fuel="${OURO1_CHECK_FUEL:-16000}"
		# Resolve relative input paths from the caller's directory. For example,
		# pkg verify passes files from its project outside the toolchain root.
		case "$file" in
			/*) ;;
			[A-Za-z]:*) ;;
			*) file="$OLDPWD_OURO/$file" ;;
		esac
		if [ ! -f "$file" ]; then
			printf '%s\n' "CHECK_FAIL: missing $file" >&2
			exit 1
		fi
		# compile_units matches the input against the collector's repository-
		# relative unit paths. Convert Windows drive paths to MSYS form before
		# stripping the repository root.
		if command -v cygpath >/dev/null 2>&1; then
			case "$file" in
				[A-Za-z]:*) file=$(cygpath -u "$file") ;;
			esac
		fi
		file=$(printf '%s\n' "$file" | tr "\\\\" '/')
		case "$file" in
			"$ROOT"/*) file=${file#"$ROOT"/} ;;
		esac
		ensure_collect
		units=$(collect_unit_lines "$file") || exit 1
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
		BIN="$C_BUILD_DIR/ouro-analyze"
		DRIVE="$C_BUILD_DIR/ouro-analyze-drive"
		# Cross-host shells can report Linux while the configured compiler emits
		# PE files. Reuse the executable instead of rebuilding it on every run.
		if [ ! -e "$BIN" ] && [ -x "${BIN}.exe" ]; then
			BIN="${BIN}.exe"
		fi
		if [ ! -e "$DRIVE" ] && [ -x "${DRIVE}.exe" ]; then
			DRIVE="${DRIVE}.exe"
		fi
		if [ ! -x "$BIN" ] || [ -n "$(find "$ROOT/tools/analyze/main.ouro" \
			"$ROOT/tools/analyze/model.ouro" "$ROOT/tools/analyze/extract.ouro" \
			"$ROOT/tools/analyze/extract_tokens.ouro" "$ROOT/tools/analyze/hash.ouro" \
			"$ROOT/tools/analyze/families.ouro" "$ROOT/tools/analyze/policy.ouro" \
			"$ROOT/tools/analyze/architecture.ouro" \
			"$ROOT/tools/analyze/deadcode.ouro" \
			"$ROOT/tools/analyze/suppressions.ouro" \
			"$ROOT/tools/analyze/api_surface.ouro" \
			"$ROOT/tools/analyze/trust.ouro" "$ROOT/scripts/ouro1.sh" \
			-type f \( -name '*.ouro' -o -name 'ouro1.sh' \) \
			! -name 'drive_main.ouro' \
			-newer "$BIN" -print -quit 2>/dev/null)" ]; then
			# Native only. The cone is tools/analyze plus the five fact cores
			# policy.ouro imports; structured cores stay in ouro-analyze-drive.
			# Launcher changes also retire any previously installed host shim.
			OURO_BUILD_TOOL_MODE=native \
				sh "$ROOT/scripts/build_tool.sh" tools/analyze/main.ouro "$BIN" >&2
		fi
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
			if [ ! -x "$DRIVE" ] || [ -n "$(find "$ROOT/tools/analyze" \
				"$ROOT/tools/analyze/drive_main.ouro" "$ROOT/tools/quality" \
				-type f -name '*.ouro' ! -path '*/test/*' \
				-newer "$DRIVE" -print -quit 2>/dev/null)" ]; then
				# Build the structured cone only after the base safety preflight.
				# Ordinary rc=1 diagnostics still get their structured companions.
				OURO_BUILD_TOOL_MODE=native \
					sh "$ROOT/scripts/build_tool.sh" \
					tools/analyze/drive_main.ouro "$DRIVE" >&2
				st2=$?
			fi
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
		lint_stub=0
		if [ "$prepared_lint" -eq 0 ] && [ -f "$BIN" ] && [ "$(wc -c <"$BIN")" -lt 4096 ]; then
			case "$(head -n 1 "$BIN" 2>/dev/null)" in
			'#!'*) lint_stub=1 ;;
			esac
		fi
		# Retain the existing freshness boundary for injected shell test workers.
		# A stale worker or a Windows native image must enter receipt validation.
		if [ "$lint_stub" -eq 1 ]; then
			if [ -x "${BIN}.exe" ] || [ -n "$(find "$ROOT/tools/lint.ouro" \
				"$ROOT/tools/lint_worker.ouro" "$ROOT/tools/lint_host.ouro" "$ROOT/tools/lint_names.ouro" \
				"$ROOT/tools/quality" "$ROOT/compiler/lint.ouro" \
				"$ROOT/tools/clippy/session_policy.ouro" "$ROOT/scripts/native_tool_build.py" \
				-newer "$BIN" -print -quit 2>/dev/null)" ]; then
				lint_stub=0
			fi
		fi
		if [ "$lint_stub" -eq 0 ]; then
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
			elif ! "$PYTHON" "$ROOT/scripts/native_tool_build.py" tools/lint.ouro "$BIN" \
				--compiler "$COMPILER" --check >/dev/null 2>&1; then
				mkdir -p "$C_BUILD_DIR"
				if ! OURO_BUILD_TOOL_MODE=native \
					sh "$ROOT/scripts/build_tool.sh" tools/lint.ouro "$BIN" \
					>"$C_BUILD_DIR/ouro-lint.build.log" 2>&1; then
					cat "$C_BUILD_DIR/ouro-lint.build.log" >&2
					exit 1
				fi
			fi
			if [ -x "${BIN}.exe" ]; then BIN="${BIN}.exe"; fi
		fi
		if [ "$lint_stub" -eq 0 ]; then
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
		BIN="$C_BUILD_DIR/ouro-fmt"
		if [ ! -x "$BIN" ] || [ -n "$(find "$ROOT/tools/fmt.ouro" "$ROOT/tools/fmt_pipeline.ouro" \
			"$ROOT/tools/analyze/format.ouro" \
			"$ROOT/scripts/ouro1.sh" \
			-newer "$BIN" \
			-print -quit 2>/dev/null)" ]; then
			OURO_BUILD_TOOL_MODE=native \
				sh "$ROOT/scripts/build_tool.sh" tools/fmt.ouro "$BIN" >&2
		fi
		exec "$BIN" "$@"
		;;
	fix)
		shift
		BIN="$C_BUILD_DIR/ouro-fix"
		sh "$ROOT/scripts/build_tool.sh" tools/fix/main.ouro "$BIN" >&2
		exec "$BIN" "$@"
		;;
	doc)
		shift
		BIN="$C_BUILD_DIR/ouro-doc"
		if [ ! -x "$BIN" ] || [ -n "$(find "$ROOT/tools/doc.ouro" "$ROOT/tools/doc" -newer "$BIN" \
			-print -quit 2>/dev/null)" ]; then
			sh "$ROOT/scripts/build_tool.sh" tools/doc.ouro "$BIN" >&2
		fi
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
		BIN="$C_BUILD_DIR/ouro-pkg"
		if [ ! -x "$BIN" ] || [ -n "$(find "$ROOT/tools/pkg" -newer "$BIN" \
			-print -quit 2>/dev/null)" ]; then
			sh "$ROOT/scripts/build_tool.sh" tools/pkg/main.ouro "$BIN" >&2
		fi
		cd "$OLDPWD_OURO"
		exec "$BIN" "$@"
		;;
	test)
		# The hosted wrapper expands ordinary path arguments. The Ouro runner
		# handles test execution, manifests, and native suite selection.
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
		elif [ ! -x "$BIN" ] || [ -n "$(find "$ROOT/tools/test" "$ROOT/std/test.ouro" \
			-newer "$BIN" -print -quit 2>/dev/null)" ]; then
			mkdir -p "$C_BUILD_DIR"
			if ! sh "$ROOT/scripts/build_tool.sh" tools/test/main.ouro "$BIN" \
				>"$C_BUILD_DIR/ouro-test.build.log" 2>&1; then
				cat "$C_BUILD_DIR/ouro-test.build.log" >&2
				exit 1
			fi
		fi
		cd "$OLDPWD_OURO"
		case "${1:-}" in
		--manifest|--manifest=*|--native-suite|--native-suite=*|--suite-probe-failure|--help)
			exec "$BIN" "$@"
			;;
		esac
		if [ "$#" -eq 0 ]; then
			set -- .
		fi
		list=$(mktemp)
		for p in "$@"; do
			if [ -d "$p" ]; then
				find "$p" -type f -name '*_test.ouro' |
				while IFS= read -r f; do
					case "$f" in
					*/_build/*|*/_cache/*|*/_opam/*|*/_tools/*|*/.git/*|*/bad/*|*/future/*|*/fixtures/*|*/bench/*)
						continue
						;;
					esac
					printf '%s\n' "$f"
				done >>"$list"
			else
				printf '%s\n' "$p" >>"$list"
			fi
		done
		# shellcheck disable=SC2046
		set -- $(cat "$list")
		rm -f "$list"
		exec "$BIN" "$@"
		;;
	lsp)
		# Resolve the language client's relative paths from the caller's directory.
		shift
		BIN="$C_BUILD_DIR/ouro-lsp"
		if [ ! -x "$BIN" ] || [ -n "$(find "$ROOT/tools/lsp.ouro" "$ROOT/tools/lsp_model.ouro" "$ROOT/tools/lsp_text_encoding.ouro" "$ROOT/tools/doc.ouro" "$ROOT/tools/doc/model.ouro" \
			-newer "$BIN" -print -quit 2>/dev/null)" ]; then
			sh "$ROOT/scripts/build_tool.sh" tools/lsp.ouro "$BIN" >&2
		fi
		cd "$OLDPWD_OURO"
		exec "$BIN" "$@"
		;;
esac

[ -x "$COMPILER" ] || {
	echo "ouro1: compiler missing" >&2
	exit 1
}
exec "$COMPILER" "$@"
