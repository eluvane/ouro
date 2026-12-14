# Conversion during Ouro source checks

The partial comparator decided [66,542 of 67,159 conversion calls](#recorded-requests)
across seven source roots. The [six-round WSL2 comparison](#whole-check-measurements)
showed no consistent reduction in total checking time. Counting calls gives
a cheap comparison the same weight as an expensive reduction.

These [historical measurements](#reproduction-and-scope) cover individual
source checks and a separate C-hosted bootstrap experiment. They leave the
original question of a full self-build by an installed native Windows
compiler unanswered.

| Question | Evidence |
| --- | --- |
| Which conversion queries can the candidate decide? | [Capture and replay](#recorded-requests) and live checks against the reference worker |
| Does using the candidate reduce checking time? | [Whole-check timings](#whole-check-measurements) with and without instrumentation |
| Where else does the frontend spend time? | [Resolver and lowering profiles](#stock-compiler-and-resolver-measurements) and [one cold C-hosted bootstrap pair](#cold-windows-source-bootstrap) with a resolver change |

The bootstrap pair changed the module resolver's index. Both builds used
the same conversion algorithm.

## What executes

The experiment builds one program from the compiler and library sources in the
working tree. An ordinary invocation collects a root and its ordered imports
and calls `compile_checked_units` with the [native check fuel](../../tools/native_build_args.ouro)
of 16,000. The native build driver defaults to 200,000 for program builds.
The C host uses the repository frontend link. Each check constructs
the environment from the source declarations. The reference calls the
generated `conv_checked_worker` from `compiler/file_elab_core.ouro` with the
original fuel, environment, left term and right term.

The [query comparator](../../samples/bench/conversion/query_demand.ouro)
uses the original fuel and the compiler's own reduction operations.

1. Zero fuel gives `DemandExhausted`. With positive fuel, two rigid atoms
   (`CRel`, `CSort` or `CInd`) can be compared by tag and numeric payload.
2. For other pairs, `eqTerm_checked` can establish equality. Structural
   inequality alone leaves conversion undecided.
3. After a mismatch, each side must yield an admissible atom. A `let` or a
   direct lambda application can reduce to a rigid atom or a constant. For
   other applications and bare constants, the checked weak-head normalizer
   must return a constant. This prevents a transparent definition from being
   compared by ID before unfolding.

The comparison targets the original worker with its fixed normalization-work
budget. The separate API with a caller-supplied work budget has different
exhaustion cases.

Capture always returns the original worker value. Replay reconstructs the
recorded arguments, checks the exact reference outcome, then checks every
candidate decision. The live verification engine does this before returning
the reference result to the frontend. The experimental hybrid constructs the
corresponding `Normalized Bool` for a decision. For `Unsupported` and
`Exhausted` it calls the original worker and returns its value. Live tests
exercise false, exact malformed reasons, fuel exhaustion and eta fallback.
[Reference worker](../../compiler/file_elab_core.ouro) ·
[Live-result tests](../../scripts/conversion_live_result_test.py)

## Recorded requests

Each trace contains a dictionary of serialized runtime values and an ordered
stream of queries. A query carries its owner declaration ordinal, checking
mode and complete file item when available. Worker outcomes distinguish true,
false, fuel exhaustion and each `NormalizeFault`. A checker refusal can occur
outside conversion. In particular, the rejected constructor fixture below
reaches only true comparisons at this worker.

The four development roots and three additional roots share imported
declarations. The counts measure work across seven independent invocations.
The SHA-256 hashes of the complete source closure, trace, encoded replay input
and build receipt identify each observation. Equal dictionary node IDs denote
identical serialized values. Runtime pointers and structural-equality shortcuts
have no recorded identity.

| Source root | Checker | Worker calls | Candidate true | Candidate false | Fallback |
| --- | --- | ---: | ---: | ---: | ---: |
| `samples/bench/core_suite.ouro` | Accept | 151 | 148 | 0 | 3 |
| `std/result.ouro` | Accept | 1,210 | 1,154 | 0 | 56 |
| `compiler/core.ouro` | Accept | 1,051 | 992 | 0 | 59 |
| `tests/native_build_collection/bad_import/main.ouro` | Reject | 111 | 107 | 1 | 3 |
| `std/listx.ouro` | Accept | 4,250 | 4,046 | 0 | 204 |
| `compiler/token.ouro` | Accept | 42,740 | 42,699 | 0 | 41 |
| `tests/native_managed/reject_source_constructor.ouro` | Reject | 17,646 | 17,395 | 0 | 251 |
| **Total** | **5 accept, 2 reject** | **67,159** | **66,541** | **1** | **617** |

All 617 fallbacks were `Unsupported`. The reference returned true for each.
The ordered outer constructors were `CApp/CApp` (596), `CApp/CPi` (17) and
`CPi/CPi` (4). Before the constant extension the same inputs had 785 fallbacks.
The extension decided six application/application, 52 application/constant
and 110 constant/application cases. The ordered trace bytes, replay inputs,
reference results and diagnostics matched across the two versions.
Independent WSL and Windows builds of the extended comparator also agreed
on all seven roots. The complete source archive, ordered trace and encoded
replay input had matching SHA-256 digests on both hosts.

Error and exhaustion handling have separate synthetic tests. A structural
mismatch at a Pi domain still requires the reference to visit its codomain,
which may contain a malformed application or exhaust the fuel.
[Differential tests](../../scripts/conversion_differential_test.py)

The lexer and driver are separate scale cases, excluded from the table.
Both versions of the candidate decided 105,707 of the 107,083 lexer calls.
The remaining 1,376 calls took the fallback. Capturing every query in
one pass reached the serializer's traversal limit. Four contiguous windows
of up to 32,768 queries produced a complete replay. Each pass counts the
entire invocation. The joined stream matched its count, exact outcome
histogram and 64-bit FNV-1a digest in return order. A separate live
verification of `compiler/driver.ouro` reached 1,536,957 calls, with
1,514,602 candidate decisions and 22,355 fallbacks.

## Whole-check measurements

These are milliseconds per fresh process in WSL2. Each root ran alone on
one logical CPU with a four-GiB cgroup memory ceiling, zero swap allowance
and a three-GiB child address-space limit. The bounded launcher, source
collection, checking and exit all contribute to wall time. The ordinary
file cache was warm. The baseline uses the uninstrumented executable.
Reference and hybrid use the instrumented executable. Six rounds exercised
all six orders of the three variants.

For each round, subtract the instrumented reference time from the hybrid
time. A negative difference favors the hybrid. The three variant columns
show median times. The last two columns give the median and range of the
six paired differences.

| Root | Baseline (ms) | Reference (ms) | Hybrid (ms) | Paired delta (ms) | Paired range (ms) |
| --- | ---: | ---: | ---: | ---: | ---: |
| Core suite | 83.850 | 86.590 | 87.757 | −1.116 | −19.726 to +11.189 |
| Result | 173.082 | 188.191 | 186.293 | −6.663 | −119.127 to +12.954 |
| Bad import | 96.016 | 101.224 | 97.937 | −1.823 | −41.318 to +7.838 |
| Lexer | 4,786.270 | 4,825.895 | 4,849.302 | −2.040 | −165.238 to +112.779 |

The separately clocked lexer reference accumulated 162.620 ms inside the
worker calls. The Windows x64 series on the same lexer root gave medians
of 5,229.577 ms for the baseline, 5,199.791 ms for the reference and
5,227.110 ms for the hybrid. The hybrid won two of six pairs against the
baseline. Full stage construction, C compilation or native image emission,
and successor verification require their own measurements.

## Stock compiler and resolver measurements

The stock experiment links the same frontend with `runtime/bootstrap.c`,
the repository runtime and the existing stage0 C backend. The
[comparison script](../../scripts/conversion_stock_check.py) invokes each
compiler image directly. By default it passes `check ROOT 16000 --emit-checked-program PATH`
and one `--unit FILE` per source file.

The WSL run covered the core suite, result library, bad import, rejected constructor and lexer.
Control, live verification, hybrid, capture, and the
previously built P2 agreed on all five.

For the lexer, the complete 4,990,604-byte checked program had SHA-256
`cefdfc77b95fc3de0b4a640cb77a5d10407d31371c0018e7fca93c2f9f959873`.
The 32,768 recorded queries from the first lexer window and the full
population counts matched the stock CLI. Windows also reproduced the
result-library artifact and its conversion trace.

The source checks below ran in separate processes on a single WSL logical
CPU. Allocation counters sum all allocated bytes over the measured calls.
The lowering counter includes the host copying the lowered result.

| Root | Sources | `module_resolve_units` seconds | Resolver GB allocated | Lowering calls | Lowering seconds | Lowering GB allocated |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `compiler/lexer.ouro` | 16 | 1.234 | 2.888 | 1,904 | 0.785 | 1.942 |
| `compiler/pipeline.ouro` | 60 | 20.317 | 45.600 | 7,132 | 22.084 | 51.112 |
| `compiler/driver.ouro` | 94 | 40.416 | 89.749 | 9,558 | 40.379 | 90.669 |

Within the lexer resolver, `module_bare_ctors`, `module_invalid_maps`
and `module_heads` each ran 16 times. They allocated 751.3 MB, 647.1 MB
and 108.5 MB respectively. The experimental `visibility_heads` indexes the
short names owned by one module and emits the selected members in their
original order, including duplicates. The stock CLI checked full program
bytes before six alternating pairs. Each timed invocation collected and
hashed its frozen source closure and ran the checker in a fresh process.

| Lexer stock check | Control median, ms | Indexed median, ms | Median paired change, ms | Indexed faster |
| --- | ---: | ---: | ---: | ---: |
| WSL x86-64 | 5,222.285 | 4,873.345 | −344.609 | 6 of 6 |
| Windows x64 | 5,061.339 | 5,056.822 | +14.699 | 2 of 6 |

The Windows series did not reproduce the WSL reduction. A separate WSL
pair using the existing native constructor lookup during lowering had
medians of 4,967.865 ms and 4,961.442 ms on the lexer. Its median paired
change was −5.238 ms. Both experiments produced identical generated C on
`std/listx.ouro` and preserved the first bad-import diagnostic.
[Visibility algorithm](../../samples/bench/conversion/visibility.ouro) ·
[Paired measurement](../../scripts/conversion_resolver_e2e.py)

## Cold Windows source bootstrap

The original working-tree sources produced an installed Windows x64 P2 in
1,215.881 seconds on an i5-14600KF. A second cold build changed one file,
`compiler/module_names_base.ouro`. Its map validator indexes numeric IDs
directly and reuses the error-key index for reference overlap. The original
and indexed builds had the same ordered import graph.

The clock covered the complete `scripts/ouro_build.py build` process. The build, C
output and cache directories were new. Both Ouro cache reuse and ccache were disabled.
The source manifest had been read before timing, and Windows retained its
ordinary file cache.

The build used GCC at `-O1`, reproducible output,
four logical CPUs, two requested frontend workers and a 6,144 MiB scheduler
budget. Each Windows Job had an 8,192 MiB commit limit and a 6,144 MiB host
reserve. Peak commit was 3,050.8 MiB for the original build and 3,052.7 MiB
for the indexed build.

| Stage | Original, seconds | Numeric ID index, seconds |
| --- | ---: | ---: |
| C0 | 30.02 | 29.93 |
| Historical bridge | 49.87 | 49.66 |
| Historical bridge2 | 360.36 | 357.95 |
| Current P1 | 282.62 | 284.41 |
| Current P2 and behavior probes | 486.28 | 488.28 |
| Complete build command | 1,215.881 | 1,216.894 |

Each span runs from the first command start to the last command finish in
that stage. The build also performs preparation, verification and installation.
The P2 phase checked 19 roots and built and ran the compiler ABI laws.

Within each build P1 and P2 generated identical frontend and backend C and
identical executable bytes. The original P2 SHA-256 was
`affa49555863b17ac5d60ae6e24404e2a715f28a042a7c49e939cf2231dd2229`
and the indexed P2 SHA-256 was
`cc26495da3496265fce51c228a176e7787fe41405dd7ace75f719343e913fd5b`.

The indexed build took 1.013 seconds longer in this single pair.
This measurement covers the C-hosted source bootstrap. The RFC's one-to-three
second target measures one full self-build by an installed native compiler.
[Stock build protocol](../build.md#measuring-resolver-changes-in-stock-p2)

The installed P2 images then checked the same frozen workload on one Windows
logical CPU. Each row represents six pairs in alternating order. Source
collection, hashing and a fresh checker process are inside the timed interval.
The median paired change uses treatment minus control for each pair.

| Root | Original median, ms | Numeric index median, ms | Paired change, ms | Paired range, ms | Indexed faster |
| --- | ---: | ---: | ---: | ---: | ---: |
| `compiler/lexer.ouro` | 5,407.325 | 5,297.568 | −140.524 | −223.507 to +519.237 | 5 of 6 |
| `std/listx.ouro` | 514.765 | 513.511 | −0.117 | −23.673 to +4.528 | 3 of 6 |
| Bad import | 160.588 | 164.575 | +3.928 | +0.551 to +21.109 | 0 of 6 |

Both P2 images reproduced the lexer artifact identified above, all 203,239
checked-program bytes and 121,531 generated C bytes for `std/listx.ouro`,
and the complete bad-import refusal with error 41, detail 15.

## Reproduction and scope

The December 2026 measurements used a working tree based on
`958f5c0976297cf0fabe13a5b792bfb7cd071fa5`. It included local changes. Each
build receipt hashes its actual source inputs, producer, C compiler and
executables. The Linux producer SHA-256 was
`09fb6496784a8f67f45e84205e1cc3d17ae0781ae169ba57eaff1540b44efdfe`.
The proposal and repository-evidence documents supplied for this experiment
were based on `a0aca62f`, with SHA-256
`4dfc54643afe329db3371563478cee7a0362f9a62f49958b512135888fcd76c1` and
`da2299424652c10205017ea71a3d9bf19fd5973de1bee3ccdea0d3d9073b5c1d`,
respectively.

The base commit alone cannot reconstruct the local inputs. To repeat the
protocol on a new revision, follow the [build and measurement commands](../build.md#conversion-queries-from-source-checks)
from the repository root. The default corpus covers the seven roots in
the table. Request scale roots separately. A windowed capture rechecks the
whole root for each window. A stride above one samples the population.

Verify a completed corpus offline with the first command. For the optional
comparison, set `SECOND_CORPUS` to a second capture directory.

```sh
python3 -B scripts/conversion_trace_compare.py _build/conversion/corpus
python3 -B scripts/conversion_trace_compare.py _build/conversion/corpus "$SECOND_CORPUS"
```

The verifier checks source archive members, trace and wire hashes, and
per-part counts. Raw trace and wire comparison requires matching source
closures, window sizes and strides. For two complete captures with different
window sizes it can still compare the ordered query profiles. A null
`trace_and_wire_sha256_equal` means the raw comparison was unavailable.

To compare the stock CLI on one root, use the completed trace build, a
separate output directory and the bootstrap compiler. Keep the same host
compiler and settings for both builds.

```sh
python3 -B scripts/conversion_stock_build.py --tools _build/conversion/tools \
  --out _build/conversion/stock --jobs 4 --opt-level O1
python3 -B scripts/conversion_stock_check.py --tools _build/conversion/stock \
  --producer _build/c/ouro1 --root std/result.ouro --out _build/conversion/stock-result
```

The stock comparison checks the full accepted artifact or the first
refusal. It supplies separate evidence from timing. The ordinary checkers
and stage tools retain their existing acceptance paths.
[Offline verifier](../../scripts/conversion_trace_compare.py) ·
[Checked artifact contract](../kernel_core_artifact.md)
