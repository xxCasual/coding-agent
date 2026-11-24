from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

Outcome = Literal[
    "success",
    "implementation",
    "verification",
    "budget",
    "environment",
    "model_protocol",
    "platform",
    "delivery",
]
EvalVariant = Literal["baseline", "test-loop", "full"]
TaskSet = Literal["dev", "heldout"]
TaskCategory = Literal["fix", "feature", "contract"]
TaskDifficulty = Literal["L1", "L2", "L3"]


@dataclass(frozen=True)
class UpstreamSource:
    repository: str
    base_commit: str
    fix_commit: str
    paths: tuple[str, ...]
    issue: str


@dataclass(frozen=True)
class EvalTask:
    task_id: str
    set: TaskSet
    category: TaskCategory
    sample: str
    tree_hash: str
    requirement: str
    allowed_paths: list[str]
    budget: dict[str, Any]
    hidden_script: Path
    reviewer_hard: bool = False
    visible_checks: tuple[tuple[str, ...], ...] = ()
    difficulty: TaskDifficulty | None = None
    source: UpstreamSource | None = None
    reference_patch: Path | None = None
    visible_test: Path | None = None
    regression_checks: tuple[tuple[str, ...], ...] = ()

    @classmethod
    def from_dict(cls, payload: dict[str, Any], *, repo_root: Path) -> EvalTask:
        hidden = payload.get("hidden_acceptance") or {}
        script = hidden.get("script") or hidden.get("path")
        if not script:
            raise ValueError(f"task {payload.get('task_id')} missing hidden_acceptance.script")
        task_id = str(payload["task_id"])
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,79}", task_id):
            raise ValueError(f"Invalid eval task ID: {task_id}")
        budget = dict(payload.get("budget") or {})
        budget.setdefault("max_steps", 24)
        budget.setdefault("max_verification_repairs", 2)
        source = payload.get("source")
        difficulty = payload.get("difficulty")
        if difficulty is not None and difficulty not in {"L1", "L2", "L3"}:
            raise ValueError(f"{task_id}: invalid difficulty")
        patch = payload.get("reference_patch")
        visible = payload.get("visible_test")
        return cls(
            task_id=task_id,
            set=payload.get("set") or "dev",
            category=payload["category"],
            sample=str(payload["sample"]),
            tree_hash=str(payload.get("tree_hash") or ""),
            requirement=str(payload["requirement"]),
            allowed_paths=list(payload.get("allowed_paths") or []),
            budget=budget,
            hidden_script=(repo_root / script).resolve(),
            reviewer_hard=bool(payload.get("reviewer_hard")),
            visible_checks=_checks(payload, "visible_checks"),
            difficulty=difficulty,
            source=UpstreamSource(**{**source, "paths": tuple(source["paths"])}) if source else None,
            reference_patch=(repo_root / patch).resolve() if patch else None,
            visible_test=(repo_root / visible).resolve() if visible else None,
            regression_checks=_checks(payload, "regression_checks"),
        )


def _checks(payload: dict, field: str) -> tuple[tuple[str, ...], ...]:
    checks = payload.get(field, [])
    if not isinstance(checks, list) or any(
        not isinstance(argv, list) or not argv
        or any(not isinstance(arg, str) or not arg for arg in argv)
        for argv in checks
    ):
        raise ValueError(f"{payload.get('task_id')}: invalid {field}")
    return tuple(tuple(argv) for argv in checks)


@dataclass
class HiddenOutcome:
    passed: bool
    exit_code: int | None
    could_not_run: bool
    stdout: str = ""
    stderr: str = ""


@dataclass
class EvalResult:
    task_id: str
    set: str
    variant: EvalVariant
    sample: str
    tree_hash: str
    code_commit: str | None
    profile_id: str
    run_id: str | None
    run_status: str | None
    hidden_passed: bool
    outcome: Outcome
    failure_reason: str | None
    usage: dict[str, Any] | None
    budget: dict[str, Any] | None
    queued_ms: float | None
    elapsed_ms: float
    model_latency_ms: float | None
    tool_latency_ms: float | None
    estimated_cost: float | None
    workspace_revision: str | None
    hidden_exit_code: int | None
    reviewer: str
    skills_enabled: bool
    context_optimization: bool
    delivery_passed: bool
    patch_sha256: str | None
    patch_applied: bool
    hidden_target: Literal["patch", "workspace"] | None
    verification_status: str | None
    tool_calls: int
    difficulty: TaskDifficulty | None = None
    estimated_cost_currency: str | None = None
    model_name: str | None = None
    task_image_id: str | None = None
    candidate_hash: str | None = None
    failure_code: str | None = None

    def to_json(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "set": self.set,
            "variant": self.variant,
            "sample": self.sample,
            "tree_hash": self.tree_hash,
            "code_commit": self.code_commit,
            "profile_id": self.profile_id,
            "run_id": self.run_id,
            "run_status": self.run_status,
            "hidden_passed": self.hidden_passed,
            "outcome": self.outcome,
            "failure_reason": self.failure_reason,
            "usage": self.usage,
            "budget": self.budget,
            "queued_ms": self.queued_ms,
            "elapsed_ms": self.elapsed_ms,
            "model_latency_ms": self.model_latency_ms,
            "tool_latency_ms": self.tool_latency_ms,
            "estimated_cost": self.estimated_cost,
            "workspace_revision": self.workspace_revision,
            "hidden_exit_code": self.hidden_exit_code,
            "reviewer": self.reviewer,
            "skills_enabled": self.skills_enabled,
            "context_optimization": self.context_optimization,
            "delivery_passed": self.delivery_passed,
            "patch_sha256": self.patch_sha256,
            "patch_applied": self.patch_applied,
            "hidden_target": self.hidden_target,
            "verification_status": self.verification_status,
            "tool_calls": self.tool_calls,
            "difficulty": self.difficulty,
            "estimated_cost_currency": self.estimated_cost_currency,
            "model_name": self.model_name,
            "task_image_id": self.task_image_id,
            "candidate_hash": self.candidate_hash,
            "failure_code": self.failure_code,
        }
