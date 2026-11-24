from __future__ import annotations

import json
from typing import Any

import httpx

from review_agent.config import Settings
from review_agent.run_trace import ERROR_STATES


def _value(value: Any) -> dict:
    if isinstance(value, bool):
        return {"boolValue": value}
    if isinstance(value, int):
        return {"intValue": str(value)}
    if isinstance(value, float):
        return {"doubleValue": value}
    if isinstance(value, list):
        return {"arrayValue": {"values": [_value(item) for item in value]}}
    return {"stringValue": str(value)}


def _attributes(values: dict) -> list[dict]:
    return [{"key": key, "value": _value(value)} for key, value in values.items() if value is not None]


_METADATA = {
    "status", "resumed", "error_code", "tool_name", "call_ref", "workspace_revision",
    "same_call_same_revision", "profile_id", "repair_round", "check_index", "exit_code",
    "reused", "reconciled", "model_latency_ms",
    "estimated_input_tokens", "input_budget", "omitted_messages",
    "step_count", "max_steps",
}


def otlp_payload(trace: dict) -> dict:
    spans = []
    for item in trace["spans"]:
        name = item["name"]
        details = item["attributes"]
        attrs = {
            "langfuse.trace.name": "coding.run",
            "langfuse.trace.metadata.run_id": trace["run_id"],
            "langfuse.session.id": trace["session_id"],
            "langfuse.user.id": trace["user_id"],
            "langfuse.trace.tags": [trace["task_mode"]],
            "langfuse.observation.type": {"model": "generation", "tool": "tool"}.get(name, "span"),
            **{f"langfuse.observation.metadata.{key}": value
               for key, value in details.items() if key in _METADATA},
        }
        if name == "model":
            attrs["langfuse.observation.model.name"] = details.get("model_name")
            usage = {direction: details[f"{direction}_tokens"] for direction in ("input", "output")
                     if details.get(f"{direction}_tokens") is not None}
            if usage:
                attrs["langfuse.observation.usage_details"] = json.dumps(usage)
            if details.get("estimated_cost") is not None:
                attrs["langfuse.observation.metadata.estimated_cost"] = details["estimated_cost"]
                if trace["price_currency"]:
                    attrs["langfuse.observation.metadata.price_currency"] = trace["price_currency"]
                if trace["price_currency"] == "USD":
                    attrs["langfuse.observation.cost_details"] = json.dumps({"total": details["estimated_cost"]})
        observation = {
            "traceId": trace["trace_id"], "spanId": item["id"], "name": name, "kind": 1,
            "startTimeUnixNano": str(item["start_ns"]), "endTimeUnixNano": str(item["end_ns"]),
            "attributes": _attributes(attrs),
            "status": {"code": 2 if details["status"] in ERROR_STATES else 1},
        }
        if item["parent_id"]:
            observation["parentSpanId"] = item["parent_id"]
        spans.append(observation)
    return {"resourceSpans": [{
        "resource": {"attributes": _attributes({"service.name": "coding-agent"})},
        "scopeSpans": [{"scope": {"name": "review_agent.run_trace"}, "spans": spans}],
    }]}


def publish_trace(trace: dict, settings: Settings) -> None:
    public_key = settings.langfuse_public_key
    secret_key = settings.langfuse_secret_key
    if not public_key or not secret_key:
        raise ValueError("Set LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY to export")
    endpoint = settings.langfuse_base_url.rstrip("/") + "/api/public/otel/v1/traces"
    response = httpx.post(
        endpoint, json=otlp_payload(trace), auth=(public_key, secret_key.get_secret_value()),
        headers={"x-langfuse-ingestion-version": "4"}, timeout=10.0, follow_redirects=False,
    )
    response.raise_for_status()
    partial = response.json().get("partialSuccess", {}) if response.content else {}
    if int(partial.get("rejectedSpans", 0)):
        raise ValueError("Langfuse rejected one or more observations")
