"""Transfer a published native tool between jobs of one CI run."""
from __future__ import annotations

import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import platform
import re
import stat
import subprocess
import sys
import tempfile
import time
from typing import TYPE_CHECKING
import zipfile

from bootstrap_historical import copy_hash, host_identity
from ci_plan import checked_commit, json_object, positive_id
from repo_support import configure_native_stack, hash_json, read_json_object_or_none, sha256_file
from selfhost_module_cache import cached_import_parser

if TYPE_CHECKING:
    from collections.abc import Sequence
    from selfhost_module_cache import ImportBytesParser

ROOT = Path(__file__).resolve().parents[1]
KIND = "ouro.ci-prepared-tool.v2"
FAMILIES = ("test", "collector", "repo-gate")
CACHE_TOOLS = {"analyzer-drive": ("tools/analyze/drive_main.ouro", "ouro-analyze-drive"),
               "lint": ("tools/lint.ouro", "ouro-lint")}
CACHE_FAMILIES = (*FAMILIES, *CACHE_TOOLS)
PREPARED_ENV = {family: f"OURO_CI_PREPARED_{family.replace('-', '_').upper()}_SHA256" for family in FAMILIES}
REPO_GATES = {"github-workflow-gate", "github-project-gate", "host-bound-inventory", "compiler-boundary", "docs-examples"}
COLLECTOR_GATES = {"analyze-precision", "lint-clippy", "parity", "pkg"}
METADATA = "prepared.json"


def consumes(family: str, gate: str) -> bool:
    if family == "analyzer-drive":
        return gate in {"analyze-precision", "analyze-precision-affected", "fix"}
    if family == "lint":
        return gate in {"lint-fixtures", "lint-clippy", "lint-semantic-contracts", "fix"} or bool(
            re.fullmatch(r"lint-production-[1-4]", gate))
    if family == "repo-gate":
        return gate in REPO_GATES
    runner = gate in {"test", "runtime-io", "samples-1", "samples-2"} or bool(
        re.fullmatch(r"compiler-checking-[1-9][0-9]*", gate))
    return runner or (family == "collector" and gate in COLLECTOR_GATES)


def prepared_tools_mode() -> str:
    mode = os.environ.get("OURO_CI_PREPARED_TOOLS", "enabled")
    if mode not in ("enabled", "disabled"):
        raise ValueError("OURO_CI_PREPARED_TOOLS must be enabled or disabled")
    return mode


def prepared_families(job_gates: dict[str, Sequence[str]], *, mode: str = "enabled") -> dict[str, list[str]]:
    if mode == "disabled":
        return {family: [] for family in FAMILIES}
    if mode != "enabled":
        raise ValueError("invalid prepared tool mode")
    result = {}
    for family in FAMILIES:
        jobs = sorted(job for job, gates in job_gates.items() if any(consumes(family, gate) for gate in gates))
        result[family] = jobs if len(jobs) > 1 else []
    return result


def family_tool(family: str) -> tuple[str, str]:
    from ci_gate import COLLECTOR_PREPARATION, HOST_TOOLS, TEST_RUNNER_PREPARATION

    if family in CACHE_TOOLS:
        return CACHE_TOOLS[family]
    if family == "repo-gate":
        return "tools/repo_gate/main.ouro", "ouro-repo-gate"
    key = {"collector": COLLECTOR_PREPARATION, "test": TEST_RUNNER_PREPARATION}[family]
    entry, name, _cache = HOST_TOOLS[key]
    return entry, name


def payload_files(entry: str, name: str) -> dict[str, bool]:
    from native_tool_build import tool_companions

    tools = [(entry, name)]
    files = {}
    for tool_entry, tool_name in tools:
        executable = tool_name + (".exe" if os.name == "nt" else "")
        for filename in (executable, tool_name + ".sources", tool_name + ".build.json"):
            if Path(filename).name != filename or filename == METADATA or filename in files:
                raise ValueError(f"conflicting prepared tool filename: {filename}")
            files[filename] = filename == executable
        tools.extend(tool_companions(tool_entry))
    return files


def build_path(path: Path) -> Path:
    path = ROOT / path
    if not path.is_relative_to(ROOT / "_build") or path.resolve() != path:
        raise ValueError(f"prepared tool path must be a regular checkout build path: {path}")
    return path


def workflow_origin() -> tuple[dict, int]:
    env = os.environ
    origin = {key: env[key] for key in ("GITHUB_RUN_ID", "GITHUB_REPOSITORY_ID", "GITHUB_SHA",
                                        "GITHUB_WORKFLOW_SHA", "GITHUB_WORKFLOW_REF")}
    if (env.get("GITHUB_ACTIONS") != "true" or not origin["GITHUB_WORKFLOW_REF"]
            or not re.fullmatch("[0-9a-f]{40}", origin["GITHUB_WORKFLOW_SHA"])):
        raise ValueError("prepared tools require the current workflow run, revision and attempt")
    for key in ("GITHUB_RUN_ID", "GITHUB_REPOSITORY_ID"):
        positive_id(origin[key])
    if checked_commit(ROOT, origin["GITHUB_SHA"]) != origin["GITHUB_SHA"]:
        raise ValueError("checked out revision differs from the workflow SHA")
    return origin, int(positive_id(env["GITHUB_RUN_ATTEMPT"]))


def runtime_host(selected: dict) -> dict:
    host = {"image_os": os.environ.get("ImageOS"), "platform": selected["platform"], "machine": selected["machine"]}
    if not all(host.values()):
        raise ValueError("prepared tools require the host OS and architecture")
    if host["platform"] == "linux":
        name, version = platform.libc_ver()
        if not name or not version:
            raise ValueError("prepared tools require the Linux C runtime version")
        host["libc"] = {"name": name, "version": version}
    return host


def compiler_origin() -> tuple[Path, dict]:
    import bootstrap_compiler
    from ci_gate import compiler_evidence_paths
    import ouro_build

    cfg = ouro_build.load_config(argparse.Namespace())
    compiler = build_path(cfg.path("c_build_dir") / "ouro1")
    receipt = build_path(compiler.with_name("ouro1.bootstrap.json"))
    record = read_json_object_or_none(receipt)
    if record is None:
        raise ValueError("missing current compiler receipt for prepared tools")
    compiler_evidence_paths(ROOT, compiler, record)
    selected = bootstrap_compiler.current_inputs(ROOT, cfg, ouro_build)
    if not bootstrap_compiler.installed_current(compiler, receipt, selected):
        raise ValueError("prepared tool compiler or bootstrap evidence differs from current inputs")
    return compiler, {"key": hash_json(selected), "binary_sha256": sha256_file(compiler),
                      "receipt_sha256": sha256_file(receipt), "host": runtime_host(selected)}


def tool_request(entry: str, binary: Path, compiler: Path) -> argparse.Namespace:
    return argparse.Namespace(entry=entry, output=binary, compiler=compiler, fuel=60000, check=False)


def write_packet(packet: Path, source: Path, files: dict[str, bool], origin: dict, attempt: int, *,
                 producer_host: dict) -> str:
    hashes = {}
    with zipfile.ZipFile(packet, "x") as archive:
        for name in files:
            path = build_path(source / name)
            if not path.is_file():
                raise ValueError("missing prepared tool file: " + name)
            with path.open("rb") as stream, archive.open(name, "w") as member:
                hashes[name] = copy_hash(stream, member)
        metadata = {"kind": KIND, "origin": origin, "attempt": attempt, "files": hashes, "producer_host": producer_host}
        archive.writestr(METADATA, json.dumps(metadata, sort_keys=True))
    return sha256_file(packet)


def verify_packet_origin(metadata: dict, origin: dict, producer_host: dict | None) -> None:
    recorded = metadata["origin"]
    if (not isinstance(recorded, dict) or recorded.keys() != origin.keys() or recorded["family"] != origin["family"]
            or recorded["workflow"] != origin["workflow"]):
        raise ValueError("prepared tool workflow or family differs")
    compiler = recorded["compiler"]
    if not isinstance(compiler, dict) or compiler.get("host") != origin["compiler"]["host"]:
        raise ValueError("prepared tool host ABI differs")
    if compiler != origin["compiler"]:
        raise ValueError("prepared tool compiler inputs, binary or receipt differ")
    # The image and linker hashes identify the producer. Consumers execute the linked binary on the checked ABI.
    built_on = metadata["producer_host"]
    if (not isinstance(built_on, dict) or set(built_on) != {"image", "image_os", "python", "tools"}
            or built_on["image_os"] != compiler["host"]["image_os"]
            or not all(isinstance(built_on[key], str) and built_on[key] for key in ("image", "python"))
            or not isinstance(built_on["tools"], dict) or set(built_on["tools"]) != {"as", "ld"}
            or (producer_host is not None and built_on != producer_host)):
        raise ValueError("prepared tool producer host evidence differs")
    for name, digest in built_on["tools"].items():
        if digest is None and compiler["host"]["platform"] != "linux":
            continue
        if not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest):
            raise ValueError(f"prepared tool producer {name} has no SHA-256")


def read_packet(packet: Path, digest: str, stage: Path, origin: dict, attempt: int,
                compiler: Path, *, parse_bytes: ImportBytesParser, producer_host: dict | None = None) -> tuple[dict[str, bool], int]:
    from native_tool_build import verify_published_tool

    if not re.fullmatch("[0-9a-f]{64}", digest):
        raise ValueError("invalid prepared tool producer SHA-256")
    packet = build_path(packet)
    if not packet.is_file():
        raise ValueError(f"prepared tool archive is missing or is not a regular file: {packet}")
    entry, name = family_tool(origin["family"])
    files = payload_files(entry, name)
    # Hash and unpack the same bytes even if the download path is replaced.
    with tempfile.TemporaryFile(dir=stage) as sealed:
        with packet.open("rb") as stream:
            if copy_hash(stream, sealed) != digest:
                raise ValueError("prepared tool archive SHA-256 differs from the producer output")
        archive_bytes = sealed.tell()
        sealed.seek(0)
        with zipfile.ZipFile(sealed) as archive:
            members = archive.infolist()
            if (sorted(info.orig_filename for info in members) != sorted((*files, METADATA))
                    or any(info.filename != info.orig_filename or info.compress_type != zipfile.ZIP_STORED
                           or info.compress_size != info.file_size or info.flag_bits & 1 or info.external_attr & 0x10
                           or stat.S_IFMT(info.external_attr >> 16) not in (0, stat.S_IFREG) for info in members)):
                raise ValueError("missing, duplicate, non-regular or unexpected prepared tool archive member")
            if archive.getinfo(METADATA).file_size > 64 * 1024:
                raise ValueError("invalid prepared tool metadata size")
            metadata = json_object(archive.read(METADATA).decode("utf-8"))
            # A partial rerun can consume its successful producer's earlier attempt.
            if (set(metadata) != {"kind", "origin", "attempt", "files", "producer_host"} or metadata["kind"] != KIND
                    or type(metadata["attempt"]) is not int or not 1 <= metadata["attempt"] <= attempt
                    or not isinstance(metadata["files"], dict) or metadata["files"].keys() != files.keys()):
                raise ValueError("prepared tool manifest differs")
            verify_packet_origin(metadata, origin, producer_host)
            for filename, executable in files.items():
                path = stage / filename
                with archive.open(filename) as member, path.open("xb") as output:
                    if copy_hash(member, output) != metadata["files"][filename]:
                        raise ValueError("prepared tool member hash differs: " + filename)
                if executable:
                    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    verify_published_tool(tool_request(entry, stage / name, compiler), parse_bytes=parse_bytes)
    return files, archive_bytes


def export_tool(family: str, packet: Path, compiler: Path, origin: dict, attempt: int, *,
                parse_bytes: ImportBytesParser) -> tuple[str, int]:
    from native_tool_build import build_tool

    entry, name = family_tool(family)
    with tempfile.TemporaryDirectory(dir=packet.parent) as temporary:
        stage = Path(temporary)
        producer_host = host_identity()
        report = build_tool(tool_request(entry, stage / name, compiler), parse_bytes=parse_bytes)
        candidate = stage / packet.name
        digest = write_packet(candidate, stage, payload_files(entry, name), origin, attempt, producer_host=producer_host)
        verified = stage / "verified"
        verified.mkdir()
        _files, archive_bytes = read_packet(candidate, digest, verified, origin, attempt, compiler, parse_bytes=parse_bytes,
                                            producer_host=producer_host)
        if hash_json(read_json_object_or_none(verified / (name + ".build.json"))) != hash_json(report):
            raise ValueError("published receipt changed after the native build")
        if compiler_origin()[1] != origin["compiler"] or host_identity() != producer_host:
            raise ValueError("compiler or host changed during prepared tool publication")
        candidate.replace(packet)
    return digest, archive_bytes


def destinations(family: str, gate_names: Sequence[str], compiler: Path) -> list[Path]:
    from ci_gate import SCOPED_PR_GATES, gates

    known = {gate.name: gate for gate in gates()}
    valid_names = known.keys() | SCOPED_PR_GATES
    if (not isinstance(gate_names, list) or not all(isinstance(gate, str) and gate in valid_names for gate in gate_names)
            or len(set(gate_names)) != len(gate_names)):
        raise ValueError("prepared tool consumers must be an array of distinct selected gates")
    selected = [name for name in gate_names if consumes(family, name)]
    if not selected:
        raise ValueError("no selected gate consumes prepared tool family " + family)
    if family != "test":
        return [compiler.parent]
    paths = []
    for name in selected:
        env = dict(known[name].env)
        path, = [env[key] for key in ("TEST_SUITE_OUT", "SAMPLES_SUITE_OUT", "RUNTIME_IO_OUT") if key in env]
        paths.append(build_path(Path(path)))
    return sorted(set(paths))


def install_tool(family: str, stage: Path, files: dict[str, bool], outputs: Sequence[Path], compiler: Path, *,
                 parse_bytes: ImportBytesParser) -> None:
    from ci_gate import copy_prepared_tool
    from native_tool_build import OUTPUT_LOCK_SUFFIX, verify_published_tool
    from ouro_build import cache_access

    entry, name = family_tool(family)
    # Restore every previous output if a later sidecar or gate installation fails.
    with ExitStack() as locks, ExitStack() as rollback:
        targets = sorted(build_path(directory / filename) for directory in outputs
                         for filename, executable in files.items() if executable)
        for target in targets:
            alternate = target.with_suffix("") if target.suffix == ".exe" else target.with_name(target.name + ".exe")
            if alternate.exists() or alternate.is_symlink():
                raise ValueError(f"alternate prepared tool executable exists: {alternate}")
            build_path(target.with_name(f".{target.name}{OUTPUT_LOCK_SUFFIX}"))
            locks.enter_context(cache_access(target, exclusive=True, lock_suffix=OUTPUT_LOCK_SUFFIX,
                                             resolve_target=False))
        for index, output in enumerate(outputs):
            output.mkdir(parents=True, exist_ok=True)
            candidate = stage / f"install-{index}"
            copy_prepared_tool(stage / name, candidate / name, entry=entry, compiler=compiler, parse_bytes=parse_bytes)
            for filename in files:
                target = build_path(output / filename)
                if target.exists() and not target.is_file():
                    raise ValueError(f"prepared tool target is not a regular file: {target}")
                if target.exists():
                    backup = candidate / (filename + ".previous")
                    target.replace(backup)
                    rollback.callback(backup.replace, target)
                else:
                    rollback.callback(target.unlink, missing_ok=True)
                (candidate / filename).replace(target)
            verify_published_tool(tool_request(entry, output / name, compiler), parse_bytes=parse_bytes)
        rollback.pop_all()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    export = commands.add_parser("export")
    consume = commands.add_parser("import")
    for sub in (export, consume):
        sub.add_argument("--family", choices=CACHE_FAMILIES, required=True)
        sub.add_argument("--archive", required=True, type=Path)
    export.add_argument("--github-output", required=True, type=Path)
    consume.add_argument("--sha256", required=True)
    consume.add_argument("--gates-json", required=True)
    args = parser.parse_args(argv)
    started = time.perf_counter()
    try:
        packet = build_path(args.archive)
        if packet.name != args.family + ".zip":
            raise ValueError("prepared archive filename must match its selected family")
        configure_native_stack()
        workflow, attempt = workflow_origin()
        compiler, identity = compiler_origin()
        origin = {"workflow": workflow, "compiler": identity, "family": args.family}
        parse_bytes = cached_import_parser()
        if args.action == "export":
            packet.parent.mkdir(parents=True, exist_ok=True)
            digest, archive_bytes = export_tool(args.family, packet, compiler, origin, attempt, parse_bytes=parse_bytes)
            with args.github_output.open("a", encoding="utf-8") as output:
                output.write(f"sha256={digest}\nartifact=prepared-{args.family}-{workflow['GITHUB_RUN_ID']}-{attempt}\n")
        else:
            outputs = destinations(args.family, json.loads(args.gates_json), compiler)
            digest = args.sha256
            with tempfile.TemporaryDirectory(dir=packet.parent) as temporary:
                stage = Path(temporary)
                files, archive_bytes = read_packet(packet, digest, stage, origin, attempt, compiler, parse_bytes=parse_bytes)
                install_tool(args.family, stage, files, outputs, compiler, parse_bytes=parse_bytes)
            with Path(os.environ["GITHUB_ENV"]).open("a", encoding="utf-8") as env:
                if args.family in CACHE_TOOLS:
                    flag = "OURO_PR_ANALYZER_DRIVE" if args.family == "analyzer-drive" else "OURO_PR_LINT_TOOLS"
                    env.write(f"{flag}={compiler.parent.as_posix()}\n")
                else:
                    env.write(f"{PREPARED_ENV[args.family]}={digest}\n")
                if args.family == "test":
                    env.write("OURO_CI_PREPARED_TEST=1\n")
        print(f"CI_PREPARED_TOOLS action={args.action} family={args.family} bytes={archive_bytes} "
              f"elapsed_s={time.perf_counter() - started:.3f} compiler_key={identity['key']} sha256={digest}")
    except (OSError, EOFError, KeyError, TypeError, RuntimeError, ValueError, subprocess.SubprocessError,
            zipfile.BadZipFile) as exc:
        print(f"CI_PREPARED_TOOLS: FAIL {args.action} {args.family}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
