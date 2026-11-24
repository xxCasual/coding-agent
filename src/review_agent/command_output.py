from __future__ import annotations

import re
from collections import deque
from pathlib import Path

_FAILURE = re.compile(r"^\s*(?:E\s+|FAILED\b|Traceback\b|[\w.]+(?:Error|Exception):)")
_OMITTED = "\n...[output shortened]...\n"


def preview_text(text: str, limit: int, *, failure_lines: list[str] | None = None) -> str:
    if len(text) <= limit:
        return text
    if limit <= len(_OMITTED) + 3:
        return text[:limit]
    available = limit - len(_OMITTED)
    left = available // 3
    tail = text[-(available - left):]
    errors = failure_lines if failure_lines is not None else [
        line.strip()[:160] for line in text.splitlines() if _FAILURE.match(line)
    ]
    evidence = "\n".join(dict.fromkeys(line for line in errors[-3:] if line not in tail))
    if evidence:
        evidence = evidence[: available // 4] + "\n"
        tail = tail[len(evidence):]
    return text[:left] + _OMITTED + evidence + tail


def preview_log(path: str | None, limit: int) -> str:
    if path is None or limit <= 0:
        return ""
    file_path = Path(path)
    failures: deque[str] = deque(maxlen=3)
    try:
        with file_path.open("rb") as stream:
            first = stream.read(limit * 4)
            if not stream.read(1):
                return preview_text(first.decode("utf-8", "replace"), limit)
            stream.seek(max(len(first), file_path.stat().st_size - limit * 4))
            last = stream.read(limit * 4)
            stream.seek(0)
            while line := stream.readline(4096):
                decoded = line.decode("utf-8", "replace")
                if _FAILURE.match(decoded):
                    failures.append(decoded.strip()[:160])
                while len(line) == 4096 and not line.endswith(b"\n"):
                    line = stream.readline(4096)
    except FileNotFoundError:
        return ""
    return preview_text(first.decode("utf-8", "replace") + last.decode("utf-8", "replace"), limit,
                        failure_lines=list(failures))


def read_numbered_lines(path: Path, start: int, end: int, *, limit: int = 3600) -> str:
    # Bound each read as well as the whole reply, including single-line JSON and stack traces.
    output: list[str] = []
    remaining = limit
    with path.open("rb") as stream:
        for number in range(1, end + 1):
            first = stream.readline(limit + 1)
            if not first:
                break
            if number >= start:
                head = first.rstrip(b"\r\n").decode("utf-8", "replace")
                if len(first) > limit:
                    head = head[: limit - 20] + " [line shortened]"
                formatted = f"{number}: {head}"
                if len(formatted) + 1 > remaining:
                    suffix = " [reply shortened]"
                    output.append((formatted[: max(0, remaining - len(suffix))] + suffix)[:remaining])
                    break
                output.append(formatted)
                remaining -= len(formatted) + 1
            while len(first) > limit and not first.endswith(b"\n"):
                first = stream.readline(limit + 1)
    return "\n".join(output)
