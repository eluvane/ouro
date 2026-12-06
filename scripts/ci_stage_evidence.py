"""Publish and verify the fresh fixpoint used by hosted nightly Smith."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import zipfile

from bootstrap_historical import copy_hash
from ci_plan import json_object
from ci_policy_receipt import SHA256, regular_file
from ci_prepared_tools import MAX_ARCHIVE_BYTES, build_path, compiler_origin, workflow_origin
from ci_results import COMPILER_ENV, PLAN_ENV, VERIFIED_COMPILER_ENV, VERIFIED_STAGE_ENV
from generated_artifact_drift_check import REPORT_KIND
from repo_support import sha256_file, write_json_atomic
import stage_loop

STAGE = Path("_build/stage_loop")
DRIFT = Path("_build/generated_artifact_drift_stage_loop/generated-artifact-drift.json")
KIND = "ouro.ci-stage-fixpoint.v1"
MAX_REPORT_BYTES = 32 * 1024 * 1024


def identity() -> tuple[dict, int]:
    workflow, attempt = workflow_origin()
    plan, archive = os.environ[PLAN_ENV], os.environ[COMPILER_ENV]
    if (not SHA256.fullmatch(plan) or not SHA256.fullmatch(archive)
            or archive != os.environ.get(VERIFIED_COMPILER_ENV)):
        raise ValueError("expected the plan and verified host compiler archive digests")
    seed, compiler = compiler_origin()
    signature, _ = stage_loop.stage_signature(stage_loop.build_config(argparse.Namespace(promote=False)), seed)
    return {**workflow, "plan": plan, "compiler_archive": archive, "compiler": compiler,
            "stage_inputs": signature}, attempt


def stage_result(report: dict, origin: dict) -> tuple[dict, str]:
    if (not isinstance(report, dict) or report.get("kind") != REPORT_KIND or report.get("mode") != "stage-loop"
            or report.get("pass") is not True or report.get("issues") != []):
        raise ValueError("expected a passing stage-loop drift report")
    details = report["details"]
    stage_drift = details["stage_loop"]
    result = stage_drift["stage_loop"]
    stage_count = result["stages"]
    if (stage_drift["result"] != (STAGE / "result.json").as_posix() or type(stage_drift["command_rc"]) is not int
            or stage_drift["command_rc"] != 0
            or type(stage_count) is not int or not 2 <= stage_count <= 32 or result["gate"] != "stage_loop"
            or result["fast_path"] is not False or result["input_signature"] != origin["stage_inputs"]
            or any(result[key] is not True for key in ("fixpoint", "pass", "frontend_eq", "backend_eq"))):
        raise ValueError("drift report lacks a fresh fixpoint for the current stage inputs")
    reference, compiler = details["current_reference"], origin["compiler"]
    if (reference["key"] != compiler["key"] or reference["evidence_sha256"]["binary"] != compiler["binary_sha256"]
            or reference["evidence_sha256"]["receipt"] != compiler["receipt_sha256"]
            or result["artifacts"]["binary_sha256"] != compiler["binary_sha256"]):
        raise ValueError("fixpoint or drift reference differs from the verified host compiler")
    frontend = details["frontend_regeneration"]
    if (frontend["command_rc"] != 0 or not SHA256.fullmatch(frontend["promotion_normalized_sha256"])
            or frontend["promotion_normalized_sha256"] != frontend["reference_promotion_normalized_sha256"]
            or frontend["reference_sha256"] != reference["sha256"]["driver_u.c"]):
        raise ValueError("frontend regeneration differs from the drift reference")
    comparisons = stage_drift["reference_artifact_comparisons"]
    fields = {"driver_u.c": "frontend_sha256", "backend_u.c": "backend_sha256"}
    if (not isinstance(comparisons, list) or len(comparisons) != 2
            or {item["artifact"] for item in comparisons} != fields.keys()):
        raise ValueError("missing fixpoint C artifact comparisons")
    for item in comparisons:
        name = item["artifact"]
        if (item["pass"] is not True or not SHA256.fullmatch(item["regenerated_sha256"])
                or item["regenerated_sha256"] != result["artifacts"][fields[name]]
                or item["reference_sha256"] != reference["sha256"][name]
                or not SHA256.fullmatch(item["promotion_normalized_sha256"])
                or item["promotion_normalized_sha256"] != item["reference_promotion_normalized_sha256"]):
            raise ValueError("invalid fixpoint C artifact comparison: " + name)
    return result, f"ouro1_stage{stage_count}"


def artifact_name(origin: dict, attempt: int) -> str:
    return f"ci-fixpoint-{origin['GITHUB_RUN_ID']}-{attempt}"


def export_packet(packet: Path, origin: dict, attempt: int) -> str:
    if os.environ.get("GITHUB_JOB") != "stage-fixpoint":
        raise ValueError("only the stage-fixpoint job can publish the fixpoint")
    report = json_object(regular_file(build_path(DRIFT)).read_text(encoding="utf-8"))
    result, binary_name = stage_result(report, origin)
    proof = regular_file(build_path(STAGE / "result.json"))
    if json_object(proof.read_text(encoding="utf-8")) != result:
        raise ValueError("stage result changed after the drift gate")
    packet.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=packet.parent) as tmp:
        staged = Path(tmp) / "fixpoint.zip"
        manifest = Path(tmp) / "fixpoint.json"
        write_json_atomic(manifest, {"kind": KIND, "origin": origin, "attempt": attempt, "drift": report})
        if manifest.stat().st_size > MAX_REPORT_BYTES:
            raise ValueError("fixpoint report exceeds the transfer limit")
        with zipfile.ZipFile(staged, "x") as output:
            output.write(manifest, "fixpoint.json")
            with regular_file(build_path(STAGE / binary_name)).open("rb") as source, output.open("compiler", "w") as member:
                if copy_hash(source, member) != result["artifacts"]["binary_sha256"]:
                    raise ValueError("stage binary changed after the drift gate")
        if staged.stat().st_size > MAX_ARCHIVE_BYTES:
            raise ValueError("fixpoint archive exceeds the transfer limit")
        digest = sha256_file(staged)
        staged.replace(packet)
    return digest


def install_packet(packet: Path, origin: dict, attempt: int, digest: str, artifact: str) -> None:
    if os.environ.get("GITHUB_JOB") != "prepared-nightly":
        raise ValueError("only the prepared-nightly job can consume the fixpoint")
    if not SHA256.fullmatch(digest):
        raise ValueError("expected the fixpoint producer archive digest")
    dest = build_path(STAGE)
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        work = Path(tmp)
        stage = work / "stage"
        stage.mkdir()
        with regular_file(packet).open("rb") as source, tempfile.TemporaryFile(dir=work) as sealed:
            if os.fstat(source.fileno()).st_size > MAX_ARCHIVE_BYTES or copy_hash(source, sealed) != digest:
                raise ValueError("fixpoint archive differs from the producer output")
            sealed.seek(0)
            with zipfile.ZipFile(sealed) as archive:
                members = archive.infolist()
                if (sorted(member.orig_filename for member in members) != ["compiler", "fixpoint.json"]
                        or any(member.compress_type != zipfile.ZIP_STORED or member.compress_size != member.file_size
                               or member.flag_bits & 1 or member.external_attr & 0x10
                               or stat.S_IFMT(member.external_attr >> 16) not in (0, stat.S_IFREG) for member in members)
                        or sum(member.file_size for member in members) > MAX_ARCHIVE_BYTES
                        or archive.getinfo("fixpoint.json").file_size > MAX_REPORT_BYTES):
                    raise ValueError("unexpected fixpoint archive contents")
                manifest = json_object(archive.read("fixpoint.json").decode("utf-8"))
                producer_attempt = manifest.get("attempt")
                if (manifest.get("kind") != KIND or manifest.get("origin") != origin
                        or type(producer_attempt) is not int or not 1 <= producer_attempt <= attempt
                        or artifact != artifact_name(origin, producer_attempt)):
                    raise ValueError("fixpoint origin differs from the selected producer")
                result, binary_name = stage_result(manifest["drift"], origin)
                with archive.open("compiler") as member, (stage / binary_name).open("xb") as output:
                    if copy_hash(member, output) != result["artifacts"]["binary_sha256"]:
                        raise ValueError("fixpoint compiler differs from the drift report")
        (stage / binary_name).chmod(0o755)
        write_json_atomic(stage / "result.json", result)
        try:
            stage.rename(dest)
        except OSError:
            # A retry can reuse the existing stage only when its executable and result match.
            if (not dest.is_dir() or sha256_file(regular_file(dest / binary_name)) != result["artifacts"]["binary_sha256"]
                    or not os.access(dest / binary_name, os.X_OK)
                    or regular_file(dest / "result.json").read_bytes() != (stage / "result.json").read_bytes()):
                raise


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    for action in ("export", "import"):
        command = commands.add_parser(action)
        command.add_argument("--archive", required=True, type=Path)
        if action == "import":
            command.add_argument("--sha256", required=True)
            command.add_argument("--artifact", required=True)
    args = parser.parse_args(argv)
    try:
        packet = build_path(args.archive)
        origin, attempt = identity()
        if args.action == "export":
            digest = export_packet(packet, origin, attempt)
            print(f"artifact={artifact_name(origin, attempt)}\nsha256={digest}")
        else:
            install_packet(packet, origin, attempt, args.sha256, args.artifact)
            with Path(os.environ["GITHUB_ENV"]).open("a", encoding="utf-8") as output:
                output.write(f"{VERIFIED_STAGE_ENV}={args.sha256}\n")
    except (KeyError, OSError, RuntimeError, TypeError, ValueError, subprocess.SubprocessError, zipfile.BadZipFile) as exc:
        print(f"CI_STAGE_EVIDENCE: FAIL {args.action}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
