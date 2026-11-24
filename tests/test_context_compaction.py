from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

from review_agent.harness.context import ContextAssembler, ContextBudgetExceeded
from review_agent.harness.memory.models import LoadedMemories
from review_agent.harness.models import Message, ModelTurnResult, ToolCall, ToolRisk, ToolSpec
from tests.test_eval_runner import BAD_PATCH, GOOD_PATCH, _hidden_ok, _patch_turn, _settings, _task, _tiny_sample
from tests.test_coding_runtime import FakeAsyncModelClient
from review_agent.eval.runner import run_eval_task


def test_whole_request_budgets_mode_and_tools_but_keeps_latest_user(tmp_path: Path) -> None:
    tool = ToolSpec(name="probe", description="probe", risk=ToolRisk.READ_ONLY,
                    input_schema={"type": "object", "description": "large schema " * 50})
    builder = ContextAssembler(tmp_path, default_window_tokens=1100, reserve_output_tokens=100)
    result = builder.assemble(
        history=[Message(role="user", content="最新约束，保留此请求。", message_id="latest")],
        requirement="fix it", loaded_memory=LoadedMemories("optional index " * 2000, []),
        tool_specs=[tool], mode_instruction="verified current revision",
    )
    assert result.estimated_tokens <= result.input_budget
    assert result.source_message_ids == ["latest"]
    assert result.messages[-1].content == "verified current revision"
    assert "optional index" not in result.system_prompt

    with pytest.raises(ContextBudgetExceeded):
        builder.assemble(
            history=[], requirement="fix it", loaded_memory=LoadedMemories("", []),
            tool_specs=[tool], mode_instruction="large required mode " * 800,
        )


@pytest.mark.parametrize("optimize", [True, False])
def test_large_run_output_keeps_middle_error_and_can_read_by_line(tmp_path: Path, optimize: bool) -> None:
    sample = _tiny_sample(tmp_path)
    hidden = _hidden_ok(tmp_path)
    script = (
        "print('START'); "
        "[print('line ' + str(i) + ' ' + 'x'*90) for i in range(400)]; "
        "print('AssertionError: middle diagnostic'); "
        "[print('after ' + 'y'*90) for _ in range(400)]; "
        "print('FINISH')"
    )
    model = FakeAsyncModelClient([
        ModelTurnResult(tool_calls=[ToolCall(name="run_command", call_id="verbose", arguments={
            "argv": [sys.executable, "-c", script],
        })]),
        ModelTurnResult(tool_calls=[ToolCall(name="read_run_log", call_id="middle", arguments={
            "reference": "commands/verbose/stdout.log", "start_line": 201, "end_line": 202,
        })]),
        ModelTurnResult(tool_calls=[ToolCall(name="read_run_log", call_id="invalid", arguments={
            "reference": "../outside.log",
        })]),
        _patch_turn(GOOD_PATCH),
        ModelTurnResult(content="Done"),
    ])
    settings = _settings(tmp_path).model_copy(update={"review_agent_context_optimization": optimize})
    outcome = run_eval_task(_task(tmp_path, hidden), variant="baseline", repo_root=tmp_path,
                            sample_root=sample, settings=settings, model_client=model)
    assert outcome.delivery_passed
    preview = next(message.content for message in model.seen_messages[1] if message.role == "tool")
    assert (len(preview) <= 4000) is optimize
    assert "START" in preview and "FINISH" in preview
    assert "AssertionError: middle diagnostic" in preview
    assert "Log references: commands/verbose/stdout.log" in preview
    middle = next(message.content for message in model.seen_messages[2]
                  if message.provider_call_id == "middle")
    assert "201: line 199" in middle and "202: line 200" in middle
    rejected = next(message.content for message in model.seen_messages[3]
                    if message.provider_call_id == "invalid")
    assert "Log reference unavailable" in rejected


def test_multiple_failed_rounds_keep_old_evidence_without_replaying_prompt(tmp_path: Path) -> None:
    sample = _tiny_sample(tmp_path)
    task = _task(tmp_path, _hidden_ok(tmp_path))
    model = FakeAsyncModelClient([
        _patch_turn(BAD_PATCH),
        ModelTurnResult(content="First repair"),
        _patch_turn(GOOD_PATCH.replace("-VALUE = 1", "-VALUE = 9").replace("+VALUE = 2", "+VALUE = 7")),
        ModelTurnResult(content="Second repair"),
        _patch_turn(GOOD_PATCH.replace("-VALUE = 1", "-VALUE = 7")),
        ModelTurnResult(content="Done"),
    ])
    outcome = run_eval_task(task, variant="test-loop", repo_root=tmp_path, sample_root=sample,
                            settings=_settings(tmp_path), model_client=model)
    assert outcome.delivery_passed and outcome.budget["repair_rounds"] == 2
    messages = model.seen_messages[4]
    system = messages[0].content
    assert re.search(r"Prior repair attempt:\nRound 1 at [0-9a-f]{24}", system)
    assert "Files edited: app.py" in system
    assert "commands/accept-" in system and "Avoid repeating the same edits" in system
    repairs = [message.content for message in messages if "Acceptance checks failed" in message.content]
    assert len(repairs) == 1 and "Round 2 at" in repairs[0]
    assert list(tmp_path.glob("data/**/commands/accept-*/stdout.log"))
