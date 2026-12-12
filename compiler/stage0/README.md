# Stage0 bootstrap inputs

The [C bootstrap](../../docs/build.md#c-bootstrap) compiles these two generated
files with their pinned historical runtime to build C0. `driver_u.c` packs
the split frontend, including the lexer, parsers, desugaring, import
resolution and lowering. `backend_u.c` supplies the C backend.

The [first bootstrap manifest](../bootstrap/c-bootstrap-v1.json) and the
[second bridge manifest](../bootstrap/bridge2-v1.json) pin the same pair.
Do not hand-edit the generated C or regenerate either file in place. For
an approved update, follow the [stage-loop and promotion procedure](../../docs/build.md#generated-artifacts-and-stage-loop).
It covers the runtime, manifests, hashes and required checks.

During the stage loop, [frontend regeneration](../../docs/build.md#frontend-regeneration)
runs [the packer](../../scripts/pack_frontend.py) with `--strict`. It rejects
leftover `Type` applications and constructor type fields. Their removal
belongs to `normalize_ir` in [`extract.ouro`](../extract.ouro). The backend
uses the packer's separate `--uniquify-only` mode.
