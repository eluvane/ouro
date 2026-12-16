import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fast_check_inventory import ENTRY, inventory_issues, native_law_issues


def row(path, evidence="docs/README.md", constructor="host_script"):
    return f'{constructor} "{path}" "role" "reason" (["{evidence}"] : List String)'


class InventoryTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.entry = self.root / ENTRY
        self.entry.parent.mkdir(parents=True)

    def check(self, source, paths):
        self.entry.write_text(source, encoding="utf-8")
        return inventory_issues(self.root, paths)

    def test_native_cli_law_count_and_duplicate_names(self):
        import frontend_native_process as observer

        source = observer.CLI_ENTRIES[2]
        fixture = self.root / source
        fixture.parent.mkdir()
        first = 'MkPair String Bool "native-cli-args/one" True\n'
        with patch.object(observer, "ROOT", self.root), patch.object(observer, "CLI_LAW_COUNT", 2):
            for text in (first, first + first):
                fixture.write_text(text, encoding="utf-8")
                self.assertIn("2 ordered laws", native_law_issues([source])[0])
            fixture.write_text(first + first.replace("one", "two"), encoding="utf-8")
            self.assertEqual(native_law_issues([source]), [])

    def test_only_reached_row_paths_register_scripts(self):
        missing = ["scripts/enum_list_check.py", "scripts/frontend_directive_diagnostics.py",
                   "scripts/win32_file_layout.py", "tests/pe_buffer_audit.py"]
        rows = [row("scripts/driver.sh", missing[0]), row("scripts/check.py", missing[1])]
        unused = self.entry.with_name("host_inventory_unused.ouro")
        unused.write_text(f'def unused : List HostPath := [{row(missing[2])}];', encoding="utf-8")
        source = (f'import "{unused.name}";\n-- {row(missing[3])}\n'
                  f'def host_bound_paths : List HostPath := [{", ".join(rows)}];')
        self.assertEqual(self.check(source, [*reversed(missing), "docs/README.md", "scripts/check.py", "scripts/driver.sh"]),
                         [f"{path}: missing from host script inventory" for path in missing])

    def test_stale_duplicate_and_reappearing_retired(self):
        rows = [row("scripts/live.py"), row("scripts/extra.py"), row("scripts/live.py"),
                row("scripts/old.py", constructor="removed_dead_script")]
        self.assertEqual(self.check(f'def host_bound_paths : List HostPath := [{", ".join(rows)}];',
                                    ["scripts/old.py", "scripts/live.py"]), [
                                        "scripts/extra.py: host script inventory entry has no file",
                                        "scripts/live.py: duplicate host script inventory entry",
                                        "scripts/old.py: retired host script exists",
                                    ])

    def test_smith_rows_follow_the_map_values(self):
        source = '''
def host_smith_path (relative : String) : HostPath :=
  match str_eq relative "special.py" with
  | True => host_script "different.py" "role" "reason" (["unused.py"] : List String)
  | False => host_script (str_concat "smith/" relative) "role" "reason" (["missing.py"] : List String)
  end;
def live : List HostPath := map String HostPath host_smith_path (["special.py", "run.py"] : List String);
def old : List HostPath := map String HostPath
  (fun (relative : String) => removed_dead_script (str_concat "old/" relative) "role" "reason" ([] : List String))
  (["task.py", "deleted.py"] : List String);
def host_bound_paths : List HostPath := append HostPath live (Cons HostPath
  (MkHostPath "migrate" "extra.sh" "role" (Just String "main.ouro") "partial" "not-removable" "reason" ([] : List String)) old);
'''
        self.assertEqual(self.check(source, ["different.py", "smith/run.py", "extra.sh", "old/task.py", "missing.py"]), [
            "missing.py: missing from host script inventory", "old/task.py: retired host script exists",
        ])

    def test_new_expression_and_recursive_reference_are_reported(self):
        for expression in ("if True then [] else []", "host_bound_paths", '[unrecognized "test.py"]'):
            with self.subTest(expression=expression):
                result = self.check(f"def host_bound_paths : List HostPath := {expression};", [])
                self.assertEqual(len(result), 1)
                self.assertIn("incomplete host script inventory check", result[0])

    def test_missing_inventory_module_names_the_input(self):
        issues = self.check('import "host_inventory_missing.ouro"; def host_bound_paths := [];', [])
        self.assertEqual(len(issues), 1)
        self.assertIn("host_inventory_missing.ouro: cannot read inventory module", issues[0])
        self.assertNotIn(str(self.root), issues[0])


if __name__ == "__main__":
    unittest.main()
