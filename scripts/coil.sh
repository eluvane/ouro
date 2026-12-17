#!/usr/bin/env sh
# The project CLI uses ouro1.sh for compiler, tool, and package commands.

set -eu
ROOT="${OURO_ROOT:-}"
if [ -z "$ROOT" ]; then
	ROOT=$(CDPATH='' cd "$(dirname "$0")/.." && pwd)
fi
if command -v cygpath >/dev/null 2>&1; then
	case "$ROOT" in
	[A-Za-z]:*) ROOT=$(cygpath -u "$ROOT") ;;
	esac
fi
ROOT=$(printf '%s\n' "$ROOT" | tr "\\\\" '/')
OURO1="$ROOT/scripts/ouro1.sh"

usage() {
	printf '%s\n' "usage:" \
		"  coil check FILE [fuel]" \
		"  coil check --fast [--base REF | FILE ...] [--jobs N] [--plan | --watch] [--lint]" \
		"  coil predict --event pull_request|push|merge_group --base REF [--head REF] [--pr-head REF] [--json] [--probe lint-changed-fast -- FILE]" \
		"  coil laws FILE [--functions NAME,...] [--depth N] [--max-length N] [--proofs N] [--induct]" \
		"  coil lab (collections|specialize|ornament|cost|euclid|simplify) ..." \
		"  coil test --why FILE [--root NAME] [--against FILE | --ask]" \
		"  coil eval FILE (--eval EXPR | --print NAME) [--type TYPE]" \
		"  coil fmt [--check | --write] FILE..." \
		"  coil fix [--check | --write] FILE..." \
		"  coil analyze [ARGS...]" \
		"  coil lint [--deny] [--profile project|strict|release] [--family language|style|semantic] [PATH...]" \
		"  coil test [PATH...]" \
		"  coil doc [--check] [--out DIR] FILE..." \
		"  coil build FILE.ouro [--backend native] [--target x86_64-windows|x86_64-windows-kernel] [--out FILE] [--noalloc NAME] [--tailrec NAME]" \
		"  coil build FILE.ouro --target wasm32 (--export NAME | --abi FILE) --out DIR [browser toolchain options]" \
		"  coil build [--profile dev|release]" \
		"  coil run FILE.ouro" \
		"  coil build|check|run --program NAME ..." \
		"  coil cache status|clean" \
		"  coil config show" \
		"  coil init [--name NAME] [--registry DIR]" \
		"  coil add NAME [--range RANGE]" \
		"  coil remove NAME" \
		"  coil install [--sha256]" \
		"  coil lock [--sha256] | coil resolve | coil seal" \
		"  coil update [--sha256]" \
		"  coil list" \
		"  coil verify [--sha256]" \
		"  coil doctor"
}

suggest_command() {
	case "$1" in -*) return ;; esac
	COIL_TYPED="$1" LC_ALL=C awk '
	function one_edit(a, b, i, d) {
		d = length(a) - length(b)
		if (d < -1 || d > 1 || a == b) return 0
		for (i = 1; substr(a, i, 1) == substr(b, i, 1); ++i) {}
		if (d == 1) return substr(a, i+1) == substr(b, i)
		if (d == -1) return substr(a, i) == substr(b, i+1)
		return substr(a, i+1) == substr(b, i+1) ||
			(substr(a, i, 1) == substr(b, i+1, 1) && substr(a, i+1, 1) == substr(b, i, 1) &&
			 substr(a, i+2) == substr(b, i+2))
	}
	BEGIN {
		commands = "check predict laws lab collect eval rebuild analyze lint fmt fix test doc lsp build run cache config clean"
		count = split(commands " init add remove install lock update list verify resolve seal pkg doctor help", names)
		for (n = 1; n <= count; ++n) {
			if (!one_edit(ENVIRON["COIL_TYPED"], names[n])) continue
			if (match_name != "") exit
			match_name = names[n]
		}
		if (match_name != "") printf "Did you mean \047%s\047?\n", match_name
	}'
}

cmd=${1:-}
case "$cmd" in
	""|-h|--help|help)
		usage
		exit 2
		;;
	init|add|remove|install|lock|update|list|verify)
		shift
		exec sh "$OURO1" pkg "$cmd" "$@"
		;;
	resolve|seal)
		shift
		exec sh "$OURO1" pkg lock "$@"
		;;
	publish)
		echo "coil publish: not implemented" >&2
		exit 2
		;;
	pkg)
		shift
		exec sh "$OURO1" pkg "$@"
		;;
	doctor)
		shift
		exec sh "$OURO1" doctor "$@"
		;;
	check|predict|laws|lab|collect|eval|rebuild|analyze|lint|fmt|fix|test|doc|lsp|build|run|cache|config|clean)
		exec sh "$OURO1" "$@"
		;;
	*)
		printf 'coil: unknown command: %s\n' "$cmd" >&2
		suggest_command "$cmd" >&2
		usage
		exit 2
		;;
esac
