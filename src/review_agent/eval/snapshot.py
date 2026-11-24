from __future__ import annotations

import json
import shutil
from pathlib import Path

from review_agent.harness.workspace_revision import compute_workspace_revision
from review_agent.services.workspace_manager import WorkspaceError, _init_independent_baseline


def materialize_sample(sample_root: Path, dest: Path) -> str:
    """Copy a frozen sample tree into an isolated directory and return its tree hash.

    Git baseline for the Agent run is created later by WorkspaceManager on the run snapshot.
    """
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(sample_root, dest)
    try:
        _init_independent_baseline(dest)
    except WorkspaceError:
        # Nested .git may be blocked in restricted sandboxes; run snapshots still baseline.
        pass
    return compute_workspace_revision(dest)


def load_manifest(path: Path, *, repo_root: Path) -> list:
    from review_agent.eval.models import EvalTask

    payload = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(payload, dict):
        defaults = {name: payload[name] for name in ("visible_checks", "regression_checks") if name in payload}
        inherited = {}
        if payload.get("inherit"):
            older = json.loads((path.parent / payload["inherit"]).read_text(encoding="utf-8"))
            inherited = {item["task_id"]: item for item in older["tasks"]}
        tasks = payload["tasks"]
    else:
        defaults = {}
        inherited = {}
        tasks = payload
    expanded = [EvalTask.from_dict(
        {**inherited.get(item["task_id"], {}), **defaults, **item}, repo_root=repo_root,
    ) for item in tasks]
    if len({task.task_id for task in expanded}) != len(expanded):
        raise ValueError(f"{path}: duplicate task IDs")
    return expanded
