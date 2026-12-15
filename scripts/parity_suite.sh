#!/usr/bin/env sh
# Host path vs selfhost/direct path parity.
# Host:  scripts/ouro1.sh check FILE   (ouro-collect + exec ouro1)
# Direct: _build/c/ouro1 check FILE --unit …
# After a stage loop, also compare stage0 vs last stage on the same files.
set -eu
usage() {
	printf '%s\n' "usage: sh scripts/parity_suite.sh [--smoke]"
}

case "$#:${1:-}" in
	0:) mode=full ;;
	1:--smoke) mode=smoke ;;
	1:--help|1:-h) usage; exit 0 ;;
	*) usage >&2; exit 2 ;;
esac

ulimit -s unlimited 2>/dev/null || true
ROOT=$(CDPATH='' cd "$(dirname "$0")/.." && pwd)
cd "$ROOT"

DIRECT="$ROOT/_build/c/ouro1"
if [ "$mode" = smoke ]; then
	DIRECT="${OURO1_COMPILER:-$DIRECT}"
	OUT="${PARITY_OUT:-$ROOT/_build/parity-smoke}"
	FUEL="${OURO1_CHECK_FUEL:-16000}"
else
	# shellcheck source=scripts/python.sh
	. "$ROOT/scripts/python.sh"
	OUT="${PARITY_OUT:-$ROOT/_build/parity}"
	FUEL="${OURO1_CHECK_FUEL:-999999}"
fi
export OURO_ROOT="$ROOT"

if [ ! -x "$DIRECT" ]; then
	if [ "$mode" = smoke ] && [ -n "${OURO1_COMPILER:-}" ]; then
		printf 'PARITY_FAIL compiler unavailable: %s\n' "$DIRECT" >&2
		exit 1
	fi
	sh "$ROOT/scripts/bootstrap.sh"
fi
mkdir -p "$OUT"

collect() {
	sh "$ROOT/scripts/ouro1.sh" collect "$1"
}

run_direct() {
	file=$1
	out=$2
	units=""
	n=0
	first=""
	carriage_return=$(printf '\r')
	for u in $(collect "$file"); do
		unit_prefix=""
		while [ "${u#*"$carriage_return"}" != "$u" ]; do
			unit_prefix=$unit_prefix${u%%"$carriage_return"*}
			u=${u#*"$carriage_return"}
		done
		u=$unit_prefix$u
		n=$((n + 1))
		[ -n "$first" ] || first=$u
		units="$units --unit $u"
	done
	# Same singleton rule as ouro1.sh check: seed compile_units
	# collapses OURO-LIST-001 to CErr 2. Keep --unit for
	# effect/perform/handle so rewrite_handlers runs.
	if [ "$n" -le 1 ] && { [ -z "$first" ] || [ "$first" = "$file" ]; }; then
		if ! grep -Eq '(^|[[:space:]])(effect|perform|handle)[[:space:]]' "$file"
		then
			units=""
		fi
	fi
	set +e
	# Flattened `--unit` argv built above; POSIX sh has no arrays here.
	# shellcheck disable=SC2086
	"$DIRECT" check "$file" "$FUEL" $units >"$out" 2>&1
	echo $? >"$out.st"
	set -e
}

run_host() {
	file=$1
	out=$2
	set +e
	sh "$ROOT/scripts/ouro1.sh" check "$file" "$FUEL" >"$out" 2>&1
	echo $? >"$out.st"
	set -e
}

finish_suite() {
	if [ "$fail" -ne 0 ]; then
		echo "PARITY_SUITE: FAIL rows=$rows failures=$fail" >&2
		printf '{"pass":false,"rows":%s,"fail":%s}\n' "$rows" "$fail" >"$OUT/result.json"
		exit 1
	fi
	echo "PARITY_SUITE: PASS rows=$rows out=$OUT"
	printf '{"pass":true,"rows":%s,"fail":0}\n' "$rows" >"$OUT/result.json"
	exit 0
}

rows=0
fail=0

run_smoke_direct() {
	input=$1
	log=$2
	shift 2
	if [ "${OURO_PREPARED_COLLECTOR+x}" = x ]; then
		closure=$("$OURO_PREPARED_COLLECTOR" "$input") || return 1
	else
		closure=$(collect "$input") || return 1
	fi
	unit_count=0
	last_unit=""
	carriage_return=$(printf '\r')
	while IFS= read -r unit; do
		unit=${unit%"$carriage_return"}
		[ -n "$unit" ] || continue
		set -- "$@" --unit "$unit"
		unit_count=$((unit_count + 1))
		last_unit=$unit
	done <<EOF
$closure
EOF
	if [ "$unit_count" -lt 2 ] || [ "$last_unit" != "$input" ]; then
		printf 'PARITY_FAIL %s invalid import closure\n' "$input" >&2
		return 1
	fi
	status=0
	"$DIRECT" check "$input" "$FUEL" "$@" >"$log" 2>&1 || status=$?
	printf '%s\n' "$status" >"$log.st"
}

compiler_verdict() {
	awk -v status="$2" -v expected="$3" '
		{ sub(/\r$/, ""); sub(/[[:blank:]]+$/, "") }
		$0 ~ expected { matches++; verdict = $0 }
		/^CHECK_OK/ { accepted++ }
		/^(CHECK_FAIL|ouro1: CErr|OURO-[A-Z]+-[0-9]+)/ { refused++ }
		/^ouro1: CErr code=/ { codes++ }
		END {
			if (matches != 1 || (status == 0 ? accepted != 1 || refused : accepted || codes != 1))
				exit 1
			print verdict
		}
	' "$1"
}

smoke_case() {
	fixture=$1
	expected_status=$2
	verdict_pattern=$3
	rows=$((rows + 1))
	host_log="$OUT/host_$expected_status.txt"
	direct_log="$OUT/direct_$expected_status.txt"
	if ! run_smoke_direct "$fixture" "$direct_log"; then
		printf 'PARITY_FAIL %s direct check setup failed\n' "$fixture" >&2
		fail=$((fail + 1))
		return
	fi
	run_host "$fixture" "$host_log"
	host_status=$(cat "$host_log.st")
	direct_status=$(cat "$direct_log.st")
	if [ "$host_status" != "$expected_status" ] || [ "$direct_status" != "$expected_status" ]; then
		printf 'PARITY_FAIL %s expected status=%s host=%s direct=%s\n' \
			"$fixture" "$expected_status" "$host_status" "$direct_status" >&2
		fail=$((fail + 1))
		return
	fi
	if ! host_verdict=$(compiler_verdict "$host_log" "$expected_status" "$verdict_pattern") ||
	   ! direct_verdict=$(compiler_verdict "$direct_log" "$expected_status" "$verdict_pattern") ||
	   [ "$host_verdict" != "$direct_verdict" ]; then
		printf 'PARITY_FAIL %s expected matching verdict %s in %s and %s\n' \
			"$fixture" "$verdict_pattern" "$host_log" "$direct_log" >&2
		fail=$((fail + 1))
		return
	fi
	printf 'PARITY_OK %s status=%s\n' "$fixture" "$host_status"
}

if [ "$mode" = smoke ]; then
	smoke_case "tests/native_build_collection/positive path/main.ouro" 0 '^CHECK_OK[[:space:]]*$'
	smoke_case "tests/native_build_collection/bad_import/main.ouro" 1 '^ouro1: CErr code=41 det=[0-9]+[[:space:]]*$'
	finish_suite
fi

FILES="
std/io.ouro
samples/examples/nat.ouro
std/record_demo.ouro
std/import_alias_demo.ouro
compiler/extract.ouro
compiler/desugar_record.ouro
"

cmp_pair() {
	id=$1
	a=$2
	b=$3
	rows=$((rows + 1))
	sa=$(cat "$a.st")
	sb=$(cat "$b.st")
	if [ "$sa" != "$sb" ]; then
		echo "PARITY_FAIL $id status host=$sa direct=$sb" >&2
		fail=$((fail + 1))
		return
	fi
	# FILES and the stage comparison are positive programs. Matching failures
	# must not turn a rejected compiler module into successful parity evidence.
	if [ "$sa" != "0" ]; then
		echo "PARITY_FAIL $id positive program rejected status=$sa" >&2
		fail=$((fail + 1))
		return
	fi
	if ! compiler_verdict "$a" 0 '^CHECK_OK$' >/dev/null ||
	   ! compiler_verdict "$b" 0 '^CHECK_OK$' >/dev/null; then
		echo "PARITY_FAIL $id expected one CHECK_OK and no rejection in $a and $b" >&2
		fail=$((fail + 1))
		return
	fi
	echo "PARITY_OK $id status=$sa"
}

for f in $FILES; do
	[ -f "$f" ] || { echo "PARITY_FAIL missing $f" >&2; exit 1; }
	id=$(echo "$f" | tr '/.' '__')
	run_host "$f" "$OUT/host_$id.txt"
	run_direct "$f" "$OUT/direct_$id.txt"
	cmp_pair "$f" "$OUT/host_$id.txt" "$OUT/direct_$id.txt"
done

"$PYTHON" scripts/anvil.py replay --layer surface --seed 1 \
	--case surface-1-compiler_parity --out "$OUT/smith"

STAGE_BIN=""
# Only compare a stage binary that is a recorded FE+BE fixpoint.
# A linked stage1 whose regenerated FE does not parse is not parity evidence.
if [ -f "$ROOT/_build/stage_loop/result.json" ]; then
	if "$PYTHON" - <<'PY'
import json, sys
p = json.load(open("_build/stage_loop/result.json"))
sys.exit(0 if p.get("pass") and p.get("frontend_eq") and p.get("backend_eq") else 1)
PY
	then
		if [ -x "$ROOT/_build/stage_loop/ouro1_stage2" ]; then
			STAGE_BIN="$ROOT/_build/stage_loop/ouro1_stage2"
		elif [ -x "$ROOT/_build/stage_loop/ouro1_stage1" ]; then
			STAGE_BIN="$ROOT/_build/stage_loop/ouro1_stage1"
		fi
	fi
fi
if [ -n "$STAGE_BIN" ]; then
	f=samples/examples/nat.ouro
	id=stage_vs_seed_nat
	units=""
	for u in $(collect "$f"); do
		units="$units --unit $u"
	done
	set +e
	# shellcheck disable=SC2086
	"$DIRECT" check "$f" "$FUEL" $units >"$OUT/seed_$id.txt" 2>&1
	echo $? >"$OUT/seed_$id.txt.st"
	# shellcheck disable=SC2086
	"$STAGE_BIN" check "$f" "$FUEL" $units >"$OUT/stage_$id.txt" 2>&1
	echo $? >"$OUT/stage_$id.txt.st"
	set -e
	cmp_pair "stage-vs-seed:$f" "$OUT/seed_$id.txt" "$OUT/stage_$id.txt"
fi

finish_suite
