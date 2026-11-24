from __future__ import annotations

import hashlib
import re
from pathlib import Path

from review_agent.command_output import read_numbered_lines

_LOG = re.compile(
    r"(?:commands/[A-Za-z0-9_.-]{1,128}/(?:stdout|stderr)|observations/[0-9a-f]{32})\.log\Z"
)


def _log_path(root: Path, reference: str) -> Path | None:
    if not _LOG.fullmatch(reference) or any(part in {".", ".."} for part in reference.split("/")):
        return None
    try:
        root = root.resolve(strict=True)
        path = (root / reference).resolve(strict=True)
    except (OSError, RuntimeError):
        return None
    return path if path == root / reference and path.is_file() else None


def log_references(root: Path | None, paths: list[str]) -> list[str]:
    if root is None:
        return []
    root = root.resolve()
    references: list[str] = []
    for candidate in paths:
        path = Path(candidate)
        if path.is_relative_to(root):
            reference = path.relative_to(root).as_posix()
            if _log_path(root, reference) is not None:
                references.append(reference)
    return references


def read_run_log(root: Path | None, reference: str, first: int, last: int) -> str | None:
    path = _log_path(root, reference) if root is not None else None
    return read_numbered_lines(path, first, last) if path is not None else None


def store_observation(root: Path, call_id: str, output: str) -> str:
    name = hashlib.sha256(call_id.encode()).hexdigest()[:32]
    reference = f"observations/{name}.log"
    path = root / reference
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(output, encoding="utf-8")
    return reference
