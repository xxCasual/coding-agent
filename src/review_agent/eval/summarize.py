from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any


def summarize_jsonl(path: Path) -> dict[str, Any]:
    """Aggregate known eval JSONL rows. Does not reimplement scoring."""
    rows: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            rows.append(json.loads(line))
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
    return {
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
    }
