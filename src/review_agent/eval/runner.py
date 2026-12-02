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
from review_agent.eval.corpus import materialize_task, task_source
from review_agent.eval.models import EvalResult, EvalTask, EvalVariant, HiddenOutcome
from review_agent.eval.snapshot import load_manifest, materialize_sample
from review_agent.eval.summarize import summarize_rows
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
    selected_settings = settings or get_settings()
    data_root = Path(selected_settings.review_agent_data_root).expanduser().resolve()
    for task in tasks:
        task_source(task, repo, data_root)
    image_id = resolve_task_image(selected_settings)
    if image_id:
        selected_settings = selected_settings.model_copy(update={"review_agent_task_image": image_id})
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
                settings=selected_settings,
                profile_id=profile_id,
                image_id=image_id,
            )
            results.append(result)
            handle.write(json.dumps(result.to_json(), ensure_ascii=False) + "\n")
            handle.flush()
    rows = [item.to_json() for item in results]
    (out_dir / f"{variant}.summary.json").write_text(
        json.dumps({"variant": variant, **summarize_rows(rows), "results": rows}, indent=2)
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
    image_id: str | None = None,
    experiment: str | None = None,
    memory_store: InMemoryTaskStore | None = None,
    memory_workspace_id: str | None = None,
    reflection_client: Any | None = None,
) -> EvalResult:
    started = time.perf_counter()
    acceptance = _acceptance_for(task, variant)
    base_settings = settings or get_settings()
    variant_settings = apply_variant(base_settings, variant)
    max_steps = int(task.budget.get("max_steps", 24))
    max_repairs = int(task.budget.get("max_verification_repairs", 2))
    expanded = experiment in {"full-expanded", "full-explorer"}
    if expanded:
        max_steps *= 2
    mode = {"memory-seed": "readwrite", "memory-read": "readonly"}.get(experiment, "off")
    variant_settings = variant_settings.model_copy(update={
        "review_agent_explorer_enabled": experiment == "full-explorer",
        "review_agent_planner_mode": "off",
        "review_agent_web_search_enabled": False,
        "review_agent_memory_enabled": mode != "off",
        "review_agent_memory_mode": mode,
        "review_agent_memory_reflection_enabled": experiment == "memory-seed",
        "review_agent_total_model_calls": max_steps if expanded else None,
        "review_agent_parallel_explorers": 1,
        "review_agent_agent_max_steps": max_steps,
        "review_agent_max_verification_repairs": max_repairs,
    })
    data_root = Path(variant_settings.review_agent_data_root).expanduser().resolve()
    origin = sample_root or task_source(task, repo_root, data_root)
    if task.source is not None and variant_settings.review_agent_executor_backend != "docker":
        raise ValueError("Upstream evaluation requires the Docker task executor")
    attempt_id = uuid.uuid4().hex
    work = data_root / "eval-origins" / f"{task.task_id}-{attempt_id}"
    include_visible = variant != "baseline"
    tree_hash, candidate_hash = materialize_task(
        task, origin, work, include_visible_test=include_visible
    )
    if task.tree_hash and task.tree_hash != tree_hash:
        return _result(
            task,
            variant=variant,
            tree_hash=tree_hash,
            candidate_hash=candidate_hash,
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
    workspace_id = memory_workspace_id or f"eval-{attempt_id}"
    manager.register(workspace_id, work, display_name=task.task_id)
    store = memory_store if memory_store is not None else InMemoryTaskStore()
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
    requirement = task.requirement
    if task.allowed_paths:
        requirement += "\n\nEditable paths: " + ", ".join(task.allowed_paths) + "."
    if include_visible and task.visible_test is not None:
        requirement += "\nThe supplied coding_eval_visible.py is a fixed test. Leave it unchanged."
    run = service.create_run(
        session.session_id,
        requirement,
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
    reflection = {}
    if experiment == "memory-seed" and (latest.orchestration or {}).get("reflection"):
        import asyncio
        from review_agent.harness.memory.reflection import reflect_run

        if reflection_client is None:
            raise ValueError("Memory seed requires an explicit reflection client")
        asyncio.run(reflect_run(store, run.run_id, reflection_client))
        latest = store.get_run(run.run_id) or run
        intent = (latest.orchestration or {}).get("reflection", {})
        reflection = {key: intent.get(key) for key in ("status", "memory_ids", "usage")}
    events = store.list_events(run.run_id)
    budget = {
        **task.budget, **(latest.budget or {}),
        "max_steps": max_steps,
        "max_verification_repairs": max_repairs,
        "repair_rounds": sum(event.type == "verification.repair" for event in events),
        **({"reflection": reflection} if reflection else {}),
        **({"memory_recall": [event.payload for event in events
                              if event.type in {"memory.suggested", "memory.read"}]}
           if experiment == "memory-read" else {}),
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
                service, run.run_id, work, candidate_hash, replay_root, latest.workspace_revision,
                task.allowed_paths,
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
        candidate_hash=candidate_hash,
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
        estimated_cost_currency=variant_settings.review_agent_price_currency,
        model_name=variant_settings.get_model_profile(profile_id).model,
        task_image_id=image_id,
    )


def _replay_delivery(
    service: TaskService, run_id: str, baseline: Path, tree_hash: str,
    destination: Path, workspace_revision: str | None,
    allowed_paths: list[str],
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
        if allowed_paths and not _changes_within_scope(destination, allowed_paths):
            return sha, "Delivery patch changes a file outside the task's editable paths."
    except (OSError, subprocess.TimeoutExpired, TaskNotFoundError) as exc:
        return None, f"Delivery patch replay failed: {type(exc).__name__}: {exc}"
    return sha, None


def _changes_within_scope(root: Path, allowed: list[str]) -> bool:
    commands = (
        ["git", "diff", "--no-ext-diff", "--name-only", "-z", "HEAD"],
        ["git", "ls-files", "--others", "--exclude-standard", "-z"],
    )
    for command in commands:
        completed = subprocess.run(command, cwd=root, capture_output=True, timeout=10, check=False)
        if completed.returncode:
            return False
        for entry in completed.stdout.decode("utf-8", "surrogateescape").split("\0"):
            if entry and not any(entry == item or entry.startswith(item.rstrip("/") + "/") for item in allowed):
                return False
    return True


def resolve_task_image(settings: Settings) -> str | None:
    if settings.review_agent_executor_backend != "docker":
        return None
    completed = subprocess.run(
        ["docker", "image", "inspect", "--format", "{{.Id}}", settings.review_agent_task_image],
        capture_output=True, text=True, timeout=10, check=False,
    )
    if completed.returncode:
        raise ValueError(f"Build the configured Docker task image before evaluating: {settings.review_agent_task_image}")
    return completed.stdout.strip()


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
    estimated_cost_currency: str | None = None,
    model_name: str | None = None,
    task_image_id: str | None = None,
    candidate_hash: str | None = None,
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
        difficulty=task.difficulty,
        estimated_cost_currency=estimated_cost_currency,
        model_name=model_name,
        task_image_id=task_image_id,
        candidate_hash=candidate_hash,
        failure_code=next((
            event.payload["error_code"] for event in reversed(events or [])
            if event.type in {"model.error", "run.failed"} and isinstance(event.payload, dict)
            and event.payload.get("error_code")
        ), None),
    )
