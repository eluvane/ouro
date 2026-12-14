# Check and evaluate your first Ouro modules

Start with an identity function and finish with an effect handler.
Along the way, compare a successful check with the diagnostic for a missing
definition.

[Build the toolchain](../../docs/getting_started.md#build-the-bootstrap-toolchain)
and use a POSIX-compatible shell in the repository root. Each lesson is a
separate module. Evaluation also needs write access to `samples/tutorial/`.

## Lessons

| File | Topic |
| --- | --- |
| [`01_hello.ouro`](01_hello.ouro) | Define the identity function on types. |
| [`02_nat.ouro`](02_nat.ouro) | Construct `one` and `two` with `Z` and `S`. |
| [`03_list.ouro`](03_list.ouro) | Define a polymorphic list and use list literals. |
| [`04_holes.ouro`](04_holes.ouro) | Inspect the goal for the named hole `?goal`. |
| [`05_fix.ouro`](05_fix.ouro) | Match both `Nat` constructors to compute a predecessor. |
| [`06_effects.ouro`](06_effects.ouro) | Handle `Ask` by resuming once with `"Ouro"`. |

## Check a definition and inspect its value

Check lesson 2, then ask the evaluator for `two`.

```sh
sh scripts/ouro1.sh check samples/tutorial/02_nat.ouro
sh scripts/ouro1.sh eval samples/tutorial/02_nat.ouro --print two
```

The checker prints `CHECK_OK`. The evaluator prints `S (S Z) : Nat`.
To check another lesson, replace the path in the first command.

## Read the missing goal diagnostic

Lesson 4 leaves `?goal` in the body of `hole_demo`. This check should fail.

```sh
sh scripts/ouro1.sh check samples/tutorial/04_holes.ouro
```

Look for `OURO-HOLE-001` and a nonzero exit status. In lesson 5, compare
how `pred` handles zero and a successor. In lesson 6, follow the value
`"Ouro"` through the continuation `k`. Compare that pure expression with the
[IO handler demo](../demo/05_effect_handler.ouro) and read the
[experimental handler limits](../../docs/effects_design.md#experimental-handlers).

Look up individual forms in the [syntax reference](../../docs/syntax.md).
