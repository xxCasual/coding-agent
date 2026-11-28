from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path

from review_agent.command_output import preview_text
from review_agent.config import ModelProfile
from review_agent.harness.memory.models import LoadedMemories
from review_agent.harness.model_client import messages_to_openai, tools_to_openai
from review_agent.harness.models import Message, ToolSpec


@dataclass
class FragmentCache:
    """Path -> (content_hash, snippet); invalidated when file content changes."""

    _entries: dict[str, tuple[str, str]] = field(default_factory=dict)

    def get(self, path: Path, *, max_chars: int = 2000) -> str | None:
        if not path.is_file():
            self._entries.pop(str(path), None)
            return None
        content = path.read_text(encoding="utf-8", errors="replace")
        digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
        key = str(path.resolve())
        cached = self._entries.get(key)
        if cached is not None and cached[0] == digest:
            return cached[1]
        snippet = content if len(content) <= max_chars else content[: max_chars - 20] + "\n...[truncated]..."
        self._entries[key] = (digest, snippet)
        return snippet

    def invalidate(self, path: Path | str) -> None:
        self._entries.pop(str(Path(path).resolve()), None)

    def clear(self) -> None:
        self._entries.clear()


@dataclass(frozen=True)
class AssembledContext:
    messages: list[Message]
    system_prompt: str
    estimated_tokens: int
    token_estimate_is_approximate: bool
    source_message_ids: list[str]
    truncated_message_ids: list[str]
    input_budget: int


class ContextBudgetExceeded(ValueError):
    """The current task and protocol metadata exceed the available input budget."""


class ContextAssembler:
    """Project a complete model request without removing current user constraints."""

    def __init__(
        self,
        workspace_root: str | Path,
        *,
        fragment_cache: FragmentCache | None = None,
        reserve_output_tokens: int = 4096,
        default_window_tokens: int = 32_000,
        optimize: bool = True,
    ) -> None:
        self.workspace_root = Path(workspace_root).resolve()
        self.fragment_cache = fragment_cache or FragmentCache()
        self.reserve_output_tokens = reserve_output_tokens
        self.default_window_tokens = default_window_tokens
        self.optimize = optimize

    def assemble(
        self,
        *,
        history: list[Message],
        requirement: str,
        loaded_memory: LoadedMemories,
        tool_specs: list[ToolSpec],
        profile: ModelProfile | None = None,
        skill_hints: list[str] | None = None,
        failure_evidence: list[str] | None = None,
        changed_files: list[str] | None = None,
        mode_instruction: str = "",
        user_message_ids: list[str] | None = None,
        folded_message_ids: list[str] | None = None,
        repair_history: list[str] | None = None,
    ) -> AssembledContext:
        window = (profile.context_window_tokens if profile else None) or self.default_window_tokens
        budget = window - self.reserve_output_tokens
        legacy = profile is not None and profile.protocol_mode == "legacy_json"
        tools = tools_to_openai(tool_specs)
        keep_user = _recent_user_ids(history, user_message_ids or [])
        task_in_history = any(id(message) in keep_user and message.content == requirement for message in history)
        current_task = "See the current user request in the conversation." if task_in_history else requirement
        system = (
            "You are review-agent, a local coding harness agent.\n"
            "Use native tools when available. Prefer small verified steps.\n"
            "Unverified memories are hints, not project rules.\n"
            f"Current requirement:\n{current_task}"
        )
        if legacy and tools:
            system += "\n\nAvailable tools:\n" + _json(tools)
        mode = [Message(role="system", content=mode_instruction)] if mode_instruction else []
        system_msg = Message(role="system", content=system, message_id="system")
        framing = 16 + (0 if legacy or not tools else _estimate(_json(tools)))
        used = framing + _messages_cost([system_msg, *mode])
        groups = _group_messages(history, set(folded_message_ids or []) if self.optimize else set())
        selected = {
            index: group for index, group in enumerate(groups)
            if any(id(message) in keep_user for message in group)
        }
        used += sum(_messages_cost(group) for group in selected.values())
        if used > budget:
            raise ContextBudgetExceeded(f"Required context needs about {used} tokens. Available input budget is {budget}.")

        def add_system_section(content: str) -> None:
            nonlocal system_msg, used
            updated = system_msg.model_copy(update={"content": system_msg.content + "\n\n" + content})
            increase = _messages_cost([updated]) - _messages_cost([system_msg])
            if used + increase <= budget:
                system_msg = updated
                used += increase

        for failure in reversed(failure_evidence or []):
            add_system_section("Recent failure evidence:\n" + preview_text(failure, 600))
        if self.optimize and repair_history:
            for repair in reversed(repair_history):
                add_system_section("Prior repair attempt:\n" + repair)

        shortened: set[str] = set()
        for index in reversed(range(len(groups))):
            if index in selected:
                continue
            group = groups[index]
            if self.optimize and (index < len(groups) - 2 or used + _messages_cost(group) > budget):
                adjusted = [_shorten_tool(message) for message in group]
            else:
                adjusted = group
            size = _messages_cost(adjusted)
            if used + size <= budget:
                selected[index] = adjusted
                used += size
                shortened.update(
                    original.message_id for original, compacted in zip(group, adjusted)
                    if original.message_id and original.content != compacted.content
                )

        if skill_hints:
            for hint in skill_hints:
                add_system_section("Skill hint: " + hint)
        if loaded_memory.index_markdown:
            add_system_section("Memory index:\n" + loaded_memory.index_markdown)
        for entry in loaded_memory.entries:
            label = "memory" if entry.verification_status != "unverified" or entry.user_confirmed else "unverified memory"
            add_system_section(f"[{label}/{entry.type.value}] {entry.name}: {entry.content}")
        if self.optimize:
            for rel in changed_files or []:
                path = self.workspace_root / rel
                if path.resolve().is_relative_to(self.workspace_root):
                    snippet = self.fragment_cache.get(path)
                    if snippet is not None:
                        add_system_section(f"Source snippet {rel}:\n{snippet}")

        projected = [message for index in sorted(selected) for message in selected[index]]
        kept_ids = {message.message_id for message in projected if message.message_id}
        return AssembledContext(
            messages=[system_msg, *projected, *mode],
            system_prompt=system_msg.content,
            estimated_tokens=used,
            token_estimate_is_approximate=True,
            source_message_ids=[message.message_id for message in projected if message.message_id],
            truncated_message_ids=[
                message.message_id for message in history
                if message.message_id and (message.message_id not in kept_ids or message.message_id in shortened)
            ],
            input_budget=budget,
        )


_LOG_LABEL = "\nLog references: "


def mark_truncated_observation(text: str, *, references: list[str] | None = None, limit: int = 4000) -> str:
    suffix = _LOG_LABEL + ", ".join(references) if references else ""
    return preview_text(text, max(0, limit - len(suffix))) + suffix


def _shorten_tool(message: Message) -> Message:
    if message.role != "tool" or len(message.content) <= 1000:
        return message
    body, separator, refs = message.content.rpartition(_LOG_LABEL)
    content = mark_truncated_observation(body, references=refs.split(", "), limit=1000) if separator else preview_text(message.content, 1000)
    return message.model_copy(update={"content": content})


def _recent_user_ids(history: list[Message], ingested: list[str]) -> set[int]:
    recent = [message for message in history if message.role == "user"]
    injected = set(ingested)
    primary = next(
        (message for message in reversed(recent) if message.message_id in injected),
        recent[0] if recent else None,
    )
    return {id(message) for message in [*recent[-1:], primary] if message is not None}


def _group_messages(history: list[Message], folded: set[str]) -> list[list[Message]]:
    groups: list[list[Message]] = []
    index = 0
    while index < len(history):
        message = history[index]
        index += 1
        if message.role == "tool" or message.message_id in folded:
            continue
        if message.role != "assistant" or not message.tool_calls:
            groups.append([message])
            continue
        needed = {call.provider_call_id or call.call_id for call in message.tool_calls}
        group = [message]
        while index < len(history) and needed:
            next_message = history[index]
            if next_message.role != "tool" or next_message.provider_call_id not in needed:
                break
            group.append(next_message)
            needed.remove(next_message.provider_call_id)
            index += 1
        if not needed:
            groups.append(group)
    return groups


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _messages_cost(messages: list[Message]) -> int:
    return sum(4 + _estimate(_json(message)) for message in messages_to_openai(messages))


def _estimate(text: str) -> int:
    # Provider tokenizers differ. Estimate the serialized UTF-8 request and account for message framing.
    return (len(text.encode("utf-8")) + 2) // 3
