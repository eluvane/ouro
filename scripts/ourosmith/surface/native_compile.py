"""Compile each surface sample with verified reusable runtime objects."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import uuid
from contextlib import nullcontext
from dataclasses import replace

ROOT = Path(__file__).resolve().parents[3]


def build_native(args: argparse.Namespace, *, opt_level: str = "O1") -> dict:
    import ouro_build as build
    from repo_support import sha256_file, write_json_atomic

    cfg = build.load_config(argparse.Namespace(
        cc=args.cc, profile="dev", opt_level=opt_level, reproducible=False,
        cache_enabled=args.cache, ccache="disabled", verbosity="quiet", jobs=1))
    cc, location = build.locate_cc(cfg)
    identity = json.loads(build.compiler_id(cc, location=location or str(Path(cc).resolve())))
    compiler_path = Path(identity["path"]).resolve()
    identity["executable_sha256"] = sha256_file(compiler_path)
    sources = [ROOT / "runtime/ouro_rt.c", ROOT / "runtime/ouro_io.c", args.main.resolve()]
    tracked = {*sources, compiler_path, args.generated.resolve(), *(ROOT / "runtime").glob("*.h")}
    input_digests = {str(path): sha256_file(path) for path in sorted(tracked)}
    if input_digests[str(compiler_path)] != identity["executable_sha256"]:
        raise ValueError("surface C compiler changed during preparation")
    cc_id = json.dumps(identity, sort_keys=True)
    object_dir = args.object_dir if args.cache else args.object_dir / uuid.uuid4().hex
    profile_flags = build.profile_cflags(cfg)
    runtime_flags = (*build.object_profile_cflags(profile_flags, identity["version"]),
                     "-Werror=implicit-function-declaration", f"-I{ROOT / 'runtime'}")
    objects = []
    reports = []
    # Publish each runtime object, depfile and receipt under one cache lock.
    with build.cache_access(object_dir, exclusive=True) if args.cache else nullcontext():
        for source in sources:
            obj, report = build.compile_c_object(
                cfg, cc, cc_id, "smith-surface-runtime", source, build.path_key(source), runtime_flags, object_dir)
            objects.append(obj)
            reports.append(report)
    stack = ["-Wl,--stack,134217728"] if os.name == "nt" else []
    generated_flags = profile_flags
    if getattr(args, "no_optimize_generated", False):
        generated_flags = build.profile_cflags(replace(cfg, values={**cfg.values, "opt_level": "O0"}))
    command = [*build.cc_invocation(cc), *generated_flags,
               "-Werror=implicit-function-declaration", *stack,
               "-I", str(ROOT / "runtime"), "-o", str(args.output),
               str(args.generated), *map(str, objects)]
    compile_result = subprocess.run(command, check=False)
    if compile_result.returncode != 0:
        raise SystemExit(compile_result.returncode)
    current_digests = {str(path): sha256_file(path) for path in sorted(tracked)}
    if input_digests != current_digests:
        raise ValueError("surface native input changed during compilation")
    if any(sha256_file(obj) != report["object_sha256"] for obj, report in zip(objects, reports, strict=True)):
        raise ValueError("surface runtime object changed during linking")
    result = {"kind": "ouro.smith-native-build.v1", "compiler_id": identity,
              "command": command, "inputs": input_digests, "runtime": reports,
              "output_sha256": sha256_file(args.output)}
    write_json_atomic(args.report, result)
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("generated", type=Path)
    for name in ("main", "output", "object-dir", "report"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--cc", required=True)
    parser.add_argument("--opt-level", choices=("O1", "O2"), default="O1")
    parser.add_argument("--no-optimize-generated", action="store_true", help="compile the generated C at -O0")
    parser.add_argument("--no-cache", dest="cache", action="store_false", default=True)
    args = parser.parse_args()
    try:
        build_native(args, opt_level=args.opt_level)
    except (OSError, ValueError) as error:
        print(f"SURFACE_NATIVE_COMPILE: FAIL {args.generated}: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    raise SystemExit(main())
