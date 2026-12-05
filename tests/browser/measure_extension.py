#!/usr/bin/env python3
"""Measure a verified Ouro module inside an installed browser extension."""

import argparse
from contextlib import contextmanager, nullcontext, redirect_stdout
import gzip
from hashlib import sha256
import json
from math import ceil, isfinite
import os
from pathlib import Path
import platform
from statistics import median
import subprocess
import sys
from threading import Event, Thread

from extension_artifacts import (
    JS_GLUE_BUDGET_BYTES, LIBRARY_ARTIFACTS, ROOT, SHIPPED_JS_ASSETS, WASM_BUDGET_BYTES, read_asset, verified_package,
)

PAGE = "wasm_extension_measure.html"
KIND = "ouro.browser-extension-wasm-measure.v1"
BUDGET_KIND = "ouro.browser-extension-resource-budget.v1"
COLD_WORKER_KIND = "ouro.browser-extension-cold-worker-measure.v1"
COLD_WORKER_SAMPLES = 31
COLD_WORKER_DEADLINE_SECONDS = 12
RSS_INTERVAL_SECONDS = 0.05
COLD_WORKER_METHOD = (
    "Use performance.now() immediately before chrome.runtime.sendMessage in an already open popup and after the reply. "
    "Each round trip includes worker startup, message delivery, local asset loading, and the checked Wasm probe. "
    "CDP confirms a stop and a new worker start for every sample. "
    "Use one running browser and profile across samples. Browser and popup startup and CDP stop time are outside the timer. "
    "Browser caches are retained across worker restarts."
)


def event_round_trip(samples):
    if len(samples) != COLD_WORKER_SAMPLES or any(
        type(sample) not in (int, float) or not isfinite(sample) or sample < 0 for sample in samples
    ):
        raise ValueError(f"expected {COLD_WORKER_SAMPLES} finite, nonnegative worker round trips")
    ordered = sorted(samples)
    return {
        "sampleCount": len(samples), "samplesMs": samples, "minMs": ordered[0], "medianMs": median(ordered),
        "p95Ms": ordered[ceil(0.95 * len(samples)) - 1], "maxMs": ordered[-1], "percentileMethod": "nearest-rank",
    }


def chromium_browser_pid(context):
    browser = context.browser
    if browser is None:
        raise RuntimeError("browser RSS requires a Chromium browser-level CDP session")
    session = browser.new_browser_cdp_session()
    try:
        processes = session.send("SystemInfo.getProcessInfo").get("processInfo")
    finally:
        session.detach()
    if not isinstance(processes, list):
        raise RuntimeError("Chromium CDP did not return process information")
    pids = [process.get("id") for process in processes
            if isinstance(process, dict) and process.get("type") == "browser"]
    if len(pids) != 1 or type(pids[0]) is not int or pids[0] <= 0:
        raise RuntimeError("Chromium CDP did not identify exactly one valid browser PID")
    return pids[0]


def browser_rss_reader():
    if os.name == "nt":
        source = "Windows GetProcessMemoryInfo WorkingSetSize"
    elif sys.platform == "linux" and Path("/proc").is_dir():
        source = "Linux /proc/PID/statm resident pages"
    else:
        raise RuntimeError("browser RSS requires Windows or Linux with /proc")
    scripts = ROOT / "scripts"
    sys.path.insert(0, str(scripts))
    try:
        import memory_watch
    finally:
        sys.path.pop(0)
    if Path(memory_watch.__file__).resolve() != scripts / "memory_watch.py":
        raise RuntimeError("expected the repository memory watcher")
    return memory_watch, source


def browser_tree_rss_kib(reader, pid):
    members = reader.process_tree(pid)
    # A ready Chromium page has a separate renderer in the smoke launcher.
    if len(members) < 2:
        raise RuntimeError(f"could not enumerate descendants of Chromium browser PID {pid}")
    readings = {member: reader.read_rss_kb(member) for member in members}
    if not readings.get(pid, 0):
        raise RuntimeError(f"could not read RSS for Chromium browser PID {pid}")
    missing = {member for member, rss in readings.items() if not rss}
    if missing:
        active = reader.process_tree(pid)
        if len(active) < 2 or len(readings) - len(missing) < 2 or missing.intersection(active):
            raise RuntimeError(f"could not read RSS for Chromium descendants of browser PID {pid}")
    return sum(readings.values())


@contextmanager
def sampled_browser_rss(context):
    reader, source = browser_rss_reader()
    pid = chromium_browser_pid(context)
    samples = [browser_tree_rss_kib(reader, pid)]
    stopped = Event()
    errors = []
    report = {}

    def sample():
        while not stopped.wait(RSS_INTERVAL_SECONDS):
            try:
                samples.append(browser_tree_rss_kib(reader, pid))
            except (OSError, RuntimeError) as error:
                errors.append(error)
                return

    thread = Thread(target=sample, name="chromium-rss")
    thread.start()
    try:
        yield report
    finally:
        stopped.set()
        thread.join()
    if errors:
        raise errors[0]
    samples.append(browser_tree_rss_kib(reader, pid))
    samples_bytes = [sample * 1024 for sample in samples]
    report.update({
        "scope": "browser process and descendants during the ready-browser workload",
        "metric": "maximum sampled sum of resident memory",
        "browserPid": pid,
        "source": source,
        "requestedSampleIntervalMs": int(RSS_INTERVAL_SECONDS * 1000),
        "sampleCount": len(samples_bytes),
        "samplesRssBytes": samples_bytes,
        "peakSampledRssBytes": max(samples_bytes),
        "notes": "Includes boundary samples. Browser process startup and shutdown are outside the window. "
                 "Shared pages may be counted per process. Short peaks can escape sampling.",
    })


def chromium_report(assets, executable, *, cold_worker=False, browser_rss=False):
    from importlib import metadata
    from run_chromium_extension import (
        DEADLINE_MS, PlaywrightError, check_extension_page, check_worker_restarts, chromium_extension_arguments, smoke,
    )

    report = None

    def read(worker, page, session):
        nonlocal report
        measurement = sampled_browser_rss(page.context) if browser_rss else nullcontext()
        with measurement as rss:
            if cold_worker:
                samples = check_worker_restarts(worker, page, session, cycles=COLD_WORKER_SAMPLES,
                                                deadline_seconds=COLD_WORKER_DEADLINE_SECONDS)
                report = {"kind": COLD_WORKER_KIND, "method": COLD_WORKER_METHOD,
                          "eventRoundTrip": event_round_trip(samples), "host": {}}
            else:
                check_extension_page(worker, page, PAGE)
                report = json.loads(page.locator("#report").text_content(timeout=DEADLINE_MS))
        if browser_rss:
            report["browserRss"] = rss
        report["host"]["jsEngine"] = f"V8 {session.send('Browser.getVersion')['jsVersion']}"
        report["host"]["runnerArguments"] = chromium_extension_arguments("<temporary-package>")
        report["host"]["playwright"] = metadata.version("playwright")

    try:
        version = smoke(assets, executable, check=read)
    except PlaywrightError as error:
        raise RuntimeError(str(error)) from error
    return version, report


def firefox_report(assets, executable):
    from run_firefox_extension import ELEMENT_ID, firefox_arguments, launch, temporary_firefox_workspace, write_test_xpi

    report = None

    def read(client):
        nonlocal report
        element = client.run("WebDriver:FindElement", using="css selector", value="#report")["value"][ELEMENT_ID]
        report = json.loads(client.run("WebDriver:GetElementText", id=element)["value"])

    with temporary_firefox_workspace("measure-extension-") as work:
        xpi = work / "extension.xpi"
        write_test_xpi(xpi, assets, PAGE)
        version = launch(executable, work, xpi, PAGE, on_pass=read)
        report["host"]["engine"] = f"Gecko {version}"
        report["host"]["runnerArguments"] = firefox_arguments("<temporary-profile>")
    return version, report


def measured_sizes(assets, hashes):
    files = {
        name: {"bytes": len(assets[name]), "sha256": hashes[name],
               "gzip9Bytes": len(gzip.compress(assets[name], compresslevel=9, mtime=0))}
        for name in sorted(hashes)
    }
    budgets = {
        "rawWasm": {"rawBytes": files["module.wasm"]["bytes"], "limitBytes": WASM_BUDGET_BYTES,
                    "gzip9Bytes": files["module.wasm"]["gzip9Bytes"]},
        "shippedJsGlue": {"rawBytes": sum(files[name]["bytes"] for name in SHIPPED_JS_ASSETS),
                          "limitBytes": JS_GLUE_BUDGET_BYTES,
                          "gzip9Bytes": sum(files[name]["gzip9Bytes"] for name in SHIPPED_JS_ASSETS),
                          "files": SHIPPED_JS_ASSETS},
    }
    return files, budgets


def measure(profile, package, receipt_path, executable, *, cold_worker=False, browser_rss=False):
    if cold_worker and (profile != "chrome" or executable is None):
        raise ValueError("--cold-worker requires chrome and --executable")
    if browser_rss and (profile != "chrome" or executable is None):
        raise ValueError("--browser-rss requires chrome and --executable")
    assets, build, receipt = verified_package(package.resolve(strict=True), receipt_path, profile=profile,
                                              enforce_size_budget=True)
    receipt_hash = build["compilerReceiptSha256"]
    artifact_sizes, budgets = measured_sizes(assets, build["sha256"])
    if executable is None:
        return {
            "kind": BUDGET_KIND,
            "profile": profile,
            "compilerReceiptSha256": receipt_hash,
            "packageReceiptSha256": sha256(assets["build.json"]).hexdigest(),
            "targetProfile": receipt["target"]["profile"],
            "resourceBudgets": budgets,
            "artifacts": artifact_sizes,
        }
    fixture_hashes = {}
    if not cold_worker:
        manifest = json.loads(assets["manifest.json"])
        manifest["action"]["default_popup"] = PAGE
        assets["manifest.json"] = json.dumps(manifest).encode()
        for path in (ROOT / "tests/browser" / PAGE, ROOT / "tests/browser/wasm_extension_measure.mjs",
                     ROOT / "scripts/browser_wasm_samples.mjs"):
            assets[path.name] = read_asset(ROOT, path.relative_to(ROOT).as_posix())
            fixture_hashes[path.name] = sha256(assets[path.name]).hexdigest()
    executable = executable.resolve(strict=True)
    with redirect_stdout(sys.stderr):
        if profile == "chrome":
            options = {"cold_worker": cold_worker}
            if browser_rss:
                options["browser_rss"] = True
            version, report = chromium_report(assets, executable, **options)
        else:
            version, report = firefox_report(assets, executable)
    expected_kind = COLD_WORKER_KIND if cold_worker else KIND
    if not isinstance(report, dict) or report.get("kind") != expected_kind:
        raise ValueError("expected a browser extension measurement report")
    if cold_worker:
        report["artifacts"] = artifact_sizes
        report["packageReceiptSha256"] = sha256(assets["build.json"]).hexdigest()
    else:
        for name in ("module.wasm", "abi.json", "probe.json"):
            expected = {"bytes": len(assets[name]), "sha256": build["sha256"][name]}
            if report["artifacts"][name] != expected:
                raise ValueError(f"{name}: measured asset differs from verified package")
        report["artifacts"]["abi.mjs"] = artifact_sizes["abi.mjs"]
        for name in LIBRARY_ARTIFACTS:
            report["artifacts"][name]["gzip9Bytes"] = artifact_sizes[name]["gzip9Bytes"]
        report["measurementSha256"] = fixture_hashes
    report["resourceBudgets"] = budgets
    report["host"].update(browser=version, os=platform.platform(), machine=platform.machine(),
                          processor=platform.processor(), headless=True, temporaryProfile=True)
    report["compilerReceiptSha256"] = receipt_hash
    report["compilerSha256"] = receipt["toolchain"]["compilerSha256"]
    report["targetProfile"] = receipt["target"]["profile"]
    report["declaredMemory"] = receipt["target"]["memory"]
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("profile", choices=("chrome", "firefox"))
    parser.add_argument("package", type=Path)
    parser.add_argument("compiler_receipt", type=Path)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--executable", type=Path)
    mode.add_argument("--package-budget", action="store_true", help="verify shipped size budgets without starting a browser")
    parser.add_argument("--cold-worker", action="store_true", help="measure 31 checked event round trips in restarted Chromium workers")
    parser.add_argument("--browser-rss", action="store_true", help="sample the Chromium process tree during the workload")
    args = parser.parse_args()
    try:
        report = measure(args.profile, args.package, args.compiler_receipt, args.executable, cold_worker=args.cold_worker,
                         browser_rss=args.browser_rss)
    except (OSError, ImportError, ValueError, KeyError, TypeError, RuntimeError, subprocess.SubprocessError) as error:
        print(f"BROWSER_MEASURE_FAIL: {error}", file=sys.stderr)
        return 1
    print(json.dumps(report, sort_keys=True, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
