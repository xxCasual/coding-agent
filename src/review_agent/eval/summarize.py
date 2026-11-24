from __future__ import annotations

import json
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from statistics import mean
from typing import Any


def summarize_jsonl(path: Path) -> dict[str, Any]:
    """Aggregate known eval JSONL rows. Does not reimplement scoring."""
    return summarize_rows(read_jsonl(path))


def read_jsonl(path: Path) -> list[dict]:
    with path.open(encoding="utf-8") as rows:
        return [json.loads(line) for line in rows if line.strip()]


def summarize_rows(rows: list[dict]) -> dict[str, Any]:
    total = len(rows)
    successes = sum(1 for row in rows if row.get("outcome") == "success")
    delivery_rows = [row for row in rows if "delivery_passed" in row]
    deliveries = sum(row.get("delivery_passed") is True for row in delivery_rows)
    reasons = Counter(row.get("outcome") for row in rows)
    variants = {}
    for row in rows:
        variant = row.get("variant") or "unknown"
        bucket = variants.setdefault(variant, {"total": 0, "success": 0})
        bucket["total"] += 1
        if row.get("outcome") == "success":
            bucket["success"] += 1
    result = {
        "attempts": total,
        "successes": successes,
        "completion_rate": (successes / total) if total else None,
        "delivery_attempts": len(delivery_rows),
        "delivery_passes": deliveries,
        "first_attempt_delivery_rate": deliveries / len(delivery_rows) if delivery_rows else None,
        "artifact_passes": sum(row.get("hidden_passed") is True for row in rows),
        "runs_succeeded": sum(row.get("run_status") == "succeeded" for row in rows),
        "outcomes": dict(reasons),
        "by_variant": variants,
        "metrics": _metrics(rows),
    }
    result["by_difficulty"] = {
        level: _metrics([row for row in rows if row.get("difficulty") == level])
        for level in ("L1", "L2", "L3") if any(row.get("difficulty") == level for row in rows)
    }
    return result


def _average(rows: list[dict], getter: Callable[[dict], int | float | None]) -> dict:
    values = [value for row in rows if (value := getter(row)) is not None]
    return {"mean": mean(values) if values else None, "known": len(values), "attempts": len(rows)}


def _metrics(rows: list[dict]) -> dict:
    currencies = sorted({row["estimated_cost_currency"] for row in rows if row.get("estimated_cost_currency")})
    return {
        "attempts": len(rows),
        "delivery_passes": sum(row.get("delivery_passed") is True for row in rows),
        "artifact_passes": sum(row.get("hidden_passed") is True for row in rows),
        "runs_succeeded": sum(row.get("run_status") == "succeeded" for row in rows),
        "mean_tool_calls": _average(rows, lambda row: row.get("tool_calls")),
        "mean_elapsed_ms": _average(rows, lambda row: row.get("elapsed_ms")),
        "mean_input_tokens": _average(rows, lambda row: (row.get("usage") or {}).get("input_tokens")),
        "mean_output_tokens": _average(rows, lambda row: (row.get("usage") or {}).get("output_tokens")),
        "failure_codes": dict(Counter(row["failure_code"] for row in rows if row.get("failure_code"))),
        "estimated_cost_by_currency": {
            currency: _average(rows, lambda row: row.get("estimated_cost")
                               if row.get("estimated_cost_currency") == currency else None)
            for currency in currencies
        },
        "outcomes": dict(Counter(row.get("outcome") for row in rows)),
    }
