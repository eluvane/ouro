#!/usr/bin/env python3
"""Build the Core conversion trace experiment and its offline replay host."""

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import frontend_regen as frontend
import native_tool_build as native
import ouro_build as build
from pack_frontend import static_symbol_matches
from repo_support import (
    configure_native_stack, decode_source_text, hash_json, read_json_object, sha256_bytes, sha256_file, write_json_atomic,
)
from scoped_host_export_consumers import current_native_scoped_original
from scoped_host_exports import ScopedExportIndex, scoped_host_export_getters
from selfhost_module_cache import cached_import_parser

ROOT = Path(__file__).resolve().parents[1]
SAMPLE = "samples/bench/conversion"
ENTRY = f"{SAMPLE}/trace.ouro"
OBSERVER = (f"{SAMPLE}/observe.c", f"{SAMPLE}/trace_store.c", f"{SAMPLE}/phase.c")
TRACE_MAIN = f"{SAMPLE}/trace_main.c"
REPLAY = f"{SAMPLE}/replay.c"
PROGRAM_MAIN = "runtime/ouro_prog_main.c"
INCLUDES = ("runtime", SAMPLE)
KIND = "ouro.conversion-trace-build.v1"
RECEIPT = "conversion-trace-build.json"
PHASE_PROFILE_V1 = "ouro.conversion-phase-report.v1"
PHASE_PROFILE_V2 = "ouro.conversion-phase-report.v2"
PHASE_PROFILE_V3 = "ouro.conversion-phase-report.v3"
PHASE_PROFILE_V4 = "ouro.conversion-phase-report.v4"
REGISTRY = "compiler/module_registry.ouro"
REGISTRY_BASE = "compiler/module_registry_base.ouro"
IMPORT_RESOLVE = "compiler/import_resolve.ouro"
MODULE_NAMES = "compiler/module_names.ouro"
PHASE_HOOKS_V1 = {
    "module_resolve_units": (REGISTRY, 5),
    "unit_decl_names": ("compiler/pipeline_support.ouro", 2),
    "resolve_imports_with_sources": (IMPORT_RESOLVE, 2),
    "positive_environment_checked": ("compiler/file_elab_positive.ouro", 2),
}
PHASE_HOOKS_V2 = {
    **PHASE_HOOKS_V1,
    "module_validate_private": (REGISTRY_BASE, 1),
    "resolve_import_paths": (IMPORT_RESOLVE, 2),
    "module_seed_units": (REGISTRY_BASE, 2),
    "module_conflict_names": (REGISTRY_BASE, 1),
    "module_members": (REGISTRY_BASE, 7),
    "module_export_cache": (REGISTRY, 5),
    "module_rewrite_units_with_metadata": (REGISTRY, 12),
    "module_parallel_worker_resolve": ("compiler/module_parallel_worker.ouro", 2),
    "module_rewrite_unit_cached_pure": (REGISTRY, 7),
    "module_maps_for_cached_pure": (REGISTRY, 9),
    "module_binder_maps": (REGISTRY_BASE, 3),
    "module_opens_for": (REGISTRY, 6),
    "module_rewrite_decls_with_opens_pure": (MODULE_NAMES, 10),
    "module_rewrite_decl_pure": (MODULE_NAMES, 10),
    "module_invalid_maps": ("compiler/module_names_base.ouro", 3),
    "module_scope_maps": (REGISTRY, 4),
    "module_heads": (REGISTRY, 3),
    "module_marker_maps": (REGISTRY, 13),
    "module_bare_ctors": (REGISTRY, 5),
    "module_qualified_ctors": (REGISTRY, 4),
    "module_import_exports": (REGISTRY_BASE, 5),
    "module_validate_selected": (REGISTRY_BASE, 3),
    "module_owned_exports": (REGISTRY_BASE, 2),
    "module_shadow_exports": (REGISTRY_BASE, 2),
    "module_unique_exports": (REGISTRY_BASE, 1),
}
PHASE_HOOKS_V3 = {
    **PHASE_HOOKS_V2,
    "positive_functor_checked_indexed": ("compiler/file_elab_positive.ouro", 4),
}
PHASE_HOOKS_V4 = {
    **PHASE_HOOKS_V3,
    "module_marker_maps": (REGISTRY, 14),
}
PHASE_WRAPPER_PREFIX = "ouro_phase_wrap_"
# One shared getter records each phase for indexed and standalone callers.
PHASE_SOURCES = {
    "resolve_import_paths": ("import_paths_using", False),
    "module_seed_units": ("module_seed_units_using", False),
    "module_export_cache": ("module_export_cache_using", True),
    "module_marker_maps": ("module_marker_maps_using", True),
}
HOOKS = {
    "conv_checked_worker": ("compiler/file_elab_core.ouro", "ouro_trace_wrap_conversion"),
    "check_indexed_declaration": ("compiler/file_elab.ouro", "ouro_trace_wrap_declaration"),
    "check_prefix_declaration": ("compiler/file_elab.ouro", "ouro_trace_wrap_prefix_declaration"),
    **{name: (owner, PHASE_WRAPPER_PREFIX + name) for name, (owner, _) in PHASE_HOOKS_V4.items()},
}
FIX_GETTERS = {"unit_decl_names", "module_validate_private"}
GETTER = re.compile(r"ouro_g(?:0|[1-9][0-9]*)")
LOOKUP = ("trace_candidate", "trace_reference")
BUILD_ERRORS = (OSError, ValueError, RuntimeError, subprocess.CalledProcessError)


def snapshot(compiler, fuel, cfg, config_path, parse_bytes):
    sources = {}

    def read_source(path):
        data = path.read_bytes()
        sources[path.relative_to(ROOT).as_posix()] = decode_source_text(data)
        return data

    units, inputs = native.tool_inputs(
        ENTRY, compiler, fuel, cfg, parse_bytes=parse_bytes, read_source=read_source)
    extra_inputs = [Path(__file__), config_path, *(ROOT / name for name in (*OBSERVER, TRACE_MAIN, REPLAY)),
                    *sorted((ROOT / SAMPLE).glob("*.h"))]
    inputs["sources"].update({build.rel(path): sha256_file(path) for path in extra_inputs})
    inputs.update(
        units=units,
        compiler=build.rel(compiler),
        extra_cflags=list(native.EXTRA_CFLAGS),
        link_libraries=list(native.LOOPBACK_LIBRARIES),
        object_cflags=[*build.object_profile_cflags(inputs["cflags"], json.loads(inputs["cc"])["version"]),
                       *native.EXTRA_CFLAGS],
        include_dirs=list(INCLUDES),
        emission=dict(native.EMIT_MODES),
        jobs=build.jobs_value(cfg),
    )
    return units, sources, inputs


def stock_phase_scopes():
    packer = native.packer
    full_scope = "ouro_wrap_module_pure_scope"
    routes = [(name, arity, packer.MODULE_PURE_SCOPE_OWNER)
              for name, arity in packer.MODULE_PURE_SCOPE_ARITIES]
    routes.extend((packer.MODULE_REWRITE_UNIT_PURE_SCOPE, packer.MODULE_REWRITE_CACHED_UNIT_PURE_SCOPE))
    scopes = {name: (arity, owner, full_scope, f",{arity}") for name, arity, owner in routes}
    scopes.update({name: (arity, owner, wrapper, "")
                   for name, arity, _, owner, wrapper in packer.MODULE_PURE_SCOPE_PREFIXES})
    return scopes


def verify_phase_arity(text, starts, name, gid, arity):
    for step in range(arity):
        symbol = f"ouro_f{'0_' * step}{gid}_"
        function = static_symbol_matches(
            text, rf"static ouro_v \*{symbol}\(ouro_env \*env0,ouro_v \*arg\)\{{", starts, symbol)
        if len(function) != 1:
            raise RuntimeError(f"could not bind {name} curry step {step + 1}")
        next_symbol = f"ouro_f0_{symbol[len('ouro_f'):]}"
        complete = re.compile(rf"ouro_env \*env=[^;]+;\(void\)env;return ouro_(?:clos|fix)\({next_symbol},env\);\}}")
        returns_curry = complete.match(text, function[0].end()) is not None
        if returns_curry != (step + 1 < arity):
            raise RuntimeError(f"unexpected {name} arity at curry step {step + 1}")


def hook_getters(text, getters):
    include = '#include "ouro_rt.h"\n'
    if text.count(include) != 1:
        raise RuntimeError("expected one runtime include for conversion trace hooks")
    include_end = text.index(include) + len(include)
    if any(wrapper in text for _, wrapper in HOOKS.values()):
        raise RuntimeError("conversion trace hooks already occur in the emitted C")
    starts = native.packer.StaticSymbolIndex(text).starts
    edits = []
    declarations = []
    expected = []
    scopes = stock_phase_scopes()
    for name, (owner, wrapper) in HOOKS.items():
        getter = getters[name]
        if GETTER.fullmatch(getter) is None:
            raise RuntimeError(f"invalid {name} getter {getter}")
        gid = getter[len("ouro_g"):]
        original, _, declaration = native.named_getter_parts(getter, wrapper)
        closure = f"ouro_clos(ouro_f{gid}_,env)"
        value = closure.replace("ouro_clos", "ouro_fix") if name in FIX_GETTERS else closure
        if name in PHASE_HOOKS_V4:
            arity = PHASE_HOOKS_V4[name][1]
            verify_phase_arity(text, starts, name, gid, arity)
            if name in scopes:
                scope_arity, scope_owner, scope_wrapper, tail = scopes[name]
                if (scope_owner, scope_arity) != (owner, arity):
                    raise RuntimeError(f"stock scope differs for {name}")
                value = f"{scope_wrapper}({value}{tail})"
        raw = original.replace(closure, value, 1)
        wrapped = original.replace(closure, f"{wrapper}({value})", 1)
        matches = static_symbol_matches(text, re.escape(raw), starts, getter)
        if len(matches) != 1:
            raise RuntimeError(f"could not hook {name} getter {getter}")
        edits.append((matches[0].start(), matches[0].end(), wrapped))
        declarations.append(declaration)
        expected.append((name, getter, wrapped, declaration))
    edits.append((include_end, include_end, "".join(declarations)))
    result = native.packer.replace_spans(text, edits)
    view = native.installed_hook_view(result)
    for name, getter, wrapped, declaration in expected:
        native.verify_installed_getter(result, name, getter, wrapped, declaration, _view=view, scoped=True)
    return result


def trace_getters(original, units, sources, index):
    public = [(name, name, (ENTRY,)) for name in LOOKUP]
    private = []
    for name, (owner, _) in HOOKS.items():
        source_name, is_private = PHASE_SOURCES.get(name, (name, False))
        (private if is_private else public).append((name, source_name, (owner,)))
    getters = scoped_host_export_getters(original, units, units, ENTRY, sources, public, export_index=index)
    if private:
        getters.update(scoped_host_export_getters(original, units, units, ENTRY, sources, private,
                                                  export_index=index, private_getters=True))
    missing = (HOOKS.keys() | set(LOOKUP)) - getters.keys()
    if missing:
        raise RuntimeError(f"missing conversion trace bindings: {', '.join(sorted(missing))}")
    if len(set(getters.values())) != len(getters):
        raise RuntimeError("aliased conversion trace bindings")
    return getters


def instrument(text, units, sources):
    index = ScopedExportIndex()
    # Stock host aliases share getters with the original exports.
    original = current_native_scoped_original(text, units, units, ENTRY, sources, export_index=index)
    getters = trace_getters(original, units, sources, index)
    tables = index.tables_for(text, "")
    indices = {name: tables.labels[name] for name in LOOKUP}
    if any(tables.getters[indices[name]] != getters[name] for name in LOOKUP):
        raise RuntimeError("installed conversion trace exports differ from their source bindings")

    hooks = {}
    for name, (owner, wrapper) in HOOKS.items():
        hooks[name] = {"owner": owner, "getter": getters[name], "wrapper": wrapper}
        if name in PHASE_HOOKS_V4:
            hooks[name]["arity"] = PHASE_HOOKS_V4[name][1]
    text = hook_getters(text, getters)
    lookup = {name: getters[name] for name in LOOKUP}
    lookup["trace_oracle"] = lookup["trace_reference"]
    return text, hooks, lookup, indices


def lookup_source(indices):
    return f"""#include "ouro_rt.h"
#include <string.h>

ouro_v *ouro_export_value(int index);

ouro_v *ouro_trace_lookup(const char *name)
{{
	if (name == NULL)
		return NULL;
	if (strcmp(name, "trace_candidate") == 0)
		return ouro_export_value({indices["trace_candidate"]});
	if (strcmp(name, "trace_reference") == 0 || strcmp(name, "trace_oracle") == 0)
		return ouro_export_value({indices["trace_reference"]});
	return NULL;
}}
"""


def prepare_shards(out, generated, generated_sha256, cfg):
    directory = generated.parent / "shards"
    sources, plan = build.GCS.materialize_generated_c_shards(
        frontend_c=None, backend_c=generated, out_dir=directory, label_prefix="conversion-trace",
        cache_enabled=cfg.get_bool("cache_enabled"), backend_group_size=native.SHARD_GROUP_SIZE,
        backend_export_suffix="", report_path=generated.parent / "generated-c-shards-report.json")
    current = build.GCS.read_normalized_source_digest(generated, expected_raw_sha256=generated_sha256)
    if plan["sources"] != {"backend": current}:
        raise RuntimeError(f"{generated}: generated C differs from the shard plan")
    manifest = directory / "generated-c-shards.manifest.json"
    evidence = {
        "generated_path": generated.relative_to(out).as_posix(),
        "generated_sha256": generated_sha256,
        "shard_manifest_path": manifest.relative_to(out).as_posix(),
        "shard_manifest_sha256": sha256_file(manifest),
    }
    return sources, evidence, plan


def verify_shards(out, evidence, plan):
    path = out / evidence["shard_manifest_path"]
    manifest = native.read_current_shard_manifest(path, evidence["shard_manifest_sha256"])
    valid, reason = build.GCS.manifest_valid(
        manifest, generator_hash=plan["generator_hash"], source_digests=plan["sources"], plan_meta=plan["shards"])
    if not valid:
        raise RuntimeError(f"{path}: generated C shard validation failed ({reason})")


def verify_compiled_shards(name, result, plan):
    planned = {ROOT / row["path"]: row for row in plan["shards"]}
    keys = {path: build.path_key(path, resolved_root=ROOT) for path in planned}
    compiled = {row["label"]: row for row in result["sources"]}
    for path, shard in planned.items():
        if not shard["compile"]:
            continue
        record = compiled.get(shard["label"], {})
        if record.get("source") != keys[path]:
            raise RuntimeError(f"{name}: compiled source differs from the planned shard ({path})")
        stamp = read_json_object(ROOT / record["cmdhash"])
        dependencies = stamp.get("dependencies")
        if (stamp.get("kind") != "ouro.c-object.v2" or stamp.get("source") != keys[path]
                or stamp.get("object_sha256") != record["object_sha256"] or not isinstance(dependencies, dict)):
            raise RuntimeError(f"{name}: invalid C build stamp for generated shard ({path})")
        for dependency in (path, *(path.parent / relative for relative in shard["deps"])):
            if dependency not in planned or dependencies.get(keys[dependency]) != planned[dependency]["sha256"]:
                raise RuntimeError(f"{name}: compiled shard dependency differs from the plan ({dependency})")


def build_trace(args, cfg, compiler, out, config_path):
    receipt = out / RECEIPT
    write_json_atomic(receipt, {"kind": KIND, "status": "running"})
    parse_bytes = cached_import_parser()
    units, sources, inputs = snapshot(compiler, args.fuel, cfg, config_path, parse_bytes)
    work = out / "build"
    baseline = work / "baseline" / "tool.gen.c"
    instrumented = work / "instrumented" / "tool.gen.c"
    baseline.parent.mkdir(parents=True, exist_ok=True)
    print(f"CONVERSION_TRACE_BUILD: emit {ENTRY}", flush=True)
    native.emit(compiler, units, args.fuel, baseline, parse_bytes=parse_bytes)
    emitted_sha256 = sha256_file(baseline)
    text, hooks, lookup, indices = instrument(baseline.read_text(encoding="utf-8"), units, sources)
    instrumented_bytes = text.encode("utf-8", errors="surrogateescape")
    instrumented_sha256 = sha256_bytes(instrumented_bytes)
    build.GCS.write_bytes_if_changed(instrumented, instrumented_bytes)
    del text, instrumented_bytes
    lookup_path = instrumented.parent / "trace_lookup.c"
    build.GCS.write_text_if_changed(lookup_path, lookup_source(indices))
    lookup_sha256 = sha256_file(lookup_path)
    baseline_shards, baseline_evidence, baseline_plan = prepare_shards(out, baseline, emitted_sha256, cfg)
    instrumented_shards, instrumented_evidence, instrumented_plan = prepare_shards(
        out, instrumented, instrumented_sha256, cfg)
    runtime = [(name, ROOT / name) for name in native.RUNTIME if name != PROGRAM_MAIN]
    program = (PROGRAM_MAIN, ROOT / PROGRAM_MAIN)
    observer = [*((name, ROOT / name) for name in OBSERVER), ("trace_lookup.c", lookup_path)]
    variants = [
        ("baseline", [*baseline_shards, *runtime, program], baseline_evidence, baseline_plan),
        ("instrumented", [*instrumented_shards, *runtime, *observer, (TRACE_MAIN, ROOT / TRACE_MAIN)],
         instrumented_evidence, instrumented_plan),
        ("replay", [*instrumented_shards, *runtime, *observer, (REPLAY, ROOT / REPLAY)],
         instrumented_evidence, instrumented_plan),
    ]
    suffix = ".exe" if os.name == "nt" else ""
    binaries = {}
    for name, c_sources, evidence, plan in variants:
        verify_shards(out, evidence, plan)
        file_name = name + suffix
        result = build.build_c_executable(
            cfg, name="conversion-trace", sources=c_sources, output=work / "bin" / file_name, object_dir=work / "objects",
            include_dirs=[ROOT / name for name in INCLUDES], extra_cflags=native.EXTRA_CFLAGS, jobs=inputs["jobs"],
            link_libraries=native.LOOPBACK_LIBRARIES,
            report_path=work / f"{name}.c-build.json")
        verify_compiled_shards(name, result, plan)
        binaries[name] = {**evidence, "path": file_name, "sha256": result["link"]["output_sha256"]}

    if snapshot(compiler, args.fuel, cfg, config_path, parse_bytes)[2] != inputs:
        raise RuntimeError("conversion trace inputs changed during the build")
    if (sha256_file(lookup_path) != lookup_sha256
            or any(sha256_file(out / evidence["generated_path"]) != evidence["generated_sha256"]
                   for evidence in (baseline_evidence, instrumented_evidence))):
        raise RuntimeError("conversion trace generated inputs changed during the build")
    verify_shards(out, baseline_evidence, baseline_plan)
    verify_shards(out, instrumented_evidence, instrumented_plan)
    for binary in binaries.values():
        path = binary["path"]
        native.publish(work / "bin" / path, out / path)
        if sha256_file(out / path) != binary["sha256"]:
            raise RuntimeError(f"conversion trace published binary changed: {path}")
    write_json_atomic(receipt, {
        "kind": KIND,
        "status": "pass",
        "capture_coverage": "ouro.conversion-capture-coverage.v1",
        "phase_profile": PHASE_PROFILE_V4,
        "observer_entry": TRACE_MAIN,
        "inputs": inputs,
        "inputs_sha256": hash_json(inputs),
        "emitted_sha256": emitted_sha256,
        "hooks": hooks,
        "lookup": lookup,
        "lookup_source_sha256": lookup_sha256,
        "binaries": binaries,
    })
    return receipt


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler", type=Path, required=True, help="existing host Ouro compiler")
    parser.add_argument("--out", type=Path, required=True, help="directory for the trace experiment")
    parser.add_argument("--fuel", type=int, default=16000, help="Ouro fuel for emitting the experiment")
    build.add_common(parser)
    args = parser.parse_args(argv)
    if args.fuel < 1:
        parser.error("--fuel must be positive")
    compiler = args.compiler.resolve()
    if os.name == "nt" and not compiler.is_file() and compiler.suffix != ".exe":
        compiler = compiler.with_name(compiler.name + ".exe")
    if not frontend.ouro1_usable(compiler):
        parser.error(f"--compiler is unavailable: {compiler}")
    out = args.out.resolve()
    config_path = (ROOT / (args.config or "Ouro.seal")).resolve()
    if args.cache_dir is None and args.config is None and not os.environ.get("OURO_CACHE_DIR"):
        args.cache_dir = str(out / "cache")
    try:
        cfg = build.load_config(args)
        configure_native_stack()
        with build.cache_access(out, exclusive=True, lock_suffix=".conversion-trace-lock"):
            try:
                receipt = build_trace(args, cfg, compiler, out, config_path)
            except (*BUILD_ERRORS, SystemExit) as error:
                write_json_atomic(out / RECEIPT, {"kind": KIND, "status": "failed", "error": str(error)})
                raise
    except BUILD_ERRORS as error:
        print(f"CONVERSION_TRACE_BUILD: FAIL {error}", file=sys.stderr)
        return 1
    print(f"CONVERSION_TRACE_BUILD: OK {receipt}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
