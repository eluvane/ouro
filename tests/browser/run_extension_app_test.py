#!/usr/bin/env python3
"""Check the maximum app acceptance inputs without opening a browser."""

from contextlib import redirect_stderr, redirect_stdout
from hashlib import sha256
from importlib.util import module_from_spec, spec_from_file_location
from io import StringIO
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, patch
from zipfile import ZipFile

import extension_artifacts as artifacts
import run_extension_app
import run_firefox_extension as firefox


class MaximumAppAssetsTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.package = root / "extension"
        self.receipt_file = root / "library.json"
        self.assets = {name: artifacts.read_asset(artifacts.ROOT, source)
                       for name, source in artifacts.MAXIMUM_APP_SOURCES.items()}
        self.assets["module.wasm"] = b"\x00asm\x01\x00\x00\x00"
        self.assets["abi.json"] = artifacts.read_asset(artifacts.ROOT, f"{artifacts.MAXIMUM_SAMPLE}/exports.json")
        units = {name: sha256(artifacts.read_asset(artifacts.ROOT, name)).hexdigest()
                 for name in artifacts.MAXIMUM_SOURCE_UNITS}
        main = f"{artifacts.MAXIMUM_SAMPLE}/maximum.ouro"
        self.receipt = {
            "kind": "ouro.browser-library.v1",
            "source": {"path": main, "sha256": units[main]},
            "sourceUnits": units,
            "target": {"abi_version": 1, "profile": "wasm32-browser-scalar-v1"},
            "artifacts": {name: {"sha256": sha256(self.assets[name]).hexdigest()}
                          for name in artifacts.LIBRARY_ARTIFACTS},
        }

    def write_package(self, profile, *, manifest_fields=None):
        background = {"service_worker": "background.mjs"} if profile == "chrome" else {"scripts": ["background.mjs"]}
        manifest = {
            "manifest_version": 3,
            "name": "Unsigned integer maximum",
            "version": "1.0.0",
            "background": {**background, "type": "module"},
            "action": {"default_popup": "popup.html"},
            "content_security_policy": {"extension_pages": f"{artifacts.PROBE_CSP}; style-src 'self'; img-src 'self'"},
        }
        self.assets["manifest.json"] = json.dumps({**manifest, **(manifest_fields or {})}).encode()
        receipt_bytes = json.dumps(self.receipt).encode()
        self.receipt_file.write_bytes(receipt_bytes)
        build = {
            "kind": "ouro.browser-extension-app.v1",
            "profile": profile,
            "libraryProfile": "wasm32-browser-scalar-v1",
            "compilerReceiptSha256": sha256(receipt_bytes).hexdigest(),
            "sha256": {name: sha256(data).hexdigest() for name, data in self.assets.items()},
        }
        for name, data in {**self.assets, "build.json": json.dumps(build).encode()}.items():
            path = self.package / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)

    def verify(self, profile="chrome"):
        return artifacts.maximum_app_assets(self.package, self.receipt_file, profile=profile)

    def test_returns_the_verified_snapshots_for_each_profile(self):
        for profile in ("chrome", "firefox"):
            self.write_package(profile)
            accepted = self.verify(profile)
            self.assertEqual({name: accepted[name] for name in self.assets}, self.assets)

    def test_manifest_permissions_fail_even_with_matching_record(self):
        self.write_package("chrome", manifest_fields={"permissions": ["storage"]})
        with self.assertRaisesRegex(ValueError, "expected the repository chrome maximum app manifest"):
            self.verify()

    def test_rejects_sample_assets_and_library_bytes_changed_independently(self):
        self.assets["module.wasm"] += b"\n"
        self.write_package("chrome")
        with self.assertRaisesRegex(ValueError, "module.wasm hash differs from the compiler receipt"):
            self.verify()
        self.assets["module.wasm"] = self.assets["module.wasm"][:-1]

        self.assets["popup.mjs"] += b"\n"
        self.write_package("chrome")
        with self.assertRaisesRegex(ValueError, "popup.mjs differs from the repository maximum app asset"):
            self.verify()

    def test_rejects_a_receipt_for_different_source_bytes(self):
        self.receipt["sourceUnits"]["runtime/word_u64_ops.ouro"] = "0" * 64
        self.write_package("chrome")
        with self.assertRaisesRegex(ValueError, "source hashes differ"):
            self.verify()

    def test_rejects_unrecorded_shipped_files(self):
        self.write_package("chrome")
        (self.package / "unrecorded.js").write_bytes(b"")
        with self.assertRaisesRegex(ValueError, "unrecorded shipped asset unrecorded.js"):
            self.verify()

    def test_invalid_package_stops_before_browser_dispatch(self):
        self.write_package("firefox", manifest_fields={"permissions": ["storage"]})
        argv = ["run_extension_app.py", "--engine", "firefox", "--executable", sys.executable,
                str(self.package), str(self.receipt_file)]
        with (patch.object(sys, "argv", argv), patch.object(run_extension_app, "run_firefox") as launch,
              redirect_stderr(StringIO()) as errors):
            self.assertEqual(run_extension_app.main(), 1)
        launch.assert_not_called()
        self.assertIn("expected the repository firefox maximum app manifest", errors.getvalue())

    def test_opt_in_writes_one_sample_bound_to_the_verified_assets(self):
        self.write_package("chrome")
        report_path = self.receipt_file.with_name("navigation.json")
        argv = ["run_extension_app.py", "--engine", "chromium", "--executable", sys.executable,
                "--cold-navigation-report", str(report_path), str(self.package), str(self.receipt_file)]

        def collect(_assets, _executable, *, observe_first, observe_launch):
            observe_launch(100_000_000)
            observe_first((2_500_000, "test-engine"))
            return "Chrome/test-browser"

        with (patch.object(sys, "argv", argv), patch.object(run_extension_app, "run_chromium", side_effect=collect),
              redirect_stdout(StringIO()) as output):
            self.assertEqual(run_extension_app.main(), 0)
        self.assertEqual(output.getvalue(), "EXTENSION_APP_PASS chromium Chrome/test-browser submissions=5 unpacked extension\n")
        report = json.loads(report_path.read_bytes())
        self.assertEqual(report["kind"], run_extension_app.COLD_NAVIGATION_KIND)
        self.assertEqual(report["sampleCount"], 1)
        self.assertEqual(report["browserLaunchToWorkerReadyNs"], 100_000_000)
        self.assertEqual(report["navigationToFirstResultNs"], 2_500_000)
        self.assertEqual(report["firstSubmission"], {"arguments": ["9007199254740992", "9007199254740993"],
                                                     "result": "9007199254740993"})
        self.assertEqual(report["host"]["jsEngine"], "V8 test-engine")
        self.assertEqual(report["compilerReceiptSha256"], sha256(self.receipt_file.read_bytes()).hexdigest())
        self.assertEqual(report["packageReceiptSha256"], sha256((self.package / "build.json").read_bytes()).hexdigest())
        self.assertEqual(report["wasmSha256"], sha256(self.assets["module.wasm"]).hexdigest())

    def test_firefox_xpi_timing_follows_session_install_and_first_result(self):
        self.write_package("firefox")
        report_path = self.receipt_file.with_name("firefox-xpi.json")
        argv = ["run_extension_app.py", "--engine", "firefox", "--executable", sys.executable,
                "--firefox-xpi-report", str(report_path), str(self.package), str(self.receipt_file)]
        sequence = Mock()
        sequence.clock.side_effect = [1_000_000, 11_000_000, 13_000_000, 20_000_000]
        reserve = MagicMock()
        reserve.__enter__.return_value.getsockname.return_value = ("127.0.0.1", 1234)
        process = Mock(pid=42)
        capabilities = {"browserVersion": "151.0", "moz:buildID": "test-build", "moz:processID": process.pid}
        results = iter(expected for _, _, expected in run_extension_app.CASES)

        def popen(command, **_options):
            capabilities["moz:profile"] = str(command[command.index("-profile") + 1])
            return process

        def marionette(command, **parameters):
            if command == "Addon:Install":
                self.assertTrue(parameters["temporary"])
                with ZipFile(parameters["path"]) as archive:
                    self.assertIn(b"runtime.onInstalled", archive.read(firefox.LAUNCHER))
            if command == "WebDriver:GetElementText":
                return {"value": next(results)}
            return responses.get(command)

        responses = {
            "WebDriver:NewSession": {"capabilities": capabilities}, "Addon:Install": {"value": "temporary-addon"},
            "WebDriver:GetWindowHandles": ["app-window"],
            "WebDriver:GetCurrentURL": {"value": "moz-extension://sample/popup.html"},
            "WebDriver:FindElement": {"value": {firefox.ELEMENT_ID: "control"}},
            "Marionette:Quit": {"cause": "shutdown"},
        }
        sequence.popen.side_effect = popen
        sequence.client.run.side_effect = marionette
        with (patch.object(sys, "argv", argv), redirect_stdout(StringIO()), patch.object(firefox, "ROOT", self.package.parent),
              patch.object(firefox.time, "monotonic_ns", sequence.clock), patch.object(firefox.socket, "socket", return_value=reserve),
              patch.object(firefox.subprocess, "Popen", sequence.popen), patch.object(firefox, "connect", return_value=MagicMock()),
              patch.object(firefox, "Marionette", return_value=sequence.client), patch.object(firefox, "finish_firefox"),
              patch.object(run_extension_app.platform, "platform", return_value="test-os"),
              patch.object(run_extension_app.platform, "processor", return_value="test-cpu")):
            self.assertEqual(run_extension_app.main(), 0)
        boundary = ("WebDriver:NewSession", "Addon:Install", "WebDriver:GetElementText")
        steps = [call[0] if call[0] in ("clock", "popen") else call.args[0] for call in sequence.mock_calls
                 if call[0] in ("clock", "popen") or (call[0] == "client.run" and call.args[0] in boundary)]
        self.assertEqual(steps, ["clock", "popen", "WebDriver:NewSession", "clock", "clock", "Addon:Install",
                                 "WebDriver:GetElementText", "clock", *["WebDriver:GetElementText"] * 4])
        report = json.loads(report_path.read_bytes())
        self.assertEqual(report["kind"], run_extension_app.FIREFOX_XPI_KIND)
        self.assertEqual(report["browserLaunchToMarionetteSessionNs"], 10_000_000)
        self.assertEqual(report["xpiInstallToFirstResultNs"], 7_000_000)
        self.assertEqual(report["host"]["browser"], "Firefox/151.0")
        self.assertEqual(report["host"]["browserBuildId"], "test-build")
        self.assertFalse(list((self.package.parent / "_build").iterdir()))

    def test_firefox_xpi_report_is_absent_when_shutdown_fails(self):
        self.write_package("firefox")
        report_path = self.receipt_file.with_name("firefox-xpi.json")
        argv = ["run_extension_app.py", "--engine", "firefox", "--executable", sys.executable,
                "--firefox-xpi-report", str(report_path), str(self.package), str(self.receipt_file)]

        def fail_shutdown(_assets, _executable, *, timing):
            timing.browser_launch_to_marionette_session_ns = 1
            timing.xpi_install_to_first_result_ns = 2
            raise RuntimeError("Firefox did not shut down")

        with (patch.object(sys, "argv", argv), redirect_stderr(StringIO()) as error,
              patch.object(run_extension_app, "run_firefox", side_effect=fail_shutdown)):
            self.assertEqual(run_extension_app.main(), 1)
        self.assertIn("EXTENSION_APP_FAIL: Firefox did not shut down", error.getvalue())
        self.assertFalse(report_path.exists())


class ColdNavigationTests(unittest.TestCase):
    def test_launch_clock_spans_browser_launch_and_worker_discovery(self):
        sequence = Mock()
        launch, context = sequence.launch, sequence.context
        launch.return_value = context
        playwright = MagicMock()
        playwright.__enter__.return_value = SimpleNamespace(chromium=SimpleNamespace(launch_persistent_context=launch))
        sequence.playwright.return_value = playwright
        adapter = SimpleNamespace(Error=RuntimeError, expect=Mock(), sync_playwright=sequence.playwright)
        spec = spec_from_file_location("app_chromium_runner", artifacts.ROOT / "tests/browser/run_chromium_extension.py")
        runner = module_from_spec(spec)
        with patch.dict(sys.modules, {"playwright.sync_api": adapter}):
            spec.loader.exec_module(runner)

        worker = SimpleNamespace(url="chrome-extension://sample/background.mjs")
        unrelated_worker = SimpleNamespace(url="chrome-extension://sample/other.mjs")
        context.service_workers = [unrelated_worker]
        context.pages = [Mock()]
        context.new_cdp_session.return_value.send.return_value = {"product": "Chrome/test-browser"}

        def discover(event, *, predicate, timeout):
            self.assertEqual((event, timeout), ("serviceworker", runner.DEADLINE_MS))
            self.assertFalse(predicate(unrelated_worker))
            self.assertTrue(predicate(worker))
            return worker

        context.wait_for_event.side_effect = discover
        sequence.clock.side_effect = [7_000_000, 19_000_000]
        with (TemporaryDirectory() as temporary, patch.object(runner, "ROOT", Path(temporary)),
              patch.object(runner.time, "monotonic_ns", sequence.clock)):
            self.assertEqual(runner.smoke({"module.wasm": b"wasm"}, sys.executable, check=sequence.check,
                                          worker_path="/background.mjs", observe_launch=sequence.sample), "Chrome/test-browser")
        boundary = ("playwright", "clock", "launch", "context.wait_for_event", "sample", "check")
        self.assertEqual([call[0] for call in sequence.mock_calls if call[0] in boundary],
                         ["playwright", "clock", "launch", "context.wait_for_event", "clock", "sample", "check"])
        sequence.sample.assert_called_once_with(12_000_000)

    def test_clock_stops_after_the_first_checked_result(self):
        sequence = Mock()
        clock = sequence.clock
        clock.side_effect = [8_000_000, 11_000_000]
        page, session = sequence.page, sequence.session
        session.send.return_value = {"jsVersion": "test-engine"}
        expect = sequence.expect
        runner = SimpleNamespace(DEADLINE_MS=10_000, expect=expect)
        worker = SimpleNamespace(url="chrome-extension://sample/background.mjs")
        with (patch.dict(sys.modules, {"run_chromium_extension": runner}),
              patch.object(run_extension_app.time, "monotonic_ns", clock)):
            run_extension_app.check_chromium(worker, page, session, observe_first=sequence.record)
        calls = [call for call in sequence.mock_calls if call[0] in ("clock", "page.goto", "expect().to_have_text")]
        self.assertEqual([call[0] for call in calls],
                         ["clock", "page.goto", "expect().to_have_text", "clock", *["expect().to_have_text"] * 4])
        page.goto.assert_called_once_with("chrome-extension://sample/popup.html", timeout=10_000)
        self.assertEqual([call.args[0] for call in expect.return_value.to_have_text.call_args_list],
                         [expected for _, _, expected in run_extension_app.CASES])
        sequence.record.assert_called_once_with((3_000_000, "test-engine"))


if __name__ == "__main__":
    unittest.main()
