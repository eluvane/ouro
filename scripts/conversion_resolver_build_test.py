#!/usr/bin/env python3

from contextlib import redirect_stderr
from io import StringIO
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import conversion_resolver_build as pair
import conversion_stock_build_test as stock_fixtures
from repo_support import hash_json, read_json_object, sha256_bytes, sha256_file, write_json_atomic
from scoped_host_export_consumers import current_native_scoped_aliases
from scoped_host_export_routes import FLAT_HOST_EXPORT_ROUTES
from scoped_host_exports_test import source as export_source

CONTROL = pair.HEADS["module_heads"]
CANDIDATE = pair.HEADS["visibility_heads"]
ENTRY = pair.trace.ENTRY
UNITS = [CONTROL, CANDIDATE, ENTRY]
COMPILED_CALLERS = ("ouro_f43_", "ouro_f44_")
CALL = "ouro_app(ouro_app(ouro_app(ouro_g41(),arg),arg),arg)"


def visibility_fixture():
    owned = {
        (CONTROL, "module_heads"): 41, (CANDIDATE, "visibility_heads"): 42,
        (CONTROL, "module_unqualified_maps"): 43, (CONTROL, "module_scope_maps"): 44,
        (ENTRY, "main"): 45,
    }
    for _, name, owners in FLAT_HOST_EXPORT_ROUTES:
        for owner in UNITS:
            if owner in owners:
                owned.setdefault((owner, name), 41 + len(owned))
    sources = {owner: "" for owner in UNITS}
    rows = []
    for (owner, name), gid in owned.items():
        sources[owner] += f"def {name} : Nat := Z;\n"
        label = name if owner == ENTRY else f"_ouro_m_{UNITS.index(owner)}_{name}"
        rows.append((label, gid))
    sources[ENTRY] = ('import "../../../compiler/module_registry.ouro", "visibility.ouro";\n'
                      "-- Источник\nprivate def local_only : Nat := Z;\n" + sources[ENTRY])
    text = export_source(rows, arities={41: 3, 42: 3})
    text = text.replace("return ouro_clos(ouro_f0_0_41_,env);", "return ouro_fix(ouro_f0_0_41_,env);", 1)
    for symbol in COMPILED_CALLERS:
        old = (f"static ouro_v *{symbol}(ouro_env *env0,ouro_v *arg){{"
               "ouro_env *env=ouro_cons(arg,env0);(void)env;return arg;}")
        text = text.replace(old, old.replace("return arg;", f"return {CALL};"), 1)
    text = current_native_scoped_aliases(text, UNITS, UNITS, ENTRY, sources)
    return text + "/* Кодировка UTF-8 */\n", sources


class VisibilityTreatmentTests(unittest.TestCase):
    def setUp(self):
        self.control, self.sources = visibility_fixture()

    def transform(self, text):
        return pair.visibility_treatment(text, UNITS, ENTRY, self.sources)

    def test_exact_getter_edit_preserves_stock_aliases_and_generated_callers(self):
        treated, binding = self.transform(self.control)
        self.assertEqual(binding["getter"], "ouro_g41")
        self.assertEqual(binding["candidate_getter"], "ouro_g42")
        self.assertEqual(binding["arity"], 3)
        self.assertEqual(binding["internal_callers"], list(COMPILED_CALLERS))
        self.assertEqual(treated, self.control.replace("ouro_c41=ouro_clos(ouro_f41_,env);",
                                                       "ouro_c41=ouro_g42();", 1))

    def test_shards_export_the_candidate_getter_and_keep_its_callback_private(self):
        treated, _ = self.transform(self.control)
        plans = pair.trace.build.GCS.backend_shards(pair.ROOT / "fixture.c", treated, Path("shards"),
                                                    "resolver-test", "0" * 64, 1, export_suffix="")
        header, = (plan for plan in plans if plan.path.suffix == ".h")
        caller, = (plan for plan in plans if plan.compile and "ouro_g41" in plan.symbols)
        candidate, = (plan for plan in plans if plan.compile and "ouro_g42" in plan.symbols)
        self.assertNotEqual(caller.path, candidate.path)
        self.assertIn(b'\n#include "backend_u__shards.h"\n', caller.content)
        self.assertIn(b"ouro_v *ouro_g42(void);", header.content)
        self.assertIn(b"ouro_c41=ouro_g42();", caller.content)
        self.assertNotIn(b"ouro_f42_", header.content)
        self.assertNotIn(b"ouro_f42_", caller.content)
        self.assertIn(b"static ouro_v *ouro_f42_", candidate.content)

    def test_rejects_bad_arity_getter_bypass_and_export_only_use(self):
        cases = (
            ('"_ouro_m_0_module_heads"', '"_ouro_m_1_module_heads"', "wrong owner or ordinal"),
            ("return ouro_fix(ouro_f0_0_41_,env);", "return arg;", "arity"),
            ("return ouro_clos(ouro_f0_0_42_,env);", "return arg;", "arity"),
            (CALL, "ouro_app(ouro_clos(ouro_f41_,env),arg)", "bypasses its canonical getter"),
            (CALL, "arg", "no internal application"),
        )
        for before, after, reason in cases:
            with self.subTest(reason=reason, before=before):
                self.assertIn(before, self.control)
                with self.assertRaisesRegex((RuntimeError, ValueError), reason):
                    self.transform(self.control.replace(before, after))


class PairedBuildTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory(prefix="ouro-resolver-build-test-")
        self.addCleanup(directory.cleanup)
        self.work = Path(directory.name).resolve()
        self.tools = self.work / "tools"
        self.out = self.work / "paired"
        self.cfg = pair.trace.build.load_config(SimpleNamespace(cache_enabled=False, jobs=1))
        self.host = {"compiler_id": stock_fixtures.COMPILER_ID, "cc_sha256": "1" * 64, "jobs": 1,
                     "object_cflags": list(pair.trace.native.EXTRA_CFLAGS)}
        control, self.sources = visibility_fixture()
        self.generated = self.tools / "build" / "baseline" / "tool.gen.c"
        self.generated.parent.mkdir(parents=True)
        self.control = control.replace("\n", "\r\n").encode()
        self.generated.write_bytes(self.control)
        _, baseline, _ = pair.trace.prepare_shards(self.tools, self.generated, sha256_bytes(self.control), self.cfg)
        instrumented = {"generated_sha256": sha256_bytes(b"instrumented generated C")}
        for mode, record in (("baseline", baseline), ("instrumented", instrumented)):
            name = mode + (".exe" if os.name == "nt" else "")
            (self.tools / name).write_bytes(mode.encode())
            record.update(path=name, sha256=sha256_bytes(mode.encode()))
        self.archived = {name: text.replace("\n", "\r\n").encode() for name, text in self.sources.items()}
        self.write_archive(self.archived)
        self.source_inputs = {
            "entry": ENTRY, "units": UNITS, "cc_sha256": self.host["cc_sha256"], "compiler_sha256": "2" * 64,
            "object_cflags": self.host["object_cflags"],
            "sources": {**{name: sha256_bytes(data) for name, data in self.archived.items()},
                        **{name: sha256_file(pair.ROOT / name) for name in pair.stock.RUNTIME}},
        }
        self.origin = self.tools / pair.trace.RECEIPT
        write_json_atomic(self.origin, {"kind": pair.trace.KIND, "status": "pass", "inputs": self.source_inputs,
                                       "inputs_sha256": hash_json(self.source_inputs),
                                       "emitted_sha256": sha256_bytes(self.control),
                                       "binaries": {"baseline": baseline, "instrumented": instrumented}})
        self.enterContext(patch.object(pair.stock, "host_settings", return_value=self.host))
        self.compile = self.enterContext(patch.object(pair.trace.build, "build_c_executable", side_effect=self.compile_fixture))

    def write_archive(self, members):
        with ZipFile(self.tools / "source-inputs.zip", "w") as archive:
            for name, data in members.items():
                archive.writestr(name, data)

    def compile_fixture(self, cfg, **options):
        return stock_fixtures.StockBuildTests.compile_fixture(self, cfg, **options)

    def build(self, change="visibility-heads"):
        pair.build_pair(self.tools, self.out, change, self.cfg, pair.ROOT / "Ouro.seal")
        return read_json_object(self.out / pair.RECEIPT)

    def test_archived_sources_are_ordered_and_bound_to_raw_source_hashes(self):
        units, sources = pair.bound_sources(self.tools, self.source_inputs)
        self.assertEqual(units, UNITS)
        self.assertEqual(sources, self.sources)
        self.write_archive({**self.archived, ENTRY: self.sources[ENTRY].encode()})
        with self.assertRaisesRegex(ValueError, "source differs from the original emission"):
            self.build()
        self.compile.assert_not_called()

    def test_rejects_duplicate_source_archive_members(self):
        with (ZipFile(self.tools / "source-inputs.zip", "a") as archive,
              self.assertWarnsRegex(UserWarning, "Duplicate name")):
            archive.writestr(ENTRY, self.archived[ENTRY])
        with self.assertRaisesRegex(ValueError, "duplicate source archive members"):
            self.build()
        self.compile.assert_not_called()

    def test_build_uses_same_stock_sources_flags_and_compiler_for_both_roles(self):
        receipt = self.build()
        self.assertEqual(receipt["status"], "pass")
        self.assertEqual(receipt["inputs_sha256"], hash_json(receipt["inputs"]))
        self.assertEqual(receipt["inputs"]["source_build"]["receipt_sha256"], sha256_file(self.origin))
        self.assertEqual(self.generated.read_bytes(), self.control)
        generated = self.out / "build" / "treatment" / "tool.gen.c"
        self.assertEqual(generated.read_bytes(), self.control.replace(b"ouro_c41=ouro_clos(ouro_f41_,env);",
                                                                      b"ouro_c41=ouro_g42();", 1))
        self.assertEqual(receipt["inputs"]["emitted_sha256"], {"control": sha256_bytes(self.control),
                                                              "treatment": sha256_file(generated)})
        control, treated = (call.kwargs for call in self.compile.call_args_list)
        for options in (control, treated):
            stock_sources = {label: path for label, path in options["sources"] if not path.is_relative_to(self.work)}
            expected = (*pair.stock.RUNTIME, pair.stock.BOOTSTRAP, pair.stock.BACKEND)
            self.assertEqual(stock_sources, {name: pair.ROOT / name for name in expected})
            self.assertEqual(options["extra_cflags"], pair.trace.native.EXTRA_CFLAGS)
        self.assertEqual(control["include_dirs"], treated["include_dirs"])
        self.assertEqual(control["jobs"], treated["jobs"])
        self.assertNotEqual(control["sources"], treated["sources"])
        for mode, artifact in receipt["binaries"].items():
            self.assertTrue(artifact["path"].startswith(f"resolver-{mode}"))
            self.assertEqual(sha256_file(self.out / artifact["path"]), artifact["sha256"])
        self.assertNotEqual(receipt["binaries"]["control"]["sha256"], receipt["binaries"]["treatment"]["sha256"])

    def test_rejects_compiler_flags_different_from_the_source_build(self):
        self.host["object_cflags"] = [*self.host["object_cflags"], "-DDIFFERENT_FIXTURE_FLAG"]
        with self.assertRaisesRegex(ValueError, "compiler or object flags differ"):
            self.build()
        self.compile.assert_not_called()

    def test_refuses_unknown_treatment_before_compilation(self):
        with self.assertRaisesRegex(ValueError, "unknown compiler treatment"):
            self.build("unknown")
        self.compile.assert_not_called()

    def test_refuses_identical_link_results(self):
        def link_same(cfg, **options):
            report = self.compile_fixture(cfg, **options)
            options["output"].write_bytes(b"identical binary")
            report["link"]["output_sha256"] = sha256_file(options["output"])
            write_json_atomic(options["report_path"], report)
            return report

        self.compile.side_effect = link_same
        with self.assertRaisesRegex(ValueError, "paired images are identical"):
            self.build()
        self.assertFalse((self.out / pair.RECEIPT).exists())
        self.assertEqual(list(self.out.glob("resolver-*")), [])

    def test_input_hashes_detect_receipt_and_treatment_drift_after_reading(self):
        transform = pair.visibility_treatment
        prepare = pair.trace.prepare_shards

        def changed_receipt(*args):
            result = transform(*args)
            self.origin.write_bytes(self.origin.read_bytes() + b"\n")
            return result

        def changed_treatment(out, generated, digest, cfg):
            result = prepare(out, generated, digest, cfg)
            generated.write_bytes(generated.read_bytes() + b"\r\n")
            return result

        for owner, name, replacement, artifact in (
                (pair, "visibility_treatment", changed_receipt, self.origin.name),
                (pair.trace, "prepare_shards", changed_treatment, self.generated.name)):
            with (self.subTest(artifact=artifact), patch.object(owner, name, side_effect=replacement),
                  redirect_stderr(StringIO())):
                self.out = self.work / artifact
                argv = ["--tools", str(self.tools), "--out", str(self.out), "--variant", "visibility-heads",
                        "--no-cache", "--jobs", "1"]
                self.assertEqual(pair.main(argv), 1)
                failed = read_json_object(self.out / pair.RECEIPT)
                self.assertEqual(failed["status"], "failed")
                self.assertIn("compiled input changed", failed["error"])
                self.assertIn(artifact, failed["error"])
                self.assertEqual(list(self.out.glob("resolver-*")), [])


if __name__ == "__main__":
    unittest.main()
