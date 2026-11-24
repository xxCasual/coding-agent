from __future__ import annotations

import csv
import hashlib
import io
import os
import re
import signal
import subprocess
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from review_agent.config import Settings

DEFAULT_TASK_IMAGE = "review-agent-task:dev"
_SCRIPT_TARGET = "/run/coding-agent/entrypoint"
_TASK_ENV = {
    "HOME": "/tmp", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUNBUFFERED": "1",
    "GIT_CONFIG_NOSYSTEM": "1", "GIT_OPTIONAL_LOCKS": "0",
    "PYTEST_ADDOPTS": "-p no:cacheprovider",
}


class ExecutionStatus(str, Enum):
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    TIMED_OUT = "timed_out"


@dataclass
class ExecutionHandle:
    execution_id: str
    run_id: str | None
    call_id: str | None
    argv: list[str]
    cwd: str
    backend: str
    status: ExecutionStatus
    started_at: str
    workspace_revision: str | None = None
    pid: int | None = None
    pgid: int | None = None
    container_name: str | None = None
    container_id: str | None = None
    stdout_path: str | None = None
    stderr_path: str | None = None
    returncode: int | None = None
    preview_stdout: str = ""
    preview_stderr: str = ""
    finished_at: str | None = None


@dataclass(frozen=True)
class ExecutionResult:
    handle: ExecutionHandle
    returncode: int
    stdout: str
    stderr: str
    status: ExecutionStatus

    @property
    def success(self) -> bool:
        return self.status == ExecutionStatus.SUCCEEDED and self.returncode == 0


class Executor:
    """Host process-group or one-shot Docker command execution with cancel handles."""

    def __init__(
        self,
        *,
        backend: str | None = None,
        artifact_root: Path | None = None,
        preview_chars: int = 6000,
        task_image: str = DEFAULT_TASK_IMAGE,
        docker_network: str = "none",
        docker_memory: str = "1g",
        docker_cpus: float = 1.0,
        docker_pids: int = 128,
    ) -> None:
        if backend is None:
            from review_agent.config import get_settings

            backend = get_settings().review_agent_executor_backend
        self.backend = backend
        self.artifact_root = Path(artifact_root).resolve() if artifact_root else None
        self.preview_chars = preview_chars
        self.task_image = task_image
        self.docker_network = docker_network
        self.docker_memory = docker_memory
        self.docker_cpus = docker_cpus
        self.docker_pids = docker_pids
        self._lock = threading.RLock()
        self._handles: dict[str, ExecutionHandle] = {}
        self._by_run: dict[str, set[str]] = {}
        self._procs: dict[str, subprocess.Popen[str]] = {}
        self._cancel_flags: dict[str, threading.Event] = {}

    @classmethod
    def from_settings(cls, settings: Settings, *, artifact_root: Path | None = None) -> Executor:
        return cls(
            backend=settings.review_agent_executor_backend,
            artifact_root=artifact_root,
            preview_chars=settings.review_agent_command_preview_chars,
            task_image=settings.review_agent_task_image,
            docker_network=settings.review_agent_docker_network,
            docker_memory=settings.review_agent_docker_memory,
            docker_cpus=settings.review_agent_docker_cpus,
            docker_pids=settings.review_agent_docker_pids,
        )

    def set_artifact_root(self, path: Path | None) -> None:
        self.artifact_root = Path(path).resolve() if path else None

    def start(
        self,
        argv: list[str],
        *,
        cwd: str | Path | None = None,
        run_id: str | None = None,
        call_id: str | None = None,
        env: dict[str, str] | None = None,
        workspace_revision: str | None = None,
        network: str | None = None,
        timeout: int | None = None,
        workspace: Path | None = None,
        trusted_script: Path | None = None,
        read_only_workspace: bool = False,
    ) -> ExecutionHandle:
        if not argv:
            raise ValueError("argv must be non-empty")
        execution_id = call_id or str(uuid.uuid4())
        workdir = str(Path(cwd).resolve() if cwd else Path.cwd())
        artifact_dir = self._artifact_dir(run_id, execution_id)
        stdout_path = artifact_dir / "stdout.log"
        stderr_path = artifact_dir / "stderr.log"
        started_at = datetime.now(timezone.utc).isoformat()
        handle = ExecutionHandle(
            execution_id=execution_id,
            run_id=run_id,
            call_id=call_id,
            argv=list(argv),
            cwd=workdir,
            backend=self.backend,
            status=ExecutionStatus.RUNNING,
            started_at=started_at,
            workspace_revision=workspace_revision,
            stdout_path=str(stdout_path),
            stderr_path=str(stderr_path),
        )
        cancel_flag = threading.Event()
        with self._lock:
            self._handles[execution_id] = handle
            self._cancel_flags[execution_id] = cancel_flag
            if run_id:
                self._by_run.setdefault(run_id, set()).add(execution_id)

        try:
            if self.backend == "docker":
                self._start_docker(
                    handle, env=env, network=network or self.docker_network, timeout=timeout,
                    workspace=workspace, trusted_script=trusted_script, read_only_workspace=read_only_workspace,
                )
            else:
                self._start_host(handle, env=env)
        except (OSError, ValueError):
            with self._lock:
                self._handles.pop(execution_id, None)
                self._cancel_flags.pop(execution_id, None)
                if run_id:
                    self._by_run[run_id].discard(execution_id)
            raise
        return handle

    def wait(self, execution_id: str, *, timeout: float | None = None) -> ExecutionResult:
        with self._lock:
            handle = self._handles.get(execution_id)
            proc = self._procs.get(execution_id)
            cancel_flag = self._cancel_flags.get(execution_id)
        if handle is None:
            raise KeyError(f"unknown execution_id: {execution_id}")
        if handle.status != ExecutionStatus.RUNNING:
            return self._result_from_handle(handle)

        assert proc is not None
        try:
            returncode = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            self.cancel(execution_id, soft_timeout=2.0)
            handle.status = ExecutionStatus.TIMED_OUT
            handle.returncode = -1
            handle.finished_at = datetime.now(timezone.utc).isoformat()
            handle.preview_stderr = _preview(
                (handle.preview_stderr + f"\nCommand timed out after {timeout}s").strip(),
                self.preview_chars,
            )
            self._write_meta(handle)
            return self._result_from_handle(handle)

        stdout = _read_text(handle.stdout_path)
        stderr = _read_text(handle.stderr_path)
        handle.preview_stdout = _preview(stdout, self.preview_chars)
        handle.preview_stderr = _preview(stderr, self.preview_chars)
        handle.returncode = returncode
        handle.finished_at = datetime.now(timezone.utc).isoformat()
        if cancel_flag is not None and cancel_flag.is_set():
            handle.status = ExecutionStatus.CANCELLED
        elif returncode == 0:
            handle.status = ExecutionStatus.SUCCEEDED
        else:
            handle.status = ExecutionStatus.FAILED
        with self._lock:
            self._procs.pop(execution_id, None)
        self._write_meta(handle)
        return self._result_from_handle(handle)

    def run(
        self,
        argv: list[str],
        *,
        cwd: str | Path | None = None,
        timeout: int | None = 30,
        run_id: str | None = None,
        call_id: str | None = None,
        env: dict[str, str] | None = None,
        workspace_revision: str | None = None,
        network: str | None = None,
        workspace: Path | None = None,
        trusted_script: Path | None = None,
        read_only_workspace: bool = False,
    ) -> ExecutionResult:
        handle = self.start(
            argv,
            cwd=cwd,
            run_id=run_id,
            call_id=call_id,
            env=env,
            workspace_revision=workspace_revision,
            network=network,
            timeout=timeout,
            workspace=workspace,
            trusted_script=trusted_script,
            read_only_workspace=read_only_workspace,
        )
        return self.wait(handle.execution_id, timeout=None if timeout is None else float(timeout))

    def cancel(self, execution_id: str, *, soft_timeout: float = 3.0) -> ExecutionResult:
        with self._lock:
            handle = self._handles.get(execution_id)
            proc = self._procs.get(execution_id)
            cancel_flag = self._cancel_flags.get(execution_id)
        if handle is None:
            raise KeyError(f"unknown execution_id: {execution_id}")
        if handle.status != ExecutionStatus.RUNNING:
            return self._result_from_handle(handle)
        if cancel_flag is not None:
            cancel_flag.set()
        if handle.backend == "docker":
            self._cancel_docker(handle, proc, soft_timeout=soft_timeout)
        else:
            self._cancel_host(handle, proc, soft_timeout=soft_timeout)
        return self.wait(execution_id, timeout=soft_timeout + 5.0)

    def cancel_run(self, run_id: str) -> list[ExecutionResult]:
        with self._lock:
            ids = list(self._by_run.get(run_id, set()))
        return [self.cancel(execution_id) for execution_id in ids]

    def get(self, execution_id: str) -> ExecutionHandle | None:
        with self._lock:
            return self._handles.get(execution_id)

    def active_for_run(self, run_id: str) -> list[ExecutionHandle]:
        with self._lock:
            ids = list(self._by_run.get(run_id, set()))
            return [
                self._handles[eid]
                for eid in ids
                if eid in self._handles and self._handles[eid].status == ExecutionStatus.RUNNING
            ]

    def _artifact_dir(self, run_id: str | None, execution_id: str) -> Path:
        identifier = execution_id
        if identifier in {".", ".."} or not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", identifier):
            identifier = hashlib.sha256(identifier.encode()).hexdigest()
        if self.artifact_root is not None:
            path = self.artifact_root / "commands" / identifier
        else:
            path = Path.cwd() / ".review-agent" / "commands" / identifier
        path.mkdir(parents=True, exist_ok=True)
        return path

    def _start_host(self, handle: ExecutionHandle, *, env: dict[str, str] | None) -> None:
        stdout_f = open(handle.stdout_path, "w", encoding="utf-8")  # noqa: SIM115
        stderr_f = open(handle.stderr_path, "w", encoding="utf-8")  # noqa: SIM115
        popen_env = env if env is not None else os.environ.copy()
        proc = subprocess.Popen(
            handle.argv,
            cwd=handle.cwd,
            stdout=stdout_f,
            stderr=stderr_f,
            text=True,
            start_new_session=True,
            env=popen_env,
        )
        handle.pid = proc.pid
        try:
            handle.pgid = os.getpgid(proc.pid)
        except ProcessLookupError:
            handle.pgid = proc.pid
        with self._lock:
            self._procs[handle.execution_id] = proc
        # Close parent FDs; child keeps them.
        stdout_f.close()
        stderr_f.close()
        self._write_meta(handle)

    def _start_docker(
        self,
        handle: ExecutionHandle,
        *,
        env: dict[str, str] | None,
        network: str,
        timeout: int | None,
        workspace: Path | None,
        trusted_script: Path | None,
        read_only_workspace: bool,
    ) -> None:
        if network != "none":
            raise ValueError("The Docker task sandbox requires network mode 'none'.")
        identity = f"{handle.run_id}:{handle.execution_id}"
        name = "ra-" + hashlib.sha256(identity.encode()).hexdigest()[:32]
        handle.container_name = name
        workdir = Path(handle.cwd)
        root = workspace.resolve(strict=True) if workspace is not None else workdir
        if not workdir.is_relative_to(root):
            raise ValueError("Command directory must stay within the Docker workspace.")
        container_cwd = Path("/workspace") / workdir.relative_to(root)
        owner = root.stat()
        uid = owner.st_uid or os.geteuid() or 10001
        gid = owner.st_gid or uid
        docker_argv = [
            "docker",
            "run",
            "--rm",
            "--pull=never",
            "--name",
            name,
            "--network",
            network,
            "--user",
            f"{uid}:{gid}",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--read-only",
            "--init",
            "--tmpfs",
            "/tmp:rw,nosuid,nodev,size=128m,mode=1777",
            "--memory",
            self.docker_memory,
            "--memory-swap",
            self.docker_memory,
            "--cpus",
            str(self.docker_cpus),
            "--pids-limit",
            str(self.docker_pids),
            "--workdir",
            str(container_cwd),
            "--mount",
            _bind_mount(root, "/workspace", readonly=read_only_workspace),
        ]
        git_dir = root / ".git"
        if git_dir.is_dir() and not git_dir.is_symlink():
            docker_argv.extend(["--mount", _bind_mount(git_dir, "/workspace/.git", readonly=True)])
        task_env = dict(_TASK_ENV)
        argv = handle.argv
        if trusted_script is not None:
            script = trusted_script.resolve(strict=True)
            if not script.is_file() or len(argv) < 2 or Path(argv[1]).resolve() != script:
                raise ValueError("The command does not match the trusted script.")
            docker_argv.extend(["--mount", _bind_mount(script, _SCRIPT_TARGET, readonly=True)])
            argv = [argv[0], _SCRIPT_TARGET, *argv[2:]]
            if env and "EVAL_WORKSPACE" in env:
                task_env["EVAL_WORKSPACE"] = "/workspace"
        for key, value in task_env.items():
            docker_argv.extend(["--env", f"{key}={value}"])
        if timeout is not None:
            docker_argv.extend(["--stop-timeout", str(max(1, min(timeout, 30)))])
        docker_argv.extend(["--", self.task_image, *argv])
        with open(handle.stdout_path, "w", encoding="utf-8") as stdout_f, open(
            handle.stderr_path, "w", encoding="utf-8",
        ) as stderr_f:
            proc = subprocess.Popen(
                docker_argv, stdout=stdout_f, stderr=stderr_f,
                text=True, start_new_session=True,
            )
        handle.pid = proc.pid
        try:
            handle.pgid = os.getpgid(proc.pid)
        except ProcessLookupError:
            handle.pgid = proc.pid
        with self._lock:
            self._procs[handle.execution_id] = proc
        # Best-effort container id lookup.
        handle.container_id = _docker_inspect_id(name)
        self._write_meta(handle)

    def _cancel_host(
        self,
        handle: ExecutionHandle,
        proc: subprocess.Popen[str] | None,
        *,
        soft_timeout: float,
    ) -> None:
        pgid = handle.pgid or (proc.pid if proc else None)
        if pgid is None:
            return
        # macOS reports EPERM instead of ESRCH when the group only holds unreaped zombies.
        try:
            os.killpg(pgid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            return
        deadline = time.time() + soft_timeout
        while time.time() < deadline:
            if proc is not None and proc.poll() is not None:
                return
            time.sleep(0.05)
        try:
            os.killpg(pgid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            return

    def _cancel_docker(
        self,
        handle: ExecutionHandle,
        proc: subprocess.Popen[str] | None,
        *,
        soft_timeout: float,
    ) -> None:
        name = handle.container_name
        if name:
            _docker_command("stop", "-t", str(max(1, int(soft_timeout))), name, timeout=soft_timeout + 2)
        # The container does not exist yet while `docker run` is still pulling the image,
        # so the client process itself must be terminated as well.
        if proc is None or proc.poll() is None:
            self._cancel_host(handle, proc, soft_timeout=soft_timeout)
        if name:
            _docker_command("rm", "-f", name)

    def stop_persisted(
        self,
        *,
        pid: int | None = None,
        pgid: int | None = None,
        container_name: str | None = None,
        backend: str | None = None,
        soft_timeout: float = 3.0,
    ) -> str:
        """Stop an orphan process/container from persisted handles.

        Returns already_exited | stopped | unknown.
        """
        if container_name or backend == "docker":
            name = container_name
            if not name:
                return "unknown"
            inspect = _docker_command("inspect", "-f", "{{.State.Running}}", name)
            if inspect is None:
                return "unknown"
            if inspect.returncode != 0:
                return "already_exited" if _container_missing(inspect.stderr) else "unknown"
            running = inspect.stdout.strip().lower() == "true"
            if not running:
                return "already_exited"
            removed = _docker_command("rm", "-f", name)
            if removed is None:
                return "unknown"
            return "stopped" if removed.returncode == 0 or _container_missing(removed.stderr) else "unknown"
        target = pgid or pid
        if target is None:
            return "unknown"
        try:
            os.killpg(target, 0)
        except ProcessLookupError:
            return "already_exited"
        except PermissionError:
            return "unknown"
        except OSError:
            try:
                os.kill(target, 0)
            except ProcessLookupError:
                return "already_exited"
            except OSError:
                return "unknown"
        try:
            os.killpg(target, signal.SIGTERM)
        except ProcessLookupError:
            return "already_exited"
        except OSError:
            try:
                os.kill(target, signal.SIGTERM)
            except ProcessLookupError:
                return "already_exited"
            except OSError:
                return "unknown"
        deadline = time.time() + soft_timeout
        while time.time() < deadline:
            try:
                os.killpg(target, 0)
            except ProcessLookupError:
                return "stopped"
            except OSError:
                try:
                    os.kill(target, 0)
                except ProcessLookupError:
                    return "stopped"
            time.sleep(0.05)
        try:
            os.killpg(target, signal.SIGKILL)
        except ProcessLookupError:
            return "stopped"
        except OSError:
            try:
                os.kill(target, signal.SIGKILL)
            except OSError:
                return "unknown"
        return "stopped"

    def _result_from_handle(self, handle: ExecutionHandle) -> ExecutionResult:
        stdout = handle.preview_stdout or _preview(_read_text(handle.stdout_path), self.preview_chars)
        stderr = handle.preview_stderr or _preview(_read_text(handle.stderr_path), self.preview_chars)
        return ExecutionResult(
            handle=handle,
            returncode=handle.returncode if handle.returncode is not None else -1,
            stdout=stdout,
            stderr=stderr,
            status=handle.status,
        )

    def _write_meta(self, handle: ExecutionHandle) -> None:
        if not handle.stdout_path:
            return
        meta_path = Path(handle.stdout_path).with_name("execution.json")
        payload: dict[str, Any] = {
            "execution_id": handle.execution_id,
            "run_id": handle.run_id,
            "call_id": handle.call_id,
            "argv": handle.argv,
            "cwd": handle.cwd,
            "backend": handle.backend,
            "status": handle.status.value,
            "started_at": handle.started_at,
            "finished_at": handle.finished_at,
            "pid": handle.pid,
            "pgid": handle.pgid,
            "container_name": handle.container_name,
            "container_id": handle.container_id,
            "workspace_revision": handle.workspace_revision,
            "returncode": handle.returncode,
            "stdout_path": handle.stdout_path,
            "stderr_path": handle.stderr_path,
        }
        meta_path.write_text(
            __import__("json").dumps(payload, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )


def _bind_mount(source: Path, target: str, *, readonly: bool = False) -> str:
    fields = ["type=bind", f"src={source}", f"dst={target}"]
    if readonly:
        fields.append("readonly")
    encoded = io.StringIO()
    csv.writer(encoded, lineterminator="\n").writerow(fields)
    return encoded.getvalue().removesuffix("\n")


def _preview(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + "\n...[truncated; see artifact]...\n"


def _read_text(path: str | None) -> str:
    if not path:
        return ""
    file_path = Path(path)
    if not file_path.is_file():
        return ""
    return file_path.read_text(encoding="utf-8", errors="replace")


def _docker_inspect_id(name: str) -> str | None:
    completed = _docker_command("inspect", "-f", "{{.Id}}", name, timeout=1)
    if completed is None or completed.returncode != 0:
        return None
    value = completed.stdout.strip()
    return value or None


def _docker_command(*args: str, timeout: float = 5) -> subprocess.CompletedProcess[str] | None:
    try:
        return subprocess.run(
            ["docker", *args], capture_output=True, text=True, timeout=timeout, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None


def _container_missing(stderr: str) -> bool:
    message = stderr.lower()
    return "no such object" in message or "no such container" in message
