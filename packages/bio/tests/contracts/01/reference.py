#!/usr/bin/env python3
"""Reproduce the pinned pasilla tables without writing any files."""

import argparse
import csv
import hashlib
import io
import json
import sys
from collections import Counter
from itertools import permutations
from pathlib import Path

HERE = Path(__file__).resolve().parent
COUNTS = "pasilla_gene_counts.tsv"
SAMPLES = "pasilla_sample_annotation.csv"
ALIASES = "aliases.tsv"
MARKER = "FBgn0000008"


def require(label, actual, expected):
    if actual != expected:
        raise ValueError(f"{label} expected {expected!r}, got {actual!r}")


def unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate key {key!r}")
        result[key] = value
    return result


def fingerprint(data):
    return {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}


def pin_error(data, pin):
    return None if fingerprint(data) == pin else "E_DIGEST"


def read_bounded(path, size):
    with path.open("rb") as stream:
        return stream.read(size + 1)


def match(source, target, *, reorder=False):
    if len(set(target)) != len(target) or Counter(source) != Counter(target):
        return {"code": "E_KEY_SET"}
    order = [source.index(key) for key in target]
    if not reorder:
        for i, j in enumerate(order):
            if i != j:
                return {"code": "E_ORDER", "index0": i, "expected": target[i],
                        "actual": source[i], "permutation0": order}
    return {"permutation0": order}


def check_orders(source, marker, target, groups, expected):
    errors = Counter()
    exact = 0
    for pairs in permutations(zip(source, marker, strict=True)):
        keys, values = zip(*pairs, strict=True)
        order = match(keys, target, reorder=True)["permutation0"]
        require(f"{MARKER} for {keys}", [values[i] for i in order], expected)
        wrong = sum(groups[k] != groups[t] for k, t in zip(keys, target, strict=True))
        errors[str(wrong)] += 1
        exact += list(keys) == target
    return {"permutations": sum(errors.values()), "exact_matches": exact,
            "wrong_conditions": dict(errors)}


def parse(data, delimiter="\t"):
    return csv.reader(io.StringIO(data.decode("ascii")), delimiter=delimiter, strict=True)


def table(header, rows, *, comma=False):
    stream = io.StringIO()
    writer = csv.writer(stream, delimiter="," if comma else "\t", lineterminator="\n",
                        quoting=csv.QUOTE_ALL if comma else csv.QUOTE_NONE)
    writer.writerow(header)
    writer.writerows(rows)
    return stream.getvalue().encode("ascii")


def transform(inputs, expected_marker):
    header, *rows = parse(inputs[COUNTS])
    source = header[1:]
    fields, *samples = parse(inputs[SAMPLES], ",")
    files = [row[0] for row in samples]
    alias_header, *pairs = parse(inputs[ALIASES])
    require(ALIASES, alias_header, ["file", "sample_id"])
    aliases = unique(pairs)
    require("alias keys", list(aliases), files)
    target = [aliases[key] for key in files]
    groups = {key: row[1] for key, row in zip(target, samples, strict=True)}
    plan = match(source, target, reorder=True)
    if "code" in plan:
        raise ValueError(f"aliases {plan['code']}")
    genes, *columns = zip(*rows, strict=True)
    require("unique genes", len(set(genes)), len(genes))
    raw = [tuple(map(int, column)) for column in columns]
    aligned = [raw[i] for i in plan["permutation0"]]
    totals = list(map(sum, aligned))
    nonzero = [len(c) - c.count(0) for c in aligned]
    index = genes.index(MARKER)
    marker = [c[index] for c in raw]
    treated = [i for i, key in enumerate(target) if groups[key] == "treated"]
    stats = {
        "no_map": match(source, files),
        "strict": match(source, target),
        **plan,
        "genes": len(genes),
        "samples": len(target),
        "sample_ids": target,
        "totals": totals,
        "nonzero": nonzero,
        "total": sum(totals),
        "zero_cells": len(genes) * len(target) - sum(nonzero),
        "zero_rows": sum(not any(row) for row in zip(*raw, strict=True)),
        "maximum": max(map(max, raw)),
        MARKER: [c[index] for c in aligned],
        "treated": sum(totals[i] for i in treated),
        "positional_treated": sum(sum(raw[i]) for i in treated),
        **check_orders(source, marker, target, groups, expected_marker),
    }
    metadata = ([key, *row] for key, row in zip(target, samples, strict=True))
    outputs = {
        "counts.tsv": table(["gene_id", *target], zip(genes, *aligned, strict=True)),
        "samples.csv": table(["sample_id", *fields], metadata, comma=True),
        "summary.tsv": table(["sample_id", "total", "nonzero"],
                             zip(target, totals, nonzero, strict=True)),
    }
    return stats, outputs


def check_pandas(inputs, stats, outputs):
    import pandas as pd

    def read(name):
        return pd.read_csv(io.BytesIO(inputs[name]), sep="," if name == SAMPLES else "\t",
                           dtype=str, na_filter=False, keep_default_na=False, encoding="ascii")

    counts = read(COUNTS)
    raw = counts.set_index(counts.columns[0]).rename_axis("gene_id")
    samples = read(SAMPLES)
    files = pd.Index(samples["file"])
    aliases = read(ALIASES).set_index("file")["sample_id"]
    require("pandas unique genes", raw.index.is_unique, True)
    require("pandas alias keys", aliases.index.is_unique and aliases.index.equals(files), True)
    target = pd.Index(aliases.loc[files], name="sample_id")

    def order(keys, *, reorder=False):
        source = raw.columns
        if (not source.is_unique or not keys.is_unique or len(source) != len(keys)
                or not source.difference(keys).empty):
            return "E_KEY_SET"
        if not reorder and not source.equals(keys):
            return "E_ORDER"
        return source.get_indexer(keys).tolist()

    require("pandas no map", order(files), "E_KEY_SET")
    require("pandas strict", order(target), "E_ORDER")
    require("pandas reorder", order(target, reorder=True), stats["permutation0"])
    raw = raw.astype("int64")
    aligned = raw.loc[:, target]
    totals = aligned.sum()
    nonzero = aligned.ne(0).sum()
    treated = samples["condition"].eq("treated").to_numpy()
    require("pandas totals", totals.tolist(), stats["totals"])
    require("pandas nonzero", nonzero.tolist(), stats["nonzero"])
    require("pandas total", int(totals.sum()), stats["total"])
    require("pandas treated", int(totals[treated].sum()), stats["treated"])
    require("pandas positional treated", int(raw.sum()[treated].sum()), stats["positional_treated"])
    samples.insert(0, "sample_id", target)
    summary = pd.DataFrame({"total": totals, "nonzero": nonzero}).rename_axis("sample_id")
    tables = {"counts.tsv": aligned.reset_index(), "samples.csv": samples, "summary.tsv": summary.reset_index()}
    for name, frame in tables.items():
        comma = name == "samples.csv"
        data = frame.to_csv(index=False, sep="," if comma else "\t", lineterminator="\n",
                            quoting=csv.QUOTE_ALL if comma else csv.QUOTE_NONE).encode("ascii")
        if data != outputs[name]:
            raise ValueError(f"pandas {name} differs from reference, got {fingerprint(data)}")
    return {"version": pd.__version__, "compared": True}


def verify(data_dir: Path, compare: Path | None = None, *, pandas=False) -> dict:
    manifest = json.loads((HERE / "manifest.json").read_text(encoding="utf-8"),
                          object_pairs_hook=unique)
    pins = manifest["inputs"]
    expected = manifest["expected"]
    inputs = {}
    for name in (COUNTS, SAMPLES, ALIASES):
        path = (HERE if name == ALIASES else data_dir) / name
        data = read_bounded(path, pins[name]["bytes"])
        error = pin_error(data, pins[name])
        if error:
            raise ValueError(f"{name} {error} got {fingerprint(data)}")
        inputs[name] = data
    counts = inputs[COUNTS]
    changed = bytes([counts[0] ^ 1]) + counts[1:]
    checks = {
        "same_size_mutation": pin_error(changed, pins[COUNTS]),
        "empty_pinned_input": pin_error(b"", pins[COUNTS]),
    }
    stats, outputs = transform(inputs, expected[MARKER])
    stats.update(checks)
    require("checks", sorted(stats), sorted(expected))
    for name, value in stats.items():
        require(name, value, expected[name])
    output_pins = {name: fingerprint(data) for name, data in outputs.items()}
    require("outputs", output_pins, manifest["outputs"])
    if compare is not None:
        for name, data in outputs.items():
            candidate = read_bounded(compare / name, len(data))
            if candidate != data:
                raise ValueError(f"{name} differs from reference, got {fingerprint(candidate)}")
    result = {"inputs": pins, "outputs": output_pins, "compared": compare is not None, **stats}
    if pandas:
        result["pandas"] = check_pandas(inputs, stats, outputs)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("data_dir", type=Path, help="directory with the two upstream pasilla files")
    parser.add_argument("--compare", type=Path, help="directory with the three candidate tables")
    parser.add_argument("--pandas", action="store_true", help="cross-check axes, sums and output bytes with pandas")
    args = parser.parse_args()
    try:
        result = verify(args.data_dir, args.compare, pandas=args.pandas)
    except (OSError, ValueError, KeyError, csv.Error, ImportError) as exc:
        print(f"pasilla reference failed: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
