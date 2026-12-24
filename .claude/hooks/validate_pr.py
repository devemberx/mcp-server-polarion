#!/usr/bin/env python3
"""PreToolUse hook: block PR Bash invocations that violate repo conventions.

Triggered on: gh pr (create|edit|comment), gh api PR creation (.../pulls) and
edit (.../pulls/N). Issue commands live in validate_issue.py, merges in
validate_pr_merge.py (imports parsers + Why rule from here).

Rules:
  1. English-only — no non-ASCII letters. Common typographic punctuation
     (dashes, arrows, curly quotes, ellipsis, math signs) + emoji allowed.
  2. ## Why section — required, one plain paragraph, <= 150 chars. Merge copy
     it verbatim into squash commit body.
  3. Title — conventional-commit subject "type(scope)!: summary", type from the
     8 label-pr.yml keys, <= 72 chars. Valid title = must get labeled; keeps
     hook + label-pr.yml in lockstep.
  4. Creation carry literal title + body — unreadable one would skip 2 and 3.

Exit 0 = allow, exit 2 = block.
"""

from __future__ import annotations

import json
import re
import shlex
import sys
from pathlib import Path

NON_ASCII_RE = re.compile(r"[^\x00-\x7F]")
# Typographic punctuation allowed: formatting not language.
TYPOGRAPHIC_RE = re.compile(
    "[\u2013\u2014\u2018\u2019\u201c\u201d\u2022\u2026"  # dashes quotes bullet ellipsis
    "\u2190\u2192\u2194\u21d2\u2260\u2264\u2265"  # arrows ne le ge
    "\u00b1\u00b7\u00d7\u00f7]"  # plus-minus middot times divide
)
EMOJI_RE = re.compile(
    "[\U0001f000-\U0001faff"  # pictographs, emoticons, transport, flags
    "\U00002600-\U000027bf"  # misc symbols + dingbats
    "\U00002b00-\U00002bff"  # misc symbols and arrows
    "\U0000fe00-\U0000fe0f"  # variation selectors
    "\U0000200d]"  # zero-width joiner (emoji sequences)
)
WHY_HEADER_RE = re.compile(r"^##\s+Why\s*$", re.IGNORECASE | re.MULTILINE)
NEXT_SECTION_RE = re.compile(r"^##\s", re.MULTILINE)
HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
BULLET_RE = re.compile(r"^\s*(?:[-*+]|\d+\.)\s", re.MULTILINE)
WHY_LIMIT = 150
# Type set = label-pr.yml map keys exact, so valid title always labels.
TITLE_TYPES = ("feat", "fix", "docs", "refactor", "perf", "test", "ci", "chore")
TITLE_RE = re.compile(rf"^(?:{'|'.join(TITLE_TYPES)})(?:\([a-z0-9-]+\))?!?: .+")
TITLE_LIMIT = 72

PULLS_PATH_RE = re.compile(r"/pulls$")
PULL_PATH_RE = re.compile(r"/pulls/[^/]+$")
SEPARATORS = frozenset({"&&", "||", ";", "|", "&"})
API_FIELD_FLAGS = frozenset({"-f", "-F", "--field", "--raw-field"})

# "$(cat <<'EOF' ...)" value: shlex know neither $() nor heredoc — first inner
# double quote end token early. Swap whole expression for placeholder first.
HEREDOC_RE = re.compile(
    r"(?P<quote>\"?)\$\(\s*cat\s*<<(?P<dash>-)?\s*"
    r"(?:'(?P<sq>[^']+)'|\"(?P<dq>[^\"]+)\"|(?P<bare>\w+))[^\n]*\n"
)
PLACEHOLDER = "__HEREDOC_{}__"


def main() -> int:
    cmd = read_command()
    errors = check(cmd) if cmd else []
    return report("validate_pr.py", errors)


def read_command() -> str | None:
    """Bash command from hook stdin; ``None`` = nothing to check."""
    try:
        data = json.load(sys.stdin)
    except json.JSONDecodeError:
        return None
    if data.get("tool_name") != "Bash":
        return None
    cmd = (data.get("tool_input") or {}).get("command", "")
    return cmd if isinstance(cmd, str) and cmd else None


def report(hook: str, errors: list[str]) -> int:
    if not errors:
        return 0
    sys.stderr.write(f"BLOCKED by .claude/hooks/{hook}:\n\n")
    for e in errors:
        sys.stderr.write(f"* {e}\n\n")
    return 2


def check(cmd: str) -> list[str]:
    errors: list[str] = []
    for call in gh_calls(cmd):
        kind = classify(call)
        if kind is None:
            continue
        body = extract_body(call)
        if body is not None and has_disallowed_non_ascii(body):
            errors.append(
                "Body contains non-ASCII characters (other than emoji and "
                "typographic punctuation). Per repo convention PR/issue/commit "
                "artifacts must be in English."
            )
        if kind == "comment":
            continue

        title = extract_title(call)
        if title is not None:
            errors.extend(title_errors(title))
        # Edit may touch title alone; creation need both.
        if body is not None:
            errors.extend(why_section_errors(body))
        if kind == "create" and (title is None or body is None):
            errors.append(
                "PR creation needs a readable title and body: pass literal text, "
                "a heredoc or an existing file, not a shell variable or --fill."
            )
    return errors


def gh_calls(cmd: str) -> list[list[str]]:
    """Argv of each ``gh`` invocation in ``cmd``, heredoc values resolved."""
    cmd, payloads = _lift_heredocs(cmd)
    try:
        argv = shlex.split(cmd)
    except ValueError:
        return []

    calls: list[list[str]] = []
    current: list[str] | None = None
    for raw in argv:
        if raw == "gh":
            current = [raw]
            calls.append(current)
            continue
        if current is None:
            continue
        if raw in SEPARATORS:
            current = None
            continue
        token = raw
        for i, payload in enumerate(payloads):
            token = token.replace(PLACEHOLDER.format(i), payload)
        # `cmd;` glue separator to last word.
        if raw.endswith(";") and token == raw:
            current.append(raw[:-1])
            current = None
            continue
        current.append(token)
    return calls


def _lift_heredocs(cmd: str) -> tuple[str, list[str]]:
    """Replace each ``$(cat <<EOF ...)`` with placeholder, return payloads.

    Unclosed heredoc left in place — shell would error on same command.
    """
    payloads: list[str] = []
    pos = 0
    while (opener := HEREDOC_RE.search(cmd, pos)) is not None:
        marker = opener.group("sq") or opener.group("dq") or opener.group("bare")
        # Shell close bare << at column 0 only; <<- allow leading tabs.
        indent = r"\t*" if opener.group("dash") else ""
        close = re.compile(
            rf"^{indent}{re.escape(marker)}[ \t\r]*\n\s*\){opener.group('quote')}",
            re.MULTILINE,
        ).search(cmd, opener.end())
        if close is None:
            pos = opener.end()
            continue
        # Trailing newline strip mirror $(); \r keep CRLF input clean.
        payload = cmd[opener.end() : close.start()].rstrip("\r\n")
        placeholder = PLACEHOLDER.format(len(payloads))
        payloads.append(payload)
        cmd = cmd[: opener.start()] + placeholder + cmd[close.end() :]
        pos = opener.start() + len(placeholder)
    return cmd, payloads


def classify(call: list[str]) -> str | None:
    """``create`` / ``edit`` / ``comment``, or ``None`` when not a PR write."""
    if call[1:2] == ["pr"]:
        verb = call[2] if len(call) > 2 else ""
        return verb if verb in {"create", "edit", "comment"} else None
    if not is_api(call):
        return None
    method = api_method(call)
    if api_path_matches(call, PULLS_PATH_RE) and method == "POST":
        return "create"
    if api_path_matches(call, PULL_PATH_RE) and method != "GET":
        return "edit"
    return None


def is_api(call: list[str]) -> bool:
    return call[1:2] == ["api"]


def api_path_matches(call: list[str], pattern: re.Pattern[str]) -> bool:
    # Field text may end in PR URL — endpoint never hold "=" or space before "?".
    paths = (a.split("?", 1)[0] for a in call)
    return any(pattern.search(p) and not re.search(r"[=\s]", p) for p in paths)


def api_method(call: list[str]) -> str:
    """Explicit method, else gh default: POST once any field or input given."""
    explicit = flag_value(call, "--method", "-X")
    if explicit is not None:
        return explicit.upper()
    has_payload = bool(api_fields(call)) or flag_value(call, "--input") is not None
    return "POST" if has_payload else "GET"


def flag_value(call: list[str], long: str, short: str | None = None) -> str | None:
    """Value of ``--long v`` / ``--long=v`` / ``-s v`` / ``-sv``."""
    for i, a in enumerate(call):
        if a in {long, short}:
            return call[i + 1] if i + 1 < len(call) else None
        if a.startswith(f"{long}="):
            return a[len(long) + 1 :]
        if short and a.startswith(short) and not a.startswith("--"):
            return a[len(short) :]
    return None


def api_fields(call: list[str]) -> dict[str, str | None]:
    """``gh api`` request fields; ``None`` value = present but unreadable."""
    fields: dict[str, str | None] = {}
    source = flag_value(call, "--input")
    if source is not None:
        fields.update(_input_fields(source))
    for i, a in enumerate(call):
        if a in API_FIELD_FLAGS:
            pair = call[i + 1] if i + 1 < len(call) else ""
        elif a.startswith(("--field=", "--raw-field=")):
            pair = a.split("=", 1)[1]
        elif a.startswith(("-f", "-F")):
            pair = a[2:]
        else:
            continue
        key, sep, value = pair.partition("=")
        if sep:
            fields[key] = _read_file(value[1:]) if value[:1] == "@" else literal(value)
    return fields


def _input_fields(source: str) -> dict[str, str | None]:
    text = _read_file(source)
    try:
        data = json.loads(text) if text is not None else None
    except json.JSONDecodeError:
        return {}
    if not isinstance(data, dict):
        return {}
    return {k: v for k, v in data.items() if isinstance(v, str)}


def literal(value: str) -> str | None:
    """``None`` for unexpanded shell value — hook see source, not result."""
    return None if value.startswith(("$", "`")) else value


def extract_body(call: list[str]) -> str | None:
    if is_api(call):
        return api_fields(call).get("body")
    inline = flag_value(call, "--body", "-b")
    if inline is not None:
        return literal(inline)
    path = flag_value(call, "--body-file", "-F")
    return _read_file(path) if path is not None else None


def extract_title(call: list[str]) -> str | None:
    if is_api(call):
        return api_fields(call).get("title")
    title = flag_value(call, "--title", "-t")
    return literal(title) if title is not None else None


def _read_file(path: str) -> str | None:
    try:
        return Path(path).read_text()
    except (OSError, UnicodeDecodeError):
        return None


def has_disallowed_non_ascii(body: str) -> bool:
    stripped = TYPOGRAPHIC_RE.sub("", EMOJI_RE.sub("", body))
    return bool(NON_ASCII_RE.search(stripped))


def title_errors(title: str) -> list[str]:
    errors: list[str] = []
    if not TITLE_RE.match(title):
        errors.append(
            "Title must be a conventional-commit subject 'type(scope): summary'. "
            f"type one of: {', '.join(TITLE_TYPES)} (append '!' for breaking). "
            "Anything else is left unlabeled by label-pr.yml."
        )
    if len(title) > TITLE_LIMIT:
        errors.append(
            f"Title is {len(title)} chars (limit: {TITLE_LIMIT}); it becomes the "
            "squash commit subject."
        )
    return errors


def why_section_errors(body: str) -> list[str]:
    text = HTML_COMMENT_RE.sub("", body)
    header = WHY_HEADER_RE.search(text)
    if header is None:
        return [
            "Body is missing the required '## Why' section "
            "(see .github/PULL_REQUEST_TEMPLATE.md)."
        ]
    nxt = NEXT_SECTION_RE.search(text, header.end())
    why = text[header.end() : nxt.start() if nxt else len(text)].strip()
    if not why:
        return ["The ## Why section is empty; state the problem or motivation."]
    return why_errors(why)


def why_errors(why: str) -> list[str]:
    """Shared by PR body and squash commit body — one rule, no drift."""
    errors: list[str] = []
    if BULLET_RE.search(why):
        errors.append("Why must be a plain paragraph, not a list.")
    if re.search(r"\n\s*\n", why):
        errors.append("Why must be a single paragraph; move detail to ## How.")
    # Wrap-independent: squash commit re-wrap same text at 72 columns.
    length = len(" ".join(why.split()))
    if length > WHY_LIMIT:
        errors.append(
            f"Why is {length} chars (limit: {WHY_LIMIT}); move detail to ## How, "
            "or split the PR if it has several reasons."
        )
    return errors


if __name__ == "__main__":
    sys.exit(main())
