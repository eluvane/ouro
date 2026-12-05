#!/usr/bin/env python3

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import conversion_lower_binding as binding
from scoped_host_export_consumers import current_native_scoped_aliases
from scoped_host_exports_test import source as export_source

REPO = Path(__file__).resolve().parents[1]
ABI = "compiler/pipeline_abi.ouro"
BASE = "compiler/base.ouro"
TYPES = "std/types.ouro"
ENTRY = "compiler/experiment.ouro"
UNITS = (TYPES, BASE, ABI, binding.OWNER, ENTRY)
EXPORT = f"_ouro_m_{UNITS.index(binding.OWNER)}_lookup_ctor"


def fixture_c(sources):
    rows = [(EXPORT, 41), ("_ouro_m_3_ctor_nameId", 42), ("_ouro_m_1_eqNat", 43),
            ("_ouro_m_2_empty_intern", 44), ("_ouro_m_2_source_result_comp", 45)]
    text = export_source(rows, arities={41: 2})
    text = text.replace("return ouro_clos(ouro_f0_41_,env);", "return ouro_fix(ouro_f0_41_,env);", 1)
    header = "(ouro_env *env0,ouro_v *arg){ouro_env *env=ouro_cons(arg,env0);(void)env;return "
    final = f"static ouro_v *ouro_f0_41_{header}"
    text = text.replace(final + "arg;}", final +
        "ouro_case(ouro_get(env,0),2,(ouro_v *[]){ouro_thunk(ouro_t1_0_0_41_,env),"
        "ouro_clos(ouro_f2_0_0_41_,env)});}", 1)
    text += (f"static ouro_v *ouro_f0_2_0_0_41_{header}"
             "ouro_case(ouro_app(ouro_app(ouro_g43(),ouro_app(ouro_g42(),ouro_get(env,1))),"
             "ouro_get(env,4)),2,(ouro_v *[]){ouro_thunk(ouro_t1_0_0_2_0_0_41_,env),"
             "ouro_thunk(ouro_t2_0_0_2_0_0_41_,env)});}\n")
    return current_native_scoped_aliases(text, UNITS, UNITS, ENTRY, sources)


class LowerCtorBindingTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory(prefix="ouro-conversion-lower-binding-")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.enterContext(patch.object(binding.frontend, "ROOT", self.root))
        self.sources = {
            TYPES: "",
            BASE: 'import "../std/types.ouro";\n',
            ABI: 'import "../std/types.ouro";\ndef empty_intern : Nat := Z;\ndef source_result_comp : Nat := Z;\n',
            binding.OWNER: 'import "base.ouro", "pipeline_abi.ouro";\n',
            ENTRY: 'import "lower_env.ouro";\ndef main : Nat := Z;\n',
        }
        for owner, _, _, shape in binding.PRIMITIVE_SHAPES:
            self.sources[owner] += shape + "\n"
        for owner, _, shape in binding.frontend.LOWER_CTOR_LOOKUP_SOURCE_SHAPES:
            self.sources[owner] += shape + "\n"
        for path, text in self.sources.items():
            self.write(path, text)
        self.write(binding.RUNTIME, (REPO / binding.RUNTIME).read_text(encoding="utf-8"))
        self.c = fixture_c(self.sources)

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def apply(self, text=None, units=UNITS):
        return binding.lower_ctor_treatment(self.c if text is None else text, units, ENTRY, self.sources)

    def test_installs_exact_flat_binding_with_original_aliases(self):
        installed, evidence = self.apply()
        self.assertIn("ouro_c41=ouro_wrap_lower_ctor_lookup(ouro_clos(ouro_f41_,env));", installed)
        self.assertEqual(installed.count(binding.WRAPPER), 2)
        self.assertEqual(evidence["export"], EXPORT)
        self.assertEqual(evidence["export_index"], 0)
        self.assertEqual(evidence["getter"], "ouro_g41")
        self.assertEqual(evidence["dependencies"], {"ctor_nameId": "ouro_g42", "eqNat": "ouro_g43"})
        self.assertTrue(evidence["source_contract"]["capability"])
        with self.assertRaisesRegex(RuntimeError, "already wrapped"):
            self.apply(installed)

    def test_rejects_wrong_owner_curry_step_and_original_comparator(self):
        cases = (
            (EXPORT, "_ouro_m_1_lookup_ctor", "wrong owner or ordinal"),
            ("return ouro_fix(ouro_f0_41_,env);", "return ouro_clos(ouro_f0_41_,env);", "curry or list step"),
            ("ouro_get(env,0),2,", "ouro_get(env,0),1,", "curry or list step"),
            ("ouro_app(ouro_g43(),ouro_app", "ouro_app(ouro_g42(),ouro_app", "curry or list step"),
        )
        for old, new, error in cases:
            with self.subTest(old=old), self.assertRaisesRegex(RuntimeError, error):
                self.assertIn(old, self.c)
                self.apply(self.c.replace(old, new, 1))

    def test_rejects_changed_source_order_snapshot_and_shape(self):
        with self.assertRaisesRegex(RuntimeError, "closure or order differs"):
            self.apply(units=(TYPES, ABI, BASE, binding.OWNER, ENTRY))
        original = self.sources[binding.OWNER]
        changed = original.replace("| True => Just CtorInfo c", "| True => Nothing CtorInfo")
        self.assertNotEqual(original, changed)
        self.write(binding.OWNER, changed)
        with self.assertRaisesRegex(RuntimeError, "differs from the captured input"):
            self.apply()
        self.sources[binding.OWNER] = changed
        with self.assertRaisesRegex(RuntimeError, "lower ctor lookup source shape changed"):
            self.apply()

    def test_requires_wrapper_in_flat_runtime(self):
        self.write(binding.RUNTIME, "#ifndef OURO_FE_FLAT_EXPORTS\n#endif\n")
        with self.assertRaisesRegex(RuntimeError, "lacks the constructor lookup wrapper"):
            self.apply()


if __name__ == "__main__":
    unittest.main()
