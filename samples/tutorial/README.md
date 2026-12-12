# Tutorial

After [building the toolchain](../../docs/getting_started.md#build-the-bootstrap-toolchain),
work through these six independent modules in order. Use a POSIX-compatible
shell in the repository root.

| File | Topic |
| --- | --- |
| [`01_hello.ouro`](01_hello.ouro) | Define the identity function on types. |
| [`02_nat.ouro`](02_nat.ouro) | Construct `one` and `two` with `Z` and `S`. |
| [`03_list.ouro`](03_list.ouro) | Define a polymorphic list and use list literals. |
| [`04_holes.ouro`](04_holes.ouro) | Inspect the goal for the named hole `?goal`. |
| [`05_fix.ouro`](05_fix.ouro) | Match both `Nat` constructors to compute a predecessor. |
| [`06_effects.ouro`](06_effects.ouro) | Handle `Ask` by resuming once with `"Ouro"`. |

Check lesson 2, then evaluate one of its definitions.

```sh
sh scripts/ouro1.sh check samples/tutorial/02_nat.ouro
sh scripts/ouro1.sh eval samples/tutorial/02_nat.ouro --print two
```

Look for `CHECK_OK` from the checker and two applications of `S` to `Z`
from the evaluator. Use the same `check` command with each lesson's path.

Lesson 4 deliberately leaves a definition incomplete.

```sh
sh scripts/ouro1.sh check samples/tutorial/04_holes.ouro
```

Expect a nonzero exit and `OURO-HOLE-001`. Continue with lesson 5.
Lesson 6 handles the operation in a pure expression. Compare it with the
[IO handler demo](../demo/05_effect_handler.ouro) and read the
[experimental handler limits](../../docs/effects_design.md#experimental-handlers).

Look up individual forms in the [syntax reference](../../docs/syntax.md).
