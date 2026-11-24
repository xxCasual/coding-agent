from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from review_agent.eval.models import HiddenOutcome
from review_agent.services.executor import ExecutionStatus, Executor


def run_hidden_acceptance(
    script: Path,
    workspace: Path,
    *,
    timeout: int = 60,
    python_executable: str | None = None,
    executor: Executor | None = None,
) -> HiddenOutcome:
    """Run trusted acceptance against a workspace. The script is never copied into the snapshot."""
    if not script.is_file():
        return HiddenOutcome(
            passed=False,
            exit_code=None,
            could_not_run=True,
            stderr=f"missing hidden script: {script}",
        )
    workspace = workspace.resolve()
    script = script.resolve()
    try:
        script.relative_to(workspace)
    except ValueError:
        pass
    else:
        return HiddenOutcome(
            passed=False,
            exit_code=None,
            could_not_run=True,
            stderr="hidden acceptance must not live inside the Agent workspace",
        )
    if executor is not None and executor.backend == "docker":
        try:
            result = executor.run(
                [python_executable or "python", str(script)],
                cwd=workspace, workspace=workspace, trusted_script=script,
                read_only_workspace=True,
                env={"EVAL_WORKSPACE": "/workspace"}, timeout=timeout,
            )
        except (OSError, ValueError) as exc:
            return HiddenOutcome(False, None, True, stderr=str(exc))
        could_not_run = result.status in {ExecutionStatus.CANCELLED, ExecutionStatus.TIMED_OUT}
        could_not_run |= result.returncode in {125, 126, 127}
        return HiddenOutcome(
            passed=result.success, exit_code=result.returncode, could_not_run=could_not_run,
            stdout=result.stdout[-4000:], stderr=result.stderr[-4000:],
        )

    executable = python_executable or sys.executable
    env = {**os.environ, "EVAL_WORKSPACE": str(workspace), "PYTHONDONTWRITEBYTECODE": "1"}
    try:
        completed = subprocess.run(
            [executable, str(script)],
            cwd=str(script.parent),
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError as exc:
        return HiddenOutcome(passed=False, exit_code=None, could_not_run=True, stderr=str(exc))
    except subprocess.TimeoutExpired as exc:
        return HiddenOutcome(
            passed=False,
            exit_code=None,
            could_not_run=True,
            stdout=(exc.stdout or "") if isinstance(exc.stdout, str) else "",
            stderr="hidden acceptance timed out",
        )
    return HiddenOutcome(
        passed=completed.returncode == 0,
        exit_code=completed.returncode,
        could_not_run=False,
        stdout=completed.stdout[-4000:],
        stderr=completed.stderr[-4000:],
    )
