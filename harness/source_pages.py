"""Bound model-visible source pages without splitting lines or losing a continuation."""

import hashlib
import json

DEFAULT_SOURCE_LINES = 80
MAX_SOURCE_LINES = 200
# Includes another JSON encoding for MCP text transport, leaving room for its envelope under 4000 chars.
SOURCE_PAGE_BUDGET = 2800


def _size(answer: dict) -> int:
    return len(json.dumps(json.dumps(answer, sort_keys=True), sort_keys=True))


def source_page(answer: dict, start_line: int = 1, max_lines: int = DEFAULT_SOURCE_LINES) -> dict:
    if type(start_line) is not int or start_line < 1:
        raise ValueError("start_line must be an integer >= 1")
    if type(max_lines) is not int or not 1 <= max_lines <= MAX_SOURCE_LINES:
        raise ValueError(f"max_lines must be an integer between 1 and {MAX_SOURCE_LINES}")
    if not isinstance(answer.get("content"), str):
        raise ValueError("source reader returned no text content")
    lines = answer["content"].splitlines(keepends=True)
    total = len(lines)
    if start_line > max(1, total):
        raise ValueError(f"start_line {start_line} is beyond this file ({total} lines)")
    page = {
        **answer,
        "content": "",
        "start_line": start_line,
        "end_line": start_line - 1,
        "total_lines": total,
        "file_sha256": hashlib.sha256(answer["content"].encode()).hexdigest(),
        "truncated": False,
        "next_start_line": None,
    }
    if _size(page) > SOURCE_PAGE_BUDGET:
        raise ValueError("source path metadata exceeds the page budget; no source text was omitted silently")
    stop = min(start_line - 1 + max_lines, total)
    for index in range(start_line - 1, stop):
        candidate = {
            **page,
            "content": page["content"] + lines[index],
            "end_line": index + 1,
            "truncated": index + 1 < total,
            "next_start_line": index + 2 if index + 1 < total else None,
        }
        if _size(candidate) > SOURCE_PAGE_BUDGET:
            if page["end_line"] < start_line:
                raise ValueError(
                    f"source line {start_line} alone exceeds the page budget; "
                    "no partial line was returned or skipped. Use code_search for bounded excerpts."
                )
            break
        page = candidate
    return page
