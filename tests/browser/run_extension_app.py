#!/usr/bin/env python3
"""Submit the packaged unsigned integer maximum form in an installed browser."""

import argparse
from functools import partial
from hashlib import sha256
import json
from pathlib import Path
import platform
import subprocess
import sys
import time

from extension_artifacts import APP_BACKGROUND, APP_POPUP, maximum_app_assets


WORKER_PATH = f"/{APP_BACKGROUND}"
LEFT = 'form input[name="left"]'
RIGHT = 'form input[name="right"]'
BUTTON = "form button"
OUTPUT = "form output"
INVALID = "Enter two decimal integers from 0 to 18446744073709551615 without leading zeros."
COLD_NAVIGATION_KIND = "ouro.browser-extension-cold-navigation-measure.v1"
FIREFOX_XPI_KIND = "ouro.browser-extension-firefox-xpi-measure.v1"
CASES = (
    ("9007199254740992", "9007199254740993", "9007199254740993"),
    ("18446744073709551615", "0", "18446744073709551615"),
    ("4", "13", "13"),
    ("18446744073709551616", "0", INVALID),
    ("13", "4", "13"),
)


def check_chromium(worker, page, session, *, observe_first=None):
    from run_chromium_extension import DEADLINE_MS, expect

    origin = worker.url.removesuffix(WORKER_PATH)
    started = time.monotonic_ns() if observe_first is not None else None
    elapsed = None
    page.goto(f"{origin}/{APP_POPUP}", timeout=DEADLINE_MS)
    for left, right, expected in CASES:
        page.locator(LEFT).fill(left, timeout=DEADLINE_MS)
        page.locator(RIGHT).fill(right, timeout=DEADLINE_MS)
        page.locator(BUTTON).click(timeout=DEADLINE_MS)
        expect(page.locator(OUTPUT)).to_have_text(expected, timeout=DEADLINE_MS)
        if started is not None and elapsed is None:
            elapsed = time.monotonic_ns() - started
    if observe_first is not None:
        observe_first((elapsed, session.send("Browser.getVersion")["jsVersion"]))


def run_chromium(assets, executable, *, observe_first=None, observe_launch=None):
    from run_chromium_extension import PlaywrightError, smoke

    check = check_chromium if observe_first is None else partial(check_chromium, observe_first=observe_first)
    try:
        return smoke(assets, executable, check=check, worker_path=WORKER_PATH, observe_launch=observe_launch)
    except PlaywrightError as error:
        raise RuntimeError(str(error)) from error


def check_firefox(client, *, timing=None):
    from run_firefox_extension import ELEMENT_ID, wait_for

    def element(selector):
        return client.run("WebDriver:FindElement", using="css selector", value=selector)["value"][ELEMENT_ID]

    left_input, right_input = element(LEFT), element(RIGHT)
    button, output = element(BUTTON), element(OUTPUT)
    for left, right, expected in CASES:
        for control, text in ((left_input, left), (right_input, right)):
            client.run("WebDriver:ElementClear", id=control)
            client.run("WebDriver:ElementSendKeys", id=control, text=text)
        client.run("WebDriver:ElementClick", id=button)
        observed = ""

        def matches(value=expected):
            nonlocal observed
            observed = client.run("WebDriver:GetElementText", id=output)["value"]
            return observed == value

        try:
            wait_for(matches, 10, f"maximum({left}, {right}) did not display {expected!r}")
        except RuntimeError as error:
            raise RuntimeError(f"{error}; last output was {observed!r}") from error
        if timing is not None and timing.xpi_install_to_first_result_ns is None:
            finished = time.monotonic_ns()
            if timing.xpi_install_started_ns is None:
                raise RuntimeError("expected the temporary XPI installation start time")
            timing.xpi_install_to_first_result_ns = finished - timing.xpi_install_started_ns


def run_firefox(assets, executable, *, timing=None):
    from run_firefox_extension import launch, temporary_firefox_workspace, write_test_xpi

    check = check_firefox if timing is None else partial(check_firefox, timing=timing)
    with temporary_firefox_workspace("firefox-extension-app-") as work:
        xpi = work / "test-extension.xpi"
        write_test_xpi(xpi, assets, APP_POPUP)
        return launch(executable, work, xpi, APP_POPUP, on_page=check, timing=timing)


def app_measurement_reference(assets, browser):
    left, right, expected = CASES[0]
    build = assets["build.json"]
    return {
        "sampleCount": 1,
        "firstSubmission": {"arguments": [left, right], "result": expected},
        "host": {"browser": browser, "os": platform.platform(), "processor": platform.processor(),
                 "headless": True, "temporaryProfile": True},
        "compilerReceiptSha256": json.loads(build)["compilerReceiptSha256"],
        "packageReceiptSha256": sha256(build).hexdigest(),
        "wasmSha256": sha256(assets["module.wasm"]).hexdigest(),
    }


def write_report(path, report):
    with path.open("x", encoding="utf-8", newline="\n") as output:
        json.dump(report, output, indent=2, sort_keys=True)
        output.write("\n")


def write_cold_navigation_report(path, assets, browser, navigation_samples, launch_samples):
    (elapsed, js_engine), = navigation_samples
    launch_elapsed, = launch_samples
    report = app_measurement_reference(assets, browser)
    report["host"]["jsEngine"] = f"V8 {js_engine}"
    write_report(path, {**report,
        "kind": COLD_NAVIGATION_KIND,
        "method": "Time from before popup navigation to the first checked form result using time.monotonic_ns(). "
                  "Includes Playwright input and verification. Browser launch and initial worker discovery precede the timer.",
        "browserLaunchMethod": "Time from before launch_persistent_context to discovery of the initial extension worker URL "
                               "using time.monotonic_ns(). Includes browser startup and worker discovery. "
                               "Playwright startup and package staging precede the timer.",
        "browserLaunchToWorkerReadyNs": launch_elapsed,
        "navigationToFirstResultNs": elapsed,
    })


def write_firefox_xpi_report(path, assets, browser_version, timing):
    if timing.browser_launch_to_marionette_session_ns is None or timing.xpi_install_to_first_result_ns is None:
        raise ValueError("expected both Firefox XPI measurement phases")
    report = app_measurement_reference(assets, f"Firefox/{browser_version}")
    report["host"]["engine"] = "Gecko"
    if timing.browser_build_id is not None:
        report["host"]["browserBuildId"] = timing.browser_build_id
    write_report(path, {**report,
        "kind": FIREFOX_XPI_KIND,
        "browserLaunchMethod": "Time from before starting the Firefox subprocess to the WebDriver:NewSession reply "
                               "using time.monotonic_ns(). Includes Marionette connection and session setup.",
        "xpiInstallMethod": "Time from before Addon:Install to the first confirmed form result using time.monotonic_ns(). "
                            "Includes temporary XPI installation, onInstalled opening the page, and Marionette form automation.",
        "browserLaunchToMarionetteSessionNs": timing.browser_launch_to_marionette_session_ns,
        "xpiInstallToFirstResultNs": timing.xpi_install_to_first_result_ns,
    })


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("package", type=Path)
    parser.add_argument("library_receipt", type=Path)
    parser.add_argument("--engine", choices=("chromium", "firefox"), required=True)
    parser.add_argument("--executable", type=Path, required=True)
    measurement = parser.add_mutually_exclusive_group()
    measurement.add_argument("--cold-navigation-report", type=Path, help="save one Chromium launch and first-result sample")
    measurement.add_argument("--firefox-xpi-report", type=Path, help="save one Firefox launch and temporary XPI first-result sample")
    args = parser.parse_args()
    if args.cold_navigation_report is not None and args.engine != "chromium":
        parser.error("--cold-navigation-report requires --engine chromium")
    if args.firefox_xpi_report is not None and args.engine != "firefox":
        parser.error("--firefox-xpi-report requires --engine firefox")
    profile = "chrome" if args.engine == "chromium" else "firefox"
    try:
        assets = maximum_app_assets(args.package.resolve(strict=True), args.library_receipt, profile=profile)
        executable = args.executable.resolve(strict=True)
        if args.cold_navigation_report is not None:
            navigation_samples, launch_samples = [], []
            version = run_chromium(assets, executable, observe_first=navigation_samples.append, observe_launch=launch_samples.append)
            write_cold_navigation_report(args.cold_navigation_report, assets, version, navigation_samples, launch_samples)
        elif args.firefox_xpi_report is not None:
            from run_firefox_extension import FirefoxXpiTiming

            timing = FirefoxXpiTiming()
            version = run_firefox(assets, executable, timing=timing)
            write_firefox_xpi_report(args.firefox_xpi_report, assets, version, timing)
        else:
            launch = run_chromium if args.engine == "chromium" else run_firefox
            version = launch(assets, executable)
    except (AssertionError, ImportError, KeyError, OSError, RuntimeError, TypeError, ValueError, subprocess.SubprocessError) as error:
        print(f"EXTENSION_APP_FAIL: {error}", file=sys.stderr)
        return 1
    mode = "temporary test XPI" if args.engine == "firefox" else "unpacked extension"
    print(f"EXTENSION_APP_PASS {args.engine} {version} submissions={len(CASES)} {mode}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
