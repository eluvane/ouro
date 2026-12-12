"""Verify PR-only tool preparation and native consumer entry points."""
from __future__ import annotations

from functools import partial
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

import ci_gate
import ci_prepared_tools as prepared
from ci_plan import compiler_workflow_job
from ourosmith.host import shell
from ourosmith.limits import clean_env


ROOT = Path(__file__).resolve().parents[1]


class SuiteCacheTests(unittest.TestCase):
    def test_cache_modes_limit_protocol_and_release_jobs(self):
        def check(name, content):
            failures = []
            header, _, jobs = content.partition("\njobs:\n")
            default = re.findall(r"^cache-mode:[ \t]*(.*)$", header, re.MULTILINE)
            if default != (["none"] if name == "release" else []):
                failures.append(f"{name}: unexpected default cache access {default}")
            for job_id in re.findall(r"^  ([a-z0-9-]+):$", jobs, re.MULTILINE):
                job = ci_gate.workflow_job(content, job_id)
                declared = re.findall(r"^    cache-mode:[ \t]*(.*)$", job, re.MULTILINE)
                if name == "release":
                    expected = ["read"] if job_id == "full" else ["none"]
                    actual = declared or default
                else:
                    # The mixed-trigger writers inherit the event or reusable caller's cache token.
                    writer = "uses: actions/cache/save@" in job or "uses: ./.github/actions/pr-compiler-group" in job
                    expected = [] if writer else ["read"] if "uses: actions/cache/restore@" in job else ["none"]
                    actual = declared
                if actual != expected:
                    failures.append(f"{name}/{job_id}: cache access {actual}, expected {expected}")
            return failures

        for name, file, mutations in (
            ("pr", "ouro-pr.yml", (
                ("docs", "    cache-mode: read\n", "    cache-mode: write-only\n"),
                ("paths", "    cache-mode: none\n", ""),
                ("prepare-smith", "    cache-mode: none\n", ""),
                ("stage-fixpoint", "    runs-on:", "    cache-mode: read\n    runs-on:"),
                ("prepared-nightly", "    runs-on:", "    cache-mode: read\n    runs-on:"),
                ("editor", "    name: Editor\n", "    name: Editor\n    cache-mode: write\n"),
            )),
            ("full", "ouro-nightly-full.yml", (
                ("host-compiler", "    runs-on:", "    cache-mode: write\n    runs-on:"),
                ("validation", "    runs-on:", "    cache-mode: read\n    runs-on:"),
                ("api-generation", "    cache-mode: read\n", "    cache-mode: none\n"),
            )),
            ("release", "ouro-release.yml", (
                ("", "\ncache-mode: none\n", "\ncache-mode: write\n"),
                ("full", "    cache-mode: read\n", ""),
                ("full", "    cache-mode: read\n", "    cache-mode: write-only\n"),
                ("publish", "    runs-on:", "    cache-mode: read\n    runs-on:"),
            )),
        ):
            with self.subTest(workflow=name):
                content = (ROOT / ".github/workflows" / file).read_text(encoding="utf-8")
                self.assertEqual(ci_gate.workflow_regression_failures(partial(check, name), content, mutations), [])

    def test_only_matching_gates_use_the_pretest_packet(self):
        action = (ROOT / ".github/actions/pr-compiler-group/action.yml").read_text(encoding="utf-8")
        workflow = (ROOT / ".github/workflows/ouro-pr.yml").read_text(encoding="utf-8")
        known = {gate.name for gate in ci_gate.gates()} | ci_gate.SCOPED_PR_GATES
        cases = (("analyzer", "analyzer-drive", "analyzer"), ("lint", "lint", "lint-fixtures"))
        jobs = {"analyzer": ["analyze-precision-affected"], "lint-fixtures": ["lint-fixtures"], "checks-language-tools": ["fix"]}
        shared = prepared.prepared_families(jobs)
        self.assertEqual(shared["analyzer-drive"], ["analyzer", "checks-language-tools"])
        self.assertEqual(shared["lint"], ["checks-language-tools", "lint-fixtures"])
        paths = ci_gate.workflow_job(workflow, "paths")
        digest = ci_gate.workflow_step(paths, "Hash tracked suite inputs")
        self.assertEqual(ci_gate.workflow_field(digest, "uses", 8), "./.github/actions/suite-cache-key")
        self.assertEqual(ci_gate.workflow_field(paths, "suite_cache_digest", 6), "${{ steps.suite-cache.outputs.digest }}")
        restore = action.split("    - name: Restore cache", 1)[1].split("\n    - name:", 1)[0]
        self.assertEqual(ci_gate.workflow_field(restore, "SUITE_CACHE_PREFIX", 8),
                         "ouro-pr-suite-v3-${{ runner.os }}-${{ runner.arch }}-${{ fromJSON(inputs.row).group }}.${{ inputs.compiler-key }}.")
        self.assertEqual(ci_gate.workflow_field(restore, "key", 8), "${{ env.SUITE_CACHE_PREFIX }}${{ inputs.suite-cache-digest }}")
        for key, family, producer in cases:
            with self.subTest(family=family):
                before, after = action.index("    - name: Prepare or restore " + family), action.index("    - name: Install verified " + family)
                self.assertLess(action.index("    - name: Verify and install host compiler"), before)
                self.assertLess(before, after)
                self.assertLess(after, action.index("    - name: Restore cache"))
                self.assertLess(after, action.index("    - name: Run checks"))
                setup = action[before:after]
                self.assertIn("!fromJSON(inputs.row)." + family.replace("-", "_") + " &&", setup)
                self.assertIn("github.event_name == 'pull_request' && github.event.pull_request.head.repo.full_name == github.repository", setup)
                self.assertIn("(inputs.prepared-tools-mode == 'enabled' || inputs.prepared-tools-mode == 'with-smith')", setup)
                self.assertNotIn("vars.", setup)
                self.assertIn(f"fromJSON(inputs.row).group == '{producer}' && 'suite-producer' || 'suite-consumer'", setup)
                gates = set(re.findall(r"contains\(fromJSON\(inputs.row\).gates, '([^']+)'\)", setup))
                if "startsWith(fromJSON(inputs.row).group, 'lint-production-')" in setup:
                    gates.update(gate for gate in known if gate.startswith("lint-production-"))
                self.assertEqual(gates, {gate for gate in known if prepared.consumes(family, gate)})
                install = action[after:].split("\n    - name:", 1)[0]
                self.assertIn("if: ${{ steps." + key + "-cache.outputs.sha256 != '' }}", install)
                self.assertIn(f"import --family {family} --archive _build/ci/prepared/{family}.zip", install)
                self.assertIn(' --sha256 "$TOOL_SHA256" --gates-json "$GATES"', install)
                self.assertIn("steps." + key + "-cache.outputs.cache-published == 'true' && steps." + key + "-cache.outputs.input-key", action)
                demand = prepared.prepared_families({producer: ci_gate.HOSTED_PR_GROUPS[producer], "checks-parity": ["parity"]})
                self.assertFalse(demand[family])
                dedicated = ci_gate.workflow_job(workflow, "prepare-" + family)
                self.assertIn("Prepared tool cache ${{ steps.tools.outputs.input-key }} ${{ steps.tools.outputs.sha256 }}", dedicated)
                for job_id in sorted({"quick-firewall", compiler_workflow_job(producer, demand)}):
                    job = ci_gate.workflow_job(workflow, job_id)
                    seal = "Prepared tool cache ${{ steps.compiler.outputs." + key + "-key }} ${{ steps.compiler.outputs." + key + "-sha256 }}"
                    self.assertIn("actions: read", job)
                    self.assertLess(job.index("      - name: Run compiler validation"), job.index(seal))
                    self.assertIn("steps.compiler.outputs." + key + "-key != '' && steps.compiler.outputs." + key + "-sha256 != ''", job)

    def test_native_launchers_reject_a_bad_receipt_and_build_on_a_cold_miss(self):
        sh = shell()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            scripts = root / "scripts"
            scripts.mkdir()
            (root / "_build/c").mkdir(parents=True)
            for name in ("lint_suite.sh", "analyze_precision_suite.sh"):
                shutil.copyfile(ROOT / "scripts" / name, scripts / name)
            (scripts / "python.sh").write_text("", encoding="utf-8")
            (scripts / "quality_shadow.py").write_text("", encoding="utf-8")
            (scripts / "quality_timing.sh").write_text(
                "quality_clock_ms() { echo 0; }\nquality_timing_finish() { :; }\nquality_shadow_init() { :; }\n",
                encoding="utf-8")
            (scripts / "build_tool.sh").write_text(
                'printf "build %s\\n" "$1" >> trace\n[ "$1" = tools/analyze/main.ouro ] || exit 42\n', encoding="utf-8")
            (scripts / "native_tool_build.py").write_text(
                "from pathlib import Path\nimport sys\nwith Path('trace').open('a') as log:\n"
                "    print('verify', sys.argv[1], sys.argv[-1], file=log)\nraise SystemExit(43)\n", encoding="utf-8")
            for program, flag, entry, phase in (
                ("lint_suite.sh", "OURO_PR_LINT_TOOLS", "tools/clippy/main.ouro", "--phase=shed"),
                ("lint_suite.sh", "OURO_PR_LINT_TOOLS", "tools/clippy/main.ouro", "--phase=clippy"),
                ("analyze_precision_suite.sh", "OURO_PR_ANALYZER_DRIVE", "tools/analyze/drive_main.ouro", "--profile=contracts"),
            ):
                for path, expected in (("", "build"), ("/other/checkout", "build"), ("current", "verify")):
                    with self.subTest(entry=entry, path=path, phase=phase):
                        trace = root / "trace"
                        trace.unlink(missing_ok=True)
                        env = clean_env()
                        env.update(PYTHON=Path(sys.executable).as_posix(), OURO_C_BUILD_DIR="_build/c", OURO_CACHE="1",
                                   PATH=str(sh.parent) + os.pathsep + os.environ.get("PATH", ""), **{flag: path})
                        command = f'if [ "${flag}" = current ]; then export {flag}="$(pwd -P)/_build/c"; fi\nsh scripts/{program} {phase}'
                        result = subprocess.run([sh, "-c", command], cwd=root, env=env,
                                                capture_output=True, text=True, timeout=15, check=False)
                        self.assertEqual(result.returncode, (43 if expected == "verify" else 42) if program == "lint_suite.sh" else 1,
                                         result.stderr)
                        calls = trace.read_text(encoding="utf-8").splitlines()
                        prefix = ["build tools/analyze/main.ouro"] if program == "analyze_precision_suite.sh" else []
                        self.assertEqual(calls, [*prefix, f"{expected} {entry}" + (" --verify-published" if expected == "verify" else "")])


if __name__ == "__main__":
    unittest.main()
