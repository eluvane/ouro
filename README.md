<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="site/public/ouro-horizontal-inverse.png">
    <source media="(prefers-color-scheme: light)" srcset="site/public/ouro-horizontal.png">
    <img src="site/public/ouro-horizontal.png" alt="Ouro" width="768">
  </picture>
</p>

Ouro is an experimental dependently typed programming language. The compiler
checks each definition against its declared type, including definitions in
imported modules. The [pre-1.0 compatibility policy](docs/stability.md)
describes what can change between releases.

In [this example](samples/examples/nat.ouro), `Z` represents zero and `S`
constructs the successor of a natural number. The recursive call to `add`
uses `n'`, the smaller number obtained by matching `S n'`.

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

## Quick start

Follow [Getting started](docs/getting_started.md#build-the-bootstrap-toolchain)
to build the compiler. From the repository root, evaluate the example in a
POSIX shell.

```sh
sh scripts/ouro1.sh eval samples/examples/nat.ouro --print four
```

The result on stdout is `S (S (S (S Z))) : Nat`. The evaluator compiles
and runs C on the host. The default [native program build](docs/tooling.md#native-program-compile)
produces a Windows x86-64 executable. The [browser target](docs/tooling.md#browser-library-build)
builds a WebAssembly library with a separate toolchain.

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
