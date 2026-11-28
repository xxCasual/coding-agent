from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import tarfile
import tempfile
from dataclasses import asdict
from pathlib import Path

from review_agent.config import Settings
from review_agent.eval.acceptance import run_hidden_acceptance
from review_agent.eval.models import EvalTask, UpstreamSource
from review_agent.eval.snapshot import load_manifest, materialize_sample
from review_agent.harness.workspace_revision import compute_workspace_revision
from review_agent.services.executor import ExecutionResult, ExecutionStatus, Executor

VISIBLE_TEST_NAME = "coding_eval_visible.py"
_REPOSITORY = re.compile(r"https://github\.com/[a-zA-Z0-9_.-]+/[a-zA-Z0-9_.-]+\.git\Z")
_COMMIT = re.compile(r"[0-9a-f]{40}\Z")


def _source_key(source: UpstreamSource) -> str:
    if not _REPOSITORY.fullmatch(source.repository) or not all(
        _COMMIT.fullmatch(sha) for sha in (source.base_commit, source.fix_commit)
    ):
        raise ValueError("Upstream tasks require a GitHub repository and full commit SHAs")
    if not source.paths or any(not path or path.startswith(("/", "-")) or ".." in Path(path).parts
                               for path in source.paths):
        raise ValueError("Invalid upstream archive paths")
    return hashlib.sha256(json.dumps(asdict(source), sort_keys=True).encode()).hexdigest()[:32]


def task_source(task: EvalTask, repo_root: Path, data_root: Path) -> Path:
    if task.source is None:
        return repo_root / "eval" / "samples" / task.sample
    origin = data_root / "eval-upstream" / "sources" / _source_key(task.source) / "base"
    if not origin.is_dir():
        raise FileNotFoundError(f"{task.task_id}: upstream snapshot missing. Run eval-preflight first.")
    return origin


def materialize_task(
    task: EvalTask,
    source: Path,
    destination: Path,
    *,
    include_visible_test: bool = True,
) -> tuple[str, str]:
    source_hash = materialize_sample(source, destination)
    if include_visible_test and task.visible_test is not None:
        fixture = destination / VISIBLE_TEST_NAME
        if fixture.exists():
            raise ValueError(f"{task.task_id}: source collides with the visible test file")
        shutil.copyfile(task.visible_test, fixture)
    return source_hash, compute_workspace_revision(destination)


def _git(root: Path, *args: str) -> bytes:
    result = subprocess.run(["git", "-C", str(root), *args], capture_output=True, timeout=180, check=False)
    if result.returncode:
        message = result.stderr.decode("utf-8", "replace").strip()
        raise ValueError(f"Git {args[0]} failed: {message[-500:]}")
    return result.stdout


def _mirror(source: UpstreamSource, cache: Path) -> Path:
    name = hashlib.sha256(source.repository.encode()).hexdigest()[:32]
    git_dir = cache / "git" / (name + ".git")
    git_dir.mkdir(parents=True, exist_ok=True)
    if not (git_dir / "config").is_file():
        _git(git_dir, "init", "--bare")
        _git(git_dir, "remote", "add", "origin", source.repository)
        _git(git_dir, "config", "remote.origin.promisor", "true")
        _git(git_dir, "config", "remote.origin.partialclonefilter", "blob:none")
    if _git(git_dir, "remote", "get-url", "origin").decode().strip() != source.repository:
        raise ValueError("Upstream cache repository mismatch")
    for sha in (source.base_commit, source.fix_commit):
        present = subprocess.run(["git", "-C", str(git_dir), "cat-file", "-e", sha + "^{commit}"],
                                 capture_output=True, timeout=10).returncode == 0
        if not present:
            _git(git_dir, "fetch", "--filter=blob:none", "--depth=2", "origin", sha)
    parent = _git(git_dir, "rev-parse", source.fix_commit + "^").decode().strip()
    if parent != source.base_commit:
        raise ValueError("Upstream base must be the reference fix's first parent")
    return git_dir


def _archive(git_dir: Path, commit: str, paths: tuple[str, ...], destination: Path) -> None:
    if destination.is_dir():
        return
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination.parent) as tmp:
        path = Path(tmp)
        archive = path / "tree.tar"
        _git(git_dir, "archive", "--format=tar", f"--output={archive}", commit, "--", *paths)
        contents = path / "source"
        contents.mkdir()
        with tarfile.open(archive) as content:
            content.extractall(contents, filter="data")
        contents.rename(destination)


def prepare_upstream(source: UpstreamSource, data_root: Path) -> tuple[Path, Path]:
    identifier = _source_key(source)
    cache = data_root / "eval-upstream"
    root = cache / "sources" / identifier
    base, reference = root / "base", root / "reference"
    if not base.is_dir() or not reference.is_dir():
        git_dir = _mirror(source, cache)
        _archive(git_dir, source.base_commit, source.paths, base)
        _archive(git_dir, source.fix_commit, source.paths, reference)
    return base, reference


def _first_failure(executor: Executor, root: Path, checks: tuple[tuple[str, ...], ...]) -> ExecutionResult | None:
    for argv in checks:
        result = executor.run(list(argv), cwd=root, timeout=45)
        if not result.success:
            return result
    return None


def preflight_task(task: EvalTask, repo_root: Path, settings: Settings) -> dict:
    data = Path(settings.review_agent_data_root).expanduser().resolve()
    if task.source is not None and settings.review_agent_executor_backend != "docker":
        raise ValueError("Upstream preflight requires the Docker task executor")
    reference = None
    if task.source is not None:
        origin, reference = prepare_upstream(task.source, data)
    else:
        origin = task_source(task, repo_root, data)
    with tempfile.TemporaryDirectory(prefix="coding-corpus-") as tmp:
        root = Path(tmp)
        base, fixed = root / "base", root / "fixed"
        source_hash, final_hash = materialize_task(task, origin, base)
        materialize_task(task, reference or origin, fixed)
        if reference is None:
            if task.reference_patch is None:
                raise ValueError(f"{task.task_id}: missing reference patch")
            _git(fixed, "apply", "--whitespace=nowarn", str(task.reference_patch))
        executor = Executor.from_settings(settings, artifact_root=root / "checks")
        before = run_hidden_acceptance(task.hidden_script, base, executor=executor)
        after = run_hidden_acceptance(task.hidden_script, fixed, executor=executor)
        base_regression_error = _first_failure(executor, base, task.regression_checks)
        fixed_regression_error = _first_failure(executor, fixed, task.regression_checks)
        base_visible_error = _first_failure(executor, base, task.visible_checks)
        fixed_visible_error = _first_failure(executor, fixed, task.visible_checks)
        base_regression = bool(task.regression_checks) and base_regression_error is None
        fixed_regression = bool(task.regression_checks) and fixed_regression_error is None
        visible = bool(task.visible_checks) and fixed_visible_error is None
        base_visible_exit = base_visible_error.returncode if base_visible_error else None
        # pytest exit 1 indicates a collected test failed, while 2 includes collection errors.
        baseline_visible_failure = (
            base_visible_error is not None
            and base_visible_error.status == ExecutionStatus.FAILED
            and base_visible_exit not in {125, 126, 127}
            and (task.visible_test is None or base_visible_exit == 1)
        )
        reproducible_failure = not before.passed and not before.could_not_run
        hashes_match = not task.tree_hash or task.tree_hash == source_hash
        errors = [
            (item.stderr or item.stdout)[-700:] for item in
            (base_regression_error, fixed_regression_error, fixed_visible_error) if item is not None
        ]
        if not baseline_visible_failure:
            errors.append(f"Visible checks did not reproduce an expected test failure (exit={base_visible_exit}).")
        if not after.passed:
            errors.append((after.stderr or after.stdout)[-700:])
        return {
            "task_id": task.task_id, "difficulty": task.difficulty,
            "tree_hash": source_hash, "candidate_hash": final_hash,
            "baseline_failure": reproducible_failure, "reference_pass": after.passed,
            "base_regression": base_regression, "fixed_regression": fixed_regression,
            "baseline_visible_failure": baseline_visible_failure, "baseline_visible_exit": base_visible_exit,
            "visible_pass": visible, "frozen_hash_match": hashes_match,
            "passed": all((reproducible_failure, after.passed, base_regression, fixed_regression,
                           baseline_visible_failure, visible, hashes_match)),
            "errors": errors,
        }


def preflight_manifest(manifest: Path, repo_root: Path, settings: Settings,
                       task_ids: list[str] | None = None) -> list[dict]:
    tasks = load_manifest(manifest, repo_root=repo_root)
    requested = set(task_ids or ())
    if requested - {task.task_id for task in tasks}:
        raise ValueError("Preflight includes an unknown task ID")
    results = []
    for task in tasks:
        if requested and task.task_id not in requested:
            continue
        try:
            results.append(preflight_task(task, repo_root, settings))
        except (OSError, ValueError, subprocess.TimeoutExpired, tarfile.TarError) as exc:
            results.append({"task_id": task.task_id, "passed": False, "errors": [str(exc)]})
    return results
