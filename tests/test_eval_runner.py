from __future__ import annotations

import json
import sys
import uuid
from dataclasses import replace
from pathlib import Path

from review_agent.config import Settings
from review_agent.eval.acceptance import run_hidden_acceptance
from review_agent.eval.classify import classify_outcome
from review_agent.eval.models import EvalTask, HiddenOutcome
from review_agent.eval.runner import apply_variant, run_eval_task
from review_agent.eval.snapshot import materialize_sample
from review_agent.eval.summarize import summarize_jsonl
from review_agent.harness.models import ModelTurnResult, ToolCall
from review_agent.harness.runtime import AgentRuntime
from review_agent.harness.tools import build_default_tool_registry
from tests.test_coding_runtime import FakeAsyncModelClient


def _settings(tmp_path: Path, **kwargs) -> Settings:
    data = {
        "review_agent_data_root": str(tmp_path / "data"),
        "review_agent_approval_mode": "auto",
        "review_agent_executor_backend": "host",
        "review_agent_agent_max_steps": 8,
        "review_agent_skills_enabled": True,
        "review_agent_context_optimization": True,
    }
    data.update(kwargs)
    return Settings(**data)


def _tiny_sample(tmp_path: Path) -> Path:
    sample = tmp_path / "sample"
    sample.mkdir()
    (sample / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    return sample


def _hidden_ok(tmp_path: Path) -> Path:
    hidden = tmp_path / "hidden" / "ok"
    hidden.mkdir(parents=True)
    (hidden / "check.py").write_text(
        "import os\nfrom pathlib import Path\n"
        "text = Path(os.environ['EVAL_WORKSPACE']).joinpath('app.py').read_text(encoding='utf-8')\n"
        "assert 'VALUE = 2' in text, text\n",
        encoding="utf-8",
    )
    return hidden / "check.py"


def _task(tmp_path: Path, script: Path, task_id: str = "demo-fix") -> EvalTask:
    return EvalTask(
        task_id=task_id,
        set="dev",
        category="fix",
        sample="tiny",
        tree_hash="",
        requirement="Set VALUE to 2.",
        allowed_paths=["app.py"],
        budget={"max_steps": 8, "max_verification_repairs": 2},
        hidden_script=script,
        visible_checks=((sys.executable, "-c", "from app import VALUE; assert VALUE == 2"),),
    )


def _patch_turn(patch: str) -> ModelTurnResult:
    call_id = str(uuid.uuid4())
    return ModelTurnResult(
        tool_calls=[
            ToolCall(name="apply_patch", arguments={"patch": patch}, call_id=call_id, provider_call_id=call_id)
        ],
        finish_reason="tool_calls",
    )


GOOD_PATCH = """diff --git a/app.py b/app.py
--- a/app.py
+++ b/app.py
@@ -1 +1 @@
-VALUE = 1
+VALUE = 2
"""

BAD_PATCH = """diff --git a/app.py b/app.py
--- a/app.py
+++ b/app.py
@@ -1 +1 @@
-VALUE = 1
+VALUE = 9
"""


def test_eval_success_uses_hidden_acceptance(tmp_path: Path) -> None:
    sample = _tiny_sample(tmp_path)
    script = _hidden_ok(tmp_path)
    model = FakeAsyncModelClient(
        [
            _patch_turn(GOOD_PATCH),
            ModelTurnResult(content="done", finish_reason="stop"),
        ]
    )
    result = run_eval_task(
        _task(tmp_path, script),
        variant="baseline",
        repo_root=tmp_path,
        model_client=model,
        settings=_settings(tmp_path),
        sample_root=sample,
        code_commit="deadbeef",
    )
    assert result.outcome == "success"
    assert result.hidden_passed is True
    assert result.hidden_exit_code == 0
    assert result.variant == "baseline"
    assert result.reviewer == "off"
    assert result.skills_enabled is False
    assert result.context_optimization is True
    assert result.delivery_passed is True
    assert result.patch_applied is True
    assert result.hidden_target == "patch"
    assert result.patch_sha256
    assert result.verification_status == "unverified"
    assert result.code_commit == "deadbeef"
    assert result.tree_hash
    assert result.profile_id == "deepseek"
    assert result.budget is not None
    assert result.budget.get("max_steps") == 8


def test_eval_implementation_failure(tmp_path: Path) -> None:
    sample = _tiny_sample(tmp_path)
    script = _hidden_ok(tmp_path)
    model = FakeAsyncModelClient(
        [
            _patch_turn(BAD_PATCH),
            ModelTurnResult(content="done", finish_reason="stop"),
        ]
    )
    result = run_eval_task(
        _task(tmp_path, script, task_id="demo-impl"),
        variant="full",
        repo_root=tmp_path,
        model_client=model,
        settings=_settings(tmp_path),
        sample_root=sample,
    )
    assert result.hidden_passed is False
    assert result.outcome == "budget"
    assert result.reviewer == "default"
    assert result.skills_enabled is True


def test_eval_environment_failure(tmp_path: Path) -> None:
    sample = _tiny_sample(tmp_path)
    script = _hidden_ok(tmp_path)
    model = FakeAsyncModelClient([ModelTurnResult(content="done", finish_reason="stop")])
    result = run_eval_task(
        _task(tmp_path, script, task_id="demo-env"),
        variant="baseline",
        repo_root=tmp_path,
        model_client=model,
        settings=_settings(tmp_path),
        sample_root=sample,
        python_executable="/no/such/eval-python",
    )
    assert result.outcome == "environment"
    assert result.hidden_passed is False


def test_hidden_script_rejected_inside_workspace(tmp_path: Path) -> None:
    sample = _tiny_sample(tmp_path)
    dest = tmp_path / "ws"
    materialize_sample(sample, dest)
    inside = dest / "check.py"
    inside.write_text("assert False\n", encoding="utf-8")
    outcome = run_hidden_acceptance(inside, dest)
    assert outcome.could_not_run is True
    assert "must not live inside" in outcome.stderr


def test_baseline_and_full_share_snapshot_and_budget(tmp_path: Path) -> None:
    sample = _tiny_sample(tmp_path)
    script = _hidden_ok(tmp_path)
    settings = _settings(tmp_path)
    rows = []
    for variant in ("baseline", "test-loop", "full"):
        model = FakeAsyncModelClient([ModelTurnResult(content="done", finish_reason="stop")])
        rows.append(
            run_eval_task(
                _task(tmp_path, script, task_id=f"demo-{variant}"),
                variant=variant,
                repo_root=tmp_path,
                model_client=model,
                settings=settings,
                sample_root=sample,
                code_commit="abc123",
            )
        )
    assert rows[0].tree_hash == rows[1].tree_hash
    assert rows[0].budget["max_steps"] == rows[1].budget["max_steps"]
    assert rows[0].profile_id == rows[1].profile_id
    assert rows[0].code_commit == rows[1].code_commit == "abc123"
    assert rows[0].skills_enabled is False
    assert rows[1].skills_enabled is False
    assert rows[2].skills_enabled is True
    assert {row.context_optimization for row in rows} == {True}
    assert [row.reviewer for row in rows] == ["off", "off", "default"]


def test_eval_test_loop_repairs_before_publishing_patch(tmp_path: Path) -> None:
    sample = _tiny_sample(tmp_path)
    model = FakeAsyncModelClient([
        _patch_turn(BAD_PATCH),
        ModelTurnResult(content="first attempt", finish_reason="stop"),
        _patch_turn(GOOD_PATCH.replace("-VALUE = 1", "-VALUE = 9")),
        ModelTurnResult(content="done", finish_reason="stop"),
    ])
    task = replace(_task(tmp_path, _hidden_ok(tmp_path)),
                   budget={"max_steps": 8, "max_verification_repairs": 1})
    result = run_eval_task(task, variant="test-loop", repo_root=tmp_path, sample_root=sample,
                           settings=_settings(tmp_path), model_client=model)

    assert result.delivery_passed is True
    assert result.verification_status == "passed"
    assert result.budget["max_verification_repairs"] == 1
    assert result.budget["repair_rounds"] == 1
    assert result.tool_calls == 2
    assert any("Acceptance checks failed" in message.content for message in model.seen_messages[2])
    assert (sample / "app.py").read_text() == "VALUE = 1\n"


def test_eval_records_passing_workspace_when_run_is_interrupted(tmp_path: Path) -> None:
    sample = _tiny_sample(tmp_path)
    model = FakeAsyncModelClient([
        _patch_turn(GOOD_PATCH),
        ModelTurnResult(finish_reason="error", raw_error="timeout"),
    ])
    result = run_eval_task(_task(tmp_path, _hidden_ok(tmp_path)), variant="baseline",
                           repo_root=tmp_path, sample_root=sample, settings=_settings(tmp_path),
                           model_client=model)

    assert result.hidden_passed is True
    assert result.hidden_target == "workspace"
    assert result.run_status == "interrupted"
    assert result.delivery_passed is False
    assert "timed out" in result.failure_reason


def test_eval_rejects_corrupt_delivery_even_when_workspace_passes(tmp_path: Path, monkeypatch) -> None:
    from review_agent.services.task_service import TaskService

    sample = _tiny_sample(tmp_path)
    model = FakeAsyncModelClient([
        _patch_turn(GOOD_PATCH),
        ModelTurnResult(content="done", finish_reason="stop"),
    ])
    get_artifact_file = TaskService.get_artifact_file

    def corrupt_delivery(self, run_id, artifact_id):
        record, path = get_artifact_file(self, run_id, artifact_id)
        path.write_text("not a patch", encoding="utf-8")
        return record, path

    monkeypatch.setattr(TaskService, "get_artifact_file", corrupt_delivery)
    result = run_eval_task(_task(tmp_path, _hidden_ok(tmp_path)), variant="baseline",
                           repo_root=tmp_path, sample_root=sample, settings=_settings(tmp_path),
                           model_client=model)

    assert result.run_status == "succeeded"
    assert result.hidden_passed is True
    assert result.hidden_target == "workspace"
    assert result.delivery_passed is False
    assert result.outcome == "delivery"
    assert "registered digest" in result.failure_reason


def test_skills_flag_drops_skill_tools(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "readme.txt").write_text("ok\n", encoding="utf-8")
    off = _settings(tmp_path, review_agent_skills_enabled=False)
    runtime = AgentRuntime(
        workspace,
        model_client=FakeAsyncModelClient([]),
        settings=off,
        isolate_workspace=False,
    )
    names = {spec.name for spec in runtime.tool_registry.specs()}
    assert "load_skill" not in names
    from review_agent.harness.skills import SkillLoader

    on = build_default_tool_registry(
        workspace,
        settings=_settings(tmp_path, review_agent_skills_enabled=True),
        skill_loader=SkillLoader(workspace),
    )
    assert "load_skill" in {spec.name for spec in on.specs()}


def test_summarize_jsonl_known_rows(tmp_path: Path) -> None:
    path = tmp_path / "rows.jsonl"
    path.write_text(
        json.dumps({"outcome": "success", "variant": "baseline"})
        + "\n"
        + json.dumps({"outcome": "environment", "variant": "baseline"})
        + "\n"
        + json.dumps({"outcome": "implementation", "variant": "full"})
        + "\n",
        encoding="utf-8",
    )
    summary = summarize_jsonl(path)
    assert summary["attempts"] == 3
    assert summary["successes"] == 1
    assert summary["completion_rate"] == 1 / 3
    assert summary["outcomes"]["environment"] == 1
    assert summary["by_variant"]["baseline"]["success"] == 1
    assert summary["first_attempt_delivery_rate"] is None


def test_apply_variant_and_classify_environment() -> None:
    settings = Settings(review_agent_skills_enabled=True, review_agent_context_optimization=True)
    baseline = apply_variant(settings, "baseline")
    assert baseline.review_agent_skills_enabled is False
    assert baseline.review_agent_context_optimization is True
    hidden = HiddenOutcome(passed=False, exit_code=None, could_not_run=True)
    assert classify_outcome(hidden=hidden, run_status="succeeded", budget=None) == "environment"
    stream_failed = HiddenOutcome(passed=False, exit_code=1, could_not_run=False)
    events = [
        type(
            "E",
            (),
            {
                "type": "model.error",
                "message": "Model error: Model stream failed: Connection error.",
                "payload": {"error_code": "stream_failed"},
            },
        )()
    ]
    assert (
        classify_outcome(
            hidden=stream_failed,
            run_status="failed",
            budget={"step_count": 1, "max_steps": 24},
            events=events,
        )
        == "environment"
    )


def test_eval_model_connection_failure_is_environment_not_implementation(tmp_path: Path) -> None:
    sample = _tiny_sample(tmp_path)
    script = _hidden_ok(tmp_path)
    model = FakeAsyncModelClient(
        [
            ModelTurnResult(
                finish_reason="error",
                raw_error="Model stream failed: Connection error. | All connection attempts failed",
                error_code="stream_failed",
            )
        ]
    )
    result = run_eval_task(
        _task(tmp_path, script, task_id="demo-conn"),
        variant="baseline",
        repo_root=tmp_path,
        model_client=model,
        settings=_settings(tmp_path),
        sample_root=sample,
    )
    assert result.outcome == "environment"
    assert result.hidden_passed is False
    assert result.run_status == "failed"
    assert result.failure_reason is not None
    assert "Connection error" in result.failure_reason
    assert result.failure_reason != "implementation"


def test_eval_proxy_warning_when_local_proxy_down(monkeypatch) -> None:
    from review_agent.cli import _unreachable_local_proxy_warning

    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9")
    monkeypatch.delenv("HTTP_PROXY", raising=False)
    monkeypatch.delenv("ALL_PROXY", raising=False)
    warning = _unreachable_local_proxy_warning()
    assert warning is not None
    assert "not reachable" in warning


def test_eval_failure_reason_uses_model_error_event() -> None:
    from types import SimpleNamespace

    from review_agent.eval.runner import _failure_reason

    events = [
        SimpleNamespace(type="run.created", message="created"),
        SimpleNamespace(
            type="model.error",
            message="Model error: Model stream failed: Connection error. | Connection refused",
        ),
    ]
    reason = _failure_reason(events, platform_error=None, outcome="environment")
    assert reason is not None
    assert "Connection error" in reason
    assert reason != "implementation"


def test_eval_recovers_from_transient_invalid_tool_arguments_json(tmp_path: Path) -> None:
    sample = _tiny_sample(tmp_path)
    script = _hidden_ok(tmp_path)
    model = FakeAsyncModelClient(
        [
            ModelTurnResult(
                finish_reason="error",
                raw_error="Incomplete or invalid tool arguments JSON at index 0",
                error_code="invalid_tool_arguments",
            ),
            _patch_turn(GOOD_PATCH),
            ModelTurnResult(content="done", finish_reason="stop"),
        ]
    )
    result = run_eval_task(
        _task(tmp_path, script, task_id="demo-proto-recover"),
        variant="test-loop",
        repo_root=tmp_path,
        model_client=model,
        settings=_settings(tmp_path),
        sample_root=sample,
    )
    assert result.delivery_passed is True
    assert result.outcome == "success"
    assert any("invalid_tool_arguments" in m.content for m in model.seen_messages[1])


def test_eval_fails_as_model_protocol_after_exhausting_protocol_retries(tmp_path: Path) -> None:
    sample = _tiny_sample(tmp_path)
    script = _hidden_ok(tmp_path)
    bad = ModelTurnResult(
        finish_reason="error",
        raw_error="Incomplete or invalid tool arguments JSON at index 0",
        error_code="invalid_tool_arguments",
    )
    model = FakeAsyncModelClient([bad, bad, bad])
    result = run_eval_task(
        _task(tmp_path, script, task_id="demo-proto-exhaust"),
        variant="test-loop",
        repo_root=tmp_path,
        model_client=model,
        settings=_settings(tmp_path),
        sample_root=sample,
    )
    assert result.delivery_passed is False
    assert result.run_status == "failed"
    assert result.outcome == "model_protocol"
    assert result.failure_code == "invalid_tool_arguments"


def test_baseline_omits_visible_test_while_test_loop_mounts_it(tmp_path: Path) -> None:
    sample = _tiny_sample(tmp_path)
    script = _hidden_ok(tmp_path)
    visible = tmp_path / "visible.py"
    visible.write_text("from app import VALUE\ndef test_v():\n    assert VALUE == 2\n", encoding="utf-8")
    task = replace(_task(tmp_path, script, task_id="demo-vis"), visible_test=visible)

    base_model = FakeAsyncModelClient([_patch_turn(GOOD_PATCH), ModelTurnResult(content="done", finish_reason="stop")])
    base_res = run_eval_task(
        task, variant="baseline", repo_root=tmp_path, model_client=base_model,
        settings=_settings(tmp_path), sample_root=sample,
    )
    loop_model = FakeAsyncModelClient([_patch_turn(GOOD_PATCH), ModelTurnResult(content="done", finish_reason="stop")])
    loop_res = run_eval_task(
        task, variant="test-loop", repo_root=tmp_path, model_client=loop_model,
        settings=_settings(tmp_path), sample_root=sample,
    )
    assert base_res.candidate_hash == base_res.tree_hash
    assert loop_res.candidate_hash != loop_res.tree_hash
    assert not any("coding_eval_visible.py" in m.content for m in base_model.seen_messages[0])
    assert any("coding_eval_visible.py" in m.content for m in loop_model.seen_messages[0])


