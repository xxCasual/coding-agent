from __future__ import annotations

from review_agent.harness.memory.models import MemoryEntry
from review_agent.harness.memory.store import MemoryStore


class MemoryOrganizer:
    def __init__(self, store: MemoryStore, file_threshold: int = 10) -> None:
        self.store = store
        self.file_threshold = file_threshold

    def compact_if_needed(self) -> bool:
        with self.store.locked(blocking=False) as acquired:
            if not acquired or self.store.count_memory_files() < self.file_threshold:
                return False
            return self._compact_duplicates()

    def _compact_duplicates(self) -> bool:
        groups: dict[tuple[str, str, str], list[MemoryEntry]] = {}
        for entry in self.store._list_locked():
            key = (
                entry.type.value,
                _normalize(entry.name),
                _normalize(entry.description),
            )
            groups.setdefault(key, []).append(entry)

        changed = False
        for entries in groups.values():
            if len(entries) < 2:
                continue
            keeper = entries[0]
            keeper.content = _merge_content(entries)
            keeper.tags = sorted({tag for entry in entries for tag in entry.tags})
            self.store._write_locked(keeper)
            for duplicate in entries[1:]:
                self.store._delete_locked(duplicate)
            changed = True
        self.store._rebuild_locked()
        return changed


def _merge_content(entries: list[MemoryEntry]) -> str:
    lines: list[str] = []
    seen: set[str] = set()
    for entry in entries:
        for line in entry.content.splitlines() or [entry.content]:
            clean = line.strip()
            if clean and clean not in seen:
                seen.add(clean)
                lines.append(clean)
    return "\n".join(lines)


def _normalize(value: str) -> str:
    return " ".join(value.lower().split())
