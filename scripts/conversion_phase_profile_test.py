
from contextlib import ExitStack
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import conversion_phase_profile as phase
import conversion_trace_build as trace_build
from repo_support import hash_json, sha256_bytes
from scoped_host_exports_test import source as export_source


FULL_MEMORY_LABELS = (
    "frontend-after-preprocess-unit", "frontend-after-preprocess-unit", "frontend-after-preprocess",
    "frontend-after-parse-unit", "frontend-after-parse-unit", "frontend-after-parse-units",
    "frontend-after-resolve-imports", "frontend-after-check-decls", "frontend-after-compile-from-decls",
)
RUNTIME_TOTALS = (
    b"n1-host: check-profile phase=lower-expr calls=1 elapsed_s=0.001004 allocated_bytes=91\n"
    b"n1-host: check-profile phase=preflight calls=1 items=2 elapsed_s=0.000002 allocated_bytes=100\n"
    b"n1-host: check-profile phase=fallback-elaborate calls=0 elapsed_s=0.000000 allocated_bytes=0\n"
)


def memory_marker(label, total):
    return (f"OURO_MEM_HEAP label={label} live_bytes=77 phase_blocks=0 perm_blocks=1 static_blocks=1 "
            f"total_alloc_bytes={total} reclaimed_bytes=10\n").encode("ascii")


def declaration(ordinal, result="ok", *, name="example", microseconds=9, allocated=71):
    return (
        f"n1-host: declaration-start ordinal={ordinal} mode=source name_id=99 name={name} fuel=200000\n"
        f"n1-host: declaration-end ordinal={ordinal} result={result} "
        f"elapsed_s=0.{microseconds:06d} allocated_bytes={allocated}\n"
    ).encode("ascii")


def sidecar(*, reached=True, kind=phase.PHASE_PROFILE_V1):
    phases = {}
    version_two = kind != phase.PHASE_PROFILE_V1
    for name, (_, arity) in phase.SIDECAR_HOOKS[kind].items():
        called = reached and (not version_two or name != "module_export_cache")
        counters = {"calls": int(called), "applications": arity if called else 0, "nested_applications": 0,
                    "inclusive_ns": 14 if called else 0, "inclusive_allocated_bytes": 23 if called else 0}
        if version_two:
            depth = 1 if called else 0
            if called and name not in phase.PHASE_HOOKS_V1:
                depth = 3
                counters["nested_applications"] = arity
            counters.update(arity=arity, max_depth=depth, exclusive_ns=8 if called else 0,
                            exclusive_allocated_bytes=13 if called else 0)
        phases[name] = counters
    return {
        "kind": kind, "complete": True, "nesting": "inclusive-exclusive" if version_two else "inclusive",
        "phases": phases,
    }


def receipt_hooks(kind):
    hooks = {}
    for index, (name, (owner, arity)) in enumerate(phase.SIDECAR_HOOKS[kind].items()):
        hook = {"owner": owner, "getter": f"ouro_g{index}", "wrapper": f"ouro_phase_wrap_{name}"}
        if kind != phase.PHASE_PROFILE_V1:
            hook["arity"] = arity
        hooks[name] = hook
    return hooks


class ProfileTests(unittest.TestCase):
    def setUp(self):
        resources = ExitStack()
        self.addCleanup(resources.close)
        self.work = Path(resources.enter_context(TemporaryDirectory(prefix="ouro-conversion-phase-test-"))).resolve()
        self.repo = self.work / "repo"
        self.out = self.work / "out"
        self.root = "src/main.ouro"
        self.sources = {
            "lib/types.ouro": b"-- Dependency with CRLF\r\n",
            self.root: b'import r#"../lib\\types.ouro"#;\r\n-- Root with CRLF\r\n',
        }
        for name, data in self.sources.items():
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        (self.repo / "unused.ouro").write_bytes(b"-- Outside the import closure\n")
        self.baseline = self.work / "baseline"
        self.instrumented = self.work / "instrumented"
        self.baseline.write_bytes(b"baseline")
        self.instrumented.write_bytes(b"instrumented")
        self.receipt_path = self.work / phase.trace.BUILD_RECEIPT
        inputs = {"entry": phase.trace.ENTRY, "compiler_sha256": "1" * 64, "cc_sha256": "2" * 64}
        self.receipt = {
            "kind": "ouro.conversion-trace-build.v1", "status": "pass", "inputs": inputs,
            "inputs_sha256": hash_json(inputs), "emitted_sha256": "3" * 64,
            "phase_profile": phase.PHASE_PROFILE_V1,
            "hooks": receipt_hooks(phase.PHASE_PROFILE_V1),
            "binaries": {
                "baseline": {"path": "baseline", "sha256": sha256_bytes(b"baseline"), "generated_sha256": "3" * 64},
                "instrumented": {"path": "instrumented", "sha256": sha256_bytes(b"instrumented"),
                                 "generated_sha256": "4" * 64},
            },
        }
        self.exit_code = 0
        self.verdict_stderr = b""
        self.phase_data = json.dumps(sidecar()).encode("ascii") + b"\n"
        self.memory_labels = FULL_MEMORY_LABELS
        self.declarations = declaration(1)
        self.rewrite = None
        self.calls = []
        resources.enter_context(patch.object(phase.trace, "ROOT", self.repo))
        self.host = {"system": "test", "cpu_affinity": [0], "cgroup_v2": {"memory.max": "100663296"}}
        resources.enter_context(patch.object(phase, "measurement_host", return_value=self.host))

    def reject(self):
        self.exit_code = 1
        self.verdict_stderr = (f"lib/types.ouro: type mismatch\nconversion trace: {self.root}: "
                               "compiler rejected code=41 detail=15\n").encode()

    def launch(self, argv, cwd, *, timeout_seconds, memory_mib, max_output_bytes, env, capture_bytes):
        self.assertEqual((timeout_seconds, memory_mib, max_output_bytes, capture_bytes), (3.5, 96, 2 * 1024**2, True))
        self.assertTrue(cwd.is_relative_to(self.out))
        self.assertEqual({path.relative_to(cwd).as_posix(): path.read_bytes()
                          for path in cwd.rglob("*") if path.is_file()}, self.sources)
        self.assertEqual(argv[0], str(self.baseline if env is None else self.instrumented))
        label = "baseline"
        stdout = b"" if self.exit_code else b"CHECK_OK\n"
        stderr = self.verdict_stderr
        if argv[1] == "--snapshot":
            label = "snapshot"
            self.assertEqual(argv[1:], ["--snapshot", self.root, *self.sources])
        else:
            self.assertEqual(argv[1:], [self.root])
        if env and "OURO_CONVERSION_PHASES" in env:
            label = "phases"
            output = self.out / "phases.json"
            self.assertEqual(env, {"OURO_CONVERSION_PHASES": str(output)})
            if self.phase_data is not None:
                output.write_bytes(self.phase_data)
        if env == {"OURO_MEM_TRACE": "1"}:
            label = "memory"
            markers = b"".join(memory_marker(name, 100 + index * 17) for index, name in enumerate(self.memory_labels))
            stderr = markers + stderr
        if env == {"OURO_CONVERSION_CHECK_PROFILE": "1"}:
            label = "check-profile"
            stderr = self.declarations + stderr + RUNTIME_TOTALS
        self.calls.append((label, cwd))
        result = {"status": "failed" if self.exit_code else "ok", "returncode": self.exit_code,
                  "stdout": stdout, "stderr": stderr, "output_truncated": False,
                  "memory_enforced": True, "descendants_enforced": True}
        return result if self.rewrite is None else self.rewrite(label, result)

    def profile(self, *, check_profile=False):
        self.receipt_path.write_text(json.dumps(self.receipt), encoding="ascii")
        with patch.object(phase, "run_bounded", side_effect=self.launch):
            return phase.profile(Path(self.root), self.baseline, self.instrumented, self.out, timeout=3.5,
                                 memory_mib=96, output_mib=2, check_profile=check_profile)

    def report(self):
        self.assertFalse(any(self.out.glob(".source-*")))
        return json.loads((self.out / "report.json").read_text(encoding="utf-8"))

    def test_isolated_runs_keep_raw_receipts_and_one_frozen_closure(self):
        report = self.profile()
        self.assertEqual(report, self.report())
        self.assertEqual(report["checker"], {"verdict": "accepted", "returncode": 0})
        self.assertEqual(report["status"], "complete")
        self.assertEqual(report["host"], self.host)
        self.assertEqual([label for label, _ in self.calls], ["baseline", "snapshot", "phases", "memory"])
        self.assertEqual(len({cwd for _, cwd in self.calls}), 1)
        self.assertEqual(report["sidecar"], {"path": "phases.json", "bytes": len(self.phase_data),
                                             "sha256": sha256_bytes(self.phase_data)})
        self.assertEqual(report["scoped_phases"], sidecar()["phases"])
        self.assertEqual(report["installed_hooks"], self.receipt["hooks"])
        self.assertEqual(report["build"]["receipt_sha256"], sha256_bytes(self.receipt_path.read_bytes()))
        inputs = [{"path": name, "bytes": len(data), "sha256": sha256_bytes(data)} for name, data in self.sources.items()]
        self.assertEqual(report["source_closure"], {"files": inputs, "sha256": hash_json(inputs)})
        self.assertEqual([row["allocated_bytes_since_previous"] for row in report["memory_intervals"]], [None] + [17] * 8)
        for run in report["runs"].values():
            for name in ("stdout", "stderr"):
                stream = run[name]
                self.assertEqual(stream["sha256"], sha256_bytes((self.out / stream["path"]).read_bytes()))
        self.assertNotIn("native_check_profile", report)

    def test_rejection_retains_first_diagnostic_and_native_refusal(self):
        self.reject()
        self.declarations = declaration(1) + declaration(2, "refused")
        report = self.profile(check_profile=True)
        self.assertEqual(report["status"], "complete")
        self.assertEqual(report["checker"], {"verdict": "rejected", "returncode": 1,
                                             "first_diagnostic_excerpt": "lib/types.ouro: type mismatch"})
        self.assertEqual((self.out / "phases.stderr").read_bytes(), self.verdict_stderr)
        counter = report["native_check_profile"]
        self.assertEqual(counter["scopes"]["preflight"], {"calls": 1, "items": 2, "elapsed_ns": 2000, "allocated_bytes": 100})
        self.assertEqual(counter["declarations"]["checked"], 2)
        self.assertEqual(counter["declarations"]["first_refusal"], {
            "ordinal": 2, "mode": "source", "name_id": 99, "name": "example", "fuel": 200000,
            "elapsed_ns": 9000, "allocated_bytes": 71, "result": "refused",
        })

    def test_early_refusal_retains_zero_hook_calls_with_terminal_memory_evidence(self):
        self.reject()
        self.phase_data = json.dumps(sidecar(reached=False)).encode("ascii") + b"\n"
        self.memory_labels = (*FULL_MEMORY_LABELS[:3], "frontend-after-parse-unit-error")
        report = self.profile()
        self.assertEqual(report["status"], "complete")
        self.assertEqual(report["scoped_phases"]["module_resolve_units"]["calls"], 0)
        self.assertEqual(report["memory_intervals"][-1]["label"], "frontend-after-parse-unit-error")

    def test_large_native_diagnostic_table_is_accepted_and_not_embedded_in_summary(self):
        self.declarations = b"".join(declaration(ordinal) for ordinal in range(1, 6501))
        self.assertGreater(len(self.declarations), phase.trace.MAX_LOG_BYTES)
        report = self.profile(check_profile=True)
        summary = report["native_check_profile"]["declarations"]
        self.assertEqual((summary["checked"], summary["refused"], summary["first_refusal"]), (6500, 0, None))
        self.assertEqual((summary["elapsed_ns"], summary["allocated_bytes"]), (6500 * 9000, 6500 * 71))
        for field in ("top_by_elapsed_ns", "top_by_allocated_bytes"):
            self.assertEqual([row["ordinal"] for row in summary[field]], list(range(1, 11)))
        self.assertGreater(report["runs"]["check-profile"]["stderr"]["bytes"], len(self.declarations))

    def test_native_declaration_rankings_cover_time_and_allocation(self):
        table = (declaration(1, name="slow", microseconds=19, allocated=1)
                 + declaration(2, name="allocates", microseconds=1, allocated=500)
                 + declaration(3, name="also_slow", microseconds=19, allocated=20))
        _, profile = phase.native_check_profile(table + RUNTIME_TOTALS)
        summary = profile["declarations"]
        self.assertEqual((summary["elapsed_ns"], summary["allocated_bytes"]), (39000, 521))
        self.assertEqual([row["name"] for row in summary["top_by_elapsed_ns"]], ["slow", "also_slow", "allocates"])
        self.assertEqual([row["name"] for row in summary["top_by_allocated_bytes"]], ["allocates", "also_slow", "slow"])

    def test_installed_hook_is_required_in_sha_bound_receipt(self):
        self.receipt["hooks"].pop("unit_decl_names")
        with self.assertRaisesRegex(ValueError, "lacks the installed unit_decl_names hook"):
            self.profile()
        self.assertEqual(self.calls, [])
        self.assertEqual(self.report()["error"]["phase"], "build provenance")

    def test_v2_profile_retains_depth_and_exclusive_totals_and_inactive_hooks(self):
        kind = phase.PHASE_PROFILE_V2
        self.receipt.update(phase_profile=kind, hooks=receipt_hooks(kind))
        payload = sidecar(kind=kind)
        self.phase_data = json.dumps(payload).encode("ascii") + b"\n"
        report = self.profile()
        self.assertEqual(report["kind"], phase.REPORT_KIND_V2)
        self.assertEqual(report["limits"]["sidecar_bytes"], phase.MAX_SIDECAR_V2_BYTES)
        self.assertEqual(report["scoped_phases"], payload["phases"])
        self.assertEqual(report["scoped_phases"]["module_heads"]["max_depth"], 3)
        self.assertEqual(report["scoped_phases"]["module_export_cache"]["calls"], 0)

    def test_v2_receipt_rejects_wrong_owner_arity_and_aliased_getters(self):
        kind = phase.PHASE_PROFILE_V2
        for field, value, reason in (
            ("owner", "compiler/test.ouro", "lacks the installed module_heads hook"),
            ("arity", 2, "lacks the installed module_heads hook"),
            ("getter", "ouro_g00", "lacks the installed module_heads hook"),
            ("getter", "ouro_g0", "aliases phase getters"),
        ):
            with self.subTest(field=field, value=value):
                hooks = receipt_hooks(kind)
                hooks["module_heads"][field] = value
                receipt = json.dumps({"phase_profile": kind, "hooks": hooks}).encode("ascii")
                self.receipt_path.write_bytes(receipt)
                build = {"receipt": self.receipt_path, "receipt_sha256": sha256_bytes(receipt)}
                with self.assertRaisesRegex(ValueError, reason):
                    phase.phase_bindings(build)

    def test_phase_sidecar_must_use_the_capability_from_the_receipt(self):
        kind = phase.PHASE_PROFILE_V2
        self.receipt.update(phase_profile=kind, hooks=receipt_hooks(kind))
        with self.assertRaisesRegex(ValueError, "phase sidecar kind differs from the build receipt"):
            self.profile()
        self.assertEqual(self.report()["error"]["phase"], "phases")

    def test_phase_only_stderr_must_match_byte_for_byte(self):
        self.reject()

        def rewrite(label, result):
            if label == "phases":
                result["stderr"] = result["stderr"].replace(b"type mismatch", b"type mismatched")
            return result

        self.rewrite = rewrite
        with self.assertRaisesRegex(ValueError, "phases.*diagnostic stderr differs"):
            self.profile()
        self.assertEqual([label for label, _ in self.calls], ["baseline", "snapshot", "phases"])
        self.assertEqual(self.report()["status"], "failed")

    def test_timeout_truncation_and_observer_failure_are_reported_before_missing_sidecar(self):
        self.phase_data = None
        cases = (
            ({"status": "timeout", "returncode": 1}, "timeout"),
            ({"status": "memory", "returncode": 1}, "memory"),
            ({"status": "output-limit", "output_truncated": True}, "output-limit"),
            ({"status": "failed", "returncode": 125}, "observer failed"),
        )
        for index, (changes, reason) in enumerate(cases):
            with self.subTest(reason=reason):
                self.out = self.work / f"out-{index}"
                self.rewrite = lambda label, result, changes=changes: {**result, **changes} if label == "phases" else result
                with self.assertRaisesRegex(ValueError, reason):
                    self.profile()
                self.assertEqual(self.report()["error"]["phase"], "phases")

    def test_missing_sidecar_early_and_missing_calls_later_do_not_complete(self):
        self.phase_data = None
        with self.assertRaisesRegex(ValueError, "phase sidecar is missing"):
            self.profile()
        self.assertEqual(self.report()["error"]["phase"], "phases")
        self.out = self.work / "out-zero"
        self.phase_data = json.dumps(sidecar(reached=False)).encode("ascii") + b"\n"
        with self.assertRaisesRegex(ValueError, "missing calls for reached phase module_resolve_units"):
            self.profile()
        self.assertEqual(self.report()["status"], "failed")

    def test_sidecar_validation_rejects_bad_schema_completion_and_arithmetic(self):
        payload = sidecar()
        payload["phases"]["module_resolve_units"]["applications"] = 4
        cases = (
            (b'{"kind":1,"kind":2}\n', "duplicate field"),
            (json.dumps(sidecar()).encode("ascii"), "incomplete phase sidecar JSON line"),
            (json.dumps({**sidecar(), "complete": 1}).encode("ascii") + b"\n", "invalid or incomplete"),
            (json.dumps(payload).encode("ascii") + b"\n", "inconsistent module_resolve_units"),
        )
        for data, reason in cases:
            with self.subTest(reason=reason), self.assertRaisesRegex(ValueError, reason):
                phase.parse_phase_sidecar(data)

    def test_sidecar_accepts_reused_partial_closure(self):
        payload = sidecar()
        calls = payload["phases"]["resolve_imports_with_sources"]
        calls.update(calls=2, applications=3)
        data = json.dumps(payload).encode("ascii") + b"\n"
        self.assertEqual(phase.parse_phase_sidecar(data)["resolve_imports_with_sources"], calls)

    def test_version_three_requires_the_variance_proof_counter(self):
        payload = sidecar(kind=phase.PHASE_PROFILE_V3)
        name = "positive_functor_checked_indexed"
        data = json.dumps(payload).encode("ascii") + b"\n"
        self.assertEqual(phase.parse_phase_sidecar(data)[name]["calls"], 1)
        del payload["phases"][name]
        with self.assertRaisesRegex(ValueError, "hooks differ"):
            phase.parse_phase_sidecar(json.dumps(payload).encode("ascii") + b"\n")

    def test_record_marker_arity_matches_the_profile_version(self):
        name = "module_marker_maps"
        for kind, arity in ((phase.PHASE_PROFILE_V2, 13), (phase.PHASE_PROFILE_V3, 13),
                            (phase.PHASE_PROFILE_V4, 14)):
            with self.subTest(kind=kind):
                payload = sidecar(kind=kind)
                data = json.dumps(payload).encode("ascii") + b"\n"
                counters = phase.parse_phase_sidecar(data, expected_kind=kind)[name]
                self.assertEqual(counters["arity"], arity)
                hooks = receipt_hooks(kind)
                receipt = json.dumps({"phase_profile": kind, "hooks": hooks}).encode("ascii")
                self.receipt_path.write_bytes(receipt)
                build = {"receipt": self.receipt_path, "receipt_sha256": sha256_bytes(receipt)}
                self.assertEqual(phase.phase_bindings(build)[1][name]["arity"], arity)

                payload["phases"][name]["arity"] = 14 if arity == 13 else 13
                with self.assertRaisesRegex(ValueError, "inconsistent module_marker_maps"):
                    phase.parse_phase_sidecar(json.dumps(payload).encode("ascii") + b"\n")

    def test_v2_sidecar_rejects_inconsistent_depth_arity_and_exclusive_counters(self):
        for field, value in (("arity", 2), ("max_depth", 1), ("exclusive_ns", 15),
                             ("exclusive_allocated_bytes", 24)):
            with self.subTest(field=field):
                payload = sidecar(kind=phase.PHASE_PROFILE_V2)
                payload["phases"]["module_heads"][field] = value
                data = json.dumps(payload).encode("ascii") + b"\n"
                with self.assertRaisesRegex(ValueError, "inconsistent module_heads depth, arity or exclusive totals"):
                    phase.parse_phase_sidecar(data)

    def test_incomplete_or_decreasing_memory_evidence_is_rejected(self):
        data = b"".join(memory_marker(label, 100) for label in FULL_MEMORY_LABELS[:-1])
        with self.assertRaisesRegex(ValueError, "incomplete or out-of-order"):
            phase.memory_profile(data, 2, 1)
        with self.assertRaisesRegex(ValueError, "counter moved backwards"):
            phase.memory_profile(data + memory_marker(FULL_MEMORY_LABELS[-1], 99), 2, 0)

    def test_native_profile_requires_matching_declaration_ordinals_and_completed_totals(self):
        with self.assertRaisesRegex(ValueError, "invalid declaration start or ordinal"):
            phase.native_check_profile(declaration(2) + RUNTIME_TOTALS)
        with self.assertRaisesRegex(ValueError, "incomplete native check-profile table"):
            phase.native_check_profile(declaration(1))
        with self.assertRaisesRegex(ValueError, "invalid or unavailable native check-profile counters"):
            phase.native_check_profile(RUNTIME_TOTALS.replace(b"allocated_bytes=100", b"allocated_bytes=unavailable"))


def generated_getter(gid, arity, value):
    functions = []
    for step in range(arity):
        suffix = "0_" * step + f"{gid}_"
        returned = f"ouro_clos(ouro_f0_{suffix},env)" if step + 1 < arity else "arg"
        functions.append(f"static ouro_v *ouro_f{suffix}(ouro_env *env0,ouro_v *arg)"
                         f"{{ouro_env *env=ouro_cons(arg,env0);(void)env;return {returned};}}\n")
    return (
        "".join(functions)
        + f"static ouro_v *ouro_c{gid};\n"
        + f"static ouro_v *ouro_g{gid}(void){{ouro_env *env=0;(void)env;"
          f"if(ouro_c{gid}==0){{ouro_static_begin();ouro_c{gid}={value};ouro_static_end();}}return ouro_c{gid};}}\n"
    )


class GetterBindingTests(unittest.TestCase):
    def test_import_phase_labels_wrap_only_the_worker_used_by_both_paths(self):
        labels = ("resolve_import_paths", "module_seed_units", "module_export_cache", "module_marker_maps")
        implementations = ("import_paths_using", "module_seed_units_using",
                           "module_export_cache_using", "module_marker_maps_using")
        units = (trace_build.IMPORT_RESOLVE, trace_build.REGISTRY_BASE, trace_build.REGISTRY, trace_build.ENTRY)
        sources = {unit: (trace_build.ROOT / unit).read_text(encoding="utf-8") for unit in units}
        hooks = {name: trace_build.HOOKS[name] for name in labels}
        rows = list(zip(labels, range(1, 5), strict=True))
        arities = {}
        for gid, (name, implementation) in enumerate(zip(labels, implementations, strict=True), 5):
            owner, arity = trace_build.PHASE_HOOKS_V4[name]
            rows.append((f"_ouro_m_{units.index(owner)}_{implementation}", gid))
            arities[gid] = arity
        rows.extend(zip(trace_build.LOOKUP, (9, 10), strict=True))
        emitted = export_source(rows, arities=arities)
        with patch.object(trace_build, "HOOKS", hooks):
            getters = trace_build.trace_getters(emitted, units, sources, trace_build.ScopedExportIndex())
            instrumented = trace_build.hook_getters(emitted, getters)
        for gid, name in enumerate(labels, 5):
            self.assertEqual(getters[name], f"ouro_g{gid}")
            self.assertIn(f"ouro_c{gid}=ouro_phase_wrap_{name}(ouro_clos(ouro_f{gid}_,env))", instrumented)
            self.assertEqual(instrumented.count(f"=ouro_phase_wrap_{name}("), 1)

    def test_observer_wraps_the_whole_stock_value_and_preserves_a_fix(self):
        definitions = (
            ("module_members", 12, 7, "ouro_wrap_module_pure_scope(ouro_clos(ouro_f12_,env),7)"),
            ("module_scope_maps", 13, 4, "ouro_wrap_module_scope_maps_scope(ouro_clos(ouro_f13_,env))"),
            ("module_validate_private", 14, 1, "ouro_fix(ouro_f14_,env)"),
        )
        getters = {name: f"ouro_g{gid}" for name, gid, _, _ in definitions}
        hooks = {name: trace_build.HOOKS[name] for name in getters}
        text = '#include "ouro_rt.h"\n' + "".join(
            generated_getter(gid, arity, value) for _, gid, arity, value in definitions)
        with patch.object(trace_build, "HOOKS", hooks):
            wrapped = trace_build.hook_getters(text, getters)
        for name, gid, _, value in definitions:
            self.assertIn(f"ouro_c{gid}=ouro_phase_wrap_{name}({value});", wrapped)

    def test_wrong_stock_scope_and_wrong_emitted_arity_are_rejected(self):
        hooks = {"module_members": trace_build.HOOKS["module_members"]}
        getters = {"module_members": "ouro_g12"}
        cases = (
            (7, "ouro_wrap_module_pure_scope(ouro_clos(ouro_f12_,env),6)", "could not hook module_members getter"),
            (8, "ouro_wrap_module_pure_scope(ouro_clos(ouro_f12_,env),7)", "unexpected module_members arity"),
        )
        with patch.object(trace_build, "HOOKS", hooks):
            for arity, value, reason in cases:
                with self.subTest(arity=arity, value=value), self.assertRaisesRegex(RuntimeError, reason):
                    trace_build.hook_getters('#include "ouro_rt.h"\n' + generated_getter(12, arity, value), getters)


if __name__ == "__main__":
    unittest.main()
