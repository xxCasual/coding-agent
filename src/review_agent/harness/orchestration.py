"""Frozen opt-in configuration and durable model request accounting."""
from __future__ import annotations

import asyncio
from copy import deepcopy
from typing import Any

from review_agent.config import Settings
from review_agent.db.codec import merge_usage
from review_agent.harness.models import ModelTurnResult, Usage
from review_agent.harness.task_store import RunRecord, TaskStore


def freeze_options(
    settings: Settings, *, task_mode: str, explorer: bool | None = None,
    planner: str | None = None, memory_mode: str | None = None,
) -> dict[str, Any] | None:
    request = {key: value for key, value in {
        "explorer": explorer, "planner": planner, "memory_mode": memory_mode,
    }.items() if value is not None}
    enabled = task_mode == "develop" and (
        settings.review_agent_explorer_enabled if explorer is None else explorer
    )
    planner_mode = planner or settings.review_agent_planner_mode
    if task_mode == "review":
        planner_mode = "off"
    memory = memory_mode or settings.review_agent_memory_mode
    total = settings.review_agent_total_model_calls
    if enabled or planner_mode != "off":
        total = total or 2 * settings.review_agent_agent_max_steps
    if not (request or enabled or total or memory != "legacy"):
        return None
    return {"request": request, "config": {
        "explorer": enabled, "planner": planner_mode, "memory_mode": memory,
        "web_packages": sorted({x.strip().lower() for x in settings.review_agent_web_search_packages.split(",") if x.strip()}),
        "web_max_calls": settings.review_agent_web_search_max_calls,
        "web_search": settings.review_agent_web_search_enabled and planner_mode != "off",
        "reflection": settings.review_agent_memory_reflection_enabled and memory == "readwrite",
        "explorer_steps": settings.review_agent_explorer_max_steps,
        "planner_steps": settings.review_agent_planner_max_steps,
        "parallel_explorers": settings.review_agent_parallel_explorers,
        "coder_steps": settings.review_agent_agent_max_steps,
        "reviewer_steps": settings.review_agent_reviewer_max_steps,
        "total_calls": total,
    }}


def options(run: RunRecord) -> dict[str, Any]:
    return (run.orchestration or {}).get("config", {})


def journal_write(store: TaskStore, run_id: str, change):
    def mutate(run: RunRecord):
        journal = deepcopy(run.orchestration or {})
        result = change(run, journal)
        run.orchestration = journal
        return result
    return store.mutate_orchestration(run_id, mutate)


async def accounted_turn(
    store: TaskStore, run_id: str, invocation_id: str, role: str, profile_id: str,
    complete,
) -> ModelTurnResult:
    def claim(run, journal):
        turns = journal.setdefault("model_turns", {})
        if invocation_id in turns:
            entry = turns[invocation_id]
            if "response" in entry:
                return ModelTurnResult.model_validate(entry["response"])
            return ModelTurnResult(
                raw_error="The previous model request may have been sent; its result is unknown.",
                error_code="model_request_unknown",
            )
        config = options(run)
        role_count = sum(entry["role"] == role for entry in turns.values())
        if len(turns) >= config["total_calls"] or (
            role == "reviewer" and role_count >= config["reviewer_steps"]
        ):
            return ModelTurnResult(raw_error="Run model call budget exhausted.", error_code="step_budget")
        turns[invocation_id] = {"role": role, "status": "sending"}
        budget = dict(run.budget or {})
        budget.update(max_steps=config["coder_steps"], reviewer_max_steps=config["reviewer_steps"],
                      max_total_model_calls=config["total_calls"], total_model_calls=len(turns))
        budget["step_count" if role == "coder" else f"{role}_step_count"] = role_count + 1
        run.budget = budget
        # Until a response is durable the counter includes a possibly sent request.
        return None

    cached = journal_write(store, run_id, claim)
    if cached is not None:
        return cached

    def settle(turn: ModelTurnResult | None) -> None:
        def persist(run, journal):
            entry = journal["model_turns"][invocation_id]
            if entry["status"] != "sending":
                return
            entry["status"] = "completed" if turn is not None else "unknown"
            if turn is not None:
                entry["response"] = turn.model_dump(mode="json")
            usage = (turn.usage if turn else None) or Usage(profile_id=profile_id)
            run.usage = merge_usage(run.usage, usage.model_dump(mode="json"))
        journal_write(store, run_id, persist)

    try:
        turn = await complete()
    except TimeoutError:
        turn = ModelTurnResult(raw_error="Model request timed out.", error_code="model_timeout")
    except (Exception, asyncio.CancelledError):
        settle(None)
        raise
    settle(turn)
    return turn
