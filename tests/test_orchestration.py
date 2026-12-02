from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from review_agent.api.app import create_app
from review_agent.config import Settings
from review_agent.errors import IdempotencyConflictError
from review_agent.harness.memory.engineering import import_legacy, make_record, memory_view
from review_agent.harness.memory.models import MemoryEntry, MemoryType
from review_agent.harness.memory.reflection import reflect_run
from review_agent.harness.memory.store import MemoryStore
from review_agent.harness.models import ModelTurnResult, RunStatus, ToolCall, Usage
from review_agent.harness.orchestration import accounted_turn, journal_write, options
from review_agent.harness.specialists import public_subtasks
from review_agent.harness.task_store import InMemoryTaskStore
from review_agent.services.task_service import TaskService
from review_agent.services.workspace_manager import WorkspaceManager


def setup_service(tmp_path: Path, **settings):
    root = tmp_path / "source"
    root.mkdir()
    (root / "app.py").write_text("one\ntwo\nthree\n")
    configuration = Settings(
        review_agent_data_root=str(tmp_path / "data"),
        review_agent_executor_backend="host",
        review_agent_memory_enabled=False,
        **settings,
    )
    manager = WorkspaceManager(tmp_path / "data")
    manager.register("project", root)
    return root, TaskService(InMemoryTaskStore(), manager, configuration)


def tool(name, arguments):
    return ToolCall(name=name, arguments=arguments, call_id=f"provider-{name}")


def response(content="", calls=()):
    return ModelTurnResult(content=content, tool_calls=list(calls),
                           usage=Usage(profile_id="deepseek", input_tokens=10, output_tokens=3))


def answer(path="app.py"):
    return response(json.dumps({
        "answer": "The definition is on the second line.",
        "evidence": [
            {"path": path, "start_line": 2, "end_line": 2, "summary": "Definition"},
            {"path": path, "start_line": 3, "end_line": 4, "summary": "Unsupported range"},
        ],
    }))


class Model:
    def __init__(self):
        self.calls = []

    async def complete(self, messages, *, tools, profile_id):
        names = {item.name for item in tools}
        self.calls.append((messages, names))
        if any(message.role == "system" and message.content.startswith("Locate source") for message in messages):
            assert not names & {"apply_patch", "run_command", "delegate_explore", "delegate_plan"}
            observations = [message for message in messages if message.role == "tool"]
            if not observations:
                return response(calls=[
                    tool("apply_patch", {"patch": "bad"}),
                    tool("read_file", {"path": "app.py", "start_line": 2, "end_line": 2}),
                ])
            assert "Unknown tool" in observations[0].content
            return answer()
        if any(message.role == "system" and message.content.startswith("Produce an implementation plan") for message in messages):
            return response(json.dumps({"files": ["app.py"], "steps": ["Read the definition"],
                                        "validation": ["pytest -q"], "uncertainties": []}))
        if not any(message.role == "tool" for message in messages):
            return response(calls=[tool("delegate_explore", {"question": "Where is the definition?"})])
        return response("Completed.")


def test_explorer_through_task_service_persists_verified_read(tmp_path):
    root, service = setup_service(tmp_path)
    service.model_client = Model()
    session = service.create_session("project")
    run = service.create_run(session.session_id, "Locate a definition.", idempotency_key="one",
                             reviewer="off", explorer=True)
    final = service.run_once(run.run_id)
    assert final.run_status == "succeeded"
    stored = service.store.get_run(run.run_id)
    assert stored.budget["total_model_calls"] == 4
    assert stored.budget["explorer_step_count"] == 2
    assert stored.usage["input_tokens"] == 40
    task, = public_subtasks(stored)
    assert task["report"]["based_on_revision"] == task["based_on_revision"]
    evidence, = task["report"]["evidence"]
    assert evidence["start_line"] == evidence["end_line"] == 2
    assert task["report"]["unchecked"]
    assert (root / "app.py").read_text() == "one\ntwo\nthree\n"
    with TestClient(create_app(task_service=service)) as client:
        assert client.get(f"/api/runs/{run.run_id}/subtasks").json()[0]["report"] == task["report"]
        assert client.get("/api/runs/missing/subtasks").status_code == 404


def test_options_frozen_and_explicit_changes_conflict(tmp_path):
    _, service = setup_service(tmp_path, review_agent_explorer_enabled=True)
    session = service.create_session("project")
    run = service.create_run(session.session_id, "Find a definition.", idempotency_key="one")
    service.settings = service.settings.model_copy(update={"review_agent_explorer_enabled": False})
    same = service.create_run(session.session_id, "Find a definition.", idempotency_key="one")
    assert same.run_id == run.run_id and options(same)["explorer"]
    with pytest.raises(IdempotencyConflictError):
        service.create_run(session.session_id, "Find a definition.", idempotency_key="one", explorer=False)


def test_model_slot_reserved_atomically_and_cached(tmp_path):
    _, service = setup_service(tmp_path, review_agent_total_model_calls=1)
    run = service.create_run(service.create_session("project").session_id, "Task", idempotency_key="key")
    calls = []

    async def complete():
        calls.append(1)
        await asyncio.sleep(0.01)
        return response("ok")

    async def simulate():
        async def invoke(index):
            return await accounted_turn(service.store, run.run_id, str(index), "explorer", "deepseek", complete)
        results = await asyncio.gather(*(invoke(index) for index in range(3)))
        assert [item.content for item in results] == ["ok", "", ""]
        assert [result.error_code for result in results] == [None, "step_budget", "step_budget"]
        assert (await invoke(0)).content == "ok"

    asyncio.run(simulate())
    assert len(calls) == 1
    assert service.store.get_run(run.run_id).usage["input_tokens"] == 10


def test_unknown_model_call_not_resent(tmp_path):
    _, service = setup_service(tmp_path, review_agent_total_model_calls=1)
    run = service.create_run(service.create_session("project").session_id, "Task", idempotency_key="key")

    def already_sending(_, journal):
        journal["model_turns"] = {"call": {"role": "explorer", "status": "sending"}}

    journal_write(service.store, run.run_id, already_sending)

    async def unexpected():
        pytest.fail("Unknown request was automatically repeated")

    turn = asyncio.run(accounted_turn(service.store, run.run_id, "call", "explorer", "deepseek", unexpected))
    assert turn.error_code == "model_request_unknown"


def test_result_recovery_fills_missing_parent_message(tmp_path, monkeypatch):
    _, service = setup_service(tmp_path)
    session = service.create_session("project")
    service.model_client = Model()
    run = service.create_run(session.session_id, "Locate definition.", idempotency_key="one",
                             explorer=True, reviewer="off")
    original = service.store.append_message
    injected = False

    def fail_once(message):
        nonlocal injected
        if message.role == "tool" and not injected:
            injected = True
            raise RuntimeError("fault between tool ledger and message insert")
        return original(message)

    monkeypatch.setattr(service.store, "append_message", fail_once)
    with pytest.raises(RuntimeError, match="fault between"):
        service.run_once(run.run_id)
    assert service.store.get_run(run.run_id).status == RunStatus.INTERRUPTED
    assert not any(item.role == "tool" for item in service.store.list_messages(session.session_id))
    assert service.run_once(run.run_id).run_status == "succeeded"
    messages = service.store.list_messages(session.session_id)
    assert sum(item.role == "tool" for item in messages) == 1
    assert len(service.model_client.calls) == 4


def test_planner_uses_read_only_mode_and_finishes_without_coder(tmp_path):
    _, service = setup_service(tmp_path)
    service.model_client = Model()
    run = service.create_run(service.create_session("project").session_id, "Plan a change.",
                             idempotency_key="plan", task_mode="plan", planner="always")
    final = service.run_once(run.run_id)
    assert final.run_status == "succeeded"
    assert "Read the definition" in final.message
    assert len(service.model_client.calls) == 1


def test_memory_import_is_repeatable_and_hash_drift_is_visible(tmp_path):
    root, service = setup_service(tmp_path)
    legacy_root = service.workspace_manager.memory_root_for("project")
    legacy = MemoryStore(root, memory_root=legacy_root)
    entry = MemoryEntry("约定", "验收流程", MemoryType.PROJECT, "保留验收失败证据", user_confirmed=True)
    legacy.write_entry(entry)
    preview = import_legacy(service.store, "project", root, legacy_root, preview=True)
    assert not service.store.list_memories("project")
    assert import_legacy(service.store, "project", root, legacy_root, preview=False)["entries"] == preview["entries"]
    assert import_legacy(service.store, "project", root, legacy_root, preview=False)["entries"] == preview["entries"]
    original, = service.store.list_memories("project")
    assert original["trust"] == "user_confirmed"
    assert not service.store.list_memories("another")
    legacy.delete_entry(legacy.get_entry(entry.id))
    assert not legacy.entry_files()

    from review_agent.harness.memory.engineering import related_hashes
    record = make_record("project", {"name": "rule"}, source="test", source_id="rule",
                         file_hashes=related_hashes(root, ["app.py"]))
    (root / "app.py").write_text("new")
    assert memory_view(root, record)["trust"] == "stale_hint"


def test_reflection_uses_terminal_evidence_and_is_idempotent(tmp_path):
    _, service = setup_service(tmp_path)
    run = service.create_run(service.create_session("project").session_id, "Task", idempotency_key="key")
    service.store.update_run(run.run_id, status=RunStatus.SUCCEEDED, reflection_intent={
        "status": "pending", "version": 1, "revision": "old",
        "verified": True, "verification": {"status": "passed"},
        "failures": ["prior failure"], "file_hashes": {"app.py": "old hash"}, "evidence_refs": ["patch"],
    })

    class Reflector:
        calls = 0

        async def complete(self, *_args, **_kwargs):
            self.calls += 1
            return response(json.dumps({"memories": [{
                "memory_type": "episodic_fix", "name": "Repair", "content": "Preserve the API",
                "related_paths": ["app.py", "invented.py"],
            }]}))

    reflector = Reflector()
    assert service.store.pending_reflections() == [run.run_id]
    assert asyncio.run(reflect_run(service.store, run.run_id, reflector)) == "completed"
    assert asyncio.run(reflect_run(service.store, run.run_id, reflector)) == "completed"
    assert reflector.calls == 1
    memory, = service.store.list_memories("project")
    assert memory["file_hashes"] == {"app.py": "old hash"}
    assert memory["trust"] == "verified_by_acceptance"
    assert not service.store.pending_reflections()


def test_memory_api_checks_workspace_and_supports_actions(tmp_path):
    _, service = setup_service(tmp_path)
    with TestClient(create_app(task_service=service)) as client:
        base = "/api/workspaces/project/memories"
        response_ = client.post(base, json={"memory_type": "repo_fact", "name": "验收", "content": "运行 pytest"})
        assert response_.status_code == 200, response_.text
        memory_id = response_.json()["memory_id"]
        assert len(client.get(base, params={"q": "验收"}).json()) == 1
        assert client.get(f"/api/workspaces/other/memories/{memory_id}").status_code == 404
        assert client.patch(f"{base}/{memory_id}", params={"action": "archive"}).json()["status"] == "archived"


def test_parallel_explorers_finish_out_of_order_publish_in_call_order(tmp_path):
    _, service = setup_service(tmp_path, review_agent_parallel_explorers=2)
    specialist_completion = []

    class ParallelModel:
        async def complete(self, messages, *, tools, profile_id):
            if messages[0].content.startswith("Locate source"):
                brief = json.loads(messages[1].content)
                if brief["question"] == "first":
                    await asyncio.sleep(0.06)
                specialist_completion.append(brief["question"])
                return answer()
            if not any(message.role == "tool" for message in messages):
                return response(calls=[
                    ToolCall(name="delegate_explore", arguments={"question": "first"}, call_id="first"),
                    ToolCall(name="delegate_explore", arguments={"question": "second"}, call_id="second"),
                ])
            return response("done")

    service.model_client = ParallelModel()
    session = service.create_session("project")
    run = service.create_run(session.session_id, "Two independent analyses.", idempotency_key="p",
                             reviewer="off", explorer=True)
    assert service.run_once(run.run_id).run_status == "succeeded"
    assert specialist_completion == ["second", "first"]
    results = [message.provider_call_id for message in service.store.list_messages(session.session_id)
               if message.role == "tool"]
    assert results == ["first", "second"]


def test_only_planner_can_lookup_approved_public_docs(tmp_path, monkeypatch):
    import httpx

    from review_agent.harness import specialists

    _, service = setup_service(tmp_path, review_agent_web_search_enabled=True,
                               review_agent_web_search_key="fake",
                               review_agent_web_search_packages="pytest")
    provider_calls = []

    def provider(request):
        provider_calls.append(json.loads(request.content))
        return httpx.Response(200, json={"results": [
            {"url": "https://docs.pytest.org/", "content": "Fixture documentation"},
        ]})

    async_client = httpx.AsyncClient
    monkeypatch.setattr(specialists.httpx, "AsyncClient",
                        lambda **kwargs: async_client(transport=httpx.MockTransport(provider), **kwargs))

    class PlannerModel:
        async def complete(self, messages, *, tools, profile_id):
            if not any(message.role == "tool" for message in messages):
                assert "web_search" in {tool.name for tool in tools}
                return response(calls=[
                    ToolCall(name="web_search", arguments={"package": "internal", "symbol": "Private"}, call_id="reject"),
                    ToolCall(name="web_search", arguments={"package": "pytest", "symbol": "fixture"}, call_id="allowed"),
                ])
            return response(json.dumps({
                "files": [], "steps": ["Check fixture compatibility"], "validation": ["pytest"],
                "external_refs": ["https://docs.pytest.org/", "https://unseen.invalid/"],
            }))

    service.model_client = PlannerModel()
    run = service.create_run(service.create_session("project").session_id, "Check fixtures.",
                             idempotency_key="plan", task_mode="plan", planner="always")
    assert service.run_once(run.run_id).run_status == "succeeded"
    plan, = public_subtasks(service.store.get_run(run.run_id))
    assert plan["report"]["external_refs"] == ["https://docs.pytest.org/"]
    assert [call["query"] for call in provider_calls] == ["pytest fixture documentation"]
