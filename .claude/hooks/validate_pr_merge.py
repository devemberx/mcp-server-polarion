#!/usr/bin/env python3
"""PreToolUse hook: enforce squash-merge conventions on PR merges.

Triggered on: gh pr merge, gh api -X PUT .../pulls/N/merge

Rules:
  1. Squash-only — merge commit / rebase rejected.
  2. No custom subject — PR title becomes squash subject verbatim.
  3. Explicit body — PR's ## Why text (same rule as validate_pr.py), or empty
     when title says it all (dependency bumps).
  4. Claude co-author trailer — required with non-empty body:
     Co-Authored-By: Claude ... <noreply@anthropic.com>.

Exit 0 = allow, exit 2 = block.
"""

from __future__ import annotations

import re
import sys

# Script dir = sys.path[0] when hook run by path.
from validate_pr import (
    api_fields,
    api_method,
    api_path_matches,
    extract_body,
    flag_value,
    gh_calls,
    is_api,
    read_command,
    report,
    why_errors,
)

MERGE_PATH_RE = re.compile(r"/pulls/[^/]+/merge$")
CO_AUTHOR_RE = re.compile(
    r"^co-authored-by:\s*claude\b.*<noreply@anthropic\.com>\s*$",
    re.IGNORECASE | re.MULTILINE,
)
TRAILER_RE = re.compile(r"^[A-Za-z][A-Za-z-]*: \S.*$")


def main() -> int:
    cmd = read_command()
    errors = check(cmd) if cmd else []
    return report("validate_pr_merge.py", errors)


def check(cmd: str) -> list[str]:
    errors: list[str] = []
    for call in gh_calls(cmd):
        if is_merge(call):
            errors.extend(merge_errors(call))
    return errors


def is_merge(call: list[str]) -> bool:
    if is_api(call):
        return api_method(call) == "PUT" and api_path_matches(call, MERGE_PATH_RE)
    return call[1:3] == ["pr", "merge"]


def merge_errors(call: list[str]) -> list[str]:
    if is_api(call):
        fields = api_fields(call)
        squash = fields.get("merge_method") == "squash"
        subject = "commit_title" in fields
        body = fields.get("commit_message")
    else:
        squash = any(a in {"--squash", "-s", "--squash=true"} for a in call)
        subject = flag_value(call, "--subject", "-t") is not None
        body = extract_body(call)

    errors: list[str] = []
    if not squash:
        errors.append("Squash only: --squash, or merge_method=squash via gh api.")
    if subject:
        errors.append(
            "Drop the custom subject (--subject / commit_title); the PR title "
            "becomes the squash subject verbatim."
        )
    if body is None:
        errors.append(
            "Pass a readable commit body (--body / --body-file, or commit_message "
            "via gh api): the PR's ## Why text, or empty for a dependency bump."
        )
    else:
        errors.extend(body_errors(body))
    return errors


def body_errors(body: str) -> list[str]:
    if not body.strip():
        return []
    errors: list[str] = []
    why = strip_trailers(body)
    if why:
        errors.extend(why_errors(why))
    else:
        errors.append("Commit body has trailers only; add the PR's ## Why text.")
    if not CO_AUTHOR_RE.search(body):
        errors.append(
            "Body must include: Co-Authored-By: Claude ... <noreply@anthropic.com>"
        )
    return errors


def strip_trailers(body: str) -> str:
    """Drop trailing ``Key: value`` blocks, keep Why text."""
    paragraphs = re.split(r"\n\s*\n", body.strip())
    while paragraphs and all(
        TRAILER_RE.match(ln.strip()) for ln in paragraphs[-1].splitlines()
    ):
        paragraphs.pop()
    return "\n\n".join(paragraphs)


if __name__ == "__main__":
    sys.exit(main())
