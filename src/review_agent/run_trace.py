from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import os
import re
import time
import uuid
from collections import Counter, defaultdict
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from review_agent.config import Settings
    from review_agent.harness.task_store import ApprovalRecord, RunRecord

logger = logging.getLogger(__name__)
_ID = re.compile(r"[a-zA-Z0-9_-]{1,80}\Z")
ERROR_STATES = frozenset({"error", "failed", "timed_out"})
_TOOL_NON_EXECUTIONS = {"waiting_approval", "approval_blocked", "approval_rejected", "cancelled"}


def _digest(value: str, n: int = 16) -> str:
    return hashlib.sha256(value.encode()).hexdigest()[:n]


def _unix_ns(value: str) -> int:
    return int(datetime.fromisoformat(value).timestamp() * 1_000_000_000)


@dataclass
class _Attempt:
    run_id: str
    span_id: str = field(default_factory=lambda: uuid.uuid4().hex[:16])
    spans: list[dict] = field(default_factory=list)
    calls: Counter = field(default_factory=Counter)

    @property
    def root_id(self) -> str:
        return _digest(f"coding.run:{self.run_id}")


_attempt: ContextVar[_Attempt | None] = ContextVar("coding_trace_attempt", default=None)
_parent: ContextVar[str | None] = ContextVar("coding_trace_parent", default=None)


@contextmanager
def record_attempt(settings: Settings, run: RunRecord, *, resumed: bool) -> Iterator[dict | None]:
    if not settings.review_agent_tracing_enabled:
        yield None
        return
    attempt = _Attempt(run.run_id)
    token = _attempt.set(attempt)
    try:
        with span("run.attempt", span_id=attempt.span_id, resumed=resumed) as attributes:
            yield attributes
    finally:
        _attempt.reset(token)
        payload = {
            "run_id": run.run_id,
            "session_id": run.session_id,
            "task_mode": run.task_mode,
            "user_id": settings.review_agent_trace_user_id,
            "price_currency": settings.review_agent_price_currency,
            "created_ns": _unix_ns(run.created_at),
            "spans": attempt.spans,
        }
        try:
            directory = _directory(Path(settings.review_agent_data_root), run.run_id)
            directory.mkdir(parents=True, exist_ok=True, mode=0o700)
            destination = directory / f"{attempt.span_id}.json"
            pending = destination.with_suffix(".tmp")
            with pending.open("x", encoding="utf-8") as handle:
                json.dump(payload, handle, separators=(",", ":"))
            os.replace(pending, destination)
        except (OSError, ValueError):
            logger.warning("Could not persist coding trace for run %s", run.run_id)


@contextmanager
def span(name: str, *, span_id: str | None = None, **metadata: Any) -> Iterator[dict | None]:
    attempt = _attempt.get()
    if attempt is None:
        yield None
        return
    identifier = span_id or uuid.uuid4().hex[:16]
    parent = _parent.get() or attempt.root_id
    token = _parent.set(identifier)
    started = time.time_ns()
    attributes = {"status": "ok", **metadata}
    try:
        yield attributes
    except BaseException as exc:
        if isinstance(exc, asyncio.CancelledError):
            attributes["status"] = "cancelled"
        elif type(exc).__name__ == "GraphInterrupt":
            attributes["status"] = "interrupted"
        else:
            attributes.update(status="error", error_code=type(exc).__name__)
        raise
    finally:
        attempt.spans.append({
            "id": identifier, "parent_id": parent, "name": name,
            "start_ns": started, "end_ns": max(started, time.time_ns()), "attributes": attributes,
        })
        _parent.reset(token)


@contextmanager
def tool_progress(attributes: dict | None, *, call_id: str, fingerprint: str, revision: str) -> Iterator[None]:
    attempt = _attempt.get()
    if attempt is None or attributes is None:
        yield
        return
    attributes.update(call_ref=_digest(call_id), workspace_revision=revision)
    yield
    if attributes["status"] in _TOOL_NON_EXECUTIONS:
        return
    key = (fingerprint, revision)
    attempt.calls[key] += 1
    attributes["same_call_same_revision"] = attempt.calls[key]


def record_approvals(approvals: list[ApprovalRecord]) -> None:
    attempt = _attempt.get()
    if attempt is None:
        return
    for item in approvals:
        if not item.decided_at:
            continue
        started = _unix_ns(item.created_at)
        attempt.spans.append({
            "id": _digest(f"approval:{item.approval_id}"), "parent_id": attempt.root_id,
            "name": "approval.wait", "start_ns": started,
            "end_ns": max(started, _unix_ns(item.decided_at)),
            "attributes": {"status": item.decision, "call_ref": _digest(item.call_id or "")},
        })


def _directory(data_root: Path, run_id: str) -> Path:
    if not _ID.fullmatch(run_id):
        raise ValueError("Invalid run ID")
    return data_root.expanduser() / "traces" / run_id


def load_trace(data_root: Path, run_id: str) -> dict:
    attempts = [
        json.loads(path.read_text(encoding="utf-8"))
        for path in sorted(_directory(data_root, run_id).glob("*.json"))
    ]
    if not attempts:
        raise FileNotFoundError(f"No recorded trace for {run_id}")
    head = attempts[0]
    spans = {span["id"]: span for attempt in attempts for span in attempt["spans"]}
    ordered = sorted(spans.values(), key=lambda span: (span["start_ns"], span["id"]))
    executions = [span for span in ordered if span["name"] == "run.attempt"]
    last = executions[-1]
    root = {
        "id": _digest(f"coding.run:{run_id}"), "parent_id": None, "name": "coding.run",
        "start_ns": min(head["created_ns"], ordered[0]["start_ns"]),
        "end_ns": max(item["end_ns"] for item in ordered),
        "attributes": {"status": last["attributes"]["status"]},
    }
    return {**head, "trace_id": _digest(f"coding.trace:{run_id}", 32), "spans": [root, *ordered]}


def summarize_trace(trace: dict) -> dict:
    root, *spans = trace["spans"]
    groups: dict[str, list[float]] = defaultdict(list)
    failures: Counter = Counter()
    usage: dict[str, list] = defaultdict(list)
    tool_calls = tool_failures = model_calls = 0
    currency = trace["price_currency"]
    for item in spans:
        name, attributes = item["name"], item["attributes"]
        groups[name].append((item["end_ns"] - item["start_ns"]) / 1e6)
        state = attributes["status"]
        if state in ERROR_STATES:
            failures[attributes.get("error_code") or name] += 1
        if name == "tool" and state not in _TOOL_NON_EXECUTIONS and state != "interrupted":
            tool_calls += 1
            tool_failures += state in ERROR_STATES
            if attributes.get("same_call_same_revision", 0) == 3:
                failures["repeated_tool_without_workspace_change"] += 1
        if name == "model":
            model_calls += 1
            for key in ("input_tokens", "output_tokens", "estimated_cost"):
                value = attributes.get(key)
                if value is not None:
                    usage[key].append(value)

    def percentile(values: list[float], fraction: float) -> float:
        return round(sorted(values)[math.ceil(len(values) * fraction) - 1], 3)

    return {
        "run_id": trace["run_id"],
        "trace_id": trace["trace_id"],
        "status": root["attributes"]["status"],
        "elapsed_ms": round((root["end_ns"] - root["start_ns"]) / 1e6, 3),
        "active_attempt_ms": round(sum(groups.get("run.attempt", [])), 3),
        "approval_wait_ms": round(sum(groups.get("approval.wait", [])), 3),
        "spans": {
            name: {"count": len(values), "p50_ms": percentile(values, 0.50),
                   "p95_ms": percentile(values, 0.95)}
            for name, values in sorted(groups.items())
        },
        "tool_calls": tool_calls,
        "tool_failures": tool_failures,
        "tool_failure_rate": tool_failures / tool_calls if tool_calls else None,
        "model_calls": model_calls,
        "usage": {
            key: {"known_total": sum(usage[key]) if usage[key] else None, "known_calls": len(usage[key])}
            for key in ("input_tokens", "output_tokens", "estimated_cost")
        },
        "estimated_cost_currency": currency,
        "failure_signals": dict(failures),
    }
