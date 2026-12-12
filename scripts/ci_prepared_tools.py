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
from repo_support import configure_native_stack, hash_json, read_json_object_or_none, sha256_file, write_json_atomic
from selfhost_module_cache import cached_import_parser

if TYPE_CHECKING:
    from collections.abc import Sequence
    from selfhost_module_cache import ImportBytesParser

ROOT = Path(__file__).resolve().parents[1]
KIND = "ouro.ci-prepared-tool.v2"
PRODUCTION_LINT = "production-lint"
DEFAULT_MODE = "with-smith"
CACHE_TOOLS = {"analyzer-drive": ("tools/analyze/drive_main.ouro", "ouro-analyze-drive"),
               "lint": ("tools/lint.ouro", "ouro-lint")}
CACHE_FAMILIES = ("test", "collector", "repo-gate", *CACHE_TOOLS)
FAMILIES = (*CACHE_FAMILIES, "smith", PRODUCTION_LINT)
PREPARED_ENV = {family: f"OURO_CI_PREPARED_{family.replace('-', '_').upper()}_SHA256" for family in FAMILIES}
REPO_GATES = {"github-workflow-gate", "github-project-gate", "host-bound-inventory", "compiler-boundary", "docs-examples", "memory-budget"}
COLLECTOR_GATES = {"analyze-precision", "lint-clippy", "parity", "parity-smoke", "pkg", "memory-budget"}
TOOL_DIR_ENV = {"analyzer-drive": "OURO_PR_ANALYZER_DRIVE", "lint": "OURO_PR_LINT_TOOLS",
                "collector": "OURO_PR_COLLECTOR", "repo-gate": "OURO_PR_REPO_GATE"}
METADATA = "prepared.json"
MAX_ARCHIVE_BYTES = 512 * 1024 * 1024
SMITH_FINGERPRINTS = "ouro.ci-smith-tool-fingerprints.v1"
SMITH_PRODUCER_HASHES = ("compiler_key", "compiler_sha256", "compiler_receipt_sha256", "host_sha256")


def consumes(family: str, gate: str) -> bool:
    if family == "analyzer-drive":
        return gate in {"analyze-precision", "analyze-precision-affected", "fix", "memory-budget"}
    if family == PRODUCTION_LINT:
        return bool(re.fullmatch(r"lint-production-[1-4]", gate))
    if family == "lint":
        return gate in {"lint-fixtures", "lint-clippy", "lint-semantic-contracts", "fix"} or bool(
            re.fullmatch(r"lint-production-[1-4]", gate))
    if family == "smith":
        return gate in {"ouro-smith", "ouro-smith-nightly"}
    if family == "repo-gate":
        return gate in REPO_GATES
    runner = gate in {"test", "runtime-io", "samples-1", "samples-2"} or bool(
        re.fullmatch(r"compiler-checking-[1-9][0-9]*", gate))
    return runner or (family == "collector" and gate in COLLECTOR_GATES)


def prepared_tools_mode() -> str:
    mode = os.environ.get("OURO_CI_PREPARED_TOOLS", DEFAULT_MODE)
    if mode not in ("enabled", "with-smith", "disabled"):
        raise ValueError("OURO_CI_PREPARED_TOOLS must be enabled, with-smith or disabled")
    return mode


def prepared_families(job_gates: dict[str, Sequence[str]], *, mode: str = DEFAULT_MODE) -> dict[str, list[str]]:
    if mode == "disabled":
        return {family: [] for family in FAMILIES}
    if mode not in ("enabled", "with-smith"):
        raise ValueError("invalid prepared tool mode")
    result = {}
    for family in FAMILIES:
        jobs = sorted(job for job, gates in job_gates.items()
                      if any(consumes(family, gate) and not (family == "lint" and consumes(PRODUCTION_LINT, gate))
                             for gate in gates))
        result[family] = jobs if len(jobs) > 1 and (family != "smith" or mode == "with-smith") else []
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


def family_entries(family: str) -> list[tuple[str, str]]:
    if family == PRODUCTION_LINT:
        return [family_tool("lint"), ("tools/pkg/main.ouro", "ouro-pkg")]
    if family == "smith":
        from ourosmith.host import TOOLS, tool_entry

        return [(tool_entry(tool), "ouro-" + tool) for tool in TOOLS]
    return [family_tool(family)]


def family_files(family: str) -> dict[str, bool]:
    return {filename: executable for entry, name in family_entries(family)
            for filename, executable in payload_files(entry, name).items()}


def smith_members() -> dict[str, list[str]]:
    groups = {}
    for entry, name in family_entries("smith"):
        groups[name.removeprefix("ouro-")] = [path.removesuffix(".build.json") for path in payload_files(entry, name)
                                              if path.endswith(".build.json")]
    return groups


def smith_fingerprints(verified: Path, origin: dict, attempt: int, evidence: dict) -> dict:
    members = {}
    for name in sorted({member for names in smith_members().values() for member in names}):
        receipt = json_object((verified / (name + ".build.json")).read_text(encoding="utf-8"))
        members[name] = {"build_key": receipt["key"], "binary_sha256": receipt["binary_sha256"]}
    for tool, row in evidence["tools"].items():
        if members["ouro-" + tool] != {"build_key": row["build_key"], "binary_sha256": row["sha256"]}:
            raise ValueError("published Anvil tool changed after the native build: " + tool)
    workflow, compiler = origin["workflow"], origin["compiler"]
    pull = re.fullmatch(r"refs/pull/([1-9][0-9]*)/(?:head|merge)", os.environ.get("GITHUB_REF", ""))
    return {"kind": SMITH_FINGERPRINTS, "repository_id": workflow["GITHUB_REPOSITORY_ID"],
            "run_id": workflow["GITHUB_RUN_ID"], "attempt": attempt, "tested_sha": workflow["GITHUB_SHA"],
            "pull_request": pull[1] if pull else None, "compiler_key": compiler["key"],
            "compiler_sha256": compiler["binary_sha256"], "compiler_receipt_sha256": compiler["receipt_sha256"],
            "host_sha256": hash_json(compiler["host"]), "members": members}


def read_smith_fingerprints(path: Path, members: set[str]) -> dict:
    try:
        record = json_object(path.read_text(encoding="utf-8"))
        if record.get("kind") != SMITH_FINGERPRINTS or not re.fullmatch("[0-9a-f]{40}", record["tested_sha"]):
            raise ValueError("invalid Anvil fingerprint kind or tested SHA")
        for key in ("repository_id", "run_id", "attempt"):
            positive_id(record[key])
        if record.get("pull_request") is not None:
            positive_id(record["pull_request"])
        rows = record["members"]
        if not isinstance(rows, dict) or rows.keys() - members:
            raise ValueError("unknown Anvil fingerprint members")
        for name, row in rows.items():
            if not isinstance(row, dict) or row.keys() - {"build_key", "binary_sha256"}:
                raise ValueError("invalid Anvil fingerprint member: " + name)
            for value in row.values():
                if not isinstance(value, str) or not re.fullmatch("[0-9a-f]{64}", value):
                    raise ValueError("invalid Anvil fingerprint digest: " + name)
        for key in SMITH_PRODUCER_HASHES:
            if key in record and not re.fullmatch("[0-9a-f]{64}", record[key]):
                raise ValueError("invalid Anvil producer fingerprint: " + key)
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"{path}: {exc}") from exc
    return record


def compare_smith_fingerprints(baseline: Path, current: Path) -> dict:
    groups = smith_members()
    members = {member for names in groups.values() for member in names}
    left, right = (read_smith_fingerprints(path, members) for path in (baseline, current))
    if positive_id(left["repository_id"]) != positive_id(right["repository_id"]):
        raise ValueError("Anvil fingerprints must come from the same repository")
    if positive_id(left["run_id"]) == positive_id(right["run_id"]):
        raise ValueError("Anvil fingerprints must come from distinct runs (attempts share a run ID)")

    def relation(first, second) -> str:
        if first is None or second is None:
            return "unknown"
        return "matched" if first == second else "different"

    def compare_members(field: str) -> dict:
        states = {name: relation(left["members"].get(name, {}).get(field), right["members"].get(name, {}).get(field))
                  for name in members}
        buckets: dict[str, list[str]] = {"matched": [], "different": [], "unknown": []}
        for tool, names in groups.items():
            group_states = {states[name] for name in names}
            # One known difference rules out a match even if another companion is missing.
            if "different" in group_states:
                status = "different"
            else:
                status = "unknown" if "unknown" in group_states else "matched"
            buckets[status].append(tool)
        if buckets["unknown"]:
            coverage = "incomplete"
        elif not buckets["different"]:
            coverage = "full"
        else:
            coverage = "partial" if buckets["matched"] else "none"
        return {"overlap": coverage, **buckets,
                "missing_members": sorted(name for name, status in states.items() if status == "unknown")}

    return {"kind": "ouro.ci-smith-key-comparison.v1", "repository_id": left["repository_id"],
            "runs": [{key: record.get(key) for key in ("run_id", "attempt", "tested_sha", "pull_request")}
                     for record in (left, right)],
            "producer": {key: relation(left.get(key), right.get(key)) for key in SMITH_PRODUCER_HASHES},
            "build_keys": compare_members("build_key"), "binary_hashes": compare_members("binary_sha256")}


def build_path(path: Path) -> Path:
    path = ROOT / path
    if not path.is_relative_to(ROOT / "_build") or path.resolve() != path:
        raise ValueError(f"prepared tool path must be a regular checkout build path: {path}")
    return path


def workflow_origin(*, family: str | None = None, tested_sha: str | None = None) -> tuple[dict, int]:
    env = os.environ
    origin = {key: env[key] for key in ("GITHUB_RUN_ID", "GITHUB_REPOSITORY_ID", "GITHUB_SHA",
                                        "GITHUB_WORKFLOW_SHA", "GITHUB_WORKFLOW_REF")}
    if (env.get("GITHUB_ACTIONS") != "true" or not origin["GITHUB_WORKFLOW_REF"]
            or not re.fullmatch("[0-9a-f]{40}", origin["GITHUB_WORKFLOW_SHA"])):
        raise ValueError("prepared tools require the current workflow run, revision and attempt")
    for key in ("GITHUB_RUN_ID", "GITHUB_REPOSITORY_ID"):
        positive_id(origin[key])
    commit = checked_commit(ROOT, origin["GITHUB_SHA"])
    if family == PRODUCTION_LINT:
        if tested_sha is not None and tested_sha != commit:
            raise ValueError("--tested-sha must match the resolved GitHub event commit")
        origin["tested_sha"] = commit
    elif commit != origin["GITHUB_SHA"]:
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
    files = family_files(origin["family"])
    # Hash and unpack the same bytes even if the download path is replaced.
    with tempfile.TemporaryFile(dir=stage) as sealed:
        with packet.open("rb") as stream:
            if os.fstat(stream.fileno()).st_size > MAX_ARCHIVE_BYTES:
                raise ValueError("prepared tool archive exceeds the size limit")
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
            if sum(member.file_size for member in members) > MAX_ARCHIVE_BYTES:
                raise ValueError("prepared tool contents exceed the size limit")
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
    for entry, name in family_entries(origin["family"]):
        verify_published_tool(tool_request(entry, stage / name, compiler), parse_bytes=parse_bytes)
    return files, archive_bytes


def export_tool(family: str, packet: Path, compiler: Path, origin: dict, attempt: int, *,
                parse_bytes: ImportBytesParser) -> tuple[str, int]:
    from native_tool_build import build_tool

    with tempfile.TemporaryDirectory(dir=packet.parent) as temporary, ExitStack() as locks:
        stage = Path(temporary)
        producer_host = host_identity()
        if family == "smith":
            from ouro_build import cache_access
            from ourosmith.host import prepare_tools

            tools, evidence = prepare_tools(packet.parent / "smith-build", compiler)
            source = tools["ouro-test"].parent
            locks.enter_context(cache_access(source))
        else:
            reports = {name: build_tool(tool_request(entry, stage / name, compiler), parse_bytes=parse_bytes)
                       for entry, name in family_entries(family)}
            source = stage
        candidate = stage / packet.name
        digest = write_packet(candidate, source, family_files(family), origin, attempt, producer_host=producer_host)
        verified = stage / "verified"
        verified.mkdir()
        _files, archive_bytes = read_packet(candidate, digest, verified, origin, attempt, compiler, parse_bytes=parse_bytes,
                                            producer_host=producer_host)
        if family == "smith":
            fingerprints = smith_fingerprints(verified, origin, attempt, evidence)
        elif any(hash_json(read_json_object_or_none(verified / (name + ".build.json"))) != hash_json(report)
                 for name, report in reports.items()):
            raise ValueError("published receipt changed after the native build")
        if compiler_origin()[1] != origin["compiler"] or host_identity() != producer_host:
            raise ValueError("compiler or host changed during prepared tool publication")
        if family == PRODUCTION_LINT:
            workflow = origin["workflow"]
            if workflow_origin(family=family, tested_sha=workflow["tested_sha"]) != (workflow, attempt):
                raise ValueError("workflow origin changed during prepared tool publication")
        with ExitStack() as rollback:
            if family == "smith":
                path = build_path(packet.parent / "smith-build/tool-fingerprints.json")
                write_json_atomic(path, fingerprints)
                rollback.callback(path.unlink, missing_ok=True)
            candidate.replace(packet)
            rollback.pop_all()
    return digest, archive_bytes


def consume_smith(compiler: Path, digest: str) -> tuple[dict[str, Path], dict]:
    from ourosmith.host import TOOLS, binary, toolchain_evidence

    workflow, attempt = workflow_origin()
    installed, identity = compiler_origin()
    if sha256_file(compiler) != identity["binary_sha256"]:
        raise ValueError("Anvil compiler differs from the prepared tool producer")
    packet = build_path(Path("_build/ci/prepared/smith.zip"))
    origin = {"workflow": workflow, "compiler": identity, "family": "smith"}
    with tempfile.TemporaryDirectory(dir=packet.parent) as temporary:
        stage = Path(temporary) / "verified"
        stage.mkdir()
        try:
            files, _ = read_packet(packet, digest, stage, origin, attempt, installed, parse_bytes=cached_import_parser())
        except (zipfile.BadZipFile, EOFError) as exc:
            raise ValueError(f"{packet}: invalid prepared Anvil archive") from exc
        for name, executable in files.items():
            (stage / name).chmod(0o555 if executable else 0o444)
        directory = build_path(packet.parent / digest)
        try:
            stage.rename(directory)
        except OSError:
            if not directory.is_dir():
                raise
            if ({member.name for member in directory.iterdir()} != files.keys()
                    or any(sha256_file(build_path(directory / name)) != sha256_file(stage / name) for name in files)):
                raise ValueError("installed Anvil tools differ from the verified archive") from None
    tools = {"ouro1": compiler, **{"ouro-" + tool: binary("ouro-" + tool, directory=directory) for tool in TOOLS}}
    return tools, toolchain_evidence(compiler, tools)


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
    if family not in ("test", PRODUCTION_LINT):
        return [compiler.parent]
    keys = ("LINT_SUITE_OUT",) if family == PRODUCTION_LINT else ("TEST_SUITE_OUT", "SAMPLES_SUITE_OUT", "RUNTIME_IO_OUT")
    paths = []
    for name in selected:
        env = dict(known[name].env)
        path, = [env[key] for key in keys if key in env]
        paths.append(build_path(Path(path)))
    return sorted(set(paths))


def install_tool(origin: dict, digest: str, stage: Path, outputs: Sequence[Path], compiler: Path, *,
                 parse_bytes: ImportBytesParser) -> None:
    from ci_gate import copy_prepared_tool
    from native_tool_build import OUTPUT_LOCK_SUFFIX, verify_published_tool
    from ouro_build import cache_access

    family = origin["family"]
    if family == PRODUCTION_LINT:
        lint, pkg = family_entries(family)
        installs = [(compiler.parent, lint), *((output, pkg) for output in outputs)]
    else:
        tool = family_tool(family)
        installs = [(output, tool) for output in outputs]
    rows = [(output, entry, name, payload_files(entry, name)) for output, (entry, name) in installs]
    # Restore every previous output if a later sidecar or gate installation fails.
    with ExitStack() as locks, ExitStack() as rollback:
        targets = sorted(build_path(directory / filename) for directory, _entry, _name, files in rows
                         for filename, executable in files.items() if executable)
        for target in targets:
            alternate = target.with_suffix("") if target.suffix == ".exe" else target.with_name(target.name + ".exe")
            if alternate.exists() or alternate.is_symlink():
                raise ValueError(f"alternate prepared tool executable exists: {alternate}")
            build_path(target.with_name(f".{target.name}{OUTPUT_LOCK_SUFFIX}"))
            locks.enter_context(cache_access(target, exclusive=True, lock_suffix=OUTPUT_LOCK_SUFFIX,
                                             resolve_target=False))
        for index, (output, entry, name, files) in enumerate(rows):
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
        if family == PRODUCTION_LINT:
            workflow = origin["workflow"]
            if workflow_origin(family=family, tested_sha=workflow["tested_sha"])[0] != workflow:
                raise ValueError("workflow origin changed during prepared tool installation")
            if compiler_origin() != (compiler, origin["compiler"]):
                raise ValueError("compiler or host changed during prepared tool installation")
            env = Path(os.environ["GITHUB_ENV"])
            try:
                previous = env.read_bytes()
            except FileNotFoundError:
                previous = b""
            if previous and not previous.endswith(b"\n"):
                previous += b"\n"
            flags = f"{PREPARED_ENV[family]}={digest}\nOURO_CI_PREPARED_LINT=1\n".encode("ascii")
            env.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=env.parent) as temp_env:
                pending = Path(temp_env) / env.name
                pending.write_bytes(previous + flags)
                pending.replace(env)
        rollback.pop_all()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    export = commands.add_parser("export")
    consume = commands.add_parser("import")
    compare = commands.add_parser("compare-smith", help="compare Anvil tool fingerprints from two CI runs")
    compare.add_argument("baseline", type=Path)
    compare.add_argument("current", type=Path)
    for sub in (export, consume):
        families = (*CACHE_FAMILIES, PRODUCTION_LINT, "smith") if sub is export else (*CACHE_FAMILIES, PRODUCTION_LINT)
        sub.add_argument("--family", choices=families, required=True)
        sub.add_argument("--archive", required=True, type=Path)
        sub.add_argument("--tested-sha")
    export.add_argument("--github-output", required=True, type=Path)
    consume.add_argument("--sha256", required=True)
    consume.add_argument("--gates-json", required=True)
    consume.add_argument("--shared", action="store_true")
    args = parser.parse_args(argv)
    started = time.perf_counter()
    try:
        if args.action == "compare-smith":
            print(json.dumps(compare_smith_fingerprints(args.baseline, args.current), indent=2, sort_keys=True))
            return 0
        if args.tested_sha is not None and args.family != PRODUCTION_LINT:
            raise ValueError("--tested-sha is only supported by production-lint")
        if args.action == "import" and args.shared and args.family not in CACHE_TOOLS:
            raise ValueError("--shared requires a lint or analyzer-drive archive")
        packet = build_path(args.archive)
        if packet.name != args.family + ".zip":
            raise ValueError("prepared archive filename must match its selected family")
        if args.action == "export" and args.family == "smith":
            build_path(packet.parent / "smith-build/tool-fingerprints.json").unlink(missing_ok=True)
        configure_native_stack()
        workflow, attempt = workflow_origin(family=args.family, tested_sha=args.tested_sha)
        compiler, identity = compiler_origin()
        origin = {"workflow": workflow, "compiler": identity, "family": args.family}
        parse_bytes = cached_import_parser()
        if args.action == "export":
            packet.parent.mkdir(parents=True, exist_ok=True)
            digest, archive_bytes = export_tool(args.family, packet, compiler, origin, attempt, parse_bytes=parse_bytes)
            with args.github_output.open("a", encoding="utf-8") as output:
                output.write(f"sha256={digest}\nartifact=prepared-{args.family}-{workflow['GITHUB_RUN_ID']}-{attempt}\n")
        else:
            gate_names = json.loads(args.gates_json)
            outputs = destinations(args.family, gate_names, compiler)
            digest = args.sha256
            with tempfile.TemporaryDirectory(dir=packet.parent) as temporary:
                stage = Path(temporary)
                _files, archive_bytes = read_packet(packet, digest, stage, origin, attempt, compiler, parse_bytes=parse_bytes)
                install_tool(origin, digest, stage, outputs, compiler, parse_bytes=parse_bytes)
            if args.family != PRODUCTION_LINT:
                with Path(os.environ["GITHUB_ENV"]).open("a", encoding="utf-8") as env:
                    if args.family in TOOL_DIR_ENV and (args.family in CACHE_TOOLS or "memory-budget" in gate_names):
                        flag = TOOL_DIR_ENV[args.family]
                        env.write(f"{flag}={compiler.parent.as_posix()}\n")
                    if args.family not in CACHE_TOOLS or args.shared:
                        env.write(f"{PREPARED_ENV[args.family]}={digest}\n")
                    if args.family == "test":
                        env.write("OURO_CI_PREPARED_TEST=1\n")
        print(f"CI_PREPARED_TOOLS action={args.action} family={args.family} bytes={archive_bytes} "
              f"elapsed_s={time.perf_counter() - started:.3f} compiler_key={identity['key']} sha256={digest}")
    except (OSError, EOFError, KeyError, TypeError, RuntimeError, ValueError, subprocess.SubprocessError,
            zipfile.BadZipFile) as exc:
        phase = args.action if args.action == "compare-smith" else f"{args.action} {args.family}"
        print(f"CI_PREPARED_TOOLS: FAIL {phase}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
