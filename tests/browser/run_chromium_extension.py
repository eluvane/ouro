#!/usr/bin/env python3
"""Check a packaged Ouro library in an installed headless Chromium."""

import argparse
import os
from pathlib import Path
import re
import sys
import tempfile
import time

from playwright.sync_api import Error as PlaywrightError, expect, sync_playwright

from extension_artifacts import BACKGROUND, CONFORMANCE, POPUP, ROOT, conformance_assets, packaged_assets, read_asset

WORKER_PATH = f"/{BACKGROUND}"
DEADLINE_MS = 10000
STRESS_RESTARTS = 100
STRESS_DEADLINE_SECONDS = 60


def check_popup(worker, page, session):
    origin = worker.url.removesuffix(WORKER_PATH)
    popup = page.locator("#status")
    page.goto(f"{origin}/{POPUP}", timeout=DEADLINE_MS)
    expect(popup).to_have_text("PASS", timeout=DEADLINE_MS)

    stop_worker(session, worker.url)
    page.reload(timeout=DEADLINE_MS)
    expect(popup).to_have_text("PASS", timeout=DEADLINE_MS)


def check_extension_page(worker, page, path):
    origin = worker.url.removesuffix(WORKER_PATH)
    page.goto(f"{origin}/{path}", timeout=DEADLINE_MS)
    page.wait_for_function(
        """() => {
            const value = document.getElementById("status")?.textContent;
            return value === "PASS" || value?.startsWith("FAIL ");
        }""",
        timeout=DEADLINE_MS,
    )
    outcome = page.locator("#status").text_content(timeout=DEADLINE_MS)
    if outcome != "PASS":
        raise RuntimeError(outcome)


def check_conformance(worker, page, _session):
    check_extension_page(worker, page, CONFORMANCE)


def worker_targets(session, url):
    return {target["targetId"] for target in session.send("Target.getTargets")["targetInfos"]
            if target["type"] == "service_worker" and target["url"] == url}


def stop_worker(session, url):
    session.send("ServiceWorker.enable")
    try:
        session.send("ServiceWorker.stopAllWorkers")
        deadline = time.monotonic() + DEADLINE_MS / 1000
        while worker_targets(session, url):
            if time.monotonic() >= deadline:
                raise RuntimeError("service worker did not stop")
            time.sleep(0.05)
    finally:
        session.send("ServiceWorker.disable")


def probe_request(page, request_id, *, version=1, timeout_ms=DEADLINE_MS):
    return probe_round_trip(page, request_id, version=version, timeout_ms=timeout_ms)["reply"]


def probe_round_trip(page, request_id, *, version=1, timeout_ms=DEADLINE_MS):
    return page.evaluate(
        """async ({request, timeoutMs}) => {
            let timer;
            const deadline = new Promise((resolve) => { timer = setTimeout(resolve, timeoutMs, null); });
            try {
                const start = performance.now();
                const reply = await Promise.race([chrome.runtime.sendMessage(request), deadline]);
                return {reply, elapsedMs: performance.now() - start};
            } finally {
                clearTimeout(timer);
            }
        }""",
        {"request": {"version": version, "id": request_id, "operation": "run-probe"}, "timeoutMs": timeout_ms},
    )


def pending_restart_assets(assets):
    fixture = {
        **assets,
        BACKGROUND: read_asset(ROOT, "tests/browser/pending_worker_restart.mjs"),
        "webextension/popup.mjs": b"",
        "tasks.mjs": read_asset(ROOT, "runtime/browser/tasks.mjs"),
    }
    fixture.pop("build.json")
    return fixture


def pending_snapshot(worker):
    snapshot = worker.evaluate("() => globalThis.ouroPendingRestart.snapshot()")
    if snapshot["trace"]["dropped"]:
        raise RuntimeError("pending-worker fixture exceeded trace capacity")
    return snapshot


def check_pending_restart(worker, page, session):
    url = worker.url
    page.goto(f"{url.removesuffix(WORKER_PATH)}/{POPUP}", timeout=DEADLINE_MS)
    worker.evaluate("() => globalThis.ouroPendingRestart.suspend()")
    page.evaluate("""() => {
        globalThis.interruptedProbe = null;
        void chrome.runtime.sendMessage({version: 1, id: "interrupted", operation: "run-probe"}).then(
            (reply) => { globalThis.interruptedProbe = {state: "replied", reply}; },
            (error) => { globalThis.interruptedProbe = {state: "rejected", message: error.message}; },
        );
    }""")
    events = []
    deadline = time.monotonic() + DEADLINE_MS / 1000
    while time.monotonic() < deadline:
        old = pending_snapshot(worker)
        events.extend((event["taskId"], event["event"]) for event in old["trace"]["events"])
        if events == [(1, "created"), (1, "running"), (1, "suspended")]:
            break
        time.sleep(0.05)
    else:
        raise RuntimeError(f"expected one suspended task before worker stop, observed {events!r}")
    if old["requests"] != 1 or old["completed"] or page.evaluate("() => globalThis.interruptedProbe") is not None:
        raise RuntimeError("expected one pending sender with no completed response before worker stop")

    stop_worker(session, url)
    page.wait_for_function("globalThis.interruptedProbe !== null", timeout=DEADLINE_MS)
    delivery = page.evaluate("() => globalThis.interruptedProbe")
    if delivery["state"] != "rejected" or not delivery.get("message"):
        raise RuntimeError(f"expected the interrupted sender to observe a rejection, got {delivery!r}")

    if probe_request(page, "sentinel", version=0) != {"version": 1, "id": "sentinel", "error": "protocol"}:
        raise RuntimeError("expected the restarted worker to reject the version sentinel")
    active = [candidate for candidate in page.context.service_workers if candidate.url == url]
    if len(active) != 1:
        raise RuntimeError("expected one service worker after the version sentinel")
    restarted = active[0]
    fresh = pending_snapshot(restarted)
    if (fresh["contextId"] == old["contextId"] or fresh["requests"] or fresh["completed"] or fresh["trace"]["events"]):
        raise RuntimeError(f"expected a new context with no replayed task, observed {fresh!r}")
    if probe_request(page, "fresh") != {"version": 1, "id": "fresh", "result": "pass"}:
        raise RuntimeError("expected the fresh checked request to succeed")
    after = pending_snapshot(restarted)
    delivered = [(event["taskId"], event["event"]) for event in after["trace"]["events"]]
    expected = [(1, name) for name in ("created", "running", "completion-queued", "suspended", "completed")]
    if (after["contextId"] != fresh["contextId"] or after["requests"] != 1 or after["completed"] != 1
            or delivered != expected):
        raise RuntimeError(f"expected exactly one new task and no replay, observed {after!r}")
    if page.evaluate("() => globalThis.interruptedProbe") != delivery:
        raise RuntimeError("the interrupted sender result changed after the fresh request")
    print(f"INTERRUPTED_SENDER_REJECTED {delivery['message']}")


def check_restart_stress(worker, page, session):
    check_worker_restarts(worker, page, session, cycles=STRESS_RESTARTS, deadline_seconds=STRESS_DEADLINE_SECONDS)


def check_worker_restarts(worker, page, session, *, cycles, deadline_seconds):
    check_extension_page(worker, page, POPUP)
    url = worker.url
    active = worker_targets(session, url)
    if len(active) != 1:
        raise RuntimeError("expected one service worker after the initial popup response")
    statuses = []
    samples = []

    def record_status(update):
        statuses.extend(version["runningStatus"] for version in update["versions"] if version["scriptURL"] == url)

    overall_deadline = time.monotonic() + deadline_seconds
    session.on("ServiceWorker.workerVersionUpdated", record_status)
    session.send("ServiceWorker.enable")
    try:
        for cycle in range(1, cycles + 1):
            if worker_targets(session, url) != active:
                raise RuntimeError(f"restart {cycle}: the previous worker is no longer active")
            statuses.clear()
            session.send("ServiceWorker.stopAllWorkers")
            stop_deadline = min(overall_deadline, time.monotonic() + DEADLINE_MS / 1000)
            while worker_targets(session, url) or statuses[-1:] != ["stopped"]:
                if time.monotonic() >= stop_deadline:
                    raise RuntimeError(f"restart {cycle}: service worker did not stop")
                time.sleep(0.05)

            timeout_ms = min(DEADLINE_MS, int((overall_deadline - time.monotonic()) * 1000))
            if timeout_ms <= 0:
                raise RuntimeError(f"restart {cycle}: exceeded restart deadline")
            request_id = f"restart{cycle}"
            statuses.clear()
            sample = probe_round_trip(page, request_id, timeout_ms=timeout_ms)
            reply = sample["reply"]
            if reply != {"version": 1, "id": request_id, "result": "pass"}:
                raise RuntimeError(f"restart {cycle}: unexpected popup reply {reply!r}")
            active = worker_targets(session, url)
            # Chromium can reuse a target ID when it starts the same worker version.
            if len(active) != 1 or "starting" not in statuses or statuses[-1:] != ["running"]:
                raise RuntimeError(f"restart {cycle}: expected a cold worker start, observed {statuses!r}")
            samples.append(sample["elapsedMs"])
    finally:
        session.send("ServiceWorker.disable")
    return samples


def chromium_extension_arguments(package, *, loopback=False):
    flags = [f"--disable-extensions-except={package}", f"--load-extension={package}"]
    if loopback:
        flags.append("--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1")
    return flags


def smoke(assets, executable, *, check=check_popup, loopback_port=None, worker_path=WORKER_PATH, observe_launch=None):
    scratch = ROOT / "_build"
    scratch.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="browser-extension-", dir=scratch) as temp:
        work = Path(temp)
        package = work / "package"
        for name, contents in assets.items():
            asset = package / name
            asset.parent.mkdir(parents=True, exist_ok=True)
            asset.write_bytes(contents)
        crash = work / "crashes"
        crash.mkdir()
        loopback = None if loopback_port is None else f"http://127.0.0.1:{loopback_port}/"
        options = dict(os.environ, BREAKPAD_DUMP_LOCATION=str(crash))
        args = chromium_extension_arguments(package, loopback=loopback is not None)
        with sync_playwright() as playwright:
            started = time.monotonic_ns() if observe_launch is not None else None
            context = playwright.chromium.launch_persistent_context(
                work / "profile",
                channel="chromium",
                executable_path=executable,
                headless=True,
                chromium_sandbox=True,
                args=args,
                env=options,
                timeout=DEADLINE_MS,
            )
            try:
                def route_http(route):
                    if loopback is not None and route.request.url.startswith(loopback):
                        route.continue_()
                    else:
                        route.abort()

                context.route(re.compile(r"^https?://"), route_http)

                def matches(worker):
                    return worker.url.startswith("chrome-extension://") and worker.url.endswith(worker_path)

                worker = next((item for item in context.service_workers if matches(item)), None)
                if worker is None:
                    worker = context.wait_for_event("serviceworker", predicate=matches, timeout=DEADLINE_MS)
                if started is not None:
                    observe_launch(time.monotonic_ns() - started)
                page = context.pages[0]
                session = context.new_cdp_session(page)
                version = session.send("Browser.getVersion")["product"]
                check(worker, page, session)
                return version
            finally:
                context.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("package", type=Path)
    parser.add_argument("compiler_receipt", type=Path, nargs="?")
    parser.add_argument("--executable", type=Path, help="installed Chromium executable")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--wasm-conformance", action="store_true", help="run the prepared Wasm conformance page")
    mode.add_argument("--restart-stress", action="store_true", help="check 100 service worker restarts")
    mode.add_argument("--pending-restart", action="store_true", help="interrupt one suspended task and check the fresh service worker")
    args = parser.parse_args()
    try:
        package = args.package.resolve(strict=True)
        if args.wasm_conformance:
            if args.compiler_receipt is not None:
                parser.error("--wasm-conformance takes the prepared directory only")
            version = smoke(conformance_assets(package), args.executable, check=check_conformance)
        else:
            if args.compiler_receipt is None:
                parser.error("the packaged library smoke test requires the compiler receipt")
            assets = packaged_assets(package, args.compiler_receipt, profile="chrome")
            if args.pending_restart:
                version = smoke(pending_restart_assets(assets), args.executable, check=check_pending_restart)
            else:
                version = smoke(assets, args.executable, check=check_restart_stress if args.restart_stress else check_popup)
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, AssertionError, PlaywrightError) as error:
        print(f"BROWSER_EXTENSION_SMOKE_FAIL: {error}", file=sys.stderr)
        return 1
    if args.wasm_conformance:
        print(f"WASM_CONFORMANCE_PASS {version} MV3 extension page")
    elif args.restart_stress:
        print(f"BROWSER_EXTENSION_RESTART_STRESS_PASS {version} restarts={STRESS_RESTARTS}")
    elif args.pending_restart:
        print(f"BROWSER_EXTENSION_PENDING_RESTART_PASS {version} suspended=1 fresh=1 replayed=0")
    else:
        print(f"BROWSER_EXTENSION_SMOKE_PASS {version} popup and worker restart")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
