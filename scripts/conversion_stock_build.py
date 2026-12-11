#!/usr/bin/env python3
"""Link the conversion experiment with the stock ouro1 command line."""

import argparse
import json
import os
import sys
import sysconfig
from pathlib import Path

import conversion_trace_build as trace
from conversion_trace import valid_digest
from repo_support import (
    hash_json, read_json_object, resolve_repo_local_path, sha256_bytes, sha256_file, write_json_atomic,
)

build = trace.build
native = trace.native
ROOT = trace.ROOT
KIND = "ouro.conversion-stock-build.v1"
RECEIPT = "conversion-stock-build.json"
BOOTSTRAP = "runtime/bootstrap.c"
BACKEND = "compiler/stage0/backend_u.c"
STOCK_MAIN = f"{trace.SAMPLE}/stock_main.c"
RUNTIME = tuple(name for name in native.RUNTIME if name != trace.PROGRAM_MAIN)
VARIANTS = ("baseline", "instrumented")


def trace_file(tools, record, field):
    value = record.get(field)
    if not isinstance(value, str) or not value:
        raise ValueError(f"{tools}: missing {field} in the trace build receipt")
    return resolve_repo_local_path(tools, value, label=field)


def trace_shards(tools, evidence):
    generated = trace_file(tools, evidence, "generated_path")
    path = trace_file(tools, evidence, "shard_manifest_path")
    generated_sha = evidence.get("generated_sha256")
    manifest_sha = evidence.get("shard_manifest_sha256")
    if not valid_digest(generated_sha) or not valid_digest(manifest_sha):
        raise ValueError(f"{path}: missing generated C or shard manifest digest")
    manifest = native.read_current_shard_manifest(path, manifest_sha)
    if manifest is None or manifest.get("settings") != native.SHARD_SETTINGS:
        raise ValueError(f"{path}: invalid trace shard manifest or settings")
    rows = manifest.get("shards")
    if not isinstance(rows, list) or not rows:
        raise ValueError(f"{path}: missing trace shards")

    sources = []
    paths = set()
    labels = set()
    for row in rows:
        if (not isinstance(row, dict) or not isinstance(row.get("label"), str)
                or not isinstance(row.get("path"), str) or type(row.get("compile")) is not bool
                or not isinstance(row.get("deps"), list) or not valid_digest(row.get("sha256"))):
            raise ValueError(f"{path}: invalid trace shard record")
        shard = (ROOT / row["path"]).resolve()
        suffix = ".c" if row["compile"] else ".h"
        if (shard.parent != path.parent or shard.suffix != suffix
                or shard in paths or row["label"] in labels):
            raise ValueError(f"{path}: invalid or duplicate trace shard {shard}")
        paths.add(shard)
        labels.add(row["label"])
        if row["compile"]:
            sources.append((row["label"], shard))
    if not sources or len(paths) == len(sources):
        raise ValueError(f"{path}: expected trace C sources and headers")
    for row in rows:
        if any(not isinstance(dep, str) or (path.parent / dep) not in paths for dep in row["deps"]):
            raise ValueError(f"{path}: invalid dependency in {row['path']}")

    current = build.GCS.read_normalized_source_digest(generated, expected_raw_sha256=generated_sha)
    plan = {"generator_hash": build.GCS.generator_digest(native.SHARD_SETTINGS),
            "sources": {"backend": current}, "shards": rows}
    valid, reason = build.GCS.manifest_valid(manifest, generator_hash=plan["generator_hash"],
                                            source_digests=plan["sources"], plan_meta=rows)
    if not valid:
        raise RuntimeError(f"{path}: trace shard validation failed ({reason})")
    return sources, plan, {build.path_key(generated): generated_sha, build.path_key(path): manifest_sha}


def host_settings(cfg, config_path):
    cc, location = build.locate_cc(cfg)
    cc_path = Path(location or cc).resolve()
    compiler_id = build.compiler_id(cc, location=location or str(cc_path))
    cflags = build.profile_cflags(cfg)
    return {
        "platform": sys.platform,
        "machine": sysconfig.get_platform(),
        "compiler_id": compiler_id,
        "cc_sha256": sha256_file(cc_path),
        "config": {"path": build.path_key(config_path), "sha256": sha256_file(config_path),
                   "values": cfg.values},
        "object_cflags": [*build.object_profile_cflags(cflags, json.loads(compiler_id)["version"]),
                          *native.EXTRA_CFLAGS],
        "link_flags": [*cflags, *build.host_link_flags(cfg)],
        "link_libraries": list(native.LOOPBACK_LIBRARIES),
        "include_dirs": list(trace.INCLUDES),
        "jobs": build.jobs_value(cfg),
        "environment": {name: os.environ.get(name, "") for name in
                        ("CPATH", "C_INCLUDE_PATH", "LIBRARY_PATH", "SDKROOT", "MACOSX_DEPLOYMENT_TARGET",
                         "SOURCE_DATE_EPOCH")},
    }


def compiled_inputs(name, result, sources, expected):
    rows = result["sources"]
    if [row["label"] for row in rows] != [label for label, _ in sources]:
        raise RuntimeError(f"{name}: compiled sources differ from the stock build plan")
    inputs = {}
    for row, (_, path) in zip(rows, sources, strict=True):
        key = build.path_key(path)
        stamp = read_json_object(ROOT / row["cmdhash"])
        dependencies = stamp.get("dependencies")
        if (stamp.get("kind") != "ouro.c-object.v2" or stamp.get("source") != key or row["source"] != key
                or stamp.get("compiler_id") != result["compiler_id"]
                or stamp.get("object_sha256") != row["object_sha256"]
                or not isinstance(dependencies, dict) or key not in dependencies):
            raise RuntimeError(f"{name}: invalid C build stamp for {path}")
        if row["label"] == STOCK_MAIN and build.path_key(ROOT / BOOTSTRAP) not in dependencies:
            raise RuntimeError(f"{name}: the instrumented entry did not include {BOOTSTRAP}")
        for dependency, digest in dependencies.items():
            if not valid_digest(digest) or expected.get(dependency, digest) != digest:
                raise RuntimeError(f"{name}: compiled input differs from its snapshot ({dependency})")
            if inputs.setdefault(dependency, digest) != digest:
                raise RuntimeError(f"{name}: compiled objects disagree on {dependency}")
    return inputs


def build_stock(tools, out, cfg, config_path):
    if tools.is_relative_to(out) or out.is_relative_to(tools):
        raise ValueError("--out and --tools must be separate directories")
    cache = (cfg.path("cache_dir") / "ccache").resolve()
    if cfg.get_bool("cache_enabled") and cfg.values["ccache"] != "disabled" and cache.is_relative_to(tools):
        raise ValueError("--cache-dir must keep ccache outside --tools")
    object_dir = resolve_repo_local_path(out, "build/objects", label="object directory")
    bin_dir = resolve_repo_local_path(out, "build/bin", label="binary directory")
    input_receipt = resolve_repo_local_path(tools, trace.RECEIPT, label="trace build receipt")
    receipt_bytes = input_receipt.read_bytes()
    receipt = json.loads(receipt_bytes)
    if not isinstance(receipt, dict) or receipt.get("kind") != trace.KIND or receipt.get("status") != "pass":
        raise ValueError(f"{input_receipt}: expected a completed trace build receipt")
    trace_inputs = receipt.get("inputs")
    artifacts = receipt.get("binaries")
    if (not isinstance(trace_inputs, dict) or trace_inputs.get("entry") != trace.ENTRY
            or hash_json(trace_inputs) != receipt.get("inputs_sha256")
            or not isinstance(trace_inputs.get("sources"), dict) or not isinstance(artifacts, dict)
            or any(not isinstance(artifacts.get(name), dict) for name in VARIANTS)):
        raise ValueError(f"{input_receipt}: invalid trace build inputs or artifact records")
    emitted_sha = receipt.get("emitted_sha256")
    if (artifacts["baseline"].get("generated_sha256") != emitted_sha
            or artifacts["instrumented"].get("generated_sha256") == emitted_sha):
        raise ValueError(f"{input_receipt}: expected distinct baseline and instrumented C")

    lookup = trace_file(tools, artifacts["instrumented"], "generated_path").with_name("trace_lookup.c")
    lookup = resolve_repo_local_path(tools, lookup, label="trace lookup source")
    lookup_sha = sha256_file(lookup)
    if lookup_sha != receipt.get("lookup_source_sha256"):
        raise RuntimeError(f"{lookup}: trace lookup differs from its receipt")
    trace_build_sha = sha256_bytes(receipt_bytes)
    snapshot = {build.path_key(input_receipt): trace_build_sha, build.path_key(lookup): lookup_sha}
    for name in (*RUNTIME, *trace.OBSERVER, BOOTSTRAP, BACKEND, STOCK_MAIN):
        snapshot[build.path_key(ROOT / name)] = sha256_file(ROOT / name)
    for name in (*RUNTIME, *trace.OBSERVER):
        if trace_inputs["sources"].get(name) != snapshot[build.path_key(ROOT / name)]:
            raise RuntimeError(f"{name}: shared runtime source differs from the trace build")
    host = host_settings(cfg, config_path)
    expected = {**trace_inputs["sources"], **snapshot}
    suffix = ".exe" if os.name == "nt" else ""
    binaries = {}
    for name in VARIANTS:
        shards, plan, trace_digests = trace_shards(tools, artifacts[name])
        snapshot.update(trace_digests)
        entry = [BOOTSTRAP] if name == "baseline" else [*trace.OBSERVER, STOCK_MAIN]
        sources = [*shards, *((source, ROOT / source) for source in (*RUNTIME, BACKEND, *entry))]
        if name == "instrumented":
            sources.append(("trace_lookup.c", lookup))
        filename = f"stock-{name}{suffix}"
        report_path = bin_dir.parent / f"{name}.c-build.json"
        result = build.build_c_executable(
            cfg, name="conversion-stock", sources=sources, output=bin_dir / filename, object_dir=object_dir,
            include_dirs=[ROOT / include for include in trace.INCLUDES], extra_cflags=native.EXTRA_CFLAGS,
            link_libraries=native.LOOPBACK_LIBRARIES, jobs=host["jobs"], report_path=report_path,
        )
        if result["compiler_id"] != host["compiler_id"]:
            raise RuntimeError(f"{filename}: C compiler identity changed during the build")
        trace.verify_compiled_shards(name, result, plan)
        dependencies = compiled_inputs(name, result, sources, expected)
        expected.update(dependencies)
        snapshot.update(dependencies)
        binaries[name] = {"path": filename, "sha256": result["link"]["output_sha256"],
                          "c_report": {"path": report_path.relative_to(out).as_posix(),
                                       "sha256": sha256_file(report_path)},
                          "c_dependencies": dependencies}

    if host_settings(cfg, config_path) != host:
        raise RuntimeError("stock host settings changed during the build")
    for key, digest in snapshot.items():
        if sha256_file(ROOT / key) != digest:
            raise RuntimeError(f"{key}: stock build input changed during the build")
    for binary in binaries.values():
        filename = binary["path"]
        native.publish(bin_dir / filename, out / filename)
        if sha256_file(out / filename) != binary["sha256"]:
            raise RuntimeError(f"{filename}: published stock binary differs from the link result")

    inputs = {
        "trace_build": {"path": build.path_key(input_receipt), "sha256": trace_build_sha,
                        "inputs_sha256": receipt["inputs_sha256"]},
        "bootstrap": {"path": BOOTSTRAP, "sha256": snapshot[build.path_key(ROOT / BOOTSTRAP)]},
        "stage0_backend": {"path": BACKEND, "sha256": snapshot[build.path_key(ROOT / BACKEND)]},
        "host": host,
        "files": snapshot,
    }
    result_path = out / RECEIPT
    write_json_atomic(result_path, {"kind": KIND, "status": "pass", "trace_build_sha256": trace_build_sha,
                                    "inputs": inputs, "inputs_sha256": hash_json(inputs), "binaries": binaries})
    return result_path


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tools", type=Path, required=True, help="completed conversion trace build directory")
    parser.add_argument("--out", type=Path, required=True, help="separate directory for the stock executables")
    build.add_common(parser)
    args = parser.parse_args(argv)
    tools = args.tools.resolve()
    out = args.out.resolve()
    if tools.is_relative_to(out) or out.is_relative_to(tools):
        parser.error("--out and --tools must be separate directories")
    if args.cache_dir is None and args.config is None and not os.getenv("OURO_CACHE_DIR"):
        args.cache_dir = str(out / "cache")
    config_path = (ROOT / (args.config or "Ouro.seal")).resolve()
    try:
        cfg = build.load_config(args)
        with build.cache_access(out, exclusive=True, lock_suffix=".conversion-stock-lock"):
            receipt = out / RECEIPT
            write_json_atomic(receipt, {"kind": KIND, "status": "running"})
            try:
                build_stock(tools, out, cfg, config_path)
            except (*trace.BUILD_ERRORS, SystemExit) as error:
                write_json_atomic(receipt, {"kind": KIND, "status": "failed", "error": str(error)})
                raise
    except (*trace.BUILD_ERRORS, SystemExit) as error:
        print(f"CONVERSION_STOCK_BUILD: FAIL {error}", file=sys.stderr)
        return 1
    print(f"CONVERSION_STOCK_BUILD: OK {receipt}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
