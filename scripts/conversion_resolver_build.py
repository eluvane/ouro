#!/usr/bin/env python3
"""Build a pair of stock compiler executables with one selected lookup change."""
from __future__ import annotations

import argparse
from contextlib import nullcontext
import os
from pathlib import Path
import re
import sys
from zipfile import BadZipFile, ZipFile

import conversion_stock_build as stock
import conversion_trace as query
import conversion_trace_build as trace
from conversion_lower_binding import lower_ctor_treatment
from conversion_stock_check import read_hashed_object
from conversion_trace_compare import MAX_ARCHIVE_BYTES, read_bounded
from native_tool_build import named_getter_parts
from repo_support import decode_source_text, hash_json, sha256_bytes, sha256_file, write_json_atomic
from scoped_host_export_consumers import current_native_scoped_original
from scoped_host_exports import ScopedExportIndex, scoped_host_export_getters

ROOT = trace.ROOT
RECEIPT = "conversion-resolver-build.json"
KIND = "ouro.conversion-resolver-build.v1"
CHANGES = ("visibility-heads", "lower-ctor-lookup")
HEADS = {"module_heads": "compiler/module_registry.ouro",
         "visibility_heads": "samples/bench/conversion/visibility.ouro"}
BUILD_FILES = ("scripts/conversion_resolver_build.py", "scripts/conversion_lower_binding.py",
               "scripts/conversion_stock_build.py", "scripts/conversion_trace_build.py",
               "scripts/native_tool_build.py", "scripts/pack_frontend.py", "scripts/frontend_regen.py",
               "scripts/scoped_host_exports.py", "scripts/scoped_host_export_consumers.py")


def bound_sources(tools: Path, inputs: dict) -> tuple[list[str], dict[str, str]]:
    units = inputs.get("units")
    hashes = inputs.get("sources")
    query.require(isinstance(hashes, dict) and isinstance(units, list) and 0 < len(units) <= query.MAX_SOURCE_FILES
                  and all(isinstance(name, str) and query.canonical_source_path(name)
                          and name.endswith(".ouro") and query.valid_digest(hashes.get(name)) for name in units)
                  and len(set(units)) == len(units) and units[-1] == trace.ENTRY,
                  "invalid ordered Ouro inputs in the source build")
    path = tools / "source-inputs.zip"
    sources = {}
    total = 0
    if path.is_file():
        query.require(0 < path.stat().st_size <= MAX_ARCHIVE_BYTES, "invalid source archive size")
    with ZipFile(path) if path.is_file() else nullcontext(None) as archive:
        if archive is not None:
            names = archive.namelist()
            query.require(len(set(names)) == len(names), "duplicate source archive members")
            query.require(set(units) <= set(names) <= hashes.keys(), "unexpected or missing source archive members")
        for name in units:
            if archive is not None:
                info = archive.getinfo(name)
                query.require(0 <= info.file_size <= query.MAX_FILE_BYTES, f"invalid archived size for {name}")
                with archive.open(info) as member:
                    data = member.read(query.MAX_FILE_BYTES + 1)
            else:
                data = read_bounded(ROOT / name, query.MAX_FILE_BYTES)
            total += len(data)
            query.require(total <= query.MAX_SOURCE_BYTES and sha256_bytes(data) == hashes[name],
                          f"source differs from the original emission: {name}")
            sources[name] = decode_source_text(data)
    return units, sources


def visibility_treatment(text: str, units: list[str], entry: str, sources: dict) -> tuple[str, dict]:
    index = ScopedExportIndex()
    original = current_native_scoped_original(text, units, units, entry, sources, export_index=index)
    routes = [(name, name, (owner,)) for name, owner in HEADS.items()]
    getters = scoped_host_export_getters(original, units, units, entry, sources, routes, export_index=index)
    query.require(getters.keys() == HEADS.keys() and len(set(getters.values())) == 2,
                  "missing or aliased visibility functions")
    include = '#include "ouro_rt.h"\n'
    getter = getters["module_heads"]
    candidate = getters["visibility_heads"]
    getter_definitions = {}
    starts = trace.native.packer.StaticSymbolIndex(text).starts
    for name in HEADS:
        scoped = getters[name]
        trace.verify_phase_arity(text, starts, name, scoped.removeprefix("ouro_g"), 3)
        getter_definition = named_getter_parts(scoped, "unused")[0]
        trace.native.verify_installed_getter(text, name, scoped, getter_definition, include, scoped=True)
        getter_definitions[name] = getter_definition
    control_definition = getter_definitions["module_heads"]
    control_callback = f"ouro_f{getter.removeprefix('ouro_g')}_"
    closure = f"ouro_clos({control_callback},env)"
    query.require(control_definition.count(closure) == 1, "unexpected canonical visibility closure")
    reference = re.compile(rf"\b{control_callback}\b")
    callback_definition = f"static ouro_v *{control_callback}(ouro_env *env0,ouro_v *arg)"
    internal_callers = []
    for line in text.splitlines():
        if reference.search(line) and line != control_definition:
            query.require(line.startswith(callback_definition) and len(reference.findall(line)) == 1,
                          "visibility code bypasses its canonical getter")
        if getter + "()" in line and line.startswith("static ouro_v *ouro_"):
            caller = re.match(r"static ouro_v \*(ouro_[ft][0-9_]+)\(", line)
            if caller:
                internal_callers.append(caller[1])
    query.require(bool(internal_callers), "no internal application of the visibility getter")
    treatment_definition = control_definition.replace(closure, f"{candidate}()", 1)
    updated = text.replace(control_definition, treatment_definition, 1)
    trace.native.verify_installed_getter(updated, "module_heads", getter, treatment_definition, include, scoped=True)
    query.require(updated.replace(treatment_definition, control_definition, 1) == text, "unexpected visibility emission change")
    return updated, {"name": "module_heads", "owner": HEADS["module_heads"], "getter": getter,
                     "candidate": "visibility_heads", "candidate_owner": HEADS["visibility_heads"],
                     "candidate_getter": candidate, "arity": 3, "internal_callers": internal_callers}


def emission_text(data: bytes) -> tuple[str, str]:
    plain = data.decode("utf-8")
    if "\r" not in plain:
        return plain, "\n"
    bare = plain.replace("\r\n", "")
    query.require("\r" not in bare and "\n" not in bare, "mixed generated C line endings")
    return plain.replace("\r\n", "\n"), "\r\n"


def build_pair(tools: Path, out: Path, change: str, cfg, config_path: Path) -> None:
    query.require(change in CHANGES, "unknown compiler treatment")
    files = {trace.build.path_key(ROOT / name): sha256_file(ROOT / name) for name in BUILD_FILES}
    suffix = ".exe" if os.name == "nt" else ""
    provenance = query.build_provenance(tools / ("baseline" + suffix), tools / ("instrumented" + suffix))
    origin = Path(provenance["receipt"])
    receipt, receipt_sha = read_hashed_object(origin, query.MAX_FILE_BYTES)
    query.require(receipt_sha == provenance["receipt_sha256"] and
                  hash_json(receipt["inputs"]) == provenance["inputs_sha256"], "source build receipt changed")
    units, sources = bound_sources(tools, receipt["inputs"])
    control = receipt["binaries"]["baseline"]
    control_shards, control_plan, control_files = stock.trace_shards(tools, control)
    files.update(control_files)
    files[trace.build.path_key(origin)] = provenance["receipt_sha256"]
    generated = stock.trace_file(tools, control, "generated_path")
    data = generated.read_bytes()
    query.require(sha256_bytes(data) == control["generated_sha256"], "control emission changed")
    text, newline = emission_text(data)
    transform = visibility_treatment if change == "visibility-heads" else lower_ctor_treatment
    updated, binding = transform(text, units, trace.ENTRY, sources)
    expected = updated.replace("\n", newline).encode("utf-8")
    updated_sha = sha256_bytes(expected)
    query.require(updated != text and updated_sha != control["generated_sha256"], "treatment has no change")
    treatment = out / "build" / "treatment" / "tool.gen.c"
    treatment.parent.mkdir(parents=True, exist_ok=True)
    trace.build.GCS.write_bytes_if_changed(treatment, expected)
    del expected, data, text, updated
    treated_shards, treated, treated_plan = trace.prepare_shards(out, treatment, updated_sha, cfg)
    files[trace.build.path_key(treatment)] = updated_sha
    files[trace.build.path_key(out / treated["shard_manifest_path"])] = treated["shard_manifest_sha256"]
    runtime = [*stock.RUNTIME, stock.BOOTSTRAP, stock.BACKEND]
    for name in runtime:
        digest = sha256_file(ROOT / name)
        if name in stock.RUNTIME:
            query.require(receipt["inputs"]["sources"].get(name) == digest, f"runtime differs from source build: {name}")
        files[trace.build.path_key(ROOT / name)] = digest
    host = stock.host_settings(cfg, config_path)
    query.require(host["cc_sha256"] == provenance["cc_sha256"] and
                  host["object_cflags"] == receipt["inputs"]["object_cflags"],
                  "C compiler or object flags differ from source build")
    bins = {}
    inputs = {"source_build": provenance, "change": change, "binding": binding,
              "host": host, "files": files, "emitted_sha256": {"control": control["generated_sha256"],
                                                                "treatment": updated_sha}}
    for mode, directory, shards, evidence, plan in (
            ("control", tools, control_shards, control, control_plan),
            ("treatment", out, treated_shards, treated, treated_plan)):
        trace.verify_shards(directory, evidence, plan)
        c_sources = [*shards, *((name, ROOT / name) for name in runtime)]
        filename = f"resolver-{mode}{suffix}"
        c_report = out / "build" / f"{mode}.c-build.json"
        result = trace.build.build_c_executable(
            cfg, name="conversion-resolver", sources=c_sources, output=out / "build" / "bin" / filename,
            object_dir=out / "build" / "objects", include_dirs=[ROOT / name for name in trace.INCLUDES],
            extra_cflags=trace.native.EXTRA_CFLAGS, link_libraries=trace.native.LOOPBACK_LIBRARIES,
            jobs=host["jobs"], report_path=c_report)
        query.require(result["compiler_id"] == host["compiler_id"], "C compiler identity changed")
        trace.verify_compiled_shards(mode, result, plan)
        files.update(stock.compiled_inputs(mode, result, c_sources, {**receipt["inputs"]["sources"], **files}))
        trace.verify_shards(directory, evidence, plan)
        bins[mode] = {"path": filename, "sha256": result["link"]["output_sha256"],
                      "c_report": {"path": c_report.relative_to(out).as_posix(), "sha256": sha256_file(c_report)}}
        files[trace.build.path_key(c_report)] = bins[mode]["c_report"]["sha256"]
    query.require(bins["control"]["sha256"] != bins["treatment"]["sha256"], "paired images are identical")
    query.require(host == stock.host_settings(cfg, config_path), "C build settings changed")
    for key, digest in files.items():
        query.require(sha256_file(ROOT / key) == digest, f"compiled input changed: {key}")
    for row in bins.values():
        trace.native.publish(out / "build" / "bin" / row["path"], out / row["path"])
        query.require(sha256_file(out / row["path"]) == row["sha256"], "published compiler differs from link")
    write_json_atomic(out / RECEIPT, {"kind": KIND, "status": "pass", "inputs": inputs,
                                      "inputs_sha256": hash_json(inputs), "binaries": bins})


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tools", type=Path, required=True, help="directory with the source build receipt")
    parser.add_argument("--out", type=Path, required=True, help="separate output directory")
    parser.add_argument("--variant", choices=CHANGES, required=True)
    trace.build.add_common(parser)
    args = parser.parse_args(argv)
    tools = args.tools.resolve()
    out = args.out.resolve()
    if tools.is_relative_to(out) or out.is_relative_to(tools):
        parser.error("--out and --tools must be separate")
    if args.cache_dir is None and args.config is None and not os.getenv("OURO_CACHE_DIR"):
        args.cache_dir = str(out / "cache")
    config_path = (ROOT / (args.config or "Ouro.seal")).resolve()
    try:
        cfg = trace.build.load_config(args)
        with trace.build.cache_access(out, exclusive=True, lock_suffix=".resolver-pair-lock"):
            write_json_atomic(out / RECEIPT, {"kind": KIND, "status": "running"})
            try:
                build_pair(tools, out, args.variant, cfg, config_path)
            except (*trace.BUILD_ERRORS, KeyError, TypeError, BadZipFile, SystemExit) as error:
                write_json_atomic(out / RECEIPT, {"kind": KIND, "status": "failed", "error": str(error)})
                raise
    except (*trace.BUILD_ERRORS, KeyError, TypeError, BadZipFile, SystemExit) as error:
        print(f"resolver build {args.variant}: {error}", file=sys.stderr)
        return 1
    print(f"RESOLVER_BUILD {args.variant} pass {out / RECEIPT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
