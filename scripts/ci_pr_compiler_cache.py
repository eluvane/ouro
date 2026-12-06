"""Verify exact compiler caches from a completed run of the same pull request."""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit
import zipfile

from bootstrap_historical import copy_hash
from ci_historical_cache import MAX_RUN_LOOKUPS, WORKFLOW, github_json
from repo_support import sha256_file

DIGEST = re.compile(r"[0-9a-f]{64}")
COMMIT = re.compile(r"[0-9a-f]{40}")
JOBS = {"Linux": "Host compiler", "Windows": "Windows", "macOS": "Portable (macos-latest)"}
PASSIVE = frozenset(("AGENTS.md", "CONTRIBUTING.md", "LICENSE", "README.md", "SECURITY.md",
                     "docs", "editors", "quality", "samples", "site", "tests"))
COMPILER_PASSIVE = PASSIVE | {"tools"}
REPORT_COMMANDS = frozenset(("ci_timing_report.py", "lint_shard_timing.py"))
JOB_PAGE_SIZE = 12
MAX_PACKET_BYTES = 512 * 1024 * 1024


@dataclass(frozen=True)
class Context:
    repository: str
    repository_id: int
    pr: int
    run_id: int
    attempt: int


def context() -> Context:
    env = os.environ
    repo = env["GITHUB_REPOSITORY"]
    repo_id = int(env["GITHUB_REPOSITORY_ID"])
    if (env["GITHUB_EVENT_NAME"] != "pull_request" or env["GITHUB_API_URL"] != "https://api.github.com"
            or not re.fullmatch(r"[a-zA-Z0-9_-]+/[a-zA-Z0-9_.-]+", repo) or repo.split("/")[1] in (".", "..")):
        raise ValueError("requires a GitHub pull_request in this repository")
    event = json.loads(Path(env["GITHUB_EVENT_PATH"]).read_bytes())
    pull = event["pull_request"]
    number = event["number"]
    ref = f"refs/pull/{number}/merge"
    run_id, attempt = int(env["GITHUB_RUN_ID"]), int(env["GITHUB_RUN_ATTEMPT"])
    if (type(number) is not int or min(number, run_id, attempt, repo_id) < 1 or env["GITHUB_REF"] != ref
            or env["GITHUB_WORKFLOW_REF"] != f"{repo}/{WORKFLOW}@{ref}"
            or not all(isinstance(item, dict) and item.get("id") == repo_id and item.get("full_name") == repo
                       for item in (event["repository"], pull["head"]["repo"], pull["base"]["repo"]))):
        raise ValueError("pull request, ref, workflow or repository differs")
    return Context(repo, repo_id, number, run_id, attempt)


def _read(path):
    return github_json(path, token=os.environ.get("OURO_CACHE_READ_TOKEN", "")) or {}


def _checked_revision() -> str:
    tested = os.environ["GITHUB_SHA"]
    if not COMMIT.fullmatch(tested) or subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip() != tested:
        raise ValueError("checkout differs from the tested revision")
    return tested


def _local_tree(ignored) -> dict:
    _checked_revision()
    return _local_entries("HEAD", ignored)


def _local_entries(tree, ignored) -> dict:
    records = subprocess.check_output(["git", "ls-tree", "-z", tree]).decode("utf-8").split("\0")
    result = {}
    for record in filter(None, records):
        detail, name = record.split("\t", 1)
        if name not in ignored:
            result[name] = tuple(detail.split())
    return result


def _remote_tree(base, tree_id, ignored):
    if not COMMIT.fullmatch(tree_id):
        raise ValueError("invalid Git tree ID")
    tree = _read(f"{base}/git/trees/{tree_id}")
    if tree.get("sha") != tree_id or tree.get("truncated") is not False or not isinstance(tree.get("tree"), list):
        raise ValueError("policy tree is unavailable or incomplete")
    entries = {}
    for row in tree["tree"]:
        name = row["path"]
        if name in entries or not isinstance(name, str) or not name or "/" in name:
            raise ValueError("invalid policy tree entry")
        if name not in ignored:
            entries[name] = (row["mode"], row["type"], row["sha"])
    return entries


def _same_policy_tree(base, tree_id, local, ignored):
    previous = _remote_tree(base, tree_id, ignored)
    if previous == local:
        return True
    if ignored != COMPILER_PASSIVE or local.keys() != previous.keys() or "scripts" not in local:
        return False
    if any(local[name] != entry for name, entry in previous.items() if name != "scripts"):
        return False
    old, new = previous["scripts"], local["scripts"]
    if old[:2] != ("040000", "tree") or new[:2] != old[:2]:
        return False
    before = _remote_tree(base, old[2], ())
    after = _local_entries(new[2], ())
    if before.keys() != after.keys():
        return False
    # Compiler producers do not execute the offline reporting commands. Keep their blob IDs exact.
    for name, entry in before.items():
        current = after[name]
        if entry != current and not (name in REPORT_COMMANDS and entry[1:] == current[1:]
                                     and entry[1] == "blob" and {entry[0], current[0]} == {"100644", "100755"}):
            return False
    return True


def _policy_matches(base, tested, pull, local, ignored):
    head, target = pull["head"]["sha"], pull["base"]["sha"]
    if not all(isinstance(sha, str) and COMMIT.fullmatch(sha) for sha in (head, target, tested)):
        return False
    commit = _read(f"{base}/git/commits/{tested}")
    if commit.get("sha") != tested:
        return False
    tree_id = commit["tree"]["sha"]
    if tested != head:
        return [row["sha"] for row in commit["parents"]] == [target, head] and _same_policy_tree(base, tree_id, local, ignored)
    # Pull-request run metadata can identify the source head instead of GitHub's test merge.
    # The second compare page omits file patches, even for large pull requests.
    comparison = _read(f"{base}/compare/{target}...{head}?per_page=1&page=2")
    target_commit, ancestor = comparison["base_commit"], comparison["merge_base_commit"]
    if target_commit["sha"] != target:
        return False
    if ancestor["sha"] == target:
        return _same_policy_tree(base, tree_id, local, ignored)
    if ancestor["sha"] == head:
        return _same_policy_tree(base, target_commit["commit"]["tree"]["sha"], local, ignored)
    # A cross-directory rename can change a merged policy file even when its subtree changed on only one side.
    return False


def _rerun_policy_matches(source: str) -> bool:
    tested = _checked_revision()
    commit = subprocess.check_output(["git", "--no-replace-objects", "cat-file", "commit", tested])
    headers = commit.split(b"\n\n", 1)[0].splitlines()
    parents = [line.removeprefix(b"parent ").decode("ascii") for line in headers if line.startswith(b"parent ")]
    return (len(parents) == 2 and parents[0] != parents[1] and all(COMMIT.fullmatch(sha) for sha in parents)
            and source in (tested, parents[1]))


def _marker_in_seal(artifact, job, attempt, seal):
    if job.get("run_attempt") != attempt or job.get("head_sha") != artifact["workflow_run"]["head_sha"]:
        return False
    timestamps = [datetime.fromisoformat(value) for value in (job["started_at"], seal["started_at"], artifact["created_at"],
                                                             seal["completed_at"], job["completed_at"])]
    started, sealing, uploaded, sealed, finished = timestamps
    return (all(value.tzinfo is not None for value in timestamps) and started <= sealing <= uploaded <= sealed <= finished
            and uploaded < finished)


def _seal(base, run, attempt, job_names, prefix, *, rerun_marker=None):
    for page in range(1, 7):
        result = _read(f"{base}/actions/runs/{run}/attempts/{attempt}/jobs?per_page={JOB_PAGE_SIZE}&page={page}")
        jobs = result.get("jobs")
        if not isinstance(jobs, list):
            return None
        for job in jobs:
            if (job.get("name") not in job_names or job.get("run_id") != run or job.get("run_attempt", attempt) != attempt
                    or job.get("status") != "completed" or job.get("conclusion") != "success"):
                continue
            seals = [step for step in job["steps"] if step.get("status") == "completed"
                     and step.get("conclusion") == "success" and step["name"].startswith(prefix)]
            if len(seals) == 1:
                digest = seals[0]["name"][len(prefix):]
                if DIGEST.fullmatch(digest) and (rerun_marker is None or _marker_in_seal(rerun_marker, job, attempt, seals[0])):
                    return digest
        if len(jobs) < JOB_PAGE_SIZE:
            break
    return None


def _find_producer(marker: str, job_name: str | tuple[str, ...], step_prefix: str):
    ctx = context()
    job_names = (job_name,) if isinstance(job_name, str) else job_name
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,250}", marker) or not step_prefix:
        raise ValueError("invalid cache marker or step prefix")
    base = f"/repos/{ctx.repository}"
    # The compiler seal binds current_inputs(), including every tool used by bootstrap acceptance.
    compiler = len(job_names) == 1 and job_names[0] in JOBS.values() and re.fullmatch(r"Seal PR compiler [0-9a-f]{64} [0-9a-f]{64} ", step_prefix)
    ignored = COMPILER_PASSIVE if compiler else PASSIVE
    listing = _read(f"{base}/actions/artifacts?name={marker}&per_page={MAX_RUN_LOOKUPS}")
    if not listing.get("artifacts"):
        print(f"PR_CACHE: no retained artifact returned for {marker}", file=sys.stderr)
        return None
    local_policy = None
    seen = set()
    for artifact in listing.get("artifacts", [])[:MAX_RUN_LOOKUPS]:
        try:
            origin = artifact["workflow_run"]
            run_id = origin["id"]
            if (artifact["name"] != marker or artifact["expired"] is not False or type(run_id) is not int or run_id < 1
                    or run_id in seen or origin["repository_id"] != ctx.repository_id
                    or origin["head_repository_id"] != ctx.repository_id):
                continue
            seen.add(run_id)
            if run_id == ctx.run_id:
                if ctx.attempt == 1:
                    continue
                run = _read(f"{base}/actions/runs/{run_id}/attempts/{ctx.attempt - 1}")
            else:
                run = _read(f"{base}/actions/runs/{run_id}")
            attempt = run["run_attempt"]
            if (run["id"] != run_id or type(attempt) is not int or attempt < 1 or run["status"] != "completed"
                    or (run_id == ctx.run_id and attempt != ctx.attempt - 1)
                    or run["event"] != "pull_request" or run["path"] not in (WORKFLOW, f"{WORKFLOW}@refs/pull/{ctx.pr}/merge")
                    or any(repo["id"] != ctx.repository_id or repo["full_name"] != ctx.repository
                           for repo in (run["repository"], run["head_repository"]))):
                continue
            pulls = [pull for pull in run["pull_requests"] if pull["number"] == ctx.pr
                     and all(pull[side]["repo"]["id"] == ctx.repository_id for side in ("base", "head"))]
            if len(pulls) != 1 or len(run["pull_requests"]) != 1:
                continue
            rerun = bool(compiler) and run_id == ctx.run_id
            if rerun and origin.get("head_sha") != run["head_sha"]:
                continue
            producer_digest = _seal(base, run_id, attempt, job_names, step_prefix, rerun_marker=artifact if rerun else None)
            if not producer_digest:
                continue
            if rerun:
                matches = _rerun_policy_matches(run["head_sha"])
            else:
                if local_policy is None:
                    local_policy = _local_tree(ignored)
                matches = _policy_matches(base, run["head_sha"], pulls[0], local_policy, ignored)
            if matches:
                return ctx, run_id, attempt, producer_digest, artifact
            print(f"PR_CACHE: run {run_id}, attempt {attempt}: producer revision or build policy differs", file=sys.stderr)
        except (KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError):
            continue
    print("PR_CACHE: no matching completed producer passed the origin checks", file=sys.stderr)
    return None


def _download(repository, artifact_id, size, destination):
    api = http.client.HTTPSConnection("api.github.com", timeout=5)
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "ouro-bootstrap-ci",
               "X-GitHub-Api-Version": "2022-11-28"}
    if token := os.environ.get("OURO_CACHE_READ_TOKEN"):
        headers["Authorization"] = "Bearer " + token
    try:
        api.request("GET", f"/repos/{repository}/actions/artifacts/{artifact_id}/zip", headers=headers)
        response = api.getresponse()
        if response.status != 302:
            raise ValueError(f"GitHub artifact download returned HTTP {response.status}")
        location = urlsplit(response.getheader("Location", ""))
    finally:
        api.close()
    if location.scheme != "https" or not location.hostname or location.username or location.password or location.port not in (443, None):
        raise ValueError("invalid GitHub artifact download location")
    # The signed storage URL authorizes this request. The repository token stays on api.github.com.
    blob = http.client.HTTPSConnection(location.hostname, timeout=20)
    try:
        blob.request("GET", location.path + ("?" + location.query if location.query else ""))
        response = blob.getresponse()
        if response.status != 200:
            raise ValueError(f"artifact storage returned HTTP {response.status}")
        digest, received_bytes, deadline = hashlib.sha256(), 0, time.monotonic() + 180
        while received_bytes <= size and time.monotonic() < deadline:
            chunk = response.read(min(1024 * 1024, size - received_bytes + 1))
            if not chunk:
                break
            received_bytes += len(chunk)
            if received_bytes <= size:
                destination.write(chunk)
                digest.update(chunk)
        if received_bytes != size or time.monotonic() >= deadline:
            raise ValueError("artifact download exceeded its declared size or time limit")
        return digest.hexdigest()
    finally:
        blob.close()


def download_member(repository: str, artifact: dict, member: str, target: Path, expected_digest: str) -> None:
    if not re.fullmatch(r"[a-zA-Z0-9_-]+/[a-zA-Z0-9_.-]+", repository) or repository.split("/")[1] in (".", ".."):
        raise ValueError("invalid GitHub repository")
    if (type(artifact.get("id")) is not int or artifact["id"] < 1 or type(artifact.get("size_in_bytes")) is not int
            or not 0 < artifact["size_in_bytes"] <= MAX_PACKET_BYTES or not re.fullmatch(r"sha256:[0-9a-f]{64}", artifact.get("digest", ""))
            or not DIGEST.fullmatch(expected_digest) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", member)):
        raise ValueError("invalid artifact identity, size or digest")
    temporary, workspace = Path(os.environ["RUNNER_TEMP"]), Path(os.environ["GITHUB_WORKSPACE"])
    if (not temporary.is_absolute() or not workspace.is_absolute() or not target.is_absolute() or not target.is_relative_to(temporary)
            or target.resolve() != temporary.resolve() / target.relative_to(temporary)
            or temporary.resolve().is_relative_to(workspace.resolve()) or workspace.resolve().is_relative_to(temporary.resolve())):
        raise ValueError("artifact download needs regular runner storage outside the checkout")
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as stage:
        packet = Path(stage) / "member"
        with tempfile.TemporaryFile(dir=stage) as stream:
            actual = _download(repository, artifact["id"], artifact["size_in_bytes"], stream)
            if "sha256:" + actual != artifact["digest"]:
                raise ValueError("GitHub artifact digest mismatch")
            stream.seek(0)
            with zipfile.ZipFile(stream) as archive:
                entries = archive.infolist()
                if (len(entries) != 1 or entries[0].filename != member or entries[0].orig_filename != member
                        or entries[0].flag_bits & 1 or stat.S_IFMT(entries[0].external_attr >> 16) not in (0, stat.S_IFREG)
                        or not 0 < entries[0].file_size <= MAX_PACKET_BYTES):
                    raise ValueError("archive must contain one regular file of the expected name and size")
                with archive.open(entries[0]) as source, packet.open("xb") as output:
                    if copy_hash(source, output) != expected_digest or output.tell() != entries[0].file_size:
                        raise ValueError("archive member differs from the verified producer output")
        os.replace(packet, target)


def restore_packet(marker: str, job_name: str | tuple[str, ...], step_prefix: str, member: str, target: Path,
                   *, artifact_name: str = "") -> tuple[str, str] | None:
    try:
        producer = _find_producer(marker, job_name, step_prefix)
        if producer is None:
            return None
        ctx, run_id, attempt, digest, artifact = producer
        if artifact_name:
            name = artifact_name.format(run_id=run_id, attempt=attempt)
            if not re.fullmatch(r"[A-Za-z0-9_.-]{1,250}", name):
                raise ValueError("invalid run artifact name")
            listing = _read(f"/repos/{ctx.repository}/actions/runs/{run_id}/artifacts?name={name}&per_page=100")
            matches = [row for row in listing["artifacts"] if row["name"] == name and row["expired"] is False
                       and row["workflow_run"]["id"] == run_id and row["workflow_run"]["repository_id"] == ctx.repository_id
                       and row["workflow_run"]["head_repository_id"] == ctx.repository_id]
            if len(matches) != 1:
                raise ValueError("expected one live archive from this producer run")
            artifact = matches[0]
        download_member(ctx.repository, artifact, member, target, digest)
    except (OSError, EOFError, KeyError, ValueError, TypeError, RuntimeError, http.client.HTTPException,
            subprocess.SubprocessError, zipfile.BadZipFile) as error:
        print(f"PR_CACHE: ignored unavailable or invalid artifact ({type(error).__name__})", file=sys.stderr)
        return None
    return f"{run_id}-{attempt}", digest


def packet() -> Path:
    temporary = Path(os.environ["RUNNER_TEMP"])
    workspace = Path(os.environ["GITHUB_WORKSPACE"])
    archive = temporary / "ouro-pr-compiler-cache/host-compiler.tar.gz"
    if (not temporary.is_absolute() or not workspace.is_absolute() or temporary.resolve().is_relative_to(workspace.resolve())
            or archive.resolve() != temporary.resolve() / "ouro-pr-compiler-cache/host-compiler.tar.gz"):
        raise ValueError("cache packet requires regular runner storage outside the checkout")
    return archive


def main_compiler_producer(ctx: Context, key: str, history: str) -> tuple[dict, str] | None:
    base = f"/repos/{ctx.repository}"
    branch = _read(base).get("default_branch")
    if branch not in ("main", "master"):
        return None
    local_workflow = subprocess.check_output(["git", "rev-parse", f"HEAD:{WORKFLOW}"], text=True).strip()
    if not COMMIT.fullmatch(local_workflow):
        return None
    path = f"{base}/actions/workflows/ouro-pr.yml/runs?branch={branch}&event=push&status=success&per_page={MAX_RUN_LOOKUPS}"
    for run in _read(path).get("workflow_runs", [])[:MAX_RUN_LOOKUPS]:
        run_id = run.get("id")
        commit = run.get("head_sha")
        if (type(run_id) is not int or run_id < 1 or run_id == ctx.run_id
                or not isinstance(commit, str) or not COMMIT.fullmatch(commit)
                or any(run.get(field) != expected for field, expected in (
                    ("event", "push"), ("status", "completed"), ("conclusion", "success"),
                    ("head_branch", branch), ("run_attempt", 1)))
                or run.get("path") not in (WORKFLOW, f"{WORKFLOW}@refs/heads/{branch}")
                or not all(isinstance(repo, dict) and repo.get("id") == ctx.repository_id
                           and repo.get("full_name") == ctx.repository
                           for repo in (run.get("repository"), run.get("head_repository")))):
            continue
        workflow = _read(f"{base}/contents/{WORKFLOW}?ref={commit}")
        if workflow.get("type") != "file" or workflow.get("sha") != local_workflow:
            continue
        digest = _seal(base, run_id, 1, (JOBS["Linux"],), f"Seal main compiler {key} {history} ")
        if not digest:
            continue
        name = f"host-compiler-{run_id}-1"
        artifacts = _read(f"{base}/actions/runs/{run_id}/artifacts?name={name}&per_page=10").get("artifacts", [])
        matches = [row for row in artifacts if row.get("name") == name and row.get("expired") is False
                   and all(row.get("workflow_run", {}).get(field) == expected for field, expected in (
                       ("id", run_id), ("repository_id", ctx.repository_id), ("head_repository_id", ctx.repository_id),
                       ("head_branch", branch), ("head_sha", commit)))]
        if len(matches) == 1:
            return matches[0], digest
    return None


def import_packet(archive: Path, digest: str) -> None:
    env = os.environ.copy()
    env.pop("GITHUB_ENV", None)
    result = subprocess.run([sys.executable, "scripts/ci_gate.py", "--compiler-artifact", "import",
                             "--artifact", str(archive), "--compiler-sha256", digest],
                            env=env, stdout=sys.stderr, check=False)
    if result.returncode:
        receipt = Path(os.environ["GITHUB_WORKSPACE"]) / "_build/c/ouro1.bootstrap.json"
        receipt.unlink(missing_ok=True)
        raise ValueError("archive failed installed-compiler verification")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("lookup", "stage", "import", "restore-main"))
    action = parser.parse_args(argv).action
    try:
        ctx = context()
        key, history = os.environ["PR_COMPILER_KEY"], os.environ["PR_HISTORICAL_KEY"]
        platform, arch = os.environ["RUNNER_OS"], os.environ["RUNNER_ARCH"]
        if not DIGEST.fullmatch(key) or not DIGEST.fullmatch(history) or not re.fullmatch(r"[A-Za-z0-9]+", arch):
            raise ValueError("invalid compiler cache inputs")
        job_name = JOBS[platform]
        marker = f"ouro-pr-compiler-v1-{ctx.pr}-{platform}-{arch}-{key}-{history}"
        if action == "lookup":
            shared = "host-compiler-{run_id}-{attempt}" if platform == "Linux" else ""
            producer = restore_packet(marker, job_name, f"Seal PR compiler {key} {history} ",
                                      "host-compiler.tar.gz", packet(), artifact_name=shared)
            if producer:
                generation, digest = producer
                print(f"PR_CACHE: downloaded a verified archive from {generation}", file=sys.stderr)
                print(f"generation={generation}\nsha256={digest}")
            return 0
        if action == "restore-main":
            if platform == "Linux" and (producer := main_compiler_producer(ctx, key, history)):
                artifact, digest = producer
                archive = packet()
                download_member(ctx.repository, artifact, "host-compiler.tar.gz", archive, digest)
                import_packet(archive, digest)
                print("verified=true")
            return 0
        digest = os.environ["PR_COMPILER_SHA256"]
        if not DIGEST.fullmatch(digest):
            raise ValueError("invalid compiler archive SHA-256")
        archive = packet()
        if action == "stage":
            source = Path(os.environ["GITHUB_WORKSPACE"]) / "_build/ci/host-compiler.tar.gz"
            if not source.is_file() or source.resolve() != source:
                raise ValueError("compiler export is missing or indirect")
            if sha256_file(source) != digest:
                raise ValueError("compiler export changed after verification")
            payload = source
            if platform == "Linux":
                archive.parent.mkdir(parents=True, exist_ok=True)
                payload = archive.with_name("producer.txt")
                if payload.resolve() != archive.parent.resolve() / payload.name:
                    raise ValueError("invalid marker path")
                payload.write_text(marker + "\n", encoding="ascii")
            print(f"marker={marker}\npayload={payload}")
            return 0
        if not archive.is_file():
            raise ValueError("compiler cache packet is missing")
        import_packet(archive, digest)
        print("verified=true")
    except (KeyError, ValueError, TypeError, AttributeError, OSError, EOFError, RuntimeError, http.client.HTTPException,
            subprocess.SubprocessError, zipfile.BadZipFile) as error:
        print(f"PR_COMPILER_CACHE: {error}", file=sys.stderr)
        if action == "stage":
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
