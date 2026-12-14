<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="site/public/ouro-horizontal-inverse.png">
    <source media="(prefers-color-scheme: light)" srcset="site/public/ouro-horizontal.png">
    <img src="site/public/ouro-horizontal.png" alt="Ouro" width="768">
  </picture>
</p>

Ouro is an experimental dependently typed programming language. The compiler
checks definitions across the entire import graph. The
[pre-1.0 compatibility policy](docs/stability.md) explains which changes
can break existing programs.

## Quick start

[Build the compiler](docs/getting_started.md#build-the-bootstrap-toolchain)
with a POSIX shell, Python and a C compiler. From the repository root, evaluate
`four` in the [addition example](samples/examples/nat.ouro). The evaluator
writes a temporary file beside the source and compiles and runs C on the host.

```sh
sh scripts/ouro1.sh eval samples/examples/nat.ouro --print four
```

Expect `S (S (S (S Z))) : Nat` on stdout. Each application of `S` adds one
to the number inside it. The base case `Z` represents zero.

## How addition works

`add` matches its first argument. At zero it returns the second argument.
For `S n'`, the recursive call uses the smaller value `n'`.

<!-- readme-example: samples/examples/nat.ouro -->
```ouro
-- Nat and structural recursion.

-- @entry four
inductive Nat : Type :=
  | Z : Nat
  | S : Nat -> Nat;

def add : Nat -> Nat -> Nat :=
  fix add (n : Nat) (m : Nat) : Nat :=
    match n with
    | Z => m
    | S n' => S (add n' m)
    end;

def two : Nat := 2;

def four : Nat := add two two;
```

## Build targets

For a standalone executable, the default [native build](docs/tooling.md#native-program-compile)
targets Windows x86-64. The [browser build](docs/tooling.md#browser-library-build)
requires a separate toolchain and produces a WebAssembly library.

## Explore Ouro

- [Tutorial](samples/tutorial/README.md), [syntax](docs/syntax.md) and [standard library](docs/practical_stdlib.md)
- [Compiler architecture](docs/architecture.md), [bootstrap](docs/build.md#c-bootstrap) and [trust boundary](docs/tcb.md)
- [Documentation index](docs/README.md)
- [Contribution workflow](CONTRIBUTING.md)
- [Security reporting](SECURITY.md)
- [Ouro website](https://eluvane.github.io/ouro/)

## License

Copyright © 2026 Eluvane. Ouro is source-available under the
[Mother of Licenses 1.0](LICENSE) (`LicenseRef-MoL-1.0`), starting with the first
repository revision containing this licensing notice. Earlier published releases
and revisions remain governed by their original licenses.

Official repository: [eluvane/ouro](https://github.com/eluvane/ouro).
Licensing contact: [keiko1337@proton.me](mailto:keiko1337@proton.me).

Third-party dependencies retain their own licenses. Phosphor icons in
`site/src/assets/phosphor/` remain under their
[MIT license](site/public/licenses/phosphor-LICENSE.txt).
