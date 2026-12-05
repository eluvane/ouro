"""Verify a pair of separately built stock P2 compilers for timing."""
from __future__ import annotations

from itertools import pairwise, product
import json
import os
from pathlib import Path
import stat
import sys
import sysconfig

import bootstrap_compiler as bootstrap
from bootstrap_historical import historical_phases, payload_hashes, payload_names
from conversion_stock_check import read_hashed_object
import conversion_trace as trace
from conversion_trace_compare import local_path, read_bounded
from frontend_regen import FRONTEND_TUS
from native_tool_build import KIND as ABI_TOOL_KIND
from repo_support import hash_json, sha256_file
from scoped_host_export_consumers import BACKEND_ROOT

RECEIPT = "ouro1.bootstrap.json"
STOCK_NAMES = {"ouro1", "ouro1.exe"}
PROTOCOL_FIELDS = ("source_form", "roots", "archive_sha256", "manifest_sha256", "stage0", "platform", "machine",
                   "cc_sha256", "cflags", "link_flags", "environment")


def checked_file(path: Path, digest: str, *, minimum: int = 1) -> Path:
    info = path.lstat()
    trace.require(trace.valid_digest(digest) and stat.S_ISREG(info.st_mode) and info.st_size >= minimum
                  and sha256_file(path) == digest and trace.stat_identity(path.lstat()) == trace.stat_identity(info),
                  f"bootstrap file differs from its receipt ({path})")
    return path


def checkout_for(image: Path, work: Path, config: dict, source: Path | None, source_flag: str) -> Path:
    checkout = source.resolve(strict=True) if source is not None else None
    if checkout is None:
        outputs = ((image.parent, Path(config["c_build_dir"])), (work.parent.parent, Path(config["build_dir"])))
        for directory, configured in outputs:
            depth = len(configured.parts)
            if not configured.anchor and ".." not in configured.parts and depth <= len(directory.parents):
                checkout = directory.parents[depth - 1] if depth else directory
                break
    trace.require(checkout is not None, f"supply {source_flag} to identify the checkout for {image}")
    trace.require((checkout / "Ouro.seal").is_file(), f"expected a product source checkout ({checkout})")
    return checkout


def verify_frozen_inputs(work: Path, snapshot: dict, selected: dict) -> None:
    graph, sources, files = selected["unit_graph"], selected["sources"], snapshot["inputs"]
    roots = [source for _, _, source, _ in FRONTEND_TUS] + [BACKEND_ROOT]
    trace.require(selected["roots"] == roots and isinstance(graph, dict) and isinstance(sources, dict)
                  and set(graph) == set(roots).union(bootstrap.ACCEPTANCE_ROOTS)
                  and isinstance(files, dict) and 0 < len(files) <= trace.MAX_SOURCE_FILES,
                  "incomplete bootstrap source protocol")
    source_form = selected["source_form"]
    trace.require(source_form in {"original", bootstrap.compact_source.KIND}, "unknown bootstrap source form")
    expected_roots = {"c0": "historical/c0", "bridge": "historical/bridge", "p1": "o",
                      "p2": "o" if source_form == "original" else "compact"}
    if "bridge2" in selected:
        expected_roots["bridge2"] = "historical/next/bridge2"
    trace.require(snapshot["roots"] == expected_roots, "bootstrap phase source paths differ from the frozen source form")
    for root, units in graph.items():
        trace.require(isinstance(units, list) and bool(units) and units[-1] == root
                      and all(isinstance(unit, str) and unit in sources for unit in units)
                      and len(units) == len(set(units)), f"invalid bootstrap source closure ({root})")
    for name, digest in sources.items():
        trace.require(trace.canonical_source_path(name) and trace.valid_digest(digest)
                      and files.get(f"o/{name}") == digest, f"bootstrap source is not bound to the frozen inputs ({name})")
    stage0 = selected["stage0"]
    trace.require(isinstance(stage0, dict) and set(stage0) == set(bootstrap.bootstrap_inputs.STAGE0)
                  and all(files.get(f"historical/c0/{name}") == digest for name, digest in stage0.items()),
                  "bootstrap stage0 is not bound to the frozen inputs")
    for name, digest in files.items():
        checked_file(local_path(work, name), digest, minimum=0)


def verify_abi(work: Path, current: dict, producer_sha256: str, cc_sha256: str) -> dict:
    commands = current["commands"]
    labels = {row["label"]: row for row in commands}
    trace.require(len(labels) == len(commands), "duplicate P2 bootstrap command label")
    for label in (bootstrap.ABI_CHECK_LABEL, "abi-build", "abi-laws", "behavior-good", "behavior-bad"):
        row = labels.get(label)
        expected = 1 if label == "behavior-bad" else 0
        trace.require(isinstance(row, dict) and row.get("status") == "ok"
                      and type(row.get("returncode")) is int and row["returncode"] == expected,
                      f"incomplete P2 bootstrap gate ({label})")
    accepted = labels[bootstrap.ABI_CHECK_LABEL]
    trace.require(accepted.get("checked_c") is True and accepted.get("source_accepted") is True,
                  "P2 ABI check did not produce checked C")
    abi_proof = {}
    for label in (bootstrap.ABI_CHECK_LABEL, "abi-laws"):
        row = labels[label]
        paths = {}
        for stream in ("stdout", "stderr"):
            name, digest = row[stream], row[f"{stream}_sha256"]
            trace.require(name == f"out/p2/{label}.{stream}", f"misplaced bootstrap ABI log ({name})")
            paths[stream] = checked_file(local_path(work, name), digest, minimum=0)
        if label == bootstrap.ABI_CHECK_LABEL:
            trace.require(read_bounded(paths["stderr"], trace.MAX_LOG_BYTES).startswith(b"CHECK_OK\n"),
                          "missing P2 ABI source acceptance marker")
            prefix = b'#include "ouro_rt.h"'
            with paths["stdout"].open("rb") as stream:
                trace.require(stream.read(len(prefix)) == prefix, "missing P2 checked ABI C header")
            abi_proof["checked_c_sha256"] = row["stdout_sha256"]
        else:
            trace.require(read_bounded(paths["stdout"], trace.MAX_LOG_BYTES) == bootstrap.ABI_STDOUT.encode("utf-8")
                          and paths["stderr"].stat().st_size == 0, "P2 ABI laws differ from the expected protocol")
            abi_proof["laws_sha256"] = row["stdout_sha256"]
    abi, digest = read_hashed_object(local_path(work, "out/p2/abi-build.json"), trace.MAX_FILE_BYTES)
    inputs = abi.get("inputs")
    trace.require(abi.get("kind") == ABI_TOOL_KIND and isinstance(inputs, dict) and abi.get("key") == hash_json(inputs)
                  and inputs.get("entry") == bootstrap.ABI_ROOT and inputs.get("fuel") == int(bootstrap.FUEL)
                  and inputs.get("compiler_sha256") == producer_sha256 and inputs.get("cc_sha256") == cc_sha256,
                  "P2 ABI executable differs from its build inputs")
    name = "out/p2/abi.exe" if os.name == "nt" else "out/p2/abi"
    abi_image = checked_file(local_path(work, name), abi["binary_sha256"])
    trace.require(labels["abi-laws"].get("argv") == [str(abi_image)], "P2 ABI laws used a different executable")
    return {**abi_proof, "build_sha256": digest, "binary_sha256": abi["binary_sha256"]}


def product_build(image: Path, source: Path | None, source_flag: str) -> tuple[dict, dict, dict]:
    trace.require(image.name in STOCK_NAMES and image.resolve(strict=True) == image,
                  f"expected a regular installed ouro1 path ({image})")
    receipt = local_path(image.parent, RECEIPT)
    record, receipt_digest = read_hashed_object(receipt, trace.MAX_FILE_BYTES)
    selected, key = record.get("selected"), record.get("key")
    trace.require(record.get("kind") == bootstrap.KIND and isinstance(selected, dict) and selected.get("kind") == bootstrap.KIND
                  and key == hash_json(selected), f"invalid installed bootstrap receipt ({receipt})")
    trace.require(selected.get("platform") == sys.platform and selected.get("machine") == sysconfig.get_platform(),
                  f"bootstrap receipt belongs to a different host ({receipt})")
    work = Path(record["work"])
    trace.require(work.is_absolute() and work.resolve(strict=True) == work and work.is_dir(),
                  f"bootstrap work path is unavailable on this host ({work})")
    report, report_digest = read_hashed_object(local_path(work, "report.json"), trace.MAX_FILE_BYTES)
    snapshot, inputs_digest = read_hashed_object(local_path(work, "inputs.json"), trace.MAX_FILE_BYTES)
    trace.require(report.get("kind") == bootstrap.KIND and report.get("key") == key and report.get("pass") is True
                  and report.get("changed_inputs") == [] and report_digest == record.get("report_sha256")
                  and inputs_digest == report.get("inputs_sha256") and snapshot.get("kind") == bootstrap.KIND + ".inputs"
                  and snapshot.get("key") == key and snapshot.get("selected") == selected,
                  "bootstrap report or frozen inputs do not match the installed receipt")
    config = snapshot["config"]
    checkout = checkout_for(image, work, config, source, source_flag)
    c_build_dir = (checkout / config["c_build_dir"]).resolve(strict=True)
    build_dir = (checkout / config["build_dir"]).resolve(strict=True)
    trace.require(c_build_dir == image.parent and build_dir / "bootstrap" == work.parent,
                  "bootstrap output paths differ from the frozen build configuration")
    verify_frozen_inputs(work, snapshot, selected)
    trace.require(bootstrap.current_unchanged(checkout, selected), f"bootstrap checkout sources changed ({checkout})")
    cc_path = Path(selected["cc_executable"])
    cc_id = json.loads(selected["cc_id"])
    trace.require(cc_path.is_absolute() and cc_path.resolve(strict=True) == cc_path and isinstance(cc_id, dict)
                  and cc_id.get("cc") == selected["cc"] and isinstance(cc_id.get("version"), list)
                  and bool(cc_id["version"]) and all(isinstance(line, str) for line in cc_id["version"]),
                  "invalid bootstrap C compiler identity")
    checked_file(cc_path, selected["cc_sha256"])

    history = historical_phases(snapshot)
    phases = report["phases"]
    trace.require([row["phase"] for row in phases] == [*history, "p1", "p2"]
                  and all(row["pass"] is True and row["source_root"] == snapshot["roots"][row["phase"]] for row in phases)
                  and all(previous["binary_sha256"] == following["producer_sha256"]
                          and work / previous["binary"] == Path(following["producer"])
                          for previous, following in pairwise(phases))
                  and all(row.get("all_current_roots_strictly_checked_before_use") is True for row in phases[1:] if row["phase"] != "bridge"),
                  "bootstrap stage chain or strict source check differs")
    historical_artifacts = dict(zip(payload_names(snapshot), payload_hashes(phases[:-2]), strict=True))
    for name, digest in historical_artifacts.items():
        checked_file(local_path(work, name), digest)
    p1, p2 = phases[-2:]
    trace.require([p1["binary"], p2["binary"]] == ["out/p1/ouro1", "out/p2/ouro1"]
                  and p2["binary"] == report["binary"] and p2["binary_sha256"] == record["binary_sha256"],
                  "installed bootstrap binary is not the final P2 stage")
    for row in (p1, p2):
        checked_file(local_path(work, row["binary"]), row["binary_sha256"], minimum=4097)
    for name in bootstrap.CURRENT_EVIDENCE:
        local_path(work, name)
    trace.require(bootstrap.installed_current(image, receipt, selected, source_root=checkout),
                  f"installed P2 image or generated C comparison differs from its receipt ({image})")
    trace.require(sha256_file(receipt) == receipt_digest, f"bootstrap receipt changed during verification ({receipt})")
    abi = verify_abi(work, p2, p1["binary_sha256"], selected["cc_sha256"])
    protocol = {**{field: selected[field] for field in PROTOCOL_FIELDS}, "bridge2": selected.get("bridge2"),
                "cc_version": cc_id["version"], "bootstrap_fuel": int(bootstrap.FUEL),
                "historical_c": {name: digest for name, digest in historical_artifacts.items() if name.endswith(".c")}}
    evidence = {"path": str(image), "sha256": record["binary_sha256"], "receipt": str(receipt), "key": key,
                "receipt_sha256": receipt_digest, "checkout": str(checkout), "work": str(work),
                "build_dir": str(build_dir), "c_build_dir": str(c_build_dir),
                "report_sha256": report_digest, "inputs_sha256": inputs_digest, "cc_executable": str(cc_path),
                "cc_id": cc_id, "historical_artifacts": historical_artifacts,
                "generated_c": report["complete_generated_c_comparison"], "abi": abi}
    return evidence, protocol, selected


def product_pair(control: Path, treatment: Path, *, control_source: Path | None = None,
                 treatment_source: Path | None = None) -> tuple[dict, dict[str, Path]]:
    images = {"control": Path(os.path.abspath(control)), "treatment": Path(os.path.abspath(treatment))}
    trace.require(not images["control"].samefile(images["treatment"]), "product builds must use distinct installed images")
    first, first_protocol, first_inputs = product_build(images["control"], control_source, "--product-control-source")
    second, second_protocol, second_inputs = product_build(images["treatment"], treatment_source, "--product-treatment-source")
    directories = ("checkout", "build_dir", "c_build_dir")
    for left_dir, right_dir in product((Path(first[key]) for key in directories), (Path(second[key]) for key in directories)):
        trace.require(not left_dir.is_relative_to(right_dir) and not right_dir.is_relative_to(left_dir),
                      f"product paths overlap ({left_dir}, {right_dir})")
    mismatches = [field for field in first_protocol if first_protocol[field] != second_protocol[field]]
    trace.require(not mismatches, f"product bootstrap protocols differ ({', '.join(mismatches)})")
    left, right = first_inputs["sources"], second_inputs["sources"]
    changes = {name: {"control": left.get(name), "treatment": right.get(name)} for name in sorted(left.keys() | right.keys())
               if left.get(name) != right.get(name)}
    trace.require(bool(changes) and first["sha256"] != second["sha256"],
                  "product builds must differ in source inputs and installed binary bytes")
    graphs = first_inputs["unit_graph"], second_inputs["unit_graph"]
    graph_changes = {root: {"control": hash_json(graphs[0][root]), "treatment": hash_json(graphs[1][root])}
                     for root in sorted(graphs[0]) if graphs[0][root] != graphs[1][root]}
    return {"kind": bootstrap.KIND, "protocol": first_protocol, "source_changes": changes,
            "unit_graph_changes": graph_changes, "binaries": {"control": first, "treatment": second}}, images
