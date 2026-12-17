#!/usr/bin/env python3
"""CON-BIO-06. Publish local fixtures and verify them with Ouro and R."""
import argparse
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[5] / "scripts"))
from ourosmith.limits import run_limited_bytes
from repo_support import read_json_object, sha256_bytes, sha256_file

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[4]
HEADER = b"file,condition,type,number of lanes,total number of reads,exon counts"
OUTPUT_HEADER = b'"sample_id","file","condition","type","number of lanes","total number of reads","exon counts"\n'
SAMPLES = HEADER + b'\r\nafb,"t,one",single,1,2,3\r\nbfb,c,"paired ""end""",,5,6'
ALIASES = b"file\tsample_id\nbfb\tb\nafb\ta\n"
REVERSED = b"gene_id\tb\ta\nr1\t007\t2\nr2\t0\t3\n"
RELATION = b"RelationRechecked"
BYTES = b"BytesMatched"


def expected(a, b):
    return {
        "counts.tsv": f"gene_id\t{a}\t{b}\nr1\t2\t7\nr2\t3\t0\n".encode(),
        "samples.csv": OUTPUT_HEADER + (f'"{a}","afb","t,one","single","1","2","3"\n'
                                        f'"{b}","bfb","c","paired ""end""","","5","6"\n').encode(),
        "summary.tsv": f"sample_id\ttotal\tnonzero\n{a}\t5\t2\n{b}\t7\t1\n".encode(),
    }


def contents(folder):
    return {p.relative_to(folder).as_posix(): p.read_bytes() if p.is_file() else None for p in folder.rglob("*")}


def exercise(args, work):
    exe, rscript = args.exe.resolve(strict=True), args.rscript.resolve(strict=True)
    env = {**os.environ, "TEMP": str(work), "TMP": str(work), "TMPDIR": str(work)}

    def run(phase, command, codes=(0,), full=False):
        timeout = args.timeout if full else min(180, args.timeout)
        result = run_limited_bytes(command, cwd=work, env=env, timeout_s=timeout, memory_mb=args.memory_mib)
        output = result.stdout + result.stderr
        if (result.status != "ok" or result.returncode not in codes
                or (result.returncode and (RELATION in output or BYTES in output))):
            raise ValueError(f"{phase} {result.status} exit={result.returncode} {output[-1500:]!r}")
        return result

    def verify(folder, identity, level=RELATION, *, reject=None, dimensions=(2, 2), full=False):
        before = None if full else contents(folder)
        ouro = run(f"Ouro {folder.name}", [exe, "--verify", folder, identity], (2,) if reject else (0,), full)
        if ouro.stdout != (b"" if reject else level + b"\n"):
            raise ValueError(f"Ouro {folder.name} unexpected output {ouro.stdout!r}")
        if reject and ouro.stderr.split(maxsplit=1)[:1] != [reject[0]]:
            raise ValueError(f"Ouro {folder.name} expected {reject[0]!r}, got {ouro.stderr[-1500:]!r}")
        if not full and contents(folder) != before:
            raise ValueError(f"Ouro changed {folder.name} during verification")
        command = [rscript, "--vanilla", HERE / "read.R", folder, identity]
        if full:
            command.append("--pasilla")
        reader = run(f"R {folder.name}", command, range(1, 125) if reject else (0,), full)
        if reject and reject[1] not in reader.stderr:
            raise ValueError(f"R {folder.name} expected {reject[1]!r}, got {reader.stderr[-1500:]!r}")
        if not reject and reader.stdout.split() != [level, identity.encode(), *(str(n).encode() for n in dimensions)]:
            raise ValueError(f"R {folder.name} unexpected output {reader.stdout!r}")
        if not full and contents(folder) != before:
            raise ValueError(f"R changed {folder.name} during verification")
        print(f"PASS {folder.name} Ouro and R {'rejected' if reject else level.decode()}", flush=True)

    single = {"counts.tsv": b"gene_id\tx\ng\t0\n", "samples.csv": OUTPUT_HEADER + b'"x","x","t","s","","",""\n',
              "summary.tsv": b"sample_id\ttotal\tnonzero\nx\t0\t0\n"}
    direct, mapped = expected("afb", "bfb"), expected("a", "b")
    inputs = {"one.tsv": single["counts.tsv"], "one.csv": HEADER + b"\nx,t,s,,,\n",
              "exact.tsv": direct["counts.tsv"], "reverse.tsv": REVERSED,
              "samples.csv": SAMPLES, "aliases.tsv": ALIASES}
    for name, data in inputs.items():
        (work / name).write_bytes(data)

    def publish(run_id, policy, counts, aliases, folder, code=0, error=None, *, samples="samples.csv", tables=None):
        command = [exe, "check-pair", policy, run_id, counts, samples, aliases, folder]
        before = contents(folder) if folder.is_dir() else None
        result = run(run_id, command, (code,))
        if error:
            if result.stdout or result.stderr.split(maxsplit=1)[:1] != [error]:
                raise ValueError(f"{run_id} expected {error!r}, got {result.stdout!r} {result.stderr!r}")
            if (before is None and folder.exists()) or (before is not None and contents(folder) != before):
                raise ValueError(f"{run_id} created or changed the publication")
            print(f"PASS {run_id} {error.decode()}")
            return None
        if result.stderr or not re.fullmatch(rb"[0-9a-f]{64}\n", result.stdout):
            raise ValueError(f"{run_id} invalid response {result.stdout!r} {result.stderr!r}")
        identity = result.stdout.decode().strip()
        doc = read_json_object(folder / "manifest.json")
        recipe = doc.get("recipe")
        if (doc.get("manifest_id") != identity or doc.get("run_id") != run_id
                or not isinstance(recipe, dict) or recipe.get("policy") != policy):
            raise ValueError(f"{run_id} manifest does not match the invocation")
        sources = [inputs[counts], inputs[samples]] + ([inputs[aliases]] if aliases != "-" else [])
        files = {f"sources/{sha256_bytes(data)}": data for data in sources}
        files["sources"] = None
        files.update(tables)
        files["manifest.json"] = (folder / "manifest.json").read_bytes()
        actual = contents(folder)
        if actual != files:
            errors = sorted(name for name in actual.keys() | files.keys()
                            if name not in files or name not in actual or files[name] != actual[name])
            raise ValueError(f"{run_id} unexpected files or contents {errors}")
        dimensions = (tables["counts.tsv"].count(b"\n") - 1, tables["summary.tsv"].count(b"\n") - 1)
        verify(folder, identity, dimensions=dimensions)
        return identity

    publish("one", "strict", "one.tsv", "-", work / "one", samples="one.csv", tables=single)
    exact_id = publish("exact", "strict", "exact.tsv", "-", work / "exact", tables=direct)
    bundle = work / "mapped"
    identity = publish("mapped", "reorder", "reverse.tsv", "aliases.tsv", bundle, tables=mapped)
    publish("overwrite", "strict", "exact.tsv", "-", bundle, 3, b"E_CREATE")
    publish("unreadable", "strict", "absent.tsv", "-", work / "unreadable", 3, b"E_READ")
    publish("missing", "reorder", "reverse.tsv", "-", work / "missing", 2, b"E_KEY_SET")
    publish("order", "strict", "reverse.tsv", "aliases.tsv", work / "order", 2, b"E_ORDER")

    verify(shutil.copytree(bundle, work / "wrong-id"), exact_id, reject=(b"E_MANIFEST_ID", b"Unexpected manifest_id"))
    for name, token in (("counts.tsv", b"7\n"), ("samples.csv", b"t,one"),
                        ("summary.tsv", b"5\t2"), ("manifest.json", identity.encode())):
        copy = shutil.copytree(bundle, work / f"changed-{name}")
        data = bytearray((copy / name).read_bytes())
        index = data.index(token)
        data[index] = ord("8") if data[index] == ord("9") else ord("9")
        (copy / name).write_bytes(data)
        problem = (b"E_MANIFEST", b"Invalid manifest_id") if name == "manifest.json" else (b"E_DIGEST", b"E_DIGEST")
        verify(copy, identity, reject=problem)
    partial = shutil.copytree(bundle, work / "partial", ignore=shutil.ignore_patterns("manifest.json"))
    verify(partial, identity, reject=(b"E_MANIFEST", b"Invalid bundle files"))
    truncated = shutil.copytree(bundle, work / "truncated")
    manifest = truncated / "manifest.json"
    manifest.write_bytes(manifest.read_bytes()[:-1])
    verify(truncated, identity, reject=(b"E_MANIFEST", b"Invalid manifest JSON"))
    extra = shutil.copytree(bundle, work / "extra")
    (extra / "extra.tsv").write_bytes(b"extra\n")
    verify(extra, identity, reject=(b"E_MANIFEST", b"Invalid bundle files"))
    detached = shutil.copytree(bundle, work / "no-sources", ignore=shutil.ignore_patterns("sources"))
    verify(detached, identity, BYTES)
    malformed = shutil.copytree(detached, work / "sources-file")
    (malformed / "sources").write_bytes(b"file")
    verify(malformed, identity, reject=(b"E_MANIFEST", b"Invalid directory"))
    missing = shutil.copytree(bundle, work / "no-counts", ignore=shutil.ignore_patterns(sha256_bytes(REVERSED)))
    verify(missing, identity, BYTES)
    damaged = shutil.copytree(missing, work / "damaged-samples")
    (damaged / "sources" / sha256_bytes(SAMPLES)).write_bytes(SAMPLES.replace(b"t,one", b"x,one"))
    verify(damaged, identity, reject=(b"E_DIGEST", b"E_DIGEST samples"))
    if any((work / name).read_bytes() != data for name, data in inputs.items()):
        raise ValueError("source inputs changed")

    if args.pasilla:
        folder = args.pasilla.resolve(strict=True)
        pins = read_json_object(HERE.parent / "01/manifest.json")
        sources = {f"sources/{pin['sha256']}": pin for pin in pins["inputs"].values()}
        for name, pin in (sources | pins["outputs"]).items():
            path = folder / name
            if path.stat().st_size != pin["bytes"] or sha256_file(path) != pin["sha256"]:
                raise ValueError(f"{path} differs from CON-BIO-01")
        verify(folder, args.expected_id, dimensions=(pins["expected"]["genes"], pins["expected"]["samples"]), full=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path, required=True)
    parser.add_argument("--rscript", type=Path, required=True)
    parser.add_argument("--pasilla", type=Path, help="already published pasilla directory")
    parser.add_argument("--expected-id", help="trusted manifest ID for --pasilla")
    parser.add_argument("--timeout", type=int, default=3600, help="seconds per process, capped at 180 for small cases")
    parser.add_argument("--memory-mib", type=int, default=1024, help="memory limit per reader or writer process")
    args = parser.parse_args()
    if args.timeout <= 0 or args.memory_mib <= 0:
        parser.error("--timeout and --memory-mib must be positive")
    if (args.pasilla is None) != (args.expected_id is None) or (
            args.pasilla and not re.fullmatch(r"[0-9a-f]{64}", args.expected_id)):
        parser.error("--pasilla requires --expected-id with 64 lowercase hexadecimal digits")
    try:
        output = ROOT / "_build/bio/06"
        output.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=output) as temp:
            exercise(args, Path(temp))
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"FAIL CON-BIO-06 {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
