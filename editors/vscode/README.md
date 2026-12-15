# Ouro for VS Code

The extension highlights `.ouro` files, including [source directives](../../docs/syntax.md#source-directives)
and macro calls. For diagnostics, hover, navigation,
completion, symbols and formatting, also [configure the language server](#toolchain).
It runs over standard input and output and requires a trusted workspace.
See the [experimental server's supported requests and limits](../../docs/tooling.md#language-server).

## Build

Install Node.js and npm, and use a VS Code version compatible with
`^1.91.0` as declared in the [extension manifest](package.json). Run these
commands in a POSIX-compatible shell from the repository root. `npm ci`
replaces the extension's `node_modules` with the locked dependencies.
It needs registry access for packages missing from the local cache.

```sh
cd editors/vscode
npm ci
npm run compile
```

For a local installation, copy or symlink the compiled extension directory,
including `out/` and its runtime dependencies, into your VS Code extensions
directory. For development, open `editors/vscode` in VS Code and use the
Extension Development Host to try the compiled extension.

Run `npm test` from `editors/vscode` to lint, compile and check the launch
policy, manifest paths, server lifecycle and hole selection. The editor tests
use a mock client. The [LSP suite](../../docs/ci.md#validation-matrix) exercises
the server protocol without VS Code.

## Toolchain

Open a trusted folder containing the source and its imports. VS Code
disables the extension in Restricted Mode. Configure the command, arguments
and root in **User** settings. Workspace settings cannot select an executable.
Choose one of the following setups and replace the example paths.

### Native Windows x86-64

Prepare the [standalone native tools](../../docs/tooling.md#standalone-native-tools).
Keep `coil.exe`, `ouro-lsp.exe`, `ouro-native-build.exe` and `ouro-fmt.exe`
together. Use a separate argument for the `lsp` subcommand.

```json
{
  "ouro.server.command": "C:/src/ouro/_build/native/coil.exe",
  "ouro.server.args": ["lsp"]
}
```

### C-hosted server

Follow the [hosted server setup](../../docs/tooling.md#hosted-language-server)
to build the server and formatter. Start VS Code with the two exported
environment variables from that setup. Open the Ouro checkout as the first
workspace folder. For a checkout at `/home/me/ouro`, use these settings.

```json
{
  "ouro.server.command": "/home/me/ouro/_build/tools/ouro-lsp",
  "ouro.server.args": []
}
```

## Check the connection

With the checkout open, select **Go to Definition** on `add` in the
definition of `four` in [nat.ouro](../../samples/examples/nat.ouro).
The editor should move to the declaration of `add` in the same file.

## Fill a selected hole

On Windows x86-64, build the server and its [optional synthesis worker](../../docs/tooling.md#select-a-checked-expression)
from the same checkout. Keep `ouro-synthesize.exe` next to `ouro-lsp.exe`.
Select `?result` in the following definition and run **Ouro: Fill Selected Hole**
from the Command Palette.

```ouro
def compose (A B C : Type) (f : B -> C) (g : A -> B) (x : A) : C := ?result;
```

Choose `f (g x)` to replace the selection. You can also select an anonymous
hole (`_`). In an explicitly typed definition the hole can occupy the whole
body, appear in a `let` or a `match` branch, or serve as an argument to a
named function. In the example above, changing the body to `f ?result`
lets you fill the argument with `(g x)`.

The server checks each expression against the goal and the workspace imports.
For an equality type with constructor `Refl`, a goal `Equal A x x` can yield
`Refl A x`.
The picker offers up to eight expressions. Each call takes up to two
arguments, with one level of nested calls. Press Escape to cancel. If you
edit the document or move the selection, run the command again.

## Settings

| Setting | Default | Purpose |
| --- | --- | --- |
| `ouro.root` | First workspace folder | Working directory and `OURO_ROOT` passed to the server |
| `ouro.server.command` | Empty | Trusted executable. An empty value disables server launch. |
| `ouro.server.args` | `[]` | Separate argument strings passed to the executable |
| `ouro.trace.server` | `off` | JSON-RPC tracing. Other values are `messages` and `verbose`. |

The client selects local files in Ouro language mode and watches
`**/*.ouro` for changes. The server uses one root even in a multi-root
workspace. Set `ouro.root` to an absolute path if the first folder is
unsuitable or no folder is open. The root must contain the files and
imports the server reads. For the hosted setup, use the toolchain checkout.

## Troubleshooting

After rebuilding the server or editing launch settings, run
**Ouro: Restart Language Server** from the Command Palette.

- If the server does not start, check Workspace Trust and the executable
  path in **User** settings. An empty command disables launch. Check
  that the selected root contains the source and its imports. Native `coil lsp` [rejects hosted overrides](../../docs/tooling.md#native-tool-dispatch).
- If formatting fails or a hosted check reports a scratch file error,
  ensure the selected root has an existing, writable `_build/` directory.
- If a hosted check reports an unsaved import, save that dependency and
  retry. The native checker can use open buffers for imports.
- For protocol errors, set `ouro.trace.server` to `verbose` and inspect the
  **Ouro** output channel.
