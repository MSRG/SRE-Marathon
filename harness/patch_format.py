"""Explain malformed unified diffs without rewriting them or overriding Git's verdict."""

import re

_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")

PATCH_GUIDANCE = (
    "Send a complete unified diff using the observed patch_path. Each context line starts with a space; "
    "'-' removes an old line and '+' adds a new line. In @@ -start,old_count +start,new_count @@, "
    "old_count counts context plus removed lines; new_count counts context plus added lines. "
    "Hunk-header text after the closing @@ does not count as a body line. End the patch with a newline. "
    "The marker '\\ No newline at end of file' describes the source file, not the patch transport. "
    "Generic example (replace placeholders and context with observed source):\n"
    "--- a/src/<service>/<file>\n+++ b/src/<service>/<file>\n"
    "@@ -1,2 +1,3 @@\n context\n+added\n tail\n"
    "If rejected, correct the indicated counts, context or final newline; do not resend the same malformed diff. "
    "The tool does not rewrite patch text. Git still checks applicability, paths and whitespace."
)


def diagnostics(patch: str) -> list[str]:
    """Hints only: unfamiliar formats remain Git's to accept or reject.

    Do not use these observations to reject a patch Git accepts. Count ordinary unified hunks;
    preserve zero/implicit counts, source-file EOF markers, and context resembling file headers.
    """
    issues = []
    lines = patch.splitlines(keepends=True)
    hunk_number = 0
    for index, line in enumerate(lines):
        header = _HUNK.match(line)
        if header is None:
            continue
        hunk_number += 1
        expected_old = int(header[2]) if header[2] is not None else 1
        expected_new = int(header[4]) if header[4] is not None else 1
        old = new = 0
        for position in range(index + 1, len(lines)):
            body = lines[position]
            if body.startswith(("@@ ", "diff --git ")):
                break
            if old >= expected_old and new >= expected_new and body.rstrip("\r\n") == "-- ":
                break
            if (
                old >= expected_old
                and new >= expected_new
                and body.startswith("--- ")
                and position + 1 < len(lines)
                and lines[position + 1].startswith("+++ ")
            ):
                break
            if body.startswith("\\ No newline at end of file"):
                continue
            if body.startswith(" "):
                old += 1
                new += 1
            elif body.startswith("-"):
                old += 1
            elif body.startswith("+"):
                new += 1
            else:
                break
        if (old, new) != (expected_old, expected_new):
            issues.append(
                f"Hunk {hunk_number} at patch line {index + 1} declares old={expected_old}, new={expected_new}; "
                f"its body contains old={old}, new={new}. Count context on both sides, '-' only on old, '+' only on new."
            )
    if patch and not patch.endswith("\n"):
        issues.append(
            "Patch text is missing its final newline. End the diff with a newline; "
            "this is separate from a source-file 'No newline at end of file' marker."
        )
    return issues
