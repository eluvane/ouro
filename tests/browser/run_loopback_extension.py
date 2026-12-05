#!/usr/bin/env python3
"""Test Fetch from a temporary extension against its own loopback server."""

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import sys
from threading import Event, Thread

from extension_artifacts import BACKGROUND, ROOT, conformance_assets


PAGE = "loopback.html"
REQUESTS = ["/utf8", "/http-error", "/redirect", "/oversize", "/malformed-utf8", "/truncated", "/timeout"]
RESPONSES = {
    "/utf8": (200, "€".encode()),
    "/http-error": (503, b"bad"),
    "/redirect": (302, b""),
    "/oversize": (200, b"2\r\nab\r\n2\r\ncd\r\n0\r\n\r\n"),
    "/malformed-utf8": (200, b"\xe2\x82"),
    "/truncated": (200, b"a"),
    "/timeout": (200, b"1\r\na\r\n"),
    "/destination": (204, b""),
}
BATCH_RESPONSES = {f"/batch-{index}": (200, f"v{index}".encode()) for index in range(8)}
CHECKED_REQUESTS = ["/mismatch", "/echo"]
CHECKED_BODY = b"abc"
EXTENSION_ORIGINS = {
    "chromium": re.compile(r"chrome-extension://[a-p]{32}"),
    "firefox": re.compile(r"moz-extension://[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"),
}


class LoopbackHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 4

    def record(self):
        origin = self.headers.get("Origin", "")
        credentials = any(name in self.headers for name in ("Authorization", "Cookie", "Referer"))
        self.server.requests.append((self.command, self.path, origin, credentials))
        return origin if self.server.origin_pattern.fullmatch(origin) and not credentials else None

    def do_OPTIONS(self):
        self.record()
        self.send_error(403)

    def do_POST(self):
        origin = self.record()
        if origin is not None and self.server.checked and self.path in CHECKED_REQUESTS:
            if self.headers.get("Content-Length") != str(len(CHECKED_BODY)):
                self.send_error(400)
                return
            body = self.rfile.read(len(CHECKED_BODY))
            if body != CHECKED_BODY:
                self.send_error(400)
                return
            if self.path == "/mismatch":
                body = b"abd"
            self.send_response(200)
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)
            return
        if origin is None or self.path != "/release" or "/batch-0" not in self.server.responses:
            self.send_error(403)
            return
        if not self.server.holding.wait(self.timeout):
            self.send_error(504)
            return
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", origin)
        self.send_header("Connection", "close")
        self.end_headers()
        self.server.released.set()

    def do_GET(self):
        origin = self.record()
        if origin is None or self.path not in self.server.responses:
            self.send_error(403)
            return
        if self.path == "/batch-0":
            self.server.holding.set()
            if not self.server.released.wait(self.timeout):
                self.send_error(504)
                return
        status, body = self.server.responses[self.path]
        self.send_response(status)
        self.send_header("Access-Control-Allow-Origin", origin)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Connection", "close")
        if self.path in ("/oversize", "/timeout"):
            self.send_header("Transfer-Encoding", "chunked")
        elif self.path == "/truncated":
            self.send_header("Content-Length", str(len(body) + 1))
        elif status != 204:
            self.send_header("Content-Length", str(len(body)))
        if self.path == "/redirect":
            self.send_header("Location", "/destination")
        self.end_headers()
        self.wfile.write(body)
        if self.path == "/timeout":
            try:
                self.rfile.read(1)
            except (ConnectionError, TimeoutError):
                pass

    def log_message(self, _format, *_args):
        pass


def test_assets(engine, port, *, concurrent, checked):
    background = ({"service_worker": BACKGROUND, "type": "module"} if engine == "chromium"
                  else {"scripts": [BACKGROUND], "type": "module"})
    origin = f"http://127.0.0.1:{port}"
    wasm = " 'wasm-unsafe-eval'" if checked is not None else ""
    local = " 'self'" if checked is not None else ""
    manifest = {
        "manifest_version": 3,
        "name": "Ouro Loopback Conformance",
        "version": "1.0.0",
        "action": {"default_popup": PAGE},
        "background": background,
        "content_security_policy": {
            "extension_pages": (
                f"default-src 'none'; script-src 'self'{wasm}; connect-src {origin}{local}; object-src 'none'"
            ),
        },
    }
    paths = (
        "runtime/browser/network.mjs", "runtime/browser/tasks.mjs", "runtime/browser/websocket.mjs",
        "tests/browser/extension_loopback.mjs", "tests/browser/wasm_conformance_assert.mjs",
    )
    assets = {
        **{path: (ROOT / path).read_bytes() for path in paths},
        "manifest.json": json.dumps(manifest).encode(),
        BACKGROUND: b"chrome.runtime.onInstalled.addListener(() => {});\n",
        PAGE: (b'<!doctype html><meta charset="utf-8"><output id="status">PENDING</output>'
               + (b'<button id="reload" type="button" hidden>Read committed digest</button>'
                  if checked is not None else b"")
               + b'<script type="module" src="tests/browser/extension_loopback.mjs"></script>'),
        "tests/browser/extension_loopback_port.mjs": (
            f"export const port = {port};\nexport const concurrent = {json.dumps(concurrent)};\n"
            f"export const checked = {json.dumps(checked is not None)};\n"
        ).encode(),
    }
    if checked is not None:
        workflow_paths = (
            "runtime/browser/crypto-provider.mjs", "runtime/browser/storage.mjs",
            "tests/browser/checked_wasm_async_app.mjs", "tests/browser/extension_host_conformance.mjs",
        )
        assets.update((name, data) for name, data in checked.items()
                      if name in workflow_paths or name.startswith("async-app/"))
    return assets


def browser_version(engine, executable, port, *, concurrent, checked):
    assets = test_assets(engine, port, concurrent=concurrent, checked=checked)
    if engine == "chromium":
        from playwright.sync_api import Error as PlaywrightError, expect
        from run_chromium_extension import DEADLINE_MS, check_extension_page, smoke

        def check(worker, page, _session):
            check_extension_page(worker, page, PAGE)
            if checked is not None:
                status = page.locator("#status")
                expect(status).to_have_attribute("data-phase", "written", timeout=DEADLINE_MS)
                page.locator("#reload").click(timeout=DEADLINE_MS)
                expect(status).to_have_attribute("data-phase", "read", timeout=DEADLINE_MS)
                expect(status).to_have_text("PASS", timeout=DEADLINE_MS)

        try:
            return smoke(assets, executable, check=check, loopback_port=port)
        except PlaywrightError as error:
            raise RuntimeError(str(error)) from error

    from run_firefox_extension import ELEMENT_ID, launch, temporary_firefox_workspace, wait_for, write_test_xpi

    def check_reloaded(client):
        def page_status():
            element = client.run("WebDriver:FindElement", using="css selector", value="#status")["value"][ELEMENT_ID]
            status = client.run("WebDriver:GetElementText", id=element)["value"]
            if status in ("", "PENDING"):
                return None
            phase = client.run("WebDriver:GetElementAttribute", id=element, name="data-phase")["value"]
            return phase, status

        if page_status() != ("written", "PASS"):
            raise RuntimeError("Firefox did not finish the workflow write phase")
        button = client.run("WebDriver:FindElement", using="css selector", value="#reload")["value"][ELEMENT_ID]
        client.run("WebDriver:ElementClick", id=button)

        def reloaded_status():
            result = page_status()
            return result if result != ("written", "PASS") else None

        result = wait_for(reloaded_status, 10, "Firefox did not finish the workflow read phase")
        if result != ("read", "PASS"):
            raise RuntimeError(f"Firefox workflow read after reload: {result}")

    with temporary_firefox_workspace("firefox-loopback-") as work:
        xpi = work / "test-extension.xpi"
        write_test_xpi(xpi, assets, PAGE)
        return launch(executable, work, xpi, PAGE, allow_loopback=True,
                      on_pass=check_reloaded if checked is not None else None)


def run(engine, executable, *, concurrent, checked=None):
    with ThreadingHTTPServer(("127.0.0.1", 0), LoopbackHandler) as server:
        server.daemon_threads = False
        server.requests = []
        server.origin_pattern = EXTENSION_ORIGINS[engine]
        server.checked = checked is not None
        server.responses = {} if server.checked else BATCH_RESPONSES if concurrent else RESPONSES
        server.holding = Event()
        server.released = Event()
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            version = browser_version(engine, executable, server.server_port, concurrent=concurrent, checked=checked)
        finally:
            server.shutdown()
            thread.join()
            print(f"LOOPBACK_REQUESTS 127.0.0.1:{server.server_port} {json.dumps(server.requests)}")
        origins = {origin for _, _, origin, _ in server.requests}
        actual = [(method, path, credentials) for method, path, _, credentials in server.requests]
        expected = ([("POST", path, False) for path in CHECKED_REQUESTS] if server.checked else
                    [("GET", path, False) for path in (BATCH_RESPONSES if concurrent else REQUESTS)])
        if concurrent:
            expected.append(("POST", "/release", False))
            expected.sort()
            actual.sort()
        if len(origins) != 1 or not server.origin_pattern.fullmatch(next(iter(origins))) or actual != expected:
            raise RuntimeError("unexpected loopback request trace")
    return version


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--engine", required=True, choices=EXTENSION_ORIGINS)
    parser.add_argument("--executable", type=Path, required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--concurrent", action="store_true", help="run eight overlapping Fetch tasks")
    mode.add_argument("--checked-conformance", type=Path,
                      help="prepared Wasm conformance directory for the echo, digest and storage workflow")
    args = parser.parse_args()
    try:
        checked = conformance_assets(args.checked_conformance.resolve(strict=True)) if args.checked_conformance else None
        version = run(args.engine, args.executable.resolve(strict=True), concurrent=args.concurrent, checked=checked)
    except (OSError, RuntimeError, ValueError, KeyError, TypeError) as error:
        print(f"LOOPBACK_EXTENSION_FAIL: {error}", file=sys.stderr)
        return 1
    marker = ("LOOPBACK_CHECKED_WORKFLOW_PASS" if checked is not None else
              "LOOPBACK_CONCURRENT_PASS" if args.concurrent else "LOOPBACK_EXTENSION_PASS")
    print(f"{marker} {args.engine} {version}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
