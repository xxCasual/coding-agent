from __future__ import annotations

import json
import subprocess
import tempfile
import time
import uuid
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any, Literal

from review_agent.config import Settings, get_settings
from review_agent.db.codec import file_sha256
from review_agent.errors import TaskNotFoundError
from review_agent.eval.acceptance import run_hidden_acceptance
from review_agent.eval.classify import classify_outcome
from review_agent.eval.models import EvalResult, EvalTask, EvalVariant, HiddenOutcome
from review_agent.eval.snapshot import load_manifest, materialize_sample
from review_agent.harness.models import RunStatus
from review_agent.harness.task_store import AcceptanceSpec, InMemoryTaskStore
from review_agent.harness.workspace_revision import compute_workspace_revision
from review_agent.services.executor import Executor
from review_agent.services.task_service import TaskService
from review_agent.services.workspace_manager import WorkspaceManager

REPO_ROOT = Path(__file__).resolve().parents[3]


def apply_variant(settings: Settings, variant: EvalVariant) -> Settings:
    return settings.model_copy(update={"review_agent_skills_enabled": variant == "full"})


def reviewer_for(variant: EvalVariant) -> str:
    return "default" if variant == "full" else "off"


def _acceptance_for(task: EvalTask, variant: EvalVariant) -> AcceptanceSpec:
    if variant == "baseline":
        return AcceptanceSpec()
    if not task.visible_checks:
        raise ValueError(f"{task.task_id}: {variant} requires frozen visible_checks")
    return AcceptanceSpec(mode="commands", checks=[list(argv) for argv in task.visible_checks])


def run_eval(
    manifest: Path,
    *,
    variant: EvalVariant = "baseline",
    out_dir: Path,
    repo_root: Path | None = None,
    task_ids: Iterable[str] | None = None,
    code_commit: str | None = None,
    model_client: Any | None = None,
    model_client_factory: Callable[[], Any] | None = None,
    settings: Settings | None = None,
    profile_id: str = "deepseek",
) -> list[EvalResult]:
    repo = (repo_root or REPO_ROOT).resolve()
    wanted = set(task_ids or [])
    tasks = [item for item in load_manifest(manifest, repo_root=repo) if not wanted or item.task_id in wanted]
    missing = wanted - {task.task_id for task in tasks}
    if missing or not tasks:
        raise ValueError(f"No matching eval tasks for: {', '.join(sorted(missing)) or manifest}")
    for task in tasks:
        _acceptance_for(task, variant)
    out_dir.mkdir(parents=True, exist_ok=True)
    jsonl_path = out_dir / f"{variant}.jsonl"
    results: list[EvalResult] = []
    with jsonl_path.open("x", encoding="utf-8") as handle:
        for task in tasks:
            result = run_eval_task(
                task,
                variant=variant,
                repo_root=repo,
                code_commit=code_commit,
                model_client=model_client,
                model_client_factory=model_client_factory,
                settings=settings,
                profile_id=profile_id,
            )
            results.append(result)
            handle.write(json.dumps(result.to_json(), ensure_ascii=False) + "\n")
            handle.flush()
    (out_dir / f"{variant}.summary.json").write_text(
        json.dumps({"variant": variant, "results": [item.to_json() for item in results]}, indent=2)
        + "\n",
        encoding="utf-8",
    )
    return results


def run_eval_task(
    task: EvalTask,
    *,
    variant: EvalVariant,
    repo_root: Path,
    code_commit: str | None = None,
    model_client: Any | None = None,
    model_client_factory: Callable[[], Any] | None = None,
    settings: Settings | None = None,
    profile_id: str = "deepseek",
    sample_root: Path | None = None,
    python_executable: str | None = None,
) -> EvalResult:
    started = time.perf_counter()
    acceptance = _acceptance_for(task, variant)
    base_settings = settings or get_settings()
    variant_settings = apply_variant(base_settings, variant)
    max_steps = int(task.budget.get("max_steps", 24))
    max_repairs = int(task.budget.get("max_verification_repairs", 2))
    variant_settings = variant_settings.model_copy(update={
        "review_agent_agent_max_steps": max_steps,
        "review_agent_max_verification_repairs": max_repairs,
    })
    data_root = Path(variant_settings.review_agent_data_root).expanduser().resolve()
    origin = sample_root or (repo_root / "eval" / "samples" / task.sample)
    work = data_root / "eval-origins" / f"{task.task_id}-{uuid.uuid4().hex[:8]}"
    tree_hash = materialize_sample(origin, work)
    if task.tree_hash and task.tree_hash != tree_hash:
        return _result(
            task,
            variant=variant,
            tree_hash=tree_hash,
            code_commit=code_commit,
            profile_id=profile_id,
            run_id=None,
            run_status=None,
            hidden=None,
            elapsed_ms=(time.perf_counter() - started) * 1000,
            queued_ms=None,
            usage=None,
            budget=task.budget,
            workspace_revision=None,
            platform_error=f"tree_hash mismatch: expected {task.tree_hash} got {tree_hash}",
            skills_enabled=variant_settings.review_agent_skills_enabled,
            context_optimization=variant_settings.review_agent_context_optimization,
        )

    manager = WorkspaceManager(data_root)
    workspace_id = f"eval-{task.task_id}"
    manager.register(workspace_id, work, display_name=task.task_id)
    store = InMemoryTaskStore()
    service = TaskService(
        store,
        manager,
        variant_settings,
        model_client=model_client,
        model_client_factory=model_client_factory,
    )
    session = service.create_session(workspace_id)
    reviewer = reviewer_for(variant)
    queue_start = time.perf_counter()
    run = service.create_run(
        session.session_id,
        task.requirement,
        idempotency_key=str(uuid.uuid4()),
        profile_id=profile_id,
        reviewer=reviewer,
        acceptance=acceptance,
    )
    queued_ms = (time.perf_counter() - queue_start) * 1000
    platform_error = None
    run_status = run.status.value
    try:
        final = service.run_once(run.run_id, approver=lambda _req: True)
        run_status = final.run_status or (store.get_run(run.run_id) or run).status.value
    except Exception as exc:  # noqa: BLE001 — eval runner records platform failures
        platform_error = f"{type(exc).__name__}: {exc}"
        run_status = RunStatus.FAILED.value

    latest = store.get_run(run.run_id) or run
    events = store.list_events(run.run_id)
    budget = {
        **task.budget, **(latest.budget or {}),
        "max_steps": max_steps,
        "max_verification_repairs": max_repairs,
        "repair_rounds": sum(event.type == "verification.repair" for event in events),
    }
    prepared = manager.get_run(run.run_id)
    hidden = None
    hidden_target = None
    patch_sha256 = None
    delivery_error = None
    with tempfile.TemporaryDirectory(prefix="review-agent-eval-") as tmp:
        check_root = prepared.source_root if prepared is not None else None
        if check_root is not None:
            hidden_target = "workspace"
        if run_status == RunStatus.SUCCEEDED.value and not platform_error:
            replay_root = Path(tmp) / "source"
            patch_sha256, delivery_error = _replay_delivery(
                service, run.run_id, work, tree_hash, replay_root, latest.workspace_revision
            )
            if delivery_error is None:
                check_root = replay_root
                hidden_target = "patch"
        if check_root is not None:
            executor = Executor.from_settings(variant_settings, artifact_root=Path(tmp) / "checks")
            hidden = run_hidden_acceptance(
                task.hidden_script, check_root, python_executable=python_executable, executor=executor,
            )
    tool_latency = _tool_latency_ms(events)
    usage_dict = latest.usage
    model_latency = None if usage_dict is None else usage_dict.get("model_latency_ms")
    estimated = None if usage_dict is None else usage_dict.get("estimated_cost")
    return _result(
        task,
        variant=variant,
        tree_hash=tree_hash,
        code_commit=code_commit,
        profile_id=profile_id,
        run_id=run.run_id,
        run_status=run_status,
        hidden=hidden,
        elapsed_ms=(time.perf_counter() - started) * 1000,
        queued_ms=queued_ms,
        usage=usage_dict,
        budget=budget,
        workspace_revision=latest.workspace_revision,
        platform_error=platform_error,
        events=events,
        model_latency_ms=model_latency,
        tool_latency_ms=tool_latency,
        estimated_cost=estimated,
        skills_enabled=variant_settings.review_agent_skills_enabled,
        context_optimization=variant_settings.review_agent_context_optimization,
        reviewer=reviewer,
        delivery_error=delivery_error,
        patch_sha256=patch_sha256,
        hidden_target=hidden_target,
        verification_status=(latest.verification or {}).get("status"),
        tool_calls=len(store.list_tool_executions(run.run_id)),
    )


def _replay_delivery(
    service: TaskService, run_id: str, baseline: Path, tree_hash: str,
    destination: Path, workspace_revision: str | None,
) -> tuple[str | None, str | None]:
    patch = next((item for item in service.list_artifacts(run_id) if item.kind == "patch"
                  and item.summary == "delivery.patch"), None)
    if patch is None:
        return None, "Run did not publish delivery.patch."
    try:
        _, patch_path = service.get_artifact_file(run_id, patch.artifact_id)
        body = patch_path.read_bytes()
        sha = file_sha256(body)
        if not body or sha != patch.content_hash or len(body) != patch.size_bytes:
            return sha, "Delivery patch is empty or does not match its registered digest."
        if materialize_sample(baseline, destination) != tree_hash:
            return sha, "Frozen source changed before replay."
        applied = subprocess.run(
            ["git", "apply", "--binary", "--whitespace=nowarn"],
            cwd=destination, input=body, capture_output=True, timeout=30, check=False,
        )
        if applied.returncode != 0:
            error = applied.stderr.decode("utf-8", errors="replace").strip()
            return sha, f"Delivery patch failed to apply: {error[:500]}"
        if workspace_revision and compute_workspace_revision(destination) != workspace_revision:
            return sha, "Replayed patch does not match the run's verified workspace version."
    except (OSError, subprocess.TimeoutExpired, TaskNotFoundError) as exc:
        return None, f"Delivery patch replay failed: {type(exc).__name__}: {exc}"
    return sha, None


def _failure_reason(
    events: list[Any] | None,
    *,
    platform_error: str | None,
    outcome: str,
    delivery_error: str | None = None,
    hidden: HiddenOutcome | None = None,
) -> str | None:
    if outcome == "success":
        return None
    if platform_error:
        return platform_error
    if outcome == "delivery" and delivery_error:
        return delivery_error
    for event in reversed(events or []):
        etype = getattr(event, "type", None)
        message = getattr(event, "message", None) or ""
        if etype in {"run.failed", "model.error", "run.interrupted", "run.needs_attention"} and message:
            return message
    if hidden is not None and hidden.could_not_run:
        return hidden.stderr or outcome
    if outcome == "verification" and hidden is not None:
        return f"Independent acceptance exited with code {hidden.exit_code}."
    return outcome


def _tool_latency_ms(events: list[Any]) -> float | None:
    total = 0.0
    found = False
    for event in events:
        payload = getattr(event, "payload", None) or {}
        if not isinstance(payload, dict):
            continue
        value = payload.get("duration_ms") or payload.get("tool_latency_ms")
        if value is None:
            continue
        found = True
        total += float(value)
    return total if found else None


def _result(
    task: EvalTask,
    *,
    variant: EvalVariant,
    tree_hash: str,
    code_commit: str | None,
    profile_id: str,
    run_id: str | None,
    run_status: str | None,
    hidden: HiddenOutcome | None,
    elapsed_ms: float,
    queued_ms: float | None,
    usage: dict[str, Any] | None,
    budget: dict[str, Any] | None,
    workspace_revision: str | None,
    platform_error: str | None,
    events: list[Any] | None = None,
    model_latency_ms: float | None = None,
    tool_latency_ms: float | None = None,
    estimated_cost: float | None = None,
    skills_enabled: bool,
    context_optimization: bool,
    reviewer: str | None = None,
    delivery_error: str | None = None,
    patch_sha256: str | None = None,
    hidden_target: Literal["patch", "workspace"] | None = None,
    verification_status: str | None = None,
    tool_calls: int = 0,
) -> EvalResult:
    outcome = classify_outcome(
        hidden=hidden or HiddenOutcome(passed=False, exit_code=None, could_not_run=False),
        run_status=run_status,
        budget=budget,
        events=events,
        platform_error=platform_error,
        delivery_error=delivery_error,
    )
    return EvalResult(
        task_id=task.task_id,
        set=task.set,
        variant=variant,
        sample=task.sample,
        tree_hash=tree_hash,
        code_commit=code_commit,
        profile_id=profile_id,
        run_id=run_id,
        run_status=run_status,
        hidden_passed=hidden is not None and hidden.passed,
        outcome=outcome,
        failure_reason=_failure_reason(
            events, platform_error=platform_error, outcome=outcome,
            delivery_error=delivery_error, hidden=hidden,
        ),
        usage=usage,
        budget=budget,
        queued_ms=queued_ms,
        elapsed_ms=elapsed_ms,
        model_latency_ms=model_latency_ms,
        tool_latency_ms=tool_latency_ms,
        estimated_cost=estimated_cost,
        workspace_revision=workspace_revision,
        hidden_exit_code=hidden.exit_code if hidden is not None else None,
        reviewer=reviewer or reviewer_for(variant),
        skills_enabled=skills_enabled,
        context_optimization=context_optimization,
        delivery_passed=outcome == "success",
        patch_sha256=patch_sha256,
        patch_applied=hidden_target == "patch",
        hidden_target=hidden_target,
        verification_status=verification_status,
        tool_calls=tool_calls,
    )
