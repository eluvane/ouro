# Typechecking bioinformatics fixtures

These compiler fixtures use type indices to distinguish declared input,
output and process states. They exercise type compatibility on local fixture
data. They do not parse scientific files or verify sample identity,
biological assumptions or scientific results.

The separate [count table package](#count-table-package) checks sample
identity and order in two local tables.

## RNA-seq slice

[`hela_rnaseq.ouro`](hela_rnaseq.ouro) distinguishes unchecked and validated
paired-end human FASTQ values. Its output type records an unsorted,
unindexed GRCh38 BAM. The derived artifact retains the declared input
identities and the process record.

## Variant-calling slice

[`variant_calling.ouro`](variant_calling.ouro) distinguishes raw and
filtered GRCh38 VCF values. Its input types record the reference build
and the sort and index states of the BAM.

## Checked states

The [shared types](bio.ouro) distinguish the following states.

| Property | Values represented in the fixtures |
| --- | --- |
| Organism | Human or mouse |
| Genome build | GRCh37, GRCh38 or GRCm39 |
| FASTQ | Single-end or paired-end, unchecked or validated |
| BAM | Sorted or unsorted, indexed or unindexed |
| Expression matrix | Samples or cells by genes, raw or normalized |
| VCF | Raw or filtered |

Negative fixtures cover unchecked reads, mismatched builds, missing indexes,
repeated normalization or filtering, and evidence from a different stage.

## What the examples establish

The [external-tool runner](../scientific/README.md#process-boundary) checks
process outcomes. Its evidence types distinguish stages, but their public
constructors also allow callers to create values directly. See the
[limits on reproducibility](../scientific/README.md#identity-and-reproducibility).

## Run the suite

After [building the toolchain](../../docs/getting_started.md#build-the-bootstrap-toolchain),
run the [sample suite](../../docs/ci.md#validation-matrix) from the repository
root in a POSIX-compatible shell.

```sh
sh scripts/samples_suite.sh
```

The [sample registry](../../tools/test/sample_cases.ouro) includes the shared
modules, two programs with expected stdout in [`hela_rnaseq.golden`](hela_rnaseq.golden)
and [`variant_calling.golden`](variant_calling.golden), and the `bad_*` cases.
Those cases must fail checking with `type mismatch`. Use the
[module checker](../../docs/tooling.md#check-and-evaluate) to check one file
without running a fixture.

## Count table package

The experimental [bio package](../../packages/bio/Ouro.seal) takes a gene
count matrix and a sample annotation table. It returns an aligned matrix,
the annotation rows with resolved IDs, and a summary of total counts and
nonzero rows per sample. It does not interpret biological significance.
The package and its tests use checkout-relative imports.

### Input and alignment contracts

1. **CON-BIO-01** fixes the reference data and expected results in the
   [manifest](../../packages/bio/tests/contracts/01/manifest.json).
   The two upstream files stay outside Git. The [alias map](../../packages/bio/tests/contracts/01/aliases.tsv)
   records each original file key and its target sample ID.
2. **CON-BIO-02** restricts construction of [axes](../../packages/bio/sci/axis.ouro)
   and aligned bundles to their owners. This guarantee assumes clients
   without axioms or untrusted bindings. An ordinary declaration may assume
   an axiom. A static witness that depends on one must fail checking.
3. **CON-BIO-03** binds a role, bytes, length, SHA-256 and profile in a
   [snapshot](../../packages/bio/sci/snapshot.ouro). Call `snapshot_make`
   for each input. To require known bytes, pass that snapshot and a JSON
   receipt to [`manifest_expect`](../../packages/bio/sci/manifest.ouro).
   The receipt has exactly four string fields, `profile` set to
   `ouro.bio.counts.v1`, `role` set to `counts`, `samples` or `aliases`,
   `bytes` in decimal and `sha256` in lowercase hex. Reject duplicate fields.
   The parser consumes the same bytes that the digest covers.
   The [block compressor](../../packages/bio/sci/digest.ouro) uses U32
   operations and the SHA-256 constants and length encoding from
   [std/crypto](../../std/crypto.ouro). The snapshot tests compare it
   with the standard stream on a split binary input and check digests
   on both sides of the padding and block boundaries.
4. **CON-BIO-04** defines the [table syntax](../../packages/bio/sci/table.ouro)
   and [schemas](../../packages/bio/bio/parse.ouro). Use UTF-8 and consistent
   LF or CRLF. The final newline is optional. Reject a BOM, NUL, bare CR,
   empty records and multiline fields. Each input and output fits in
   1,048,576 bytes. Keys are case-sensitive and contain 1 to 128 ASCII
   letters, digits, dots, underscores or hyphens.
5. **CON-BIO-05** uses [`checkPair`](../../packages/bio/bio/counts.ouro)
   with an order policy, two snapshots and an optional map snapshot.
   A plan retains the inputs that produced it. The caller cannot supply a
   second matrix to `alignCounts`. The [renderer](../../packages/bio/bio/qc.ouro)
   returns three strings in memory with LF endings and fully quoted CSV
   fields. It writes no files.

The counts TSV starts with `gene_id` and 1 to 128 unique sample IDs.
Each of the 1 to 32,768 unique gene rows contains one decimal U32 per
sample. The [reducer](../../packages/bio/sci/reduce.ouro) checks U64 sums.
The annotation CSV header must match the six pasilla fields exactly.
Each row needs a unique `file`, a `condition` and a `type`. A supplied
two-column TSV map must have the header `file` and `sample_id` and cover
the entire annotation exactly once with distinct targets.

Without a map, IDs must match exactly. A different key set gives
`E_KEY_SET`. With equal sets, `StrictOrder` rejects a different order with
`E_ORDER`. The error gives the first zero-based position, expected and
actual IDs, and the source index for each target column. `AllowReorder`
applies that permutation in annotation order. Schema, duplicate and range
errors use one-based row and field numbers. Zero denotes a file-level error.

### Reproduce the checks

Run from the checkout root with a prepared toolchain. The [small test
suite](../../packages/bio/tests/contracts_test.ouro) needs no data files.
The [client probes](../../packages/bio/tests/contracts/02/visibility.py)
require a prepared compiler and collector. Each positive client must pass
and its negative partner must fail in the expected phase.

```sh
sh scripts/ouro1.sh build packages/bio/tests/contracts_test.ouro --backend native --out _build/bio/contracts.exe
_build/bio/contracts.exe
python -B packages/bio/tests/contracts/02/visibility.py
python -B packages/bio/tests/contracts/01/examples.py --run-local
```

The local baseline checks six modules, ten type errors and two programs.
It builds the programs with one worker, runs them in a temporary directory
and compares stdout with the tracked golden files. Set `--compiler` and
`--collector` to select prepared tools. The default limits of 2,048 MiB
and 300 seconds apply to each tool invocation, including the combined
build of both programs. Override them with `--memory-mib` and `--timeout`.

To check an existing [sample suite](#run-the-suite) run, replace
`--run-local` with `--suite-log PATH` and supply the complete stdout log.
With neither option the script checks only the registry, golden digests
and three shell fixture modes. It reports the 18 cases as unrun and exits
with status 2. The fixture accepts missing paths in validation mode.

For the full reference, place `pasilla_gene_counts.tsv` and
`pasilla_sample_annotation.csv` from the revision linked in the manifest
in `_build/bio/pasilla/`. The [Python reference](../../packages/bio/tests/contracts/01/reference.py)
checks the input pins, a same-size mutation, all 5,040 permutations of a
control row, seven totals and three output digests. Pass `--compare DIR`
to check an existing set of tables byte for byte. With pandas installed,
add `--pandas` to compare a second parser, the order checks, per-sample
summaries and the bytes of all three tables. Run the independent
[Ouro verifier](../../packages/bio/tests/contracts/05/pasilla.ouro) on
native Windows x86-64 with the bounded file reader.

```sh
python -B packages/bio/tests/contracts/01/reference.py _build/bio/pasilla
sh scripts/ouro1.sh build packages/bio/tests/contracts/05/pasilla.ouro --backend native --out _build/bio/pasilla.exe
_build/bio/pasilla.exe
```

The pinned matrix has 14,599 rows and seven samples. It requires the map
and permission to reorder by `[4, 5, 6, 0, 1, 2, 3]`. The verifier checks
both rejection paths, all 5,040 control-row orders and all three output
pins. A successful reference calculation alone does not establish that
the Ouro verifier passed.

### Publish and read a local bundle

**CON-BIO-06** uses the [native CLI](../../packages/bio/main.ouro) on
Windows x86-64. The parent directory must exist. Use a trusted local
directory with one writer. Give each attempt a fresh run ID in the key
alphabet and a new destination. Pass `strict` or `reorder` as the policy.
Pass `-` in place of the alias path for identical keys.

```sh
sh scripts/ouro1.sh build packages/bio/main.ouro --backend native --out _build/bio/ouro-bio.exe
id=$(_build/bio/ouro-bio.exe check-pair reorder pasilla-01 \
  _build/bio/pasilla/pasilla_gene_counts.tsv \
  _build/bio/pasilla/pasilla_sample_annotation.csv \
  packages/bio/tests/contracts/01/aliases.tsv _build/bio/reference-01) || exit 1
_build/bio/ouro-bio.exe --verify _build/bio/reference-01 "$id"
python -B packages/bio/tests/contracts/01/reference.py _build/bio/pasilla --compare _build/bio/reference-01 --pandas
Rscript --vanilla packages/bio/tests/contracts/06/read.R _build/bio/reference-01 "$id" --pasilla
```

The [writer](../../packages/bio/sci/publish.ouro) validates before it
creates the destination. It stores the input bytes under `sources/<sha256>`,
then writes `counts.tsv`, `samples.csv` and `summary.tsv`. It reads each
file back and compares every byte. It writes and checks `manifest.json`
last. The command prints only the manifest ID on success. Invalid arguments
and data exit with 2. File errors, including an existing destination, exit
with 3. A failed write may leave an incomplete directory. Never reuse
it. After an interrupted run, accept a bundle only after verification.
There is no guarantee of durability across power loss.

Keep the expected ID separately. The [manifest](../../packages/bio/sci/bundle.ouro)
uses a fixed JSON encoding. The recipe identifies the ordered input pins,
policy, profile and validator version. The manifest adds the run ID,
axes, zero-based permutation and output pins. Both IDs use domain-separated
SHA-256. The validator version does not identify a binary build. This
profile provides no signature, general JCS support or recipe cache.

The example above includes the optional pandas check.
The [R reader](../../packages/bio/tests/contracts/06/read.R) needs
`digest`, `jsonlite`, `S4Vectors` and `SummarizedExperiment`. Source it
and call `read_bundle(directory, expected_id)` to get an object with the
`counts` assay and matching `colData`. The command-line flag `--pasilla`
also checks the reference pins and values. With all parents available,
both readers check the alignment again and report `RelationRechecked`.
With a missing parent, they verify the outputs and available sources and
report only `BytesMatched`. A corrupt source is an error.

Run the [interoperability tests](../../packages/bio/tests/contracts/06/publication.py)
with an absolute path to Rscript. They use small temporary tables. Add
`--pasilla _build/bio/reference-01 --expected-id "$id"` to recheck the full
bundle. The [B7 pilot](../../packages/bio/tests/contracts/06/transitions.py)
records collection and checking separately. One repeat checks coverage.

```sh
python -B packages/bio/tests/contracts/06/publication.py --exe _build/bio/ouro-bio.exe --rscript "$RSCRIPT" --memory-mib 1800
python -B packages/bio/tests/contracts/06/transitions.py --compiler _build/c/ouro1 --collector _build/c/ouro-collect.exe --report _build/bio/B7.json
```
