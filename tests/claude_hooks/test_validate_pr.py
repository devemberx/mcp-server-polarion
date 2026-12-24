"""`validate_pr` hook tests, loaded by path via importlib (script live
outside any package). `main()` stdin/exit contract covered once via subprocess.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from tests.conftest import load_module_from_path

REPO_ROOT = Path(__file__).resolve().parents[2]
HOOK = REPO_ROOT / ".claude" / "hooks" / "validate_pr.py"

hook = load_module_from_path(HOOK, "validate_pr")

GOOD_BODY = "## Why\n\nAgents looped on stale reads.\n\n## Impact\n\nNone\n"


def only_call(cmd: str) -> list[str]:
    calls = hook.gh_calls(cmd)
    assert len(calls) == 1
    return calls[0]


class TestClassify:
    @pytest.mark.parametrize(
        ("cmd", "kind"),
        [
            ("gh pr create --title x --body y", "create"),
            ("gh pr edit 5 --body y", "edit"),
            ("gh pr comment 5 --body y", "comment"),
            ("gh api repos/o/r/pulls -f title=x -f head=b", "create"),
            ("gh api -X POST repos/o/r/pulls --input pr.json", "create"),
            ("gh api repos/o/r/pulls --input pr.json", "create"),
            ("gh api -X PATCH /repos/o/r/pulls/5 -f body=z", "edit"),
            ("gh api --method=PATCH /repos/o/r/pulls/5 -f body=z", "edit"),
        ],
    )
    def test_pr_write(self, cmd: str, kind: str) -> None:
        assert hook.classify(only_call(cmd)) == kind

    @pytest.mark.parametrize(
        "cmd",
        [
            "gh pr list",
            "gh pr merge 5 --squash",
            "gh api 'repos/o/r/pulls?state=open'",
            "gh api -X GET repos/o/r/pulls -f state=open",
            "gh api repos/o/r/pulls/5 --jq .title",
            "gh api -X PUT repos/o/r/pulls/5/merge -f merge_method=squash",
            "gh api /repos/o/r/pulls/5/comments -f body=z",
            "gh api /repos/o/r/pulls/5/reviews -f body=z",
            "gh issue create --body y",
            "gh api -X PATCH /repos/o/r/issues/5 -f body=z",
            # Comment text ending in PR URL != PR endpoint.
            "gh api repos/o/r/issues/5/comments -f body=https://github.com/o/r/pulls/7",
            "gh api repos/o/r/issues/5/comments -f body='see o/r/pulls/7'",
        ],
    )
    def test_skip(self, cmd: str) -> None:
        assert hook.classify(only_call(cmd)) is None


class TestGhCalls:
    def test_non_gh_command(self) -> None:
        assert hook.gh_calls("git commit -m 'gh pr create'") == []

    def test_unparseable_command(self) -> None:
        assert hook.gh_calls("gh pr create --body 'open") == []

    @pytest.mark.parametrize("sep", [" && ", " ; ", "; ", "\n"])
    def test_chained_calls_stay_separate(self, sep: str) -> None:
        cmd = f"gh pr edit 5 --title a{sep}gh pr edit 6 --title b"
        assert [hook.extract_title(c) for c in hook.gh_calls(cmd)] == ["a", "b"]

    def test_flags_after_separator_not_absorbed(self) -> None:
        assert hook.gh_calls("gh pr view 5 && git push -f") == [
            ["gh", "pr", "view", "5"]
        ]


class TestExtractBody:
    @pytest.mark.parametrize(
        "cmd",
        [
            "gh pr create --body 'hello'",
            "gh pr create --body=hello",
            "gh pr create -b hello",
            "gh api /x -f body=hello",
            "gh api /x -fbody=hello",
            "gh api /x --raw-field body=hello",
            "gh api /x --field=body=hello",
        ],
    )
    def test_inline(self, cmd: str) -> None:
        assert hook.extract_body(only_call(cmd)) == "hello"

    @pytest.mark.parametrize(
        "template",
        [
            "gh pr create --body-file {}",
            "gh pr create --body-file={}",
            "gh pr create -F {}",
            "gh api /x -F body=@{}",
        ],
    )
    def test_file(self, tmp_path: Path, template: str) -> None:
        f = tmp_path / "b.txt"
        f.write_text("from file")
        assert hook.extract_body(only_call(template.format(f))) == "from file"

    def test_api_json_input(self, tmp_path: Path) -> None:
        f = tmp_path / "pr.json"
        f.write_text(json.dumps({"title": "fix: x", "body": "b", "draft": True}))
        call = only_call(f"gh api repos/o/r/pulls --input {f}")
        assert (hook.extract_title(call), hook.extract_body(call)) == ("fix: x", "b")

    @pytest.mark.parametrize("content", ["not json", "[1]"])
    def test_api_bad_json_input(self, tmp_path: Path, content: str) -> None:
        f = tmp_path / "pr.json"
        f.write_text(content)
        call = only_call(f"gh api repos/o/r/pulls --input {f}")
        assert hook.extract_body(call) is None

    @pytest.mark.parametrize(
        "cmd",
        [
            "gh pr edit --title only",
            "gh pr create --body-file /nonexistent/b.txt",
            'gh pr create --body "$BODY"',
            'gh pr create --body "$(cat body.md)"',
            "gh api /x -F per_page=5",
        ],
    )
    def test_unreadable_or_absent(self, cmd: str) -> None:
        assert hook.extract_body(only_call(cmd)) is None


class TestHeredoc:
    @pytest.mark.parametrize(
        "cmd",
        [
            "gh pr create --body \"$(cat <<'EOF'\n{}\nEOF\n)\"",
            "gh pr create --body=\"$(cat <<'EOF'\n{}\nEOF\n)\"",
            'gh pr create --body "$(cat <<"EOF"\n{}\nEOF\n)"',
            'gh pr create --body "$(cat <<PR_BODY\n{}\nPR_BODY\n)"',
            "gh pr create --body \"$(cat <<-'EOF'\n{}\n\tEOF\n)\"",
            "gh api /x -f body=\"$(cat <<'EOF'\n{}\nEOF\n)\"",
            "gh api /x -f \"body=$(cat <<'EOF'\n{}\nEOF\n)\"",
        ],
    )
    # Inner quotes truncate or break plain shlex — regression #211.
    @pytest.mark.parametrize("text", ['said "run gates" first', 'odd " quote', "can't"])
    def test_payload_survives_quotes(self, cmd: str, text: str) -> None:
        assert hook.extract_body(only_call(cmd.replace("{}", text))) == text

    def test_crlf(self) -> None:
        cmd = "gh pr create --body \"$(cat <<'EOF'\r\none\r\nEOF\r\n)\""
        assert hook.extract_body(only_call(cmd)) == "one"

    def test_title_and_body_payloads_stay_apart(self) -> None:
        cmd = (
            "gh pr create --title \"$(cat <<'A'\nfix: x\nA\n)\" "
            "--body \"$(cat <<'B'\ntext\nB\n)\""
        )
        call = only_call(cmd)
        assert (hook.extract_title(call), hook.extract_body(call)) == ("fix: x", "text")

    @pytest.mark.parametrize("close", ["", "\tEOF\n"])
    def test_unclosed_heredoc_extracts_nothing(self, close: str) -> None:
        # Shell close bare << at column 0 only — indented marker = still open.
        cmd = f"gh pr create --body \"$(cat <<'EOF'\none\n{close})\""
        assert hook.extract_body(only_call(cmd)) is None


class TestExtractTitle:
    @pytest.mark.parametrize(
        "cmd",
        [
            "gh pr create --title 'fix: x'",
            "gh pr create '--title=fix: x'",
            "gh pr create -t 'fix: x' --body y",
            "gh api /repos/o/r/pulls/5 -f title='fix: x'",
        ],
    )
    def test_present(self, cmd: str) -> None:
        assert hook.extract_title(only_call(cmd)) == "fix: x"

    def test_absent(self) -> None:
        assert hook.extract_title(only_call("gh pr edit 5 --body y")) is None

    def test_api_template_flag_is_not_a_title(self) -> None:
        # Under gh api, -t = --template (output format), never a title.
        call = only_call("gh api /repos/o/r/pulls/5 -t '{{.title}}'")
        assert hook.extract_title(call) is None


class TestTitleErrors:
    @pytest.mark.parametrize(
        "title",
        [
            "feat: add a tool",
            "fix(client): retry on 429",
            "chore(deps): bump fastmcp",
            "refactor!: drop legacy path",
            "ci: cache uv deps",
            "feat: " + "x" * 66,  # exactly 72 chars
        ],
    )
    def test_valid(self, title: str) -> None:
        # Fixture guard: boundary case on limit, not over.
        assert len(title) <= hook.TITLE_LIMIT
        assert hook.title_errors(title) == []

    @pytest.mark.parametrize(
        "title",
        [
            "add a tool",  # no type prefix
            "feature: add a tool",  # type outside 8 keys
            "Fix: capitalized type",  # uppercase type
            "feat add a tool",  # missing colon
            "build: not a labeled type",  # conventional but unmapped
        ],
    )
    def test_bad_prefix(self, title: str) -> None:
        assert any("conventional-commit" in e for e in hook.title_errors(title))

    def test_over_limit(self) -> None:
        title = "feat: " + "x" * 67
        errs = hook.title_errors(title)
        assert any("limit: 72" in e for e in errs)


class TestNonAsciiDetection:
    @pytest.mark.parametrize(
        "text",
        [
            "이것은 한국어",  # Korean
            "café résumé",  # Latin accents
            "naïve façade",  # diacritics
            "emoji 🚀 plus 한글",  # emoji allowed but Korean still blocks
        ],
    )
    def test_blocks_non_ascii_letters(self, text: str) -> None:
        assert hook.has_disallowed_non_ascii(text)

    @pytest.mark.parametrize(
        "text",
        [
            "maps ↦ here",  # arrow outside allowlist
            "dagger † not allowlisted",  # punctuation outside allowlist
        ],
    )
    def test_blocks_non_allowlisted_punctuation(self, text: str) -> None:
        assert hook.has_disallowed_non_ascii(text)

    @pytest.mark.parametrize(
        "text",
        [
            "plain english only - [x] done!",
            "ship it 🚀",  # lone emoji
            "done ✅ and 🎉",  # symbol + emoji
            "flags 🇰🇷 and family 👨‍👩‍👧 sequences",  # regional indicators + ZWJ
            "id → name resolve — see below",  # arrow + em-dash
            "quotes “curly” and ‘single’ plus …",  # noqa: RUF001  curly quotes
            "bounds ≤ 100, count ≠ 0, 3 × 4",  # noqa: RUF001  math signs
        ],
    )
    def test_allows_ascii_and_emoji(self, text: str) -> None:
        assert not hook.has_disallowed_non_ascii(text)


class TestWhySection:
    def test_valid(self) -> None:
        assert hook.why_section_errors(GOOD_BODY) == []

    def test_section_at_end_of_body(self) -> None:
        assert hook.why_section_errors("## Why\n\nReason.") == []

    def test_absent(self) -> None:
        assert "## Why" in hook.why_section_errors("## Summary\nx\n")[0]

    def test_unfilled_repo_template_rejected(self) -> None:
        template = (REPO_ROOT / ".github/PULL_REQUEST_TEMPLATE.md").read_text()
        assert "empty" in hook.why_section_errors(template)[0]

    def test_filled_repo_template_accepted(self) -> None:
        # Leftover guidance comments not counted toward limit.
        template = (REPO_ROOT / ".github/PULL_REQUEST_TEMPLATE.md").read_text()
        filled = template.replace("## Why\n", "## Why\n\nReason.\n", 1)
        assert hook.why_section_errors(filled) == []

    @pytest.mark.parametrize("why", ["- a reason", "* a reason", "1. a reason"])
    def test_list_rejected(self, why: str) -> None:
        assert "not a list" in hook.why_errors(why)[0]

    def test_two_paragraphs_rejected(self) -> None:
        assert "single paragraph" in hook.why_errors("One.\n\nTwo.")[0]

    def test_limit_boundary(self) -> None:
        assert hook.why_errors("x" * 150) == []
        assert "limit: 150" in hook.why_errors("x" * 151)[0]

    def test_wrapping_does_not_change_length(self) -> None:
        assert hook.why_errors("x" * 74 + "\n" + "y" * 75) == []


class TestCheck:
    @pytest.mark.parametrize(
        "cmd",
        [
            "gh pr create --title 'fix: x' --body '{}'",
            "gh api repos/o/r/pulls -f title='fix: x' -f head=b -f body='{}'",
            "gh pr edit 5 --body '{}'",
            "gh pr edit 5 --title 'fix: x'",
            "gh pr edit 5 --add-label bug",
            "gh pr comment 5 --body 'Fixed.'",
        ],
    )
    def test_allowed(self, cmd: str) -> None:
        assert hook.check(cmd.replace("{}", GOOD_BODY)) == []

    @pytest.mark.parametrize(
        "cmd",
        [
            "gh api repos/o/r/pulls -f title=bad -f head=b -f body='{}'",
            "gh api repos/o/r/pulls -f title='fix: x' -f head=b -f body=bad",
            "gh api -X PATCH repos/o/r/pulls/5 -f body=bad",
            "gh pr create --title 'fix: x' --body \"$BODY\"",
            "gh pr create --fill",
            "gh api repos/o/r/pulls --input -",
            "gh pr comment 5 --body '\ud55c\uae00'",
            # Bad call behind good one still caught.
            "gh pr view 5 && gh pr edit 5 --title bad",
        ],
    )
    def test_blocked(self, cmd: str) -> None:
        assert hook.check(cmd.replace("{}", GOOD_BODY))


class TestMain:
    @pytest.mark.parametrize(
        ("payload", "code"),
        [
            ({"tool_name": "Bash", "tool_input": {"command": "gh pr create"}}, 2),
            ({"tool_name": "Bash", "tool_input": {"command": "ls"}}, 0),
            ({"tool_name": "Bash", "tool_input": {}}, 0),
            ({"tool_name": "Read", "tool_input": {}}, 0),
        ],
    )
    def test_exit_code(self, payload: dict[str, object], code: int) -> None:
        proc = subprocess.run(  # noqa: S603
            [sys.executable, str(HOOK)],
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == code, proc.stderr

    def test_invalid_json_allows(self) -> None:
        proc = subprocess.run(  # noqa: S603
            [sys.executable, str(HOOK)], input="{", text=True, check=False
        )
        assert proc.returncode == 0
