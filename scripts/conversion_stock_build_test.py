
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

import conversion_stock_build as stock
from repo_support import hash_json, read_json_object, sha256_file, write_json_atomic


GENERATED = """#include "ouro_rt.h"
static ouro_v *ouro_c0;
static ouro_v *ouro_g0(void){if(ouro_c0==0)ouro_c0=ouro_nat(0);return ouro_c0;}
int ouro_export_count(void){return 1;}
const char *ouro_export_name(int i){switch(i){case 0:return "entry";default:return "";}}
ouro_v *ouro_export_value(int i){switch(i){case 0:return ouro_g0();default:return 0;}}
"""
HEADER = "backend_u__shards.h"
RUNTIME_HEADER = "runtime/ouro_rt.h"
COMPILER_ID = "fixture C compiler"


class StockBuildTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory(prefix="ouro-conversion-stock-")
        self.addCleanup(directory.cleanup)
        self.work = Path(directory.name).resolve()
        self.tools = self.work / "tools"
        self.out = self.work / "stock"
        self.cfg = stock.build.load_config(SimpleNamespace(cache_enabled=False, jobs=1))
        artifacts = {}
        for name in stock.VARIANTS:
            generated = self.tools / "build" / name / "tool.gen.c"
            generated.parent.mkdir(parents=True)
            source = GENERATED if name == "baseline" else GENERATED.replace("ouro_nat(0)", "ouro_nat(1)")
            generated.write_bytes(source.encode())
            _, evidence, _ = stock.trace.prepare_shards(self.tools, generated, sha256_file(generated), self.cfg)
            artifacts[name] = evidence
        self.lookup = self.tools / "build" / "instrumented" / "trace_lookup.c"
        self.lookup.write_bytes(b"/* lookup fixture */\n")
        inputs = {"entry": stock.trace.ENTRY,
                  "sources": {name: sha256_file(stock.ROOT / name)
                              for name in (*stock.RUNTIME, *stock.trace.OBSERVER, RUNTIME_HEADER)}}
        self.input_receipt = self.tools / stock.trace.RECEIPT
        write_json_atomic(self.input_receipt, {
            "kind": stock.trace.KIND, "status": "pass", "inputs": inputs, "inputs_sha256": hash_json(inputs),
            "binaries": artifacts, "emitted_sha256": artifacts["baseline"]["generated_sha256"],
            "lookup_source_sha256": sha256_file(self.lookup),
        })

    def compile_fixture(self, _cfg, *, sources, output, object_dir, report_path, **_options):
        self.assertEqual(_options["link_libraries"], stock.native.LOOPBACK_LIBRARIES)
        rows = []
        for index, (label, source) in enumerate(sources):
            stamp = object_dir / f"{output.stem}-{index}.cmdhash"
            dependencies = [source, stock.ROOT / RUNTIME_HEADER]
            header = source.with_name(HEADER)
            if header.is_file():
                dependencies.append(header)
            if label == stock.STOCK_MAIN:
                dependencies.append(stock.ROOT / stock.BOOTSTRAP)
            digests = {stock.build.path_key(path): sha256_file(path) for path in dependencies}
            key = stock.build.path_key(source)
            row = {"label": label, "source": key, "cmdhash": stock.build.rel(stamp), "object_sha256": digests[key]}
            write_json_atomic(stamp, {**row, "kind": "ouro.c-object.v2", "compiler_id": COMPILER_ID,
                                      "dependencies": digests})
            rows.append(row)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(output.name.encode())
        report = {"sources": rows, "compiler_id": COMPILER_ID, "link": {"output_sha256": sha256_file(output)}}
        write_json_atomic(report_path, report)
        return report

    def build(self, compile_c=None):
        with (patch.object(stock, "host_settings", return_value={"compiler_id": COMPILER_ID, "jobs": 1}),
              patch.object(stock.build, "build_c_executable", side_effect=compile_c or self.compile_fixture)):
            return stock.build_stock(self.tools, self.out, self.cfg, stock.ROOT / "Ouro.seal")

    def test_variant_entries_and_input_receipt_on_repeat(self):
        files = {path: (path.stat().st_mtime_ns, sha256_file(path))
                 for path in self.tools.rglob("*") if path.is_file()}
        for _ in range(2):
            receipt = read_json_object(self.build())
            self.assertEqual(receipt["status"], "pass")
            self.assertEqual(receipt["trace_build_sha256"], sha256_file(self.input_receipt))
            for name in stock.VARIANTS:
                variant = receipt["binaries"][name]
                self.assertEqual(sha256_file(self.out / variant["path"]), variant["sha256"])
                labels = {row["label"] for row in read_json_object(self.out / variant["c_report"]["path"])["sources"]}
                self.assertIn(stock.BACKEND, labels)
                self.assertNotIn(stock.trace.PROGRAM_MAIN, labels)
                self.assertIn(stock.BOOTSTRAP if name == "baseline" else stock.STOCK_MAIN, labels)
                self.assertEqual(labels.intersection(stock.trace.OBSERVER),
                                 set(stock.trace.OBSERVER) if name == "instrumented" else set())
                self.assertEqual(variant["c_dependencies"][stock.BOOTSTRAP], sha256_file(stock.ROOT / stock.BOOTSTRAP))
        self.assertEqual(files, {path: (path.stat().st_mtime_ns, sha256_file(path))
                                 for path in self.tools.rglob("*") if path.is_file()})

    def test_rejects_changed_trace_header_before_compiling(self):
        header = self.tools / "build" / "baseline" / "shards" / HEADER
        header.write_bytes(b"/* wrong trace header */\n")
        with patch.object(self, "compile_fixture") as compile_c:
            with self.assertRaisesRegex(RuntimeError, "trace shard validation failed .*shard-hash"):
                self.build(compile_c)
            compile_c.assert_not_called()

    def test_rejects_recorded_runtime_header_drift(self):
        def compile_with_drift(cfg, **options):
            result = self.compile_fixture(cfg, **options)
            path = stock.ROOT / result["sources"][0]["cmdhash"]
            stamp = read_json_object(path)
            stamp["dependencies"][RUNTIME_HEADER] = "0" * 64
            write_json_atomic(path, stamp)
            return result

        with self.assertRaisesRegex(RuntimeError, "compiled input differs from its snapshot .*runtime/ouro_rt.h"):
            self.build(compile_with_drift)

    def test_rejects_output_inside_trace_tools(self):
        self.out = self.tools / "stock"
        with self.assertRaisesRegex(ValueError, "must be separate directories"):
            self.build()
        self.assertFalse(self.out.exists())


if __name__ == "__main__":
    unittest.main()
