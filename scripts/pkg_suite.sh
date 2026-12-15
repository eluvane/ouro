#!/usr/bin/env sh
# Package-manager evidence uses a scratch project so registry, vendoring, lock, drift, and verify paths are exercised.

set -eu
ROOT=$(CDPATH='' cd "$(dirname "$0")/.." && pwd)
cd "$ROOT"
# shellcheck source=scripts/python.sh
. "$ROOT/scripts/python.sh"

# Native acceptance uses an explicitly provisioned directory, never a C fallback.
NATIVE_TOOLS=""
if [ "${1:-}" = --native-tools ]; then
	if [ "$#" -lt 2 ] || [ -z "$2" ]; then
		echo "usage: sh scripts/pkg_suite.sh --native-tools DIR [suite options]" >&2
		exit 2
	fi
	NATIVE_TOOLS=$2
	case "$NATIVE_TOOLS" in
	/* | [A-Za-z]:*) ;;
	*) NATIVE_TOOLS="$ROOT/$NATIVE_TOOLS" ;;
	esac
	NATIVE_TOOLS=$(CDPATH='' cd "$NATIVE_TOOLS" && pwd -P) || {
		echo "PKG_SUITE: FAIL native candidate directory" >&2
		exit 1
	}
	shift 2
fi

OUT="${PKG_SUITE_OUT:-$ROOT/_build/pkg_suite}"
case "$OUT" in
/*|[A-Za-z]:*) ;;
*) OUT="$ROOT/$OUT" ;;
esac
if [ -n "$NATIVE_TOOLS" ]; then
	if [ -e "$OUT" ] || [ -L "$OUT" ]; then
		echo "PKG_SUITE: FAIL native acceptance requires a fresh PKG_SUITE_OUT" >&2
		exit 1
	fi
else
	rm -rf "$OUT"
fi
mkdir -p "$OUT"

if [ -n "$NATIVE_TOOLS" ]; then
	"$PYTHON" "$ROOT/scripts/native_suite_tools.py" --directory "$NATIVE_TOOLS" --suite pkg \
		--receipt "$OUT/native-candidates.json"
	PKG="$NATIVE_TOOLS/ouro-pkg.exe"
else
	CC_BIN="${CC:-cc}"
	command -v "$CC_BIN" >/dev/null 2>&1 || CC_BIN=gcc
	if ! command -v "$CC_BIN" >/dev/null 2>&1; then
		echo "PKG_SUITE: SKIP no system C compiler" >&2
		exit 0
	fi

	PKG="$OUT/ouro-pkg"
	sh "$ROOT/scripts/build_tool.sh" tools/pkg/main.ouro "$PKG" >"$OUT/build.log" 2>&1 || {
		echo "PKG_SUITE: FAIL build" >&2
		tail -n 20 "$OUT/build.log" >&2
		exit 1
	}
	export OURO_PKG_CHECK="$ROOT/scripts/ouro1.sh"
	export OURO_HOSTED_COMPILER_WRAPPER="$OURO_PKG_CHECK"
fi

rows=0
fail=0

ok() {
	rows=$((rows + 1))
	echo "PKG_OK $1"
}

bad() {
	rows=$((rows + 1))
	fail=$((fail + 1))
	echo "PKG_FAIL $1 $2" >&2
}

# Exit code of a command that is expected to fail; `set -e` would abort.
status() {
	set +e
	"$@" >"$OUT/last.out" 2>"$OUT/last.err"
	st=$?
	set -e
	return $st
}

v2_lock_count() {
	grep -Eq '"lockVersion"[[:space:]]*:[[:space:]]*2[[:space:]]*[,}]' Ouro.lock &&
		[ "$(grep -Eo '"digest"[[:space:]]*:[[:space:]]*"sha256:[0-9a-f]{64}"' Ouro.lock | wc -l)" -eq "$1" ]
}

verify_invalid_lock() {
	if status "$PKG" verify; then
		bad "$1" "expected nonzero"
	elif grep -q 'verify: invalid' "$OUT/last.err"; then
		ok "$1"
	else
		bad "$1" "no report"
		cat "$OUT/last.err" >&2
	fi
}

pkg_check_source() {
	if [ -n "$NATIVE_TOOLS" ]; then
		"$NATIVE_TOOLS/coil.exe" check "$1"
	else
		sh "$ROOT/scripts/ouro1.sh" check "$1"
	fi
}

PROJ="$OUT/proj"
mkdir -p "$PROJ"
cd "$PROJ"

"$PKG" init --name demo --registry "$ROOT/samples/pkg/registry" >"$OUT/init.log" 2>&1
if grep -q 'name = "demo"' Ouro.seal; then
	ok init
else
	bad init manifest
	cat Ouro.seal >&2
fi
if status "$PKG" init; then
	bad init-twice "expected nonzero"
else
	ok init-twice
fi

# --help is a successful usage page, not an unknown-command failure.
if status "$PKG" --help; then
	if grep -q 'usage: ouro-pkg' "$OUT/last.out"; then
		ok help
	else
		bad help "no usage"
		cat "$OUT/last.out" >&2
	fi
else
	bad help "expected zero"
	cat "$OUT/last.err" >&2
fi

mkdir -p "$OUT/shared-seal"
cd "$OUT/shared-seal"
if status "$PKG" list || ! grep -Fxq 'no Ouro.seal' "$OUT/last.err"; then
	bad seal-missing "expected missing manifest"
else
	ok seal-missing
fi
cp "$ROOT/tests/pkg_config.seal" Ouro.seal
if status "$PKG" list && grep -Fq 'c_out' "$OUT/last.out"; then
	ok seal-bare-size
else
	bad seal-bare-size "valid seal rejected"
	cat "$OUT/last.err" >&2
fi
sed 's/2048mb/1.5mb/' "$ROOT/tests/pkg_config.seal" >Ouro.seal
size_line=$(awk '/2048mb/{print NR}' "$ROOT/tests/pkg_config.seal")
if status "$PKG" list || ! grep -Fxq "invalid Ouro.seal:$size_line" "$OUT/last.err"; then
	bad seal-invalid-size "expected manifest and physical line"
else
	ok seal-invalid-size
fi
cd "$PROJ"

"$PKG" add greet --range '^0.1.0' >"$OUT/add.log" 2>&1
"$PKG" add greet --range='>=0.1.0' >>"$OUT/add.log" 2>&1
if [ "$(grep -c 'greet' Ouro.seal)" = 1 ] &&
	grep -q '">=0.1.0"' Ouro.seal &&
	grep -q 'updated greet >=0.1.0' "$OUT/add.log"; then
	ok add
else
	bad add manifest
	cat Ouro.seal >&2
	cat "$OUT/add.log" >&2
fi

# A dangling --range must not default to "*" and persist a new dependency.
if status "$PKG" add hello --range; then
	bad add-incomplete-range "expected nonzero"
else
	if ! grep -q 'hello' Ouro.seal &&
		grep -q 'missing option value' "$OUT/last.err"; then
		ok add-incomplete-range
	else
		bad add-incomplete-range "persisted or diagnostic missing"
		cat "$OUT/last.err" >&2
		cat Ouro.seal >&2
	fi
fi

# Unreadable ranges stay out of the manifest.
if status "$PKG" add greet --range latest; then
	bad add-invalid-range "expected nonzero"
else
	if ! grep -q latest Ouro.seal &&
		grep -q 'invalid version range' "$OUT/last.err"; then
		ok add-invalid-range
	else
		bad add-invalid-range "persisted or diagnostic missing"
		cat "$OUT/last.err" >&2
		cat Ouro.seal >&2
	fi
fi

ADD_OPTIONS="$OUT/add-options"
mkdir -p "$ADD_OPTIONS"
cd "$ADD_OPTIONS"

reject_add_option() {
	add_case=$1
	add_error=$2
	shift 2
	cp "$PROJ/Ouro.seal" Ouro.seal
	if status "$PKG" add hello "$@"; then
		bad "$add_case" "expected nonzero"
	elif cmp -s "$PROJ/Ouro.seal" Ouro.seal &&
		grep -Fxq "$add_error" "$OUT/last.err" &&
		[ ! -s "$OUT/last.out" ]; then
		ok "$add_case"
	else
		bad "$add_case" "manifest changed or unexpected output"
		cat "$OUT/last.err" >&2
	fi
}

reject_add_option add-unknown-option 'add: unknown option: --rang' --rang '^0.1.0'
reject_add_option add-unsupported-flag 'add: unsupported flag: r' -r '^0.1.0'
reject_add_option add-duplicate-range 'add: duplicate option: --range' --range '*' --range='^1.0.0'
reject_add_option add-empty-range 'add: missing option value: --range' --range ''
reject_add_option add-surplus-positional 'add: unexpected argument: extra' -- extra

reject_pkg_arguments() {
	case_name=$1
	shift
	if status "$PKG" "$@"; then
		bad "$case_name" "expected argument error"
	elif [ "$?" -eq 2 ] && [ -s "$OUT/last.err" ] && [ ! -s "$OUT/last.out" ] &&
		[ ! -e Ouro.lock ] && [ ! -e _ouro_pkgs ] && cmp -s "$PROJ/Ouro.seal" Ouro.seal; then
		ok "$case_name"
	else
		bad "$case_name" "argument handling changed package state or returned unexpected status"
		cat "$OUT/last.err" >&2
	fi
}
reject_pkg_arguments install-valued-sha256 install --sha256=true
reject_pkg_arguments verify-valued-sha256 verify --sha256=false
reject_pkg_arguments verify-unknown verify --typo=true
reject_pkg_arguments lock-duplicate-sha256 lock --sha256 --sha256
reject_pkg_arguments list-surplus-positional list ignored

cp "$PROJ/Ouro.seal" Ouro.seal
if status "$PKG" add -- hello && grep -Fq 'hello = "*"' Ouro.seal; then
	ok add-default-range
else
	bad add-default-range "expected wildcard range"
	cat "$OUT/last.err" >&2
fi
cd "$PROJ"

# install vendors greet plus its transitive dependency hello, and locks both.
"$PKG" install >"$OUT/install.log" 2>&1
if [ -f _ouro_pkgs/greet/src/lib.ouro ] &&
	[ -f _ouro_pkgs/hello/src/lib.ouro ] &&
	grep -q '"name":"hello"' Ouro.lock &&
	grep -q '"digest":"files=' Ouro.lock && ! grep -q '"lockVersion"' Ouro.lock; then
	ok install
else
	bad install tree
	cat "$OUT/install.log" >&2
fi

"$PKG" list >"$OUT/list.log" 2>&1
if grep -q 'greet 0.1.0' "$OUT/list.log" && grep -q 'files=' "$OUT/list.log"; then
	ok list
else
	bad list output
	cat "$OUT/list.log" >&2
fi

# verify: digests match and every installed module typechecks.
if status "$PKG" verify; then
	ok verify
else
	bad verify "expected zero"
	cat "$OUT/last.err" >&2
fi

# lock is the explicit resolve-and-vendor step; it refreshes Ouro.lock.
"$PKG" lock >"$OUT/lock.log" 2>&1
if [ -f Ouro.lock ] &&
	[ -f _ouro_pkgs/greet/src/lib.ouro ] &&
	[ -f _ouro_pkgs/hello/src/lib.ouro ]; then
	ok lock
else
	bad lock tree
	cat "$OUT/lock.log" >&2
fi

# remove drops the dep from the manifest only; restore it for later rows.
"$PKG" remove greet >"$OUT/remove.log" 2>&1
if grep -q 'greet' Ouro.seal; then
	bad remove manifest
	cat Ouro.seal >&2
else
	ok remove
fi

for format in rolling sha256; do
	retired="$OUT/proj-retired-$format"
	fresh="$OUT/proj-retired-fresh-$format"
	mkdir -p "$retired" "$fresh"
	cp "$PROJ/Ouro.seal" "$retired/Ouro.seal"
	cp "$PROJ/Ouro.seal" "$fresh/Ouro.seal"
	cd "$retired"
	"$PKG" add greet --range '^0.1.0' >"$OUT/retired-$format.log" 2>&1
	if [ "$format" = sha256 ]; then
		"$PKG" install --sha256 >>"$OUT/retired-$format.log" 2>&1
		(cd "$fresh" && "$PKG" install --sha256) >>"$OUT/retired-$format.log" 2>&1
		printf 'import "_ouro_pkgs/greet/src/lib.ouro"; def answer : Greeting := greet_msg;\n' >consumer.ouro
		cp consumer.ouro "$fresh/consumer.ouro"
		if status pkg_check_source "$retired/consumer.ouro" && grep -q CHECK_OK "$OUT/last.out"; then
			ok retired-import-before
		else
			bad retired-import-before "expected the installed dependency to typecheck"
		fi
	else
		"$PKG" install >>"$OUT/retired-$format.log" 2>&1
		(cd "$fresh" && "$PKG" install) >>"$OUT/retired-$format.log" 2>&1
	fi
	"$PKG" remove greet >>"$OUT/retired-$format.log" 2>&1
	cp Ouro.lock "$OUT/retired-$format.lock"
	cp _ouro_pkgs/hello/src/lib.ouro "$OUT/retired-$format-lib.ouro"
	printf '\n-- local edit\n' >>_ouro_pkgs/hello/src/lib.ouro
	if status "$PKG" install; then
		bad "retire-dirty-$format" "expected nonzero"
	elif grep -Fq 'modified retired package: _ouro_pkgs/hello' "$OUT/last.err" &&
		cmp -s Ouro.lock "$OUT/retired-$format.lock" && [ -f _ouro_pkgs/greet/src/lib.ouro ] &&
		grep -Fq 'local edit' _ouro_pkgs/hello/src/lib.ouro && [ ! -e .ouro-pkg-update ]; then
		ok "retire-dirty-$format"
	else
		bad "retire-dirty-$format" "wrong error or rollback changed files"
	fi
	cp "$OUT/retired-$format-lib.ouro" _ouro_pkgs/hello/src/lib.ouro
	if status "$PKG" install && grep -Eq '^retiring greet[[:space:]]*$' "$OUT/last.out" &&
		grep -Eq '^retiring hello[[:space:]]*$' "$OUT/last.out" && cmp -s Ouro.lock "$fresh/Ouro.lock" &&
		[ ! -e _ouro_pkgs/greet ] && [ ! -e _ouro_pkgs/hello ] && status "$PKG" verify &&
		(cd "$fresh" && status "$PKG" verify); then
		ok "retire-direct-and-transitive-$format"
	else
		bad "retire-direct-and-transitive-$format" "expected clean and repeat installs to agree"
	fi
	if [ "$format" = sha256 ]; then
		if ! status pkg_check_source "$retired/consumer.ouro" &&
			grep -Fq 'greet/src/lib.ouro' "$OUT/last.out" "$OUT/last.err" &&
			! status pkg_check_source "$fresh/consumer.ouro" &&
			grep -Fq 'greet/src/lib.ouro' "$OUT/last.out" "$OUT/last.err"; then
			ok retired-import-after
		else
			bad retired-import-after "expected the compiler to report the removed import in both projects"
		fi
	fi
	mkdir -p _ouro_pkgs/orphan
	printf 'keep\n' >_ouro_pkgs/orphan/body.txt
	if status "$PKG" verify || ! grep -Fq 'unlisted vendor entry: _ouro_pkgs/orphan' "$OUT/last.err" ||
		status "$PKG" install || ! grep -Fq 'unlisted vendor entry: _ouro_pkgs/orphan' "$OUT/last.err"; then
		bad "retire-unlisted-$format" "expected install and verify to name the unlisted entry"
	elif cmp -s Ouro.lock "$fresh/Ouro.lock" && grep -Fxq keep _ouro_pkgs/orphan/body.txt; then
		ok "retire-unlisted-$format"
	else
		bad "retire-unlisted-$format" "lock or unlisted files changed"
	fi
done
cd "$PROJ"
"$PKG" add greet --range '^0.1.0' >>"$OUT/add.log" 2>&1

"$PKG" update >"$OUT/update.log" 2>&1
if status "$PKG" verify; then
	ok update
else
	bad update "expected zero"
	cat "$OUT/last.err" >&2
	cat "$OUT/update.log" >&2
fi

if status "$PKG" remove; then
	bad remove-no-name "expected nonzero"
else
	ok remove-no-name
fi

# remove of a name that is not a current dependency must not rewrite the seal.
if status "$PKG" remove not-installed; then
	bad remove-unknown "expected nonzero"
else
	if grep -q 'greet' Ouro.seal &&
		grep -q 'not a dependency' "$OUT/last.err"; then
		ok remove-unknown
	else
		bad remove-unknown "seal changed or diagnostic missing"
		cat "$OUT/last.err" >&2
		cat Ouro.seal >&2
	fi
fi

# A local edit under _ouro_pkgs/ is drift, and verify has to say so.
printf '\ndef tampered : String := "x";\n' >>_ouro_pkgs/hello/src/lib.ouro
if status "$PKG" verify; then
	bad verify-tampered "expected nonzero"
else
	if grep -q 'digest mismatch for hello' "$OUT/last.err"; then
		ok verify-tampered
	else
		bad verify-tampered "no digest report"
		cat "$OUT/last.err" >&2
	fi
fi

# install is idempotent and repairs the tampered tree.
"$PKG" install >>"$OUT/install.log" 2>&1
if status "$PKG" verify; then
	ok reinstall
else
	bad reinstall "expected zero"
	cat "$OUT/last.err" >&2
fi

# A dependency the registry does not have is a resolution error, not a crash.
"$PKG" add nosuch --range '^1.0.0' >>"$OUT/add.log" 2>&1
if status "$PKG" install; then
	bad missing-dep "expected nonzero"
else
	if grep -q 'missing package nosuch' "$OUT/last.err"; then
		ok missing-dep
	else
		bad missing-dep "no report"
		cat "$OUT/last.err" >&2
	fi
fi

# A range no version in the registry satisfies is reported with both versions.
"$PKG" add greet --range '^9.0.0' >>"$OUT/add.log" 2>&1
if status "$PKG" install; then
	bad bad-range "expected nonzero"
else
	if grep -q 'version mismatch for greet' "$OUT/last.err"; then
		ok bad-range
	else
		bad bad-range "no report"
		cat "$OUT/last.err" >&2
	fi
fi

SHA_REG="$OUT/sha-registry"
SHA_PROJ="$OUT/proj-sha"
mkdir -p "$SHA_REG/asset" "$SHA_PROJ"
printf 'seal 1\n\nproject {\n  name = "asset"\n  version = "0.1.0"\n}\n\ndeps {\n}\n' \
	>"$SHA_REG/asset/Ouro.seal"
cd "$SHA_PROJ"
"$PKG" init --name sha-app --registry "$SHA_REG" >"$OUT/sha-tree.log" 2>&1
"$PKG" add asset --range '^0.1.0' >>"$OUT/sha-tree.log" 2>&1
mkdir -p _ouro_pkgs/asset
cp "$SHA_REG/asset/Ouro.seal" _ouro_pkgs/asset/Ouro.seal
# The rolling digest includes the vendored path rather than the relative package path.
printf '{"packages":[{"name":"asset","version":"0.1.0","source":"../sha-registry/asset","digest":"files=1,bytes=67,mix=3746045"}]}\n' \
	>"$OUT/rolling.lock"
cp "$OUT/rolling.lock" Ouro.lock
lock_check_status=0
{
	status "$PKG" verify && cmp -s Ouro.lock "$OUT/rolling.lock" &&
		status "$PKG" list && cmp -s Ouro.lock "$OUT/rolling.lock"
} || lock_check_status=$?
if [ "$lock_check_status" -eq 0 ]; then
	ok legacy-lock-read
else
	bad legacy-lock-read "legacy read failed or changed lock"
	cat "$OUT/last.err" >&2
fi
if status "$PKG" verify --sha256; then
	bad verify-requires-sha256 "expected legacy lock rejection"
elif grep -Fq 'verify: expected Ouro.lock version 2' "$OUT/last.err" &&
	cmp -s Ouro.lock "$OUT/rolling.lock"; then
	ok verify-requires-sha256
else
	bad verify-requires-sha256 "wrong rejection or lock changed"
	cat "$OUT/last.err" >&2
fi

"$PKG" lock --sha256 >>"$OUT/sha-tree.log" 2>&1
lock_check_status=0
{
	v2_lock_count 1 &&
		grep -Fq '"digest":"sha256:3ebfeb080939d3bc21318859823acab5398ecf55d115d00fcae317fb3bd1b2d1"' Ouro.lock &&
		status "$PKG" verify --sha256
} || lock_check_status=$?
if [ "$lock_check_status" -eq 0 ]; then
	ok legacy-lock-migrated
else
	bad legacy-lock-migrated "expected v2 digest and successful verify"
	cat Ouro.lock "$OUT/last.err" >&2
fi

mkdir -p "$SHA_REG/asset/a"
printf 'note\n' >"$SHA_REG/asset/a-note.txt"
printf '\000\377\001' >"$SHA_REG/asset/a/payload.bin"
# Byte order places a-note.txt before a/payload.bin.
sha_asset='sha256:a21bdf2b83252d7be1177d001bba0b19f36224e2b09c29ffbc28fbcc958414a5'
"$PKG" update >>"$OUT/sha-tree.log" 2>&1
if v2_lock_count 1 && grep -Fq "\"digest\":\"$sha_asset\"" Ouro.lock &&
	cmp -s "$SHA_REG/asset/a/payload.bin" _ouro_pkgs/asset/a/payload.bin && status "$PKG" verify; then
	ok sha-lock-binary
else
	bad sha-lock-binary "expected exact bytes, v2 digest and successful verify"
	cat Ouro.lock "$OUT/last.err" >&2
fi
cp Ouro.lock "$OUT/sha-tree.lock"

printf '\000\376\001' >_ouro_pkgs/asset/a/payload.bin
if status "$PKG" verify; then
	bad verify-binary-tampered "expected nonzero"
elif grep -q 'digest mismatch for asset' "$OUT/last.err"; then
	ok verify-binary-tampered
else
	bad verify-binary-tampered "no digest report"
	cat "$OUT/last.err" >&2
fi
cp "$SHA_REG/asset/a/payload.bin" _ouro_pkgs/asset/a/payload.bin
if status "$PKG" verify && cmp -s "$OUT/sha-tree.lock" Ouro.lock; then
	ok verify-binary-restored
else
	bad verify-binary-restored "verify failed or changed lock"
	cat "$OUT/last.err" >&2
fi

if status "$PKG" install && cmp -s "$OUT/sha-tree.lock" Ouro.lock &&
	status "$PKG" lock && cmp -s "$OUT/sha-tree.lock" Ouro.lock; then
	ok sha-lock-retained
else
	bad sha-lock-retained "install or lock failed or changed the v2 lock"
	cat Ouro.lock "$OUT/last.err" >&2
fi

printf '{"lockVersion":99,"packages":[{"name":"asset","version":"0.1.0","source":"../sha-registry/asset","digest":"%s"}]}\n' \
	"$sha_asset" >Ouro.lock
verify_invalid_lock verify-unknown-lock-version
printf '{"lockVersion":2,"packages":[{"name":"asset","version":"0.1.0","source":"../sha-registry/asset"}]}\n' >Ouro.lock
verify_invalid_lock verify-lock-missing-sha
printf '{"packages":[{"name":"asset","version":"0.1.0","source":"../sha-registry/asset","digest":"%s"}]}\n' \
	"$sha_asset" >Ouro.lock
verify_invalid_lock verify-unversioned-sha
cp "$OUT/sha-tree.lock" Ouro.lock

SHA_MIRROR_REG="$OUT/sha-mirror-registry"
SHA_MIRROR_PROJ="$OUT/proj-sha-mirror"
mkdir -p "$SHA_MIRROR_REG" "$SHA_MIRROR_PROJ"
cp -R "$SHA_REG/asset" "$SHA_MIRROR_REG/asset"
cd "$SHA_MIRROR_PROJ"
"$PKG" init --name sha-app --registry "$SHA_MIRROR_REG" >"$OUT/sha-mirror.log" 2>&1
"$PKG" add asset --range '^0.1.0' >>"$OUT/sha-mirror.log" 2>&1
"$PKG" install --sha256 >>"$OUT/sha-mirror.log" 2>&1
if cmp -s Ouro.lock "$OUT/sha-tree.lock" &&
	grep -Eq '"source"[[:space:]]*:[[:space:]]*"asset"' Ouro.lock; then
	ok sha-lock-portable
else
	bad sha-lock-portable "expected identical v2 locks with a registry-relative source"
	diff -u "$OUT/sha-tree.lock" Ouro.lock >&2 || :
fi

STAGED_REG="$OUT/staged-registry"
STAGED_PROJ="$OUT/proj-staged"
mkdir -p "$STAGED_REG/first" "$STAGED_REG/second" "$STAGED_PROJ"
printf 'seal 1\n\nproject {\n  name = "first"\n  version = "1.0.0"\n}\n\ndeps {\n  second = "^1.0.0"\n}\n' \
	>"$STAGED_REG/first/Ouro.seal"
printf 'seal 1\n\nproject {\n  name = "second"\n  version = "1.0.0"\n}\n\ndeps {\n}\n' \
	>"$STAGED_REG/second/Ouro.seal"
printf 'original first\n' >"$STAGED_REG/first/body.txt"
printf 'original second\n' >"$STAGED_REG/second/body.txt"
cd "$STAGED_PROJ"
"$PKG" init --name staged-app --registry "$STAGED_REG" >"$OUT/staged.log" 2>&1
"$PKG" add first --range '^1.0.0' >>"$OUT/staged.log" 2>&1
"$PKG" install --sha256 >>"$OUT/staged.log" 2>&1
cp -R _ouro_pkgs "$OUT/staged-before-vendor"
cp Ouro.lock "$OUT/staged-before.lock"
printf 'changed first\n' >"$STAGED_REG/first/body.txt"
printf 'seal 1\n\nproject {\n  name = "second"\n  version = "2.0.0"\n}\n\ndeps {\n}\n' \
	>"$STAGED_REG/second/Ouro.seal"
if status "$PKG" update; then
	bad update-transitive-failure "expected nonzero"
elif grep -Fq 'version mismatch for second' "$OUT/last.err" &&
	cmp -s Ouro.lock "$OUT/staged-before.lock" &&
	diff -r "$OUT/staged-before-vendor" _ouro_pkgs; then
	ok update-transitive-failure
else
	bad update-transitive-failure "wrong rejection or published files changed"
	cat "$OUT/last.err" >&2
fi

case "$(uname -s)" in
	MINGW*|MSYS*|CYGWIN*)
		printf 'seal 1\n\nproject {\n  name = "second"\n  version = "1.0.0"\n}\n\ndeps {\n}\n' \
			>"$STAGED_REG/second/Ouro.seal"
		printf 'changed second\n' >"$STAGED_REG/second/body.txt"
		# Windows file opens from Python do not share deletion.
		update_with_open_lock() {
			status "$PYTHON" - "$PKG" <<'PY'
import subprocess
import sys

with open("Ouro.lock", "rb"):
    sys.exit(subprocess.run([sys.argv[1], "update"], timeout=30).returncode)
PY
		}
		if update_with_open_lock; then
			bad update-lock-rename-rollback "expected nonzero"
		elif grep -Eq '^filesystem rename status=[0-9]+ failed: Ouro.lock' "$OUT/last.err" &&
			cmp -s Ouro.lock "$OUT/staged-before.lock" &&
			diff -r "$OUT/staged-before-vendor" _ouro_pkgs &&
			[ ! -e .ouro-pkg-update ]; then
			ok update-lock-rename-rollback
		else
			bad update-lock-rename-rollback "wrong rejection or publication was not restored"
			cat "$OUT/last.err" >&2
		fi
		"$PKG" remove first >>"$OUT/staged.log" 2>&1
		if update_with_open_lock; then
			bad retire-lock-rename-rollback "expected nonzero"
		elif grep -Eq '^filesystem rename status=[0-9]+ failed: Ouro.lock' "$OUT/last.err" &&
			cmp -s Ouro.lock "$OUT/staged-before.lock" &&
			diff -r "$OUT/staged-before-vendor" _ouro_pkgs && [ ! -e .ouro-pkg-update ]; then
			ok retire-lock-rename-rollback
		else
			bad retire-lock-rename-rollback "lock or retired directories were not restored"
		fi
		;;
esac

OVERLAP_REG="$OUT/overlap"
OVERLAP_PROJ="$OVERLAP_REG/loop"
mkdir -p "$OVERLAP_PROJ"
cd "$OVERLAP_PROJ"
"$PKG" init --name loop --registry "$OVERLAP_REG" >"$OUT/overlap.log" 2>&1
"$PKG" add loop --range '*' >>"$OUT/overlap.log" 2>&1
if status "$PKG" install --sha256; then
	bad install-stage-overlap "expected nonzero"
elif grep -Fq 'package source overlaps install stage' "$OUT/last.err" &&
	[ ! -e Ouro.lock ] && [ ! -e _ouro_pkgs ]; then
	ok install-stage-overlap
else
	bad install-stage-overlap "wrong rejection or package files published"
	cat "$OUT/last.err" >&2
fi

# A registry update can leave files with no source counterpart.
EXTRA_REG="$OUT/extra-registry"
EXTRA_PROJ="$OUT/proj-extra"
mkdir -p "$EXTRA_REG/hello/a" "$EXTRA_PROJ"
printf 'seal 1\n\nproject {\n  name = "hello"\n  version = "0.1.0"\n}\n\ndeps {\n}\n' \
	>"$EXTRA_REG/hello/Ouro.seal"
printf 'nested note\n' >"$EXTRA_REG/hello/a/notes.txt"
printf 'sibling note\n' >"$EXTRA_REG/hello/a-notes.txt"
printf 'old body\n' >"$EXTRA_REG/hello/body.txt"
cd "$EXTRA_PROJ"
"$PKG" init --name extra-app --registry "$EXTRA_REG" >"$OUT/extra.log" 2>&1
"$PKG" add hello --range '^0.1.0' >>"$OUT/extra.log" 2>&1
"$PKG" install >>"$OUT/extra.log" 2>&1
cp Ouro.lock "$OUT/extra-before.lock"
cp _ouro_pkgs/hello/body.txt "$OUT/extra-before-body.txt"
mv "$EXTRA_REG/hello/a/notes.txt" "$OUT/extra-nested-note.txt"
mv "$EXTRA_REG/hello/a-notes.txt" "$OUT/extra-sibling-note.txt"
printf 'new body\n' >"$EXTRA_REG/hello/body.txt"
if status "$PKG" update; then
	bad update-extra-vendor-file "expected nonzero"
elif grep -Fq 'extra vendored file: _ouro_pkgs/hello/a-notes.txt. Move it to a backup outside _ouro_pkgs and retry.' "$OUT/last.err" &&
	! grep -Fq '_ouro_pkgs/hello/a/notes.txt' "$OUT/last.err" &&
	cmp -s Ouro.lock "$OUT/extra-before.lock" &&
	cmp -s _ouro_pkgs/hello/body.txt "$OUT/extra-before-body.txt" &&
	cmp -s _ouro_pkgs/hello/a/notes.txt "$OUT/extra-nested-note.txt" &&
	cmp -s _ouro_pkgs/hello/a-notes.txt "$OUT/extra-sibling-note.txt"; then
	ok update-extra-vendor-file
else
	bad update-extra-vendor-file "wrong diagnostic or vendored files changed"
	cat "$OUT/last.err" >&2
fi

# Package names are path segments, not paths. Reject traversal at both project
# initialization and dependency mutation before a manifest or vendor path can
# be created.
BADNAME_PROJ="$OUT/proj-bad-name"
mkdir -p "$BADNAME_PROJ"
cd "$BADNAME_PROJ"
if status "$PKG" init --name '../escape' --registry "$ROOT/samples/pkg/registry"; then
	bad init-traversal-name "expected nonzero"
else
	if [ ! -e Ouro.seal ] && grep -q 'invalid package name' "$OUT/last.err"; then
		ok init-traversal-name
	else
		bad init-traversal-name "manifest created or diagnostic missing"
		cat "$OUT/last.err" >&2
	fi
fi
"$PKG" init --name safe-name --registry "$ROOT/samples/pkg/registry" \
	>"$OUT/bad-name-init.log" 2>&1
if status "$PKG" add '../escape' --range '*'; then
	bad add-traversal-name "expected nonzero"
else
	if ! grep -q '\.\./escape' Ouro.seal; then
		ok add-traversal-name
	else
		bad add-traversal-name "unsafe dependency persisted"
	fi
fi

# The requested registry directory and the package manifest must agree on the
# name; otherwise a safe directory can smuggle a different vendor target.
MISMATCH_REG="$OUT/mismatch-registry"
mkdir -p "$MISMATCH_REG/alias/src"
printf 'seal 1\n\nproject {\n  name = "other"\n  version = "0.1.0"\n}\n\ndeps {\n}\n' \
	>"$MISMATCH_REG/alias/Ouro.seal"
printf -- '-- @entry mismatch\n\ndef mismatch : Nat := Z;\n' \
	>"$MISMATCH_REG/alias/src/lib.ouro"
MISMATCH_PROJ="$OUT/proj-mismatch"
mkdir -p "$MISMATCH_PROJ"
cd "$MISMATCH_PROJ"
"$PKG" init --name mismatch-app --registry "$MISMATCH_REG" \
	>"$OUT/mismatch.log" 2>&1
"$PKG" add alias --range '^0.1.0' >>"$OUT/mismatch.log" 2>&1
if status "$PKG" install; then
	bad manifest-name-mismatch "expected nonzero"
else
	if grep -q 'manifest name mismatch' "$OUT/last.err"; then
		ok manifest-name-mismatch
	else
		bad manifest-name-mismatch "diagnostic missing"
		cat "$OUT/last.err" >&2
	fi
fi

# Registry package directories must be real directories under the registry,
# never symlinks or Windows reparse-point junctions to host files.
OUTSIDE_REG="$OUT/outside-registry"
OUTSIDE_PKG="$OUTSIDE_REG/linked"
LINK_REG="$OUT/link-registry"
mkdir -p "$OUTSIDE_PKG/src" "$LINK_REG"
printf 'seal 1\n\nproject {\n  name = "linked"\n  version = "0.1.0"\n}\n\ndeps {\n}\n' \
	>"$OUTSIDE_PKG/Ouro.seal"
printf -- '-- @entry linked\n\ndef linked : Nat := Z;\n' \
	>"$OUTSIDE_PKG/src/lib.ouro"
create_pkg_dir_link() {
	case "$(uname -s)" in
		MINGW*|MSYS*|CYGWIN*)
			MSYS2_ARG_CONV_EXCL='*' cmd.exe /c mklink /J \
				"$(cygpath -w "$1")" "$(cygpath -w "$2")"
			;;
		*) ln -s "$2" "$1" ;;
	esac
}
if ! create_pkg_dir_link "$LINK_REG/linked" "$OUTSIDE_PKG" >"$OUT/link-create.log" 2>&1; then
	bad registry-link-setup "could not create symlink/reparse fixture"
	cat "$OUT/link-create.log" >&2
else
	LINK_PROJ="$OUT/proj-link"
	mkdir -p "$LINK_PROJ"
	cd "$LINK_PROJ"
	"$PKG" init --name link-app --registry "$LINK_REG" >"$OUT/link.log" 2>&1
	"$PKG" add linked --range '^0.1.0' >>"$OUT/link.log" 2>&1
	if status "$PKG" install; then
		bad registry-link-rejected "expected nonzero"
	else
		if grep -Eq 'unsafe link/reparse|escapes registry' "$OUT/last.err"; then
			ok registry-link-rejected
		else
			bad registry-link-rejected "diagnostic missing"
			cat "$OUT/last.err" >&2
		fi
	fi
fi

VENDOR_LINK_PROJ="$OUT/proj-vendor-link"
mkdir -p "$VENDOR_LINK_PROJ/_ouro_pkgs"
if ! create_pkg_dir_link "$VENDOR_LINK_PROJ/_ouro_pkgs/linked" "$OUTSIDE_PKG" \
	>"$OUT/vendor-link-create.log" 2>&1; then
	bad vendor-link-setup "could not create symlink/reparse fixture"
	cat "$OUT/vendor-link-create.log" >&2
else
	cd "$VENDOR_LINK_PROJ"
	"$PKG" init --name vendor-link-app --registry "$OUTSIDE_REG" >"$OUT/vendor-link.log" 2>&1
	"$PKG" add linked --range '^0.1.0' >>"$OUT/vendor-link.log" 2>&1
	if status "$PKG" install --sha256; then
		bad vendor-link-rejected "expected nonzero"
	elif grep -Fq 'unsafe link/reparse directory:' "$OUT/last.err" &&
		grep -Fq '_ouro_pkgs/linked' "$OUT/last.err" && [ ! -e Ouro.lock ]; then
		ok vendor-link-rejected
	else
		bad vendor-link-rejected "wrong rejection or lock created"
		cat "$OUT/last.err" >&2
	fi
fi

# verify also typechecks what it installed, and the checker reports rejection in
# its output rather than in its exit status: judging by the status alone would
# call this package good.
BADREG="$OUT/badreg"
mkdir -p "$BADREG/broke/src"
printf 'seal 1\n\nproject {\n  name = "broke"\n  version = "0.1.0"\n}\n\ndeps {\n}\n' \
	>"$BADREG/broke/Ouro.seal"
printf -- '-- @entry broke\n\ndef broke : Nat := no_such_name Z;\n' \
	>"$BADREG/broke/src/lib.ouro"
PROJ2="$OUT/proj-broke"
mkdir -p "$PROJ2"
cd "$PROJ2"
"$PKG" init --name demo-broke --registry "$BADREG" >"$OUT/broke.log" 2>&1
"$PKG" add broke --range '^0.1.0' >>"$OUT/broke.log" 2>&1
"$PKG" install >>"$OUT/broke.log" 2>&1
if status "$PKG" verify; then
	bad verify-broken-module "expected nonzero"
else
	if grep -q 'check failed' "$OUT/last.err"; then
		ok verify-broken-module
	else
		bad verify-broken-module "no report"
		cat "$OUT/last.err" >&2
	fi
fi

# Lockfile package names receive the same path-segment validation as manifests.
printf '{"lockVersion":2,"packages":[{"name":"../escape","version":"0.1.0","source":"x","digest":"%s"}]}\n' "$sha_asset" \
	>"$PROJ2/Ouro.lock"
verify_invalid_lock verify-traversal-lock

# A corrupted lockfile must not look like a successful empty verify.
printf 'not-json\n' >"$PROJ2/Ouro.lock"
verify_invalid_lock verify-invalid-lock

cd "$ROOT"

# Preserve the legacy marker check; native checks also require a successful
# child process and reject CHECK_FAIL even if CHECK_OK was printed as well.
sample_check() {
	if [ -n "$NATIVE_TOOLS" ]; then
		pkg_check_source "$1" >"$2" 2>&1 || return $?
		! grep -q CHECK_FAIL "$2" || return 1
	else
		pkg_check_source "$1" >"$2" 2>&1 || true
	fi
	grep -q CHECK_OK "$2"
}

# The committed sample project: install, then typecheck what it imports. The
# checker's own verdict is the text it prints, which is what parity_suite.sh
# greps for too.
( cd samples/pkg/app && "$PKG" install ) >"$OUT/sample.log" 2>&1
if sample_check samples/pkg/app/src/main.ouro "$OUT/sample_app.log"; then
	ok sample-app
else
	bad sample-app check
	cat "$OUT/sample_app.log" >&2
fi

# The registry sources themselves are ordinary modules.
if sample_check samples/pkg/registry/greet/src/lib.ouro "$OUT/sample_registry.log"; then
	ok sample-registry
else
	bad sample-registry check
	cat "$OUT/sample_registry.log" >&2
fi

# Installed packages are build output; leave the sample project as committed.
rm -rf samples/pkg/app/_ouro_pkgs samples/pkg/app/Ouro.lock

if [ -n "$NATIVE_TOOLS" ]; then
	"$PYTHON" "$ROOT/scripts/native_suite_tools.py" --directory "$NATIVE_TOOLS" --suite pkg \
		--receipt "$OUT/native-candidates.json" --verify
fi

if [ "$fail" -ne 0 ]; then
	echo "PKG_SUITE: FAIL rows=$rows failures=$fail" >&2
	exit 1
fi
echo "PKG_SUITE: PASS rows=$rows out=$OUT"
exit 0
