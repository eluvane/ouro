
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import conversion_trace_build as trace
from repo_support import read_json_object, sha256_file, write_json_atomic


BACKEND = """#include "ouro_rt.h"
static ouro_v *ouro_c0;
static ouro_v *ouro_g0(void){if(ouro_c0==0)ouro_c0=ouro_nat(0);return ouro_c0;}
int ouro_export_count(void){return 1;}
const char *ouro_export_name(int i){switch(i){case 0:return "entry";default:return "";}}
ouro_v *ouro_export_value(int i){switch(i){case 0:return ouro_g0();default:return 0;}}
"""
HEADER = "backend_u__shards.h"


def emit_backend(_compiler, _units, _fuel, generated, **_options):
    generated.write_bytes(BACKEND.encode())


def compile_fixture(_cfg, *, sources, output, object_dir, **_options):
    rows = []
    for label, source in sources:
        if source.parent.name != "shards":
            continue
        stamp = object_dir / f"{output.stem}-{source.stem}.cmdhash"
        dependencies = {trace.build.path_key(path): sha256_file(path)
                        for path in (source, source.with_name(HEADER))}
        key = trace.build.path_key(source)
        digest = dependencies[key]
        write_json_atomic(stamp, {"kind": "ouro.c-object.v2", "source": key,
                                  "dependencies": dependencies, "object_sha256": digest})
        rows.append({"label": label, "source": key, "cmdhash": trace.build.rel(stamp), "object_sha256": digest})
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(output.name.encode())
    return {"sources": rows, "link": {"output_sha256": sha256_file(output)}}


def shard_path(sources, suffix):
    source = sources[0][1]
    return source if suffix == ".c" else source.with_name(HEADER)


def change_shard(path):
    with path.open("ab") as stream:
        stream.write(b"/* changed */\n")


class BuildInputsTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory(prefix="ouro-conversion-build-inputs-")
        self.addCleanup(directory.cleanup)
        self.work = Path(directory.name).resolve()

    def build(self, out, compile_c, materialize=None):
        if materialize is None:
            materialize = trace.build.GCS.materialize_generated_c_shards
        instrumented = BACKEND.replace("ouro_nat(0)", "ouro_nat(1)")
        lookup = {name: 0 for name in trace.LOOKUP}
        with (patch.object(trace, "snapshot", return_value=([], {}, {"jobs": 1})),
              patch.object(trace.native, "emit", side_effect=emit_backend),
              patch.object(trace, "instrument", return_value=(instrumented, {}, {}, lookup)),
              patch.object(trace.build.GCS, "materialize_generated_c_shards", side_effect=materialize),
              patch.object(trace.build, "build_c_executable", side_effect=compile_c)):
            return trace.build_trace(
                SimpleNamespace(fuel=10), Mock(), self.work / "compiler", out, self.work / "config")

    def test_build_accepts_unchanged_generated_inputs(self):
        compile_c = Mock(side_effect=compile_fixture)
        with patch.object(trace.native, "LOOPBACK_LIBRARIES", ("-lws2_32",)):
            receipt = self.build(self.work / "unchanged", compile_c)
        report = read_json_object(receipt)
        self.assertEqual(report["status"], "pass")
        self.assertEqual(set(report["binaries"]), {"baseline", "instrumented", "replay"})
        self.assertEqual([call.kwargs["link_libraries"] for call in compile_c.call_args_list],
                         [("-lws2_32",)] * 3)

    def test_build_rejects_changed_shards_before_compiling(self):
        materialize = trace.build.GCS.materialize_generated_c_shards
        for suffix in (".c", ".h"):
            with self.subTest(suffix=suffix):
                def change_after_materialize(*, target_suffix=suffix, **options):
                    sources, plan = materialize(**options)
                    change_shard(shard_path(sources, target_suffix))
                    return sources, plan

                compile_c = Mock(side_effect=compile_fixture)
                with self.assertRaisesRegex(RuntimeError, "shard validation failed .*shard-hash"):
                    self.build(self.work / suffix[1:], compile_c, change_after_materialize)
                compile_c.assert_not_called()

    def test_build_rejects_changed_compiled_inputs_even_if_restored(self):
        for suffix in (".c", ".h"):
            with self.subTest(suffix=suffix):
                def compile_changed(cfg, *, target_suffix=suffix, **options):
                    path = shard_path(options["sources"], target_suffix)
                    original = path.read_bytes()
                    change_shard(path)
                    try:
                        return compile_fixture(cfg, **options)
                    finally:
                        path.write_bytes(original)

                with self.assertRaisesRegex(RuntimeError, "compiled shard dependency differs from the plan"):
                    self.build(self.work / suffix[1:], compile_changed)

    def test_build_rechecks_shards_after_linking(self):
        def compile_then_change(cfg, **options):
            result = compile_fixture(cfg, **options)
            if options["output"].stem == "baseline":
                change_shard(shard_path(options["sources"], ".h"))
            return result

        with self.assertRaisesRegex(RuntimeError, "shard validation failed .*shard-hash"):
            self.build(self.work / "after", compile_then_change)


if __name__ == "__main__":
    unittest.main()
