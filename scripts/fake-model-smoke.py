"""No-key smoke run: register a repo, submit a task over HTTP, get patch + acceptance result.

A scripted fake model replaces the LLM, so this checks the platform path only
(workspace copy, tools, acceptance, artifacts, API), not model coding ability.

    uv run python scripts/fake-model-smoke.py
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path

from fastapi.testclient import TestClient

from review_agent.api.app import create_app
from review_agent.config import Settings
from review_agent.harness.models import ModelTurnResult, ToolCall
from review_agent.harness.task_store import InMemoryTaskStore
from review_agent.run_trace import load_trace, summarize_trace
from review_agent.services.review_store import ReviewStore
from review_agent.services.task_service import TaskService
from review_agent.services.workspace_manager import WorkspaceManager

PATCH = """diff --git a/app.py b/app.py
--- a/app.py
+++ b/app.py
@@ -1,2 +1,2 @@
 def add(a, b):
-    return a - b
+    return a + b
"""


class ScriptedModel:
    def __init__(self, turns: list[ModelTurnResult]) -> None:
        self.turns = turns

    async def complete(self, messages, tools=None, **_: object) -> ModelTurnResult:
        return self.turns.pop(0) if self.turns else ModelTurnResult(content="done", finish_reason="stop")


def _call(name: str, arguments: dict, call_id: str) -> ModelTurnResult:
    return ModelTurnResult(
        tool_calls=[ToolCall(name=name, arguments=arguments, call_id=call_id, provider_call_id=call_id)],
        finish_reason="tool_calls",
    )


def _make_repo(root: Path) -> Path:
    repo = root / "sample-repo"
    repo.mkdir()
    (repo / "app.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
    (repo / "test_app.py").write_text(
        "from app import add\n\n\ndef test_add():\n    assert add(2, 3) == 5\n", encoding="utf-8"
    )
    git = ["git", "-c", "user.email=smoke@example.com", "-c", "user.name=smoke"]
    subprocess.run([*git, "init", "-q"], cwd=repo, check=True)
    subprocess.run([*git, "add", "."], cwd=repo, check=True)
    subprocess.run([*git, "commit", "-qm", "init"], cwd=repo, check=True)
    return repo


def _record_diagnostics(root: Path, report: Path, *, export: bool) -> None:
    settings = Settings(
        review_agent_data_root=str(root / "data"),
        review_agent_approval_mode="auto",
        review_agent_executor_backend="docker",
        review_agent_database_url="",
        review_agent_celery_broker="",
        review_agent_agent_max_steps=4,
        review_agent_tracing_enabled=True,
    )
    manager = WorkspaceManager(settings.review_agent_data_root)
    manager.register("sample", _make_repo(root), display_name="Trace diagnostics")
    finish = ModelTurnResult(content="Diagnostic complete.", finish_reason="stop")
    scenarios = [
        ("repeated_read", "failed", {"repeated_tool_without_workspace_change", "step_budget"}, [
            _call("read_file", {"path": "app.py"}, f"read-{index}")
            for index in range(settings.review_agent_agent_max_steps)
        ]),
        ("invalid_arguments", "succeeded", {"invalid_arguments"}, [
            _call("read_file", {}, "invalid"),
            finish,
        ]),
        ("command_timeout", "succeeded", {"timeout"}, [
            _call("run_command", {"argv": ["python", "-c", "import time; time.sleep(10)"], "timeout": 1}, "slow"),
            finish,
        ]),
    ]
    rows = []
    for scenario, expected_status, expected_signals, turns in scenarios:
        service = TaskService(InMemoryTaskStore(), manager, settings, model_client=ScriptedModel(turns))
        session = service.create_session("sample")
        run = service.create_run(session.session_id, f"Run {scenario} diagnostic.",
                                 idempotency_key=scenario, reviewer="off")
        result = service.run_once(run.run_id)
        trace = load_trace(Path(settings.review_agent_data_root), run.run_id)
        summary = summarize_trace(trace)
        if result.run_status != expected_status or not expected_signals <= summary["failure_signals"].keys():
            raise RuntimeError(f"{scenario}: observed {result.run_status} {summary['failure_signals']}")
        if export:
            from review_agent.langfuse_export import publish_trace

            publish_trace(trace, settings)
        rows.append({"scenario": scenario, **summary})
        print(f"{scenario}: {result.run_status} {', '.join(sorted(expected_signals))}")
    with report.open("x", encoding="utf-8") as handle:
        json.dump({"model": "scripted", "executor": "docker", "runs": rows}, handle, indent=2)
        handle.write("\n")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    output = parser.add_mutually_exclusive_group()
    output.add_argument("--trace-out", type=Path, help="record a test failure and repair as sanitized JSON")
    output.add_argument("--diagnostics-out", type=Path, help="run Docker-backed fault scenarios and save summaries")
    parser.add_argument("--langfuse", action="store_true", help="publish the smoke traces")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="coding-agent-smoke-") as tmp:
        root = Path(tmp)
        if args.diagnostics_out:
            _record_diagnostics(root, args.diagnostics_out, export=args.langfuse)
            return 0
        repo = _make_repo(root)
        settings = Settings(
            review_agent_data_root=str(root / "data"),
            review_agent_approval_mode="auto",
            review_agent_executor_backend="host",
            review_agent_agent_max_steps=8,
            review_agent_tracing_enabled=bool(args.trace_out or args.langfuse),
        )
        manager = WorkspaceManager(settings.review_agent_data_root)
        manager.register("sample", repo, display_name="Sample repo")
        model = ScriptedModel([
            _call("read_file", {"path": "app.py"}, "read"),
            *([ModelTurnResult(content="Check the initial version.")] if args.trace_out or args.langfuse else []),
            _call("apply_patch", {"patch": PATCH}, "patch"),
            ModelTurnResult(content="Fixed add().", finish_reason="stop"),
        ])
        service = TaskService(InMemoryTaskStore(), manager, settings, model_client=model)
        client = TestClient(create_app(store=ReviewStore(root / "reviews.sqlite3"), task_service=service))

        session_id = client.post("/api/sessions", json={"workspace_id": "sample"}).json()["session_id"]
        created = client.post(
            f"/api/sessions/{session_id}/runs",
            json={
                "requirement": "Fix add() so test_app.py passes",
                "reviewer": "off",
                "acceptance": {"mode": "commands", "checks": [[sys.executable, "-m", "pytest", "-q"]]},
            },
            headers={"Idempotency-Key": "smoke"},
        )
        created.raise_for_status()
        run_id = created.json()["run_id"]
        service.run_once(run_id)

        run = client.get(f"/api/runs/{run_id}").json()
        artifacts = client.get(f"/api/runs/{run_id}/artifacts").json()
        patch = next((a for a in artifacts if a["summary"] == "delivery.patch"), None)
        patch_text = client.get(f"/api/runs/{run_id}/artifacts/{patch['artifact_id']}").text if patch else ""
        origin_untouched = "a - b" in (repo / "app.py").read_text(encoding="utf-8")

        verification = run.get("verification") or {}
        print(f"run_status:   {run['status']}")
        print(f"verification: {verification.get('status')}")
        print(f"artifacts:    {sorted(a['summary'] for a in artifacts)}")
        print(f"origin repo untouched: {origin_untouched}")
        print("delivery.patch:")
        print(patch_text)
        if settings.review_agent_tracing_enabled:
            trace = load_trace(Path(settings.review_agent_data_root), run_id)
            if args.trace_out:
                args.trace_out.write_text(
                    json.dumps({"trace": trace, "summary": summarize_trace(trace)}, indent=2) + "\n",
                    encoding="utf-8",
                )
            if args.langfuse:
                from review_agent.langfuse_export import publish_trace

                publish_trace(trace, settings)
                print(f"Langfuse trace: {trace['trace_id']}")

        ok = (
            run["status"] == "succeeded"
            and verification.get("status") == "passed"
            and "+    return a + b" in patch_text
            and origin_untouched
        )
        print("SMOKE OK" if ok else "SMOKE FAILED")
        return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
