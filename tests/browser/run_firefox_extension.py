#!/usr/bin/env python3
"""Check a local Ouro extension with Firefox's temporary add-on API."""

import argparse
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit
from zipfile import ZipFile

from extension_artifacts import CONFORMANCE, POPUP, ROOT, conformance_assets, packaged_assets

LAUNCHER = "webextension/test-open-page.mjs"
ELEMENT_ID = "element-6066-11e4-a52e-4f735466cecf"
PROFILE_CLEANUP_SECONDS = 5
SHUTDOWN_SECONDS = 5
ACKNOWLEDGED_SHUTDOWN_SECONDS = 20


@dataclass
class FirefoxXpiTiming:
    browser_launch_to_marionette_session_ns: int | None = None
    xpi_install_started_ns: int | None = None
    xpi_install_to_first_result_ns: int | None = None
    browser_build_id: str | None = None


def _clear_firefox_workspace(work, identity):
    deadline = time.monotonic() + PROFILE_CLEANUP_SECONDS
    reported_lock = False
    while True:
        if work.resolve(strict=True) != work or not os.path.samestat(work.lstat(), identity):
            raise ValueError(f"{work}: Firefox temporary workspace path changed")
        try:
            shutil.rmtree(work)
        except OSError as error:
            remaining = deadline - time.monotonic()
            if getattr(error, "winerror", None) not in (32, 33) or remaining <= 0:
                raise
            if not reported_lock:
                print(f"FIREFOX_CLEANUP_RETRY: {error}", file=sys.stderr)
                reported_lock = True
            time.sleep(min(0.05, remaining))
        else:
            return


@contextmanager
def temporary_firefox_workspace(prefix):
    scratch = (ROOT / "_build").resolve()
    if not scratch.is_relative_to(ROOT):
        raise ValueError("Firefox temporary workspace must stay inside the repository")
    scratch.mkdir(exist_ok=True)
    # Keep every deletion behind the workspace identity check.
    work = Path(tempfile.mkdtemp(prefix=prefix, dir=scratch))
    identity = work.lstat()
    failed = False
    try:
        yield work
    except BaseException:
        failed = True
        raise
    finally:
        try:
            _clear_firefox_workspace(work, identity)
        except (OSError, ValueError) as error:
            if not failed:
                raise
            print(f"FIREFOX_CLEANUP_FAIL: {error}", file=sys.stderr)


def write_test_xpi(path, assets, page):
    manifest = json.loads(assets["manifest.json"])
    forbidden = {"permissions", "host_permissions", "optional_permissions", "optional_host_permissions", "content_scripts"}
    if manifest["manifest_version"] != 3 or forbidden.intersection(manifest) or page not in assets or LAUNCHER in assets:
        raise ValueError("expected a local Manifest V3 package for the Firefox test")
    background = manifest["background"]
    if page == CONFORMANCE:
        manifest["background"] = {"scripts": [background["service_worker"]], "type": "module"}
    elif manifest["action"]["default_popup"] != page or "service_worker" in background:
        raise ValueError("expected a Firefox event page and the packaged popup")
    manifest["background"]["scripts"].append(LAUNCHER)
    launcher = ("browser.runtime.onInstalled.addListener(() => {\n"
                f"  void browser.tabs.create({{url: browser.runtime.getURL({json.dumps(page)})}});\n"
                "});\n")
    entries = {**assets, "manifest.json": json.dumps(manifest), LAUNCHER: launcher}
    with ZipFile(path, "x") as archive:
        for name, contents in sorted(entries.items()):
            archive.writestr(name, contents)


def receive(stream):
    prefix = bytearray()
    while len(prefix) <= 9:
        item = stream.read(1)
        if item == b":":
            size = int(prefix)
            if size > 4_000_000:
                raise ValueError("oversized Marionette reply")
            payload = stream.read(size)
            if len(payload) != size:
                raise ValueError("truncated Marionette reply")
            return json.loads(payload)
        if not item.isdigit():
            raise ValueError("invalid Marionette frame")
        prefix.extend(item)
    raise ValueError("oversized Marionette frame length")


class Marionette:
    def __init__(self, browser, stream):
        if receive(stream) != {"applicationType": "gecko", "marionetteProtocol": 3}:
            raise ValueError("expected Marionette protocol 3")
        self.browser = browser
        self.stream = stream
        self.sequence = 0

    def run(self, command, **parameters):
        self.sequence += 1
        payload = json.dumps([0, self.sequence, command, parameters]).encode()
        try:
            self.browser.sendall(str(len(payload)).encode() + b":" + payload)
            kind, sequence, error, result = receive(self.stream)
        except TimeoutError as error:
            raise TimeoutError(f"{command}: {error}") from error
        if (kind, sequence) != (1, self.sequence):
            raise RuntimeError(f"{command}: unexpected Marionette reply")
        if error:
            raise RuntimeError(f"{command}: {error['error']}: {error['message']}")
        return result


def wait_for(read, seconds, message):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        value = read()
        if value:
            return value
        time.sleep(0.1)
    raise RuntimeError(message)


def connect(port, process):
    try:
        return socket.create_connection(("127.0.0.1", port), timeout=0.25)
    except OSError:
        if process.poll() is not None:
            raise RuntimeError(f"Firefox exited at startup with status {process.returncode}") from None
        return None


def check_page(client, xpi, page, *, on_session, on_pass=None, on_page=None, timing=None):
    capabilities = {"timeouts": {"implicit": 5000}}
    session = client.run("WebDriver:NewSession", alwaysMatch=capabilities)
    on_session(session["capabilities"])
    version = session["capabilities"]["browserVersion"]
    print(f"FIREFOX_VERSION {version}", flush=True)
    if timing is not None:
        timing.xpi_install_started_ns = time.monotonic_ns()
    addon = client.run("Addon:Install", path=str(xpi), temporary=True)["value"]

    def select_page():
        for handle in client.run("WebDriver:GetWindowHandles"):
            client.run("WebDriver:SwitchToWindow", handle=handle)
            address = urlsplit(client.run("WebDriver:GetCurrentURL")["value"])
            if address.scheme == "moz-extension" and address.path == f"/{page}":
                return handle
        return None

    wait_for(select_page, 10, f"temporary add-on did not open {page}")
    if on_page is None:
        status_element = client.run("WebDriver:FindElement", using="css selector", value="#status")["value"][ELEMENT_ID]

        def read_status():
            status = client.run("WebDriver:GetElementText", id=status_element)["value"]
            return status if status not in ("", "Running", "PENDING") else None

        result = wait_for(read_status, 10, f"{page} did not finish")
        if result != "PASS":
            raise RuntimeError(f"{page}: {result}")
    else:
        on_page(client)
    if on_pass is not None:
        on_pass(client)
    client.run("Addon:Uninstall", id=addon)
    return version


def firefox_arguments(profile, *, allow_loopback=False):
    args = ["-headless", "-no-remote", "-profile", profile, "-marionette"]
    if not allow_loopback:
        args.append("-offline")
    return [*args, "about:blank"]


def _win_parent_pid(pid):
    sys.path.insert(0, str(ROOT / "scripts"))
    try:
        import memory_watch
    finally:
        sys.path.pop(0)
    if Path(memory_watch.__file__).resolve() != ROOT / "scripts/memory_watch.py":
        raise RuntimeError("expected the repository Windows process observer")
    return memory_watch.proc_parent_map_win().get(pid)


class WindowsFirefoxChild:
    def __init__(self, pid, launcher_pid):
        import _winapi

        process_terminate = 0x0001
        query_limited_information = 0x1000
        access = _winapi.SYNCHRONIZE | process_terminate | query_limited_information
        handle = _winapi.OpenProcess(access, False, pid)
        try:
            if _win_parent_pid(pid) != launcher_pid:
                raise RuntimeError(f"Firefox PID {pid}: expected a child of launcher PID {launcher_pid}")
        except BaseException:
            _winapi.CloseHandle(handle)
            raise
        self.api = _winapi
        self.handle = handle
        self.pid = pid

    def wait(self, *, timeout):
        result = self.api.WaitForSingleObject(self.handle, int(timeout * 1000))
        if result == self.api.WAIT_TIMEOUT:
            raise subprocess.TimeoutExpired(f"Firefox PID {self.pid}", timeout)
        if result != self.api.WAIT_OBJECT_0:
            raise RuntimeError(f"Firefox PID {self.pid}: unexpected wait status {result}")
        return self.api.GetExitCodeProcess(self.handle)

    def terminate(self):
        try:
            self.wait(timeout=0)
        except subprocess.TimeoutExpired:
            self.api.TerminateProcess(self.handle, 1)

    def close(self):
        self.api.CloseHandle(self.handle)


def finish_firefox(launcher, child, *, quit_acknowledged=False):
    grace = ACKNOWLEDGED_SHUTDOWN_SECONDS if child is not None and quit_acknowledged else SHUTDOWN_SECONDS
    deadline = time.monotonic() + grace
    launcher_name = f"launcher PID {launcher.pid}"
    child_name = f"Gecko child PID {child.pid}" if child is not None else None
    try:
        if child is not None:
            phase = f"{child_name} wait"
            child_exit = child.wait(timeout=grace)
        phase = f"{launcher_name} wait"
        launcher_exit = launcher.wait(timeout=max(0, deadline - time.monotonic()))
    except subprocess.TimeoutExpired as error:
        timed_out = phase
        child_termination_error = ""
        try:
            if child is not None:
                child.terminate()
        except OSError as failure:
            child_termination_error = f". {child_name} terminate: {failure}"
        try:
            phase = f"{launcher_name} poll"
            if launcher.poll() is None:
                phase = f"{launcher_name} terminate"
                launcher.terminate()
            if child is not None:
                phase = f"{child_name} wait"
                child.wait(timeout=SHUTDOWN_SECONDS)
            phase = f"{launcher_name} wait"
            launcher.wait(timeout=SHUTDOWN_SECONDS)
        except (OSError, subprocess.TimeoutExpired) as failure:
            raise RuntimeError(
                "Firefox could not exit after forced shutdown. "
                f"{timed_out} timed out after {grace} seconds{child_termination_error}. {phase}: {failure}"
            ) from failure
        raise RuntimeError(
            f"Firefox did not shut down within {grace} seconds ({timed_out}){child_termination_error}"
        ) from error
    if launcher_exit or (child is not None and child_exit):
        raise RuntimeError(f"Firefox exited with launcher status {launcher_exit} and browser status "
                           f"{child_exit if child is not None else launcher_exit}")


@contextmanager
def _report_firefox_failure(log):
    try:
        yield
    except BaseException:
        try:
            tail_bytes = 4000
            with log.open("rb") as diagnostic:
                diagnostic.seek(max(0, os.fstat(diagnostic.fileno()).st_size - tail_bytes))
                print(diagnostic.read(tail_bytes).decode(errors="replace"), file=sys.stderr)
        except OSError as error:
            print(f"FIREFOX_LOG: {error}", file=sys.stderr)
        raise


def launch(executable, work, xpi, page, *, on_pass=None, on_page=None, allow_loopback=False, timing=None):
    profile = work / "profile"
    profile.mkdir()
    with socket.socket() as reserve:
        reserve.bind(("127.0.0.1", 0))
        port = reserve.getsockname()[1]
    prefs = {"marionette.port": port, "browser.offline": not allow_loopback, "network.manage-offline-status": False}
    (profile / "user.js").write_text("".join(f"user_pref({json.dumps(name)}, {json.dumps(value)});\n"
                                            for name, value in prefs.items()), encoding="utf-8")
    command = [executable, *firefox_arguments(profile, allow_loopback=allow_loopback)]
    env = dict(os.environ, MOZ_DISABLE_NONLOCAL_CONNECTIONS="1")
    log = work / "firefox.log"
    with _report_firefox_failure(log), log.open("wb") as output, ExitStack() as child_resources:
        started = time.monotonic_ns() if timing is not None else None
        process = subprocess.Popen(command, env=env, stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT)
        child = None

        def bind_process(capabilities):
            nonlocal child
            if timing is not None:
                timing.browser_launch_to_marionette_session_ns = time.monotonic_ns() - started
                timing.browser_build_id = capabilities.get("moz:buildID")
            if os.name == "nt":
                if Path(capabilities["moz:profile"]).resolve(strict=True) != profile:
                    raise RuntimeError("Firefox session returned a different profile")
                pid = capabilities["moz:processID"]
                if type(pid) is not int or not 1 <= pid <= 0xffffffff:
                    raise ValueError("expected a valid Firefox process ID")
                if pid != process.pid:
                    child = WindowsFirefoxChild(pid, process.pid)
                    child_resources.callback(child.close)

        failed = False
        quit_acknowledged = False
        try:
            with wait_for(lambda: connect(port, process), 20, "Marionette startup timed out") as browser:
                browser.settimeout(8)
                with browser.makefile("rb") as stream:
                    client = Marionette(browser, stream)
                    try:
                        version = check_page(client, xpi, page, on_session=bind_process, on_pass=on_pass, on_page=on_page,
                                             timing=timing)
                    finally:
                        try:
                            reply = client.run("Marionette:Quit", flags=["eForceQuit"])
                            quit_acknowledged = isinstance(reply, dict) and reply.get("cause") == "shutdown"
                        except (OSError, ValueError, RuntimeError) as error:
                            print(f"FIREFOX_QUIT: {error}", file=sys.stderr)
        except BaseException:
            failed = True
            raise
        finally:
            try:
                finish_firefox(process, child, quit_acknowledged=quit_acknowledged)
            except (OSError, RuntimeError, subprocess.SubprocessError) as error:
                if not failed:
                    raise
                print(f"FIREFOX_SHUTDOWN_FAIL: {error}", file=sys.stderr)
    return version


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("package", type=Path)
    parser.add_argument("compiler_receipt", type=Path, nargs="?")
    parser.add_argument("--executable", type=Path, required=True, help="installed Firefox executable")
    parser.add_argument("--wasm-conformance", action="store_true", help="run the prepared Wasm conformance page")
    args = parser.parse_args()
    if args.wasm_conformance == (args.compiler_receipt is not None):
        parser.error("supply a compiler receipt, or select --wasm-conformance with a prepared directory")
    try:
        package = args.package.resolve(strict=True)
        if args.wasm_conformance:
            page = CONFORMANCE
            assets = conformance_assets(package)
        else:
            page = POPUP
            assets = packaged_assets(package, args.compiler_receipt, profile="firefox")
        executable = args.executable.resolve(strict=True)
        with temporary_firefox_workspace("firefox-extension-") as work:
            xpi = work / "test-extension.xpi"
            write_test_xpi(xpi, assets, page)
            version = launch(executable, work, xpi, page)
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.SubprocessError) as error:
        print(f"FIREFOX_EXTENSION_FAIL: {error}", file=sys.stderr)
        return 1
    print(f"FIREFOX_EXTENSION_PASS {version} {page} temporary test XPI")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
