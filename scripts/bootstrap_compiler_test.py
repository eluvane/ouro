#!/usr/bin/env python3
"""Host-only ordering, source ownership, publication and cache regressions."""
from __future__ import annotations

import copy
import concurrent.futures
from contextlib import contextmanager, nullcontext
import errno
import io
import itertools
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import tarfile
import threading
import unittest
from unittest.mock import patch
import zipfile

import bootstrap_compiler as bootstrap
import bootstrap_historical
import bootstrap_inputs as inputs
import compact_source
import ci_gate
import generated_artifact_drift_check as drift
import native_tool_build as native
import ouro_build as build
from frontend_regen import _emit_units
from local_scheduler import JOBS_ENV, MEMORY_ENV, Allocation
from local_scheduler_test import scheduler_host
from ourosmith.limits import RunBytesResult, RunResult
from repo_support import hash_json, sha256_file, write_json_atomic
from scoped_host_exports import _read_export_tables
from scoped_host_exports_test import bootstrap_backend_fixture, bootstrap_backend_lookups, bootstrap_backend_sources


class BootstrapCompilerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="ouro-bootstrap-contract-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.work = self.root / "work"
        self.work.mkdir()
        self.events = []
        self.expected_workers = 1
        self.rejected_root = None
        self.rejected_source_form = None
        self.different_c = False
        self.abi_stdout = bootstrap.ABI_STDOUT
        self.bad_stdout = ""
        definition = 'def exact_index : IndexTag (prim_string_index "abc" "b") := IndexProof (Just Nat 2);'
        self.bad_stderr = ("bootstrap-bad.ouro: type mismatch in exact_index\n\n"
                           " --> bootstrap-bad.ouro:7:1\n"
                           f"7 | {definition}\n  | {'^' * len(definition)} declaration\n"
                           "CHECK_FAIL: front end rejected the input\n"
                           "ouro1: CErr tag=0 n=1\nouro1: CErr code=41 det=82\n")
        self.abi_c = '#include "ouro_rt.h"\r\n/* UTF-8 C: café */\r\n'
        self.abi_c_stderr = "CHECK_OK\nouro1: walking cores\r\n"
        self.pipeline_c = '#include "ouro_rt.h"\nint ouro_export_count_pl(void){return 0;}\n'
        self.pipeline_code = 0
        self.scoped_backend = False
        self.bad_returncode = 1
        self.bad_status = "ok"
        memory_patch = patch("repo_support.available_memory_mb", return_value=None)
        memory_patch.start()
        self.addCleanup(memory_patch.stop)
        cgroup_patch = patch("local_scheduler.cgroup_memory_mib", return_value=None)
        cgroup_patch.start()
        self.addCleanup(cgroup_patch.stop)
        # The fixtures set their own budgets independently of the CI runner.
        scheduler_env = patch.dict(os.environ)
        scheduler_env.start()
        self.addCleanup(scheduler_env.stop)
        bytes_patch = patch.object(bootstrap, "run_limited_bytes", side_effect=self.fake_run_bytes)
        bytes_patch.start()
        self.addCleanup(bytes_patch.stop)
        for name in (JOBS_ENV, MEMORY_ENV, *bootstrap.C_TOOLCHAIN_ENV_KEYS):
            os.environ.pop(name, None)

    def fixture(self, *, compact_sources=False, pipeline=False):
        backend = "compiler/backend.ouro"
        roots = [f"compiler/source-{index}.ouro" for index in range(14)] + [backend]
        if pipeline:
            roots[13] = bootstrap.PIPELINE_ROOT
        graph = {name: [name] for name in [*roots, *bootstrap.ACCEPTANCE_ROOTS]}
        backend_sources = bootstrap_backend_sources()
        backend_units = list(backend_sources)
        graph[backend] = backend_units
        roles = ["historical/c0", "historical/bridge", "o"] + (["compact"] if compact_sources else [])
        for role in roles:
            for name in {*graph, *backend_units, "scripts/bootstrap_compiler.py"}:
                path = self.work / role / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(backend_sources.get(name, "owned " + role + "/" + name), encoding="utf-8")
        cc = self.root / "host-compiler-fixture"
        cc.write_bytes(b"fixed host compiler fixture")
        original = self.work / "o"
        sources = {path.relative_to(original).as_posix(): sha256_file(path)
                   for path in original.rglob("*") if path.is_file()}
        selected = {"roots": roots, "unit_graph": graph, "environment": bootstrap.c_toolchain_environment(), "sources": sources,
                    "source_form": compact_source.KIND if compact_sources else "original",
                    "cc_executable": str(cc), "cc_sha256": sha256_file(cc)}
        snapshot = {"kind": bootstrap.KIND + ".inputs", "key": hash_json(selected), "selected": selected,
            "config": {**build.DEFAULTS, "jobs": 1, "verbosity": "quiet"}, "bridge_graph": graph,
            "roots": {"c0": "historical/c0", "bridge": "historical/bridge", "p1": "o", "p2": "compact" if compact_sources else "o"},
            "inputs": {path.relative_to(self.work).as_posix(): sha256_file(path)
                       for path in self.work.rglob("*") if path.is_file()}}
        write_json_atomic(self.work / "inputs.json", snapshot)
        return snapshot

    def fake_run_bytes(self, argv, *, stdin_fd, on_stderr_line=None, **options):
        if on_stderr_line is not None:
            result = bootstrap.run_limited(argv, **options)
            line = result.stderr.splitlines(keepends=True)[0].encode()
            on_stderr_line(line)
        else:
            result = None
            line = b"CHECK_OK\n"
        if line == b"CHECK_OK\n" and os.read(stdin_fd, 1) != b"1":
            return RunBytesResult("ok", 1, b"", b"CHECK_OK\nC emission was not permitted\n", 0.01, 1.0, argv)
        if result is None:
            result = bootstrap.run_limited(argv, **options)
        return RunBytesResult(result.status, result.returncode, result.stdout.encode(), result.stderr.encode(),
                              result.elapsed_s, result.peak_rss_mb, result.argv)

    def fake_run(self, argv, *, cwd, env, timeout_s, memory_mb, shared_job=None, stdin_fd=None):
        self.assertEqual(stdin_fd is not None, env.get(bootstrap.FRONTEND_ABI_SLOT_ENV) == "1")
        if "abi-build" in argv and "--checked-c-sha256" in argv:
            self.assertGreater(timeout_s, 0)
            self.assertLess(timeout_s, bootstrap.TIMEOUT_S)
        else:
            self.assertEqual(timeout_s, bootstrap.TIMEOUT_S)
        workers = int(argv[argv.index("--jobs") + 1]) if "worker" in argv else 1
        self.assertGreaterEqual(workers, 1)
        self.assertLessEqual(workers, self.expected_workers)
        self.assertEqual(env["OURO_JOBS"], str(workers))
        self.assertEqual(env["OURO_FRONTEND_JOBS"], str(workers))
        self.assertEqual(env[JOBS_ENV], str(workers))
        reserved_memory = bootstrap.MEMORY_MIB
        if "worker" in argv:
            action = argv[argv.index("--action") + 1]
            estimate = bootstrap.WORKER_MEMORY_MIB if action == "frontend" else bootstrap.COMPILE_WORKER_MEMORY_MIB
            reserved_memory += (workers - 1) * estimate
        self.assertEqual(env[MEMORY_ENV], str(reserved_memory))
        self.assertEqual(memory_mb, reserved_memory if os.name == "nt" else bootstrap.MEMORY_MIB)
        self.assertEqual(env["OURO_CACHE"], "0")
        self.assertEqual(env["OURO_CCACHE"], "disabled")
        if shared_job is not None:
            self.assertTrue(shared_job.startswith("Local\\OuroSmith-"))
        self.events.append((list(argv), cwd))
        stdout, stderr, code, status = "", "", 0, "ok"
        if "worker" in argv:
            phase = argv[argv.index("--phase") + 1]
            action = argv[argv.index("--action") + 1]
            out = self.work / "out" / phase
            if action in {"c0", "link"}:
                binary = out / ("c/ouro1" if action == "c0" else "ouro1")
                binary.parent.mkdir(parents=True, exist_ok=True)
                binary.write_bytes(b"MZ" + phase.encode() + b"host fixture only; not a real compiler\n" * 150)
                binary.chmod(0o755)
            elif action == "frontend":
                data = "current generated frontend\n"
                if self.different_c and phase == "p2":
                    data += "different output\n"
                (out / "driver_u.c").write_text(data)
            elif action == "abi-build":
                (out / ("abi.exe" if os.name == "nt" else "abi")).write_bytes(b"host law fixture")
        elif "--module" in argv and argv[1] != "check":
            scoped = self.scoped_backend and cwd in (self.work / "o", self.work / "compact")
            units = [argv[index + 1] for index, arg in enumerate(argv[:-1]) if arg == "--unit"]
            stdout = bootstrap_backend_fixture(units, scoped=scoped)
        elif len(argv) == 1:
            stdout = self.abi_stdout
        elif argv[1] == "check":
            source = argv[2]
            if source == "bootstrap-bad.ouro":
                stdout, stderr = self.bad_stdout, self.bad_stderr
                code, status = self.bad_returncode, self.bad_status
            elif source == self.rejected_root and (self.rejected_source_form is None or cwd.name == self.rejected_source_form):
                code, stderr = 1, "current root rejected\n"
            elif "--emit-c-after-checks" in argv:
                if source == bootstrap.PIPELINE_ROOT:
                    self.assertEqual(argv[-2:], ["--module", bootstrap.PIPELINE_MODULE])
                    self.assertEqual(env["OURO_EMIT_SCOPED_ARITHMETIC"], "1")
                    self.assertNotIn("OURO_EMIT_IO_SHIMS", env)
                    stdout, stderr, code = self.pipeline_c, self.abi_c_stderr, self.pipeline_code
                else:
                    self.assertEqual(source, bootstrap.ABI_ROOT)
                    self.assertEqual({name: env[name] for name in native.EMIT_MODES}, native.EMIT_MODES)
                    if self.scoped_backend:
                        return self.checked_backend_emission(argv)
                    stdout, stderr = self.abi_c, self.abi_c_stderr
            else:
                stdout = "CHECK_OK\n"
        else:
            self.fail(f"unexpected host fixture command: {argv}")
        return RunResult(status, code, stdout, stderr, 0.01, 1.0, list(argv))

    def checked_backend_emission(self, argv, **_options):
        seed = Path(argv[0])
        self.assertEqual(seed, self.work / "out/p1/ouro1")
        table = _read_export_tables(seed.with_name("backend_u.c").read_text(encoding="utf-8"), "_be")
        for index, (name, _owner) in enumerate(bootstrap_backend_lookups(), 1):
            if name not in table.labels:
                return RunResult("ok", 2, "", f"CHECK_OK\nouro1: no export named {name}\n", 0.01, 1.0, list(argv))
            self.assertEqual(table.getters[table.labels[name]], f"ouro_g{index}", name)
        return RunResult("ok", 0, self.abi_c, self.abi_c_stderr, 0.01, 1.0, list(argv))

    def historical_fixture(self, attempt, *, current="original", abi_helper_source="original ABI build helper",
                           enabled=True, bridge2=False):
        self.work = self.root / attempt
        self.work.mkdir()
        self.events = []
        snapshot = self.fixture()
        selected = snapshot["selected"]
        original = self.work / "o"
        (original / selected["roots"][0]).write_text(current, encoding="utf-8")
        for name in bootstrap.HISTORICAL_HELPERS:
            for role in ("o", "historical/c0", "historical/bridge"):
                path = self.work / role / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("fixture helper " + name, encoding="utf-8")
        (original / "scripts/native_tool_build.py").write_text(abi_helper_source, encoding="utf-8")
        stage0 = {}
        for name in inputs.STAGE0:
            path = self.work / "historical/c0" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("stage0 " + name, encoding="utf-8")
            stage0[name] = sha256_file(path)
        selected.update(kind=bootstrap.KIND, cc=selected["cc_executable"], cc_id="fixture cc version",
                        platform="fixture", machine="fixture", cflags=["-O1"], link_flags=[], stage0=stage0,
                        archive_sha256=inputs.digest(b"fixture archive"), manifest_sha256=inputs.digest(b"fixture manifest"),
                        sources={p.relative_to(original).as_posix(): sha256_file(p) for p in original.rglob("*") if p.is_file()})
        if bridge2:
            from shutil import copytree

            selected["bridge2"] = {inputs.BRIDGE2_ARCHIVE: "1" * 64, inputs.BRIDGE2_MANIFEST: "2" * 64}
            snapshot["bridge2_graph"] = {name: selected["unit_graph"][name] for name in selected["roots"]}
            snapshot["roots"]["bridge2"] = "historical/next/bridge2"
            copytree(self.work / "historical/bridge", self.work / snapshot["roots"]["bridge2"])
        snapshot["config"]["cache_enabled"] = enabled
        if enabled:
            snapshot["historical_host"] = bootstrap_historical.host_identity()
        snapshot["key"] = hash_json(selected)
        snapshot["inputs"] = {p.relative_to(self.work).as_posix(): sha256_file(p)
                              for directory in (original, self.work / "historical") for p in directory.rglob("*") if p.is_file()}
        write_json_atomic(self.work / "inputs.json", snapshot)
        return snapshot

    def test_historical_key_covers_producers_and_leaves_current_sources_to_the_current_key(self):
        from functools import partial

        snapshot = self.historical_fixture("key-inputs")
        selected = snapshot["selected"]
        host = snapshot["historical_host"]
        key_for = partial(bootstrap.historical_key, host=host)
        key = key_for(selected, 1)
        self.assertRegex(key, r"^[a-f0-9]{64}$")
        self.assertEqual(bootstrap.historical_key(selected, 1), key)
        self.assertNotEqual(key_for(selected, 2), key)
        for field, changed in (
            ("archive_sha256", "a" * 64), ("manifest_sha256", "b" * 64),
            ("cc", "other-cc"), ("cc_executable", "/new-fixture-cc"), ("cc_sha256", "c" * 64), ("cc_id", "other version"),
            ("platform", "other host"), ("machine", "other ABI"), ("cflags", ["-O2"]), ("link_flags", ["-g"]),
            ("environment", {"CPATH": "changed"}), ("roots", list(reversed(selected["roots"]))),
        ):
            with self.subTest(field=field):
                self.assertNotEqual(key_for({**selected, field: changed}, 1), key)
        for field, names in (("sources", bootstrap.HISTORICAL_HELPERS), ("stage0", inputs.STAGE0)):
            for name in names:
                with self.subTest(input=name):
                    changed = {**selected, field: {**selected[field], name: "d" * 64}}
                    self.assertNotEqual(key_for(changed, 1), key)
        for field in ("python", "image", "image_os"):
            with self.subTest(host=field):
                self.assertNotEqual(bootstrap.historical_key(selected, 1, host={**host, field: "changed"}), key)
        for name in ("as", "ld"):
            with self.subTest(tool=name):
                changed = {**host, "tools": {**host["tools"], name: "f" * 64}}
                self.assertNotEqual(bootstrap.historical_key(selected, 1, host=changed), key)
        current = selected["roots"][0]
        changed = {**selected, "sources": {**selected["sources"], current: "e" * 64}, "source_form": compact_source.KIND}
        self.assertEqual(key_for(changed, 1), key)
        self.assertNotEqual(hash_json(changed), hash_json(selected))

    def test_historical_hit_after_current_edit_preserves_complete_successor_work(self):
        cache = self.root / "historical-cache"
        cold_timing = bootstrap.build_timing()
        with patch.object(bootstrap, "run_limited", side_effect=self.fake_run):
            first = self.historical_fixture("cold")
            cold = bootstrap.chain(self.work, first, build, historical_cache=cache, timing=cold_timing)
        self.assertTrue(cold["pass"])
        packet = cache / (bootstrap.historical_key(first["selected"], 1) + ".zip")
        digest = sha256_file(packet)
        self.assertEqual(cold["historical_cache"]["key"], packet.stem)
        self.assertEqual(cold["historical_cache"]["sha256"], digest)
        cold_prefix = cold_timing["historical"]
        self.assertEqual(cold_prefix["input_key"], bootstrap.historical_key(first["selected"], 1))
        self.assertFalse({"outer_cache_hit", "build_s", "stage_span_s"} & cold.keys())
        self.assertEqual((cold_prefix["cache"], cold_prefix["reason"]), ("miss", "packet_missing_or_nonregular"))
        self.assertEqual((cold_prefix["saved_bytes"], cold_prefix["restored_bytes"]), (packet.stat().st_size, 0))
        self.assertGreater(cold_prefix["stage_span_s"], 0)
        for attempt, edit in (("edited-source", {"current": "edited current source"}),
                              ("edited-abi-helper", {"abi_helper_source": "edited ABI build helper"})):
            with self.subTest(attempt=attempt), patch.object(bootstrap, "run_limited", side_effect=self.fake_run):
                changed = self.historical_fixture(attempt, **edit)
                timing = bootstrap.build_timing()
                warm = bootstrap.chain(self.work, changed, build, historical_cache=cache, historical_sha256=digest, timing=timing)
                prefix = timing["historical"]
                self.assertEqual((prefix["cache"], prefix["source"], prefix["reason"]), ("hit", "verified_runner_packet", "verified"))
                self.assertEqual((prefix["input_key"], prefix["packet_sha256"]), (packet.stem, digest))
                self.assertEqual((prefix["saved_bytes"], prefix["restored_bytes"]), (0, packet.stat().st_size))
                self.assertEqual(prefix["stage_span_s"], 0.0)
                self.assertGreater(timing["current"]["stage_span_s"], 0)
                self.assertNotEqual(first["key"], changed["key"])
                self.assertTrue(warm["pass"])
                self.assertEqual(warm["historical_cache"]["key"], packet.stem)
                self.assertEqual(warm["historical_cache"]["sha256"], digest)
                self.assertEqual([row["phase"] for row in warm["phases"]], ["c0", "bridge", "p1", "p2"])
                for old, reused in zip(cold["phases"][:2], warm["phases"][:2], strict=True):
                    self.assertTrue(old["commands"])
                    self.assertEqual(reused["cache"], "hit")
                    self.assertEqual(reused["commands"], [])
                    self.assertEqual(reused["binary_sha256"], old["binary_sha256"])
                self.assertEqual(warm["phases"][1]["producer_sha256"], warm["phases"][0]["binary_sha256"])
                self.assertEqual(warm["phases"][2]["producer_sha256"], warm["phases"][1]["binary_sha256"])
                for old, fresh in zip(cold["phases"][2:], warm["phases"][2:], strict=True):
                    cold_labels = [command["label"] for command in old["commands"]]
                    self.assertEqual([command["label"] for command in fresh["commands"]], cold_labels)
                    self.assertTrue(fresh["all_current_roots_strictly_checked_before_use"])
                self.assertEqual(len(self.events), sum(len(row["commands"]) for row in warm["phases"][2:]))
                for phase, expected in (("bridge", changed["selected"]["roots"]),
                                        ("p1", [*changed["selected"]["roots"], *bootstrap.ACCEPTANCE_ROOTS]),
                                        ("p2", ["bootstrap-good.ouro", "bootstrap-bad.ouro"])):
                    producer = str(self.work / "out" / phase / "ouro1")
                    checks = [argv[2] for argv, _ in self.events if len(argv) > 2 and argv[:2] == [producer, "check"]]
                    self.assertEqual(checks, expected)
                self.assertEqual(set(warm["complete_generated_c_comparison"]), {"driver_u.c", "backend_u.c"})
                p2_labels = {command["label"] for command in warm["phases"][3]["commands"]}
                self.assertTrue({"abi-build", "abi-laws", "behavior-good", "behavior-bad"} <= p2_labels)

    def test_second_bridge_checks_its_roots_and_preserves_the_chain_on_cache_hit(self):
        cache = self.root / "history-two-bridges"
        with patch.object(bootstrap, "run_limited", side_effect=self.fake_run):
            first = self.historical_fixture("cold-bridge2", bridge2=True)
            cold = bootstrap.chain(self.work, first, build, historical_cache=cache)
            key = bootstrap.historical_key(first["selected"], 1)
            packet = cache / (key + ".zip")
            digest = sha256_file(packet)
            second = self.historical_fixture("warm-bridge2", current="changed", bridge2=True)
            warm = bootstrap.chain(self.work, second, build, historical_cache=cache, historical_sha256=digest)

        self.assertEqual([row["phase"] for row in warm["phases"]], ["c0", "bridge", "bridge2", "p1", "p2"])
        self.assertEqual([row["cache"] for row in warm["phases"][:3]], ["hit"] * 3)
        bridge2 = cold["phases"][2]
        self.assertTrue(bridge2["all_current_roots_strictly_checked_before_use"])
        self.assertEqual([command["label"] for command in bridge2["commands"]],
                         [*(f"check-{index:02}" for index in range(15)), "frontend", "backend", "link"])
        self.assertEqual(warm["phases"][3]["producer_sha256"], bridge2["binary_sha256"])
        self.assertTrue(all(row["all_current_roots_strictly_checked_before_use"] for row in warm["phases"][-2:]))
        changed = {**second["selected"], "bridge2": {**second["selected"]["bridge2"], inputs.BRIDGE2_ARCHIVE: "3" * 64}}
        self.assertNotEqual(bootstrap.historical_key(changed, 1), key)

        bridge2["commands"].pop(0)
        receipt = {"kind": bootstrap_historical.KIND, "key": key, "report_sha256": "unused"}
        with self.assertRaisesRegex(ValueError, "second historical bridge phase mismatch"):
            bootstrap_historical.verified_origin(receipt, first, cold, second, key, bootstrap.historical_key)

    def test_second_bridge_rejection_stops_before_current_p1(self):
        snapshot = self.historical_fixture("rejected-bridge2", enabled=False, bridge2=True)
        self.rejected_root = snapshot["selected"]["roots"][0]
        self.rejected_source_form = "bridge2"
        with patch.object(bootstrap, "run_limited", side_effect=self.fake_run):
            with self.assertRaisesRegex(RuntimeError, "bridge2/check-00"):
                bootstrap.chain(self.work, snapshot, build)
        report = json.loads((self.work / "report.json").read_text(encoding="utf-8"))
        self.assertEqual([row["phase"] for row in report["phases"]], ["c0", "bridge", "bridge2"])
        self.assertFalse(report["pass"])
        self.assertFalse((self.work / "out/p1").exists())

    def test_disabled_historical_cache_rebuilds_and_preserves_the_cached_entry(self):
        cache = self.root / "historical-cache"
        fresh = self.historical_fixture("uncached", enabled=False)
        packet = cache / (bootstrap.historical_key(fresh["selected"], 1) + ".zip")
        cache.mkdir()
        original = b"preexisting cache entry"
        packet.write_bytes(original)
        os.utime(packet, (1_700_000_000, 1_700_000_000))
        modified = packet.stat().st_mtime_ns
        with (patch.object(bootstrap, "run_limited", side_effect=self.fake_run),
              patch.object(bootstrap_historical, "restore", side_effect=AssertionError("read a disabled cache")),
              patch.object(bootstrap_historical, "publish", side_effect=AssertionError("wrote a disabled cache"))):
            result = bootstrap.chain(self.work, fresh, build, historical_cache=cache)
        self.assertTrue(result["pass"])
        self.assertTrue(all(phase["commands"] for phase in result["phases"]))
        self.assertEqual(packet.stat().st_mtime_ns, modified)
        self.assertEqual(packet.read_bytes(), original)

    def test_failed_historical_publication_cannot_attest_a_preexisting_packet(self):
        cache = self.root / "historical-cache"
        cache.mkdir()
        snapshot = self.historical_fixture("publication-failure")
        packet = cache / (bootstrap.historical_key(snapshot["selected"], 1) + ".zip")
        packet.write_bytes(b"stale historical cache")
        with (patch.object(bootstrap, "run_limited", side_effect=self.fake_run),
              patch.object(bootstrap_historical, "publish", side_effect=OSError("cache unavailable")) as publish):
            result = bootstrap.chain(self.work, snapshot, build, historical_cache=cache)
        publish.assert_called_once()
        self.assertTrue(result["pass"])
        self.assertTrue(all(row["commands"] for row in result["phases"]))
        self.assertNotIn("sha256", result.get("historical_cache", {}))
        self.assertEqual(json.loads((self.work / "report.json").read_text()), result)
        self.assertEqual(packet.read_bytes(), b"stale historical cache")

    def test_changed_c_environment_stops_historical_publication(self):
        with patch.dict(os.environ, {"CPATH": ""}):
            snapshot = self.historical_fixture("changed-c-environment")

            def run_then_change_environment(argv, **options):
                self.assertEqual(options["env"]["CPATH"], "")
                result = self.fake_run(argv, **options)
                if argv[1:3] == ["check", "bootstrap-bad.ouro"]:
                    os.environ.pop("CPATH")
                return result

            with (patch.object(bootstrap, "run_limited", side_effect=run_then_change_environment),
                  patch.object(bootstrap_historical, "publish") as publish):
                with self.assertRaisesRegex(RuntimeError, "historical C toolchain changed before publication"):
                    bootstrap.chain(self.work, snapshot, build, historical_cache=self.root / "historical-cache")
        publish.assert_not_called()
        self.assertFalse(json.loads((self.work / "report.json").read_text())["pass"])

    def test_untrusted_historical_checksum_stops_before_opening_the_archive(self):
        packet = self.root / ("a" * 64 + ".zip")
        packet.write_bytes(b"untrusted contents")
        with patch.object(zipfile, "ZipFile", side_effect=AssertionError("parsed an unverified archive")):
            for digest, reason in (("", "missing_origin_pin"), ("bad checksum", "invalid_origin_pin"), ("f" * 64, "packet_digest_mismatch")):
                with self.subTest(digest=digest):
                    observation = bootstrap.build_timing()["historical"]
                    self.assertIsNone(bootstrap_historical.restore(packet, self.work, {}, bootstrap.historical_key,
                                                                  expected_sha256=digest, timing=observation))
                    self.assertEqual(observation["reason"], reason)
                    self.assertEqual(observation["restored_bytes"], 0)
        self.assertFalse((self.work / "out").exists())

    def test_ensure_current_compiler_selects_local_or_verified_runner_historical_cache(self):
        checkout, directory, runner = (self.root / name for name in ("checkout", "build", "runner"))
        digest = "e" * 64
        cfg = build.ResolvedConfig({**build.DEFAULTS, "build_dir": str(directory), "c_build_dir": str(directory / "c")}, {})
        with (patch.object(inputs, "read_bundle", return_value=({}, {})), patch.object(inputs, "verify_stage0"),
              patch.object(bootstrap, "current_inputs", return_value={}), patch.object(bootstrap, "freeze", return_value={}),
              patch.object(bootstrap, "chain", side_effect=RuntimeError("stop before compilation")) as chain):
            for action, temp, pin, expected in (
                ("", "", "", directory / "bootstrap-historical"), ("true", str(runner), digest, runner / "bootstrap-historical"),
                ("true", str(runner), "", runner / "bootstrap-historical"), ("true", "", "", None),
                ("true", "relative", digest, None), ("true", str(checkout / "tracked"), digest, None),
            ):
                env = {"GITHUB_ACTIONS": action, "RUNNER_TEMP": temp, "OURO_BOOTSTRAP_HISTORY_SHA256": pin}
                with self.subTest(env=env), patch.dict(os.environ, env):
                    with self.assertRaisesRegex(RuntimeError, "before compilation"):
                        bootstrap.ensure_current_compiler(cfg, build, checkout)
                    self.assertEqual(chain.call_args.kwargs.get("historical_cache"), expected)
                    if expected:
                        self.assertEqual(chain.call_args.kwargs.get("historical_sha256"), pin if action else None)

    @contextmanager
    def local_bootstrap_fixture(self):
        cc = self.root / "fake-cc"
        cc.write_bytes(b"C compiler fixture")

        backend_sources = bootstrap_backend_sources()
        backend_units = list(backend_sources)
        backend_c = bootstrap_backend_fixture(backend_units, scoped=False)

        def selected(root, cfg, _build, *, compact_sources):
            self.assertFalse(compact_sources)
            return {"sources": {name: sha256_file(root / name) for name in ("compiler.ouro", *backend_units)},
                    "unit_graph": {"compiler/backend.ouro": backend_units},
                    "cc_executable": str(cc), "cc_sha256": sha256_file(cc), "stage0": {},
                    "archive_sha256": sha256_file(root / inputs.ARCHIVE),
                    "manifest_sha256": sha256_file(root / inputs.MANIFEST),
                    "cflags": build.profile_cflags(cfg), "link_flags": build.host_link_flags(cfg),
                    "environment": bootstrap.c_toolchain_environment()}

        histories = []

        def chain(work, snapshot, _build, *, historical_cache, historical_sha256):
            histories.append(historical_cache)
            self.assertIsNone(historical_sha256)
            write_json_atomic(work / "inputs.json", snapshot)
            comparison = {}
            for name in ("driver_u.c", "backend_u.c"):
                for phase in ("p1", "p2"):
                    path = work / "out" / phase / name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text(backend_c if name == "backend_u.c" else name, encoding="utf-8")
                digest = sha256_file(path)
                comparison[name] = {"p1_sha256": digest, "p2_sha256": digest}
            binary = work / "out/p2/ouro1"
            binary.write_bytes(f"fake compiler #{len(histories)}".encode() * 300)
            report = {"kind": bootstrap.KIND, "key": hash_json(snapshot), "pass": True,
                      "binary": "out/p2/ouro1", "binary_sha256": sha256_file(binary),
                      "inputs_sha256": sha256_file(work / "inputs.json"),
                      "complete_generated_c_comparison": comparison}
            write_json_atomic(work / "report.json", report)
            return report

        def prepare(checkout, source="one", readme="old", *, local_ci=False, timing=None, **overrides):
            checkout.mkdir(parents=True, exist_ok=True)
            (checkout / "compiler.ouro").write_text(source, encoding="utf-8")
            (checkout / "README.md").write_text(readme, encoding="utf-8")
            for name, text in backend_sources.items():
                path = checkout / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")
            for name in (inputs.ARCHIVE, inputs.MANIFEST):
                path = checkout / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(name, encoding="utf-8")
            directory = checkout / "_build"
            cfg = build.ResolvedConfig({**build.DEFAULTS, "build_dir": str(directory),
                                       "c_build_dir": str(directory / "c"), "verbosity": "quiet", **overrides}, {})
            with patch.dict(os.environ, {bootstrap.LOCAL_CACHE_ENV: "1" if local_ci else ""}):
                result = bootstrap.ensure_current_compiler(cfg, build, checkout, timing=timing)
            output = directory / "c/ouro1"
            receipt = output.with_name("ouro1.bootstrap.json")
            expected = selected(checkout, cfg, build, compact_sources=False)
            self.assertTrue(bootstrap.installed_current(output, receipt, expected, source_root=checkout))
            self.assertEqual(Path(json.loads(receipt.read_text(encoding="utf-8"))["work"]).parent,
                             directory / "bootstrap")
            return result

        with (patch.dict(os.environ, {"GITHUB_ACTIONS": "", "RUNNER_TEMP": ""}),
              patch.object(inputs, "read_bundle", return_value=({}, {})), patch.object(inputs, "verify_stage0"),
              patch.object(bootstrap, "current_inputs", side_effect=selected),
              patch.object(bootstrap, "freeze", side_effect=lambda _root, _work, snapshot, _cfg: snapshot),
              patch.object(bootstrap, "chain", side_effect=chain)):
            yield prepare, histories, cc

    def test_local_ci_reuses_verified_compiler_after_unrelated_edit(self):
        shared = self.root / "_build/ci-bootstrap"
        with self.local_bootstrap_fixture() as (prepare_checkout, histories, _cc):
            def prepare(attempt, source, readme, **overrides):
                checkout = self.root / "_build" / f"ci-{attempt}" / "source"
                return prepare_checkout(checkout, source, readme, local_ci=True, **overrides)

            cold = prepare("first", "one", "old")
            warm = prepare("readme", "one", "new")
            self.assertEqual(warm["cache"], "hit")
            self.assertEqual(warm["binary_sha256"], cold["binary_sha256"])
            self.assertEqual(len(histories), 1)
            changed = prepare("source", "two", "new")
            self.assertNotEqual(changed["binary_sha256"], cold["binary_sha256"])
            self.assertEqual(len(histories), 2)
            cached = shared / "current" / changed["key"][:16] / "c/ouro1"
            cache_receipt = cached.with_name("ouro1.bootstrap.json")
            stored = json.loads(cache_receipt.read_text(encoding="utf-8"))
            self.assertEqual(stored["key"], changed["key"])
            self.assertEqual(stored["selected"], changed["selected"])
            work = Path(stored["work"])
            (work / "out/p1/driver_u.c").write_bytes(b"tampered C evidence")
            rebuilt = prepare("tampered", "two", "new")
            self.assertNotEqual(rebuilt["binary_sha256"], changed["binary_sha256"])
            self.assertTrue(bootstrap.installed_current(cached, cache_receipt, rebuilt["selected"],
                                                        source_root=self.root / "_build/ci-tampered/source"))
            uncached = prepare("disabled", "two", "new", cache_enabled=False)
            self.assertNotEqual(uncached["binary_sha256"], rebuilt["binary_sha256"])
            self.assertEqual(sha256_file(cached), rebuilt["binary_sha256"])
            self.assertEqual(histories, [shared / "bootstrap-historical"] * 3 + [None])

    def test_local_ci_reuses_verified_default_checkout_compiler(self):
        checkout_build = self.root / "_build"
        first = checkout_build / "ci-host" / "0123456789abcdef"
        second = checkout_build / "ci-next" / "source"
        with self.local_bootstrap_fixture() as (prepare, histories, _cc), \
                patch.dict(os.environ, {"SOURCE_DATE_EPOCH": "0"}):
            installed = prepare(self.root, reproducible=True)
            source = checkout_build / "c/ouro1"
            receipt = source.with_name("ouro1.bootstrap.json")
            original = receipt.read_bytes()
            default_timing = bootstrap.build_timing()
            restored = prepare(first, readme="new", local_ci=True, reproducible=True, timing=default_timing)
            self.assertEqual(restored["cache"], "hit")
            self.assertEqual((default_timing["current"]["source"], default_timing["build_s"]), ("default_checkout", 0.0))
            self.assertEqual(restored["binary_sha256"], installed["binary_sha256"])
            self.assertEqual(receipt.read_bytes(), original)
            self.assertEqual(sha256_file(source), installed["binary_sha256"])
            source.unlink()
            shared_timing = bootstrap.build_timing()
            reused = prepare(second, local_ci=True, reproducible=True, timing=shared_timing)
            self.assertEqual(reused["cache"], "hit")
            self.assertEqual((shared_timing["current"]["source"], shared_timing["build_s"]), ("shared_local", 0.0))
            self.assertEqual(reused["binary_sha256"], installed["binary_sha256"])
            self.assertEqual(histories, [checkout_build / "bootstrap-historical"])

    def test_local_ci_rebuilds_when_default_checkout_compiler_is_ineligible(self):
        with self.local_bootstrap_fixture() as (prepare, histories, cc):
            for cause in ("missing", "sources", "toolchain", "flags", "environment", "binary", "evidence",
                          "malformed-comparison", "outside-work", "cache-off", "hosted"):
                with self.subTest(cause=cause):
                    checkout = self.root / cause
                    directory = checkout / "_build"
                    installed = prepare(checkout)
                    output = directory / "c/ouro1"
                    receipt = output.with_name("ouro1.bootstrap.json")
                    work = Path(installed["work"])
                    if cause == "missing":
                        receipt.unlink()
                    elif cause == "toolchain":
                        cc.write_bytes(b"changed C compiler fixture")
                    elif cause == "binary":
                        output.write_bytes(b"damaged compiler fixture" * 300)
                    elif cause == "evidence":
                        (work / "out/p1/driver_u.c").write_bytes(b"damaged generated C fixture")
                    elif cause == "malformed-comparison":
                        report_path = work / "report.json"
                        report = json.loads(report_path.read_bytes())
                        write_json_atomic(report_path, {**report, "complete_generated_c_comparison": []})
                        write_json_atomic(receipt, {**installed, "report_sha256": sha256_file(report_path)})
                    elif cause == "outside-work":
                        outside = work.parent.parent / "outside"
                        shutil.copytree(work, outside)
                        write_json_atomic(receipt, {**installed, "work": str(outside)})
                        self.assertTrue(bootstrap.installed_current(output, receipt, installed["selected"],
                                                                    source_root=checkout))
                    env = {"SOURCE_DATE_EPOCH": "0"} if cause == "environment" else {}
                    if cause == "hosted":
                        env["GITHUB_ACTIONS"] = "true"
                    with patch.dict(os.environ, env):
                        rebuilt = prepare(directory / "ci-host" / "0123456789abcdef",
                                          source="two" if cause == "sources" else "one",
                                          local_ci=True, reproducible=cause == "flags", cache_enabled=cause != "cache-off")
                    self.assertNotIn("cache", rebuilt)
                    self.assertNotEqual(rebuilt["binary_sha256"], installed["binary_sha256"])
                    shared = directory / "ci-bootstrap"
                    if cause in {"cache-off", "hosted"}:
                        self.assertIsNone(histories[-1])
                        self.assertFalse(shared.exists())
                    else:
                        self.assertEqual(histories[-1], shared / "bootstrap-historical")

    def test_local_ci_rechecks_checkout_compiler_during_copy(self):
        with self.local_bootstrap_fixture() as (prepare, histories, _cc):
            for change in ("removed", "replaced", "changed-evidence", "locked"):
                with self.subTest(change=change):
                    checkout = self.root / change
                    directory = checkout / "_build"
                    installed = prepare(checkout)
                    source_to_change = (Path(installed["work"]) / "out/p1/driver_u.c" if change == "changed-evidence"
                                        else directory / "c/ouro1")

                    def copy_source(source, target, copy_file=shutil.copy2, *, source_to_change=source_to_change, change=change):
                        if source == source_to_change:
                            if change == "removed":
                                source.unlink()
                            elif change == "locked":
                                raise PermissionError(errno.EACCES, "fixture compiler is locked", None, 32)
                            else:
                                source.write_bytes(b"replacement checkout artifact" * 300)
                        return copy_file(source, target)

                    ci_checkout = directory / "ci-host" / "0123456789abcdef"
                    with patch.object(shutil, "copy2", side_effect=copy_source) as copier:
                        rebuilt = prepare(ci_checkout, local_ci=True)
                    self.assertIn(source_to_change, [call.args[0] for call in copier.call_args_list])
                    self.assertNotIn("cache", rebuilt)
                    self.assertNotEqual(rebuilt["binary_sha256"], installed["binary_sha256"])
                    self.assertEqual(histories[-1], directory / "ci-bootstrap/bootstrap-historical")
                    self.assertEqual(list((ci_checkout / "_build/bootstrap").iterdir()), [Path(rebuilt["work"])])

    def test_incomplete_or_corrupt_historical_entries_rebuild_before_current_rejection(self):
        cache = self.root / "historical-cache"
        with patch.object(bootstrap, "run_limited", side_effect=self.fake_run):
            seed = self.historical_fixture("seed")
            bootstrap.chain(self.work, seed, build, historical_cache=cache)
            packet = cache / (bootstrap.historical_key(seed["selected"], 1) + ".zip")
            with zipfile.ZipFile(packet) as archive:
                comment = archive.comment
                members = [(info, archive.read(info)) for info in archive.infolist()]
            original = {info.filename: content for info, content in members}
            for mutation in ("truncated", "missing-backend", "changed-backend", "changed-c0", "bad-receipt",
                             "foreign-inputs", "broken-link", "unchecked-p1", "missing-p2-checks"):
                with self.subTest(mutation=mutation):
                    files = original.copy()
                    if mutation == "missing-backend":
                        del files["out/bridge/backend_u.c"]
                    if mutation in {"changed-backend", "changed-c0"}:
                        name = "out/bridge/backend_u.c" if mutation == "changed-backend" else "out/c0/c/ouro1"
                        files[name] = bytes([files[name][0] ^ 1]) + files[name][1:]
                    if mutation == "bad-receipt":
                        files["receipt.json"] = b"{"
                    if mutation in {"foreign-inputs", "broken-link", "unchecked-p1", "missing-p2-checks"}:
                        report = json.loads(files["report.json"])
                        if mutation == "broken-link":
                            report["phases"][1]["producer_sha256"] = report["phases"][1]["binary_sha256"]
                        elif mutation == "unchecked-p1":
                            report["phases"][2]["all_current_roots_strictly_checked_before_use"] = False
                        elif mutation == "missing-p2-checks":
                            del report["phases"][3]["all_current_roots_strictly_checked_before_use"]
                        else:
                            recorded = json.loads(files["inputs.json"])
                            recorded["inputs"]["historical/c0/scripts/bootstrap_compiler.py"] = "a" * 64
                            files["inputs.json"] = json.dumps(recorded).encode()
                            report["inputs_sha256"] = inputs.digest(files["inputs.json"])
                        files["report.json"] = json.dumps(report).encode()
                        receipt = json.loads(files["receipt.json"])
                        receipt["report_sha256"] = inputs.digest(files["report.json"])
                        files["receipt.json"] = json.dumps(receipt).encode()
                    stream = io.BytesIO()
                    with zipfile.ZipFile(stream, "w") as archive:
                        archive.comment = comment
                        for info, _ in members:
                            if info.filename in files:
                                archive.writestr(copy.copy(info), files[info.filename])
                    damaged = stream.getvalue()[:-20] if mutation == "truncated" else stream.getvalue()
                    packet.write_bytes(damaged)
                    candidate = self.root / mutation
                    candidate.mkdir()
                    self.assertIsNone(bootstrap_historical.restore(packet, candidate, seed, bootstrap.historical_key))
                    self.assertFalse((candidate / "out").exists())
            damaged = packet.read_bytes()
            snapshot = self.historical_fixture("rebuild")
            self.rejected_root = snapshot["selected"]["roots"][0]
            with self.assertRaisesRegex(RuntimeError, "p1/check-00"), patch("sys.stderr", new_callable=io.StringIO):
                bootstrap.chain(self.work, snapshot, build, historical_cache=cache)
            report = json.loads((self.work / "report.json").read_text())
            self.assertFalse(report["pass"])
            self.assertTrue(all(row["commands"] and row["pass"] for row in report["phases"][:2]))
            if packet.exists():
                self.assertEqual(packet.read_bytes(), damaged)

    def test_concurrent_historical_publishers_expose_a_complete_entry(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier, local

        snapshot = self.historical_fixture("source")
        with patch.object(bootstrap, "run_limited", side_effect=self.fake_run):
            report = bootstrap.chain(self.work, snapshot, build)
        packet = self.root / "shared" / (bootstrap.historical_key(snapshot["selected"], 1) + ".zip")
        ready = Barrier(2, timeout=10)
        writer = local()
        replace = os.replace

        def publish_ready(temporary, target):
            self.assertEqual(target, packet)
            if not getattr(writer, "ready", False):
                self.assertFalse(packet.exists())
                with zipfile.ZipFile(temporary) as archive:
                    self.assertIsNone(archive.testzip())
                ready.wait()
                writer.ready = True
            replace(temporary, target)

        with patch.object(os, "replace", side_effect=publish_ready) as publish, ThreadPoolExecutor(max_workers=2) as pool:
            writers = [pool.submit(bootstrap_historical.publish, packet, self.work, report) for _ in range(2)]
            for result in writers:
                result.result(timeout=20)
        self.assertGreaterEqual(publish.call_count, 2)
        self.assertEqual(list(packet.parent.iterdir()), [packet])
        reader = self.root / "reader"
        reader.mkdir()
        self.assertIsNotNone(bootstrap_historical.restore(packet, reader, snapshot, bootstrap.historical_key))
        for name in bootstrap_historical.PAYLOADS:
            self.assertEqual(sha256_file(reader / name), sha256_file(self.work / name))
            if os.name != "nt" and name.endswith("/ouro1"):
                self.assertTrue(os.access(reader / name, os.X_OK))

        replacement = self.root / "other-packet.zip"
        with zipfile.ZipFile(replacement, "w") as archive:
            archive.writestr("other", b"another writer")
        prepared = []

        def replace_twice(temporary, target):
            prepared.append(sha256_file(Path(temporary)))
            replace(temporary, target)
            replace(replacement, target)

        with patch.object(os, "replace", side_effect=replace_twice):
            digest = bootstrap_historical.publish(packet, self.work, report)
        self.assertEqual(prepared, [digest])
        self.assertNotEqual(digest, sha256_file(packet))

    @scheduler_host(20)
    def test_bootstrap_workers_respect_positive_configuration(self):
        for requested, expected in ((1, 1), (2, 2), (10, 10), (19, 19)):
            with self.subTest(jobs=requested):
                self.assertEqual(bootstrap.bootstrap_workers({"jobs": requested}, build), expected)
        for cpus, expected in ((None, 1), (1, 1), (8, 8), (20, 20)):
            with self.subTest(cpus=cpus), patch.object(build.os, "cpu_count", return_value=cpus):
                self.assertEqual(bootstrap.bootstrap_workers({"jobs": "auto"}, build), expected)
        with patch.dict(os.environ, {JOBS_ENV: "1"}), patch.object(build.os, "cpu_count", return_value=20):
            self.assertEqual(bootstrap.bootstrap_workers({"jobs": 20}, build), 1)
            self.assertEqual(bootstrap.bootstrap_workers({"jobs": "auto"}, build), 1)
        with scheduler_host(3):
            self.assertEqual(bootstrap.bootstrap_workers({"jobs": 19}, build), 3)
        for invalid in (0, -1, True, False, 1.5, "2", None):
            with self.subTest(jobs=invalid), self.assertRaisesRegex(RuntimeError, "positive integer"):
                bootstrap.bootstrap_workers({"jobs": invalid}, build)

    def test_bootstrap_worker_budget_preserves_complete_command_order(self):
        reference = None
        for requested, expected in ((1, 1), (2, 2), (10, 10), (19, 19), (20, 20), ("auto", 8)):
            with self.subTest(jobs=requested):
                self.work = self.root / ("workers-" + str(requested))
                self.work.mkdir()
                self.events = []
                self.expected_workers = expected
                snapshot = self.fixture()
                snapshot["config"]["jobs"] = requested
                write_json_atomic(self.work / "inputs.json", snapshot)
                cpus = 8 if requested == "auto" else 20
                with scheduler_host(cpus), patch.object(build.os, "cpu_count", return_value=cpus), \
                     patch.object(bootstrap, "run_limited", side_effect=self.fake_run):
                    report = bootstrap.chain(self.work, snapshot, build)
                self.assertTrue(report["pass"])
                self.assertEqual(report["workers"], expected)
                self.assertEqual(report["phases"][0]["commands"][0]["workers"], expected)
                self.assertLessEqual(report["peak_allocated_workers"], expected)
                self.assertGreater(report["elapsed_s"], 0)
                self.assertEqual(report["memory_mib"], 3072)
                self.assertEqual(report["parallel_memory_mib"],
                                 3072 + (expected - 1) * 1024 if os.name == "nt" else 3072)
                self.assertEqual([phase["phase"] for phase in report["phases"]], ["c0", "bridge", "p1", "p2"])
                commands = []
                for phase in report["phases"]:
                    for command in phase["commands"]:
                        argv = list(command["argv"])
                        if "worker" in argv:
                            position = argv.index("--jobs")
                            del argv[position:position + 2]
                        commands.append(([arg.replace(str(self.work), "WORK") for arg in argv],
                                         Path(command["cwd"]).relative_to(self.work).as_posix()))
                self.assertEqual(len(commands), 48)
                if reference is None:
                    reference = commands
                else:
                    self.assertEqual(commands, reference)

    def test_source_checks_overlap_and_report_in_source_order(self):
        snapshot = self.fixture()
        roots = snapshot["selected"]["roots"][:2]
        source_root = self.work / "o"
        shared = "std/prelude.ouro"
        graph = {root: [shared, root] for root in roots}
        tasks = bootstrap.source_checks(self.root / "producer", source_root, roots, graph)
        (source_root / shared).write_text("shared input " * 1000)
        (source_root / roots[1]).write_text("large input " * 100)
        ready = threading.Barrier(2, timeout=5)
        started, submitted, recorded = [], [], []
        lock = threading.Lock()

        def invoke(label, argv, _root, **options):
            self.assertEqual(options["allocation"], Allocation(1, bootstrap.MEMORY_MIB))
            with lock:
                started.append(label)
            ready.wait()
            return RunResult("ok", 0, "CHECK_OK\n", "", 0.01, 1.0, argv), {"label": label}

        original_submit = concurrent.futures.ThreadPoolExecutor.submit

        def submit(pool, function, *args, **options):
            submitted.append(args[0])
            return original_submit(pool, function, *args, **options)

        main_thread = threading.get_ident()

        def record(_result, row):
            self.assertEqual(threading.get_ident(), main_thread)
            recorded.append(row["label"])

        with (patch.object(Path, "stat", autospec=True, side_effect=Path.stat) as size_reads,
              patch.object(concurrent.futures.ThreadPoolExecutor, "submit", new=submit)):
            bootstrap.strict_roots(tasks, 2, 4096, invoke, record)
        self.assertEqual([read.args[0] for read in size_reads.call_args_list].count(source_root / shared), 1)
        self.assertEqual(submitted[0], "check-01")
        self.assertEqual(set(started), {"check-00", "check-01"})
        self.assertEqual(recorded, ["check-00", "check-01"])

        with (patch.object(Path, "stat", autospec=True, side_effect=FileNotFoundError(shared)) as missing,
              self.assertRaises(FileNotFoundError)):
            bootstrap.strict_roots(tasks, 2, 4096, invoke, record)
        missing.assert_called_once_with(source_root / shared)

    def test_source_checks_reject_extra_output_before_recording_later_results(self):
        snapshot = self.fixture()
        tasks = bootstrap.source_checks(self.root / "producer", self.work / "o",
            snapshot["selected"]["roots"][:2], snapshot["selected"]["unit_graph"])
        recorded = []

        def invoke(label, argv, _root, **_options):
            stdout = "CHECK_OK\nextra\n" if label == "check-00" else "CHECK_OK\n"
            return RunResult("ok", 0, stdout, "", 0.01, 1.0, argv), {"label": label}

        with self.assertRaisesRegex(RuntimeError, "compiler/source-0.ouro"):
            bootstrap.strict_roots(tasks, 2, 4096, invoke,
                                   lambda _result, row: recorded.append(row["label"]))
        self.assertEqual(recorded, ["check-00"])

    def test_abi_source_check_overlaps_but_emission_waits_for_acceptance(self):
        snapshot = self.fixture()
        roots = [snapshot["selected"]["roots"][0], bootstrap.ABI_ROOT]
        tasks = bootstrap.source_checks(self.root / "producer", self.work / "o", roots,
                                        snapshot["selected"]["unit_graph"], label="accept")

        def check(jobs, early):
            abi_ready, sibling_accepted = threading.Event(), threading.Event()
            recorded = []

            def invoke(label, argv, _root, *, stdin_fd=None, **_options):
                if stdin_fd is None:
                    if early:
                        self.assertTrue(abi_ready.wait(5))
                    return RunResult("ok", 0, "CHECK_OK\n", "", 0.01, 1.0, argv), {"label": label}
                abi_ready.set()
                if not early:
                    self.assertTrue(sibling_accepted.wait(5))
                self.assertEqual(os.read(stdin_fd, 1), b"1")
                self.assertTrue(sibling_accepted.is_set())
                self.assertEqual(os.read(stdin_fd, 1), b"")
                return RunBytesResult("ok", 0, self.abi_c.encode(), self.abi_c_stderr.encode(), 0.01, 1.0, argv), {
                    "label": label, "source_accepted": True}

            def record(_result, row):
                recorded.append(row["label"])
                if row["label"] != bootstrap.ABI_CHECK_LABEL:
                    sibling_accepted.set()

            checked, pipeline = bootstrap.strict_roots(tasks, jobs, 4096, invoke, record, emit_abi=True)
            self.assertEqual(recorded, [task[0] for task in tasks])
            self.assertEqual(checked["label"], bootstrap.ABI_CHECK_LABEL)
            self.assertIsNone(pipeline)

        for jobs, early in ((1, False), (2, True), (2, False)):
            with self.subTest(jobs=jobs, early=early):
                check(jobs, early)

    def test_rejected_sibling_closes_abi_permission_without_emission(self):
        snapshot = self.fixture()
        roots = [snapshot["selected"]["roots"][0], bootstrap.ABI_ROOT]
        tasks = bootstrap.source_checks(self.root / "producer", self.work / "o", roots,
                                        snapshot["selected"]["unit_graph"], label="accept")
        abi_ready = threading.Event()
        received, recorded = [], []

        def invoke(label, argv, _root, *, stdin_fd=None, **_options):
            if stdin_fd is None:
                self.assertTrue(abi_ready.wait(5))
                return RunResult("ok", 0, "unexpected output\n", "", 0.01, 1.0, argv), {"label": label}
            abi_ready.set()
            received.append(os.read(stdin_fd, 1))
            return RunBytesResult("ok", 1, b"", b"CHECK_OK\nABI emission was not permitted\n", 0.01, 1.0, argv), {"label": label}

        with self.assertRaisesRegex(RuntimeError, r"strict check .* compiler/source-0\.ouro"):
            bootstrap.strict_roots(tasks, 2, 4096, invoke, lambda _result, row: recorded.append(row["label"]), emit_abi=True)
        self.assertEqual(received, [b""])
        self.assertEqual(recorded, [tasks[0][0]])

    def test_pipeline_and_abi_wait_for_every_check(self):
        snapshot = self.fixture(pipeline=True)
        root = self.work / "o"
        siblings = snapshot["selected"]["roots"][:2]
        roots = [bootstrap.PIPELINE_ROOT, *siblings, bootstrap.ABI_ROOT]
        tasks = bootstrap.source_checks(self.root / "producer", root, roots,
                                        snapshot["selected"]["unit_graph"], label="accept")
        def check(jobs, rejected):
            marked, completed, permitted, recorded = set(), set(), {}, []

            def invoke(label, argv, _root, *, stdin_fd=None, on_stderr_line=None, **_options):
                source = argv[2]
                row = {"label": label}
                if stdin_fd is None:
                    completed.add(source)
                    stdout = "warning\n" if rejected and source == siblings[-1] else "CHECK_OK\n"
                    return RunResult("ok", 0, stdout, "", 0.01, 1, argv), row
                marked.add(source)
                on_stderr_line(b"CHECK_OK\n")
                permission = os.read(stdin_fd, 1)
                permitted[source] = permission
                if permission:
                    self.assertEqual(completed, set(siblings))
                    self.assertEqual(marked, {bootstrap.PIPELINE_ROOT, bootstrap.ABI_ROOT})
                row["source_accepted"] = True
                return RunBytesResult("ok", 0 if permission else 1, b"", b"CHECK_OK\n", 0.01, 1, argv), row

            def run_checks():
                memory = 2 * bootstrap.MEMORY_MIB if jobs == 1 else 4096
                return bootstrap.strict_roots(tasks, jobs, memory, invoke,
                    lambda _result, row: recorded.append(row["label"]), emit_abi=True, pipeline_root=root)

            if rejected:
                with self.assertRaisesRegex(RuntimeError, siblings[-1]):
                    run_checks()
                self.assertEqual(recorded, [task[0] for task in tasks[:-1]])
            else:
                abi, pipeline = run_checks()
                self.assertEqual(abi["label"], bootstrap.ABI_CHECK_LABEL)
                self.assertEqual(pipeline["label"], tasks[0][0])
                self.assertTrue(pipeline["pipeline_emission"])
                self.assertEqual(recorded, [task[0] for task in tasks])
            expected_byte = b"" if rejected else b"1"
            expected = {bootstrap.PIPELINE_ROOT: expected_byte}
            if jobs > 1 or not rejected:
                expected[bootstrap.ABI_ROOT] = expected_byte
            self.assertEqual(permitted, expected)

        for jobs, rejected in itertools.product((1, 2, 3), (False, True)):
            with self.subTest(jobs=jobs, rejected=rejected):
                check(jobs, rejected)

    def test_checked_c_requires_the_final_abi_task_before_scheduling(self):
        snapshot = self.fixture()
        roots = [bootstrap.ABI_ROOT, snapshot["selected"]["roots"][0]]
        swapped = bootstrap.source_checks(self.root / "producer", self.work / "o", roots,
                                          snapshot["selected"]["unit_graph"], label="accept")
        for tasks in ([], swapped):
            with self.subTest(tasks=tasks), patch.object(bootstrap.os, "pipe") as permit, \
                 self.assertRaisesRegex(RuntimeError, "requires the final compiler ABI source check"):
                bootstrap.strict_roots(tasks, 2, 4096, None, None, emit_abi=True)
            permit.assert_not_called()

    def test_early_abi_completion_rejects_success_and_preserves_failure(self):
        snapshot = self.fixture()
        roots = [snapshot["selected"]["roots"][0], bootstrap.ABI_ROOT]
        tasks = bootstrap.source_checks(self.root / "producer", self.work / "o", roots,
                                        snapshot["selected"]["unit_graph"], label="accept")
        submit = concurrent.futures.ThreadPoolExecutor.submit

        def check(returncode):
            abi_finished = threading.Event()
            recorded = []

            def observe_submit(pool, execute, label, *args, **options):
                result = submit(pool, execute, label, *args, **options)
                if label == bootstrap.ABI_CHECK_LABEL:
                    result.add_done_callback(lambda _future: abi_finished.set())
                return result

            def invoke(label, argv, _root, *, stdin_fd=None, **_options):
                if stdin_fd is None:
                    self.assertTrue(abi_finished.wait(5))
                    return RunResult("ok", 0, "CHECK_OK\n", "", 0.01, 1.0, argv), {"label": label}
                stdout, stderr = (b"", b"rejected\n") if returncode else (self.abi_c.encode(), self.abi_c_stderr.encode())
                return RunBytesResult("ok", returncode, stdout, stderr, 0.01, 1.0, argv), {
                    "label": label, "source_accepted": returncode == 0}

            def record(result, row):
                recorded.append((row["label"], result.returncode))

            failure = r"strict check .* tests/compiler_abi_tests\.ouro" if returncode else "without source-check permission"
            with (patch.object(concurrent.futures.ThreadPoolExecutor, "submit", new=observe_submit),
                  patch.object(bootstrap.os, "write", wraps=os.write) as permit,
                  self.assertRaisesRegex(RuntimeError, failure)):
                bootstrap.strict_roots(tasks, 2, 4096, invoke, record, emit_abi=True)
            permit.assert_not_called()
            expected = [(tasks[0][0], 0)]
            if returncode:
                expected.append((bootstrap.ABI_CHECK_LABEL, returncode))
            self.assertEqual(recorded, expected)

        for returncode in (0, 7):
            with self.subTest(returncode=returncode):
                check(returncode)

    def test_completed_abi_command_must_consume_permission(self):
        snapshot = self.fixture()
        tasks = bootstrap.source_checks(self.root / "producer", self.work / "o", [bootstrap.ABI_ROOT],
                                        snapshot["selected"]["unit_graph"], label="accept")
        permit_written = threading.Event()

        def send(fd, data, write=os.write):
            result = write(fd, data)
            permit_written.set()
            return result

        def invoke(label, argv, _root, **_options):
            self.assertTrue(permit_written.wait(5))
            return RunBytesResult("ok", 0, self.abi_c.encode(), self.abi_c_stderr.encode(), 0.01, 1.0, argv), {
                "label": label, "source_accepted": True}

        with patch.object(bootstrap.os, "write", side_effect=send), \
             self.assertRaisesRegex(RuntimeError, "without source-check permission"):
            bootstrap.strict_roots(tasks, 1, 4096, invoke, self.fail, emit_abi=True)

    def test_closed_abi_permission_pipe_keeps_the_compiler_failure(self):
        snapshot = self.fixture()
        tasks = bootstrap.source_checks(self.root / "producer", self.work / "o", [bootstrap.ABI_ROOT],
                                        snapshot["selected"]["unit_graph"], label="accept")
        recorded = []

        def invoke(label, argv, _root, *, stdin_fd, **_options):
            self.assertEqual(os.read(stdin_fd, 1), b"")
            return RunBytesResult("ok", 1, b"", b"rejected\n", 0.01, 1.0, argv), {
                "label": label, "source_accepted": False}

        def record(result, _row):
            recorded.append(result.stderr)

        with patch.object(bootstrap.os, "write", side_effect=BrokenPipeError), \
             self.assertRaisesRegex(RuntimeError, r"strict check .* tests/compiler_abi_tests\.ouro"):
            bootstrap.strict_roots(tasks, 1, 4096, invoke, record, emit_abi=True)
        self.assertEqual(recorded, [b"rejected\n"])

    @unittest.skipUnless(os.name == "nt", "Windows shared Job memory")
    def test_shared_memory_failure_closes_abi_permission(self):
        from unittest.mock import Mock

        snapshot = self.fixture()
        roots = [snapshot["selected"]["roots"][0], bootstrap.ABI_ROOT]
        tasks = bootstrap.source_checks(self.root / "producer", self.work / "o", roots,
                                        snapshot["selected"]["unit_graph"], label="accept")
        abi_ready = threading.Event()
        received = []

        def invoke(label, argv, _root, *, stdin_fd=None, **_options):
            if stdin_fd is None:
                self.assertTrue(abi_ready.wait(5))
                return RunResult("ok", 0, "CHECK_OK\n", "", 0.01, 1.0, argv), {"label": label}
            abi_ready.set()
            received.append(os.read(stdin_fd, 1))
            return RunBytesResult("ok", 1, b"", b"", 0.01, 1.0, argv), {"label": label}

        job = Mock(memory=Mock(return_value=(True, 4096)))
        with patch("ourosmith.windows_job.Job", return_value=job), \
             self.assertRaisesRegex(RuntimeError, "parallel source checks exceeded their shared memory limit"):
            bootstrap.strict_roots(tasks, 2, 4096, invoke, lambda *_args: None, emit_abi=True)
        self.assertEqual(received, [b""])
        job.terminate.assert_called_once()
        job.close.assert_called_once()

    def test_bootstrap_resources_recover_parallelism_when_memory_returns(self):
        with patch("repo_support.available_memory_mb", side_effect=(8192, 32768)):
            limited = bootstrap.bootstrap_resources(19)
            recovered = bootstrap.bootstrap_resources(19)
        self.assertEqual(limited[0], 5)
        self.assertEqual(recovered[0], 19)
        self.assertIsNotNone(limited[2])
        self.assertIsNone(recovered[2])

    def test_compile_budget_uses_all_cpus_when_memory_allows(self):
        with patch("repo_support.available_memory_mb", return_value=16384):
            workers, memory, note = bootstrap.bootstrap_resources(20, worker_memory_mib=512)
        self.assertEqual(workers, 20)
        self.assertEqual(memory, 12800)
        self.assertIsNone(note)

    @scheduler_host(20)
    def test_parallel_bootstrap_preserves_failure_barriers(self):
        failures = {}
        for jobs, mode in itertools.product((1, 20), ("root", "generated-c", "abi", "negative", "timeout", "tampered-input")):
            with self.subTest(jobs=jobs, mode=mode):
                self.work = self.root / (str(jobs) + "-" + mode)
                self.work.mkdir()
                self.events = []
                self.expected_workers = jobs
                self.rejected_root = None
                self.different_c = mode == "generated-c"
                self.abi_stdout = "" if mode == "abi" else bootstrap.ABI_STDOUT
                self.bad_stdout = "unexpected\n" if mode == "negative" else ""
                self.bad_status = "timeout" if mode == "timeout" else "ok"
                snapshot = self.fixture()
                snapshot["config"]["jobs"] = jobs
                write_json_atomic(self.work / "inputs.json", snapshot)
                if mode == "root":
                    self.rejected_root = snapshot["selected"]["roots"][-1]
                if mode == "tampered-input":
                    (self.work / "o/compiler/backend.ouro").write_text("changed after freeze")
                with patch.object(bootstrap, "run_limited", side_effect=self.fake_run), self.assertRaises(RuntimeError):
                    bootstrap.chain(self.work, snapshot, build)
                report = json.loads((self.work / "report.json").read_text())
                failure = report["failure"].replace(str(self.work), "WORK")
                if jobs == 1:
                    failures[mode] = failure
                else:
                    self.assertEqual(failure, failures[mode])
                self.assertFalse(report["pass"])
                if mode in {"root", "abi"}:
                    stage = "p1" if mode == "root" else "p2"
                    self.assertEqual(report["phases"][-1]["phase"], stage)
                    binary = str(self.work / "out" / stage / "ouro1")
                    self.assertFalse(any(binary in argv for argv, _root in self.events))
                if mode == "tampered-input":
                    self.assertEqual(self.events, [])

    def overlapped_fixture(self):
        self.expected_workers = 2
        snapshot = self.fixture()
        snapshot["config"]["jobs"] = 2
        write_json_atomic(self.work / "inputs.json", snapshot)
        return snapshot

    @scheduler_host(2)
    def test_stages_generate_after_checks_and_share_budget_with_abi(self):
        snapshot = self.overlapped_fixture()
        binaries = {phase: str(self.work / "out" / phase / "ouro1") for phase in ("bridge", "p1", "p2")}
        binaries["c0"] = str(self.work / "out/c0/c/ouro1")
        law = str(self.work / "out/p2" / ("abi.exe" if os.name == "nt" else "abi"))
        paired_builds = threading.Barrier(2, timeout=5)
        clock, lock, spans = itertools.count(), threading.Lock(), []

        def observed(argv, **options):
            with lock:
                begin = next(clock)
            if "worker" in argv:
                name = argv[argv.index("--phase") + 1] + "/" + argv[argv.index("--action") + 1]
                if name in {"p2/frontend", "p2/abi-build"}:
                    self.assertEqual(options["env"]["OURO_JOBS"], "1")
                    self.assertNotIn("stdin_fd", options)
                    paired_builds.wait()
            result = self.fake_run(argv, **options)
            with lock:
                spans.append((list(argv), begin, next(clock)))
            return result

        with patch.object(bootstrap, "run_limited", side_effect=observed):
            report = bootstrap.chain(self.work, snapshot, build)
        self.assertTrue(report["pass"])
        self.assertEqual(report["peak_commands"], 2)
        self.assertEqual(report["peak_allocated_workers"], 2)
        self.assertEqual([phase.get("overlap") for phase in report["phases"]], [None, False, False, True])

        def begins(selected):
            return [begin for argv, begin, _end in spans if selected(argv)]

        def ends(selected):
            return [end for argv, _begin, end in spans if selected(argv)]

        def stage_command(stage, producer):
            return lambda argv: (producer in argv or (argv == [law] and stage == "p2")
                                 or ("worker" in argv and argv[argv.index("--phase") + 1] == stage))

        for stage, producer in (("bridge", "c0"), ("p1", "bridge"), ("p2", "p1")):
            with self.subTest(stage=stage):
                used = begins(lambda argv, binary=binaries[stage]: binary in argv)
                self.assertTrue(used)
                self.assertGreater(min(used), max(ends(stage_command(stage, binaries[producer]))))
        for stage, producer in (("p1", "bridge"), ("p2", "p1")):
            with self.subTest(stage=stage):
                generated = begins(lambda argv, stage=stage:
                                   "worker" in argv and argv[argv.index("--phase") + 1] == stage)
                checked = ends(lambda argv, binary=binaries[producer]: argv[0] == binary and argv[1] == "check")
                self.assertGreater(min(generated), max(checked))
        self.assertGreater(min(begins(lambda argv: argv == [law])),
                           max(ends(lambda argv: argv[0] == binaries["p1"] and argv[1] == "check")
                               + ends(lambda argv: "abi-build" in argv)))

    @scheduler_host(2)
    def test_p2_active_frontend_queue_takes_the_abi_slot_after_laws(self):
        snapshot = self.overlapped_fixture()
        snapshot["memory_budget_mib"] = 7168
        write_json_atomic(self.work / "inputs.json", snapshot)
        first_started, second_started = threading.Event(), threading.Event()
        laws_returned = threading.Event()
        lock, active, peaks = threading.Lock(), set(), []

        @contextmanager
        def operation(name):
            argv = [sys.executable, "-c", "import sys\nsys.exit(sys.stdin.buffer.read(1) != b'1')"]
            with subprocess.Popen(argv, stdin=subprocess.PIPE) as child:
                self.assertIsNone(child.poll())
                with lock:
                    active.add(name)
                    peaks.append(len(active))
                try:
                    yield
                finally:
                    try:
                        child.communicate(b"1", timeout=5)
                    finally:
                        if child.poll() is None:
                            child.kill()
                    with lock:
                        active.remove(name)
                self.assertEqual(child.returncode, 0)

        def emit(name):
            with operation(name):
                if name == "first":
                    first_started.set()
                    self.assertTrue(second_started.wait(5))
                else:
                    with lock:
                        self.assertEqual(active, {"first", "second"})
                    self.assertTrue(laws_returned.is_set())
                    second_started.set()
            return name

        def observed(argv, **options):
            if "stdin_fd" in options:
                self.assertEqual(options["env"]["OURO_JOBS"], "2")
                self.assertEqual(options["env"][MEMORY_ENV], "4096")
                rows = _emit_units(["first", "second"], 2, emit, lambda: os.read(options["stdin_fd"], 1))
                self.assertCountEqual(rows, ["first", "second"])
            if "abi-build" in argv or len(argv) == 1:
                with operation("abi"):
                    self.assertTrue(first_started.wait(5))
                    self.assertFalse(second_started.is_set())
                    result = self.fake_run(argv, **options)
                if len(argv) == 1:
                    laws_returned.set()
                return result
            return self.fake_run(argv, **options)

        with patch.object(bootstrap, "run_limited", side_effect=observed):
            report = bootstrap.chain(self.work, snapshot, build)
        self.assertEqual(max(peaks), 2)
        self.assertEqual(report["peak_allocated_workers"], 2)
        p2 = report["phases"][-1]
        commands = {row["label"]: row for row in p2["commands"]}
        self.assertLessEqual(commands["abi-laws"]["finished_s"], p2["frontend_slot_released_s"])
        self.assertLess(p2["frontend_slot_released_s"], commands["frontend"]["finished_s"])
        self.assertEqual(commands["frontend"]["workers"], 1)

    @scheduler_host(2)
    def test_p2_abi_law_failure_closes_the_frontend_slot_before_join(self):
        snapshot = self.overlapped_fixture()
        snapshot["memory_budget_mib"] = 7168
        write_json_atomic(self.work / "inputs.json", snapshot)
        self.abi_stdout = "wrong ABI protocol\n"
        reading, closed = threading.Event(), threading.Event()
        tokens = []

        def observed(argv, **options):
            if "stdin_fd" in options:
                def read_grant():
                    reading.set()
                    tokens.append(os.read(options["stdin_fd"], 1))
                    closed.set()

                reader = threading.Thread(target=read_grant, daemon=True)
                reader.start()
                self.assertTrue(closed.wait(5))
                reader.join()
                return RunResult("ok", 1, "", "frontend slot closed", 0.1, 0, list(argv))
            if "abi-build" in argv:
                self.assertTrue(reading.wait(5))
            return self.fake_run(argv, **options)

        with patch.object(bootstrap, "run_limited", side_effect=observed), self.assertRaisesRegex(RuntimeError, "ABI laws"):
            bootstrap.chain(self.work, snapshot, build)
        self.assertEqual(tokens, [b""])
        p2 = json.loads((self.work / "report.json").read_text())["phases"][-1]
        self.assertNotIn("frontend_slot_released_s", p2)
        self.assertFalse(p2["pass"])
        self.assertFalse((self.work / "out/p2/ouro1").exists())

    @scheduler_host(2)
    def test_check_failure_does_not_start_generation(self):
        snapshot = self.overlapped_fixture()
        self.rejected_root = snapshot["selected"]["roots"][-1]
        def observed(argv, **options):
            if "worker" in argv and argv[argv.index("--phase") + 1] == "p1" and "frontend" in argv:
                self.fail("P1 generation started before the strict checks passed")
            return self.fake_run(argv, **options)

        with patch.object(bootstrap, "run_limited", side_effect=observed):
            with self.assertRaisesRegex(RuntimeError, "p1/check-14"):
                bootstrap.chain(self.work, snapshot, build)
        report = json.loads((self.work / "report.json").read_text())
        stage = report["phases"][-1]
        self.assertFalse(report["pass"])
        self.assertEqual(stage["phase"], "p1")
        self.assertEqual([row["label"] for row in stage["commands"]], [f"check-{index:02}" for index in range(15)])
        self.assertFalse((self.work / "out/p1/ouro1").exists())
        p1 = str(self.work / "out/p1/ouro1")
        self.assertFalse(any(p1 in argv for argv, _root in self.events))

    def test_stage_lanes_share_the_allocated_cpu_and_memory(self):
        with patch("repo_support.available_memory_mb", return_value=17000):
            self.assertIsNone(bootstrap.stage_lanes(1, 8192))
            self.assertIsNone(bootstrap.stage_lanes(20, 4096))
            allocations = bootstrap.stage_lanes(20, 8192)
            self.assertIsNotNone(allocations)
            self.assertEqual(sum(lease.jobs for lease in allocations), 20)
            self.assertEqual(sum(lease.memory_mib for lease in allocations), 8192)
            for lease, estimate, expected in zip(allocations, (512, 1024), (3, 2), strict=True):
                count, planned, _note = bootstrap.bootstrap_resources(lease.jobs, worker_memory_mib=estimate,
                                                                      memory_budget_mib=lease.memory_mib)
                self.assertEqual(count, expected)
                self.assertLessEqual(planned, lease.memory_mib)
        for invalid in ("0", "409", "bad"):
            with self.subTest(memory=invalid), patch.dict(os.environ, {MEMORY_ENV: invalid}):
                with self.assertRaisesRegex((RuntimeError, ValueError), MEMORY_ENV):
                    bootstrap.allocated_memory()

    def test_worker_actions_receive_the_same_bounded_budget(self):
        from types import SimpleNamespace
        from unittest.mock import Mock

        for index, (requested, expected, cpus) in enumerate(((1, 1, 8), (2, 2, 8), (10, 8, 8),
                                                           (19, 19, 20), ("auto", 20, 20), ("auto", 1, 1))):
            self.work = self.root / ("dispatch-" + str(index))
            self.work.mkdir()
            snapshot = self.fixture(pipeline=True)
            with scheduler_host(cpus), patch.object(build.os, "cpu_count", return_value=cpus):
                snapshot["config"]["jobs"] = bootstrap.bootstrap_workers({"jobs": requested}, build)
            write_json_atomic(self.work / "inputs.json", snapshot)
            for action, phase in (("c0", "c0"), ("frontend", "bridge"), ("frontend", "p1"),
                                  ("frontend", "p2"), ("link", "p1"), ("abi-build", "p2")):
                with self.subTest(jobs=requested, action=action, phase=phase):
                    out = self.work / "out" / phase
                    out.mkdir(parents=True, exist_ok=True)
                    if action == "link":
                        units = snapshot["selected"]["unit_graph"]["compiler/backend.ouro"]
                        (out / "backend_u.c").write_text(bootstrap_backend_fixture(units, scoped=False), encoding="utf-8")
                    worker_root = (self.work / snapshot["roots"][phase]).resolve()
                    stage = SimpleNamespace(build_config=Mock(return_value=SimpleNamespace()),
                                            build_stage_binary=Mock(return_value={}))
                    build_abi = Mock(return_value={})
                    native_worker = SimpleNamespace(_build_bootstrap_abi_tool=build_abi,
                                                    BootstrapAbiEmission=native.BootstrapAbiEmission)
                    checked_c = phase == "p2" and action in {"frontend", "abi-build"}
                    args = SimpleNamespace(snapshot=self.work / "inputs.json", phase=phase, action=action,
                                           producer=self.root / "producer", checked_c_sha256="1" * 64 if checked_c else None,
                                           producer_sha256="2" * 64 if checked_c else None)
                    with scheduler_host(cpus), patch.object(build.os, "cpu_count", side_effect=AssertionError("worker re-resolved auto jobs")), \
                         patch.dict("sys.modules", {"ouro_build": build, "stage_loop": stage, "native_tool_build": native_worker}), \
                         patch.object(bootstrap, "ROOT", worker_root), \
                         patch.object(bootstrap.threading, "stack_size"), \
                         patch.object(build, "build_c") as compile_c, \
                         patch.object(bootstrap.frontend, "ROOT", worker_root), \
                         patch.object(bootstrap.frontend, "regenerate") as emit:
                        bootstrap.worker(args)
                    if action == "c0":
                        values = compile_c.call_args.args[0].values
                    elif action == "frontend":
                        self.assertEqual(emit.call_args.kwargs["jobs"], expected)
                        self.assertFalse(emit.call_args.kwargs["cache_enabled"])
                        self.assertEqual(emit.call_args.kwargs["historical_bridge"], phase == "bridge")
                        expected_pipeline = None
                        if phase == "p2":
                            pipeline = bootstrap.PIPELINE_ROOT
                            expected_pipeline = bootstrap.frontend.CheckedPipelineEmission(
                                out / "check-13.stdout", "1" * 64, "2" * 64,
                                ((pipeline, snapshot["inputs"][f"o/{pipeline}"]),), bootstrap.FUEL)
                        self.assertEqual(emit.call_args.kwargs["checked_pipeline"], expected_pipeline)
                        continue
                    elif action == "link":
                        self.assertEqual(stage.build_stage_binary.call_args.args[3], 1)
                        config = stage.build_stage_binary.call_args.args[4]
                        self.assertFalse(config.cache_enabled)
                        values = config.build_cfg.values
                    else:
                        law_args, evidence = build_abi.call_args.args
                        values = vars(law_args)
                        self.assertEqual(evidence, native.BootstrapAbiEmission(
                            self.work / f"out/p2/{bootstrap.ABI_CHECK_LABEL}.stdout", "1" * 64, "2" * 64,
                            ((bootstrap.ABI_ROOT, snapshot["inputs"][f"o/{bootstrap.ABI_ROOT}"]),), int(bootstrap.FUEL)))
                    self.assertEqual(values["jobs"], expected)
                    self.assertFalse(values["cache_enabled"])
                    self.assertEqual(values["ccache"], "disabled")

    def test_darwin_reproducible_link_replaces_stale_stamp_without_clobbering_on_failure(self):
        cfg = build.ResolvedConfig({**build.DEFAULTS, "reproducible": True, "verbosity": "quiet"}, {})
        obj = self.root / "main.o"
        obj.write_bytes(b"object fixture")
        output = self.root / "first" / "ouro1"
        output.parent.mkdir()
        output.write_bytes(b"old signed image")
        stamp = output.with_name("ouro1.cmdhash")
        cc, cc_id = "cc", "signed-link-fixture"
        flags = ["-Wl,-stack_size,0x10000000"]
        command = [cc, *build.profile_cflags(cfg), *flags, "-o", str(output), str(obj)]
        write_json_atomic(stamp, {"kind": "ouro.c-link.v2", "target": "signed-link", "output": build.rel(output),
            "command_hash": build.command_hash(command, cc_id), "command": command, "compiler_id": cc_id,
            "objects": {build.path_key(obj): sha256_file(obj)}, "output_sha256": sha256_file(output),
            "bytes": output.stat().st_size})
        old_stamp = stamp.read_bytes()
        targets = []

        def fake_link(argv, **_kwargs):
            path = Path(argv[argv.index("-o") + 1])
            targets.append(path)
            path.write_bytes(b"signed basename: " + path.name.encode("ascii"))
            return subprocess.CompletedProcess(argv, 7 if len(targets) == 1 else 0)

        second = self.root / "second" / "ouro1"
        with (patch.object(build.sys, "platform", "darwin"), patch.object(build, "host_link_flags", return_value=flags),
              patch.object(build.subprocess, "run", side_effect=fake_link)):
            with self.assertRaisesRegex(SystemExit, "^7$"):
                build.link_c_objects(cfg, cc, cc_id, "signed-link", [obj], output, ())
            self.assertEqual(output.read_bytes(), b"old signed image")
            self.assertEqual(stamp.read_bytes(), old_stamp)
            first = build.link_c_objects(cfg, cc, cc_id, "signed-link", [obj], output, ())
            self.assertEqual((first["cache"], first["reason"]), ("miss", "stamp-command"))
            independent = build.link_c_objects(cfg, cc, cc_id, "signed-link", [obj], second, ())
            warm = build.link_c_objects(cfg, cc, cc_id, "signed-link", [obj], output, ())
            self.assertEqual((independent["cache"], warm["cache"]), ("miss", "hit"))
            installed = output.with_name("installed-compiler")
            shutil.copyfile(output, installed)
            self.assertEqual(build.link_stamp_digest(installed, stamp, build.command_hash(command, cc_id), [obj],
                expected_stamp_fields=build.link_stamp_fields(cfg, output)), (first["output_sha256"], "hit"))

        self.assertEqual(output.read_bytes(), b"signed basename: ouro1")
        self.assertEqual(first["output_sha256"], independent["output_sha256"])
        self.assertEqual(first["output_sha256"], warm["output_sha256"])
        self.assertEqual(json.loads(stamp.read_bytes())["linked_basename"], "ouro1")
        self.assertEqual([path.name for path in targets], ["ouro1"] * 3)
        self.assertEqual([path.parent.parent for path in targets], [output.parent, output.parent, second.parent])
        self.assertEqual(len({path.parent for path in targets}), 3)
        self.assertTrue(all(not path.parent.exists() for path in targets))

    @unittest.skipUnless(sys.platform == "darwin" and os.uname().machine == "arm64", "requires Darwin arm64 signing")
    def test_darwin_reproducible_links_same_signed_bytes(self):
        cfg = build.ResolvedConfig({**build.DEFAULTS, "reproducible": True, "verbosity": "quiet"}, {})
        source, obj = self.root / "main.c", self.root / "main.o"
        source.write_text("int main(void) { return 0; }\n", encoding="ascii")
        cc, location = build.locate_cc(cfg)
        cc_id = build.compiler_id(cc, location=location)
        subprocess.run([*build.cc_invocation(cc), "-c", str(source), "-o", str(obj)],
                       check=True, capture_output=True, timeout=30)

        digests = []
        for directory in ("first", "second"):
            output = self.root / directory / "ouro1"
            report = build.link_c_objects(cfg, cc, cc_id, "signed-link", [obj], output, ())
            self.assertEqual(report["cache"], "miss")
            subprocess.run(["/usr/bin/codesign", "--verify", "--strict", str(output)],
                           check=True, capture_output=True, timeout=30)
            digests.append(sha256_file(output))
        self.assertEqual(digests[0], digests[1])

    @unittest.skipUnless(os.name == "nt", "requires Windows MinGW linking")
    def test_windows_reproducible_links_preserve_source_date_epoch(self):
        cfg = build.ResolvedConfig({**build.DEFAULTS, "cc": "gcc", "reproducible": True, "verbosity": "quiet"}, {})
        source, obj = self.root / "main.c", self.root / "main.o"
        source.write_text("int main(void) { return 0; }\n", encoding="ascii")
        cc, location = build.locate_cc(cfg)
        cc_id = build.compiler_id(cc, location=location)
        first = self.root / "first" / "ouro1"
        second = self.root / "second" / "ouro1"
        stamp = first.with_suffix(".cmdhash")

        def link(output, config=cfg):
            return build.link_c_objects(config, cc, cc_id, "pe-link", [obj], output, ())

        def timestamp(output):
            image = output.read_bytes()
            self.assertEqual(image[:2], b"MZ")
            header = int.from_bytes(image[0x3c:0x40], "little")
            self.assertEqual(image[header:header + 4], b"PE\0\0")
            return int.from_bytes(image[header + 8:header + 12], "little")

        with patch.dict(os.environ):
            os.environ.pop("SOURCE_DATE_EPOCH", None)
            subprocess.run([*build.cc_invocation(cc), "-c", str(source), "-o", str(obj)],
                           check=True, capture_output=True, timeout=10)
            default = link(first)
            self.assertEqual(default["cache"], "miss")
            self.assertEqual(timestamp(first), 0)
            self.assertEqual(link(second)["cache"], "miss")
            self.assertEqual(timestamp(second), 0)
            self.assertEqual(sha256_file(first), sha256_file(second))

            epoch_a, epoch_b = "1710000000", "1720000000"
            os.environ["SOURCE_DATE_EPOCH"] = epoch_a
            explicit_a = link(first)
            self.assertEqual(explicit_a["cache"], "miss")
            self.assertEqual(timestamp(first), int(epoch_a))
            self.assertEqual(link(first)["cache"], "hit")
            receipt_a = json.loads(stamp.read_bytes())
            self.assertEqual(receipt_a["source_date_epoch"], epoch_a)

            os.environ["SOURCE_DATE_EPOCH"] = epoch_b
            explicit_b = link(first)
            self.assertEqual((explicit_b["cache"], explicit_b["reason"]), ("miss", "stamp-command"))
            self.assertEqual(timestamp(first), int(epoch_b))
            self.assertEqual(len({result["output_sha256"] for result in (default, explicit_a, explicit_b)}), 3)
            legacy = json.loads(stamp.read_bytes())
            self.assertEqual(legacy["command_hash"], receipt_a["command_hash"])
            self.assertEqual(legacy.pop("source_date_epoch"), epoch_b)
            write_json_atomic(stamp, legacy)

            os.environ["SOURCE_DATE_EPOCH"] = epoch_a
            restored = link(first)
            self.assertEqual((restored["cache"], restored["reason"]), ("miss", "stamp-command"))
            self.assertEqual(timestamp(first), int(epoch_a))
            self.assertEqual(restored["output_sha256"], explicit_a["output_sha256"])

            normal = build.ResolvedConfig({**cfg.values, "reproducible": False}, {})
            ordinary = self.root / "ordinary" / "ouro1"
            self.assertEqual(link(ordinary, normal)["cache"], "miss")
            self.assertEqual(timestamp(ordinary), int(epoch_a))
            os.environ.pop("SOURCE_DATE_EPOCH")
            without_epoch = link(ordinary, normal)
            self.assertEqual((without_epoch["cache"], without_epoch["reason"]), ("miss", "stamp-command"))
            self.assertNotIn(timestamp(ordinary), (0, int(epoch_a)))
            old_normal = ordinary.with_suffix(".cmdhash")
            legacy = json.loads(old_normal.read_bytes())
            self.assertIsNone(legacy.pop("source_date_epoch"))
            write_json_atomic(old_normal, legacy)
            self.assertEqual(link(ordinary, normal)["cache"], "hit")

    @scheduler_host(20)
    def test_c0_worker_sets_stack_before_parallel_linux_build(self):
        from types import SimpleNamespace
        from unittest.mock import Mock

        snapshot = self.fixture()
        snapshot["requested_workers"] = 20
        snapshot_path = self.work / "inputs.json"
        write_json_atomic(snapshot_path, snapshot)
        worker_root = (self.work / snapshot["roots"]["c0"]).resolve()
        cases = (("linux", 20, 8 * 1024 * 1024), ("linux", 1, None),
                 ("win32", 20, None), ("darwin", 20, None))

        for platform, jobs, stack_size in cases:
            dispatch = Mock()
            with (self.subTest(platform=platform, jobs=jobs),
                  patch.object(bootstrap, "ROOT", worker_root),
                  patch.object(bootstrap.sys, "platform", platform),
                  patch.dict(os.environ, {JOBS_ENV: str(jobs)}),
                  patch.object(bootstrap.threading, "stack_size", dispatch.stack_size),
                  patch.object(build, "build_c", dispatch.build_c)):
                bootstrap.worker(SimpleNamespace(snapshot=snapshot_path, phase="c0", action="c0",
                                                 producer=None, jobs=jobs))
                expected_calls = ["build_c"] if stack_size is None else ["stack_size", "build_c"]
                self.assertEqual([call[0] for call in dispatch.mock_calls], expected_calls)
                if stack_size is not None:
                    dispatch.stack_size.assert_called_once_with(stack_size)
                self.assertEqual(dispatch.build_c.call_args.args[0].values["jobs"], jobs)

    def test_worker_rejects_foreign_root_and_changed_frozen_inputs(self):
        from types import SimpleNamespace

        snapshot = self.fixture()
        args = SimpleNamespace(snapshot=self.work / "inputs.json", phase="c0", action="c0", producer=None)
        expected_root = (self.work / snapshot["roots"]["c0"]).resolve()
        for mismatch in ("root", "input"):
            with self.subTest(mismatch=mismatch):
                if mismatch == "input":
                    (self.work / "o/compiler/backend.ouro").write_text("changed after freeze")
                worker_root = self.root / "foreign" if mismatch == "root" else expected_root
                with patch.object(bootstrap, "ROOT", worker_root), \
                     patch.object(build, "build_c") as compile_c, \
                     self.assertRaisesRegex(RuntimeError, "worker source root or frozen input mismatch"):
                    bootstrap.worker(args)
                compile_c.assert_not_called()

    def test_abi_build_worker_requires_current_p2(self):
        from types import SimpleNamespace

        snapshot = self.fixture()
        args = SimpleNamespace(snapshot=self.work / "inputs.json", phase="bridge", action="abi-build")
        root = (self.work / snapshot["roots"]["bridge"]).resolve()
        with (patch.object(bootstrap, "ROOT", root), patch.dict("sys.modules", {"native_tool_build": None}),
              self.assertRaisesRegex(RuntimeError, "ABI build requires current P2")):
            bootstrap.worker(args)

    def test_frontend_worker_reuses_import_parsing_across_reads(self):
        from types import SimpleNamespace

        snapshot = self.fixture()
        first, second = snapshot["selected"]["roots"][:2]
        snapshot["selected"]["roots"] = [first, second]
        snapshot["selected"]["unit_graph"][second] = [first, second]
        root = self.work / snapshot["roots"]["p1"]
        source = root / second
        source.write_text(f'import "{Path(first).name}";\n', encoding="utf-8")
        snapshot["inputs"][source.relative_to(self.work).as_posix()] = sha256_file(source)
        args = SimpleNamespace(snapshot=self.work / "inputs.json", phase="p1",
                               action="frontend", producer=self.root / "producer")
        write_json_atomic(args.snapshot, snapshot)

        def capture_inputs(**options):
            graph, digests = bootstrap.frontend.capture_unit_inputs(
                [first, second], parse_bytes=options["parse_bytes"], source_root=root)
            self.assertEqual(graph, {first: [first], second: [first, second]})
            for name in (first, second):
                path = (root / name).relative_to(self.work).as_posix()
                self.assertEqual(digests[name].sha256, snapshot["inputs"][path])

        with patch.object(bootstrap, "ROOT", root.resolve()), \
             patch.object(bootstrap.frontend, "ROOT", root), \
             patch.object(bootstrap.frontend, "import_targets", wraps=bootstrap.frontend.import_targets) as imports, \
             patch.object(bootstrap.frontend.SMC, "quoted_import_targets",
                          wraps=bootstrap.frontend.SMC.quoted_import_targets) as scan, \
             patch.object(bootstrap.frontend, "regenerate", side_effect=capture_inputs) as emit:
            bootstrap.worker(args)

        self.assertEqual([call.args[0] for call in imports.call_args_list], [first, second, first, second])
        self.assertEqual([call.args[1] for call in scan.call_args_list], [first, second])
        emit.assert_called_once()

    def test_frontend_worker_checks_closure_order_before_later_import_errors(self):
        from types import SimpleNamespace

        snapshot = self.fixture()
        first, second, left, right = snapshot["selected"]["roots"][:4]
        snapshot["selected"]["roots"] = [first, second]
        snapshot["selected"]["unit_graph"][first] = [left, right, first]
        snapshot["bridge_graph"] = {first: [right, left, first], second: [second]}
        root = self.work / snapshot["roots"]["bridge"]
        for name, imports in ((first, (Path(left).name, Path(right).name)),
                              (second, ("absent.ouro",))):
            source = root / name
            source.write_text("".join(f'import "{path}";\n' for path in imports), encoding="utf-8")
            snapshot["inputs"][source.relative_to(self.work).as_posix()] = sha256_file(source)
        args = SimpleNamespace(snapshot=self.work / "inputs.json", phase="bridge",
                               action="frontend", producer=self.root / "producer")
        write_json_atomic(args.snapshot, snapshot)
        with patch.object(bootstrap, "ROOT", root.resolve()), \
             patch.object(bootstrap.frontend, "ROOT", root), \
             patch.object(bootstrap.frontend, "regenerate") as emit, \
             self.assertRaisesRegex(RuntimeError, "worker ordered source closure changed"):
            bootstrap.worker(args)

        emit.assert_not_called()

    def test_compaction_preserves_literal_bytes_directives_and_line_boundaries(self):
        literal = '"  -- @entry other\\n\\\"\\\\\t\r\nЮник\u043eд  "'.encode()
        source = (b'  -- ordinary comment with "\r\n\r\n  -- @entry main\r\n'
                  b"def foo'   :  String := " + literal + b'; -- trailing comment\r\n'
                  b"  -- \t@export foo'; @doc docs/build.md\n\n  def main : Nat :=  1;\n")
        expected = (b"-- @entry main\r\ndef foo' : String := " + literal + b";\n"
                    b"-- \t@export foo'; @doc docs/build.md\ndef main : Nat := 1;\n")
        result = compact_source.compact_source(source)
        self.assertEqual(result, expected)
        self.assertEqual(compact_source.compact_source(result), result)
        self.assertLess(len(result), len(source))

    def test_compaction_keeps_token_separators_and_does_not_repair_invalid_bytes(self):
        source = b"  f' -  - g'  : =  x; -- removed\n\tfoo\vbar\xc2\xa0baz\n"
        self.assertEqual(compact_source.compact_source(source), b"f' - - g' : = x;\nfoo\vbar\xc2\xa0baz\n")
        self.assertEqual(compact_source.compact_source(b' -- comment "\n\t'), b"")
        for invalid in (b'"missing', b'"trailing\\', b'"escaped\\"'):
            with self.subTest(source=invalid), self.assertRaisesRegex(ValueError, "unterminated string"):
                compact_source.compact_source(invalid)

    def test_compaction_preserves_grouped_and_aliased_imports(self):
        from selfhost_module_cache import quoted_import_targets
        source = (b'import  "../std/data.ouro", -- first import\n "../std/list.ouro", ;\n'
                  b'import "../std/text.ouro" as Text;\n'
                  b'def fake : String := "import \\\"not-a-module.ouro\\\";";\n')
        original = quoted_import_targets(source.decode(), "compiler/probe.ouro")
        self.assertEqual(original, ["std/data.ouro", "std/list.ouro", "std/text.ouro"])
        self.assertEqual(quoted_import_targets(compact_source.compact_source(source).decode(), "compiler/probe.ouro"), original)

    def test_compaction_preserves_raw_multiline_bytes_and_real_directives(self):
        from selfhost_module_cache import quoted_import_targets

        literal = b'r#"  -- @export fake\nimport "fake.ouro";\\n\n"#'
        source = (b'def text : String := ' + literal + b'; -- trailing\n'
                  b'-- @export real\nimport r#"real.ouro"#;\n')
        compacted = compact_source.compact_source(source)
        self.assertIn(literal, compacted)
        self.assertIn(b'-- @export real\n', compacted)
        self.assertEqual(quoted_import_targets(compacted.decode(), "compiler/probe.ouro"),
                         ["compiler/real.ouro"])
        self.assertEqual(compact_source.compact_source(compacted), compacted)

    def test_compaction_preserves_dedented_multiline_bytes_and_real_directives(self):
        literal = b'"""\r\n  -- @export fake\r\n\r\n  import "fake.ouro"; \\n\r\n  """'
        source = (b'def text : String := ' + literal + b'; -- trailing\n'
                  b'-- @export real\nimport "real.ouro";\n')
        compacted = compact_source.compact_source(source)
        self.assertIn(literal, compacted)
        self.assertIn(b'-- @export real\n', compacted)
        self.assertEqual(compact_source.compact_source(compacted), compacted)

    def test_compaction_rejects_malformed_multiline_delimiters(self):
        for source in (b'"""inline', b'"""\nunfinished'):
            with self.subTest(source=source), self.assertRaisesRegex(
                    ValueError, "multiline string"):
                compact_source.compact_source(source)

    def test_compaction_preserves_byte_literal_and_import_closure(self):
        from selfhost_module_cache import quoted_import_targets

        literal = b'b"-- import \\"fake.ouro\\"; \\x00\\xFF"'
        source = (b'def bytes : List Nat :=  ' + literal + b'; -- trailing\n'
                  b'import "real.ouro";\n')
        compacted = compact_source.compact_source(source)
        self.assertIn(literal, compacted)
        self.assertEqual(quoted_import_targets(compacted.decode(), "compiler/probe.ouro"),
                         ["compiler/real.ouro"])
        self.assertEqual(compact_source.compact_source(compacted), compacted)

    def test_compaction_and_import_scan_preserve_scalar_literals_and_primes(self):
        from selfhost_module_cache import quoted_import_targets

        literals = [b"' '", b"'\\n'", b"'\\''", b"'\"'", b"'\\u{1F600}'",
                    "'é'".encode(), "'€'".encode(), "'😀'".encode()]
        source = (b"def name' : Nat := 1; def sample : Nat := f " + b" ".join(literals)
                  + b"; def primes : Nat := name'; import \"real.ouro\";\n")
        compacted = compact_source.compact_source(source)
        for literal in literals:
            self.assertIn(literal, compacted)
        self.assertIn(b"name'", compacted)
        self.assertEqual(quoted_import_targets(source.decode(), "compiler/probe.ouro"),
                         ["compiler/real.ouro"])
        self.assertEqual(quoted_import_targets(compacted.decode(), "compiler/probe.ouro"),
                         ["compiler/real.ouro"])
        self.assertEqual(compact_source.compact_source(compacted), compacted)

    def test_compaction_rejects_unclosed_raw_literal(self):
        with self.assertRaisesRegex(ValueError, "unterminated raw string"):
            compact_source.compact_source(b'def text : String := r#"unfinished";')

    def test_freeze_shares_checked_helper_bytes_and_rechecks_after_copy(self):
        helper = "Ouro.seal"
        source = self.root / helper
        data = b"pinned\r\n"
        digest = inputs.digest(data)
        for name in (inputs.ARCHIVE, inputs.MANIFEST, inputs.BRIDGE2_ARCHIVE, inputs.BRIDGE2_MANIFEST):
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        selected = {"sources": {helper: digest}, "stage0": {}, "roots": [],
                    "archive_sha256": digest, "manifest_sha256": digest,
                    "bridge2": {inputs.BRIDGE2_ARCHIVE: digest, inputs.BRIDGE2_MANIFEST: digest}}
        manifest = {"stage0": {}, "ordered_roots": [], "ordered_unit_graph": {}}
        cfg = build.ResolvedConfig({**build.DEFAULTS, "jobs": 1, "cache_enabled": False}, {})
        original_open = Path.open

        def check_attempt(attempt, failure):
            with self.subTest(attempt=attempt):
                source.write_bytes(data)
                work = self.work / attempt
                work.mkdir()
                roles = ("o", "historical/c0", "historical/bridge", "historical/next/bridge2")
                copies = [work / role / helper for role in roles]
                events = []

                def observe_open(path, mode="r", *args, **kwargs):
                    if path == source and mode == "rb":
                        events.append("read")
                    if mode == "xb" and path in copies:
                        events.append(path)
                        if path == copies[-1] and attempt == "partial":
                            with original_open(path, "xb") as partial:
                                partial.write(data[:1])
                        if path == copies[-1] and attempt == "source-change":
                            source.write_bytes(b"forged\r\n")
                    return original_open(path, mode, *args, **kwargs)

                with (patch.object(bootstrap, "HISTORICAL_HELPERS", (helper,)),
                      patch.object(inputs, "unpack", return_value=manifest),
                      patch.object(Path, "open", observe_open), failure):
                    bootstrap.freeze(self.root, work, selected, cfg)
                self.assertEqual(events, ["read", "read", *copies] + ([] if attempt == "partial" else ["read"]))
                self.assertEqual([path.read_bytes() for path in copies],
                                 [data] * 3 + [data[:1] if attempt == "partial" else data])
                self.assertEqual((work / "inputs.json").exists(), attempt == "retry")

        check_attempt("partial", self.assertRaises(FileExistsError))
        check_attempt("source-change", self.assertRaisesRegex(RuntimeError, "current source changed"))
        check_attempt("retry", nullcontext())

    def test_current_o_snapshot_is_independent_of_historical_projection(self):
        root = self.root / "repo"
        (root / "compiler/bootstrap").mkdir(parents=True)
        for name in (inputs.MANIFEST, inputs.ARCHIVE):
            shutil.copyfile(inputs.ROOT / name, root / name)
        names = {*bootstrap.HELPERS, "std/prelude.ouro"}
        for name in names:
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('representation Nat := "ouro.nat";\n-- current ' + name + "\n")
        stage0 = {}
        for name in inputs.STAGE0:
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("fixed historical stage0 fixture")
            stage0[name] = sha256_file(path)
        selected = {"sources": {name: sha256_file(root / name) for name in names}, "stage0": stage0,
            "archive_sha256": sha256_file(root / inputs.ARCHIVE), "manifest_sha256": sha256_file(root / inputs.MANIFEST)}
        cfg = build.ResolvedConfig({**build.DEFAULTS, "jobs": "auto"}, {})
        before = (root / "std/prelude.ouro").read_bytes()
        cases = (("original", "auto", 1, 1024, 1),
                 (compact_source.KIND, "auto", 20, 32768, 20),
                 ("original", 19, 20, 32768, 19),
                 ("original", 19, 20, 8192, 5),
                 ("original", "auto", 20, 8192, 5),
                 ("original", 19, 20, 1024, 1),
                 ("original", 19, 20, None, 19))
        for index, (form, requested, cpus, available, expected_workers) in enumerate(cases):
            with self.subTest(source_form=form, jobs=requested, available_mib=available):
                selected["source_form"] = form
                cfg.values["jobs"] = requested
                work = self.work / (form + "-" + str(index))
                work.mkdir()
                with scheduler_host(cpus), patch.object(build.os, "cpu_count", return_value=cpus), \
                     patch("repo_support.available_memory_mb", return_value=available):
                    snapshot = bootstrap.freeze(root, work, selected, cfg)
                self.assertEqual(snapshot["config"]["jobs"], expected_workers)
                self.assertEqual(snapshot["requested_workers"], cpus if requested == "auto" else requested)
                self.assertEqual(json.loads((work / "inputs.json").read_text())["config"]["jobs"], expected_workers)
                self.assertEqual(cfg.values["jobs"], requested)
                self.assertEqual((work / "o/std/prelude.ouro").read_bytes(), before)
                self.assertEqual((root / "std/prelude.ouro").read_bytes(), before)
                self.assertNotEqual((work / "historical/bridge/std/prelude.ouro").read_bytes(), before)
                abi_helper = "scripts/native_tool_build.py"
                self.assertEqual((work / "o" / abi_helper).read_bytes(), (root / abi_helper).read_bytes())
                for role in ("historical/c0", "historical/bridge"):
                    self.assertFalse((work / role / abi_helper).exists())
                self.assertFalse((work / "o/compiler/stage0").exists())
                self.assertEqual(bootstrap.changed_inputs(work, snapshot), [])
                self.assertEqual(snapshot["roots"]["p1"], "o")
                if form == "original":
                    self.assertEqual(snapshot["roots"]["p2"], "o")
                    self.assertIsNone(snapshot["compaction"])
                else:
                    self.assertEqual(snapshot["roots"]["p2"], "compact")
                    compact = work / "compact/std/prelude.ouro"
                    self.assertEqual(compact.read_bytes(), compact_source.compact_source(before))
                    self.assertEqual(snapshot["compaction"]["files"]["std/prelude.ouro"]["compact_sha256"], sha256_file(compact))
                    self.assertEqual(snapshot["inputs"]["compact/std/prelude.ouro"], sha256_file(compact))
                    self.assertFalse((work / "compact/compiler/stage0").exists())
                    for name in bootstrap.HELPERS:
                        self.assertEqual((work / "compact" / name).read_bytes(), (root / name).read_bytes())

    def test_current_key_tracks_content_and_host_inputs_without_using_timestamps(self):
        root = self.root / "key-fixture"
        roots = [source for _tag, _module, source, _file in bootstrap.frontend.FRONTEND_TUS] + ["compiler/backend.ouro"]
        graph = {name: ([name] if name == "std/prelude.ouro" else ["std/prelude.ouro", name])
                 for name in [*roots, *bootstrap.ACCEPTANCE_ROOTS]}
        names = {*bootstrap.HELPERS, *bootstrap.RUNTIME, *inputs.STAGE0, inputs.MANIFEST, inputs.ARCHIVE,
                 "runtime/host-key-extra.h", *(name for units in graph.values() for name in units)}
        for name in names:
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("owned key fixture " + name, encoding="utf-8")
        for name in graph:
            if name != "std/prelude.ouro":
                path = root / name
                spelling = Path(os.path.relpath(root / "std/prelude.ouro", path.parent)).as_posix()
                path.write_bytes(f'-- key fixture\rimport "{spelling}";\r\n'.encode())
        compiler = self.root / "selected-host-cc"
        compiler.write_bytes(b"fixed host C compiler")
        cfg = build.ResolvedConfig(dict(build.DEFAULTS), {})
        with patch.object(build, "locate_cc", return_value=(str(compiler), None)), \
             patch.object(build, "compiler_id", return_value="fixed fixture version"):
            with patch.object(Path, "open", autospec=True, side_effect=Path.open) as reads:
                selected = bootstrap.current_inputs(root, cfg, build)
            self.assertEqual(selected["unit_graph"], graph)
            paths = {root / name for name in graph}
            self.assertCountEqual([call.args[0] for call in reads.call_args_list if call.args[0] in paths],
                                  paths)
            self.assertEqual(selected["sources"]["std/data.ouro"], sha256_file(root / "std/data.ouro"))
            key = hash_json(selected)
            compact = bootstrap.current_inputs(root, cfg, build, compact_sources=True)
            self.assertNotEqual(hash_json(compact), key)
            for name in ("std/prelude.ouro", "std/data.ouro", "runtime/host-key-extra.h", "scripts/bootstrap_compiler.py",
                         "scripts/compact_source.py", "scripts/native_tool_build.py",
                         inputs.STAGE0[0], inputs.MANIFEST, inputs.ARCHIVE):
                with self.subTest(input=name):
                    path = root / name
                    original, timestamp = path.read_bytes(), path.stat()
                    path.write_bytes(original + b" changed without a new timestamp")
                    os.utime(path, ns=(timestamp.st_atime_ns, timestamp.st_mtime_ns))
                    self.assertFalse(bootstrap.current_unchanged(root, selected))
                    self.assertNotEqual(hash_json(bootstrap.current_inputs(root, cfg, build)), key)
                    path.write_bytes(original)
                    self.assertEqual(hash_json(bootstrap.current_inputs(root, cfg, build)), key)
            with patch.dict(os.environ):
                os.environ.pop("CPATH", None)
                absent = bootstrap.current_inputs(root, cfg, build)
                self.assertNotIn("CPATH", absent["environment"])
                os.environ["CPATH"] = ""
                empty = bootstrap.current_inputs(root, cfg, build)
                self.assertEqual(empty["environment"]["CPATH"], "")
                self.assertNotEqual(hash_json(absent), hash_json(empty))
                self.assertNotEqual(bootstrap.historical_key(absent, 1), bootstrap.historical_key(empty, 1))
                with self.assertRaisesRegex(RuntimeError, "selected C toolchain environment changed before publication"):
                    bootstrap.verify_current_inputs(root, absent)
                os.environ["CPATH"] = "bootstrap fixture include environment"
                self.assertNotEqual(hash_json(bootstrap.current_inputs(root, cfg, build)), hash_json(empty))
            compiler.write_bytes(b"changed compiler with identical version output")
            self.assertNotEqual(hash_json(bootstrap.current_inputs(root, cfg, build)), key)

    def test_compact_stage_checks_both_forms_before_emitting_from_compact_sources(self):
        snapshot = self.fixture(compact_sources=True)
        with patch.object(bootstrap, "run_limited", side_effect=self.fake_run):
            report = bootstrap.chain(self.work, snapshot, build)
        expected = set(snapshot["selected"]["roots"]) | set(bootstrap.ACCEPTANCE_ROOTS)
        for form in ("o", "compact"):
            checked = {argv[2] for argv, root in self.events if len(argv) > 2 and argv[1] == "check"
                       and argv[0] == str(self.work / "out/p1/ouro1") and root == self.work / form}
            self.assertEqual(checked, expected)
        checked_c = [(argv[2], root) for argv, root in self.events if argv[-1] == "--emit-c-after-checks"]
        self.assertEqual(checked_c, [(bootstrap.ABI_ROOT, self.work / "compact")])
        emitted = [(argv, root) for argv, root in self.events if "worker" in argv and "p2" in argv
                   and any(action in argv for action in ("frontend", "abi-build", "link"))]
        self.assertEqual(len(emitted), 3)
        self.assertTrue(all(root == self.work / "compact" for _argv, root in emitted))
        self.assertTrue(report["phases"][-1]["all_compact_roots_strictly_checked_before_use"])
        self.assertEqual(set(report["complete_generated_c_comparison"]), {"driver_u.c", "backend_u.c"})
        self.assertTrue(report["pass"])

    def test_abi_checks_and_emits_the_frozen_closure_once(self):
        snapshot = self.fixture()
        units = ["std/prelude.ouro", "std/data.ouro", bootstrap.ABI_ROOT]
        snapshot["selected"]["unit_graph"][bootstrap.ABI_ROOT] = units
        write_json_atomic(self.work / "inputs.json", snapshot)
        with patch.object(bootstrap, "run_limited", side_effect=self.fake_run):
            report = bootstrap.chain(self.work, snapshot, build)

        p2 = report["phases"][-1]
        commands = {command["label"]: command for command in p2["commands"]}
        checked = commands[bootstrap.ABI_CHECK_LABEL]
        self.assertEqual(checked["argv"], [p2["producer"], "check", bootstrap.ABI_ROOT, bootstrap.FUEL,
                                         *(arg for unit in units for arg in ("--unit", unit)), "--emit-c-after-checks"])
        self.assertTrue(checked["checked_c"])
        self.assertEqual((self.work / checked["stdout"]).read_bytes(), self.abi_c.encode())
        self.assertEqual((self.work / checked["stderr"]).read_bytes(), self.abi_c_stderr.encode())
        abi_build = commands["abi-build"]
        preceding = p2["commands"][:p2["commands"].index(checked)]
        self.assertGreaterEqual(checked["started_s"], max(command["finished_s"] for command in preceding))
        self.assertGreaterEqual(abi_build["started_s"], checked["finished_s"])
        self.assertAlmostEqual(abi_build["timeout_s"] + abi_build["started_s"] - checked["started_s"], bootstrap.TIMEOUT_S)
        abi_args = abi_build["argv"]
        self.assertEqual(abi_args[abi_args.index("--checked-c-sha256") + 1], sha256_file(self.work / checked["stdout"]))
        self.assertEqual(abi_args[abi_args.index("--producer-sha256") + 1], p2["producer_sha256"])
        self.assertEqual([argv for argv, _root in self.events if len(argv) > 2 and argv[2] == bootstrap.ABI_ROOT],
                         [checked["argv"]])

    @scheduler_host(2)
    def test_parallel_compact_pipeline_passes_checked_c_to_frontend(self):
        snapshot = self.fixture(compact_sources=True, pipeline=True)
        self.expected_workers = snapshot["config"]["jobs"] = 2
        snapshot["memory_budget_mib"] = 6144
        write_json_atomic(self.work / "inputs.json", snapshot)

        with patch.object(bootstrap, "run_limited", side_effect=self.fake_run):
            report = bootstrap.chain(self.work, snapshot, build)

        self.assertTrue(report["pass"])
        commands = {row["label"]: row for row in report["phases"][-1]["commands"]}
        self.assertFalse(commands["check-13"].get("pipeline_emission"))
        row = commands["check-compact-13"]
        self.assertTrue(row["source_accepted"] and row["checked_c"] and row["pipeline_emission"])
        self.assertEqual((self.work / row["stdout"]).read_bytes(), self.pipeline_c.encode())
        self.assertEqual(row["stdout_sha256"], sha256_file(self.work / row["stdout"]))
        argv = commands["frontend"]["argv"]
        self.assertEqual(argv[argv.index("--checked-c-sha256") + 1], row["stdout_sha256"])
        self.assertEqual(argv[argv.index("--producer-sha256") + 1], report["phases"][-1]["producer_sha256"])
        self.assertLessEqual(row["finished_s"], commands["abi-build"]["started_s"])
        self.assertLessEqual(commands["abi-laws"]["finished_s"], commands["link"]["started_s"])
        self.assertEqual(report["peak_allocated_workers"], 2)

    @scheduler_host(1)
    def test_one_slot_retains_the_pipeline_only_with_memory_for_both_checks(self):
        work = self.work
        pair = 2 * bootstrap.MEMORY_MIB
        physical_minimum = pair + bootstrap.MEMORY_RESERVE_MIB
        cases = ((bootstrap.MEMORY_MIB, physical_minimum, None, False),
                 (pair - 1, physical_minimum, None, False),
                 (pair, physical_minimum - 1, None, False),
                 (pair, physical_minimum, pair - 1, False),
                 (pair, physical_minimum, None, True),
                 (pair, None, None, True),
                 (None, None, None, False))
        for index, (budget, physical, cgroup, retain) in enumerate(cases):
            with self.subTest(budget=budget, physical=physical, cgroup=cgroup):
                self.work = work / str(index)
                self.work.mkdir()
                snapshot = self.fixture(compact_sources=True, pipeline=True)
                snapshot["memory_budget_mib"] = budget
                write_json_atomic(self.work / "inputs.json", snapshot)
                with (patch("repo_support.available_memory_mb", return_value=physical),
                      patch("local_scheduler.cgroup_memory_mib", return_value=cgroup),
                      patch.dict(os.environ, {MEMORY_ENV: str(budget)} if budget is not None else {}),
                      patch.object(bootstrap, "run_limited", side_effect=self.fake_run)):
                    report = bootstrap.chain(self.work, snapshot, build)
                self.assertTrue(report["pass"])
                self.assertEqual(report["peak_allocated_workers"], 1)
                p2 = report["phases"][-1]
                commands = {row["label"]: row for row in p2["commands"]}
                pipeline = commands["check-compact-13"]
                abi = commands[bootstrap.ABI_CHECK_LABEL]
                self.assertTrue(abi["checked_c"])
                self.assertFalse(commands["check-13"].get("pipeline_emission"))
                frontend = commands["frontend"]["argv"]
                if not retain:
                    self.assertFalse(pipeline.get("pipeline_emission"))
                    self.assertNotIn("--checked-c-sha256", frontend)
                    self.assertNotIn("source_check_memory_mib", p2)
                    self.assertEqual(report["parallel_memory_mib"], bootstrap.MEMORY_MIB)
                    self.assertEqual(report["peak_commands"], 1)
                else:
                    self.assertEqual(report["parallel_memory_mib"], pair)
                    self.assertEqual(p2["source_check_memory_mib"], pair)
                    self.assertEqual((pipeline["memory_mib"], abi["memory_mib"]), (bootstrap.MEMORY_MIB,) * 2)
                    self.assertTrue(pipeline["pipeline_emission"] and pipeline["checked_c"])
                    self.assertEqual(frontend[frontend.index("--checked-c-sha256") + 1], pipeline["stdout_sha256"])
                    self.assertLessEqual(pipeline["started_s"], pipeline["worker_wait_started_s"])
                    self.assertLessEqual(pipeline["worker_wait_started_s"], abi["started_s"])
                    self.assertLessEqual(abi["finished_s"], pipeline["worker_wait_finished_s"])
                    self.assertLessEqual(pipeline["worker_wait_finished_s"], pipeline["finished_s"])
                    self.assertEqual(report["peak_commands"], 2)

    @scheduler_host(2)
    def test_pipeline_emission_failure_keeps_abi_precedence(self):
        self.pipeline_code = 17
        self.expected_workers = 2
        for abi_passes in (False, True):
            with self.subTest(abi_passes=abi_passes):
                self.work = self.root / str(abi_passes)
                self.work.mkdir()
                self.abi_stdout = bootstrap.ABI_STDOUT if abi_passes else "invalid laws\n"
                snapshot = self.fixture(pipeline=True)
                snapshot["config"]["jobs"] = 2
                snapshot["memory_budget_mib"] = 6144
                write_json_atomic(self.work / "inputs.json", snapshot)
                failure = r"p2/frontend:.*exit=17" if abi_passes else "ABI laws did not return the exact expected protocol"
                with (patch.object(bootstrap, "run_limited", side_effect=self.fake_run),
                      self.assertRaisesRegex(RuntimeError, failure)):
                    bootstrap.chain(self.work, snapshot, build)
                proof = json.loads((self.work / "report.json").read_text(encoding="utf-8"))
                self.assertFalse(proof["pass"])
                commands = {row["label"]: row for row in proof["phases"][-1]["commands"]}
                self.assertTrue(commands["check-13"]["source_accepted"])
                self.assertFalse(commands["check-13"]["checked_c"])
                self.assertIn("abi-laws", commands)
                self.assertNotIn("frontend", commands)

    def test_checked_c_abi_uses_the_fresh_p1_scoped_backend(self):
        from types import SimpleNamespace

        from ourosmith.report import Report
        from ourosmith.surface.run import SurfaceRunner

        self.scoped_backend = True
        snapshot = self.fixture()
        with patch.object(bootstrap, "run_limited", side_effect=self.fake_run):
            report = bootstrap.chain(self.work, snapshot, build)
        self.assertTrue(report["pass"])
        p1 = self.work / "out/p1/ouro1"
        self.assertEqual([argv[0] for argv, _root in self.events if argv[-1] == "--emit-c-after-checks"],
                         [str(p1)])
        source = self.root / "entry.ouro"
        source.write_text("def main : Nat := Z;\n", encoding="utf-8")
        self.abi_c = self.abi_c.replace("\r\n", "\n")
        surface_report = Report(profile="pr", generator_hash="fixture", seeds=[1], command="checked-emit")

        def run_surface(argv, **options):
            if argv[-1] == "--emit-c":
                return self.checked_backend_emission(argv, **options)
            return RunResult("ok", 0, "", "", 0.01, 1.0, list(argv))

        with (patch("ourosmith.surface.run.environment", return_value={}),
              patch("ourosmith.surface.run.available_memory_mib", return_value=None),
              patch("ourosmith.host.build_config", return_value=SimpleNamespace(get_bool=lambda _key: False)),
              patch("ourosmith.surface.run.run_limited", side_effect=run_surface) as command):
            surface = SurfaceRunner(surface_report, self.root / "surface", [1], overrides={"ouro1": p1})
            surface.cc = "fixture-cc"
            surface.native(source, units=(source,), check_source=True)
        self.assertEqual(command.call_args_list[0].args[0][-1], "--emit-c")
        self.assertEqual(source.with_suffix(".c").read_text(encoding="utf-8"), self.abi_c)

    def test_abi_check_rejects_incomplete_or_dirty_checked_c_protocol(self):
        strict_failure = "strict check did not return clean CHECK_OK for .*compiler_abi_tests"
        cases = (("missing-marker", self.abi_c, "", 0, strict_failure),
                 ("dirty-check", self.abi_c, "bad check output\n" + self.abi_c_stderr, 0, strict_failure),
                 ("duplicate-marker", self.abi_c, self.abi_c_stderr + "CHECK_OK\n", 0, strict_failure),
                 ("missing-c", "", self.abi_c_stderr, 0, "p2/abi-build: checked C emission produced invalid output"),
                 ("emission-failed", self.abi_c, self.abi_c_stderr, 1, "p2/abi-build: nonzero exit=1"),
                 ("emission-crashed", self.abi_c, self.abi_c_stderr, -10, "p2/abi-build: crash exit=-10"))
        for mode, stdout, stderr, returncode, failure in cases:
            with self.subTest(mode=mode):
                self.work = self.root / mode
                self.work.mkdir()
                self.events = []
                snapshot = self.fixture()
                raw = RunBytesResult("ok", returncode, stdout.encode(), stderr.encode(), 0.01, 1.0, [])

                def complete_checked_c(_argv, *, stdin_fd, result=raw, **_options):
                    self.assertEqual(os.read(stdin_fd, 1), b"1")
                    return result

                with patch.object(bootstrap, "run_limited", side_effect=self.fake_run), \
                     patch.object(bootstrap, "run_limited_bytes", side_effect=complete_checked_c), \
                     patch("sys.stderr", new_callable=io.StringIO), self.assertRaisesRegex(RuntimeError, failure):
                    bootstrap.chain(self.work, snapshot, build)
                report = json.loads((self.work / "report.json").read_bytes())
                p2 = report["phases"][-1]
                checked = p2["commands"][-1]
                self.assertFalse(checked["checked_c"])
                self.assertEqual(checked["source_accepted"], failure != strict_failure)
                if checked["source_accepted"]:
                    self.assertIn(f"{failure} in {bootstrap.ABI_CHECK_LABEL} --emit-c-after-checks after CHECK_OK"
                                  f" ({len(raw.stdout)} stdout bytes discarded);", report["failure"])
                self.assertEqual((self.work / checked["stdout"]).read_bytes(), b"")
                self.assertFalse(p2["pass"])
                self.assertFalse(any("worker" in argv and "p2" in argv for argv, _root in self.events))

    def test_native_abi_build_failure_keeps_its_command_label(self):
        snapshot = self.fixture()

        def reject_build(argv, **options):
            if "abi-build" in argv:
                return RunResult("ok", 1, "", "C compiler failed\n", 0.01, 1.0, list(argv))
            return self.fake_run(argv, **options)

        with (patch.object(bootstrap, "run_limited", side_effect=reject_build),
              patch("sys.stderr", new_callable=io.StringIO),
              self.assertRaisesRegex(RuntimeError, "p2/abi-build: nonzero exit=1; see ")):
            bootstrap.chain(self.work, snapshot, build)
        p2 = json.loads((self.work / "report.json").read_bytes())["phases"][-1]
        self.assertEqual(p2["commands"][-1]["label"], "abi-build")

    def test_abi_emission_requires_matching_bytes_producer_and_ordered_sources(self):
        capture = self.work / "checked.c"
        capture.write_bytes(self.abi_c.encode())
        units = ["std/prelude.ouro", bootstrap.ABI_ROOT]
        entries = tuple((name, inputs.digest(name.encode())) for name in units)
        producer = self.root / "producer"
        producer_sha256 = inputs.digest(b"producer fixture")
        evidence = native.BootstrapAbiEmission(capture, sha256_file(capture), producer_sha256, entries, int(bootstrap.FUEL))
        selected = {"entry": bootstrap.ABI_ROOT, "compiler_sha256": producer_sha256, "sources": dict(entries)}
        cfg = build.ResolvedConfig({**build.DEFAULTS, "cache_enabled": False}, {})
        generated = self.work / "generated.c"

        def emit_fixture(argv, *, stdout, **_options):
            stdout.write(capture.read_bytes())
            return subprocess.CompletedProcess(argv, 0)

        def prepare(proof=None, *, enabled=False):
            return native.prepare_emission(producer, units, int(bootstrap.FUEL), generated, cfg, selected,
                                            cache_enabled=enabled, bootstrap_abi=proof)

        with (patch.object(native, "tool_inputs", return_value=(units, selected)),
              patch.object(native, "hook_emission_scopes", side_effect=lambda text, *_args, **_kwargs: text),
              patch.object(native.subprocess, "run", side_effect=emit_fixture) as emit):
            self.assertEqual(prepare(), "miss")
            normal = generated.read_bytes()
            self.assertEqual(prepare(evidence), "miss")
            self.assertEqual(generated.read_bytes(), normal)
            emit.assert_called_once()
            for wrong in (evidence._replace(sha256="0" * 64), evidence._replace(producer_sha256="0" * 64),
                          evidence._replace(units=tuple(reversed(entries))),
                          evidence._replace(units=((units[0], "0" * 64), entries[-1])),
                          evidence._replace(fuel=1)):
                with self.subTest(evidence=wrong), self.assertRaisesRegex(ValueError, "checked bootstrap ABI C"):
                    prepare(wrong)
            with self.assertRaisesRegex(ValueError, "checked bootstrap ABI C"):
                prepare(evidence, enabled=True)
            capture.unlink()
            with self.assertRaises(FileNotFoundError):
                prepare(evidence)
            emit.assert_called_once()

    def test_compact_source_rejection_stops_before_p2_emission(self):
        snapshot = self.fixture(compact_sources=True)
        self.rejected_root = snapshot["selected"]["roots"][-1]
        self.rejected_source_form = "compact"
        with patch.object(bootstrap, "run_limited", side_effect=self.fake_run):
            with self.assertRaisesRegex(RuntimeError, "p2/check-compact-14"):
                bootstrap.chain(self.work, snapshot, build)
        self.assertTrue((self.work / "out/p1/driver_u.c").exists())
        self.assertFalse((self.work / "out/p2/driver_u.c").exists())
        self.assertFalse((self.work / f"out/p2/{bootstrap.ABI_CHECK_LABEL}.stdout").exists())
        self.assertFalse(any(argv[-1] == "--emit-c-after-checks" for argv, _root in self.events))

    def test_compact_generated_c_mismatch_rejects_successor(self):
        snapshot = self.fixture(compact_sources=True)
        self.different_c = True
        with patch.object(bootstrap, "run_limited", side_effect=self.fake_run):
            with self.assertRaisesRegex(RuntimeError, "complete generated frontend/backend C differs"):
                bootstrap.chain(self.work, snapshot, build)
        self.assertFalse(json.loads((self.work / "report.json").read_text())["pass"])

    def test_equal_generated_c_replacement_rejects_successor(self):
        snapshot = self.fixture()
        compare_generated = bootstrap.compare_generated

        def compare_replacement(first, second):
            for directory in (first, second):
                (directory / "driver_u.c").write_bytes(b"replacement generated frontend\n")
            return compare_generated(first, second)

        with patch.object(bootstrap, "run_limited", side_effect=self.fake_run), \
             patch.object(bootstrap, "compare_generated", side_effect=compare_replacement):
            with self.assertRaisesRegex(RuntimeError, r"complete generated C changed after p1: driver_u\.c"):
                bootstrap.chain(self.work, snapshot, build)
        self.assertFalse(json.loads((self.work / "report.json").read_text())["pass"])
        self.assertFalse(any("bootstrap-good.ouro" in argv or "bootstrap-bad.ouro" in argv
                             for argv, _root in self.events))

    def test_compact_input_tampering_stops_before_any_subprocess(self):
        snapshot = self.fixture(compact_sources=True)
        (self.work / "compact/compiler/backend.ouro").write_text("changed after freeze")
        with patch.object(bootstrap, "run_limited", side_effect=self.fake_run):
            with self.assertRaisesRegex(RuntimeError, "frozen bootstrap inputs changed"):
                bootstrap.chain(self.work, snapshot, build)
        self.assertEqual(self.events, [])

    def test_build_flag_selects_compact_bootstrap(self):
        with patch.object(bootstrap, "ensure_current_compiler") as ensure, patch.object(build, "trim_cache"):
            build.main(["build", "--compact-sources", "--verbosity", "quiet"])
        self.assertEqual(ensure.call_args.kwargs, {"compact_sources": True})

    def test_build_writes_only_this_invocations_timing_on_success_and_failure(self):
        destination = self.work / "build-timing.json"
        args = ["build", "--bootstrap-report", str(destination), "--verbosity", "quiet"]
        secret_path = str(self.root / "private-toolchain")
        with (patch.object(build, "cache_build_access", return_value=nullcontext()), patch.object(build, "trim_cache"),
              patch.object(bootstrap, "ensure_current_compiler") as ensure,
              patch.dict(os.environ, {"COMPILER_CACHE_HIT": "false"})):
            self.assertEqual(build.main(args), 0)
            report = json.loads(destination.read_bytes())
            self.assertEqual((report["kind"], report["status"], report["outer_cache_hit"]), ("ouro.compiler-build-timing.v1", "ok", False))
            self.assertEqual(report, ensure.call_args.kwargs["timing"])
            ensure.side_effect = RuntimeError(secret_path)
            with self.assertRaises(SystemExit) as failure:
                build.main(args)
            self.assertEqual(str(failure.exception), secret_path)
            self.assertNotIn(secret_path, destination.read_text(encoding="utf-8"))
            self.assertEqual(json.loads(destination.read_bytes())["status"], "failed")

    def test_last_current_root_rejection_stops_before_p1_emission(self):
        snapshot = self.fixture()
        self.rejected_root = snapshot["selected"]["roots"][-1]
        with patch.object(bootstrap, "run_limited", side_effect=self.fake_run):
            with self.assertRaisesRegex(RuntimeError, "p1/check-14"):
                bootstrap.chain(self.work, snapshot, build)
        p1_frontend = [argv for argv, _root in self.events if "worker" in argv and "p1" in argv and "frontend" in argv]
        self.assertEqual(p1_frontend, [])
        self.assertFalse((self.work / "out/p1/driver_u.c").exists())
        self.assertFalse(json.loads((self.work / "report.json").read_text())["pass"])

    def test_behavior_probes_use_the_complete_frozen_data_closure(self):
        snapshot = self.fixture()
        units = ["std/types.ouro", "std/prelude.ouro", "std/data.ouro"]
        snapshot["selected"]["unit_graph"]["std/data.ouro"] = units
        with patch.object(bootstrap, "run_limited", side_effect=self.fake_run):
            bootstrap.chain(self.work, snapshot, build)
        probes = [argv for argv, _root in self.events
                  if len(argv) > 2 and argv[1] == "check" and argv[2].startswith("bootstrap-")]
        self.assertEqual(len(probes), 2)
        for argv in probes:
            self.assertEqual(argv[4:], [part for unit in [*units, argv[2]] for part in ("--unit", unit)])

    def test_behavior_probes_reject_changes_to_the_current_compiler(self):
        for variant in ("good", "bad"):
            with self.subTest(variant=variant):
                self.work = self.root / ("changed-after-" + variant)
                self.work.mkdir()
                self.events = []
                snapshot = self.fixture()

                def run_then_change_compiler(argv, *, source=f"bootstrap-{variant}.ouro", **options):
                    result = self.fake_run(argv, **options)
                    if argv[1:3] == ["check", source]:
                        binary = Path(argv[0])
                        binary.write_bytes(binary.read_bytes() + b"changed after probe\n")
                    return result

                with patch.object(bootstrap, "run_limited", side_effect=run_then_change_compiler):
                    with self.assertRaisesRegex(RuntimeError, f"current P2 compiler changed after behavior-{variant}"):
                        bootstrap.chain(self.work, snapshot, build)
                report = json.loads((self.work / "report.json").read_text())
                self.assertFalse(report["pass"])
                self.assertNotIn("binary_sha256", report)
                self.assertEqual(report["phases"][-1]["commands"][-1]["label"], f"behavior-{variant}")

    def test_negative_behavior_requires_exact_current_rejection_and_successful_execution(self):
        expected = self.bad_stderr
        protocols = {
            "old-index": ("", expected.replace("det=82", "det=78"), 1, "ok"),
            "maybe-only-index": ("", expected.replace("det=82", "det=80"), 1, "ok"),
            "wrong-index": ("", expected.replace("det=82", "det=83"), 1, "ok"),
            "wrong-declaration": ("", expected.replace("exact_index", "other_index"), 1, "ok"),
            "wrong-location": ("", expected.replace(":7:1", ":1:1"), 1, "ok"),
            "short-underline": ("", expected.replace("^ declaration", " declaration"), 1, "ok"),
            "wrong-code": ("", expected.replace("code=41", "code=40"), 1, "ok"),
            "missing-line": ("", "".join(expected.splitlines(keepends=True)[1:]), 1, "ok"),
            "extra-line": ("", expected + "unexpected diagnostic\n", 1, "ok"),
            "stdout": ("CHECK_FAIL\n", expected, 1, "ok"),
            "accepted": ("", expected, 0, "ok"),
            "other-exit": ("", expected, 2, "ok"),
            "timeout": ("", expected, 1, "timeout"),
        }
        for name, protocol in protocols.items():
            with self.subTest(protocol=name):
                self.work = self.root / ("negative-" + name)
                self.work.mkdir()
                self.bad_stdout, self.bad_stderr, self.bad_returncode, self.bad_status = protocol
                snapshot = self.fixture()
                with patch.object(bootstrap, "run_limited", side_effect=self.fake_run):
                    with self.assertRaises(RuntimeError):
                        bootstrap.chain(self.work, snapshot, build)
                report = json.loads((self.work / "report.json").read_text())
                self.assertFalse(report["pass"])
                self.assertEqual(report["phases"][-1]["commands"][-1]["label"], "behavior-bad")

    def test_complete_frontend_mismatch_rejects_successor(self):
        snapshot = self.fixture()
        self.different_c = True
        with patch.object(bootstrap, "run_limited", side_effect=self.fake_run):
            with self.assertRaisesRegex(RuntimeError, "complete generated frontend/backend C differs"):
                bootstrap.chain(self.work, snapshot, build)
        self.assertTrue((self.work / "out/p1/driver_u.c").exists())
        self.assertTrue((self.work / "out/p2/driver_u.c").exists())
        self.assertFalse(json.loads((self.work / "report.json").read_text())["pass"])

    def test_abi_protocol_matches_ordered_source_laws(self):
        source = (bootstrap.ROOT / bootstrap.ABI_ROOT).read_text(encoding="utf-8")
        laws = source.split("def abi_laws", 1)[1].split("def abi_run", 1)[0]
        names = re.findall(r'\bMkAbiLaw\s*\(?\s*"([^"]+)"', laws)
        self.assertEqual(bootstrap.ABI_STDOUT, "".join(f"PASS {name}\n" for name in names) + "COMPILER_ABI: PASS\n")

    def test_abi_protocol_rejects_missing_extra_duplicate_and_reordered_laws(self):
        lines = bootstrap.ABI_STDOUT.splitlines(keepends=True)
        protocols = {
            "marker-only": lines[-1],
            "missing": "".join(lines[1:]),
            "extra": "".join([*lines[:-1], "PASS unexpected law\n", lines[-1]]),
            "duplicate": "".join([lines[0], *lines]),
            "reordered": "".join([lines[1], lines[0], *lines[2:]]),
        }
        for name, stdout in protocols.items():
            with self.subTest(protocol=name):
                self.work = self.root / ("abi-" + name)
                self.work.mkdir()
                self.abi_stdout = stdout
                snapshot = self.fixture()
                with patch.object(bootstrap, "run_limited", side_effect=self.fake_run):
                    with self.assertRaisesRegex(RuntimeError, "ABI laws did not return the exact expected protocol"):
                        bootstrap.chain(self.work, snapshot, build)
                self.assertFalse((self.work / "out/p2/driver_u.c").exists())
                self.assertFalse(json.loads((self.work / "report.json").read_text())["pass"])

    def test_frozen_input_change_stops_before_any_subprocess(self):
        snapshot = self.fixture()
        (self.work / "o/compiler/backend.ouro").write_text("changed after freeze")
        with patch.object(bootstrap, "run_limited", side_effect=self.fake_run):
            with self.assertRaisesRegex(RuntimeError, "frozen bootstrap inputs changed"):
                bootstrap.chain(self.work, snapshot, build)
        self.assertEqual(self.events, [])

    def test_changed_c_environment_stops_the_next_subprocess(self):
        with patch.dict(os.environ):
            os.environ.pop("CPATH", None)
            snapshot = self.fixture()

            def run_then_change_environment(argv, **options):
                self.assertNotIn("CPATH", options["env"])
                result = self.fake_run(argv, **options)
                os.environ["CPATH"] = ""
                return result

            with (patch.object(bootstrap, "clean_env", return_value={"CPATH": "ambient include environment"}),
                  patch.object(bootstrap, "run_limited", side_effect=run_then_change_environment)):
                with self.assertRaisesRegex(RuntimeError, "selected C toolchain environment changed before frontend"):
                    bootstrap.chain(self.work, snapshot, build)
        self.assertEqual(len(self.events), 1)

    def test_unavailable_native_stack_reserve_stops_before_any_subprocess(self):
        snapshot = self.fixture()
        with patch.object(bootstrap, "configure_native_stack", side_effect=OSError("native stack reserve unavailable")), \
             patch.object(bootstrap, "run_limited", side_effect=self.fake_run):
            with self.assertRaisesRegex(OSError, "native stack reserve unavailable"):
                bootstrap.chain(self.work, snapshot, build)
        self.assertEqual(self.events, [])
        self.assertFalse(json.loads((self.work / "report.json").read_text())["pass"])

    def test_failed_chain_preserves_installed_compiler(self):
        output = self.root / "installed/ouro1"
        output.parent.mkdir()
        output.write_bytes(b"existing compiler must survive failed bootstrap")
        cfg = build.ResolvedConfig({**build.DEFAULTS, "build_dir": str(self.root / "b"),
                                   "c_build_dir": str(output.parent), "cache_enabled": False}, {})
        before = output.read_bytes()
        with patch.object(inputs, "read_bundle", return_value=({}, {})), \
             patch.object(inputs, "verify_stage0"), \
             patch.object(bootstrap, "current_inputs", return_value={"owned": "current inputs"}), \
             patch.object(bootstrap, "freeze", return_value={}), \
             patch.object(bootstrap, "chain", side_effect=RuntimeError("strict source rejected")):
            with self.assertRaisesRegex(RuntimeError, "strict source rejected"):
                bootstrap.ensure_current_compiler(cfg, build, self.root)
        self.assertEqual(output.read_bytes(), before)
        self.assertFalse(output.with_name("ouro1.bootstrap.json").exists())

    def test_changed_report_before_publication_preserves_installed_compiler(self):
        output = self.root / "installed/ouro1"
        output.parent.mkdir()
        receipt = output.with_name("ouro1.bootstrap.json")
        output.write_bytes(b"existing compiler")
        receipt.write_bytes(b"existing compiler receipt")
        cfg = build.ResolvedConfig({**build.DEFAULTS, "build_dir": str(self.root / "b"),
                                   "c_build_dir": str(output.parent), "cache_enabled": False}, {})
        selected = {"owned": "current inputs"}

        def chain_with_stale_report(work, _snapshot, _build, **_options):
            binary = work / "out/p2/ouro1"
            binary.parent.mkdir(parents=True)
            binary.write_bytes(b"successor compiler")
            report = {"binary": "out/p2/ouro1", "binary_sha256": sha256_file(binary), "pass": True}
            write_json_atomic(work / "report.json", {**report, "pass": 1})
            return report

        with (patch.object(bootstrap, "freeze", return_value={}),
              patch.object(bootstrap, "chain", side_effect=chain_with_stale_report),
              patch.object(bootstrap, "verify_current_inputs")):
            with self.assertRaisesRegex(RuntimeError, "current bootstrap report changed before publication"):
                bootstrap.build_current_compiler(cfg, build, self.root, selected,
                                                 historical_cache=None, historical_sha256=None)
        self.assertEqual(output.read_bytes(), b"existing compiler")
        self.assertEqual(receipt.read_bytes(), b"existing compiler receipt")
        self.assertEqual(set(output.parent.iterdir()), {output, receipt})

    def test_cache_rejects_changed_binary_foreign_producer_and_partial_c_comparison(self):
        snapshot = self.fixture()
        with patch.object(bootstrap, "run_limited", side_effect=self.fake_run):
            report = bootstrap.chain(self.work, snapshot, build)
        output = self.root / "installed-compiler"
        shutil.copyfile(self.work / report["binary"], output)
        receipt = self.root / "receipt.json"
        data = {"kind": bootstrap.KIND, "key": snapshot["key"], "selected": snapshot["selected"],
                "work": str(self.work), "binary_sha256": sha256_file(output), "report_sha256": sha256_file(self.work / "report.json")}
        write_json_atomic(receipt, data)
        self.assertTrue(bootstrap.installed_current(output, receipt, snapshot["selected"]))
        valid_binary = output.read_bytes()
        output.write_bytes(b"foreign compiler" * 400)
        forged = {**data, "binary_sha256": sha256_file(output)}
        write_json_atomic(receipt, forged)
        self.assertFalse(bootstrap.installed_current(output, receipt, snapshot["selected"]))
        output.write_bytes(valid_binary)
        partial = copy.deepcopy(report)
        del partial["complete_generated_c_comparison"]["backend_u.c"]
        write_json_atomic(self.work / "report.json", partial)
        write_json_atomic(receipt, {**data, "report_sha256": sha256_file(self.work / "report.json")})
        self.assertFalse(bootstrap.installed_current(output, receipt, snapshot["selected"]))

    def test_cache_requires_boolean_true_report_pass(self):
        output, selected, _archive = self.compiler_artifact_fixture()
        receipt = output.with_name("ouro1.bootstrap.json")
        data = json.loads(receipt.read_text(encoding="utf-8"))
        report_path = Path(data["work"]) / "report.json"
        report = json.loads(report_path.read_text(encoding="utf-8"))
        self.assertTrue(bootstrap.installed_current(output, receipt, selected))
        for name, fields in (
                ("true", {"pass": True}), ("false", {"pass": False}),
                ("zero", {"pass": 0}), ("one", {"pass": 1}),
                ("string", {"pass": "false"}), ("list", {"pass": [False]}),
                ("object", {"pass": {"pass": False}}), ("null", {"pass": None}),
                ("missing", {})):
            with self.subTest(pass_field=name):
                changed_report = copy.deepcopy(report)
                changed_report.pop("pass")
                changed_report.update(fields)
                write_json_atomic(report_path, changed_report)
                write_json_atomic(receipt, {**data, "report_sha256": sha256_file(report_path)})
                self.assertEqual(bootstrap.installed_current(output, receipt, selected),
                                 fields.get("pass") is True)

    def test_installed_cache_hit_reuses_checked_digest_and_reads_all_evidence(self):
        self.scoped_backend = True
        output, selected, _archive = self.compiler_artifact_fixture()
        receipt_path = output.with_name("ouro1.bootstrap.json")
        receipt = json.loads(receipt_path.read_bytes())
        work = Path(receipt["work"])
        checked = [work / "report.json", output, work / "inputs.json"]
        checked.extend(work / "out" / phase / name for name in ("backend_u.c", "driver_u.c")
                       for phase in ("p1", "p2"))
        cfg = build.ResolvedConfig({**build.DEFAULTS, "build_dir": str(output.parent.parent),
                                   "c_build_dir": str(output.parent), "cache_enabled": True}, {})

        with (patch.object(inputs, "read_bundle", return_value=({}, {})),
              patch.object(inputs, "verify_stage0"),
              patch.object(bootstrap, "current_inputs", return_value=selected),
              patch.object(bootstrap, "local_bootstrap_cache", return_value=None),
              patch.object(bootstrap, "build_current_compiler", side_effect=RuntimeError("fixture requires rebuild")) as rebuild,
              patch.object(Path, "open", autospec=True, side_effect=Path.open) as reads):
            timing = bootstrap.build_timing()
            result = bootstrap.ensure_current_compiler(cfg, build, self.root, timing=timing)
            self.assertEqual(result, {"cache": "hit", "binary": str(output),
                                      "binary_sha256": receipt["binary_sha256"]})
            current = timing["current"]
            self.assertEqual((current["cache"], current["source"], current["reason"]), ("hit", "installed", "verified"))
            self.assertEqual((current["input_key"], current["binary_sha256"]), (receipt["key"], receipt["binary_sha256"]))
            self.assertEqual((timing["historical"]["cache"], timing["historical"]["reason"]), ("not_checked", "current_reused"))
            self.assertEqual((timing["build_s"], current["stage_span_s"]), (0, 0))
            self.assertGreater(current["verification_s"], 0)
            self.assertEqual([call.args[0] for call in reads.call_args_list if call.args[0] in checked], checked)
            rebuild.assert_not_called()
            report = work / "report.json"
            original = report.read_bytes()
            report.write_bytes(original.replace(b"\n", b"\r", 1))
            self.assertEqual(json.loads(report.read_bytes()), json.loads(original))
            with self.assertRaisesRegex(RuntimeError, "fixture requires rebuild"):
                invalid = bootstrap.build_timing()
                bootstrap.ensure_current_compiler(cfg, build, self.root, timing=invalid)
            rebuild.assert_called_once()
            self.assertEqual((invalid["current"]["cache"], invalid["current"]["reason"]), ("miss", "evidence_invalid"))

            report.write_bytes(original)
            rebuild.reset_mock()
            evidence = work / "out/p2/backend_u.c"
            saved = evidence.stat()
            data = evidence.read_bytes()
            evidence.write_bytes(bytes([data[0] ^ 1]) + data[1:])
            os.utime(evidence, ns=(saved.st_atime_ns, saved.st_mtime_ns))
            with self.assertRaisesRegex(RuntimeError, "fixture requires rebuild"):
                bootstrap.ensure_current_compiler(cfg, build, self.root)
            rebuild.assert_called_once()

        changed = data.replace(b'return "extract_term_with";', b'return "wrong_export";', 1)
        self.assertNotEqual(changed, data)
        for phase in ("p1", "p2"):
            (work / "out" / phase / "backend_u.c").write_bytes(changed)
        digest = sha256_file(evidence)
        report_data = json.loads(report.read_bytes())
        report_data["complete_generated_c_comparison"]["backend_u.c"] = {"p1_sha256": digest, "p2_sha256": digest}
        write_json_atomic(report, report_data)
        write_json_atomic(receipt_path, {**receipt, "report_sha256": sha256_file(report)})
        self.assertFalse(bootstrap.installed_current(output, receipt_path, selected))

    def test_frontend_flag_is_rejected_without_touching_stage0_or_entering_build(self):
        before = {name: (build.ROOT / name).read_bytes() for name in inputs.STAGE0}
        with patch.object(build, "run_build", side_effect=AssertionError("build entered before argument rejection")):
            for operation in ("build", "rebuild"):
                with self.subTest(operation=operation), self.assertRaises(SystemExit) as error:
                    build.main([operation, "--frontend"])
                self.assertEqual(error.exception.code, 2)
        self.assertEqual({name: (build.ROOT / name).read_bytes() for name in inputs.STAGE0}, before)

    def compiler_artifact_fixture(self):
        self.work = self.root / "_build/bootstrap/artifact-contract"
        self.work.mkdir(parents=True)
        snapshot = self.fixture()
        with patch.object(bootstrap, "run_limited", side_effect=self.fake_run):
            report = bootstrap.chain(self.work, snapshot, build)
        output = self.root / "_build/c/ouro1"
        output.parent.mkdir(parents=True)
        shutil.copyfile(self.work / report["binary"], output)
        output.chmod(0o755)
        receipt = {"kind": bootstrap.KIND, "key": snapshot["key"], "selected": snapshot["selected"],
                   "work": str(self.work), "binary_sha256": sha256_file(output), "report_sha256": sha256_file(self.work / "report.json")}
        write_json_atomic(output.with_name("ouro1.bootstrap.json"), receipt)
        archive = self.root / "compiler.tar.gz"
        ci_gate.export_compiler(self.root, output, snapshot["selected"], archive)
        return output, snapshot["selected"], archive

    @scheduler_host(2)
    def test_compiler_artifact_key_and_export_use_memory_limited_workers(self):
        snapshot = self.historical_fixture("hosted-cache-key")
        selected = snapshot["selected"]
        cfg = build.ResolvedConfig({**snapshot["config"], "jobs": 2}, {})
        archive = self.root / "host-compiler.tar.gz"
        archive.write_bytes(b"compiler archive fixture")
        digest = "a" * 64
        for budget, workers in ((bootstrap.MEMORY_MIB, 1), (bootstrap.MEMORY_MIB + bootstrap.WORKER_MEMORY_MIB, 2)):
            historical_key = bootstrap.historical_key(selected, workers)
            with (self.subTest(budget=budget), patch.dict(os.environ, {MEMORY_ENV: str(budget)}),
                  patch.object(build, "load_config", return_value=cfg),
                  patch.object(bootstrap, "current_inputs", return_value=selected),
                  patch.object(ci_gate, "export_compiler", return_value=digest) as export,
                  patch.object(ci_gate, "verified_compiler_evidence", return_value=([], digest)) as evidence,
                  patch("sys.stdout", new_callable=io.StringIO) as output):
                self.assertEqual(ci_gate.main(["--compiler-artifact", "key"]), 0)
                self.assertEqual(ci_gate.main(["--compiler-artifact", "history"]), 0)
                export.assert_not_called()
                evidence.assert_called_once_with(ci_gate.ROOT, cfg.path("c_build_dir") / "ouro1", selected, historical_key)
                self.assertEqual(ci_gate.main(["--compiler-artifact", "export", "--artifact", str(archive)]), 0)
                self.assertEqual(output.getvalue().splitlines(), [
                    "key=" + hash_json(selected),
                    "historical_key=" + historical_key,
                    "historical_sha256=" + digest,
                    "sha256=" + sha256_file(archive),
                    "historical_sha256=" + digest,
                ])
                export.assert_called_once_with(ci_gate.ROOT, cfg.path("c_build_dir") / "ouro1", selected, archive,
                                               historical_key=historical_key)

    def test_historical_cache_transport_has_protected_writers(self):
        directory = ci_gate.ROOT / ".github/workflows"
        path = "path: ${{ runner.temp }}/bootstrap-historical/${{ steps.inputs.outputs.historical_key }}.zip"
        prefix = "ouro-bootstrap-historical-v1-${{ runner.os }}-${{ runner.arch }}-${{ steps.inputs.outputs.historical_key }}-"
        key = "key: " + prefix + "${{ github.run_id }}-${{ github.run_attempt }}"
        public = "github.event.repository.visibility == 'public'"
        miss = "steps.compiler-cache.outputs.cache-hit != 'true' && steps.pr-compiler-cache.outputs.verified != 'true'"
        matched = "steps.historical-cache.outputs.cache-matched-key != ''"
        restored = "steps.historical-cache.outcome == 'success'"
        protected = "github.event_name == 'push' && (github.ref == 'refs/heads/main' || github.ref == 'refs/heads/master')"
        content = (directory / "ouro-pr.yml").read_text(encoding="utf-8")
        review = ci_gate.workflow_job(content, "dependency-review")
        self.assertIn("uses: actions/dependency-review-action@", review)
        self.assertEqual(ci_gate.workflow_needs(review), {"paths"})
        for operation in ("actions/cache/", "--compiler-artifact", "scripts/ouro_build.py"):
            self.assertNotIn(operation, review)
        for job in ("host-compiler", "portable-kernel-smoke", "windows-validation"):
            steps = ci_gate.workflow_job(content, job).split("      - name: ")
            historical = [step for step in steps if "bootstrap-historical" in step and "uses: actions/cache/" in step]
            with self.subTest(job=job):
                self.assertEqual(len(historical), 2)
                restore = historical[0]
                self.assertIn("uses: actions/cache/restore@", restore)
                self.assertTrue({path, key} <= {line.strip() for line in restore.splitlines()})
                restore_guards = [public, miss]
                if job == "host-compiler":
                    restore_guards.append("steps.docs-compiler.outputs.verified != 'true'")
                    docs_restore = next(step for step in steps if "id: docs-compiler\n" in step)
                    self.assertLess(steps.index(docs_restore), steps.index(restore))
                self.assertEqual(ci_gate.workflow_field(restore, "if", 8), "${{ " + " && ".join(restore_guards) + " }}")
                self.assertEqual(restore.split("restore-keys: |", 1)[1].strip(), prefix)
                verify = next(step for step in steps if "scripts/ci_historical_cache.py verify" in step)
                build_step = next(step for step in steps if "scripts/ouro_build.py build" in step)
                self.assertIn("if: ${{ " + restored + " && " + matched + " }}", {line.strip() for line in verify.splitlines()})
                self.assertIn("HISTORICAL_KEY: ${{ steps.inputs.outputs.historical_key }}", verify)
                self.assertIn("OURO_BOOTSTRAP_HISTORY_SHA256: ${{ steps.historical-origin.outputs.verified_sha256 }}", build_step)
                self.assertLess(steps.index(restore), steps.index(verify))
                self.assertLess(steps.index(verify), steps.index(build_step))
                save = historical[1]
                self.assertIn("uses: actions/cache/save@", save)
                self.assertIn(path, save)
                self.assertIn("key: ${{ steps.historical-cache.outputs.cache-primary-key }}", save)
                attest = next(step for step in steps if "scripts/ci_historical_cache.py attest" in step)
                publish = next(step for step in steps if "bootstrap-historical/attestation.txt" in step)
                writer = protected
                prepare = "if: ${{ " + protected + " && github.run_attempt == '1' && " + restored + " }}"
                if job in {"portable-kernel-smoke", "windows-validation"}:
                    evidence = next(step for step in steps if "id: checked-history" in step and "--compiler-artifact history" in step)
                    evidence_id = "checked-history"
                    writer = public + " && " + protected
                    self.assertIn("if: ${{ " + writer + " && github.run_attempt == '1' && " + restored + " }}", evidence)
                    self.assertIn("if: ${{ steps.checked-history.outcome == 'success' }}", attest)
                    exact = next(step for step in steps if "id: compiler-cache" in step)
                    if job == "windows-validation":
                        self.assertIn("key: ouro-host-compiler-v1-${{ runner.os }}-${{ runner.arch }}-${{ steps.inputs.outputs.key }}", exact)
                        hardening = next(step for step in steps if "sh scripts/windows_targeted.sh" in step)
                    else:
                        self.assertIn("key: ouro-pr-portable-${{ runner.os }}-${{ runner.arch }}-${{ steps.inputs.outputs.key }}", exact)
                        self.assertIn("python3 -m py_compile ", build_step)
                        hardening = next(step for step in steps if "python3 scripts/kernel_hardening_suite.py --out _build/portable_compiler" in step)
                    self.assertNotIn("        if:", build_step)
                    self.assertNotIn("        if:", hardening)
                    self.assertLessEqual(steps.index(build_step), steps.index(hardening))
                    self.assertLess(steps.index(hardening), steps.index(evidence))
                else:
                    evidence = next(step for step in steps if "id: bundle" in step and "--compiler-artifact export" in step)
                    evidence_id = "bundle"
                    self.assertIn(prepare, attest)
                self.assertIn("HISTORICAL_KEY: ${{ steps.inputs.outputs.historical_key }}", attest)
                self.assertIn("BUILT_HISTORICAL_SHA256: ${{ steps." + evidence_id + ".outputs.historical_sha256 }}", attest)
                publish_if = "if: ${{ " + writer + " && steps.historical-evidence.outputs.name != ''"
                self.assertIn(publish_if + " && steps.historical-evidence.outputs.sha256 != "
                              "steps.historical-origin.outputs.verified_sha256 }}", save)
                self.assertIn(publish_if + " }}", publish)
                self.assertIn("name: ${{ steps.historical-evidence.outputs.name }}", publish)
                self.assertLess(steps.index(build_step), steps.index(evidence))
                self.assertLess(steps.index(evidence), steps.index(attest))
                self.assertLess(steps.index(attest), steps.index(publish))

    def test_pr_compiler_cache_keeps_native_host_checks_blocking(self):
        workflow = (ci_gate.ROOT / ".github/workflows/ouro-pr.yml").read_text(encoding="utf-8")
        action = "uses: ./.github/actions/pr-compiler-cache"
        source_repo = "github.event.pull_request.head.repo.id == github.event.repository.id"
        merge_ref = "github.ref == format('refs/pull/{0}/merge', github.event.pull_request.number)"
        eligible = ("${{ github.event_name == 'pull_request' && " + source_repo + " && " + merge_ref
                    + " && steps.compiler-cache.outputs.cache-hit != 'true' }}")

        def verify(job, native_check):
            steps = job.split("      - name: ")[1:]
            cached = [step for step in steps if action in step]
            self.assertEqual(len(cached), 2)
            restore, seal = cached
            self.assertEqual(ci_gate.workflow_field(restore, "if", 8), eligible, "PR cache scope")
            self.assertEqual(ci_gate.workflow_field(restore, "mode", 10), "restore")
            self.assertEqual(ci_gate.workflow_field(seal, "mode", 10), "save")
            trusted_cache = next(step for step in steps if "id: compiler-cache\n" in step)
            self.assertFalse(ci_gate.workflow_field(trusted_cache, "restore-keys", 10))
            build = next(step for step in steps if "scripts/ouro_build.py build" in step)
            export = next(step for step in steps if "id: pr-bundle\n" in step)
            smoke = next(step for step in steps if native_check in step)
            self.assertFalse(ci_gate.workflow_field(build, "if", 8))
            self.assertFalse(ci_gate.workflow_field(smoke, "if", 8))
            self.assertLess(steps.index(restore), steps.index(build))
            self.assertIn("--compiler-artifact export", export)
            self.assertEqual(ci_gate.workflow_field(export, "if", 8),
                             "${{ steps.pr-compiler-cache.outcome == 'success' && steps.pr-compiler-cache.outputs.verified != 'true' }}")
            self.assertLess(steps.index(build), steps.index(export))
            self.assertLess(steps.index(export), steps.index(smoke))
            self.assertLess(steps.index(smoke), steps.index(seal), "native validation must precede the seal")
            self.assertEqual(ci_gate.workflow_field(seal, "if", 8), "${{ steps.pr-bundle.outcome == 'success' }}")
            self.assertEqual(ci_gate.workflow_field(seal, "compiler-sha256", 10), "${{ steps.pr-bundle.outputs.sha256 }}")
            self.assertEqual(steps[-1], seal)

        for name, command in (("portable-kernel-smoke", "scripts/kernel_hardening_suite.py --out _build/portable_compiler"),
                              ("windows-validation", "sh scripts/windows_targeted.sh")):
            with self.subTest(job=name):
                job = ci_gate.workflow_job(workflow, name)
                verify(job, command)
                header, *steps = job.split("      - name: ")
                restore = next(step for step in steps if action in step and "mode: restore" in step)
                with self.assertRaisesRegex(AssertionError, "PR cache scope"):
                    verify(job.replace(restore, restore.replace(source_repo, "true")), command)
                smoke = next(i for i, step in enumerate(steps) if command in step)
                seal = next(i for i, step in enumerate(steps) if action in step and "mode: save" in step)
                steps.insert(smoke, steps.pop(seal))
                with self.assertRaisesRegex(AssertionError, "native validation must precede the seal"):
                    verify("      - name: ".join([header, *steps]), command)

    def test_linux_cache_marker_names_the_checked_archive_uploaded_for_consumers(self):
        workflow = (ci_gate.ROOT / ".github/workflows/ouro-pr.yml").read_text(encoding="utf-8")
        job = ci_gate.workflow_job(workflow, "host-compiler")
        steps = job.split("      - name: ")[1:]
        restore = next(step for step in steps if "id: pr-compiler-cache\n" in step)
        docs_restore = next(step for step in steps if "id: docs-compiler\n" in step)
        build = next(step for step in steps if "scripts/ouro_build.py build" in step)
        export = next(step for step in steps if "id: bundle\n" in step)
        upload = next(step for step in steps if step.startswith("Upload verified compiler\n"))
        main_seal = next(step for step in steps if step.startswith("Seal main compiler "))
        seal = steps[-1]
        self.assertIn("github.event.pull_request.head.repo.id == github.event.repository.id", ci_gate.workflow_field(restore, "if", 8))
        self.assertEqual(ci_gate.workflow_field(docs_restore, "if", 8),
                         "${{ github.event_name == 'pull_request' && github.event.pull_request.head.repo.id == github.event.repository.id"
                         " && needs.paths.outputs.core == 'false' && needs.paths.outputs.docs == 'true'"
                         " && steps.pr-compiler-cache.outputs.verified != 'true' }}")
        self.assertEqual(ci_gate.workflow_field(docs_restore, "run", 8),
                         'python3 scripts/ci_pr_compiler_cache.py restore-main >> "$GITHUB_OUTPUT"')
        self.assertEqual(ci_gate.workflow_field(build, "if", 8), "${{ steps.docs-compiler.outputs.verified != 'true' }}")
        self.assertLess(steps.index(restore), steps.index(docs_restore))
        self.assertLess(steps.index(docs_restore), steps.index(build))
        self.assertLess(steps.index(build), steps.index(export))
        self.assertLess(steps.index(export), steps.index(upload))
        self.assertLess(steps.index(upload), steps.index(main_seal))
        self.assertLess(steps.index(main_seal), steps.index(seal))
        for step in (export, upload):
            self.assertFalse(ci_gate.workflow_field(step, "if", 8))
        self.assertIn("--compiler-artifact export", export)
        self.assertEqual(ci_gate.workflow_field(upload, "path", 10), "_build/ci/host-compiler.tar.gz")
        self.assertEqual(ci_gate.workflow_field(upload, "name", 10), "host-compiler-${{ github.run_id }}-${{ github.run_attempt }}")
        self.assertEqual(main_seal.splitlines()[0], "Seal main compiler ${{ steps.inputs.outputs.key }}"
                         " ${{ steps.inputs.outputs.historical_key }} ${{ steps.bundle.outputs.sha256 }}")
        self.assertEqual(ci_gate.workflow_field(main_seal, "if", 8),
                         "${{ github.event_name == 'push' && (github.ref == 'refs/heads/main' || github.ref == 'refs/heads/master')"
                         " && github.run_attempt == '1' }}")
        self.assertEqual(ci_gate.workflow_field(seal, "compiler-sha256", 10), "${{ steps.bundle.outputs.sha256 }}")
        self.assertEqual(ci_gate.workflow_field(seal, "mode", 10), "save")
        self.assertEqual(ci_gate.workflow_field(seal, "if", 8),
                         "${{ steps.pr-compiler-cache.outcome == 'success' && steps.pr-compiler-cache.outputs.verified != 'true' }}")

    def test_compiler_export_pins_history_only_from_the_checked_report(self):
        output, selected, archive = self.compiler_artifact_fixture()
        receipt_path = output.with_name("ouro1.bootstrap.json")
        receipt = json.loads(receipt_path.read_bytes())
        report_path = Path(receipt["work"]) / "report.json"
        report = json.loads(report_path.read_bytes())
        key, digest = "a" * 64, "b" * 64
        for history, expected in (
            (None, ""), ({"error": "unavailable"}, ""), ({"key": "c" * 64, "sha256": digest}, ""),
            ({"key": key, "sha256": "invalid"}, ""), ({"key": key, "sha256": digest}, digest),
        ):
            with self.subTest(history=history):
                report["historical_cache"] = history
                write_json_atomic(report_path, report)
                receipt["report_sha256"] = sha256_file(report_path)
                write_json_atomic(receipt_path, receipt)
                self.assertEqual(ci_gate.export_compiler(self.root, output, selected, archive, historical_key=key), expected)
        report["historical_cache"]["sha256"] = "c" * 64
        write_json_atomic(report_path, report)
        with self.assertRaisesRegex(ValueError, "does not match"):
            ci_gate.export_compiler(self.root, output, selected, archive, historical_key=key)

    def test_compiler_artifact_roundtrip_preserves_complete_verification(self):
        output, selected, archive = self.compiler_artifact_fixture()
        with tarfile.open(archive) as bundle:
            paths = [self.root / member.name for member in bundle.getmembers()]
        self.assertEqual(len(paths), 8)
        before = {path: path.read_bytes() for path in paths}
        for path in paths:
            path.unlink()
        ci_gate.import_compiler(self.root, output, selected, archive, sha256_file(archive))
        self.assertEqual({path: path.read_bytes() for path in paths}, before)
        self.assertTrue(bootstrap.installed_current(output, output.with_name("ouro1.bootstrap.json"), selected))
        if os.name != "nt":
            self.assertEqual(output.stat().st_mode & 0o777, 0o755)
        for path in paths:
            with self.subTest(missing=path):
                path.unlink()
                with self.assertRaisesRegex(ValueError, "does not match"):
                    ci_gate.export_compiler(self.root, output, selected, self.root / "invalid.tar.gz")
                path.write_bytes(before[path])

    def test_compiler_artifact_import_reads_the_verified_snapshot(self):
        output, selected, archive = self.compiler_artifact_fixture()
        archive_data = archive.read_bytes()
        digest = sha256_file(archive)
        receipt = output.with_name("ouro1.bootstrap.json")
        receipt_name = receipt.relative_to(self.root).as_posix()
        payloads = {path: path.read_bytes() for path in (output, receipt)}
        open_archive, extract_member = tarfile.open, tarfile.TarFile.extractfile
        replacement = archive.with_suffix(".replacement")
        replacement_data = b"archive replaced after verification"

        def replace_archive(*args, **kwargs):
            if replacement.is_file():
                replacement.replace(archive)
            return open_archive(*args, **kwargs)

        receipt_modes = ((None, False, [True]), (0, False, [False, True]), (None, True, [True, False, True]))
        spool_modes = ((None, 0), (1, 1))
        rollover = tempfile.SpooledTemporaryFile.rollover
        for spool_mode, receipt_mode in itertools.product(spool_modes, receipt_modes):
            spool_limit, expected_rollovers = spool_mode
            receipt_limit, fail_capture, expected_reads = receipt_mode
            with self.subTest(spool_limit=spool_limit, receipt_limit=receipt_limit, fail_capture=fail_capture):
                receipt_reads = []

                def count_receipt_read(bundle, member, *, receipt_reads=receipt_reads, fail_capture=fail_capture):
                    if member.name == receipt_name:
                        receipt_reads.append(bundle.fileobj.tell() <= member.offset_data)
                        if fail_capture and len(receipt_reads) == 1:
                            raise OSError("fixture receipt capture failed")
                    return extract_member(bundle, member)

                archive.write_bytes(archive_data)
                replacement.write_bytes(replacement_data)
                for path in payloads:
                    path.unlink()
                spool_override = (nullcontext() if spool_limit is None
                                  else patch.object(ci_gate, "_COMPILER_ARCHIVE_SPOOL_LIMIT", spool_limit))
                receipt_override = (nullcontext() if receipt_limit is None
                                    else patch.object(ci_gate, "_COMPILER_RECEIPT_CAPTURE_LIMIT", receipt_limit))
                with (spool_override, receipt_override,
                      patch.object(tempfile.SpooledTemporaryFile, "rollover", autospec=True, side_effect=rollover) as roll,
                      patch.object(tarfile, "open", side_effect=replace_archive),
                      patch.object(tarfile.TarFile, "extractfile", count_receipt_read)):
                    ci_gate.import_compiler(self.root, output, selected, archive, digest)
                self.assertEqual(roll.call_count, expected_rollovers)
                self.assertEqual(receipt_reads, expected_reads)
                self.assertEqual(archive.read_bytes(), replacement_data)
                self.assertEqual({path: path.read_bytes() for path in payloads}, payloads)

    def test_compiler_artifact_checks_last_duplicate_receipt_before_inventory(self):
        output, selected, archive = self.compiler_artifact_fixture()
        receipt_name = output.with_name("ouro1.bootstrap.json").relative_to(self.root).as_posix()
        with tarfile.open(archive) as bundle:
            members = [(member, bundle.extractfile(member).read()) for member in bundle.getmembers()]
        receipt = next(member for member, _ in members if member.name == receipt_name)
        invalid_data = b"invalid JSON"
        invalid = copy.copy(receipt)
        invalid.size = len(invalid_data)
        link = copy.copy(receipt)
        link.type, link.size, link.linkname = tarfile.SYMTYPE, 0, "ouro1"
        stale = b"previous compiler"
        output.write_bytes(stale)
        for changed, error in (([(invalid, invalid_data), *members], "missing, duplicate or unexpected files"),
                               ([*members, (invalid, invalid_data)], "Expecting value"),
                               ([*members, (link, b"")], "receipt is not a regular file")):
            with self.subTest(error=error):
                with tarfile.open(archive, "w:gz") as bundle:
                    for member, data in changed:
                        bundle.addfile(member, io.BytesIO(data))
                with self.assertRaisesRegex(ValueError, error):
                    ci_gate.import_compiler(self.root, output, selected, archive, sha256_file(archive))
                self.assertEqual(output.read_bytes(), stale)

    def test_compiler_artifact_rejects_wrong_digest_inputs_and_binary(self):
        output, selected, archive = self.compiler_artifact_fixture()
        before = output.read_bytes()
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            ci_gate.import_compiler(self.root, output, selected, archive, "0" * 64)
        self.assertEqual(output.read_bytes(), before)
        with self.assertRaisesRegex(ValueError, "does not match"):
            ci_gate.import_compiler(self.root, output, {**selected, "changed": True}, archive, sha256_file(archive))
        output.write_bytes(b"foreign binary" * 400)
        with self.assertRaisesRegex(ValueError, "does not match"):
            ci_gate.export_compiler(self.root, output, selected, self.root / "invalid.tar.gz")

    def test_compiler_artifact_rejects_missing_extra_duplicate_links_and_corruption(self):
        output, selected, archive = self.compiler_artifact_fixture()
        with tarfile.open(archive) as bundle:
            members = [(member, bundle.extractfile(member).read()) for member in bundle.getmembers()]
        for mutation in ("missing", "extra", "duplicate", "link", "binary", "outside"):
            with self.subTest(mutation=mutation):
                changed = copy.deepcopy(members)
                if mutation == "missing":
                    changed.pop()
                elif mutation == "extra":
                    changed.append((tarfile.TarInfo("../outside"), b""))
                elif mutation == "duplicate":
                    changed.append(changed[0])
                elif mutation == "link":
                    changed[0][0].type = tarfile.SYMTYPE
                    changed[0][0].linkname = "../outside"
                    changed[0][0].size = 0
                    changed[0] = (changed[0][0], b"")
                elif mutation == "binary":
                    member, data = changed[0]
                    changed[0] = (member, b"x" * len(data))
                else:
                    member, data = changed[1]
                    receipt = json.loads(data)
                    receipt["work"] = str(self.root.parent / "outside")
                    data = json.dumps(receipt).encode()
                    member.size = len(data)
                    changed[1] = (member, data)
                invalid = self.root / "invalid.tar.gz"
                with tarfile.open(invalid, "w:gz") as bundle:
                    for member, data in changed:
                        bundle.addfile(member, io.BytesIO(data))
                with self.assertRaises(ValueError):
                    ci_gate.import_compiler(self.root, output, selected, invalid, sha256_file(invalid))

    def drift_fixture(self):
        output, selected, _archive = self.compiler_artifact_fixture()
        cfg = build.ResolvedConfig({**build.DEFAULTS, "build_dir": str(self.root / "_build"),
                                   "c_build_dir": str(output.parent)}, {})
        return output, selected, cfg

    def emit_drift_frontend(self, argv, raw, **report_overrides):
        out = Path(argv[argv.index("--out") + 1])
        work = Path(argv[argv.index("--work") + 1])
        report = Path(argv[argv.index("--report") + 1])
        self.assertIn("--no-cache", argv)
        self.assertEqual(out.parent, work.parent)
        self.assertEqual(out.parent, report.parent)
        self.assertEqual(list(out.parent.iterdir()), [])
        out.write_bytes(raw)
        write_json_atomic(report, {"gate": "frontend_regen", "pass": True, "cache_enabled": False,
                                   "fast_path": False, "final_cache": "disabled", "output": "updated",
                                   "seed": argv[argv.index("--ouro1") + 1], "work": str(work), "out": str(out),
                                   "output_sha256": sha256_file(out), **report_overrides})
        return out

    def test_stage_loop_reuses_the_checkout_build_module(self):
        import stage_loop

        self.assertIs(stage_loop.OB, build)

    def test_generated_drift_uses_verified_current_pair_and_preserves_historical_seed(self):
        output, selected, cfg = self.drift_fixture()
        references = {name: self.work / "out/p2" / name for name in ("driver_u.c", "backend_u.c")}
        stage0 = tuple(self.root / "compiler/stage0" / name for name in references)
        for path in stage0:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"/* Do not hand-edit; ouro_export_count: historical pinned seed */\n")
        manifest = self.root / "hashes.sha256"
        manifest.write_text("".join(f"{sha256_file(path)} {path.relative_to(self.root).as_posix()}\n" for path in stage0),
                            encoding="utf-8")
        historical = {path: path.read_bytes() for path in stage0}
        work = self.root / "drift"
        stage_work = cfg.path("build_dir") / "stage_loop"

        def regenerate(argv, *, env, log):
            self.assertIn("OURO_REPRODUCIBLE", env)
            self.assertEqual(log.parent, work)
            if "--out" in argv:
                self.assertEqual(Path(argv[argv.index("--ouro1") + 1]), output)
                text = references["driver_u.c"].read_text(encoding="utf-8")
                self.emit_drift_frontend(argv, text.replace("\n", "\r\n").encode("utf-8"))
            else:
                self.assertEqual(argv, ["sh", "scripts/stage_loop.sh"])
                for name, reference in references.items():
                    out = stage_work / "stage2" / name
                    out.parent.mkdir(parents=True, exist_ok=True)
                    text = reference.read_text(encoding="utf-8")
                    out.write_bytes(text.replace("\n", "\r\n").encode("utf-8"))
                write_json_atomic(stage_work / "result.json", {"pass": True, "frontend_eq": True,
                                                               "backend_eq": True, "stages": 2})
            return 0

        with patch.object(drift, "ROOT", self.root), patch.object(drift, "STAGE0", stage0), \
             patch.object(drift, "rel", side_effect=lambda path: path.relative_to(self.root).as_posix()), \
             patch.object(drift, "MANIFEST", manifest), patch.object(build, "load_config", return_value=cfg), \
             patch.object(inputs, "read_bundle", return_value=({}, {})), patch.object(inputs, "verify_stage0") as pinned, \
             patch.object(bootstrap, "current_inputs", return_value=selected), patch.object(drift, "run", side_effect=regenerate):
            self.assertEqual(drift.main(["--mode", "stage-loop", "--work", str(work)]), 0)
        report = json.loads((work / "generated-artifact-drift.json").read_text())
        self.assertTrue(report["pass"])
        self.assertTrue(all(row["pass"] for row in report["details"]["manifest_artifacts"]))
        frontend = report["details"]["frontend_regeneration"]
        frontend_out = self.root / frontend["out"]
        frontend_report = self.root / frontend["report"]
        self.assertEqual(frontend_out.parent.parent, work / "frontend-regenerated")
        self.assertEqual(frontend_out.parent, frontend_report.parent)
        self.assertEqual((frontend_out.name, frontend_report.name), ("driver_u.c", "frontend-regeneration.json"))
        emitted = json.loads(frontend_report.read_text(encoding="utf-8"))
        self.assertEqual(emitted["out"], str(frontend_out))
        self.assertEqual(emitted["output_sha256"], sha256_file(frontend_out))
        comparisons = report["details"]["stage_loop"]["reference_artifact_comparisons"]
        self.assertEqual({row["artifact"] for row in comparisons}, set(references))
        self.assertTrue(all(row["pass"] for row in comparisons))
        self.assertEqual(report["details"]["current_reference"]["sha256"],
                         {name: sha256_file(path) for name, path in references.items()})
        pinned.assert_called_with(self.root, {})
        self.assertEqual({path: path.read_bytes() for path in stage0}, historical)

    def test_generated_drift_reads_one_byte_snapshot_per_comparison(self):
        work = self.root / "drift"
        stage_work = self.root / "stage-loop"
        references = {name: self.root / name for name in ("driver_u.c", "backend_u.c")}
        stage_artifacts = [stage_work / "stage2" / name for name in references]
        raw = b"a\r\nb\rc\0\xff\r"
        normalized = b"a\nb\nc\0\xff\n"
        observed = set(references.values()) | set(stage_artifacts)
        for path in observed:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(normalized if path in references.values() else raw)
        write_json_atomic(stage_work / "result.json", {"pass": True, "frontend_eq": True,
                                                       "backend_eq": True, "stages": 2})
        raw_hash, normalized_hash = sha256_file(stage_artifacts[0]), sha256_file(references["driver_u.c"])
        frontend = None
        opened = []

        def regenerate(argv, **_kwargs):
            nonlocal frontend
            if "--out" in argv:
                frontend = self.emit_drift_frontend(argv, raw)
                observed.add(frontend)
            else:
                self.assertEqual(argv, ["sh", "scripts/stage_loop.sh"])
            return 0

        def open_path(path, mode="r", *args, _open=Path.open, **kwargs):
            if path in observed and mode == "rb":
                opened.append(path)
            return _open(path, mode, *args, **kwargs)

        def read_bytes(path, _read=Path.read_bytes):
            snapshot = _read(path)
            if path == frontend:
                path.write_bytes(b"frontend changed after comparison read")
            return snapshot

        with patch.object(drift, "run", side_effect=regenerate), patch.object(Path, "open", open_path), \
             patch.object(Path, "read_bytes", read_bytes):
            issues, frontend_result = drift.frontend_regen_check({}, work, 1, self.root / "ouro1", references)
            self.assertEqual(issues, [])
            self.assertEqual(opened, [frontend, references["driver_u.c"]])
            self.assertEqual((drift.ROOT / frontend_result["out"]).read_bytes(), raw)
            opened.clear()
            issues, stage_result = drift.stage_loop_check({}, work, stage_work, references)
            self.assertEqual(issues, [])
            self.assertEqual(opened, [stage_artifacts[0], references["driver_u.c"],
                                      stage_artifacts[1], references["backend_u.c"]])
        for record in [frontend_result, *stage_result["reference_artifact_comparisons"]]:
            self.assertEqual(record["regenerated_sha256"], raw_hash)
            self.assertEqual(record["promotion_normalized_sha256"], normalized_hash)
            self.assertEqual(record["reference_sha256"], normalized_hash)
            self.assertEqual(record["reference_promotion_normalized_sha256"], normalized_hash)
        self.assertEqual((frontend_result["bytes"], frontend_result["promotion_normalized_bytes"]),
                         (len(raw), len(normalized)))

    def test_generated_drift_rejects_stale_or_invalid_frontend_evidence(self):
        work = self.root / "drift"
        published = work / "frontend-regenerated"
        previous_work = published / "work"
        previous_work.mkdir(parents=True)
        raw = b"current frontend\n"
        reference = self.root / "reference.c"
        reference.write_bytes(raw)
        previous_out = published / "driver_u.c"
        previous_out.write_bytes(raw)
        previous_report = published / "frontend-regeneration.json"
        write_json_atomic(previous_report, {"pass": True, "fast_path": True, "final_cache": "manifest-hit",
                                            "out": str(previous_out), "output_sha256": sha256_file(previous_out)})
        stale_report = previous_report.read_bytes()
        (previous_work / previous_report.name).write_bytes(stale_report)
        invalid = "missing or invalid frontend regeneration report"
        not_fresh = "frontend regeneration report did not prove fresh uncached output"
        invocation_dirs = set()
        for case, expected_reason in (
            ("stale", invalid),
            ("malformed", invalid),
            ("fast-path", not_fresh),
            ("wrong-work", not_fresh),
            ("wrong-hash", "frontend regeneration output does not match its report"),
        ):
            def regenerate(argv, *, case=case, **_kwargs):
                report = Path(argv[argv.index("--report") + 1])
                self.assertNotIn(report.parent, invocation_dirs)
                self.assertEqual(list(report.parent.iterdir()), [])
                invocation_dirs.add(report.parent)
                if case == "malformed":
                    report.write_text("{", encoding="utf-8")
                elif case == "fast-path":
                    self.emit_drift_frontend(argv, raw, fast_path=True, final_cache="manifest-hit")
                elif case == "wrong-work":
                    self.emit_drift_frontend(argv, raw, work=str(previous_work))
                elif case == "wrong-hash":
                    self.emit_drift_frontend(argv, raw, output_sha256="0" * 64)
                return 0

            with self.subTest(case=case), patch.object(drift, "run", side_effect=regenerate):
                issues, data = drift.frontend_regen_check({}, work, 1, self.root / "ouro1", {"driver_u.c": reference})
                self.assertEqual([issue["reason"] for issue in issues], [expected_reason])
                self.assertNotIn("out", data)
                self.assertNotIn("report", data)
                self.assertNotIn("reference_sha256", data)
        self.assertTrue(all(not directory.exists() for directory in invocation_dirs))
        self.assertEqual(previous_out.read_bytes(), raw)
        self.assertEqual(previous_report.read_bytes(), stale_report)
        self.assertEqual((previous_work / previous_report.name).read_bytes(), stale_report)

    def test_generated_drift_publishes_each_frontend_pair_together(self):
        work = self.root / "drift"
        directory = work / "frontend-regenerated"
        seed = self.root / "ouro1"
        reference = self.root / "reference.c"
        references = {"driver_u.c": reference}
        first_bytes = b"first frontend\n"
        second_bytes = b"second frontend\n"
        reference.write_bytes(first_bytes)

        def regenerate(argv, **_kwargs):
            self.emit_drift_frontend(argv, reference.read_bytes())
            return 0

        with patch.object(drift, "run", side_effect=regenerate):
            issues, first = drift.frontend_regen_check({}, work, 1, seed, references)
            self.assertEqual(issues, [])
            first_out = drift.ROOT / first["out"]
            first_report = drift.ROOT / first["report"]
            first_report_bytes = first_report.read_bytes()
            reference.write_bytes(second_bytes)

            with patch.object(drift.os, "rename", side_effect=PermissionError("cannot publish frontend directory")):
                issues, failed = drift.frontend_regen_check({}, work, 1, seed, references)
            self.assertEqual([issue["reason"] for issue in issues], ["could not publish frontend regeneration"])
            self.assertNotIn("out", failed)
            self.assertNotIn("report", failed)
            self.assertEqual(set(directory.iterdir()), {first_out.parent})
            self.assertEqual(first_out.read_bytes(), first_bytes)
            self.assertEqual(first_report.read_bytes(), first_report_bytes)

            issues, second = drift.frontend_regen_check({}, work, 1, seed, references)
            self.assertEqual(issues, [])

        second_out = drift.ROOT / second["out"]
        second_report = drift.ROOT / second["report"]
        self.assertNotEqual(first_out.parent, second_out.parent)
        self.assertEqual(set(directory.iterdir()), {first_out.parent, second_out.parent})
        for out, report, raw in [(first_out, first_report, first_bytes), (second_out, second_report, second_bytes)]:
            self.assertEqual(out.parent, report.parent)
            self.assertEqual(out.read_bytes(), raw)
            emitted = json.loads(report.read_text(encoding="utf-8"))
            self.assertEqual(Path(emitted["out"]), out)
            self.assertEqual(emitted["output_sha256"], sha256_file(out))

    def test_generated_drift_accepts_equivalent_report_paths(self):
        work = self.root / "drift"
        seed = self.root / "ouro1"
        reference = self.root / "reference.c"
        raw = b"current frontend\n"
        reference.write_bytes(raw)

        def regenerate(argv, **_kwargs):
            paths = {}
            for field, flag in (("seed", "--ouro1"), ("out", "--out"), ("work", "--work")):
                path = Path(argv[argv.index(flag) + 1])
                paths[field] = f"{path.parent.as_posix()}/./{path.name}"
            self.emit_drift_frontend(argv, raw, **paths)
            return 0

        with patch.object(drift, "run", side_effect=regenerate):
            issues, details = drift.frontend_regen_check({}, work, 1, seed, {"driver_u.c": reference})
        self.assertEqual(issues, [])
        self.assertEqual((drift.ROOT / details["out"]).read_bytes(), raw)

    def test_generated_drift_rejects_stale_missing_or_tampered_bootstrap_evidence(self):
        output, selected, cfg = self.drift_fixture()
        receipt = output.with_name("ouro1.bootstrap.json")
        report = self.work / "report.json"
        paths = [output, receipt, report, self.work / "inputs.json",
                 *(self.work / "out" / phase / name for phase in ("p1", "p2") for name in ("driver_u.c", "backend_u.c"))]
        before = {path: path.read_bytes() for path in paths}
        with patch.object(drift, "ROOT", self.root), patch.object(inputs, "read_bundle", return_value=({}, {})), \
             patch.object(inputs, "verify_stage0"), patch.object(bootstrap, "current_inputs", return_value=selected) as current:
            references, actual, digests, identity = drift.current_reference(output, cfg)
            self.assertEqual(actual, selected)
            self.assertEqual(set(references), {"driver_u.c", "backend_u.c"})
            self.assertEqual(digests, {name: sha256_file(path) for name, path in references.items()})
            self.assertEqual(identity, {"binary": sha256_file(output), "receipt": sha256_file(receipt),
                                        "report": sha256_file(report), "inputs": sha256_file(self.work / "inputs.json")})
            for mutation in ("receipt", "stale", "report", "inputs", "missing-p1", "missing-p2", "changed-p2", "partial"):
                with self.subTest(mutation=mutation):
                    if mutation == "stale":
                        current.return_value = {**selected, "foreign": "source identity"}
                    elif mutation == "receipt":
                        receipt.unlink()
                    elif mutation == "report":
                        report.write_bytes(b"unverified report")
                    elif mutation == "inputs":
                        (self.work / "inputs.json").write_bytes(b"changed frozen inputs")
                    elif mutation.startswith("missing-"):
                        (self.work / "out" / mutation.removeprefix("missing-") / "backend_u.c").unlink()
                    elif mutation == "changed-p2":
                        (self.work / "out/p2/driver_u.c").write_bytes(b"changed generated reference")
                    else:
                        data = json.loads(before[report])
                        del data["complete_generated_c_comparison"]["backend_u.c"]
                        write_json_atomic(report, data)
                        evidence = json.loads(before[receipt])
                        evidence["report_sha256"] = sha256_file(report)
                        write_json_atomic(receipt, evidence)
                    with self.assertRaisesRegex(ValueError, "does not match current inputs"):
                        drift.current_reference(output, cfg)
                    for path in paths:
                        path.write_bytes(before[path])
                    current.return_value = selected
            outside = self.root / "outside"
            shutil.copytree(self.work, outside)
            evidence = json.loads(before[receipt])
            evidence["work"] = str(outside)
            write_json_atomic(receipt, evidence)
            self.assertTrue(bootstrap.installed_current(output, receipt, selected))
            with self.assertRaisesRegex(ValueError, "configured bootstrap directory"):
                drift.current_reference(output, cfg)

    def test_generated_drift_rejects_regeneration_or_fixpoint_differences(self):
        output, _selected, cfg = self.drift_fixture()
        references = {name: self.work / "out/p2" / name for name in ("driver_u.c", "backend_u.c")}
        stage_work = cfg.path("build_dir") / "stage_loop"
        work = self.root / "drift"
        for name, reference in references.items():
            path = stage_work / "stage2" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(reference.read_bytes())
        result = stage_work / "result.json"
        complete = {"pass": True, "frontend_eq": True, "backend_eq": True, "stages": 2}
        write_json_atomic(result, complete)

        def regenerate(argv, **_kwargs):
            self.emit_drift_frontend(argv, b"different current frontend\n")
            return 0

        with patch.object(drift, "run", side_effect=regenerate):
            issues, _details = drift.frontend_regen_check({}, work, 1, output, references)
            self.assertEqual([row["reason"] for row in issues], ["frontend generated artifact drift"])
        with patch.object(drift, "run", return_value=0):
            for name, reference in references.items():
                with self.subTest(artifact=name):
                    path = stage_work / "stage2" / name
                    path.write_bytes(b"different current stage artifact\n")
                    issues, _details = drift.stage_loop_check({}, work, stage_work, references)
                    self.assertEqual([row["artifact"] for row in issues], [name])
                    path.write_bytes(reference.read_bytes())
            write_json_atomic(result, {**complete, "backend_eq": False})
            issues, _details = drift.stage_loop_check({}, work, stage_work, references)
            self.assertEqual([row["reason"] for row in issues], ["stage-loop did not prove frontend/backend fixpoint"])

    def test_generated_drift_rechecks_reference_after_regeneration(self):
        output, selected, cfg = self.drift_fixture()
        work = self.root / "drift"
        receipt = output.with_name("ouro1.bootstrap.json")
        report_path = self.work / "report.json"
        paths = [receipt, report_path, self.work / "out/p1/backend_u.c", self.work / "out/p2/backend_u.c"]
        before = {path: path.read_bytes() for path in paths}
        for replacement in ("tampered", "generated-c", "metadata-only"):
            with self.subTest(replaced_evidence=replacement):
                for path, contents in before.items():
                    path.write_bytes(contents)

                def change_reference(*_args, replaced_evidence=replacement):
                    backend = self.work / "out/p2/backend_u.c"
                    if replaced_evidence != "metadata-only":
                        backend.write_bytes(before[backend] + b"\n/* reference changed during regeneration */\n")
                    if replaced_evidence != "tampered":
                        evidence = json.loads(before[report_path])
                        if replaced_evidence == "generated-c":
                            (self.work / "out/p1/backend_u.c").write_bytes(backend.read_bytes())
                            evidence["complete_generated_c_comparison"]["backend_u.c"] = {
                                "p1_sha256": sha256_file(backend), "p2_sha256": sha256_file(backend)}
                        else:
                            evidence["fixture_metadata"] = "report replaced during regeneration"
                            self.assertEqual(backend.read_bytes(), before[backend])
                        write_json_atomic(report_path, evidence)
                        installed = json.loads(before[receipt])
                        installed["report_sha256"] = sha256_file(report_path)
                        write_json_atomic(receipt, installed)
                        self.assertTrue(bootstrap.installed_current(output, receipt, selected))
                    return [], {}

                with patch.object(drift, "ROOT", self.root), patch.object(drift, "manifest_checks", return_value=([], [])), \
                     patch.object(build, "load_config", return_value=cfg), patch.object(inputs, "read_bundle", return_value=({}, {})), \
                     patch.object(inputs, "verify_stage0"), patch.object(bootstrap, "current_inputs", return_value=selected), \
                     patch.object(drift, "frontend_regen_check", side_effect=change_reference) as regenerate:
                    self.assertEqual(drift.main(["--mode", "frontend", "--work", str(work)]), 1)
                    regenerate.assert_called_once()
                report = json.loads((work / "generated-artifact-drift.json").read_text())
                self.assertFalse(report["pass"])
                error = ("current compiler or complete P1/P2 evidence does not match current inputs"
                         if replacement == "tampered" else "current compiler evidence changed during regeneration")
                self.assertEqual(report["issues"], [{"reason": "unverified current generated-artifact reference", "error": error}])

    def test_missing_python_stops_shell_bootstrap_before_compilation(self):
        shell = shutil.which("sh")
        if shell is None:
            self.skipTest("POSIX shell unavailable for the no-Python bootstrap fixture")
        root = self.root / "shell-fixture"
        (root / "scripts").mkdir(parents=True)
        shutil.copyfile(build.ROOT / "scripts/bootstrap.sh", root / "scripts/bootstrap.sh")
        (root / "scripts/python.sh").write_text('PYTHON=""\n', encoding="utf-8")
        process = subprocess.run([shell, str(root / "scripts/bootstrap.sh")], cwd=root,
                                 text=True, capture_output=True, check=False)
        self.assertEqual(process.returncode, 1, process.stdout + process.stderr)
        self.assertIn("Python 3 is required for the verified current-source bootstrap", process.stderr)
        self.assertFalse((root / "_build").exists())


def run() -> None:
    result = unittest.TextTestRunner(verbosity=1).run(unittest.defaultTestLoader.loadTestsFromTestCase(BootstrapCompilerTests))
    if not result.wasSuccessful():
        raise AssertionError("bootstrap compiler contract tests failed")


if __name__ == "__main__":
    unittest.main()
