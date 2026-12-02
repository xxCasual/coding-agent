"""Run a frozen, budgeted harness or context comparison against the real model."""
from __future__ import annotations

import fcntl
import hashlib
import json
import shutil
import subprocess
from collections import Counter
from dataclasses import asdict
from pathlib import Path
from statistics import mean
from typing import Literal

from review_agent.config import Settings
from review_agent.eval.corpus import preflight_manifest
from review_agent.eval.models import EvalVariant
from review_agent.eval.runner import REPO_ROOT, resolve_task_image, run_eval_task
from review_agent.eval.snapshot import load_manifest
from review_agent.eval.summarize import read_jsonl, summarize_rows
from review_agent.harness.budget import BudgetLedger
from review_agent.run_trace import load_trace, summarize_trace

Design = Literal["harness", "context", "explorer", "memory"]
Arm = tuple[str, EvalVariant, bool]
_ARMS: dict[Design, tuple[Arm, ...]] = {
    "harness": (("baseline", "baseline", True), ("test-loop", "test-loop", True), ("full", "full", True)),
    "explorer": (("full", "full", True), ("full-expanded", "full", True), ("full-explorer", "full", True)),
    "context": (("context-off", "test-loop", False), ("context-on", "test-loop", True)),
}
_PROVIDER_FAILURES = {"budget_exhausted", "missing_api_key", "model_timeout", "stream_failed", "TimeoutError"}


def run_matrix(
    manifest: Path,
    output: Path,
    *,
    design: Design,
    settings: Settings,
    profile_id: str = "deepseek",
    repo_root: Path = REPO_ROOT,
    task_ids: tuple[str, ...] = (),
) -> dict:
    profile = settings.get_model_profile(profile_id)
    if not settings.api_key_for_profile(profile) or not settings.review_agent_budget_path:
        raise ValueError(f"Configure {profile.api_key_env} and an approved REVIEW_AGENT_BUDGET_PATH to run the real matrix")
    if settings.review_agent_price_currency != "CNY":
        raise ValueError("Set REVIEW_AGENT_PRICE_CURRENCY=CNY for the shared CNY ledger")
    if settings.review_agent_executor_backend != "docker":
        raise ValueError("The real matrix requires the Docker task executor")

    ledger = BudgetLedger(settings.review_agent_budget_path)
    ledger.require_available(profile)
    image = resolve_task_image(settings)
    tasks = load_manifest(manifest, repo_root=repo_root)
    if task_ids:
        wanted = set(task_ids)
        tasks = [task for task in tasks if task.task_id in wanted]
        if wanted != {task.task_id for task in tasks}:
            raise ValueError("One or more requested tasks are absent from the manifest")
    if not tasks or not all(task.tree_hash and task.difficulty for task in tasks):
        raise ValueError("The matrix requires frozen tree hashes and difficulties for every task")
    if design == "context" and not 5 <= len(tasks) <= 10:
        raise ValueError("The context comparison requires a frozen set of 5–10 tasks")

    commit = _clean_commit(repo_root)
    settings = settings.model_copy(update={
        "review_agent_task_image": image,
        "review_agent_tracing_enabled": True,
        "review_agent_memory_enabled": False,
        "review_agent_mcp_servers": "[]",
        "review_agent_skills_extra_roots": "",
        "review_agent_demo_fixture": None,
    })
    if design == "memory":
        if len(tasks) != 2:
            raise ValueError("A memory experiment needs two task IDs from the same source in manifest order")
        return _run_memory_pair(tasks, output, settings, profile_id, repo_root, commit, image, ledger)
    arms = _ARMS[design]
    protocol = {
        "design": design,
        "commit": commit,
        "task_image_id": image,
        "manifest_sha256": hashlib.sha256(manifest.read_bytes()).hexdigest(),
        "profile": asdict(profile),
        "executor": {
            "network": settings.review_agent_docker_network,
            "cpu": settings.review_agent_docker_cpus,
            "memory": settings.review_agent_docker_memory,
            "pids": settings.review_agent_docker_pids,
            "timeout_s": settings.review_agent_command_timeout_seconds,
            "command_preview_chars": settings.review_agent_command_preview_chars,
        },
        "reviewer_max_steps": settings.review_agent_reviewer_max_steps,
        "context_reserve_output_tokens": settings.review_agent_context_reserve_output_tokens,
        "tasks": [{"task_id": task.task_id, "tree_hash": task.tree_hash, "budget": task.budget} for task in tasks],
        **({"explorer_protocol": {"budget_multiplier": 2,
                                   "explorer_max_steps": settings.review_agent_explorer_max_steps,
                                   "planner": "off", "memory": "off", "web_search": False}}
           if design == "explorer" else {}),
        "arms": [{"name": name, "variant": variant, "context_optimization": optimize}
                 for name, variant, optimize in arms],
    }
    output.mkdir(parents=True, exist_ok=True)
    data_root = Path(settings.review_agent_data_root)
    with (output / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        protocol_path = output / "protocol.json"
        if protocol_path.exists():
            recorded = json.loads(protocol_path.read_text())
            if {k: v for k, v in recorded.items() if k not in {"commit", "resumed_commits"}} != {
                k: v for k, v in protocol.items() if k != "commit"
            }:
                raise ValueError("The output directory belongs to a different evaluation protocol")
            if recorded.get("commit") != commit:
                prior = list(recorded.get("resumed_commits") or [recorded["commit"]])
                if commit not in prior:
                    prior.append(commit)
                protocol["resumed_commits"] = prior
        checks = (preflight_manifest(manifest, repo_root, settings, task_ids=list(task_ids))
                  if task_ids else preflight_manifest(manifest, repo_root, settings))
        _write_json(output / "preflight.json", checks)
        if any(not row["passed"] for row in checks):
            raise ValueError("Corpus preflight failed. See preflight.json")
        _write_json(protocol_path, protocol)
        arm_variants = {name: variant for name, variant, _ in arms}
        expected_hashes = {
            (row["task_id"], name): (
                row.get("tree_hash", row["candidate_hash"])
                if variant == "baseline"
                else row["candidate_hash"]
            )
            for row in checks
            for name, variant in arm_variants.items()
        }
        journal = output / "runs.jsonl"
        rows = read_jsonl(journal) if journal.exists() else []
        completed = {(row["task_id"], row["arm"]) for row in rows}
        expected = {(task.task_id, name) for task in tasks for name, _, _ in arms}
        if len(completed) != len(rows) or not completed <= expected or any(
            row["candidate_hash"] != expected_hashes[(row["task_id"], row["arm"])] for row in rows
        ):
            raise ValueError("Existing evaluation rows do not match the frozen inputs")
        for index, task in enumerate(tasks):
            offset = index % len(arms)
            for name, variant, optimize in (*arms[offset:], *arms[:offset]):
                if (task.task_id, name) in completed:
                    continue
                ledger.require_available(profile)
                selected = settings.model_copy(update={"review_agent_context_optimization": optimize})
                extra = {"experiment": name} if design == "explorer" else {}
                result = run_eval_task(task, variant=variant, repo_root=repo_root, code_commit=commit,
                                       settings=selected, profile_id=profile_id, image_id=image, **extra)
                row = {**result.to_json(), "arm": name}
                if result.candidate_hash != expected_hashes[(task.task_id, name)]:
                    raise ValueError(f"{task.task_id}: generated snapshot differs from preflight")
                try:
                    trace = load_trace(data_root, result.run_id) if result.run_id else None
                except FileNotFoundError:
                    trace = None
                row["trace"] = summarize_trace(trace) if trace else None
                provider_failure = result.failure_code in _PROVIDER_FAILURES or any(
                    item["name"] == "model" and item["attributes"].get("error_code") in _PROVIDER_FAILURES
                    for item in (trace["spans"] if trace else ())
                )
                if result.outcome in {"platform", "environment"} or (provider_failure and not result.delivery_passed):
                    _append_row(output / "interruptions.jsonl", row)
                    raise ValueError(f"{task.task_id}/{name} interrupted the matrix. See interruptions.jsonl")
                _append_row(journal, row)
                rows.append(row)
                print(f"{task.task_id} {name} {result.outcome}", flush=True)

        summary = {name: summarize_rows([row for row in rows if row["arm"] == name]) for name, _, _ in arms}
        report = {"design": design, "expected_attempts": len(expected), "arms": summary,
                  "observability": _trace_totals(rows)}
        if design == "explorer":
            passed = {(row["task_id"], row["arm"]): row["delivery_passed"] for row in rows}
            report["paired_tasks"] = [
                {"task_id": task.task_id, **{name: passed[(task.task_id, name)] for name, _, _ in arms}}
                for task in tasks
            ]
        if design == "context":
            report["pairs"] = summarize_context_pairs(rows)
        _write_json(output / "summary.json", report)
        return report


def _run_memory_pair(tasks, output, settings, profile_id, repo_root, commit, image, ledger):
    from uuid import uuid4

    from review_agent.harness.model_client import OpenAICompatibleModelClient
    from review_agent.harness.task_store import InMemoryTaskStore

    if tasks[0].source is None or tasks[1].source is None or tasks[0].source.repository != tasks[1].source.repository:
        raise ValueError("Memory pair must share an upstream repository with frozen task snapshots")
    output.mkdir(parents=True, exist_ok=True)
    run_path = output / "runs.jsonl"
    if run_path.exists():
        raise ValueError("Use an empty output directory for a new memory pair")
    _write_json(output / "protocol.json", {
        "design": "memory", "commit": commit, "image": image,
        "profile": asdict(settings.get_model_profile(profile_id)),
        "tasks": [{"task_id": task.task_id, "tree_hash": task.tree_hash, "budget": task.budget} for task in tasks],
    })
    rows = []
    with run_path.open("x", encoding="utf-8") as handle:
        for arm in ("memory-off", "memory-on"):
            store = InMemoryTaskStore()
            namespace = f"eval-memory-{uuid4().hex}"
            ledger.require_available(settings.get_model_profile(profile_id))
            client = OpenAICompatibleModelClient(settings=settings)
            for index, task in enumerate(tasks):
                experiment = "memory-seed" if index == 0 else ("memory-read" if arm == "memory-on" else None)
                result = run_eval_task(
                    task, variant="full", repo_root=repo_root, code_commit=commit, settings=settings,
                    profile_id=profile_id, image_id=image, experiment=experiment,
                    memory_store=store, memory_workspace_id=namespace, reflection_client=client,
                )
                row = {"arm": arm, **result.to_json()}
                rows.append(row)
                handle.write(json.dumps(row, ensure_ascii=False) + "\n")
                handle.flush()
                if result.outcome in {"platform", "environment"}:
                    raise ValueError(f"Memory pair stopped at {task.task_id}/{arm}: {result.outcome}")
                if experiment == "memory-seed" and row["budget"].get("reflection", {}).get("status") != "completed":
                    raise ValueError("Treatment seed did not complete reflection")
    report = {"design": "memory", "expected_attempts": 4, "rows": rows}
    _write_json(output / "summary.json", report)
    return report


def _clean_commit(root: Path) -> str:
    def git(*args: str) -> str:
        return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True,
                              check=True, timeout=10).stdout.strip()

    if git("status", "--porcelain"):
        raise ValueError("Commit the evaluation inputs before running the real matrix")
    return git("rev-parse", "HEAD")


def _write_json(path: Path, data: dict | list) -> None:
    pending = path.with_suffix(".tmp")
    pending.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    pending.replace(path)


def _append_row(path: Path, row: dict) -> None:
    pending = path.with_suffix(".tmp")
    with pending.open("wb") as handle:
        if path.exists():
            with path.open("rb") as previous:
                shutil.copyfileobj(previous, handle)
        handle.write((json.dumps(row, ensure_ascii=False) + "\n").encode("utf-8"))
    pending.replace(path)


def _trace_totals(rows: list[dict]) -> dict:
    traces = [row["trace"] for row in rows if row.get("trace")]
    failures: Counter = Counter()
    for trace in traces:
        failures.update(trace["failure_signals"])
    calls = sum(trace["tool_calls"] for trace in traces)
    failed = sum(trace["tool_failures"] for trace in traces)
    return {"known_traces": len(traces), "attempts": len(rows), "tool_calls": calls, "tool_failures": failed,
            "tool_failure_rate": failed / calls if calls else None, "failure_signals": dict(failures)}


def summarize_context_pairs(rows: list[dict]) -> dict:
    arms = {(row["task_id"], row["arm"]): row for row in rows}
    details = []
    for task_id in dict.fromkeys(row["task_id"] for row in rows):
        off, on = (arms.get((task_id, name)) for name in ("context-off", "context-on"))
        if off is None or on is None:
            continue
        details.append({
            "task_id": task_id,
            "input_tokens_off": _complete_input_usage(off),
            "input_tokens_on": _complete_input_usage(on),
            "delivery_off": off["delivery_passed"], "delivery_on": on["delivery_passed"],
            "repairs_off": off["budget"]["repair_rounds"], "repairs_on": on["budget"]["repair_rounds"],
        })
    known = [row for row in details if row["input_tokens_off"] is not None and row["input_tokens_on"] is not None]
    before = mean(row["input_tokens_off"] for row in known) if known else None
    after = mean(row["input_tokens_on"] for row in known) if known else None
    return {
        "pairs": len(details), "complete_input_token_pairs": len(known),
        "mean_input_tokens_off": before, "mean_input_tokens_on": after,
        "relative_input_token_reduction": (before - after) / before if before else None,
        "delivery_passes_off": sum(row["delivery_off"] for row in details),
        "delivery_passes_on": sum(row["delivery_on"] for row in details),
        "multi_repair_pairs": sum(max(row["repairs_off"], row["repairs_on"]) >= 2 for row in details),
        "multi_repair_both_arms": sum(min(row["repairs_off"], row["repairs_on"]) >= 2 for row in details),
        "tasks": details,
    }


def _complete_input_usage(row: dict) -> int | None:
    trace = row["trace"]
    if trace is None or not trace["model_calls"]:
        return None
    usage = trace["usage"]["input_tokens"]
    return usage["known_total"] if usage["known_calls"] == trace["model_calls"] else None
