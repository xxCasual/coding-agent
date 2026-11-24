from __future__ import annotations

import json
import sys
from pathlib import Path

import httpx

from review_agent.config import Settings
from review_agent.harness.models import ModelTurnResult, ToolCall, Usage
from review_agent.harness.task_store import AcceptanceSpec, InMemoryTaskStore
from review_agent.langfuse_export import publish_trace
from review_agent.run_trace import load_trace, summarize_trace
from review_agent.services.task_service import TaskService
from review_agent.services.workspace_manager import WorkspaceManager
from tests.test_coding_runtime import FakeAsyncModelClient
from tests.test_eval_runner import GOOD_PATCH


def _tool(name: str, call_id: str, **arguments) -> ModelTurnResult:
    return ModelTurnResult(tool_calls=[ToolCall(name=name, call_id=call_id, arguments=arguments)])


def _run(tmp_path: Path, turns: list[ModelTurnResult], *, approval_mode: str):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    data = tmp_path / "data"
    settings = Settings(
        _env_file=None,
        review_agent_data_root=str(data),
        review_agent_approval_mode=approval_mode,
        review_agent_executor_backend="host",
        review_agent_tracing_enabled=True,
        review_agent_price_currency="CNY",
        langfuse_base_url="http://localhost:3000",
        langfuse_public_key="test-public",
        langfuse_secret_key="test-secret",
    )
    manager = WorkspaceManager(data)
    manager.register("demo", repo)
    service = TaskService(InMemoryTaskStore(), manager, settings, model_client=FakeAsyncModelClient(turns))
    session = service.create_session("demo")
    acceptance = AcceptanceSpec(mode="commands", checks=[
        [sys.executable, "-c", "from app import VALUE; assert VALUE == 2"],
    ])
    run = service.create_run(session.session_id, "private requirement",
                             idempotency_key="trace", acceptance=acceptance, reviewer="off")
    return service, run, data


def test_trace_records_repair_and_distinguishes_tool_failures(tmp_path: Path, monkeypatch) -> None:
    service, run, data = _run(tmp_path, [
        _tool("read_file", "invalid", path=[]),
        _tool("read_file", "read-1", path="app.py"),
        _tool("read_file", "read-2", path="app.py"),
        _tool("read_file", "read-3", path="app.py"),
        _tool("run_command", "slow", argv=[sys.executable, "-c", "import time; time.sleep(15)"], timeout=1),
        ModelTurnResult(content="private output"),
        _tool("apply_patch", "patch", patch=GOOD_PATCH),
        ModelTurnResult(content="private output", usage=Usage(
            profile_id="deepseek", input_tokens=30, output_tokens=5, estimated_cost=0.02,
        )),
    ], approval_mode="auto")
    assert service.run_once(run.run_id).run_status == "succeeded"

    trace = load_trace(data, run.run_id)
    summary = summarize_trace(trace)
    assert summary["failure_signals"]["invalid_arguments"] == 1
    assert summary["failure_signals"]["timeout"] == 1
    assert summary["failure_signals"]["repeated_tool_without_workspace_change"] == 1
    assert summary["tool_failures"] == 2
    assert summary["tool_calls"] == 6
    assert summary["spans"]["verification"]["count"] == 2
    assert summary["spans"]["verification.repair"]["count"] == 1
    assert summary["usage"]["input_tokens"] == {"known_total": 30, "known_calls": 1}
    assert summary["estimated_cost_currency"] == "CNY"
    assert all(text not in json.dumps(trace) for text in ("private requirement", "private output", "VALUE = 2"))

    sent = []
    def post(url, **kwargs):
        sent.append(kwargs)
        return httpx.Response(200, json={}, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx, "post", post)
    publish_trace(trace, service.settings)
    request, = sent
    assert request["auth"] == ("test-public", "test-secret")
    assert request["headers"]["x-langfuse-ingestion-version"] == "4"
    spans = request["json"]["resourceSpans"][0]["scopeSpans"][0]["spans"]
    assert all(item["traceId"] == trace["trace_id"] for item in spans)
    assert {item["spanId"] for item in spans} >= {item["parentSpanId"] for item in spans[1:]}
    payload = json.dumps(request["json"])
    assert "langfuse.observation.usage_details" in payload
    assert "langfuse.observation.cost_details" not in payload


def test_trace_joins_approval_resume_and_excludes_wait_from_attempts(tmp_path: Path) -> None:
    service, run, data = _run(tmp_path, [
        _tool("apply_patch", "patch", patch=GOOD_PATCH),
        ModelTurnResult(content="done"),
    ], approval_mode="confirm")
    assert service.run_once(run.run_id).run_status == "waiting_approval"
    paused = load_trace(data, run.run_id)
    assert summarize_trace(paused)["approval_wait_ms"] == 0
    waiting, = [item["attributes"] for item in paused["spans"] if item["name"] == "tool"]
    assert waiting["status"] == "interrupted"
    assert "same_call_same_revision" not in waiting

    pending = service.store.list_approvals(run.run_id)[0]
    service.decide_approval(pending.approval_id, "allow")
    assert service.run_once(run.run_id).run_status == "succeeded"
    trace = load_trace(data, run.run_id)
    summary = summarize_trace(trace)
    assert trace["trace_id"] == paused["trace_id"]
    assert summary["spans"]["run.attempt"]["count"] == 2
    assert summary["approval_wait_ms"] > 0
    assert summary["tool_calls"] == 1
    executed, = [item["attributes"] for item in trace["spans"]
                 if item["name"] == "tool" and item["attributes"]["status"] == "ok"]
    assert executed["call_ref"] == waiting["call_ref"]
    assert executed["same_call_same_revision"] == 1
    assert [item["attributes"]["resumed"] for item in trace["spans"]
            if item["name"] == "run.attempt"] == [False, True]
