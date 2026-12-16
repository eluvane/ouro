"""Verify the checked browser build with prepared offline tools."""

import argparse
from importlib.util import module_from_spec, spec_from_file_location
from io import StringIO
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import browser_pkg_lock as pkg_lock
from browser_wasm_bindings import ScalarExport, annotate_export_failure, read_exports, wrapper_name
import browser_wasm_build as browser
from browser_wasm_build import BOOL_TYPES, ROOT, U64_TYPES, _read_browser_source, capture_browser_sources, digest


def load_tests(loader, tests, _pattern):
    browser_tests = str(ROOT / "tests/browser")
    # Older unittest versions keep the nested discovery root on the loader.
    browser_loader = unittest.TestLoader()
    browser_loader.testNamePatterns = loader.testNamePatterns
    tests.addTests(browser_loader.discover(browser_tests, pattern="*_test.py", top_level_dir=browser_tests))
    return tests


class BrowserPackagedAssetsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = spec_from_file_location("extension_artifacts", ROOT / "tests/browser/extension_artifacts.py")
        cls.artifacts = module_from_spec(spec)
        spec.loader.exec_module(cls.artifacts)

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.package = self.root / "package"
        self.receipt_path = self.root / "compiler-receipt.json"

    def fixture(self, profile="chrome", *, owned_bytes=False):
        runtime = ROOT / "runtime/browser"
        assets = {name: (runtime / name).read_bytes() for name in self.artifacts.PROBE_ASSETS}
        assets["abi.mjs"] = (runtime / ("bytes.mjs" if owned_bytes else "abi.mjs")).read_bytes()
        assets["module.wasm"] = b"\x00asm\x01\x00\x00\x00"
        kind = "bytes" if owned_bytes else "bool"
        schema = {"abiVersion": 1, "imports": [], "exports": [{"name": "probe", "parameters": [kind], "result": kind}]}
        probe_value = [1] if owned_bytes else True
        record = {"profile": profile}
        receipt = {"kind": "ouro.browser-library.v1"}
        if owned_bytes:
            schema["maxBytes"] = 16384
            record["libraryProfile"] = "wasm32-browser-bytes-v1"
            receipt["target"] = {"profile": "wasm32-browser-bytes-v1", "abi_version": 1, "max_buffer_bytes": 16384}
        assets["abi.json"] = json.dumps(schema).encode()
        assets["probe.json"] = json.dumps({"export": "probe", "arguments": [probe_value], "result": probe_value}).encode()
        background = "webextension/background.mjs"
        background = {"service_worker": background} if profile == "chrome" else {"scripts": [background]}
        manifest = {
            "manifest_version": 3, "name": "Ouro browser probe", "version": "0.1.0",
            "background": {**background, "type": "module"},
            "action": {"default_popup": "webextension/probe.html"},
            "content_security_policy": {
                "extension_pages": "default-src 'none'; script-src 'self' 'wasm-unsafe-eval'; connect-src 'self'; object-src 'none'",
            },
        }
        assets["manifest.json"] = json.dumps(manifest).encode()
        artifact_names = ("module.wasm", "abi.json", "abi.mjs") if owned_bytes else ("module.wasm", "abi.json")
        receipt["artifacts"] = {name: {"sha256": browser.sha256_bytes(assets[name])} for name in artifact_names}
        return assets, record, receipt

    def verify(self, assets, record, receipt, profile="chrome", *, enforce_size_budget=False):
        receipt_bytes = json.dumps(receipt).encode()
        self.receipt_path.write_bytes(receipt_bytes)
        for name, data in assets.items():
            path = self.package / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        browser.write_json(self.package / "build.json", {
            **record,
            "compilerReceiptSha256": browser.sha256_bytes(receipt_bytes),
            "sha256": {name: browser.sha256_bytes(data) for name, data in assets.items()},
        })
        return self.artifacts.packaged_assets(self.package, self.receipt_path, profile=profile,
                                              enforce_size_budget=enforce_size_budget)

    def test_accepts_legacy_scalar_and_owned_bytes_for_both_runners(self):
        for profile in ("chrome", "firefox"):
            for owned_bytes in (False, True):
                with self.subTest(profile=profile, owned_bytes=owned_bytes):
                    assets, record, receipt = self.fixture(profile, owned_bytes=owned_bytes)
                    staged = self.verify(assets, record, receipt, profile)
                    self.assertEqual({name: staged[name] for name in assets}, assets)

    def test_rejects_manifest_drift_with_a_matching_package_record(self):
        for change in ({"content_security_policy": {}}, {"permissions": []},
                       {"background": {"scripts": ["webextension/background.mjs"], "type": "module"}}):
            with self.subTest(change=change):
                assets, record, receipt = self.fixture()
                manifest = json.loads(assets["manifest.json"])
                assets["manifest.json"] = json.dumps({**manifest, **change}).encode()
                with self.assertRaisesRegex(ValueError, "expected the repository chrome probe manifest"):
                    self.verify(assets, record, receipt)

    def test_rejects_ambiguous_manifest_fields(self):
        assets, record, receipt = self.fixture()
        assets["manifest.json"] = b'{"manifest_version": 3, ' + assets["manifest.json"][1:]
        with self.assertRaisesRegex(ValueError, "manifest.json: duplicate field manifest_version"):
            self.verify(assets, record, receipt)

    def test_rejects_probe_and_legacy_loader_drift_with_matching_package_hashes(self):
        for name in (*self.artifacts.PROBE_ASSETS, "abi.mjs"):
            with self.subTest(name=name):
                assets, record, receipt = self.fixture()
                assets[name] += b"\n"
                with self.assertRaisesRegex(ValueError, "differs from the repository (probe asset|loader)"):
                    self.verify(assets, record, receipt)

    def test_rejects_owned_bytes_without_a_recorded_loader(self):
        assets, record, receipt = self.fixture(owned_bytes=True)
        del receipt["artifacts"]["abi.mjs"]
        with self.assertRaisesRegex(ValueError, "must record the abi.mjs hash"):
            self.verify(assets, record, receipt)

    def test_rejects_inconsistent_owned_bytes_profile(self):
        assets, record, receipt = self.fixture(owned_bytes=True)
        del record["libraryProfile"]
        with self.assertRaisesRegex(ValueError, "expected the owned-bytes package and compiler receipt"):
            self.verify(assets, record, receipt)
        record["libraryProfile"] = "wasm32-browser-bytes-v1"
        receipt["target"]["max_buffer_bytes"] = 4096
        with self.assertRaisesRegex(ValueError, "limit differs from the compiler receipt"):
            self.verify(assets, record, receipt)

    def test_shipped_size_budget_accepts_boundary_and_rejects_overage(self):
        assets, record, receipt = self.fixture()
        wasm_bytes = len(assets["module.wasm"])
        glue_bytes = sum(len(assets[name]) for name in self.artifacts.SHIPPED_JS_ASSETS)
        with (patch.object(self.artifacts, "WASM_BUDGET_BYTES", wasm_bytes),
              patch.object(self.artifacts, "JS_GLUE_BUDGET_BYTES", glue_bytes)):
            self.verify(assets, record, receipt, enforce_size_budget=True)
            for name in ("module.wasm", "webextension/popup.mjs"):
                with self.subTest(name=name):
                    oversized = {**assets, name: assets[name] + b" "}
                    with self.assertRaisesRegex(ValueError, "remaining raw bytes in the size budget"):
                        self.verify(oversized, record, receipt, enforce_size_budget=True)

    def test_shipped_size_budget_rejects_unrecorded_shipped_assets(self):
        assets, record, receipt = self.fixture()
        self.package.mkdir()
        (self.package / "unrecorded.mjs").write_bytes(b"export {};\n")
        with self.assertRaisesRegex(ValueError, "package inventory: unrecorded shipped asset unrecorded.mjs"):
            self.verify(assets, record, receipt, enforce_size_budget=True)

    def test_package_inputs_are_bounded_with_and_without_size_budgets(self):
        assets, record, receipt = self.fixture()
        self.verify(assets, record, receipt)
        for path, limit, label in (
            (self.receipt_path, self.artifacts.COMPILER_RECEIPT_MAX_BYTES, "compiler receipt"),
            (self.package / "build.json", self.artifacts.SMALL_ASSET_MAX_BYTES, r"build\.json"),
            (self.package / "abi.json", self.artifacts.SMALL_ASSET_MAX_BYTES, r"abi\.json"),
            (self.package / "manifest.json", self.artifacts.SMALL_ASSET_MAX_BYTES, r"manifest\.json"),
            (self.package / "probe.json", self.artifacts.SCALAR_PROBE_MAX_BYTES, r"probe\.json"),
            (self.package / "webextension/popup.mjs", self.artifacts.SMALL_ASSET_MAX_BYTES, r"popup\.mjs"),
        ):
            original = path.read_bytes()
            with path.open("ab") as stream:
                stream.truncate(limit + 1)
            try:
                for enforce_size_budget in (False, True):
                    with (self.subTest(path=path.name, size_budget=enforce_size_budget),
                          self.assertRaisesRegex(ValueError, f"{label}: exceeds {limit} raw bytes in the input limit")):
                        self.artifacts.packaged_assets(self.package, self.receipt_path, profile="chrome",
                                                       enforce_size_budget=enforce_size_budget)
            finally:
                path.write_bytes(original)

    def test_owned_byte_probe_uses_its_profile_limit(self):
        assets, record, receipt = self.fixture(owned_bytes=True)
        assets["probe.json"] = assets["probe.json"].ljust(self.artifacts.SCALAR_PROBE_MAX_BYTES + 1)
        staged = self.verify(assets, record, receipt, enforce_size_budget=True)
        self.assertEqual(staged["probe.json"], assets["probe.json"])
        assets["probe.json"] = assets["probe.json"].ljust(self.artifacts.BYTE_PROBE_MAX_BYTES + 1)
        with self.assertRaisesRegex(ValueError, r"probe\.json: exceeds 262144 raw bytes in the input limit"):
            self.verify(assets, record, receipt, enforce_size_budget=True)

    def measure_module(self):
        spec = spec_from_file_location("measure_extension", ROOT / "tests/browser/measure_extension.py")
        measure = module_from_spec(spec)
        with patch.dict(sys.modules, {"extension_artifacts": self.artifacts}):
            spec.loader.exec_module(measure)
        return measure

    def test_budget_report_uses_the_verified_receipt_snapshot(self):
        assets, record, receipt = self.fixture()
        receipt["target"] = {"profile": "wasm32-browser-bool-v1"}
        self.verify(assets, record, receipt)
        receipt_hash = digest(self.receipt_path)
        measure = self.measure_module()

        def replace_verified_receipt(*args, **kwargs):
            snapshot = self.artifacts.verified_package(*args, **kwargs)
            self.receipt_path.write_bytes(b"{}")
            return snapshot

        with (patch.object(measure, "verified_package", side_effect=replace_verified_receipt),
              patch.object(Path, "open", autospec=True, side_effect=Path.open) as opened):
            result = measure.measure("chrome", self.package, self.receipt_path, executable=None)
        reads = [call for call in opened.call_args_list if call.args == (self.receipt_path, "rb")]
        self.assertEqual(len(reads), 1)
        self.assertEqual(result["compilerReceiptSha256"], receipt_hash)
        self.assertEqual(result["targetProfile"], "wasm32-browser-bool-v1")
        self.assertEqual(self.receipt_path.read_bytes(), b"{}")

    def test_cold_worker_report_keeps_verified_assets_and_sample_order(self):
        assets, record, receipt = self.fixture()
        receipt["target"] = {"profile": "wasm32-browser-bool-v1", "memory": {"initial_pages": 1}}
        receipt["toolchain"] = {"compilerSha256": "1" * 64}
        staged = self.verify(assets, record, receipt)
        measure = self.measure_module()
        samples = list(reversed(range(1, 32)))

        def browser_report(assets, executable, *, cold_worker):
            self.assertTrue(cold_worker)
            self.assertEqual(assets, staged)
            self.assertEqual(executable, self.receipt_path)
            return "Chrome/test", {"kind": measure.COLD_WORKER_KIND, "host": {},
                                   "eventRoundTrip": measure.event_round_trip(samples)}

        with patch.object(measure, "chromium_report", side_effect=browser_report):
            report = measure.measure("chrome", self.package, self.receipt_path, self.receipt_path, cold_worker=True)
        self.assertEqual(report["eventRoundTrip"], {
            "sampleCount": 31, "samplesMs": samples, "minMs": 1, "medianMs": 16, "p95Ms": 30,
            "maxMs": 31, "percentileMethod": "nearest-rank",
        })
        self.assertEqual(report["packageReceiptSha256"], digest(self.package / "build.json"))
        self.assertEqual(report["compilerReceiptSha256"], digest(self.receipt_path))
        self.assertEqual(report["artifacts"]["module.wasm"]["sha256"], digest(self.package / "module.wasm"))
        with self.assertRaisesRegex(ValueError, "expected 31 finite, nonnegative worker round trips"):
            measure.event_round_trip([float("nan"), *samples[:-1]])


class BrowserBuildRecipeTests(unittest.TestCase):
    def test_notice_snapshot_is_bounded_and_rechecked_before_publication(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            checkout, sdk = root / "checkout", root / "sdk"
            checkout.mkdir()
            sdk.mkdir()
            license_path, sdk_license = checkout / "LICENSE", sdk / "LICENSE"
            authors = sdk / "AUTHORS"
            license_path.write_bytes(b"Ouro\n")
            sdk_license.write_bytes(b"SDK\r\n")
            recipe = browser.BrowserBuildRecipe()
            records = recipe.capture_notices(checkout, sdk)
            self.assertEqual(records, {
                "ouro/LICENSE": {"status": "present", "sha256": browser.sha256_bytes(b"Ouro\n")},
                "emscripten/LICENSE": {"status": "present", "sha256": browser.sha256_bytes(b"SDK\r\n")},
                "emscripten/AUTHORS": {"status": "missing"},
                "emscripten/system/lib/libc/musl/COPYRIGHT": {"status": "missing"},
            })

            bundle, output = root / "bundle", root / "output"
            bundle.mkdir()
            for name, path, initial, changed in (
                ("ouro/LICENSE", license_path, b"Ouro\n", b"Edit\n"),
                ("emscripten/LICENSE", sdk_license, b"SDK\r\n", None),
                ("emscripten/AUTHORS", authors, None, b"Author\n"),
            ):
                with self.subTest(name=name):
                    if changed is None:
                        path.unlink()
                    else:
                        path.write_bytes(changed)
                    with self.assertRaisesRegex(browser.BrowserBuildError, f"build notice {name}: changed"):
                        browser.publish_bundle(bundle, output, recheck=recipe.verify)
                    self.assertFalse(output.exists())
                    if initial is None:
                        path.unlink()
                    else:
                        path.write_bytes(initial)
            browser.publish_bundle(bundle, output, recheck=recipe.verify)
            self.assertTrue(output.is_dir())

            authors.write_bytes(b"a" * (browser.MAX_NOTICE_BYTES + 1))
            with self.assertRaisesRegex(browser.BrowserBuildError, "emscripten/AUTHORS: file exceeds"):
                browser.BrowserBuildRecipe().capture_notices(checkout, sdk)
            authors.write_bytes(b"Author\n")
            lstat = Path.lstat
            for metadata, diagnostic in (
                ({"st_file_attributes": stat.FILE_ATTRIBUTE_REPARSE_POINT}, "reparse points"),
                ({"st_nlink": 2}, "hard links"),
            ):
                overridden = SimpleNamespace(**{"st_mode": stat.S_IFREG, "st_nlink": 1, **metadata})
                with (self.subTest(metadata=metadata),
                      patch.object(Path, "lstat", lambda path, info=overridden: info if path == authors else lstat(path)),
                      self.assertRaisesRegex(browser.BrowserBuildError, f"emscripten/AUTHORS: .*{diagnostic}")):
                    browser.BrowserBuildRecipe().capture_notices(checkout, sdk)

    def test_declared_abi_and_loader_keep_original_bytes_through_publication(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            abi_path = root / "custom.json"
            raw_abi = b'{"abiVersion":1,"imports":[],"exports":[{"name":"enabled","parameters":[],"result":"bool"}]}\r\n'
            abi_path.write_bytes(raw_abi)
            loader = root / "abi.mjs"
            original = b"export const value = true;\n"
            loader.write_bytes(original)
            args = argparse.Namespace(abi=abi_path, signature=None)
            with patch.object(browser, "BROWSER", root):
                bindings = browser.library_bindings(Path("src/main.ouro"), args)
            hashes = bindings.recipe.hashes()
            self.assertEqual(hashes["requested-abi.json"], browser.sha256_bytes(raw_abi))
            self.assertEqual(hashes["runtime/browser/abi.mjs"], browser.sha256_bytes(original))
            self.assertEqual(hashes["scripts/browser_wasm_build.py"], digest(Path(browser.__file__)))
            self.assertEqual(hashes["scripts/selfhost_module_cache.py"], digest(ROOT / "scripts/selfhost_module_cache.py"))
            bundle, output = root / "bundle", root / "output"
            bundle.mkdir()
            for alias, path in (("requested-abi.json", abi_path), ("runtime/browser/abi.mjs", loader)):
                with self.subTest(alias=alias):
                    before = path.read_bytes()
                    path.write_bytes(before[:-1] + b" ")
                    with self.assertRaisesRegex(browser.BrowserBuildError, alias):
                        browser.publish_bundle(bundle, output, recheck=bindings.recipe.verify)
                    self.assertFalse(output.exists())
                    self.assertEqual(bindings.adapter, original)
                    path.write_bytes(before)
            browser.publish_bundle(bundle, output, recheck=bindings.recipe.verify)
            self.assertTrue(output.is_dir())

    def test_byte_bridge_matches_the_recorded_template(self):
        args = argparse.Namespace(abi=None, signature="bytes", export="identity")
        bindings = browser.library_bindings(Path("entry.ouro"), args)
        hashes = bindings.recipe.hashes()
        self.assertEqual(hashes["runtime/browser/bytes.c"], digest(ROOT / "runtime/browser/bytes.c"))
        self.assertEqual(hashes["runtime/browser/bytes.mjs"], browser.sha256_bytes(bindings.adapter))
        self.assertNotIn("runtime/browser/abi.mjs", hashes)
        self.assertNotIn("requested-abi.json", hashes)

    def test_tool_subprocesses_ignore_ambient_compiler_and_node_options(self):
        overrides = {"NODE_OPTIONS": "--ouro-no-such-option", "CCC_OVERRIDE_OPTIONS": "+-g", "CPATH": "unlisted",
                     "OURO_EMIT_BROWSER_ENTRY_COUNT": "64"}
        with patch.dict(os.environ, overrides):
            env = browser.build_environment()
        self.assertTrue(overrides.keys().isdisjoint(env))
        self.assertIn("--no-default-config", browser.BROWSER_WASM_TARGET.compiler_flags())


class BrowserPublicationTests(unittest.TestCase):
    def build_fixture(self, out, *, debug_map=False, validate=None):
        source = ROOT / "tests/browser/checked_wasm_bool.ouro"
        args = argparse.Namespace(source=source, project_root=None, abi=None, signature="bool", export="invert",
                                  compiler=source, wasm_opt=source, llvm_bin=out.parent, emscripten_root=out.parent,
                                  node="node", out=out, debug_map=debug_map)
        tools = SimpleNamespace(node="node", sdk_sources={}, checked_evidence=lambda *_: {})
        inputs = SimpleNamespace(files={}, sha256=digest, metadata=dict)

        def link(_checked, _bridge, _tools, _target, _exports, wasm, _work, _env, **_options):
            wasm.write_bytes(browser.WASM_HEADER)
            return inputs, {"invert": 7}, digest(wasm)

        with (
            patch.object(browser, "prepare_wasm_tools", return_value=tools),
            patch.object(browser, "emit_checked_c", return_value=source),
            patch.object(browser, "compile_browser_wasm", side_effect=link),
            patch.object(browser, "run_phase", side_effect=validate),
        ):
            browser.build(args)

    def test_artifacts_match_the_validated_library_with_and_without_debug_map(self):
        names = ("module.wasm", "abi.json", "abi.mjs")
        for debug_map in (False, True):
            with self.subTest(debug_map=debug_map), tempfile.TemporaryDirectory() as temporary:
                out = Path(temporary).resolve() / "out"
                for name in names:
                    def modify(_phase, argv, _work, _env, artifact=name):
                        path = argv[-1].with_name(artifact)
                        path.write_bytes(path.read_bytes()[:-1] + b"x")

                    with self.subTest(name=name), self.assertRaisesRegex(browser.BrowserBuildError, re.escape(name)):
                        self.build_fixture(out, debug_map=debug_map, validate=modify)
                    self.assertFalse(out.exists())
                self.build_fixture(out, debug_map=debug_map)
                receipt = json.loads((out / "manifest.json").read_bytes())
                for name in names:
                    self.assertEqual(receipt["artifacts"][name]["sha256"], digest(out / name))

    def test_rechecks_wasm_before_retrying_publication(self):
        error = PermissionError("locked")
        error.winerror = 32

        def locked(bundle, _out):
            (bundle / "module.wasm").write_bytes(b"changed")
            raise error

        with tempfile.TemporaryDirectory() as temporary:
            out = Path(temporary).resolve() / "out"
            with (patch.object(Path, "rename", locked), patch.object(browser.time, "sleep") as sleep,
                  self.assertRaisesRegex(browser.BrowserBuildError, "module.wasm")):
                self.build_fixture(out)
            sleep.assert_called_once()
            self.assertFalse(out.exists())

    def test_windows_lock_retries_only_the_final_rename(self):
        error = PermissionError("locked")
        error.winerror = 5
        with tempfile.TemporaryDirectory() as temp:
            bundle, out = Path(temp) / "bundle", Path(temp) / "out"
            with patch.object(Path, "rename", side_effect=[error, out]) as rename, patch.object(browser.time, "sleep"):
                browser.publish_bundle(bundle, out)
            self.assertEqual(rename.call_count, 2)

            with patch.object(Path, "rename", side_effect=error) as rename, patch.object(browser.time, "sleep"):
                with self.assertRaises(PermissionError):
                    browser.publish_bundle(bundle, out)
            self.assertEqual(rename.call_count, 5)

            with (
                patch.object(Path, "rename", side_effect=error) as rename,
                patch.object(browser.time, "sleep", side_effect=lambda _: out.mkdir()),
            ):
                with self.assertRaisesRegex(browser.BrowserBuildError, "path already exists"):
                    browser.publish_bundle(bundle, out)
            self.assertEqual(rename.call_count, 1)


class BrowserBindingsTests(unittest.TestCase):
    def test_duplicate_build_inputs_fail_during_option_parsing(self):
        for option, first, second in (
            ("--abi", "first.json", "second.json"),
            ("--out", "first", "second"),
            ("--signature", "bool", "bytes"),
        ):
            result = subprocess.run(
                [sys.executable, "-B", browser.__file__, "entry.ouro", option, first, option, second],
                capture_output=True, timeout=5,
            )
            self.assertEqual(result.returncode, 2)
            self.assertIn(f"duplicate option {option}".encode(), result.stderr)

    def test_declared_schema_rejects_ambiguous_or_unrepresentable_exports(self):
        entry = {"name": "choose", "parameters": ["bool", "u64"], "result": "u64"}
        valid = {"abiVersion": 1, "imports": [], "exports": [entry]}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "public.json"
            path.write_text(json.dumps(valid), encoding="utf-8")
            self.assertEqual([result.schema() for result in read_exports(path)], [entry])
            for invalid in (
                dict(valid, abiVersion=True),
                dict(valid, imports=["memory"]),
                dict(valid, exports=[]),
                dict(valid, exports=[entry, entry]),
                dict(valid, exports=[dict(entry, parameters=["bool"] * 33)]),
                dict(valid, exports=[dict(entry, parameters=["bytes"])]),
                dict(valid, exports=[dict(entry, result=None)]),
                dict(valid, exports=[dict(entry, name="bad-name")]),
                dict(valid, exports=[entry, dict(entry, name="ouro_browser_typed_entry_1")]),
            ):
                with self.subTest(invalid=invalid):
                    path.write_text(json.dumps(invalid), encoding="utf-8")
                    with self.assertRaises(ValueError):
                        read_exports(path)
            path.write_text('{"abiVersion":2,"abiVersion":1,"imports":[],"exports":[]}', encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "duplicate JSON field"):
                read_exports(path)


class BrowserExportDiagnosticsTests(unittest.TestCase):
    source = Path("src/main.ouro")
    wrapper = "src/ouro_browser_library.ouro"

    def setUp(self):
        self.exports = [
            ScalarExport("invert", ("bool",), "bool").schema(),
            ScalarExport("select", ("bool", "u64"), "u64").schema(),
        ]

    def test_annotates_the_failed_export_and_keeps_checker_output(self):
        failure = (
            "Ouro check and C emission: exit 1\n"
            f"{self.wrapper}: type mismatch in {wrapper_name(0)}\n"
            "CHECK_FAIL: front end rejected the input\nouro1: CErr code=41 det=28"
        )
        with (
            patch.object(browser, "emit_c", side_effect=browser.BrowserBuildError(failure)),
            self.assertRaises(browser.BrowserBuildError) as caught,
        ):
            sources = {self.source.as_posix(): b"def\r\n    invert (input : Nat) : Nat := input;\r\n"}
            browser.emit_checked_c(Path("ouro1"), self.source, sources, "", Path("work"), {}, exports=self.exports)
        self.assertEqual(str(caught.exception), (
            "src/main.ouro:2:5: checking browser export invert (expected Bool -> Bool)\n"
            f"{failure}"
        ))

    def test_selects_the_failing_generated_declaration_in_a_library(self):
        failure = f"{self.wrapper}: compilation failed in {wrapper_name(1)} (core); code=2 detail=41"
        result = annotate_export_failure(self.source, self.wrapper, self.exports, failure)
        self.assertEqual(result, (
            "src/main.ouro: checking browser export select (expected Bool -> MachineU64 -> MachineU64)\n"
            f"{failure}"
        ))

    def test_reports_the_ouro_type_for_owned_bytes(self):
        exports = [{"name": "step", "parameters": ["bytes"], "result": "bytes"}]
        failure = f"{self.wrapper}: type mismatch in {wrapper_name(0)}"
        result = annotate_export_failure(self.source, self.wrapper, exports, failure)
        self.assertEqual(result, f"src/main.ouro: checking browser export step (expected List Nat -> List Nat)\n{failure}")

    def test_ignores_declarations_in_comments_and_literals_and_counts_utf8_bytes(self):
        data = (
            '-- def select : Nat := Z;\r\n'
            'def ordinary : String := "quoted \\" def select : Nat := Z;";\r\n'
            'def multiline : String := """\r\n'
            'def select : Nat := Z;\r\n'
            '""";\r\n'
            'def raw : String := r#"quoted " text\r\n'
            'def select : Nat := Z;\r\n'
            'π"#; def select : Nat := Z;\r\n'
        ).encode()
        failure = f"{self.wrapper}: type mismatch in {wrapper_name(1)}"
        result = annotate_export_failure(self.source, self.wrapper, self.exports, failure, source_data=data)
        self.assertEqual(result, (
            "src/main.ouro:8:11: checking browser export select (expected Bool -> MachineU64 -> MachineU64)\n"
            f"{failure}"
        ))

    def test_preserves_file_context_when_the_public_declaration_is_uncertain(self):
        failure = f"{self.wrapper}: type mismatch in {wrapper_name(0)}"
        for data in (
            b"",
            b"private def invert : Nat := Z;",
            b"def invert : Nat := Z;\nprivate\n  def invert : Nat := Z;",
            b"def invert : Nat := Z;\ndef invert : Nat := Z;",
            b'def raw : String := r#"unclosed\ndef invert : Nat := Z;',
            b"def invert : Nat := Z;\n\xff",
        ):
            with self.subTest(data=data):
                result = annotate_export_failure(self.source, self.wrapper, self.exports, failure, source_data=data)
                self.assertEqual(result, f"src/main.ouro: checking browser export invert (expected Bool -> Bool)\n{failure}")

    def test_preserves_diagnostics_without_a_unique_generated_declaration(self):
        for failure in (
            f"src/dependency.ouro: type mismatch in {wrapper_name(0)}",
            f"{self.wrapper}: syntax error",
            f"{self.wrapper}: type mismatch in {wrapper_name(1)}0",
            f"{self.wrapper}: compilation failed in {wrapper_name(0)} and {wrapper_name(1)}",
            f"{self.wrapper}: type mismatch in {wrapper_name(0)}\n"
            f"{self.wrapper}: type mismatch in {wrapper_name(1)}",
        ):
            with self.subTest(failure=failure):
                self.assertEqual(annotate_export_failure(self.source, self.wrapper, self.exports, failure), failure)


def check_export_location_with_compiler(compiler: Path, work: Path) -> None:
    source = Path("src/main.ouro")
    sources = {
        BOOL_TYPES.as_posix(): (ROOT / BOOL_TYPES).read_bytes(),
        source.as_posix(): (
            b'import "../std/types.ouro";\r\n'
            b"-- def invert : Nat := Z;\r\n"
            b"def\r\n"
            b"    invert (input : Nat) : Nat := input;\r\n"
        ),
    }
    bindings = browser.library_bindings(source, argparse.Namespace(abi=None, signature="bool", export="invert"))
    try:
        browser.emit_checked_c(compiler, source, sources, bindings.declarations, work, dict(os.environ),
                               exports=bindings.abi["exports"])
    except browser.BrowserBuildError as error:
        detail = str(error)
        assert detail.splitlines()[0] == "src/main.ouro:4:5: checking browser export invert (expected Bool -> Bool)"
        assert f"src/ouro_browser_library.ouro: type mismatch in {wrapper_name(0)}" in detail
        assert "CHECK_FAIL:" in detail
    else:
        raise AssertionError("expected the compiler to reject the browser export signature")


class BrowserDebugMapTests(unittest.TestCase):
    def test_refuses_ambiguous_source_declarations(self):
        source = Path("src/main.ouro")
        bindings = browser.library_bindings(source, argparse.Namespace(abi=None, signature="bool", export="invert"))
        data = b"def invert : Bool := True;\nprivate def invert : Bool := True;\n"
        with self.assertRaisesRegex(browser.BrowserBuildError, "expected a unique public declaration of invert"):
            browser.debug_export_map(source, data, bindings, {"invert": 9}, "module-hash")

    def test_refuses_missing_or_aliased_wasm_indices(self):
        source = Path("src/main.ouro")
        exports = [ScalarExport(name, (), "bool").schema() for name in ("first", "second")]
        bindings = SimpleNamespace(abi={"exports": exports}, target=browser.BROWSER_WASM_SCALAR_TARGET)
        data = b"def first : Bool := True;\ndef second : Bool := False;\n"
        for indices in ({"first": 7}, {"first": 7, "second": 7}):
            with self.subTest(indices=indices):
                with self.assertRaisesRegex(browser.BrowserBuildError, "second: expected a unique Wasm function index"):
                    browser.debug_export_map(source, data, bindings, indices, "module-hash")


class BrowserDependencyReceiptTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()

    def write(self, name, data):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def test_depfile_decodes_clang_make_escapes(self):
        depfile = self.write("inputs.d", (
            b"browser-input: \\\r\n"
            br"  C:\Program\ Files\LLVM\include\stdint.h source\ file.c \#$$__SPACE__.h" b" \\\r\n"
            br"  C:\include\\\ leading.h" b"\r\n"
        ))
        self.assertEqual(browser.read_clang_depfile(depfile), [
            Path(r"C:\Program Files\LLVM\include\stdint.h"), Path("source file.c"),
            Path("#$__SPACE__.h"), Path(r"C:\include\ leading.h"),
        ])

    def test_depfile_rejects_malformed_rules_and_over_budget_input(self):
        for data in (
            b"wrong-target: source.c\n", b"browser-input: source.c\ntrailing: header.h\n",
            b"browser-input:   \n", b"browser-input: source.c $expanded.h\n",
            b"browser-input: source.c header\\\\ name.h\n",
        ):
            with self.subTest(data=data), self.assertRaisesRegex(browser.BrowserBuildError, "Clang depfile"):
                browser.read_clang_depfile(self.write("inputs.d", data))
        depfile = self.write("inputs.d", b"browser-input: source.c header.h\n")
        with patch.object(browser, "MAX_DEPFILE_BYTES", 8):
            with self.assertRaisesRegex(browser.BrowserBuildError, "size limit exceeded"):
                browser.read_clang_depfile(depfile)

    def test_capture_records_namespaces_and_hashes_shared_headers_once(self):
        first = self.write("work/first.c", b"first source")
        second = self.write("work/second.c", b"second source")
        runtime = self.write("runtime/private.h", b"project header")
        sdk = self.write("sdk/include/api.h", b"SDK header")
        clang = self.write("clang/include/stdint.h", b"Clang header")
        first_depfile = self.write("work/first.d", b"browser-input: first.c ../runtime/private.h ../sdk/include/api.h\n")
        second_depfile = self.write("work/second.d", b"browser-input: second.c ../clang/include/stdint.h ../sdk/include/api.h\n")
        with patch.object(browser, "RUNTIME", self.root / "runtime"):
            inputs = browser.BrowserCInputs(self.root / "work", self.root / "sdk", self.root / "clang")
        with patch.object(browser, "sha256_bytes", wraps=browser.sha256_bytes) as hash_input:
            inputs.add_unit(first, first_depfile)
            inputs.add_unit(second, second_depfile)
        paths = {
            "generated/first.c": first, "generated/second.c": second, "runtime/private.h": runtime,
            "emscripten/include/api.h": sdk, "clang-resource/include/stdint.h": clang,
        }
        self.assertEqual(hash_input.call_count, len(paths))
        self.assertEqual(inputs.metadata(), {
            "files": {name: digest(path) for name, path in paths.items()},
            "translationUnits": {
                "generated/first.c": ["generated/first.c", "runtime/private.h", "emscripten/include/api.h"],
                "generated/second.c": ["generated/second.c", "clang-resource/include/stdint.h", "emscripten/include/api.h"],
            },
            "clangArgs": {}, "lldArgs": [],
        })
        sdk.write_bytes(b"changed SDK header")
        with self.assertRaisesRegex(browser.BrowserBuildError, "file changed since capture"):
            inputs.add_unit(second, second_depfile)

    def test_capture_rejects_unscoped_missing_or_oversized_inputs(self):
        source = self.write("work/source.c", b"main")
        self.write("outside.h", b"outside")
        sdk = self.write("sdk/wide.h", b"header")
        inputs = browser.BrowserCInputs(self.root / "work", self.root / "sdk", self.root / "clang")
        for data, diagnostic in (
            (b"browser-input: ../sdk/wide.h\n", "missing translation unit"),
            (b"browser-input: source.c ../outside.h\n", "outside browser input roots"),
        ):
            with self.subTest(data=data), self.assertRaisesRegex(browser.BrowserBuildError, diagnostic):
                inputs.add_unit(source, self.write("work/source.d", data))
        with patch.object(browser, "MAX_C_INPUT_BYTES", 4):
            with self.assertRaisesRegex(browser.BrowserBuildError, "input size limit exceeded"):
                inputs.capture(sdk)

    def compile_fixture(self, checked, run_compile):
        bridge = self.write("work/entry.c", b"bridge\n")
        work = checked.parent
        tools = browser.BrowserWasmTools(Path("clang"), Path("lld"), self.root, self.root, {},
                                         Path("wasm-opt"), Path("node"), {})
        with (
            patch.object(browser, "RUNTIME_SOURCES", ()),
            patch.object(browser, "run_phase", side_effect=run_compile),
            patch.object(browser, "clang_resource_dir", return_value=self.root),
        ):
            browser.compile_browser_wasm(checked, bridge, tools, browser.BROWSER_WASM_TARGET,
                                         ("source",), work / "module.wasm", work, {})

    def test_compile_rejects_header_changed_after_discovery(self):
        checked = self.write("work/checked.c", b'#include "value.h"\n')
        header = self.write("work/value.h", b"#define VALUE 42\n")
        original = header.stat()

        def run_compile(phase, argv, _cwd, _env):
            self.assertIn(phase, ("discover C inputs checked.c", "compile checked.c",
                                  "discover C inputs entry.c", "compile entry.c"))
            depfile = argv[argv.index("-MF") + 1]
            inputs = "checked.c value.h" if phase.endswith("checked.c") else "entry.c"
            depfile.write_bytes(f"{browser.DEPFILE_TARGET}: {inputs}\n".encode())
            if phase == "compile checked.c":
                self.assertEqual(header.read_bytes(), b"#define VALUE 42\n")
                header.write_bytes(b"#define VALUE 43\n")
                os.utime(header, ns=(original.st_atime_ns, original.st_mtime_ns))
            return b""

        identity = pkg_lock.source_identity
        with (
            patch.object(browser, "_source_file_identity", side_effect=lambda info: (*identity(info)[:-1], 0)),
            self.assertRaisesRegex(browser.BrowserBuildError, "value.h: file changed during compilation"),
        ):
            self.compile_fixture(checked, run_compile)
        self.assertFalse((checked.parent / "module.wasm").exists())

    def test_oversized_linker_output_is_rejected_before_reading(self):
        checked = self.write("work/checked.c", b"checked\n")

        def run_compile(phase, argv, work, _env):
            if phase == "Wasm link":
                (work / "linked.wasm").write_bytes(browser.WASM_HEADER + b"x")
            else:
                depfile = argv[argv.index("-MF") + 1]
                depfile.write_bytes(f"{browser.DEPFILE_TARGET}: {depfile.stem}.c\n".encode())
            return b""

        with (
            patch.object(browser, "MAX_MODULE_BYTES", len(browser.WASM_HEADER)),
            patch.object(Path, "read_bytes", side_effect=AssertionError("unbounded file read")),
            patch.object(browser.os, "open", wraps=browser.os.open) as opened,
            self.assertRaisesRegex(browser.BrowserBuildError, "Wasm validation: invalid module header or size"),
        ):
            self.compile_fixture(checked, run_compile)
        self.assertNotIn(checked.parent / "linked.wasm", (call.args[0] for call in opened.call_args_list))
        self.assertFalse((checked.parent / "module.wasm").exists())

    def test_compile_rejects_depfile_change_after_discovery(self):
        source = self.write("work/source.c", b"main")
        self.write("work/alternate.h", b"different header")
        depfile = self.write("work/source.d", b"browser-input: source.c\n")
        inputs = browser.BrowserCInputs(source.parent, self.root, self.root)
        inputs.add_unit(source, depfile)
        depfile.write_bytes(b"browser-input: source.c alternate.h\n")
        with self.assertRaisesRegex(browser.BrowserBuildError, "dependency closure generated/source.c: changed"):
            inputs.verify_unit(source, depfile)


class ValidatorReceiptTests(unittest.TestCase):
    def test_receipt_identifies_selected_validator_executables(self):
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary).resolve()
            node = work / "node.exe"
            validator = work / "wasm-opt.exe"
            node.write_bytes(b"node fixture")
            validator.write_bytes(b"binaryen fixture")
            env = {"PATH": str(work)}
            versions = (f"wasm-opt version {browser.BINARYEN_VERSION}\n".encode(), b"v24.21.0\n")
            with patch.object(browser.shutil, "which", return_value=str(node)) as which:
                with patch.object(browser, "run_phase", side_effect=versions) as run:
                    selected, evidence = browser.checked_validators("node", validator, work, env)

            which.assert_called_once_with("node", path=env["PATH"])
            self.assertEqual(selected, node)
            self.assertEqual([call.args[1] for call in run.call_args_list], [
                [validator, "--version"], [node, "--version"],
            ])
            self.assertEqual(evidence, {
                "binaryenVersion": browser.BINARYEN_VERSION,
                "binaryenSha256": digest(validator),
                "nodeVersion": "v24.21.0",
                "nodeSha256": digest(node),
            })

    def test_receipt_refuses_tool_changed_during_build(self):
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary).resolve()
            suffix = ".exe" if os.name == "nt" else ""
            compiler, clang, lld, validator, node = (work / (name + suffix) for name in
                                                     ("ouro1", "clang", "lld", "wasm-opt", "node"))
            for path in (compiler, clang, lld, validator, node):
                path.write_bytes(path.name.encode())
            compiler_hash = digest(compiler)
            clang_hash = digest(clang)
            versions = {
                "Clang version": f"clang version {browser.LLVM_VERSION}\n",
                "LLD version": f"LLD {browser.LLVM_VERSION}\n",
                "Binaryen version": f"wasm-opt version {browser.BINARYEN_VERSION}\n",
                "Node.js version": "v24.21.0\n",
            }

            def probe(phase, _argv, _cwd, _env):
                if phase == "Clang version":
                    clang.write_bytes(b"different clang executable")
                return versions[phase].encode()

            with (
                patch.object(browser.shutil, "which", return_value=str(node)),
                patch.object(browser, "checked_sysroot", return_value=(work, {})),
                patch.object(browser, "run_phase", side_effect=probe),
            ):
                tools = browser.prepare_wasm_tools(work, work, validator, "node", work, {})
            self.assertEqual(tools.evidence["clangSha256"], clang_hash)
            with self.assertRaisesRegex(browser.BrowserBuildError, "clang.*: executable changed during build"):
                tools.checked_evidence(compiler, compiler_hash)

    def test_refuses_missing_node(self):
        version = f"wasm-opt version {browser.BINARYEN_VERSION}\n".encode()
        with patch.object(browser, "run_phase", return_value=version), patch.object(
            browser.shutil, "which", return_value=None,
        ):
            with self.assertRaisesRegex(browser.BrowserBuildError, "executable not found"):
                browser.checked_validators("missing-node", Path("wasm-opt"), ROOT, {})


NODE_PROBE = """
import {readFileSync} from "node:fs";
import {pathToFileURL} from "node:url";
import assert from "node:assert/strict";
const [output, abiPath] = process.argv.slice(1);
const {instantiateBrowserExports} = await import(pathToFileURL(abiPath).href);
const module = new WebAssembly.Module(readFileSync(output + "/module.wasm"));
const schema = JSON.parse(readFileSync(output + "/abi.json", "utf8"));
assert.deepEqual(WebAssembly.Module.imports(module), []);
assert.deepEqual(WebAssembly.Module.exports(module), [{ name: "invert", kind: "function" }]);
const library = instantiateBrowserExports(schema, module);
for (let index = 0; index < 2048; ++index) {
    const value = index % 2 === 0;
    assert.equal(library.exports.invert(value), !value);
}
library.close();
"""

NODE_U64_PROBE = """
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {pathToFileURL} from "node:url";
const [output, abiPath] = process.argv.slice(1);
const {instantiateBrowserExports} = await import(pathToFileURL(abiPath).href);
const module = new WebAssembly.Module(readFileSync(output + "/module.wasm"));
const schema = JSON.parse(readFileSync(output + "/abi.json", "utf8"));
assert.deepEqual(schema.exports, [{name: "identity_u64", parameters: ["u64"], result: "u64"}]);
assert.deepEqual(WebAssembly.Module.imports(module), []);
assert.deepEqual(WebAssembly.Module.exports(module), [{name: "identity_u64", kind: "function"}]);
const library = instantiateBrowserExports(schema, module);
const identity = library.exports.identity_u64;
for (const value of [0n, 1n, 0x7fffffffn, 0x80000000n, 1n << 32n, (1n << 53n) + 1n, 1n << 63n, (1n << 64n) - 1n]) {
    assert.equal(identity(value), value);
}
for (const value of [0, "1", -1n, 1n << 64n]) {
    assert.throws(() => identity(value), {code: "argument"});
}
library.close();
"""


NODE_LIBRARY_PROBE = """
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {pathToFileURL} from "node:url";
const [output, abiPath] = process.argv.slice(1);
const {compileBrowserModule, instantiateBrowserExports} = await import(pathToFileURL(abiPath).href);
const module = await compileBrowserModule(readFileSync(output + "/module.wasm"));
const schema = JSON.parse(readFileSync(output + "/abi.json", "utf8"));
assert.deepEqual(WebAssembly.Module.imports(module), []);
const declared = schema.exports.map(({name}) => ({name, kind: "function"}));
const byName = (left, right) => left.name.localeCompare(right.name);
assert.deepEqual(WebAssembly.Module.exports(module).sort(byName), declared.sort(byName));
const library = instantiateBrowserExports(schema, module);
const {enabled, choose, disabled} = library.exports;
assert.equal(enabled(), true);
assert.equal(disabled(), false);
const left = (1n << 53n) + 1n;
const right = (1n << 64n) - 1n;
assert.equal(choose(true, left, right), left);
assert.equal(choose(false, left, right), right);
assert.throws(() => choose(true, Number(left), right), {code: "argument"});
assert.throws(() => choose(1, left, right), {code: "argument"});
assert.throws(() => enabled(true), {code: "argument"});
library.close();
"""


class BrowserSourceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve(strict=True)

    def write(self, name, data):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def test_dependency_order_and_exact_staging(self):
        expected = {
            "std/types.ouro": b"-- types\n",
            "extension/shared.ouro": b"-- shared\r\n",
            "extension/nested/helper.ouro": b'import "../shared.ouro", "../../std/types.ouro",;\r\n',
            "extension/main.ouro": b'import "nested/helper.ouro" as Helper;\nimport "shared.ouro";\n',
        }
        for name, data in expected.items():
            self.write(name, data)
        entry = Path("extension/main.ouro")
        with patch.object(browser, "_read_browser_source", wraps=_read_browser_source) as read:
            sources = capture_browser_sources(self.root, BOOL_TYPES.as_posix(), entry.as_posix())
        self.assertEqual(list(sources.items()), list(expected.items()))
        self.assertEqual(read.call_count, len(expected))
        self.write("extension/shared.ouro", b"-- changed since capture\n")
        self.write("stage/.keep", b"")
        stage = self.root / "stage"

        def compile_fixture(_phase, args, cwd, env, output):
            self.assertEqual(cwd, stage)
            self.assertEqual(env["OURO_EMIT_BROWSER_ENTRY_COUNT"], "1")
            self.assertEqual(args[5::2], ["--unit"] * 5)
            self.assertEqual(args[6::2], [*expected, "extension/ouro_browser_library.ouro"])
            for name, data in expected.items():
                self.assertEqual((stage / name).read_bytes(), data)
            output.write_bytes(b"checked C")
            return b"CHECK_OK\n"

        with patch.object(browser, "run_phase", side_effect=compile_fixture):
            declarations = browser.library_bindings(entry, argparse.Namespace(abi=None, signature="bool", export="invert"))
            output = browser.emit_checked_c(Path("ouro1"), entry, sources, declarations.declarations, stage,
                                            {"OURO_EMIT_BROWSER_ENTRY_COUNT": "64"}, exports=declarations.abi["exports"])
        self.assertEqual(output.read_bytes(), b"checked C")

    def test_checked_c_size_is_bounded_before_scanning(self):
        checked = self.root / "checked.c"
        data = b"int x;"
        checked.write_bytes(data)
        with (patch.object(browser, "run_phase", return_value=b"CHECK_OK\n"),
              patch.object(browser, "MAX_C_INPUT_BYTES", len(data))):
            self.assertEqual(browser.emit_c(Path("ouro1"), "entry.ouro", {}, self.root, {}), checked)
            checked.write_bytes(data + b" ")
            with (patch.object(Path, "open", side_effect=AssertionError("unexpected read")),
                  patch.object(browser.os, "open", side_effect=AssertionError("unexpected read")),
                  self.assertRaisesRegex(browser.BrowserBuildError, "checked.c: input size limit exceeded")):
                browser.emit_c(Path("ouro1"), "entry.ouro", {}, self.root, {})

    def test_checked_c_requires_success_marker_and_nonempty_output(self):
        for data, diagnostics in ((b"int x;", b"NO_CHECK_OK\n"), (b"", b"CHECK_OK\n")):
            (self.root / "checked.c").write_bytes(data)
            with (self.subTest(data=data), patch.object(browser, "run_phase", return_value=diagnostics),
                  self.assertRaisesRegex(browser.BrowserBuildError, "missing checked C output")):
                browser.emit_c(Path("ouro1"), "entry.ouro", {}, self.root, {})

    def test_emitter_fast_binding_is_rejected(self):
        entry = Path("entry.ouro")

        def compile_fixture(_phase, _args, _cwd, env, output):
            self.assertFalse(any(key.upper() == browser.ENTRY_COUNT_ENV for key in env))
            output.write_bytes(b'static ouro_v *body(void) { return ouro_fast("add"); }\n')
            return b"CHECK_OK\n"

        with patch.object(browser, "run_phase", side_effect=compile_fixture):
            with self.assertRaisesRegex(browser.BrowserBuildError, "host fast binding is unsupported"):
                declarations = browser.library_bindings(entry, argparse.Namespace(abi=None, signature="bool", export="invert"))
                browser.emit_checked_c(Path("ouro1"), entry, {entry.as_posix(): b""}, declarations.declarations,
                                       self.root, {browser.ENTRY_COUNT_ENV.lower(): "64"})

    def test_import_bounds(self):
        for spelling, expected in (
            ("../../outside.ouro", "crosses the repository root"),
            ("../../checkout/entry.ouro", "crosses the repository root"),
            ("/root.ouro", "expected a relative .ouro path"),
            ("C:/root.ouro", "expected a relative .ouro path"),
            ("nested/NUL.ouro", "invalid path component"),
            ("native.c", "expected a relative .ouro path"),
            ("a" * browser.MAX_SOURCE_PATH_BYTES + ".ouro", "expected a relative .ouro path"),
            ("missing.ouro", "source extension/missing.ouro"),
        ):
            with self.subTest(spelling=spelling):
                self.write("extension/entry.ouro", f'import "{spelling}";\n'.encode())
                with self.assertRaisesRegex(browser.BrowserBuildError, expected):
                    capture_browser_sources(self.root, "extension/entry.ouro")

    def test_cycle_rejected_before_output_preparation(self):
        self.write(BOOL_TYPES.as_posix(), b"-- types\n")
        self.write("entry.ouro", b'import "helper.ouro";\n')
        self.write("helper.ouro", b'import "entry.ouro";\n')
        output = self.root / "new-parent/output"
        args = argparse.Namespace(source=self.root / "entry.ouro", abi=None, export="invert", signature="bool",
                                  compiler=Path(sys.executable), wasm_opt=Path(sys.executable),
                                  out=output, project_root=None)
        with patch.object(browser, "ROOT", self.root):
            with self.assertRaisesRegex(browser.BrowserBuildError, "source entry.ouro: import cycle"):
                browser.build(args)
        self.assertFalse(output.parent.exists())

    def test_external_project_uses_toolchain_mounts(self):
        self.write("project/src/main.ouro", b'import "helper.ouro", "../runtime/word_u64.ouro";\n')
        self.write("project/src/helper.ouro", b'import "../std/types.ouro";\n')
        project = self.root / "project"
        sources = capture_browser_sources(project, "src/main.ouro", mount_toolchain=True)
        self.assertEqual(list(sources), ["std/types.ouro", "src/helper.ouro", "runtime/word_u64.ouro", "src/main.ouro"])
        for mount_source in (BOOL_TYPES, U64_TYPES):
            self.assertEqual(sources[mount_source.as_posix()], (ROOT / mount_source).read_bytes())

    def test_external_project_rejects_shadowing(self):
        for mount in browser.TOOLCHAIN_SOURCE_MOUNTS:
            with self.subTest(mount=mount):
                project_name = f"project-{mount}"
                self.write(f"{project_name}/entry.ouro", b"-- entry\n")
                self.write(f"{project_name}/{mount}/shadow.ouro", b"-- shadow\n")
                with self.assertRaisesRegex(browser.BrowserBuildError, f"{mount}/ is reserved"):
                    capture_browser_sources(self.root / project_name, "entry.ouro", mount_toolchain=True)

    def test_external_project_rejects_escaping_paths(self):
        for spelling, expected in (
            ("../outside.ouro", "crosses the project root"),
            ("Std/types.ouro", "use the mount name std/"),
        ):
            with self.subTest(spelling=spelling):
                self.write("project/entry.ouro", f'import "{spelling}";\n'.encode())
                with self.assertRaisesRegex(browser.BrowserBuildError, expected):
                    capture_browser_sources(self.root / "project", "entry.ouro", mount_toolchain=True)
        self.write("outside.ouro", b"-- outside\n")
        args = argparse.Namespace(source=self.root / "outside.ouro", abi=None, export="invert", signature="bool",
                                  project_root=self.root / "project")
        with self.assertRaisesRegex(browser.BrowserBuildError, "expected a program under"):
            browser.build(args)

    def test_toolchain_module_cannot_import_project_source(self):
        self.write("toolchain/runtime/word_u64.ouro", b'import "../local.ouro";\n')
        self.write("project/local.ouro", b"-- project\n")
        with patch.object(browser, "ROOT", self.root / "toolchain"):
            with self.assertRaisesRegex(browser.BrowserBuildError, "toolchain mount cannot import project source"):
                capture_browser_sources(self.root / "project", U64_TYPES.as_posix(), mount_toolchain=True)

    def test_source_file_and_closure_budgets(self):
        entry = "entry.ouro"
        self.write(entry, b'import "helper.ouro";\n')
        self.write("helper.ouro", b"-- helper\n")
        for limit, value, expected in (
            ("MAX_SOURCE_BYTES", 16, "file exceeds 16 bytes"),
            ("MAX_SOURCE_TOTAL_BYTES", 25, "import closure exceeds 25 bytes"),
            ("MAX_SOURCE_FILES", 1, "import closure exceeds 1 files"),
        ):
            with self.subTest(limit=limit), patch.object(browser, limit, value):
                with self.assertRaisesRegex(browser.BrowserBuildError, expected):
                    capture_browser_sources(self.root, entry)


    def test_cli_reports_transitive_limit_on_first_traversal_path(self):
        self.write(BOOL_TYPES.as_posix(), b"-- types\n")
        self.write("src/main.ouro", b'import "nested/helper.ouro", "leaf.ouro";\n')
        self.write("src/nested/helper.ouro", b'import "../leaf.ouro";\n')
        self.write("src/leaf.ouro", b"-- leaf\n")
        entry = self.root / "src/main.ouro"
        output = self.root / "new-parent/output"
        argv = ["browser_wasm_build.py", str(entry), "--target", "wasm32", "--export", "invert",
                "--compiler", sys.executable, "--wasm-opt", sys.executable, "--llvm-bin", str(self.root),
                "--emscripten-root", str(self.root), "--out", str(output)]
        stdout, stderr = StringIO(), StringIO()
        with (
            patch.object(sys, "argv", argv), patch.object(sys, "stdout", stdout), patch.object(sys, "stderr", stderr),
            patch.object(browser, "ROOT", self.root), patch.object(browser, "MAX_SOURCE_FILES", 3),
            patch.object(browser, "_read_browser_source", wraps=_read_browser_source) as read,
        ):
            self.assertEqual(browser.main(), 1)
        self.assertEqual(stdout.getvalue(), "")
        self.assertEqual(stderr.getvalue(), (
            f"BROWSER_BUILD_FAIL: {entry}: source src/leaf.ouro: import closure exceeds 3 files\n"
            "import chain: src/main.ouro -> src/nested/helper.ouro -> src/leaf.ouro\n"
        ))
        self.assertEqual([call.args[1] for call in read.call_args_list],
                         [BOOL_TYPES.as_posix(), "src/main.ouro", "src/nested/helper.ouro"])
        self.assertFalse(output.parent.exists())

    def test_transitive_snapshot_failure_keeps_cause_and_chain(self):
        self.write("main.ouro", b'import "nested/helper.ouro";\n')
        self.write("nested/helper.ouro", b'import "missing.ouro";\n')
        with self.assertRaises(browser.BrowserBuildError) as rejected:
            capture_browser_sources(self.root, "main.ouro")
        reason = rejected.exception.__cause__
        self.assertIsInstance(reason, browser.BrowserBuildError)
        self.assertTrue(str(reason).startswith("source nested/missing.ouro: "))
        self.assertEqual(str(rejected.exception), (
            f"{reason}\nimport chain: main.ouro -> nested/helper.ouro -> nested/missing.ouro"
        ))


LOCKED_PACKAGE = "_ouro_pkgs/asset"
LOCKED_HELPER = f"{LOCKED_PACKAGE}/a/helper.ouro"
LOCKED_PAYLOAD = f"{LOCKED_PACKAGE}/a/payload.bin"
LOCKED_ENTRY = "src/main.ouro"
LOCKED_SEAL = b'seal 1\n\nproject {\n  name = "asset"\n  version = "0.1.0"\n}\n\ndeps {\n}\n'


def write_locked_fixture(root, extra_files=()):
    package = {
        "Ouro.seal": LOCKED_SEAL,
        "a-note.txt": b"note\n",
        "a/payload.bin": b"\x00\xff\x01",
        "a/helper.ouro": (b'import "../../../std/types.ouro";\n'
                          b'def opposite (value : Bool) : Bool := match value with | True => False | False => True end;\n'),
    }
    package.update(extra_files)
    transcript = b"ouro-pkg-tree-v2\n"
    for name in sorted(package, key=str.encode):
        path, body = name.encode(), package[name]
        transcript += str(len(path)).encode() + b":" + path + str(len(body)).encode() + b":" + body
        destination = root / LOCKED_PACKAGE / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(body)
    locked = {"name": "asset", "version": "0.1.0", "source": "../../unused registry/asset",
              "digest": f"sha256:{browser.sha256_bytes(transcript)}"}
    listed_only = {**locked, "name": "unused", "source": "invalid-unused-source"}
    lock_path = root / pkg_lock.LOCK_NAME
    lock_path.write_bytes(json.dumps({"lockVersion": 2, "packages": [locked, listed_only]}).encode())
    entry = root / LOCKED_ENTRY
    entry.parent.mkdir(parents=True, exist_ok=True)
    entry.write_bytes(
        b'import "../std/types.ouro";\n'
        b'import "../_ouro_pkgs/asset/a/helper.ouro" as Asset;\n'
        b'def invert (input : Bool) : Bool := Asset.opposite input;\n')
    return entry, lock_path, locked


class BrowserLockedProjectTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.entry, self.lock_path, self.locked = write_locked_fixture(self.root)

    def capture(self):
        lock = pkg_lock.BrowserPackageLock(self.root)
        sources = capture_browser_sources(self.root, LOCKED_ENTRY, mount_toolchain=True, package_lock=lock)
        return lock, sources

    def test_native_transcript_golden(self):
        (self.root / LOCKED_HELPER).unlink()
        entries = pkg_lock.tree_entries(self.root, LOCKED_PACKAGE, pkg_lock.MAX_TREE_ENTRIES)
        self.assertEqual(pkg_lock.hash_package(self.root, LOCKED_PACKAGE, entries, {}),
                         ("sha256:a21bdf2b83252d7be1177d001bba0b19f36224e2b09c29ffbc28fbcc958414a5", {}))

    def test_verify_hashes_all_files_and_records_only_used_packages(self):
        notices = {"LICENSE": b"root\n", "copying.TXT": b"", "docs/NOTICE-third-party.md": b"nested\n",
                   "docs/LICENSE-Apache-2.0": b"versioned\n"}
        self.entry, self.lock_path, self.locked = write_locked_fixture(self.root, {
            **notices, "docs/LICENSE-logo.png": b"image", "COPYING/other.txt": b"ordinary file",
        })
        package_lock = json.loads(self.lock_path.read_bytes())
        used = package_lock["packages"][0]
        used.update(version="0.1.0-dev.2+local", source="C:/private/registry/asset")
        self.lock_path.write_bytes(json.dumps(package_lock).encode())
        lock, sources = self.capture()
        self.assertEqual(list(sources), [BOOL_TYPES.as_posix(), LOCKED_HELPER, LOCKED_ENTRY])
        with patch.object(pkg_lock, "open_stable_file", wraps=pkg_lock.open_stable_file) as opened:
            snapshot = lock.verify(sources)
        for name in notices:
            self.assertEqual(sum(call.args[1] == f"{LOCKED_PACKAGE}/{name}" for call in opened.call_args_list), 1)
        self.assertEqual(snapshot, lock.verify(sources))
        notice_hashes = {name: browser.sha256_bytes(body) for name, body in notices.items()}
        self.assertEqual(lock.receipt(), {
            "lockVersion": 2, "sha256": digest(self.lock_path), "packages": {"asset": self.locked["digest"]},
            "components": {"asset": {"version": used["version"], "notices": notice_hashes}},
        })
        (self.root / LOCKED_PAYLOAD).write_bytes(b"\x00\xfe\x01")
        with self.assertRaisesRegex(pkg_lock.BrowserPackageLockError, "locked package 'asset': expected sha256:"):
            lock.verify(sources)

    def test_invalid_or_ambiguous_locks_fail_closed(self):
        good = {"lockVersion": 2, "packages": [self.locked]}
        for invalid, reason in (
            ({"packages": [self.locked]}, "expected lockVersion 2"),
            ({**good, "lockVersion": True}, "expected lockVersion 2"),
            ({**good, "packages": [self.locked, {**self.locked, "name": "ASSET"}]}, "duplicate package name"),
            ({**good, "packages": [{**self.locked, "name": "../asset"}]}, "invalid package name"),
            ({**good, "packages": [{**self.locked, "digest": "sha256:" + 64 * "A"}]}, "invalid SHA-256 digest"),
        ):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(pkg_lock.BrowserPackageLockError, reason):
                pkg_lock.read_locked_packages(json.dumps(invalid).encode())
        with self.assertRaisesRegex(pkg_lock.BrowserPackageLockError, "duplicate JSON field"):
            pkg_lock.read_locked_packages(b'{"lockVersion":2,"packages":[{"name":"a","name":"b"}]}')

    def test_declines_unknown_package_and_unlocked_source_snapshot_changes(self):
        original = self.entry.read_bytes()
        self.entry.write_bytes(original.replace(b"_ouro_pkgs/asset/", b"_ouro_pkgs/unlocked/"))
        with self.assertRaisesRegex(pkg_lock.BrowserPackageLockError, "expected a package listed in Ouro.lock"):
            self.capture()
        self.entry.write_bytes(original)
        lock, sources = self.capture()
        for name in (LOCKED_ENTRY, LOCKED_HELPER):
            with self.subTest(source=name):
                disagreeing = {**sources, name: b"-" * len(sources[name])}
                with self.assertRaisesRegex(pkg_lock.BrowserPackageLockError, "captured compiler input|changed since capture"):
                    lock.verify(disagreeing)
        self.lock_path.write_bytes(self.lock_path.read_bytes() + b"\n")
        with self.assertRaisesRegex(pkg_lock.BrowserPackageLockError, "Ouro.lock: changed since capture"):
            lock.verify(sources)

    def test_declines_missing_seal_and_bounded_tree_excess(self):
        lock, sources = self.capture()
        for constant, expected in (("MAX_TREE_BYTES", "total file bytes"), ("MAX_TREE_ENTRIES", "total tree entries")):
            with (self.subTest(limit=constant), patch.object(pkg_lock, constant, 2),
                  self.assertRaisesRegex(pkg_lock.BrowserPackageLockError, expected)):
                lock.verify(sources)
        (self.root / LOCKED_PACKAGE / "Ouro.seal").unlink()
        with self.assertRaisesRegex(pkg_lock.BrowserPackageLockError, "expected a regular Ouro.seal"):
            lock.verify(sources)

    def test_declines_links_and_nonportable_paths(self):
        lock, sources = self.capture()
        lstat = Path.lstat
        for name, metadata, message in (
            (LOCKED_PAYLOAD, {"st_mode": stat.S_IFLNK}, "symbolic links and reparse points"),
            (LOCKED_PACKAGE, {"st_file_attributes": stat.FILE_ATTRIBUTE_REPARSE_POINT}, "symbolic links and reparse points"),
            (LOCKED_PAYLOAD, {"st_nlink": 2}, "hard links are unsupported"),
        ):
            path = self.root / name
            info = path.lstat()
            overridden = SimpleNamespace(**{"st_mode": info.st_mode, "st_nlink": info.st_nlink, **metadata})
            with (self.subTest(name=name, metadata=metadata),
                  patch.object(Path, "lstat", lambda candidate, target=path, info=overridden:
                               info if candidate == target else lstat(candidate)),
                  self.assertRaisesRegex(pkg_lock.BrowserPackageLockError, message)):
                lock.verify(sources)
        for name in ("COM1.txt", "data*.txt", "file ", "file."):
            with self.subTest(name=name), self.assertRaisesRegex(pkg_lock.BrowserPackageLockError, "invalid path component"):
                pkg_lock.checked_stat(self.root, f"{LOCKED_PACKAGE}/{name}")

    def test_rechecks_package_tree_before_retrying_publication(self):
        write_locked_fixture(self.root, {"NOTICE": b"initial notice\n"})
        lock, sources = self.capture()
        snapshot = lock.verify(sources)
        bundle, output = self.root / "bundle", self.root / "output"
        error = PermissionError("busy")
        error.winerror = 32

        def verify():
            self.assertEqual(lock.verify(sources), snapshot)

        def modify(_delay):
            (self.root / LOCKED_PACKAGE / "NOTICE").write_bytes(b"changed notice\n")

        with (patch.object(Path, "rename", side_effect=error) as rename,
              patch.object(browser.time, "sleep", side_effect=modify),
              self.assertRaisesRegex(pkg_lock.BrowserPackageLockError, "locked package 'asset': expected sha256:")):
            browser.publish_bundle(bundle, output, recheck=verify)
        self.assertEqual(rename.call_count, 1)
        self.assertFalse(output.exists())

    def test_publication_marker_blocks_capture_and_recheck_without_cleanup(self):
        marker = self.root / pkg_lock.UPDATE_MARKER
        expected = r"\.ouro-pkg-update: package publication or recovery is pending"
        marker.write_bytes(b"pending")
        with self.assertRaisesRegex(pkg_lock.BrowserPackageLockError, expected):
            self.capture()
        self.assertEqual(marker.read_bytes(), b"pending")
        marker.unlink()

        lstat = Path.lstat
        with (patch.object(Path, "lstat", lambda path: SimpleNamespace(st_mode=stat.S_IFLNK) if path == marker else lstat(path)),
              self.assertRaisesRegex(pkg_lock.BrowserPackageLockError, expected)):
            self.capture()

        lock, sources = self.capture()
        scan = pkg_lock.hash_package

        def start_publication(*args):
            result = scan(*args)
            marker.mkdir()
            (marker / "pending").write_bytes(b"restore")
            return result

        with (patch.object(pkg_lock, "hash_package", side_effect=start_publication),
              self.assertRaisesRegex(pkg_lock.BrowserPackageLockError, expected)):
            lock.verify(sources)
        self.assertEqual((marker / "pending").read_bytes(), b"restore")
        with self.assertRaisesRegex(pkg_lock.BrowserPackageLockError, expected):
            lock.verify(sources)


def check_locked_project(command, node, work):
    project = work / "locked-project"
    notice_name = "docs/LICENSE-MIT.txt"
    notice_body = b"Package notice\n"
    source, lock, locked = write_locked_fixture(project, {notice_name: notice_body})
    output = work / "locked-library"
    args = [*command, source, "--project-root", project, "--locked"]
    subprocess.run([*args, "--out", output], check=True, timeout=30, cwd=ROOT)
    manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["packageLock"] == {
        "lockVersion": 2, "sha256": digest(lock), "packages": {"asset": locked["digest"]},
        "components": {"asset": {"version": locked["version"], "notices": {
            notice_name: browser.sha256_bytes(notice_body),
        }}},
    }
    assert manifest["sourceUnits"][LOCKED_HELPER] == digest(project / LOCKED_HELPER)
    assert manifest["buildInputs"]["runtime/browser/abi.mjs"] == digest(output / "abi.mjs")
    c_inputs = manifest["cInputs"]
    assert c_inputs["clangArgs"].keys() == c_inputs["translationUnits"].keys()
    for name, flags in c_inputs["clangArgs"].items():
        assert flags[flags.index("-c") + 1] == name
        assert flags[flags.index("--sysroot") + 1] == "emscripten/cache/sysroot"
    assert c_inputs["lldArgs"][-2:] == ["-o", "generated/linked.wasm"]
    subprocess.run([node, "--input-type=module", "-e", NODE_PROBE, output, output / "abi.mjs"],
                   check=True, timeout=15, cwd=ROOT)
    (project / LOCKED_PAYLOAD).write_bytes(b"\x00\xfe\x01")
    declined = work / "locked-declined"
    result = subprocess.run([*args, "--out", declined], capture_output=True, timeout=15, cwd=ROOT)
    assert result.returncode == 1 and not declined.exists() and b"locked package 'asset': expected sha256:" in result.stderr, result


def check_external_project(command, node, work):
    project = work / "extension-project"
    source = project / "src/main.ouro"
    helper = source.with_name("helper.ouro")
    source.parent.mkdir(parents=True)
    source.write_text(
        'import "../runtime/word_u64.ouro" as Word;\nimport "helper.ouro" as Helper;\n'
        'def identity_u64 (input : Word.MachineU64) : Word.MachineU64 := Helper.pass_word input;\n',
        encoding="utf-8",
    )
    helper.write_text(
        'import "../runtime/word_u64.ouro" as Word;\nimport "../std/types.ouro";\n'
        'def pass_word (input : Word.MachineU64) : Word.MachineU64 :=\n'
        '  match True with | True => input | False => input end;\n',
        encoding="utf-8",
    )
    output = work / "external"
    subprocess.run([*command, source, "--project-root", project, "--out", output], check=True, timeout=60, cwd=ROOT)
    manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["source"]["path"] == "src/main.ouro"
    assert manifest["sourceUnits"] == {
        U64_TYPES.as_posix(): digest(ROOT / U64_TYPES), BOOL_TYPES.as_posix(): digest(ROOT / BOOL_TYPES),
        "src/main.ouro": digest(source), "src/helper.ouro": digest(helper),
    }
    relocated = work / "relocated extension"
    shutil.copytree(project, relocated)
    second_output = work / "relocated-library"
    subprocess.run([*command, relocated / "src/main.ouro", "--project-root", relocated,
                    "--out", second_output], check=True, timeout=60, cwd=ROOT)
    for name in ("module.wasm", "abi.json", "abi.mjs", "manifest.json"):
        if digest(output / name) != digest(second_output / name):
            raise AssertionError(f"relocated project changed {name}")
    subprocess.run(
        [node, "--input-type=module", "-e", NODE_U64_PROBE, output, output / "abi.mjs"],
        check=True, timeout=30, cwd=ROOT,
    )


def check_declared_library(command, node, work):
    source = ROOT / "tests/browser/checked_wasm_library.ouro"
    selected_abi = source.with_name("checked_wasm_library_abi.json")
    schema = json.loads(selected_abi.read_text(encoding="utf-8"))
    output = work / "declared-library"
    subprocess.run([*command, source, "--abi", selected_abi, "--out", output], check=True, timeout=60, cwd=ROOT)
    assert json.loads((output / "abi.json").read_text(encoding="utf-8")) == schema
    assert not (output / "debug-map.json").exists()
    subprocess.run(
        [node, "--input-type=module", "-e", NODE_LIBRARY_PROBE, output, output / "abi.mjs"],
        check=True, timeout=30, cwd=ROOT,
    )

    next(entry for entry in schema["exports"] if entry["name"] == "choose")["result"] = "bool"
    wrong_schema = work / "wrong-browser-library-abi.json"
    wrong_schema.write_text(json.dumps(schema), encoding="utf-8")
    declined = work / "declined-library"
    result = subprocess.run(
        [*command, source, "--abi", wrong_schema, "--out", declined],
        capture_output=True, timeout=60, cwd=ROOT,
    )
    if (result.returncode != 1 or declined.exists() or b"Ouro check and C emission" not in result.stderr
            or b"type mismatch" not in result.stderr):
        raise AssertionError(f"expected declared library type mismatch without publication: {result}")


def wasm_functions_and_exports(validator, wasm, validated):
    wat = subprocess.run(
        [validator, wasm, "--print", "-o", validated],
        check=True, timeout=30, cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
        env=dict(browser.build_environment(), BINARYEN_CORES="1"),
    ).stdout
    functions = re.findall(r"^ \(func (\$[^\s()]+)", wat, re.MULTILINE)
    exported = dict(re.findall(r'^ \(export "([^"]+)" \(func (\$[^\s()]+)\)\)$', wat, re.MULTILINE))
    return functions, exported


def check_debug_maps(command, node, validator, work):
    scalar = ROOT / "tests/browser/checked_wasm_library.ouro"
    schema = {
        "abiVersion": 1,
        "imports": [],
        "exports": [
            ScalarExport("choose", ("bool", "u64", "u64"), "u64").schema(),
            ScalarExport("echo_unselected", ("bool",), "bool").schema(),
        ],
    }
    requested = work / "debug-map-abi.json"
    requested.write_text(json.dumps(schema), encoding="utf-8")
    scalar_out, bytes_out = work / "debug-scalar", work / "debug-bytes"
    cases = (
        (scalar, scalar_out, ["--abi", requested],
         (("choose", "choose", "ouro_browser_entry_0"), ("echo_unselected", "echo_unselected", "ouro_browser_entry_1"))),
        (ROOT / "tests/browser/checked_wasm_bytes.ouro", bytes_out, ["--signature", "bytes", "--export", "increment_first"],
         (("increment_first", "invoke_bytes", "invoke_bytes"),)),
    )
    for source, output, flags, expected in cases:
        subprocess.run([*command, source, *flags, "--debug-map", "--out", output],
                       check=True, timeout=60, cwd=ROOT)
        wasm = output / "module.wasm"
        mapping = json.loads((output / "debug-map.json").read_text(encoding="utf-8"))
        assert mapping["kind"] == "ouro.browser-debug-map.v1"
        assert mapping["source"] == {"path": source.relative_to(ROOT).as_posix(), "sha256": digest(source)}
        assert mapping["moduleSha256"] == digest(wasm)
        receipt = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
        assert set(receipt["artifacts"]) == {"module.wasm", "abi.json", "abi.mjs"}
        functions, exported = wasm_functions_and_exports(validator, wasm, work / f"{output.name}-validated.wasm")
        data = source.read_bytes()
        for index, (row, (name, wasm_export, c_entry)) in enumerate(zip(mapping["exports"], expected, strict=True)):
            name_bytes = name.encode("ascii")
            start = data.index(b"def " + name_bytes) + len(b"def ")
            assert row == {
                "name": name,
                "sourceSpan": {"startByte": start, "endByte": start + len(name_bytes),
                               "line": data.count(b"\n", 0, start) + 1,
                               "byteColumn": start - data.rfind(b"\n", 0, start)},
                "checkedEntry": wrapper_name(index),
                "cEntry": c_entry,
                "wasmExport": wasm_export,
                "functionIndex": functions.index(exported[wasm_export]),
            }
            assert exported[wasm_export] == "$" + c_entry
    probe = work / "debug-probe.json"
    probe.write_text('{"export":"echo_unselected","arguments":[true],"result":true}\n', encoding="utf-8")
    extension = work / "debug-extension"
    subprocess.run([node, ROOT / "scripts/browser_extension.mjs", "chrome", scalar_out / "module.wasm",
                    scalar_out / "abi.json", probe, extension, "--compiler-receipt", scalar_out / "manifest.json"],
                   check=True, timeout=30, cwd=ROOT)
    assert not list(extension.rglob("debug-map.json"))


NODE_WASM_CONFORMANCE = """
import { readFileSync } from "node:fs";
import { pathToFileURL } from "node:url";
const root = pathToFileURL(process.argv[1] + "/");
const { checkWasmConformance } = await import(new URL("tests/browser/wasm_conformance.mjs", root));
const readBytes = (name) => readFileSync(new URL(name, root));
await checkWasmConformance(readBytes);
const { checkPublicDigest } = await import(new URL("tests/browser/extension_host_conformance.mjs", root));
const { createTaskScheduler } = await import(new URL("runtime/browser/tasks.mjs", root));
const scheduler = createTaskScheduler();
try {
    await checkPublicDigest(readBytes, scheduler);
} finally {
    scheduler.close();
}
"""


def check_async_app(command: list, project: Path, output: Path) -> None:
    fixture = Path("tests/browser/checked_wasm_async_app.ouro")
    build = [*command, "--signature", "bytes", "--export", "step_digest"]
    subprocess.run([*build, ROOT / fixture, "--out", output], check=True, timeout=60, cwd=ROOT)
    receipt = json.loads((output / "manifest.json").read_bytes())
    units = (fixture, Path("std/natx.ouro"), Path("std/data.ouro"), Path("std/prelude.ouro"), Path("std/types.ouro"))
    assert receipt["sourceUnits"] == {unit.as_posix(): digest(ROOT / unit) for unit in units}

    invalid = project / fixture
    invalid.parent.mkdir(parents=True)
    invalid.write_bytes((ROOT / fixture).read_bytes() + b"\ndef invalid_digest_result : Nat := True;\n")
    declined = project / "declined"
    result = subprocess.run(
        [*build, invalid, "--project-root", project, "--out", declined],
        capture_output=True, timeout=30, cwd=ROOT, check=False,
    )
    if (result.returncode != 1 or declined.exists() or b"Ouro check and C emission" not in result.stderr
            or b"type mismatch" not in result.stderr):
        raise AssertionError(f"expected invalid digest application source to be rejected: {result}")


def check_wasm_conformance(args: argparse.Namespace, work: Path, command: list) -> None:
    work.mkdir()
    package = work / "extension"
    package.mkdir()
    check_async_app(command, work / "invalid-async-app", package / "async-app")
    target = browser.BROWSER_WASM_TARGET
    env = browser.build_environment()
    tools = browser.prepare_wasm_tools(
        args.llvm_bin.resolve(strict=True), args.emscripten_root.resolve(strict=True),
        args.wasm_opt.resolve(strict=True), args.node, work, env,
    )
    compiler = args.compiler.resolve(strict=True)
    fixtures = (
        ("closure", "hold_choice", "retained-closure.wasm",
         ("begin_choice", "complete_choice", "cancel_choice", "reuse_scopes", "live_bytes")),
        ("packed_bytes", "packed_prefix_matches", "packed-bytes.wasm",
         ("packed_size", "packed_storage_bytes", "packed_check_prefix", "packed_read_byte")),
    )
    for name, export, wasm_name, exports in fixtures:
        fixture = Path(f"tests/browser/checked_wasm_{name}.ouro")
        fixture_work = work / name
        fixture_work.mkdir()
        sources = capture_browser_sources(ROOT, fixture.as_posix())
        checked = browser.emit_c(compiler, fixture.as_posix(), sources, fixture_work, env)
        bridge = fixture_work / "bridge.c"
        bridge.write_text(
            '#include "ouro_rt.h"\n\n'
            + target.c_layout_assertions() + "\n\n"
            + browser.checked_export_lookup(export) + "\n"
            + (ROOT / fixture.with_suffix(".c")).read_text(encoding="utf-8"),
            encoding="utf-8", newline="\n",
        )
        browser.compile_browser_wasm(checked, bridge, tools, target, exports,
                                     package / wasm_name, fixture_work, env)
    # Keep a test-only instance with memory visible so the probe can grow it.
    shutil.copyfile(work / "packed_bytes/linked.wasm", package / "packed-diagnostic.wasm")
    (package / "memory-export.txt").write_text(browser.LINKER_MEMORY_EXPORT, encoding="ascii")
    for name in ("runtime/browser/abi.mjs", "runtime/browser/crypto-provider.mjs",
                 "runtime/browser/storage.mjs", "runtime/browser/tasks.mjs",
                 "tests/browser/checked_wasm_async_app.mjs", "tests/browser/checked_wasm_closure.mjs",
                 "tests/browser/checked_wasm_packed_bytes.mjs",
                 "tests/browser/extension_host_conformance.mjs", "tests/browser/wasm_conformance.mjs",
                 "tests/browser/wasm_conformance_assert.mjs"):
        destination = package / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, destination)
    browser.run_phase(
        "Wasm conformance in Node",
        [tools.node, "--input-type=module", "-e", NODE_WASM_CONFORMANCE, package],
        work, env,
    )
    print(f"WASM_CONFORMANCE_PASS Node.js {tools.evidence['nodeVersion']}")
    if args.conformance_out is not None:
        shutil.copyfile(ROOT / "tests/browser/wasm_conformance.html", package / "conformance.html")
        (package / "webextension").mkdir()
        (package / "webextension/background.mjs").write_text(
            "chrome.runtime.onInstalled.addListener(() => {});\n", encoding="utf-8", newline="\n",
        )
        browser.write_json(package / "manifest.json", {
            "manifest_version": 3,
            "name": "Ouro Wasm conformance",
            "version": "1.0.0",
            "background": {"service_worker": "webextension/background.mjs", "type": "module"},
            "content_security_policy": {
                "extension_pages": "script-src 'self' 'wasm-unsafe-eval'; object-src 'self'; connect-src 'self';",
            },
        })
        package.rename(args.conformance_out)


def check_uleb128(command, node, validator, work):
    fixture = ROOT / "tests/browser/checked_wasm_uleb128.ouro"
    output = work / "uleb128"
    subprocess.run(
        [*command, fixture, "--signature", "bytes", "--export", "probe_uleb128",
         "--optimize-size", "--debug-map", "--out", output],
        check=True, timeout=60, cwd=ROOT,
    )
    manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["sourceUnits"] == {
        path.relative_to(ROOT).as_posix(): digest(path)
        for path in (fixture, ROOT / "std/leb128.ouro", ROOT / BOOL_TYPES)
    }
    c_inputs = manifest["cInputs"]
    assert c_inputs["clangArgs"]
    assert all(args.count("-Oz") == 1 and "-O2" not in args for args in c_inputs["clangArgs"].values())
    assert c_inputs["lldArgs"].count("--strip-all") == 1 and "--strip-debug" not in c_inputs["lldArgs"]
    wasm = output / "module.wasm"
    mapping = json.loads((output / "debug-map.json").read_bytes())
    assert mapping["moduleSha256"] == digest(wasm) == manifest["artifacts"]["module.wasm"]["sha256"]
    mapped, = mapping["exports"]
    assert mapped["name"] == "probe_uleb128" and mapped["wasmExport"] == browser.BYTES_INVOKE_EXPORT
    functions, exported = wasm_functions_and_exports(validator, wasm, work / "uleb128-validated.wasm")
    assert mapped["functionIndex"] == functions.index(exported[mapped["wasmExport"]])
    subprocess.run([node, fixture.with_suffix(".mjs"), output], check=True, timeout=30, cwd=ROOT)


def measure_byte_validation_heap(args, work):
    fixture = Path("tests/browser/checked_wasm_byte_validation.ouro")
    observer = ROOT / "tests/browser/checked_wasm_byte_validation_heap.c"
    bindings = browser.library_bindings(fixture, SimpleNamespace(abi=None, signature="bytes", export="probe_byte_validation"))
    compiler = args.compiler.resolve(strict=True)
    compiler_hash = digest(compiler)
    env = browser.build_environment()
    tools = browser.prepare_wasm_tools(args.llvm_bin.resolve(strict=True), args.emscripten_root.resolve(strict=True),
                                       args.wasm_opt.resolve(strict=True), args.node, work, env)
    sources = capture_browser_sources(ROOT, fixture.as_posix(), *bindings.type_sources)
    checked = browser.emit_checked_c(compiler, fixture, sources, bindings.declarations, work, env,
                                     exports=bindings.abi["exports"])
    prefix = bindings.bridge.encode("utf-8")
    bridge = work / "entry.c"
    bridge.write_bytes(prefix + b"\n" + observer.read_bytes())
    wasm = work / "byte-validation-heap.wasm"
    exports = (*bindings.wasm_exports, "diagnostic_alloc_bytes", "diagnostic_live_bytes")
    inputs, _, wasm_hash = browser.compile_browser_wasm(checked, bridge, tools, bindings.target, exports, wasm, work, env)
    identity = work / "identity.json"
    browser.write_json(identity, {
        "wasmSha256": wasm_hash, "checkedCSha256": digest(checked),
        "exactBridgePrefixSha256": browser.sha256_bytes(prefix),
        "sourceUnits": {name: browser.sha256_bytes(data) for name, data in sources.items()},
        "toolchain": tools.checked_evidence(compiler, compiler_hash),
        "target": bindings.target.metadata(browser.supported_intrinsics(inputs)),
    })
    subprocess.run([tools.node, observer.with_suffix(".mjs"), wasm, identity, args.byte_heap_report],
                   check=True, timeout=30, cwd=ROOT)


def check_byte_libraries(command, node, work):
    fixtures = (
        ("byte_validation", ("std/byte_validation.ouro",)),
        ("hex", ("std/hex.ouro",)),
        ("byte_view", ("std/byte_view.ouro", "std/byte_validation.ouro", "std/prelude.ouro")),
    )
    for name, imports in fixtures:
        fixture = Path(f"tests/browser/checked_wasm_{name}.ouro")
        output = work / name.replace("_", "-")
        subprocess.run([*command, ROOT / fixture, "--signature", "bytes", "--export", f"probe_{name}", "--out", output],
                       check=True, timeout=60, cwd=ROOT)
        receipt = json.loads((output / "manifest.json").read_bytes())
        expected_sources = {
            path: digest(ROOT / path) for path in (fixture.as_posix(), BOOL_TYPES.as_posix(), *imports)
        }
        actual_sources = receipt["sourceUnits"]
        if actual_sources != expected_sources:
            differing = sorted(path for path in actual_sources.keys() | expected_sources.keys()
                               if path not in expected_sources or actual_sources.get(path) != expected_sources[path])
            raise AssertionError(f"{fixture.as_posix()}: sourceUnits mismatch for {', '.join(differing)}")
        subprocess.run([node, ROOT / fixture.with_suffix(".mjs"), output], check=True, timeout=30, cwd=ROOT)


def check_owned_bytes(command, node, validator, work):
    fixture = ROOT / "tests/browser/checked_wasm_bytes.ouro"
    project = work / "byte-project"
    source = project / "src/codec/main.ouro"
    source.parent.mkdir(parents=True)
    source.write_bytes(fixture.read_bytes())
    output = work / "owned-bytes"
    project_command = [*command, "--signature", "bytes", "--project-root", project]
    subprocess.run(
        [*project_command, source, "--export", "increment_first", "--out", output],
        check=True, timeout=60, cwd=ROOT,
    )
    manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["target"]["profile"] == "wasm32-browser-bytes-v1"
    assert manifest["sourceUnits"] == {
        BOOL_TYPES.as_posix(): digest(ROOT / BOOL_TYPES),
        source.relative_to(project).as_posix(): digest(fixture),
    }
    c_inputs = manifest["cInputs"]
    assert c_inputs["clangArgs"]
    assert all(args.count("-O2") == 1 and "-Oz" not in args for args in c_inputs["clangArgs"].values())
    assert c_inputs["lldArgs"].count("--strip-debug") == 1 and "--strip-all" not in c_inputs["lldArgs"]
    assert set(manifest["artifacts"]) == {"module.wasm", "abi.json", "abi.mjs"}
    for artifact, identity in manifest["artifacts"].items():
        assert digest(output / artifact) == identity["sha256"]
    subprocess.run([node, fixture.with_suffix(".mjs"), output], check=True, timeout=30, cwd=ROOT)

    invalid = source.with_name("invalid.ouro")
    invalid.write_bytes(fixture.read_bytes() + b"\ndef unused : Nat := True;\n")
    for entry, export in ((source, "first_or_zero"), (invalid, "increment_first")):
        declined = work / f"declined-{export}"
        result = subprocess.run(
            [*project_command, entry, "--export", export, "--out", declined],
            capture_output=True, timeout=30, cwd=ROOT, check=False,
        )
        assert result.returncode == 1 and not declined.exists(), result
        assert b"Ouro check and C emission" in result.stderr and b"type mismatch" in result.stderr, result
    string_output = work / "unsupported-string"
    result = subprocess.run(
        [*command, ROOT / "tests/browser/unsupported_wasm_string_length.ouro", "--signature", "bytes",
         "--export", "text_byte_length", "--out", string_output],
        capture_output=True, timeout=30, cwd=ROOT,
    )
    assert result.returncode == 1 and not string_output.exists(), result
    assert b"compile checked.c: exit 1" in result.stderr, result
    assert b"unsupported browser String primitive ouro.string.length" in result.stderr, result
    check_uleb128(command, node, validator, work)
    check_byte_libraries(command, node, work)


def check_u64_shift_refusal(command, work, operation, *, valid_signature):
    name = f"unsupported-{operation}" if valid_signature else "invalid-shift-signature"
    entry = work / f"{name}.ouro"
    count_type = "Count" if valid_signature else "MachineU64"
    count_declaration = 'intrinsic Count : Type := "ouro.u32";\n' if valid_signature else ""
    entry.write_text(
        f'import "../../runtime/word_u64.ouro";\n{count_declaration}'
        f'intrinsic shift : MachineU64 -> {count_type} -> MachineU64 := "ouro.u64.{operation}";\n'
        f'def use_shift (word : MachineU64) (count : {count_type}) : MachineU64 := shift word count;\n'
        'def identity_u64 (word : MachineU64) : MachineU64 := word;\n',
        encoding="utf-8",
    )
    declined = work / name
    result = subprocess.run(
        [*command, entry, "--signature", "u64", "--export", "identity_u64", "--out", declined],
        capture_output=True, timeout=30, cwd=ROOT,
    )
    assert result.returncode == 1 and not declined.exists(), result
    if valid_signature:
        assert b"compile checked.c: exit 1" in result.stderr, result
        assert f"unsupported browser U64 primitive ouro.u64.{operation}".encode() in result.stderr, result
    else:
        assert b"Ouro check and C emission: exit 1" in result.stderr, result
        assert b"<input>: declared type is not a type in shift" in result.stderr.splitlines(), result


def check_u64_arithmetic(command, node, work):
    source = ROOT / "tests/browser/checked_wasm_u64_arithmetic.ouro"
    abi = source.with_name("checked_wasm_u64_arithmetic_abi.json")
    output = work / "u64-arithmetic"
    (work / "shift-declarations.ouro").write_text(
        'import "../../runtime/word_u64.ouro";\n'
        'intrinsic Count : Type := "ouro.u32";\n'
        'intrinsic shift_left : MachineU64 -> Count -> MachineU64 := "ouro.u64.shl";\n'
        'intrinsic shift_right : MachineU64 -> Count -> MachineU64 := "ouro.u64.shr";\n',
        encoding="utf-8",
    )
    entry = work / "arithmetic.ouro"
    entry.write_bytes(b'import "shift-declarations.ouro" as UnusedShifts;\n' + source.read_bytes())
    subprocess.run([*command, entry, "--abi", abi, "--out", output], check=True, timeout=60, cwd=ROOT)
    subprocess.run([node, source.with_suffix(".mjs"), output], check=True, timeout=30, cwd=ROOT)
    receipt = json.loads((output / "manifest.json").read_bytes())
    assert sorted(receipt["target"]["supported_intrinsics"]) == [
        "ouro.u64.add.checked",
        "ouro.u64.add.wrap",
        "ouro.u64.and",
        "ouro.u64.div.checked",
        "ouro.u64.eq",
        "ouro.u64.lt",
        "ouro.u64.mul.checked",
        "ouro.u64.mul.wrap",
        "ouro.u64.or",
        "ouro.u64.rem.checked",
        "ouro.u64.sub.checked",
        "ouro.u64.sub.wrap",
        "ouro.u64.xor",
    ]
    assert receipt["cInputs"]["files"]["runtime/browser/u64.c"] == digest(browser.U64_RUNTIME)
    assert receipt["cInputs"]["files"]["runtime/browser_u64_ops.h"] == digest(browser.U64_HEADER)

    for operation in ("shl", "shr"):
        check_u64_shift_refusal(command, work, operation, valid_signature=True)
    check_u64_shift_refusal(command, work, "shr", valid_signature=False)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("compiler", "llvm-bin", "emscripten-root", "wasm-opt"):
        parser.add_argument(f"--{flag}", required=True, type=Path)
    parser.add_argument("--node", default="node")
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument("--conformance-only", action="store_true", help="run the checked Wasm conformance probes")
    scope.add_argument("--bytes-only", action="store_true", help="verify the checked owned byte profile")
    scope.add_argument("--arithmetic-only", action="store_true", help="verify checked browser U64 operations")
    scope.add_argument("--byte-heap-report", type=Path, help="measure the byte validation fixture and write a new JSON report")
    parser.add_argument("--conformance-out", type=Path, help="fresh _build directory for the browser conformance extension")
    args = parser.parse_args()
    common = [
        sys.executable, "-B", ROOT / "scripts/browser_wasm_build.py",
        "--compiler", args.compiler.resolve(), "--llvm-bin", args.llvm_bin.resolve(),
        "--emscripten-root", args.emscripten_root.resolve(), "--wasm-opt", args.wasm_opt.resolve(),
        "--node", args.node,
    ]
    build_dir = ROOT / "_build"
    build_dir.mkdir(exist_ok=True)
    if args.conformance_out is not None:
        if args.bytes_only or args.arithmetic_only or args.byte_heap_report:
            parser.error("--conformance-out requires conformance tests")
        output = args.conformance_out.absolute()
        if output.exists() or output.is_symlink() or output.parent.resolve() != build_dir:
            parser.error("--conformance-out requires a fresh path directly under _build")
        args.conformance_out = output
    if args.byte_heap_report is not None:
        args.byte_heap_report = args.byte_heap_report.absolute()
        if os.path.lexists(args.byte_heap_report) or not args.byte_heap_report.parent.is_dir():
            parser.error("--byte-heap-report requires a new file in an existing directory")
    if not (args.bytes_only or args.arithmetic_only or args.conformance_only or args.byte_heap_report):
        tests = unittest.defaultTestLoader.loadTestsFromModule(sys.modules[__name__])
        if not unittest.TextTestRunner().run(tests).wasSuccessful():
            return 1
    with tempfile.TemporaryDirectory(dir=build_dir, prefix="browser-wasm-test-") as temporary:
        work = Path(temporary)
        if args.byte_heap_report is not None:
            measure_byte_validation_heap(args, work)
            return 0
        if args.arithmetic_only:
            check_u64_arithmetic(common, args.node, work)
            print("BROWSER_U64_ARITHMETIC_BUILD_TEST_OK")
            return 0
        if not args.conformance_only:
            check_owned_bytes(common, args.node, args.wasm_opt.resolve(), work)
        if args.bytes_only:
            print("BROWSER_BYTES_BUILD_TEST_OK")
            return 0
        check_wasm_conformance(args, work / "wasm-conformance", common)
        if args.conformance_only:
            return 0
        check_u64_arithmetic(common, args.node, work)
        helper = work / "helper.ouro"
        helper.write_bytes((ROOT / "tests/browser/checked_wasm_bool.ouro").read_bytes())
        source = work / "modular.ouro"
        source.write_text(
            'import "../../std/types.ouro";\nimport "helper.ouro" as Helper;\n'
            'def invert (input : Bool) : Bool := Helper.invert input;\n',
            encoding="utf-8",
        )
        outputs = [work / "first", work / "second"]
        bool_command = [*common, "--export", "invert"]
        for output in outputs:
            subprocess.run([*bool_command, source, "--out", output], check=True, timeout=60, cwd=ROOT)
        first, second = outputs
        manifest = json.loads((first / "manifest.json").read_text(encoding="utf-8"))
        assert manifest["sourceUnits"] == {
            path.relative_to(ROOT).as_posix(): digest(path)
            for path in (ROOT / BOOL_TYPES, helper, source)
        }
        assert digest(first / "manifest.json") == digest(second / "manifest.json")
        for name in ("module.wasm", "abi.json", "abi.mjs"):
            assert digest(first / name) == digest(second / name) == manifest["artifacts"][name]["sha256"], name
        subprocess.run(
            [args.node, "--input-type=module", "-e", NODE_PROBE, first, first / "abi.mjs"],
            check=True, timeout=30, cwd=ROOT,
        )
        invalid = work / "invalid.ouro"
        invalid.write_text(
            'import "../../std/types.ouro";\ndef invert (input : Bool) : Bool := Type;\n',
            encoding="utf-8",
        )
        declined = work / "declined"
        run = subprocess.run(
            [*bool_command, invalid, "--out", declined], capture_output=True, timeout=60, cwd=ROOT,
        )
        if run.returncode != 1 or declined.exists() or b"Ouro check and C emission" not in run.stderr:
            raise AssertionError(f"expected source rejection without publication: {run}")

        u64_source = ROOT / "tests/browser/checked_wasm_u64.ouro"
        u64_command = [*common, "--signature", "u64", "--export", "identity_u64"]
        u64_output = work / "u64"
        subprocess.run([*u64_command, u64_source, "--out", u64_output], check=True, timeout=60, cwd=ROOT)
        u64_manifest = json.loads((u64_output / "manifest.json").read_text(encoding="utf-8"))
        assert u64_manifest["target"]["profile"] == "wasm32-browser-u64-v1"
        assert u64_manifest["sourceUnits"] == {
            path.relative_to(ROOT).as_posix(): digest(path) for path in (ROOT / U64_TYPES, u64_source)
        }
        subprocess.run(
            [args.node, "--input-type=module", "-e", NODE_U64_PROBE, u64_output, u64_output / "abi.mjs"],
            check=True, timeout=30, cwd=ROOT,
        )

        wrong_word = work / "wrong_word.ouro"
        wrong_word.write_text(
            'import "../../std/types.ouro";\ndef identity_u64 (input : Nat) : Nat := input;\n',
            encoding="utf-8",
        )
        declined_word = work / "declined_word"
        run = subprocess.run(
            [*u64_command, wrong_word, "--out", declined_word], capture_output=True, timeout=60, cwd=ROOT,
        )
        source_name = wrong_word.relative_to(ROOT).as_posix()
        expected_context = (
            f"{source_name}:2:5: checking browser export identity_u64 (expected MachineU64 -> MachineU64)"
        ).encode()
        checker_error = f"type mismatch in {wrapper_name(0)}".encode()
        if (run.returncode != 1 or declined_word.exists() or expected_context not in run.stderr
                or checker_error not in run.stderr or b"CHECK_FAIL:" not in run.stderr):
            raise AssertionError(f"expected U64 signature rejection without publication: {run}")
        check_export_location_with_compiler(args.compiler.resolve(), work / "export-location")

        native_alias = work / "native_alias.ouro"
        native_alias.write_text(
            'import "../../runtime/native_types.ouro" as Native exposing (U64, U32, u32_to_u64);\n'
            'import "../../runtime/word_u64.ouro" as Word;\n'
            'def as_native (value : Word.MachineU64) : Native.U64 := value;\n'
            'def as_machine (value : U64) : Word.MachineU64 := value;\n'
            'def widen (value : U32) : Word.MachineU64 := u32_to_u64 value;\n',
            encoding="utf-8",
        )
        native_entry = native_alias.relative_to(ROOT).as_posix()
        native_units = capture_browser_sources(ROOT, native_entry)
        native_flags = [part for name in native_units for part in ("--unit", name)]
        native_check = subprocess.run(
            [args.compiler.resolve(), "check", native_entry, "8000", *native_flags],
            capture_output=True, check=True, timeout=30, cwd=ROOT,
        )
        if b"CHECK_OK" not in native_check.stdout.splitlines():
            raise AssertionError(f"expected checked native U64 alias: {native_check}")
        check_external_project(u64_command, args.node, work)
        check_locked_project(bool_command, args.node, work)
        check_declared_library(common, args.node, work)
        check_debug_maps(common, args.node, args.wasm_opt.resolve(), work)
    print("BROWSER_BUILD_TEST_OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
