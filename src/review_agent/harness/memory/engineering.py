"""Workspace-scoped engineering memory and source verification."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Literal

from pydantic import Field

from review_agent.harness.memory.loader import _tokens
from review_agent.harness.memory.models import LoadedMemories, MemoryEntry, MemoryType
from review_agent.harness.memory.store import MemoryStore, _parse_entry
from review_agent.harness.models import AgentEvent, ReplayCategory, ToolResult, ToolRisk
from review_agent.harness.task_store import _now
from review_agent.harness.tool_params import _StrictModel
from review_agent.harness.tools import _resolve_workspace_path, _tool
from review_agent.harness.workspace_revision import file_content_hash, should_skip_relative

EngineeringType = Literal["preference", "repo_fact", "episodic_fix", "review_rule", "reference"]
MemoryAction = Literal["confirm", "reject", "archive"]
_ROLE_TYPES = {
    "coder": {"preference", "repo_fact", "episodic_fix", "reference"},
    "planner": {"preference", "repo_fact", "episodic_fix", "reference"},
    "explorer": {"repo_fact", "reference"},
    "reviewer": {"review_rule"},
}
_LEGACY_TYPES = {
    "user": "preference", "feedback": "preference", "project": "repo_fact", "reference": "reference",
}


class MemoryDraft(_StrictModel):
    memory_type: EngineeringType
    name: str = Field(min_length=1, max_length=140)
    description: str = Field(default="", max_length=300)
    content: str = Field(min_length=1, max_length=2000)
    related_paths: list[str] = Field(default_factory=list, max_length=12)


class SearchMemory(_StrictModel):
    query: str = Field(min_length=1, max_length=1200)
    memory_type: EngineeringType | None = None
    limit: int = Field(default=5, ge=1, le=10)


class GetMemory(_StrictModel):
    memory_id: str = Field(min_length=1, max_length=64)


def apply_memory_action(record: dict, action: MemoryAction) -> dict:
    if action == "confirm":
        return {**record, "status": "active", "trust": "user_confirmed", "updated_at": _now()}
    return {**record, "status": {"reject": "rejected", "archive": "archived"}[action], "updated_at": _now()}


def make_record(workspace_id: str, draft: dict, *, source_id: str, source: str,
                trust: str = "unverified", **metadata) -> dict:
    return {
        "workspace_id": workspace_id,
        "memory_id": hashlib.sha256(f"{source}:{source_id}".encode()).hexdigest(),
        **draft, "source": source, "source_id": source_id, "trust": trust, "status": "active",
        "created_at": _now(), "updated_at": _now(), **metadata,
    }


def related_hashes(root: Path, paths: list[str]) -> dict[str, str]:
    hashes = {}
    for relative in paths:
        path = _resolve_workspace_path(root, relative)
        name = path.relative_to(root).as_posix()
        if should_skip_relative(name) or not path.is_file():
            raise ValueError(f"Related file is outside selectable source: {relative}")
        hashes[name] = file_content_hash(path)
    return hashes


def memory_view(root: Path, record: dict) -> dict:
    stale = []
    for relative, expected in record.get("file_hashes", {}).items():
        try:
            current = related_hashes(root, [relative])
        except (ValueError, OSError):
            current = {}
        if current.get(relative) != expected:
            stale.append(relative)
    if stale or record.get("needs_review"):
        return {**record, "trust": "stale_hint", "stale_paths": stale}
    return record


def ranked(records: list[dict], query: str) -> list[dict]:
    if not query:
        return sorted(records, key=lambda item: (item["updated_at"], item["memory_id"]), reverse=True)
    tokens = _tokens(query)
    hits = []
    for item in records:
        terms = _tokens(" ".join([item["name"], item.get("description", ""), item["content"],
                                  *item.get("related_paths", []), *item.get("tags", [])]))
        paths = {value.lower() for value in item.get("related_paths", [])}
        score = len(tokens & terms) + 3 * len(tokens & paths)
        if score:
            hits.append((score, item["updated_at"], item["memory_id"], item))
    return [item for _, _, _, item in sorted(hits, key=lambda row: row[:3], reverse=True)]


def import_legacy(store, workspace_id: str, workspace_root: Path, legacy_root: Path, *, preview: bool) -> dict:
    legacy = MemoryStore(workspace_root, memory_root=legacy_root)
    existing = {item["memory_id"]: item for item in store.list_memories(workspace_id)}
    result = {"preview": preview, "entries": [], "unreadable": [], "conflicts": []}
    seen = set()
    for path in legacy.entry_files():
        try:
            item = _parse_entry(path, legacy.memory_dir)
        except (OSError, ValueError) as exc:
            result["unreadable"].append({"file": path.name, "reason": type(exc).__name__})
            continue
        fingerprint = hashlib.sha256(json.dumps([
            item.name, item.description, item.type.value, item.content, item.tags, item.updated_at,
            item.related_file_hashes, item.evidence_refs, item.user_confirmed, item.scope.value,
        ], ensure_ascii=False).encode()).hexdigest()
        if item.id in seen or item.scope.value != "workspace":
            result["conflicts"].append(item.id)
            continue
        seen.add(item.id)
        record = make_record(workspace_id, {
            "memory_type": _LEGACY_TYPES[item.type.value], "name": item.name, "description": item.description,
            "content": item.content, "related_paths": [],
        }, source_id=item.id, source="legacy", trust="user_confirmed" if item.user_confirmed else "unverified",
            legacy_fingerprint=fingerprint, created_at=item.created_at or _now(), updated_at=item.updated_at or _now(),
            evidence_refs=item.evidence_refs, tags=item.tags, needs_review=bool(item.related_file_hashes))
        memory_id = record["memory_id"]
        prior = existing.get(memory_id)
        if prior and prior.get("legacy_fingerprint") != fingerprint:
            result["conflicts"].append(item.id)
            continue
        if not preview:
            persisted = store.save_memory(record)
            if persisted.get("legacy_fingerprint") != fingerprint:
                result["conflicts"].append(item.id)
                continue
        result["entries"].append({"source_id": item.id, "memory_id": memory_id, "trust": record["trust"]})
    return result


class EngineeringMemory:
    def __init__(self, store, run, workspace_id, root, mode, context):
        self.store = store
        self.run = run
        self.workspace_id = workspace_id
        self.root = Path(root).resolve()
        self.mode = mode
        self.context = context
        self._recall_events: set[tuple[str, str, str]] = set()

    def visible(self, role: str) -> list[dict]:
        if self.mode == "off":
            return []
        return [item for item in self.store.list_memories(self.workspace_id, self.run.session_id)
                if item["status"] == "active" and item["memory_type"] in _ROLE_TYPES[role]]

    def load_for_turn(self, user_message, recent_messages=None, *, role="coder") -> LoadedMemories:
        items = self.visible(role)
        confirmed = [item for item in ranked(items, "") if item["trust"] == "user_confirmed"][:3]
        matched = ranked([item for item in items if item not in confirmed], user_message)[:5]
        entries = []
        remaining = 4600
        for raw in confirmed + matched:
            item = memory_view(self.root, raw)
            if remaining <= 0:
                break
            prefix = {"stale_hint": "Stale; verify against current source. ",
                      "unverified": "Candidate; verify before use. "}.get(item["trust"], "")
            if item["memory_type"] == "review_rule":
                prefix += "Consider this context and evaluate the current finding independently. "
            content = (prefix + item["content"])[:min(700, remaining)]
            remaining -= len(content)
            self._record_recall(item, role, "suggested")
            entries.append(MemoryEntry(
                id=item["memory_id"], name=item["name"], description=item.get("description", ""),
                type=MemoryType.REFERENCE, content=content, verification_status=item["trust"],
                user_confirmed=item["trust"] == "user_confirmed",
            ))
        return LoadedMemories("", entries)

    def extract_after_turn(self, *_args):
        return []

    def compact_if_needed(self):
        return False

    def attach(self, registry, role: str) -> None:
        if self.mode == "off":
            return

        def search(args):
            items = [item for item in self.visible(role)
                     if args.get("memory_type") in (None, item["memory_type"])]
            return self._result([{
                key: value for key, value in memory_view(self.root, item).items()
                if key in ("memory_id", "memory_type", "name", "description", "trust", "related_paths")
            } for item in ranked(items, args["query"])[:args["limit"]]])

        def get(args):
            for item in self.visible(role):
                if item["memory_id"] == args["memory_id"]:
                    viewed = memory_view(self.root, item)
                    self._record_recall(viewed, role, "read")
                    return self._result(viewed)
            return ToolResult(success=False, summary="Memory not available in this scope.", error_code="memory_not_found")

        registry.register(_tool("search_memory", "Find scoped engineering memories.", ToolRisk.READ_ONLY,
                                ReplayCategory.REPEATABLE_READ, SearchMemory, search))
        registry.register(_tool("get_memory", "Read a scoped engineering memory and its provenance.", ToolRisk.READ_ONLY,
                                ReplayCategory.REPEATABLE_READ, GetMemory, get))
        if self.mode == "readwrite" and role == "coder" and self.run.task_mode == "develop":
            registry.register(_tool("propose_memory", "Store an unverified engineering memory candidate.",
                                    ToolRisk.WRITE_CONFIRM, ReplayCategory.REPEATABLE_READ, MemoryDraft, self._propose))

    def _record_recall(self, record: dict, role: str, kind: str) -> None:
        key = record["memory_id"], role, kind
        if key in self._recall_events:
            return
        self._recall_events.add(key)
        self.store.append_event(AgentEvent(
            type=f"memory.{kind}", message="Engineering memory recalled.", run_id=self.run.run_id,
            payload={"memory_id": record["memory_id"], "role": role, "trust": record["trust"]},
        ))

    def _propose(self, draft):
        if not self.context.call_id:
            return ToolResult(success=False, summary="Memory proposal requires a tracked tool call.")
        try:
            hashes = related_hashes(self.root, draft.get("related_paths", []))
        except (ValueError, OSError) as exc:
            return ToolResult(success=False, summary=str(exc), error_code="invalid_arguments")
        record = make_record(self.workspace_id, draft, source="proposal", source_id=self.context.call_id,
                             source_run_id=self.run.run_id, file_hashes=hashes)
        saved = self.store.save_memory(record)
        return self._result({"memory_id": saved["memory_id"], "trust": saved["trust"]})

    @staticmethod
    def _result(payload):
        return ToolResult(success=True, summary="Engineering memory result.", stdout=json.dumps(payload, ensure_ascii=False))
