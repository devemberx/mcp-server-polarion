"""`validate_pr_merge` hook tests, loaded by path via importlib (script live
outside any package). `main()` run as subprocess too: it import validate_pr
from own directory, exactly as Claude Code launch it.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from tests.conftest import load_module_from_path

HOOKS_DIR = Path(__file__).resolve().parents[2] / ".claude" / "hooks"
HOOK = HOOKS_DIR / "validate_pr_merge.py"

with pytest.MonkeyPatch.context() as _mp:
    _mp.syspath_prepend(str(HOOKS_DIR))
    hook = load_module_from_path(HOOK, "validate_pr_merge")

CO_AUTHOR = "Co-Authored-By: Claude Opus 4.8 <noreply@anthropic.com>"
GOOD = f"Agents looped on stale reads.\n\n{CO_AUTHOR}"
API = "gh api -X PUT repos/o/r/pulls/5/merge"


class TestCheck:
    @pytest.mark.parametrize(
        "cmd",
        [
            f"gh pr merge 5 --squash --body '{GOOD}'",
            f"gh pr merge 5 -s -b '{GOOD}'",
            f"{API} -f merge_method=squash -f sha=abc -f commit_message='{GOOD}'",
            f"{API} -f merge_method=squash "
            f"-f commit_message=\"$(cat <<'EOF'\n{GOOD}\nEOF\n)\"",
            # Dependency bump: title only.
            "gh pr merge 5 --squash --body ''",
            f"{API} -f merge_method=squash -f commit_message=",
            # Not merges.
            "gh pr view 5",
            "gh api repos/o/r/pulls/5/merge",
            "git merge main",
        ],
    )
    def test_allowed(self, cmd: str) -> None:
        assert hook.check(cmd) == []

    @pytest.mark.parametrize(
        ("cmd", "message"),
        [
            (f"gh pr merge 5 --merge --body '{GOOD}'", "Squash only"),
            (f"gh pr merge 5 --rebase --body '{GOOD}'", "Squash only"),
            (f"{API} -f commit_message='{GOOD}'", "Squash only"),
            (f"{API} -f merge_method=rebase -f commit_message=", "Squash only"),
            (f"gh pr merge 5 -s -t x --body '{GOOD}'", "custom subject"),
            (f"gh pr merge 5 -s --subject=x --body '{GOOD}'", "custom subject"),
            (
                f"{API} -f merge_method=squash -f commit_title=x -f commit_message=",
                "custom subject",
            ),
            ("gh pr merge 5 --squash", "readable commit body"),
            ("gh pr merge 5 --squash --body-file /nonexistent", "readable commit body"),
            (f"{API} -f merge_method=squash", "readable commit body"),
            (
                f'{API} -f merge_method=squash -f commit_message="$MSG"',
                "readable commit body",
            ),
            (f"gh pr view 5 && {API} -f merge_method=squash", "readable commit body"),
        ],
    )
    def test_blocked(self, cmd: str, message: str) -> None:
        errors = hook.check(cmd)
        assert len(errors) == 1
        assert message in errors[0]

    def test_body_file(self, tmp_path: Path) -> None:
        f = tmp_path / "body.txt"
        f.write_text(GOOD)
        assert hook.check(f"gh pr merge 5 --squash --body-file {f}") == []


class TestBodyErrors:
    def test_extra_trailers_not_counted_as_why(self) -> None:
        body = f"{'x' * 150}\n\n{CO_AUTHOR}\nClaude-Session: https://example.com/s"
        assert hook.body_errors(body) == []

    def test_old_two_bullet_format_rejected(self) -> None:
        errors = hook.body_errors(f"- motivation\n- change\n\n{CO_AUTHOR}")
        assert any("not a list" in e for e in errors)

    def test_over_limit(self) -> None:
        errors = hook.body_errors(f"{'x' * 151}\n\n{CO_AUTHOR}")
        assert any("limit: 150" in e for e in errors)

    def test_missing_co_author(self) -> None:
        assert any("Co-Authored-By" in e for e in hook.body_errors("Reason."))

    def test_trailers_only(self) -> None:
        assert any("trailers only" in e for e in hook.body_errors(CO_AUTHOR))


class TestMain:
    @pytest.mark.parametrize(("body", "code"), [(GOOD, 0), ("- a\n- b", 2)])
    def test_exit_code(self, body: str, code: int) -> None:
        command = f"{API} -f merge_method=squash -f commit_message='{body}'"
        proc = subprocess.run(  # noqa: S603
            [sys.executable, str(HOOK)],
            input=json.dumps({"tool_name": "Bash", "tool_input": {"command": command}}),
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == code, proc.stderr
