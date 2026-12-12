"""Reuse a verified native tool packet from an earlier push to the same pull request."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import zipfile

import ci_prepared_tools as prepared
from ci_pr_compiler_cache import COMMIT, DIGEST, context, restore_packet
from repo_support import hash_json, sha256_file
from selfhost_module_cache import cached_import_parser


SUITE_PRODUCERS = {"analyzer-drive": ("PR (analyzer)", "Prepared collector (analyzer)", "Prepare analyzer-drive"),
                  "lint": ("PR (lint-fixtures)", "Prepare lint")}


def input_key(family, compiler, identity, parse_bytes):
    import native_tool_build
    import ouro_build

    entry, _ = prepared.family_tool(family)
    _, inputs = native_tool_build.tool_inputs(entry, compiler, 60000, ouro_build.load_config(argparse.Namespace()),
                                             parse_bytes=parse_bytes)
    return hash_json({"format": prepared.KIND, "native": hash_json(inputs), "compiler": identity["key"],
                      "runtime_host": identity["host"]})


def cache_directory(family: str) -> Path:
    root = Path(os.environ["RUNNER_TEMP"])
    directory = root / ("ouro-pr-tool-" + family)
    workspace = Path(os.environ["GITHUB_WORKSPACE"]).resolve(strict=True)
    if (family not in prepared.CACHE_FAMILIES or not root.is_absolute() or directory.resolve() != directory
            or directory.is_relative_to(workspace) or workspace.is_relative_to(directory)):
        raise ValueError("prepared tool cache must be in the runner temporary directory outside the checkout")
    return directory


def location(family: str, key: str) -> str:
    ctx = context()
    if not DIGEST.fullmatch(key) or family not in prepared.CACHE_FAMILIES:
        raise ValueError("invalid native tool cache family or input key")
    return f"ouro-pr-tool-v1-{ctx.repository_id}-{ctx.pr}-{family}-{key}"


def packet_path(family: str) -> Path:
    return prepared.build_path(Path("_build/ci/prepared") / (family + ".zip"))


def restore(family: str, key: str) -> tuple[str, str] | None:
    directory = cache_directory(family)
    directory.mkdir(exist_ok=True)
    producer = SUITE_PRODUCERS.get(family, "Prepare " + family)
    artifact = "" if family in SUITE_PRODUCERS else f"prepared-{family}-{{run_id}}-{{attempt}}"
    return restore_packet(location(family, key), producer, f"Prepared tool cache {key} ", family + ".zip",
                          directory / "seed.zip", artifact_name=artifact)


def republish(family: str, origin_id: str, digest: str, key: str) -> tuple[str, str]:
    ctx = context()
    match = re.fullmatch(r"([1-9][0-9]*)-([1-9][0-9]*)", origin_id)
    if (not match or (int(match[1]) == ctx.run_id and int(match[2]) >= ctx.attempt)
            or not DIGEST.fullmatch(digest)):
        raise ValueError("invalid previous prepared tool run or digest")
    workflow, attempt = prepared.workflow_origin()
    compiler, identity = prepared.compiler_origin()
    parser = cached_import_parser()
    if input_key(family, compiler, identity, parser) != key:
        raise ValueError("prepared tool inputs changed before restore")
    source = cache_directory(family) / "seed.zip"
    if source.resolve() != source or not source.is_file():
        raise ValueError("restored prepared tool is not a regular cache file")
    packet = packet_path(family)
    packet.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=packet.parent) as tmp:
        stage = Path(tmp)
        previous = stage / "previous.zip"
        with source.open("rb") as src, previous.open("xb") as dst:
            if prepared.copy_hash(src, dst) != digest:
                raise ValueError("previous prepared tool differs from the verified producer digest")
        with zipfile.ZipFile(previous) as archive:
            if archive.getinfo(prepared.METADATA).file_size > 64 * 1024:
                raise ValueError("previous prepared tool metadata is too large")
            metadata = prepared.json_object(archive.read(prepared.METADATA).decode("utf-8"))
        prior = metadata["origin"]
        old_workflow = prior["workflow"]
        prior_workflow = {**workflow, "GITHUB_RUN_ID": match[1]}
        for field in ("GITHUB_SHA", "GITHUB_WORKFLOW_SHA"):
            if not COMMIT.fullmatch(old_workflow[field]):
                raise ValueError("invalid previous prepared tool revision")
            prior_workflow[field] = old_workflow[field]
        # A new run can install the same compiler binary with a new bootstrap receipt.
        receipt = prior["compiler"]["receipt_sha256"]
        if not DIGEST.fullmatch(receipt) or metadata["attempt"] != int(match[2]):
            raise ValueError("previous prepared tool receipt or attempt differs")
        previous_origin = {"workflow": prior_workflow, "compiler": {**identity, "receipt_sha256": receipt},
                           "family": family}
        current_origin = {"workflow": workflow, "compiler": identity, "family": family}
        # The prior job attested the build host. Repackaging does not change it.
        producer_host = metadata["producer_host"]
        extracted = stage / "extracted"
        extracted.mkdir()
        files, _ = prepared.read_packet(previous, digest, extracted, previous_origin, int(match[2]), compiler,
                                        parse_bytes=parser, producer_host=producer_host)
        candidate = stage / packet.name
        fresh = prepared.write_packet(candidate, extracted, files, current_origin, attempt, producer_host=producer_host)
        verified = stage / "verified"
        verified.mkdir()
        prepared.read_packet(candidate, fresh, verified, current_origin, attempt, compiler,
                             parse_bytes=parser, producer_host=producer_host)
        if prepared.compiler_origin()[1] != identity:
            raise ValueError("host compiler changed during cached tool publication")
        candidate.replace(packet)
    artifact = f"prepared-{family}-{ctx.run_id}-{attempt}"
    return fresh, artifact


def stage_marker(family: str, key: str, digest: str) -> Path:
    context()
    compiler, identity = prepared.compiler_origin()
    if not DIGEST.fullmatch(digest) or input_key(family, compiler, identity, cached_import_parser()) != key:
        raise ValueError("native tool inputs changed before cache publication")
    packet = packet_path(family)
    if sha256_file(packet) != digest:
        raise ValueError("current prepared tool changed before cache publication")
    if family in SUITE_PRODUCERS:
        return packet
    directory = cache_directory(family)
    directory.mkdir(exist_ok=True)
    marker = directory / "marker.txt"
    with tempfile.NamedTemporaryFile(mode="w", encoding="ascii", dir=directory, delete=False) as stream:
        temporary = Path(stream.name)
        stream.write(f"{family} {key} {digest}\n")
    try:
        temporary.replace(marker)
    finally:
        temporary.unlink(missing_ok=True)
    return marker


def main(argv: list[str] | None = None) -> int:
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("action", choices=("key", "lookup", "reuse", "stage"))
    cli.add_argument("--family", choices=prepared.CACHE_FAMILIES, required=True)
    args = cli.parse_args(argv)
    family = args.family
    try:
        if args.action == "stage":
            path = stage_marker(family, os.environ["PR_TOOL_KEY"], os.environ["PR_TOOL_DIGEST"])
            outputs = {"path": str(path)}
        elif args.action == "key":
            compiler, identity = prepared.compiler_origin()
            key = input_key(family, compiler, identity, cached_import_parser())
            cache_directory(family)
            outputs = {"key": key, "marker": location(family, key)}
        elif args.action == "lookup":
            previous = restore(family, os.environ["PR_TOOL_KEY"])
            outputs = {} if previous is None else {"origin": previous[0], "sha256": previous[1]}
        else:
            digest, artifact = republish(family, os.environ["PR_TOOL_ORIGIN"], os.environ["PR_TOOL_DIGEST"],
                                         os.environ["PR_TOOL_KEY"])
            outputs = {"sha256": digest, "artifact": artifact}
            print(f"CI_PR_TOOL_CACHE: reused {family} from {os.environ['PR_TOOL_ORIGIN']} "
                  f"source_sha256={os.environ['PR_TOOL_DIGEST']} sha256={digest}")
        with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as output:
            for name, value in outputs.items():
                output.write(f"{name}={value}\n")
    except (OSError, EOFError, KeyError, TypeError, RuntimeError, ValueError, subprocess.SubprocessError, zipfile.BadZipFile) as exc:
        if args.action in {"lookup", "reuse"}:
            print(f"CI_PR_TOOL_CACHE: {family} {args.action} unavailable; using a fresh build: {exc}", file=sys.stderr)
            return 0
        print(f"CI_PR_TOOL_CACHE: FAIL {family} {args.action}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
