"""Observe successful Win64 page allocations and releases for the PE buffer fixture."""

import argparse
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import frontend_regen

ENTRY = "tests/native_managed/pe_buffer_section.ouro"
EXECUTOR = "runtime/systems_buffer.ouro"


def observe_calls(source):
    # The collector also uses raw pages. Count only the executor's reservations.
    calls = {
        b"(raw_pages_allocate capacity width)": b"(Observe.pe_buffer_observe_allocation capacity width)",
        b"(raw_pages_release base)": b"(Observe.pe_buffer_observe_release base)",
    }
    for call, observed in calls.items():
        if source.count(call) != 1:
            raise ValueError(f"{EXECUTOR} must have one call to {call.decode()}")
        source = source.replace(call, observed)
    names = b"(pe_buffer_observe_allocation, pe_buffer_observe_release)"
    return b'import "../tests/pe_buffer_observer.ouro" as Observe exposing ' + names + b';\n' + source


def stage_sources(directory):
    def copy_source(path):
        relative = path.relative_to(ROOT)
        data = path.read_bytes()
        if relative.as_posix() == EXECUTOR:
            data = observe_calls(data)
        destination = directory / relative
        destination.parent.mkdir(exist_ok=True, parents=True)
        destination.write_bytes(data)
        return data

    units = frontend_regen.collect_units_many([ENTRY], source_root=ROOT, read_source=copy_source)
    if "tests/pe_buffer_observer.ouro" not in units[ENTRY]:
        raise ValueError("the observed fixture lacks its allocation observer")


def verify_events(output):
    rows = output.splitlines()
    if len(rows) != 4:
        raise ValueError(f"expected four allocation events, got {len(rows)}")
    for label, allocation, release in (("normal exit", *rows[:2]), ("handled error", *rows[2:])):
        match = re.fullmatch(rb"allocated ([1-9][0-9]{0,19})", allocation)
        if match is None or int(match[1]) >= 2**64 or release != b"released " + match[1]:
            raise ValueError(f"{label} must allocate one buffer and release the same address once")


def run(builder):
    if os.name != "nt":
        raise ValueError("the observed fixture requires native Windows x86-64 execution")
    build = ROOT / "_build"
    build.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="pe-buffer-audit-", dir=build) as temp:
        directory = Path(temp)
        stage_sources(directory)
        binary = "pe-buffer.exe"
        emission = subprocess.run([builder, ENTRY, binary], cwd=directory, capture_output=True, timeout=300)
        if emission.returncode:
            detail = (emission.stderr + emission.stdout).decode("utf-8", "replace")
            raise ValueError(f"fixture compilation exited {emission.returncode}\n{detail}")
        probe = subprocess.run([directory / binary], cwd=directory, capture_output=True, timeout=30)
        if probe.returncode != 42 or probe.stderr:
            raise ValueError(f"fixture exit {probe.returncode}, stderr {probe.stderr.decode('utf-8', 'replace')!r}")
        verify_events(probe.stdout)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("builder", type=Path, help="existing ouro-native-build.exe")
    options = parser.parse_args()
    try:
        run(options.builder.resolve(strict=True))
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        sys.exit(f"PE_BUFFER_AUDIT: FAIL {error}")
    print("PE_BUFFER_AUDIT: OK one allocation and matching release on normal exit and handled error")
