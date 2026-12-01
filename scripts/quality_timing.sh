#!/bin/sh

quality_clock_ms() {
	"$PYTHON" -c 'from time import monotonic_ns; print(monotonic_ns() // 1000000)'
}

quality_timing_finish() {
	quality_end_ms=$(quality_clock_ms)
	quality_start_ms=$5
	quality_elapsed_ms=$((quality_end_ms - quality_start_ms))
	printf 'QUALITY_TIMING suite=%s phase=%s case=%s rc=%s elapsed_ms=%s\n' \
		"$1" "$2" "$3" "$4" "$quality_elapsed_ms" >&2
}

quality_shadow_write() {
	if [ -n "${quality_shadow_report:-}" ]; then
		"$PYTHON" "$ROOT/scripts/quality_shadow.py" "$quality_shadow_report" \
			"$quality_shadow_suite" "$quality_shadow_profile" "$@"
	fi
}

quality_shadow_init() {
	quality_shadow_report=${OURO_CI_SHADOW_REPORT:-}
	quality_shadow_suite=$1
	quality_shadow_profile=$2
	quality_shadow_write
}

quality_shadow_observe() {
	quality_shadow_write --case "$1" --status "$2" --exit-code "$3" --elapsed-ms "$quality_elapsed_ms"
}
