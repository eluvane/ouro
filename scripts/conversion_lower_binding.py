#!/usr/bin/env python3
"""Bind the constructor lookup experiment to a flat frontend emission."""

from dataclasses import asdict

import frontend_regen as frontend
import pack_frontend as packer
from native_tool_build import _named_getter_parts, hook_named_getter
from repo_support import decode_source_text, sha256_bytes
from scoped_host_export_consumers import current_native_scoped_original
from scoped_host_exports import ScopedExportIndex, scoped_host_export_getters
from selfhost_module_cache import collect_units, quoted_import_targets

NAME = "lookup_ctor"
OWNER = "compiler/lower_env.ouro"
WRAPPER = "ouro_wrap_lower_ctor_lookup"
RUNTIME = "runtime/frontend_link.c"
ROUTES = ((NAME, NAME, (OWNER,)), ("ctor_nameId", "ctor_nameId", (OWNER,)),
          ("eqNat", "eqNat", ("compiler/base.ouro",)))
PRIMITIVE_SHAPES = tuple(row for row in packer.MODULE_LOOKUP_SOURCE_SHAPES
                         if row[2] in {"eqNat", "Nat", "Bool", "List", "Maybe"})


def _check_sources(units, entry, sources):
    def imports(path):
        if path not in sources:
            raise RuntimeError(f"missing constructor lookup import {path}")
        return quoted_import_targets(sources[path], path)

    canonical = collect_units(entry, imports=imports, normalize=lambda path: path.replace("\\", "/"))
    if tuple(canonical) != units or set(sources) != set(canonical):
        raise RuntimeError("constructor lookup source closure or order differs")

    shape_paths = dict.fromkeys(path for path, _, _ in frontend.LOWER_CTOR_LOOKUP_SOURCE_SHAPES)
    primitive_paths = dict.fromkeys(path for path, _, _, _ in PRIMITIVE_SHAPES)
    digests = {"frontend_runtime": frontend.digest(frontend.ROOT / RUNTIME)}
    for path in (*shape_paths, *primitive_paths):
        source = frontend.ROOT / path
        data = source.read_bytes()
        if decode_source_text(data) != sources.get(path):
            raise RuntimeError(f"{path}: constructor lookup source differs from the captured input")
        digests[path] = frontend.FileDigest(frontend.rel(source), sha256_bytes(data), len(data))

    contract = frontend.lower_ctor_lookup_contract(digests)
    if not contract["capability"]:
        raise RuntimeError("flat frontend runtime lacks the constructor lookup wrapper")
    packer.require_source_shapes(sources, PRIMITIVE_SHAPES, "constructor lookup")
    return {**contract, "primitive_sources": [asdict(digests[path]) for path in primitive_paths]}


def _check_curry(text, getters):
    index = packer.StaticSymbolIndex(text)
    gid = getters[NAME][len("ouro_g"):]
    first = f"ouro_f{gid}_"
    second = f"ouro_f0_{gid}_"
    cons = f"ouro_f0_2_0_0_{gid}_"
    eq_nat = getters["eqNat"]
    ctor_name = getters["ctor_nameId"]
    bodies = {
        first: f"ouro_fix({second},env)",
        second: (
            f"ouro_case(ouro_get(env,0),2,(ouro_v *[]){{ouro_thunk(ouro_t1_0_0_{gid}_,env),"
            f"ouro_clos(ouro_f2_0_0_{gid}_,env)}})"
        ),
        cons: (
            f"ouro_case(ouro_app(ouro_app({eq_nat}(),ouro_app({ctor_name}(),ouro_get(env,1))),"
            f"ouro_get(env,4)),2,(ouro_v *[]){{ouro_thunk(ouro_t1_0_0_2_0_0_{gid}_,env),"
            f"ouro_thunk(ouro_t2_0_0_2_0_0_{gid}_,env)}})"
        ),
    }
    for symbol, body in bodies.items():
        definition = (f"static ouro_v *{symbol}(ouro_env *env0,ouro_v *arg){{"
                      f"ouro_env *env=ouro_cons(arg,env0);(void)env;return {body};}}")
        starts = index.starts.get(symbol, ())
        if index.definition_counts[symbol] != 1 or not any(text.startswith(definition, start) for start in starts):
            raise RuntimeError(f"invalid flat {NAME} curry or list step {symbol}")


def lower_ctor_treatment(text, units, entry, sources):
    units = tuple(units)
    if WRAPPER in text:
        raise RuntimeError(f"flat {NAME} is already wrapped")
    if text.count('#include "ouro_rt.h"\n') != 1:
        raise RuntimeError(f"invalid runtime include for flat {NAME}")
    contract = _check_sources(units, entry, sources)

    index = ScopedExportIndex()
    original = current_native_scoped_original(text, units, units, entry, sources, export_index=index)
    getters = scoped_host_export_getters(original, units, units, entry, sources, ROUTES, export_index=index)
    if getters.keys() != {alias for alias, _, _ in ROUTES}:
        raise RuntimeError(f"missing flat {NAME} bindings")
    getter = getters[NAME]
    labels = index.tables_for(original, "").labels
    qualified = f"_ouro_m_{units.index(OWNER)}_{NAME}"
    label = qualified if qualified in labels else NAME
    _check_curry(text, getters)

    raw, wrapped, declaration = _named_getter_parts(getter, WRAPPER)
    if text.count(raw) != 1:
        raise RuntimeError(f"invalid raw flat {NAME} getter {getter}")
    output = hook_named_getter(text, NAME, WRAPPER, scoped_getter=getter)
    hook_named_getter(output, NAME, WRAPPER, scoped_getter=getter, installed=True)
    if output.replace(wrapped, raw, 1).replace(declaration, "", 1) != text:
        raise RuntimeError(f"flat {NAME} treatment changed other generated C")

    evidence = {"owner": OWNER, "name": NAME, "getter": getter, "export": label, "export_index": labels[label],
                "export_table": "flat", "wrapper": WRAPPER, "dependencies": {key: getters[key]
                for key in ("ctor_nameId", "eqNat")}, "source_contract": contract}
    return output, evidence
