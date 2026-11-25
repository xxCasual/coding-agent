"""Exercise context compaction after identical failed repairs and full pytest logs."""
from __future__ import annotations

import argparse
from collections import deque
from dataclasses import asdict, dataclass, replace
from difflib import unified_diff
import fcntl
import hashlib
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from review_agent.config import Settings, get_settings
from review_agent.eval.corpus import task_source
from review_agent.eval.matrix import _PROVIDER_FAILURES, _clean_commit, _write_json
from review_agent.eval.models import EvalTask
from review_agent.eval.runner import REPO_ROOT, resolve_task_image, run_eval_task
from review_agent.eval.snapshot import load_manifest
from review_agent.harness.budget import BudgetLedger
from review_agent.harness.model_client import OpenAICompatibleModelClient, messages_to_openai, tools_to_openai
from review_agent.harness.models import Message, ModelTurnResult, ToolCall, ToolSpec


@dataclass(frozen=True)
class ReplayCase:
    task_id: str
    path: str
    original: str
    wrong: tuple[str, str]


CASES = (
    ReplayCase("hold-fs-fix-list-shape", "app.py", 'return {"items": None}',
               ('return {"items": {}}', 'return {"items": {"count": len(_STORE)}}')),
    ReplayCase("hold-fs-fix-priority-enum", "app.py", "quantity: int = Field(ge=1)\n    priority: str | None = None",
               ("quantity: int = Field(ge=1)\n    priority: str | None = Field(default=None, max_length=12)",
                'quantity: int = Field(ge=1)\n    priority: str | None = Field(default=None, pattern="^[a-z]+$")')),
    ReplayCase("hold-fs-feat-delete-item", "app.py", 'return {"items": None}',
               ('return {"items": None}\n\n\n@app.delete("/items/{item_id}")\n'
                'def delete_item(item_id: str):\n    return {"removed": bool(_STORE.pop(item_id, None))}',
                'return {"items": None}\n\n\n@app.delete("/items/{item_id}")\n'
                'def delete_item(item_id: str):\n    _STORE.pop(item_id, None)\n    return None')),
    ReplayCase("hold-llm-fix-missing-usage", "adapter.py", '{"input_tokens": 0, "output_tokens": 0}\n        return',
               ('{}\n        return', '{"input_tokens": None, "output_tokens": None}\n        return')),
    ReplayCase("hold-llm-fix-empty-content", "adapter.py", '        usage = payload.get("usage")',
               ('        if payload.get("content") == "":\n            raise InvalidResponseError()\n'
                '        usage = payload.get("usage")',
                '        if not payload.get("content"):\n            raise InvalidResponseError()\n'
                '        usage = payload.get("usage")')),
    ReplayCase("hold-pb-fix-blank-title", "api.py",
               "    note = _SERVICE.create(_user(x_user_id), payload.title, payload.body)",
               ("    note = _SERVICE.create(_user(x_user_id), payload.title.strip(), payload.body)",
                '    if not payload.title.strip():\n        raise HTTPException(status_code=400, detail="title required")\n'
                "    note = _SERVICE.create(_user(x_user_id), payload.title, payload.body)")),
)

_DIAGNOSTIC_COMMAND = [
    "python", "-m", "pytest", "-vv", "--tb=long", "--showlocals", "tests", "coding_eval_visible.py",
]


def _patch(path: str, before: str, after: str) -> str:
    return f"diff --git a/{path} b/{path}\n" + "".join(unified_diff(
        before.splitlines(keepends=True), after.splitlines(keepends=True), f"a/{path}", f"b/{path}",
    ))


def _call(call_id: str, name: str, **arguments) -> ModelTurnResult:
    return ModelTurnResult(tool_calls=[
        ToolCall(name=name, call_id=call_id, provider_call_id=call_id, arguments=arguments),
    ], finish_reason="tool_calls")


def _turns(case: ReplayCase, task: EvalTask, source: Path, *, scripted_tail: bool
           ) -> tuple[list[ModelTurnResult], list[ModelTurnResult]]:
    before = (source / case.path).read_text(encoding="utf-8")
    if before.count(case.original) != 1:
        raise ValueError(f"{case.task_id}: replay anchor does not match the frozen source")
    first, second = (before.replace(case.original, wrong, 1) for wrong in case.wrong)
    prefix = []
    states = (before, first, second)
    for index, current in enumerate(states):
        if index:
            prefix.append(_call(f"edit-{index}", "apply_patch", patch=_patch(case.path, states[index - 1], current)))
        prefix.append(_call(f"diagnostic-{index}", "run_command", argv=_DIAGNOSTIC_COMMAND))
        prefix.append(ModelTurnResult(content=f"Check attempt {index + 1}.", finish_reason="stop"))

    if not scripted_tail:
        return prefix, []
    if task.reference_patch is None:
        raise ValueError(f"{case.task_id}: scripted tail requires a local reference patch")
    with TemporaryDirectory(prefix="context-replay-reference-") as directory:
        reference = Path(directory) / case.path
        reference.parent.mkdir(parents=True, exist_ok=True)
        reference.write_text(before, encoding="utf-8")
        subprocess.run(["git", "apply", str(task.reference_patch)], cwd=directory,
                       check=True, capture_output=True, timeout=10)
        body = _patch(case.path, second, reference.read_text(encoding="utf-8"))
    return prefix, [
        _call("final-edit", "apply_patch", patch=body),
        ModelTurnResult(content="Verify the final change.", finish_reason="stop"),
    ]


class ReplayModel:
    def __init__(self, prefix: list[ModelTurnResult], tail: list[ModelTurnResult],
                 provider: OpenAICompatibleModelClient | None, *, optimize: bool) -> None:
        self.prefix = deque(prefix)
        self.tail = deque(tail)
        self.provider = provider
        self.expected_repair_history = (2, 1) if optimize else (0, 3)
        self.first_tail_request: dict | None = None
        self.provider_tokens: list[int | None] = []
        self.provider_failure_code: str | None = None

    async def complete(self, messages: list[Message], tools: list[ToolSpec] | None = None,
                       **options) -> ModelTurnResult:
        if self.prefix:
            return self.prefix.popleft()
        first = self.first_tail_request is None
        if first:
            folded = messages[0].content.count("Prior repair attempt:")
            inline = sum(message.content.startswith("Acceptance checks failed.") for message in messages)
            if (folded, inline) != self.expected_repair_history:
                raise ValueError("The projected repair history did not match the replay arm")
            body = {"messages": messages_to_openai(messages), "tools": tools_to_openai(tools)}
            self.first_tail_request = {
                "serialized_bytes": len(json.dumps(body, ensure_ascii=False).encode("utf-8")),
                "folded_repairs": folded,
                "repair_messages": inline,
                "first_provider_input_tokens": None,
            }
        if self.provider is None:
            return self.tail.popleft() if self.tail else ModelTurnResult(content="Script ended.")
        try:
            turn = await self.provider.complete(messages, tools, **options)
        except TimeoutError:
            self.provider_failure_code = "model_timeout"
            raise
        if turn.error_code in _PROVIDER_FAILURES:
            self.provider_failure_code = turn.error_code
        tokens = turn.usage.input_tokens if turn.usage else None
        self.provider_tokens.append(tokens)
        if first:
            self.first_tail_request["first_provider_input_tokens"] = tokens
        return turn

    async def aclose(self) -> None:
        if self.provider is not None:
            await self.provider.aclose()


def _run(case: ReplayCase, task: EvalTask, settings: Settings, image: str,
         *, optimize: bool, real_tail: bool) -> dict:
    source = task_source(task, REPO_ROOT, Path(settings.review_agent_data_root))
    prefix, tail = _turns(case, task, source, scripted_tail=not real_tail)
    run_settings = settings.model_copy(update={"review_agent_context_optimization": optimize})
    provider = OpenAICompatibleModelClient(run_settings) if real_tail else None
    model = ReplayModel(prefix, tail, provider, optimize=optimize)
    task = replace(task, budget={**task.budget, "max_verification_repairs": 6})
    result = run_eval_task(task, variant="test-loop", repo_root=REPO_ROOT, settings=run_settings,
                           model_client_factory=lambda: model, image_id=image)
    if result.budget["repair_rounds"] < 3 or model.first_tail_request is None:
        raise ValueError(f"{case.task_id}: the run did not reach the tail after three failed checks ({result.outcome})")
    if not real_tail and (not result.delivery_passed or result.budget["repair_rounds"] != 3):
        raise ValueError(f"{case.task_id}: the scripted reference delivery did not pass ({result.outcome})")
    return {
        "task_id": case.task_id, "optimization": optimize,
        "repair_rounds": result.budget["repair_rounds"], "first_tail_request": model.first_tail_request,
        "provider_input_tokens": (sum(model.provider_tokens) if model.provider_tokens
                                  and all(tokens is not None for tokens in model.provider_tokens) else None),
        "delivery_passed": result.delivery_passed, "outcome": result.outcome,
        "failure_code": model.provider_failure_code or result.failure_code,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--real-tail", action="store_true", help="use the budgeted DeepSeek profile after the fixed history")
    args = parser.parse_args()
    settings = get_settings().model_copy(update={"review_agent_model_protocol": "native_tools"})
    if settings.review_agent_executor_backend != "docker":
        parser.error("the replay requires the configured Docker task executor")
    ledger = None
    if args.real_tail:
        profile = settings.get_model_profile()
        if not settings.api_key_for_profile(profile) or not settings.review_agent_budget_path:
            parser.error("the real tail requires a configured DeepSeek key and budget ledger")
        ledger = BudgetLedger(settings.review_agent_budget_path)
        ledger.require_available(profile)
    else:
        settings = settings.model_copy(update={"deepseek_api_key": None, "review_agent_budget_path": None})
    image = resolve_task_image(settings)
    assert image is not None
    manifest = REPO_ROOT / "eval/manifests/formal.json"
    tasks = {task.task_id: task for task in load_manifest(manifest, repo_root=REPO_ROOT)}
    protocol = {
        "model_tail": "deepseek" if args.real_tail else "scripted",
        "task_image_id": image, "planned_pairs": len(CASES),
        "commit": _clean_commit(REPO_ROOT) if args.real_tail else None,
        "script_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "manifest_sha256": hashlib.sha256(manifest.read_bytes()).hexdigest(),
        "context_window_tokens": settings.review_agent_context_window_tokens,
        "output_reserve_tokens": settings.review_agent_context_reserve_output_tokens,
        "command_preview_chars": settings.review_agent_command_preview_chars,
    }
    if args.real_tail:
        protocol["profile"] = asdict(profile)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with (args.out.parent / (args.out.name + ".lock")).open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args.out.is_file():
            report = json.loads(args.out.read_text())
            if not args.real_tail or report["protocol"] != protocol:
                parser.error("the existing output belongs to a different replay")
        else:
            report = {"protocol": protocol, "runs": [], "interruptions": []}
        done = {(row["task_id"], row["optimization"]) for row in report["runs"]}
        with TemporaryDirectory(prefix="context-repair-replay-") as work:
            settings = settings.model_copy(update={
                "review_agent_task_image": image, "review_agent_data_root": work,
                "review_agent_memory_enabled": False, "review_agent_mcp_servers": "[]",
            })
            for index, case in enumerate(CASES):
                for optimize in ((False, True) if index % 2 == 0 else (True, False)):
                    if (case.task_id, optimize) in done:
                        continue
                    if ledger is not None:
                        ledger.require_available(profile)
                    row = _run(case, tasks[case.task_id], settings, image, optimize=optimize, real_tail=args.real_tail)
                    interrupted = row["outcome"] in {"environment", "platform"} or row["failure_code"] in _PROVIDER_FAILURES
                    report["interruptions" if interrupted else "runs"].append(row)
                    _write_json(args.out, report)
                    print(f"{case.task_id} optimize={optimize} {row['outcome']}", flush=True)
                    if interrupted:
                        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
