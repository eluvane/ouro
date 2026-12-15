# Checked language experiments

These are opt-in experiments for a source checkout. They share the existing
Ouro checker. No command installs a compiler, changes an input module or
enables a rewrite in ordinary builds. The source position change below is
part of the compiler itself.

Use [prepared tools](../tooling.md#fast-checks-while-editing) from the
checkout root. In PowerShell, replace `sh scripts/coil.sh lab` with
`python -B scripts/ouro_lab.py`. The two other entry points use
`python -B scripts/ouro_laws.py` and `python -B scripts/ouro_lab.py why`.
The native Windows launcher does not implement these commands.

## Entry points and tests

| Experiment | Implementation | Regression tests |
| --- | --- | --- |
| Equation discovery and induction | [Search and proofs](../../scripts/ouro_laws.py), [signatures](../../scripts/law_terms.py), [observations](../../scripts/law_observations.py) | [Equations](../../scripts/ouro_laws_test.py), [visibility](../../scripts/law_terms_test.py), [snapshot integrity](../../scripts/law_observations_test.py) |
| Membership representation | [Selection and certification](../../scripts/lab_collections.py) | [Selection tests](../../scripts/lab_collections_test.py) |
| Interpreter specialization | [Residual expressions](../../scripts/lab_specialize.py) | [Static and dynamic branches](../../scripts/lab_specialize_test.py) |
| Algorithmic debugging | [Dependency trace](../../scripts/lab_why.py) | [Judgments and pruning](../../scripts/lab_why_test.py) |
| Functional ornaments | [Structural transport](../../scripts/lab_ornament.py) | [Constructor and recursive cases](../../scripts/lab_ornament_test.py) |
| Recursion on domain evidence | [Euclid](../../tools/experimental/euclid.ouro), [witness synthesis](../../scripts/ouro_lab.py) | [Accepted witnesses](../../tests/experimental/euclid.ouro), [wrong remainder](../../tests/experimental/euclid_bad.ouro) |
| Incremental source positions | [Static rewrites](../../compiler/meta_static.ouro), [origin map](../../compiler/source_origin.ouro) | [Source regions](../../tests/source_origin_tests.ouro), [directives](../../tests/compiler_meta_static_tests.ouro) |
| Resource bounds | [Recurrences and contracts](../../scripts/lab_cost.py), [shared expression parser](../../scripts/lab_syntax.py) | [Linear and quadratic cases](../../scripts/lab_cost_test.py) |

## What a successful command establishes

[The hosted driver](../../scripts/ouro_lab.py) uses the collector and compiler
from [fast check](../../scripts/fast_check.py). Generators return candidate
Ouro text. The driver imports the input into a temporary module in the current
directory, checks the import closure, requires `CHECK_OK`, and compares the
source bytes again before printing the checked module. The current directory
must be writable. Save generated source in that directory to preserve relative
imports. Use a new file name and check the command's exit status before use.

A generated equality transports evidence through an arbitrary predicate on
the result. The checker verifies the term with open variables. A closed
`static def` also forces the [strict dependency check](../tcb.md#checked-values)
on the proof before discarding its value. An error stops publication. The
[driver tests](../../scripts/lab_driver_test.py) cover changed files,
unexpected imports, failed checks and the cost check on generated code.

A finite observation, a proof of equality and a cost estimate answer different
questions. The cost pass uses a restricted source model implemented on the
host. It produces no kernel proof of machine costs. None of the passes measures
elapsed time, heap traffic or an actual speedup.

## Follow one simplification end to end

```sh
sh scripts/coil.sh lab simplify std/prelude.ouro append
```

The command considers `f xs` for a unary list transformation and
`f xs (Nil Nat)` for a binary operation, with `Nat` type arguments
where needed. It proposes replacing this expression with `xs`.

1. `identity_candidate` in [ouro_lab.py](../../scripts/ouro_lab.py) uses the
   law search on all seven lists over 0 and 1 of length at most two.
2. `induction_source` in [ouro_laws.py](../../scripts/ouro_laws.py) generates
   both functions and the universally quantified proof. The prepared
   compiler must accept the entire module, including the static witness.
3. `compare_identity` in [lab_cost.py](../../scripts/lab_cost.py) checks the
   exact bodies of the two functions. It requires a supported input
   traversal and a replacement that returns the original argument.
4. The driver prints the verified source to stdout and the law and resource
   bounds to stderr. On failure it emits no replacement.

For `append`, the visit bound goes from `n + 1` to zero and the bound on new
`Cons` cells goes from `n` to zero. The checked replacement is
`ouro_laws_right`. No source file or backend rule changes automatically.

The [negative fixture](../../tests/experimental/finite_identity.ouro)
returns the first two elements. It agrees on the entire search domain but
fails induction. Keep this rejection when adding candidates. A new pattern
needs a generator, a proof for every dynamic input, a cost rule covering
both expressions and a mutation that survives sampling.

## Discover and prove equations

```sh
sh scripts/coil.sh laws std/prelude.ouro --functions append --max-length 1 --induct
sh scripts/coil.sh laws std/prelude.ouro --functions map,length --max-length 1 --induct
```

See [law discovery](../tooling.md#experimental-law-discovery) for the
sampling domain and budgets. When conversion fails, `--induct` tries a
structural proof on one free list. The base case reduces at `Nil`. The step
transports the induction hypothesis through `S` or `Cons` with the original
head. This covers right identity of append and length after mapping `S`.
The latter theorem quantifies over lists, with the function fixed to `S`.
A proof for an arbitrary function requires a new signature and motive.
Never use a `DISCOVERED` result to authorize an optimization.

## Choose a membership representation

```sh
sh scripts/coil.sh lab collections tools/experimental/collections.ouro keys
sh scripts/coil.sh lab collections tools/experimental/collections.ouro sparse_keys
```

The [input](../../tools/experimental/collections.ouro) contains a literal
`List Nat` and a public membership query. The selector recognizes direct
unqualified calls to `mem` or `elem`. It prefers a query using `eq_nat`.
A literal with at least three entries qualifies for a `List Bool` table
when the range from zero through its maximum fits in eight slots and at
least half the slots are occupied. Sparse inputs and custom equality keep
the original query. The generated accessor is `lab_<name>_member`.

Each table entry evaluates the actual query. The proof covers every slot and
the arbitrary tail beyond the table, which calls the original query. The
list remains available with its original order and duplicates. Indexing the
table still walks a list. A packed representation needs its own lookup law
and measurements before changing this selection rule.

## Specialize an interpreter

```sh
sh scripts/coil.sh lab specialize tools/experimental/specialize.ouro fold_known_branch
sh scripts/coil.sh lab specialize tools/experimental/specialize.ouro branch_on_input
```

The [interpreter](../../tools/experimental/specialize.ouro) accepts
`ProgramInput`, `ProgramZero`, `ProgramSucc` and `ProgramIfZero`.
A public, closed constructor tree is static. Its input remains a free
`Nat`. The first example reduces to `S input`. The second retains a
`match` on the input. The output includes a proof against
`interpret_nat_program` for all inputs. Named subprogram references,
arbitrary interpreters and self-application are outside this fragment.

## Explain a disagreement

```sh
sh scripts/coil.sh test --why tests/experimental/why.ouro
```

This [deliberately failing comparison](../../tests/experimental/why.ouro)
returns 1. It reports `result` as 1 instead of 2, then `shifted_index` as
0 instead of 1. Its dependency `local_index` agrees. The suspect is the
definition of `shifted_index` on line 5.

Use `--root NAME` to select a public closed `def NAME : Nat` instead of
`result`. Supply `expected_NAME` values in the same file, use
`--against FILE` for a reference module with the same observation names,
or use `--ask` to answer missing judgments interactively. The checker
normalizes the named observations. The driver prunes agreeing subtrees and
follows the first dependency that disagrees. A missing judgment yields
`UNRESOLVED`.

Only straight-line references to named observations in the input file form
edges. Calls to helpers are opaque. Expose a call result as a named `Nat`
to inspect it. Local binders, branches and recursive expressions in the
observation itself are unsupported. Exit 0 means the selected root agreed,
1 means a disagreement, and 2 means the diagnosis failed. Use the existing
[test runner](../tooling.md#user-tests) for programs with `main` or a golden
file. This command does not trace the runtime or diagnose arbitrary IO tests.

## Transport a recursive function and bound its cost

```sh
sh scripts/coil.sh lab ornament std/prelude.ouro add --cost
```

The generator reads the `Z` and `S` branches of a structural fixpoint
on the first `Nat`. It maps natural arguments to lists, `Z` to `Nil`,
and each successor in the step to `Cons` of the current head. Recursive
calls must consume the immediate predecessor. A successor in the base
case has no element to supply and fails. External calls and nested
recursive arguments are unsupported.

For `add`, the result is `add_list A xs ys`. An inductive proof relates
its length to addition of the two lengths. Separate checks establish the
two constructor equations for the visible `length`. The law says nothing
about element order. A transport to vectors would also need index and
element obligations.

With `--cost`, the same checked module must pass the cost analysis before
the driver prints the source. The bound goes to stderr. For
`n = length xs`, this operation visits at most `n + 1` list constructors
and builds at most `n` new `Cons` cells.

## Supply termination evidence

```sh
sh scripts/coil.sh lab euclid 6 4
```

`EuclidDomain a b` indexes a chain of legal transitions. A successor of
the divisor requires evidence for exactly `(b, mod_nat a b)`. The
generated witness for this example is
`EuclidStep 6 3 (EuclidStep 4 1 (EuclidDone 2))`. The kernel verifies
each index and the result 2. Host synthesis accepts closed inputs from
0 through 255. The library function `euclid` consumes the witness
structurally. The separate `euclid_search` returns `Nothing` if its
search budget expires. The public `gcd_nat` remains unchanged. Replacing
it requires a total witness builder, including a proof of strict decrease
for positive divisors.

## Maintain byte positions during rewrites

`meta_static_emit` advances the output cursor by the copied byte count and
the replacement width already computed during expansion. It records
half-open input and output ranges with `original_capture_at`.
`original_capture_finish` validates bounds, monotonicity and copy widths
for both representations. Both of its reversals use `reverse_lin`.

The direct path covers `#eval` and `#assert`. The macro, dispatch and
record passes still use `original_capture_change` with list snapshots.
When migrating a producer, compare the copied bytes and parent ranges and
preserve the existing rejection codes. Benchmark packed and ordinary
lists separately before making a speed claim.

## Verify a resource contract

```sh
sh scripts/coil.sh lab cost std/prelude.ouro length
sh scripts/coil.sh lab cost tools/experimental/cost.ouro suffix_lengths
```

The [second input](../../tools/experimental/cost.ouro) computes the length
of every tail. A list match costs one visit. A constructed `Cons` costs
one allocation in this model. Arguments are already evaluated values.
The recurrence adds the base charge and sums the step charge over tail
lengths from 0 to `n - 1`. The second example has a bound of
`binom(n,2) + 2*n + 1` visits and `n` allocations.

Place `-- @time O(n)` or `-- @allocations <= n` directly above a supported
definition. Time contracts accept `O(1)`, `O(n)` and `O(n^2)`. Allocation
contracts accept `0` or `n`. The pass rejects `@space` because counting new
cells does not bound peak live memory. It requires one recursive call on
the immediate tail and checks callees in the same fragment. Unresolved
work, unsupported syntax and violated contracts fail the command.
Ordinary `check` does not enforce these experimental annotations.

## Reproduce the checks

The first two commands run host unit tests without compiling Ouro.
The [acceptance suite](../../scripts/lab_acceptance.py) requires prepared
tools and includes intentionally corrupted certificates. A compiler crash
or a timeout is a failure. The last command exercises the compiler source
map tests and may build the hosted test runner.

```sh
python -B -m unittest discover -s scripts -p '*law*_test.py'
python -B -m unittest discover -s scripts -p 'lab_*_test.py'
python -B scripts/lab_acceptance.py
sh scripts/ouro1.sh test tests/source_origin_tests.ouro tests/compiler_meta_static_tests.ouro
```

When extending a generator, add a rejected mutation that changes its
result while keeping the proposed proof. A successful type check of the
unchanged example alone does not establish that the certificate checks
the intended relation. Keep the [optimization contracts](optimization_contracts.md)
separate from experimental claims.
