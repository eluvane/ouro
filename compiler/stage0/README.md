# Stage0 bootstrap inputs

The [C bootstrap](../../docs/build.md#c-bootstrap) builds C0 from two generated
files and the pinned historical runtime.

| Input | Role in C0 |
| --- | --- |
| [`driver_u.c`](driver_u.c) | Frontend with the lexer, parsers, desugaring, import resolution and lowering |
| [`backend_u.c`](backend_u.c) | C backend |

## Update the bootstrap inputs

The [first bootstrap manifest](../bootstrap/c-bootstrap-v1.json) and the
[second bridge manifest](../bootstrap/bridge2-v1.json) pin the same pair.
Do not hand-edit the generated C or regenerate either file in place. For
an approved update, follow the [stage-loop and promotion procedure](../../docs/build.md#generated-artifacts-and-stage-loop).
It covers the runtime, manifests, hashes and required checks.

## Check packed output

During the stage loop, [frontend regeneration](../../docs/build.md#frontend-regeneration)
runs [the packer](../../scripts/pack_frontend.py) with `--strict`. It rejects
leftover `Type` applications and constructor type fields. Their removal
belongs to `normalize_ir` in [`extract.ouro`](../extract.ouro). The backend
uses the packer's separate `--uniquify-only` mode.
