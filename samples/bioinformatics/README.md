# Typechecking bioinformatics fixtures

These compiler fixtures use type indices to distinguish declared input,
output and process states. They exercise type compatibility on local fixture
data. They do not parse scientific files or verify sample identity,
biological assumptions or scientific results.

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
