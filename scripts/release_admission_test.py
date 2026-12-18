#!/usr/bin/env python3
"""Contract cases for release admission without a host compiler or network."""
from __future__ import annotations

import io
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import release_admission as admission
import release_package as package
from repo_support import read_json_object, sha256_bytes, write_json_atomic

SHA = "a" * 40
DIGEST = "b" * 64
VERSION = "0.1.0"


class SnapshotEvidenceTests(unittest.TestCase):
    def setUp(self):
        repository = "eluvane/ouro"
        self.enterContext(patch.dict(os.environ, GITHUB_EVENT_NAME="schedule", GITHUB_SHA=SHA,
                                     GITHUB_REF="refs/heads/main", GITHUB_REPOSITORY=repository))
        self.run_row = {"id": 9, "run_attempt": 2, "head_sha": SHA, "event": "push", "head_branch": "main",
                        "path": ".github/workflows/ouro-pr.yml", "repository": {"full_name": repository},
                        "head_repository": {"full_name": repository}, "status": "completed", "conclusion": "success"}
        self.step = {"name": "Require every selected validation job", "status": "completed", "conclusion": "success"}
        self.kernel = {"name": "Kernel", "id": 12, "run_id": 9, "run_attempt": 2, "head_sha": SHA,
                       "status": "completed", "conclusion": "success", "steps": [self.step]}
        self.api = self.enterContext(patch("ci_full_health.api"))

    def evidence(self, *, run=None, job=None, total=1):
        self.api.side_effect = [{"total_count": 1, "workflow_runs": [self.run_row | (run or {})]},
                                [{"total_count": total, "jobs": [self.kernel | (job or {})]}]]
        return admission.candidate_evidence(SHA, "skipped", "", "", "")

    def test_requires_the_latest_push_and_its_verified_kernel(self):
        self.assertEqual(self.evidence(), {"profile": "ci", "tested_sha": SHA, "workflow": self.run_row["path"],
                                          "run_id": 9, "run_attempt": 2, "kernel_job_id": 12})
        listing, jobs = self.api.call_args_list
        self.assertEqual(listing.args, ("repos/eluvane/ouro/actions/workflows/ouro-pr.yml/runs", "event=push",
                                        "branch=main", "per_page=1", "head_sha=" + SHA))
        self.assertEqual(jobs.args[0], "repos/eluvane/ouro/actions/runs/9/attempts/2/jobs")
        self.assertTrue(jobs.kwargs["pages"])

    def test_refuses_unrelated_or_incomplete_ci(self):
        for change in ({"head_sha": "c" * 40}, {"head_branch": "topic"}, {"event": "pull_request"},
                       {"path": "other.yml"}, {"head_repository": {"full_name": "fork/ouro"}},
                       {"status": "queued"}, {"conclusion": "failure"}, {"run_attempt": 0}):
            with self.subTest(run=change), self.assertRaises(ValueError):
                self.evidence(run=change)
        for change in ({"run_attempt": 1}, {"run_id": 8}, {"head_sha": "c" * 40}, {"name": "Other"},
                       {"conclusion": "skipped"}, {"steps": []}, {"steps": [self.step, self.step]},
                       {"steps": [self.step | {"conclusion": "failure"}]}):
            with self.subTest(job=change), self.assertRaises(ValueError):
                self.evidence(job=change)
        with self.assertRaises(ValueError):
            self.evidence(total=2)
        self.api.side_effect = [{"total_count": 0, "workflow_runs": []}]
        with self.assertRaises(ValueError):
            admission.candidate_evidence(SHA, "skipped", "", "", "")

    def test_published_manual_snapshot_requires_the_same_push_as_the_schedule(self):
        scheduled = self.evidence()
        with patch.dict(os.environ, GITHUB_EVENT_NAME="workflow_dispatch", RELEASE_SNAPSHOT="true"):
            self.assertEqual(self.evidence(), scheduled)
            for change in ({"head_sha": "c" * 40}, {"conclusion": "failure"}, {"status": "in_progress"}):
                with self.subTest(change=change), self.assertRaises(ValueError):
                    self.evidence(run=change)
            with patch.dict(os.environ, GITHUB_REF="refs/heads/topic"), self.assertRaises(ValueError):
                self.evidence()

    def test_ci_cannot_replace_full_for_tags_or_package_builds(self):
        for event in ("workflow_dispatch", "push"):
            with patch.dict(os.environ, GITHUB_EVENT_NAME=event, RELEASE_SNAPSHOT="true" if event == "push" else "false"):
                with self.assertRaises(ValueError):
                    self.evidence()
                self.assertEqual(admission.candidate_evidence(SHA, "success", SHA, DIGEST, "true")["profile"], "full")
        for change in ({"GITHUB_SHA": "c" * 40}, {"GITHUB_REF": "refs/tags/v1.0.0"}, {"GITHUB_REPOSITORY": "fork/ouro"}):
            with patch.dict(os.environ, change), self.assertRaises(ValueError):
                self.evidence()
        with self.assertRaises(ValueError):
            admission.candidate_evidence(SHA, "failure", "", "", "")
        self.api.assert_not_called()


class FullEvidenceTests(unittest.TestCase):
    def test_only_a_complete_success_on_the_candidate_is_admitted(self):
        args = {"source_sha": SHA, "result": "success", "tested_sha": SHA, "manifest_sha256": DIGEST, "complete": "true"}
        self.assertEqual(admission.full_evidence(**args), {"profile": "full", "tested_sha": SHA, "manifest_sha256": DIGEST})
        for changes in (
            {"source_sha": "main"}, {"tested_sha": "c" * 40}, {"tested_sha": ""}, {"manifest_sha256": ""},
            {"manifest_sha256": "kernel"}, {"complete": "false"}, {"complete": ""},
            *({"result": status} for status in ("", "skipped", "cancelled", "failure", "timed_out", "in_progress")),
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                admission.full_evidence(**(args | changes))


class ArchiveMemberTests(unittest.TestCase):
    def test_refuse_wrong_member_type_mode_name_or_bytes(self):
        name = "toolchain/bin/ouro"

        def member(path=name, mode=0o755, regular=True, data=b"wrapper", size=7):
            return path, mode, size, regular, lambda: io.BytesIO(data)

        expected = {"bin/ouro": admission.PackageMember(sha256_bytes(b"wrapper"), 7, 0o755)}
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            admission.verify_members("archive", [member()], "toolchain", expected, root)
            self.assertEqual((root / "bin/ouro").read_bytes(), b"wrapper")
        for entries in (
            [], [member(), member()], [member("other/bin/ouro")], [member("toolchain/../bin/ouro")],
            [member(regular=False)], [member(mode=0o644)], [member(size=8)], [member(data=b"changed")],
        ):
            with self.subTest(entries=entries), self.assertRaises(ValueError):
                admission.verify_members("archive", entries, "toolchain", expected, None)


@unittest.skipUnless(os.name == "nt", "requires Windows cmd.exe")
class WindowsWrapperTests(unittest.TestCase):
    child_script = "import sys\nprint(sys.argv[2])\nraise SystemExit(int(sys.argv[1]))\n"

    def setUp(self):
        work = tempfile.TemporaryDirectory(prefix="ouro wrapper ")
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.bin_dir = self.root / "bin"
        self.bin_dir.mkdir()
        (self.bin_dir / "ouro.cmd").write_bytes(package.windows_wrapper_text().encode("ascii"))
        python_exe = Path(sys.base_exec_prefix) / Path(sys.executable).name
        shutil.copyfile(python_exe, self.bin_dir / "bash.exe")
        system_dir = Path(os.environ["SystemRoot"]) / "System32"
        self.cmd = system_dir / "cmd.exe"
        self.env = os.environ | {
            "PATH": os.pathsep.join((str(self.bin_dir), sys.base_prefix, str(system_dir))),
            "PYTHONHOME": sys.base_prefix,
        }
        self.env.pop("ERRORLEVEL", None)

    def assert_wrapper_result(self, arguments, code):
        result = subprocess.run(
            rf'cmd.exe /d /s /v:off /c ""bin\ouro.cmd" {arguments} "argument with ! and spaces""',
            executable=self.cmd, cwd=self.root, env=self.env,
            capture_output=True, text=True, timeout=10, check=False,
        )
        self.assertEqual(result.stderr, "")
        self.assertEqual(result.stdout, "argument with ! and spaces\n")
        self.assertEqual(result.returncode, code)

    def test_bash_exit_status_and_quoted_argument(self):
        scripts = self.root / "scripts"
        scripts.mkdir()
        (scripts / "ouro1.sh").write_text(self.child_script, encoding="ascii")
        for code in (0, 7):
            with self.subTest(code=code):
                self.assert_wrapper_result(str(code), code)
        self.env["ERRORLEVEL"] = "42"
        self.assert_wrapper_result("7", 7)

    def test_build_tools_use_the_packaged_compiler(self):
        scripts = self.root / "scripts"
        scripts.mkdir()
        (scripts / "ouro1.sh").write_text(
            "import os\n"
            "from pathlib import Path\n"
            "exe = Path.cwd() / 'bin' / 'ouro1.exe'\n"
            "assert Path(os.environ['OURO1_COMPILER']) == exe\n"
            "assert Path(os.environ['OURO_BUILD_TOOL_COMPILER']) == exe\n"
            + self.child_script, encoding="ascii",
        )
        self.env["OURO_BUILD_TOOL_COMPILER"] = "stale compiler"
        self.assert_wrapper_result("0", 0)

    def test_compiler_exit_status_when_bash_script_is_missing(self):
        shutil.copyfile(self.bin_dir / "bash.exe", self.bin_dir / "ouro1.exe")
        (self.root / "compiler fixture.py").write_text(self.child_script, encoding="ascii")
        self.assert_wrapper_result('"compiler fixture.py" 7', 7)


@unittest.skipUnless(os.name == "posix", "requires a POSIX shell")
class PosixWrapperTests(unittest.TestCase):
    def test_build_tools_use_the_packaged_compiler(self):
        with tempfile.TemporaryDirectory(prefix="ouro wrapper ") as work:
            root = Path(work)
            (root / "scripts").mkdir()
            binary_dir = root / "bin"
            binary_dir.mkdir()
            wrapper = binary_dir / "ouro"
            wrapper.write_text(package.posix_wrapper_text(), encoding="utf-8")
            dispatch = root / "scripts/ouro1.sh"
            dispatch.write_text('test "$OURO1_COMPILER" = "$OURO_ROOT/bin/ouro1" && '
                                'test "$OURO_BUILD_TOOL_COMPILER" = "$OURO1_COMPILER"\n', encoding="utf-8")
            result = subprocess.run(["/bin/sh", wrapper, "check", "case.ouro"], cwd=root.parent,
                                    env=os.environ | {"OURO_BUILD_TOOL_COMPILER": "stale compiler"}, check=False)
            self.assertEqual(result.returncode, 0)


class AssemblyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.metadata = root / "metadata"
        self.manifest_name = f"ouro-{VERSION}-release-manifest.json"
        self.packages = root / "packages"
        self.output = root / "output"
        self.validation = admission.full_evidence(SHA, "success", SHA, DIGEST, "true")
        write_json_atomic(self.metadata / self.manifest_name, {
            "kind": package.REPORT_KIND, "package": package.PACKAGE_NAME, "version": VERSION,
            "git_commit": SHA, "dirty": False, "published_artifacts": package.required_published_names(VERSION),
        })
        for host in package.TOOLCHAIN_PLATFORMS:
            directory = self.packages / f"toolchain-{host}"
            directory.mkdir(parents=True)
            archives = {}
            for name in package.toolchain_archive_names(VERSION, host):
                data = name.encode("ascii") * 3
                (directory / name).write_bytes(data)
                archives[name] = sha256_bytes(data)
            write_json_atomic(directory / admission.PLATFORM_REPORT, {
                "kind": admission.PLATFORM_KIND, "platform": host, "source_sha": SHA,
                "bootstrap_key": DIGEST, "compiler_sha256": DIGEST, "archives": archives,
                "probe_exit_codes": dict(admission.SMOKE_EXIT_CODES),
            })

    def assemble(self):
        admission.assemble(self.packages, self.metadata, self.output, self.validation)

    def reject(self, reason):
        with self.assertRaisesRegex(ValueError, reason):
            self.assemble()
        self.assertFalse(self.output.exists())

    def test_complete_metadata_and_exact_archive_bytes(self):
        self.assemble()
        manifest = read_json_object(self.output / self.manifest_name)
        self.assertEqual(manifest["validation"], self.validation)
        self.assertEqual(set(manifest["toolchains"]), set(package.TOOLCHAIN_PLATFORMS))
        self.assertEqual({p.name for p in self.output.iterdir()}, {self.manifest_name, *package.required_published_names(VERSION)})
        for report in manifest["toolchains"].values():
            for name, digest in report["archives"].items():
                self.assertEqual(sha256_bytes((self.output / name).read_bytes()), digest)

    def test_missing_platform_archive_or_receipt(self):
        directory = self.packages / "toolchain-windows"
        renamed = self.packages / "other"
        directory.rename(renamed)
        self.reject("platform inventory")
        renamed.rename(directory)
        for name in (*package.toolchain_archive_names(VERSION, "windows"), admission.PLATFORM_REPORT):
            with self.subTest(missing=name):
                path = directory / name
                data = path.read_bytes()
                path.unlink()
                self.reject("package inventory")
                path.write_bytes(data)

    def test_stale_mislabeled_or_partial_platform_receipt(self):
        path = self.packages / "toolchain-linux" / admission.PLATFORM_REPORT
        report = read_json_object(path)
        for changes in ({"source_sha": "c" * 40}, {"platform": "linux_aarch64"}, {"kind": "kernel"},
                        {"bootstrap_key": ""}, {"compiler_sha256": None}, {"archives": {}},
                        {"probe_exit_codes": {"compiler_accept": 0}},
                        {"probe_exit_codes": admission.SMOKE_EXIT_CODES | {"compiler_reject": 0}},
                        {"probe_exit_codes": admission.SMOKE_EXIT_CODES | {"runtime_run": False}}):
            with self.subTest(changes=changes):
                write_json_atomic(path, report | changes)
                self.reject("linux:")

    def test_changed_archive_after_host_smoke(self):
        archive = package.toolchain_archive_names(VERSION, "darwin")[-1]
        (self.packages / "toolchain-darwin" / archive).write_bytes(b"changed")
        self.reject("archive hashes")

    def test_stale_dirty_and_partial_package_metadata(self):
        path = self.metadata / self.manifest_name
        manifest = read_json_object(path)
        for change in ({"git_commit": "c" * 40}, {"dirty": True}, {"published_artifacts": []}):
            with self.subTest(change=change):
                write_json_atomic(path, manifest | change)
                self.reject("release-manifest")


if __name__ == "__main__":
    unittest.main()
