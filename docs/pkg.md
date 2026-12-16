# Manage local packages

Declare direct dependencies in [`Ouro.seal`](#seal). The package tool
resolves the full dependency graph from a [local registry](#local-registry),
copies the sources to `_ouro_pkgs/` and records versions, sources and tree
digests in [`Ouro.lock`](#lockfile-and-verification). Import the installed
files with [relative paths](#installation-and-imports).

**Before reinstalling**, run `verify` against a trusted lock to check for
drift. `install`, `lock` and `update` all replace installed packages and the
lockfile. Back up the lock and installed tree together and preserve any
local edits outside `_ouro_pkgs/`. See [publication and recovery](#publication-and-recovery).

## Try the sample registry

After [building the bootstrap toolchain](getting_started.md#build-the-bootstrap-toolchain),
run this example from the checkout root in a POSIX-compatible shell. It
creates a project in `_build/pkg-example/`. If that directory already
exists, choose a fresh name for both `mkdir` and `cd`.

```sh
(
  set -e
  checkout=$(pwd)
  mkdir _build/pkg-example
  cd _build/pkg-example
  sh "$checkout/scripts/coil.sh" pkg init --name app --registry "$checkout/samples/pkg/registry"
  sh "$checkout/scripts/coil.sh" pkg add greet --range '^0.1.0'
  sh "$checkout/scripts/coil.sh" pkg install --sha256
  sh "$checkout/scripts/coil.sh" pkg list
  sh "$checkout/scripts/coil.sh" pkg verify --sha256
)
```

In the `list` output, `deps:` includes only `greet`. The `locked:` section
also includes `hello` because [greet declares it](../samples/pkg/registry/greet/Ouro.seal).
Both resolve to `0.1.0`. Successful verification prints `verify: ok` and
exits with status 0. See [installation and imports](#installation-and-imports)
for the path to use in your own source.

## Commands

Run package commands from the project directory that contains or will contain
`Ouro.seal`, `Ouro.lock`, and `_ouro_pkgs/`.

### Native commands

On Windows, build the [standalone native tools](tooling.md#standalone-native-tools)
first. In PowerShell, replace the example value of `$OuroPkg` with the full
path to your built tool.

```powershell
$OuroPkg = 'C:\src\ouro\_build\native\ouro-pkg.exe'
& $OuroPkg --help
```

Native `coil pkg [PACKAGE_ARG ...]` runs the fixed `ouro-pkg.exe` beside its
loaded Windows image. It forwards arguments and inherits stdin, stdout,
stderr, the working directory, and the environment. The package tool handles
help, option validation, and diagnostics. The launcher preserves the
completed child's exit code. Image or process failures produce a `coil:`
diagnostic and exit 1. Native verification needs sibling `coil.exe` and its
checked build backend.

### Hosted commands

After [building the bootstrap toolchain](getting_started.md#build-the-bootstrap-toolchain),
use a POSIX-compatible shell. Set `ouro_checkout` to the absolute path to
the checkout and run the command from your project directory.

```sh
ouro_checkout=/path/to/ouro
sh "$ouro_checkout/scripts/coil.sh" pkg --help
```

`scripts/coil.sh pkg` uses `scripts/ouro1.sh pkg`, which builds the hosted
package tool on demand. The shell wrapper also accepts the package commands
below without the `pkg` prefix, plus `resolve` and `seal` as aliases for
`lock`. Use the `pkg` prefix with native `coil.exe`.

### Command forms

Pass these arguments to `ouro-pkg` or `coil pkg`. Brackets enclose optional
arguments. Replace `NAME`, `DIR`, and `RANGE` with your values.

| Arguments | Effect |
| --- | --- |
| `init [--name NAME] [--registry DIR]` | Create `Ouro.seal` for a project at version `0.1.0`. Defaults to project `app` and registry `samples/pkg/registry` relative to the project. Refuses an existing manifest. |
| `add NAME [--range RANGE]` | Add a direct dependency with default range `*`. Validate the range before writing. Print `updated` when replacing a range. |
| `remove NAME` | Remove a direct dependency. Fail if the project does not declare it. |
| `install [--sha256]`, `lock [--sha256]`, `update [--sha256]` | Resolve from the registry, install the selected packages and replace the lockfile. All three commands run the same operation. |
| `list` | Show the project, direct dependencies and locked versions and digests. |
| `verify [--sha256]` | Check installed trees and their Ouro sources against the existing lock. |

`--help` and `help` print usage and exit 0. Use `--sha256` as a flag
without a value. Unknown options, repeated options, extra positional
arguments, and missing option values are errors. `add` and `remove` change only
`Ouro.seal`. Run `install` after changing dependencies.

## Seal

Write `Ouro.seal` in the versioned seal format. Version 1 starts with
`seal 1` and uses named blocks with `key = value` entries. Outside strings,
`#` and `--` start comments. A valid dependency key such as `my--lib`
can contain `--` before the equals sign. Use double quotes for strings.
The format has no string escapes. Cache sizes accept bare or quoted
megabytes, for example `size = 2048mb`. On malformed syntax the package
tool reports `Ouro.seal` and the input line.

```text
seal 1

project {
  name = "app"
  version = "0.1.0"
}

deps {
  greet = "^0.1.0"
}

registry {
  source = "../registry"
}
```

The package tool reads `project`, `deps`, and `registry` while preserving
other blocks. See [Build configuration](build.md#configuration) for `build`
and `cache`, [Trusted computing base](tcb.md) for `trust`, and
[Named programs](tooling.md#named-programs) for `programs`.

Relative registry paths resolve from the project directory. Each dependency
accepts one range. Quote ranges in the shell so it passes `*`, `<` and `>`
literally.

| Range | Accepted versions |
| --- | --- |
| `*` | Any valid version |
| `1.2.3` or `=1.2.3` | Exactly `1.2.3` |
| `>`, `>=`, `<` or `<=` followed by a version | One comparison, such as `>=0.1.0` |
| `~1.2.3` | At least `1.2.3` and below `1.3.0` |
| `^1.2.3` | At least `1.2.3` and below `2.0.0` |
| `^0.2.3` or `^0.0.3` | From the specified version up to the next minor version, exclusive. The upper bounds are `0.3.0` and `0.1.0`, respectively. |

Package and dependency names are single path segments of at most 128 bytes.
Use ASCII letters, digits, and the characters `-`, `.`, and `_`. Start and
end each name with a letter or digit. The requested name, registry directory
name, and package name in `Ouro.seal` must match. Lockfile names follow the
same character and length rules.

## Local registry

A registry contains one directory per package.

```text
registry/
  hello/
    Ouro.seal
    src/lib.ouro
  greet/
    Ouro.seal
    src/lib.ouro
```

Use regular files and directories that resolve within the configured registry
root. Before copying each package, the tool walks its source tree and rejects
symlinks, Windows reparse points, resolved paths outside that tree, unreadable
entries, and incomplete walks. The tool reports file read errors as it copies
the files.

The [sample project](../samples/pkg/app/Ouro.seal) uses the adjacent
[registry](../samples/pkg/registry/). Its [entry file](../samples/pkg/app/src/main.ouro)
imports the registry copy directly so it can be checked before installation.

## Installation and imports

From a module in your project's `src/` directory, import the installed
copy of `greet` by relative path.

```ouro
import "../_ouro_pkgs/greet/src/lib.ouro";
```

The [greet module](../samples/pkg/registry/greet/src/lib.ouro) imports
`../../hello/src/lib.ouro`. The same path works in both trees because
`greet` and `hello` are siblings. Edit the registry source and reinstall
to change a package. Reinstalling can overwrite edits in `_ouro_pkgs/`.

### Publication and recovery

`install`, `lock`, and `update` copy dependencies into a temporary directory
in the project. Resolution reads each copied `Ouro.seal`. After staging, the
tool checks each tree against its candidate lock entry. An extra file in a
previously installed package stops publication. Move the reported file to a
backup outside `_ouro_pkgs` before retrying.

Before moving any installed directories, the tool lists the previously
locked packages it will retire. It moves each such directory into the
publication backup and checks its contents against the old lock. A digest
mismatch restores the directory and aborts the update. Move local changes
outside `_ouro_pkgs` before retrying.
Unlisted entries also block publication. Successful installation removes
obsolete direct and transitive packages from the import path.

The tool claims `.ouro-pkg-update` during publication, installs the selected
package directories, and replaces `Ouro.lock` last. A resolution or staging
error leaves the previous install in place. On a reported rename failure the
tool attempts to restore directories it already moved. If restoration fails
or the process stops during publication, retain the recovery directory and
its `previous/` backups. The directory can outlive a successful lock
replacement. Its presence alone cannot establish which lock and package
trees belong together.

Package commands that read installed state stop when they detect the marker.
The native Windows file-kind query reports the same value for an absent
entry and an OS query failure. The locked browser builder reports errors
when it cannot inspect the marker. Programs that directly open `_ouro_pkgs`
files must coordinate with package updates. See the
[filesystem query contract](effects_design.md#directory-queries-and-listing).

To recover from a trusted backup of a completed installation, restore the
project to a fresh directory. Restore `Ouro.lock` and the complete `_ouro_pkgs/`
tree from the same backup at their original project-relative paths. Leave the
interrupted project and its recovery directory in place.

From the restored project directory, use your [package launcher](#commands)
to run `verify --sha256` for a version 2 lock. For a trusted versionless
backup, use `verify` to check its rolling digest. Resume work in the restored
copy after verification prints `verify: ok` and exits with status 0.

## Lockfile and verification

`Ouro.lock` is generated JSON. It records the resolved package versions,
source paths, and a digest of each installed tree. The default for a new
project is the versionless rolling digest. Run `coil pkg lock --sha256` to
write a version 2 lock. Its `source` is the package directory relative to the
configured local registry. Relocating the registry preserves the lock bytes.
Subsequent installs and updates preserve the lock format.

`list` and `verify` can read old locks without rewriting them. Pass
`--sha256` to `verify` to require version 2 even when the package list is
empty. `list` and `verify` reject an unreadable or malformed
lockfile. With a valid manifest and no lockfile, `list` prints `locked: none`.
`verify` requires a lockfile.

`verify` takes its inventory from `Ouro.lock`. It checks that the top-level
entries in `_ouro_pkgs` match the locked package names. An empty lock permits
an absent or empty vendor directory. Verification recomputes each listed
tree's digest and checks every `.ouro` file in that tree after the digest
matches. Checker success requires exit 0 and `CHECK_OK` without `CHECK_FAIL`.
Process errors fail verification. Before reporting success the verifier
checks the vendor directory listing again and rereads the lock.

For a [locked browser build](tooling.md#build-an-external-project), use a version
2 lock and pass both `--project-root DIR` and `--locked` to the builder.
That build verifies the packages reached by its imports.

Version 2 tree hashes cover all regular files, including `Ouro.seal` and
binary assets. The hash input starts with the ASCII string `ouro-pkg-tree-v2`
and a single newline byte. Sort package-relative UTF-8 paths by byte value,
using `/` between components. For each file append the decimal path byte
length, an ASCII colon, the path bytes, the decimal content byte length, an
ASCII colon, and the original file bytes. The framed input for one tree must
fit below 512 MiB. The lock stores `sha256:` followed by 64 lowercase hex
digits. Verification assumes the expected lock came from a trusted source.

Native verification uses sibling `coil.exe check` with provisional limits
per source of 120 seconds, one CPU, 3072 MiB per child tree, and 16 MiB per
captured stream. Before launch, native `coil pkg` refuses the first present
hosted checker selector, even if its value is empty. The order is
`OURO_TEST_CHECK`, `OURO_PKG_CHECK`, then `OURO_HOSTED_COMPILER_WRAPPER`.
The standalone tool can use these selectors to run the hosted checker for
hosted-suite compatibility.

## Current limits

Packages use one version per name from a local registry. Source authentication,
a network registry, `pkg:` imports, and `coil publish` remain outside the current
package contract. The seal and lock formats follow the
[pre-1.0 compatibility policy](stability.md#experimental-areas).

## Package suite

Use the [CI validation matrix](ci.md#validation-matrix) for the hosted package
suite. For native acceptance, use the [CI provisioning procedure](ci.md#native-tool-acceptance)
for direct-PE candidates, their sibling tools, and a fresh output directory.
