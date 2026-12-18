#!/usr/bin/env python3
"""Verify release packages on their hosts and admit the complete candidate."""
from __future__ import annotations

import argparse
import hashlib
import os
import platform
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path

import bootstrap_compiler
import ouro_build
import refresh_lower_bridge
import release_package as package
from repo_support import configure_native_stack, hash_json, read_json_object, require, sha256_bytes, sha256_file, write_json_atomic

PLATFORM_REPORT = "platform-admission.json"
PLATFORM_KIND = "ouro.release-platform.v1"
SMOKE_EXIT_CODES = {"compiler_accept": 0, "compiler_reject": 1, "cli_accept": 0, "cli_reject": 1,
                    "cli_emit": 0, "runtime_link": 0, "runtime_run": 0}


@dataclass(frozen=True)
class PackageMember:
    sha256: str
    size: int
    mode: int


def full_evidence(source_sha: str, result: str, tested_sha: str, manifest_sha256: str, complete: str) -> dict:
    require(bool(re.fullmatch(r"[a-f0-9]{40}", source_sha)), "invalid release candidate commit")
    require(result == "success" and complete == "true", f"Full is incomplete: result={result!r} complete={complete!r}")
    require(tested_sha == source_sha, "Full tested a different release candidate")
    require(bool(re.fullmatch(r"[a-f0-9]{64}", manifest_sha256)), "Full manifest digest is missing or invalid")
    return {"profile": "full", "tested_sha": tested_sha, "manifest_sha256": manifest_sha256}


def candidate_evidence(source_sha: str, result: str, tested_sha: str, manifest_sha256: str, complete: str) -> dict:
    event = os.environ.get("GITHUB_EVENT_NAME")
    if event != "schedule" and not (event == "workflow_dispatch" and os.environ.get("RELEASE_SNAPSHOT") == "true"):
        return full_evidence(source_sha, result, tested_sha, manifest_sha256, complete)

    from ci_full_health import api, latest_run, run_jobs
    from ci_timing_report import CI_WORKFLOW

    repository = os.environ.get("GITHUB_REPOSITORY", "")
    require(repository == "eluvane/ouro" and os.environ.get("GITHUB_REF") == "refs/heads/main"
            and re.fullmatch(r"[a-f0-9]{40}", source_sha) and os.environ.get("GITHUB_SHA") == source_sha,
            "snapshot requires the triggering main commit in eluvane/ouro")
    require(result == "skipped" and not any((tested_sha, manifest_sha256, complete)),
            "unexpected Full result for snapshot")
    run = latest_run(api, repository, "main", CI_WORKFLOW, "push", sha=source_sha)
    require(run is not None and run.get("status") == "completed" and run.get("conclusion") == "success",
            f"missing successful main push CI for {source_sha}")
    kernels = [job for job in run_jobs(api, repository, run) if job["name"] == "Kernel"]
    require(len(kernels) == 1 and kernels[0]["status"] == "completed" and kernels[0]["conclusion"] == "success",
            "missing successful Kernel job for snapshot CI")
    proof = [step for step in kernels[0]["steps"] or [] if step["name"] == "Require every selected validation job"]
    require(len(proof) == 1 and proof[0]["status"] == "completed" and proof[0]["conclusion"] == "success",
            "Kernel did not verify every selected CI job")
    return {"profile": "ci", "tested_sha": source_sha, "workflow": CI_WORKFLOW, "run_id": run["id"],
            "run_attempt": run["run_attempt"], "kernel_job_id": kernels[0]["id"]}


def package_manifest(directory: Path, source_sha: str) -> tuple[str, dict]:
    version = package.manifest_version_in(directory)
    name = f"ouro-{version}-release-manifest.json"
    manifest = read_json_object(directory / name)
    require(manifest.get("kind") == package.REPORT_KIND and manifest.get("package") == package.PACKAGE_NAME,
            f"{name}: invalid package kind")
    require(re.fullmatch(r"[a-f0-9]{40}", source_sha) and manifest.get("git_commit") == source_sha
            and manifest.get("dirty") is False, f"{name}: expected a clean checkout of {source_sha}")
    require(manifest.get("published_artifacts") == package.required_published_names(version),
            f"{name}: incomplete release inventory")
    return version, manifest


def host_platform() -> str:
    machine = platform.machine().lower()
    os_name = {"Darwin": "darwin", "Linux": "linux", "Windows": "windows"}.get(platform.system())
    require(os_name is not None, f"unsupported release host: {platform.system()}")
    if machine in {"arm64", "aarch64"}:
        return package.validate_platform(f"{os_name}_aarch64")
    require(machine in {"x86_64", "amd64"}, f"unsupported release architecture: {machine}")
    return os_name


def archive_members(manifest: dict, host: str, compiler_digest: str) -> dict[str, PackageMember]:
    files = package.list_files()
    require(manifest.get("files") == [package.archive_rel(path) for path in files]
            and manifest.get("file_count") == len(files), "package source inventory differs from the checkout")
    members = {}
    for path in files:
        name = package.archive_rel(path)
        info = package.tar_info(path.stat(), name)
        members[name] = PackageMember(sha256_file(path), info.size, info.mode)
    members[package.compiler_arcname(host)] = PackageMember(compiler_digest, manifest["toolchain"]["compiler_bytes"], 0o755)
    wrappers = {"bin/ouro": package.posix_wrapper_text().encode("utf-8")}
    if host == "windows":
        wrappers["bin/ouro.cmd"] = package.windows_wrapper_text().encode("ascii")
    for name, body in wrappers.items():
        members[name] = PackageMember(sha256_bytes(body), len(body), 0o755)
    return members


def verify_members(archive: str, entries, prefix: str, expected: dict[str, PackageMember], destination: Path | None) -> None:
    remaining = expected.copy()
    for member, mode, size, regular, stream in entries:
        name = member.removeprefix(prefix + "/")
        require(name != member and name in remaining and regular, f"{archive}: unexpected or duplicate member {member}")
        expected_member = remaining.pop(name)
        require((stat.S_IMODE(mode), size) == (expected_member.mode, expected_member.size),
                f"{archive}: {member} has the wrong mode or size")
        with stream() as data:
            if destination is None:
                digest = hashlib.file_digest(data, "sha256").hexdigest()
            else:
                path = destination / name
                path.parent.mkdir(parents=True, exist_ok=True)
                content = hashlib.sha256()
                with path.open("xb") as target:
                    while block := data.read(1024 * 1024):
                        target.write(block)
                        content.update(block)
                path.chmod(expected_member.mode)
                digest = content.hexdigest()
        require(digest == expected_member.sha256, f"{archive}: {member} differs from its release input")
    require(not remaining, f"{archive}: missing members: {', '.join(sorted(remaining)[:5])}")


def check_archives(directory: Path, version: str, host: str, members: dict[str, PackageMember], destination: Path) -> None:
    import zstandard

    prefix = package.toolchain_prefix(version, host)
    tar_name, zip_name = package.toolchain_archive_names(version, host)
    # Both archives must match the same file bytes and modes before the relocated package runs.
    try:
        with (directory / tar_name).open("rb") as source, zstandard.ZstdDecompressor().stream_reader(source) as raw:
            with tarfile.open(fileobj=raw, mode="r|") as archive:
                entries = ((item.name, item.mode, item.size, item.type in {tarfile.REGTYPE, tarfile.AREGTYPE},
                            lambda item=item: archive.extractfile(item)) for item in archive)
                verify_members(tar_name, entries, prefix, members, None)
    except (zstandard.ZstdError, tarfile.TarError, EOFError) as exc:
        raise ValueError(f"{tar_name}: invalid compressed archive: {exc}") from exc
    with zipfile.ZipFile(directory / zip_name) as archive:
        entries = ((item.filename, item.external_attr >> 16, item.file_size,
                    not item.is_dir() and stat.S_IFMT(item.external_attr >> 16) in {0, stat.S_IFREG},
                    lambda item=item: archive.open(item)) for item in archive.infolist())
        verify_members(zip_name, entries, prefix, members, destination)


def package_smoke(root: Path, host: str) -> dict[str, int]:
    configure_native_stack()
    _, _, bridge, manifest = refresh_lower_bridge.candidate(root)
    require(bridge == (root / refresh_lower_bridge.ARCHIVE).read_bytes()
            and manifest == (root / refresh_lower_bridge.MANIFEST).read_bytes(),
            f"{host}: packaged historical source does not reproduce the lower bridge")
    binary = root / package.compiler_arcname(host)
    source = "samples/examples/nat.ouro"
    env = {key: value for key, value in os.environ.items() if not key.startswith("OURO_")}
    env["OURO_EMIT_IO_SHIMS"] = "1"

    def run(command, *, timeout=120):
        return subprocess.run(command, cwd=root, env=env, capture_output=True, text=True, timeout=timeout, check=False)

    positive = run([binary, "check", source, "16000"])
    require((positive.returncode, positive.stdout, positive.stderr) == (0, "CHECK_OK\n", ""),
            f"{host}: packaged compiler failed the positive check: {positive.stderr}")
    invalid = root / "release-invalid.ouro"
    invalid.write_bytes((root / source).read_bytes() + b"\ndef wrong_result : Nat := Type;\n")
    negative = run([binary, "check", invalid.name, "16000", "--unit", invalid.name])
    require(negative.returncode == 1 and not negative.stdout and "CErr code=41 " in negative.stderr
            and "type mismatch in wrong_result" in negative.stderr,
            f"{host}: packaged compiler lost the expected type error: {negative.stderr}")

    wrapper = ["cmd.exe", "/d", "/c", "bin\\ouro.cmd"] if host == "windows" else [root / "bin/ouro"]
    cli_positive = run([*wrapper, "check", source, "16000"], timeout=900)
    require((cli_positive.returncode, cli_positive.stdout, cli_positive.stderr) == (0, "CHECK_OK\n", ""),
            f"{host}: packaged CLI failed the cold check: {cli_positive.stderr}")
    importer = root / "release-import.ouro"
    importer.write_bytes(b'import "release-invalid.ouro";\ndef imported_result : Nat := four;\n')
    cli_negative = run([*wrapper, "check", importer.name, "16000"])
    require(cli_negative.returncode == 1 and not cli_negative.stdout and "CErr code=41 " in cli_negative.stderr
            and "type mismatch in wrong_result" in cli_negative.stderr,
            f"{host}: packaged CLI lost the expected type error: {cli_negative.stderr}")
    local_compilers = [root / "_build/c" / name for name in ("ouro1", "ouro1.exe", "ouro1.bootstrap.json")]
    require(not any(path.exists() for path in local_compilers), f"{host}: packaged CLI rebuilt the installed compiler")
    collect_log = root / "_build/c/ouro-collect.build.log"
    require(not collect_log.exists() or b"BOOTSTRAP_BUILD_REQUIRED" not in collect_log.read_bytes(),
            f"{host}: collector requested a compiler bootstrap")
    emitted = run([*wrapper, source, "16000"])
    require(emitted.returncode == 0 and bool(emitted.stdout), f"{host}: packaged CLI failed to emit C: {emitted.stderr}")
    (root / "release-smoke.c").write_text(emitted.stdout, encoding="utf-8")
    program = root / ("release-smoke.exe" if host == "windows" else "release-smoke")
    linked = run([env.get("CC", "cc"), "-std=c99", "-O1", "-Werror=implicit-function-declaration", "-Iruntime",
                  "release-smoke.c", "runtime/ouro_rt.c", "runtime/ouro_io.c", "runtime/ouro_eval_main.c",
                  "-o", program])
    require(linked.returncode == 0, f"{host}: packaged runtime failed to link: {linked.stderr}")
    result = run([program])
    require((result.returncode, result.stdout, result.stderr) == (0, "S (S (S (S Z))) : Nat\n", ""),
            f"{host}: packaged runtime returned {result.returncode}: {result.stdout!r} {result.stderr!r}")
    return {"compiler_accept": positive.returncode, "compiler_reject": negative.returncode,
            "cli_accept": cli_positive.returncode, "cli_reject": cli_negative.returncode, "cli_emit": emitted.returncode,
            "runtime_link": linked.returncode, "runtime_run": result.returncode}


def verify_platform(directory: Path, host: str, compiler: Path, source_sha: str) -> None:
    require(host_platform() == host, f"toolchain {host} does not match the release runner")
    require(package.git_commit() == source_sha and not package.git_dirty(), "release checkout changed during packaging")
    version, manifest = package_manifest(directory, source_sha)
    binary = package.resolve_compiler(compiler, host)
    cfg = ouro_build.load_config(argparse.Namespace())
    selected = bootstrap_compiler.current_inputs(package.ROOT, cfg, ouro_build, compact_sources=True)
    receipt = binary.with_name("ouro1.bootstrap.json")
    require(bootstrap_compiler.installed_current(binary, receipt, selected, source_root=package.ROOT),
            f"{host}: invalid compact-source bootstrap evidence")
    compiler_digest = sha256_file(binary)
    require(manifest.get("toolchain") == {"platform": host, "compiler": package.compiler_arcname(host),
            "compiler_sha256": compiler_digest, "compiler_bytes": binary.stat().st_size},
            f"{host}: compiler identity differs from package metadata")
    checksums = (directory / "SHA256SUMS").read_text(encoding="utf-8").splitlines()
    members = archive_members(manifest, host, compiler_digest)
    with tempfile.TemporaryDirectory(prefix="ouro-release-") as work:
        prefix = Path(work)
        check_archives(directory, version, host, members, prefix)
        probes = package_smoke(prefix, host)
    archives = {name: sha256_file(directory / name) for name in package.toolchain_archive_names(version, host)}
    for name, digest in archives.items():
        require([line for line in checksums if line.endswith("  " + name)] == [f"{digest}  {name}"],
                f"{host}: {name} differs from the packer's checksums")
    write_json_atomic(directory / PLATFORM_REPORT, {
        "kind": PLATFORM_KIND, "platform": host, "source_sha": source_sha, "bootstrap_key": hash_json(selected),
        "compiler_sha256": compiler_digest, "archives": archives, "probe_exit_codes": probes,
    })


def assemble(packages: Path, metadata: Path, output: Path, validation: dict) -> None:
    source_sha = validation["tested_sha"]
    version, manifest = package_manifest(metadata, source_sha)
    require(not output.exists(), f"release output already exists: {output}")
    inventory = {f"toolchain-{host}" for host in package.TOOLCHAIN_PLATFORMS}
    require({path.name for path in packages.iterdir()} == inventory, "release platform inventory differs")
    platforms = {}
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="release-assembly-", dir=output.parent) as work:
        staging = Path(work) / "bundle"
        staging.mkdir()
        for host in package.TOOLCHAIN_PLATFORMS:
            directory = packages / f"toolchain-{host}"
            names = package.toolchain_archive_names(version, host)
            require(directory.is_dir() and not package.is_symlink_or_reparse(directory.lstat()),
                    f"{host}: invalid package directory")
            files = list(directory.iterdir())
            require({p.name for p in files} == {*names, PLATFORM_REPORT} and all(
                stat.S_ISREG(p.lstat().st_mode) and not package.is_symlink_or_reparse(p.lstat()) for p in files),
                f"{host}: package inventory differs")
            report = read_json_object(directory / PLATFORM_REPORT)
            require(report.get("kind") == PLATFORM_KIND and report.get("platform") == host
                    and report.get("source_sha") == source_sha, f"{host}: stale or invalid platform admission")
            probes = report.get("probe_exit_codes")
            require(probes == SMOKE_EXIT_CODES and all(type(code) is int for code in probes.values()),
                    f"{host}: incomplete package smoke results")
            for field in ("bootstrap_key", "compiler_sha256"):
                require(isinstance(report.get(field), str) and bool(re.fullmatch(r"[a-f0-9]{64}", report[field])),
                        f"{host}: invalid {field}")
            for name in names:
                shutil.copyfile(directory / name, staging / name)
            digests = {name: sha256_file(staging / name) for name in names}
            require(report.get("archives") == digests, f"{host}: archive hashes differ from the tested packages")
            platforms[host] = report
        manifest["validation"] = validation
        manifest["toolchains"] = platforms
        write_json_atomic(staging / f"ouro-{version}-release-manifest.json", manifest)
        staging.rename(output)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--self-test", action="store_true")
    mode.add_argument("--verify-platform", choices=package.TOOLCHAIN_PLATFORMS)
    mode.add_argument("--assemble", action="store_true")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--compiler", type=Path)
    parser.add_argument("--packages", type=Path)
    parser.add_argument("--metadata", type=Path)
    parser.add_argument("--source-sha", default="")
    parser.add_argument("--full-result", default="")
    parser.add_argument("--tested-sha", default="")
    parser.add_argument("--manifest-sha256", default="")
    parser.add_argument("--complete", default="")
    args = parser.parse_args(argv)
    if args.self_test:
        import unittest
        import release_admission_test

        suite = unittest.defaultTestLoader.loadTestsFromModule(release_admission_test)
        return int(not unittest.TextTestRunner().run(suite).wasSuccessful())
    if not args.out or (args.verify_platform and not args.compiler) or (args.assemble and not (args.packages and args.metadata)):
        parser.error("--out and the input paths for the selected mode are required")
    try:
        if args.verify_platform:
            verify_platform(args.out, args.verify_platform, args.compiler, args.source_sha)
        else:
            validation = candidate_evidence(args.source_sha, args.full_result, args.tested_sha, args.manifest_sha256, args.complete)
            assemble(args.packages, args.metadata, args.out, validation)
    except (OSError, ValueError, RuntimeError, ImportError, tarfile.TarError, zipfile.BadZipFile, subprocess.TimeoutExpired) as exc:
        print(f"RELEASE_ADMISSION: FAIL {exc}", file=sys.stderr)
        return 1
    print(f"RELEASE_ADMISSION: PASS {args.verify_platform or 'assemble'} {args.source_sha}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
