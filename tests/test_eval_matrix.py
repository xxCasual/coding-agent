from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from review_agent.config import Settings
from review_agent.eval import matrix


def test_matrix_resumes_after_provider_budget_denial(tmp_path: Path, monkeypatch) -> None:
    manifest = tmp_path / "tasks.json"
    manifest.write_text("{}")
    ledger = tmp_path / "budget.json"
    ledger.write_text(json.dumps({
        "limit_cny": 1, "requests": [], "peak_cny_per_million": {"input": 1, "output": 2},
    }))
    settings = Settings(
        deepseek_api_key="local-test", deepseek_model="deepseek-flash",
        review_agent_budget_path=str(ledger), review_agent_price_currency="CNY",
        review_agent_price_input_per_1m=1, review_agent_price_output_per_1m=2,
        review_agent_price_as_of="fixture", review_agent_data_root=str(tmp_path),
        review_agent_executor_backend="docker",
    )
    monkeypatch.setattr(matrix, "_clean_commit", lambda root: "committed")
    monkeypatch.setattr(matrix, "resolve_task_image", lambda settings: "sha256:frozen")
    monkeypatch.setattr(matrix, "load_manifest", lambda *args, **kwargs: [
        SimpleNamespace(task_id="pilot", tree_hash="base", difficulty="L1", budget={"max_steps": 12}),
    ])
    monkeypatch.setattr(matrix, "preflight_manifest", lambda *args: [
        {"task_id": "pilot", "passed": True, "candidate_hash": "with-test"},
    ])
    calls = []

    def run(task, *, variant, settings, **kwargs):
        assert settings.review_agent_context_optimization
        calls.append(variant)
        denied = variant == "test-loop" and calls.count(variant) == 1
        row = {"task_id": task.task_id, "variant": variant, "candidate_hash": "with-test",
               "outcome": "implementation" if denied else "success", "delivery_passed": not denied}
        return SimpleNamespace(
            to_json=lambda: row, run_id=None, candidate_hash="with-test", outcome=row["outcome"],
            failure_code="budget_exhausted" if denied else None, delivery_passed=not denied,
        )

    monkeypatch.setattr(matrix, "run_eval_task", run)
    output = tmp_path / "runs"
    with pytest.raises(ValueError, match="interrupted the matrix"):
        matrix.run_matrix(manifest, output, design="harness", settings=settings)

    report = matrix.run_matrix(manifest, output, design="harness", settings=settings)
    assert report["expected_attempts"] == 3
    assert calls == ["baseline", "test-loop", "test-loop", "full"]
    assert len(matrix.read_jsonl(output / "interruptions.jsonl")) == 1
    assert all(arm["first_attempt_delivery_rate"] == 1 for arm in report["arms"].values())


def test_context_pair_usage_excludes_incomplete_provider_counts() -> None:
    def row(task, arm, tokens, known_calls):
        return {
            "task_id": task, "arm": arm, "delivery_passed": True, "budget": {"repair_rounds": 2},
            "trace": {"model_calls": 2, "usage": {"input_tokens": {
                "known_total": tokens, "known_calls": known_calls,
            }}},
        }

    result = matrix.summarize_context_pairs([
        row("complete", "context-off", 100, 2), row("complete", "context-on", 75, 2),
        row("partial", "context-off", 100, 2), row("partial", "context-on", 10, 1),
    ])
    assert result["pairs"] == result["multi_repair_pairs"] == 2
    assert result["complete_input_token_pairs"] == 1
    assert result["relative_input_token_reduction"] == 0.25
